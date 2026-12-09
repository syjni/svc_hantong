import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db.models import Call, CallTurn, Complex, Household, Notice, SMSLog, Ticket
from app.db.session import get_engine
from app.dialog.slots import Slots
from app.dialog.state_machine import Dialog
from app.dialog.templates import URGENT_HANDOFF_RECORDED
from app.llm.contracts import DialogState
from app.llm.rules import RuleAdapter
from app.voice.channels import TextChannel
from app.voice.runtime import CallRuntime, run_call
from app.voice.text_simulator import DEMO_UTTERANCES
from seed.csv_data import load_kit
from seed.make_tickets import make_tickets
from seed.reset_tickets import clear_seed_sms, delete_simulated_calls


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


def test_repeat_keeps_pending_question_and_direct_handoff_saves_partial(sessions):
    runtime = new_call(sessions)
    result, lines = play(runtime, (
        "물이 새요", "다시 말해 주세요", "뭐라고요?", "못 알아들었어요", "욕실이에요.", "관리사무소 바꿔 줘",
    ))
    assert lines[2:5] == [
        "한통(천천히): 물이 어디에서 새나요?", "한통(천천히): 어디에서 새나요?", "한통(천천히): 어디에서 새나요?",
    ]
    assert lines[-1] == "한통: 지금 관리사무소로 연결해 드릴게요. 말씀하신 내용은 남겼어요."
    assert result.status == "NEEDS_INFO"
    with sessions() as db:
        call = db.get(Call, runtime.call_id)
        ticket = db.scalar(select(Ticket).where(Ticket.call_id == call.id))
        assert (ticket.location, call.transfer_target, call.handoff_reason) == ("욕실", "office", "user_request")

    outside = new_call(sessions)
    result, lines = play(outside, ("사람이랑 통화할래요",))
    assert result is None and lines[-1] == "한통: 지금 상담원께 연결해 드릴게요."
    with sessions() as db:
        assert db.get(Call, outside.call_id).transfer_target == "agent"


def test_named_receipt_number_repeat_reads_the_saved_number(sessions):
    runtime = new_call(sessions)
    runtime.start()
    for spoken in DEMO_UTTERANCES:
        receipt = runtime.receive(spoken)
    assert runtime.saved is not None
    number = receipt.split(" 다시 한 번, ", 1)[0].removeprefix("접수됐어요. ")
    assert number.startswith("접수번호는 ")
    assert runtime.receive("접수번호 다시 말해 주세요") == f"접수됐어요. {number}"
    assert runtime.reply_slow
    assert runtime.receive("네, 접수 번호를 다시 알려 주세요.") == number
    assert runtime.reply_slow
    with sessions() as db:
        assert db.scalars(select(Ticket.ticket_no).where(Ticket.call_id == runtime.call_id)).all() == [runtime.saved.ticket_no]


