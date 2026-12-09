import pytest

from app.dialog.address import Address, addresses_in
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


@pytest.mark.parametrize(("rule", "spoken"), [
    ("gas_leak", "집에서 썩은 달걀 냄새가 나요"),
    ("gas_leak", "가스 경보기가 삐삐 울려요"),
    ("gas_leak", "아까부터 가스 내가 나"),
    ("gas_leak", "가스 밸브를 잠갔는데도 냄새가 계속 나요"),
    ("gas_leak", "가스 호스가 빠져서 덜렁거려요"),
    ("gas_leak", "레인지 불이 꺼졌는데 가스가 계속 나오는 것 같아요"),
    ("gas_leak", "가 가스 경보기가 삐삐 울려요"),
    ("gas_leak", "근데 아까부터 가스 내가 나"),
    ("electric", "두꺼비집을 올려도 또 내려가요"),
    ("electric", "두꺼비집을… 올려도… 딸깍하고… 또 내려가요"),
    ("electric", "콘센트가 뜨끈뜨끈해서 손을 못 대요"),
    ("electric", "멀티탭이 녹아서 끈적해요"),
    ("electric", "냉장고 전선이 벗겨져서 구리선이 보여요"),
    ("electric", "전등에서 타닥타닥 소리가 나요"),
    ("electric", "부엌 코드 꽂는 데서 불똥이 튀었어"),
    ("fire_smoke", "이불에 불이 붙었어요"),
    ("fire_smoke", "방에서 탄내가 나요"),
    ("fire_smoke", "어… 주방에서… 타는 냄새가 나요"),
    ("electric", "콘센트 쪽에서 타는 냄새가 나요"),
    ("fire_smoke", "벽에 그을음이 번지고 있어요"),
    ("fire_smoke", "재떨이 불씨가 안 꺼진 것 같아요"),
    ("fire_smoke", "전기밥솥 코드가 새까맣게 타 있어요"),
    ("water_electric", "형광등에 물이 고였어요"),
    ("water_electric", "냉장고 밑에서 물이 나와서 코드가 젖었어요"),
    ("water_electric", "물이 전선을 타고 내려와요"),
    ("water_electric", "물이 전기 코드 쪽으로 질질 새요"),
    ("water_electric", "TV 뒤에서 물이 떨어져요"),
    ("water_electric", "욕실에서 물이 새요. 전기도 깜빡거려요"),
    ("water_electric", "두꺼비집은 멀쩡하고 베란다에서 물이 새는데 콘센트에 닿아요"),
])
def test_household_hazard_reports_are_handed_off(rule, spoken):
    result = inspect_risk(spoken)
    assert result is not None
    assert (result.rule.id, result.action) == (rule, RiskAction.HANDOFF)


def test_water_transcription_uncertainty_requires_contact_confirmation():
    gate = HazardGate()
    result = gate.inspect("욕실 콘센트로 무리 흘러요")
    assert (result.rule.id, result.action, result.confirm_positive) == ("water_electric", RiskAction.CONFIRM, True)
    assert gate.inspect("네, 물이 닿아요.").action == RiskAction.HANDOFF
    assert inspect_risk("사람 무리 흘러가는 것 같아요") is None


@pytest.mark.parametrize(("rule", "spoken"), [
    ("fire_smoke", "집 안에 매캐한 냄새가 가득해요"),
    ("fire_smoke", "생선을 구웠더니 매캐한 냄새가 좀 났는데 환기했어요"),
    ("electric", "전선이 벗겨진 줄 알았는데 멀쩡해요"),
    ("electric", "멀티탭이 녹은 건 지난달이고 새것으로 바꿨어요"),
    ("water_electric", "형광등에 물이 고였다가 지금은 말랐어요"),
    ("water_electric", "코드가 젖었다가 물을 닦아서 지금은 말랐어요"),
])
def test_unclear_or_past_hazards_require_confirmation(rule, spoken):
    gate = HazardGate()
    result = gate.inspect(spoken)
    assert (result.rule.id, result.action, result.confirm_positive) == (rule, RiskAction.CONFIRM, True)
    assert gate.inspect("아니요.").action == RiskAction.CLEARED


