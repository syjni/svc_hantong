"""Compare A/S evidence without treating missing detail as a paraphrase."""

import re
from datetime import date
from typing import Literal

from app.dialog.dates import DAY_PART, started_date
from app.dialog.normalization import normalize_location
from app.voice.stt_csv import compact

CORE_FIELDS = ("location", "symptom", "started_at_raw", "severity")
Verdict = Literal["exact", "equivalent", "partial", "missing", "different"]
MATCHED = {"exact", "equivalent"}

NOUNS = {
    "부엌": "주방", "욕실": "화장실", "텔레비전": "TV", "티비": "TV",
    "도어록": "도어락", "번호키": "도어락", "수도꼭지": "수전",
    "싱크대수도": "싱크대수전", "문짝": "문", "밑": "아래",
}
PHRASES = (
    (r"손으로(?:쓸면|닦으면|만지면)|수건으로(?=닦아도)", ""),
    (r"(?:고여(?:있|요)?|고였(?:어요)?|고임)", "고임"),
    (r"(?:물이?조금씩)(?:샘|새요|나와요)", "물이조금씩샘"),
    (r"(?:물이?)(?:새요|샙니다|샌다|샘)|누수", "물이샘"),
    (r"떨어져(?:요)?|떨어졌(?:어요|어)?|떨어짐", "떨어짐"),
    (r"젖어(?:요)?|젖었(?:어요|어)?|젖음", "젖음"),
    (r"금(?:이)?(?:갔어요|가있어요|가있음|가있다|감)", "금이감"),
    (r"같아요|같아$|같음", "같음"),
    (r"맺혀서|맺혀|맺힘", "맺힘"),
    (r"(?:흐르(?:다|고)|흘러요|흘러$|흐름)", "흐름"),
    (r"비가오면", "비오면"),
    (r"흘러내려(?:요)?|흘러내림", "흘러내림"),
    (r"벌어졌(?:어요|어)?|벌어짐", "벌어짐"),
    (r"빠졌(?:어요|어)?|빠짐", "빠짐"),
    (r"누렇게변했(?:어요|어)?|누렇게변함", "누렇게변함"),
    (r"덜렁덜렁|덜렁거려요|덜렁거림|덜렁해요", "덜렁"),
    (r"들떴(?:어요|어)?|들뜸", "들뜸"),
    (r"(?:피었|폈)(?:어요|습니다)?|핌", "핌"),
    (r"번졌(?:어요|어)?|번짐", "번짐"),
    (r"(?:얼룩이)졌(?:어요|어)?", "얼룩이짐"),
    (r"깊어요|깊어$|깊음", "깊음"),
    (r"커요|큼", "큼"),
    (r"안잠겨(?:요)?|안잠김", "안잠김"),
    (r"잠기지않(?:아요|음)", "안잠김"),
    (r"안열려(?:요)?|안열림", "안열림"),
    (r"잘안돼(?:요)?|잘안됨", "잘안됨"),
    (r"눌리지않(?:아요)?|안눌려(?:요)?|안눌림", "안눌림"),
    (r"없어요|없어$|없음", "없음"),
    (r"안나(?:요|다|고|는)|안남", "안남"),
    (r"나고|나요|남", "남"),
    (r"나와요|나옴", "나옴"),
    (r"묻어나요|묻어남", "묻어남"),
    (r"일어나있어(?:요)?|일어나있음", "일어나있음"),
)


def _text(value: str) -> str:
    value = re.sub(r"[…,.!?。？！\"'‘’“”]", "", value)
    value = re.sub(r"^(?:(?:네|예|어|아|저기|그게|그)\s+)+", "", value.strip())
    return compact(value)


def _location(value: str) -> str:
    value = _text(normalize_location(value))
    for source, target in NOUNS.items():
        value = value.replace(source, target)
    return re.sub(r"(?:쪽|측|부근)$", "", value)


def _onset(value: str, reference: date) -> tuple:
    value = re.sub(r"(?:부터)?(?:예요|이에요|요)$", "", _text(value)).removesuffix("부터")
    part = DAY_PART.search(value)
    period = {"오전": "아침", "점심": "점심"}.get(part[0], part[0]) if part else None
    # Keep approximation as evidence. A date alone cannot prove a time of day.
    approximate = bool(re.search(r"(?:^한|^약|쯤|가량|정도|됐나$)", value))
    clean = re.sub(r"(?:됐어요|됐어|됐나|되었어요)$", "", value)
    dur = re.fullmatch(r"(?:한|약)?(.+?(?:일주일|하루|이틀|사흘|나흘|닷새|엿새|열흘|보름|[일주달])|"
                       r"일주일|하루|이틀|사흘|나흘|닷새|엿새|열흘|보름)(?:쯤|가량|정도)?(?:전(?:쯤|가량)?)?", clean)
    if dur:
        clean = f"{dur[1]} 전"
    pretty = re.sub(r"^(지난주|저번주|지난)(?=[월화수목금토일]요일)", r"\1 ", clean)
    if part:
        pretty = pretty.replace(part[0], "")
    parsed, parser_approx = started_date(pretty, reference)
    return (parsed or clean, period, approximate or parser_approx)


def _observations(value: str) -> str:
    value = _text(value)
    for source, target in NOUNS.items():
        value = value.replace(source, target)
    for pattern, replacement in PHRASES:
        value = re.sub(pattern, replacement, value)
    return value


def assess(
    field: str, actual: str | None, expected: str | None, reference: date, *,
    location: str | None = None, symptom: str | None = None,
) -> Verdict:
    if not actual:
        return "exact" if not expected else "missing"
    if not expected:
        return "different"
    if compact(actual) == compact(expected):
        return "exact"
    if field == "location":
        got, want = _location(actual), _location(expected)
    elif field == "started_at_raw":
        got, want = _onset(actual, reference), _onset(expected, reference)
        if got == want:
            return "equivalent"
        if got[0] == want[0] and (got[1] is None or want[1] is None):
            if got[1:] != want[1:]:
                return "partial"
        return "different"
    else:
        got, want = _observations(actual), _observations(expected)
        if field == "symptom" and location:
            place = re.escape(_observations(location))
            got, want = (re.sub(rf"^{place}(?:에서|에|이|가|은|는)", "", value) for value in (got, want))
        if field == "severity" and symptom:
            restated = re.escape(_observations(symptom))
            got, want = (re.sub(rf"(?:에서|에|로)?{restated}$", "", value) or value for value in (got, want))
    if got and got == want:
        return "equivalent"
    if min(len(got), len(want)) >= 2 and (got in want or want in got):
        return "partial"
    return "different"
