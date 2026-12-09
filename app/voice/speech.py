import io
import asyncio
import json
import os
import re
import wave
from functools import cache
from hashlib import sha256
from pathlib import Path
from threading import Lock
from urllib.parse import urlencode

from websockets.asyncio.client import connect

SAMPLE_RATE = 16_000
MAX_SECONDS = 20
MAX_WAV_BYTES = 2 * SAMPLE_RATE * MAX_SECONDS + 44
KEYTERMS = (
    "물이 새요", "물 새요", "누수", "욕실", "주방", "베란다", "천장", "가스", "콘센트", "전등",
    "가스 냄새", "물이 닿아요", "물이 안 닿아요", "분전반", "차단기",
    "도어락", "배수구", "층간소음", "수리 접수", "헬스장",
)
SLOW_TTS_SPEED = 0.75


def endpointing_ms() -> int:
    value = int(os.getenv("BROWSER_ENDPOINTING_MS", "900"))
    if not 300 <= value <= 2500:
        raise ValueError("BROWSER_ENDPOINTING_MS는 300~2500 사이여야 해요.")
    return value


def sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.!?。？！])\s+", text.strip())


def join_wavs(prefix: bytes, content: bytes) -> tuple[bytes, float]:
    output = io.BytesIO()
    with wave.open(io.BytesIO(prefix)) as first, wave.open(io.BytesIO(content)) as rest:
        if first.getparams()[:3] != rest.getparams()[:3]:
            raise ValueError("음성 합성 형식이 일치하지 않아요.")
        frames = first.getnframes()
        offset = frames / first.getframerate()
        with wave.open(output, "wb") as combined:
            combined.setparams(first.getparams())
            combined.writeframes(first.readframes(frames) + rest.readframes(rest.getnframes()))
    return output.getvalue(), offset


def check_wav(audio: bytes) -> None:
    if len(audio) > MAX_WAV_BYTES:
        raise ValueError("음성이 너무 길어요.")
    with wave.open(io.BytesIO(audio)) as stream:
        if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != (1, 2, SAMPLE_RATE):
            raise ValueError("지원하는 마이크 형식이 아니에요.")
        frames = stream.getnframes()
        if not 0 < frames <= SAMPLE_RATE * MAX_SECONDS or len(stream.readframes(frames)) != frames * 2:
            raise ValueError("마이크 음성을 읽을 수 없어요.")


class Deepgram:
    name = "deepgram-nova-3"

    def __init__(self, key: str) -> None:
        self.key = key
        self.socket = None
        self.keepalive = None

    def query(self, silence_ms: int) -> str:
        options = {
            "model": "nova-3", "language": "multi", "language_hint": "ko", "encoding": "linear16",
            "sample_rate": SAMPLE_RATE, "channels": 1, "interim_results": "true", "punctuate": "true",
            "endpointing": silence_ms, "vad_events": "true", "keyterm": KEYTERMS,
        }
        return urlencode(options, doseq=True)

    async def open(self, silence_ms: int) -> None:
        self.socket = await connect(
            f"wss://api.deepgram.com/v1/listen?{self.query(silence_ms)}",
            additional_headers={"Authorization": f"Token {self.key}"}, open_timeout=10,
        )
        self.keepalive = asyncio.create_task(self._keep_alive())

    async def _keep_alive(self) -> None:
        while True:
            await asyncio.sleep(3)
            await self.socket.send('{"type":"KeepAlive"}')

    async def close(self) -> None:
        if self.keepalive is not None:
            self.keepalive.cancel()
            await asyncio.gather(self.keepalive, return_exceptions=True)
        if self.socket is not None:
            await self.socket.close()

    async def pcm(self, audio: bytes) -> None:
        await self.socket.send(audio)

    async def finalize(self) -> None:
        await self.socket.send('{"type":"Finalize"}')

    async def event(self) -> dict:
        return json.loads(await self.socket.recv())


