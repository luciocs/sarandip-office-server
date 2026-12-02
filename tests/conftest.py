# SPDX-License-Identifier: AGPL-3.0-only
import struct

import httpx
import pytest
from fastapi.testclient import TestClient

from sarandip_office.adapters import AgentAdapter, AgentResult, WebhookAdapter
from sarandip_office.app import create_app
from sarandip_office.audio import encode_dev_transcript, wav_bytes
from sarandip_office.settings import Settings
from sarandip_office.store import Store

ADMIN = "test-admin-token-0123456789"
REPLY = "test-reply-secret-0123456789"
BOUNDARY = "TestBoundary7f3a"


def make_wav(text: str) -> bytes:
    return wav_bytes(encode_dev_transcript(text), 16000)


def multipart(wake: bytes | None, audio: bytes) -> tuple[bytes, str]:
    out = b""
    for name, blob in (("wake", wake), ("audio", audio)):
        if blob is None:
            continue
        out += (f"--{BOUNDARY}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{name}.wav\"\r\n"
                "Content-Type: audio/wav\r\n\r\n").encode() + blob + b"\r\n"
    out += f"--{BOUNDARY}--\r\n".encode()
    return out, f"multipart/form-data; boundary={BOUNDARY}"


class RecordingAdapter(AgentAdapter):
    name = "recording"

    def __init__(self, result: AgentResult | None = None) -> None:
        self.turns = []
        self.result = result or AgentResult(True)

    def send(self, turn):
        self.turns.append(turn)
        return self.result


@pytest.fixture
def settings(tmp_path):
    return Settings(admin_token=ADMIN, reply_secret=REPLY, database_path=str(tmp_path / "t.db"),
                    public_base_url="https://office.example.com")


@pytest.fixture
def adapter():
    return RecordingAdapter()


@pytest.fixture
def client(settings, adapter):
    with TestClient(create_app(settings, adapter=adapter), base_url="https://office.example.com") as c:
        yield c


def pair(client: TestClient, device_id: str = "dev_office01") -> str:
    code = client.post("/v1/admin/pairing-codes", headers={"Authorization": f"Bearer {ADMIN}"}).json()["pairing_code"]
    r = client.post("/v1/devices/pair", json={"pairing_code": code, "device_id": device_id, "fw_version": "0.0.0"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


@pytest.fixture
def token(client):
    return pair(client)


def hdr(token: str, device_id: str = "dev_office01", **extra) -> dict:
    return {"X-Device-Token": token, "X-Device-Id": device_id, **extra}
