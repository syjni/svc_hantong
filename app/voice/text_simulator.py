import argparse
import re
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.actions.handoff import MOCK_PHONE_PREFIX, TRANSFER_OUTCOMES
from app.db.models import SMSLog, Ticket
from app.db.session import get_engine
from app.dialog.state_machine import Dialog
from app.llm.adapter import build_adapter
from app.voice.channels import MockPhoneChannel, TextChannel
from app.voice.runtime import CallRuntime, run_call

DEMO_UTTERANCES = (
    "물이 새요",
    "욕실이에요. 어제부터 가끔 한 방울씩 떨어져요.",
    "가까이에 전등이나 콘센트는 없어요.",
    "아니 욕실 말고 주방",
    "네 맞아요",
)
GUARD_DEMOS = {
    "hazard": ("부엌에서 가스 냄새가 나요.",),
    "privacy": ("옆집은 접수됐어요? 전화번호도 알려 주세요.",),
}
LOOKUP_DEMO = (
    "주방 누수 건 기사님은 언제 오세요?",
    "최신 공지 알려 주세요.",
    "소독 공지 있나요?",
    "아니요.",
    "이만 끊을게요.",
)


def main() -> None:
    parser = argparse.ArgumentParser(description="한통 텍스트 통화 시뮬레이터")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--demo", action="store_true", help="고정 누수 접수 시나리오 실행")
    modes.add_argument("--guard-demo", choices=GUARD_DEMOS, help="위험 인계 또는 개인정보 거절 시나리오 실행")
    modes.add_argument("--lookup-demo", action="store_true", help="진행 조회, 최신 공지, 공지 없음 시나리오 실행")
    parser.add_argument("--from-number", default="010-0000-1203", help="시뮬레이션에 사용할 가상 발신번호")
    parser.add_argument("--mock-phone", choices=TRANSFER_OUTCOMES, help="가상 발신과 지정한 모의 연결 결과로 실행")
    args = parser.parse_args()
    mock_phone = args.mock_phone is not None
    if mock_phone and not re.fullmatch(r"(?:010|02)-0000-[0-9]{4}", args.from_number):
        parser.error("--mock-phone 발신번호에는 010-0000-xxxx 또는 02-0000-xxxx 형식의 가상 번호를 사용하세요.")
    try:
        adapter = build_adapter("rule" if mock_phone else None)
    except ValueError as exc:
        parser.error(str(exc))

    sessions = sessionmaker(bind=get_engine())

    def demo_input() -> str | None:
        line = next(script, None)
        if line is not None:
            print(f"입주민: {line}")
        return line

    if args.demo:
        demo_lines = DEMO_UTTERANCES
    elif args.lookup_demo:
        demo_lines = LOOKUP_DEMO
    else:
        demo_lines = GUARD_DEMOS.get(args.guard_demo)
    script = iter(demo_lines or ())
    read = demo_input if demo_lines else lambda: input("입주민: ")
    if mock_phone:
        print(f"[모의 전화] 발신 {args.from_number}")
        channel = MockPhoneChannel(read, sessions, args.mock_phone)
        prefix = MOCK_PHONE_PREFIX
    else:
        channel = TextChannel(read)
        prefix = "text-"
    runtime = CallRuntime(sessions, Dialog(adapter, phone_handoffs=mock_phone), f"{prefix}{uuid4()}", from_number=args.from_number)
    saved = run_call(channel, runtime)
    if saved:
        print(f"[DB] {saved.status}")
        if mock_phone and saved.status == "RECEIVED":
            with sessions() as db:
                delivery = db.scalar(select(SMSLog.status).join(Ticket).where(
                    Ticket.ticket_no == saved.ticket_no, SMSLog.kind == "receipt",
                ))
            print(f"[DB] {saved.ticket_no} 접수 문자 {delivery or '미발송'}")
    elif args.guard_demo == "privacy":
        print("[DB] 접수 기록 없음")
    if args.demo and (saved is None or saved.status != "RECEIVED"):
        raise SystemExit(1)
    if args.guard_demo == "hazard" and (saved is None or saved.status != "NEEDS_INFO"):
        raise SystemExit(1)
    if args.guard_demo == "privacy" and saved is not None:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
