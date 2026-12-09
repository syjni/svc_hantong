import asyncio
import os
import re
from datetime import date, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from app.actions.deadline import KST, korean_datetime
from app.actions.handoff import MOCK_PHONE_PREFIX, record_mock_transfer
from app.db.models import Call, CallTurn, Complex, Household, Notice, NoticeSMS, SMSLog, Ticket
from app.db.session import get_engine
from app.dialog.state_machine import Dialog
from app.llm.rules import RuleAdapter
from app.main import app
from app.staff.tickets import staff_db
from app.voice.channels import MockPhoneChannel
from app.voice.runtime import CallRuntime, run_call
from app.voice.text_simulator import DEMO_UTTERANCES

pytestmark = pytest.mark.skipif(
    "DATABASE_URL" not in os.environ, reason="requires PostgreSQL with migrated tables",
)


@pytest.fixture
def sessions(monkeypatch):
    monkeypatch.setenv("STAFF_PASSWORD", "test-staff")
    with get_engine().connect() as connection:
        transaction = connection.begin()
        sessions = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")

        def db_override():
            with sessions() as session:
                yield session

        app.dependency_overrides[staff_db] = db_override
        try:
            yield sessions
        finally:
            del app.dependency_overrides[staff_db]
            transaction.rollback()


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


def csrf(response):
    match = re.search(r'name="csrf" value="([^"]+)"', response.text)
    assert match is not None
    return match[1]


async def signin(http):
    page = await http.get("/staff/login")
    response = await http.post("/staff/login", data={"password": "test-staff", "csrf": csrf(page)})
    assert response.status_code == 303


def make_ticket(db, status, **fields):
    ticket = Ticket(ticket_no=f"TEST-{uuid4().hex[:12]}", status=status, due_date=date(2026, 12, 23), **fields)
    db.add(ticket)
    db.flush()
    return ticket


def mock_phone_call(sessions, *utterances, number="010-0000-1203", outcome="completed", now=None):
    clock = {"now": lambda: now} if now is not None else {}
    runtime = CallRuntime(sessions, Dialog(RuleAdapter(), phone_handoffs=True), f"{MOCK_PHONE_PREFIX}{uuid4()}",
                          from_number=number, **clock)
    lines, events = [], []
    turns = iter(utterances)

    class RecordingPhone(MockPhoneChannel):
        def handoff(self, event):
            with sessions() as db:
                assert db.get(CallTurn, event.id).tool_name == "handoff"
            assert "연결" in lines[-1] or "요청을 남겼어요" in lines[-1]
            events.append(event)
            super().handoff(event)

    run_call(RecordingPhone(lambda: next(turns, None), sessions, outcome, lines.append), runtime)
    return runtime, "\n".join(lines), events


def test_staff_notice_end_time_edit_is_read_on_next_call(sessions):
    now = datetime.now(KST)
    start = (now + timedelta(days=2)).replace(hour=9, minute=0, second=0, microsecond=0)
    end = start.replace(hour=16)
    changed_end = end.replace(hour=17)

    async def scenario():
        async with client() as http:
            await signin(http)
            page = await http.get("/staff/notices")
            form = {"csrf": csrf(page), "title": "시연 종료 시각", "body": "설비 점검을 합니다.",
                    "topic": "공사", "building": "101", "is_active": "true",
                    "starts_at": start.strftime("%Y-%m-%dT%H:%M"), "ends_at": end.strftime("%Y-%m-%dT%H:%M")}
            created = await http.post("/staff/notices", data=form, follow_redirects=True)
            assert created.status_code == 200
            with sessions() as db:
                notice = db.scalars(select(Notice).where(Notice.title == form["title"])).one()
                notice_id = notice.id
            _, before, _ = mock_phone_call(sessions, "공사 공지 알려 주세요.")
            assert f"{korean_datetime(end)}까지 진행해요" in before
            edited = await http.post(f"/staff/notices/{notice_id}", data={
                **form, "csrf": csrf(created), "ends_at": changed_end.strftime("%Y-%m-%dT%H:%M"),
            })
            assert edited.status_code == 303
            _, after, _ = mock_phone_call(sessions, "공사 공지 알려 주세요.", number="02-0000-1203")
            assert f"{korean_datetime(changed_end)}까지 진행해요" in after and korean_datetime(end) not in after
            _, expired, _ = mock_phone_call(sessions, "공사 공지 알려 주세요.", now=changed_end)
            assert form["body"] not in expired

    asyncio.run(scenario())


