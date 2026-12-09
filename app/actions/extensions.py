from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.actions.deadline import KST, korean_datetime
from app.db.access import HouseholdSession
from app.db.models import Call, Complex, ExtensionRequest, Facility, Household, VirtualDevice
from app.dialog.schedule import meeting_time
from app.sms.channels import MockSmsChannel

DEVICE_LABELS = {"living_room_light": "거실 불", "boiler": "보일러"}


@dataclass(frozen=True)
class ExtensionSubmission:
    seq: int
    kind: str
    resource: str
    scheduled_at: datetime
    detail: str | None = None


def available_slots(db: Session, facility: Facility, home: Household, day: date, now: datetime) -> list[datetime]:
    start = meeting_time(day, 0)
    if isinstance(db, HouseholdSession):
        full = set(db.scalars(text("SELECT * FROM ht_guard.full_slots(:room, :start)"),
                              {"room": facility.code, "start": start}))
    else:
        # Maintenance simulators use a private test transaction without a web login.
        full = set(db.scalars(
            select(ExtensionRequest.scheduled_at).join(Household)
            .where(
                ExtensionRequest.kind == "reservation", ExtensionRequest.resource == facility.code,
                Household.complex_id == home.complex_id, ExtensionRequest.scheduled_at >= start,
                ExtensionRequest.scheduled_at < start + timedelta(days=3),
            ).group_by(ExtensionRequest.scheduled_at).having(func.count() >= facility.capacity)
        ))
    return [
        instant
        for offset in range(3)
        for hour in range(facility.opens, facility.closes)
        if (instant := meeting_time(day + timedelta(days=offset), hour)) > now
        and instant not in full
    ]


def save_extension(db: Session, call: Call, submission: ExtensionSubmission, now: datetime) -> ExtensionRequest | None:
    key = f"{call.id}:{submission.seq}"
    if existing := db.scalar(select(ExtensionRequest).where(ExtensionRequest.idempotency_key == key)):
        return existing
    home = db.get(Household, call.household_id) if call.household_id is not None else None
    if home is None or home.complex_id is None:
        return None
    if submission.kind == "reservation" and submission.scheduled_at <= now:
        return None
    if submission.kind in {"service", "vehicle"} and submission.scheduled_at.astimezone(KST).date() < now.astimezone(KST).date():
        return None
    request = ExtensionRequest(
        idempotency_key=key, call_id=call.id, household_id=home.id, kind=submission.kind, resource=submission.resource,
        scheduled_at=submission.scheduled_at, detail=submission.detail, created_at=now,
    )
    if submission.kind == "reservation":
        # Serialize capacity checks without granting the voice login UPDATE on facility.
        db.execute(select(func.pg_advisory_xact_lock(9137, func.hashtext(submission.resource))))
        facility = db.get(Facility, submission.resource)
        if facility is None or submission.scheduled_at not in available_slots(
            db, facility, home, submission.scheduled_at.astimezone(KST).date(), now,
        ):
            return None
        complex_ = db.get(Complex, home.complex_id)
        if home.mobile_phone and complex_:
            body = (
                f"[한통] {facility.name} 예약됐어요.\n"
                f"{korean_datetime(submission.scheduled_at, weekday=True)}\n관리사무소 {complex_.office_phone}"
            )
            request.sms_body = body
            request.sms_status = MockSmsChannel().send(home.mobile_phone, body).status
    if submission.kind == "device":
        if submission.resource not in DEVICE_LABELS or submission.detail not in {"on", "off"}:
            return None
        is_on = submission.detail == "on"
        db.execute(
            insert(VirtualDevice).values(household_id=home.id, code=submission.resource, is_on=is_on)
            .on_conflict_do_update(index_elements=["household_id", "code"], set_={"is_on": is_on})
        )
    db.add(request)
    db.flush()
    return request
