import os
import re
from datetime import date, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.actions.deadline import KST
from app.db.models import CallTurn, Complex, ExtensionRequest, Fee, Household, Ticket, VirtualDevice
from app.db.session import get_engine
from app.dialog.korean import spoken_won
from app.dialog.plate import parse_plate
from app.dialog.schedule import spoken_clock, spoken_date
from app.dialog.state_machine import Dialog
from app.dialog.templates import URGENT_HANDOFF_RECORDED
from app.llm.rules import RuleAdapter
from app.main import app
from app.staff.tickets import staff_db
from app.voice.channels import Dtmf
from app.voice.runtime import CallRuntime

NOW = datetime(2026, 12, 8, 10, tzinfo=KST)
BOOK = "내일 오전에 헬스장 예약하고 싶어요."
SERVICE = "모레에 청소 업체 연결해 주세요."
VEHICLE = "내일 방문 차량 십이가 삼사오육 등록해 주세요."


@pytest.fixture
def context():
    if "DATABASE_URL" not in os.environ:
        pytest.skip("requires PostgreSQL")
    with get_engine().connect() as connection, connection.begin() as transaction:
        sessions = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        with sessions.begin() as db:
            complex_ = Complex(name="시설 테스트", office_phone="02-0000-0000")
            db.add(complex_)
            db.flush()
            home = Household(complex_id=complex_.id, building="101", unit="1203", mobile_phone="010-0000-0001")
            db.add(home)
            db.flush()
            home_id = home.id
        yield sessions, home_id
        transaction.rollback()


def new_call(context, *, provider_id=None, adapter=None):
    sessions, home = context
    call = CallRuntime(sessions, Dialog(adapter or RuleAdapter()), provider_id or f"test-{uuid4()}", home, now=lambda: NOW)
    call.start()
    return call


def requests(context, call):
    with context[0]() as db:
        return db.scalars(select(ExtensionRequest).where(ExtensionRequest.call_id == call.call_id)).all()


def test_relative_dates_and_korean_clock():
    assert spoken_date("내일 오전", NOW.date()) == date(2026, 12, 9)
    assert spoken_date("모레 2시", NOW.date()) == date(2026, 12, 10)
    assert spoken_date("원하는 날짜는 모래예요.", NOW.date()) == date(2026, 12, 10)
    assert spoken_date("현관 모래를 치워 주세요.", NOW.date()) is None
    assert spoken_clock("오전 열한 시") == (11, 0, "오전")
    assert spoken_clock("오전 열 한 시여, 제대로 좀 들어요") == (11, 0, "오전")
    assert spoken_clock("오후 열 두 시") == (12, 0, "오후")
    assert spoken_clock("오후 두 시 반") == (14, 30, "오후")


def test_facility_confirmation_saves_with_mock_sms_and_replay_is_idempotent(context):
    provider_id = f"test-{uuid4()}"
    for _ in range(2):
        call = new_call(context, provider_id=provider_id)
        assert "12월 9일 오전 9시" in call.receive(BOOK)
        assert call.can_receive_dtmf
        assert "예약됐어요." in call.receive(Dtmf("1"))
        call.finish()
    [saved] = requests(context, call)
    assert saved.resource == "gym" and saved.sms_status == "SIMULATED"
    assert "12월 9일(수) 오전 9시" in saved.sms_body


def test_facility_rejection_and_cancellation_do_not_save(context):
    call = new_call(context)
    call.receive(BOOK)
    assert "바꿀까요" in call.receive(Dtmf("2"))
    assert not call.can_receive_dtmf and requests(context, call) == []
    assert call.receive("예약은 안 할게요.") == "요청을 취소했어요."
    assert requests(context, call) == []


def test_facility_correction_requires_new_confirmation(context):
    call = new_call(context)
    call.receive(BOOK)
    assert "독서실, 12월 10일 오후 2시" in call.receive("아니요, 헬스장 말고 독서실 모레 2시로요.")
    assert requests(context, call) == []
    assert call.receive("네, 맞아요.").startswith("예약됐어요.")
    [saved] = requests(context, call)
    assert saved.resource == "study" and saved.scheduled_at.astimezone(KST) == datetime(2026, 12, 10, 14, tzinfo=KST)


