"""Exercise the browser voice and staff HTTP endpoints with fictional demo data."""

import argparse
import asyncio
import io
import json
import os
import re
import wave
from datetime import datetime

import httpx
import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from app.actions.deadline import KST, korean_datetime
from app.db.models import Call, SMSLog, Ticket
from app.db.session import get_engine
from app.dialog.templates import receipt_confirmation, ticket_serial
from app.voice.speech import SAMPLE_RATE, synthesizer
from app.home import COOKIE
from seed.home_link import demo_token

ORIGIN = "http://127.0.0.1:8000"
SOCKET = "ws://127.0.0.1:8000/call/ws"
INTAKE = (
    "물이 새요.",
    "물이 새는 곳은 욕실 천장이에요. 어제부터 가끔 한 방울씩 떨어져요.",
    "가까이에 전등이나 콘센트는 없어요.",
    "아니요, 욕실 말고 주방이에요.",
    "네, 맞아요.",
)
CALLBACK = ("주방 천장 누수 건 기사님은 언제 오세요?",)


class DemoError(RuntimeError):
    pass


def demo_pcm(utterance: str) -> bytes:
    with wave.open(io.BytesIO(synthesizer().synthesize(utterance)), "rb") as source:
        samples = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
        rate = source.getframerate()
    positions = np.arange(round(len(samples) * SAMPLE_RATE / rate)) * rate / SAMPLE_RATE
    return np.interp(positions, np.arange(len(samples)), samples).astype("<i2").tobytes()


async def send_utterance(socket, pcm: bytes, *, streaming: bool, silence_ms: int) -> None:
    if streaming:
        lead_in = bytes(SAMPLE_RATE)  # 500 ms of PCM silence before the synthetic utterance.
        silence = bytes(round(SAMPLE_RATE * silence_ms / 1000) * 2)
        frames = lead_in + pcm + silence
        for start in range(0, len(frames), 3200):
            chunk = frames[start:start + 3200]
            await socket.send(chunk)
            await asyncio.sleep(len(chunk) / (2 * SAMPLE_RATE))
        await socket.send('{"type":"finalize"}')
        return
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)
    await socket.send(output.getvalue())


async def receive_reply(socket) -> dict:
    reply = None
    heard_audio = False
    async with asyncio.timeout(40):
        while True:
            packet = await socket.recv()
            if isinstance(packet, bytes):
                heard_audio = heard_audio or packet.startswith(b"RIFF")
                continue
            message = json.loads(packet)
            if message["type"] == "error":
                raise DemoError(message["text"])
            if message["type"] == "reply":
                reply = message
            if message["type"] == "done":
                if reply is None or reply["id"] != message["id"] or not heard_audio:
                    raise DemoError("브라우저 음성 응답을 받지 못했어요.")
                await socket.send(json.dumps({"type": "played", "id": reply["id"]}))
                print(f"한통: {reply['text']}")
                return reply


async def browser_call(lines: tuple[str, ...], audio: dict[str, bytes]) -> list[str]:
    responses = []
    async with connect(SOCKET, origin=ORIGIN, additional_headers={"Cookie": f"{COOKIE}={demo_token()}"}) as socket:
        ready = json.loads(await asyncio.wait_for(socket.recv(), timeout=30))
        if ready["type"] != "ready":
            raise DemoError("브라우저 통화를 시작하지 못했어요.")
        await receive_reply(socket)
        for line in lines:
            print(f"가상 입주민: {line}")
            await send_utterance(socket, audio[line], streaming=ready["streaming"], silence_ms=ready["endpointMs"])
            reply = await receive_reply(socket)
            responses.append(reply["text"])
            if reply["closed"]:
                raise DemoError("예정한 통화가 끝나기 전에 연결이 종료됐어요.")
        await socket.send('{"type":"end"}')
        if not (await receive_reply(socket))["closed"]:
            raise DemoError("브라우저 통화가 종료되지 않았어요.")
    return responses


def csrf(html: str) -> str:
    token = re.search(r'name="csrf" value="([^"\s]+)"', html)
    if token is None:
        raise DemoError("담당자 화면의 입력 토큰을 찾지 못했어요.")
    return token[1]


def read_messages(ticket_id: int, expected_count: int) -> list[SMSLog]:
    with Session(get_engine()) as db:
        public_number = ticket_serial(db.get(Ticket, ticket_id).ticket_no)
        messages = db.scalars(select(SMSLog).where(SMSLog.ticket_id == ticket_id).order_by(SMSLog.id)).all()
    if len(messages) != expected_count or any(message.status != "SIMULATED" for message in messages):
        raise DemoError(f"보낸 문자 패널에서 모의 발송 {expected_count}건을 확인하지 못했어요.")
    if any(f"접수번호 {public_number}" not in (message.body or "").splitlines() for message in messages):
        raise DemoError("문자 본문의 접수번호가 담당자 상세의 접수번호와 일치하지 않아요.")
    return list(messages)


