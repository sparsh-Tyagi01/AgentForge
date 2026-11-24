from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from app.modules.triggers.cron import Cron

NY = ZoneInfo("America/New_York")


def utc(month, day, hour, minute=0):
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("policy", "expected"),
    [
        ("FIRST", utc(11, 1, 5, 30)),
        ("SECOND", utc(11, 1, 6, 30)),
        ("BOTH", utc(11, 1, 5, 30)),
        ("SKIP", utc(11, 2, 6, 30)),
    ],
)
def test_fall_back_policies_cover_both_folds(policy, expected):
    schedule = Cron.parse("30 1 * * *")
    assert schedule.next(utc(11, 1, 4), NY, policy) == expected
    if policy == "BOTH":
        assert schedule.next(expected, NY, policy) == utc(11, 1, 6, 30)


@pytest.mark.parametrize("policy", ["FIRST", "SECOND", "BOTH", "SKIP"])
def test_spring_gap_skips_nonexistent_time(policy):
    assert Cron.parse("30 2 * * *").next(utc(3, 8, 4), NY, policy) == utc(3, 9, 6, 30)


def test_leap_day_and_cron_dom_or_dow():
    assert Cron.parse("0 0 29 2 *").next(utc(3, 1, 0), ZoneInfo("UTC"), "SKIP") == datetime(
        2028, 2, 29, tzinfo=UTC
    )
    assert Cron.parse("15,30 8-12/2 12 * 1").next(utc(1, 11, 0), ZoneInfo("UTC"), "SKIP") == utc(
        1, 12, 8, 15
    )


@pytest.mark.parametrize("text", ["@daily", "60 * * * *", "*/0 * * * *", "0 0 0 * *", "0 0 * * 8"])
def test_invalid_cron_is_rejected(text):
    with pytest.raises(ValueError):
        Cron.parse(text)


def test_impossible_schedule_is_bounded():
    with pytest.raises(ValueError, match="no occurrence"):
        Cron.parse("0 0 31 2 *").next(utc(1, 1, 0), ZoneInfo("UTC"), "SKIP")
