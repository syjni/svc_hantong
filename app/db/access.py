"""Restricted web connections. Never fall back to the maintenance credentials."""
import hashlib
import hmac
import os
from functools import lru_cache

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

ROLES = ("ht_home", "ht_voice", "ht_staff")


def derive(label: str) -> str:
    key = os.environ.get("WEB_DB_KEY", "").strip()
    if len(key) < 32:
        raise RuntimeError("WEB_DB_KEY must contain at least 32 random characters")
    return hmac.new(key.encode(), label.encode(), hashlib.sha256).hexdigest()


@lru_cache(maxsize=3)
def web_engine(role: str) -> Engine:
    if role not in ROLES:
        raise ValueError("Unknown web role")
    url = make_url(os.environ["WEB_DATABASE_URL"])
    if url.username or url.password or url.query.keys() & {"user", "password", "service", "options"}:
        raise ValueError("WEB_DATABASE_URL must not contain credentials or role overrides")
    return create_engine(url.set(username=role, password=derive(role)), hide_parameters=True, pool_pre_ping=True)


class HouseholdSession(Session):
    """Set a new proof even after a commit or a pooled connection change."""


@event.listens_for(HouseholdSession, "after_begin")
def bind_home(session, transaction, connection):
    if transaction.nested:
        return
    home = session.info.get("household_id")
    if type(home) is not int or home <= 0:
        raise ValueError("A verified household is required")
    role, xid = connection.execute(text("SELECT session_user, pg_current_xact_id()::text")).one()
    if role not in ("ht_home", "ht_voice"):
        raise RuntimeError("Invalid database role for household session")
    payload = f"{role}/{xid}/{home}".encode()
    proof = hmac.new(derive("scope").encode(), payload, hashlib.sha256).hexdigest()
    connection.execute(text(
        "SELECT set_config('ht.home', :home, true), set_config('ht.proof', :proof, true)"
    ), {"home": str(home), "proof": proof})