def test_callback_reads_own_appointment_fresh_notice_and_offers_handoff(sessions, monkeypatch):
    monkeypatch.setenv("NOTICE_STALE_HOURS", "24")
    adapter = CountingAdapter()
    with sessions.begin() as db:
        complex_ = Complex(name="재전화 검증 단지", office_phone="010-0000-0000")
        db.add(complex_)
        db.flush()
        home = Household(complex_id=complex_.id, building="101", unit="1203", mobile_phone="010-0000-0000")
        other_home = Household(complex_id=complex_.id, building="103", unit="1203")
        db.add_all([home, other_home])
        db.flush()
        ticket = Ticket(
            household_id=home.id, ticket_no=f"TEST-{uuid4()}", status="SCHEDULED", location="주방", defect_type="누수",
            due_date=date(2026, 12, 23), visit_at=datetime(2026, 12, 12, 5, tzinfo=UTC), received_at=NOW,
        )
        other_ticket = Ticket(
            household_id=other_home.id, ticket_no=f"TEST-{uuid4()}", status="RECEIVED", location="현관", defect_type="균열",
            due_date=date(2026, 12, 23), received_at=NOW + timedelta(hours=1),
        )
        notice = Notice(complex_id=complex_.id, building="101", topic="승강기", title="점검", body="수정 전 공지", updated_at=NOW)
        other_notice = Notice(complex_id=complex_.id, building="102", topic="소독", title="다른 동 공지", body="다른 동 소독", updated_at=NOW)
        db.add_all([ticket, other_ticket, notice, other_notice])
        db.flush()
        notice_id = notice.id

    runtime = CallRuntime(sessions, Dialog(adapter), f"test-{uuid4()}", from_number="+82 10-0000-0000", now=lambda: NOW)
    runtime.start()
    runtime.preload()
    assert runtime.receive("주방 누수 건 기사님은 언제 오세요?") == "주방 누수 건은 12월 12일 오후 2시에 방문 예정이에요."
    assert runtime.receive("백 삼 동 천 이백 삼호인데 기사 언제와?") == (
        "말씀하신 동·호가 발신 세대와 달라요. 등록된 세대 기준으로 진행할까요?"
    )
    assert runtime.verified_home == ("101", "1203")
    assert runtime.receive("네.") == "주방 누수 건은 12월 12일 오후 2시에 방문 예정이에요."
    assert runtime.receive("전에 그거 또 그래요.") == "지난번 주방 누수 건 말씀이세요?"
    assert runtime.receive("네.") == "주방 누수 건은 12월 12일 오후 2시에 방문 예정이에요."
    with sessions.begin() as db:
        db.get(Notice, notice_id).body = "방금 수정한 점검 공지입니다. 1층에서 기다려 주세요."
    assert runtime.receive("최신 공지 알려 주세요.") == (
        "공지를 읽어 드릴게요. 방금 수정한 점검 공지입니다. 1층에서 기다려 주세요. "
        "12월 8일 오후 1시에 올라온 공지예요."
    )
    assert runtime.receive("다시 말해 주세요") == (
        "방금 수정한 점검 공지입니다. 1층에서 기다려 주세요. 12월 8일 오후 1시에 올라온 공지예요."
    )
    with sessions.begin() as db:
        db.get(Notice, notice_id).updated_at = NOW - timedelta(days=2)
    assert runtime.receive("승강기 공지 있나요?") == (
        "마지막 공지가 2일 전이라 지금과 다를 수 있어요. "
        "공지를 읽어 드릴게요. 방금 수정한 점검 공지입니다. 1층에서 기다려 주세요. "
        "12월 6일 오후 1시에 올라온 공지예요. 관리사무소로 연결해 드릴까요?"
    )
    stale_repeat = (
        "마지막 공지가 2일 전이라 지금과 다를 수 있어요. "
        "방금 수정한 점검 공지입니다. 1층에서 기다려 주세요. "
        "12월 6일 오후 1시에 올라온 공지예요. 관리사무소로 연결해 드릴까요?"
    )
    assert runtime.receive("다시 말해 주세요") == stale_repeat
    assert runtime.receive("뭐라고요?") == stale_repeat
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


@pytest.mark.parametrize("state", [DialogState.AS_SAVED, DialogState.HANDOFF])
def test_follow_up_can_read_the_new_ticket_and_notice_after_intake(sessions, state):
    with sessions.begin() as db:
        complex_ = Complex(name="추가 도움 검증 단지", office_phone="010-0000-0000")
        db.add(complex_)
        db.flush()
        home = Household(complex_id=complex_.id, building="101", unit="1203")
        db.add(home)
        db.add(Notice(
            complex_id=complex_.id, building=home.building, topic="소독",
            title="소독 공지", body="오늘 오후에 소독해요.", updated_at=NOW,
        ))
        db.flush()
        household_id = home.id

    runtime = CallRuntime(sessions, Dialog(RuleAdapter()), f"test-{uuid4()}", household_id, now=lambda: NOW)
    runtime.start()
    runtime.preload()
    if state == DialogState.AS_SAVED:
        for spoken in DEMO_UTTERANCES:
            reply = runtime.receive(spoken)
    else:
        for spoken in (*DEMO_UTTERANCES[:2], "사람이랑 통화할래요."):
            runtime.receive(spoken)
        assert "관리사무소로 연결해 드릴까요?" in runtime.receive("정전 공지 있나요?")
        reply = runtime.receive("아니요.")
    assert runtime.dialog.state == state
    assert reply.endswith("더 도와드릴 일 있으세요?")
    assert runtime.receive("네.") == "어떤 걸 도와드릴까요?"
    progress = runtime.receive("누수 접수됐어요?")
    assert "누수 건" in progress and "찾지 못했어요" not in progress
    assert runtime.receive("소독 공지 알려 주세요.").startswith("공지를 읽어 드릴게요. 오늘 오후에 소독해요.")
    runtime.finish()
    with sessions() as db:
        logs = db.scalars(select(CallTurn.state).where(CallTurn.call_id == runtime.call_id)).all()
        assert "STATUS_LOOKUP" in logs and "NOTICE_LOOKUP" in logs
        assert db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one() is not None