def test_unregistered_mock_handoff_visible_without_call_access(sessions):
    number = "02-0000-0002"
    runtime, reply, _ = mock_phone_call(sessions, "부엌에서 연기가 나요. 101동 7531호예요.",
                                       number=number, outcome="no-answer")
    assert runtime.household_id is None and "연락 요청을 남겼어요" in reply
    with sessions() as db:
        db.execute(text("SET LOCAL ROLE ht_staff"))
        assert db.get(Call, runtime.call_id) is None
        item = db.execute(text("SELECT * FROM staff_unverified_handoff WHERE id = :id"),
                          {"id": runtime.call_id}).mappings().one()
        assert item["transfer_result"] == "no-answer" and "위험 표현" in item["summary"]
        assert "7531" not in item["summary"] and "from_number" not in item and "household_id" not in item
    for role in ("ht_home", "ht_voice"):
        with sessions() as db:
            db.execute(text(f"SET LOCAL ROLE {role}"))
            with pytest.raises(ProgrammingError) as error:
                db.execute(text("SELECT * FROM staff_unverified_handoff"))
            assert error.value.orig.sqlstate == "42501"

    async def scenario():
        async with client() as http:
            await signin(http)
            page = await http.get("/staff/tickets")
            row = re.search(rf'data-handoff-call="{runtime.call_id}">(.*?)</tr>', page.text, re.DOTALL)
            assert row and all(label in row[1] for label in ("미등록 발신", "모의 · 무응답", "연락 필요", "위험 표현"))
            assert number not in row[1] and "7531" not in row[1]

    asyncio.run(scenario())


def test_mock_phone_notice_landline_receipt_and_staff_visit_return_call(sessions, monkeypatch):
    def unexpected_provider():
        pytest.fail("A mock phone ticket used the configured SMS provider")

    monkeypatch.setattr("app.actions.send_sms.build_sms_channel", unexpected_provider)

    async def scenario():
        async with client() as http:
            await signin(http)
            notice_page = await http.get("/staff/notices")
            data = {"csrf": csrf(notice_page), "title": "시연 단수 공지", "body": "급수관을 점검합니다.",
                    "topic": "단수", "building": "101", "starts_at": "2027-01-15T10:00", "is_active": "true"}
            posted = await http.post("/staff/notices", data=data, follow_redirects=True)
            assert posted.status_code == 200
            with sessions() as db:
                notice_id = db.scalar(select(Notice.id).where(Notice.title == data["title"]))
            mobile, first, _ = mock_phone_call(sessions, "단수 공지 알려 주세요.")
            assert "급수관을 점검합니다" in first and "1월 15일 오전 10시" in first
            updated = await http.post(f"/staff/notices/{notice_id}", data={
                **data, "csrf": csrf(posted), "body": "점검 시작 시각을 바꿉니다.", "starts_at": "2027-01-15T11:00",
            }, follow_redirects=True)
            assert updated.status_code == 200
            turns = ("단수 공지 알려 주세요.", *DEMO_UTTERANCES[:-1], "[1]")
            landline, second, _ = mock_phone_call(sessions, *turns, number="02-0000-1203")
            assert "점검 시작 시각을 바꿉니다" in second and "1월 15일 오전 11시" in second
            assert "급수관을 점검합니다" not in second
            assert landline.household_id == mobile.household_id and landline.verified_home == ("101", "1203")
            assert landline.saved.status == "RECEIVED" and "다시 한 번" in second
            with sessions() as db:
                ticket = db.scalars(select(Ticket).where(Ticket.call_id == landline.call_id)).one()
                assert "주방" in ticket.location
                ticket_id, ticket_no = ticket.id, ticket.ticket_no
            path = f"/staff/tickets/{ticket_id}"
            detail = await http.get(path)
            form = {"csrf": csrf(detail), "visit_date": "2027-01-16", "visit_time": "14:00"}
            assert (await http.post(path, data=form)).status_code == 303
            assert (await http.post(path, data=form)).status_code == 303
            callback, reply, _ = mock_phone_call(sessions, "주방 누수 건 기사님은 언제 오세요?")
            assert "1월 16일 오후 2시" in reply and callback.saved is None
            stranger, blocked, _ = mock_phone_call(sessions, "주방 누수 건 기사님은 언제 오세요?",
                                                    number="02-0000-0002")
            assert stranger.household_id is None and "1월 16일 오후 2시" not in blocked
            with sessions() as db:
                messages = db.scalars(select(SMSLog).where(SMSLog.ticket_id == ticket_id).order_by(SMSLog.id)).all()
                assert [(m.kind, m.status, m.to_number) for m in messages] == [
                    ("receipt", "SIMULATED", "010-0000-1203"), ("visit", "SIMULATED", "010-0000-1203"),
                ]
                assert korean_datetime(db.get(Ticket, ticket_id).visit_at, weekday=True) in messages[1].body
                turn = db.scalars(select(CallTurn).where(CallTurn.call_id == callback.call_id,
                                    CallTurn.tool_name == "status_lookup")).one()
                assert turn.tool_payload["ticket_no"] == ticket_no
    asyncio.run(scenario())


