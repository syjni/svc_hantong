import os
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db.models import Call, CallTurn, Ticket
from app.db.session import get_engine
from app.dialog.state_machine import Dialog
from app.llm.contracts import DialogState
from app.llm.rules import RuleAdapter
from app.voice.channels import TextChannel
from app.voice.runtime import CallRuntime, run_call
from app.voice.text_simulator import DEMO_UTTERANCES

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
    assert lines[1] == "한통: 집 안 어디에서 그래요?"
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
        DialogState.INTENT, DialogState.AS_INTAKE, DialogState.AS_INTAKE, DialogState.AS_CONFIRM,
    ]
    with sessions() as db:
        record = db.scalars(select(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert record.location == "주방"
        assert record.started_at_raw == "어제부터"
        assert record.started_at == date(2026, 12, 7)
        assert record.severity == "가끔 한 방울씩"
        assert record.hazard_nearby == "없음"
        assert record.missing_fields == []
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
    calls = []

    def check_risk(text):
        calls.append(("risk", text))
        return "안전 안내 문장입니다."

    def redact(text):
        calls.append(("private", text))
        return "가려진 발화"

    runtime = CallRuntime(
        sessions, Dialog(adapter), f"test-{uuid4()}", now=lambda: NOW,
        check_risk=check_risk, redact=redact,
    )
    result, lines = play(runtime, ("원문 발화",))
    assert calls == [("risk", "원문 발화"), ("private", "원문 발화")]
    assert adapter.states == []
    assert result.status == "NEEDS_INFO"
    assert lines[-1] == "한통: 안전 안내 문장입니다."
    with sessions() as db:
        assert db.scalar(
            select(CallTurn.text).where(CallTurn.call_id == runtime.call_id, CallTurn.speaker == "resident")
        ) == "가려진 발화"
