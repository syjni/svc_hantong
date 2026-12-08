import re

from app.dialog.address import DIGITS, korean_number
from app.dialog.korean import DIGIT_SOUNDS

SPOKEN_DIGITS = {**DIGITS, **{str(value): value for value in range(10)}}
DIGIT = "0-9" + "".join(DIGITS)
PLATE = re.compile(
    rf"(?<![{DIGIT}십백])(?P<head>[{DIGIT}십백](?:\s*[{DIGIT}십백]){{0,5}})\s*"
    rf"(?P<letter>[가나다라마바바사자아거너더러머버서어저고노도로모보소오조구누두루무부수우주배하허호])\s*"
    rf"(?P<tail>(?:[{DIGIT}]\s*){{3}}[{DIGIT}])"
    r"(?=(?:이에요|예요|이요|요|입니다|으로|로|을|를|은|는)?(?:\s|[,.!?。？！]|$))"
)


def parse_plate(utterance: str) -> str | None:
    for match in PLATE.finditer(utterance):
        head = "".join(match["head"].split())
        if all(char in SPOKEN_DIGITS for char in head):
            prefix = "".join(str(SPOKEN_DIGITS[char]) for char in head)
        else:
            number = korean_number(head)
            prefix = str(number) if number is not None else ""
        if len(prefix) not in {2, 3}:
            continue
        tail = "".join(str(SPOKEN_DIGITS[char]) for char in match["tail"] if not char.isspace())
        return prefix + match["letter"] + tail
    return None


def spoken_plate(plate: str) -> str:
    return ", ".join(DIGIT_SOUNDS[int(char)] if char.isascii() and char.isdigit() else char for char in plate)
