"""Create the initial Hantong schema."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "complex",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kapt_code", sa.Text()),
        sa.Column("office_phone", sa.Text(), nullable=False),
    )
    op.create_table(
        "household",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("complex_id", sa.Integer(), sa.ForeignKey("complex.id")),
        sa.Column("building", sa.Text(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False),
        sa.Column("mobile_phone", sa.Text()),
        sa.Column("home_phone", sa.Text()),
        sa.Column("family_phone", sa.Text()),
        sa.Column("notice_sms_consent", sa.Boolean(), server_default=sa.text("false")),
        sa.UniqueConstraint("complex_id", "building", "unit"),
    )
    op.create_table(
        "notice",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("complex_id", sa.Integer(), sa.ForeignKey("complex.id")),
        sa.Column("topic", sa.Text(), nullable=False),
        sa.Column("building", sa.Text()),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True)),
        sa.Column("ends_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true")),
    )
    op.create_table(
        "fee",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("household_id", sa.Integer(), sa.ForeignKey("household.id")),
        sa.Column("bill_month", sa.Date(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("paid", sa.Boolean(), server_default=sa.text("false")),
        sa.UniqueConstraint("household_id", "bill_month"),
    )
    op.create_table(
        "call",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider_call_id", sa.Text(), unique=True),
        sa.Column("household_id", sa.Integer(), sa.ForeignKey("household.id")),
        sa.Column("from_number", sa.Text()),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("outcome", sa.Text()),
        sa.Column("handoff_reason", sa.Text()),
        sa.Column("summary", sa.Text()),
        sa.Column("transfer_target", sa.Text()),
        sa.Column("transfer_result", sa.Text()),
    )
    op.create_table(
        "call_turn",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("call_id", sa.Integer(), sa.ForeignKey("call.id")),
        sa.Column("seq", sa.Integer()),
        sa.Column("speaker", sa.Text()),
        sa.Column("text", sa.Text()),
        sa.Column("state", sa.Text()),
        sa.Column("tool_name", sa.Text()),
        sa.Column("tool_payload", postgresql.JSONB()),
        sa.Column("stt_ms", sa.Integer()),
        sa.Column("llm_first_token_ms", sa.Integer()),
        sa.Column("tts_first_audio_ms", sa.Integer()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.CheckConstraint("speaker IN ('resident', 'hantong', 'system')", name="ck_call_turn_speaker"),
    )
    op.create_table(
        "ticket",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ticket_no", sa.Text(), nullable=False, unique=True),
        sa.Column("household_id", sa.Integer(), sa.ForeignKey("household.id")),
        sa.Column("call_id", sa.Integer(), sa.ForeignKey("call.id")),
        sa.Column("location", sa.Text()),
        sa.Column("symptom", sa.Text()),
        sa.Column("defect_type", sa.Text()),
        sa.Column("started_at", sa.Date()),
        sa.Column("started_at_raw", sa.Text()),
        sa.Column("started_at_approx", sa.Boolean(), server_default=sa.text("false")),
        sa.Column("severity", sa.Text()),
        sa.Column("hazard_nearby", sa.Text()),
        sa.Column("access_note", sa.Text()),
        sa.Column("needs_site_check", sa.Boolean(), server_default=sa.text("false")),
        sa.Column("missing_fields", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'")),
        sa.Column("visit_preference", sa.Text()),
        sa.Column("family_sms_consent", sa.Boolean(), server_default=sa.text("false")),
        sa.Column("status", sa.Text(), server_default=sa.text("'RECEIVED'")),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("visit_at", sa.DateTime(timezone=True)),
        sa.Column("staff_note", sa.Text()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("idempotency_key", sa.Text(), unique=True),
        sa.CheckConstraint(
            "status IN ('RECEIVED', 'NEEDS_INFO', 'SCHEDULED', 'DONE')", name="ck_ticket_status",
        ),
    )
    op.create_table(
        "sms_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ticket_id", sa.Integer(), sa.ForeignKey("ticket.id")),
        sa.Column("to_number", sa.Text()),
        sa.Column("kind", sa.Text()),
        sa.Column("body", sa.Text()),
        sa.Column("sent_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("provider_id", sa.Text()),
        sa.Column("status", sa.Text()),
        sa.UniqueConstraint("ticket_id", "kind"),
    )


def downgrade() -> None:
    op.drop_table("sms_log")
    op.drop_table("ticket")
    op.drop_table("call_turn")
    op.drop_table("call")
    op.drop_table("fee")
    op.drop_table("notice")
    op.drop_table("household")
    op.drop_table("complex")
