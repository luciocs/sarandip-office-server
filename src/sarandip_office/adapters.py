# SPDX-License-Identifier: AGPL-3.0-only
"""Agent adapters: how a transcript reaches the agent your company runs.

An adapter receives one AgentTurn and returns an AgentResult:
  accepted=True,  reply_text=None   the agent has it and will answer later through POST /bloco/reply
  accepted=True,  reply_text="..."  the agent answered now; the device speaks it in the same HTTP response
  accepted=False                    delivery failed; the device says SARANDIP_AGENT_FAILED_TEXT

Built in: "webhook" (signed JSON POST to any HTTPS endpoint) and "echo" (development only).
Custom: SARANDIP_AGENT_ADAPTER="your_package.module:YourAdapter" (a class taking Settings or nothing).
"""

from __future__ import annotations

import importlib
import json
import logging
from dataclasses import asdict, dataclass

import httpx

from sarandip_office.security import sign_body
from sarandip_office.settings import Settings

log = logging.getLogger("sarandip_office.adapters")


@dataclass
class AgentTurn:
    text: str
    turn_id: str
    device_id: str
    spoken_at: str
    timezone: str
    local_date: str
    weekday: str
    local_time: str
    utc_offset: str
    local_datetime: str
    language: str
    source: str = "device"
    reply_url: str = ""
    reply_auth: str = "url"


@dataclass
class AgentResult:
    accepted: bool
    reply_text: str | None = None


class AgentAdapter:
    name = "base"

    def send(self, turn: AgentTurn) -> AgentResult:
        raise NotImplementedError


class EchoAdapter(AgentAdapter):
    """Development only: speaks the transcript back. Refused in prod."""

    name = "echo"

    def send(self, turn: AgentTurn) -> AgentResult:
        return AgentResult(True, f"You said: {turn.text}"[:500])


class WebhookAdapter(AgentAdapter):
    """POST the turn as JSON, signed with HMAC-SHA256 (see docs/agent-adapters.md).

    Any 2xx means accepted. If the response is JSON with a string field "reply", it is spoken right away;
    otherwise the agent answers later by POSTing {"text": ...} to the turn's reply_url.
    """

    name = "webhook"

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        self.url = settings.agent_webhook_url
        self.secret = settings.agent_webhook_secret
        self.timeout = settings.agent_timeout_s
        self.transport = transport
        if not self.url:
            raise RuntimeError("SARANDIP_AGENT_WEBHOOK_URL is required for the webhook adapter")

    def send(self, turn: AgentTurn) -> AgentResult:
        body = json.dumps(asdict(turn), ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "X-Sarandip-Event": "turn.created"}
        if self.secret:
            headers |= sign_body(self.secret, body)
        for attempt in range(3):
            try:
                with httpx.Client(timeout=self.timeout, transport=self.transport, follow_redirects=False) as c:
                    r = c.post(self.url, content=body, headers=headers)
            except httpx.HTTPError:
                log.warning("agent webhook transport error (attempt %s)", attempt + 1)
                continue
            if 200 <= r.status_code < 300:
                reply = None
                try:
                    data = r.json()
                    if isinstance(data, dict) and isinstance(data.get("reply"), str) and data["reply"].strip():
                        reply = data["reply"].strip()[:500]
                except ValueError:
                    pass
                return AgentResult(True, reply)
            log.warning("agent webhook status %s (attempt %s)", r.status_code, attempt + 1)
            if r.status_code < 500:
                break
        return AgentResult(False)


def build_adapter(settings: Settings) -> AgentAdapter:
    name = settings.agent_adapter
    if name == "echo":
        return EchoAdapter()
    if name == "webhook":
        return WebhookAdapter(settings)
    if ":" in name:
        module, _, attr = name.partition(":")
        try:
            cls = getattr(importlib.import_module(module), attr)
        except (ImportError, AttributeError, ValueError) as exc:
            raise RuntimeError(f"cannot load adapter {name!r}") from exc
        try:
            return cls(settings)
        except TypeError:
            return cls()
    raise RuntimeError(f"unknown agent adapter {name!r}")
