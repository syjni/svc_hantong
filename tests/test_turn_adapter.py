import json
from datetime import date

import httpx
from openai import OpenAI

from app.dialog.dates import started_date
from app.dialog.slots import Slots
from app.dialog.state_machine import Dialog
from app.llm import adapter
from app.llm.contracts import DialogState, IntentOutput
from app.llm.rules import RuleAdapter, extract_slots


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
    output = IntentOutput(intent="as_report", slots=Slots(symptom="물이 새요"), unclear=False)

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
    assert json.loads(request["input"])["recent_turns"] == [list(turn) for turn in turns[-4:]]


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
    assert merged.severity == "한 방울씩"
