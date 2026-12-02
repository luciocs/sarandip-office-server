# SPDX-License-Identifier: AGPL-3.0-only
"""Ambient listening: off by default, opt-in per device, refused when muted or paused, nothing written to disk."""

import builtins
import hashlib
import json
import os

import pytest
from fastapi.testclient import TestClient

from sarandip_office.adapters import AgentResult
from sarandip_office.app import create_app
from sarandip_office.audio import encode_dev_transcript, wav_bytes
from sarandip_office.decide import Decider, Decision, KeywordDecider, PassThroughDecider, Utterance, load_decider
from sarandip_office.providers import FakeSTT
from sarandip_office.settings import Settings

from conftest import ADMIN, RecordingAdapter, hdr, make_wav, pair

AUTH = {"Authorization": f"Bearer {ADMIN}"}
SECRET_SENTENCE = "the quarterly numbers look bad for the warehouse team"


class CountingSTT(FakeSTT):
    def __init__(self):
        self.calls = 0

    def transcribe(self, pcm, sample_rate, language):
        self.calls += 1
        return super().transcribe(pcm, sample_rate, language)


class RecordingDecider(Decider):
    def __init__(self, forward=True, reason="rule"):
        self.seen: list[Utterance] = []
        self.forward, self.reason = forward, reason

    def decide(self, utterance):
        self.seen.append(utterance)
        return Decision(self.forward, self.reason)


def ambient_settings(settings, ids=("dev_office01",), ack=True):
    settings.ambient_device_ids = list(ids)
    settings.ambient_ack_consent = ack
    return settings


def make_client(settings, adapter=None, decider=None, stt=None):
    stt = stt or CountingSTT()
    app = create_app(settings, adapter=adapter or RecordingAdapter(), decider=decider, stt=stt)
    return TestClient(app, base_url="https://office.example.com"), stt


def post_ambient(client, token, text=SECRET_SENTENCE, wav=None, did="dev_office01", **extra):
    return client.post("/bloco/ambient", content=wav if wav is not None else make_wav(text),
                       headers=hdr(token, did, **{"Content-Type": "audio/wav", **extra}))


# ---- off by default -------------------------------------------------------------------------------
def test_ambient_is_off_by_default(settings):
    adapter, decider = RecordingAdapter(), RecordingDecider()
    with TestClient(create_app(settings, adapter=adapter, decider=decider, stt=(stt := CountingSTT())),
                    base_url="https://office.example.com") as c:
        tok = pair(c)
        cfg = c.get("/bloco/config", headers=hdr(tok)).json()
        assert cfg["ambient_listen"] == "off" and cfg["ambient_enabled"] == 0 and "max_utterance_ms" not in cfg
        r = post_ambient(c, tok)
        assert r.status_code == 403 and r.json()["error"] == "ambient_disabled"
        assert stt.calls == 0 and decider.seen == [] and adapter.turns == []
        assert c.get("/v1/devices/status", headers=hdr(tok)).json()["ambient"] is False


def test_default_settings_have_ambient_off():
    s = Settings()
    assert s.ambient_device_ids == [] and s.ambient_ack_consent is False
    assert Settings.from_env({}).ambient_device_ids == []


def test_listing_a_device_requires_the_consent_ack(settings):
    settings.ambient_device_ids = ["dev_office01"]
    with pytest.raises(RuntimeError, match="CONSENT"):
        create_app(settings)
    settings.ambient_ack_consent = True
    create_app(settings)
    settings.ambient_device_ids = ["*"]
    with pytest.raises(RuntimeError, match="one by one"):
        create_app(settings)
    env = Settings.from_env({"SARANDIP_AMBIENT_DEVICE_IDS": "a, b", "SARANDIP_AMBIENT_ACK_CONSENT": "yes"})
    assert env.ambient_device_ids == ["a", "b"] and env.ambient_ack_consent is True


def test_only_listed_devices_are_opted_in(settings):
    ambient_settings(settings, ids=("dev_listed",))
    client, stt = make_client(settings)
    with client as c:
        other = pair(c, "dev_other")
        listed = pair(c, "dev_listed")
        assert c.get("/bloco/config", headers=hdr(other, "dev_other")).json()["ambient_listen"] == "off"
        assert post_ambient(c, other, did="dev_other").status_code == 403
        cfg = c.get("/bloco/config", headers=hdr(listed, "dev_listed")).json()
        assert cfg["ambient_listen"] == "on" and cfg["ambient_enabled"] == 1 and cfg["max_utterance_ms"] == 8000
        assert stt.calls == 0
        assert c.post("/bloco/ambient", content=make_wav("x"), headers={"Content-Type": "audio/wav"}).status_code == 401


