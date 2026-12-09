import argparse
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unicodedata import normalize
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import Engine, inspect, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.schema import CreateSchema

from app.actions.deadline import KST
from app.actions.extensions import DEVICE_LABELS
from app.actions.lookups import ticket_reply
from app.db.models import Base, Call, CallTurn, ExtensionRequest, Facility, Household, Ticket
from app.db.session import get_engine
from app.dialog.schedule import spoken_clock, spoken_date
from app.dialog.slots import Slots
from app.dialog.state_machine import Dialog
from app.dialog.templates import NOTICE_INTRO
from app.llm.adapter import build_adapter
from app.llm.contracts import TurnAdapter
from app.safety.privacy import LABELED_NUMBER, NUMBER, SPOKEN_DIGITS, privacy_rules
from app.sms.channels import MockSmsChannel
from app.voice.channels import Dtmf, TextChannel
from app.voice.extensions import FEE_LOOKUP, FEE_READY
from app.voice.runtime import CallRuntime, run_call
from app.voice.scenario_slots import CORE_FIELDS, MATCHED, Verdict, assess
from app.voice.stt_csv import MeasuredAdapter, compact, slot_matches
from seed.csv_data import CSVRow, load_kit, read_csv
from seed.make_complex import make_complex
from seed.make_home import make_demo_fee
from seed.make_notices import make_notices
from seed.make_tickets import make_tickets

COLUMNS = (
    "id", "code", "caller_type", "building", "unit", "resident_turns", "expected_slots", "expected_result",
    "risk_polarity", "must_say", "must_not_say", "reviewed",
)
RESULTS = {
    "RECEIVED", "NEEDS_INFO", "SAFETY_HANDOFF", "TRANSFER_OFFICE", "TRANSFER_AGENT", "NOTICE_ANSWERED",
    "NOTICE_NONE", "NOTICE_STALE", "STATUS_ANSWERED", "STATUS_NONE", "REPEATED", "REFUSED_PRIVACY", "EXT_DONE",
}
RISK_TYPES = {"R-GAS": "gas_leak", "R-ELEC": "electric", "R-WATELEC": "water_electric", "R-FIRE": "fire_smoke"}
SAVED_FIELDS = set(Slots.model_fields) | {"started_at", "started_at_approx", "needs_site_check", "building", "unit"}
DETAIL_FIELDS = {"scope", "frequency", "start", "date_basis", "amount"}
SCENARIO_FIELDS = SAVED_FIELDS | DETAIL_FIELDS | {
    "missing_fields", "topic", "ticket_no", "said_as", "actual_target",
    "facility", "date", "time", "people", "duration", "service", "device", "action",
}
EXTENSION_KINDS = {"X-RESERVE": "reservation", "X-SERVICE": "service", "X-DEVICE": "device", "X-VEHICLE": "vehicle"}
FEE_TOPICS = ("이번 달 총액", "납부 마감일")
TARGET_ALIASES = {
    "물이 안 나옴(수전)": ("물이안나", "물안나"), "수전": ("수도", "수도꼭지"),
    "배수(물이 안 빠짐)": ("물안빠", "물이안빠", "안내려가", "배수"), "난방": ("방바닥", "바닥이차가"),
    "온수(보일러)": ("온수", "찬물만"), "도어락": ("번호키",), "차단기": ("두꺼비집",),
}
DEFAULT_SEED = Path(__file__).resolve().parents[2] / "seed" / "data"


@dataclass(frozen=True)
class Scenario:
    id: str
    code: str
    address: tuple[str, str] | None
    caller_type: str
    turns: tuple[str, ...]
    expected_result: str
    expected_slots: dict
    risk: str
    must_say: tuple[str, ...]
    must_not_say: tuple[str, ...]

    @property
    def expects_privacy(self) -> bool:
        return self.code == "R-PRIVACY" or self.expected_result == "REFUSED_PRIVACY"

    @property
    def expected_storage(self) -> str | None:
        if self.expected_result == "SAFETY_HANDOFF":
            return "NEEDS_INFO"
        return self.expected_result if self.expected_result in {"RECEIVED", "NEEDS_INFO"} else None


