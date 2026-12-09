from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.actions.handoff import HandoffEvent, record_mock_transfer


@dataclass(frozen=True)
class Dtmf:
    digit: str


class RecognitionFailure:
    """The channel ended an input turn without a usable transcript."""


CallInput = str | Dtmf | RecognitionFailure


class CallChannel(Protocol):
    def receive(self) -> CallInput | None:
        """Receive speech or a keypad event, or return None on disconnect."""

    def send(self, text: str, *, slow: bool = False) -> None:
        """Present the assistant's verified response."""

    def handoff(self, event: HandoffEvent) -> None:
        """Handle a committed request after the transfer announcement."""


class TextChannel:
    def __init__(
        self,
        read: Callable[[], CallInput | None],
        write: Callable[[str], None] = print,
    ) -> None:
        self.read = read
        self.write = write

    def receive(self) -> CallInput | None:
        try:
            return self.read()
        except (EOFError, KeyboardInterrupt):
            return None

    def send(self, text: str, *, slow: bool = False) -> None:
        self.write(f"{'한통(천천히)' if slow else '한통'}: {text}")

    def handoff(self, event: HandoffEvent) -> None:
        """The simulator leaves the transfer request in the database."""


class MockPhoneChannel(TextChannel):
    def __init__(
        self, read: Callable[[], CallInput | None], sessions: sessionmaker[Session], outcome: str,
        write: Callable[[str], None] = print,
    ) -> None:
        super().__init__(read, write)
        self.sessions = sessions
        self.outcome = outcome
        self.transferred = False

    def receive(self) -> CallInput | None:
        if self.transferred:
            return None
        event = super().receive()
        if event == "[인식 실패]":
            return RecognitionFailure()
        if isinstance(event, str) and event in ("[1]", "[2]"):
            return Dtmf(event[1])
        return event

    def handoff(self, event: HandoffEvent) -> None:
        self.write("[모의 연결음] 담당자 호출 중")
        try:
            with self.sessions.begin() as db:
                recorded = record_mock_transfer(db, event, self.outcome)
        except SQLAlchemyError:
            recorded = None
        if recorded is None:
            self.send("지금은 연결 결과를 기록하지 못했어요.")
            return
        self.write(f"[모의 연결 결과] {recorded}")
        if recorded == "completed":
            self.send("모의 통화에서 담당자 연결이 완료됐어요.")
        else:
            self.send("지금 담당자와 연결되지 않았어요. 연락 요청을 남겼어요.")
        self.transferred = True
