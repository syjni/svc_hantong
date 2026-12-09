from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.actions.deadline import KST
from app.db.models import Call, ExtensionRequest, Fee, VirtualDevice


def make_demo_fee(db: Session, household_id: int, day: date) -> None:
    db.execute(insert(Fee).values(
        household_id=household_id, bill_month=day.replace(day=1), amount=153_000, due_date=day.replace(day=25),
    ).on_conflict_do_nothing(index_elements=["household_id", "bill_month"]))


def make_home(db: Session, household_id: int) -> None:
    for code, is_on in (("living_room_light", True), ("bedroom_light", False), ("boiler", True)):
        db.execute(insert(VirtualDevice).values(
            household_id=household_id, code=code, is_on=is_on,
        ).on_conflict_do_nothing())

    # Match the dates of the bundled fictional tickets and notices.
    for index, (kind, resource, day, hour, detail) in enumerate((
        ("reservation", "study", 10, 14, None),
        ("service", "청소", 11, 0, "욕실 청소"),
        ("vehicle", "12가3456", 12, 0, None),
    )):
        provider_id = f"home-demo-{household_id}-{kind}"
        if db.scalar(select(Call.id).where(Call.provider_call_id == provider_id)):
            continue
        created = datetime(2026, 12, 8, 11 - index, tzinfo=KST)
        call = Call(provider_call_id=provider_id, household_id=household_id,
                    started_at=created, ended_at=created)
        db.add(call)
        db.flush()
        db.add(ExtensionRequest(
            idempotency_key=f"{call.id}:1", call_id=call.id, household_id=household_id,
            kind=kind, resource=resource, detail=detail, created_at=created,
            scheduled_at=datetime(2026, 12, day, hour, tzinfo=KST),
        ))
