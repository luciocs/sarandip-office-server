# SPDX-License-Identifier: AGPL-3.0-only
import json
import time

import httpx
from fastapi.testclient import TestClient

from sarandip_office.adapters import AgentResult, EchoAdapter, WebhookAdapter
from sarandip_office.app import create_app
from sarandip_office.decide import Decision, Decider
from sarandip_office.security import verify_body

from conftest import BOUNDARY, RecordingAdapter, hdr, make_wav, multipart, pair


def post_turn(client, token, text="what time is it", trigger="wake", wake=True):
    body, ctype = multipart(make_wav("wake") if wake else None, make_wav(text))
    return client.post("/bloco/turn", content=body,
                       headers=hdr(token, **{"Content-Type": ctype, "X-Sarandip-Trigger": trigger}))


def test_turn_requires_auth(client):
    body, ctype = multipart(make_wav("w"), make_wav("hello there"))
    assert client.post("/bloco/turn", content=body, headers={"Content-Type": ctype}).status_code == 401


def test_turn_forwards_and_acknowledges(client, token, adapter):
    r = post_turn(client, token, "what is on the calendar today")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.content[:4] == b"RIFF" and r.content[4:8] == b"\xff\xff\xff\xff" and len(r.content) > 44
    assert r.headers["x-sarandip-route"] == "routine" and r.headers["x-sarandip-late-reply"] == "1"
    tid = r.headers["x-sarandip-turn-id"]
    assert tid.startswith("t_") and len(tid) == 18
    t = adapter.turns[0]
    assert t.text == "what is on the calendar today" and t.turn_id == tid and t.device_id == "dev_office01"
    assert t.reply_url.startswith("https://office.example.com/bloco/reply?t=") and t.reply_auth == "url"
    assert t.local_datetime and t.timezone == "UTC"


def test_button_turn_single_wav_and_wake_required(client, token, adapter):
    r = client.post("/bloco/turn", content=make_wav("hello from the button"),
                    headers=hdr(token, **{"Content-Type": "audio/wav", "X-Sarandip-Trigger": "button"}))
    assert r.status_code == 200 and adapter.turns[0].text == "hello from the button"
    assert post_turn(client, token, wake=False).status_code == 400       # wake trigger without wake part
    r = client.post("/bloco/turn", content=make_wav("x" * 5), headers=hdr(token, **{"Content-Type": "audio/wav"}))
    assert r.status_code == 400


def test_bad_inputs(client, token):
    h = hdr(token, **{"Content-Type": "audio/wav", "X-Sarandip-Trigger": "button"})
    assert client.post("/bloco/turn", content=b"not a wav", headers=h).status_code == 400
    assert client.post("/bloco/turn", content=b"{}", headers=hdr(token, **{"Content-Type": "application/json"})).status_code == 415
    assert client.post("/bloco/turn", content=b"0" * (1 << 20) + b"1", headers=h).status_code == 413
    from sarandip_office.audio import wav_bytes
    long_pcm = b"\x00\x00" * (16000 * 16)
    assert client.post("/bloco/turn", content=wav_bytes(long_pcm), headers=h).status_code == 413
    assert client.post("/bloco/turn", content=wav_bytes(b"\x00\x00" * 800, 8000), headers=h).status_code == 400


def test_empty_transcript_is_204_and_not_forwarded(client, token, adapter):
    from sarandip_office.audio import wav_bytes
    r = client.post("/bloco/turn", content=wav_bytes(b"\x01\x00" * 1600),
                    headers=hdr(token, **{"Content-Type": "audio/wav", "X-Sarandip-Trigger": "button"}))
    assert r.status_code == 204 and adapter.turns == []


def test_decider_can_drop(settings, adapter):
    class DropAll(Decider):
        def decide(self, u):
            return Decision(False, "test")

    with TestClient(create_app(settings, adapter=adapter, decider=DropAll()), base_url="https://office.example.com") as c:
        tok = pair(c)
        r = post_turn(c, tok)
        assert r.status_code == 204 and r.headers["x-sarandip-route"] == "silent" and adapter.turns == []


