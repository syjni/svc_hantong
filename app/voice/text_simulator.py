import argparse
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db.models import Complex, Household
from app.db.session import get_engine
from app.dialog.state_machine import Dialog
from app.llm.adapter import build_adapter
from app.voice.channels import TextChannel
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


def main() -> None:
    parser = argparse.ArgumentParser(description="한통 텍스트 통화 시뮬레이터")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--demo", action="store_true", help="고정 누수 접수 시나리오 실행")
    modes.add_argument("--guard-demo", choices=GUARD_DEMOS, help="위험 인계 또는 개인정보 거절 시나리오 실행")
    args = parser.parse_args()
    try:
        adapter = build_adapter()
    except ValueError as exc:
        parser.error(str(exc))

    sessions = sessionmaker(bind=get_engine())
    with sessions() as session:
        household = session.scalar(
            select(Household.id)
            .join(Complex)
            .where(Complex.kapt_code == "HANTONG-DEMO", Household.building == "101", Household.unit == "1203")
        )

    def demo_input() -> str | None:
        line = next(script, None)
        if line is not None:
            print(f"입주민: {line}")
        return line

    demo_lines = DEMO_UTTERANCES if args.demo else GUARD_DEMOS.get(args.guard_demo)
    script = iter(demo_lines or ())
    channel = TextChannel(demo_input if demo_lines else lambda: input("입주민: "))
    runtime = CallRuntime(sessions, Dialog(adapter), f"text-{uuid4()}", household)
    saved = run_call(channel, runtime)
    if saved:
        print(f"[DB] {saved.status}")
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
