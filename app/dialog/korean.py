from unicodedata import normalize

DIGIT_SOUNDS = "영일이삼사오육칠팔구"


def with_particle(word: str, after_consonant: str, after_vowel: str) -> str:
    """Attach a particle using the pronunciation of the final letter or digit."""
    word = word.rstrip()
    last = next((char for char in reversed(normalize("NFC", word)) if char.isalnum()), "")
    if last and last in "0123456789":
        last = DIGIT_SOUNDS[int(last)]
    has_batchim = "가" <= last <= "힣" and (ord(last) - ord("가")) % 28 != 0
    return word + (after_consonant if has_batchim else after_vowel)
