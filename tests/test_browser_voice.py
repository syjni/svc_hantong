import io
import os
import wave
from uuid import uuid4

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db.models import Call, CallTurn, Ticket
from app.db.session import get_engine
from app.main import app
from app.voice import browser
from app.voice.speech import SAMPLE_RATE, check_wav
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


@pytest.mark.skipif("DATABASE_URL" not in os.environ, reason="requires migrated PostgreSQL")
def test_browser_channel_runs_intake_and_stores_playback_latency(monkeypatch):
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

    monkeypatch.setenv("LLM_PROVIDER", "rule")
    monkeypatch.setattr(browser, "recognizer", TestSTT)
    monkeypatch.setattr(browser, "synthesizer", TestTTS)
    identifier = uuid4()
    monkeypatch.setattr(browser, "uuid4", lambda: identifier)
    with get_engine().connect() as connection, connection.begin() as transaction:
        sessions = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        monkeypatch.setattr(browser, "sessionmaker", lambda **_: sessions)
        with TestClient(app, base_url="http://localhost:8000") as client:
            with client.websocket_connect("ws://localhost:8000/call/ws", headers={"Origin": "http://localhost:8000"}) as socket:
                assert socket.receive_json()["stt"] == "test-stt"
                for index in range(7):
                    if index:
                        socket.send_bytes(audio)
                    reply = socket.receive_json()
                    assert socket.receive_bytes() == audio
                    socket.send_json({"type": "played", "id": reply["id"], "latencyMs": 1800 + index})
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
        transaction.rollback()
