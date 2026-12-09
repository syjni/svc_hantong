import re

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db.models import Complex, Household
from seed.csv_data import CSVRow

BUILDINGS = ("101", "102", "103", "104", "105")
SAMPLE_UNITS = {
    "101": ("101", "1203"),
    "102": ("102", "801"),
    "103": ("103", "702"),
    "104": ("104", "301"),
    "105": ("101", "1504"),
}


def ticket_household(row: CSVRow) -> tuple[str, str]:
    building, unit = row.required("building"), row.required("unit")
    if building not in BUILDINGS:
        raise row.error("building must be between 101 and 105")
    if not re.fullmatch(r"(?:[1-9]|1[0-5])0[1-4]", unit):
        raise row.error("unit must identify floor 1–15 and unit 01–04")
    return building, unit


def make_complex(
    session: Session, tickets: list[CSVRow]
) -> tuple[int, dict[tuple[str, str], int]]:
    # The schema has no unique complex code. Serialize imports before looking it up.
    session.execute(text("LOCK TABLE complex IN SHARE ROW EXCLUSIVE MODE"))
    complex_ = session.scalars(select(Complex).where(Complex.kapt_code == "HANTONG-DEMO")).one_or_none()
    if complex_ is None:
        complex_ = Complex(name="한빛마을", kapt_code="HANTONG-DEMO", office_phone="010-0000-0000")
        session.add(complex_)
        session.flush()

    households = {
        (household.building, household.unit): household
        for household in session.scalars(
            select(Household).where(Household.complex_id == complex_.id)
        )
    }
    addresses = {(building, unit) for building, units in SAMPLE_UNITS.items() for unit in units}
    contact_phones = {}
    phone_addresses = {}
    for row in tickets:
        address = ticket_household(row)
        addresses.add(address)
        phone = row.values["contact_phone"].strip()
        if not phone:
            continue
        if not re.fullmatch(r"010-0000-[0-9]{4}", phone):
            raise row.error("contact_phone must use the fictional 010-0000-xxxx format")
        if contact_phones.get(address, phone) != phone:
            raise row.error("contact_phone conflicts with another ticket for this household")
        if phone_addresses.get(phone, address) != address:
            raise row.error("contact_phone is assigned to two households")
        contact_phones[address] = phone
        phone_addresses[phone] = address

    used_phones = set(contact_phones.values())
    used_phones.update(household.mobile_phone for household in households.values())
    available = (
        phone for number in range(9999, 0, -1)
        if (phone := f"010-0000-{number:04d}") not in used_phones
    )
    for address in sorted(addresses | households.keys()):
        household = households.get(address)
        if household is None:
            household = Household(
                complex_id=complex_.id, building=address[0], unit=address[1],
                notice_sms_consent=address == ("101", "1203") and contact_phones.get(address) == "010-0000-1203",
            )
            session.add(household)
            households[address] = household
        if address in contact_phones:
            household.mobile_phone = contact_phones[address]
        elif not household.mobile_phone or household.mobile_phone in phone_addresses:
            household.mobile_phone = next(available)
        if address == ("101", "1203") and not household.home_phone:
            household.home_phone = "02-0000-1203"

    session.flush()
    return complex_.id, {address: household.id for address, household in households.items()}