@pytest.mark.parametrize(("outcome", "utterances", "target", "reason", "label"), [
    ("completed", ("상담원 연결해 주세요.",), "agent", "user_request", "연결됨"),
    ("no-answer", ("관리사무소 바꿔 주세요.",), "office", "user_request", "무응답"),
    ("busy", ("부엌에서 가스 냄새가 나요.",), "agent", "hazard", "통화 중"),
    ("failed", ("물이 새요", "[인식 실패]", "[인식 실패]"), "agent", "retry_exceeded", "연결 실패"),
    ("no-answer", ("행사 공지 알려 주세요.", "네."), "office", "notice_lookup", "무응답"),
    ("failed", ("물이 새요", "모르겠어요", "모르겠어요"), "agent", "retry_exceeded", "연결 실패"),
])
def test_mock_phone_handoff_results(sessions, outcome, utterances, target, reason, label):
    if reason == "notice_lookup":
        with sessions.begin() as db:
            for notice in db.scalars(select(Notice).where(Notice.topic == "행사")):
                notice.is_active = False
    runtime, transcript, events = mock_phone_call(sessions, *utterances, outcome=outcome)
    [event] = events
    assert event.target == target and event.reason == reason
    if reason == "hazard":
        assert "상담원에게 긴급 확인 요청을 남겼어요" in transcript
    assert "[모의 연결음]" in transcript and f"[모의 연결 결과] {outcome}" in transcript
    callback = outcome != "completed"
    assert ("연락 요청을 남겼어요" in transcript) == callback
    with sessions.begin() as db:
        call = db.get(Call, runtime.call_id)
        assert call.transfer_result == outcome and call.ended_at is not None and "101동 1203호" in call.summary
        assert record_mock_transfer(db, event, "failed" if outcome == "completed" else "completed") == outcome
        turn = db.scalars(select(CallTurn).where(CallTurn.call_id == call.id,
                            CallTurn.tool_name == "transfer_result")).one()
        assert turn.tool_payload["callback_required"] == callback
        assert turn.tool_payload["summary_sms_status"] == "SIMULATED"
        assert turn.tool_payload["callback_sms_status"] == ("SIMULATED" if callback else None)
        assert turn.text == call.summary

    async def scenario():
        async with client() as http:
            await signin(http)
            page = await http.get("/staff/tickets")
            assert "통화 인계 및 연락 요청" in page.text
            row = re.search(rf'data-handoff-call="{runtime.call_id}">(.*?)</tr>', page.text, re.DOTALL)
            assert row and f"모의 · {label}" in row[1]
            assert ("<strong>연락 필요</strong>" in row[1]) == callback
    asyncio.run(scenario())


