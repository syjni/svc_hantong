from collections.abc import Callable
from typing import Protocol

from app.actions.handoff import HandoffEvent


class CallChannel(Protocol):
    def receive(self) -> str | None:
        """Receive a completed user turn or return None on disconnect."""

    def send(self, text: str) -> None:
        """Present the assistant's verified response."""

    def handoff(self, event: HandoffEvent) -> None:
        """Handle a committed request after the transfer announcement."""


class TextChannel:
    def __init__(
        self,
        read: Callable[[], str | None],
        write: Callable[[str], None] = print,
    ) -> None:
        self.read = read
        self.write = write

    def receive(self) -> str | None:
        try:
            return self.read()
        except (EOFError, KeyboardInterrupt):
            return None

    def send(self, text: str) -> None:
        self.write(f"한통: {text}")

    def handoff(self, event: HandoffEvent) -> None:
        """The simulator leaves the transfer request in the database."""