def test_upstairs_leak_status_looks_only_at_the_callers_tickets(sessions):
    with sessions.begin() as db:
        caller = Household(building="101", unit="1203")
        upstairs = Household(building="101", unit="1303")
        db.add_all((caller, upstairs))
        db.flush()
        db.add_all((
            Ticket(
                household_id=caller.id, ticket_no=f"TEST-{uuid4().hex}", status="SCHEDULED",
                location="주방", defect_type="누수", due_date=date(2026, 12, 23),
                visit_at=datetime(2026, 12, 12, 5, tzinfo=UTC), received_at=NOW,
            ),
            Ticket(
                household_id=upstairs.id, ticket_no=f"TEST-{uuid4().hex}", status="SCHEDULED",
                location="거실", defect_type="누수", due_date=date(2026, 12, 23),
                visit_at=datetime(2026, 12, 13, 5, tzinfo=UTC), received_at=NOW + timedelta(hours=1),
            ),
        ))
        caller_id = caller.id

    runtime = CallRuntime(sessions, Dialog(RuleAdapter()), f"test-{uuid4()}", caller_id, now=lambda: NOW)
    runtime.start()
    assert runtime.receive("위층에서 물 새는 거 접수됐어요?") == "주방 누수 건은 12월 12일 오후 2시에 방문 예정이에요."
    assert runtime.receive("윗집 전화번호 알려 줘.").startswith("다른 댁 정보는 제가 알려 드릴 수 없어요.")
    runtime.finish()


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
        demo_seed_sms = SMSLog(ticket_id=seed_ticket.id, kind="visit", status="SIMULATED")
        actual_seed_sms = SMSLog(ticket_id=seed_ticket.id, kind="receipt", status="ACCEPTED")
        turn = CallTurn(call_id=simulated.id, speaker="hantong", text="가상 통화")
        db.add_all([log, turn, demo_seed_sms, actual_seed_sms])
        db.flush()
        removed_call_id, kept_ids = simulated.id, (active.id, regular.id)
        removed_artifacts = (log.id, turn.id)
        demo_seed_sms_id, actual_seed_sms_id = demo_seed_sms.id, actual_seed_sms.id

        assert delete_simulated_calls(db, complex_.id) == (1, 1)
        assert delete_simulated_calls(db, complex_.id) == (0, 0)
        assert make_tickets(db, addresses, rows, restore=True) == 1
        clear_seed_sms(db, complex_.id, [key])
        db.refresh(seed_ticket)
        assert seed_ticket.status == "SCHEDULED" and seed_ticket.visit_at == datetime(2026, 12, 12, 5, tzinfo=UTC)
        assert db.get(Call, removed_call_id) is None and all(db.get(Call, id_) is not None for id_ in kept_ids)
        assert db.get(SMSLog, removed_artifacts[0]) is None and db.get(CallTurn, removed_artifacts[1]) is None
        assert db.get(SMSLog, demo_seed_sms_id) is None and db.get(SMSLog, actual_seed_sms_id) is not None


