from datetime import date

import pytest

from app.dialog.korean import with_particle
from app.dialog.slots import Slots
from app.dialog.templates import readback, receipt_confirmation


@pytest.mark.parametrize(
    ("consonant", "vowel"),
    [("이에요", "예요"), ("이라고", "라고"), ("을", "를"), ("이", "가")],
)
def test_particles_follow_a_final_consonant(consonant, vowel):
    assert with_particle("욕실", consonant, vowel) == f"욕실{consonant}"
    assert with_particle("베란다", consonant, vowel) == f"베란다{vowel}"


def test_particles_use_the_sound_before_trailing_punctuation():
    assert with_particle("‘가끔’", "이라고", "라고") == "‘가끔’이라고"
    assert with_particle("‘조금씩 새요’", "이라고", "라고") == "‘조금씩 새요’라고"
    assert with_particle("7", "이", "가") == "7이"
    assert with_particle("2", "이", "가") == "2가"


def test_leak_readback_uses_reported_speech_and_keeps_resident_details():
    slots = Slots(
        location="주방",
        symptom="물이 새요",
        defect_type="누수",
        started_at_raw="어제부터",
        severity="가끔 한 방울씩",
        hazard_nearby="없음",
    )
    assert readback(slots) == (
        "주방에서 어제부터 물이 샌다고 하셨어요. "
        "가끔 한 방울씩 떨어지고, 근처에 전등이나 콘센트는 없다고 하셨어요. 맞으세요?"
    )


def test_readback_keeps_uncertain_safety_details_and_unknown_wording():
    slots = Slots(
        location="베란다", symptom="이상한 기척", started_at_raw="어제",
        severity="가끔", hazard_nearby="모르겠다",
    )
    assert readback(slots) == (
        "베란다에서 어제부터 ‘이상한 기척’이라고 표현하신 증상이 있다고 하셨어요. "
        "정도를 ‘가끔’이라고 말씀하셨어요. "
        "전등이나 콘센트가 가까운지는 잘 모르겠다고 하셨어요. 맞으세요?"
    )


def test_receipt_reads_serial_digits_twice_and_closes_with_the_saved_deadline():
    assert receipt_confirmation("HT-1208-077", date(2026, 12, 23)) == (
        "접수됐어요. 접수번호는 칠, 칠, 번이에요. 다시 한 번, 칠, 칠, 번이에요. "
        "문자로도 보내 드릴게요. 담당자가 확인해서 방문 일정을 알려 드릴게요. "
        "하자보수 처리 기한은 12월 23일이에요. 더 도와드릴 일 있으세요?"
    )


def test_receipt_keeps_zeros_inside_the_serial():
    message = receipt_confirmation("HT-1223-1010", date(2027, 1, 7))
    assert message.count("일, 영, 일, 영, 번이에요.") == 2
    assert "하자보수 처리 기한은 1월 7일이에요." in message
