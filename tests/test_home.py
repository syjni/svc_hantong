import os
from datetime import datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.actions.deadline import KST
from app.db.models import Complex, Fee, Household, Notice, Ticket
from app.db.session import get_engine
from app.dialog.state_machine import Dialog
from app.home import COOKIE, home_db, signer
from app.llm.rules import RuleAdapter
from app.main import app
from app.voice.runtime import CallRuntime
from seed.make_home import make_home

pytestmark = pytest.mark.skipif("DATABASE_URL" not in os.environ, reason="requires PostgreSQL")


@pytest.fixture
def homes(monkeypatch):
    monkeypatch.setenv("HOME_LINK_SECRET", uuid4().hex)
    with get_engine().connect() as connection, connection.begin() as transaction:
        sessions = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        with sessions.begin() as db:
            site = Complex(name="홈 테스트", office_phone="02-0000-0000")
            db.add(site)
            db.flush()
            owner = Household(complex_id=site.id, building="101", unit="1203")
            other = Household(complex_id=site.id, building="102", unit="801")
            db.add_all([owner, other])
            db.flush()
            month = datetime.now(KST).date().replace(day=1)
            db.add(Fee(household_id=owner.id, bill_month=month, amount=153000, due_date=month.replace(day=25)))
            db.add(Notice(complex_id=site.id, building="101", topic="점검", title="전용 공지", body="점검 예정"))
            ticket = Ticket(household_id=owner.id, ticket_no=uuid4().hex, location="욕실 천장",
                            defect_type="누수", staff_note="비공개 메모", due_date=month)
            db.add(ticket)
            make_home(db, owner.id)
            db.flush()
            ids = owner.id, other.id, ticket.id

        def override():
            with sessions() as db:
                yield db

        monkeypatch.setitem(app.dependency_overrides, home_db, override)
        with TestClient(app) as client:
            yield client, sessions, *ids
        transaction.rollback()


def login(client, household_id):
    response = client.get("/home", params={"token": signer().dumps(household_id)})
    assert response.status_code == 200 and response.url.path == "/home" and not response.url.query
    assert "no-store" in response.headers["cache-control"]
    return response.text


def test_public_resident_link_sets_secure_cookie_behind_http_proxy(homes, monkeypatch):
    client, _, owner, _, _ = homes
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://hantong.example.com")
    for host, secure in (("hantong.example.com", True), ("localhost", False)):
        response = client.get(f"http://{host}/home", params={"token": signer().dumps(owner)}, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == "/home"
        resident_cookie = next(cookie for cookie in response.cookies.jar if cookie.name == COOKIE)
        assert resident_cookie.secure is secure


def test_other_household_cannot_read_home_lists_or_ticket(homes):
    client, _, owner, other, ticket_id = homes
    assert client.get("/home").status_code == 403
    private = ["욕실 천장", "12가3456", "거실 불", "153,000원", "전용 공지"]
    page = login(client, owner)
    assert all(value in page for value in private)
    assert page.count('href="/call"') == 2
    detail = client.get(f"/home/tickets/{ticket_id}")
    assert detail.status_code == 200 and "욕실 천장" in detail.text and "비공개 메모" not in detail.text
    assert client.get("/home?token=invalid").status_code == 403
    page = login(client, other)
    assert "102동 801호" in page and "아직 예약한 내역이 없어요" in page
    for path in ("/home", "/home/tickets", "/home/bookings", "/home/notices"):
        response = client.get(path, params={"household_id": owner})
        assert response.status_code == 200
        assert all(value not in response.text for value in private)
    assert client.get(f"/home/tickets/{ticket_id}").status_code == 404


def test_refresh_reads_device_change_from_call(homes):
    client, sessions, owner, _, _ = homes
    before = login(client, owner)
    assert "켜짐" in before.split("거실 불</strong>")[1].split("</li>")[0]
    call = CallRuntime(sessions, Dialog(RuleAdapter()), f"test-{uuid4()}", owner)
    call.start()
    assert "거실 불을 끌까요?" in call.receive("거실 불 꺼 줘.")
    assert "거실 불을 껐어요" in call.receive("네.")
    call.finish()
    with sessions.begin() as db:
        make_home(db, owner)
    after = client.get("/home").text
    assert "꺼짐" in after.split("거실 불</strong>")[1].split("</li>")[0]
    assert after.count('class="device"') == 3
    assert client.get("/home/bookings").text.count("12가3456") == 1


def test_resident_pages_and_call_share_one_settings_dialog(homes):
    client, _, owner, _, ticket_id = homes
    login(client, owner)
    for path in ("/home", "/home/bookings", "/home/notices", "/home/tickets",
                 f"/home/tickets/{ticket_id}", "/call"):
        page = client.get(path)
        assert page.status_code == 200
        assert page.text.count('id="open-settings"') == page.text.count('id="call-settings"') == 1
        assert page.text.count('aria-pressed=') == 3
        assert "/static/resident.css" in page.text and "/static/ui.js" in page.text


def test_confirmed_service_uses_same_display_text_on_home_and_staff(homes, monkeypatch):
    from app.staff.tickets import staff_db

    client, sessions, owner, _, _ = homes
    monkeypatch.setitem(app.dependency_overrides, staff_db, app.dependency_overrides[home_db])
    monkeypatch.setenv("STAFF_PASSWORD", "local-test")
    call = CallRuntime(sessions, Dialog(RuleAdapter()), f"test-{uuid4()}", owner)
    call.start()
    call.receive("모레에 청소 업체 연결해 주세요.")
    call.receive("욕실과 창틀 청소요.")
    assert "담당자에게 남겼어요" in call.receive("네.")
    call.finish()
    home = login(client, owner)
    form = client.get("/staff/login").text
    csrf = form.split('name="csrf" value="')[1].split('"')[0]
    client.post("/staff/login", data={"password": "local-test", "csrf": csrf})
    staff = client.get("/staff/requests?kind=service").text
    assert "예약·신청" in staff and "확장 요청" not in staff
    for page in (home, client.get("/home/bookings").text, staff):
        assert "욕실과 창틀 청소" in page and "욕실과 창틀 청소요" not in page


def test_home_prioritizes_urgent_and_limits_lists(homes):
    client, sessions, owner, _, _ = homes
    with sessions.begin() as db:
        site_id = db.get(Household, owner).complex_id
        for day in range(1, 6):
            at = datetime(2026, 12, day, tzinfo=KST)
            db.add(Ticket(
                household_id=owner, ticket_no=uuid4().hex, location=f"접수위치{day}",
                urgent=day == 1, hazard_type="electric" if day == 1 else None,
                status="DONE" if day == 5 else "RECEIVED", received_at=at, due_date=at.date(),
            ))
            db.add(Notice(complex_id=site_id, topic="청소", title=f"공용공지{day}",
                          body="안내", created_at=at, is_active=day != 5))
    page = login(client, owner)
    assert page.count('class="ticket"') == 3
    assert page.index("접수위치1") < page.index("접수위치4")
    assert "접수위치5" not in page and "접수위치5" in client.get("/home/tickets").text
    assert page.count("공용공지") + page.count("전용 공지") == 2
    notices = client.get("/home/notices").text
    assert "공용공지1" in notices and "공용공지5" not in notices
