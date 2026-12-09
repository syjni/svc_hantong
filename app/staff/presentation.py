from datetime import date, datetime, timedelta
from functools import cache
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.actions.deadline import KST, korean_datetime
from app.db.models import Household, Ticket
from app.web_ui import SHARED_TEMPLATES
from seed import csv_data

STAFF_DIRECTORY = Path(__file__).parent
templates = Jinja2Templates(directory=[STAFF_DIRECTORY / "templates", SHARED_TEMPLATES])

STATUSES = {
    "NEEDS_INFO": "확인 필요",
    "RECEIVED": "접수",
    "SCHEDULED": "방문 예정",
    "DONE": "완료",
}
HAZARDS = {
    "gas_leak": "가스",
    "electric": "전기",
    "water_electric": "누수·전기",
    "fire_smoke": "화재",
}
SLOT_NAMES = {
    "location": "발생 위치",
    "symptom": "증상",
    "started_at": "시작 시점",
    "severity": "정도",
    "hazard_nearby": "가까운 전기 설비",
}
SMS_STATUSES = {
    "SIMULATED": "모의 발송", "ACCEPTED": "업체 접수", "SKIPPED": "문자 미발송",
    "FAILED": "발송 실패", "PENDING": "발송 대기", "SUBMITTING": "발송 요청 중",
    "UNCONFIRMED": "발송 결과 미확인",
}
TRANSFER_TARGETS = {"office": "관리사무소", "agent": "상담원"}
TRANSFER_RESULTS = {
    "completed": "연결됨", "no-answer": "무응답", "busy": "통화 중", "failed": "연결 실패",
}


def local_time(value: datetime | None, format_: str = "%Y.%m.%d %H:%M") -> str:
    return value.astimezone(KST).strftime(format_) if value is not None else ""


def deadline_label(due: date, today: date) -> tuple[str, str]:
    days = (due - today).days
    if days < 0:
        return f"{-days}일 지남", "overdue"
    if days == 0:
        return "오늘", "near"
    return f"D-{days}", "near" if days <= 3 else "normal"


def transfer_label(result: str | None, *, simulated: bool = False) -> str:
    label = TRANSFER_RESULTS.get(result, "연결 요청됨")
    return f"모의 · {label}" if simulated else label


def urgent_labels(
    received_at: datetime | None, now: datetime, transfer_result: str | None, *, simulated: bool = False,
) -> tuple[str, str]:
    elapsed = "접수 시각 미확인"
    if received_at is not None:
        minutes = max(0, (now - received_at) // timedelta(minutes=1))
        elapsed = f"접수 후 {minutes}분"
    return elapsed, transfer_label(transfer_result, simulated=simulated)


def hazard_utterance(summary: str | None) -> str | None:
    prefix = "위험 발화 "
    return next(
        (line.removeprefix(prefix).strip() for line in (summary or "").splitlines() if line.startswith(prefix)),
        None,
    )


@cache
def _demo_assignees() -> dict[tuple[str, str, str], str]:
    path = Path(csv_data.__file__).with_name("data") / "tickets.csv"
    return {
        (row.required("ticket_no"), row.required("building"), row.required("unit")): name
        for row in csv_data.read_csv(path, csv_data.KIT_FIELDS["tickets"])
        if (name := row.values.get("assignee", "").strip())
    }


def demo_assignee(ticket: Ticket, home: Household | None) -> str:
    if ticket.call_id is not None or home is None:
        return ""
    return _demo_assignees().get((ticket.ticket_no, home.building, home.unit), "")


templates.env.filters["local_time"] = local_time
templates.env.globals.update(
    statuses=STATUSES, hazards=HAZARDS, slot_names=SLOT_NAMES, sms_statuses=SMS_STATUSES, demo_assignee=demo_assignee,
    transfer_targets=TRANSFER_TARGETS,
)


def render(request: Request, name: str, *, status: int = 200, **context):
    context["today_label"] = korean_datetime(datetime.now(KST), include_time=False, weekday=True)
    return templates.TemplateResponse(
        request=request, name=name, context=context, status_code=status,
        headers={"Cache-Control": "no-store"},
    )
