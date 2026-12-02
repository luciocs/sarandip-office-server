# SPDX-License-Identifier: AGPL-3.0-only
import pytest
from fastapi.testclient import TestClient

from sarandip_office.app import create_app
from sarandip_office.store import Store

from conftest import ADMIN, hdr, pair

AUTH = {"Authorization": f"Bearer {ADMIN}"}


def test_health(client):
    assert client.get("/health").json()["ok"] is True


def test_admin_required(client):
    assert client.post("/v1/admin/pairing-codes").status_code == 401
    assert client.post("/v1/admin/pairing-codes", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_pair_flow_and_config(client):
    code = client.post("/v1/admin/pairing-codes", headers=AUTH, json={"ttl_s": 120}).json()
    assert code["expires_in"] == 120 and len(code["pairing_code"]) == 9
    r = client.post("/v1/devices/pair", json={"pairing_code": code["pairing_code"].lower().replace("-", " "),
                                              "device_id": "dev_a"})
    body = r.json()
    assert r.status_code == 200 and body["base_url"] == "https://office.example.com"
    assert body["ws_url"] == "wss://office.example.com/v1/devices/stream"
    cfg = client.get("/bloco/config", headers=hdr(body["token"], "dev_a")).json()
    assert cfg["protocol"] == "sarandip-ws-1" and cfg["ambient_listen"] == "off" and cfg["turn_uplink"] == "http"
    assert client.get("/bloco/config").status_code == 401
    assert client.get("/bloco/config", headers=hdr(body["token"], "other")).status_code == 401


def test_code_is_single_use_unknown_and_validated(client):
    code = client.post("/v1/admin/pairing-codes", headers=AUTH).json()["pairing_code"]
    ok = {"pairing_code": code, "device_id": "dev_a"}
    assert client.post("/v1/devices/pair", json=ok).status_code == 200
    assert client.post("/v1/devices/pair", json={**ok, "device_id": "dev_b"}).json()["error"] == "used"
    assert client.post("/v1/devices/pair", json={"pairing_code": "ZZZZ-ZZZZ", "device_id": "x"}).status_code == 404
    assert client.post("/v1/devices/pair", json={"pairing_code": code, "device_id": "bad id!"}).status_code == 400
    assert client.post("/v1/devices/pair", content=b"{").status_code == 400


def test_repair_replaces_token_and_revoke(client):
    t1 = pair(client)
    t2 = pair(client)
    assert client.get("/bloco/config", headers=hdr(t1)).status_code == 401
    assert client.get("/bloco/config", headers=hdr(t2)).status_code == 200
    assert client.post("/v1/admin/devices/revoke", json={"device_id": "dev_office01"}).status_code == 401
    assert client.post("/v1/admin/devices/revoke", headers=AUTH, json={"device_id": "dev_office01"}).json() == {"revoked": True}
    assert client.get("/bloco/config", headers=hdr(t2)).status_code == 401
    assert client.post("/v1/admin/devices/revoke", headers=AUTH, json={"device_id": "nobody"}).status_code == 404


def test_pair_rate_limit(settings):
    settings.pair_rate_max = 3
    with TestClient(create_app(settings)) as c:
        codes = [c.post("/v1/devices/pair", json={"pairing_code": "AAAA-AAAA", "device_id": "d"}).status_code for _ in range(4)]
        assert codes == [404, 404, 404, 429]


def test_permanent_code_is_bound_to_device(client):
    r = client.post("/v1/admin/pairing-codes", headers=AUTH, json={"permanent": True, "device_id": "dev_p"}).json()
    code = r["pairing_code"]
    assert client.post("/v1/devices/pair", json={"pairing_code": code, "device_id": "other"}).status_code == 404
    assert client.post("/v1/devices/pair", json={"pairing_code": code, "device_id": "dev_p"}).status_code == 200
    assert client.post("/v1/devices/pair", json={"pairing_code": code, "device_id": "dev_p"}).status_code == 200


def claim(c, did="dev_c", code="AB3D-EF7H", secret="a" * 64):
    return c.post("/v1/devices/pair", json={"pairing_code": code, "device_id": did, "claim": "device", "device_secret": secret})


def test_claim_off_by_default(client):
    r = claim(client)
    assert r.status_code == 403 and r.json()["error"] == "claim_closed"


def test_claim_first_then_verifier(settings):
    settings.claim_mode = "first"
    with TestClient(create_app(settings)) as c:
        assert claim(c).status_code == 200
        assert claim(c, did="dev_other").status_code == 403           # first mode: only one
        assert claim(c).status_code == 200                              # same code and secret again
        assert claim(c, code="ZZZZ-ZZZZ").status_code == 404           # wrong code for a claimed device
        assert claim(c, secret="b" * 64).status_code == 404            # wrong device secret


def test_claim_allow_list(settings):
    settings.claim_mode = "open"
    settings.claim_device_ids = ["dev_ok"]
    with TestClient(create_app(settings)) as c:
        assert claim(c, did="dev_no").status_code == 403
        assert claim(c, did="dev_ok").status_code == 200
