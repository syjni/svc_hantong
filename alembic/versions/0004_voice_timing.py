"""Record browser voice latency stages and endpointing configuration."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

COLUMNS = ("response_content_ms", "dialog_ms", "endpointing_ms")


def upgrade() -> None:
    for name in COLUMNS:
        op.add_column("call_turn", sa.Column(name, sa.Integer(), nullable=True))


def downgrade() -> None:
    for name in reversed(COLUMNS):
        op.drop_column("call_turn", name)