def test_mock_phone_handoff_when_ticket_cannot_be_saved(sessions, monkeypatch):
    def fail_to_save(*args, **kwargs):
        raise SQLAlchemyError("ticket storage unavailable")

    monkeypatch.setattr("app.voice.runtime.save_ticket", fail_to_save)
    runtime, transcript, events = mock_phone_call(sessions, *DEMO_UTTERANCES, outcome="no-answer")
    assert runtime.saved is None and runtime.receipt is None
    [event] = events
    assert (event.reason, event.target, event.ticket_no) == ("save_failed", "agent", None)
    assert "접수를 저장하지 못했어요" in transcript and "연락 요청을 남겼어요" in transcript


def test_mock_phone_does_not_announce_an_unsaved_callback(sessions, monkeypatch):
    def fail_to_save(*args, **kwargs):
        raise SQLAlchemyError("transfer result storage unavailable")

    monkeypatch.setattr("app.voice.channels.record_mock_transfer", fail_to_save)
    runtime, transcript, _ = mock_phone_call(sessions, "상담원 연결해 주세요.", outcome="no-answer")
    assert "연결 결과를 기록하지 못했어요" in transcript and "연락 요청을 남겼어요" not in transcript
    with sessions() as db:
        assert db.get(Call, runtime.call_id).transfer_result is None


def test_mock_phone_landline_without_mobile_reads_receipt_twice(sessions):
    number = "02-0000-7751"
    with sessions.begin() as db:
        complex_id = db.scalar(select(Complex.id).where(Complex.kapt_code == "HANTONG-DEMO"))
        db.add(Household(complex_id=complex_id, building="101", unit="7751", home_phone=number))
    runtime, reply, _ = mock_phone_call(sessions, *DEMO_UTTERANCES, number=number)
    assert runtime.saved.status == "RECEIVED"
    assert "접수번호는" in reply and "다시 한 번" in reply and "문자로도 보내" not in reply
    with sessions() as db:
        message = db.scalars(select(SMSLog).join(Ticket).where(Ticket.call_id == runtime.call_id)).one()
        assert (message.kind, message.status, message.to_number) == ("receipt", "SKIPPED", None)


def test_staff_password_and_form_protection(sessions):
    async def scenario():
        async with client() as http:
            private = await http.get("/staff/tickets")
            assert private.status_code == 303 and private.headers["location"] == "/staff/login"
            page = await http.get("/staff/login")
            rejected = await http.post("/staff/login", data={"password": "wrong", "csrf": csrf(page)})
            assert rejected.status_code == 401
            await signin(http)
            blocked = await http.post("/staff/tickets/1", data={"visit_date": "2026-12-12", "visit_time": "14:00"})
            assert blocked.status_code == 403
            assert (await http.get("/staff/tickets")).status_code == 200
    asyncio.run(scenario())