# ---- the decider is called ------------------------------------------------------------------------
def test_ambient_goes_through_the_decider_then_the_agent(settings):
    ambient_settings(settings)
    adapter, decider = RecordingAdapter(), RecordingDecider()
    client, stt = make_client(settings, adapter, decider)
    with client as c:
        r = post_ambient(c, pair(c))
        assert r.status_code == 200 and r.json() == {"ok": True, "decision": "forwarded", "reason_code": "rule"}
        assert SECRET_SENTENCE not in r.text                       # the response never carries the transcript
        assert len(decider.seen) == 1
        u = decider.seen[0]
        assert u.source == "ambient" and u.text == SECRET_SENTENCE and u.device_id == "dev_office01"
        t = adapter.turns[0]
        assert t.source == "ambient" and t.text == SECRET_SENTENCE and t.reply_url == "" and t.reply_auth == "none"
        assert t.turn_id.startswith("a_") and stt.calls == 1


def test_decider_can_drop_ambient_and_nothing_reaches_the_agent(settings):
    ambient_settings(settings)
    adapter, decider = RecordingAdapter(), RecordingDecider(forward=False, reason="not company business")
    client, _ = make_client(settings, adapter, decider)
    with client as c:
        r = post_ambient(c, pair(c))
        assert r.json()["decision"] == "dropped_decider" and r.json()["reason_code"] == "decider"  # unsafe reason replaced
        assert len(decider.seen) == 1 and adapter.turns == []


def test_keyword_decider_example(settings):
    ambient_settings(settings)
    settings.decider, settings.decider_keywords = "keywords", ["Printer", "ticket"]
    adapter = RecordingAdapter()
    client, _ = make_client(settings, adapter, decider=load_decider("keywords", settings))
    with client as c:
        tok = pair(c)
        assert post_ambient(c, tok, "lunch at noon?").json()["decision"] == "dropped_decider"
        assert post_ambient(c, tok, "the PRINTER is jammed again").json()["decision"] == "forwarded"
        assert [t.text for t in adapter.turns] == ["the PRINTER is jammed again"]
    with pytest.raises(RuntimeError):
        KeywordDecider([])
    assert KeywordDecider(["x"]).decide(Utterance("hello", "d", "en", "t", "turn")).forward is True  # questions always pass


def test_default_decider_is_passthrough():
    assert isinstance(load_decider("passthrough"), PassThroughDecider)


def test_empty_and_silent_segments_are_not_forwarded(settings):
    ambient_settings(settings)
    adapter, decider = RecordingAdapter(), RecordingDecider()
    client, stt = make_client(settings, adapter, decider)
    with client as c:
        tok = pair(c)
        assert post_ambient(c, tok, wav=wav_bytes(b"\xe8\x03" * 1600)).json()["decision"] == "discarded_empty"
        assert post_ambient(c, tok, wav=wav_bytes(b"\x00\x00" * 1600)).json()["decision"] == "discarded_silence"
        assert stt.calls == 1 and decider.seen == [] and adapter.turns == []


def test_agent_failure_is_reported_without_text(settings):
    ambient_settings(settings)
    client, _ = make_client(settings, RecordingAdapter(AgentResult(False)))
    with client as c:
        r = post_ambient(c, pair(c))
        assert r.json()["decision"] == "forward_failed" and SECRET_SENTENCE not in r.text


# ---- refused when muted or paused ----------------------------------------------------------------
def test_refused_when_the_device_is_muted(settings):
    ambient_settings(settings)
    adapter, decider = RecordingAdapter(), RecordingDecider()
    client, stt = make_client(settings, adapter, decider)
    with client as c:
        tok = pair(c)
        with c.websocket_connect("/v1/devices/stream", headers=hdr(tok)) as ws:
            ws.send_text(json.dumps({"v": 1, "type": "hello", "device_id": "dev_office01"}))
            ws.receive_text()
            ws.send_text(json.dumps({"v": 1, "type": "mute"}))
            ws.send_text(json.dumps({"v": 1, "type": "ping"}))
            ws.receive_text()
            r = post_ambient(c, tok)
            assert r.status_code == 200 and r.json()["decision"] == "dropped_muted"
            assert stt.calls == 0 and decider.seen == [] and adapter.turns == []   # not even transcribed
            ws.send_text(json.dumps({"v": 1, "type": "unmute"}))
            ws.send_text(json.dumps({"v": 1, "type": "ping"}))
            ws.receive_text()
            assert post_ambient(c, tok).json()["decision"] == "forwarded"


def test_refused_when_paused_by_an_admin_and_resumed(settings):
    ambient_settings(settings)
    adapter, decider = RecordingAdapter(), RecordingDecider()
    client, stt = make_client(settings, adapter, decider)
    with client as c:
        tok = pair(c)
        assert c.post("/v1/admin/devices/pause", json={"device_id": "dev_office01"}).status_code == 401
        assert c.post("/v1/admin/devices/pause", headers=AUTH, json={"device_id": "nobody"}).status_code == 404
        assert c.post("/v1/admin/devices/pause", headers=AUTH, json={"device_id": "dev_office01"}).json() == {"paused": True}
        assert c.get("/v1/devices/status", headers=hdr(tok)).json()["paused"] is True
        assert post_ambient(c, tok).json()["decision"] == "dropped_paused"
        assert stt.calls == 0 and decider.seen == [] and adapter.turns == []
        c.post("/v1/admin/devices/pause", headers=AUTH, json={"device_id": "dev_office01", "paused": False})
        assert post_ambient(c, tok).json()["decision"] == "forwarded"


