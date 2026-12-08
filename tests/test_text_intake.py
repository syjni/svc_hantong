import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db.models import Call, CallTurn, Complex, Household, Notice, SMSLog, Ticket
from app.db.session import get_engine
from app.dialog.state_machine import Dialog
from app.llm.contracts import DialogState
from app.llm.rules import RuleAdapter
from app.voice.channels import TextChannel
from app.voice.runtime import CallRuntime, run_call
from app.voice.text_simulator import DEMO_UTTERANCES
from seed.csv_data import load_kit
from seed.make_tickets import make_tickets
from seed.reset_tickets import delete_simulated_calls


pytestmark = pytest.mark.skipif(
    "DATABASE_URL" not in os.environ, reason="requires PostgreSQL and the initial migration",
)
NOW = datetime(2026, 12, 8, 4, 0, tzinfo=UTC)


@pytest.fixture
def sessions():
    with get_engine().connect() as connection:
        transaction = connection.begin()
        try:
            yield sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        finally:
            transaction.rollback()


class CountingAdapter(RuleAdapter):
    def __init__(self):
        self.states = []

    def interpret(self, state, utterance, slots, recent_turns):
        self.states.append(state)
        return super().interpret(state, utterance, slots, recent_turns)


def new_call(sessions, *, adapter=None, provider_id=None):
    return CallRuntime(
        sessions,
        Dialog(adapter or RuleAdapter()),
        provider_id or f"test-{uuid4()}",
        now=lambda: NOW,
    )


def play(runtime, inputs):
    lines = []
    turns = iter(inputs)
    result = run_call(TextChannel(lambda: next(turns, None), lines.append), runtime)
    return result, lines


def test_callback_reads_own_appointment_fresh_notice_and_offers_handoff(sessions, monkeypatch):
    monkeypatch.setenv("NOTICE_STALE_HOURS", "24")
    adapter = CountingAdapter()
    with sessions.begin() as db:
        complex_ = Complex(name="재전화 검증 단지", office_phone="010-0000-0000")
        db.add(complex_)
        db.flush()
        home = Household(complex_id=complex_.id, building="101", unit="1203", mobile_phone="010-0000-0000")
        db.add(home)
        db.flush()
        ticket = Ticket(
            household_id=home.id, ticket_no=f"TEST-{uuid4()}", status="SCHEDULED", location="주방", defect_type="누수",
            due_date=date(2026, 12, 23), visit_at=datetime(2026, 12, 12, 5, tzinfo=UTC),
        )
        notice = Notice(complex_id=complex_.id, building="101", topic="승강기", title="점검", body="수정 전 공지", updated_at=NOW)
        other_notice = Notice(complex_id=complex_.id, building="102", topic="소독", title="다른 동 공지", body="다른 동 소독", updated_at=NOW)
        db.add_all([ticket, notice, other_notice])
        db.flush()
        notice_id = notice.id

    runtime = CallRuntime(sessions, Dialog(adapter), f"test-{uuid4()}", from_number="+82 10-0000-0000", now=lambda: NOW)
    runtime.start()
    runtime.preload()
    assert runtime.receive("주방 누수 건 기사님은 언제 오세요?") == "주방 누수 건은 12월 12일 오후 2시에 방문 예정이에요."
    assert "다른 댁 정보" in runtime.receive("101동 1303호 기사님은 언제 오세요?")
    with sessions.begin() as db:
        db.get(Notice, notice_id).body = "방금 수정한 점검 공지입니다."
    assert runtime.receive("최신 공지 알려 주세요.") == (
        "공지를 읽어 드릴게요. 방금 수정한 점검 공지입니다. 12월 8일 오후 1시에 올라온 공지예요."
    )
    with sessions.begin() as db:
        db.get(Notice, notice_id).updated_at = NOW - timedelta(days=2)
    assert runtime.receive("승강기 공지 있나요?") == (
        "마지막 공지가 2일 전이라 지금과 다를 수 있어요. "
        "공지를 읽어 드릴게요. 방금 수정한 점검 공지입니다. "
        "12월 6일 오후 1시에 올라온 공지예요. 관리사무소로 연결해 드릴까요?"
    )
    missing_notice = "소독 관련 공지는 아직 없어요. 관리사무소로 연결해 드릴까요?"
    assert runtime.receive("소독 공지 있나요?") == missing_notice
    assert runtime.receive("아니요, 괜찮아요.") == "알겠어요. 더 도와드릴 일 있으세요?"
    assert runtime.take_handoff() is None and not runtime.closed
    assert runtime.receive("방역 공지 있나요?") == missing_notice
    assert runtime.receive("네.") == "지금 관리사무소로 연결해 드릴게요."
    event = runtime.take_handoff()
    assert event.target == "office" and event.reason == "notice_lookup" and event.ticket_no is None
    runtime.finish()
    assert runtime.saved is None and adapter.states == []

    unregistered = CallRuntime(sessions, Dialog(adapter), f"test-{uuid4()}", from_number="010-0000-000", now=lambda: NOW)
    unregistered.start()
    assert "등록된 번호로 확인되지 않아" in unregistered.receive("기사님은 언제 오세요?")
    unregistered.finish()
    assert adapter.states == []


