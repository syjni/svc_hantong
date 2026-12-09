import asyncio
import os
import re
from datetime import date, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.actions.deadline import KST
from app.db.models import Call, CallTurn, Complex, Household, Notice, NoticeSMS, SMSLog, Ticket
from app.db.session import get_engine
from app.main import app
from app.staff.tickets import staff_db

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
