import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.actions.handoff import HandoffEvent, queue_handoff, record_handoff
from app.actions.extensions import ExtensionSubmission, save_extension
from app.actions.lookups import (
    RECENT_REFERENCE, LookupKind, TransferTarget, find_household_by_number, find_tickets, latest_notice,
    latest_ticket, lookup_kind, notice_reply, notice_topic, requested_ticket, ticket_reply, ticket_title,
)
from app.actions.send_sms import queue_receipt, send_queued_sms
from app.actions.tickets import SavedTicket, save_ticket
from app.db.models import Call, CallTurn, Household, Ticket
from app.dialog.address import without_addresses
from app.dialog.endpoint import unfinished_utterance
from app.dialog.repeat import asks_to_repeat, repeat_prompt
from app.dialog.state_machine import CONFIRMED, END, REJECTED, Dialog, SaveRequest, Turn, handoff_target
from app.dialog.templates import (
    ASK_FURTHER_HELP, FURTHER_HELP, URGENT_AGENT_HANDOFF_RECORDED, URGENT_HANDOFF_RECORDED, receipt_confirmation,
)
from app.llm.contracts import AdapterError, DialogState
from app.llm.rules import normalize_leak_transcript
from app.safety.hazards import WATER_CONTACT, HazardGate, HazardRule, RiskAction, RiskDecision, inspect_risk
from app.safety.privacy import PrivacyAction, PrivacyDecision, inspect_privacy, privacy_rules
from app.settings import get_notice_stale_hours
from app.voice.channels import CallChannel, CallInput, Dtmf, RecognitionFailure
from app.voice.extensions import UNVERIFIED, VISIT_DATE_STATEMENT, ExtensionFlow, is_vehicle_request

DECLINED_OFFER = REJECTED | {"괜찮아요", "아니 괜찮아요", "아니요 괜찮아요", "아뇨 괜찮아요", "연결 안 해도 돼요"}
OFFER_DECLINED_REPLY = f"알겠어요. {FURTHER_HELP}"
NO_MORE_HELP = {"없어요", "없습니다", "아니요", "아니", "아뇨", "괜찮아요", "됐어요"}
CONFIRMATION_DIGITS = {"1": "네, 맞아요.", "2": "아니요."}
RESUME_AFTER_DENIAL = "알겠어요. 어떤 불편이 있는지 말씀해 주세요."
RESUME_REGISTERED = "등록된 세대 기준으로 진행할게요. 어떤 불편이 있으세요?"
RECENT_NOT_FOUND = "이전에 접수한 내용을 찾지 못했어요. 어떤 불편이 있으세요?"