@pytest.mark.parametrize("closing", ["끊을게요", "됐어요", "네, 고마워요.", "이 만 끊을게요"])
def test_spoken_goodbye_closes_incomplete_intake(sessions, closing):
    adapter = CountingAdapter()
    runtime = new_call(sessions, adapter=adapter)
    result, lines = play(runtime, ["물이 새요", closing, "주방이에요"])
    assert lines[-1] == "한통: 네, 전화 주셔서 고마워요. 편안한 하루 보내세요."
    assert result.status == "NEEDS_INFO" and runtime.closed
    assert adapter.states == [DialogState.INTENT]
    with sessions() as db:
        call = db.get(Call, runtime.call_id)
        assert call.ended_at is not None


def test_reset_removes_only_finished_simulations_and_restores_seed(sessions):
    rows = load_kit(Path(__file__).parents[1] / "seed" / "data")["tickets"][:1]
    with sessions.begin() as db:
        complex_ = Complex(name="초기화 검증 단지", office_phone="010-0000-0000")
        db.add(complex_)
        db.flush()
        home = Household(complex_id=complex_.id, building="101", unit="1203")
        db.add(home)
        db.flush()
        addresses = {("101", "1203"): home.id}
        # Use a distinct CSV key so the test leaves the running demo's seed untouched.
        rows[0].values["ticket_no"] = f"RESET-{uuid4()}"
        key = rows[0].values["ticket_no"]
        assert make_tickets(db, addresses, rows) == 1
        seed_ticket = db.scalar(select(Ticket).where(Ticket.ticket_no == key))
        seed_ticket.status, seed_ticket.visit_at = "DONE", None

        simulated = Call(provider_call_id=f"text-{uuid4()}", ended_at=NOW, household_id=home.id)
        active = Call(provider_call_id=f"text-{uuid4()}", household_id=home.id)
        regular = Call(provider_call_id=f"other-channel-{uuid4()}", ended_at=NOW, household_id=home.id)
        db.add_all([simulated, active, regular])
        db.flush()
        tickets = [Ticket(call_id=call.id, ticket_no=f"RESET-{uuid4()}", due_date=NOW.date())
                   for call in (simulated, active, regular)]
        db.add_all(tickets)
        db.flush()
        log = SMSLog(ticket_id=tickets[0].id, kind="receipt")
        turn = CallTurn(call_id=simulated.id, speaker="hantong", text="가상 통화")
        db.add_all([log, turn])
        db.flush()
        removed_call_id, kept_ids = simulated.id, (active.id, regular.id)
        removed_artifacts = (log.id, turn.id)

        assert delete_simulated_calls(db, complex_.id) == (1, 1)
        assert delete_simulated_calls(db, complex_.id) == (0, 0)
        assert make_tickets(db, addresses, rows, restore=True) == 1
        db.refresh(seed_ticket)
        assert seed_ticket.status == "SCHEDULED" and seed_ticket.visit_at == datetime(2026, 12, 12, 5, tzinfo=UTC)
        assert db.get(Call, removed_call_id) is None and all(db.get(Call, id_) is not None for id_ in kept_ids)
        assert db.get(SMSLog, removed_artifacts[0]) is None and db.get(CallTurn, removed_artifacts[1]) is None


