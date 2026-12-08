import asyncio
import json
import logging
import wave
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

from anyio import from_thread
from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.templating import Jinja2Templates
from sqlalchemy import update
from sqlalchemy.orm import sessionmaker

from app.actions.handoff import HandoffEvent
from app.db.models import CallTurn
from app.db.session import get_engine
from app.dialog.state_machine import Dialog
from app.llm.adapter import build_adapter
from app.voice.runtime import CallRuntime, run_call
from app.voice.speech import check_wav, recognizer, synthesizer

DIRECTORY = Path(__file__).parent
templates = Jinja2Templates(directory=DIRECTORY / "templates")
router = APIRouter()
logger = logging.getLogger(__name__)
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def _origin_allowed(socket: WebSocket) -> bool:
    origin = urlsplit(socket.headers.get("origin", ""))
    return origin.scheme in {"http", "https"} and origin.hostname in LOOPBACK and origin.netloc == socket.headers.get("host")


@router.get("/call", include_in_schema=False)
def call_page(request: Request):
    return templates.TemplateResponse(request=request, name="call.html")


class BrowserChannel:
    def __init__(self, socket: WebSocket, runtime: CallRuntime) -> None:
        self.socket = socket
        self.runtime = runtime
        self.stt = recognizer()
        self.tts = synthesizer()
        self.stt_ms: int | None = None
        self.reply_id = 0

    async def _message(self, timeout: float) -> dict:
        packet = await asyncio.wait_for(self.socket.receive(), timeout)
        if packet["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(packet.get("code", 1000))
        return packet

    def _send_json(self, payload: dict) -> None:
        from_thread.run(self.socket.send_json, payload)

    def receive(self) -> str | None:
        while True:
            try:
                packet = from_thread.run(self._message, 120)
            except TimeoutError:
                return None
            if packet.get("text") == '{"type":"end"}':
                return "/종료"
            audio = packet.get("bytes")
            if audio is None:
                raise ValueError("마이크 음성 메시지가 필요해요.")
            try:
                check_wav(audio)
            except (wave.Error, ValueError, EOFError):
                self._audio("음성을 읽지 못했어요. 다시 말씀해 주시겠어요?", measure=False)
                continue
            start = perf_counter()
            text = self.stt.transcribe(audio)
            stt_ms = round((perf_counter() - start) * 1000)
            if not text:
                self._audio("잘 못 들었어요. 다시 말씀해 주시겠어요?", measure=False)
                continue
            self.stt_ms = stt_ms
            return text

    def send(self, text: str) -> None:
        self._audio(text, measure=self.stt_ms is not None)

    def _audio(self, text: str, *, measure: bool) -> None:
        self.reply_id += 1
        stt_ms, self.stt_ms = (self.stt_ms if measure else None), None
        start = perf_counter()
        wav = self.tts.synthesize(text)
        tts_ms = round((perf_counter() - start) * 1000)
        self._send_json({
            "type": "reply", "id": self.reply_id, "text": text, "closed": self.runtime.closed,
            "sttMs": stt_ms, "ttsMs": tts_ms,
        })
        from_thread.run(self.socket.send_bytes, wav)
        ack = json.loads(from_thread.run(self._message, 120).get("text") or "null")
        if not isinstance(ack, dict) or ack.get("type") != "played" or ack.get("id") != self.reply_id:
            raise ValueError("재생 확인을 받지 못했어요.")
        latency = ack.get("latencyMs")
        if stt_ms is not None and type(latency) is int and 0 <= latency <= 120_000:
            with self.runtime.sessions.begin() as db:
                db.execute(update(CallTurn).where(
                    CallTurn.call_id == self.runtime.call_id, CallTurn.seq == self.runtime.last_reply_seq,
                ).values(stt_ms=stt_ms, tts_first_audio_ms=tts_ms, response_latency_ms=latency))

    def handoff(self, event: HandoffEvent) -> None:
        self._send_json({"type": "handoff", "target": event.target})


def _run_browser(socket: WebSocket) -> None:
    sessions = sessionmaker(bind=get_engine())
    runtime = CallRuntime(sessions, Dialog(build_adapter()), f"browser-{uuid4()}", from_number="010-0000-1203")
    channel = BrowserChannel(socket, runtime)
    channel._send_json({"type": "ready", "stt": channel.stt.name})
    run_call(channel, runtime)


@router.websocket("/call/ws")
async def browser_socket(socket: WebSocket):
    if not _origin_allowed(socket):
        await socket.close(1008)
        return
    await socket.accept()
    try:
        await run_in_threadpool(_run_browser, socket)
    except WebSocketDisconnect:
        return
    except Exception:
        logger.exception("Browser call failed")
        await socket.send_json({"type": "error", "text": "음성 연결을 완료하지 못했어요. 다시 시도해 주세요."})
        await socket.close(1011)
        return
    await socket.close()