def test_notice_checkbox_sends_one_mock_message_to_consented_building(sessions, monkeypatch):
    monkeypatch.setenv("SMS_PROVIDER", "twilio")
    marker = f"소독 안내 {uuid4().hex[:6]}"
    with sessions.begin() as db:
        complex_id = db.scalar(select(Complex.id).where(Complex.kapt_code == "HANTONG-DEMO"))
        if complex_id is None:
            complex_ = Complex(name="한빛마을", office_phone="010-0000-0000", kapt_code="HANTONG-DEMO")
            db.add(complex_)
            db.flush()
            complex_id = complex_.id
        homes = [
            Household(complex_id=complex_id, building=building, unit=uuid4().hex,
                      mobile_phone="010-0000-0000", notice_sms_consent=consent)
            for building, consent in [("105", True), ("105", False), ("104", True)]
        ]
        db.add_all(homes)
        db.flush()
        recipient_id = homes[0].id

    async def scenario():
        async with client() as http:
            await signin(http)
            page = await http.get("/staff/notices")
            assert "입주민에게 알림" in page.text
            data = {
                "csrf": csrf(page), "title": marker, "body": "정기 소독을 합니다.",
                "topic": "소독", "building": "105", "is_active": "true",
                "starts_at": "2026-12-10T10:00", "notify_residents": "true",
            }
            created = await http.post("/staff/notices", data=data, follow_redirects=True)
            assert created.status_code == 200
            assert "보낸 문자 · 모의 1세대" in created.text
            with sessions() as db:
                notice_id = db.scalar(select(Notice.id).where(Notice.title == marker))
                sent = db.scalars(select(NoticeSMS).where(NoticeSMS.notice_id == notice_id)).one()
                assert sent.household_id == recipient_id and sent.status == "SIMULATED"
                assert sent.body.startswith(f"[한빛마을] 105동 {marker}\n12월 10일(목) 오전 10시")
                assert "관리사무소" in sent.body
                print(f"보낸 문자 · 모의 1세대\n{sent.body}")
            edited = await http.post(
                f"/staff/notices/{notice_id}", data={**data, "csrf": csrf(created)}, follow_redirects=True,
            )
            assert edited.status_code == 200
            with sessions() as db:
                assert db.scalars(select(NoticeSMS).where(NoticeSMS.notice_id == notice_id)).one().household_id == recipient_id
    asyncio.run(scenario())


def test_urgent_rows_precede_needs_info_and_received(sessions):
    with sessions.begin() as db:
        ordinary = make_ticket(db, "RECEIVED")
        incomplete = make_ticket(db, "NEEDS_INFO")
        urgent_ticket = make_ticket(db, "SCHEDULED", urgent=True, hazard_type="gas_leak")
        codes = [ticket.ticket_no for ticket in (urgent_ticket, incomplete, ordinary)]

    async def scenario():
        async with client() as http:
            await signin(http)
            page = await http.get("/staff/tickets")
            offsets = [page.text.index(code) for code in codes]
            assert offsets == sorted(offsets)
            assert page.text.rfind('class="tcard tcard--urgent"', 0, offsets[0]) != -1
            assert ">긴급<" in page.text
            filtered = await http.get("/staff/tickets", params={"status": "RECEIVED"})
            assert codes[2] in filtered.text and codes[0] not in filtered.text
    asyncio.run(scenario())


def test_urgent_ticket_shows_elapsed_time_and_connection_result(sessions):
    with sessions.begin() as db:
        home = Household(building="101", unit="1203", mobile_phone="010-0000-1203")
        pending = Call(transfer_target="office", summary=(
            "위험 표현 (가스) · 101동 1203호\n확인된 접수 항목 없음\n위험 발화 부엌에서 가스 냄새가 나요."
        ))
        connected = Call(transfer_target="office", transfer_result="completed")
        db.add_all([home, pending, connected])
        db.flush()
        db.add_all([
            CallTurn(call_id=pending.id, seq=1, speaker="resident", text="안녕하세요."),
            CallTurn(call_id=connected.id, seq=3, speaker="resident", text="두 번째 말"),
            CallTurn(call_id=connected.id, seq=2, speaker="resident", text="콘센트에 불꽃이 튀어요."),
        ])
        started = datetime.now(KST) - timedelta(minutes=7, seconds=15)
        first = make_ticket(db, "NEEDS_INFO", urgent=True, hazard_type="gas_leak", call_id=pending.id, household_id=home.id, received_at=started)
        second = make_ticket(db, "NEEDS_INFO", urgent=True, hazard_type="electric", call_id=connected.id, received_at=started)
        first_id, second_id = first.id, second.id

    async def scenario():
        async with client() as http:
            await signin(http)
            listing = await http.get("/staff/tickets")
            assert "접수 후 7분" in listing.text
            assert "연결 요청됨" in listing.text and "연결됨" in listing.text
            assert "부엌에서 가스 냄새가 나요." in listing.text
            assert "콘센트에 불꽃이 튀어요." in listing.text
            assert "안녕하세요." not in listing.text and "두 번째 말" not in listing.text
            detail = await http.get(f"/staff/tickets/{first_id}")
            assert "긴급 · 가스" in detail.text and "연결 요청됨" in detail.text and "참고용 기한" not in detail.text
            assert 'href="tel:010-0000-1203">전화하기' in detail.text
            assert detail.text.index("긴급 대응") < detail.text.index("접수 정보")
            assert "위험 발화 · 부엌에서 가스 냄새가 나요." in detail.text
            assert all(label not in detail.text for label in (
                "확인된 접수 항목 없음", "위험 표현 (가스) · 101동 1203호", ">확인 필요<",
            ))
            detail = await http.get(f"/staff/tickets/{second_id}")
            assert "긴급 · 전기" in detail.text and "연결됨" in detail.text
    asyncio.run(scenario())


