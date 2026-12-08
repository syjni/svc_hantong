import argparse
from pathlib import Path

from sqlalchemy.orm import Session

from app.db.session import get_engine
from seed.csv_data import CSVError, load_kit
from seed.make_complex import make_complex
from seed.make_notices import make_notices
from seed.make_tickets import make_tickets


def main() -> None:
    parser = argparse.ArgumentParser(description="Load Hantong's fictional demo data kit.")
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).with_name("data"))
    options = parser.parse_args()
    try:
        kit = load_kit(options.data_dir)
        with Session(get_engine()) as session, session.begin():
            complex_id, households = make_complex(session, kit.get("tickets", []))
            notices = make_notices(session, complex_id, kit.get("notices", []))
            tickets = make_tickets(session, households, kit.get("tickets", []))
    except (OSError, CSVError) as exc:
        parser.exit(1, f"{exc}\n")

    print(f"Demo households: {len(households)}; inserted notices: {notices}; inserted tickets: {tickets}")
    for name, rows in kit.items():
        if name not in {"notices", "tickets"}:
            print(f"{name}.csv: read {len(rows)} rows for testing")


if __name__ == "__main__":
    main()
