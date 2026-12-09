import re
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import cache
from unicodedata import normalize

from pydantic import BaseModel

from app.safety.config import compact, load_rules

CLAUSE_BREAK = re.compile(r"[,.!?;\n。！？]+|(?:지만|는데(?!도)|으나|(?<=말랐)고)\s*")
CONTRAST_CLAUSES = re.compile(r"([,.!?;\n。！？]+|(?:는데(?!도)|지만|으나|(?:(?<=아니)|(?<=[없않]))고)\s*)")
EXPLICIT_DENIAL = re.compile(r"(?:안(?:나|났|보이|튀|새|타|닿|있|들어가|울|내려|붙|젖)|(?:지|진|지는)않|없|아니)$")
DIRECT_DENIAL = re.compile(
    r"(?:은|는|이|가|도|에|에는|전혀|아직|지금|물)*"
    r"(?:안(?:나|났|보이|튀|새|타|닿|있|들어가|울|내려|붙|젖)|(?:나|보이|새|닿|울리|내려가|붙|젖)?(?:지|진|지는)않|없|아니고?)$"
)
WATER_WORD = re.compile(r"(?<![가-힣])물(?:이|은|도|을|에|과|까지|만)?(?![가-힣])")
WATER_CONTACT = re.compile(r"닿|들어|떨어|흘러|고였|젖")
DRIED_AFTER_CONTACT = re.compile(
    r"(?:고였|젖었)다가.*(?:지금|이제)[은는]?(?:다)?(?:말랐(?:어요|습니다|네요)?|말라(?:요|있어요)?)$"
)
WATER_FLOW = re.compile(r"누수|새(?:$|[요서고는어네지게])|샌|샜|샙|떨어|흘러|고였")
WATER_FLOW_DENIAL = re.compile(
    r"안(?:새|샜|떨어|흘러)|(?:새|떨어지|흐르)(?:지|진|지는|지도)않|누수(?:가|는|도)?(?:없|아니)"
)
ELECTRICAL_SMELL = re.compile(
    r"(?:전선|콘센트|멀티탭|차단기|두꺼비집|분전반|배전반|전등|조명)(?:주변|근처|쪽)?(?:에서|에|이|가)?타는냄새"
)
STATIC_HANDLE = re.compile(
    r"(?:문고리|손잡이)[^.!?]{0,24}?찌릿(?:찌릿)?[^.!?]{0,20}?정전기(?:예요|에요|입니다|야)(?![가-힣])"
)
RESOLVED_SMELL = re.compile(
    r"(?:어제|엊그제|지난\s*밤|아까)(?:는|에)?[\s,]*"
    r"(?:타는\s*냄새|탄\s*냄새|탄내)(?:가|는)?\s*(?:났|났었|나던)(?:는데|지만|고)[\s,]*"
    r"(?:지금|이제)(?:은|는)?[\s,]*(?:괜찮(?:아요|습니다|다|아)|(?:아무\s*)?냄새(?:는|도|가)?\s*안\s*나(?:요|네요)?)"
    r"(?![가-힣]|\s+(?:보이|보여|같|싶))"
)
NEGATION = re.compile(
    r"(?:안(?:나|났|닿|보이|보여|튀|느껴|새|샜|타|들어|있|생겼|떨어|흘러|울|내려|붙|젖)|"
    r"(?:지|진|지는|지도)않|없|아니(?:에요|예요|야|고|라는|라고)|못(?:느껴|봤|보))"
)
UNCERTAIN_NEGATION = re.compile(r"(?:않|안|없|아니).{0,16}(?:않|안|없|아니)|는지|모르")
LEADING_REJECTION = re.compile(r"^\s*(?:아니요|아뇨|아니)(?=\s|,|$)[\s,]*")
SILENT_WATER_NEGATION = (
    "안닿", "닿지않", "닿지는않", "없", "안들어", "들어가지않",
    "안떨어", "떨어지지않", "안흘러", "흘러가지않", "안새", "안샜", "새지않", "접촉하지않",
    "안젖", "젖지않", "깜빡이지않", "깜빡거리지않",
)
CONFIRMED_NEGATION = re.compile(
    r"(?:네|예|응)?(?:안(?:나요|났어요|보여요|닿아요|튀어요|새요)|없어요|없습니다)"
)
AFFIRMATION = frozenset({"네", "예", "응", "맞아요", "네맞아요", "예맞아요", "맞습니다"})
DENIAL = frozenset({"아니", "아니요", "아뇨", "아니에요", "아닙니다"})
NEARBY_AFFIRMATION = re.compile(
    r"(?:네|예|응)?(?:있어(?:요)?|있습니다|있네요|있는(?:것)?같아(?:요)?|있는것같습니다)"
)
CONTACT_AFFIRMATION = re.compile(
    r"(?:네|예|응)?(?:물[이은]?)?(?:닿아(?:요)?|닿습니다|닿네요|닿고있어요|닿는것같아요|닿는것같습니다)"
)
CONTACT_DENIAL = re.compile(
    r"(?:네|예|응|아니요|아뇨)?(?:물[이은]?)?"
    r"(?:안닿(?:아(?:요)?|습니다|는다)?|닿지(?:는)?않(?:아(?:요)?|습니다|는다))"
)
COORDINATED = frozenset({"이나", "나", "또는", "및", "와", "과", "랑", "이랑", "및또는"})


