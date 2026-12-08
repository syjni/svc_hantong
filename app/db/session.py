from functools import lru_cache

from sqlalchemy import Engine, create_engine

from app.settings import get_database_url


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    return create_engine(get_database_url(), pool_pre_ping=True)
