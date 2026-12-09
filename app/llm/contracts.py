from enum import StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from app.dialog.slots import Slots


class DialogState(StrEnum):
    GREETING = "GREETING"
    INTENT = "INTENT"
    AS_INTAKE = "AS_INTAKE"
    AS_CONFIRM = "AS_CONFIRM"
    AS_SAVED = "AS_SAVED"
    SAFETY = "SAFETY"
    HANDOFF = "HANDOFF"
    CLOSING = "CLOSING"


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    corrected_text: str | None = Field(default=None, max_length=1600)


class IntentOutput(Output):
    intent: Literal["notice", "as_report", "status", "fee", "agent", "transfer", "end", "other"]
    slots: Slots
    unclear: bool


class IntakeOutput(Output):
    slots: Slots
    next_question: str | None


class ConfirmOutput(Output):
    answer: Literal["yes", "no", "corrected", "unclear"]
    corrected_slots: Slots


OUTPUT_TYPES = {
    DialogState.INTENT: IntentOutput,
    DialogState.AS_INTAKE: IntakeOutput,
    DialogState.AS_CONFIRM: ConfirmOutput,
}

RecentTurns = tuple[tuple[str, str], ...]


class AdapterError(RuntimeError):
    pass


class TurnAdapter(Protocol):
    def interpret(
        self, state: DialogState, utterance: str, slots: Slots, recent_turns: RecentTurns,
    ) -> str:
        """Return JSON for the current state without applying actions."""
