import re

from app.dialog.dates import ONSET
from app.dialog.normalization import ROOMS, extraction_text, normalize_location, severity_from_text
from app.dialog.slots import Slots
from app.llm.contracts import ConfirmOutput, DialogState, IntakeOutput, IntentOutput, Output, RecentTurns

LOCATION_PART = (
    r"신발장(?:\s*안쪽)?(?:\s*(?:문짝?|벽))?|옷장(?:\s*문\s*안쪽)?|"
    r"장판(?:\s*끝쪽)?|(?:텔레비전|티비|TV)(?:\s*뒤\s*벽)?|"
    r"천장(?:\s*(?:가운데|전등|조명))?|창틀|창문(?:\s*(?:밑|아래)\s*바닥)?|바닥|벽(?:\s*타일)?|"
    r"싱크대(?:\s*(?:배수구|수도(?:꼭지)?|수전|문짝?|위\s*벽(?:\s*타일)?))?|"
    r"세면대|수도꼭지|수도|수전|현관문|도어락|도어록|번호키|인터폰|환풍[기구]|"
    r"가스레인지|레인지|후드|에어컨|콘센트|샤워기(?:\s*호스)?|"
    r"문(?:짝)?(?!제|자|구)(?:\s*안쪽)?|위(?!치|험|층)|밑|아래"
)
LOCATIONS = re.compile(
    rf"(?<![가-힣])({ROOMS}|방(?![울문법향금]))"
    rf"(?:\s*(?:그\s+)?(?:(?:들어와서\s+)?(?:왼쪽|오른쪽|동쪽|서쪽|남쪽|북쪽|침대\s*(?:머리|발)\s*쪽)\s+)?"
    rf"({LOCATION_PART})(?:\s*(밑|아래(?:쪽)?))?)?"
)
SEPARATE_LOCATION = re.compile(
    rf"(?P<room>{ROOMS})(?:이요|이고|이야|이에요|예요|입니다)\s+"
    rf"(?P<part>{LOCATION_PART})(?:\s*쪽)?(?:이에요|이요|이야|요)?[.!?。？！…]*$"
)
FIXTURE_LOCATION = re.compile(
    rf"(?P<place>{LOCATION_PART}(?:\s*(?:밑|아래)(?:쪽)?)?)(?:에서|이요|이에요|예요|이야|가요|는요|은요|요)?[.!?。？！…]*$"
)
FIXTURE_DESCRIPTION = re.compile(rf"^(?P<place>{LOCATION_PART})(?:에서|에서부터|이|가|은|는)\s+")
STRUCTURAL_PART = re.compile(r"(?:천장|벽|바닥)(?:\s*(?:쪽|가운데))?$")
LEAK_VARIANTS = re.compile(r"(?<![가-힣])(?:물이세요|무리\s*새요)(?![가-힣])")
CORRECTION = re.compile(r"말고|아니라")
NO_PREFIX = re.compile(r"^아니(?:요)?[,.\s]+")
SEVERITY = re.compile(r"두 방울씩|조금씩|조금|많이|콸콸")
NOISE = re.compile(r"소리(?:가|는)?\s*(?:나|났|남|들리)|소음")
LEAK_REPORT = re.compile(r"물이?\s*(?:새|샙|떨어|흘러)|누수|(?:질질|줄줄)\s*(?:새|샌|샘)")
STANDING_WATER = re.compile(r"물(?:이|은)?\s*고(?:여|였|임)")
CONDENSATION_REPORT = re.compile(r"결로|물(?:방울|기)?(?:이|가)?\s*맺(?:혀|히|힘)")
PROBLEMS = (
    ("누수", LEAK_REPORT),
    ("누수", STANDING_WATER),
    ("균열", re.compile(r"금이?\s*(?:갔|가요|가 있어|간\s*(?:곳|것|흔적))|균열")),
    ("결로", CONDENSATION_REPORT),
    ("들뜸·탈락", re.compile(r"들떴|들떠|떨어졌|들뜸|탈락|(?:손잡이|문짝|나사|경첩|부품)(?:이|가|은|는)?\s*빠졌")),
    ("오염·변색", re.compile(r"변색|곰팡이|얼룩")),
    ("기능 불량", re.compile(r"고장|안\s*(?:돼|켜져|꺼져|닫혀|열려|나와|붙)|전기가 나갔")),
    ("기타", NOISE),
)


def normalize_leak_transcript(text: str) -> str:
    return LEAK_VARIANTS.sub("물이 새요", text)


def _location(match: re.Match[str]) -> str:
    return normalize_location(re.sub(r"\s+그\s+", " ", match[0]))


def stated_location(utterance: str) -> str | None:
    text = extraction_text(utterance)
    if match := SEPARATE_LOCATION.fullmatch(text):
        return normalize_location(f"{match['room']} {match['part']}")
    if match := FIXTURE_LOCATION.fullmatch(text):
        return normalize_location(match["place"])
    if match := LOCATIONS.search(text):
        return _location(match)
    return None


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
            if len(clauses) > 1 and re.fullmatch(ROOMS, name):
                old_room = NO_PREFIX.sub("", extraction_text(clauses[-2]))
                old_place = current.location or ""
                if re.fullmatch(ROOMS, old_room) and old_place.startswith(f"{old_room} "):
                    part = old_place.removeprefix(f"{old_room} ")
                    if STRUCTURAL_PART.fullmatch(part):
                        return f"{name} {part}"
            return name
    repeated = re.match(r"(?:이에요|에요|예요|입니다|이요|요)[,.\s]+", tail)
    if repeated and (again := LOCATIONS.fullmatch(tail[repeated.end():])) and _location(again) == name:
        return name
    if current.defect_type == "누수" and current.location != name and re.fullmatch(r"에서\s+물이\s+새요", tail):
        return name
    return None


def extract_slots(text: str, current: Slots) -> Slots:
    correction = CORRECTION.split(text, maxsplit=1)
    text = extraction_text(correction[-1])
    values = {}
    if place := stated_location(text):
        values["location"] = place
    elif (fixture := FIXTURE_DESCRIPTION.match(text)) and (
        any(pattern.search(text) for _, pattern in PROBLEMS) or re.search(r"더러워|바래|들떠", text)
    ):
        values["location"] = normalize_location(fixture["place"])
    if match := ONSET.search(text):
        values["started_at_raw"] = match[0]
    if severity := severity_from_text(text):
        values["severity"] = severity
    elif match := SEVERITY.search(text):
        values["severity"] = match[0]
    if not current.symptom or len(correction) > 1:
        for defect_type, expression in PROBLEMS:
            if expression.search(text):
                values["defect_type"] = defect_type
                if expression is STANDING_WATER:
                    values["symptom"] = re.sub(r"고여(?:요)?$", "고임", text.strip(" .!?"))
                elif defect_type == "누수":
                    if re.search(r"똑똑|뚝뚝|비가? 오|흘러내|축축", text):
                        values["symptom"] = text.strip(" .!?")
                    else:
                        values["symptom"] = "물이 새요" if re.search(r"새|샌|샘|샙|누수", text) else "물이 떨어져요"
                elif expression is NOISE:
                    values["symptom"] = text.strip(" .!?") if re.search(r"소리만|바람|윙윙|딸깍|삐삐", text) else "소리 남"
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
