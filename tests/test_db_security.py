"""Exercise PostgreSQL as the actual web logins, without application WHERE clauses."""
import os
import re
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import sessionmaker

from app.db.access import HouseholdSession, web_engine
from app.db.session import get_engine
from app.dialog.state_machine import Dialog
from app.home import COOKIE, signer
from app.llm.adapter import build_adapter
from app.main import app
from app.voice.runtime import CallRuntime
from app.voice.text_simulator import DEMO_UTTERANCES


@pytest.mark.parametrize("token", [None, "invalid", "expired"])
def test_socket_requires_current_signed_household(monkeypatch, token):
    monkeypatch.setenv("HOME_LINK_SECRET", uuid4().hex)
    if token == "expired":
        with monkeypatch.context() as past:
            past.setattr("itsdangerous.timed.TimestampSigner.get_timestamp", lambda self: 1)
            token = signer().dumps(1)
    with TestClient(app, base_url="http://localhost:8000") as client:
        if token:
            client.cookies.set(COOKIE, token)
        with pytest.raises(WebSocketDisconnect) as error:
            with client.websocket_connect("ws://localhost:8000/call/ws", headers={"Origin": "http://localhost:8000"}):
                pytest.fail("unauthenticated call accepted")
        assert error.value.code == 1008


@pytest.fixture
def homes(monkeypatch):
    if not all(os.getenv(k) for k in ("DATABASE_URL", "WEB_DATABASE_URL", "WEB_DB_KEY")):
        pytest.skip("requires provisioned PostgreSQL web roles and demo seed")
    monkeypatch.setenv("HOME_LINK_SECRET", uuid4().hex)
    with get_engine().connect() as owner:
        rows = owner.execute(text("""
            SELECT h.id FROM household h JOIN complex c ON c.id=h.complex_id
            WHERE c.kapt_code='HANTONG-DEMO'
            ORDER BY (h.building='101' AND h.unit='1203') DESC, h.id LIMIT 2
        """)).scalars().all()
        assert len(rows) == 2, "run python -m seed before security tests"
        return rows


@pytest.mark.parametrize("role", ["ht_home", "ht_voice"])
def test_unfiltered_queries_and_replayed_scope(homes, role):
    mine, other = homes
    with web_engine(role).connect() as conn:
        assert conn.scalar(text("SELECT count(id) FROM household")) == 0
        conn.rollback()
        with HouseholdSession(conn, info={"household_id": mine}) as db:
            assert db.scalars(text("SELECT id FROM household")).all() == [mine]
            for table in ("extension_request", "ticket", "fee", "virtual_device"):
                assert set(db.scalars(text(f"SELECT household_id FROM {table}"))) == {mine}
            proof = db.scalar(text("SELECT current_setting('ht.proof')"))
            db.execute(text("SELECT set_config('ht.home', :id, true)"), {"id": str(other)})
            assert db.scalar(text("SELECT count(id) FROM household")) == 0
            db.commit()
        conn.execute(text("SELECT set_config('ht.home', :id, true), set_config('ht.proof', :p, true)"),
                     {"id": str(mine), "p": proof})
        assert conn.scalar(text("SELECT count(id) FROM extension_request")) == 0
        conn.rollback()
        with HouseholdSession(conn, info={"household_id": other}) as db:
            assert db.scalars(text("SELECT id FROM household")).all() == [other]
            assert not db.scalar(text("SELECT count(id) FROM extension_request WHERE household_id=:id"), {"id": mine})


@pytest.mark.parametrize("query", [
    "SELECT mobile_phone, family_phone FROM household", "SELECT staff_note FROM ticket",
    "SELECT sms_body FROM extension_request", "SELECT * FROM call_turn",
    "SELECT * FROM ht_guard.secret", "SET ROLE ht_staff", "DELETE FROM extension_request WHERE false",
])
def test_home_cannot_read_private_columns_or_escalate(homes, query):
    with HouseholdSession(web_engine("ht_home"), info={"household_id": homes[0]}) as db:
        with pytest.raises(ProgrammingError) as error:
            db.execute(text(query))
        assert error.value.orig.sqlstate == "42501"


def test_voice_cannot_write_for_another_household(homes):
    with HouseholdSession(web_engine("ht_voice"), info={"household_id": homes[0]}) as db:
        with pytest.raises(ProgrammingError) as error:
            db.execute(text("INSERT INTO call (household_id) VALUES (:id)"), {"id": homes[1]})
        assert error.value.orig.sqlstate == "42501"


def test_restricted_call_and_reservation(homes, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "rule")
    monkeypatch.setenv("SMS_PROVIDER", "mock")
    with web_engine("ht_voice").connect() as conn, conn.begin() as outer:
        sessions = sessionmaker(bind=conn, class_=HouseholdSession, info={"household_id": homes[0]},
                                join_transaction_mode="create_savepoint")
        for script in (DEMO_UTTERANCES, ("내일 오전에 헬스장 예약하고 싶어요.", "네.")):
            call = CallRuntime(sessions, Dialog(build_adapter()), str(uuid4()), household_id=homes[0],
                               now=lambda: datetime(2037, 2, 3, tzinfo=UTC))
            call.start()
            for line in script:
                call.receive(line)
            call.finish()
            table = "ticket" if script is DEMO_UTTERANCES else "extension_request"
            with sessions() as db:
                assert db.scalar(text(f"SELECT household_id FROM {table} WHERE call_id=:id"),
                                 {"id": call.call_id}) == homes[0]
        # The second household can avoid a capacity conflict but cannot see the booking.
        with sessions() as db:
            slot = db.scalar(text("SELECT scheduled_at FROM extension_request WHERE call_id=:id"),
                             {"id": call.call_id})
        with sessions(info={"household_id": homes[1]}) as other:
            assert not other.scalar(text("SELECT count(*) FROM extension_request WHERE call_id=:id"),
                                    {"id": call.call_id})
            assert slot in other.scalars(text("SELECT * FROM ht_guard.full_slots('gym', :slot)"),
                                         {"slot": slot}).all()
        outer.rollback()


def test_pages_with_restricted_logins(homes, monkeypatch):
    monkeypatch.setenv("STAFF_PASSWORD", uuid4().hex)
    with TestClient(app) as client:
        client.cookies.set("hantong_home", signer().dumps(homes[0]), path="/home")
        assert client.get("/home").status_code == 200
        assert COOKIE in client.cookies
        assert client.get("/home", params={"token": signer().dumps(homes[0])}).status_code == 200
        for page in ("bookings", "tickets", "notices"):
            assert client.get(f"/home/{page}").status_code == 200
        with web_engine("ht_staff").connect() as conn:
            assert conn.scalars(text("SELECT kapt_code FROM complex")).all() == ["HANTONG-DEMO"]
            ticket = conn.scalar(text("SELECT id FROM ticket WHERE household_id=:id"), {"id": homes[0]})
        assert client.get(f"/home/tickets/{ticket}").status_code == 200
        client.get("/home", params={"token": signer().dumps(homes[1])})
        assert client.get(f"/home/tickets/{ticket}").status_code == 404
        login = client.get("/staff/login")
        csrf = re.search(r'name="csrf" value="([^"]+)"', login.text)[1]
        client.post("/staff/login", data={"csrf": csrf, "password": os.environ["STAFF_PASSWORD"]})
        for page in ("tickets", f"tickets/{ticket}", "requests", "notices"):
            assert client.get(f"/staff/{page}", follow_redirects=False).status_code == 200
