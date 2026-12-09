import os


def get_database_url() -> str:
    return os.environ["DATABASE_URL"]


def get_notice_stale_hours() -> int:
    return int(os.getenv("NOTICE_STALE_HOURS", "24"))
