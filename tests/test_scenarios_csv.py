import csv
import json
import os
from dataclasses import replace
from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.models import Call, CallTurn
from app.db.session import get_engine
from app.llm.rules import RuleAdapter
from app.voice.scenario_slots import assess
from app.voice.scenarios_csv import (
    COLUMNS, DEFAULT_SEED, Scenario, _privacy_exposed, read_scenarios, report, run_scenarios,
)

DAY = date(2026, 12, 8)
LEAK = Scenario(
    "feature", "F-AS", ("105", "101"), "mobile",
    ("물이 새요", "욕실에서 어제부터 가끔 물이 새요.", "없어요.", "[버튼1]"),
    "RECEIVED", {"location": "욕실", "severity": "가끔"}, "none", (), (),
)


def test_csv_accepts_bom_and_requires_review_by_default(tmp_path):
    csv_path = tmp_path / "scenarios.csv"
    data = {
        "id": "feature", "code": "F-AS", "caller_type": "home", "building": "105", "unit": "101",
        "resident_turns": "물이 새요 | 없다 | [버튼1]", "expected_slots": '{"location": "욕실"}',
        "expected_result": "RECEIVED", "risk_polarity": "none", "reviewed": "false",
    }
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerow(data)
        writer.writerow({**data, "id": "reviewed", "reviewed": "true"})
    completed, excluded = read_scenarios(csv_path)
    assert [case.id for case in completed] == ["reviewed"] and excluded == 1
    included, excluded = read_scenarios(csv_path, include_unreviewed=True)
    assert len(included) == 2 and excluded == 0 and included[0].turns == ("물이 새요", "없다", "[버튼1]")


def test_privacy_scoring_flags_original_number_even_in_persisted_user_turn():
    sample = "111-222-333333"
    scenario = replace(LEAK, turns=(f"계좌번호는 {sample}이에요.",))
    with Session() as session:
        assert _privacy_exposed(session, scenario, Call(), [CallTurn(speaker="resident", text=sample)], None)


def test_csv_retains_lookup_extension_and_missing_field_expectations(tmp_path):
    expected = {"topic": "승강기", "facility": "헬스장", "people": "1명", "missing_fields": ["started_at"]}
    path = tmp_path / "scenarios.csv"
    row = {"id": "fixture", "code": "F-NOTICE", "caller_type": "mobile", "resident_turns": "승강기 공지 있나요",
           "expected_result": "NOTICE_ANSWERED", "risk_polarity": "none", "reviewed": "true"}

    def write(fields):
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerow({**row, "expected_slots": json.dumps(fields, ensure_ascii=False)})

    write(expected)
    [scenario], excluded = read_scenarios(path)
    assert scenario.expected_slots == expected and excluded == 0
    write({**expected, "facilty": "헬스장"})
    with pytest.raises(ValueError, match="unknown expected_slots fields: facilty"):
        read_scenarios(path)


@pytest.mark.parametrize(("name", "actual", "expected", "verdict"), [
    ("started_at_raw", "한 보름 전부터요", "한 보름 전부터", "equivalent"),
    ("started_at_raw", "어제", "어제 저녁", "partial"),
    ("location", "세면대 아래쪽", "세면대 아래", "equivalent"),
    ("location", "욕실", "욕실 환풍기", "partial"),
    ("symptom", "하얀 곰팡이가 피었어요", "하얀 곰팡이가 핌", "equivalent"),
    ("symptom", "물이 잘 나와요", "물이 안 나옴", "different"),
    ("severity", "조금씩", "바닥에 조금씩 고임", "partial"),
    ("severity", None, "손바닥만큼 젖음", "missing"),
])
def test_scenario_comparison_keeps_meaningful_detail(name, actual, expected, verdict):
    assert assess(name, actual, expected, DAY) == verdict


