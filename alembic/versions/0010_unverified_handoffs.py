"""Expose a limited, demo-only handoff queue for unidentified mock callers."""
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(r"""
        CREATE VIEW public.staff_unverified_handoff WITH (security_barrier = true) AS
        SELECT c.id, c.started_at, c.transfer_target, c.transfer_result,
               split_part(c.summary, E'\n', 1) || E'\n' ||
               regexp_replace(
                   regexp_replace(split_part(c.summary, E'\n', 2),
                       '[0-9영공일이삼사오육칠팔구십백천]+[[:space:]]*(동|호(실)?)', '[세대 가림]', 'g'),
                   '[0-9]([[:space:]().+-]*[0-9]){6,}', '[숫자 가림]', 'g'
               ) AS summary
        FROM public.call AS c
        WHERE c.household_id IS NULL AND starts_with(c.provider_call_id, 'mock-phone-')
          AND c.transfer_target IS NOT NULL
          AND EXISTS (SELECT 1 FROM public.complex WHERE kapt_code = 'HANTONG-DEMO')
          AND EXISTS (SELECT 1 FROM public.call_turn AS t WHERE t.call_id = c.id AND t.tool_name = 'handoff')
    """)
    op.execute("REVOKE ALL ON public.staff_unverified_handoff FROM PUBLIC")
    op.execute("GRANT SELECT ON public.staff_unverified_handoff TO ht_staff")


def downgrade():
    op.execute("DROP VIEW public.staff_unverified_handoff")
