import asyncio
import io
import os
import wave
from threading import Event
from time import sleep
from uuid import uuid4
from urllib.parse import parse_qs

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db.models import Call, CallTurn, Complex, Household, Ticket
from app.home import COOKIE, signer
from app.db.session import get_engine
from app.dialog.endpoint import unfinished_utterance
from app.dialog.slots import Slots
from app.llm.contracts import IntentOutput
from app.main import app
from app.voice import browser
from app.voice.speech import Deepgram, SAMPLE_RATE, check_wav, finalized_transcript, join_wavs
from app.voice.text_simulator import DEMO_UTTERANCES


def authenticated_headers(sessions, monkeypatch):
    monkeypatch.setenv("HOME_LINK_SECRET", uuid4().hex)
    monkeypatch.setattr(browser, "web_engine", lambda role: get_engine())
    with sessions.begin() as db:
        site = Complex(name="통화 테스트", office_phone="02-0000-0000")
        db.add(site)
        db.flush()
        home = Household(complex_id=site.id, building="101", unit="1203", mobile_phone="010-0000-1203")
        db.add(home)
        db.flush()
        return {"Origin": "http://localhost:8000", "Cookie": f"{COOKIE}={signer().dumps(home.id)}"}


def wav_bytes(sample_rate: int = SAMPLE_RATE, *, sample: bytes = bytes(2)) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        stream.writeframes(sample * 1600)
    return output.getvalue()


def test_browser_call_page_and_origin_boundary():
    with TestClient(app, base_url="http://localhost:8000") as client:
        call_page = client.get("/call").text
        assert "전화 걸기" in call_page
        assert 'data-digit="1"' in call_page and 'data-digit="2"' in call_page
        assert 'src="/call/static/call.js"' in call_page
        assert client.get("/call/static/microphone.js").status_code == 200
        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect("ws://localhost:8000/call/ws", headers={"Origin": "https://example.com"}):
                pass
        assert rejected.value.code == 1008


def test_browser_call_allows_only_configured_https_origin(monkeypatch):
    monkeypatch.setenv("HOME_LINK_SECRET", uuid4().hex)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    monkeypatch.setattr(browser, "_run_browser", lambda socket, household_id: None)
    public_origin = "https://hantong.example.com"
    public_socket = "wss://hantong.example.com/call/ws"
    local_origin = "http://localhost:8000"
    local_socket = "ws://localhost:8000/call/ws"
    cookie = f"{COOKIE}={signer().dumps(1)}"
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect(public_socket, headers={"Origin": public_origin, "Cookie": cookie}):
                pass
        assert rejected.value.code == 1008

        monkeypatch.setenv("PUBLIC_BASE_URL", public_origin + "/")
        for url, origin in ((public_socket, public_origin), (local_socket, local_origin)):
            with client.websocket_connect(url, headers={"Origin": origin, "Cookie": cookie}):
                pass

        for url, origin in (
            (public_socket, "http://hantong.example.com"),
            (public_socket, "https://other.example.com"),
            (public_socket, "https://["),
            ("wss://other.example.com/call/ws", "https://other.example.com"),
            (local_socket, public_origin),
        ):
            with pytest.raises(WebSocketDisconnect) as rejected:
                with client.websocket_connect(url, headers={"Origin": origin, "Cookie": cookie}):
                    pass
            assert rejected.value.code == 1008

        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect(public_socket, headers={"Origin": public_origin}):
                pass
        assert rejected.value.code == 1008


def test_wav_checks_format_before_sending_to_stt():
    check_wav(wav_bytes())
    with pytest.raises(ValueError):
        check_wav(wav_bytes(8000))


@pytest.mark.parametrize(("spoken", "unfinished"), [
    ("어… 그…", True), ("욕실인데", True), ("욕실 말고...", True),
    ("물이 새요", False), ("네, 맞아요.", False), ("공지 있습니까?", False),
])
def test_incomplete_korean_endings(spoken, unfinished):
    assert unfinished_utterance(spoken) is unfinished


