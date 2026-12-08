import re
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from pydantic import ValidationError

from app.actions.lookups import LookupKind, TransferTarget, lookup_kind
from app.dialog.slots import Slots
from app.dialog.templates import BUTTON_CONFIRMATION, FURTHER_HELP, readback
from app.llm.contracts import (
    AdapterError, ConfirmOutput, DialogState, IntakeOutput, IntentOutput,
    OUTPUT_TYPES, Output, TurnAdapter,
)
from app.llm.rules import RuleAdapter, sufficient

GREETING = (
    "안녕하세요, 한빛마을 아파트 생활비서 한통입니다. 저는 AI이고, 접수를 위해 대화가 기록됩니다. "
    "무엇을 도와드릴까요? 천천히 말씀하셔도 괜찮아요."
)
CONFIRMED = {
    "네", "예", "응", "맞아요", "네 맞아요", "예 맞아요", "네, 맞아요", "맞습니다", "동의해요", "동의합니다",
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


class Dialog:
    def __init__(self, adapter: TurnAdapter, *, rules_first: bool = True) -> None:
        self.adapter = adapter
        self.rules_first = rules_first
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
            self.slots = self.slots.merge(intent.slots)
            return self._ask_missing()

        if self.state == DialogState.AS_INTAKE:
            self.slots = self.slots.merge(cast(IntakeOutput, result).slots)
            return self._ask_missing(original)

        confirmation = cast(ConfirmOutput, result)
        if confirmation.corrected_slots.model_dump(exclude_none=True):
            self.slots = self.slots.merge(confirmation.corrected_slots)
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
        return Turn(message, SaveRequest(agreed=False, handoff_reason="hazard", target="office"))

    @property
    def checking_water_near_electricity(self) -> bool:
        return (
            self.state == DialogState.AS_INTAKE
            and self.slots.defect_type == "누수"
            and self._question == "hazard_nearby"
        )

    def accept_no_water_contact(self, *, fixtures_present: bool = False) -> Turn:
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

    def _ask_missing(self, answer: str = "") -> Turn:
        missing = [field for field in self.slots.missing_fields() if field not in self.unverified_slots]
        if missing and self._question == missing[0] and self._failures == 1:
            self.unverified_slots[missing.pop(0)] = answer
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
        self._failures = self._failures + 1 if self._question == field else 0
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
        return Turn(PARTIAL_RECEIPT, SaveRequest(agreed=False))

    def handoff(self, reason: str, *, target: str = "agent") -> Turn:
        self.state = DialogState.HANDOFF
        return Turn(save=SaveRequest(agreed=False, handoff_reason=reason, target=target))
