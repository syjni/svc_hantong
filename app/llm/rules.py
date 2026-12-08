import re

from app.dialog.dates import RELATIVE_DAYS
from app.dialog.slots import Slots
from app.llm.contracts import ConfirmOutput, DialogState, IntakeOutput, IntentOutput, RecentTurns

LOCATIONS = re.compile(
    r"(화장실|욕실|주방|부엌|베란다|거실|안방|작은방|현관|복도|방(?![울문법향금]))"
    r"(?:\s*(천장|창틀|창문|바닥|벽|싱크대|세면대|수도꼭지))?"
)
TIME = re.compile(
    r"(아들 왔다 간 다음 날|지난주쯤|지난주|한 사나흘(?: 전)?|한 이삼일(?: 전)?|"
    r"\d{4}-\d{2}-\d{2}|(?:약\s*|한\s*)?\d{1,4}\s*일\s*전|"
    + "|".join(RELATIVE_DAYS)
    + r")(?:부터)?"
)
SEVERITY = re.compile(r"가끔[ ,]*한 방울씩|한 방울씩|두 방울씩|가끔|계속|조금씩|조금|많이|줄줄|콸콸")
PROBLEMS = (
    ("누수", re.compile(r"물이?\s*(?:새|샙|떨어|흘러)|누수")),
    ("균열", re.compile(r"금이?\s*(?:갔|가요|가 있어)|균열")),
    ("결로", re.compile(r"결로|물방울이 맺")),
    ("들뜸·탈락", re.compile(r"들떴|떨어졌|들뜸|탈락")),
    ("오염·변색", re.compile(r"변색|곰팡이|얼룩")),
    ("기능 불량", re.compile(r"고장|안\s*(?:돼|켜져|꺼져|닫혀|열려|나와|붙)|전기가 나갔")),
)


def extract_slots(text: str, current: Slots) -> Slots:
    correction = re.split(r"말고|아니라", text, maxsplit=1)
    text = correction[-1]
    values = {}
    if match := LOCATIONS.search(text):
        values["location"] = " ".join(part for part in match.groups() if part)
    if match := TIME.search(text):
        values["started_at_raw"] = match[0]
    if match := SEVERITY.search(text):
        values["severity"] = match[0]
    if not current.symptom or len(correction) > 1:
        for defect_type, expression in PROBLEMS:
            if expression.search(text):
                values["defect_type"] = defect_type
                if defect_type == "누수":
                    values["symptom"] = "물이 새요" if re.search(r"새|샙|누수", text) else "물이 떨어져요"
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

        if extracted.model_dump(exclude_none=True):
            return ConfirmOutput(answer="corrected", corrected_slots=extracted).model_dump_json()
        return ConfirmOutput(answer="unclear", corrected_slots=Slots()).model_dump_json()
