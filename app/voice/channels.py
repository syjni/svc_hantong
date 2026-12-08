from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from app.actions.handoff import HandoffEvent


@dataclass(frozen=True)
class Dtmf:
    digit: str


class CallChannel(Protocol):
    def receive(self) -> str | Dtmf | None:
        """Receive speech or a keypad event, or return None on disconnect."""

    def send(self, text: str, *, slow: bool = False) -> None:
        """Present the assistant's verified response."""

    def handoff(self, event: HandoffEvent) -> None:
        """Handle a committed request after the transfer announcement."""


class TextChannel:
    def __init__(
        self,
        read: Callable[[], str | Dtmf | None],
        write: Callable[[str], None] = print,
    ) -> None:
        self.read = read
        self.write = write

    def receive(self) -> str | Dtmf | None:
        try:
            return self.read()
        except (EOFError, KeyboardInterrupt):
            return None

    def send(self, text: str, *, slow: bool = False) -> None:
        self.write(f"{'한통(천천히)' if slow else '한통'}: {text}")

    def handoff(self, event: HandoffEvent) -> None:
        """The simulator leaves the transfer request in the database."""
