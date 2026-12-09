import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import case, func, select, text
from sqlalchemy.orm import Session

from app.actions.deadline import KST
from app.actions.handoff import CALLBACK_OUTCOMES, MOCK_PHONE_PREFIX
from app.actions.lookups import ticket_title
from app.actions.send_sms import queue_visit, send_queued_sms
from app.db.models import Call, CallTurn, Complex, Household, Notice, SMSLog, Ticket
from app.db.access import web_engine
from app.llm.contracts import DialogState
from app.staff.auth import csrf_token, redirect, require_csrf, require_staff
from app.staff.presentation import (
    HAZARDS, STATUSES, deadline_label, hazard_utterance, local_time, render, transfer_label, urgent_labels,
)
from app.web_ui import demo_complex_name

router = APIRouter(prefix="/staff", dependencies=[Depends(require_staff)])


def staff_db():
    with Session(web_engine("ht_staff")) as session:
        yield session


StaffDB = Annotated[Session, Depends(staff_db)]


CATEGORIES = {"leak": "누수", "electric": "전기", "gas": "가스", "other": "기타"}


def ticket_categories(ticket: Ticket) -> set[str]:
    categories = {key for key, label in CATEGORIES.items() if label in (ticket.defect_type or "")}
    if ticket.hazard_type == "gas_leak":
        categories.add("gas")
    if ticket.hazard_type in ("electric", "water_electric"):
        categories.add("electric")
    if ticket.hazard_type == "water_electric":
        categories.add("leak")
    return categories or {"other"}


