"""The ONNX cross-encoder wrapper, against tiny models built here (no download needed).

The tiny models score a pair by counting tokens, so each test can tell what the wrapper fed
the runtime: which tokens were real (the attention mask), which belonged to the passage
(token type ids), and where truncation cut.
"""

import os
import threading
from pathlib import Path
from typing import Any

import onnx
import pytest
from onnx import TensorProto, helper
from tokenizers import Tokenizer, models, pre_tokenizers, processors

from lotse.llm.rerank import CrossEncoder, LocalReranker, RerankError

WORDS = ["leave", "days", "staff", "canteen", "hours", "parental", "policy", "the", "of"]


def write_tokenizer(directory: Path, *, pad: str | None = "<pad>") -> None:
    vocab = {"<unk>": 0, **{w: i + 1 for i, w in enumerate(WORDS)}}
    if pad is not None:
        vocab[pad] = len(vocab)
    tokenizer = Tokenizer(models.WordLevel(vocab, unk_token="<unk>"))
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
    tokenizer.post_processor = processors.TemplateProcessing(single="$A:0", pair="$A:0 $B:1")
    tokenizer.save(str(directory / "tokenizer.json"))


def write_model(
    directory: Path,
    *,
    counts: str = "attention_mask",
    inputs: tuple[str, ...] = ("input_ids", "attention_mask"),
    per_pair: bool = True,
    input_type: int = TensorProto.INT64,
    log: bool = False,
) -> None:
    """logits[i] = number of ones in `counts` for pair i (or one total, if not per_pair).
    With `log`, the natural log of that count: a count of zero gives minus infinity."""
    declared = [helper.make_tensor_value_info(n, input_type, ["batch", "seq"]) for n in inputs]
    axes = helper.make_tensor("axes", TensorProto.INT64, [1], [1])
    nodes = [helper.make_node("Cast", [counts], ["as_float"], to=TensorProto.FLOAT)]
    if log:
        nodes += [
            helper.make_node("Sub", ["as_float", "as_float"], ["zeros"]),
            helper.make_node("ReduceSum", ["zeros", "axes"], ["zero"], keepdims=1),
            helper.make_node("Log", ["zero"], ["logits"]),
        ]
        shape: list[str | int] = ["batch", 1]
    elif per_pair:
        nodes.append(helper.make_node("ReduceSum", ["as_float", "axes"], ["logits"], keepdims=1))
        shape = ["batch", 1]
    else:
        nodes.append(helper.make_node("ReduceSum", ["as_float"], ["logits"], keepdims=0))
        shape = []
    graph = helper.make_graph(
        nodes,
        "count",
        declared,
        [helper.make_tensor_value_info("logits", TensorProto.FLOAT, shape)],
        initializer=[axes],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 9
    onnx.save(model, str(directory / "model.onnx"))


def encoder(tmp_path: Path, max_tokens: int = 512, **model: object) -> CrossEncoder:
    write_tokenizer(tmp_path)
    write_model(tmp_path, **model)
    return CrossEncoder(tmp_path, max_tokens=max_tokens, threads=1)


def test_scores_are_the_logits_and_ignore_padding(tmp_path: Path) -> None:
    scores = encoder(tmp_path).score_batch("leave days", ["staff", "the policy of parental leave"])
    # Real tokens: question 2 + passage 1, and 2 + 5; the shorter pair is padded to 7.
    assert scores == [3.0, 7.0]


def test_passage_tokens_carry_type_id_one_when_the_model_takes_them(tmp_path: Path) -> None:
    scores = encoder(
        tmp_path,
        counts="token_type_ids",
        inputs=("input_ids", "attention_mask", "token_type_ids"),
    ).score_batch("leave days", ["staff hours", "canteen"])
    assert scores == [2.0, 1.0]


def test_long_pairs_are_truncated(tmp_path: Path) -> None:
    long = " ".join(["leave"] * 50)
    [score] = encoder(tmp_path, max_tokens=8).score_batch("days staff", [long])
    assert score == 8.0


def test_a_long_question_cannot_push_the_passage_out(tmp_path: Path) -> None:
    question = " ".join(["days"] * 50)
    [score] = encoder(
        tmp_path,
        max_tokens=8,
        counts="token_type_ids",
        inputs=("input_ids", "attention_mask", "token_type_ids"),
    ).score_batch(question, ["staff hours canteen"])
    assert score == 3.0  # all 3 passage tokens survive


def test_no_passages_need_no_run(tmp_path: Path) -> None:
    assert encoder(tmp_path).score_batch("leave", []) == []


def test_a_tokenizer_without_padding_token_is_refused(tmp_path: Path) -> None:
    write_tokenizer(tmp_path, pad=None)
    write_model(tmp_path)
    with pytest.raises(RerankError, match="padding token"):
        CrossEncoder(tmp_path)


def test_a_bert_padding_token_is_found(tmp_path: Path) -> None:
    write_tokenizer(tmp_path, pad="[PAD]")
    write_model(tmp_path)
    assert CrossEncoder(tmp_path).score_batch("leave", ["staff", "leave days"])[1] > 0


@pytest.mark.parametrize(
    "inputs",
    [("input_ids",), ("input_ids", "attention_mask", "pixel_values")],
)
def test_a_model_with_other_inputs_is_refused(tmp_path: Path, inputs: tuple[str, ...]) -> None:
    write_tokenizer(tmp_path)
    write_model(tmp_path, counts="input_ids", inputs=inputs)
    with pytest.raises(RerankError, match="unexpected model inputs"):
        CrossEncoder(tmp_path)


def test_one_score_for_many_passages_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(RerankError, match="1 scores for 2"):
        encoder(tmp_path, per_pair=False).score_batch("leave", ["staff", "days"])


def test_runtime_errors_become_rerank_errors_without_their_message(tmp_path: Path) -> None:
    broken = encoder(tmp_path, input_type=TensorProto.FLOAT)  # fed int64: the run fails
    with pytest.raises(RerankError, match="rerank failed") as caught:
        broken.score_batch("leave secret", ["staff secret"])
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    assert "secret" not in str(caught.value)


async def test_local_reranker_scores_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    inner = encoder(tmp_path)
    original = inner.score_batch

    def spy(query: str, passages: list[str]) -> list[float]:
        seen.append(threading.current_thread().name)
        return original(query, passages)

    monkeypatch.setattr(inner, "score_batch", spy)
    reranker = LocalReranker(inner)
    try:
        assert len(await reranker.score("leave", ["staff", "days"])) == 2
    finally:
        reranker.close()
    assert seen[0].startswith("rerank")
    assert seen[0] != threading.main_thread().name


@pytest.mark.parametrize("missing", ["model.onnx", "tokenizer.json"])
def test_a_missing_file_is_named(tmp_path: Path, missing: str) -> None:
    write_tokenizer(tmp_path)
    write_model(tmp_path)
    (tmp_path / missing).unlink()
    with pytest.raises(RerankError, match=f"{missing} not found"):
        CrossEncoder(tmp_path)


def test_a_non_finite_score_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(RerankError, match="non-finite"):
        encoder(tmp_path, log=True).score_batch("leave", ["staff"])


def test_onnxruntime_telemetry_is_off() -> None:
    # Set by lotse.llm before onnxruntime loads; see its docstring.
    assert os.environ["ORT_DISABLE_TELEMETRY"] == "1"


def test_passages_run_a_few_pairs_at_a_time_and_keep_their_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = encoder(tmp_path)
    real = model._session
    widths: list[tuple[int, int]] = []

    class Spy:
        def run(self, names: object, feed: dict[str, Any]) -> Any:
            widths.append(feed["input_ids"].shape)
            return real.run(names, feed)

    monkeypatch.setattr(model, "_session", Spy())
    passages = ["leave " * n for n in range(1, 10)]  # 1 to 9 tokens
    assert model.score_batch("staff", passages) == [1.0 + n for n in range(1, 10)]
    # Groups of RUN_PAIRS, each padded only to its own longest pair (1 question token).
    assert widths == [(4, 5), (4, 9), (1, 10)]