@pytest.mark.parametrize("spoken", ["물이 새요", "물 새요"])
def test_short_leak_is_boosted_and_waits_for_stream_final(spoken):
    options = parse_qs(Deepgram("unused").query(900))
    assert options["model"] == ["nova-3"] and options["endpointing"] == ["900"]
    assert options["language_hint"] == ["ko"] and spoken in options["keyterm"]
    assert {"물이 새요", "누수", "욕실", "주방", "베란다", "천장", "가스", "콘센트", "헬스장"} <= set(options["keyterm"])

    parts = []
    result = {"type": "Results", "channel": {"alternatives": [{"transcript": spoken}]}}
    assert finalized_transcript(parts, {**result, "is_final": False}) is None
    assert finalized_transcript(parts, {**result, "is_final": True, "speech_final": False}) is None
    end = {"type": "Results", "is_final": True, "speech_final": True, "channel": {"alternatives": []}}
    assert finalized_transcript(parts, end) == spoken
    assert finalized_transcript([], {**result, "is_final": False, "speech_final": True}) == spoken
    assert finalized_transcript([], {**result, "is_final": True, "from_finalize": True}) == spoken


@pytest.mark.skipif("DATABASE_URL" not in os.environ, reason="requires migrated PostgreSQL")
@pytest.mark.parametrize("streaming", [False, True])
def test_browser_channel_runs_intake_and_stores_playback_latency(monkeypatch, streaming):
    audio = wav_bytes()
    original_opening = wav_bytes(sample=b"\x01\x00")
    changed_opening = wav_bytes(sample=b"\x02\x00")
    original_started = Event()
    opening_calls = []
    script = iter((*DEMO_UTTERANCES, "없습니다."))

    class TestSTT:
        name = "test-stt"

        def transcribe(self, wave_payload):
            assert wave_payload == audio
            return next(script)

    class TestTTS:
        def synthesize(self, text):
            assert text
            if text.startswith("욕실에서 어제부터"):
                opening_calls.append(text)
                original_started.set()
                return original_opening
            if text.startswith("주방에서 어제부터"):
                opening_calls.append(text)
                return changed_opening
            return audio

    class TestNova3(Deepgram):
        async def open(self, silence_ms):
            assert silence_ms == 900
            self.events = asyncio.Queue()

        async def pcm(self, payload):
            assert payload == bytes(640)
            self.events.put_nowait({
                "type": "Results", "is_final": True, "speech_final": True,
                "channel": {"alternatives": [{"transcript": next(script)}]},
            })

        async def event(self):
            return await self.events.get()

    class TestCache:
        def get(self, sentence):
            return audio if sentence in {"확인할게요.", "가까이에 전등이나 콘센트가 있나요?"} else None

    monkeypatch.setenv("LLM_PROVIDER", "rule")
    monkeypatch.setenv("BROWSER_ENDPOINTING_MS", "900")
    monkeypatch.setattr(browser, "recognizer", (lambda: TestNova3("unused")) if streaming else TestSTT)
    monkeypatch.setattr(browser, "synthesizer", TestTTS)
    monkeypatch.setattr(browser, "PromptCache", TestCache)
    identifier = uuid4()
    monkeypatch.setattr(browser, "uuid4", lambda: identifier)
    with get_engine().connect() as connection, connection.begin() as transaction:
        sessions = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        monkeypatch.setattr(browser, "sessionmaker", lambda **_: sessions)
        with TestClient(app, base_url="http://localhost:8000") as client:
            with client.websocket_connect("ws://localhost:8000/call/ws", headers=authenticated_headers(sessions, monkeypatch)) as socket:
                ready = socket.receive_json()
                assert ready["streaming"] is streaming and ready["endpointMs"] == 900
                for index in range(7):
                    if index:
                        socket.send_bytes(bytes(640) if streaming else audio)
                        assert socket.receive_json()["type"] == "heard"
                    reply = socket.receive_json()
                    assert reply["type"] == "reply"
                    assert reply["residentText"] == ((*DEMO_UTTERANCES, "없습니다.")[index - 1] if index else None)
                    assert reply["llmCalled"] is (False if index else None)
                    segments = []
                    while (packet := socket.receive_json())["type"] == "chunk":
                        wav = socket.receive_bytes()
                        if index in {3, 4} and not segments:
                            expected = changed_opening if index == 4 else original_opening
                            assert (wav, packet["contentOffset"]) == join_wavs(audio, expected)
                        else:
                            assert wav == audio
                        segments.append(packet["filler"])
                    assert segments and packet["type"] == "done"
                    if index == 2:
                        assert segments == [False] and packet["ttsMs"] < 10
                        assert original_started.wait(timeout=1)
                    if index in {3, 4}:
                        assert segments == [False, False, False, False] and reply["keypad"]
                    socket.send_json({
                        "type": "played", "id": reply["id"], "latencyMs": 1800 + index,
                        "sttMs": 950, "contentMs": 1900 + index,
                    })
                assert reply["closed"] and "편안한 하루" in reply["text"]
                assert socket.receive()["type"] == "websocket.close"
                assert [text.split("에서", 1)[0] for text in opening_calls] == ["욕실", "주방"]
        with sessions() as db:
            call_id = db.scalar(select(Call.id).where(Call.provider_call_id == f"browser-{identifier}"))
            ticket = db.scalar(select(Ticket).where(Ticket.call_id == call_id))
            latencies = db.scalars(select(CallTurn.response_latency_ms).where(
                CallTurn.call_id == call_id, CallTurn.response_latency_ms.is_not(None),
            ).order_by(CallTurn.seq)).all()
            assert ticket.status == "RECEIVED" and ticket.location == "주방"
            assert latencies == list(range(1801, 1807))
            timings = db.scalars(select(CallTurn).where(CallTurn.call_id == call_id, CallTurn.dialog_ms.is_not(None))).all()
            assert all(item.stt_ms == 950 and item.response_content_ms > item.response_latency_ms for item in timings)
        transaction.rollback()


