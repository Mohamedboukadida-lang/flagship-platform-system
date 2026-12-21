"""Logical tiers to concrete models, and what a call costs (spec section 9, ADR 0009).

Application code names a tier; only this mapping, read from settings, names models.
"""

from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal

from lotse.llm.client import Usage
from lotse.settings import TIERS, LLMTarget, Settings, Tier

_MICRO_USD = Decimal("0.000001")  # llm_calls.cost_usd is numeric(12, 6)
_PER_MTOK = Decimal(1_000_000)


class TierConfig:
    def __init__(self, tiers: Mapping[Tier, Sequence[LLMTarget]]) -> None:
        missing = [tier for tier in TIERS if not tiers.get(tier)]
        if missing:
            raise ValueError(f"tiers without a model: {', '.join(missing)}")
        self._chains = {tier: tuple(tiers[tier]) for tier in TIERS}

    @classmethod
    def from_settings(cls, settings: Settings) -> "TierConfig":
        return cls(settings.llm_tiers)

    def chain(self, tier: Tier) -> tuple[LLMTarget, ...]:
        """The tier's targets in the order to try them: the first, then its fallbacks."""
        return self._chains[tier]

    def providers(self) -> frozenset[str]:
        return frozenset(target.provider for chain in self._chains.values() for target in chain)


def cost_usd(target: LLMTarget, usage: Usage) -> Decimal:
    """Price of one call, rounded half up to a millionth of a dollar."""
    raw = (
        usage.input_tokens * target.input_usd_per_mtok
        + usage.output_tokens * target.output_usd_per_mtok
    ) / _PER_MTOK
    return raw.quantize(_MICRO_USD, rounding=ROUND_HALF_UP)