class HazardRule(BaseModel):
    id: str
    category: str
    patterns: tuple[str, ...]
    require_any: tuple[str, ...]
    confirmation: str | None
    candidate_question: str
    message: str
    regex_patterns: tuple[str, ...] = ()
    contextual_fixtures: tuple[str, ...] = ()
    candidate_patterns: tuple[str, ...] = ()
    variants: tuple[str, ...] = ()
    similar_to: tuple[str, ...] = ()


class RiskAction(StrEnum):
    HANDOFF = "HANDOFF"
    CONFIRM = "CONFIRM"
    CLEARED = "CLEARED"
    NO_CONTACT = "NO_CONTACT"


@dataclass(frozen=True)
class RiskDecision:
    action: RiskAction
    rule: HazardRule
    confirm_positive: bool = False
    fixtures_present: bool = False

    @property
    def question(self) -> str | None:
        return self.rule.candidate_question if self.confirm_positive else self.rule.confirmation


@cache
def hazard_rules() -> tuple[HazardRule, ...]:
    return tuple(HazardRule.model_validate(rule) for rule in load_rules("hazard_ko.yaml"))


@cache
def _water_electric_rule() -> HazardRule:
    return next(rule for rule in hazard_rules() if rule.id == "water_electric")


@cache
def _unrelated_water_fixture() -> re.Pattern[str]:
    fixture = "|".join(re.escape(name) for name in _water_electric_rule().require_any if " " not in name)
    return re.compile(
        rf"(?:{fixture})(?:(?:은|는|이|가)\s*(?:멀쩡하고|정상이고|문제\s*없고)"
        r"(?=\s*(?:베란다|창가|창문|욕실|화장실|주방|부엌|거실|안방|작은방|큰방)(?:에서|\s*쪽))|"
        r"(?:에서|에|에는)\s*(?:물(?:이|은)?\s*)?(?:떨어지|흐르|닿|들어가)는\s*(?:게|것이)\s*아니라)\s*"
    )


@cache
def _nearby_fixture_answer() -> re.Pattern[str]:
    fixtures = "|".join(re.escape(name) for name in _water_electric_rule().require_any if " " not in name)
    nearby = r"(?:가까이|근처|주변|(?:바로)?옆)에?"
    return re.compile(
        rf"(?:아|야|좀)*(?:네|예|응)?(?:{nearby})?(?:{fixtures})(?:은|는|이|가)?(?:{nearby})?"
        r"(?:있(?:어(?:요)?|습니다|네요|다(?:고(?:요)?|니까(?:요)?)?|잖아(?:요)?|음)?"
        r"|가까워(?:요)?|가깝(?:다|습니다)|이에요|이야)?"
    )