@router.get("/tickets")
def list_tickets(request: Request, db: StaffDB, status: str = "", category: str = ""):
    if category and category not in CATEGORIES:
        raise HTTPException(422, "지원하는 접수 유형을 선택해 주세요.")
    if status and status not in STATUSES and status != "urgent":
        raise HTTPException(422, "지원하는 접수 상태를 선택해 주세요.")
    status_order = case({key: index for index, key in enumerate(STATUSES)}, value=Ticket.status, else_=len(STATUSES))
    first_statement = (
        select(CallTurn.text)
        .where(CallTurn.call_id == Ticket.call_id, CallTurn.speaker == "resident", func.trim(CallTurn.text) != "")
        .order_by(CallTurn.seq, CallTurn.id)
        .limit(1)
        .scalar_subquery()
    )
    query = (
        select(Ticket, Household, Call.transfer_result, Call.summary, Call.provider_call_id,
               case((Ticket.urgent, first_statement)))
        .outerjoin(Household, Ticket.household_id == Household.id)
        .outerjoin(Call, Ticket.call_id == Call.id)
        .order_by(Ticket.urgent.desc(), status_order, Ticket.due_date, Ticket.received_at, Ticket.id)
    )
    if status == "urgent":
        query = query.where(Ticket.urgent.is_(True))
    elif status:
        query = query.where(Ticket.status == status)
    now = datetime.now(KST)
    today = datetime.combine(now.date(), time.min, KST)
    total_count, urgent_count, today_count, near_count, *state_totals = db.execute(select(
        func.count(),
        func.count().filter(Ticket.urgent.is_(True)),
        func.count().filter(Ticket.received_at >= today, Ticket.received_at < today + timedelta(days=1)),
        func.count().filter(Ticket.urgent.is_(False), Ticket.status != "DONE",
                            Ticket.due_date.between(now.date(), now.date() + timedelta(days=3))),
        *(func.count().filter(Ticket.status == key) for key in STATUSES),
    ).select_from(Ticket)).one()
    rows = []
    for ticket, home, result, summary, provider_call_id, first_text in db.execute(query):
        if category and category not in ticket_categories(ticket):
            continue
        if ticket.urgent:
            timing = urgent_labels(ticket.received_at, now, result,
                                   simulated=(provider_call_id or "").startswith(MOCK_PHONE_PREFIX))
            urgent_summary = hazard_utterance(summary) or first_text or ticket.symptom or HAZARDS.get(ticket.hazard_type)
        else:
            timing = deadline_label(ticket.due_date, now.date())
            urgent_summary = None
        rows.append((ticket, home, timing, urgent_summary))
    visits = db.execute(
        select(Ticket, Household).outerjoin(Household, Ticket.household_id == Household.id)
        .where(Ticket.status == "SCHEDULED", Ticket.visit_at >= today, Ticket.visit_at < today + timedelta(days=1))
        .order_by(Ticket.visit_at, Ticket.id)
    ).all()
    notice_starts = db.scalars(
        select(Notice).join(Complex).where(
            Complex.kapt_code == "HANTONG-DEMO", Notice.is_active.is_(True),
            Notice.starts_at >= today, Notice.starts_at < today + timedelta(days=1),
        ).order_by(Notice.starts_at, Notice.id)
    )
    schedule = [(ticket.visit_at, ticket, home, None) for ticket, home in visits]
    schedule.extend((notice.starts_at, None, None, notice) for notice in notice_starts)
    schedule.sort(key=lambda entry: entry[0])
    # Include direct requests that did not create a ticket. Staff RLS limits the household join.
    handoff_query = (select(Call, Household, Ticket.id)
                     .join(Household, Call.household_id == Household.id)
                     .outerjoin(Ticket, Ticket.call_id == Call.id)
                     .where(Call.transfer_target.is_not(None)))
    handoffs = [(call, home, ticket_id, transfer_label(call.transfer_result,
                 simulated=(call.provider_call_id or "").startswith(MOCK_PHONE_PREFIX)),
                 call.transfer_result in CALLBACK_OUTCOMES) for call, home, ticket_id in db.execute(handoff_query)]
    unverified = db.execute(text(
        "SELECT id, started_at, transfer_target, transfer_result, summary FROM public.staff_unverified_handoff"
    )).mappings()
    handoffs.extend((row, None, None, transfer_label(row.transfer_result, simulated=True),
                     row.transfer_result in CALLBACK_OUTCOMES) for row in unverified)
    handoffs.sort(key=lambda row: (row[4], row[0].id), reverse=True)
    return render(
        request, "tickets.html", section="tickets", csrf=csrf_token(request), rows=rows,
        complex_name=demo_complex_name(db), selected_status=status, total_count=total_count, urgent_count=urgent_count,
        state_counts=dict(zip(STATUSES, state_totals, strict=True)), today_count=today_count,
        now=now, schedule=schedule, near_count=near_count, categories=CATEGORIES, category=category, handoffs=handoffs,
    )


def _ticket(db: Session, ticket_id: int, *, lock: bool = False) -> Ticket:
    ticket = db.get(Ticket, ticket_id, with_for_update=lock)
    if ticket is None:
        raise HTTPException(404, "접수 건을 찾을 수 없어요.")
    return ticket


def latest_inquiry(db: Session, ticket: Ticket) -> datetime | None:
    # Existing lookup replies only identify a case by household and spoken title.
    if not ticket.household_id or not ticket.received_at or not (ticket.location or ticket.defect_type):
        return None
    title = ticket_title(ticket)
    others = db.scalars(select(Ticket).where(
        Ticket.household_id == ticket.household_id, Ticket.id != ticket.id,
    ))
    if any(ticket_title(other) == title for other in others):
        return None
    return db.scalar(select(func.max(CallTurn.created_at)).join(Call).where(
        Call.household_id == ticket.household_id, CallTurn.state == "STATUS_LOOKUP",
        CallTurn.speaker == "hantong", CallTurn.created_at > ticket.received_at,
        CallTurn.text.startswith(f"{title} 건은 ", autoescape=True),
    ))


