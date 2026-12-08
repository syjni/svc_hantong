import re
from collections import deque
from dataclasses import dataclass
from typing import cast

from pydantic import ValidationError

from app.actions.lookups import LookupKind, TransferTarget, lookup_kind
from app.dialog.slots import Slots
from app.dialog.templates import readback
from app.llm.contracts import (
    AdapterError, ConfirmOutput, DialogState, IntakeOutput, IntentOutput,
    OUTPUT_TYPES, Output, TurnAdapter,
)

GREETING = (
    "안녕하세요, 한빛마을 아파트 생활비서 한통입니다. 저는 AI이고, 접수를 위해 대화가 기록됩니다. "
    "무엇을 도와드릴까요? 천천히 말씀하셔도 괜찮아요."
)
CONFIRMED = {
    "네", "예", "응", "맞아요", "네 맞아요", "예 맞아요", "네, 맞아요", "맞습니다", "동의해요", "동의합니다",
}
REJECTED = {"아니", "아니요", "아뇨", "틀려요", "아닙니다"}
END = {"종료", "/종료", "통화 종료", "끊을게요", "이만 끊을게요"}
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
AGENT_REQUEST = re.compile(r"(?:상담원|담당자)(?:께|한테|에게|로|과|랑|하고)?\s*(?:연결|통화)")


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
    lookup_handoff: tuple[LookupKind, TransferTarget] | None = None


class Dialog:
    def __init__(self, adapter: TurnAdapter) -> None:
        self.adapter = adapter
        self.state = DialogState.GREETING
        self.slots = Slots()
        self.history: deque[tuple[str, str]] = deque(maxlen=4)
        self._question: str | None = None
        self._failures = 0
        self._awaiting_agreement = False

    def start(self) -> str:
        self.state = DialogState.INTENT
        return GREETING

    def turn(self, text: str) -> Turn:
        if self.state == DialogState.CLOSING:
            return Turn()
        answer = text.strip().rstrip(" .!?。？！")
        if answer in END:
            return self.finish()
        if AGENT_REQUEST.search(answer) and not re.search(r"하지 마|않|싫|필요 없", answer):
            return self.handoff("user_request")
        if self.state in (DialogState.AS_SAVED, DialogState.HANDOFF):
            return Turn("이번 요청은 처리가 끝났어요.")

        if self.state == DialogState.INTENT and (kind := lookup_kind(answer)):
            return Turn(lookup=kind)

        if self.state == DialogState.AS_CONFIRM:
            if answer in CONFIRMED:
                return self._confirm()
            if answer in REJECTED:
                return self._ask_correction()

        try:
            result = self._interpret(text)
        except (AdapterError, ValidationError):
            if self.state == DialogState.AS_INTAKE:
                return self._ask_missing()
            if self.state == DialogState.AS_CONFIRM:
                return self._ask_correction()
            return Turn("잘 못 들었어요. 다시 말씀해 주시겠어요?")

        if self.state == DialogState.INTENT:
            intent = cast(IntentOutput, result)
            if intent.intent == "end":
                return self.finish()
            if intent.intent == "agent":
                return self.handoff("user_request")
            if intent.intent in ("status", "notice"):
                return Turn(lookup=intent.intent)
            if intent.intent != "as_report":
                return Turn("집 안에서 불편한 곳이 있으면 말씀해 주세요.")
            self.slots = self.slots.merge(intent.slots)
            return self._ask_missing()

        if self.state == DialogState.AS_INTAKE:
            self.slots = self.slots.merge(cast(IntakeOutput, result).slots)
            return self._ask_missing()

        confirmation = cast(ConfirmOutput, result)
        if confirmation.corrected_slots.model_dump(exclude_none=True):
            self.slots = self.slots.merge(confirmation.corrected_slots)
            return self._ask_missing()
        if confirmation.answer == "yes":
            return self._confirm()
        return self._ask_correction()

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

    def accept_no_water_contact(self) -> Turn:
        self.slots = self.slots.merge(Slots(hazard_nearby="없음"))
        return self._ask_missing()

    def resume(self) -> Turn:
        if self.state == DialogState.AS_CONFIRM:
            return Turn(readback(self.slots) if self._awaiting_agreement else "어느 부분을 고칠까요?")
        if self.state == DialogState.AS_INTAKE and self._question is not None:
            return Turn(self._question_text(self._question))
        return Turn("어떤 도움이 필요하세요?")

    def finish(self) -> Turn:
        save = None
        if self.state in (DialogState.AS_INTAKE, DialogState.AS_CONFIRM):
            save = SaveRequest(agreed=False, handoff_reason="disconnected")
        self.state = DialogState.CLOSING
        return Turn(save=save)

    def _interpret(self, text: str) -> Output:
        json_response = self.adapter.interpret(self.state, text, self.slots, tuple(self.history))
        return OUTPUT_TYPES[self.state].model_validate_json(json_response)

    def _ask_missing(self) -> Turn:
        missing = self.slots.missing_fields()
        if not missing:
            self.state = DialogState.AS_CONFIRM
            self._question = None
            self._failures = 0
            self._awaiting_agreement = True
            return Turn(readback(self.slots))

        self.state = DialogState.AS_INTAKE
        field = missing[0]
        self._failures = self._failures + 1 if self._question == field else 0
        self._question = field
        if self._failures >= 2:
            return self.handoff("retry_exceeded")
        return Turn(self._question_text(field))

    def _question_text(self, field: str) -> str:
        if field == "location" and self._failures == 0 and self.slots.defect_type == "누수":
            return LEAK_LOCATION
        return QUESTIONS[field][self._failures]

    def _ask_correction(self) -> Turn:
        self._awaiting_agreement = False
        self._failures += 1
        if self._failures >= 2:
            return self.handoff("retry_exceeded")
        return Turn("어느 부분을 고칠까요?")

    def _confirm(self) -> Turn:
        if self._awaiting_agreement:
            return Turn(save=SaveRequest(agreed=True))
        return self._ask_correction()

    def handoff(self, reason: str, *, target: str = "agent") -> Turn:
        self.state = DialogState.HANDOFF
        return Turn(save=SaveRequest(agreed=False, handoff_reason=reason, target=target))
