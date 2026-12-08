"""Record simulated notice messages by household."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "notice_sms",
        sa.Column("notice_id", sa.Integer(), sa.ForeignKey("notice.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("household_id", sa.Integer(), sa.ForeignKey("household.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider_id", sa.Text(), nullable=True),
    )
    op.execute(sa.text("""
        UPDATE household SET notice_sms_consent = true
        WHERE building = '101' AND unit = '1203' AND mobile_phone = '010-0000-1203'
        AND complex_id IN (SELECT id FROM complex WHERE kapt_code = 'HANTONG-DEMO')
    """))


def downgrade() -> None:
    op.drop_table("notice_sms")