def test_pause_is_pushed_to_the_device_ring(settings):
    ambient_settings(settings)
    client, _ = make_client(settings)
    with client as c:
        tok = pair(c)
        with c.websocket_connect("/v1/devices/stream", headers=hdr(tok)) as ws:
            ws.send_text(json.dumps({"v": 1, "type": "hello", "device_id": "dev_office01"}))
            ws.receive_text()
            c.post("/v1/admin/devices/pause", headers=AUTH, json={"device_id": "dev_office01", "paused": True})
            assert json.loads(ws.receive_text()) == {"v": 1, "type": "led_state", "state": "muted"}
            ws.send_text(json.dumps({"v": 1, "type": "unmute"}))        # the device cannot lift an admin pause
            assert json.loads(ws.receive_text())["code"] == "paused_by_admin"
            c.post("/v1/admin/devices/pause", headers=AUTH, json={"device_id": "dev_office01", "paused": False})
            assert json.loads(ws.receive_text())["state"] == "idle_off"


def test_revoked_device_cannot_send_ambient(settings):
    ambient_settings(settings)
    client, stt = make_client(settings)
    with client as c:
        tok = pair(c)
        c.post("/v1/admin/devices/revoke", headers=AUTH, json={"device_id": "dev_office01"})
        assert post_ambient(c, tok).status_code == 401 and stt.calls == 0


def test_bad_ambient_audio(settings):
    ambient_settings(settings)
    client, _ = make_client(settings)
    with client as c:
        tok = pair(c)
        assert post_ambient(c, tok, wav=b"nope").status_code == 400
        assert post_ambient(c, tok, wav=wav_bytes(b"\x01\x00" * 800, 8000)).status_code == 400
        assert post_ambient(c, tok, wav=wav_bytes(b"\x01\x00" * 16000 * 9)).status_code == 413     # > 8 s
        assert post_ambient(c, tok, wav=b"0" * 2_000_001).status_code == 413


# ---- nothing is written to disk ------------------------------------------------------------------
def _tree_fingerprint(root):
    out = {}
    for dp, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(dp, f)
            out[os.path.relpath(p, root)] = hashlib.sha256(open(p, "rb").read()).hexdigest()
    return out


def test_ambient_writes_nothing_to_disk(settings, tmp_path, monkeypatch):
    ambient_settings(settings)
    client, _ = make_client(settings)
    with client as c:
        tok = pair(c)
        before = _tree_fingerprint(tmp_path)
        assert before, "the database file must exist"
        real_open = builtins.open
        writes = []

        def guarded_open(file, mode="r", *a, **k):
            if any(ch in str(mode) for ch in "wax+"):
                writes.append(str(file))
            return real_open(file, mode, *a, **k)

        monkeypatch.setattr(builtins, "open", guarded_open)
        import tempfile
        monkeypatch.setattr(tempfile, "NamedTemporaryFile", lambda *a, **k: writes.append("tmp") or (_ for _ in ()).throw(AssertionError("tempfile")))
        monkeypatch.setattr(tempfile, "mkstemp", lambda *a, **k: writes.append("mkstemp") or (_ for _ in ()).throw(AssertionError("mkstemp")))
        for text in (SECRET_SENTENCE, "another private remark about salaries"):
            assert post_ambient(c, tok, text).json()["decision"] == "forwarded"
        post_ambient(c, tok, wav=wav_bytes(b"\xe8\x03" * 1600))
        assert _tree_fingerprint(tmp_path) == before        # byte-identical: ambient never touches the database or files
        c.post("/v1/admin/devices/pause", headers=AUTH, json={"device_id": "dev_office01"})
        post_ambient(c, tok)
        monkeypatch.undo()
        assert writes == []
        after = _tree_fingerprint(tmp_path)
        # After the admin pause the database changes (a flag), but there are still no new files and no rows for ambient.
        assert set(after) == set(before)
        assert b"salaries" not in b"".join(open(tmp_path / f, "rb").read() for f in after)
        assert SECRET_SENTENCE.encode() not in b"".join(open(tmp_path / f, "rb").read() for f in after)
        import sqlite3
        db = sqlite3.connect(str(tmp_path / "t.db"))
        assert db.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 0   # ambient creates no turn rows


def test_ambient_does_not_log_the_transcript(settings, caplog):
    ambient_settings(settings)
    client, _ = make_client(settings)
    caplog.set_level("DEBUG")
    with client as c:
        post_ambient(c, pair(c))
    assert SECRET_SENTENCE not in caplog.text
