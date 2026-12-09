from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Complex

APP_DIRECTORY = Path(__file__).parent
SHARED_TEMPLATES = APP_DIRECTORY / "templates"


def demo_complex_name(db: Session) -> str | None:
    return db.scalar(select(Complex.name).where(Complex.kapt_code == "HANTONG-DEMO"))
