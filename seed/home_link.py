"""Issue a one-day demo link without sending an SMS."""
import os

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Complex, Household
from app.db.session import get_engine
from app.home import signer


def demo_token() -> str:
    if len(os.getenv("HOME_LINK_SECRET", "").strip()) < 32:
        raise SystemExit("Set a random HOME_LINK_SECRET of at least 32 characters in .env first.")
    with Session(get_engine()) as db:
        household_id = db.scalars(select(Household.id).join(Complex).where(
            Complex.kapt_code == "HANTONG-DEMO", Household.building == "101", Household.unit == "1203",
        )).one()
        return signer().dumps(household_id)


if __name__ == "__main__":
    print(f"/home?token={demo_token()}")
