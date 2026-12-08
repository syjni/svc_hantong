from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.actions.tickets import SavedTicket, save_ticket
from app.db.models import Call, CallTurn
from app.dialog.state_machine import Dialog, Turn
from app.llm.contracts import DialogState
from app.voice.channels import CallChannel


class CallRuntime:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        dialog: Dialog,
        provider_call_id: str,
        household_id: int | None = None,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        check_risk: Callable[[str], str | None] = lambda _text: None,
        redact: Callable[[str], str] = lambda text: text,
    ) -> None:
        self.sessions = sessions
        self.dialog = dialog
        self.provider_call_id = provider_call_id
        self.household_id = household_id
        self.now = now
        self.check_risk = check_risk
        self.redact = redact
        self.call_id: int | None = None
        self.saved: SavedTicket | None = None
        self.closed = False

    def start(self) -> str:
        if self.call_id is not None:
            raise RuntimeError("Call already started")
        greeting = self.dialog.start()
        with self.sessions.begin() as db:
            new_id = db.scalar(
                insert(Call)
                .values(
                    provider_call_id=self.provider_call_id,
                    household_id=self.household_id,
                    started_at=self.now(),
                )
                .on_conflict_do_nothing(index_elements=[Call.provider_call_id])
                .returning(Call.id)
            )
            call_id = new_id or db.scalar(
                select(Call.id).where(Call.provider_call_id == self.provider_call_id)
            )
            if new_id is not None:
                db.add(CallTurn(call_id=new_id, seq=1, speaker="hantong", text=greeting, state="GREETING"))
        self.call_id = call_id
        return greeting

    def receive(self, raw: str) -> str:
        if self.closed:
            return ""
        risk_message = self.check_risk(raw)
        text = self.redact(raw).strip()
        if risk_message is None and not text:
            return ""
        decision = self.dialog.safety_handoff(risk_message) if risk_message else self.dialog.turn(text)
        reply = self._apply(decision, text)
        self.dialog.history.append((text, reply))
        return reply

    def finish(self) -> None:
        if not self.closed:
            self._apply(self.dialog.finish())

    def _apply(self, turn: Turn, resident_text: str | None = None) -> str:
        if self.call_id is None:
            raise RuntimeError("Start the call before applying a turn")
        closing = self.dialog.state == DialogState.CLOSING
        reply, saved = turn.text, None
        try:
            with self.sessions.begin() as db:
                call = db.scalars(select(Call).where(Call.id == self.call_id).with_for_update()).one()
                if turn.save is not None:
                    saved = save_ticket(
                        db, call, 1, self.dialog.slots, agreed=turn.save.agreed, received_at=self.now(),
                    )
                    received = saved.status == "RECEIVED"
                    if not saved.reused:
                        call.outcome = "ticket" if received else "handoff"
                        call.handoff_reason = None if received else turn.save.handoff_reason
                    if not closing:
                        self.dialog.state = DialogState.AS_SAVED if received else DialogState.HANDOFF
                        if received:
                            reply = (
                                f"접수됐어요. 접수번호는 {saved.ticket_no}, "
                                f"다시 한 번, {saved.ticket_no}예요."
                            )
                        elif not reply:
                            reply = "담당자가 확인할 수 있게 남겼어요."
                if closing:
                    call.ended_at = call.ended_at or self.now()
                    call.outcome = call.outcome or "abandoned"

                seq = db.scalar(select(func.max(CallTurn.seq)).where(CallTurn.call_id == call.id)) or 0
                if resident_text:
                    seq += 1
                    db.add(
                        CallTurn(call_id=call.id, seq=seq, speaker="resident", text=resident_text, state=self.dialog.state)
                    )
                if reply:
                    db.add(
                        CallTurn(call_id=call.id, seq=seq + 1, speaker="hantong", text=reply, state=self.dialog.state)
                    )
        except SQLAlchemyError:
            if turn.save is None:
                raise
            self.dialog.state = DialogState.HANDOFF
            reply, saved = "접수가 잘 안 됐어요. 담당자 확인이 필요해요.", None

        self.closed = closing
        self.saved = saved or self.saved
        return reply


def run_call(channel: CallChannel, runtime: CallRuntime) -> SavedTicket | None:
    greeting = runtime.start()
    try:
        channel.send(greeting)
        while not runtime.closed and (utterance := channel.receive()) is not None:
            response = runtime.receive(utterance)
            if response:
                channel.send(response)
    finally:
        runtime.finish()
    return runtime.saved
