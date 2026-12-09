import re
from datetime import date, datetime, time, timedelta

from app.actions.deadline import KST
from app.dialog.address import korean_number

DAY = re.compile(r"오늘|내일|글피|모레|\d{4}-\d{2}-\d{2}|\d{1,2}\s*월\s*\d{1,2}\s*일")
CLOCK = re.compile(
    r"(오전|오후|저녁|아침)?\s*(\d{1,2}|열\s+[한두]|[가-힣]+)\s*시(?!간)(?:\s*(반|\d{1,2})\s*분?)?"
)
PERIOD = re.compile(r"오전|오후|저녁|아침")
NATIVE_HOUR = dict(zip("한 두 세 네 다섯 여섯 일곱 여덟 아홉 열 열한 열두".split(), range(1, 13)))
DATE_LABEL = re.compile(r"^(?:(?:원하는|희망하는|방문할|예약할|방문)\s*)?(?:날짜|일정|방문일)(?:은|는|이|가|:)?\s*")
SPOKEN_MORAE = re.compile(
    r"^모래(?=\s*(?:(?:에|예요|이에요|입니다|요|로|로요)?[.!?。？！]*$|오전|오후|아침|저녁|\d+\s*시))"
)


def date_words(text: str) -> str:
    return SPOKEN_MORAE.sub("모레", DATE_LABEL.sub("", text.strip()))


def spoken_date(text: str, today: date) -> date | None:
    if not (match := DAY.search(date_words(text))):
        return None
    token = match[0]
    relative = {"오늘": 0, "내일": 1, "모레": 2, "글피": 3}
    if token in relative:
        return today + timedelta(days=relative[token])
    try:
        if "-" in token:
            return date.fromisoformat(token)
        month, day = (int(number) for number in re.findall(r"\d+", token))
        result = date(today.year, month, day)
        return result if result >= today else result.replace(year=result.year + 1)
    except ValueError:
        return None


def spoken_clock(text: str) -> tuple[int, int, str | None] | None:
    for match in CLOCK.finditer(text):
        period, spoken, minute = match.groups()
        hour = NATIVE_HOUR.get("".join(spoken.split()))
        if hour is None:
            hour = korean_number(spoken)
        if hour is None or not 0 <= hour < 24:
            continue
        minutes = 30 if minute == "반" else int(minute or 0)
        if minutes >= 60 or (period and not 1 <= hour <= 12):
            continue
        if period:
            hour = hour % 12 + (12 if period in {"오후", "저녁"} else 0)
        return hour, minutes, period
    return None


def meeting_time(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), KST)
