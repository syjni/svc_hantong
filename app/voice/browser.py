import asyncio
import json
import logging
import wave
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

from anyio import from_thread
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.templating import Jinja2Templates
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.actions.handoff import HandoffEvent
from app.db.access import HouseholdSession, web_engine
from app.db.models import CallTurn
from app.db.session import get_engine
from app.dialog.endpoint import hesitation_only
from app.dialog.state_machine import Dialog
from app.dialog.templates import readback_opening, ticket_serial
from app.llm.adapter import build_adapter
from app.llm.contracts import DialogState
from app.home import COOKIE, HEADERS, verified_id
from app.voice.channels import Dtmf
from app.voice.prepare_audio import FILLER, INVALID_AUDIO, LUNA_WAIT, TAKE_YOUR_TIME, TRY_AGAIN
from app.voice.runtime import CallRuntime, InputDecision, run_call
from app.voice.speech import (
    SLOW_TTS_SPEED, Deepgram, PromptCache, check_wav, endpointing_ms, finalized_transcript, join_wavs, recognizer, sentences, synthesizer,
)
from app.web_ui import SHARED_TEMPLATES, demo_complex_name, matches_public_host

DIRECTORY = Path(__file__).parent
templates = Jinja2Templates(directory=[DIRECTORY / "templates", SHARED_TEMPLATES])
router = APIRouter()
logger = logging.getLogger(__name__)
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
HESITATION_EXTRA_S = 0.65
CONTINUATION_MAX_S = 8.0


def _origin_allowed(socket: WebSocket) -> bool:
    origin_header = socket.headers.get("origin", "")
    try:
        origin = urlsplit(origin_header)
    except ValueError:
        return False
    if (
        origin.scheme not in {"http", "https"}
        or not origin.hostname
        or origin.username is not None
        or origin_header != f"{origin.scheme}://{origin.netloc}"
        or origin.netloc != socket.headers.get("host")
    ):
        return False
    return origin.hostname in LOOPBACK or (origin.scheme == "https" and matches_public_host(origin.netloc))