def finalized_transcript(parts: list[str], event: dict) -> str | None:
    if event.get("type") != "Results":
        return None
    ended = event.get("speech_final") or event.get("from_finalize")
    alternatives = event.get("channel", {}).get("alternatives", [])
    if (event.get("is_final") or ended) and alternatives:
        text = alternatives[0].get("transcript", "").strip()
        if text:
            parts.append(text)
    if ended and parts:
        return " ".join(parts)
    return None


class LocalWhisper:
    name = "whisper-small"

    def __init__(self) -> None:
        from faster_whisper import WhisperModel

        self.model = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=4)

    def transcribe(self, audio: bytes) -> str:
        import numpy as np

        with wave.open(io.BytesIO(audio)) as stream:
            pcm = stream.readframes(stream.getnframes())
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        segments, _ = self.model.transcribe(
            samples, language="ko", beam_size=3,
            condition_on_previous_text=False,
        )
        return " ".join(segment.text.strip() for segment in segments).strip()


class SupertonicF1:
    def __init__(self) -> None:
        from supertonic import TTS

        self.model = TTS(model="supertonic-3", intra_op_num_threads=4, inter_op_num_threads=1)
        self.style = self.model.get_voice_style(voice_name="F1")
        self.lock = Lock()

    def synthesize(self, text: str, *, speed: float = 0.90) -> bytes:
        import numpy as np

        with self.lock:
            signal, _ = self.model.synthesize(text, voice_style=self.style, lang="ko", speed=speed)
        samples = (np.clip(signal.reshape(-1), -1, 1) * 32767).astype("<i2")
        frame = self.model.sample_rate // 100
        full_frames = samples[:len(samples) // frame * frame].reshape(-1, frame).astype(np.float32)
        voiced = np.flatnonzero(np.mean(full_frames ** 2, axis=1) > (0.012 * 32767) ** 2)
        if len(voiced):
            samples = samples[max(0, voiced[0] - 5) * frame:(voiced[-1] + 14) * frame]
        output = io.BytesIO()
        with wave.open(output, "wb") as stream:
            stream.setparams((1, 2, self.model.sample_rate, 0, "NONE", "not compressed"))
            stream.writeframes(samples.tobytes())
        return output.getvalue()


class PromptCache:
    def __init__(self) -> None:
        folder = os.getenv("BROWSER_TTS_CACHE_DIR", "/voice-cache/f1-prompts")
        self.path = Path(folder)

    def file(self, sentence: str) -> Path:
        key = sha256(f"supertonic-3:F1:0.90:trim-v1:{sentence}".encode()).hexdigest()
        return self.path / f"{key}.wav"

    def get(self, sentence: str) -> bytes | None:
        try:
            return self.file(sentence).read_bytes()
        except FileNotFoundError:
            return None

    def prepare(self, sentence: str) -> None:
        from tempfile import NamedTemporaryFile

        if self.file(sentence).exists():
            return
        self.path.mkdir(parents=True, exist_ok=True)
        wav = synthesizer().synthesize(sentence)
        with NamedTemporaryFile(dir=self.path, suffix=".tmp", delete=False) as temporary:
            temporary.write(wav)
        try:
            Path(temporary.name).replace(self.file(sentence))
        finally:
            Path(temporary.name).unlink(missing_ok=True)


def recognizer() -> Deepgram | LocalWhisper:
    mode = os.getenv("BROWSER_STT", "auto").strip().lower()
    key = os.getenv("DEEPGRAM_API_KEY", "").strip()
    if mode == "local" or (mode == "auto" and not key):
        return local_recognizer()
    if mode in {"auto", "deepgram"} and key:
        return Deepgram(key)
    raise ValueError("BROWSER_STT는 auto/local/deepgram이며 deepgram에는 DEEPGRAM_API_KEY가 필요해요.")


@cache
def local_recognizer() -> LocalWhisper:
    return LocalWhisper()


@cache
def synthesizer() -> SupertonicF1:
    return SupertonicF1()
