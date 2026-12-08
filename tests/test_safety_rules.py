import pytest

from app.safety.hazards import HazardGate, RiskAction, inspect_risk
from app.safety.privacy import MASK, PrivacyAction, inspect_privacy


@pytest.mark.parametrize(
    ("category", "positive", "negative", "negative_action"),
    [
        ("가스", "부엌에서 가스냄새가 나요", "가스 냄새가 안 나요", RiskAction.CONFIRM),
        ("전기", "콘센트에서 스파크가 튀어요", "스파크는 안 튀어요", RiskAction.CONFIRM),
        ("누수+전기", "콘센트에물이흘러요", "콘센트에는 물이 안 닿아요", RiskAction.NO_CONTACT),
        ("화재", "부엌에서 연기가 나요", "연기는 안 나요", RiskAction.CONFIRM),
    ],
)
def test_four_risk_categories_and_their_negated_pairs(category, positive, negative, negative_action):
    for text, action in ((positive, RiskAction.HANDOFF), (negative, negative_action)):
        result = inspect_risk(text)
        assert result.rule.category == category
        assert result.action == action


def test_positive_hazard_in_another_clause_takes_priority():
    assert inspect_risk("가스 냄새는 없는데 연기가 나요.").rule.category == "화재"
    assert inspect_risk("전등은 없고 콘센트에 물이 떨어져요.").action == RiskAction.HANDOFF
    assert inspect_risk("타는 냄새는 안 나지만 스파크가 튀어요.").action == RiskAction.HANDOFF
    assert inspect_risk("천장에서 물이 흘러요. 콘센트에 닿아요.").action == RiskAction.HANDOFF
    assert inspect_risk("천장에서 물이 흘러요. 콘센트에는 안 닿아요.").action == RiskAction.NO_CONTACT


def test_electrical_denial_applies_to_both_items_in_the_question():
    result = inspect_risk("가까이에 전등이나 콘센트는 없어요.", water_context=True)
    assert result.action == RiskAction.NO_CONTACT
    assert inspect_risk("콘센트에 물이 안 들어갔어요.").action == RiskAction.NO_CONTACT


def test_an_ambiguous_denial_is_not_silently_cleared():
    assert inspect_risk("콘센트에는 물이 안 닿는 건 아니에요.").action == RiskAction.HANDOFF
    gate = HazardGate()
    assert gate.inspect("가스 냄새는 안 나요.").action == RiskAction.CONFIRM
    assert gate.inspect("글쎄요.").action == RiskAction.HANDOFF
    assert gate.inspect("가스 냄새는 안 나요.").action == RiskAction.CONFIRM
    assert gate.inspect("네, 안 나요.").action == RiskAction.CLEARED


def test_checking_for_a_hazard_does_not_change_unrelated_calls():
    assert inspect_risk("물이 새요.") is None
    assert inspect_risk("욕실 콘센트 수리 신청할게요.") is None
    assert inspect_risk("엘리베이터 공지 알려 주세요.") is None


@pytest.mark.parametrize(
    "expression",
    ["000000-0000000", "0000-0000-0000-0000", "010-0000-0000", "００００ ００００ ００００",
     "계좌 123-456", "카드 번호는 공공공공 공공공공 공공공공 공공공공"],
)
def test_sensitive_numbers_are_masked_before_further_processing(expression):
    result = inspect_privacy(expression)
    assert result.action == PrivacyAction.SENSITIVE
    assert MASK in result.text
    assert expression not in result.text
    assert not any(character.isdigit() for character in result.text)


def test_only_the_server_verified_residence_can_request_its_status():
    verified = ("101", "1203")
    assert inspect_privacy("옆집 접수됐어요?", verified).action == PrivacyAction.OTHER_HOUSEHOLD
    assert inspect_privacy("옆집 정보 알려줘.", verified).action == PrivacyAction.OTHER_HOUSEHOLD
    assert inspect_privacy("102동 1203호 전화번호 알려 줘.", verified).action == PrivacyAction.OTHER_HOUSEHOLD
    assert inspect_privacy("101동 1203호 진행 상황 알려 줘.", verified).action is None
    assert inspect_privacy("101동 1203호 진행 상황 알려 줘.").action == PrivacyAction.UNVERIFIED
    assert inspect_privacy("옆집 쪽 천장에서 물이 새요.", verified).action is None
