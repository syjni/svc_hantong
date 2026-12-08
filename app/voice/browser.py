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
from app.llm.contracts import DialogState
from app.voice.prepare_audio import FILLER, INVALID_AUDIO, TRY_AGAIN
from app.voice.runtime import CallRuntime, run_call
from app.voice.speech import Deepgram, PromptCache, check_wav, endpointing_ms, finalized_transcript, recognizer, sentences, synthesizer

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
        self.cached = PromptCache()
        self.endpoint_ms = endpointing_ms()
        self.stt_final_at: float | None = None
        self.reply_id = 0

    async def start(self) -> None:
        if isinstance(self.stt, Deepgram):
            await self.stt.open(self.endpoint_ms)
        logger.info("Browser STT=%s endpointing_ms=%s", self.stt.name, self.endpoint_ms)
        await self.socket.send_json({
            "type": "ready", "stt": self.stt.name, "streaming": isinstance(self.stt, Deepgram),
            "endpointMs": self.endpoint_ms,
        })

    async def close(self) -> None:
        if isinstance(self.stt, Deepgram):
            await self.stt.close()

    async def _message(self, timeout: float) -> dict:
        packet = await asyncio.wait_for(self.socket.receive(), timeout)
        if packet["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(packet.get("code", 1000))
        return packet

    def _send_json(self, payload: dict) -> None:
        from_thread.run(self.socket.send_json, payload)

    def receive(self) -> str | None:
        if isinstance(self.stt, Deepgram):
            try:
                text = from_thread.run(self._receive_stream)
            except TimeoutError:
                return None
        else:
            text = self._receive_local()
        if text is not None and text != "/종료":
            self.stt_final_at = perf_counter()
            self._send_json({"type": "heard"})
        return text

    async def _receive_stream(self) -> str:
        parts: list[str] = []
        sound = asyncio.create_task(self._message(120))
        transcript = asyncio.create_task(self.stt.event())
        deadline = asyncio.get_running_loop().time() + 120
        try:
            while True:
                timeout = deadline - asyncio.get_running_loop().time()
                done, _ = await asyncio.wait((sound, transcript), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                if not done or timeout <= 0:
                    raise TimeoutError
                if sound in done:
                    packet = sound.result()
                    command = packet.get("text")
                    if command == '{"type":"end"}':
                        return "/종료"
                    if command == '{"type":"finalize"}':
                        await self.stt.finalize()
                    else:
                        audio = packet.get("bytes")
                        if audio is None or not 0 < len(audio) <= 3200 or len(audio) % 2:
                            raise ValueError("마이크 PCM 메시지가 필요해요.")
                        await self.stt.pcm(audio)
                    sound = asyncio.create_task(self._message(120))
                if transcript in done:
                    text = finalized_transcript(parts, transcript.result())
                    if text:
                        return text
                    transcript = asyncio.create_task(self.stt.event())
        finally:
            sound.cancel()
            transcript.cancel()
            await asyncio.gather(sound, transcript, return_exceptions=True)

    def _receive_local(self) -> str | None:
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
                self._audio(INVALID_AUDIO, dialog_ms=None)
                continue
            text = self.stt.transcribe(audio)
            if not text:
                self._audio(TRY_AGAIN, dialog_ms=None)
                continue
            return text

    def send(self, text: str) -> None:
        final_at, self.stt_final_at = self.stt_final_at, None
        self._audio(text, dialog_ms=round((perf_counter() - final_at) * 1000) if final_at is not None else None)

    def _audio(self, text: str, *, dialog_ms: int | None) -> None:
        self.reply_id += 1
        parts = [(sentence, self.cached.get(sentence)) for sentence in sentences(text)]
        self._send_json({
            "type": "reply", "id": self.reply_id, "text": text, "closed": self.runtime.closed,
            "dialogMs": dialog_ms,
        })
        if (
            dialog_ms is not None and parts[0][1] is None
            and self.runtime.dialog.state not in {DialogState.SAFETY, DialogState.HANDOFF, DialogState.CLOSING}
            and (filler := self.cached.get(FILLER)) is not None
        ):
            self._chunk(filler, filler=True)
        start = perf_counter()
        first_byte_ms = None
        for sentence, cached in parts:
            audio = cached if cached is not None else self.tts.synthesize(sentence)
            if first_byte_ms is None:
                first_byte_ms = round((perf_counter() - start) * 1000)
            self._chunk(audio, filler=False)
        self._send_json({"type": "done", "id": self.reply_id, "ttsMs": first_byte_ms})
        ack = from_thread.run(self._ack)
        if not isinstance(ack, dict) or ack.get("type") != "played" or ack.get("id") != self.reply_id:
            raise ValueError("재생 확인을 받지 못했어요.")
        if dialog_ms is not None:
            with self.runtime.sessions.begin() as db:
                db.execute(update(CallTurn).where(
                    CallTurn.call_id == self.runtime.call_id, CallTurn.seq == self.runtime.last_reply_seq,
                ).values(
                    stt_ms=measured_ms(ack, "sttMs"), dialog_ms=dialog_ms, tts_first_audio_ms=first_byte_ms,
                    response_latency_ms=measured_ms(ack, "latencyMs"),
                    response_content_ms=measured_ms(ack, "contentMs"), endpointing_ms=self.endpoint_ms,
                ))

    async def _ack(self) -> dict:
        async with asyncio.timeout(120):
            while True:
                packet = await self._message(120)
                if packet.get("bytes") is None and packet.get("text") != '{"type":"finalize"}':
                    return json.loads(packet.get("text") or "null")

    def _chunk(self, wav: bytes, *, filler: bool) -> None:
        self._send_json({"type": "chunk", "id": self.reply_id, "filler": filler})
        from_thread.run(self.socket.send_bytes, wav)

    def handoff(self, event: HandoffEvent) -> None:
        self._send_json({"type": "handoff", "target": event.target})


def measured_ms(ack: dict, field: str) -> int | None:
    value = ack.get(field)
    return value if type(value) is int and 0 <= value <= 120_000 else None


def _run_browser(socket: WebSocket) -> None:
    sessions = sessionmaker(bind=get_engine())
    runtime = CallRuntime(sessions, Dialog(build_adapter()), f"browser-{uuid4()}", from_number="010-0000-1203")
    channel = BrowserChannel(socket, runtime)
    try:
        from_thread.run(channel.start)
        run_call(channel, runtime)
    finally:
        from_thread.run(channel.close)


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
