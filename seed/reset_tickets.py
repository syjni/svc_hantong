from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.db.models import Call, CallTurn, Household, SMSLog, Ticket

DEMO_PROVIDER_ID = r"^(browser|text|test|mock-phone)-[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"


def delete_simulated_calls(db: Session, complex_id: int) -> tuple[int, int]:
    homes = select(Household.id).where(Household.complex_id == complex_id)
    ids = db.scalars(
        select(Call.id).where(
            Call.provider_call_id.op("~")(DEMO_PROVIDER_ID),
            or_(Call.household_id.in_(homes), Call.household_id.is_(None)),
            Call.ended_at.is_not(None),
            ~select(Ticket.id).where(
                Ticket.call_id == Call.id, Ticket.household_id.is_not(None), Ticket.household_id.not_in(homes),
            ).exists(),
        ).with_for_update()
    ).all()
    if not ids:
        return 0, 0

    tickets = select(Ticket.id).where(Ticket.call_id.in_(ids))
    db.execute(delete(SMSLog).where(SMSLog.ticket_id.in_(tickets)))
    removed = db.execute(delete(Ticket).where(Ticket.call_id.in_(ids))).rowcount
    db.execute(delete(CallTurn).where(CallTurn.call_id.in_(ids)))
    db.execute(delete(Call).where(Call.id.in_(ids)))
    return len(ids), removed


def clear_seed_sms(db: Session, complex_id: int, ticket_numbers: list[str]) -> None:
    seed_tickets = select(Ticket.id).join(Household).where(
        Ticket.call_id.is_(None), Household.complex_id == complex_id, Ticket.ticket_no.in_(ticket_numbers),
    )
    db.execute(delete(SMSLog).where(SMSLog.ticket_id.in_(seed_tickets), SMSLog.status.in_(("SIMULATED", "SKIPPED"))))
