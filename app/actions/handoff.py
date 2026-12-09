from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Call, CallTurn
from app.dialog.slots import Slots
from app.sms.channels import MockSmsChannel

MOCK_PHONE_PREFIX = "mock-phone-"
TRANSFER_OUTCOMES = ("completed", "no-answer", "busy", "failed")
CALLBACK_OUTCOMES = TRANSFER_OUTCOMES[1:]
REASONS = {
    "hazard": "위험 표현",
    "user_request": "상담원 연결 요청",
    "retry_exceeded": "반복 질문 후에도 정보 또는 동의 미확인",
    "save_failed": "접수 저장 실패",
    "privacy_request": "개인정보 안내 후 관리사무소 확인 요청",
    "notice_lookup": "공지 조회 후 관리사무소 연결 요청",
    "status_lookup": "접수 진행 조회 후 연결 요청",
}
LABELS = {
    "location": "위치",
    "symptom": "증상",
    "started_at_raw": "시작 시점",
    "severity": "정도",
    "hazard_nearby": "주변 전기",
    "access_note": "방문 시 요청",
    "visit_preference": "방문 선호",
}


@dataclass(frozen=True)
class HandoffEvent:
    id: int
    call_id: int
    provider_call_id: str | None
    ticket_no: str | None
    target: str
    reason: str
    hazard_type: str | None
    active_call: bool


def record_handoff(
    call: Call, reason: str, target: str, slots: Slots, household: tuple[str, str] | None,
    *, hazard: str | None = None, utterance: str | None = None,
) -> bool:
    if call.handoff_reason == "hazard" and reason != "hazard":
        return False

    home = f"{household[0]}동 {household[1]}호" if household else "미확인 세대"
    details = [f"{label} {getattr(slots, key)}" for key, label in LABELS.items() if getattr(slots, key)]
    title = REASONS[reason]
    if hazard:
        title += f" ({hazard})"
    lines = [f"{title} · {home}", " · ".join(details) if details else "확인된 접수 항목 없음"]
    if reason == "hazard" and utterance:
        lines.append(f"위험 발화 {utterance[:160]}")

    call.outcome = "handoff"
    call.handoff_reason = reason
    call.transfer_target = target
    call.summary = "\n".join(lines)
    return True


def queue_handoff(
    db: Session, call: Call, seq: int, *, ticket_no: str | None, target: str, reason: str,
    hazard_type: str | None, active_call: bool,
) -> HandoffEvent | None:
    payload = {
        "ticket_no": ticket_no,
        "target": target,
        "reason": reason,
        "hazard_type": hazard_type,
        "active_call": active_call,
    }
    # The caller locks the Call row before checking for an existing event.
    previous = db.scalar(select(CallTurn.id).where(
        CallTurn.call_id == call.id, CallTurn.tool_name == "handoff", CallTurn.tool_payload == payload,
    ))
    if previous is not None:
        return None

    event = CallTurn(
        call_id=call.id, seq=seq, speaker="system", state="HANDOFF",
        text=call.summary, tool_name="handoff", tool_payload=payload,
    )
    db.add(event)
    db.flush()
    return HandoffEvent(
        id=event.id, call_id=call.id, provider_call_id=call.provider_call_id,
        ticket_no=ticket_no, target=target, reason=reason, hazard_type=hazard_type, active_call=active_call,
    )


def record_mock_transfer(db: Session, event: HandoffEvent, outcome: str) -> str | None:
    if outcome not in TRANSFER_OUTCOMES:
        raise ValueError("Unsupported transfer outcome")
    call = db.get(Call, event.call_id, with_for_update=True)
    if call is None or not (call.provider_call_id or "").startswith(MOCK_PHONE_PREFIX):
        return None
    request = db.get(CallTurn, event.id)
    if request is None or request.call_id != call.id or request.tool_name != "handoff":
        return None
    payload = request.tool_payload or {}
    if not payload.get("active_call"):
        return None
    previous = db.scalar(select(CallTurn).where(
        CallTurn.call_id == call.id, CallTurn.tool_name == "transfer_result",
        CallTurn.tool_payload.contains({"request_id": request.id}),
    ))
    if previous is not None:
        return previous.tool_payload["outcome"]
    if call.ended_at is not None:
        return None

    callback = outcome in CALLBACK_OUTCOMES
    to_number = "010-0000-0000" if payload["target"] == "office" else "010-0000-0001"
    summary = request.text or REASONS[payload["reason"]]
    sms = MockSmsChannel()
    before = sms.send(to_number, summary)
    followup = sms.send(to_number, f"[연락 필요]\n{summary}") if callback else None
    call.transfer_result = outcome
    seq = db.scalar(select(func.max(CallTurn.seq)).where(CallTurn.call_id == call.id)) or 0
    db.add(CallTurn(
        call_id=call.id, seq=seq + 1, speaker="system", state="HANDOFF",
        text=summary, tool_name="transfer_result", tool_payload={
            "request_id": request.id, "outcome": outcome, "simulated": True,
            "callback_required": callback, "target": payload["target"], "reason": payload["reason"],
            "summary_sms_status": before.status,
            "callback_sms_status": followup.status if followup else None,
        },
    ))
    return outcome
