from unicodedata import normalize

DIGIT_SOUNDS = "영일이삼사오육칠팔구"


def spoken_won(amount: int) -> str:
    if amount == 0:
        return "영 원"
    words = []
    remaining = abs(amount)
    for size, label in ((100_000_000, "억"), (10_000, "만"), (1, "")):
        group, remaining = divmod(remaining, size)
        if not group:
            continue
        parts = []
        for place, unit in ((1000, "천"), (100, "백"), (10, "십"), (1, "")):
            digit, group = divmod(group, place)
            if digit:
                parts.append((DIGIT_SOUNDS[digit] if digit != 1 or not unit else "") + unit)
        words.append(("" if label == "만" and parts == ["일"] else "".join(parts)) + label)
    sign = "마이너스 " if amount < 0 else ""
    return f"{sign}{' '.join(words)} 원"


def with_particle(word: str, after_consonant: str, after_vowel: str) -> str:
    """Attach a particle using the pronunciation of the final letter or digit."""
    word = word.rstrip()
    last = next((char for char in reversed(normalize("NFC", word)) if char.isalnum()), "")
    if last and last in "0123456789":
        last = DIGIT_SOUNDS[int(last)]
    has_batchim = "가" <= last <= "힣" and (ord(last) - ord("가")) % 28 != 0
    return word + (after_consonant if has_batchim else after_vowel)
