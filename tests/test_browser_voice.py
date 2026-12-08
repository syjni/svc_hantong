import asyncio
import io
import os
import wave
from uuid import uuid4
from urllib.parse import parse_qs

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db.models import Call, CallTurn, Ticket
from app.db.session import get_engine
from app.main import app
from app.voice import browser
from app.voice.speech import Deepgram, SAMPLE_RATE, check_wav, finalized_transcript
from app.voice.text_simulator import DEMO_UTTERANCES


def wav_bytes(sample_rate: int = SAMPLE_RATE) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        stream.writeframes(bytes(3200))
    return output.getvalue()


def test_browser_call_page_and_origin_boundary():
    with TestClient(app, base_url="http://localhost:8000") as client:
        assert "전화 걸기" in client.get("/call").text
        assert client.get("/call/static/microphone.js").status_code == 200
        with pytest.raises(WebSocketDisconnect) as rejected:
            with client.websocket_connect("ws://localhost:8000/call/ws", headers={"Origin": "https://example.com"}):
                pass
        assert rejected.value.code == 1008


def test_wav_checks_format_before_sending_to_stt():
    check_wav(wav_bytes())
    with pytest.raises(ValueError):
        check_wav(wav_bytes(8000))


@pytest.mark.parametrize("spoken", ["물이 새요", "물 새요"])
def test_short_leak_is_boosted_and_waits_for_stream_final(spoken):
    options = parse_qs(Deepgram("unused").query(900))
    assert options["model"] == ["nova-3"] and options["endpointing"] == ["900"]
    assert options["language_hint"] == ["ko"] and spoken in options["keyterm"]
    assert {"누수", "욕실", "주방", "베란다", "가스", "콘센트"} <= set(options["keyterm"])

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
    script = iter((*DEMO_UTTERANCES, "이만 끊을게요."))

    class TestSTT:
        name = "test-stt"

        def transcribe(self, wave_payload):
            assert wave_payload == audio
            return next(script)

    class TestTTS:
        def synthesize(self, text):
            assert text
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
            with client.websocket_connect("ws://localhost:8000/call/ws", headers={"Origin": "http://localhost:8000"}) as socket:
                ready = socket.receive_json()
                assert ready["streaming"] is streaming and ready["endpointMs"] == 900
                for index in range(7):
                    if index:
                        socket.send_bytes(bytes(640) if streaming else audio)
                        assert socket.receive_json()["type"] == "heard"
                    reply = socket.receive_json()
                    assert reply["type"] == "reply"
                    segments = []
                    while (packet := socket.receive_json())["type"] == "chunk":
                        assert socket.receive_bytes() == audio
                        segments.append(packet["filler"])
                    assert segments and packet["type"] == "done"
                    if index == 2:
                        assert segments == [False] and packet["ttsMs"] < 10
                    if index in {3, 4}:
                        assert segments[0] is True and segments[1:] == [False, False, False]
                    socket.send_json({
                        "type": "played", "id": reply["id"], "latencyMs": 1800 + index,
                        "sttMs": 950, "contentMs": 1900 + index,
                    })
                assert reply["closed"] and "편안한 하루" in reply["text"]
                assert socket.receive()["type"] == "websocket.close"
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
