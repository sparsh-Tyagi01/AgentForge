from datetime import UTC, datetime
from uuid import UUID

import pytest
from app.modules.runs.backoff import retry_delay
from app.security.egress import retry_after_seconds

KEY = UUID(int=123)
NOW = datetime(2026, 11, 24, 0, 0, 0, tzinfo=UTC)


def test_exponential_delay_is_stable_jittered_and_bounded():
    delays = [retry_delay(KEY, attempt, base=2, cap=60).total_seconds() for attempt in range(1, 30)]
    assert delays == [
        retry_delay(KEY, attempt, base=2, cap=60).total_seconds() for attempt in range(1, 30)
    ]
    assert 2 < delays[0] < 2.5
    assert 4 < delays[1] < 5
    assert len(set(delays[5:])) > 1
    assert all(0 < value <= 60 for value in delays)
    assert retry_delay(KEY, 1, base=2, cap=60) != retry_delay(UUID(int=124), 1, base=2, cap=60)


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        ("24", 24),
        ("999999999999999999999999999999", 86400),
        ("Tue, 24 Nov 2026 00:00:10 GMT", 10),
        ("Mon, 23 Nov 2026 00:00:10 GMT", 0),
        ("bad date", 0),
        ("1.0", 0),
    ],
)
def test_retry_after_is_parsed_without_trusting_provider_payload(value, seconds):
    assert retry_after_seconds(value, NOW) == seconds