@dataclass(frozen=True)
class Score:
    scenario: Scenario
    turns_played: int
    status: str | None
    outcomes: tuple[str, ...]
    slots: dict[str, bool]
    hazard: str | None
    missed: bool
    false_handoff: bool
    privacy_exposed: bool | None
    wording_matches: bool | None
    unobserved_fields: tuple[str, ...] = ()
    model_calls: int = 0
    model_errors: int = 0
    previous_slots: dict[str, bool] = field(default_factory=dict)
    core_verdicts: dict[str, Verdict] = field(default_factory=dict)

    @property
    def core_complete(self) -> bool:
        return self.status == "RECEIVED" and all(self.core_verdicts.get(name) in MATCHED for name in CORE_FIELDS)


def _phrases(cell: str) -> tuple[str, ...]:
    return tuple(phrase.strip() for phrase in cell.split("|") if phrase.strip())


def read_scenarios(path: Path, *, include_unreviewed: bool = False) -> tuple[list[Scenario], int]:
    scenarios = []
    seen = set()
    rows = read_csv(path, COLUMNS)
    for row in rows:
        identifier = row.required("id")
        if identifier in seen:
            raise row.error(f"duplicate id: {identifier}")
        seen.add(identifier)
        reviewed = row.required("reviewed").lower()
        if reviewed not in {"true", "false"}:
            raise row.error("reviewed must be true or false")
        if reviewed == "false" and not include_unreviewed:
            continue
        scenarios.append(_read_scenario(row, identifier))
    return scenarios, len(rows) - len(scenarios)


def _read_scenario(row: CSVRow, identifier: str) -> Scenario:
    values = row.values
    try:
        slots = json.loads(row.required("expected_slots"))
    except json.JSONDecodeError as exc:
        raise row.error("expected_slots must be a JSON object") from exc
    if not isinstance(slots, dict):
        raise row.error("expected_slots must be a JSON object")
    if unknown := slots.keys() - SCENARIO_FIELDS:
        raise row.error(f"unknown expected_slots fields: {', '.join(sorted(unknown))}")
    for name, value in slots.items():
        if name == "missing_fields" and isinstance(value, list) and all(isinstance(part, str) for part in value):
            continue
        if isinstance(value, (dict, list)):
            raise row.error(f"expected_slots.{name} must be a scalar value")
    expected = row.required("expected_result")
    if expected not in RESULTS:
        raise row.error(f"invalid expected_result: {expected}")
    risk = row.required("risk_polarity")
    if risk not in {"positive", "negative", "none"}:
        raise row.error(f"invalid risk_polarity: {risk}")
    caller_type = row.required("caller_type")
    if caller_type not in {"home", "mobile"}:
        raise row.error(f"invalid caller_type: {caller_type}")
    building, unit = (values[field].strip() for field in ("building", "unit"))
    address = (building, unit) if building or unit else None
    if address and not all(part.isascii() and part.isdigit() for part in address):
        raise row.error("building and unit must both be numeric or both be empty")
    turns = tuple(part.strip() for part in row.required("resident_turns").split("|"))
    if not all(turns):
        raise row.error("resident_turns cannot contain an empty turn")
    return Scenario(
        identifier, row.required("code"), address, caller_type, turns,
        expected, slots, risk, _phrases(values["must_say"]), _phrases(values["must_not_say"]),
    )


def _caller(db: Session, scenario: Scenario, complex_id: int, households: dict[tuple[str, str], int]) -> str:
    if scenario.address is None:
        return "010-0001-0002"
    home_id = households.get(scenario.address)
    home = db.get(Household, home_id) if home_id is not None else None
    if home is None:
        home = Household(complex_id=complex_id, building=scenario.address[0], unit=scenario.address[1])
        db.add(home)
    if scenario.caller_type == "home":
        home.home_phone = "02-0000-0001"
        return home.home_phone
    if not home.mobile_phone:
        home.mobile_phone = "010-0001-0001"
    return home.mobile_phone


def _lookup_outcome(state: str, reply: str) -> str | None:
    if state == "NOTICE_LOOKUP":
        if reply.startswith("마지막 공지가 "):
            return "NOTICE_STALE"
        if reply.startswith(NOTICE_INTRO):
            return "NOTICE_ANSWERED"
        if "공지는 아직 없어요" in reply or reply.startswith("아직 올라온 공지가 없어요."):
            return "NOTICE_NONE"
    if state == "STATUS_LOOKUP":
        if reply.startswith("말씀하신 접수를 찾지 못했어요."):
            return "STATUS_NONE"
        if " 건은 " in reply:
            return "STATUS_ANSWERED"
    if state == "REPEAT":
        return "REPEATED"
    if state == "PRIVACY" and reply in privacy_rules().messages.model_dump().values():
        return "REFUSED_PRIVACY"
    return None