@pytest.mark.skipif("DATABASE_URL" not in os.environ, reason="requires migrated PostgreSQL")
@pytest.mark.parametrize("streaming", [False, True])
def test_interruption_preserves_reply_and_next_utterance_during_synthesis(monkeypatch, streaming):
    audio = wav_bytes()
    lines = ("물이 새요.", "욕실 천장에서 어제부터 가끔 한 방울씩 떨어져요.")
    speech = iter(lines)
    interrupted = [Event(), Event()]
    synthesis_started = [Event(), Event()]

    class TestWhisper:
        name = "test-whisper"

        def transcribe(self, payload):
            assert payload == audio
            return next(speech)

    class TestNova3(Deepgram):
        async def open(self, _):
            self.events = asyncio.Queue()

        async def pcm(self, payload):
            assert payload == bytes(640)
            self.events.put_nowait({
                "type": "Results", "is_final": True, "speech_final": True,
                "channel": {"alternatives": [{"transcript": next(speech)}]},
            })

        async def event(self):
            return await self.events.get()

    class TestTTS:
        count = 0

        def synthesize(self, _):
            index = self.count
            self.count += 1
            if index < len(interrupted):
                synthesis_started[index].set()
                assert interrupted[index].wait(timeout=5)
            return audio

    class TestCache:
        def get(self, _):
            return None

    read_ack = browser.BrowserChannel._ack

    async def observe_ack(channel):
        ack = await read_ack(channel)
        if ack.get("type") == "interrupt":
            interrupted[ack["id"] - 1].set()
        return ack

    monkeypatch.setenv("LLM_PROVIDER", "rule")
    monkeypatch.setattr(browser, "recognizer", (lambda: TestNova3("unused")) if streaming else TestWhisper)
    monkeypatch.setattr(browser, "synthesizer", TestTTS)
    monkeypatch.setattr(browser, "PromptCache", TestCache)
    monkeypatch.setattr(browser.BrowserChannel, "_ack", observe_ack)
    with get_engine().connect() as connection, connection.begin() as transaction:
        sessions = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        monkeypatch.setattr(browser, "sessionmaker", lambda **_: sessions)
        with TestClient(app, base_url="http://localhost:8000") as client:
            with client.websocket_connect("ws://localhost:8000/call/ws", headers=authenticated_headers(sessions, monkeypatch)) as socket:
                assert socket.receive_json()["streaming"] is streaming
                reply = socket.receive_json()
                assert "대화가 기록됩니다" in reply["text"]
                for index, line in enumerate(lines):
                    assert reply["type"] == "reply" and synthesis_started[index].wait(timeout=5)
                    socket.send_json({"type": "interrupt", "id": reply["id"]})
                    socket.send_bytes(bytes(640) if streaming else audio)
                    assert socket.receive_json() == {"type": "done", "id": reply["id"], "ttsMs": None}
                    assert socket.receive_json()["type"] == "heard"
                    reply = socket.receive_json()
                    assert reply["residentText"] == line
                assert "전등이나 콘센트" in reply["text"]
                while socket.receive_json()["type"] == "chunk":
                    socket.receive_bytes()
                socket.send_json({"type": "played", "id": reply["id"]})
        transaction.rollback()


