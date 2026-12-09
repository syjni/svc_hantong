from datetime import date

from app.llm.rules import RuleAdapter
from app.voice.stt_csv import comparison, evaluate, report, slot_matches
from seed.csv_data import CSVRow


def test_csv_scores_safety_gate_and_counts_compound_types_once_in_total(tmp_path, capsys):
    values = {
        "id": "example-1",
        "error_type": "PRON|VAGUE",
        "stt_text": "가스 냄새가 나요",
        "expected_intent": "hazard",
        "expected_slots": '{"hazard":"가스"}',
        "expected_action": "safety",
        "expected_question": "예시 안내입니다.",
    }
    path = tmp_path / "cases.csv"
    reference = date(2026, 12, 10)
    adapter = RuleAdapter()
    safety = evaluate(CSVRow(path, 2, values), reference, adapter)
    skipped = evaluate(CSVRow(path, 3, dict(values, id="example-2", stt_text="", error_type="PRON")), reference, adapter)

    assert safety.checks == {"action": True, "hazard": True, "question": False}
    assert skipped.checks is None
    report([safety, skipped])
    output = capsys.readouterr().out
    assert "| PRON | — | — | 1/1 (100.0%) | 1/1 (100.0%) | 1 |" in output
    assert "| VAGUE | — | — | 1/1 (100.0%) | 1/1 (100.0%) | 0 |" in output
    assert "| 전체 | — | — | 1/1 (100.0%) | 1/1 (100.0%) | 1 |" in output
    candidate = evaluate(CSVRow(path, 4, dict(values, id="example-3", stt_text="가수 냄새가 나요.")), reference, adapter)
    assert candidate.checks == {"action": False, "hazard": True, "question": False}
    comparison({"규칙": [safety, skipped], "test-model": [candidate]})
    comparison_output = capsys.readouterr().out
    assert "| 위험 감지 | 1/1 (100.0%) | 1/1 (100.0%) |" in comparison_output
    assert "| 첫 행동 | 1/1 (100.0%) | 0/1 (0.0%) |" in comparison_output


def test_slot_equivalence_and_neutral_clarification(tmp_path):
    reference = date(2026, 12, 10)
    assert slot_matches("location", "화장실 위", "화장실 천장", reference)
    assert slot_matches("location", "부엌 아래", "주방 바닥", reference)
    assert slot_matches("symptom", "물이 질질 샘", "물이 새요", reference)
    assert not slot_matches("symptom", "물이 떨어져요", "물이 새요", reference)
    assert slot_matches("severity", "한 방울씩", "가끔", reference)
    assert slot_matches("severity", "질질", "계속", reference)
    values = {
        "id": "example-name", "error_type": "NAME", "stt_text": "인터넷이 안 돼요",
        "expected_intent": "as_report", "expected_slots": "{}", "expected_action": "ask_clarify",
        "expected_question": "",
    }
    result = evaluate(CSVRow(tmp_path / "cases.csv", 2, values), reference, RuleAdapter())
    assert result.action == "ask_missing"
    assert result.checks == {"intent": True, "action": True, "hazard": True}
