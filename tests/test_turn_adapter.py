import json
from datetime import date

import httpx
import pytest
from openai import OpenAI
from sqlalchemy.orm import sessionmaker

from app.dialog.dates import started_date
from app.dialog.normalization import report_observation
from app.dialog.slots import Slots
from app.dialog.state_machine import Dialog
from app.llm import adapter
from app.llm.contracts import ConfirmOutput, DialogState, IntakeOutput, IntentOutput
from app.llm.rules import RuleAdapter, extract_slots
from app.voice.runtime import CallRuntime


def test_rules_keep_fixture_relation_and_both_leak_severity_details():
    slots = extract_slots("주방 싱크대 밑에서 물이 조금씩 계속 새요.", Slots())
    assert slots.location == "주방 싱크대 아래"
    assert slots.severity == "조금씩 계속"
    assert extract_slots("현관 그 도어락이 안 열려요.", Slots()).location == "현관 도어락"


def test_rules_preserve_the_time_of_day_and_specific_fixture():
    slots = extract_slots("어제 저녁부터 주방 싱크대 수도에서 물이 새요.", Slots())
    assert slots.started_at_raw == "어제 저녁부터"
    assert slots.location == "주방 싱크대 수도"


@pytest.mark.parametrize(("spoken", "issue", "observation"), [
    ("벽에 금이 간 것 같아요", "균열", "벽에 금이 간 것 같음"),
    ("현관 손잡이가 빠졌어요", "들뜸·탈락", "현관 손잡이가 빠짐"),
    ("장판 한쪽이 들떠서 일어나 있어", "들뜸·탈락", "장판 한쪽이 들떠서 일어나 있음"),
    ("물이 고여요", "누수", "물이 고임"),
])
def test_rules_store_the_observed_symptom_before_follow_up_questions(spoken, issue, observation):
    slots = extract_slots(spoken, Slots())
    assert slots.defect_type == issue and report_observation(slots.symptom) == observation


def test_onset_supports_spoken_month_day_and_the_previous_year():
    slots = extract_slots("욕실 천장에서 십일월 이십삼일부터 물이 새요.", Slots())
    assert slots.started_at_raw == "십일월 이십삼일부터"
    assert started_date(slots.started_at_raw, date(2027, 1, 6)) == (date(2026, 11, 23), False)
    approx = extract_slots("욕실 천장에서 약 십일월 이십삼일쯤부터 물이 새요.", Slots())
    assert approx.started_at_raw == "약 십일월 이십삼일쯤부터"
    assert started_date(approx.started_at_raw, date(2027, 1, 6)) == (date(2026, 11, 23), True)
    assert started_date("2024년 2월 29일", date(2027, 1, 6)) == (date(2024, 2, 29), False)
    assert started_date("2월 30일", date(2027, 1, 6)) == (None, False)


def test_invalid_json_slot_values_are_not_replayed_or_applied():
    class InvalidOutput:
        def interpret(self, state, utterance, slots, recent_turns):
            return '{"intent":"as_report","slots":{"location":42},"unclear":false}'

    dialog = Dialog(InvalidOutput())
    dialog.start()
    response = dialog.turn("물이 새요")
    assert response.text == "잘 못 들었어요. 다시 말씀해 주시겠어요?"
    assert response.save is None
    assert dialog.slots == Slots()


def test_default_adapter_works_without_openai_credentials(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    assert isinstance(adapter.build_adapter(), RuleAdapter)


def test_openai_environment_switch_sends_one_structured_request(monkeypatch):
    requests = []
    output = IntentOutput(intent="as_report", slots=Slots(symptom="물이 새요"), unclear=False, corrected_text="물이 새요")

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "resp_test",
                "object": "response",
                "created_at": 0,
                "model": "configured-test-model",
                "status": "completed",
                "output": [{
                    "id": "msg_test",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "annotations": [], "text": output.model_dump_json()}],
                }],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        def create_client(**kwargs):
            assert kwargs["max_retries"] == 0
            return OpenAI(http_client=client, **kwargs)

        monkeypatch.setenv("LLM_PROVIDER", "openai")
        monkeypatch.setenv("LLM_API_KEY", "test-key")
        monkeypatch.setenv("LLM_MODEL", "configured-test-model")
        monkeypatch.setenv("LLM_REASONING_EFFORT", "none")
        monkeypatch.setattr(adapter, "OpenAI", create_client)
        live = adapter.build_adapter()
        turns = tuple((f"발화 {i}", f"답변 {i}") for i in range(5))
        assert live.interpret(DialogState.INTENT, "물이 새요", Slots(), turns) == output.model_dump_json()

    [request] = requests
    assert request["model"] == "configured-test-model"
    assert request["reasoning"] == {"effort": "none"}
    assert request["store"] is False
    assert request["text"]["format"]["type"] == "json_schema"
    assert request["text"]["format"]["strict"] is True
    assert "corrected_text" in request["text"]["format"]["schema"]["required"]
    assert json.loads(request["input"])["recent_turns"] == [list(turn) for turn in turns[-4:]]