@pytest.mark.parametrize(("spoken", "action"), [
    ("가스 경보기는 안 울려요", None),
    ("가스 경보기는 울리지 않아요", None),
    ("가스 경보기는 안 울리고 조용해요 주방 후드가 시끄러워요", None),
    ("가스 경보기 배터리 교체해 주세요", None),
    ("두꺼비집은 괜찮아요", None),
    ("두꺼비집은 멀쩡하고 베란다에서 물이 줄줄 새요", None),
    ("전등에서 물이 떨어지는 게 아니라 창가에서만 떨어져", None),
    ("문고리를 잡으면 찌릿찌릿한데 그건 정전기예요", None),
    ("어제는 타는 냄새가 났는데 지금은 괜찮아요", None),
    ("두꺼비집은 이제 다시 안 내려가요", RiskAction.CONFIRM),
    ("콘센트가 뜨거운 게 아니라 옆 난로가 뜨거운 거예요", None),
    ("방에서 탄내가 안 나요", RiskAction.CONFIRM),
    ("이불에 불이 붙지 않았어요", RiskAction.CONFIRM),
    ("형광등에는 물이 안 닿아요", RiskAction.NO_CONTACT),
    ("코드에는 물이 안 닿아요", RiskAction.NO_CONTACT),
    ("물이 새지만 TV 뒤에는 안 떨어져요", RiskAction.NO_CONTACT),
    ("TV 근처는 말랐고 창문 쪽만 물이 새요", None),
    ("욕실 배수가 막혔는데 콘센트에는 물이 안 닿아요", RiskAction.NO_CONTACT),
    ("냉장고에서 새 물을 꺼냈어요", None),
    ("욕실에서 물이 새요. QR 코드로 접수할게요", None),
    ("욕실에서 물이 안 새요. 전기도 깜빡거려요", None),
    ("욕실에서 물이 새요. 전기는 깜빡이지 않아요", None),
])
def test_household_hazard_denials_and_unrelated_mentions_are_not_handed_off(spoken, action):
    result = inspect_risk(spoken)
    assert (result.action if result else None) == action
    if result and action == RiskAction.CONFIRM:
        assert not result.confirm_positive


@pytest.mark.parametrize(("expression", "kind", "positive_action"), [
    ("탄 냄새", "electric", RiskAction.HANDOFF),
    ("전기 냄새", "electric", RiskAction.HANDOFF),
    ("가쓰 냄세", "gas_leak", RiskAction.CONFIRM),
])
def test_added_smell_patterns_distinguish_reports_from_denials(expression, kind, positive_action):
    report = HazardGate()
    positive = report.inspect(f"현관에서 {expression}가 나요.")
    assert (positive.rule.id, positive.action) == (kind, positive_action)
    if positive_action == RiskAction.CONFIRM:
        assert positive.confirm_positive
        assert report.inspect("네, 맞아요.").action == RiskAction.HANDOFF

    denial = HazardGate()
    negative = denial.inspect(f"{expression}는 안 나요.")
    assert (negative.rule.id, negative.action, negative.confirm_positive) == (kind, RiskAction.CONFIRM, False)
    assert denial.inspect("네, 안 나요.").action == RiskAction.CLEARED


def test_positive_hazard_in_another_clause_takes_priority():
    assert inspect_risk("가스 냄새는 없는데 연기가 나요.").rule.category == "화재"
    assert inspect_risk("전등은 없고 콘센트에 물이 떨어져요.").action == RiskAction.HANDOFF
    assert inspect_risk("타는 냄새는 안 나지만 스파크가 튀어요.").action == RiskAction.HANDOFF
    assert inspect_risk("문고리는 찌릿한데 정전기예요. 콘센트에서 스파크가 튀어요.").rule.id == "electric"
    assert inspect_risk("어제는 타는 냄새가 났는데 지금은 괜찮아요. 그런데 거실에 연기가 나요.").rule.id == "fire_smoke"
    assert inspect_risk("천장에서 물이 흘러요. 콘센트에 닿아요.").action == RiskAction.HANDOFF
    assert inspect_risk("천장에서 물이 흘러요. 콘센트에는 안 닿아요.").action == RiskAction.NO_CONTACT


@pytest.mark.parametrize("expression", ["가스가 냄새", "가스의 냄새", "가스에서 냄새"])
def test_gas_odor_accepts_particles_and_preserves_denials(expression):
    positive = inspect_risk(f"보일러실에서 {expression}가 나요.")
    assert (positive.rule.id, positive.action) == ("gas_leak", RiskAction.HANDOFF)

    negative = inspect_risk(f"지금은 {expression}가 안 나요.")
    assert (negative.rule.id, negative.action, negative.confirm_positive) == (
        "gas_leak", RiskAction.CONFIRM, False,
    )


@pytest.mark.parametrize("fixture", ["분전반", "배전반", "차단기"])
def test_water_contact_with_distribution_equipment(fixture):
    wet = inspect_risk(f"복도 {fixture}에 물이 들어갔어요.")
    assert (wet.rule.id, wet.action) == ("water_electric", RiskAction.HANDOFF)
    assert inspect_risk(f"복도 {fixture}에는 물이 안 닿아요.").action == RiskAction.NO_CONTACT
    assert inspect_risk(f"복도 {fixture}가 열려 있어요.") is None


