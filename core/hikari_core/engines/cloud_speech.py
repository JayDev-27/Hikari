"""Explicitly selected speech providers. No microphone warm-ups, voice samples or cross-provider retries."""

import base64
import io
import os
import wave

import httpx
import numpy as np

from ..audio import STT_RATE, TTS_RATE, read_wav, resample
from ..text.language import guess_language
from . import Speech, Transcript
from .align import aligned_phones

STT_MODELS = {
    "groq": {"whisper-large-v3-turbo"},
    "openai": {"gpt-transcribe"},
    "sarvam": {"saaras-v4"},
    "elevenlabs": {"scribe_v2"},
}
TTS_MODELS = {
    "sarvam": {"bulbul-v3", "bulbul-v4-flash"},
    "elevenlabs": {"eleven_flash_v2_5"},
    "gemini": {"gemini-3.8-flash-tts"},
    "cartesia": {"sonic-3.6"},
}


class CloudSpeech:
    remote = True

    def __init__(self, provider, model, capability):
        models = STT_MODELS if capability == "stt" else TTS_MODELS
        if model not in models.get(provider, set()):
            raise ValueError("Unsupported speech model. Choose a model in Settings.")
        self.name = provider
        self.model = model
        self.key = os.environ.get(f"HIKARI_KEY_{provider.upper()}")
        self.client = httpx.Client(timeout=httpx.Timeout(30, connect=5), trust_env=False)

    def close(self):
        self.client.close()

    def post(self, url, **kwargs):
        if not self.key:
            raise RuntimeError(f"Add a {self.name} key in Settings to use cloud speech.")
        headers = {
            "gemini": {"x-goog-api-key": self.key},
            "sarvam": {"api-subscription-key": self.key},
            "elevenlabs": {"xi-api-key": self.key},
        }.get(self.name, {"Authorization": f"Bearer {self.key}"})
        if self.name == "cartesia":
            headers["Cartesia-Version"] = "2026-08-14"
        try:
            response = self.client.post(url, headers=headers, **kwargs)
            response.raise_for_status()
            return response
        except httpx.HTTPError as e:
            status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else "connection error"
            raise RuntimeError(f"{self.name} speech request failed ({status}).") from None


class CloudSTT(CloudSpeech):
    def __init__(self, provider, model):
        super().__init__(provider, model, "stt")

    def transcribe(self, samples, rate):
        samples = resample(samples, rate, STT_RATE)
        audio = io.BytesIO()
        with wave.open(audio, "wb") as w:
            w.setparams((1, 2, STT_RATE, 0, "NONE", "NONE"))
            w.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
        urls = {
            "openai": "https://api.openai.com/v1/audio/transcriptions",
            "groq": "https://api.groq.com/openai/v1/audio/transcriptions",
            "sarvam": "https://api.sarvam.ai/speech-to-text",
            "elevenlabs": "https://api.elevenlabs.io/v1/speech-to-text",
        }
        data = {"model": self.model}
        if self.name == "elevenlabs":
            data = {"model_id": self.model}
        elif self.name == "sarvam":
            data = {"model": "saaras:v4", "mode": "codemix"}
        body = self.post(
            urls[self.name], files={"file": ("speech.wav", audio.getvalue(), "audio/wav")}, data=data
        ).json()
        text = body.get("transcript" if self.name == "sarvam" else "text")
        if not isinstance(text, str):
            raise RuntimeError(f"{self.name} returned no transcript.")
        return Transcript(text.strip(), guess_language(text))


class CloudTTS(CloudSpeech):
    def __init__(self, provider, model):
        super().__init__(provider, model, "tts")

    def _render(self, text, language):
        if self.name == "gemini":
            response = self.post(
                "https://generativelanguage.googleapis.com/v1beta/interactions",
                json={
                    "model": self.model,
                    "input": [{"type": "user_input", "content": [{"type": "text", "text": text}]}],
                    "response_format": {"type": "audio"},
                    "generation_config": {"speech_config": [{"voice": "Kore"}]},
                    "store": False,
                },
            )
            parts = [
                c["data"]
                for step in response.json()["steps"]
                if step["type"] == "model_output"
                for c in step["content"]
                if c["type"] == "audio"
            ]
            return base64.b64decode(parts[-1], validate=True)
        if self.name == "elevenlabs":
            return self.post(
                "https://api.elevenlabs.io/v1/text-to-speech/JBFqnCBsd6RMkjVDRZzb",
                params={"output_format": "pcm_24000"},
                json={"text": text, "model_id": self.model},
            ).content
        if self.name == "cartesia":
            return self.post(
                "https://api.cartesia.ai/tts/bytes",
                json={
                    "model_id": self.model,
                    "transcript": text,
                    "voice": "db6b0ed5-d5d3-463d-ae85-518a07d3c2b4",
                    "output_format": {"container": "wav", "encoding": "pcm_s16le", "sample_rate": TTS_RATE},
                },
            ).content
        voice = "simran_en_customer" if self.model == "bulbul-v4-flash" else "simran"
        response = self.post(
            "https://api.sarvam.ai/text-to-speech",
            json={
                "text": text,
                "language_code": "hi-IN" if language in ("hi", "hinglish") else "en-IN",
                "speaker": voice,
                "model": self.model.replace("-", ":", 1),
                "speech_sample_rate": TTS_RATE,
                "output_audio_codec": "wav",
            },
        )
        return base64.b64decode(response.json()["audios"][0], validate=True)

    def synthesize(self, text, language, voice=None):
        try:
            data = self._render(text, language)
            if data.startswith(b"RIFF"):
                samples, rate = read_wav(data)
                audio = resample(samples, rate, TTS_RATE)
            elif self.name in ("elevenlabs", "gemini"):
                audio = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768
            else:
                raise ValueError
            if not len(audio):
                raise ValueError
        except (ValueError, KeyError, TypeError, IndexError, wave.Error, EOFError):
            raise RuntimeError(f"{self.name} returned invalid audio.") from None
        return Speech(audio, TTS_RATE, aligned_phones(text, audio, TTS_RATE), "aligner", language)