def test_staff_visit_persists_kst_and_is_available_for_the_household(sessions):
    with sessions.begin() as db:
        complex_ = Complex(name="일정 검증 단지", office_phone="010-0000-0000")
        db.add(complex_)
        db.flush()
        home = Household(complex_id=complex_.id, building="101", unit="1203", mobile_phone="010-0000-1250")
        db.add(home)
        db.flush()
        ticket = make_ticket(db, "RECEIVED", household_id=home.id, location="주방")
        ticket.ticket_no = f"TEST-VISIT-{ticket.id}"
        ticket_id, household_id = ticket.id, home.id
    path = f"/staff/tickets/{ticket_id}"

    async def scenario():
        async with client() as http:
            await signin(http)
            detail = await http.get(path)
            bad = await http.post(path, data={
                "csrf": csrf(detail), "visit_date": "2026-12-12", "visit_time": "",
            })
            assert bad.status_code == 422
            data = {"csrf": csrf(detail), "visit_date": "2026-12-12", "visit_time": "14:00"}
            completed = await http.post(path, data=data, follow_redirects=True)
            assert completed.status_code == 200
            assert "방문 일정을 저장했어요." in completed.text and 'value="14:00"' in completed.text
            assert "보낸 문자" in completed.text and "모의 발송" in completed.text
            assert "12월 12일(토) 오후 2시" in completed.text
            assert f"접수번호 {ticket_id}" in completed.text
            assert "관리사무소 010-0000-0000" in completed.text
            assert (await http.post(path, data=data)).status_code == 303
            listing = await http.get("/staff/tickets")
            assert "12.12 14:00" in listing.text
            blocked = await http.post(path, data={**data, "visit_time": "15:00", "csrf": "wrong-token"})
            assert blocked.status_code == 403
    asyncio.run(scenario())

    with sessions() as db:
        scheduled = db.scalars(select(Ticket).where(Ticket.household_id == household_id, Ticket.status == "SCHEDULED")).one()
        assert scheduled.id == ticket_id
        assert scheduled.visit_at.astimezone(KST) == datetime(2026, 12, 12, 14, 0, tzinfo=KST)
        sms = db.scalars(select(SMSLog).where(SMSLog.ticket_id == scheduled.id)).one()
        assert sms.kind == "visit" and sms.status == "SIMULATED" and sms.to_number == "010-0000-1250"


