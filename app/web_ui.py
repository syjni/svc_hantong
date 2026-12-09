import os
import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Complex, ExtensionRequest

APP_DIRECTORY = Path(__file__).parent
SHARED_TEMPLATES = APP_DIRECTORY / "templates"


def matches_public_host(host: str) -> bool:
    base_url = os.getenv("PUBLIC_BASE_URL", "").strip().removesuffix("/")
    return bool(host) and base_url == f"https://{host}"


def demo_complex_name(db: Session) -> str | None:
    return db.scalar(select(Complex.name).where(Complex.kapt_code == "HANTONG-DEMO"))


KINDS = {"reservation": "예약", "service": "생활 서비스", "vehicle": "차량"}


def request_detail(item: ExtensionRequest) -> str | None:
    if item.kind != "service" or not item.detail:
        return item.detail
    detail = item.detail.rstrip()
    phrase = detail.rstrip(".!?…")
    if phrase.endswith(("필요", "중요", "수요", "주요", "개요", "해요", "세요", "아요", "어요", "예요", "에요")):
        return detail
    return re.sub(r"\s*요(?=[.!?…]*$)", "", detail)