def save_schedule(http: httpx.Client, ticket_id: int, visit: datetime, password: str) -> str:
    login = http.get("/staff/login").raise_for_status()
    logged_in = http.post("/staff/login", data={"csrf": csrf(login.text), "password": password})
    if logged_in.status_code != 303:
        raise DemoError("담당자 화면에 로그인하지 못했어요. STAFF_PASSWORD를 확인해 주세요.")
    path = f"/staff/tickets/{ticket_id}"
    detail = http.get(path).raise_for_status()
    if "보낸 문자" not in detail.text or "접수 문자" not in detail.text or "모의 발송" not in detail.text:
        raise DemoError("담당자 상세의 접수 문자 패널을 확인하지 못했어요.")
    saved = http.post(path, data={
        "csrf": csrf(detail.text), "visit_date": visit.date().isoformat(), "visit_time": visit.strftime("%H:%M"),
    }, follow_redirects=True).raise_for_status()
    if "방문 일정을 저장했어요." not in saved.text or korean_datetime(visit, weekday=True) not in saved.text:
        raise DemoError("방문 일정 또는 일정 문자가 담당자 화면에 나타나지 않았어요.")
    return path


async def run_demo(visit: datetime, password: str) -> None:
    audio = {line: demo_pcm(line) for line in dict.fromkeys(INTAKE + CALLBACK)}
    with Session(get_engine()) as db:
        previous_id = db.scalar(select(func.max(Ticket.id))) or 0

    print("1. 브라우저 통화로 누수 접수")
    responses = await browser_call(INTAKE, audio)
    with Session(get_engine()) as db:
        tickets = db.scalars(select(Ticket).join(Call).where(
            Ticket.id > previous_id, Call.provider_call_id.startswith("browser-"), Ticket.status == "RECEIVED",
        )).all()
        candidates = [ticket for ticket in tickets if any(
            line.startswith(receipt_confirmation(ticket.ticket_no, ticket.due_date).split(" 문자로도")[0])
            for line in responses
        )]
        if len(candidates) != 1 or candidates[0].location != "주방 천장":
            raise DemoError("주방 천장으로 정정한 신규 접수를 찾지 못했어요.")
        ticket_id = candidates[0].id
        print(f"[DB] {candidates[0].ticket_no} RECEIVED")

    print("\n2. 접수 문자 모의 발송")
    print(read_messages(ticket_id, 1)[0].body)
    print("\n3. 담당자 화면에서 방문 일정 저장")
    with httpx.Client(base_url=ORIGIN, timeout=12) as http:
        path = save_schedule(http, ticket_id, visit, password)
    print(korean_datetime(visit, weekday=True))
    print(f"담당자 화면: {ORIGIN}{path}")

    print("\n4. 방문 일정 문자 모의 발송")
    message = read_messages(ticket_id, 2)[1]
    print(message.body)

    print("\n5. 재전화로 방문 일정 조회")
    callback = await browser_call(CALLBACK, audio)
    if not any(f"주방 천장 누수 건은 {korean_datetime(visit)}에 방문 예정이에요." in line for line in callback):
        raise DemoError("재전화 안내가 저장한 방문 일정과 일치하지 않아요.")
    print("\n영상용 데모 완료")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--visit", type=datetime.fromisoformat, default="2026-12-12T14:00", help="한국 시간 방문 일정")
    options = parser.parse_args()
    if options.visit.tzinfo is not None:
        parser.error("--visit에 한국 시간 날짜와 시각만 입력해 주세요.")
    if os.getenv("SMS_PROVIDER", "mock").strip().lower() != "mock":
        parser.error("촬영 데모는 SMS_PROVIDER=mock인 앱에서 실행해 주세요.")
    password = os.getenv("STAFF_PASSWORD")
    if not password:
        parser.error("STAFF_PASSWORD를 설정해 주세요.")
    try:
        asyncio.run(run_demo(options.visit.replace(tzinfo=KST), password))
    except TimeoutError:
        parser.exit(1, "데모를 완료하지 못했어요. 브라우저 통화 응답을 기다리다 시간이 지났어요.\n")
    except (DemoError, httpx.HTTPError, OSError, WebSocketException) as exc:
        parser.exit(1, f"데모를 완료하지 못했어요. {exc}\n")


if __name__ == "__main__":
    main()
