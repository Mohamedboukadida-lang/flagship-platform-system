"""Cross-encoder reranking on the CPU (spec section 10, rerank stage).

The model reads the question and one passage together and scores how well the passage
answers it: slower than comparing embeddings, and better. It runs in this process with ONNX
Runtime, from a directory holding `model.onnx` and `tokenizer.json` (`make models`, or the
image), so no text leaves the machine. Scores are the model's raw logits: higher is more
relevant, and only their order within one question means something. The chosen model was
trained with a listwise loss (ADR 0010), so a logit is no probability, and an abstention
threshold must be calibrated on this model's scores.

Inference is CPU work. It runs on one thread of its own, outside the event loop: requests
queue for it instead of competing for cores, and a caller that stops waiting (a timeout)
leaves the running batch to finish in the background.

Memory, measured in the image on 12 pairs of 512 tokens (ADR 0010): the tokenizer holds about
280 MiB and the session about 145 MiB. Running all 12 pairs at once peaks near 940 MiB;
running them RUN_PAIRS at a time peaks near 650 MiB at the same speed. With the memory
pattern on, the arena kept growing as batch shapes changed between requests.
"""

import asyncio
import math
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

MODEL_FILE = "model.onnx"
TOKENIZER_FILE = "tokenizer.json"
_PAD_TOKENS = ("<pad>", "[PAD]")  # XLM-R and BERT vocabularies
RUN_PAIRS = 4  # pairs per model run: bounds peak memory, see the module docstring


class RerankError(Exception):
    """The reranker could not score this batch. The caller keeps the fused order."""


class Reranker(Protocol):
    async def score(self, query: str, passages: Sequence[str]) -> list[float]:
        """One score per passage, in order, higher is more relevant."""
        ...


class CrossEncoder:
    """An ONNX cross-encoder with one output logit per pair. Load once per process."""

    def __init__(self, model_dir: Path, *, max_tokens: int = 512, threads: int = 2) -> None:
        for name in (MODEL_FILE, TOKENIZER_FILE):
            if not (model_dir / name).is_file():
                raise RerankError(f"reranker file {model_dir / name} not found")
        tokenizer = Tokenizer.from_file(str(model_dir / TOKENIZER_FILE))
        # Longest first: a long question cannot crowd the passage out entirely, nor the
        # reverse, and no input is ever too long to encode.
        tokenizer.enable_truncation(max_tokens, strategy="longest_first")
        pad_token = next((t for t in _PAD_TOKENS if tokenizer.token_to_id(t) is not None), None)
        if pad_token is None:
            raise RerankError(f"{TOKENIZER_FILE} has no padding token")
        tokenizer.enable_padding(pad_id=tokenizer.token_to_id(pad_token), pad_token=pad_token)
        self._tokenizer = tokenizer

        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.enable_mem_pattern = False  # shapes vary per request; see the module docstring
        self._session = ort.InferenceSession(
            str(model_dir / MODEL_FILE), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}
        unknown = self._inputs - {"input_ids", "attention_mask", "token_type_ids"}
        if unknown or not {"input_ids", "attention_mask"} <= self._inputs:
            raise RerankError(f"unexpected model inputs: {sorted(self._inputs)}")

    def score_batch(self, query: str, passages: Sequence[str]) -> list[float]:
        """Blocking: tokenize and run the passages, RUN_PAIRS at a time."""
        scores: list[float] = []
        for start in range(0, len(passages), RUN_PAIRS):
            group = passages[start : start + RUN_PAIRS]
            logits = self._run(query, group)
            if logits.shape[0] != len(group):
                raise RerankError(f"rerank returned {logits.shape[0]} scores for {len(group)}")
            scores.extend(float(x) for x in logits)
        if not all(math.isfinite(s) for s in scores):
            raise RerankError("rerank returned a non-finite score")
        return scores

    def _run(self, query: str, passages: Sequence[str]) -> Any:
        try:
            # Padded to the longest pair of this group only.
            encodings = self._tokenizer.encode_batch([(query, p) for p in passages])
            arrays = {
                "input_ids": [e.ids for e in encodings],
                "attention_mask": [e.attention_mask for e in encodings],
                "token_type_ids": [e.type_ids for e in encodings],
            }
            feed = {k: np.array(v, dtype=np.int64) for k, v in arrays.items() if k in self._inputs}
            outputs: list[Any] = self._session.run(None, feed)
            return np.asarray(outputs[0], dtype=np.float64).reshape(-1)
        except Exception as exc:  # the tokenizer and the runtime raise assorted types
            # Not chained: their messages can quote the text being scored.
            raise RerankError(f"rerank failed: {type(exc).__name__}") from None


class LocalReranker:
    """A CrossEncoder behind its own single thread. `close()` on shutdown."""

    def __init__(self, encoder: CrossEncoder) -> None:
        self._encoder = encoder
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rerank")

    async def score(self, query: str, passages: Sequence[str]) -> list[float]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor, self._encoder.score_batch, query, list(passages)
        )

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
