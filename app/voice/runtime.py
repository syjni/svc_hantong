from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.actions.handoff import HandoffEvent, queue_handoff, record_handoff
from app.actions.tickets import SavedTicket, save_ticket
from app.db.models import Call, CallTurn, Household
from app.dialog.state_machine import CONFIRMED, REJECTED, Dialog, SaveRequest, Turn
from app.dialog.templates import receipt_confirmation
from app.llm.contracts import DialogState
from app.safety.hazards import WATER_CONTACT, HazardGate, HazardRule, RiskAction
from app.safety.privacy import PrivacyDecision, inspect_privacy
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
    ) -> None:
        self.sessions = sessions
        self.dialog = dialog
        self.provider_call_id = provider_call_id
        self.household_id = household_id
        self.now = now
        self.hazards = HazardGate()
        self.verified_home: tuple[str, str] | None = None
        self._deferred: PrivacyDecision | None = None
        self._office_offered = False
        self.call_id: int | None = None
        self.saved: SavedTicket | None = None
        self.closed = False
        self._handoff_event: HandoffEvent | None = None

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
            call = db.scalars(
                select(Call).where(Call.provider_call_id == self.provider_call_id)
            ).one()
            household = db.get(Household, call.household_id) if call.household_id is not None else None
            verified_home = (household.building, household.unit) if household else None
            call_id = call.id
            if new_id is not None:
                db.add(CallTurn(call_id=new_id, seq=1, speaker="hantong", text=greeting, state="GREETING"))
        self.call_id = call_id
        self.verified_home = verified_home
        return greeting

    def receive(self, raw: str) -> str:
        if self.closed:
            return ""
        water_context = self.dialog.checking_water_near_electricity or (
            self.dialog.slots.defect_type == "누수" and bool(WATER_CONTACT.search(raw))
        )
        risk = self.hazards.inspect(raw, water_context=water_context)
        private = inspect_privacy(raw, self.verified_home)
        text = private.text
        if risk is None and not text:
            return ""
        log_state = None
        hazard = None
        hazard_utterance = None
        if risk and risk.action == RiskAction.HANDOFF:
            if self._deferred is not None:
                hazard_utterance = f"{self._deferred.text} / {text}"
            self._deferred = None
            self._office_offered = False
            hazard = risk.rule
            decision = self.dialog.safety_handoff(risk.rule.message)
        elif risk and risk.action == RiskAction.CONFIRM:
            self._deferred = private
            self._office_offered = False
            log_state = DialogState.SAFETY
            decision = Turn(risk.rule.confirmation or "")
        else:
            if risk and risk.action == RiskAction.CLEARED:
                deferred, self._deferred = self._deferred, None
                if private.action is None and deferred is not None:
                    private = deferred
            if private.action is not None:
                self._office_offered = private.offers_office
                log_state = "PRIVACY"
                decision = Turn(private.message)
            elif risk and risk.action == RiskAction.NO_CONTACT and self.dialog.checking_water_near_electricity:
                decision = self.dialog.accept_no_water_contact()
            else:
                decision = self._normal_turn(private.text)
        reply = self._apply(decision, text, log_state=log_state, hazard=hazard, hazard_utterance=hazard_utterance)
        self.dialog.history.append((text, reply))
        return reply

    def finish(self) -> None:
        if not self.closed:
            turn = self.dialog.finish()
            if self.hazards.pending is not None:
                self._apply(
                    Turn(save=SaveRequest(agreed=False, handoff_reason="hazard", target="office")),
                    hazard=self.hazards.pending,
                    hazard_utterance=self._deferred.text if self._deferred is not None else None,
                )
            else:
                self._apply(turn)

    def _normal_turn(self, text: str) -> Turn:
        if self._office_offered:
            self._office_offered = False
            answer = text.rstrip(" .!?。？！")
            if answer in CONFIRMED:
                return self.dialog.handoff("privacy_request", target="office")
            if answer in REJECTED or answer == "괜찮아요":
                return self.dialog.resume()
        return self.dialog.turn(text)

    def _apply(
        self, turn: Turn, resident_text: str | None = None, *, log_state: str | None = None,
        hazard: HazardRule | None = None, hazard_utterance: str | None = None,
    ) -> str:
        if self.call_id is None:
            raise RuntimeError("Start the call before applying a turn")
        closing = self.dialog.state == DialogState.CLOSING
        state_before_save = self.dialog.state
        reply, saved = turn.text, None
        event = None
        handoff_target = None
        handoff_reason = None
        hazard_type = hazard.id if hazard is not None else None
        try:
            with self.sessions.begin() as db:
                call = db.scalars(select(Call).where(Call.id == self.call_id).with_for_update()).one()
                if turn.save is not None:
                    saved = save_ticket(
                        db, call, 1, self.dialog.slots, agreed=turn.save.agreed, received_at=self.now(),
                        hazard_type=hazard_type,
                    )
                    received = saved.status == "RECEIVED"
                    if turn.save.target and turn.save.handoff_reason:
                        recorded = record_handoff(
                            call, turn.save.handoff_reason, turn.save.target, self.dialog.slots,
                            self.verified_home, hazard=hazard.category if hazard else None,
                            utterance=hazard_utterance or resident_text,
                        )
                        if recorded:
                            handoff_target, handoff_reason = turn.save.target, turn.save.handoff_reason
                    elif not saved.reused:
                        call.outcome = "ticket" if received else "handoff"
                        call.handoff_reason = None if received else turn.save.handoff_reason
                    if not closing:
                        if turn.save.target:
                            self.dialog.state = DialogState.HANDOFF
                            if hazard is not None:
                                handoff = "지금 관리사무소로 연결해 드릴게요."
                            elif handoff_target:
                                target = "상담원에게" if handoff_target == "agent" else "관리사무소에"
                                handoff = f"{target} 확인 요청을 남겼어요."
                            else:
                                handoff = "이미 위험 상황에 대한 연결 요청을 남겼어요."
                            reply = f"{reply} {handoff}" if reply else handoff
                        elif received:
                            self.dialog.state = DialogState.AS_SAVED
                            reply = receipt_confirmation(saved.ticket_no, saved.due_date)
                        else:
                            self.dialog.state = DialogState.HANDOFF
                            reply = reply or "담당자가 확인할 수 있게 남겼어요."
                if closing:
                    call.ended_at = call.ended_at or self.now()
                    call.outcome = call.outcome or "abandoned"

                seq = db.scalar(select(func.max(CallTurn.seq)).where(CallTurn.call_id == call.id)) or 0
                if resident_text:
                    seq += 1
                    db.add(
                        CallTurn(call_id=call.id, seq=seq, speaker="resident", text=resident_text, state=log_state or state_before_save)
                    )
                if reply:
                    seq += 1
                    db.add(
                        CallTurn(call_id=call.id, seq=seq, speaker="hantong", text=reply, state=log_state or self.dialog.state)
                    )
                if saved and handoff_target and handoff_reason:
                    event = queue_handoff(
                        db, call, seq + 1, ticket_no=saved.ticket_no, target=handoff_target,
                        reason=handoff_reason, hazard_type=hazard_type, active_call=not closing,
                    )
        except SQLAlchemyError:
            if turn.save is None:
                raise
            self.dialog.state = DialogState.HANDOFF
            if turn.save.target:
                reply = f"{turn.text} 인계 요청을 남기지 못했어요.".strip()
            else:
                reply = "접수가 잘 안 됐어요. 담당자 확인이 필요해요."
            saved = None
            event = None

        self.closed = closing
        self.saved = saved or self.saved
        self._handoff_event = event
        return reply

    def take_handoff(self) -> HandoffEvent | None:
        event, self._handoff_event = self._handoff_event, None
        return event


def run_call(channel: CallChannel, runtime: CallRuntime) -> SavedTicket | None:
    greeting = runtime.start()
    try:
        channel.send(greeting)
        while not runtime.closed and (utterance := channel.receive()) is not None:
            response = runtime.receive(utterance)
            if response:
                channel.send(response)
            event = runtime.take_handoff()
            if event is not None and event.active_call:
                channel.handoff(event)
    finally:
        runtime.finish()
    return runtime.saved
