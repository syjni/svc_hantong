import re
from datetime import date

from app.dialog.korean import DIGIT_SOUNDS, with_particle
from app.dialog.slots import Slots

FURTHER_HELP = "더 도와드릴 일 있으세요?"
ASK_FURTHER_HELP = "어떤 걸 도와드릴까요?"
BUTTON_CONFIRMATION = "맞으면 1번, 아니면 2번을 눌러 주세요."
NOTICE_INTRO = "공지를 읽어 드릴게요."
RECEIPT_INTRO = "접수됐어요."
URGENT_HANDOFF_RECORDED = "관리사무소에 긴급 확인 요청을 남겼어요."
URGENT_AGENT_HANDOFF_RECORDED = "상담원에게 긴급 확인 요청을 남겼어요."

REPORTED_ENDINGS = (
    ("샙니다", "샌다고"),
    ("새요", "샌다고"),
    ("떨어져요", "떨어진다고"),
    ("가요", "간다고"),
    ("돼요", "된다고"),
    ("나와요", "나온다고"),
    ("열려요", "열린다고"),
    ("닫혀요", "닫힌다고"),
    ("켜져요", "켜진다고"),
    ("꺼져요", "꺼진다고"),
    ("있어요", "있다고"),
    ("없어요", "없다고"),
    ("났어요", "났다고"),
    ("갔어요", "갔다고"),
    ("했어요", "했다고"),
    ("됐어요", "됐다고"),
)


def _reported_symptom(symptom: str) -> str:
    for ending, reported in REPORTED_ENDINGS:
        if symptom.endswith(ending):
            return symptom.removesuffix(ending) + reported
    quoted = with_particle(f"‘{symptom}’", "이라고", "라고")
    return f"{quoted} 표현하신 증상이 있다고"


def readback_opening(location: str, since: str, symptom: str) -> str:
    if not since.endswith("부터"):
        since += "부터"
    symptom = symptom.rstrip(" .!?。？！")
    return f"{location}에서 {since} {_reported_symptom(symptom)} 하셨어요."


def readback(slots: Slots) -> str:
    first = readback_opening(slots.location or "", slots.started_at_raw or "", slots.symptom or "")

    severity = slots.severity or ""
    hazard = {
        "있음": f"근처에 {with_particle('전등이나 콘센트', '이', '가')} 있다고 하셨어요.",
        "없음": "근처에 전등이나 콘센트는 없다고 하셨어요.",
        "모르겠다": "전등이나 콘센트가 가까운지는 잘 모르겠다고 하셨어요.",
    }.get(slots.hazard_nearby, "")
    if slots.defect_type == "누수" and severity in {"가끔", "계속"}:
        details = f"{severity} 그렇고, {hazard}" if hazard else f"{severity} 그런다고 하셨어요."
    elif slots.defect_type == "누수" and severity.endswith("방울씩"):
        details = f"{severity} 떨어지고, {hazard}" if hazard else f"{severity} 떨어진다고 하셨어요."
    else:
        degree = with_particle("정도", "을", "를")
        quoted = with_particle(f"‘{severity}’", "이라고", "라고")
        details = f"{degree} {quoted} 말씀하셨어요."
        if hazard:
            details += f" {hazard}"
    return f"{first} {details} 맞으세요?"


def ticket_serial(ticket_no: str) -> str | None:
    serial = ticket_no.rsplit("-", 1)[-1]
    return (serial.lstrip("0") or "0") if re.fullmatch(r"[0-9]+", serial) else None


def receipt_confirmation(ticket_no: str, due_date: date, *, sms: bool = True) -> str:
    if serial := ticket_serial(ticket_no):
        spoken = ", ".join(DIGIT_SOUNDS[int(digit)] for digit in serial)
        number = f"{spoken}, {with_particle('번', '이에요', '예요')}."
        receipt = f"접수번호는 {number} 다시 한 번, {number}"
    else:
        receipt = "접수번호는 담당자가 확인해 드릴게요."
    deadline = with_particle(f"{due_date.month}월 {due_date.day}일", "이에요", "예요")
    sms_notice = " 문자로도 보내 드릴게요." if sms else ""
    return (
        f"{RECEIPT_INTRO} {receipt}{sms_notice} "
        "담당자가 확인해서 방문 일정을 알려 드릴게요. "
        f"하자보수 처리 기한은 {deadline}. {FURTHER_HELP}"
    )
