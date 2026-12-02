# SPDX-License-Identifier: AGPL-3.0-only
"""Configuration from environment variables (prefix SARANDIP_). Nothing is read from disk."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

_PLACEHOLDERS = {"", "changeme", "change-me", "placeholder", "secret"}


def _int(value: str | None, default: int) -> int:
    try:
        return int(value) if value not in (None, "") else default
    except ValueError:
        return default


def is_weak_secret(value: str | None) -> bool:
    """A secret is weak when it is short, empty, a known placeholder, or starts with "dev-"."""
    text = (value or "").strip()
    return len(text) < 16 or text.lower() in _PLACEHOLDERS or text.lower().startswith("dev-")


@dataclass
class Settings:
    env: str = "dev"
    host: str = "127.0.0.1"
    port: int = 8741
    database_path: str = "data/office.db"
    public_base_url: str = ""
    admin_token: str = ""
    reply_secret: str = ""
    timezone: str = "UTC"
    language: str = "en"
    wake_word: str = "hey_jarvis"
    wake_display: str = "Hey Jarvis"
    # providers
    stt_provider: str = "fake"
    tts_provider: str = "fake"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_stt_model: str = "whisper-1"
    openai_tts_model: str = "tts-1"
    openai_tts_voice: str = "alloy"
    elevenlabs_api_key: str = ""
    elevenlabs_base_url: str = "https://api.elevenlabs.io"
    elevenlabs_stt_model: str = "scribe_v2"
    elevenlabs_tts_model: str = "eleven_flash_v2_5"
    elevenlabs_voice_id: str = ""
    # agent hand-off
    agent_adapter: str = "echo"
    agent_webhook_url: str = ""
    agent_webhook_secret: str = ""
    agent_timeout_s: float = 8.0
    ack_text: str = "On it."
    agent_failed_text: str = "I could not reach the agent."
    decider: str = "passthrough"
    decider_keywords: list[str] = field(default_factory=list)
    # ambient listening: off unless a device is listed AND the operator confirms the consent statement
    ambient_device_ids: list[str] = field(default_factory=list)
    ambient_ack_consent: bool = False
    # pairing
    claim_mode: str = "off"  # off | first | open
    claim_device_ids: list[str] = field(default_factory=list)
    pair_rate_max: int = 10
    pair_rate_window_s: int = 300
    reply_ttl_s: int = 900

    @classmethod
    def from_env(cls, environ: dict[str, str] | None = None) -> "Settings":
        e = os.environ if environ is None else environ

        def get(name: str, default: str = "") -> str:
            return e.get(f"SARANDIP_{name}", default)

        ids = [x.strip() for x in get("CLAIM_DEVICE_IDS").split(",") if x.strip()]
        amb = [x.strip() for x in get("AMBIENT_DEVICE_IDS").split(",") if x.strip()]
        words = [x.strip() for x in get("DECIDER_KEYWORDS").split(",") if x.strip()]
        try:
            timeout = float(get("AGENT_TIMEOUT_S", "8") or 8)
        except ValueError:
            timeout = 8.0
        d = cls()
        return cls(
            env=get("ENV", d.env),
            host=get("HOST", d.host),
            port=_int(get("PORT"), d.port),
            database_path=get("DATABASE_PATH", d.database_path),
            public_base_url=get("PUBLIC_BASE_URL").rstrip("/"),
            admin_token=get("ADMIN_TOKEN"),
            reply_secret=get("REPLY_SECRET"),
            timezone=get("TIMEZONE", d.timezone),
            language=get("LANGUAGE", d.language),
            wake_word=get("WAKE_WORD", d.wake_word),
            wake_display=get("WAKE_DISPLAY", d.wake_display),
            stt_provider=get("STT_PROVIDER", d.stt_provider),
            tts_provider=get("TTS_PROVIDER", d.tts_provider),
            openai_api_key=get("OPENAI_API_KEY"),
            openai_base_url=get("OPENAI_BASE_URL", d.openai_base_url).rstrip("/"),
            openai_stt_model=get("OPENAI_STT_MODEL", d.openai_stt_model),
            openai_tts_model=get("OPENAI_TTS_MODEL", d.openai_tts_model),
            openai_tts_voice=get("OPENAI_TTS_VOICE", d.openai_tts_voice),
            elevenlabs_api_key=get("ELEVENLABS_API_KEY"),
            elevenlabs_base_url=get("ELEVENLABS_BASE_URL", d.elevenlabs_base_url).rstrip("/"),
            elevenlabs_stt_model=get("ELEVENLABS_STT_MODEL", d.elevenlabs_stt_model),
            elevenlabs_tts_model=get("ELEVENLABS_TTS_MODEL", d.elevenlabs_tts_model),
            elevenlabs_voice_id=get("ELEVENLABS_VOICE_ID"),
            agent_adapter=get("AGENT_ADAPTER", d.agent_adapter),
            agent_webhook_url=get("AGENT_WEBHOOK_URL"),
            agent_webhook_secret=get("AGENT_WEBHOOK_SECRET"),
            agent_timeout_s=timeout,
            ack_text=get("ACK_TEXT", d.ack_text),
            agent_failed_text=get("AGENT_FAILED_TEXT", d.agent_failed_text),
            decider=get("DECIDER", d.decider),
            decider_keywords=words,
            ambient_device_ids=amb,
            ambient_ack_consent=get("AMBIENT_ACK_CONSENT").strip().lower() in {"1", "true", "yes", "on"},
            claim_mode=get("CLAIM_MODE", d.claim_mode).lower(),
            claim_device_ids=ids,
            pair_rate_max=_int(get("PAIR_RATE_MAX"), d.pair_rate_max),
            pair_rate_window_s=_int(get("PAIR_RATE_WINDOW_S"), d.pair_rate_window_s),
            reply_ttl_s=_int(get("REPLY_TTL_S"), d.reply_ttl_s),
        )

    def validate(self) -> None:
        """Refuse unsafe ambient settings anywhere, and weak secrets or fake providers in prod."""
        if self.ambient_device_ids:
            if "*" in self.ambient_device_ids:
                raise RuntimeError("SARANDIP_AMBIENT_DEVICE_IDS must name devices one by one; \"*\" is not accepted")
            if not self.ambient_ack_consent:
                raise RuntimeError(
                    "Ambient listening is configured but SARANDIP_AMBIENT_ACK_CONSENT is not true. "
                    "Read the consent section of the README, inform everyone in the room, then set it."
                )
        if self.env != "prod":
            return
        bad: list[str] = []
        if is_weak_secret(self.admin_token):
            bad.append("SARANDIP_ADMIN_TOKEN")
        if is_weak_secret(self.reply_secret):
            bad.append("SARANDIP_REPLY_SECRET")
        if not self.public_base_url.startswith("https://"):
            bad.append("SARANDIP_PUBLIC_BASE_URL (must be https://)")
        if self.stt_provider == "fake":
            bad.append("SARANDIP_STT_PROVIDER")
        if self.tts_provider == "fake":
            bad.append("SARANDIP_TTS_PROVIDER")
        if self.agent_adapter == "webhook":
            if not self.agent_webhook_url.startswith("https://"):
                bad.append("SARANDIP_AGENT_WEBHOOK_URL (must be https://)")
            if is_weak_secret(self.agent_webhook_secret):
                bad.append("SARANDIP_AGENT_WEBHOOK_SECRET")
        if self.agent_adapter == "echo":
            bad.append("SARANDIP_AGENT_ADAPTER")
        if "openai" in {self.stt_provider, self.tts_provider} and not self.openai_api_key:
            bad.append("SARANDIP_OPENAI_API_KEY")
        if "elevenlabs" in {self.stt_provider, self.tts_provider} and not self.elevenlabs_api_key:
            bad.append("SARANDIP_ELEVENLABS_API_KEY")
        if self.tts_provider == "elevenlabs" and not self.elevenlabs_voice_id:
            bad.append("SARANDIP_ELEVENLABS_VOICE_ID")
        if self.claim_mode not in {"off", "first", "open"}:
            bad.append("SARANDIP_CLAIM_MODE")
        if bad:
            raise RuntimeError("Refusing to start in prod with missing or unsafe settings: " + ", ".join(bad))