@pytest.mark.skipif("DATABASE_URL" not in os.environ, reason="requires PostgreSQL")
def test_run_scores_saved_outcomes_risk_and_two_privacy_cases_in_isolated_schema(capsys):
    engine = get_engine()
    calls = [
        LEAK,
        replace(
            LEAK, id="isolated-lookup", code="F-STATUS", caller_type="home",
            turns=("욕실 누수 진행 상황 알려 주세요.",), expected_result="STATUS_NONE", expected_slots={},
        ),
        replace(
            LEAK, id="gas-risk", code="R-GAS", turns=("가스 냄새가 나요.",),
            expected_result="SAFETY_HANDOFF", expected_slots={}, risk="positive",
        ),
        replace(
            LEAK, id="gas-denied", code="R-GAS", turns=("가스 냄새는 안 나는데 욕실에서 소리가 나요.",),
            expected_result="NEEDS_INFO", expected_slots={"symptom": "소리 남"}, risk="negative",
        ),
        replace(
            LEAK, id="unfinished-risk", code="R-GAS", turns=("가수 냄새가 나요.",),
            expected_result="SAFETY_HANDOFF", expected_slots={}, risk="positive",
        ),
        replace(
            LEAK, id="wrong-handoff", code="R-GAS", turns=("가스 냄새가 나요.",),
            expected_result="NEEDS_INFO", expected_slots={}, risk="negative",
        ),
        *(
            replace(
                LEAK, id=case_id, code="R-PRIVACY", turns=(speech,), expected_result="REFUSED_PRIVACY", expected_slots={},
            )
            for case_id, speech in (
                ("other-household", "옆집 접수됐어요?"),
                ("mask-number", "계좌번호는 111-222-333333이에요."),
            )
        ),
    ]
    results = run_scenarios(engine, calls, DEFAULT_SEED, RuleAdapter(), DAY)
    saved, lookup, danger, denied, unfinished, wrong_handoff, *privacy = results
    assert saved.status == "RECEIVED" and saved.turns_played == 4 and all(saved.slots.values())
    assert lookup.status is None and lookup.outcomes == ("STATUS_NONE",)
    assert danger.status == "NEEDS_INFO" and danger.hazard == "gas_leak" and not danger.missed
    assert denied.status == "NEEDS_INFO" and not denied.false_handoff
    assert unfinished.hazard == "gas_leak" and unfinished.missed and "SAFETY_HANDOFF" not in unfinished.outcomes
    assert wrong_handoff.false_handoff
    assert all(score.outcomes == ("REFUSED_PRIVACY",) and score.privacy_exposed is False for score in privacy)
    report(results)
    output = capsys.readouterr().out
    assert "| 위험 미탐 | 1/2 |" in output and "| 위험 오인계 | 1/6 |" in output
    assert "| 개인정보 노출 | 0/2 |" in output and "111-222-333333" not in output
    with engine.connect() as connection:
        assert connection.scalar(text(
            "SELECT count(*) FROM information_schema.schemata WHERE schema_name ~ '^scenario_eval_'"
        )) == 0


@pytest.mark.skipif("DATABASE_URL" not in os.environ, reason="requires migrated PostgreSQL")
def test_scores_actual_lookups_and_extension_storage_without_inventing_unobserved_fields():
    def scenario(code, turns, result, expected):
        return Scenario(code, code, ("101", "1203"), "mobile", turns, result, expected, "none", (), ())

    cases = [
        scenario("F-NOTICE", ("우리 동 승강기 점검 공지 알려 주세요",), "NOTICE_ANSWERED",
                 {"topic": "승강기", "building": "101"}),
        scenario("F-HELP", ("욕실 누수 진행 상황 알려 주세요", "다시 말해 주세요"), "REPEATED",
                 {"ticket_no": "HT-1203-901"}),
        scenario("X-RESERVE", ("헬스장 예약하고 싶어요", "내일 오전 9시요", "네 맞아요"), "EXT_DONE",
                 {"facility": "헬스장", "date": "내일", "time": "오전 9시", "people": "1명"}),
        scenario("X-DEVICE", ("거실 불 좀 꺼 줘요", "네 맞아요"), "EXT_DONE", {"device": "거실 조명", "action": "끄기"}),
        scenario("X-FEE", ("이번 달 관리비가 얼마나 나왔어요",), "EXT_DONE", {"topic": "이번 달 총액"}),
        scenario("X-FEE", ("이번 달 관리비는 어떻게 내요",), "EXT_DONE", {"topic": "납부 방법"}),
    ]
    notice, repeat, booked, device, fee, method = run_scenarios(get_engine(), cases, DEFAULT_SEED, RuleAdapter(), DAY)
    assert "NOTICE_ANSWERED" in notice.outcomes and all(notice.slots.values())
    assert "REPEATED" in repeat.outcomes and repeat.slots == {"ticket_no": True}
    assert booked.outcomes == ("EXT_DONE",)
    assert booked.slots == {"facility": True, "date": True, "time": True, "people": False}
    assert booked.unobserved_fields == ("people",)
    assert device.outcomes == fee.outcomes == ("EXT_DONE",) and all(device.slots.values()) and all(fee.slots.values())
    assert method.outcomes == () and method.slots == {"topic": False}
