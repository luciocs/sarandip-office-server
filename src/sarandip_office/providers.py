# SPDX-License-Identifier: AGPL-3.0-only
"""Pluggable speech-to-text and text-to-speech.

fake        offline, for tests and a first run. Not real speech.
openai      /audio/transcriptions and /audio/speech (SARANDIP_OPENAI_API_KEY).
elevenlabs  Scribe STT and Flash TTS returning raw PCM16 16 kHz (SARANDIP_ELEVENLABS_API_KEY).

Add your own by subclassing STTProvider / TTSProvider and setting SARANDIP_STT_PROVIDER or
SARANDIP_TTS_PROVIDER to "package.module:ClassName". Audio is never written to disk.
"""

from __future__ import annotations

import importlib
import math
import struct
from dataclasses import dataclass

import httpx

from sarandip_office.audio import decode_dev_transcript, parse_wav, resample_linear, wav_bytes
from sarandip_office.settings import Settings


class ProviderError(RuntimeError):
    pass


@dataclass
class STTResult:
    text: str
    language: str | None = None


class STTProvider:
    name = "base"

    def transcribe(self, pcm: bytes, sample_rate: int, language: str | None) -> STTResult:
        raise NotImplementedError


class TTSProvider:
    name = "base"

    def synthesize(self, text: str, language: str) -> tuple[bytes, int]:
        """Return PCM16 mono and its sample rate (16000 expected)."""
        raise NotImplementedError


class FakeSTT(STTProvider):
    """Decodes the test codec in audio.encode_dev_transcript, else returns an empty transcript."""

    name = "fake"

    def transcribe(self, pcm: bytes, sample_rate: int, language: str | None) -> STTResult:
        return STTResult((decode_dev_transcript(pcm) or "").strip(), language)


class FakeTTS(TTSProvider):
    """A short two-tone buffer. It proves audio came back; it is not speech."""

    name = "fake"

    def synthesize(self, text: str, language: str) -> tuple[bytes, int]:
        rate = 16000
        n = int(rate * 0.3)
        frames = []
        for i in range(n):
            freq = 523.25 if i < n // 2 else 659.25
            frames.append(struct.pack("<h", int(6000 * math.sin(2 * math.pi * freq * i / rate))))
        return b"".join(frames), rate


class OpenAISTT(STTProvider):
    name = "openai"

    def __init__(self, settings: Settings) -> None:
        if not settings.openai_api_key:
            raise ProviderError("SARANDIP_OPENAI_API_KEY is required for the openai STT provider")
        self.s = settings

    def transcribe(self, pcm: bytes, sample_rate: int, language: str | None) -> STTResult:
        data = {"model": self.s.openai_stt_model}
        if language:
            data["language"] = language.split("-", 1)[0]
        try:
            r = httpx.post(
                f"{self.s.openai_base_url}/audio/transcriptions",
                headers={"Authorization": f"Bearer {self.s.openai_api_key}"},
                data=data,
                files={"file": ("turn.wav", wav_bytes(pcm, sample_rate), "audio/wav")},
                timeout=40,
            )
            r.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError("stt request failed") from exc
        return STTResult((r.json().get("text") or "").strip(), language)


class OpenAITTS(TTSProvider):
    name = "openai"

    def __init__(self, settings: Settings) -> None:
        if not settings.openai_api_key:
            raise ProviderError("SARANDIP_OPENAI_API_KEY is required for the openai TTS provider")
        self.s = settings

    def synthesize(self, text: str, language: str) -> tuple[bytes, int]:
        body = {
            "model": self.s.openai_tts_model,
            "voice": self.s.openai_tts_voice,
            "input": text[:500],
            "response_format": "wav",
        }
        try:
            r = httpx.post(
                f"{self.s.openai_base_url}/audio/speech",
                headers={"Authorization": f"Bearer {self.s.openai_api_key}"},
                json=body,
                timeout=40,
            )
            r.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError("tts request failed") from exc
        rate, _channels, pcm = parse_wav(r.content)
        if rate != 16000:
            pcm = resample_linear(pcm, rate, 16000)
        return pcm, 16000


class ElevenLabsSTT(STTProvider):
    name = "elevenlabs"

    def __init__(self, settings: Settings) -> None:
        if not settings.elevenlabs_api_key:
            raise ProviderError("SARANDIP_ELEVENLABS_API_KEY is required for the elevenlabs STT provider")
        self.s = settings

    def transcribe(self, pcm: bytes, sample_rate: int, language: str | None) -> STTResult:
        data = {"model_id": self.s.elevenlabs_stt_model}
        if language:
            data["language_code"] = language.split("-", 1)[0]
        try:
            r = httpx.post(
                f"{self.s.elevenlabs_base_url}/v1/speech-to-text",
                headers={"xi-api-key": self.s.elevenlabs_api_key},
                data=data,
                files={"file": ("turn.wav", wav_bytes(pcm, sample_rate), "audio/wav")},
                timeout=40,
            )
            r.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError("stt request failed") from exc
        body = r.json()
        return STTResult((body.get("text") or "").strip(), body.get("language_code") or language)


class ElevenLabsTTS(TTSProvider):
    name = "elevenlabs"

    def __init__(self, settings: Settings) -> None:
        if not settings.elevenlabs_api_key:
            raise ProviderError("SARANDIP_ELEVENLABS_API_KEY is required for the elevenlabs TTS provider")
        if not settings.elevenlabs_voice_id:
            raise ProviderError("SARANDIP_ELEVENLABS_VOICE_ID is required for the elevenlabs TTS provider")
        self.s = settings

    def synthesize(self, text: str, language: str) -> tuple[bytes, int]:
        url = (
            f"{self.s.elevenlabs_base_url}/v1/text-to-speech/"
            f"{self.s.elevenlabs_voice_id}?output_format=pcm_16000"
        )
        try:
            r = httpx.post(
                url,
                headers={"xi-api-key": self.s.elevenlabs_api_key},
                json={"text": text[:500], "model_id": self.s.elevenlabs_tts_model},
                timeout=40,
            )
            r.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError("tts request failed") from exc
        pcm = r.content
        if len(pcm) < 2:
            raise ProviderError("tts returned empty audio")
        return pcm[: len(pcm) // 2 * 2], 16000


def _custom(spec: str, settings: Settings):
    module, _, attr = spec.partition(":")
    try:
        cls = getattr(importlib.import_module(module), attr)
    except (ImportError, AttributeError, ValueError) as exc:
        raise ProviderError(f"cannot load provider {spec!r}") from exc
    try:
        return cls(settings)
    except TypeError:
        return cls()


def build_stt(settings: Settings) -> STTProvider:
    name = settings.stt_provider
    if name == "fake":
        return FakeSTT()
    if name == "openai":
        return OpenAISTT(settings)
    if name == "elevenlabs":
        return ElevenLabsSTT(settings)
    if ":" in name:
        return _custom(name, settings)
    raise ProviderError(f"unknown STT provider {name}")


def build_tts(settings: Settings) -> TTSProvider:
    name = settings.tts_provider
    if name == "fake":
        return FakeTTS()
    if name == "openai":
        return OpenAITTS(settings)
    if name == "elevenlabs":
        return ElevenLabsTTS(settings)
    if ":" in name:
        return _custom(name, settings)
    raise ProviderError(f"unknown TTS provider {name}")