@pytest.mark.parametrize("agreement", ["네 맞아요", '네, 맞아요."', "네, 맞아요.”"])
def test_video_flow_answers_location_corrects_and_saves_only_after_agreement(sessions, agreement):
    adapter = CountingAdapter()
    with sessions.begin() as db:
        complex_ = Complex(name="접수 문자 검증 단지", office_phone="010-0000-0000")
        db.add(complex_)
        db.flush()
        home = Household(complex_id=complex_.id, building="101", unit="1203", mobile_phone="010-0000-1796")
        db.add(home)
        db.flush()
        household_id = home.id
    runtime = CallRuntime(sessions, Dialog(adapter), f"test-{uuid4()}", household_id, now=lambda: NOW)
    assert DEMO_UTTERANCES[0] == "물이 새요"
    assert DEMO_UTTERANCES[-2:] == ("아니 욕실 말고 주방", "네 맞아요")

    utterances = (*DEMO_UTTERANCES[:-1], agreement)
    turns, lines = iter(utterances), []

    def read():
        utterance = next(turns, None)
        if utterance == agreement:
            with sessions() as db:
                assert db.scalar(select(Ticket).where(Ticket.call_id == runtime.call_id)) is None
        return utterance

    result = run_call(TextChannel(read, lines.append), runtime)
    assert lines[1] == "한통: 물이 어디에서 새나요? 욕실, 주방, 베란다처럼 말씀해 주세요."
    assert "욕실에서 어제부터 물이 샌다고 하셨어요." in lines[-3]
    assert lines[-2] == (
        "한통: 주방에서 어제부터 물이 샌다고 하셨어요. "
        "가끔 그렇고, 근처에 전등이나 콘센트는 없다고 하셨어요. 맞으세요? 맞으면 1번, 아니면 2번을 눌러 주세요."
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
        assert record.severity == "가끔"
        assert record.hazard_nearby == "없음"
        assert record.missing_fields == []
        assert record.urgent is False and record.hazard_type is None
        assert record.due_date == date(2026, 12, 23)
        assert record.idempotency_key == f"{runtime.call_id}:1"
        sms = db.scalars(select(SMSLog).where(SMSLog.ticket_id == record.id)).one()
        assert sms.status == "SIMULATED" and sms.to_number == "010-0000-1796" and sms.kind == "receipt"
        assert f"접수번호 {record.ticket_no.rsplit('-', 1)[-1].lstrip('0')}\n" in sms.body
        assert "관리사무소 010-0000-0000" in sms.body
        turns = db.scalars(
            select(CallTurn).where(CallTurn.call_id == runtime.call_id).order_by(CallTurn.seq)
        ).all()
        assert [turn.text for turn in turns if turn.speaker == "resident"] == list(utterances)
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


def test_water_contact_denial_after_readback_keeps_confirmation_available(sessions):
    runtime = new_call(sessions)
    runtime.start()
    runtime.dialog.slots = Slots(location="부엌 벽", symptom="벽이 젖음",
                                 started_at_raw="그저께부터", severity="손바닥만큼 젖음")
    assert runtime.dialog._ask_missing().is_readback
    response = runtime.receive("콘센트에는 물이 안 닿아요")
    assert "벽이 젖음" in response and "맞으세요?" in response
    assert runtime.dialog.can_confirm and runtime.saved is None
    assert "접수됐어요" in runtime.receive("네 맞아요")
    assert runtime.saved.status == "RECEIVED"


@pytest.mark.parametrize(
    ("utterances", "unverified"),
    [(("물이 새요",), None), (("물이 새요", "글쎄요", "잘 모르겠어요"), {"location": "잘 모르겠어요"})],
)
def test_missing_details_save_needs_info(sessions, utterances, unverified):
    runtime = new_call(sessions)
    result, lines = play(runtime, utterances)
    assert result.status == "NEEDS_INFO"
    assert not any(result.ticket_no in line for line in lines)
    with sessions() as db:
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert ticket.missing_fields == ["location", "started_at", "severity", "hazard_nearby"]
        assert ticket.unverified_slots == unverified
        assert db.get(Call, runtime.call_id).handoff_reason == "disconnected"


def test_two_missing_slot_answers_continue_and_save_without_handoff(sessions):
    adapter = CountingAdapter()
    adapter.uses_llm = True
    runtime = new_call(sessions, adapter=adapter)
    result, lines = play(runtime, (
        "물이 새요", "글쎄요", "잘 모르겠어요", "어제부터 가끔 한 방울씩 떨어져요.",
        "가까이에 전등이나 콘센트는 없어요.", "없습니다.",
    ))
    assert "한통: 언제부터 그랬어요?" in lines
    assert result.status == "NEEDS_INFO" and runtime.take_handoff() is None
    assert lines[-2].endswith("더 도와드릴 일 있으세요?")
    assert "편안한 하루" in lines[-1]
    with sessions() as db:
        ticket = db.scalar(select(Ticket).where(Ticket.call_id == runtime.call_id))
        assert ticket.missing_fields == ["location"]
        assert ticket.unverified_slots == {"location": "잘 모르겠어요"}
        assert ticket.severity == "가끔"
        assert db.get(Call, runtime.call_id).transfer_target is None
        assert db.scalar(select(CallTurn).where(CallTurn.call_id == runtime.call_id, CallTurn.tool_name == "handoff")) is None
        assert db.scalars(select(CallTurn.llm_called).where(
            CallTurn.call_id == runtime.call_id, CallTurn.speaker == "hantong",
            CallTurn.llm_called.is_not(None),
        ).order_by(CallTurn.seq)).all() == [False, True, True, False, False, False]


def test_rejecting_readback_requires_a_fresh_confirmation(sessions):
    runtime = new_call(sessions)
    result, lines = play(runtime, (*DEMO_UTTERANCES[:-1], "아니요", "네"))
    assert result.status == "NEEDS_INFO"
    assert lines[-2] == "한통: 어느 부분을 고칠까요?"
    assert all("접수됐어요" not in line for line in lines)


@pytest.mark.parametrize("decline", ["없어요", "없습니다.", "아니요", "괜찮아요", "됐어요"])
def test_declining_more_help_plays_farewell_and_closes(sessions, decline):
    runtime = new_call(sessions)
    saved, lines = play(runtime, (*DEMO_UTTERANCES, decline, "다음 턴은 듣지 않아요"))
    assert saved.status == "RECEIVED"
    assert lines[-2].endswith("더 도와드릴 일 있으세요?")
    assert lines[-1] == "한통: 네, 전화 주셔서 고마워요. 편안한 하루 보내세요."
    with sessions() as db:
        assert db.get(Call, runtime.call_id).ended_at == NOW
        assert db.scalars(select(CallTurn.text).where(
            CallTurn.call_id == runtime.call_id, CallTurn.speaker == "resident",
        ).order_by(CallTurn.seq)).all() == [*DEMO_UTTERANCES, decline]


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


@pytest.mark.parametrize(("nearby_answer", "contact_answer", "urgent"), [
    ("네", "네, 맞아요.", True),
    ("있어요", "네, 닿아요.", True),
    ("있는 것 같아요", "아니요.", False),
    ("있어요", "아니요, 물은 닿지 않아요.", False),
    ("있어요", "콘센트에 물은 안 닿는데 천장에서 새요.", False),
    ("네, 전등이 가까이에 있어요.", "안 닿아.", False),
    ("콘센트 옆에 있어.", "닿아.", True),
])
def test_electrical_question_checks_contact_before_leak_intake_continues(sessions, nearby_answer, contact_answer, urgent):
    adapter = CountingAdapter()
    runtime = new_call(sessions, adapter=adapter)
    runtime.start()
    runtime.receive(DEMO_UTTERANCES[0])
    assert runtime.receive(DEMO_UTTERANCES[1]) == "가까이에 전등이나 콘센트가 있나요?"
    states = list(adapter.states)
    assert runtime.receive(nearby_answer) == "물이 전등이나 콘센트에 닿는다는 말씀이세요?"
    assert runtime.saved is None and runtime.dialog.slots.hazard_nearby is None
    response = runtime.receive(contact_answer)
    assert adapter.states == states
    event = runtime.take_handoff()
    if urgent:
        assert response.startswith("물이 고인 곳에서 떨어져 주세요.")
        assert event is not None and event.active_call and event.hazard_type == "water_electric"
    else:
        assert "근처에 전등이나 콘센트가 있다고 하셨어요." in response
        assert runtime.saved is None and event is None
        runtime.receive("네, 맞아요.")
    runtime.finish()
    with sessions() as db:
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert ticket.urgent is urgent
        assert ticket.hazard_type == ("water_electric" if urgent else None)
        assert ticket.status == ("NEEDS_INFO" if urgent else "RECEIVED")
        if not urgent:
            assert ticket.hazard_nearby == "있음"


@pytest.mark.parametrize("answer", [
    "전등은 가까이 있는데 물은 닿지 않아요.",
    "아 좀, 콘센트 가까이 있는데 물은 안 닿아. 빨리 좀.",
    "야 콘센트 가까이 있는데 물은 안 닿아.",
])
def test_nearby_fixture_and_no_contact_continue_to_readback(sessions, answer):
    runtime = new_call(sessions)
    runtime.start()
    runtime.receive(DEMO_UTTERANCES[0])
    assert "가까이에 전등이나 콘센트" in runtime.receive(DEMO_UTTERANCES[1])
    response = runtime.receive(answer)
    assert "근처에 전등이나 콘센트가 있다고 하셨어요." in response
    assert runtime.can_receive_dtmf and runtime.take_handoff() is None and runtime.saved is None
    runtime.receive("네, 맞아요.")
    runtime.finish()
    with sessions() as db:
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert ticket.status == "RECEIVED" and not ticket.urgent and ticket.hazard_nearby == "있음"


@pytest.mark.parametrize(("reply", "urgent"), [
    ("아니 전등은 없어", False),
    ("아니 전등에 물이 닿아요", True),
    ("아니 전등이 없는 건 아니에요", True),
])
def test_opening_interjection_keeps_the_correct_leak_routing_and_storage(sessions, reply, urgent):
    runtime = new_call(sessions)
    turns = (*DEMO_UTTERANCES[:2], reply)
    if not urgent:
        turns = (*turns, "네, 맞아요.")
    result, lines = play(runtime, turns)
    assert result.status == ("NEEDS_INFO" if urgent else "RECEIVED")
    assert (URGENT_HANDOFF_RECORDED in lines[-1]) is urgent
    with sessions() as db:
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert ticket.urgent is urgent and ticket.hazard_type == ("water_electric" if urgent else None)
        if not urgent:
            assert ticket.hazard_nearby == "없음"
        handoff = db.scalar(select(CallTurn).where(CallTurn.call_id == runtime.call_id, CallTurn.tool_name == "handoff"))
        assert (handoff is not None) is urgent


@pytest.mark.parametrize(("report", "urgent"), [
    ("주방 천장에서 물이 새요, 전등 바로 옆이에요.", True),
    ("천장에서 물이 새는데 전등 쪽이에요.", True),
    ("물이 새는데 콘센트는 없어요.", False),
])
def test_electrical_fixtures_in_the_following_clause_change_leak_routing(sessions, report, urgent):
    runtime = new_call(sessions)
    turns = (report,) if urgent else (
        report, "욕실에서 어제부터 가끔 떨어져요.", "네, 맞아요.",
    )
    result, lines = play(runtime, turns)
    assert result.status == ("NEEDS_INFO" if urgent else "RECEIVED")
    assert (URGENT_HANDOFF_RECORDED in lines[-1]) is urgent
    with sessions() as db:
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert ticket.urgent is urgent and ticket.hazard_type == ("water_electric" if urgent else None)
        if not urgent:
            assert ticket.hazard_nearby == "없음"


@pytest.mark.parametrize(("prefix", "kind"), [
    (("가수 냄새가 나요.",), "gas_leak"),
    (("가스 냄새가 안 나요.",), "gas_leak"),
    ((*DEMO_UTTERANCES[:2], "있어요."), "water_electric"),
])
def test_requesting_a_person_during_hazard_confirmation_transfers_as_urgent(sessions, prefix, kind):
    runtime = new_call(sessions)
    runtime.start()
    for spoken in prefix:
        runtime.receive(spoken)
    assert runtime.hazards.pending is not None
    response = runtime.receive("사람이랑 통화할래요.")
    assert response.endswith(URGENT_HANDOFF_RECORDED)
    event = runtime.take_handoff()
    assert event is not None and event.active_call
    assert (event.reason, event.target, event.hazard_type) == ("hazard", "office", kind)
    runtime.finish()
    with sessions() as db:
        call = db.get(Call, runtime.call_id)
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == call.id)).one()
        assert (ticket.status, ticket.urgent, ticket.hazard_type) == ("NEEDS_INFO", True, kind)
        assert (call.handoff_reason, call.transfer_target) == ("hazard", "office")
        stored_event = db.scalars(
            select(CallTurn).where(CallTurn.call_id == call.id, CallTurn.tool_name == "handoff")
        ).one()
        assert stored_event.id == event.id