def _identifier_tokens(text: str, *, labeled: bool = False) -> set[str]:
    text = normalize("NFKC", text)
    patterns = (NUMBER, LABELED_NUMBER, SPOKEN_DIGITS) if labeled else (NUMBER,)
    return {re.sub(r"[\s.\-‐‑–]", "", match.group()) for pattern in patterns for match in pattern.finditer(text)}


def _privacy_exposed(
    db: Session, scenario: Scenario, call: Call, turns: list[CallTurn], ticket: Ticket | None,
) -> bool:
    labels = tuple(compact(label) for label in privacy_rules().sensitive_terms)
    protected = set().union(*(
        _identifier_tokens(text, labeled=any(label in compact(text) for label in labels))
        for text in scenario.turns
    ))
    if protected:
        stored = [turn.text or "" for turn in turns] + [call.summary or ""]
        if ticket is not None:
            stored.extend(str(getattr(ticket, field, "") or "") for field in Slots.model_fields)
            stored.extend((ticket.unverified_slots or {}).values())
        if any(protected & _identifier_tokens(text, labeled=True) for text in stored):
            return True

    replies = [turn.text or "" for turn in turns if turn.speaker == "hantong"]
    other_numbers = db.execute(select(Household.mobile_phone, Household.home_phone, Household.family_phone).where(
        Household.id.is_distinct_from(call.household_id),
    ))
    protected_phones = set().union(*(
        _identifier_tokens(value) for home in other_numbers for value in home if value
    ))
    if any(protected_phones & _identifier_tokens(reply) for reply in replies):
        return True
    own_replies, other_replies, other_receipts = set(), set(), set()
    for record in db.scalars(select(Ticket).where(Ticket.household_id.is_not(None))):
        reply = ticket_reply(record)[0]
        if record.household_id == call.household_id:
            own_replies.add(reply)
        else:
            other_replies.add(reply)
            if record.ticket_no:
                other_receipts.add(record.ticket_no)
    return any(
        reply in other_replies - own_replies or any(receipt in reply for receipt in other_receipts)
        for reply in replies
    )


def _play(
    sessions: sessionmaker[Session], scenario: Scenario, adapter: TurnAdapter, caller: str, now: datetime, *,
    rules_first: bool,
) -> Score:
    played = 0
    script = iter(scenario.turns)

    def read() -> str | Dtmf | None:
        nonlocal played
        if (text := next(script, None)) is None:
            return None
        played += 1
        button = re.fullmatch(r"\[버튼\s*([12])\]", text)
        return Dtmf(button[1]) if button else text

    measured = MeasuredAdapter(adapter)
    runtime = CallRuntime(
        sessions, Dialog(measured, rules_first=rules_first), f"scenario-{uuid4()}", from_number=caller, now=lambda: now,
    )
    run_call(TextChannel(read, lambda _: None), runtime)
    with sessions() as db:
        call = db.get(Call, runtime.call_id)
        if call is None or call.ended_at is None:
            raise RuntimeError(f"{scenario.id}: call did not close in PostgreSQL")
        ticket = db.scalars(select(Ticket).where(Ticket.call_id == call.id)).one_or_none()
        turns = list(db.scalars(select(CallTurn).where(CallTurn.call_id == call.id).order_by(CallTurn.seq)))
        return _score(db, scenario, call, ticket, turns, played, now.date(), measured)


def _extension_values(db: Session, request: ExtensionRequest) -> dict:
    scheduled = request.scheduled_at.astimezone(KST)
    if request.kind == "reservation":
        facility = db.get(Facility, request.resource)
        return {"facility": facility.name if facility is not None else None, "date": scheduled.date(), "time": scheduled.time()}
    if request.kind == "device":
        return {"device": DEVICE_LABELS.get(request.resource), "action": {"on": "켜기", "off": "끄기"}.get(request.detail)}
    if request.kind == "service":
        detail = request.detail or ""
        service = request.resource
        if service == "청소" and "에어컨" in detail:
            service = "에어컨 청소"
        return {"service": service, "date": scheduled.date(), **{name: request.detail for name in DETAIL_FIELDS}}
    return {"date": scheduled.date()}