def _detail(
    request: Request, db: Session, ticket: Ticket, *, saved: bool = False, error: str = "",
    visit_date: str | None = None, visit_time: str | None = None,
):
    home = db.get(Household, ticket.household_id) if ticket.household_id is not None else None
    call = db.get(Call, ticket.call_id) if ticket.call_id is not None else None
    contact = next((number for number in (home.mobile_phone, home.home_phone)
                    if number and re.fullmatch(r"010-0000-[0-9]{4}", number)), None) if home else None
    urgency = urgent_labels(ticket.received_at, datetime.now(KST), call.transfer_result if call else None,
                            simulated=call is not None and (call.provider_call_id or "").startswith(MOCK_PHONE_PREFIX))
    messages = db.scalars(select(SMSLog).where(SMSLog.ticket_id == ticket.id).order_by(SMSLog.id)).all()
    turns = []
    if call is not None:
        turns = db.scalars(
            select(CallTurn).where(
                CallTurn.call_id == call.id, CallTurn.speaker.in_(("resident", "hantong")),
                CallTurn.text.is_not(None),
            )
            .order_by(CallTurn.seq, CallTurn.id)
        ).all()
    resident_turns = [turn for turn in turns if turn.speaker == "resident"]
    first_statement = next((turn.text for turn in resident_turns if turn.text.strip()), None)
    urgent_details = []
    if ticket.urgent:
        summary = call.summary if call else None
        urgent_details = [
            line for line in (summary or "").splitlines()
            if line and not line.startswith(("위험 표현 ", "위험 발화 ")) and line != "확인된 접수 항목 없음"
        ]
        risk_text = hazard_utterance(summary) or first_statement
        if risk_text:
            urgent_details.append(f"위험 발화 · {risk_text}")
    first_readback = next((turn.seq for turn in turns if turn.speaker == "hantong"
                           and turn.state == DialogState.AS_CONFIRM), None)
    corrections = [turn for turn in resident_turns if first_readback is not None
                   and turn.seq is not None and turn.seq > first_readback and turn.state == DialogState.AS_CONFIRM]
    return render(
        request, "ticket.html", section="tickets", csrf=csrf_token(request), ticket=ticket,
        home=home, call=call, turns=turns, contact=contact, urgency=urgency, messages=messages,
        complex_name=demo_complex_name(db), first_statement=first_statement, urgent_details=urgent_details,
        confirmation_turns=corrections, inquiry=latest_inquiry(db, ticket),
        saved=saved, error=error, status=422 if error else 200,
        visit_date=local_time(ticket.visit_at, "%Y-%m-%d") if visit_date is None else visit_date,
        visit_time=local_time(ticket.visit_at, "%H:%M") if visit_time is None else visit_time,
    )


@router.get("/tickets/{ticket_id}")
def ticket_detail(request: Request, db: StaffDB, ticket_id: int, saved: bool = False):
    return _detail(request, db, _ticket(db, ticket_id), saved=saved)


@router.post("/tickets/{ticket_id}", dependencies=[Depends(require_csrf)])
@router.patch("/tickets/{ticket_id}", dependencies=[Depends(require_csrf)])
def save_visit(
    request: Request, db: StaffDB, ticket_id: int,
    visit_date: Annotated[str, Form()] = "", visit_time: Annotated[str, Form()] = "",
):
    ticket = _ticket(db, ticket_id, lock=True)
    if ticket.status == "DONE":
        return _detail(request, db, ticket, error="처리 완료된 접수는 방문 일정을 바꿀 수 없어요.")

    try:
        day = date.fromisoformat(visit_date)
        clock = time.fromisoformat(visit_time)
        if clock.tzinfo is not None:
            raise ValueError
        visit = datetime.combine(day, clock, KST)
    except ValueError:
        return _detail(
            request, db, ticket, error="방문 날짜와 시간을 모두 입력해 주세요.",
            visit_date=visit_date, visit_time=visit_time,
        )

    changed = ticket.visit_at != visit or ticket.status != "SCHEDULED"
    if changed:
        ticket.visit_at = visit
        ticket.status = "SCHEDULED"
        ticket.updated_at = datetime.now(UTC)
    sms_id = queue_visit(db, ticket, visit, changed=changed)
    db.commit()
    if sms_id is not None:
        send_queued_sms(db, sms_id)
    return redirect(f"/staff/tickets/{ticket_id}?saved=1")
