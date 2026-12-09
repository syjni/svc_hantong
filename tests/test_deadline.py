from datetime import UTC, date, datetime

import pytest

from app.actions.deadline import due_date


def test_deadline_uses_calendar_days_across_month_end_and_weekends():
    assert due_date(date(2026, 1, 30)) == date(2026, 2, 14)


def test_deadline_uses_kst_receipt_date():
    assert due_date(datetime(2026, 12, 8, 14, 59, tzinfo=UTC)) == date(2026, 12, 23)
    assert due_date(datetime(2026, 12, 8, 15, 0, tzinfo=UTC)) == date(2026, 12, 24)


def test_deadline_requires_a_timezone_for_datetimes():
    with pytest.raises(ValueError, match="timezone"):
        due_date(datetime(2026, 12, 8, 15, 0))