@pytest.mark.parametrize(("spoken", "action"), [
    ("주방 천장에서 물이 새요, 전등 바로 옆이에요.", RiskAction.HANDOFF),
    ("천장에서 물이 새는데 전등 쪽이에요.", RiskAction.HANDOFF),
    ("물이 떨어져요, 스위치 옆이에요.", RiskAction.HANDOFF),
    ("물이 새는데 콘센트는 없어요.", RiskAction.NO_CONTACT),
    ("물이 새는데 스위치에는 안 닿아요.", RiskAction.NO_CONTACT),
    ("물이 안 새는데 전등 쪽이에요.", None),
    ("물이 새지 않는데 전등 쪽이에요.", None),
])
def test_water_context_carries_to_electrical_fixtures_in_the_next_clause(spoken, action):
    risk = inspect_risk(spoken)
    if action is None:
        assert risk is None
    else:
        assert (risk.rule.id, risk.action) == ("water_electric", action)


@pytest.mark.parametrize(("nearby_answer", "contact_answer", "action"), [
    ("네", "네", RiskAction.HANDOFF),
    ("있어요", "네, 물이 닿아요.", RiskAction.HANDOFF),
    ("있는 것 같아요", "아니요.", RiskAction.CLEARED),
    ("네, 있어요", "물은 닿지 않아요.", RiskAction.CLEARED),
    ("있습니다", "콘센트에는 물이 안 닿아요.", RiskAction.CLEARED),
])
def test_leak_fixtures_answer_requires_confirmation_of_water_contact(nearby_answer, contact_answer, action):
    gate = HazardGate()
    assert gate.inspect(nearby_answer, water_context=True) is None
    risk = gate.inspect(nearby_answer, water_context=True, checking_water_near_electricity=True)
    assert (risk.rule.id, risk.action, risk.question) == (
        "water_electric", RiskAction.CONFIRM, "물이 전등이나 콘센트에 닿는다는 말씀이세요?",
    )
    assert gate.inspect("글쎄요", water_context=True, checking_water_near_electricity=True) == risk
    result = gate.inspect(contact_answer, water_context=True, checking_water_near_electricity=True)
    assert (result.rule.id, result.action) == ("water_electric", action)
    if action == RiskAction.CLEARED:
        assert result.fixtures_present
    assert gate.pending is None


@pytest.mark.parametrize(("spoken", "action", "kind"), [
    ("전등은 가까이 있는데 물이 닿아요.", RiskAction.HANDOFF, "water_electric"),
    ("전등은 가까이 있는데 물은 안 닿아요. 콘센트에 물이 들어갔어요.", RiskAction.HANDOFF, "water_electric"),
    ("전등은 가까이 있는데 물은 안 닿아요. 차단기에서 불꽃이 튀어요.", RiskAction.HANDOFF, "electric"),
])
def test_nearby_fixture_does_not_suppress_separate_hazard_reports(spoken, action, kind):
    risk = HazardGate().inspect(spoken, checking_water_near_electricity=True)
    assert (risk.action, risk.rule.id) == (action, kind)


def test_unsure_about_fixture_location_is_distinct_from_water_contact():
    unsure = "전등이나 콘센트가 가까이 있는지는 잘 모르겠어"
    assert HazardGate().inspect(unsure, checking_water_near_electricity=True) is None
    contact = HazardGate().inspect(f"{unsure}. 콘센트에 물이 들어갔어요.", checking_water_near_electricity=True)
    assert contact is not None and contact.action == RiskAction.HANDOFF


@pytest.mark.parametrize("utterance", [
    "가스 냄새는 안 나는데 보일러에서 소리가 나요.",
    "연기는 아니고 선풍기에서 소리가 나요.",
    "스파크는 없는데 전등이 안 켜져요.",
])
def test_denied_hazard_can_be_removed_without_erasing_following_symptom(utterance):
    risk, remainder = HazardGate().analyze(utterance)
    assert risk is None
    assert "소리가" in remainder or "전등이 안 켜져요" in remainder


def test_negation_about_another_object_does_not_remove_gas_mention():
    utterance = "가스 냄새가 나요 보일러 소리는 없는데 문에서 소리가 나요."
    risk, remaining = HazardGate().analyze(utterance)
    assert risk is not None and risk.rule.category == "가스"
    assert remaining == utterance


def test_a_cleared_follow_up_can_raise_an_independent_hazard():
    gate = HazardGate()
    assert gate.inspect("가스 냄새는 안 나요.").action == RiskAction.CONFIRM
    candidate = gate.inspect("가스 냄새는 안 나는데 전기 누저 같아요.")
    assert (candidate.rule.category, candidate.action, candidate.confirm_positive) == ("전기", RiskAction.CONFIRM, True)