def test_clipped_gym_name_is_read_back_before_booking_and_preserved_in_transcript(context):
    call = new_call(context)
    assert "어느 시설" in call.receive("아, 예약 좀 해 달라고요.")
    clipped = "스장을 예약하고 싶어요."
    assert "예약할 날짜" in call.receive(clipped)
    assert "몇 시" in call.receive("내일.")
    assert "헬스장, 12월 9일 오전 10시" in call.receive("오전 열 시요. 빨리 좀.")
    assert "오전 11시로 예약할까요" in call.receive("아니, 열 시 말고 오전 열 한 시여, 제대로 좀 들어요")
    assert requests(context, call) == []
    assert call.receive(Dtmf("1")).startswith("예약됐어요.")
    [saved] = requests(context, call)
    assert saved.resource == "gym"
    assert saved.scheduled_at.astimezone(KST).hour == 11
    with context[0]() as db:
        text = db.scalar(select(CallTurn.text).where(
            CallTurn.call_id == call.call_id, CallTurn.speaker == "resident", CallTurn.text == clipped,
        ))
        assert text == clipped


@pytest.mark.parametrize("spoken", [
    "테니스장을 예약하고 싶어요.",
    "사장을 예약하고 싶어요.",
])
def test_facility_alias_does_not_match_unrelated_words(context, spoken):
    call = new_call(context)
    assert "어느 시설" in call.receive("예약해 주세요.")
    assert "어느 시설" in call.receive(spoken)
    assert not call.can_receive_dtmf and requests(context, call) == []


def test_full_facility_offers_only_two_times_and_checks_again_at_save(context):
    first, competing = new_call(context), new_call(context)
    speech = "내일 오전 10시에 헬스장 예약해 주세요."
    first.receive(speech)
    competing.receive(speech)
    first.receive("네.")
    choices = competing.receive("네.")
    assert choices.count("12월 9일") == 2 and "오전 9시" in choices and "오전 11시" in choices
    assert not competing.can_receive_dtmf and requests(context, competing) == []
    assert "오전 11시로 예약할까요" in competing.receive("두 번째요.")
    competing.receive("네.")
    [saved] = requests(context, competing)
    assert saved.scheduled_at.astimezone(KST).hour == 11


@pytest.mark.parametrize("during_booking", [False, True])
def test_risk_mixed_with_facility_request_takes_priority(context, during_booking):
    call = new_call(context)
    if during_booking:
        call.receive(BOOK)
    assert URGENT_HANDOFF_RECORDED in call.receive(f"{BOOK} 그런데 집에서 가스 냄새가 나요.")
    assert not call.can_receive_dtmf and requests(context, call) == []
    with context[0]() as db:
        urgent = db.scalar(select(Ticket).where(Ticket.call_id == call.call_id))
        assert urgent.hazard_type == "gas_leak" and urgent.urgent


def test_facility_fallback_correction_is_called_once_and_rechecked_for_risk(context):
    class Rewrite(RuleAdapter):
        uses_llm = True
        calls = 0

        def correct_extension(self, kind, utterance):
            self.calls += 1
            assert kind == "reservation"
            return "헬스장에서 가스 냄새가 나요."

    model = Rewrite()
    call = new_call(context, adapter=model)
    call.receive("예약해 주세요.")
    assert model.calls == 1
    assert call.hazards.pending.rule.id == "gas_leak"
    assert URGENT_HANDOFF_RECORDED in call.receive("네.")
    assert model.calls == 1 and requests(context, call) == []


def test_staff_list_displays_extension_badges_and_mock_message(context, monkeypatch):
    monkeypatch.setenv("STAFF_PASSWORD", "local-test")
    call = new_call(context)
    call.receive(BOOK)
    call.receive("네.")
    service = new_call(context)
    service.receive(SERVICE)
    service.receive("욕실 청소요.")
    service.receive("네.")
    vehicle = new_call(context)
    vehicle.receive(VEHICLE)
    vehicle.receive("네.")

    def db_override():
        with context[0]() as db:
            yield db

    app.dependency_overrides[staff_db] = db_override
    try:
        with TestClient(app) as client:
            page = client.get("/staff/login")
            csrf = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]
            client.post("/staff/login", data={"password": "local-test", "csrf": csrf})
            listing = client.get("/staff/requests")
            assert listing.status_code == 200 and "보낸 문자 · 모의 발송" in listing.text
            assert "헬스장" in listing.text and "2026.12.09 09:00" in listing.text
            assert "생활 서비스" in listing.text and "청소 · 욕실 청소</td>" in listing.text
            assert ">차량</strong>" in listing.text and "12가3456" in listing.text
            filtered = client.get("/staff/requests?kind=service")
            assert filtered.status_code == 200 and "청소 · 욕실 청소</td>" in filtered.text
            assert "헬스장" not in filtered.text
    finally:
        app.dependency_overrides.pop(staff_db)