def test_synchronous_reply_is_spoken_in_the_response(settings):
    ad = RecordingAdapter(AgentResult(True, "It is noon."))
    with TestClient(create_app(settings, adapter=ad), base_url="https://office.example.com") as c:
        r = post_turn(c, pair(c))
        assert r.headers["x-sarandip-route"] == "fast" and r.headers["x-sarandip-late-reply"] == "0"
        assert "x-sarandip-turn-id" not in r.headers


def test_agent_failure_is_spoken(settings):
    ad = RecordingAdapter(AgentResult(False))
    with TestClient(create_app(settings, adapter=ad), base_url="https://office.example.com") as c:
        r = post_turn(c, pair(c))
        assert r.status_code == 200 and r.headers["x-sarandip-route"] == "routine_failed"


def test_adapter_exception_does_not_break_the_device(settings):
    class Boom(RecordingAdapter):
        def send(self, turn):
            raise RuntimeError("boom")

    with TestClient(create_app(settings, adapter=Boom()), base_url="https://office.example.com") as c:
        assert post_turn(c, pair(c)).headers["x-sarandip-route"] == "routine_failed"


def test_webhook_adapter_signs_and_reads_reply(settings):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"], seen["headers"] = request.content, request.headers
        return httpx.Response(200, json={"reply": "Done."})

    settings.agent_adapter, settings.agent_webhook_url = "webhook", "https://agent.example.com/hook"
    settings.agent_webhook_secret = "webhook-secret-0123456789"
    wh = WebhookAdapter(settings, transport=httpx.MockTransport(handler))
    with TestClient(create_app(settings, adapter=wh), base_url="https://office.example.com") as c:
        r = post_turn(c, pair(c), "open a ticket for the printer")
    assert r.headers["x-sarandip-route"] == "fast"
    payload = json.loads(seen["body"])
    assert payload["text"] == "open a ticket for the printer" and payload["source"] == "device"
    assert verify_body(settings.agent_webhook_secret, seen["body"], seen["headers"]["x-sarandip-timestamp"],
                       seen["headers"]["x-sarandip-signature"])
    assert not verify_body("wrong-secret-0123456789", seen["body"], seen["headers"]["x-sarandip-timestamp"],
                           seen["headers"]["x-sarandip-signature"])


def test_webhook_adapter_failure_modes(settings):
    settings.agent_webhook_url = "https://agent.example.com/hook"
    calls = []

    def bad(request):
        calls.append(1)
        return httpx.Response(500)

    from sarandip_office.adapters import AgentTurn
    turn = AgentTurn("x", "t_1", "d", "now", "UTC", "d", "w", "t", "+00:00", "dt", "en")
    assert WebhookAdapter(settings, transport=httpx.MockTransport(bad)).send(turn).accepted is False
    assert len(calls) == 3                                  # retried on 5xx
    calls.clear()
    assert WebhookAdapter(settings, transport=httpx.MockTransport(lambda r: (calls.append(1), httpx.Response(401))[1])).send(turn).accepted is False
    assert len(calls) == 1                                  # not retried on 4xx
    ok = WebhookAdapter(settings, transport=httpx.MockTransport(lambda r: httpx.Response(204))).send(turn)
    assert ok.accepted and ok.reply_text is None


def test_no_transcript_or_audio_is_stored(client, token, tmp_path, settings):
    post_turn(client, token, "very private sentence about salaries")
    blob = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.is_file())
    assert b"salaries" not in blob and b"private" not in blob


def test_noop_endpoints(client, token):
    assert client.post("/bloco/wake-log", json={"keyword": "hey_jarvis"}, headers=hdr(token)).status_code == 204
    assert client.get("/bloco/ota", headers=hdr(token)).status_code == 204
    assert client.post("/bloco/ota/status", json={"event": "started"}, headers=hdr(token)).status_code == 204
    assert client.post("/bloco/wake-log", json={}).status_code == 401