def test_video_flow_answers_location_corrects_and_saves_only_after_agreement(sessions):
    adapter = CountingAdapter()
    runtime = new_call(sessions, adapter=adapter)
    assert DEMO_UTTERANCES[0] == "물이 새요"
    assert DEMO_UTTERANCES[-2:] == ("아니 욕실 말고 주방", "네 맞아요")

    turns, lines = iter(DEMO_UTTERANCES), []

    def read():
        utterance = next(turns, None)
        if utterance == "네 맞아요":
            with sessions() as db:
                assert db.scalar(select(Ticket).where(Ticket.call_id == runtime.call_id)) is None
        return utterance

    result = run_call(TextChannel(read, lines.append), runtime)
    assert lines[1] == "한통: 물이 어디에서 새나요? 욕실, 주방, 베란다처럼 말씀해 주세요."
    assert "욕실에서 어제부터 물이 샌다고 하셨어요." in lines[-3]
    assert lines[-2] == (
        "한통: 주방에서 어제부터 물이 샌다고 하셨어요. "
        "가끔 한 방울씩 떨어지고, 근처에 전등이나 콘센트는 없다고 하셨어요. 맞으세요?"
    )
    assert "욕실" not in lines[-2]
    assert result.ticket_no not in lines[-1]
    assert lines[-1].count(", 번이에요.") == 2
    assert "문자로도 보내 드릴게요." in lines[-1]
    assert "담당자가 확인해서 방문 일정을 알려 드릴게요." in lines[-1]
    assert "하자보수 처리 기한은 12월 23일이에요." in lines[-1]
    assert lines[-1].endswith("더 도와드릴 일 있으세요?")
    assert result.status == "RECEIVED"
    assert adapter.states == [
        DialogState.INTENT, DialogState.AS_INTAKE, DialogState.AS_CONFIRM,
    ]
    with sessions() as db:
        record = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert record.location == "주방"
        assert record.started_at_raw == "어제부터"
        assert record.started_at == date(2026, 12, 7)
        assert record.severity == "가끔 한 방울씩"
        assert record.hazard_nearby == "없음"
        assert record.missing_fields == []
        assert record.urgent is False and record.hazard_type is None
        assert record.due_date == date(2026, 12, 23)
        assert record.idempotency_key == f"{runtime.call_id}:1"
        turns = db.scalars(
            select(CallTurn).where(CallTurn.call_id == runtime.call_id).order_by(CallTurn.seq)
        ).all()
        assert [turn.text for turn in turns if turn.speaker == "resident"] == list(DEMO_UTTERANCES)
        assert db.get(Call, runtime.call_id).ended_at == NOW


def test_disconnect_without_agreement_saves_needs_info_after_complete_readback(sessions):
    runtime = new_call(sessions)
    result, lines = play(runtime, DEMO_UTTERANCES[:-1])
    assert result.status == "NEEDS_INFO"
    assert "맞으세요?" in lines[-1]
    assert all("접수됐어요" not in line and result.ticket_no not in line for line in lines)
    with sessions() as db:
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert ticket.location == "주방"
        assert ticket.missing_fields == []
        assert db.get(Call, runtime.call_id).handoff_reason == "disconnected"


@pytest.mark.parametrize(
    ("utterances", "reason"),
    [(("물이 새요",), "disconnected"), (("물이 새요", "글쎄요", "잘 모르겠어요"), "retry_exceeded")],
)
def test_missing_details_save_needs_info(sessions, utterances, reason):
    runtime = new_call(sessions)
    result, lines = play(runtime, utterances)
    assert result.status == "NEEDS_INFO"
    assert not any(result.ticket_no in line for line in lines)
    with sessions() as db:
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert ticket.missing_fields == ["location", "started_at", "severity", "hazard_nearby"]
        assert db.get(Call, runtime.call_id).handoff_reason == reason


def test_rejecting_readback_requires_a_fresh_confirmation(sessions):
    runtime = new_call(sessions)
    result, lines = play(runtime, (*DEMO_UTTERANCES[:-1], "아니요", "네"))
    assert result.status == "NEEDS_INFO"
    assert lines[-2] == "한통: 어느 부분을 고칠까요?"
    assert all("접수됐어요" not in line for line in lines)


def test_replaying_same_call_does_not_change_or_duplicate_saved_ticket(sessions):
    provider_id = f"test-{uuid4()}"
    first, replay = (new_call(sessions, provider_id=provider_id) for _ in range(2))
    initial, _ = play(first, DEMO_UTTERANCES)
    repeated, _ = play(replay, (*DEMO_UTTERANCES[:-1], "아니 주방 말고 거실", "네 맞아요"))
    assert initial.status == repeated.status == "RECEIVED"
    assert not initial.reused and repeated.reused
    assert initial.ticket_no == repeated.ticket_no
    assert first.call_id == replay.call_id
    with sessions() as db:
        record = db.scalars(select(Ticket).where(Ticket.call_id == first.call_id)).one()
        assert record.location == "주방"


