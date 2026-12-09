import re
from dataclasses import dataclass
from unicodedata import normalize

DIGITS = dict(zip("영일이삼사오육칠팔구", range(10))) | {"공": 0}
UNITS = {"십": 10, "백": 100, "천": 1000}
NUMBER = "0-9영공일이삼사오육칠팔구십백천만"
PART = re.compile(rf"(?:(?<![가-힣0-9])|(?<=동))(?P<value>[{NUMBER}](?:\s*[{NUMBER}])*)\s*(?P<kind>동|호)(?!호|선)")


def _group(text: str) -> int | None:
    if not text:
        return 0
    if text.isascii() and text.isdecimal():
        return int(text) if len(text) <= 5 else None
    digits = {**DIGITS, **{str(number): number for number in range(10)}}
    if all(char in digits for char in text):
        return int("".join(str(digits[char]) for char in text)) if len(text) <= 5 else None
    total, previous, pending = 0, 10000, None
    for char in text:
        if char in digits and pending is None:
            pending = digits[char]
        elif char in UNITS and UNITS[char] < previous and pending != 0:
            previous = UNITS[char]
            total += (1 if pending is None else pending) * previous
            pending = None
        else:
            return None
    return total + (pending or 0)


def korean_number(text: str) -> int | None:
    compact = "".join(text.split())
    if not compact:
        return None
    groups = compact.split("만")
    if len(groups) == 1:
        return _group(compact)
    if len(groups) == 2:
        upper, lower = _group(groups[0] or "일"), _group(groups[1])
        if upper is not None and lower is not None and 1 <= upper <= 9 and lower < 10000:
            return upper * 10000 + lower
    return None


@dataclass(frozen=True)
class Address:
    building: str | None = None
    unit: str | None = None

    def differs_from(self, home: tuple[str, str]) -> bool:
        return (self.building is not None and self.building != home[0]) or (self.unit is not None and self.unit != home[1])


def _parts(text: str):
    for match in PART.finditer(text):
        value = korean_number(match["value"])
        limit = 9999 if match["kind"] == "동" else 99999
        if value is not None and 0 < value <= limit:
            yield match, str(value)


def addresses_in(text: str) -> tuple[Address, ...]:
    text = normalize("NFKC", text)
    found = []
    previous_end = None
    for part, value in _parts(text):
        if part["kind"] == "동":
            found.append(Address(building=value))
        elif previous_end is not None and not text[previous_end:part.start()].strip(" ,") and found[-1].unit is None:
            found[-1] = Address(found[-1].building, value)
        else:
            found.append(Address(unit=value))
        previous_end = part.end()
    return tuple(found)


def without_addresses(text: str) -> str:
    text = normalize("NFKC", text)
    for part, _ in reversed(tuple(_parts(text))):
        text = text[:part.start()] + " " + text[part.end():]
    return " ".join(text.split())