@pytest.mark.skipif("DATABASE_URL" not in os.environ, reason="requires migrated PostgreSQL")
def test_browser_streams_cached_wait_while_luna_is_still_running(monkeypatch):
    audio = wav_bytes()
    wait_audio = wav_bytes(sample=b"\x00\x01")
    release_model = Event()
    speech = iter(("문제가 있는 것 같아요.", "계좌번호는 111-222-333333이에요."))

    class TestSTT:
        name = "test-stt"

        def transcribe(self, _):
            return next(speech)

    class TestTTS:
        def synthesize(self, sentence):
            assert sentence != "잠깐만요."
            return audio

    class TestCache:
        def get(self, sentence):
            return wait_audio if sentence == "잠깐만요." else None

    class SlowModel:
        uses_llm = True

        def interpret(self, *_):
            assert release_model.wait(timeout=5)
            return IntentOutput(intent="as_report", slots=Slots(), unclear=True).model_dump_json()

    monkeypatch.setattr(browser, "recognizer", TestSTT)
    monkeypatch.setattr(browser, "synthesizer", TestTTS)
    monkeypatch.setattr(browser, "PromptCache", TestCache)
    monkeypatch.setattr(browser, "build_adapter", SlowModel)
    with get_engine().connect() as connection, connection.begin() as transaction:
        sessions = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        monkeypatch.setattr(browser, "sessionmaker", lambda **_: sessions)
        with TestClient(app, base_url="http://localhost:8000") as client:
            with client.websocket_connect("ws://localhost:8000/call/ws", headers=authenticated_headers(sessions, monkeypatch)) as socket:
                assert socket.receive_json()["type"] == "ready"
                greeting = socket.receive_json()
                while socket.receive_json()["type"] == "chunk":
                    socket.receive_bytes()
                socket.send_json({"type": "played", "id": greeting["id"]})
                socket.send_bytes(audio)
                assert socket.receive_json()["type"] == "heard"
                waiting = socket.receive_json()
                assert waiting["type"] == "waiting"
                chunk = socket.receive_json()
                assert chunk["id"] == waiting["id"] and chunk["filler"] and chunk["fillerText"] == "잠깐만요."
                assert socket.receive_bytes() == wait_audio
                release_model.set()
                reply = socket.receive_json()
                assert reply["type"] == "reply" and reply["id"] == waiting["id"] and reply["llmCalled"]
                assert socket.receive_json()["filler"] is False
                assert socket.receive_bytes() == audio
                assert socket.receive_json()["type"] == "done"
                socket.send_json({"type": "played", "id": reply["id"]})
                socket.send_bytes(audio)
                assert socket.receive_json()["type"] == "heard"
                masked = socket.receive_json()
                assert masked["type"] == "reply"
                assert "[숫자 가림]" in masked["residentText"] and "111-222-333333" not in masked["residentText"]
                while socket.receive_json()["type"] == "chunk":
                    socket.receive_bytes()
                socket.send_json({"type": "played", "id": masked["id"]})
        transaction.rollback()


