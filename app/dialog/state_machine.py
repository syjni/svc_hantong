import re
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from pydantic import ValidationError

from app.actions.lookups import LookupKind, TransferTarget, lookup_kind
from app.dialog.dates import ONSET
from app.dialog.normalization import ROOMS, extraction_text, report_observation
from app.dialog.slots import Slots
from app.dialog.templates import BUTTON_CONFIRMATION, FURTHER_HELP, readback
from app.llm.contracts import (
    AdapterError, ConfirmOutput, DialogState, IntakeOutput, IntentOutput,
    OUTPUT_TYPES, Output, TurnAdapter,
)
from app.llm.rules import CORRECTION, LOCATION_PART, NO_PREFIX, RuleAdapter, sufficient

GREETING = (
    "안녕하세요, 한빛마을 아파트 생활비서 한통입니다. 저는 AI이고, 접수를 위해 대화가 기록됩니다. "
    "무엇을 도와드릴까요? 천천히 말씀하셔도 괜찮아요."
)
CONFIRMED = {
    "네", "예", "응", "맞아요", "네 맞아요", "예 맞아요", "네, 맞아요", "맞습니다", "동의해요", "동의합니다",
    "응 맞아", "응, 맞아", "네 맞습니다", "네 그래요", "네 그렇습니다",
}
REJECTED = {"아니", "아니요", "아뇨", "틀려요", "아닙니다"}
END = re.compile(
    r"(?:(?:네|예|아|그럼|이제|이\s*만)[,\s]+)*"
    r"(?:/?종료|통화\s*종료|끊을\s*[게께]요|끊겠습니다|끊어\s*주세요|됐어요|됐습니다|고마워요|감사해요|감사합니다)"
    r"(?:[,.\s]+(?:고마워요|감사해요|감사합니다))?"
)
FAREWELL = "네, 전화 주셔서 고마워요. 편안한 하루 보내세요."
QUESTIONS = {
    "location": ("집 안 어디에서 그래요?", "어느 방에서 그래요?"),
    "symptom": ("어떤 게 불편하세요?", "무슨 일이 있었는지 말씀해 주세요."),
    "started_at": ("언제부터 그랬어요?", "오늘 처음 그랬나요, 전부터 그랬나요?"),
    "severity": ("얼마나 심한가요?", "계속 그래요, 가끔 그래요?"),
    "hazard_nearby": (
        "가까이에 전등이나 콘센트가 있나요?",
        "전등이나 콘센트가 가까운지 모르시면 모른다고 말씀해 주세요.",
    ),
}
LEAK_LOCATION = "물이 어디에서 새나요? 욕실, 주방, 베란다처럼 말씀해 주세요."
AGENT_REQUEST = re.compile(
    r"(?:상담원|담당자|관리사무소|직원|사람)(?:께|한테|에게|로|와|과|이?랑|하고)?\s*(?:연결|통화)"
    r"(?:$|\s*(?:해\s*(?:주|줘|줄)|시켜\s*(?:주|줘|줄)|하고\s*싶|할\s*(?:수|래)|(?:을|를)?\s*부탁))"
    r"|(?:관리사무소|상담원|담당자|직원|사람)(?:으로|로)?\s*바꿔\s*(?:줘|주|줄)"
)
PARTIAL_RECEIPT = f"확인이 필요한 내용은 담당자가 볼 수 있게 남겼어요. {FURTHER_HELP}"
RULES = RuleAdapter()
LOOKUP_STATES = {DialogState.INTENT, DialogState.AS_SAVED, DialogState.HANDOFF}
ROOM = re.compile(ROOMS)
VAGUE_DEGREE = frozenset({"좀", "조금", "약간", "뭔가", "잘 모르겠어요", "모르겠어요"})
DEGREE_DETAIL = re.compile(
    r"만큼|정도|쯤|가량|까지\s*(?:젖|번|퍼|차)|겨우|쉬지\s*않|꾸준히|"
    r"계속|가끔|마다|조금씩|하나도|닦아도|닦으면|묻어나|반복|들썩|쌓여|쌓이|쌓임|"
    r"반쪽|나머지|안에서는|밖에서는|한\s*장|(?:반나절|하루|며칠)\s*째|"
    r"(?:몇|한|두|세|[0-9]+)\s*(?:번|군데|바가지|방울|뼘)|"
    r"(?:눌러도|돌려도|당겨도|밀어도|켜도|잠가도).{0,20}(?:반응이?\s*없|꿈쩍도\s*안|움직이지\s*않)|"
    r"(?:(?:무척|아주|너무|완전히)\s*)[가-힣]"
)
NORMAL_ANSWER = re.compile(
    r"(?:잘\s*(?:나와|나옴|열려|닫혀|켜져|돼|됩니다)|정상(?:이에요|입니다|임)?|멀쩡)"
)
NEGATED_RISK_ONLY = re.compile(
    r"(?:(?:가스\s*)?냄새|연기|스파크|불꽃)(?:은|는|이|가)?\s*(?:안\s*나|없)"
)
SAFETY_SUPPLEMENT = re.compile(
    r"(?:(?:아무것도|특별히)\s*없(?:어요|습니다|어)|"
    r"(?:(?:가스\s*)?냄새|연기|스파크|불꽃)(?:은|는|이|가)?\s*(?:안\s*나(?:요|요\.*)?|없(?:어요|습니다|어)))"
)
REJECTED_PLACE = re.compile(r".+\s*(?:아니에요|아니야|아닙니다)$")
VAGUE_SYMPTOM = re.compile(r"(?:(?:집|집\s*안|여기|거기|그거|뭔가|뭐가)(?:이|가|은|는)?\s*)?"
                           r"(?:좀\s*)?(?:이상(?:해요|해|함)|불편(?:해요|해|함))")
