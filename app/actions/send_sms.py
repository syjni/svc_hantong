import logging
import re
from datetime import UTC, datetime

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.actions.deadline import korean_datetime
from app.actions.handoff import MOCK_PHONE_PREFIX
from app.db.models import Call, Complex, Household, Notice, NoticeSMS, SMSLog, Ticket
from app.dialog.templates import ticket_serial
from app.sms.channels import MockSmsChannel, SmsResult, build_sms_channel

logger = logging.getLogger(__name__)


def simulate_notice_sms(db: Session, notice: Notice, sent_at: datetime) -> None:
    complex_ = db.get(Complex, notice.complex_id)
    scope = f"{notice.building}동" if notice.building else "단지 전체"
    title = " ".join(notice.title.split())
    if len(title) > 42:
        title = f"{title[:41].rstrip()}…"
    lines = [f"[{complex_.name}] {scope} {title}"]
    if notice.starts_at is not None:
        lines.append(korean_datetime(notice.starts_at, weekday=True))
    lines.append(f"자세한 내용은 관리사무소 {complex_.office_phone}")
    body = "\n".join(lines)
    homes = select(Household.id, Household.mobile_phone).where(
        Household.complex_id == notice.complex_id,
        Household.notice_sms_consent.is_(True),
        Household.mobile_phone.is_not(None),
        ~select(NoticeSMS.household_id).where(
            NoticeSMS.notice_id == notice.id, NoticeSMS.household_id == Household.id,
        ).exists(),
    )
    if notice.building:
        homes = homes.where(Household.building == notice.building)
    channel = MockSmsChannel()
    for home_id, phone in db.execute(homes):
        if not phone.strip():
            continue
        result = channel.send(phone, body)
        db.execute(insert(NoticeSMS).values(
            notice_id=notice.id, household_id=home_id, body=body, status=result.status,
            sent_at=sent_at, provider_id=result.provider_id,
        ).on_conflict_do_nothing())


def _queue(db: Session, ticket: Ticket, kind: str, visit_at: datetime | None = None) -> int | None:
    home = db.get(Household, ticket.household_id) if ticket.household_id is not None else None
    complex_ = db.get(Complex, home.complex_id) if home and home.complex_id is not None else None
    number = ticket_serial(ticket.ticket_no)
    mobile = home.mobile_phone if home and home.mobile_phone else None
    office = complex_.office_phone if complex_ else None
    body = None
    if number and office:
        lines = ["[한통] 접수됐어요." if visit_at is None else "[한통] 방문 일정", f"접수번호 {number}"]
        if visit_at is not None:
            lines.append(korean_datetime(visit_at, weekday=True))
        lines.append(f"관리사무소 {office}")
        body = "\n".join(lines)
    if mobile and not re.fullmatch(r"\+?[0-9][0-9 .()\-]{7,20}", mobile):
        mobile = None
    pending = bool(mobile and body)
    sms_id = db.scalar(insert(SMSLog).values(
        ticket_id=ticket.id, kind=kind, body=body, to_number=mobile,
        status="PENDING" if pending else "SKIPPED", sent_at=None,
    ).on_conflict_do_nothing(index_elements=[SMSLog.ticket_id, SMSLog.kind]).returning(SMSLog.id))
    return sms_id if pending else None


def queue_receipt(db: Session, ticket: Ticket) -> int | None:
    queued = _queue(db, ticket, "receipt")
    return queued or db.scalar(select(SMSLog.id).where(
        SMSLog.ticket_id == ticket.id, SMSLog.kind == "receipt", SMSLog.status == "PENDING",
    ))


def queue_visit(db: Session, ticket: Ticket, visit_at: datetime, *, changed: bool) -> int | None:
    visits = (SMSLog.ticket_id == ticket.id, or_(SMSLog.kind == "visit", SMSLog.kind.startswith("visit:")))
    if changed:
        count = db.scalar(select(func.count()).select_from(SMSLog).where(*visits)) or 0
        return _queue(db, ticket, "visit" if count == 0 else f"visit:{count + 1}", visit_at)
    latest = db.execute(select(SMSLog.id, SMSLog.status).where(*visits).order_by(SMSLog.id.desc()).limit(1)).first()
    return latest.id if latest and latest.status == "PENDING" else None


def send_queued_sms(db: Session, sms_id: int) -> str | None:
    try:
        # Commit the exclusive claim before contacting a provider. An uncertain request isn't replayed.
        with db.begin():
            message = db.execute(update(SMSLog).where(
                SMSLog.id == sms_id, SMSLog.status == "PENDING",
            ).values(status="SUBMITTING").returning(SMSLog.to_number, SMSLog.body, SMSLog.ticket_id)).one_or_none()
            if message is None:
                return None
            origin = db.scalar(select(Call.provider_call_id)
                               .join(Ticket, Ticket.call_id == Call.id).where(Ticket.id == message.ticket_id))
        try:
            channel = MockSmsChannel() if (origin or "").startswith(MOCK_PHONE_PREFIX) else build_sms_channel()
            result = channel.send(message.to_number, message.body)
        except ValueError:
            result = SmsResult("FAILED")
        with db.begin():
            db.execute(update(SMSLog).where(SMSLog.id == sms_id).values(
                status=result.status, provider_id=result.provider_id,
                sent_at=datetime.now(UTC) if result.status in {"SIMULATED", "ACCEPTED"} else None,
            ))
        return result.status
    except SQLAlchemyError:
        logger.warning("Could not update SMS delivery state for log %s", sms_id)
        return None
