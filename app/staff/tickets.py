import re
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.actions.deadline import KST
from app.actions.send_sms import queue_visit, send_queued_sms
from app.db.models import Call, CallTurn, Household, SMSLog, Ticket
from app.db.session import get_engine
from app.staff.auth import csrf_token, redirect, require_csrf, require_staff
from app.staff.presentation import STATUSES, deadline_label, local_time, render, urgent_labels

router = APIRouter(prefix="/staff", dependencies=[Depends(require_staff)])


def staff_db():
    with Session(get_engine()) as session:
        yield session


StaffDB = Annotated[Session, Depends(staff_db)]


@router.get("/tickets")
def list_tickets(request: Request, db: StaffDB, status: str = ""):
    if status and status not in STATUSES:
        raise HTTPException(422, "지원하는 접수 상태를 선택해 주세요.")
    status_order = case({key: index for index, key in enumerate(STATUSES)}, value=Ticket.status, else_=len(STATUSES))
    query = (
        select(Ticket, Household, Call.transfer_result)
        .outerjoin(Household, Ticket.household_id == Household.id)
        .outerjoin(Call, Ticket.call_id == Call.id)
        .order_by(Ticket.urgent.desc(), status_order, Ticket.due_date, Ticket.received_at, Ticket.id)
    )
    if status:
        query = query.where(Ticket.status == status)
    now = datetime.now(KST)
    today = datetime.combine(now.date(), time.min, KST)
    urgent_count, needs_info_count, today_count = db.execute(select(
        func.count().filter(Ticket.urgent.is_(True)),
        func.count().filter(Ticket.status == "NEEDS_INFO"),
        func.count().filter(Ticket.received_at >= today, Ticket.received_at < today + timedelta(days=1)),
    ).select_from(Ticket)).one()
    rows = [
        (ticket, home, urgent_labels(ticket.received_at, now, result) if ticket.urgent
         else deadline_label(ticket.due_date, now.date()))
        for ticket, home, result in db.execute(query)
    ]
    return render(
        request, "tickets.html", section="tickets", csrf=csrf_token(request), rows=rows,
        selected_status=status, urgent_count=urgent_count, needs_info_count=needs_info_count, today_count=today_count,
    )


def _ticket(db: Session, ticket_id: int, *, lock: bool = False) -> Ticket:
    ticket = db.get(Ticket, ticket_id, with_for_update=lock)
    if ticket is None:
        raise HTTPException(404, "접수 건을 찾을 수 없어요.")
    return ticket


def _detail(
    request: Request, db: Session, ticket: Ticket, *, saved: bool = False, error: str = "",
    visit_date: str | None = None, visit_time: str | None = None,
):
    home = db.get(Household, ticket.household_id) if ticket.household_id is not None else None
    call = db.get(Call, ticket.call_id) if ticket.call_id is not None else None
    contact = next((number for number in (home.mobile_phone, home.home_phone)
                    if number and re.fullmatch(r"010-0000-[0-9]{4}", number)), None) if home else None
    urgency = urgent_labels(ticket.received_at, datetime.now(KST), call.transfer_result if call else None)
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
    return render(
        request, "ticket.html", section="tickets", csrf=csrf_token(request), ticket=ticket,
        home=home, call=call, turns=turns, contact=contact, urgency=urgency, messages=messages,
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
