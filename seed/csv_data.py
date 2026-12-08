import csv
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from app.actions.deadline import KST

KIT_FIELDS = {
    "notices": (
        "id", "topic", "building", "title", "body", "starts_at", "ends_at",
        "created_at", "updated_at", "status", "sms_text", "notes", "reviewed",
    ),
    "tickets": (
        "ticket_no", "building", "unit", "contact_phone", "location", "symptom",
        "defect_type", "started_at", "started_at_raw", "severity", "hazard_nearby",
        "access_note", "visit_preference", "needs_site_check", "missing_fields",
        "status", "received_at", "visit_at", "staff_note", "notes", "reviewed",
    ),
    "personas": ("id", "code", "reviewed"),
    "risk_terms": ("id", "category", "phrase", "reviewed"),
    "life_words": ("id", "word", "reviewed"),
    "confuse_pairs": ("id", "said_as", "maybe_actual", "reviewed"),
    "scenarios": ("id", "persona", "expected_slots", "reviewed"),
    "stt_errors": ("id", "persona", "stt_text", "expected_slots", "reviewed"),
}


class CSVError(ValueError):
    pass


@dataclass(frozen=True)
class CSVRow:
    path: Path
    line: int
    values: dict[str, str]

    def error(self, message: str) -> CSVError:
        return CSVError(f"{self.path}:{self.line}: {message}")

    def required(self, field: str) -> str:
        value = self.values[field].strip()
        if not value:
            raise self.error(f"{field} is required")
        return value

    def timestamp(self, field: str, *, required: bool = False) -> datetime | None:
        value = self.required(field) if required else self.values[field].strip()
        if not value:
            return None
        try:
            timestamp = datetime.fromisoformat(value)
        except ValueError as exc:
            raise self.error(f"{field} must be an ISO date and time") from exc
        return timestamp if timestamp.tzinfo is not None else timestamp.replace(tzinfo=KST)


def read_csv(path: Path, required_fields: Iterable[str] = ()) -> list[CSVRow]:
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source, strict=True)
        try:
            fields = next(reader, [])
            if not fields or any(not field for field in fields) or len(set(fields)) != len(fields):
                raise CSVError(f"{path}:1: CSV requires distinct, nonempty headers")
            missing_fields = set(required_fields).difference(fields)
            if missing_fields:
                names = ", ".join(sorted(missing_fields))
                raise CSVError(f"{path}:1: missing columns: {names}")

            rows = []
            for values in reader:
                if not values:
                    continue
                if len(values) != len(fields):
                    raise CSVError(f"{path}:{reader.line_num}: expected {len(fields)} columns")
                rows.append(CSVRow(path, reader.line_num, dict(zip(fields, values, strict=True))))
            return rows
        except (UnicodeDecodeError, csv.Error) as exc:
            raise CSVError(f"{path}:{reader.line_num}: invalid UTF-8 CSV") from exc


def load_kit(directory: Path) -> dict[str, list[CSVRow]]:
    files = {}
    for name, fields in KIT_FIELDS.items():
        path = directory / f"{name}.csv"
        if path.is_file():
            files[name] = read_csv(path, fields)
    if not files:
        raise CSVError(f"{directory}: no data kit CSV files found")
    return files
