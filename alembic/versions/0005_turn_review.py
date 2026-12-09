"""Record LLM calls and preserve the last unverified answer by slot."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("call_turn", sa.Column("llm_called", sa.Boolean(), nullable=True))
    op.add_column("ticket", sa.Column("unverified_slots", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("ticket", "unverified_slots")
    op.drop_column("call_turn", "llm_called")
