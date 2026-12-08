import re
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from unicodedata import normalize

from pydantic import BaseModel

from app.actions.lookups import STATUS_QUERY
from app.safety.config import compact, load_rules

MASK = "[숫자 가림]"
NUMBER = re.compile(r"(?<!\d)(?:\d[\s.\-‐‑–]*){9,}\d(?!\d)")
LABELED_NUMBER = re.compile(r"\d+(?:[\s.\-‐‑–]+\d+)*")
SPOKEN_DIGITS = re.compile(r"(?:[영공일이삼사오육칠팔구][\s.\-‐‑–]*){4,}")
ADDRESS = re.compile(r"(?:(?P<building>\d{2,4})동)?(?P<unit>\d{1,5})호(?!선)")
INVISIBLE = str.maketrans("", "", "\u200b\u200c\u200d\ufeff")


class PrivacyMessages(BaseModel):
    other_household: str
    unverified: str
    sensitive: str


class PrivacyRules(BaseModel):
    other_households: tuple[str, ...]
    requests: tuple[str, ...]
    status_requests: tuple[str, ...]
    sensitive_terms: tuple[str, ...]
    messages: PrivacyMessages


class PrivacyAction(StrEnum):
    OTHER_HOUSEHOLD = "OTHER_HOUSEHOLD"
    UNVERIFIED = "UNVERIFIED"
    SENSITIVE = "SENSITIVE"


@dataclass(frozen=True)
class PrivacyDecision:
    text: str
    action: PrivacyAction | None = None
    message: str = ""

    @property
    def offers_office(self) -> bool:
        return self.action in {PrivacyAction.OTHER_HOUSEHOLD, PrivacyAction.UNVERIFIED}


@cache
def privacy_rules() -> PrivacyRules:
    return PrivacyRules.model_validate(load_rules("privacy_ko.yaml"))


def _contains(text: str, terms: tuple[str, ...]) -> bool:
    return any(compact(term) in text for term in terms)


def inspect_privacy(raw: str, verified_home: tuple[str, str] | None = None) -> PrivacyDecision:
    rules = privacy_rules()
    text = normalize("NFKC", raw).translate(INVISIBLE).strip()
    searchable = compact(text)
    sensitive = _contains(searchable, rules.sensitive_terms)
    safe = NUMBER.sub(MASK, text)
    if sensitive:
        safe = LABELED_NUMBER.sub(MASK, safe)
        safe = SPOKEN_DIGITS.sub(lambda match: MASK + (" " if match[0].endswith(" ") else ""), safe)

    status_query = bool(STATUS_QUERY.search(text))
    if status_query or _contains(searchable, rules.requests):
        addresses = tuple(ADDRESS.finditer(searchable))
        other_address = any(
            verified_home is not None
            and (address["building"] or verified_home[0], address["unit"]) != verified_home
            for address in addresses
        )
        if _contains(searchable, rules.other_households) or other_address:
            return PrivacyDecision(safe, PrivacyAction.OTHER_HOUSEHOLD, rules.messages.other_household)
        if verified_home is None and (status_query or addresses or _contains(searchable, rules.status_requests)):
            return PrivacyDecision(safe, PrivacyAction.UNVERIFIED, rules.messages.unverified)

    if sensitive or safe != text:
        return PrivacyDecision(safe, PrivacyAction.SENSITIVE, rules.messages.sensitive)
    return PrivacyDecision(safe)
