"""Issue a one-day demo link without sending an SMS."""
import os

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Complex, Household
from app.db.session import get_engine
from app.home import signer


def main():
    if not os.getenv("HOME_LINK_SECRET", "").strip():
        raise SystemExit("Set HOME_LINK_SECRET in .env and recreate the app first.")
    with Session(get_engine()) as db:
        household_id = db.scalars(select(Household.id).join(Complex).where(
            Complex.kapt_code == "HANTONG-DEMO", Household.building == "101", Household.unit == "1203",
        )).one()
        print(f"/home?token={signer().dumps(household_id)}")


if __name__ == "__main__":
    main()
