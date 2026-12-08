from datetime import date, datetime
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.actions.deadline import KST

STAFF_DIRECTORY = Path(__file__).parent
templates = Jinja2Templates(directory=STAFF_DIRECTORY / "templates")

STATUSES = {
    "NEEDS_INFO": "확인 필요",
    "RECEIVED": "접수",
    "SCHEDULED": "방문 예정",
    "DONE": "처리 완료",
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


def local_time(value: datetime | None, format_: str = "%Y.%m.%d %H:%M") -> str:
    return value.astimezone(KST).strftime(format_) if value is not None else ""


def deadline_label(due: date, today: date) -> tuple[str, str]:
    days = (due - today).days
    if days < 0:
        return f"{-days}일 지남", "overdue"
    if days == 0:
        return "오늘", "near"
    return f"D-{days}", "near" if days <= 3 else "normal"


templates.env.filters["local_time"] = local_time
templates.env.globals.update(statuses=STATUSES, hazards=HAZARDS, slot_names=SLOT_NAMES)


def render(request: Request, name: str, *, status: int = 200, **context):
    return templates.TemplateResponse(
        request=request, name=name, context=context, status_code=status,
        headers={"Cache-Control": "no-store"},
    )
