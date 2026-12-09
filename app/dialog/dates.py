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
    "엊그제": 2,
    "하루 전": 1,
    "이틀 전": 2,
    "사흘 전": 3,
    "나흘 전": 4,
    "닷새 전": 5,
    "엿새 전": 6,
    "일주일 전": 7,
    "열흘 전": 10,
    "보름 전": 15,
}
DAY_PART = re.compile(r"아침|오전|낮|점심|오후|저녁|밤|새벽")
WEEKDAY = "월화수목금토일"
NATIVE_DURATION = r"하루|이틀|사흘|나흘|닷새|엿새|일주일|열흘|보름|사나흘|이삼일"
DURATION = (
    rf"(?:{NATIVE_DURATION}|(?:이삼|서너|한두|두세|한|두|세|네|\d{{1,4}}|[일이삼사오육칠팔구십]+)"
    r"\s*(?:일|주(?:일)?|달|개월))(?:\s*(?:쯤|정도|가량))?"
)
ONSET = re.compile(
    r"(?:아들 왔다 간 다음 날|요\s*며칠|며칠\s*전|(?:지난주|저번\s*주)(?:\s*(?:[월화수목금토일]요일|초|말|쯤))?|"
    r"지난달(?:\s*(?:초|중순|말)(?:쯤)?)?|지난\s*[월화수목금토일]요일|"
    rf"(?:그저께|엊그제|그제|어제|오늘)(?:\s*(?:{DAY_PART.pattern}))?|"
    rf"(?:약\s*|한\s+)?(?:{DURATION})(?:\s*전(?:쯤|가량)?|(?=\s*(?:됐|되었|부터|[.!?。？！…]*$)))|"
    r"\d{4}-\d{2}-\d{2}|"
    + MONTH_DAY.pattern
    + r")(?:\s*부터)?"
)


def started_date(expression: str | None, reference: date) -> tuple[date | None, bool]:
    if not expression:
        return None, False
    value = expression.strip().removesuffix("요").removesuffix("부터").strip()
    if part := re.fullmatch(rf"(그저께|엊그제|그제|어제|오늘)\s*(?:{DAY_PART.pattern})", value):
        return reference - timedelta(days=RELATIVE_DAYS[part[1]]), False
    if weekday := re.fullmatch(rf"(지난주|저번\s*주|지난)\s*([{WEEKDAY}])요일", value):
        offset = (reference.weekday() - WEEKDAY.index(weekday[2])) % 7
        if weekday[1] != "지난":
            offset = reference.weekday() + 7 - WEEKDAY.index(weekday[2])
        return reference - timedelta(days=offset or 7), False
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
    plain = re.sub(r"쯤|가량|정도", "", value).strip()
    if plain.removeprefix("한 ").strip() in RELATIVE_DAYS and plain.removeprefix("한 ").strip().endswith(" 전"):
        days = RELATIVE_DAYS[plain.removeprefix("한 ").strip()]
        return reference - timedelta(days=days), plain != value or value.startswith("한 ")
    if match := re.fullmatch(r"(?:약\s*|한\s*)?([0-9]{1,4})\s*일\s*전", value):
        days = int(match[1])
        if days < reference.toordinal():
            return reference - timedelta(days=days), value.startswith(("약", "한"))
    if match := re.fullmatch(r"한\s*(사나흘|이삼일)(?:\s*전)?", value):
        days = {"사나흘": 3, "이삼일": 2}[match[1]]
        if days < reference.toordinal():
            return reference - timedelta(days=days), True
    return None, False
