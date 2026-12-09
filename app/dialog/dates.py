import re
from datetime import date, timedelta

from app.dialog.address import NUMBER, korean_number

MONTH_DAY = re.compile(
    rf"(?<![가-힣0-9])(?P<approx_prefix>(?:한|약)\s+)?(?:(?P<year>[0-9]{{4}})\s*년\s*)?"
    rf"(?P<month>[{NUMBER}]+(?:\s+[{NUMBER}]+)*)\s*월\s*"
    rf"(?P<day>[{NUMBER}]+(?:\s+[{NUMBER}]+)*)\s*일(?:\s*(?P<approx_suffix>쯤|경))?"
)

RELATIVE_DAYS = {
    "오늘": 0,
    "어제": 1,
    "그제": 2,
    "그저께": 2,
    "하루 전": 1,
    "이틀 전": 2,
    "사흘 전": 3,
    "나흘 전": 4,
    "닷새 전": 5,
    "엿새 전": 6,
    "일주일 전": 7,
    "열흘 전": 10,
}


def started_date(expression: str | None, reference: date) -> tuple[date | None, bool]:
    if not expression:
        return None, False
    value = expression.strip().removesuffix("부터").strip()
    try:
        return date.fromisoformat(value), False
    except ValueError:
        pass
    if match := MONTH_DAY.fullmatch(value):
        month, day = (korean_number(match[name]) for name in ("month", "day"))
        if month is None or day is None:
            return None, False
        if match["year"]:
            years = (int(match["year"]),)
        else:
            years = (reference.year, reference.year - 1)
        for year in years:
            try:
                onset = date(year, month, day)
            except ValueError:
                continue
            if onset <= reference or match["year"]:
                return onset, bool(match["approx_prefix"] or match["approx_suffix"])
        return None, False
    if value in RELATIVE_DAYS:
        return reference - timedelta(days=RELATIVE_DAYS[value]), False
    if match := re.fullmatch(r"(?:약\s*|한\s*)?([0-9]{1,4})\s*일\s*전", value):
        days = int(match[1])
        if days < reference.toordinal():
            return reference - timedelta(days=days), value.startswith(("약", "한"))
    if match := re.fullmatch(r"한\s*(사나흘|이삼일)(?:\s*전)?", value):
        days = {"사나흘": 3, "이삼일": 2}[match[1]]
        if days < reference.toordinal():
            return reference - timedelta(days=days), True
    return None, False