def test_handoff_after_cleared_contact_preserves_nonurgent_fixture_presence(sessions):
    runtime = new_call(sessions)
    result, _ = play(runtime, (*DEMO_UTTERANCES[:2], "있어요", "아니요", "관리사무소 바꿔 줘"))
    assert result.status == "NEEDS_INFO"
    with sessions() as db:
        call = db.get(Call, runtime.call_id)
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == call.id)).one()
        assert (ticket.urgent, ticket.hazard_type, ticket.hazard_nearby) == (False, None, "있음")
        assert (call.handoff_reason, call.transfer_target) == ("user_request", "office")


def test_risk_check_sees_raw_text_before_redaction_and_bypasses_adapter(sessions):
    adapter = CountingAdapter()
    runtime = new_call(sessions, adapter=adapter)
    fake_number = "000000-0000000"
    result, lines = play(runtime, ("물이 새요", f"부엌이에요. 가스 냄새도 나요. 주민번호는 {fake_number}예요."))
    assert adapter.states == [DialogState.INTENT]
    assert result.status == "NEEDS_INFO"
    assert lines[-1] == (
        "한통: 지금 바로 가스 밸브를 잠그고, 창문을 열어 주세요. 전기 스위치는 만지지 마세요. "
        f"위험하면 집 밖으로 나가 119에 전화하세요. {URGENT_HANDOFF_RECORDED}"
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
    assert lines[-1].endswith(URGENT_HANDOFF_RECORDED)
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
            assert lines[-1].endswith(URGENT_HANDOFF_RECORDED)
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
    assert lines[-1].endswith(f"119에 전화하세요. {URGENT_HANDOFF_RECORDED}")
    with sessions() as db:
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert ticket.urgent is True and ticket.hazard_type == kind


def test_verified_safety_denial_resumes_the_original_as_request(sessions):
    adapter = CountingAdapter()
    runtime = new_call(sessions, adapter=adapter)
    result, lines = play(runtime, ("가스 냄새는 안 나요. 가스레인지 불이 잘 안 붙어요.", "네, 안 나요."))
    assert lines[1] == "한통: 가스 냄새는 안 나시는 거죠?"
    assert lines[2] == "한통: 집 안 어디에서 그래요?"
    assert adapter.states == [DialogState.INTENT]
    assert result.status == "NEEDS_INFO"
    with sessions() as db:
        call = db.get(Call, runtime.call_id)
        assert call.handoff_reason == "disconnected"


def test_explicitly_denied_hazard_continues_with_actual_symptom(sessions):
    runtime = new_call(sessions)
    result, lines = play(runtime, ("가스 냄새는 안 나는데 욕실 아래에서 소리가 나요.",))
    assert lines[1] == "한통: 언제부터 그랬어요?"
    assert runtime.take_handoff() is None and result.status == "NEEDS_INFO"
    with sessions() as db:
        ticket = db.scalar(select(Ticket).where(Ticket.call_id == runtime.call_id))
        assert (ticket.urgent, ticket.location, ticket.symptom) == (False, "욕실 바닥", "소리 남")