DRIP_DESCRIPTION = re.compile(r"(똑똑|뚝뚝)\s*떨어")
RECURRING_CONDITION = re.compile(r"(?:으면|으면요|면|면요|때마다|때만)$")


def handoff_target(text: str) -> TransferTarget | None:
    request = AGENT_REQUEST.search(text.strip().rstrip(" .!?。？！"))
    if not request:
        return None
    request_tail = re.split(r"[,.;!?。？！]", text.strip()[request.end():], maxsplit=1)[0]
    if re.search(r"지\s*(?:마|말|않)|싫|필요\s*없", request_tail):
        return None
    return "office" if "관리사무소" in request[0] else "agent"


@dataclass(frozen=True)
class SaveRequest:
    agreed: bool
    handoff_reason: str | None = None
    target: str | None = None


@dataclass(frozen=True)
class Turn:
    text: str = ""
    save: SaveRequest | None = None
    lookup: LookupKind | None = None
    lookup_ticket_id: int | None = None
    lookup_text: str | None = None
    lookup_handoff: tuple[LookupKind, TransferTarget] | None = None
    direct_handoff: TransferTarget | None = None
    is_readback: bool = False
    direct_handoff_reason: str = "user_request"


class Dialog:
    def __init__(self, adapter: TurnAdapter, *, rules_first: bool = True, phone_handoffs: bool = False) -> None:
        self.adapter = adapter
        self.rules_first = rules_first
        self.phone_handoffs = phone_handoffs
        self.on_llm_start: Callable[[], None] | None = None
        self.llm_called = False
        self.last_intent: str | None = None
        self.state = DialogState.GREETING
        self.slots = Slots()
        self.unverified_slots: dict[str, str] = {}
        self.history: deque[tuple[str, str]] = deque(maxlen=4)
        self._question: str | None = None
        self._failures = 0
        self._awaiting_agreement = False

    def start(self) -> str:
        self.state = DialogState.INTENT
        return GREETING

    @property
    def can_confirm(self) -> bool:
        return self.state == DialogState.AS_CONFIRM and self._awaiting_agreement

    def turn(
        self, text: str, *, original_text: str | None = None,
        inspect_rewrite: Callable[[str], Turn | None] | None = None,
    ) -> Turn:
        self.llm_called = False
        self.last_intent = None
        original = text if original_text is None else original_text
        if self.state == DialogState.CLOSING:
            return Turn()
        answer = text.strip().rstrip(" .!?。？！")
        if END.fullmatch(answer):
            return self.finish(spoken=True)
        if handoff := self._requested_handoff(answer):
            return handoff
        if self.state in LOOKUP_STATES and (kind := lookup_kind(answer)):
            return Turn(lookup=kind)
        if self.state in (DialogState.AS_SAVED, DialogState.HANDOFF):
            return Turn("이번 요청은 처리가 끝났어요.")

        if self.state == DialogState.AS_CONFIRM:
            confirmation = answer.rstrip(" .!?。？！\"'”’")
            if confirmation in CONFIRMED:
                return self._confirm(original)
            if confirmation in REJECTED:
                return self._ask_correction(original)
            if self._awaiting_agreement and not CORRECTION.search(answer) and not NO_PREFIX.match(answer):
                if SAFETY_SUPPLEMENT.fullmatch(extraction_text(answer)):
                    return self._ask_missing()
                if self._descriptive_degree(answer):
                    self._merge_slots(Slots(severity=report_observation(answer)[:160]), answer)
                    return self._ask_missing()

        try:
            result = self._interpret(text)
        except (AdapterError, ValidationError):
            if self.state == DialogState.AS_INTAKE:
                return self._ask_missing(original)
            if self.state == DialogState.AS_CONFIRM:
                return self._ask_correction(original)
            return Turn("잘 못 들었어요. 다시 말씀해 주시겠어요?")

        corrected = (result.corrected_text or "").strip()
        if inspect_rewrite and corrected and corrected != text.strip():
            if guarded := inspect_rewrite(corrected):
                return guarded

        if self.state == DialogState.INTENT:
            intent = cast(IntentOutput, result)
            self.last_intent = intent.intent
            if intent.intent == "end":
                return self.finish(spoken=True)
            if intent.intent in {"agent", "transfer"}:
                return self._requested_handoff(corrected or text) or Turn("어떤 도움을 원하세요?")
            if intent.intent in ("status", "notice"):
                return Turn(lookup=intent.intent)
            if intent.intent != "as_report":
                return Turn("집 안에서 불편한 곳이 있으면 말씀해 주세요.")
            self._merge_slots(intent.slots, corrected or text)
            return self._ask_missing()

        if self.state == DialogState.AS_INTAKE:
            progress = self._merge_slots(cast(IntakeOutput, result).slots, corrected or text)
            return self._ask_missing(original, progress=progress)

        confirmation = cast(ConfirmOutput, result)
        if confirmation.corrected_slots.model_dump(exclude_none=True):
            self._merge_slots(confirmation.corrected_slots, corrected or text)
            return self._ask_missing()
        if confirmation.answer == "yes":
            return self._confirm(original)
        return self._ask_correction(original)

    def _requested_handoff(self, text: str) -> Turn | None:
        target = handoff_target(text)
        return self.request_handoff(target) if target else None

    def request_handoff(self, target: TransferTarget) -> Turn:
        self.last_intent = "agent"
        if self.state in {DialogState.AS_INTAKE, DialogState.AS_CONFIRM}:
            return self.handoff("user_request", target=target)
        return Turn(direct_handoff=target)

    def safety_handoff(self, message: str) -> Turn:
        self.state = DialogState.SAFETY
        target = "agent" if self.phone_handoffs else "office"
        return Turn(message, SaveRequest(agreed=False, handoff_reason="hazard", target=target))

    @property
    def checking_water_near_electricity(self) -> bool:
        return (
            self.state == DialogState.AS_INTAKE
            and self.slots.defect_type == "누수"
            and self._question == "hazard_nearby"
        )

    def accept_no_water_contact(self, *, fixtures_present: bool = False) -> Turn:
        if self.checking_water_near_electricity:
            self.slots = self.slots.merge(Slots(hazard_nearby="있음" if fixtures_present else "없음"))
        return self._ask_missing()

    def finish(self, *, spoken: bool = False) -> Turn:
        save = None
        if self.state in (DialogState.AS_INTAKE, DialogState.AS_CONFIRM):
            save = SaveRequest(agreed=False, handoff_reason="disconnected")
        self.state = DialogState.CLOSING
        return Turn(FAREWELL if spoken else "", save=save)

    def _interpret(self, text: str) -> Output:
        schema = OUTPUT_TYPES[self.state]
        context = (self.state, text, self.slots, tuple(self.history))
        uses_llm = getattr(self.adapter, "uses_llm", False)
        rules = None
        if uses_llm and self.rules_first:
            try:
                rules = schema.model_validate_json(RULES.interpret(*context))
            except ValidationError:
                pass
            if isinstance(rules, IntakeOutput) and self._question == "severity" and self._descriptive_degree(text):
                rules.slots.severity = report_observation(text)[:160]
                return rules
            if rules is not None and sufficient(rules, text, self._question, self.slots):
                return rules
        if uses_llm and self.on_llm_start:
            self.on_llm_start()
        self.llm_called = uses_llm
        try:
            result = schema.model_validate_json(self.adapter.interpret(*context))
        except (AdapterError, ValidationError):
            if rules is not None:
                return rules
            raise
        if uses_llm and self._question != "hazard_nearby":
            if isinstance(result, ConfirmOutput):
                result.corrected_slots.hazard_nearby = None
            elif isinstance(result, (IntentOutput, IntakeOutput)):
                result.slots.hazard_nearby = None
        return result

    def _descriptive_degree(self, text: str) -> bool:
        return bool(DEGREE_DETAIL.search(ONSET.sub("", text)) and not CORRECTION.search(text)
                    and not re.search(r"모르|글쎄|콘센트|전등", text))

    def _merge_slots(self, updates: Slots, text: str) -> bool:
        values = updates.model_dump(exclude_none=True)
        old = self.slots
        correction = bool(CORRECTION.search(text) or (
            self.state == DialogState.AS_CONFIRM and not self._awaiting_agreement
        ))
        if values.get("severity") in VAGUE_DEGREE and not DEGREE_DETAIL.search(text):
            values.pop("severity")
        if (onset := values.get("started_at_raw")) and RECURRING_CONDITION.search(onset.rstrip(" .!?。？！")):
            values.pop("started_at_raw")
        if (symptom := values.get("symptom")) and VAGUE_SYMPTOM.fullmatch(extraction_text(symptom).rstrip(" .!?。？！")):
            values.pop("symptom")
            values.pop("defect_type", None)
        if REJECTED_PLACE.fullmatch(extraction_text(text).rstrip(" .!?。？！")):
            values.pop("location", None)
        if self.state == DialogState.AS_INTAKE and not correction:
            if self._question == "severity":
                for name in ("location", "started_at_raw", "symptom", "defect_type"):
                    if getattr(old, name):
                        values.pop(name, None)
            if (symptom := values.get("symptom")) and (NORMAL_ANSWER.search(symptom) or NEGATED_RISK_ONLY.match(symptom)):
                if not re.search(r"그런데|지만|는데|않|안\s*(?:돼|나와|열려|닫혀|켜져)", symptom):
                    values.pop("symptom")
                    values.pop("defect_type", None)
        if self.state == DialogState.AS_CONFIRM and not correction:
            if values.get("severity") and old.symptom:
                values.pop("symptom", None)
                values.pop("defect_type", None)
            elif SAFETY_SUPPLEMENT.fullmatch(extraction_text(text).rstrip(" .!?。？！")):
                values.pop("symptom", None)
                values.pop("defect_type", None)
        if old.symptom in {"물이 떨어져요", "물이 떨어짐"} and (drip := DRIP_DESCRIPTION.search(text)):
            if not re.search(r"아니|않|안\s*떨어", text):
                values["symptom"] = f"물이 {drip[1]} 떨어짐"
                if "severity" in values:
                    values["severity"] = values["severity"].replace(f"{drip[1]} ", "")
        if old.location and (new := values.get("location")) and new != old.location:
            old_room = ROOM.match(old.location)
            new_room = ROOM.match(new)
            old_location, new_location = ("".join(value.split()) for value in (old.location, new))
            if not correction and old_location.startswith(new_location):
                values.pop("location")
            elif new_room and new == new_room[0] and not old_room and re.fullmatch(LOCATION_PART, old.location):
                values["location"] = f"{new} {old.location}"
            elif old_room and not new_room and re.fullmatch(LOCATION_PART, new):
                if old.location.endswith(("옷장", "신발장")) and new.startswith(("문", "안쪽")):
                    values["location"] = f"{old.location} {new}"
                else:
                    values["location"] = f"{old_room[0]} {new}"
            elif not correction and old_room and new_room and self.state == DialogState.AS_INTAKE and self._question != "location":
                if old_room[0] != new_room[0]:
                    values.pop("location")
                elif len(old_location) > len(new_location):
                    values.pop("location")
        if symptom := values.get("symptom"):
            if symptom not in {"물이 떨어져요", "물이 새요"}:
                values["symptom"] = report_observation(symptom)
        if severity := values.get("severity"):
            values["severity"] = report_observation(severity)
        self.slots = old.merge(Slots.model_validate(values))
        remaining = set(self.slots.missing_fields())
        for field in self.unverified_slots.keys() - remaining - {"confirmation"}:
            self.unverified_slots.pop(field)
        return self.slots != old

    def _ask_missing(self, answer: str = "", *, progress: bool = False) -> Turn:
        missing = [field for field in self.slots.missing_fields() if field not in self.unverified_slots]
        if missing and self._question == missing[0] and self._failures == 1 and (self.phone_handoffs or not progress):
            self.unverified_slots[missing.pop(0)] = answer
            if self.phone_handoffs:
                return self._save_partial()
        if not missing:
            if self.unverified_slots:
                return self._save_partial()
            self.state = DialogState.AS_CONFIRM
            self._question = None
            self._failures = 0
            self._awaiting_agreement = True
            return Turn(f"{readback(self.slots)} {BUTTON_CONFIRMATION}", is_readback=True)

        self.state = DialogState.AS_INTAKE
        field = missing[0]
        self._failures = min(self._failures + 1, 1) if self._question == field else 0
        self._question = field
        return Turn(self._question_text(field))

    def _question_text(self, field: str) -> str:
        if field == "location" and self._failures == 0 and self.slots.defect_type == "누수":
            return LEAK_LOCATION
        return QUESTIONS[field][self._failures]

    def _ask_correction(self, answer: str) -> Turn:
        self._awaiting_agreement = False
        self._failures += 1
        if self._failures >= 2:
            self.unverified_slots["confirmation"] = answer
            return self._save_partial()
        return Turn("어느 부분을 고칠까요?")

    def _confirm(self, answer: str) -> Turn:
        if self._awaiting_agreement:
            return Turn(save=SaveRequest(agreed=True))
        return self._ask_correction(answer)

    def _save_partial(self) -> Turn:
        if self.phone_handoffs:
            return self.handoff("retry_exceeded")
        return Turn(PARTIAL_RECEIPT, SaveRequest(agreed=False))

    def handoff(self, reason: str, *, target: str = "agent") -> Turn:
        self.state = DialogState.HANDOFF
        return Turn(save=SaveRequest(agreed=False, handoff_reason=reason, target=target))
