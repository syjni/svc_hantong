import re
from datetime import datetime
from typing import Literal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.actions.deadline import korean_datetime
from app.db.models import Household, Notice, Ticket
from app.dialog.templates import NOTICE_INTRO
from app.llm.rules import LOCATIONS, PROBLEMS

LookupKind = Literal["status", "notice", "recent"]
TransferTarget = Literal["office", "agent"]
STATUS_QUERY = re.compile(
    r"언제\s*(?:오|와|방문|오는|오시)|방문\s*(?:일정|예정|시간|날짜)|"
    r"진행\s*(?:상황|상태|조회)|처리\s*상태|"
    r"(?:접수|처리)\s*(?:됐|되었|된|한\s*(?:건|내용|내역)|상황|현황|내역|여부|조회)|"
    r"어떻게\s*(?:됐|되었)|접수\s*건.*(?:확인|조회)"
)
NOTICE_QUERY = re.compile(r"공지|안내문|단수|정전|소독|방역|(?:승강기|엘리베이터|주차장|청소|공사)\s*(?:점검|일정|안내)")
RECENT_REFERENCE = re.compile(r"(?<![가-힣])또(?![가-힣])|저번에|지난번|전에\s*그거")
NOTICE_TOPICS = {
    "승강기": ("승강기", "엘리베이터"), "단수": ("단수", "물 끊"), "정전": ("정전",),
    "소독": ("소독", "방역"), "주차장": ("주차장",), "청소": ("청소",), "공사": ("공사",), "행사": ("행사",),
}


def lookup_kind(text: str) -> LookupKind | None:
    if NOTICE_QUERY.search(text):
        return "notice"
    if STATUS_QUERY.search(text):
        return "status"
    return None


def find_household_by_number(db: Session, number: str) -> Household | None:
    if not re.fullmatch(r"\+?[0-9() .-]+", number):
        return None
    digits = re.sub(r"\D", "", number)
    if digits.startswith("82"):
        digits = "0" + digits[2:]
    if not digits.startswith("0") or len(digits) not in (9, 10, 11):
        return None
    forms = (digits, "82" + digits[1:])
    matches = db.scalars(select(Household).where(or_(
        func.regexp_replace(Household.mobile_phone, "[^0-9]", "", "g").in_(forms),
        func.regexp_replace(Household.home_phone, "[^0-9]", "", "g").in_(forms),
    )).limit(2)).all()
    return matches[0] if len(matches) == 1 else None


def find_tickets(db: Session, household_id: int) -> list[Ticket]:
    return list(db.scalars(
        select(Ticket).where(Ticket.household_id == household_id)
        .order_by((Ticket.status == "DONE"), Ticket.received_at.desc().nulls_last(), Ticket.id.desc())
    ))


def latest_ticket(db: Session, household_id: int) -> Ticket | None:
    return db.scalar(select(Ticket).where(Ticket.household_id == household_id).order_by(
        Ticket.received_at.desc().nulls_last(), Ticket.id.desc(),
    ).limit(1))


def ticket_title(ticket: Ticket) -> str:
    return " ".join(part for part in (ticket.location, ticket.defect_type) if part) or "이 접수"


def requested_ticket(tickets: list[Ticket], text: str) -> Ticket | None:
    location_match = LOCATIONS.search(text)
    location = location_match[1] if location_match else None
    if location in ("부엌", "주방"):
        places = ("부엌", "주방")
    elif location in ("욕실", "화장실"):
        places = ("욕실", "화장실")
    else:
        places = (location,) if location else ()
    defect = next((kind for kind, expression in PROBLEMS if expression.search(text)), None)
    return next((
        ticket for ticket in tickets
        if (not places or any(place in (ticket.location or "") for place in places))
        and (defect is None or ticket.defect_type == defect)
    ), None)


def notice_topic(text: str) -> str | None:
    return next((topic for topic, terms in NOTICE_TOPICS.items() if any(term in text for term in terms)), None)


def latest_notice(db: Session, complex_id: int, building: str, topic: str | None, now: datetime) -> Notice | None:
    query = select(Notice).where(
        Notice.complex_id == complex_id, Notice.is_active.is_(True),
        or_(Notice.building == building, Notice.building.is_(None)),
        or_(Notice.ends_at.is_(None), Notice.ends_at > now),
    )
    if topic:
        query = query.where(Notice.topic == topic)
    return db.scalar(query.order_by(
        (Notice.building == building).desc().nulls_last(),
        Notice.updated_at.desc().nulls_last(), Notice.created_at.desc().nulls_last(), Notice.id.desc(),
    ).limit(1))


def ticket_reply(ticket: Ticket | None) -> tuple[str, TransferTarget | None]:
    if ticket is None:
        return "말씀하신 접수를 찾지 못했어요. 관리사무소로 연결해 드릴까요?", "office"
    title = ticket_title(ticket)
    if ticket.status == "SCHEDULED":
        if ticket.visit_at is not None:
            return f"{title} 건은 {korean_datetime(ticket.visit_at)}에 방문 예정이에요.", None
        return f"{title} 건은 방문 시각을 확인해야 해요. 관리사무소로 연결해 드릴까요?", "office"
    if ticket.status == "NEEDS_INFO":
        return f"{title} 건은 담당자가 몇 가지 더 확인해야 해요. 지금 상담원께 연결해 드릴까요?", "agent"
    if ticket.status == "DONE":
        when = f"{korean_datetime(ticket.updated_at, include_time=False)}에 " if ticket.updated_at else ""
        return f"{title} 건은 {when}처리가 끝났어요. 아직 불편하시면 다시 접수할게요.", None
    return f"{title} 건은 접수됐고 담당자가 확인 중이에요. 일정이 정해지면 문자 드릴게요.", None


def notice_reply(
    notice: Notice | None, now: datetime, stale_hours: int, *, topic: str | None,
) -> tuple[str, TransferTarget | None]:
    if notice is None:
        missing = f"{topic} 관련 공지는 아직 없어요." if topic else "아직 올라온 공지가 없어요."
        return f"{missing} 관리사무소로 연결해 드릴까요?", "office"
    updated = notice.updated_at or notice.created_at
    message = f"{NOTICE_INTRO} {notice.body.strip()}"
    if not message.endswith((".", "!", "?", "。", "！", "？")):
        message += "."
    if notice.starts_at is not None:
        message += f" {korean_datetime(notice.starts_at)}에 시작해요."
    if notice.ends_at is not None:
        message += f" {korean_datetime(notice.ends_at)}까지 진행해요."
    if updated is None:
        return f"{message} 공지가 올라온 시각은 확인할 수 없어요. 관리사무소로 연결해 드릴까요?", "office"
    message = f"{message} {korean_datetime(updated)}에 올라온 공지예요."
    age = now - updated
    if age.total_seconds() > stale_hours * 3600:
        elapsed = f"{age.days}일" if age.days else f"{int(age.total_seconds() // 3600)}시간"
        return f"마지막 공지가 {elapsed} 전이라 지금과 다를 수 있어요. {message} 관리사무소로 연결해 드릴까요?", "office"
    return message, None
