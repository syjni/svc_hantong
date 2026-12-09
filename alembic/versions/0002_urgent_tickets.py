"""Add urgent handling flags to tickets."""

from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ticket", sa.Column("urgent", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("ticket", sa.Column("hazard_type", sa.Text()))
    op.execute(
        """
        UPDATE ticket
        SET urgent = true,
            hazard_type = CASE
                WHEN c.summary LIKE '위험 표현 (가스) · %' THEN 'gas_leak'
                WHEN c.summary LIKE '위험 표현 (전기) · %' THEN 'electric'
                WHEN c.summary LIKE '위험 표현 (누수+전기) · %' THEN 'water_electric'
                WHEN c.summary LIKE '위험 표현 (화재) · %' THEN 'fire_smoke'
                ELSE 'unknown'
            END
        FROM "call" c
        WHERE ticket.call_id = c.id
          AND ticket.idempotency_key = CONCAT(c.id, ':', '1')
          AND c.handoff_reason = 'hazard'
        """
    )
    op.create_check_constraint(
        "ck_ticket_urgent_hazard_type", "ticket", "urgent = (hazard_type IS NOT NULL)"
    )


def downgrade() -> None:
    op.drop_constraint("ck_ticket_urgent_hazard_type", "ticket", type_="check")
    op.drop_column("ticket", "hazard_type")
    op.drop_column("ticket", "urgent")
