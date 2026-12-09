import re

from app.dialog.dates import MONTH_DAY, RELATIVE_DAYS
from app.dialog.normalization import ROOMS, normalize_location, severity_from_text
from app.dialog.slots import Slots
from app.llm.contracts import ConfirmOutput, DialogState, IntakeOutput, IntentOutput, Output, RecentTurns

LOCATION_PART = (
    r"천장|창틀|창문|바닥|벽|싱크대(?:\s*배수구)?|세면대|수도꼭지|"
    r"수도|도어락|도어록|샤워기(?:\s*호스)?|문(?:짝)?(?!제|자|구)|위(?!치|험|층)|밑|아래"
)
LOCATIONS = re.compile(
    rf"({ROOMS}|방(?![울문법향금]))"
    rf"(?:\s*(?:그\s+)?({LOCATION_PART})(?:\s*(밑|아래))?)?"
)
LEAK_VARIANTS = re.compile(r"(?<![가-힣])(?:물이세요|무리\s*새요)(?![가-힣])")
CORRECTION = re.compile(r"말고|아니라")
NO_PREFIX = re.compile(r"^아니(?:요)?[,.\s]+")
TIME = re.compile(
    r"(아들 왔다 간 다음 날|지난주쯤|지난주|한 사나흘(?: 전)?|한 이삼일(?: 전)?|"
    r"\d{4}-\d{2}-\d{2}|(?:약\s*|한\s*)?\d{1,4}\s*일\s*전|"
    + "|".join((MONTH_DAY.pattern, *RELATIVE_DAYS))
    + r")(?:부터)?"
)
SEVERITY = re.compile(r"두 방울씩|조금씩|조금|많이|콸콸")
NOISE = re.compile(r"소리(?:가|는)?\s*(?:나|났|남|들리)|소음")
LEAK_REPORT = re.compile(r"물이?\s*(?:새|샙|떨어|흘러)|누수|(?:질질|줄줄)\s*(?:새|샌|샘)")
PROBLEMS = (
    ("누수", LEAK_REPORT),
    ("균열", re.compile(r"금이?\s*(?:갔|가요|가 있어)|균열")),
    ("결로", re.compile(r"결로|물방울이 맺")),
    ("들뜸·탈락", re.compile(r"들떴|떨어졌|들뜸|탈락")),
    ("오염·변색", re.compile(r"변색|곰팡이|얼룩")),
    ("기능 불량", re.compile(r"고장|안\s*(?:돼|켜져|꺼져|닫혀|열려|나와|붙)|전기가 나갔")),
    ("기타", NOISE),
)


def normalize_leak_transcript(text: str) -> str:
    return LEAK_VARIANTS.sub("물이 새요", text)


def _location(match: re.Match[str]) -> str:
    return normalize_location(" ".join(part for part in match.groups() if part))


def _corrected_location(utterance: str, current: Slots) -> str | None:
    clauses = CORRECTION.split(utterance.strip())
    target = clauses[-1].lstrip(" ,")
    prefix = NO_PREFIX.match(target)
    if prefix:
        target = target[prefix.end():]
    location = LOCATIONS.match(target)
    if not location:
        return None
    name = _location(location)
    tail = target[location.end():].rstrip(" .!?。？！")
    if re.search(r"인지|는지|모르|아니(?:에요|고)|않", tail):
        return None
    if len(clauses) > 1 or prefix:
        if not tail or not re.match(r"[가-힣]", tail) or re.match(r"이에요|에요|예요|입니다|이고|이요|요|에서|에|으로|로", tail):
            return name
    repeated = re.match(r"(?:이에요|에요|예요|입니다|이요|요)[,.\s]+", tail)
    if repeated and (again := LOCATIONS.fullmatch(tail[repeated.end():])) and _location(again) == name:
        return name
    if current.defect_type == "누수" and current.location != name and re.fullmatch(r"에서\s+물이\s+새요", tail):
        return name
    return None


def extract_slots(text: str, current: Slots) -> Slots:
    correction = CORRECTION.split(text, maxsplit=1)
    text = correction[-1]
    values = {}
    if match := LOCATIONS.search(text):
        values["location"] = _location(match)
    if match := TIME.search(text):
        values["started_at_raw"] = match[0]
    if severity := severity_from_text(text):
        values["severity"] = severity
    elif match := SEVERITY.search(text):
        values["severity"] = match[0]
    if not current.symptom or len(correction) > 1:
        for defect_type, expression in PROBLEMS:
            if expression.search(text):
                values["defect_type"] = defect_type
                if defect_type == "누수":
                    values["symptom"] = "물이 새요" if re.search(r"새|샌|샘|샙|누수", text) else "물이 떨어져요"
                elif expression is NOISE:
                    values["symptom"] = "소리 남"
                else:
                    values["symptom"] = text.strip(" .!?")
                break
    electrical = re.search(r"전등|콘센트|전기|누전", text)
    if electrical or current.missing_fields()[:1] == ["hazard_nearby"]:
        reply = text[electrical.start():] if electrical else text
        if re.search(r"모르|몰라|확인하기 어려", reply):
            values["hazard_nearby"] = "모르겠다"
        elif re.search(r"없|안\s*닿", reply):
            values["hazard_nearby"] = "없음"
        elif re.search(r"있|닿아", reply):
            values["hazard_nearby"] = "있음"
    return Slots.model_validate(values)


class RuleAdapter:
    def interpret(
        self, state: DialogState, utterance: str, slots: Slots, recent_turns: RecentTurns,
    ) -> str:
        extracted = extract_slots(utterance, slots)
        if state == DialogState.INTENT:
            if extracted.symptom or re.search(r"접수|불편|하자|이상해", utterance):
                intent = "as_report"
            elif re.search(r"상담원|담당자.*연결", utterance):
                intent = "agent"
            else:
                intent = "other"
            return IntentOutput(intent=intent, slots=extracted, unclear=not extracted.symptom).model_dump_json()
        if state == DialogState.AS_INTAKE:
            return IntakeOutput(slots=extracted, next_question=None).model_dump_json()

        if location := _corrected_location(utterance, slots):
            extracted = extracted.merge(Slots(location=location))
        if extracted.model_dump(exclude_none=True):
            return ConfirmOutput(answer="corrected", corrected_slots=extracted).model_dump_json()
        return ConfirmOutput(answer="unclear", corrected_slots=Slots()).model_dump_json()


def sufficient(result: Output, utterance: str, question: str | None, current: Slots) -> bool:
    if isinstance(result, IntentOutput):
        ambiguous = re.search(r"인지|는지|아니|않|모르", utterance)
        unclear_location = not result.slots.location and re.search(LOCATION_PART, utterance)
        return result.intent == "as_report" and not result.unclear and not ambiguous and not unclear_location
    if isinstance(result, IntakeOutput):
        field = "started_at_raw" if question == "started_at" else question
        return field is not None and getattr(result.slots, field) is not None
    return isinstance(result, ConfirmOutput) and result.answer == "corrected" and bool(
        _corrected_location(utterance, current) or (not result.corrected_slots.location and CORRECTION.search(utterance))
    )