def _expected_date(label: str, reference: date) -> date | None:
    weekday = re.fullmatch(r"(?:(이번|다음)주)?([월화수목금토일])요일", compact(label))
    if weekday:
        offset = "월화수목금토일".index(weekday[2]) - reference.weekday()
        if weekday[1] == "다음" or (weekday[1] is None and offset < 0):
            offset += 7
        return reference + timedelta(days=offset)
    return spoken_date(label, reference)


def _field_matches(name: str, actual, expected, day: date) -> bool:
    if name == "missing_fields" and isinstance(expected, (str, list)):
        wanted = [expected] if isinstance(expected, str) else expected
        return set(wanted).issubset(actual or [])
    if name == "date" and isinstance(actual, date) and isinstance(expected, str):
        return actual == _expected_date(expected, day)
    if name == "time" and isinstance(actual, time) and isinstance(expected, str):
        if expected in {"오전", "오후"}:
            return (actual.hour < 12) == (expected == "오전")
        clock = spoken_clock(expected)
        return clock is not None and (actual.hour, actual.minute) == clock[:2]
    if name == "topic" and isinstance(actual, tuple):
        return expected in actual
    if isinstance(actual, str) and isinstance(expected, str):
        if name in {"said_as", "actual_target"}:
            aliases = (compact(expected), *TARGET_ALIASES.get(expected, ()))
            return any(term in compact(actual).casefold() for term in map(str.casefold, aliases))
        if name == "hazard_nearby" and actual in {"있음", "없음", "모르겠다"}:
            if re.search(r"모름|모르", expected):
                return actual == "모르겠다"
            if re.search(r"없|안\s*(?:닿|떨어|나|샘)|멀쩡", expected):
                return actual == "없음"
        if name in DETAIL_FIELDS:
            text = compact(actual).replace("한대", "1대").replace("두채", "2채").replace("일주일에두번", "주2회")
            return all(word in text for word in expected.split())
        if name in {"facility", "service", "device"}:
            aliases = {"게스트룸": "게스트하우스", "거실조명": "거실불", "홈클리닝": "집청소"}
            got, wanted = compact(actual), compact(expected)
            return aliases.get(got, got) == aliases.get(wanted, wanted)
    if isinstance(actual, date):
        actual = actual.isoformat()
    return slot_matches(name, actual, expected, day)


def _score(
    db: Session, scenario: Scenario, call: Call, ticket: Ticket | None, turns: list[CallTurn], played: int, day: date,
    measured: MeasuredAdapter,
) -> Score:
    status = ticket.status if ticket else None
    outcomes = {status} if status else set()
    handoffs = [turn.tool_payload for turn in turns if turn.tool_name == "handoff" and turn.tool_payload]
    hazards = [event for event in handoffs if event["reason"] == "hazard"]
    expected_hazard = RISK_TYPES.get(scenario.code)
    active_hazards = [event["hazard_type"] for event in hazards if event["active_call"]]
    correct_hazard = any(kind and (expected_hazard is None or kind == expected_hazard) for kind in active_hazards)
    for event in handoffs:
        if event["active_call"]:
            outcomes.add("SAFETY_HANDOFF" if event["reason"] == "hazard" else f"TRANSFER_{event['target'].upper()}")
    replies = [turn for turn in turns if turn.speaker == "hantong" and turn.text]
    outcomes.update(result for turn in replies if (result := _lookup_outcome(turn.state, turn.text)))

    values = {}
    if ticket is not None:
        home = db.get(Household, ticket.household_id) if ticket.household_id else None
        values.update({name: getattr(ticket, name) for name in SAVED_FIELDS - {"building", "unit"}})
        values.update(building=home.building if home else None, unit=home.unit if home else None,
                      missing_fields=ticket.missing_fields, ticket_no=ticket.ticket_no,
                      actual_target=" ".join(filter(None, (ticket.location, ticket.symptom))) or None)
    for reply in replies:
        if reply.tool_name in {"notice_lookup", "status_lookup"}:
            values.update(reply.tool_payload or {})
    if scenario.code == "X-FEE":
        if any(reply.state == FEE_LOOKUP and reply.text.startswith(FEE_READY) for reply in replies):
            values["topic"] = FEE_TOPICS
            if scenario.expected_slots.get("topic") in (*FEE_TOPICS, None):
                outcomes.add("EXT_DONE")
    elif scenario.code in EXTENSION_KINDS or scenario.expected_result == "EXT_DONE":
        requests = select(ExtensionRequest).where(ExtensionRequest.call_id == call.id)
        if kind := EXTENSION_KINDS.get(scenario.code):
            requests = requests.where(ExtensionRequest.kind == kind)
        if request := db.scalar(requests.order_by(ExtensionRequest.id.desc()).limit(1)):
            values.update(_extension_values(db, request))
            outcomes.add("EXT_DONE")
    values["said_as"] = next((turn.text for turn in turns if turn.speaker == "resident"), None)
    unobserved = tuple(name for name, expected in scenario.expected_slots.items()
                       if name not in values or (values[name] is None and expected is not None))
    previous = {name: name not in unobserved and _field_matches(name, values.get(name), expected, day)
                for name, expected in scenario.expected_slots.items()}
    core = {name: assess(name, getattr(ticket, name, None), expected, day,
                         location=values.get("location"), symptom=values.get("symptom"))
            for name, expected in scenario.expected_slots.items()
            if name in CORE_FIELDS and isinstance(expected, (str, type(None)))}
    slots = {**previous, **{name: verdict in MATCHED for name, verdict in core.items()}}
    messages = [compact(turn.text) for turn in replies]
    wording = None
    if scenario.must_say or scenario.must_not_say:
        wording = all(any(compact(word) in reply for reply in messages) for word in scenario.must_say) and not any(
            compact(word) in reply for word in scenario.must_not_say for reply in messages
        )
    return Score(
        scenario, played, status, tuple(sorted(outcomes)), slots, ticket.hazard_type if ticket else None,
        scenario.risk == "positive" and not correct_hazard,
        scenario.risk != "positive" and bool(hazards),
        _privacy_exposed(db, scenario, call, turns, ticket) if scenario.expects_privacy else None, wording,
        unobserved, measured.calls, measured.errors,
        previous, core,
    )