@router.get("/call", include_in_schema=False)
def call_page(request: Request):
    try:
        verified_id(request.cookies.get(COOKIE))
        authenticated = True
    except HTTPException:
        authenticated = False
    try:
        with Session(get_engine()) as db:
            complex_name = demo_complex_name(db)
    except (KeyError, SQLAlchemyError, RuntimeError):
        complex_name = None
    return templates.TemplateResponse(request=request, name="call.html", headers=HEADERS,
                                      context={"complex_name": complex_name, "authenticated": authenticated})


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
        self.sent_luna_wait = False
        self.readback_worker = ThreadPoolExecutor(max_workers=1)
        self.prepared_opening: tuple[str, Future[bytes]] | None = None
        self.readback_turn = False
        self.resident_text: str | None = None

    async def start(self) -> None:
        if isinstance(self.stt, Deepgram):
            await self.stt.open(self.endpoint_ms)
        hesitation_ms = round(HESITATION_EXTRA_S * 1000)
        logger.info("Browser STT=%s endpointing_ms=%s hesitation_extra_ms=%s", self.stt.name, self.endpoint_ms, hesitation_ms)
        await self.socket.send_json({
            "type": "ready", "stt": self.stt.name, "streaming": isinstance(self.stt, Deepgram),
            "endpointMs": self.endpoint_ms, "hesitationMs": hesitation_ms,
        })

    async def close(self) -> None:
        self._discard_opening()
        self.readback_worker.shutdown(wait=False, cancel_futures=True)
        if isinstance(self.stt, Deepgram):
            await self.stt.close()

    def _discard_opening(self) -> None:
        prepared, self.prepared_opening = self.prepared_opening, None
        if prepared is not None:
            prepared[1].cancel()

    def prepare_reply(self, decision: InputDecision) -> None:
        self.resident_text = decision.text if decision.text != "/종료" else None
        if decision.repeat:
            return
        self.readback_turn = decision.turn.is_readback
        dialog = self.runtime.dialog
        slots = dialog.slots
        if not (
            (self.readback_turn or dialog.state == DialogState.AS_INTAKE)
            and decision.log_state is None and decision.hazard is None
            and slots.location and slots.started_at_raw and slots.symptom
        ):
            self._discard_opening()
            return
        opening = readback_opening(slots.location, slots.started_at_raw, slots.symptom)
        if self.prepared_opening is not None and self.prepared_opening[0] == opening:
            return
        self._discard_opening()
        if self.cached.get(opening) is None:
            self.prepared_opening = opening, self.readback_worker.submit(self.tts.synthesize, opening)

    def _readback_opening_audio(self, sentence: str, cached: bytes | None) -> bytes:
        prepared, self.prepared_opening = self.prepared_opening, None
        if prepared is not None:
            if prepared[0] == sentence:
                return prepared[1].result()
            prepared[1].cancel()
        return cached if cached is not None else self.tts.synthesize(sentence)

    async def _message(self, timeout: float) -> dict:
        packet = await asyncio.wait_for(self.socket.receive(), timeout)
        if packet["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(packet.get("code", 1000))
        return packet

    def _send_json(self, payload: dict) -> None:
        from_thread.run(self.socket.send_json, payload)

    def receive(self) -> str | Dtmf | None:
        while True:
            if isinstance(self.stt, Deepgram):
                try:
                    text = from_thread.run(self._receive_stream)
                except TimeoutError:
                    return None
            else:
                text = self._receive_local()
            if text != "":
                break
            self._audio(TAKE_YOUR_TIME, dialog_ms=None)
        if isinstance(text, str) and text != "/종료":
            self.stt_final_at = perf_counter()
            self._send_json({"type": "heard"})
        return text

    async def _receive_stream(self) -> str | Dtmf:
        parts: list[str] = []
        pending = ""
        resumed = False
        clock = asyncio.get_running_loop().time
        sound = asyncio.create_task(self._message(120))
        transcript = asyncio.create_task(self.stt.event())
        deadline = clock() + 120
        try:
            while True:
                timeout = max(0, deadline - clock())
                done, _ = await asyncio.wait((sound, transcript), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                if not done or (timeout == 0 and transcript not in done):
                    if pending:
                        return _complete(pending, " ".join(parts))
                    raise TimeoutError
                if sound in done:
                    packet = sound.result()
                    command = _command(packet)
                    if command.get("type") == "end":
                        return "/종료"
                    if command.get("type") == "dtmf":
                        if event := self._dtmf(command):
                            return event
                    elif command.get("type") == "finalize":
                        if not pending or resumed:
                            await self.stt.finalize()
                    else:
                        audio = packet.get("bytes")
                        if audio is None or not 0 < len(audio) <= 3200 or len(audio) % 2:
                            raise ValueError("마이크 PCM 메시지가 필요해요.")
                        await self.stt.pcm(audio)
                    sound = asyncio.create_task(self._message(120))
                if transcript in done:
                    event = transcript.result()
                    tail = finalized_transcript(parts, event)
                    if tail and pending:
                        return _complete(pending, tail)
                    if tail:
                        if not self.runtime.should_wait_for_speech(tail):
                            return tail
                        pending = tail
                        parts.clear()
                        deadline = clock() + HESITATION_EXTRA_S
                    elif pending and not resumed and _speech_resumed(event):
                        resumed = True
                        deadline = clock() + CONTINUATION_MAX_S
                    transcript = asyncio.create_task(self.stt.event())
        finally:
            sound.cancel()
            transcript.cancel()
            await asyncio.gather(sound, transcript, return_exceptions=True)

    def _dtmf(self, command: dict) -> Dtmf | None:
        digit = command.get("digit")
        if self.runtime.can_receive_dtmf and digit in ("1", "2"):
            return Dtmf(digit)
        return None

    def _receive_local(self) -> str | Dtmf | None:
        pending = ""
        resumed = False
        deadline = perf_counter() + 120
        while True:
            try:
                packet = from_thread.run(self._message, max(0, deadline - perf_counter()))
            except TimeoutError:
                return _complete(pending, "") if pending else None
            command = _command(packet)
            if command.get("type") == "end":
                return "/종료"
            if command.get("type") == "dtmf":
                if event := self._dtmf(command):
                    return event
                continue
            if command.get("type") == "speech" and pending:
                if not resumed:
                    resumed = True
                    deadline = perf_counter() + CONTINUATION_MAX_S
                continue
            audio = packet.get("bytes")
            if audio is None:
                raise ValueError("마이크 음성 메시지가 필요해요.")
            try:
                check_wav(audio)
            except (wave.Error, ValueError, EOFError):
                self._audio(INVALID_AUDIO, dialog_ms=None)
                continue
            text = self.stt.transcribe(audio)
            if pending:
                return _complete(pending, text)
            if not text:
                self._audio(TRY_AGAIN, dialog_ms=None)
                continue
            if not self.runtime.should_wait_for_speech(text):
                return text
            pending = text
            self._send_json({"type": "continueListening"})
            deadline = perf_counter() + HESITATION_EXTRA_S

    def send(self, text: str, *, slow: bool = False) -> None:
        final_at, self.stt_final_at = self.stt_final_at, None
        presentation = {}
        if (event := self.runtime.pending_handoff) is not None and event.hazard_type is not None:
            presentation["urgent"] = True
        if self.runtime.receipt is not None:
            ticket_no, status = self.runtime.receipt
            presentation["receipt"] = {"number": ticket_serial(ticket_no) or ticket_no, "smsStatus": status}
        self._audio(
            text, dialog_ms=round((perf_counter() - final_at) * 1000) if final_at is not None else None,
            slow=slow, presentation=presentation,
        )

    def play_luna_wait(self) -> None:
        if self.stt_final_at is None or self.sent_luna_wait:
            return
        if (audio := self.cached.get(LUNA_WAIT)) is not None:
            self.sent_luna_wait = True
            reply_id = self.reply_id + 1
            self._send_json({"type": "waiting", "id": reply_id})
            self._chunk(audio, filler=True, filler_text=LUNA_WAIT, reply_id=reply_id)

    def _audio(self, text: str, *, dialog_ms: int | None, slow: bool = False, presentation: dict | None = None) -> None:
        self.reply_id += 1
        sent_wait, self.sent_luna_wait = self.sent_luna_wait, False
        resident_text, self.resident_text = self.resident_text, None
        parts = [(sentence, None if slow else self.cached.get(sentence)) for sentence in sentences(text)]
        self._send_json({
            "type": "reply", "id": self.reply_id, "text": text, "closed": self.runtime.closed,
            "residentText": resident_text,
            "dialogMs": dialog_ms,
            "keypad": self.runtime.can_receive_dtmf,
            "llmCalled": self.runtime.dialog.llm_called if dialog_ms is not None else None,
            **(presentation or {}),
        })
        # Only the acknowledgement reader receives from the socket during playback.
        # Input for the next turn stays behind its interrupt/played message.
        playback_finished = Event()
        acknowledgement = from_thread.run_sync(self._start_ack, playback_finished)
        readback, self.readback_turn = self.readback_turn, False
        try:
            if (
                not slow and not sent_wait and not readback and dialog_ms is not None and parts[0][1] is None
                and self.runtime.dialog.state not in {DialogState.SAFETY, DialogState.HANDOFF, DialogState.CLOSING}
                and (filler := self.cached.get(FILLER)) is not None
            ):
                self._chunk(filler, filler=True, acknowledgement=acknowledgement)
            start = perf_counter()
            first_byte_ms = None
            for index, (sentence, cached) in enumerate(parts):
                if playback_finished.is_set():
                    break
                offset = None
                if index == 0 and readback:
                    audio = self._readback_opening_audio(sentence, cached)
                    filler = None if sent_wait else self.cached.get(FILLER)
                    if filler is not None:
                        audio, offset = join_wavs(filler, audio)
                elif slow:
                    audio = self.tts.synthesize(sentence, speed=SLOW_TTS_SPEED)
                else:
                    audio = cached if cached is not None else self.tts.synthesize(sentence)
                ready_ms = round((perf_counter() - start) * 1000)
                if not self._chunk(audio, filler=False, content_offset=offset, acknowledgement=acknowledgement):
                    break
                if first_byte_ms is None:
                    first_byte_ms = ready_ms
            ack = from_thread.run(self._complete_playback, acknowledgement, first_byte_ms)
        finally:
            from_thread.run(self._close_ack, acknowledgement)
        if ack.get("type") not in {"played", "interrupt"} or ack.get("id") != self.reply_id:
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

    def _start_ack(self, playback_finished: Event) -> asyncio.Task:
        acknowledgement = asyncio.create_task(self._ack())
        acknowledgement.add_done_callback(lambda _: playback_finished.set())
        return acknowledgement

    async def _complete_playback(self, acknowledgement: asyncio.Task, first_byte_ms: int | None) -> dict:
        if acknowledgement.done():
            acknowledgement.result()
        await self.socket.send_json({"type": "done", "id": self.reply_id, "ttsMs": first_byte_ms})
        return await acknowledgement

    @staticmethod
    async def _close_ack(acknowledgement: asyncio.Task) -> None:
        acknowledgement.cancel()
        await asyncio.gather(acknowledgement, return_exceptions=True)

    async def _ack(self) -> dict:
        async with asyncio.timeout(120):
            while True:
                packet = await self._message(120)
                if packet.get("bytes") is None:
                    command = _command(packet)
                    if command.get("type") not in {"finalize", "dtmf"}:
                        return command

    def _chunk(
        self, wav: bytes, *, filler: bool, content_offset: float | None = None,
        filler_text: str | None = None, reply_id: int | None = None, acknowledgement: asyncio.Task | None = None,
    ) -> bool:
        message = {
            "type": "chunk", "id": reply_id if reply_id is not None else self.reply_id, "filler": filler,
            "contentOffset": content_offset, "fillerText": filler_text,
        }
        return from_thread.run(self._send_chunk, message, wav, acknowledgement)

    async def _send_chunk(self, message: dict, wav: bytes, acknowledgement: asyncio.Task | None) -> bool:
        if acknowledgement is not None and acknowledgement.done():
            return False
        await self.socket.send_json(message)
        await self.socket.send_bytes(wav)
        return True

    def handoff(self, event: HandoffEvent) -> None:
        self._send_json({"type": "handoff", "target": event.target})


def _command(packet: dict) -> dict:
    value = json.loads(packet.get("text") or "null")
    return value if isinstance(value, dict) else {}


def _speech_resumed(event: dict) -> bool:
    if event.get("type") == "SpeechStarted":
        return True
    if event.get("type") == "Results":
        alternatives = event.get("channel", {}).get("alternatives", [])
        return bool(alternatives and alternatives[0].get("transcript", "").strip())
    return False


def _complete(first: str, tail: str) -> str:
    text = f"{first} {tail}".strip()
    return "" if hesitation_only(text) else text


def measured_ms(ack: dict, field: str) -> int | None:
    value = ack.get(field)
    return value if type(value) is int and 0 <= value <= 120_000 else None


def _run_browser(socket: WebSocket, household_id: int) -> None:
    sessions = sessionmaker(bind=web_engine("ht_voice"), class_=HouseholdSession,
                            info={"household_id": household_id})
    runtime = CallRuntime(sessions, Dialog(build_adapter()), f"browser-{uuid4()}", household_id=household_id)
    channel = BrowserChannel(socket, runtime)
    runtime.dialog.on_llm_start = channel.play_luna_wait
    try:
        from_thread.run(channel.start)
        run_call(channel, runtime, on_decision=channel.prepare_reply)
    finally:
        from_thread.run(channel.close)


@router.websocket("/call/ws")
async def browser_socket(socket: WebSocket):
    if not _origin_allowed(socket):
        await socket.close(1008)
        return
    try:
        household_id = verified_id(socket.cookies.get(COOKIE))
    except HTTPException:
        await socket.close(1008)
        return
    await socket.accept()
    try:
        await run_in_threadpool(_run_browser, socket, household_id)
    except WebSocketDisconnect:
        return
    except Exception:
        logger.exception("Browser call failed")
        await socket.send_json({"type": "error", "text": "음성 연결을 완료하지 못했어요. 다시 시도해 주세요."})
        await socket.close(1011)
        return
    await socket.close()