@cache
def _nearby_fixture_unknown() -> re.Pattern[str]:
    fixtures = "|".join(re.escape(name) for name in _water_electric_rule().require_any)
    item = rf"(?:{fixtures})"
    return re.compile(
        rf"(?:가까이|근처에|주변에)?{item}(?:(?:이나|나|또는|하고|과|와){item})*"
        r"(?:은|는|이|가)?(?:근처에|가까이|주변에)?"
        r"(?:있(?:는지)?|가까운지|가까이있는지)(?:는)?(?:잘|정확히)?"
        r"(?:모르겠(?:어요|어|습니다)|몰라(?:요)?)"
    )


def _answer_text(raw: str) -> str:
    return compact(raw.strip().rstrip(" .!?。？！")).replace(",", "")


def _mentions_water(clause: str, rule: HazardRule) -> bool:
    return bool(
        WATER_WORD.search(clause)
        or any(compact(term) in compact(clause) for term in rule.patterns if term != "물")
    )


def _polarity_text(clause: str) -> str:
    # Strip the opening interjection before removing the word boundaries.
    return compact(LEADING_REJECTION.sub("", normalize("NFKC", clause), count=1))


def _syllable_jamo(character: str) -> str:
    return normalize("NFD", character).ljust(3)


def _similar_spans(text: str, phrase: str):
    target = tuple(map(_syllable_jamo, phrase))
    for start in range(len(text) - len(phrase) + 1):
        end = start + len(phrase)
        window = text[start:end]
        if not all("가" <= char <= "힣" for char in window):
            continue
        # Require a whole configured expression with exactly one changed jamo.
        changes = sum(a != b for left, right in zip(map(_syllable_jamo, window), target) for a, b in zip(left, right))
        if changes == 1:
            yield start, end


def _matches(clause: str, water_context: bool, *, direct_denial: bool = False) -> list[RiskDecision]:
    text = _polarity_text(clause)
    electric_smells = {match.end() for match in ELECTRICAL_SMELL.finditer(text)}
    hits: list[tuple[int, int, HazardRule, bool]] = []
    for rule in hazard_rules():
        if rule.require_any:
            mentions_water = _mentions_water(clause, rule)
            has_water = water_context or mentions_water
            water_variant = not has_water and any(compact(term) in text for term in rule.variants)
            dried = bool(DRIED_AFTER_CONTACT.search(text))
            locations = [
                (match.start(), match.end(), rule, water_variant or dried)
                for term in rule.require_any
                for match in re.finditer(re.escape(compact(term)), text)
            ]
            if locations and (has_water or water_variant):
                hits.extend(locations)
            elif (
                has_water and (WATER_CONTACT.search(text) or (mentions_water and WATER_FLOW.search(text)))
                and any(compact(term) in text for term in rule.contextual_fixtures)
            ):
                hits.append((0, len(text), rule, dried))
            continue
        patterns = tuple(re.escape(compact(term)) for term in rule.patterns) + rule.regex_patterns
        hits.extend(
            (match.start(), match.end(), rule, False)
            for pattern in patterns
            for match in re.finditer(pattern, text)
            if not (rule.id == "fire_smoke" and pattern == "타는냄새" and match.end() in electric_smells)
        )
        if rule.id == "electric":
            hits.extend((match.start(), match.end(), rule, False) for match in ELECTRICAL_SMELL.finditer(text))
        exact = {(start, end) for start, end, matched, _ in hits if matched.id == rule.id}
        variants = {
            (match.start(), match.end())
            for term in (*rule.variants, *rule.candidate_patterns)
            for match in re.finditer(re.escape(compact(term)), text)
        }
        for term in rule.similar_to:
            variants.update(_similar_spans(text, compact(term)))
        hits.extend(
            (start, end, rule, True)
            for start, end in variants
            if not any(exact_start == start and end <= exact_end for exact_start, exact_end in exact)
        )

    hits.sort(key=lambda hit: (hit[0], -hit[1], hit[3]))
    decisions = []
    for index, (start, end, rule, approximate) in enumerate(hits):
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
        if direct_denial:
            suffix = text[end:tail]
            direct = DIRECT_DENIAL.fullmatch(suffix) or (not suffix and EXPLICIT_DENIAL.search(text[start:end]))
            if not direct:
                negation = None
        if negation and not UNCERTAIN_NEGATION.search(related):
            if rule.confirmation is not None:
                action = RiskAction.CONFIRM
            elif any(marker in related for marker in SILENT_WATER_NEGATION):
                action = RiskAction.NO_CONTACT
            else:
                action = RiskAction.HANDOFF
        elif approximate:
            decisions.append(RiskDecision(RiskAction.CONFIRM, rule, confirm_positive=True))
            continue
        else:
            action = RiskAction.HANDOFF
        decisions.append(RiskDecision(action, rule))
    return decisions


