from app.db.models import Call
from app.dialog.slots import Slots

REASONS = {
    "hazard": "위험 표현",
    "user_request": "상담원 연결 요청",
    "retry_exceeded": "반복 질문 후에도 정보 또는 동의 미확인",
    "privacy_request": "개인정보 안내 후 관리사무소 확인 요청",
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


def record_handoff(
    call: Call, reason: str, target: str, slots: Slots, household: tuple[str, str] | None,
    *, hazard: str | None = None, utterance: str | None = None,
) -> None:
    if call.handoff_reason == "hazard" and reason != "hazard":
        return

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