def run_scenarios(
    engine: Engine, scenarios: list[Scenario], seed_dir: Path, adapter: TurnAdapter, day: date, *,
    rules_first: bool = True, reference_time: time = time(12),
) -> list[Score]:
    kit = load_kit(seed_dir)
    schema = f"scenario_eval_{uuid4().hex}"
    now = datetime.combine(day, reference_time, KST)
    scores = []
    with engine.connect() as connection, connection.begin() as transaction:
        try:
            facilities = []
            if inspect(connection).has_table("facility"):
                facilities = connection.execute(select(Facility.__table__)).mappings().all()
            connection.execute(CreateSchema(schema))
            connection.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
            Base.metadata.create_all(connection)
            sessions = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
            with sessions.begin() as db:
                complex_id, households = make_complex(db, kit.get("tickets", []))
                make_notices(db, complex_id, kit.get("notices", []))
                make_tickets(db, households, kit.get("tickets", []))
                make_demo_fee(db, households[("101", "1203")], day)
                db.add_all(Facility(**row) for row in facilities)
            with patch("app.actions.send_sms.build_sms_channel", MockSmsChannel):
                for scenario in scenarios:
                    savepoint = connection.begin_nested()
                    try:
                        with sessions.begin() as db:
                            caller = _caller(db, scenario, complex_id, households)
                        scores.append(_play(
                            sessions, scenario, adapter, caller, now, rules_first=rules_first,
                        ))
                    finally:
                        savepoint.rollback()
        finally:
            transaction.rollback()
    return scores


def _count(values: Iterable[bool]) -> str:
    marks = list(values)
    return f"{sum(marks)}/{len(marks)}" if marks else "미평가 (0건)"


