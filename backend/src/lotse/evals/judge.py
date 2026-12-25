"""Faithfulness by a judge model: one verdict per answer sentence, against the sources that
sentence cites. The judge tier comes from another model family than the answer tier (ADR 0009)
and runs at temperature 0."""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, Field, ValidationError

from lotse.llm.client import Message
from lotse.llm.gateway import CallContext, Gateway, LLMRequest
from lotse.llm.prompts import Prompts

log = logging.getLogger(__name__)

JUDGE_PROMPT = "eval/faithfulness"
_JUDGE_TOKENS = 1024
_SOURCE_CHARS = 6000
# The tags that frame the data, written inside a source or sentence, could close the frame.
_DELIMITER = re.compile(r"<(/?)(sources|sentences)(\s*)>", re.IGNORECASE)


class JudgeError(Exception):
    """The judge's reply was not a usable list of verdicts."""


class Verdict(BaseModel):
    sentence: int = Field(ge=1)
    # The words of a cited source that back the sentence, or empty. Asked for before the
    # verdict: a small judge that must point at its evidence rejects far fewer restatements.
    quote: str
    supported: bool


class JudgeOutput(BaseModel):
    verdicts: list[Verdict]


JUDGE_SCHEMA = JudgeOutput.model_json_schema()


@dataclass(frozen=True)
class Source:
    key: str  # the chunk id: the same source cited twice is shown once
    content: str


@dataclass(frozen=True)
class Claim:
    """One answer sentence and the sources it cites, in its order."""

    text: str
    sources: tuple[Source, ...]


def _escape(text: str) -> str:
    return _DELIMITER.sub(r"<\\\1\2\3>", text)


def judge_messages(prompt_text: str, sentences: Sequence[Claim]) -> list[Message]:
    """The cited sources, labelled in order of first citation, and the numbered sentences
    with the labels each one cites."""
    labels: dict[str, str] = {}
    shown: list[Source] = []
    for sentence in sentences:
        for source in sentence.sources:
            if source.key not in labels:
                labels[source.key] = f"S{len(labels) + 1}"
                shown.append(source)
    sources = "\n\n".join(f"[{labels[s.key]}] {_escape(s.content[:_SOURCE_CHARS])}" for s in shown)
    lines = "\n".join(
        f"{number}. {_escape(sentence.text)} "
        f"[{', '.join(labels[s.key] for s in sentence.sources) or 'no citation'}]"
        for number, sentence in enumerate(sentences, start=1)
    )
    return [
        Message(role="system", content=prompt_text),
        Message(
            role="user",
            content=f"<sources>\n{sources}\n</sources>\n\n<sentences>\n{lines}\n</sentences>",
        ),
    ]


def verdicts_for(output: JudgeOutput, count: int) -> list[bool]:
    """One verdict per sentence, in order. A sentence the judge skipped counts as not
    supported; a repeated verdict keeps its first value; numbers past the end are ignored."""
    given: dict[int, bool] = {}
    for verdict in output.verdicts:
        given.setdefault(verdict.sentence, verdict.supported)
    return [given.get(number, False) for number in range(1, count + 1)]


async def judge(
    gateway: Gateway, prompts: Prompts, ctx: CallContext, sentences: Sequence[Claim]
) -> list[bool]:
    """Whether each sentence is supported by the sources it cites."""
    if not sentences:
        return []
    prompt = prompts.get(JUDGE_PROMPT)
    request = LLMRequest(
        purpose="eval.faithfulness",
        tier="judge",
        messages=tuple(judge_messages(prompt.text, sentences)),
        prompt_hash=prompt.hash,
        max_output_tokens=_JUDGE_TOKENS,
        temperature=0.0,
        json_schema=JUDGE_SCHEMA,
    )
    reply = (await gateway.complete(ctx, request)).text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", reply, re.DOTALL)
    try:
        output = JudgeOutput.model_validate_json(fenced.group(1) if fenced else reply)
    except ValidationError as exc:
        log.warning("judge reply invalid", extra={"errors": exc.error_count()})
        raise JudgeError("the judge's reply is not a list of verdicts") from exc
    return verdicts_for(output, len(sentences))
