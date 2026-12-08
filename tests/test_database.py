import os
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Household, Notice, SMSLog, Ticket
from app.db.session import get_engine
from app.main import health
from seed import csv_data
from seed.make_complex import make_complex
from seed.make_notices import make_notices
from seed.make_tickets import make_tickets

pytestmark = pytest.mark.skipif(
    "DATABASE_URL" not in os.environ,
    reason="requires PostgreSQL with the initial Alembic migration",
)


def test_health_queries_the_database():
    assert health() == {"status": "ok"}


def test_seed_import_maps_kit_fields_and_can_be_run_twice():
    kit = csv_data.load_kit(Path(csv_data.__file__).with_name("data"))
    with Session(get_engine()) as session:
        complex_id, households = make_complex(session, kit["tickets"])
        make_notices(session, complex_id, kit["notices"])
        make_tickets(session, households, kit["tickets"])
        session.flush()
        assert households["101", "1203"] == session.scalar(
            select(Ticket.household_id).where(Ticket.ticket_no == "HT-1203-901")
        )
        notice = session.scalars(select(Notice).where(Notice.title == "저수조 청소 일정")).one()
        assert notice.building is None
        ticket = session.scalars(select(Ticket).where(Ticket.ticket_no == "HT-1207-903")).one()
        assert ticket.missing_fields == ["started_at", "severity"]
        assert ticket.due_date == date(2026, 12, 22)
        assert session.get(Household, ticket.household_id).mobile_phone == "010-0000-3702"
        assert make_complex(session, kit["tickets"]) == (complex_id, households)
        assert make_notices(session, complex_id, kit["notices"]) == 0
        assert make_tickets(session, households, kit["tickets"]) == 0


def test_import_can_create_households_outside_the_small_demo_seed():
    kit = csv_data.load_kit(Path(csv_data.__file__).with_name("data"))
    row = kit["tickets"][0]
    imported = replace(
        row,
        values={
            **row.values,
            "building": "105",
            "unit": "1404",
            "contact_phone": "010-0000-8404",
            "ticket_no": "TEST-KIT-OUTSIDE-SEED",
        },
    )
    with Session(get_engine()) as session:
        _, households = make_complex(session, [imported])
        assert make_tickets(session, households, [imported]) == 1
        household = session.get(Household, households["105", "1404"])
        assert household.mobile_phone == "010-0000-8404"


def test_database_rejects_duplicate_ticket_and_sms_keys():
    with Session(get_engine()) as session:
        ticket = Ticket(ticket_no="TEST-REFERENCE", due_date=date(2026, 12, 23), idempotency_key="test:1")
        session.add(ticket)
        session.flush()

        with pytest.raises(IntegrityError), session.begin_nested():
            session.add(Ticket(ticket_no="TEST-DUPLICATE", due_date=ticket.due_date, idempotency_key="test:1"))
            session.flush()

        session.add(SMSLog(ticket_id=ticket.id, kind="receipt"))
        session.flush()
        with pytest.raises(IntegrityError), session.begin_nested():
            session.add(SMSLog(ticket_id=ticket.id, kind="receipt"))
            session.flush()
