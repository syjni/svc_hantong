from functools import lru_cache
import os

from sqlalchemy import Engine, create_engine

from app.settings import get_database_url
from app.db.access import web_engine


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    # Only maintenance commands receive DATABASE_URL. Web health and demo CLI
    # commands run with the same restricted login as the management dashboard.
    if not os.environ.get("DATABASE_URL"):
        return web_engine("ht_staff")
    return create_engine(get_database_url(), pool_pre_ping=True, hide_parameters=True)