def test_service_asks_only_for_missing_details_and_saves_after_consent(context):
    call = new_call(context)
    assert "어떤 도움이" in call.receive(SERVICE)
    assert "12월 10일에 청소" in call.receive("욕실과 창틀 청소요.")
    assert requests(context, call) == []
    assert "담당자에게 남겼어요" in call.receive(Dtmf("1"))
    [saved] = requests(context, call)
    assert saved.kind == "service" and saved.detail == "욕실과 창틀 청소요"
    assert saved.scheduled_at.astimezone(KST).date() == date(2026, 12, 10)


def test_service_refusal_never_saves(context):
    call = new_call(context)
    call.receive(SERVICE)
    call.receive("욕실 청소요.")
    assert "바꿀까요" in call.receive(Dtmf("2"))
    assert not call.can_receive_dtmf
    call.finish()
    assert requests(context, call) == []


def test_service_can_correct_date_and_save_today(context):
    call = new_call(context)
    assert "12월 10일" in call.receive("모레 이불 세탁 업체 불러 주세요.")
    assert "12월 8일" in call.receive("아니요, 모레 말고 오늘로요.")
    assert requests(context, call) == []
    call.receive("네.")
    [saved] = requests(context, call)
    assert "이불 세탁" in saved.detail and saved.scheduled_at.astimezone(KST).date() == NOW.date()


def test_service_date_alias_does_not_replace_actual_details(context):
    call = new_call(context)
    call.receive("현관 모래를 치우는 청소 업체 연결해 주세요.")
    answer = call.receive("원하는 날짜는 모래예요.")
    assert "12월 10일" in answer and "현관 모래를 치우는" in answer
    call.receive("네.")
    [saved] = requests(context, call)
    assert "현관 모래를 치우는" in saved.detail


def test_service_with_gas_smell_hands_off_without_request(context):
    call = new_call(context)
    call.receive(SERVICE)
    assert URGENT_HANDOFF_RECORDED in call.receive("욕실 청소요. 그런데 집에서 가스 냄새가 나요.")
    assert not call.can_receive_dtmf and requests(context, call) == []


def device_state(context, code):
    sessions, home = context
    with sessions() as db:
        return db.get(VirtualDevice, (home, code))


def test_device_affirmation_updates_virtual_state_once(context):
    provider_id = f"test-{uuid4()}"
    for _ in range(2):
        call = new_call(context, provider_id=provider_id)
        assert "보일러를 켤까요?" in call.receive("보일러 켜 줘.")
        assert call.can_receive_dtmf
        assert "보일러를 켰어요" in call.receive(Dtmf("1"))
        call.finish()
    assert device_state(context, "boiler").is_on
    assert len(requests(context, call)) == 1


def test_device_refusal_leaves_virtual_state_unchanged(context):
    call = new_call(context)
    call.receive("거실 불 꺼 줘.")
    assert "바꿀까요" in call.receive(Dtmf("2"))
    assert not call.can_receive_dtmf
    assert device_state(context, "living_room_light") is None and requests(context, call) == []


def test_device_correction_consent_applies_only_the_new_action(context):
    call = new_call(context)
    call.receive("거실 불 켜 줘.")
    assert "거실 불을 끌까요?" in call.receive("아니요, 켜지 말고 꺼 줘.")
    assert device_state(context, "living_room_light") is None
    assert "거실 불을 껐어요" in call.receive("네.")
    assert device_state(context, "living_room_light").is_on is False


@pytest.mark.parametrize("speech", ["가스 보일러 켜 줘.", "윗집 거실 불 꺼 줘."])
def test_prohibited_device_control_has_no_writes(context, speech):
    call = new_call(context)
    reply = call.receive(speech)
    assert "가스 기기는" in reply or "등록된 세대의 기기만" in reply
    assert not call.can_receive_dtmf and requests(context, call) == []
    assert device_state(context, "boiler") is None and device_state(context, "living_room_light") is None


def test_device_actuation_never_overrides_a_hazard(context):
    call = new_call(context)
    call.receive("거실 불 꺼 줘.")
    assert URGENT_HANDOFF_RECORDED in call.receive("거실 불 꺼 줘. 집에서 가스 냄새가 나요.")
    assert not call.can_receive_dtmf and requests(context, call) == []
    assert device_state(context, "living_room_light") is None


@pytest.mark.parametrize(("amount", "words"), [(153000, "십오만 삼천 원"), (10000, "만 원"), (0, "영 원")])
def test_korean_fee_amount(amount, words):
    assert spoken_won(amount) == words


