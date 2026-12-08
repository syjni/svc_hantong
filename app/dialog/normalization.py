import re

ROOMS = r"화장실|욕실|주방|부엌|베란다|거실|안방|작은방|현관|복도"
VERTICAL_PARTS = {"위": "천장", "밑": "바닥", "아래": "바닥"}
VERTICAL = re.compile(rf"^(?:(?P<room>{ROOMS}|방)\s*|(?P<place>.+?)\s+)?(?P<part>위|밑|아래)$")
CONTINUOUS = re.compile(r"질질|줄줄|계속")
INTERMITTENT = re.compile(r"한\s*방울\s*씩|가끔")


def normalize_location(value: str) -> str:
    if match := VERTICAL.fullmatch(value.rstrip(" .!?。？！")):
        return " ".join(part for part in (match["room"] or match["place"], VERTICAL_PARTS[match["part"]]) if part)
    return value


def severity_from_text(text: str) -> str | None:
    continuous, intermittent = bool(CONTINUOUS.search(text)), bool(INTERMITTENT.search(text))
    if continuous == intermittent:
        return None
    return "계속" if continuous else "가끔"