def _without_denied_clauses(raw: str, water_context: bool) -> tuple[str, set[str]]:
    parts = CONTRAST_CLAUSES.split(raw)
    removed = set()
    for index in range(0, len(parts) - 1, 2):
        clause, separator = parts[index:index + 2]
        if not separator.startswith(("는데", "지만", "으나", "고")) or not EXPLICIT_DENIAL.search(compact(clause)):
            continue
        matches = _matches(clause + ("고" if separator.startswith("고") else ""), water_context, direct_denial=True)
        if matches and all(item.action == RiskAction.NO_CONTACT or (
            item.action == RiskAction.CONFIRM and not item.confirm_positive
        ) for item in matches):
            removed.update(item.rule.id for item in matches)
            parts[index:index + 2] = ["", ""]
    return ("".join(parts).lstrip(" ,.\t\n") if removed else raw), removed


def inspect_risk(raw: str, *, water_context: bool = False, cleared: str | None = None) -> RiskDecision | None:
    remaining, _ = _without_denied_clauses(raw, water_context)
    return _inspect_risk(remaining, water_context=water_context, cleared=cleared)


def _inspect_risk(
    raw: str, *, water_context: bool, cleared: str | None, checking_water_near_electricity: bool = False,
) -> RiskDecision | None:
    # Preserve a negation at the end of a compound clause before splitting it.
    normalized = STATIC_HANDLE.sub(lambda match: match[0].replace("찌릿", ""), raw)
    normalized = RESOLVED_SMELL.sub(" ", normalized)
    normalized = _unrelated_water_fixture().sub(" ", normalized)
    normalized = normalized.replace("없고", "없어요,").replace("않고", "않아요,")
    water_rule = _water_electric_rule()
    candidates = []
    nearby_water = False
    nearby_leak = False
    fixtures_present = False
    for clause in filter(str.strip, CLAUSE_BREAK.split(normalized)):
        carry_water = nearby_leak or (nearby_water and bool(WATER_CONTACT.search(clause)))
        text = _polarity_text(clause)
        matches = _matches(clause, water_context or carry_water)
        if checking_water_near_electricity:
            # A bare fixture description answers the proximity question. A separate
            # clause can confirm or deny contact without repeating the fixture name.
            if _nearby_fixture_answer().fullmatch(text):
                fixtures_present = True
                matches = [match for match in matches if match.rule.id != water_rule.id]
            elif _nearby_fixture_unknown().fullmatch(text):
                matches = [match for match in matches if match.rule.id != water_rule.id]
            elif CONTACT_DENIAL.fullmatch(text):
                matches.append(RiskDecision(RiskAction.NO_CONTACT, water_rule))
            elif CONTACT_AFFIRMATION.fullmatch(text):
                matches.append(RiskDecision(RiskAction.HANDOFF, water_rule))
        candidates.extend(matches)
        nearby_water = _mentions_water(clause, water_rule)
        nearby_leak = nearby_water and bool(
            WATER_FLOW.search(text) and (not WATER_FLOW_DENIAL.search(text) or UNCERTAIN_NEGATION.search(text))
        )
    for action in (RiskAction.HANDOFF, RiskAction.CONFIRM, RiskAction.NO_CONTACT):
        for rule in hazard_rules():
            if found := next(
                (item for item in candidates if item.action == action and item.rule.id == rule.id
                 and not (rule.id == cleared and action == RiskAction.CONFIRM and not item.confirm_positive)),
                None,
            ):
                if fixtures_present and action == RiskAction.NO_CONTACT and rule.id == water_rule.id:
                    return replace(found, fixtures_present=True)
                return found
    if fixtures_present:
        return RiskDecision(RiskAction.CONFIRM, water_rule, confirm_positive=True, fixtures_present=True)
    return None


