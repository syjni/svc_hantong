from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Notice
from seed.csv_data import CSVRow
from seed.make_complex import BUILDINGS


def make_notices(session: Session, complex_id: int, rows: list[CSVRow]) -> int:
    existing = {
        (notice.building, notice.title, notice.created_at)
        for notice in session.scalars(select(Notice).where(Notice.complex_id == complex_id))
    }
    added = 0
    for row in rows:
        building = row.values["building"].strip()
        if building not in ("", "ALL", *BUILDINGS):
            raise row.error("building must be ALL or a building between 101 and 105")
        building = None if building in ("", "ALL") else building
        status = row.required("status")
        if status not in {"ONGOING", "SCHEDULED", "ENDED", "STALE"}:
            raise row.error("invalid notice status")
        title = row.required("title")
        created_at = row.timestamp("created_at", required=True)
        key = (building, title, created_at)
        if key in existing:
            continue

        session.add(
            Notice(
                complex_id=complex_id,
                topic=row.required("topic"),
                building=building,
                title=title,
                body=row.required("body"),
                starts_at=row.timestamp("starts_at"),
                ends_at=row.timestamp("ends_at"),
                created_at=created_at,
                updated_at=row.timestamp("updated_at") or created_at,
                is_active=status != "ENDED",
            )
        )
        existing.add(key)
        added += 1
    return added