def test_runtime_checks_raw_and_corrected_text_before_applying_one_model_result():
    class Rewrite:
        calls = []

        def interpret(self, state, utterance, slots, recent_turns):
            self.calls.append(utterance)
            return IntentOutput(
                intent="as_report", slots=Slots(location="현관", symptom="연기가 나요"),
                unclear=False, corrected_text="현관에 연기가 나요.",
            ).model_dump_json()

    rule = Rewrite()
    dialog = Dialog(rule)
    dialog.start()
    call = CallRuntime(sessionmaker(), dialog, "test")
    candidate = call.decide("현관에 연기가요.")
    # An exact raw hazard bypasses the model, even if its surrounding text is noisy.
    assert candidate.hazard.category == "화재"
    assert not rule.calls

    dialog.start()
    candidate = call.decide("현관에 여니가 나요.")
    assert candidate.turn.text == "연기가 나거나 불이 났다는 말씀이세요?"
    assert candidate.text == "현관에 여니가 나요." and candidate.hazard is None
    assert dialog.slots == Slots()
    assert call.decide("예.").hazard.category == "화재"
    assert rule.calls == ["현관에 여니가 나요."]


def test_rules_first_only_calls_model_for_unresolved_answer_and_resets_usage():
    class Fallback:
        uses_llm = True

        def __init__(self):
            self.calls = []

        def interpret(self, state, utterance, slots, recent_turns):
            self.calls.append((state, utterance))
            return IntakeOutput(slots=Slots(location="보조 주방"), next_question=None).model_dump_json()

    fallback = Fallback()
    dialog = Dialog(fallback)
    dialog.start()
    runtime = CallRuntime(sessionmaker(), dialog, "rules-first-test")
    assert "어디에서" in runtime.decide("물이 새요").turn.text
    assert not dialog.llm_called
    assert "언제부터" in runtime.decide("팬트리 안쪽이에요.").turn.text
    assert dialog.llm_called and fallback.calls == [(DialogState.AS_INTAKE, "팬트리 안쪽이에요.")]
    assert runtime.decide("가수 냄새가 나요.").hazard_candidate.category == "가스"
    assert not dialog.llm_called


def test_model_cannot_set_electrical_proximity_outside_its_question():
    results = iter((
        IntentOutput(intent="as_report", unclear=False, slots=Slots(
            location="욕실", symptom="물이 새요", defect_type="누수", hazard_nearby="없음",
        )),
        IntakeOutput(slots=Slots(started_at_raw="어제부터", severity="가끔", hazard_nearby="없음"), next_question=None),
        IntakeOutput(slots=Slots(hazard_nearby="모르겠다"), next_question=None),
        ConfirmOutput(answer="corrected", corrected_slots=Slots(location="주방", hazard_nearby="있음")),
    ))

    class EagerModel:
        uses_llm = True

        def interpret(self, *_):
            return next(results).model_dump_json()

    dialog = Dialog(EagerModel(), rules_first=False)
    dialog.start()
    assert dialog.turn("욕실에서 물이 새요").text == "언제부터 그랬어요?"
    assert dialog.slots.hazard_nearby is None
    assert dialog.turn("어제부터 가끔 그래요").text == "가까이에 전등이나 콘센트가 있나요?"
    assert dialog.slots.hazard_nearby is None
    assert dialog.turn("확실히는 모르겠어요").is_readback
    correction = dialog.turn("아니요 주방이에요.")
    assert correction.is_readback and dialog.slots.location == "주방"
    assert dialog.slots.hazard_nearby == "모르겠다"


