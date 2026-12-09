import re
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from unicodedata import normalize

from pydantic import BaseModel

from app.actions.lookups import STATUS_QUERY
from app.dialog.address import addresses_in
from app.llm.rules import LEAK_REPORT
from app.safety.config import compact, load_rules

MASK = "[숫자 가림]"
NUMBER = re.compile(r"(?<!\d)(?:\d[\s.\-‐‑–]*){9,}\d(?!\d)")
LABELED_NUMBER = re.compile(r"\d+(?:[\s.\-‐‑–]+\d+)*")
SPOKEN_DIGITS = re.compile(r"(?:[영공일이삼사오육칠팔구][\s.\-‐‑–]*){4,}")
ADDRESS_CONFIRMATION = "말씀하신 동·호가 발신 세대와 달라요. 등록된 세대 기준으로 진행할까요?"
INVISIBLE = str.maketrans("", "", "\u200b\u200c\u200d\ufeff")
UPSTAIRS_LEAK_SOURCE = re.compile(
    r"(?:위층|윗집)(?:\s*(?:쪽\s*)?(?:에서|으로부터)|(?=\s|누수|물))"
    rf"(?=[^,.!?;\n。？！]{{0,20}}?(?:{LEAK_REPORT.pattern}))"
)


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
    ADDRESS_MISMATCH = "ADDRESS_MISMATCH"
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


def _is_other_household_lookup(text: str, *, status_query: bool, mismatch: bool, rules: PrivacyRules) -> bool:
    searchable = compact(text)
    if not _contains(searchable, rules.other_households):
        return False
    if not status_query or mismatch or not (source := UPSTAIRS_LEAK_SOURCE.search(text)):
        return True
    without_source = compact(text[:source.start()] + text[source.end():])
    return _contains(without_source, rules.other_households) or any(
        compact(term) in searchable for term in rules.requests
        if term not in rules.status_requests and not STATUS_QUERY.search(term)
    )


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
    requests_info = _contains(searchable, rules.requests)
    addresses = addresses_in(safe)
    mismatch = verified_home is not None and any(address.differs_from(verified_home) for address in addresses)
    if status_query or requests_info:
        if (
            _is_other_household_lookup(text, status_query=status_query, mismatch=mismatch, rules=rules)
            or (mismatch and requests_info and not status_query)
        ):
            return PrivacyDecision(safe, PrivacyAction.OTHER_HOUSEHOLD, rules.messages.other_household)
        if verified_home is None and (status_query or addresses or _contains(searchable, rules.status_requests)):
            return PrivacyDecision(safe, PrivacyAction.UNVERIFIED, rules.messages.unverified)

    if sensitive or safe != text:
        return PrivacyDecision(safe, PrivacyAction.SENSITIVE, rules.messages.sensitive)
    if mismatch:
        return PrivacyDecision(safe, PrivacyAction.ADDRESS_MISMATCH, ADDRESS_CONFIRMATION)
    return PrivacyDecision(safe)
