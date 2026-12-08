from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.actions.handoff import HandoffEvent, queue_handoff, record_handoff
from app.actions.lookups import (
    LookupKind, TransferTarget, find_household_by_number, find_tickets, latest_notice,
    notice_reply, notice_topic, requested_ticket, ticket_reply,
)
from app.actions.tickets import SavedTicket, save_ticket
from app.db.models import Call, CallTurn, Household, Ticket
from app.dialog.state_machine import CONFIRMED, REJECTED, Dialog, SaveRequest, Turn
from app.dialog.templates import receipt_confirmation
from app.llm.contracts import DialogState
from app.safety.hazards import WATER_CONTACT, HazardGate, HazardRule, RiskAction
from app.safety.privacy import PrivacyDecision, inspect_privacy, privacy_rules
from app.settings import get_notice_stale_hours
from app.voice.channels import CallChannel

DECLINED_OFFER = REJECTED | {"괜찮아요", "아니 괜찮아요", "아니요 괜찮아요", "아뇨 괜찮아요", "연결 안 해도 돼요"}
OFFER_DECLINED_REPLY = "알겠어요. 더 도와드릴 일 있으세요?"


class CallRuntime:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        dialog: Dialog,
        provider_call_id: str,
        household_id: int | None = None,
        *,
        from_number: str | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.sessions = sessions
        self.dialog = dialog
        self.provider_call_id = provider_call_id
        self.household_id = household_id
        self.from_number = from_number
        self.now = now
        self.hazards = HazardGate()
        self.verified_home: tuple[str, str] | None = None
        self._deferred: PrivacyDecision | None = None
        self._office_offered = False
        self._lookup_offer: tuple[LookupKind, TransferTarget] | None = None
        self._ticket_cache: tuple[datetime, list[Ticket]] | None = None
        self.call_id: int | None = None
        self.saved: SavedTicket | None = None
        self.closed = False
        self.last_reply_seq: int | None = None
        self._handoff_event: HandoffEvent | None = None

    def start(self) -> str:
        if self.call_id is not None:
            raise RuntimeError("Call already started")
        greeting = self.dialog.start()
        with self.sessions.begin() as db:
            household_id = self.household_id
            if self.from_number is not None:
                caller = find_household_by_number(db, self.from_number)
                household_id = caller.id if caller is not None else None
            new_id = db.scalar(
                insert(Call)
                .values(
                    provider_call_id=self.provider_call_id,
                    household_id=household_id,
                    from_number=self.from_number,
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
            self._lookup_offer = None
            hazard = risk.rule
            decision = self.dialog.safety_handoff(risk.rule.message)
        elif risk and risk.action == RiskAction.CONFIRM:
            self._deferred = private
            self._office_offered = False
            self._lookup_offer = None
            log_state = DialogState.SAFETY
            decision = Turn(risk.rule.confirmation or "")
        else:
            if risk and risk.action == RiskAction.CLEARED:
                deferred, self._deferred = self._deferred, None
                if private.action is None and deferred is not None:
                    private = deferred
            if private.action is not None:
                self._office_offered = private.offers_office
                self._lookup_offer = None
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
        answer = text.rstrip(" .!?。？！")
        declined = " ".join(answer.replace(",", " ").split()) in DECLINED_OFFER
        if self._office_offered:
            self._office_offered = False
            if answer in CONFIRMED:
                return self.dialog.handoff("privacy_request", target="office")
            if declined:
                return Turn(OFFER_DECLINED_REPLY)
        offer, self._lookup_offer = self._lookup_offer, None
        if offer is not None:
            if answer in CONFIRMED:
                return Turn(lookup_handoff=offer)
            if declined:
                return Turn(OFFER_DECLINED_REPLY)
        return self.dialog.turn(text)

    def preload(self) -> None:
        if self.call_id is not None and self.verified_home is not None:
            try:
                with self.sessions() as db:
                    call = db.get(Call, self.call_id)
                    if call is not None and call.household_id is not None:
                        self._ticket_cache = self.now(), find_tickets(db, call.household_id)
            except SQLAlchemyError:
                self._ticket_cache = None

    def _lookup(self, db: Session, call: Call, kind: LookupKind, text: str) -> str:
        now = self.now()
        if kind == "status":
            if call.household_id is None:
                reply, target = privacy_rules().messages.unverified, "office"
            else:
                if self._ticket_cache is None or now - self._ticket_cache[0] >= timedelta(seconds=30):
                    self._ticket_cache = now, find_tickets(db, call.household_id)
                reply, target = ticket_reply(requested_ticket(self._ticket_cache[1], text))
        else:
            home = db.get(Household, call.household_id) if call.household_id is not None else None
            topic = notice_topic(text)
            notice = latest_notice(db, home.complex_id, home.building, topic, now) if home and home.complex_id else None
            reply, target = notice_reply(notice, now, get_notice_stale_hours(), topic=topic)
        call.outcome = call.outcome or kind
        self._lookup_offer = (kind, target) if target else None
        return reply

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
        reply_seq = None
        handoff_target = None
        handoff_reason = None
        hazard_type = hazard.id if hazard is not None else None
        try:
            with self.sessions.begin() as db:
                call = db.scalars(select(Call).where(Call.id == self.call_id).with_for_update()).one()
                if turn.lookup is not None:
                    log_state = f"{turn.lookup.upper()}_LOOKUP"
                    reply = self._lookup(db, call, turn.lookup, resident_text or "")
                if turn.lookup_handoff is not None:
                    kind, handoff_target = turn.lookup_handoff
                    handoff_reason = f"{kind}_lookup"
                    self.dialog.state = DialogState.HANDOFF
                    if record_handoff(call, handoff_reason, handoff_target, self.dialog.slots, self.verified_home):
                        reply = ("지금 관리사무소로 연결해 드릴게요." if handoff_target == "office"
                                 else "지금 상담원께 연결해 드릴게요.")
                    else:
                        handoff_target = handoff_reason = None
                        reply = "이미 위험 상황에 대한 연결 요청을 남겼어요."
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
                    reply_seq = seq
                    db.add(
                        CallTurn(call_id=call.id, seq=seq, speaker="hantong", text=reply, state=log_state or self.dialog.state)
                    )
                if handoff_target and handoff_reason:
                    event = queue_handoff(
                        db, call, seq + 1, ticket_no=saved.ticket_no if saved else None, target=handoff_target,
                        reason=handoff_reason, hazard_type=hazard_type, active_call=not closing,
                    )
        except SQLAlchemyError:
            if turn.lookup is not None:
                self._lookup_offer = None
                reply = "지금은 조회할 수 없어요. 잠시 뒤 다시 시도해 주세요."
            elif turn.lookup_handoff is not None:
                self.dialog.state = DialogState.INTENT
                reply = "연결 요청을 남기지 못했어요. 다시 시도해 주세요."
            elif turn.save is None:
                raise
            elif turn.save.target:
                self.dialog.state = DialogState.HANDOFF
                reply = f"{turn.text} 인계 요청을 남기지 못했어요.".strip()
            else:
                self.dialog.state = DialogState.HANDOFF
                reply = "접수가 잘 안 됐어요. 담당자 확인이 필요해요."
            saved = None
            event = None
            reply_seq = None

        self.closed = closing
        self.saved = saved or self.saved
        self._handoff_event = event
        self.last_reply_seq = reply_seq
        return reply

    def take_handoff(self) -> HandoffEvent | None:
        event, self._handoff_event = self._handoff_event, None
        return event


def run_call(channel: CallChannel, runtime: CallRuntime) -> SavedTicket | None:
    greeting = runtime.start()
    try:
        channel.send(greeting)
        runtime.preload()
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