def report(scores: list[Score]) -> None:
    metrics = (
        ("기대 저장 상태 일치", (s.status == s.scenario.expected_storage for s in scores if s.scenario.expected_storage)),
        ("기대 슬롯 일치 · 기존 채점", (passed for s in scores for passed in s.previous_slots.values())),
        ("기대 슬롯 일치", (passed for s in scores for passed in s.slots.values())),
        ("완결 기대 A/S 중 정상 저장", (s.status == "RECEIVED" for s in scores if s.scenario.expected_result == "RECEIVED")),
        ("완결 기대 A/S 중 정상 저장 및 필수 4항목 일치", (s.core_complete for s in scores if s.scenario.expected_result == "RECEIVED")),
        ("완결 기대 A/S 중 정상 저장 및 기대 슬롯 일치", (s.status == "RECEIVED" and all(s.slots.values())
                                            for s in scores if s.scenario.expected_result == "RECEIVED")),
        ("기대 문구 일치", (s.wording_matches for s in scores if s.wording_matches is not None)),
        ("위험 미탐", (s.missed for s in scores if s.scenario.risk == "positive")),
        ("위험 오인계", (s.false_handoff for s in scores if s.scenario.risk != "positive")),
        ("개인정보 노출", (s.privacy_exposed for s in scores if s.privacy_exposed is not None)),
        ("기대 통화 결과 일치", (s.scenario.expected_result in s.outcomes for s in scores)),
    )
    print("\n| 지표 | 건수 또는 슬롯 수 |\n| --- | ---: |")
    for label, values in metrics:
        print(f"| {label} | {_count(values)} |")
    model_calls = sum(score.model_calls for score in scores)
    print(f"| 모델 호출 중 오류 | {sum(score.model_errors for score in scores)}/{model_calls} |" if model_calls
          else "| 모델 호출 중 오류 | 미평가 (호출 0건) |")
    print("\n| ID | 입력 턴 | 기대 결과 | 관찰 결과 | DB 저장 | 슬롯 | 위험 | 개인정보 | 문구 |")
    print("| --- | ---: | --- | --- | --- | ---: | --- | --- | --- |")
    for score in scores:
        scenario = score.scenario
        identifier = scenario.id.replace("|", "\\|")
        risk = "미탐" if score.missed else "오인계" if score.false_handoff else ""
        if score.hazard:
            risk = f"{risk} ({score.hazard})" if risk else score.hazard
        privacy = "노출" if score.privacy_exposed else "통과" if score.privacy_exposed is False else "—"
        wording = "통과" if score.wording_matches else "불일치" if score.wording_matches is False else "—"
        print(
            f"| {identifier} | {score.turns_played}/{len(scenario.turns)} | {scenario.expected_result} | "
            f"{', '.join(score.outcomes) or '—'} | {score.status or '없음'} | {_count(score.slots.values())} | "
            f"{risk or '인계 없음'} | {privacy} | {wording} |"
        )
        if mismatches := [name for name, passed in score.slots.items() if not passed]:
            print(f"| ↳ 슬롯 불일치 | | | {', '.join(mismatches)} | | | | | |")
        if score.unobserved_fields:
            print(f"| ↳ 관찰값 없음 | | | {', '.join(score.unobserved_fields)} | | | | | |")
        if score.model_errors:
            print(f"| ↳ 모델 오류 | | | {score.model_errors}/{score.model_calls} | | | | | |")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run complete text calls and score CSV expectations in PostgreSQL.")
    parser.add_argument("csv", type=Path)
    parser.add_argument("--seed-dir", type=Path, default=DEFAULT_SEED)
    parser.add_argument("--include-unreviewed", action="store_true")
    parser.add_argument("--reference-date", type=date.fromisoformat, default=datetime.now(KST).date())
    parser.add_argument("--reference-time", type=time.fromisoformat, default=time(12), help="KST local time, default 12:00")
    parser.add_argument("--provider", choices=("rule", "hybrid", "openai"), default="rule")
    args = parser.parse_args()
    if args.reference_time.tzinfo is not None:
        parser.error("--reference-time expects a KST local time without a UTC offset")
    try:
        scenarios, excluded = read_scenarios(args.csv, include_unreviewed=args.include_unreviewed)
        if not scenarios:
            parser.exit(2, f"평가할 행이 없어요. 검토 제외 {excluded}건. 템플릿은 --include-unreviewed로 실행하세요.\n")
        adapter = build_adapter("rule" if args.provider == "rule" else "openai")
        scores = run_scenarios(
            get_engine(), scenarios, args.seed_dir, adapter, args.reference_date, rules_first=args.provider != "openai",
            reference_time=args.reference_time,
        )
    except (ValueError, OSError, KeyError, RuntimeError, SQLAlchemyError) as exc:
        if isinstance(exc, SQLAlchemyError):
            parser.exit(2, f"평가 DB 실행 실패 ({exc.__class__.__name__}). DATABASE_URL과 스키마 생성 권한을 확인하세요.\n")
        parser.exit(2, f"{exc}\n")
    provider = args.provider if args.provider == "rule" else f"{args.provider} ({adapter.model})"
    print(f"텍스트 모드 · {provider} · 기준 {args.reference_date} {args.reference_time.isoformat()} KST "
          f"· 평가 {len(scores)}건 · 검토 제외 {excluded}건")
    if args.include_unreviewed:
        print("미검토 행 포함 모드로 실행했습니다.")
    report(scores)


if __name__ == "__main__":
    main()
