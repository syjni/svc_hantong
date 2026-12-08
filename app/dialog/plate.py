import re

from app.dialog.address import DIGITS, korean_number
from app.dialog.korean import DIGIT_SOUNDS

SPOKEN_DIGITS = {**DIGITS, **{str(value): value for value in range(10)}}
DIGIT = "0-9" + "".join(DIGITS)
PLATE = re.compile(
    rf"(?<![{DIGIT}십백])(?P<head>[{DIGIT}십백](?:\s*[{DIGIT}십백]){{0,5}})\s*"
    rf"(?P<letter>[가나다라마바바사자아거너더러머버서어저고노도로모보소오조구누두루무부수우주배하허호])\s*"
    rf"(?P<tail>[{DIGIT}십백천](?:\s*[{DIGIT}십백천]){{3,7}})"
    r"(?=(?:이에요|예요|이요|요|입니다|으로|로|을|를|은|는)?(?:\s|[,.!?。？！]|$))"
)


def parse_plate(utterance: str) -> str | None:
    for match in PLATE.finditer(utterance):
        prefix = plate_digits(match["head"])
        tail = plate_digits(match["tail"])
        if len(prefix) in {2, 3} and len(tail) == 4:
            return prefix + match["letter"] + tail
    return None


def plate_digits(spoken: str) -> str:
    chars = "".join(spoken.split())
    if all(char in SPOKEN_DIGITS for char in chars):
        return "".join(str(SPOKEN_DIGITS[char]) for char in chars)
    number = korean_number(chars)
    return str(number) if number is not None else ""


def spoken_plate(plate: str) -> str:
    return ", ".join(DIGIT_SOUNDS[int(char)] if char.isascii() and char.isdigit() else char for char in plate)
