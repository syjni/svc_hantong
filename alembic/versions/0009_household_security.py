"""Separate web logins, household RLS and a reservation availability boundary."""
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

ROLES = ("ht_home", "ht_voice", "ht_staff")
TABLES = ("complex", "household", "notice", "notice_sms", "ticket", "call", "call_turn",
          "extension_request", "virtual_device", "fee", "sms_log")


def upgrade():
    # Login is enabled separately, after a random deployment key has been configured.
    for role in ROLES:
        op.execute(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS")
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public")
    op.execute("CREATE SCHEMA ht_guard")
    op.execute("REVOKE ALL ON SCHEMA ht_guard FROM PUBLIC")
    op.execute("GRANT USAGE ON SCHEMA ht_guard TO ht_home, ht_voice")
    op.execute("CREATE TABLE ht_guard.secret (singleton boolean PRIMARY KEY CHECK (singleton), key text NOT NULL)")
    op.execute("REVOKE ALL ON ht_guard.secret FROM PUBLIC, ht_home, ht_voice, ht_staff")
    # A naked SET of the household id cannot switch identities. The MAC is bound
    # to this login and transaction, and the key is never readable by web roles.
    op.execute("""
        CREATE FUNCTION ht_guard.household() RETURNS integer
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
          SELECT CASE WHEN current_setting('ht.proof', true) = encode(public.hmac(
              session_user || '/' || pg_current_xact_id()::text || '/' || current_setting('ht.home', true),
              key, 'sha256'), 'hex')
            THEN nullif(current_setting('ht.home', true), '')::integer END
          FROM ht_guard.secret
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION ht_guard.household() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION ht_guard.household() TO ht_home, ht_voice")
    op.execute("""
        CREATE FUNCTION ht_guard.full_slots(room text, first_slot timestamptz) RETURNS SETOF timestamptz
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
          SELECT r.scheduled_at FROM public.extension_request r
          JOIN public.facility f ON f.code = r.resource
          JOIN public.household h ON h.id = r.household_id
          JOIN public.household me ON me.id = ht_guard.household() AND me.complex_id = h.complex_id
          WHERE r.kind = 'reservation' AND r.resource = room
            AND r.scheduled_at >= first_slot AND r.scheduled_at < first_slot + interval '72 hours'
          GROUP BY r.scheduled_at, f.capacity HAVING count(*) >= f.capacity
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION ht_guard.full_slots(text,timestamptz) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION ht_guard.full_slots(text,timestamptz) TO ht_voice")

    for table in TABLES:
        op.execute(f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY')
    op.execute("GRANT USAGE ON SCHEMA public TO ht_home, ht_voice, ht_staff")
    op.execute("GRANT SELECT ON facility TO ht_home, ht_voice, ht_staff")
    op.execute("GRANT SELECT (id, complex_id, building, unit) ON household TO ht_home")
    op.execute("""GRANT SELECT (id, household_id, ticket_no, location, symptom, defect_type, status,
                urgent, received_at, visit_at) ON ticket TO ht_home""")
    op.execute("""GRANT SELECT (id, household_id, kind, resource, detail, created_at, scheduled_at)
                ON extension_request TO ht_home""")
    op.execute("GRANT SELECT ON fee, virtual_device, notice TO ht_home")
    op.execute("""GRANT SELECT ON complex, household, ticket, call, call_turn, extension_request,
                sms_log, notice TO ht_voice, ht_staff""")
    op.execute("GRANT SELECT ON fee, virtual_device TO ht_voice")
    op.execute("GRANT SELECT, INSERT ON notice_sms TO ht_staff")
    op.execute("GRANT INSERT, UPDATE ON notice TO ht_staff")
    op.execute("GRANT UPDATE (visit_at, status, updated_at) ON ticket TO ht_staff")
    op.execute("GRANT INSERT ON call, call_turn, ticket, extension_request, virtual_device TO ht_voice")
    op.execute("GRANT UPDATE (urgent, hazard_type) ON ticket TO ht_voice")
    op.execute("GRANT UPDATE (is_on) ON virtual_device TO ht_voice")
    op.execute("GRANT UPDATE (ended_at, outcome, handoff_reason, summary, transfer_target, transfer_result) ON call TO ht_voice")
    op.execute("""GRANT UPDATE (stt_ms, dialog_ms, tts_first_audio_ms, response_latency_ms,
                response_content_ms, endpointing_ms, tool_payload) ON call_turn TO ht_voice""")
    op.execute("GRANT INSERT, UPDATE (status, sent_at, provider_id) ON sms_log TO ht_voice, ht_staff")
    op.execute("GRANT USAGE ON SEQUENCE sms_log_id_seq TO ht_voice, ht_staff")
    op.execute("GRANT USAGE ON SEQUENCE notice_id_seq TO ht_staff")
    op.execute("GRANT USAGE ON SEQUENCE call_id_seq, call_turn_id_seq, ticket_id_seq, extension_request_id_seq TO ht_voice")

    def policy(table, name, roles, condition, check=None):
        op.execute(f'CREATE POLICY {name} ON public."{table}" TO {roles} '
                   f'USING ({condition}) WITH CHECK ({check or condition})')

    own = "(SELECT ht_guard.household())"
    policy("household", "resident", "ht_home, ht_voice", f"id = {own}")
    policy("complex", "resident", "ht_voice", "id IN (SELECT complex_id FROM public.household)")
    policy("notice", "resident", "ht_home, ht_voice", """is_active AND EXISTS (
        SELECT FROM public.household h WHERE h.complex_id = notice.complex_id
        AND (notice.building IS NULL OR notice.building = h.building))""")
    for table in ("fee", "virtual_device", "ticket", "extension_request", "call"):
        condition = f"household_id = {own}"
        if table == "extension_request":
            policy(table, "resident", "ht_home", condition + " AND kind IN ('reservation','service','vehicle')")
        elif table != "call":
            policy(table, "resident", "ht_home", condition)
        check = condition
        if table in ("extension_request", "ticket"):
            check += " AND call_id IN (SELECT id FROM public.call)"
        policy(table, "voice", "ht_voice", condition, check)

    policy("complex", "staff", "ht_staff", "kapt_code = 'HANTONG-DEMO'")
    for table in ("household", "notice"):
        policy(table, "staff", "ht_staff", "complex_id IN (SELECT id FROM public.complex)")
    for table in ("ticket", "extension_request", "call", "notice_sms"):
        condition = "household_id IN (SELECT id FROM public.household)"
        if table == "notice_sms":
            condition += " AND notice_id IN (SELECT id FROM public.notice)"
        policy(table, "staff", "ht_staff", condition)
    policy("call_turn", "related", "ht_voice, ht_staff", "call_id IN (SELECT id FROM public.call)")
    policy("sms_log", "related", "ht_voice, ht_staff", "ticket_id IN (SELECT id FROM public.ticket)")


def downgrade():
    for table in TABLES:
        for name in ("resident", "voice", "staff", "related"):
            op.execute(f'DROP POLICY IF EXISTS {name} ON public."{table}"')
        op.execute(f'ALTER TABLE public."{table}" DISABLE ROW LEVEL SECURITY')
    op.execute("DROP FUNCTION ht_guard.full_slots(text,timestamptz)")
    op.execute("DROP FUNCTION ht_guard.household()")
    op.execute("DROP TABLE ht_guard.secret")
    op.execute("DROP SCHEMA ht_guard")
    for role in ROLES:
        op.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {role}")
        op.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {role}")
        op.execute(f"REVOKE USAGE ON SCHEMA public FROM {role}")
        op.execute(f"DROP ROLE {role}")
