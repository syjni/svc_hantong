import re
from dataclasses import dataclass
from enum import StrEnum
from functools import cache

from pydantic import BaseModel

from app.safety.config import compact, load_rules

CLAUSE_BREAK = re.compile(r"[,.!?;\n。！？]+|(?:지만|는데|으나)\s*")
WATER_WORD = re.compile(r"(?<![가-힣])물(?:이|은|도|을|에|과|까지|만)?(?![가-힣])")
WATER_CONTACT = re.compile(r"닿|들어|떨어|흘러|고였|젖")
NEGATION = re.compile(
    r"(?:안(?:나|났|닿|보이|보여|튀|느껴|새|샜|타|들어|있|생겼|떨어|흘러)|"
    r"(?:지|진|지는|지도)않|없|아니(?:에요|예요|야|고|라는|라고)|못(?:느껴|봤|보))"
)
UNCERTAIN_NEGATION = re.compile(r"(?:않|안|없|아니).{0,16}(?:않|안|없|아니)|는지|모르")
SILENT_WATER_NEGATION = (
    "안닿", "닿지않", "닿지는않", "없", "안들어", "들어가지않",
    "안떨어", "떨어지지않", "안흘러", "흘러가지않", "새지않", "접촉하지않",
)
CONFIRMED_NEGATION = re.compile(
    r"(?:네|예|응)?(?:안(?:나요|났어요|보여요|닿아요|튀어요|새요)|없어요|없습니다)"
)
AFFIRMATION = frozenset({"네", "예", "응", "맞아요", "네맞아요", "예맞아요", "맞습니다"})
COORDINATED = frozenset({"이나", "나", "또는", "및", "와", "과", "랑", "이랑", "및또는"})


class HazardRule(BaseModel):
    id: str
    category: str
    patterns: tuple[str, ...]
    require_any: tuple[str, ...]
    confirmation: str | None
    message: str


class RiskAction(StrEnum):
    HANDOFF = "HANDOFF"
    CONFIRM = "CONFIRM"
    CLEARED = "CLEARED"
    NO_CONTACT = "NO_CONTACT"


@dataclass(frozen=True)
class RiskDecision:
    action: RiskAction
    rule: HazardRule


@cache
def hazard_rules() -> tuple[HazardRule, ...]:
    return tuple(HazardRule.model_validate(rule) for rule in load_rules("hazard_ko.yaml"))


def _mentions_water(clause: str, rule: HazardRule) -> bool:
    return bool(
        WATER_WORD.search(clause)
        or any(compact(term) in compact(clause) for term in rule.patterns if term != "물")
    )


def _matches(clause: str, water_context: bool) -> list[RiskDecision]:
    text = compact(clause)
    hits: list[tuple[int, int, HazardRule]] = []
    for rule in hazard_rules():
        if rule.require_any:
            locations = [
                (match.start(), match.end(), rule)
                for term in rule.require_any
                for match in re.finditer(re.escape(compact(term)), text)
            ]
            if locations and (water_context or _mentions_water(clause, rule)):
                hits.extend(locations)
            continue
        hits.extend(
            (match.start(), match.end(), rule)
            for term in rule.patterns
            for match in re.finditer(re.escape(compact(term)), text)
        )

    hits.sort(key=lambda hit: (hit[0], -hit[1]))
    decisions = []
    for index, (start, end, rule) in enumerate(hits):
        # A following expression in the same clause can have a different polarity.
        tail = next(
            (hit[0] for hit in hits[index + 1:] if hit[0] >= end and text[end:hit[0]] not in COORDINATED),
            len(text),
        )
        related = text[start:tail]
        # Water can precede the electrical noun in the same clause.
        if rule.id == "water_electric" and len(hits) == 1:
            related = text
        negation = NEGATION.search(related)
        if negation and not UNCERTAIN_NEGATION.search(related):
            if rule.confirmation is not None:
                action = RiskAction.CONFIRM
            elif any(marker in related for marker in SILENT_WATER_NEGATION):
                action = RiskAction.NO_CONTACT
            else:
                action = RiskAction.HANDOFF
        else:
            action = RiskAction.HANDOFF
        decisions.append(RiskDecision(action, rule))
    return decisions


def inspect_risk(raw: str, *, water_context: bool = False) -> RiskDecision | None:
    # Preserve a negation at the end of a compound clause before splitting it.
    normalized = raw.replace("없고", "없어요,").replace("않고", "않아요,")
    water_rule = next(rule for rule in hazard_rules() if rule.id == "water_electric")
    candidates = []
    nearby_water = False
    for clause in filter(str.strip, CLAUSE_BREAK.split(normalized)):
        carry_water = nearby_water and bool(WATER_CONTACT.search(clause))
        candidates.extend(_matches(clause, water_context or carry_water))
        nearby_water = _mentions_water(clause, water_rule)
    for action in (RiskAction.HANDOFF, RiskAction.CONFIRM, RiskAction.NO_CONTACT):
        for rule in hazard_rules():
            if found := next(
                (item for item in candidates if item.action == action and item.rule.id == rule.id),
                None,
            ):
                return found
    return None


class HazardGate:
    def __init__(self) -> None:
        self.pending: HazardRule | None = None

    def inspect(self, raw: str, *, water_context: bool = False) -> RiskDecision | None:
        candidate = inspect_risk(raw, water_context=water_context)
        if self.pending is not None:
            rule, self.pending = self.pending, None
            if candidate and candidate.action == RiskAction.HANDOFF:
                return candidate
            answer = compact(raw.strip().rstrip(" .!?。？！")).replace(",", "")
            if (
                answer in AFFIRMATION
                or CONFIRMED_NEGATION.fullmatch(answer)
                or (candidate and candidate.rule == rule and candidate.action == RiskAction.CONFIRM)
            ):
                return RiskDecision(RiskAction.CLEARED, rule)
            return RiskDecision(RiskAction.HANDOFF, rule)

        if candidate and candidate.action == RiskAction.CONFIRM:
            self.pending = candidate.rule
        return candidate
