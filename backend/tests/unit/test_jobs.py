import json
from datetime import timedelta
from typing import Any

import pytest

from lotse.core.ids import new_id
from lotse.core.jobs import backoff, encode_payload


def no_jitter(low: float, high: float) -> float:
    return 1.0


@pytest.mark.parametrize(
    ("attempt", "seconds"),
    [(1, 10), (2, 40), (3, 160), (4, 640), (5, 2400), (6, 2400), (20, 2400)],
)
def test_backoff_grows_fourfold_and_caps_at_forty_minutes(attempt: int, seconds: int) -> None:
    assert backoff(attempt, no_jitter) == timedelta(seconds=seconds)


def test_backoff_jitter_stays_within_twenty_percent() -> None:
    delays = [backoff(2).total_seconds() for _ in range(500)]
    assert all(32 <= d <= 48 for d in delays)
    assert len(set(delays)) > 1


def test_backoff_jitter_bounds_are_passed_through() -> None:
    assert backoff(1, lambda low, high: low) == timedelta(seconds=8)
    assert backoff(1, lambda low, high: high) == timedelta(seconds=12)


def test_backoff_refuses_attempt_zero() -> None:
    with pytest.raises(ValueError, match="starts at 1"):
        backoff(0)


def test_payload_is_a_flat_object_with_ids_as_strings() -> None:
    document = new_id()
    encoded = encode_payload({"document_id": document, "version": 2, "force": False})
    assert json.loads(encoded) == {"document_id": str(document), "version": 2, "force": False}


@pytest.mark.parametrize(
    "payload",
    [{"nested": {"a": 1}}, {"items": [1, 2]}, {"ratio": 0.5}, {"none": None}, {1: "x"}],
    ids=["dict", "list", "float", "none", "non-string-key"],
)
def test_payload_refuses_anything_but_ids_and_scalars(payload: Any) -> None:
    with pytest.raises(TypeError, match="ids and scalars only"):
        encode_payload(payload)
