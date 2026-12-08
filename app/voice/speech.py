import io
import os
import wave
from functools import cache
from threading import Lock

import httpx

SAMPLE_RATE = 16_000
MAX_SECONDS = 20
MAX_WAV_BYTES = 2 * SAMPLE_RATE * MAX_SECONDS + 44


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
        self.client = httpx.Client(headers={"Authorization": f"Token {key}"}, timeout=15)

    def transcribe(self, audio: bytes) -> str:
        response = self.client.post(
            "https://api.deepgram.com/v1/listen",
            params={"model": "nova-3", "language": "ko", "punctuate": "true"},
            headers={"Content-Type": "audio/wav"}, content=audio,
        )
        response.raise_for_status()
        alternative = response.json()["results"]["channels"][0]["alternatives"][0]
        return alternative["transcript"].strip()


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

    def synthesize(self, text: str) -> bytes:
        import numpy as np

        with self.lock:
            signal, _ = self.model.synthesize(text, voice_style=self.style, lang="ko", speed=0.90)
        samples = (np.clip(signal.reshape(-1), -1, 1) * 32767).astype("<i2")
        output = io.BytesIO()
        with wave.open(output, "wb") as stream:
            stream.setparams((1, 2, self.model.sample_rate, 0, "NONE", "not compressed"))
            stream.writeframes(samples.tobytes())
        return output.getvalue()


@cache
def recognizer() -> Deepgram | LocalWhisper:
    mode = os.getenv("BROWSER_STT", "auto").strip().lower()
    key = os.getenv("DEEPGRAM_API_KEY", "").strip()
    if mode == "local" or (mode == "auto" and not key):
        return LocalWhisper()
    if mode in {"auto", "deepgram"} and key:
        return Deepgram(key)
    raise ValueError("BROWSER_STT는 auto/local/deepgram이며 deepgram에는 DEEPGRAM_API_KEY가 필요해요.")


@cache
def synthesizer() -> SupertonicF1:
    return SupertonicF1()
