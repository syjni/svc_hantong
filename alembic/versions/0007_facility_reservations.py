"""Add a fictional facility schedule and consented extension requests."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    facility = op.create_table(
        "facility",
        sa.Column("code", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("opens", sa.Integer(), nullable=False),
        sa.Column("closes", sa.Integer(), nullable=False),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.CheckConstraint("0 <= opens AND opens < closes AND closes <= 24 AND capacity > 0", name="ck_facility_hours"),
    )
    op.bulk_insert(facility, [
        {"code": "gym", "name": "헬스장", "opens": 9, "closes": 21, "capacity": 1},
        {"code": "study", "name": "독서실", "opens": 9, "closes": 22, "capacity": 2},
        {"code": "guest", "name": "게스트하우스", "opens": 9, "closes": 18, "capacity": 1},
    ])
    op.create_table(
        "extension_request",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("idempotency_key", sa.Text(), nullable=False, unique=True),
        sa.Column("call_id", sa.Integer(), sa.ForeignKey("call.id", ondelete="CASCADE"), nullable=False),
        sa.Column("household_id", sa.Integer(), sa.ForeignKey("household.id"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("resource", sa.Text(), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detail", sa.Text()),
        sa.Column("sms_body", sa.Text()),
        sa.Column("sms_status", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_extension_request_schedule", "extension_request", ["kind", "resource", "scheduled_at"])


def downgrade() -> None:
    op.drop_table("extension_request")
    op.drop_table("facility")
