"""
Verifies the pure date-bucketing helpers behind /api/trends -- these are
what make the endpoint produce a consistent x-axis (no jumping gaps) instead
of just however many distinct weeks/months happen to have data in them.

Run:
    python tests/test_trends.py
"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.routers.trends import _week_start, _month_start, _next_month, _generate_buckets


def test_week_start_finds_monday():
    # 2024-01-10 is a Wednesday
    assert _week_start(date(2024, 1, 10)) == date(2024, 1, 8)


def test_week_start_on_monday_is_noop():
    assert _week_start(date(2024, 1, 8)) == date(2024, 1, 8)


def test_month_start():
    assert _month_start(date(2026, 7, 26)) == date(2026, 7, 1)


def test_next_month_rolls_over_year():
    assert _next_month(date(2026, 12, 15)) == date(2027, 1, 1)


def test_next_month_normal_case():
    assert _next_month(date(2026, 6, 1)) == date(2026, 7, 1)


def test_generate_buckets_weekly_no_gaps():
    buckets = _generate_buckets(date(2026, 1, 1), date(2026, 1, 31), "week")
    # every consecutive pair should be exactly 7 days apart
    for a, b in zip(buckets, buckets[1:]):
        assert (b - a).days == 7


def test_generate_buckets_monthly_covers_range():
    buckets = _generate_buckets(date(2026, 1, 15), date(2026, 6, 3), "month")
    assert buckets[0] == date(2026, 1, 1)
    assert buckets[-1] == date(2026, 6, 1)
    assert len(buckets) == 6


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    failures = 0
    for t in tests:
        try:
            t()
            print(f"PASS: {t.__name__}")
        except AssertionError as e:
            failures += 1
            print(f"FAIL: {t.__name__}: {e}")
    if failures:
        print(f"\n{failures} test(s) failed")
        sys.exit(1)
    print(f"\nAll {len(tests)} tests passed")
