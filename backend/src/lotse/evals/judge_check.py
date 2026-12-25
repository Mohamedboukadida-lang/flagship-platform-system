"""How far the faithfulness judge agrees with hand labels: `python -m lotse.evals.judge_check`.

The labelled sentences (`evals/datasets/judge/faithfulness.jsonl`) come from answers of a
baseline run, labelled by hand, and from supported sentences with one fact changed, which the
judge must reject. A judge prompt is changed only with this check run on both splits.
"""

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from lotse.core.ids import new_id
from lotse.evals.judge import JUDGE_PROMPT, Claim, JudgeError, Source, judge
from lotse.evals.runner import RecordingLedger
from lotse.llm.client import OpenAICompatibleClient
from lotse.llm.gateway import CallContext, Gateway
from lotse.llm.prompts import REQUIRED, Prompts
from lotse.llm.tiers import TierConfig
from lotse.settings import Settings

log = logging.getLogger(__name__)


class Labelled(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    split: Literal["dev", "test"]
    origin: Literal["answer", "perturbed"]
    # The answer sentence it was taken from, by case and sentence number.
    from_: str = Field(alias="from")
    sentence: str = Field(min_length=1)
    sources: tuple[str, ...] = Field(min_length=1)
    supported: bool


def load(path: Path) -> list[Labelled]:
    return [Labelled.model_validate(json.loads(line)) for line in path.read_text().splitlines()]


def agreement(labels: Sequence[bool], verdicts: Sequence[bool | None]) -> dict[str, float | int]:
    """Accuracy, and the share of supported sentences kept and of unsupported ones caught.
    A verdict of None (the judge's reply was unusable) counts as wrong either way."""
    if len(labels) != len(verdicts):
        raise ValueError("one verdict per label")
    kept = [v is True for label, v in zip(labels, verdicts, strict=True) if label]
    caught = [v is False for label, v in zip(labels, verdicts, strict=True) if not label]
    right = [v is label for label, v in zip(labels, verdicts, strict=True)]
    return {
        "items": len(labels),
        "accuracy": sum(right) / len(right) if right else 0.0,
        "supported_kept": sum(kept) / len(kept) if kept else 0.0,
        "unsupported_caught": sum(caught) / len(caught) if caught else 0.0,
    }


async def verdicts(settings: Settings, items: Sequence[Labelled]) -> list[bool | None]:
    prompts = Prompts.load(settings.prompts_dir, required=(*REQUIRED, JUDGE_PROMPT))
    clients = {
        name: OpenAICompatibleClient(
            provider.base_url, api_key=provider.api_key, timeout=provider.timeout_seconds
        )
        for name, provider in settings.llm_providers.items()
    }
    gateway = Gateway(clients, TierConfig.from_settings(settings), RecordingLedger())
    ctx = CallContext(tenant_id=new_id(), user_id=None)
    found: list[bool | None] = []
    try:
        for item in items:
            sources = tuple(Source(f"s{n}", text) for n, text in enumerate(item.sources))
            try:
                (verdict,) = await judge(gateway, prompts, ctx, [Claim(item.sentence, sources)])
            except JudgeError:
                verdict = None
            found.append(verdict)
            log.info("%s %s: %s", item.id, item.supported, verdict)
    finally:
        for client in clients.values():
            await client.aclose()
    return found


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m lotse.evals.judge_check", description=__doc__)
    parser.add_argument(
        "--labels", type=Path, default=Path("evals/datasets/judge/faithfulness.jsonl")
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(message)s", stream=sys.stderr)
    log.setLevel(logging.INFO)
    items = load(args.labels)
    found = asyncio.run(verdicts(Settings(), items))
    result = {
        split: agreement(
            [i.supported for i in items if i.split == split],
            [v for i, v in zip(items, found, strict=True) if i.split == split],
        )
        for split in ("dev", "test")
    }
    log.info("%s", json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
