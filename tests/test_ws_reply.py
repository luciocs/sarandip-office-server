# SPDX-License-Identifier: AGPL-3.0-only
import json

import pytest
from starlette.websockets import WebSocketDisconnect

from conftest import REPLY, hdr, pair

from test_turn import post_turn


def hello(ws, did="dev_office01"):
    ws.send_text(json.dumps({"v": 1, "type": "hello", "device_id": did, "seq": 1, "fw_version": "0.0.0"}))
    return json.loads(ws.receive_text())


def test_ws_rejects_bad_token(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/v1/devices/stream", headers={"X-Device-Token": "bad"}):
            pass


def test_ws_hello_required_first(client, token):
    with client.websocket_connect("/v1/devices/stream", headers=hdr(token)) as ws:
        ws.send_text(json.dumps({"v": 1, "type": "heartbeat"}))
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 4400


def test_ws_hello_ack_ping_and_binary(client, token):
    with client.websocket_connect("/v1/devices/stream", headers=hdr(token)) as ws:
        ack = hello(ws)
        assert ack["type"] == "hello_ack" and ack["protocol"] == "sarandip-ws-1"
        ws.send_text(json.dumps({"v": 1, "type": "ping"}))
        assert json.loads(ws.receive_text())["type"] == "pong"
        ws.send_bytes(b"\x00\x01")
        assert json.loads(ws.receive_text())["code"] == "binary_unsupported"


def test_ws_wrong_device_id_closes_4403(client, token):
    with client.websocket_connect("/v1/devices/stream", headers=hdr(token)) as ws:
        ws.send_text(json.dumps({"v": 1, "type": "hello", "device_id": "someone_else"}))
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 4403


def late_reply(client, token, turn_id, text="Your two o'clock moved.", url=None, headers=None, did="dev_office01"):
    return client.post(url or "/bloco/reply", json={"turn_id": turn_id, "device_id": did, "text": text},
                       headers=headers or {})


def test_late_reply_over_websocket_with_url_token(client, token, adapter):
    turn_id = post_turn(client, token).headers["x-sarandip-turn-id"]
    url = adapter.turns[0].reply_url.replace("https://office.example.com", "")
    with client.websocket_connect("/v1/devices/stream", headers=hdr(token)) as ws:
        hello(ws)
        r = late_reply(client, token, turn_id, url=url)
        assert r.status_code == 200 and r.json()["status"] == "delivered"
        start = json.loads(ws.receive_text())
        assert start["type"] == "tts_start" and start["turn_id"] == turn_id and start["phase"] == "final"
        total = 0
        while True:
            msg = ws.receive()
            if msg.get("bytes") is not None:
                assert len(msg["bytes"]) % 2 == 0 and len(msg["bytes"]) <= 8192
                total += len(msg["bytes"])
            else:
                end = json.loads(msg["text"])
                break
        assert end["type"] == "tts_end" and end["turn_id"] == turn_id and total > 0
        assert end["audio_ms"] == total // 2 // 16
        assert late_reply(client, token, turn_id, url=url).status_code == 409   # already delivered
        ws.send_text(json.dumps({"v": 1, "type": "tts_played", "turn_id": turn_id, "result": "done"}))
        ws.send_text(json.dumps({"v": 1, "type": "ping"}))
        assert json.loads(ws.receive_text())["type"] == "pong"


def test_reply_auth_and_errors(client, token, adapter):
    turn_id = post_turn(client, token).headers["x-sarandip-turn-id"]
    assert late_reply(client, token, turn_id).status_code == 401                       # no auth
    assert late_reply(client, token, turn_id, headers={"Authorization": "Bearer wrong"}).status_code == 401
    bearer = {"Authorization": f"Bearer {REPLY}"}
    assert late_reply(client, token, "t_0000000000000000", headers=bearer).status_code == 404
    assert late_reply(client, token, turn_id, text=" ", headers=bearer).status_code == 400
    assert late_reply(client, token, turn_id, headers=bearer).status_code == 503       # device offline
    # a token for another turn or device is not accepted
    other = post_turn(client, token).headers["x-sarandip-turn-id"]
    url = adapter.turns[1].reply_url.replace("https://office.example.com", "")
    assert late_reply(client, token, turn_id, url=url).status_code == 401
    assert late_reply(client, token, other, url=url, did="dev_else").status_code == 401


def test_muted_device_gets_409_and_dropped_can_be_resent(client, token):
    turn_id = post_turn(client, token).headers["x-sarandip-turn-id"]
    bearer = {"Authorization": f"Bearer {REPLY}"}
    with client.websocket_connect("/v1/devices/stream", headers=hdr(token)) as ws:
        hello(ws)
        ws.send_text(json.dumps({"v": 1, "type": "mute"}))
        ws.send_text(json.dumps({"v": 1, "type": "ping"}))
        ws.receive_text()
        assert late_reply(client, token, turn_id, headers=bearer).status_code == 409
        ws.send_text(json.dumps({"v": 1, "type": "unmute"}))
        ws.send_text(json.dumps({"v": 1, "type": "ping"}))
        ws.receive_text()
        assert late_reply(client, token, turn_id, headers=bearer).status_code == 200
        for _ in range(3):
            ws.receive()
        ws.send_text(json.dumps({"v": 1, "type": "tts_dropped", "turn_id": turn_id, "reason": "busy_turn"}))
        ws.send_text(json.dumps({"v": 1, "type": "ping"}))
        while True:
            m = ws.receive()
            if m.get("text") and json.loads(m["text"]).get("type") == "pong":
                break
        assert late_reply(client, token, turn_id, headers=bearer).status_code == 200  # resend after a drop


def test_status_device_and_admin(client, token):
    st = client.get("/v1/devices/status", headers=hdr(token)).json()
    assert st["online"] is False and st["device_id"] == "dev_office01"
    from conftest import ADMIN
    a = {"Authorization": f"Bearer {ADMIN}"}
    with client.websocket_connect("/v1/devices/stream", headers=hdr(token)) as ws:
        hello(ws)
        assert client.get("/v1/devices/status?device_id=dev_office01", headers=a).json()["online"] is True
    assert client.get("/v1/devices/status").status_code == 401
    assert client.get("/v1/devices/status?device_id=nope", headers=a).status_code == 400


def test_revoke_closes_socket(client, token):
    from conftest import ADMIN
    with client.websocket_connect("/v1/devices/stream", headers=hdr(token)) as ws:
        hello(ws)
        client.post("/v1/admin/devices/revoke", headers={"Authorization": f"Bearer {ADMIN}"}, json={"device_id": "dev_office01"})
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 4403