def test_create_and_edit_notice_records_freshness_and_preserves_scope(sessions):
    marker = f"테스트 공지 {uuid4().hex[:8]}"
    with sessions.begin() as db:
        complex_id = db.scalar(select(Complex.id).where(Complex.kapt_code == "HANTONG-DEMO"))
        if complex_id is None:
            db.add(Complex(name="한빛마을", office_phone="010-0000-0000", kapt_code="HANTONG-DEMO"))

    async def scenario():
        async with client() as http:
            await signin(http)
            page = await http.get("/staff/notices")
            data = {
                "csrf": csrf(page), "title": marker, "body": "승강기 <점검> 안내",
                "topic": "승강기", "building": "102", "is_active": "true",
                "starts_at": "2026-12-09T10:00", "ends_at": "2026-12-09T11:00",
            }
            created = await http.post("/staff/notices", data=data, follow_redirects=True)
            assert created.status_code == 200 and marker in created.text
            assert "&lt;점검&gt;" in created.text
            with sessions() as db:
                original = db.scalars(select(Notice).where(Notice.title == marker)).one()
                notice_id, original_updated_at = original.id, original.updated_at
            edited = await http.get(f"/staff/notices?edit={notice_id}")
            assert "공지 수정" in edited.text
            result = await http.patch(
                f"/staff/notices/{notice_id}",
                data={**data, "csrf": csrf(edited), "body": "수정된 점검 안내", "is_active": "false"},
                follow_redirects=True,
            )
            assert result.status_code == 200 and "수정된 점검 안내" in result.text
            with sessions() as db:
                updated = db.get(Notice, notice_id)
                assert updated.updated_at > original_updated_at
                assert updated.is_active is False and updated.building == "102"
    asyncio.run(scenario())


def test_staff_category_and_status_filters_work_together(sessions):
    with sessions.begin() as db:
        mixed = make_ticket(db, "NEEDS_INFO", urgent=True, hazard_type="water_electric")
        ordinary = make_ticket(db, "RECEIVED", defect_type="누수")
        other = make_ticket(db, "RECEIVED", defect_type="결로")
        codes = [t.ticket_no for t in (mixed, ordinary, other)]

    async def scenario():
        async with client() as http:
            await signin(http)
            for category in ("leak", "electric"):
                urgent = await http.get("/staff/tickets", params={"category": category, "status": "urgent"})
                assert codes[0] in urgent.text and codes[1] not in urgent.text and codes[2] not in urgent.text
            filtered = await http.get("/staff/tickets?category=other&status=RECEIVED")
            assert codes[2] in filtered.text and codes[0] not in filtered.text and codes[1] not in filtered.text
            assert (await http.get("/staff/tickets?category=invalid")).status_code == 422
    asyncio.run(scenario())


def test_staff_timeline_requires_unambiguous_household_lookup(sessions):
    at = datetime.now(KST) - timedelta(hours=2)
    with sessions.begin() as db:
        home = Household(building="101", unit="705")
        other = Household(building="102", unit="705")
        db.add_all([home, other])
        db.flush()
        case = make_ticket(db, "RECEIVED", household_id=home.id, location="주방", defect_type="누수", received_at=at)
        path, household_id = f"/staff/tickets/{case.id}", home.id
        for resident, minutes in [(other, 30), (home, -5)]:
            call = Call(household_id=resident.id)
            db.add(call)
            db.flush()
            db.add(CallTurn(call_id=call.id, speaker="hantong", state="STATUS_LOOKUP",
                            text="주방 누수 건은 접수됐고 담당자가 확인 중이에요.", created_at=at + timedelta(minutes=minutes)))

    async def scenario():
        async with client() as http:
            await signin(http)
            detail = await http.get(path)
            assert "연결된 문의 기록 없음" in detail.text
            assert 'name="visit_date" type="date" value=""' in detail.text
            assert 'name="visit_time" type="time" value=""' in detail.text
            with sessions.begin() as db:
                call = Call(household_id=household_id)
                db.add(call)
                db.flush()
                db.add(CallTurn(call_id=call.id, speaker="hantong", state="STATUS_LOOKUP",
                                text="주방 누수 건은 접수됐고 담당자가 확인 중이에요.", created_at=at + timedelta(hours=1)))
            assert "전화로 처리 현황 조회" in (await http.get(path)).text
            with sessions.begin() as db:
                make_ticket(db, "RECEIVED", household_id=household_id, location="주방", defect_type="누수")
            assert "연결된 문의 기록 없음" in (await http.get(path)).text
    asyncio.run(scenario())
