from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")


def due_date(received: date | datetime) -> date:
    """Return the demo deadline, 15 calendar days after receipt in Korea."""
    if isinstance(received, datetime):
        if received.utcoffset() is None:
            raise ValueError("received datetime must include a timezone")
        received = received.astimezone(KST).date()
    return received + timedelta(days=15)