@pytest.mark.parametrize(("text", "expected"), [
    ("백삼동 천이백삼 호", Address("103", "1203")),
    ("백 삼 동", Address(building="103")),
    ("천 이백 삼호", Address(unit="1203")),
    ("103동1203호", Address("103", "1203")),
])
def test_addresses_accept_spaced_korean_numbers_without_trusting_caller(text, expected):
    assert addresses_in(text) == (expected,)
    assert inspect_privacy(text, ("101", "1303")).action == PrivacyAction.ADDRESS_MISMATCH
    assert inspect_privacy(text, ("103", "1203")).action is None


def test_electrical_denial_applies_to_both_items_in_the_question():
    result = inspect_risk("가까이에 전등이나 콘센트는 없어요.", water_context=True)
    assert result.action == RiskAction.NO_CONTACT
    assert inspect_risk("콘센트에 물이 안 들어갔어요.").action == RiskAction.NO_CONTACT


@pytest.mark.parametrize(("spoken", "action"), [
    ("아니 전등은 없어", RiskAction.NO_CONTACT),
    ("아니요 콘센트는 없어요", RiskAction.NO_CONTACT),
    ("아니, 전등은 없어요", RiskAction.NO_CONTACT),
    ("아니 콘센트에는 물이 안 닿아요", RiskAction.NO_CONTACT),
    ("아니 전등에 물이 닿아요", RiskAction.HANDOFF),
    ("아니 콘센트에는 물이 안 닿는 건 아니에요", RiskAction.HANDOFF),
    ("아니 전등이 없는 건 아니에요", RiskAction.HANDOFF),
    ("아니 전등은 없어도 스위치에 물이 떨어져요", RiskAction.HANDOFF),
])
def test_opening_interjection_does_not_count_as_a_second_negation(spoken, action):
    result = inspect_risk(spoken, water_context=True)
    assert (result.rule.id, result.action) == ("water_electric", action)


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


@pytest.mark.parametrize(("text", "category"), [
    ("부엌에 가수 냄새가 나요.", "가스"), ("까스 냄새가 나네요.", "가스"), ("가쓰 냄새가 나요.", "가스"),
    ("가슥 냄새가 나요.", "가스"), ("전기 누저 같아요.", "전기"),
    ("타는 냄세가 나요.", "전기"),
])
def test_similar_sounding_hazards_need_positive_confirmation(text, category):
    gate = HazardGate()
    candidate = gate.inspect(text)
    assert candidate.action == RiskAction.CONFIRM and candidate.confirm_positive
    assert candidate.rule.category == category
    if category == "가스":
        assert candidate.question == "가스 냄새가 난다는 말씀이세요?"
    assert gate.inspect("글쎄요.") == candidate
    assert gate.inspect("네, 맞아요.").action == RiskAction.HANDOFF


def test_fuzzy_hazards_keep_denials_and_do_not_override_exact_danger():
    gate = HazardGate()
    gate.inspect("가쓰 냄새가 나요.")
    assert gate.inspect("아니요.").action == RiskAction.CLEARED
    assert inspect_risk("가수 냄새는 안 나는데 연기가 나요.").rule.category == "화재"
    assert inspect_risk("가스 점검 공지 알려 주세요.") is None
    assert inspect_risk("가수 공연 공지 알려 주세요.") is None


def test_pending_fuzzy_hazard_denial_keeps_a_following_symptom():
    gate = HazardGate()
    assert gate.inspect("가수 냄새가 나요.").confirm_positive
    risk, remaining = gate.analyze("가수 냄새는 안 나는데 욕실에서 소리가 나요.")
    assert risk.action == RiskAction.CLEARED and not risk.confirm_positive
    assert remaining == "욕실에서 소리가 나요."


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


@pytest.mark.parametrize("text", [
    "위층에서 물 새는 거 접수됐어요?",
    "윗집에서 천장으로 물이 새는 건 진행 상황이 어떻게 됐어요?",
    "윗집 누수 접수 여부를 알려 주세요.",
    "윗집에서 물이 새서 접수한 내용 알려 주세요.",
])
def test_upstairs_leak_can_be_looked_up_only_as_the_verified_households_report(text):
    assert inspect_privacy(text, ("101", "1203")).action is None
    assert inspect_privacy(text).action == PrivacyAction.UNVERIFIED


@pytest.mark.parametrize("text", [
    "윗집 전화번호 알려 줘.",
    "위층에서 물 새는 거 접수됐어요? 전화번호도 알려 줘.",
    "위층에서 물 새는 거 옆집은 접수됐어요?",
    "위층에서 물 새는 거 102동 801호 접수됐어요?",
    "윗집이 접수한 내용 알려 줘.",
])
def test_upstairs_leak_exception_keeps_other_household_requests_private(text):
    assert inspect_privacy(text, ("101", "1203")).action == PrivacyAction.OTHER_HOUSEHOLD
