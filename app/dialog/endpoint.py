import re

FILLER_WORD = r"(?:어+|음+|으음+|아+|에+|그+|저기|그게|그러니까)"
FILLER_ONLY = re.compile(rf"{FILLER_WORD}(?:[\s,.!?…·~。？！]+{FILLER_WORD})*")
TRAILING_FILLER = re.compile(rf"(?:^|[\s,.!?…·~]){FILLER_WORD}$")
TRAILING_CONNECTOR = re.compile(r"(?:는데|은데|인데|고요|하고|해서|라서|(?<!습)니까|려고|고서|다가|말고|같은데)$")


def hesitation_only(text: str) -> bool:
    return bool(FILLER_ONLY.fullmatch(text.strip(" \t\r\n,.!?…·~。？！")))


def unfinished_utterance(text: str) -> bool:
    tail = text.strip(" \t\r\n,.!?…·~。？！")
    return bool(TRAILING_FILLER.search(tail) or (not text.rstrip().endswith(("?", "？")) and TRAILING_CONNECTOR.search(tail)))
