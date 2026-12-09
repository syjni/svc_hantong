from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
WEEKDAYS = "월화수목금토일"


def due_date(received: date | datetime) -> date:
    """Return the demo deadline, 15 calendar days after receipt in Korea."""
    if isinstance(received, datetime):
        if received.utcoffset() is None:
            raise ValueError("received datetime must include a timezone")
        received = received.astimezone(KST).date()
    return received + timedelta(days=15)


def korean_datetime(value: datetime, *, include_time: bool = True, weekday: bool = False) -> str:
    local = value.astimezone(KST)
    day = f"{local.month}월 {local.day}일"
    if weekday:
        day += f"({WEEKDAYS[local.weekday()]})"
    if not include_time:
        return day
    clock = f"{'오전' if local.hour < 12 else '오후'} {local.hour % 12 or 12}시"
    return f"{day} {clock}" + (f" {local.minute}분" if local.minute else "")