@pytest.mark.parametrize(("spoken", "llm_called"), [
    ("욕실에서 물이 새요, 전등은 없어요.", False),
    ("물이 새는지 모르겠고 전등은 없어요.", True),
])
def test_rule_extracted_proximity_is_kept_even_when_model_attempt_falls_back(spoken, llm_called):
    class InvalidModel:
        uses_llm = True

        def interpret(self, *_):
            return "invalid json"

    dialog = Dialog(InvalidModel())
    dialog.start()
    dialog.turn(spoken)
    assert dialog.llm_called is llm_called
    assert dialog.slots.hazard_nearby == "없음"


def test_only_a_request_to_connect_hands_off():
    dialog = Dialog(RuleAdapter())
    dialog.start()
    assert dialog.turn("상담원 연결됐나요?").save is None
    assert dialog.turn("상담원 연결 안 해도 돼요.").save is None
    assert dialog.turn("상담원 연결해 주세요.").direct_handoff == "agent"


@pytest.mark.parametrize(("location_answer", "expected"), [
    ("욕실 말고 주방", "주방 천장"), ("아니 주방", "주방"), ("아니요, 주방이에요.", "주방"),
    ("주방이에요, 주방", "주방"), ("주방에서 물이세요.", "주방"),
])
def test_observed_leak_variants_and_explicit_location_corrections_do_not_call_luna(location_answer, expected):
    class UnexpectedModel:
        uses_llm = True

        def interpret(self, *_):
            pytest.fail("This turn should be handled by rules")

    dialog = Dialog(UnexpectedModel())
    dialog.start()
    runtime = CallRuntime(sessionmaker(), dialog, "leak-normalization")
    first = runtime.decide("욕실 천장에 무리 새요.")
    assert first.text == "욕실 천장에 무리 새요."
    assert "언제부터" in first.turn.text
    assert runtime.decide("어제부터 한 방울씩 떨어져요.").turn.text.endswith("콘센트가 있나요?")
    assert runtime.decide("없어요.").turn.is_readback
    corrected = runtime.decide(location_answer)
    assert corrected.text == location_answer and corrected.turn.is_readback
    assert dialog.slots.location == expected
    assert corrected.turn.text.startswith(f"{expected}에서 어제부터")
    assert not dialog.llm_called


def test_relative_day_and_uncertain_start_date_are_handled_in_code():
    today = date(2026, 12, 8)
    assert started_date("사흘 전부터", today) == (date(2026, 12, 5), False)
    assert started_date("한 사나흘 전", today) == (date(2026, 12, 5), True)
    assert started_date("아들 왔다 간 다음 날부터", today) == (None, False)


def test_answer_about_drops_does_not_replace_location():
    current = Slots(location="주방", symptom="물이 새요", defect_type="누수")
    patch = extract_slots("한 방울씩 떨어져요", current)
    merged = current.merge(patch)
    assert merged.location == "주방"
    assert merged.severity == "가끔"


def test_readback_followups_keep_symptom_and_require_fresh_agreement():
    dialog = Dialog(RuleAdapter())
    dialog.start()
    dialog.turn("욕실 천장에서 어제부터 가끔 물이 새요.")
    assert dialog.turn("전등이나 콘센트는 없어요.").is_readback
    assert dialog.turn("아무것도 없어요.").is_readback
    assert dialog.slots.symptom == "물이 새요"
    supplemental = dialog.turn("바닥에 한 바가지 정도 고여요.")
    assert supplemental.is_readback and supplemental.save is None
    assert dialog.slots.symptom == "물이 새요"
    assert dialog.slots.started_at_raw == "어제부터"
    assert dialog.slots.severity == "바닥에 한 바가지 정도 고여요"
    assert dialog.turn("네 맞아요").save.agreed


def test_location_and_onset_parsing_preserve_details_across_pauses():
    assert extract_slots("아 작은방이요 천장 쪽", Slots()).location == "작은방 천장"
    assert extract_slots("거실 천장 전등이요", Slots()).location == "거실 천장 전등"
    assert extract_slots("번호키가요", Slots()).location == "번호키"
    assert extract_slots("한... 나흘 됐나", Slots()).started_at_raw == "한 나흘"
    assert extract_slots("오늘... 아침부터...", Slots()).started_at_raw == "오늘 아침부터"