@dataclass(frozen=True)
class InputDecision:
    turn: Turn
    text: str
    log_state: str | None = None
    hazard: HazardRule | None = None
    hazard_utterance: str | None = None
    lookup_text: str | None = None
    hazard_candidate: HazardRule | None = None
    privacy_action: PrivacyAction | None = None
    repeat: bool = False
    extension: ExtensionSubmission | None = None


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
        self.extension = ExtensionFlow()
        self.verified_home: tuple[str, str] | None = None
        self._deferred: PrivacyDecision | None = None
        self._office_offered = False
        self._lookup_offer: tuple[LookupKind, TransferTarget] | None = None
        self._address_confirmation: str | None = None
        self._recent_confirmation: int | None = None
        self._ticket_cache: tuple[datetime, list[Ticket]] | None = None
        self.call_id: int | None = None
        self.saved: SavedTicket | None = None
        self.receipt: tuple[str, str | None] | None = None
        self.closed = False
        self.last_reply_seq: int | None = None
        self.reply_slow = False
        self._last_prompt = ""
        self._last_prompt_safety = False
        self._repeat_count = 0
        self._recognition_failures = 0
        self._handoff_event: HandoffEvent | None = None

    @property
    def pending_handoff(self) -> HandoffEvent | None:
        return self._handoff_event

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
            self.household_id = call.household_id
            if new_id is not None:
                db.add(CallTurn(call_id=new_id, seq=1, speaker="hantong", text=greeting, state="GREETING"))
        self.call_id = call_id
        self.extension.call_id = call_id
        self.verified_home = verified_home
        self._last_prompt = greeting
        return greeting

    @property
    def can_receive_dtmf(self) -> bool:
        return (
            not self.closed and (self.dialog.can_confirm or self.extension.can_confirm) and not self.hazards.pending
            and self._deferred is None and self._address_confirmation is None
            and self._recent_confirmation is None and self._lookup_offer is None and not self._office_offered
        )

    def receive(self, raw: CallInput, on_decision: Callable[[InputDecision], None] | None = None) -> str:
        if self.closed:
            return ""
        if isinstance(raw, RecognitionFailure):
            planned = self._recognition_failure()
        elif isinstance(raw, Dtmf):
            if not self.can_receive_dtmf or raw.digit not in CONFIRMATION_DIGITS:
                return ""
            planned = self.decide(CONFIRMATION_DIGITS[raw.digit])
            if planned is not None:
                planned = replace(planned, text=f"버튼 {raw.digit}")
        else:
            planned = self.decide(raw)
        if planned is None:
            return ""
        if not isinstance(raw, RecognitionFailure):
            self._recognition_failures = 0
        if on_decision:
            on_decision(planned)
        reply = self._apply(
            planned.turn, planned.text, log_state=planned.log_state, hazard=planned.hazard,
            hazard_utterance=planned.hazard_utterance, lookup_text=planned.lookup_text,
            extension=planned.extension,
        )
        self.reply_slow = planned.repeat
        if reply and not planned.repeat:
            self._last_prompt = reply
            self._last_prompt_safety = planned.hazard is not None
            self._repeat_count = 0
        self.dialog.history.append((planned.text, reply))
        return reply

    def _recognition_failure(self) -> InputDecision | None:
        text = "[인식 실패]"
        self.dialog.llm_called = False
        self._recognition_failures += 1
        if not self.dialog.phone_handoffs or self._recognition_failures < 2:
            prompt = self._last_prompt or "다시 말씀해 주세요."
            return InputDecision(Turn(f"잘 못 들었어요. {prompt}"), text, log_state="STT_RETRY", repeat=True)
        if pending := self.hazards.pending:
            return self._guard(RiskDecision(RiskAction.HANDOFF, pending.rule), PrivacyDecision(text), text)
        if self.dialog.state in {DialogState.AS_INTAKE, DialogState.AS_CONFIRM}:
            return InputDecision(self.dialog.handoff("retry_exceeded"), text)
        return InputDecision(Turn(direct_handoff="agent", direct_handoff_reason="retry_exceeded"), text)

    def should_wait_for_speech(self, text: str) -> bool:
        if not unfinished_utterance(text) or handoff_target(text):
            return False
        risk = inspect_risk(text, water_context=self._water_context(text))
        return not risk or risk.action != RiskAction.HANDOFF

    def decide(self, raw: str) -> InputDecision | None:
        self.dialog.llm_called = False
        self.dialog.last_intent = None
        if self._last_prompt and asks_to_repeat(raw, last_prompt=self._last_prompt):
            self._repeat_count += 1
            text = repeat_prompt(self._last_prompt, self._repeat_count, safety=self._last_prompt_safety)
            return InputDecision(Turn(text), raw.strip(), log_state="REPEAT", repeat=True)
        if target := handoff_target(raw):
            if pending := self.hazards.pending:
                private = inspect_privacy(raw, self.verified_home)
                return self._guard(RiskDecision(RiskAction.HANDOFF, pending.rule), private, private.text)
            explicit_risk = inspect_risk(raw, water_context=self._water_context(raw))
            if explicit_risk is None or explicit_risk.action == RiskAction.NO_CONTACT:
                self.extension.reset()
                self._deferred = None
                self._office_offered = False
                self._lookup_offer = self._address_confirmation = self._recent_confirmation = None
                return InputDecision(self.dialog.request_handoff(target), inspect_privacy(raw, self.verified_home).text)
        checking_water = self.dialog.checking_water_near_electricity
        risk, remaining = self.hazards.analyze(
            raw, water_context=self._water_context(raw), checking_water_near_electricity=checking_water,
        )
        private = inspect_privacy(raw, self.verified_home)
        text = private.text
        if risk is None and not text:
            return None
        if remaining != raw and private.action is None:
            private = inspect_privacy(remaining, self.verified_home)
        if risk and risk.action == RiskAction.CLEARED:
            deferred, self._deferred = self._deferred, None
            if remaining == raw and not risk.confirm_positive and private.action is None and deferred is not None:
                private = deferred
        if guarded := self._guard(risk, private, text):
            return guarded

        intercepted = None
        lookup_text = private.text

        def inspect_rewrite(corrected: str) -> Turn | None:
            nonlocal intercepted, lookup_text
            corrected_risk, corrected_remaining = self.hazards.analyze(
                corrected, water_context=self._water_context(corrected), inferred=True,
                cleared=risk.rule.id if risk and risk.action == RiskAction.CLEARED else None,
                checking_water_near_electricity=checking_water,
            )
            corrected_private = inspect_privacy(corrected, self.verified_home)
            lookup_text = corrected_remaining if corrected_private.action is None else corrected_private.text
            logged = corrected_private.text if corrected_private.action == PrivacyAction.SENSITIVE else text
            intercepted = self._guard(corrected_risk, corrected_private, logged)
            return intercepted.turn if intercepted else None

        normalized = normalize_leak_transcript(private.text)
        if normalized != private.text and inspect_rewrite(normalized) is not None:
            return intercepted
        if (
            self.dialog.state in {DialogState.INTENT, DialogState.AS_SAVED}
            and not (self._address_confirmation or self._recent_confirmation or self._office_offered or self._lookup_offer)
        ):
            lookup = lookup_kind(normalized)
            vehicle_date = (
                lookup == "status" and (self.extension.kind == "vehicle" or is_vehicle_request(normalized))
                and VISIT_DATE_STATEMENT.search(normalized)
            )
            if END.fullmatch(normalized.rstrip(" .!?。？！")) or (lookup and not vehicle_date):
                if self.extension.active:
                    self.extension.reset()
            else:
                def rewrite_extension(kind: str, utterance: str) -> str | None:
                    correct = getattr(self.dialog.adapter, "correct_extension", None)
                    if correct is None:
                        return None
                    if self.dialog.on_llm_start:
                        self.dialog.on_llm_start()
                    self.dialog.llm_called = True
                    try:
                        corrected = correct(kind, utterance)
                    except AdapterError:
                        return None
                    if corrected and corrected != utterance and inspect_rewrite(corrected) is None:
                        return corrected
                    return None

                if reply := self.extension.accept(normalized, self.sessions, self.household_id, self.now(), rewrite_extension):
                    return intercepted or InputDecision(
                        Turn(reply.text), text, log_state=reply.state, extension=reply.submission,
                    )
        original = text if remaining != raw else private.text
        turn = self._normal_turn(normalized, original_text=original, inspect_rewrite=inspect_rewrite)
        return intercepted or InputDecision(turn, text, lookup_text=turn.lookup_text or lookup_text)

    def _water_context(self, text: str) -> bool:
        return self.dialog.checking_water_near_electricity or (
            self.dialog.slots.defect_type == "누수" and bool(WATER_CONTACT.search(text))
        )

    def _guard(self, risk: RiskDecision | None, private: PrivacyDecision, text: str) -> InputDecision | None:
        if private.action is not None or (risk and risk.action in {RiskAction.HANDOFF, RiskAction.CONFIRM}):
            self._address_confirmation = None
            self._recent_confirmation = None
            self.extension.selected = None
        if risk and risk.action == RiskAction.HANDOFF:
            self.extension.reset()
            self.hazards.pending = None
            deferred, self._deferred = self._deferred, None
            self._office_offered = False
            self._lookup_offer = None
            return InputDecision(
                self.dialog.safety_handoff(risk.rule.message), text, hazard=risk.rule,
                hazard_utterance=f"{deferred.text} / {text}" if deferred else None,
            )
        if risk and risk.action == RiskAction.CONFIRM:
            self._deferred = self._deferred or private
            self._office_offered = False
            self._lookup_offer = None
            return InputDecision(
                Turn(risk.question or ""), text, log_state=DialogState.SAFETY,
                hazard_candidate=risk.rule if risk.confirm_positive else None,
            )
        if private.action is not None:
            self._office_offered = private.offers_office
            self._lookup_offer = None
            if private.action == PrivacyAction.ADDRESS_MISMATCH:
                self._address_confirmation = private.text
            return InputDecision(Turn(private.message), text, log_state="PRIVACY", privacy_action=private.action)
        if risk and risk.action == RiskAction.NO_CONTACT:
            if self.dialog.checking_water_near_electricity or self.dialog.can_confirm:
                return InputDecision(self.dialog.accept_no_water_contact(fixtures_present=risk.fixtures_present), text)
        if risk and risk.action == RiskAction.CLEARED:
            if risk.fixtures_present and self.dialog.checking_water_near_electricity:
                return InputDecision(self.dialog.accept_no_water_contact(fixtures_present=True), text)
            if risk.confirm_positive:
                return InputDecision(Turn(RESUME_AFTER_DENIAL), text)
        return None

    def finish(self) -> None:
        if not self.closed:
            turn = self.dialog.finish()
            if self.hazards.pending is not None:
                target = "agent" if self.dialog.phone_handoffs else "office"
                self._apply(
                    Turn(save=SaveRequest(agreed=False, handoff_reason="hazard", target=target)),
                    hazard=self.hazards.pending.rule,
                    hazard_utterance=self._deferred.text if self._deferred is not None else None,
                )
            else:
                self._apply(turn)

    def _normal_turn(self, text: str, *, original_text: str, inspect_rewrite: Callable[[str], Turn | None]) -> Turn:
        answer = text.rstrip(" .!?。？！")
        normalized = " ".join(answer.replace(",", " ").split())
        if self._last_prompt.endswith(FURTHER_HELP):
            if normalized in NO_MORE_HELP:
                return self.dialog.finish(spoken=True)
            if self.dialog.state in {DialogState.AS_SAVED, DialogState.HANDOFF} and normalized in CONFIRMED:
                return Turn(ASK_FURTHER_HELP)
        declined = normalized in DECLINED_OFFER
        address, self._address_confirmation = self._address_confirmation, None
        recent, self._recent_confirmation = self._recent_confirmation, None
        if address is not None and answer in CONFIRMED:
            scope = re.sub(r"^(?:인데(?:요)?|이에요|예요|입니다|이고)[,\s]*", "", without_addresses(address))
            if kind := self._requested_lookup(scope):
                return Turn(lookup=kind, lookup_text=scope)
            return Turn(RESUME_REGISTERED)
        if recent is not None and answer in CONFIRMED:
            return Turn(lookup="status", lookup_ticket_id=recent)
        if (address is not None or recent is not None) and declined:
            return Turn(OFFER_DECLINED_REPLY)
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
        if self.dialog.state == DialogState.INTENT and self._requested_lookup(text) == "recent":
            return Turn(lookup="recent")
        return self.dialog.turn(text, original_text=original_text, inspect_rewrite=inspect_rewrite)

    def _requested_lookup(self, text: str) -> LookupKind | None:
        kind = lookup_kind(text)
        if self.verified_home is not None and kind != "notice" and RECENT_REFERENCE.search(text):
            return "recent"
        return kind

    def preload(self) -> None:
        if self.call_id is not None and self.verified_home is not None:
            try:
                with self.sessions() as db:
                    call = db.get(Call, self.call_id)
                    if call is not None and call.household_id is not None:
                        self._ticket_cache = self.now(), find_tickets(db, call.household_id)
            except SQLAlchemyError:
                self._ticket_cache = None

    def _lookup(
        self, db: Session, call: Call, kind: LookupKind, text: str, *, ticket_id: int | None,
    ) -> tuple[str, dict[str, str | None] | None]:
        now = self.now()
        if kind == "recent":
            ticket = latest_ticket(db, call.household_id) if call.household_id is not None else None
            self._recent_confirmation = ticket.id if ticket is not None else None
            reply = f"지난번 {ticket_title(ticket)} 건 말씀이세요?" if ticket is not None else RECENT_NOT_FOUND
            return reply, None
        if kind == "status":
            ticket = None
            if call.household_id is None:
                reply, target = privacy_rules().messages.unverified, "office"
            elif ticket_id is not None:
                ticket = db.scalar(select(Ticket).where(Ticket.id == ticket_id, Ticket.household_id == call.household_id))
                reply, target = ticket_reply(ticket)
            else:
                if self._ticket_cache is None or now - self._ticket_cache[0] >= timedelta(seconds=30):
                    self._ticket_cache = now, find_tickets(db, call.household_id)
                ticket = requested_ticket(self._ticket_cache[1], text)
                reply, target = ticket_reply(ticket)
            fields = {"ticket_no": ticket.ticket_no if ticket is not None else None}
        else:
            home = db.get(Household, call.household_id) if call.household_id is not None else None
            topic = notice_topic(text)
            notice = latest_notice(db, home.complex_id, home.building, topic, now) if home and home.complex_id else None
            reply, target = notice_reply(notice, now, get_notice_stale_hours(), topic=topic)
            fields = {
                "topic": notice.topic if notice is not None else topic,
                "building": home.building if home is not None else None,
            }
        call.outcome = call.outcome or kind
        self._lookup_offer = (kind, target) if target else None
        return reply, fields

    def _apply(
        self, turn: Turn, resident_text: str | None = None, *, log_state: str | None = None,
        hazard: HazardRule | None = None, hazard_utterance: str | None = None, lookup_text: str | None = None,
        extension: ExtensionSubmission | None = None,
    ) -> str:
        if self.call_id is None:
            raise RuntimeError("Start the call before applying a turn")
        closing = self.dialog.state == DialogState.CLOSING
        state_before_save = self.dialog.state
        reply, saved = turn.text, None
        event = None
        reply_seq = None
        sms_id = None
        receipt_number = None
        handoff_target = None
        handoff_reason = None
        lookup_fields = None
        extension_saved = False
        hazard_type = hazard.id if hazard is not None else None
        try:
            with self.sessions.begin() as db:
                call = db.scalars(select(Call).where(Call.id == self.call_id).with_for_update()).one()
                if extension is not None:
                    request = save_extension(db, call, extension, self.now())
                    if request is not None:
                        reply = self.extension.receipt(request)
                        extension_saved = True
                        call.outcome = call.outcome or extension.kind
                    elif call.household_id is not None and (home := db.get(Household, call.household_id)) is not None:
                        unavailable = self.extension.unavailable(db, home, self.now())
                        reply, log_state = unavailable.text, unavailable.state
                    else:
                        self.extension.reset()
                        reply = UNVERIFIED
                if turn.lookup is not None:
                    log_state = f"{turn.lookup.upper()}_LOOKUP"
                    reply, lookup_fields = self._lookup(
                        db, call, turn.lookup, lookup_text or resident_text or "", ticket_id=turn.lookup_ticket_id,
                    )
                if turn.direct_handoff is not None or turn.lookup_handoff is not None:
                    if turn.lookup_handoff is not None:
                        kind, handoff_target = turn.lookup_handoff
                        handoff_reason = f"{kind}_lookup"
                    else:
                        handoff_target, handoff_reason = turn.direct_handoff, turn.direct_handoff_reason
                    self.dialog.state = DialogState.HANDOFF
                    if record_handoff(call, handoff_reason, handoff_target, self.dialog.slots, self.verified_home):
                        target = "관리사무소로" if handoff_target == "office" else "상담원께"
                        reply = f"{reply} 지금 {target} 연결해 드릴게요.".strip()
                    else:
                        handoff_target = handoff_reason = None
                        reply = "이미 위험 상황에 대한 연결 요청을 남겼어요."
                if turn.save is not None:
                    saved = save_ticket(
                        db, call, 1, self.dialog.slots, agreed=turn.save.agreed, received_at=self.now(),
                        hazard_type=hazard_type, unverified_slots=self.dialog.unverified_slots,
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
                        call.outcome = "ticket"
                        call.handoff_reason = None if received else turn.save.handoff_reason
                    if not closing:
                        if turn.save.target:
                            self.dialog.state = DialogState.HANDOFF
                            if hazard is not None:
                                handoff = (URGENT_AGENT_HANDOFF_RECORDED if turn.save.target == "agent"
                                           else URGENT_HANDOFF_RECORDED)
                            elif turn.save.handoff_reason == "user_request" and handoff_target:
                                target = "관리사무소로" if handoff_target == "office" else "상담원께"
                                handoff = f"지금 {target} 연결해 드릴게요. 말씀하신 내용은 남겼어요."
                            elif handoff_target:
                                target = "상담원에게" if handoff_target == "agent" else "관리사무소에"
                                handoff = f"{target} 확인 요청을 남겼어요."
                            else:
                                handoff = "이미 위험 상황에 대한 연결 요청을 남겼어요."
                            reply = f"{reply} {handoff}" if reply else handoff
                        elif received:
                            self.dialog.state = DialogState.AS_SAVED
                            ticket = db.scalar(select(Ticket).where(Ticket.ticket_no == saved.ticket_no))
                            sms_id = queue_receipt(db, ticket) if ticket is not None else None
                            reply = receipt_confirmation(saved.ticket_no, saved.due_date, sms=sms_id is not None)
                            receipt_number = saved.ticket_no
                        else:
                            self.dialog.state = DialogState.AS_SAVED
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
                        CallTurn(
                            call_id=call.id, seq=seq, speaker="hantong", text=reply,
                            state=log_state or self.dialog.state, llm_called=self.dialog.llm_called if resident_text else None,
                            tool_name=log_state.lower() if lookup_fields is not None else None,
                            tool_payload=lookup_fields,
                        )
                    )
                if handoff_target and handoff_reason:
                    event = queue_handoff(
                        db, call, seq + 1, ticket_no=saved.ticket_no if saved else None, target=handoff_target,
                        reason=handoff_reason, hazard_type=hazard_type, active_call=not closing,
                    )
        except SQLAlchemyError:
            if extension is not None:
                reply = "지금은 요청을 저장할 수 없어요. 다시 말씀해 주세요."
            elif turn.lookup is not None:
                self._lookup_offer = None
                reply = "지금은 조회할 수 없어요. 잠시 뒤 다시 시도해 주세요."
            elif turn.direct_handoff is not None or turn.lookup_handoff is not None:
                self.dialog.state = DialogState.INTENT
                reply = "연결 요청을 남기지 못했어요. 다시 시도해 주세요."
            elif turn.save is None:
                raise
            elif turn.save.target:
                self.dialog.state = DialogState.HANDOFF
                reply = f"{turn.text} 인계 요청을 남기지 못했어요.".strip()
            elif self.dialog.phone_handoffs and not closing:
                return self._apply(
                    Turn("접수를 저장하지 못했어요.", direct_handoff="agent", direct_handoff_reason="save_failed"),
                    resident_text,
                )
            else:
                reply = "접수가 잘 안 됐어요. 다시 말씀해 주세요."
            saved = None
            event = None
            reply_seq = None
            sms_id = None
            receipt_number = None
        else:
            if extension_saved:
                self.extension.reset()

        delivery_status = None
        if sms_id is not None:
            with self.sessions() as db:
                delivery_status = send_queued_sms(db, sms_id)

        self.closed = closing
        self.receipt = (receipt_number, delivery_status) if receipt_number else None
        if saved is not None:
            self._ticket_cache = None
        self.saved = saved or self.saved
        self._handoff_event = event
        self.last_reply_seq = reply_seq
        return reply

    def take_handoff(self) -> HandoffEvent | None:
        event, self._handoff_event = self._handoff_event, None
        return event


def run_call(
    channel: CallChannel, runtime: CallRuntime, *, on_decision: Callable[[InputDecision], None] | None = None,
) -> SavedTicket | None:
    greeting = runtime.start()
    try:
        channel.send(greeting)
        runtime.preload()
        while not runtime.closed and (utterance := channel.receive()) is not None:
            response = runtime.receive(utterance, on_decision=on_decision)
            if response:
                channel.send(response, slow=runtime.reply_slow)
            event = runtime.take_handoff()
            if event is not None and event.active_call:
                channel.handoff(event)
    finally:
        runtime.finish()
    return runtime.saved
