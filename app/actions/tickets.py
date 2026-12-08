from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.actions.deadline import KST, due_date
from app.db.models import Call, Ticket
from app.dialog.dates import started_date
from app.dialog.slots import Slots


@dataclass(frozen=True)
class SavedTicket:
    ticket_no: str
    status: str
    due_date: date
    reused: bool


def save_ticket(
    session: Session, call: Call, issue_seq: int, slots: Slots, *, agreed: bool, received_at: datetime,
    hazard_type: str | None = None, unverified_slots: dict[str, str] | None = None,
) -> SavedTicket:
    key = f"{call.id}:{issue_seq}"
    missing = slots.missing_fields()
    status = "RECEIVED" if agreed and not missing and not unverified_slots else "NEEDS_INFO"
    local_date = received_at.astimezone(KST).date()
    started_at, approximate = started_date(
        slots.started_at_raw, (call.started_at or received_at).astimezone(KST).date(),
    )
    existing = select(Ticket.ticket_no, Ticket.status, Ticket.due_date).where(Ticket.idempotency_key == key)

    while True:
        if row := session.execute(existing).one_or_none():
            if hazard_type is not None:
                session.execute(
                    update(Ticket)
                    .where(Ticket.idempotency_key == key, Ticket.urgent.is_(False))
                    .values(urgent=True, hazard_type=hazard_type)
                )
            return SavedTicket(*row, reused=True)
        # Use the ticket sequence for normal receipts. Retry if that number belongs
        # to a seeded historical ticket, without overwriting it or an earlier save.
        ticket_id = session.scalar(select(func.nextval(func.pg_get_serial_sequence("ticket", "id"))))
        statement = (
            insert(Ticket)
            .values(
                **slots.model_dump(),
                id=ticket_id,
                ticket_no=f"HT-{local_date:%m%d}-{ticket_id:03d}",
                household_id=call.household_id,
                call_id=call.id,
                started_at=started_at,
                started_at_approx=approximate,
                needs_site_check=slots.hazard_nearby == "모르겠다",
                missing_fields=missing,
                unverified_slots=unverified_slots or None,
                status=status,
                urgent=hazard_type is not None,
                hazard_type=hazard_type,
                received_at=received_at,
                due_date=due_date(received_at),
                idempotency_key=key,
            )
            .on_conflict_do_nothing()
            .returning(Ticket.ticket_no, Ticket.status, Ticket.due_date)
        )
        if row := session.execute(statement).one_or_none():
            return SavedTicket(*row, reused=False)
