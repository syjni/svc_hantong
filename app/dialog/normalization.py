import re

ROOMS = r"화장실|욕실|주방|부엌|베란다|거실|안방|작은방|큰방|다용도실|현관|복도"
VERTICAL_PARTS = {"위": "천장", "밑": "바닥", "아래": "바닥"}
VERTICAL = re.compile(rf"^(?:(?P<room>{ROOMS}|방)\s*|(?P<place>.+?)\s+)?(?P<part>위|밑|아래)$")
CONTINUOUS = re.compile(r"질질|줄줄|계속")
INTERMITTENT = re.compile(r"한\s*방울\s*씩|가끔")
EXPLICIT_AMOUNT = re.compile(r"조금씩|많이|콸콸")
SPEECH_PAUSE = re.compile(r"\s*(?:…+|\.{2,})\s*")
LEADING_FILLER = re.compile(r"^(?:(?:아|어|음|저|저기|그|네|예)[,\s]+)+")
OBSERVATION_ENDINGS = (
    ("반응이 없어요", "반응 없음"), ("쌓여요", "쌓임"), ("붙어요", "붙음"),
    ("것 같아요", "것 같음"), ("것 같아", "것 같음"), ("빠졌어요", "빠짐"),
    ("일어나 있어요", "일어나 있음"), ("일어나 있어", "일어나 있음"),
    ("물이 묻어나요", "물이 묻어남"),
    ("꺼져요", "꺼짐"), ("켜져요", "켜짐"), ("열려요", "열림"),
    ("밀려요", "밀림"), ("헛돌아요", "헛돎"), ("떠요", "뜸"),
    ("커져요", "커짐"), ("떨어져요", "떨어짐"),
)


def extraction_text(value: str) -> str:
    return LEADING_FILLER.sub("", SPEECH_PAUSE.sub(" ", value).strip()).strip()


def report_observation(value: str) -> str:
    """Use written ticket endings while preserving qualification and polarity."""
    text = extraction_text(value).rstrip(" .!?。？！")
    for spoken, written in OBSERVATION_ENDINGS:
        if text.endswith(spoken):
            return text.removesuffix(spoken) + written
    return text or value


def normalize_location(value: str) -> str:
    value = re.sub(r"(쪽)?(?:이에요|이예요|예요|이요|입니다|이야|요)$", lambda m: m[1] or "", value.rstrip(" .!?。？！…"))
    if match := VERTICAL.fullmatch(value):
        part = match["part"]
        if place := match["place"]:
            return f"{place} {'위' if part == '위' else '아래'}"
        return " ".join(piece for piece in (match["room"], VERTICAL_PARTS[part]) if piece)
    return value


def severity_from_text(text: str) -> str | None:
    continuous, intermittent = bool(CONTINUOUS.search(text)), bool(INTERMITTENT.search(text))
    if continuous == intermittent:
        return None
    frequency = "계속" if continuous else "가끔"
    if amount := EXPLICIT_AMOUNT.search(text):
        return f"{amount[0]} {frequency}"
    return frequency