def test_undated_expression_and_unknown_hazard_can_be_confirmed(sessions):
    runtime = new_call(sessions)
    result, _ = play(
        runtime,
        ("물이 새요", "욕실이에요. 아들 왔다 간 다음 날부터 조금씩 새요.", "잘 모르겠어요", "네"),
    )
    assert result.status == "RECEIVED"
    with sessions() as db:
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert ticket.started_at_raw == "아들 왔다 간 다음 날부터"
        assert ticket.started_at is None
        assert ticket.hazard_nearby == "모르겠다"
        assert ticket.needs_site_check is True


def test_risk_check_sees_raw_text_before_redaction_and_bypasses_adapter(sessions):
    adapter = CountingAdapter()
    runtime = new_call(sessions, adapter=adapter)
    fake_number = "000000-0000000"
    result, lines = play(runtime, ("물이 새요", f"부엌이에요. 가스 냄새도 나요. 주민번호는 {fake_number}예요."))
    assert adapter.states == [DialogState.INTENT]
    assert result.status == "NEEDS_INFO"
    assert lines[-1] == (
        "한통: 지금 바로 가스 밸브를 잠그고, 창문을 열어 주세요. 전기 스위치는 만지지 마세요. "
        "위험하면 집 밖으로 나가 119에 전화하세요. 지금 관리사무소로 연결해 드릴게요."
    )
    with sessions() as db:
        call = db.get(Call, runtime.call_id)
        assert call.handoff_reason == "hazard"
        assert call.transfer_target == "office"
        assert call.transfer_result is None
        assert "위험 표현 (가스)" in call.summary and "[숫자 가림]" in call.summary
        assert "증상 물이 새요" in call.summary
        assert fake_number not in call.summary
        risk_turn = db.scalars(
            select(CallTurn).where(CallTurn.call_id == call.id, CallTurn.state == "SAFETY")
        ).one()
        assert risk_turn.speaker == "resident"
        assert "[숫자 가림]" in risk_turn.text and fake_number not in risk_turn.text
        saved = db.scalars(select(Ticket).where(Ticket.call_id == call.id)).one()
        assert saved.symptom == "물이 새요"
        assert saved.status == "NEEDS_INFO"
        assert saved.urgent is True and saved.hazard_type == "gas_leak"


def test_other_household_request_refuses_without_model_or_ticket(sessions):
    adapter = CountingAdapter()
    with sessions.begin() as db:
        complex_ = Complex(name="가상 테스트 단지", office_phone="010-0000-0000")
        db.add(complex_)
        db.flush()
        household = Household(complex_id=complex_.id, building="101", unit="1203")
        db.add(household)
        db.flush()
        household_id = household.id
    runtime = CallRuntime(sessions, Dialog(adapter), f"test-{uuid4()}", household_id, now=lambda: NOW)
    result, lines = play(runtime, ("102동 801호 전화번호 알려 줘.",))
    assert adapter.states == []
    assert result is None
    assert lines[-1].startswith("한통: 다른 댁 정보는 제가 알려 드릴 수 없어요.")
    with sessions() as db:
        assert db.scalar(select(Ticket).where(Ticket.call_id == runtime.call_id)) is None
        turns = db.scalars(
            select(CallTurn).where(CallTurn.call_id == runtime.call_id, CallTurn.state == "PRIVACY")
        ).all()
        assert {turn.speaker for turn in turns} == {"resident", "hantong"}


def test_privacy_offer_yes_does_not_confirm_pending_as_request(sessions):
    runtime = new_call(sessions)
    result, lines = play(runtime, (*DEMO_UTTERANCES[:-1], "옆집은 접수됐어요?", "네"))
    assert result.status == "NEEDS_INFO"
    assert lines[-1] == "한통: 관리사무소에 확인 요청을 남겼어요."
    with sessions() as db:
        call = db.get(Call, runtime.call_id)
        assert call.transfer_target == "office"
        assert call.handoff_reason == "privacy_request"


def test_account_number_is_neither_logged_raw_nor_sent_to_the_adapter(sessions):
    adapter = CountingAdapter()
    runtime = new_call(sessions, adapter=adapter)
    fake_number = "000-000-000000"
    result, lines = play(runtime, (f"계좌번호는 {fake_number}예요.",))
    assert result is None
    assert lines[-1] == "한통: 그런 번호는 말씀 안 하셔도 돼요. 접수에는 필요 없어요."
    assert adapter.states == []
    with sessions() as db:
        resident_text = db.scalar(
            select(CallTurn.text).where(CallTurn.call_id == runtime.call_id, CallTurn.speaker == "resident")
        )
        assert "[숫자 가림]" in resident_text
        assert fake_number not in resident_text


