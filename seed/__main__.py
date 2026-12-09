import argparse
from datetime import datetime
from pathlib import Path

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.actions.deadline import KST
from app.db.models import Fee
from app.db.session import get_engine
from seed.csv_data import CSVError, load_kit
from seed.make_complex import make_complex
from seed.make_home import make_home
from seed.make_notices import make_notices
from seed.make_tickets import make_tickets
from seed.reset_tickets import clear_seed_sms, delete_simulated_calls


def main() -> None:
    parser = argparse.ArgumentParser(description="Load Hantong's fictional demo data kit.")
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).with_name("data"))
    parser.add_argument("--reset-demo-tickets", action="store_true", help="Remove ended demo simulator/test calls and restore tickets from CSV.")
    options = parser.parse_args()
    try:
        kit = load_kit(options.data_dir)
        if options.reset_demo_tickets and not kit.get("tickets"):
            parser.error("--reset-demo-tickets requires tickets.csv with at least one row")
        with Session(get_engine()) as session, session.begin():
            complex_id, households = make_complex(session, kit.get("tickets", []))
            if options.reset_demo_tickets:
                calls, removed = delete_simulated_calls(session, complex_id)
                restored = make_tickets(session, households, kit["tickets"], restore=True)
                clear_seed_sms(session, complex_id, [row.required("ticket_no") for row in kit["tickets"]])
            else:
                notices = make_notices(session, complex_id, kit.get("notices", []))
                tickets = make_tickets(session, households, kit.get("tickets", []))
                month = datetime.now(KST).date().replace(day=1)
                if options.data_dir == Path(__file__).with_name("data"):
                    make_home(session, households[("101", "1203")])
                session.execute(
                    insert(Fee).values(
                        household_id=households[("101", "1203")], bill_month=month, amount=153_000, due_date=month.replace(day=25),
                    ).on_conflict_do_nothing(index_elements=["household_id", "bill_month"])
                )
    except (OSError, CSVError) as exc:
        parser.exit(1, f"{exc}\n")

    if options.reset_demo_tickets:
        print(f"Removed demo calls: {calls}; removed demo tickets: {removed}; restored seed tickets: {restored}")
        return
    print(f"Demo households: {len(households)}; inserted notices: {notices}; inserted tickets: {tickets}")
    for name, rows in kit.items():
        if name not in {"notices", "tickets"}:
            print(f"{name}.csv: read {len(rows)} rows for testing")


if __name__ == "__main__":
    main()
