from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map = {str: Text(), datetime: DateTime(timezone=True)}


class Complex(Base):
    __tablename__ = "complex"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    kapt_code: Mapped[str | None]
    office_phone: Mapped[str]


class Household(Base):
    __tablename__ = "household"
    __table_args__ = (UniqueConstraint("complex_id", "building", "unit"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    complex_id: Mapped[int | None] = mapped_column(ForeignKey("complex.id"))
    building: Mapped[str]
    unit: Mapped[str]
    mobile_phone: Mapped[str | None]
    home_phone: Mapped[str | None]
    family_phone: Mapped[str | None]
    notice_sms_consent: Mapped[bool | None] = mapped_column(server_default=text("false"))


class Notice(Base):
    __tablename__ = "notice"

    id: Mapped[int] = mapped_column(primary_key=True)
    complex_id: Mapped[int | None] = mapped_column(ForeignKey("complex.id"))
    topic: Mapped[str]
    building: Mapped[str | None]
    title: Mapped[str]
    body: Mapped[str]
    starts_at: Mapped[datetime | None]
    ends_at: Mapped[datetime | None]
    created_at: Mapped[datetime | None] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime | None] = mapped_column(server_default=func.now())
    is_active: Mapped[bool | None] = mapped_column(server_default=text("true"))


class NoticeSMS(Base):
    __tablename__ = "notice_sms"

    notice_id: Mapped[int] = mapped_column(ForeignKey("notice.id", ondelete="CASCADE"), primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), primary_key=True)
    body: Mapped[str]
    status: Mapped[str]
    sent_at: Mapped[datetime]
    provider_id: Mapped[str | None]


class Fee(Base):
    __tablename__ = "fee"
    __table_args__ = (UniqueConstraint("household_id", "bill_month"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int | None] = mapped_column(ForeignKey("household.id"))
    bill_month: Mapped[date]
    amount: Mapped[int]
    due_date: Mapped[date]
    paid: Mapped[bool | None] = mapped_column(server_default=text("false"))


class Facility(Base):
    __tablename__ = "facility"
    __table_args__ = (CheckConstraint("0 <= opens AND opens < closes AND closes <= 24 AND capacity > 0", name="ck_facility_hours"),)

    code: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    opens: Mapped[int]
    closes: Mapped[int]
    capacity: Mapped[int]


class ExtensionRequest(Base):
    __tablename__ = "extension_request"
    __table_args__ = (Index("ix_extension_request_schedule", "kind", "resource", "scheduled_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(unique=True)
    call_id: Mapped[int] = mapped_column(ForeignKey("call.id", ondelete="CASCADE"))
    household_id: Mapped[int] = mapped_column(ForeignKey("household.id"))
    kind: Mapped[str]
    resource: Mapped[str]
    scheduled_at: Mapped[datetime]
    detail: Mapped[str | None]
    sms_body: Mapped[str | None]
    sms_status: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class VirtualDevice(Base):
    __tablename__ = "virtual_device"

    household_id: Mapped[int] = mapped_column(ForeignKey("household.id", ondelete="CASCADE"), primary_key=True)
    code: Mapped[str] = mapped_column(primary_key=True)
    is_on: Mapped[bool]


class Call(Base):
    __tablename__ = "call"

    id: Mapped[int] = mapped_column(primary_key=True)
    provider_call_id: Mapped[str | None] = mapped_column(unique=True)
    household_id: Mapped[int | None] = mapped_column(ForeignKey("household.id"))
    from_number: Mapped[str | None]
    started_at: Mapped[datetime | None] = mapped_column(server_default=func.now())
    ended_at: Mapped[datetime | None]
    outcome: Mapped[str | None]
    handoff_reason: Mapped[str | None]
    summary: Mapped[str | None]
    transfer_target: Mapped[str | None]
    transfer_result: Mapped[str | None]


class CallTurn(Base):
    __tablename__ = "call_turn"
    __table_args__ = (
        CheckConstraint(
            "speaker IN ('resident', 'hantong', 'system')",
            name="ck_call_turn_speaker",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    call_id: Mapped[int | None] = mapped_column(ForeignKey("call.id"))
    seq: Mapped[int | None]
    speaker: Mapped[str | None]
    text: Mapped[str | None]
    state: Mapped[str | None]
    tool_name: Mapped[str | None]
    tool_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    stt_ms: Mapped[int | None]
    llm_first_token_ms: Mapped[int | None]
    tts_first_audio_ms: Mapped[int | None]
    response_latency_ms: Mapped[int | None]
    response_content_ms: Mapped[int | None]
    dialog_ms: Mapped[int | None]
    llm_called: Mapped[bool | None]
    endpointing_ms: Mapped[int | None]
    created_at: Mapped[datetime | None] = mapped_column(server_default=func.now())


class Ticket(Base):
    __tablename__ = "ticket"
    __table_args__ = (
        CheckConstraint(
            "status IN ('RECEIVED', 'NEEDS_INFO', 'SCHEDULED', 'DONE')",
            name="ck_ticket_status",
        ),
        CheckConstraint("urgent = (hazard_type IS NOT NULL)", name="ck_ticket_urgent_hazard_type"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_no: Mapped[str] = mapped_column(unique=True)
    household_id: Mapped[int | None] = mapped_column(ForeignKey("household.id"))
    call_id: Mapped[int | None] = mapped_column(ForeignKey("call.id"))
    location: Mapped[str | None]
    symptom: Mapped[str | None]
    defect_type: Mapped[str | None]
    started_at: Mapped[date | None]
    started_at_raw: Mapped[str | None]
    started_at_approx: Mapped[bool | None] = mapped_column(server_default=text("false"))
    severity: Mapped[str | None]
    hazard_nearby: Mapped[str | None]
    access_note: Mapped[str | None]
    needs_site_check: Mapped[bool | None] = mapped_column(server_default=text("false"))
    missing_fields: Mapped[list[str] | None] = mapped_column(
        ARRAY(Text), server_default=text("'{}'")
    )
    unverified_slots: Mapped[dict[str, str] | None] = mapped_column(JSONB)
    visit_preference: Mapped[str | None]
    family_sms_consent: Mapped[bool | None] = mapped_column(server_default=text("false"))
    status: Mapped[str | None] = mapped_column(server_default=text("'RECEIVED'"))
    urgent: Mapped[bool] = mapped_column(server_default=text("false"))
    hazard_type: Mapped[str | None]
    received_at: Mapped[datetime | None] = mapped_column(server_default=func.now())
    due_date: Mapped[date]
    visit_at: Mapped[datetime | None]
    staff_note: Mapped[str | None]
    updated_at: Mapped[datetime | None] = mapped_column(server_default=func.now())
    idempotency_key: Mapped[str | None] = mapped_column(unique=True)


class SMSLog(Base):
    __tablename__ = "sms_log"
    __table_args__ = (UniqueConstraint("ticket_id", "kind"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("ticket.id"))
    to_number: Mapped[str | None]
    kind: Mapped[str | None]
    body: Mapped[str | None]
    sent_at: Mapped[datetime | None] = mapped_column(server_default=func.now())
    provider_id: Mapped[str | None]
    status: Mapped[str | None]
