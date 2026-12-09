from datetime import date

from sqlalchemy import and_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.actions.deadline import due_date
from app.db.models import Ticket
from app.safety.hazards import hazard_rules
from seed.csv_data import CSVRow
from seed.make_complex import ticket_household

OPTIONAL_TEXT_FIELDS = (
    "location", "symptom", "defect_type", "started_at_raw", "severity", "hazard_nearby",
    "access_note", "visit_preference", "staff_note",
)


def make_tickets(
    session: Session, households: dict[tuple[str, str], int], rows: list[CSVRow], *, restore: bool = False,
) -> int:
    values = []
    for row in rows:
        received_at = row.timestamp("received_at", required=True)
        status = row.required("status")
        if status not in {"RECEIVED", "NEEDS_INFO", "SCHEDULED", "DONE"}:
            raise row.error("invalid ticket status")
        try:
            started_at = date.fromisoformat(row.values["started_at"]) if row.values["started_at"] else None
        except ValueError as exc:
            raise row.error("started_at must be an ISO date") from exc
        needs_site_check = row.values["needs_site_check"].strip().lower()
        if needs_site_check not in {"", "true", "false"}:
            raise row.error("needs_site_check must be true or false")
        hazard_type = row.values.get("hazard_type", "").strip() or None
        if hazard_type and not any(rule.id == hazard_type for rule in hazard_rules()):
            raise row.error("invalid hazard_type")
        updated_at = row.timestamp("updated_at") if "updated_at" in row.values else None

        values.append(
            {
                **{field: row.values[field] or None for field in OPTIONAL_TEXT_FIELDS},
                "ticket_no": row.required("ticket_no"),
                "household_id": households[ticket_household(row)],
                "started_at": started_at,
                "needs_site_check": needs_site_check == "true",
                "missing_fields": [
                    name.strip()
                    for name in row.values["missing_fields"].split("|")
                    if name.strip()
                ],
                "status": status,
                "urgent": hazard_type is not None,
                "hazard_type": hazard_type,
                "received_at": received_at,
                "due_date": due_date(received_at),
                "visit_at": row.timestamp("visit_at"),
                "updated_at": updated_at or received_at,
            }
        )
    if not values:
        return 0

    statement = insert(Ticket).values(values)
    if restore:
        statement = statement.on_conflict_do_update(
            index_elements=[Ticket.ticket_no],
            set_={key: statement.excluded[key] for key in values[0] if key != "ticket_no"},
            where=and_(Ticket.call_id.is_(None), Ticket.household_id == statement.excluded.household_id),
        )
    else:
        statement = statement.on_conflict_do_nothing(index_elements=[Ticket.ticket_no])
    return len(session.scalars(statement.returning(Ticket.id)).all())
