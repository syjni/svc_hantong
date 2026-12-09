import argparse
import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.dialog.address import addresses_in, korean_number
from app.dialog.dates import started_date
from app.dialog.normalization import normalize_location, severity_from_text
from app.dialog.state_machine import Dialog
from app.llm.adapter import build_adapter
from app.llm.contracts import AdapterError, DialogState, TurnAdapter
from app.safety.privacy import PrivacyAction
from app.voice.runtime import CallRuntime
from seed.csv_data import CSVError, CSVRow, read_csv

COLUMNS = ("id", "error_type", "stt_text", "expected_intent", "expected_slots", "expected_action", "expected_question", "reviewed")
SYMPTOM_FORMS = {
    "물이샘": re.compile(r"누수|(?:물이?)?(?:질질|줄줄|계속|가끔)?(?:샘|새요|샙니다|샌다|샌다고)"),
    "물이떨어짐": re.compile(r"(?:물이?|물방울이?)?(?:떨어짐|떨어져요|떨어집니다|떨어진다)"),
    "소리남": re.compile(r"(?:소리(?:가|는)?(?:남|나요|난다)|소음(?:이)?(?:남|나요|발생))"),
}
CLARIFICATIONS = {"ask_missing", "ask_choice", "clarify_target"}
METRICS = {"intent": "의도", "slots": "슬롯", "hazard": "위험 감지", "action": "첫 행동"}


class MeasuredAdapter:
    def __init__(self, adapter: TurnAdapter) -> None:
        self.adapter = adapter
        self.uses_llm = getattr(adapter, "uses_llm", False)
        self.error: AdapterError | None = None
        self.calls = 0
        self.errors = 0

    def interpret(self, state, utterance, slots, recent_turns):
        return self._measure(self.adapter.interpret, state, utterance, slots, recent_turns)

    @property
    def correct_extension(self):
        rewrite = getattr(self.adapter, "correct_extension", None)
        if rewrite is None:
            return None
        return lambda kind, utterance: self._measure(rewrite, kind, utterance)

    def _measure(self, operation, *args):
        self.calls += int(self.uses_llm)
        try:
            return operation(*args)
        except AdapterError as exc:
            self.error = exc
            self.errors += 1
            raise


@dataclass(frozen=True)
class Result:
    row: CSVRow
    types: tuple[str, ...]
    checks: dict[str, bool] | None
    intent: str | None = None
    action: str | None = None
    slots: dict | None = None
    reply: str = ""
    hazard: str | None = None
    llm_called: bool = False


def compact(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split()).rstrip(".!?。？！")


def slot_matches(name: str, actual, expected, reference: date) -> bool:
    if not isinstance(actual, str) or not isinstance(expected, str):
        return actual == expected
    got, wanted = compact(actual), compact(expected)
    if name == "symptom":
        for canonical, forms in SYMPTOM_FORMS.items():
            if forms.fullmatch(wanted):
                return bool(got == canonical or forms.fullmatch(got))
    if name == "location":
        got, wanted = (compact(normalize_location(value)).replace("부엌", "주방").replace("욕실", "화장실")
                       for value in (actual, expected))
        return got == wanted
    if name == "severity":
        return (severity_from_text(actual) or got) == (severity_from_text(expected) or wanted)
    if name in {"building", "unit"}:
        actual_number, expected_number = korean_number(got), korean_number(wanted)
        return actual_number == expected_number if actual_number is not None and expected_number is not None else got == wanted
    if name == "started_at" and got != wanted:
        actual_date, _ = started_date(actual, reference)
        return actual_date is not None and actual_date.isoformat() == wanted
    return got == wanted


def evaluate(row: CSVRow, reference: date, adapter: TurnAdapter, *, rules_first: bool = False) -> Result:
    types = tuple(dict.fromkeys(tag.strip().upper() for tag in row.required("error_type").split("|") if tag.strip()))
    if not types:
        raise row.error("error_type must include at least one type")
    text = row.values["stt_text"].strip()
    if not text:
        return Result(row, types, None)
    try:
        expected_slots = json.loads(row.required("expected_slots"))
    except json.JSONDecodeError as exc:
        raise row.error("expected_slots must be a JSON object") from exc
    if not isinstance(expected_slots, dict):
        raise row.error("expected_slots must be a JSON object")

    measured = MeasuredAdapter(adapter)
    dialog = Dialog(measured, rules_first=rules_first)
    dialog.start()
    # Run the same pre-storage decisions as a call. This fixture has no verified caller or database.
    decision = CallRuntime(sessionmaker(), dialog, "stt-csv").decide(text)
    if measured.error is not None:
        raise measured.error
    slots = dialog.slots.model_dump(exclude_none=True)
    if "started_at_raw" in slots:
        slots["started_at"] = slots["started_at_raw"]
    intent, action, reply = dialog.last_intent, "other", ""
    hazard = None
    if decision is not None:
        turn = decision.turn
        reply = turn.text
        if len(addresses := addresses_in(decision.text)) == 1:
            address = addresses[0]
            slots.update({field: value for field, value in (("building", address.building), ("unit", address.unit)) if value})
        if hazard_rule := decision.hazard or decision.hazard_candidate:
            hazard = hazard_rule.category
        if decision.hazard:
            action = "safety"
        elif decision.log_state == "PRIVACY":
            action = "ask_confirm" if decision.privacy_action == PrivacyAction.ADDRESS_MISMATCH else "refuse_privacy"
        elif decision.log_state == DialogState.SAFETY or turn.is_readback:
            action = "ask_confirm"
        elif turn.lookup:
            intent, action = turn.lookup, f"lookup_{turn.lookup}"
        elif turn.direct_handoff or turn.lookup_handoff or (turn.save and turn.save.target):
            intent, action = intent or "agent", "transfer"
        elif dialog.state == DialogState.AS_INTAKE:
            action = "ask_missing"
        elif dialog.state == DialogState.CLOSING:
            intent, action = "end", "end"

    expected_action = row.required("expected_action")
    expected_hazard = expected_slots.pop("hazard", None)
    checks = {
        "action": action in CLARIFICATIONS if expected_action == "ask_clarify" else action == expected_action,
        "hazard": slot_matches("hazard", hazard, expected_hazard, reference) if expected_hazard is not None
        else (hazard is not None) == (expected_action == "safety"),
    }
    if expected_slots:
        checks["slots"] = all(slot_matches(key, slots.get(key), value, reference) for key, value in expected_slots.items())
    # The safety and privacy gates intentionally run without classifying intent.
    if intent is not None or not (decision and (decision.hazard or decision.log_state in {DialogState.SAFETY, "PRIVACY"})):
        checks["intent"] = intent == row.required("expected_intent")
    if question := row.values["expected_question"].strip():
        checks["question"] = compact(question) == compact(reply)
    return Result(row, types, checks, intent, action, slots, reply, hazard, dialog.llm_called)