class HazardGate:
    def __init__(self) -> None:
        self.pending: RiskDecision | None = None

    def inspect(
        self, raw: str, *, water_context: bool = False, inferred: bool = False, cleared: str | None = None,
        checking_water_near_electricity: bool = False,
    ) -> RiskDecision | None:
        return self.analyze(
            raw, water_context=water_context, inferred=inferred, cleared=cleared,
            checking_water_near_electricity=checking_water_near_electricity,
        )[0]

    def analyze(
        self, raw: str, *, water_context: bool = False, inferred: bool = False, cleared: str | None = None,
        checking_water_near_electricity: bool = False,
    ) -> tuple[RiskDecision | None, str]:
        water_context = water_context or checking_water_near_electricity
        remaining, removed = _without_denied_clauses(raw, water_context)
        candidate = _inspect_risk(
            remaining, water_context=water_context, cleared=cleared,
            checking_water_near_electricity=checking_water_near_electricity,
        )
        if (pending := self.pending) is not None and not inferred:
            if pending.rule.id in removed:
                self.pending = None
                if candidate is None:
                    return replace(pending, action=RiskAction.CLEARED, confirm_positive=False), remaining
            else:
                return self._answer(pending, raw, candidate), remaining

        if candidate is None and checking_water_near_electricity:
            answer = _answer_text(remaining)
            if answer in AFFIRMATION or NEARBY_AFFIRMATION.fullmatch(answer):
                candidate = RiskDecision(
                    RiskAction.CONFIRM, _water_electric_rule(), confirm_positive=True, fixtures_present=True,
                )
        if inferred and candidate and candidate.action == RiskAction.HANDOFF:
            candidate = RiskDecision(RiskAction.CONFIRM, candidate.rule, confirm_positive=True)
        if candidate and candidate.action == RiskAction.CONFIRM:
            self.pending = candidate
        return candidate, remaining

    def _answer(self, pending: RiskDecision, raw: str, candidate: RiskDecision | None) -> RiskDecision:
        self.pending = None
        rule = pending.rule
        if candidate and candidate.action == RiskAction.HANDOFF:
            return candidate

        answer = _answer_text(raw)
        same_negative = bool(
            candidate and candidate.rule.id == rule.id and candidate.action == RiskAction.CONFIRM
            and not candidate.confirm_positive
        )
        denied = bool(CONFIRMED_NEGATION.fullmatch(answer) or same_negative)
        if pending.confirm_positive:
            affirmed = answer in AFFIRMATION
            if rule.id == "water_electric":
                affirmed = affirmed or bool(CONTACT_AFFIRMATION.fullmatch(answer))
                denied = denied or bool(CONTACT_DENIAL.fullmatch(answer) or (
                    candidate and candidate.rule.id == rule.id and candidate.action == RiskAction.NO_CONTACT
                ))
            if affirmed:
                return RiskDecision(RiskAction.HANDOFF, rule)
            if denied or answer in DENIAL:
                return replace(pending, action=RiskAction.CLEARED)
            self.pending = pending
            return pending
        if denied or answer in AFFIRMATION:
            return RiskDecision(RiskAction.CLEARED, rule)
        return RiskDecision(RiskAction.HANDOFF, rule)
