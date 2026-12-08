"""Store device state for fictional households."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "virtual_device",
        sa.Column("household_id", sa.Integer(), sa.ForeignKey("household.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("code", sa.Text(), primary_key=True),
        sa.Column("is_on", sa.Boolean(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("virtual_device")