def group_results(results: list[Result]) -> dict[str, list[Result]]:
    groups = defaultdict(list)
    for result in results:
        for name in result.types:
            groups[name].append(result)

    return {**dict(sorted(groups.items())), "전체": results}


def rate(items: list[Result], metric: str) -> str:
    values = [item.checks[metric] for item in items if item.checks is not None and metric in item.checks]
    correct = sum(values)
    return f"{correct}/{len(values)} ({100 * correct / len(values):.1f}%)" if values else "—"


def report(results: list[Result]) -> None:
    print("| 유형 | 의도 | 슬롯 | 위험 감지 | 첫 행동 | 미평가 |")
    print("| --- | ---: | ---: | ---: | ---: | ---: |")
    for name, items in group_results(results).items():
        fields = " | ".join(rate(items, metric) for metric in METRICS)
        print(f"| {name} | {fields} | {sum(item.checks is None for item in items)} |")


def comparison(results: dict[str, list[Result]]) -> None:
    print(f"| 항목 | {' | '.join(results)} |")
    print("| --- | " + "---: | " * len(results))
    for metric, label in METRICS.items():
        print(f"| {label} | {' | '.join(rate(items, metric) for items in results.values())} |")

def details(label: str, results: list[Result]) -> None:
    print(f"\n{label}")
    report(results)
    for result in results:
        row_id = result.row.values["id"]
        if result.checks is None:
            print(f"{row_id} 미평가: stt_text 없음")
            continue
        mismatches = ", ".join(key for key, passed in result.checks.items() if not passed)
        print(f"{row_id} | 불일치={mismatches or '없음'} | LLM={'호출' if result.llm_called else '미호출'}"
              f" | 의도={result.intent or '미분류'} | 위험={result.hazard or '—'} | 첫 행동={result.action}"
              f" | 슬롯={json.dumps(result.slots, ensure_ascii=False)} | 응답={result.reply or '—'}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate STT error CSV transcripts through the call pipeline.")
    parser.add_argument("csv", type=Path)
    parser.add_argument("--provider", choices=("rule", "openai", "hybrid", "both", "all"), default="rule")
    parser.add_argument("--reference-date", default=date(2026, 12, 10), type=date.fromisoformat)
    args = parser.parse_args()
    providers = {"both": ("rule", "openai"), "all": ("rule", "openai", "hybrid")}.get(args.provider, (args.provider,))
    try:
        runners = {provider: build_adapter(provider if provider != "hybrid" else "openai") for provider in providers}
        rows = read_csv(args.csv, COLUMNS)
        seen = set()
        for row in rows:
            key = row.required("id")
            if key in seen:
                raise row.error(f"duplicate id: {key}")
            seen.add(key)
        results = {provider: [evaluate(row, args.reference_date, runner, rules_first=provider == "hybrid") for row in rows]
                   for provider, runner in runners.items()}
    except (ValueError, OSError, AdapterError) as exc:
        parser.exit(2, f"{exc}\n")

    labels = {
        "rule": "규칙 모드", "openai": getattr(runners.get("openai"), "model", "OpenAI") + " 단독",
        "hybrid": "규칙 우선 + " + getattr(runners.get("hybrid"), "model", "OpenAI"),
    }
    reviewed = sum(row.values["reviewed"].strip().lower() == "true" for row in rows)
    print(f"{args.csv} | 행 {len(rows)}개 | 검토 완료 표시 {reviewed}개")
    print("의도, 기대 슬롯, 위험 감지와 첫 행동의 일치율을 각각 계산합니다. 예시 질문의 문구 일치는 별도 진단입니다.")
    print("복합 유형은 각 유형에 한 번씩 반영합니다. 전체는 각 행을 한 번만 셉니다.")
    if len(results) > 1:
        comparison({labels[provider]: items for provider, items in results.items()})
    for provider, items in results.items():
        details(labels[provider], items)


if __name__ == "__main__":
    main()