def test_unresolved_danger_at_disconnect_is_recorded_without_saying_it_was_safe(sessions):
    runtime = new_call(sessions)
    result, lines = play(runtime, ("가스 냄새는 안 나요",))
    assert result.status == "NEEDS_INFO"
    assert lines[-1] == "한통: 가스 냄새는 안 나시는 거죠?"
    with sessions() as db:
        call = db.get(Call, runtime.call_id)
        assert call.handoff_reason == "hazard"
        assert call.transfer_target == "office"
        assert call.ended_at == NOW
        stored = db.scalars(select(Ticket).where(Ticket.call_id == call.id)).one()
        assert stored.urgent is True and stored.hazard_type == "gas_leak"
        event = db.scalars(select(CallTurn).where(CallTurn.call_id == call.id, CallTurn.tool_name == "handoff")).one()
        assert event.tool_payload["active_call"] is False


def test_risk_after_agreement_does_not_announce_a_receipt_again(sessions):
    runtime = new_call(sessions)
    result, lines = play(runtime, (*DEMO_UTTERANCES, "부엌에서 가스 냄새가 나요."))
    assert result.status == "RECEIVED"
    assert lines[-1].endswith("지금 관리사무소로 연결해 드릴게요.")
    assert "접수번호" not in lines[-1]
    with sessions() as db:
        stored = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert stored.status == "RECEIVED"
        assert stored.urgent is True and stored.hazard_type == "gas_leak"
        call = db.get(Call, runtime.call_id)
        assert (call.handoff_reason, call.transfer_target) == ("hazard", "office")


def test_handoff_event_is_committed_and_dispatched_once_after_the_announcement(sessions):
    runtime = new_call(sessions)
    turns = iter(("가스 냄새가 나요.", "가스 냄새가 나요."))
    lines, dispatched = [], []

    class RecordingChannel(TextChannel):
        def handoff(self, event):
            assert lines[-1].endswith("지금 관리사무소로 연결해 드릴게요.")
            with sessions() as db:
                stored = db.get(CallTurn, event.id)
                assert stored.tool_name == "handoff"
                assert stored.tool_payload == {
                    "ticket_no": event.ticket_no,
                    "target": "office",
                    "reason": "hazard",
                    "hazard_type": "gas_leak",
                    "active_call": True,
                }
            dispatched.append(event)

    result = run_call(RecordingChannel(lambda: next(turns, None), lines.append), runtime)
    assert result.status == "NEEDS_INFO"
    [event] = dispatched
    assert event.active_call and event.target == "office"
    assert event.provider_call_id == runtime.provider_call_id
    with sessions() as db:
        rows = db.scalars(select(CallTurn).where(
            CallTurn.call_id == runtime.call_id, CallTurn.tool_name == "handoff"
        )).all()
        assert len(rows) == 1
        assert db.get(Call, runtime.call_id).transfer_result is None


@pytest.mark.parametrize(
    ("utterance", "kind", "first_sentence"),
    [
        ("콘센트에서 스파크가 튀어요.", "electric", "전기 설비에서 떨어져 주세요."),
        ("콘센트에 물이 닿아요.", "water_electric", "물이 고인 곳에서 떨어져 주세요."),
        ("현관에 연기가 나요.", "fire_smoke", "연기를 피해 안전한 곳으로 이동하세요."),
    ],
)
def test_each_other_hazard_speaks_briefly_then_requests_office_handoff(sessions, utterance, kind, first_sentence):
    runtime = new_call(sessions)
    result, lines = play(runtime, (utterance,))
    assert result.status == "NEEDS_INFO"
    assert lines[-1].startswith(f"한통: {first_sentence} ")
    assert lines[-1].endswith("119에 전화하세요. 지금 관리사무소로 연결해 드릴게요.")
    with sessions() as db:
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert ticket.urgent is True and ticket.hazard_type == kind


def test_verified_safety_denial_resumes_the_original_as_request(sessions):
    adapter = CountingAdapter()
    runtime = new_call(sessions, adapter=adapter)
    result, lines = play(runtime, ("가스 냄새는 안 나는데, 가스레인지 불이 잘 안 붙어요.", "네, 안 나요."))
    assert lines[1] == "한통: 가스 냄새는 안 나시는 거죠?"
    assert lines[2] == "한통: 집 안 어디에서 그래요?"
    assert adapter.states == [DialogState.INTENT]
    assert result.status == "NEEDS_INFO"
    with sessions() as db:
        call = db.get(Call, runtime.call_id)
        assert call.handoff_reason == "disconnected"