@pytest.fixture
def fee_home(context):
    with context[0].begin() as db:
        db.add(Fee(household_id=context[1], bill_month=date(2026, 12, 1), amount=153_000, due_date=date(2026, 12, 25)))
        db.add(Fee(household_id=context[1], bill_month=date(2026, 11, 1), amount=999_000, due_date=date(2026, 11, 25)))
    return context


def test_fee_reads_only_own_current_amount_and_due_date(fee_home):
    call = new_call(fee_home)
    answer = call.receive("이번 달 관리비 얼마예요?")
    assert "십오만 삼천 원" in answer and "12월 25일" in answer
    assert not call.can_receive_dtmf and requests(fee_home, call) == []


def test_fee_does_not_disclose_for_unverified_or_other_household(fee_home):
    call = CallRuntime(fee_home[0], Dialog(RuleAdapter()), f"test-{uuid4()}", now=lambda: NOW)
    call.start()
    assert "등록된 세대가 확인되지 않아" in call.receive("관리비 얼마예요?")
    call = new_call(fee_home)
    assert "다른 댁 정보는" in call.receive("윗집 관리비 알려 주세요.")


def test_fee_respects_period_and_current_month_correction(fee_home):
    call = new_call(fee_home)
    assert "이번 달 관리비만" in call.receive("지난달 관리비 알려 주세요.")
    assert "이번 달 관리비만" in call.receive("2025년 12월 관리비 알려 주세요.")
    assert "십오만 삼천 원" in call.receive("지난달 말고 이번 달 관리비요.")


def test_fee_is_not_read_when_a_hazard_requires_handoff(fee_home):
    call = new_call(fee_home)
    answer = call.receive("관리비 얼마예요? 지금 집에서 가스 냄새가 나요.")
    assert URGENT_HANDOFF_RECORDED in answer and "십오만" not in answer


@pytest.mark.parametrize(("speech", "plate"), [
    ("십이가 삼사오육", "12가3456"),
    ("십 이 가 삼 사 오 육이에요.", "12가3456"),
    ("차량 번호는 십 이 가 삼 천 사 백 오 십 육 이에요.", "12가3456"),
    ("120나 공공오육입니다.", "120나0056"),
    ("12가 3456 내일 와요.", "12가3456"),
    ("차량 번호는 12가 34567이에요.", None),
    ("날짜는 12월 12일이에요.", None),
])
def test_plate_accepts_spoken_and_written_digits_without_inventing_missing_digits(speech, plate):
    assert parse_plate(speech) == plate


def test_vehicle_consent_records_plate_and_date_once(context):
    provider_id = f"test-{uuid4()}"
    for _ in range(2):
        call = new_call(context, provider_id=provider_id)
        assert "일, 이, 가, 삼, 사, 오, 육" in call.receive(VEHICLE)
        assert call.can_receive_dtmf
        assert "방문 차량을 등록했어요" in call.receive(Dtmf("1"))
        call.finish()
    [saved] = requests(context, call)
    assert saved.kind == "vehicle" and saved.resource == "12가3456"
    assert saved.scheduled_at.astimezone(KST).date() == date(2026, 12, 9)


def test_vehicle_refusal_does_not_register(context):
    call = new_call(context)
    call.receive(VEHICLE)
    assert "바꿀까요" in call.receive(Dtmf("2"))
    assert not call.can_receive_dtmf and requests(context, call) == []
    assert "취소했어요" in call.receive("등록은 안 할게요.")


def test_vehicle_asks_for_missing_date_then_rereads_correction(context):
    call = new_call(context)
    assert "날짜를 말씀해 주세요" in call.receive("방문 차량 십이가 삼사오육을 등록해 주세요.")
    assert "12월 9일" in call.receive("방문 날짜는 내일이에요.")
    assert "바꿀까요" in call.receive("아니요, 십이가 삼사오로요.")
    assert not call.can_receive_dtmf
    answer = call.receive("아니요, 십이가 삼사오육 말고 십이나 공공오육, 모레예요.")
    assert "일, 이, 나, 영, 영, 오, 육" in answer and "12월 10일" in answer
    assert requests(context, call) == []
    call.receive("네.")
    [saved] = requests(context, call)
    assert saved.resource == "12나0056"


def test_vehicle_risk_overrides_registration(context):
    call = new_call(context)
    call.receive(VEHICLE)
    assert URGENT_HANDOFF_RECORDED in call.receive("네. 그런데 주방에서 가스 냄새가 나요.")
    assert not call.can_receive_dtmf and requests(context, call) == []


def test_vehicle_cannot_be_registered_for_other_household(context):
    call = new_call(context)
    assert "등록된 세대에만" in call.receive(f"윗집 {VEHICLE}")
    assert not call.can_receive_dtmf and requests(context, call) == []