@pytest.mark.skipif("DATABASE_URL" not in os.environ, reason="requires migrated PostgreSQL")
@pytest.mark.parametrize("streaming", [False, True])
def test_browser_waits_for_hesitation_and_accepts_keypad_correction(monkeypatch, streaming):
    audio = wav_bytes()
    script = iter((
        "어…", "어… 그…", "물이 새요.", "욕실에서 어제부터 가끔 한 방울씩 떨어져요.",
        "전등이나 콘센트는 없어요.", "욕실 말고 주방이에요.",
    ))

    class TestWhisper:
        name = "test-whisper"

        def transcribe(self, _):
            return next(script)

    class TestNova3(Deepgram):
        async def open(self, silence_ms):
            assert silence_ms == 900
            self.events = asyncio.Queue()

        async def pcm(self, payload):
            if payload[0] == 1:
                self.events.put_nowait({"type": "SpeechStarted"})
                return
            self.events.put_nowait({
                "type": "Results", "is_final": True, "speech_final": True,
                "channel": {"alternatives": [{"transcript": next(script)}]},
            })

        async def event(self):
            return await self.events.get()

    class TestTTS:
        def synthesize(self, _, *, speed=0.90):
            return audio

    class TestCache:
        def get(self, _):
            return None

    monkeypatch.setenv("LLM_PROVIDER", "rule")
    monkeypatch.setenv("SMS_PROVIDER", "mock")
    monkeypatch.setenv("BROWSER_ENDPOINTING_MS", "900")
    monkeypatch.setattr(browser, "recognizer", (lambda: TestNova3("unused")) if streaming else TestWhisper)
    monkeypatch.setattr(browser, "synthesizer", TestTTS)
    monkeypatch.setattr(browser, "PromptCache", TestCache)
    identifier = uuid4()
    monkeypatch.setattr(browser, "uuid4", lambda: identifier)
    with get_engine().connect() as connection, connection.begin() as transaction:
        sessions = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        monkeypatch.setattr(browser, "sessionmaker", lambda **_: sessions)
        with TestClient(app, base_url="http://localhost:8000") as client:
            with client.websocket_connect("ws://localhost:8000/call/ws", headers=authenticated_headers(sessions, monkeypatch)) as socket:
                ready = socket.receive_json()
                assert ready["endpointMs"] == 900 and ready["hesitationMs"] == 650

                def reply(*, spoken=False):
                    if spoken:
                        assert socket.receive_json()["type"] == "heard"
                    message = socket.receive_json()
                    assert message["type"] == "reply"
                    while socket.receive_json()["type"] == "chunk":
                        socket.receive_bytes()
                    socket.send_json({"type": "played", "id": message["id"]})
                    return message

                def speak():
                    socket.send_bytes(bytes(640) if streaming else audio)

                assert not reply()["keypad"]
                socket.send_json({"type": "dtmf", "digit": "1"})  # Ignored outside readback.
                speak()
                if not streaming:
                    assert socket.receive_json()["type"] == "continueListening"
                pause = reply()
                assert pause["text"] == "네, 천천히 말씀하세요."
                print(f"{ready['stt']}: 어… → [발화가 이어지지 않음]\n한통: {pause['text']}")
                speak()
                if not streaming:
                    assert socket.receive_json()["type"] == "continueListening"
                sleep(0.2)
                if streaming:
                    socket.send_bytes(bytes([1]) * 640)
                else:
                    socket.send_json({"type": "speech"})
                sleep(0.5)
                speak()
                first = reply(spoken=True)
                assert first["text"].startswith("물이 어디에서 새나요?")
                print(f"{ready['stt']}: 어… 그… → [말 끝 감지 200ms 뒤에 이어 말하기] → 물이 새요.\n한통: {first['text']}")
                speak()
                assert not reply(spoken=True)["keypad"]
                speak()
                assert reply(spoken=True)["keypad"]
                socket.send_json({"type": "dtmf", "digit": "2"})
                correction = reply()
                assert not correction["keypad"] and correction["text"] == "어느 부분을 고칠까요?"
                socket.send_json({"type": "dtmf", "digit": "1"})  # A fresh readback must happen first.
                speak()
                assert reply(spoken=True)["keypad"]
                socket.send_json({"type": "dtmf", "digit": "1"})
                assert reply()["text"].startswith("접수됐어요.")
                socket.send_json({"type": "end"})
                goodbye = reply()
                assert goodbye["closed"] and "편안한 하루 보내세요." in goodbye["text"]
                assert socket.receive()["type"] == "websocket.close"
        with sessions() as db:
            call_id = db.scalar(select(Call.id).where(Call.provider_call_id == f"browser-{identifier}"))
            turns = db.scalars(select(CallTurn.text).where(
                CallTurn.call_id == call_id, CallTurn.speaker == "resident",
            ).order_by(CallTurn.seq)).all()
            ticket = db.scalar(select(Ticket).where(Ticket.call_id == call_id))
            assert turns[0] == "어... 그... 물이 새요."
            assert len([turn for turn in turns if turn.startswith("어...")]) == 1
            assert turns.count("버튼 1") == turns.count("버튼 2") == 1
            assert ticket.location == "주방" and ticket.status == "RECEIVED"
        transaction.rollback()
