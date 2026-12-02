# SPDX-License-Identifier: AGPL-3.0-only
"""FastAPI application: device protocol sarandip-ws-1, single tenant, no persisted audio or text."""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse

from sarandip_office import __version__
from sarandip_office.adapters import AgentAdapter, AgentTurn, build_adapter
from sarandip_office.audio import (
    AudioError,
    parse_multipart,
    parse_wav,
    pcm_duration_ms,
    peak,
    resample_linear,
    streaming_wav_header,
)
from sarandip_office.decide import Decider, Utterance, load_decider, safe_reason
from sarandip_office.hub import DeviceConn, Hub
from sarandip_office.providers import ProviderError, STTProvider, TTSProvider, build_stt, build_tts
from sarandip_office.security import (
    DEVICE_ID_RE,
    check_reply_token,
    equal,
    new_turn_id,
    reply_token,
)
from sarandip_office.settings import Settings, is_weak_secret
from sarandip_office.store import Store

log = logging.getLogger("sarandip_office")

MAX_TURN_BODY = 1 << 20  # 1 MiB
MAX_QUESTION_MS = 15_000
MAX_AMBIENT_MS = 8_000          # device contract: an ambient segment is at most 8 s
MAX_AMBIENT_BYTES = 2_000_000


def _err(http_status: int, code: str, **extra) -> JSONResponse:
    return JSONResponse({"error": code, **extra}, status_code=http_status)


class RateLimiter:
    def __init__(self, maximum: int, window_s: int) -> None:
        self.max, self.window = maximum, window_s
        self.hits: dict[str, deque[float]] = defaultdict(deque)
        self.lock = threading.Lock()

    def hit(self, key: str) -> int:
        """Return 0 if allowed, else seconds to wait."""
        now = time.time()
        with self.lock:
            q = self.hits[key]
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= self.max:
                return max(1, int(q[0] + self.window - now))
            q.append(now)
            return 0


def create_app(
    settings: Settings | None = None,
    *,
    stt: STTProvider | None = None,
    tts: TTSProvider | None = None,
    adapter: AgentAdapter | None = None,
    decider: Decider | None = None,
    store: Store | None = None,
) -> FastAPI:
    s = settings or Settings.from_env()
    s.validate()
    stt = stt or build_stt(s)
    tts = tts or build_tts(s)
    adapter = adapter or build_adapter(s)
    decider = decider or load_decider(s.decider, s)
    store = store or Store(s.database_path)
    hub = Hub()
    limiter = RateLimiter(s.pair_rate_max, s.pair_rate_window_s)
    # Without a configured reply secret (dev only) tokens live as long as this process.
    reply_secret = s.reply_secret if not is_weak_secret(s.reply_secret) else secrets.token_urlsafe(32)
    try:
        zone = ZoneInfo(s.timezone)
    except ZoneInfoNotFoundError:
        zone = ZoneInfo("UTC")

    app = FastAPI(title="Sarandip office server", version=__version__, docs_url=None, redoc_url=None)
    app.state.settings, app.state.store, app.state.hub = s, store, hub
    app.state.stt, app.state.tts, app.state.adapter, app.state.decider = stt, tts, adapter, decider

    # ---- helpers -------------------------------------------------------------------------------
    def base_url(request: Request) -> str:
        if s.public_base_url:
            return s.public_base_url
        return f"{request.url.scheme}://{request.headers.get('host', request.url.netloc)}"

    def device_token(headers) -> str | None:
        for name in ("x-device-token",):
            v = headers.get(name)
            if v:
                return v.strip()
        auth = headers.get("authorization") or ""
        return auth[7:].strip() or None if auth.lower().startswith("bearer ") else None

    def auth_device(headers) -> dict | None:
        token = device_token(headers)
        if not token:
            return None
        dev = store.device_for_token(token)
        if dev is None:
            return None
        claimed = headers.get("x-device-id")
        if claimed and claimed != dev["device_id"]:
            return None
        return dev

    def is_admin(headers) -> bool:
        auth = headers.get("authorization") or ""
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        return bool(token) and not is_weak_secret(s.admin_token) and equal(token, s.admin_token)

    def clock_fields() -> dict:
        now = datetime.now(timezone.utc)
        local = now.astimezone(zone)
        off = local.strftime("%z")
        return {
            "spoken_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "timezone": str(zone),
            "local_date": local.strftime("%Y-%m-%d"),
            "weekday": local.strftime("%A"),
            "local_time": local.strftime("%H:%M"),
            "utc_offset": f"{off[:3]}:{off[3:]}" if off else "+00:00",
            "local_datetime": local.strftime("%A, %d %B %Y, %H:%M"),
        }

    def wav_response(pcm: bytes, route: str, late: bool | None, turn_id: str | None = None) -> StreamingResponse:
        headers = {
            "X-Sarandip-Led": "speaking",
            "X-Sarandip-Sample-Rate": "16000",
            "X-Sarandip-Route": route,
            "X-Sarandip-Audio-Ms": str(pcm_duration_ms(pcm, 16000)),
        }
        if late is not None:
            headers["X-Sarandip-Late-Reply"] = "1" if late else "0"
        if turn_id:
            headers["X-Sarandip-Turn-Id"] = turn_id

        def chunks():
            yield streaming_wav_header(16000)
            yield pcm

        return StreamingResponse(chunks(), media_type="audio/wav", headers=headers)

    def speak(text: str) -> bytes:
        pcm, rate = tts.synthesize(text, s.language)
        return resample_linear(pcm, rate, 16000) if rate != 16000 else pcm

    # ---- health --------------------------------------------------------------------------------
    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "version": __version__}

    # ---- pairing -------------------------------------------------------------------------------
    @app.post("/v1/admin/pairing-codes")
    async def create_pairing_code(request: Request):
        if not is_admin(request.headers):
            return _err(401, "unauthorized")
        try:
            raw = await request.body()
            body = json.loads(raw) if raw.strip() else {}
        except ValueError:
            return _err(400, "bad_json")
        if not isinstance(body, dict):
            return _err(400, "bad_request")
        store.sweep_codes()
        if body.get("permanent"):
            did = body.get("device_id")
            if not isinstance(did, str) or not DEVICE_ID_RE.match(did):
                return _err(400, "bad_request")
            code = store.create_pairing_code(0, did, permanent=True)
            return {"pairing_code": code, "device_id": did, "permanent": True}
        try:
            ttl = int(body.get("ttl_s", 600))
        except (TypeError, ValueError):
            return _err(400, "bad_request")
        ttl = max(60, min(3600, ttl))
        code = store.create_pairing_code(ttl)
        return {"pairing_code": code, "expires_in": ttl,
                "expires_at": datetime.fromtimestamp(time.time() + ttl, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")}

    @app.post("/v1/devices/pair")
    async def pair(request: Request):
        ip = request.client.host if request.client else "?"
        wait = limiter.hit(ip)
        if wait:
            r = _err(429, "rate_limited")
            r.headers["Retry-After"] = str(wait)
            return r
        try:
            body = json.loads(await request.body() or b"{}")
        except ValueError:
            return _err(400, "bad_json")
        if not isinstance(body, dict):
            return _err(400, "bad_request")
        code, did = body.get("pairing_code"), body.get("device_id")
        if not isinstance(code, str) or not code or not isinstance(did, str) or not DEVICE_ID_RE.match(did):
            return _err(400, "bad_request")
        fw = body.get("fw_version") if isinstance(body.get("fw_version"), str) else None
        status = store.redeem_pairing_code(code, did)
        paired_by = "admin_code"
        if status == "unknown":
            # on-device code: device claim (trust on first use), see docs/PROTOCOL-SUPPORT.md
            secret = body.get("device_secret") if isinstance(body.get("device_secret"), str) else None
            if secret is not None and not (32 <= len(secret) <= 128 and secret.isprintable()):
                return _err(400, "bad_request")
            if store.claim_for(did) is not None:
                if not store.check_claim(did, code, secret):
                    return _err(404, "unknown_code")
            elif body.get("claim") == "device":
                dev = store.device(did)
                allowed = s.claim_mode in ("first", "open")
                if s.claim_mode == "first" and (store.claim_count() or store.device_count()):
                    allowed = False
                if s.claim_device_ids and did not in s.claim_device_ids:
                    allowed = False
                if s.claim_mode == "off" or (dev and dev["paired_by"] == "admin_code" and not dev["revoked"]):
                    allowed = False
                if not allowed:
                    return _err(403, "claim_closed")
                store.add_claim(did, code, secret)
            else:
                return _err(404, "unknown_code")
            paired_by = "claim"
        elif status == "expired":
            return _err(410, "expired")
        elif status == "used":
            return _err(410, "used")
        token = store.issue_token(did, fw, paired_by)
        await hub.close_device(did, 4000)  # the device reconnects with the new token
        base = base_url(request)
        return {"device_id": did, "token": token, "base_url": base,
                "ws_url": base.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/v1/devices/stream",
                "tz": str(zone)}

    @app.post("/v1/admin/devices/revoke")
    async def revoke(request: Request):
        if not is_admin(request.headers):
            return _err(401, "unauthorized")
        try:
            body = json.loads(await request.body() or b"{}")
        except ValueError:
            return _err(400, "bad_json")
        did = body.get("device_id") if isinstance(body, dict) else None
        if not isinstance(did, str) or not store.revoke(did):
            return _err(404, "unknown_device")
        await hub.close_device(did, 4403)
        return {"revoked": True}

    @app.get("/v1/admin/claims")
    def list_claims(request: Request):
        if not is_admin(request.headers):
            return _err(401, "unauthorized")
        return {"claims": store.list_claims()}

    @app.delete("/v1/admin/claims")
    async def forget_claim(request: Request):
        if not is_admin(request.headers):
            return _err(401, "unauthorized")
        try:
            body = json.loads(await request.body() or b"{}")
        except ValueError:
            return _err(400, "bad_json")
        did = body.get("device_id") if isinstance(body, dict) else None
        if not isinstance(did, str) or not store.forget_claim(did):
            return _err(404, "unknown_device")
        return {"forgotten": True}

    # ---- device HTTP ---------------------------------------------------------------------------
    def ambient_on(device_id: str) -> bool:
        """Ambient listening is opt-in per device: listed explicitly AND the consent statement is confirmed."""
        return s.ambient_ack_consent and device_id in s.ambient_device_ids

    @app.get("/bloco/config")
    def config(request: Request):
        dev = auth_device(request.headers)
        if dev is None:
            return _err(401, "device token rejected")
        base = base_url(request)
        ws = base.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        amb = ambient_on(dev["device_id"])
        out = {
            "backend": "sarandip", "wake_word": s.wake_word, "wake_display": s.wake_display,
            "sample_rate": 16000, "channels": 1, "bits": 16,
            "turn_url": f"{base}/bloco/turn", "wake_log_url": f"{base}/bloco/wake-log",
            "ws_url": f"{ws}/v1/devices/stream",
            "token_header": "X-Device-Token", "device_id_header": "X-Device-Id", "auth_required": True,
            "ws_enabled": 1, "ws_mute_events": 1, "ws_wake": 0, "turn_uplink": "http",
            "ambient_listen": "on" if amb else "off", "ambient_enabled": 1 if amb else 0,
            "follow_up_enabled": False, "barge_in": "off",
            "late_reply": "ws", "reply_audio": {"format": "pcm_s16le", "sample_rate": 16000, "frame_bytes": 8192},
            "protocol": "sarandip-ws-1", "tz": str(zone),
            "ota_auto": "on", "ota_url": f"{base}/bloco/ota",
        }
        if amb:  # limits of the ambient contract; the device keeps its own LED indicator on while this is "on"
            out.update({"max_utterance_ms": MAX_AMBIENT_MS, "max_bytes": MAX_AMBIENT_BYTES, "ambient_auth_required": True})
        return out

    @app.post("/bloco/wake-log", status_code=204)
    async def wake_log(request: Request):
        if auth_device(request.headers) is None:
            return _err(401, "device token rejected")
        return Response(status_code=204)  # nothing is stored

    @app.get("/bloco/ota")
    def ota(request: Request):
        if auth_device(request.headers) is None:
            return _err(401, "device token rejected")
        return Response(status_code=204)  # this server does not host firmware

    @app.post("/bloco/ota/status")
    async def ota_status(request: Request):
        if auth_device(request.headers) is None:
            return _err(401, "device token rejected")
        return Response(status_code=204)

    @app.post("/bloco/turn")
    async def turn(request: Request):
        dev = auth_device(request.headers)
        if dev is None:
            return _err(401, "device token rejected")
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_TURN_BODY:
            return _err(413, "too_large")
        body = await request.body()
        if len(body) > MAX_TURN_BODY:
            return _err(413, "too_large")
        ctype = request.headers.get("content-type", "")
        trigger = request.headers.get("x-sarandip-trigger", "wake")
        try:
            if ctype.lower().startswith("multipart/form-data"):
                parts = parse_multipart(ctype, body)
                if "audio" not in parts:
                    return _err(400, "missing_audio")
                if trigger == "wake" and "wake" not in parts:
                    return _err(400, "missing_wake")
                blob = parts["audio"]
            elif ctype.lower().startswith(("audio/wav", "audio/x-wav", "audio/wave")) and trigger != "wake":
                blob = body
            elif ctype.lower().startswith(("audio/wav", "audio/x-wav", "audio/wave")):
                return _err(400, "missing_wake")
            else:
                return _err(415, "unsupported_media_type")
            rate, _ch, pcm = parse_wav(blob)
        except AudioError as exc:
            return _err(400, "bad_audio", detail=str(exc))
        if rate != 16000:
            return _err(400, "bad_audio", detail="wav must be 16 kHz mono PCM16")
        if pcm_duration_ms(pcm, 16000) > MAX_QUESTION_MS:
            return _err(413, "too_long")
        return await run_in_threadpool(handle_turn, request, dev, pcm)

    def handle_turn(request: Request, dev: dict, pcm: bytes):
        try:
            heard = stt.transcribe(pcm, 16000, s.language)
        except ProviderError:
            return _err(502, "stt_failed")
        text = heard.text.strip()
        if len(text) < 2:
            return Response(status_code=204)
        turn_id = new_turn_id()
        decision = decider.decide(Utterance(text, dev["device_id"], s.language, turn_id))
        if not decision.forward:
            return Response(status_code=204, headers={"X-Sarandip-Route": "silent"})
        expires = int(time.time()) + s.reply_ttl_s
        agent_turn = AgentTurn(
            text=text, turn_id=turn_id, device_id=dev["device_id"], language=s.language, source="device",
            reply_url=f"{base_url(request)}/bloco/reply?t={reply_token(reply_secret, turn_id, dev['device_id'], expires)}",
            **clock_fields(),
        )
        store.sweep_turns(86400)
        store.add_turn(turn_id, dev["device_id"])
        try:
            result = adapter.send(agent_turn)
        except Exception:  # an adapter bug must not break the device
            log.exception("agent adapter failed")
            result = None
        try:
            if result is not None and result.accepted and result.reply_text:
                store.set_turn_status(turn_id, "played")
                return wav_response(speak(result.reply_text), "fast", False)
            if result is not None and result.accepted:
                return wav_response(speak(s.ack_text), "routine", True, turn_id)
            store.set_turn_status(turn_id, "dropped")
            return wav_response(speak(s.agent_failed_text), "routine_failed", False, turn_id)
        except ProviderError:
            return _err(502, "tts_failed")

    # ---- ambient listening (opt-in per device) -------------------------------------------------
    def ambient_reply(decision: str, reason: str = "") -> dict:
        # Coarse codes only. The response never carries text from the segment.
        return {"ok": True, "decision": decision, "reason_code": reason or decision}

    @app.post("/bloco/ambient")
    async def ambient(request: Request):
        """One speech segment (WAV, 16 kHz mono, <= 8 s) captured on the device while it shows its listening
        indicator. Refused unless the operator opted this device in; never stored."""
        dev = auth_device(request.headers)
        if dev is None:
            return _err(401, "device token rejected")
        if not ambient_on(dev["device_id"]):
            return _err(403, "ambient_disabled")
        if dev["paused"]:
            return ambient_reply("dropped_paused", "paused")
        conn = hub.get(dev["device_id"])
        if conn is not None and conn.muted:
            return ambient_reply("dropped_muted", "muted")
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_AMBIENT_BYTES:
            return _err(413, "too_large")
        body = await request.body()
        if len(body) > MAX_AMBIENT_BYTES:
            return _err(413, "too_large")
        try:
            rate, _ch, pcm = parse_wav(body)
        except AudioError as exc:
            return _err(400, "bad_audio", detail=str(exc))
        if rate != 16000:
            return _err(400, "bad_audio", detail="wav must be 16 kHz mono PCM16")
        if pcm_duration_ms(pcm, 16000) > MAX_AMBIENT_MS + 250:
            return _err(413, "too_long")
        return await run_in_threadpool(handle_ambient, request, dev, pcm)

    def handle_ambient(request: Request, dev: dict, pcm: bytes):
        if peak(pcm) < 16:  # digital silence (the device's pause probe): nothing to transcribe
            return ambient_reply("discarded_silence")
        try:
            heard = stt.transcribe(pcm, 16000, s.language)
        except ProviderError:
            return _err(502, "stt_failed")
        text = heard.text.strip()
        if len(text) < 2:
            return ambient_reply("discarded_empty")
        segment_id = "a_" + secrets.token_hex(8)
        decision = decider.decide(Utterance(text, dev["device_id"], s.language, segment_id, "ambient"))
        if not decision.forward:
            return ambient_reply("dropped_decider", safe_reason(decision.reason))
        agent_turn = AgentTurn(
            text=text, turn_id=segment_id, device_id=dev["device_id"], language=s.language, source="ambient",
            reply_url="", reply_auth="none", **clock_fields(),
        )
        try:
            result = adapter.send(agent_turn)  # a reply, if any, is ignored: ambient has no audio back
        except Exception:
            log.exception("agent adapter failed")
            result = None
        if result is None or not result.accepted:
            return ambient_reply("forward_failed")
        return ambient_reply("forwarded", safe_reason(decision.reason))

    @app.post("/v1/admin/devices/pause")
    async def pause(request: Request):
        """Pause or resume ambient capture for one device (a room pause). Connected devices are told at once."""
        if not is_admin(request.headers):
            return _err(401, "unauthorized")
        try:
            body = json.loads(await request.body() or b"{}")
        except ValueError:
            return _err(400, "bad_json")
        did = body.get("device_id") if isinstance(body, dict) else None
        flag = body.get("paused", True) if isinstance(body, dict) else True
        if not isinstance(did, str) or not isinstance(flag, bool) or not store.set_paused(did, flag):
            return _err(404, "unknown_device")
        conn = hub.get(did)
        if conn is not None and conn.hello:
            await conn.ws.send_text(json.dumps({"v": 1, "type": "led_state", "state": "muted" if flag else "idle_off"}))
        return {"paused": flag}

    # ---- agent -> device -----------------------------------------------------------------------
    @app.post("/bloco/reply")
    async def reply(request: Request):
        try:
            body = json.loads(await request.body() or b"{}")
        except ValueError:
            return _err(400, "bad_json")
        if not isinstance(body, dict):
            return _err(400, "bad_request")
        turn_id, did, text = body.get("turn_id"), body.get("device_id"), body.get("text")
        if not (isinstance(turn_id, str) and isinstance(did, str) and isinstance(text, str) and text.strip()):
            return _err(400, "bad_request")
        text = text.strip()[:500]
        auth = request.headers.get("authorization") or ""
        bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        ok = bool(bearer) and not is_weak_secret(s.reply_secret) and equal(bearer, s.reply_secret)
        if not ok:
            t = request.query_params.get("t", "")
            ok = bool(t) and check_reply_token(reply_secret, t, did) == turn_id
        if not ok:
            return _err(401, "unauthorized")
        row = store.turn(turn_id, did)
        if row is None:
            return _err(404, "unknown_turn", status="unknown_turn")
        if time.time() - row["created_at"] > s.reply_ttl_s:
            return _err(410, "expired", status="expired")
        if row["status"] in ("delivered", "played"):
            return _err(409, "already_delivered", status="already_delivered")
        try:
            pcm = await run_in_threadpool(speak, text)
        except ProviderError:
            return _err(502, "tts_error", status="tts_error")
        store.set_turn_status(turn_id, "sending")
        status, ms = await hub.send_reply(did, turn_id, pcm)
        if status == "delivered":
            store.set_turn_status(turn_id, "delivered")
            return {"status": "delivered", "audio_ms": ms}
        store.set_turn_status(turn_id, "pending")
        return _err(503 if status == "offline" else 409, status, status=status)

    @app.get("/v1/devices/status")
    def status(request: Request, device_id: str = ""):
        dev = auth_device(request.headers)
        if dev is None:
            if not is_admin(request.headers):
                return _err(401, "unauthorized")
            dev = store.device(device_id) if DEVICE_ID_RE.match(device_id or "") else None
            if dev is None:
                return _err(400, "bad_request")
        conn = hub.get(dev["device_id"])
        return {"device_id": dev["device_id"], "online": bool(conn and conn.hello), "muted": bool(conn and conn.muted),
                "fw": (conn.fw if conn and conn.fw else dev.get("fw_version") or ""),
                "pending": store.pending_turns(dev["device_id"]),
                "ambient": ambient_on(dev["device_id"]), "paused": bool(dev.get("paused"))}

    # ---- WebSocket -----------------------------------------------------------------------------
    @app.websocket("/v1/devices/stream")
    async def stream(ws: WebSocket):
        dev = auth_device(ws.headers)
        if dev is None:
            # No upgrade: answer 401 like the HTTP routes do (falls back to a plain close).
            try:
                await ws.send_denial_response(JSONResponse({"error": "device token rejected"}, status_code=401))
            except Exception:
                await ws.close(code=4401)
            return
        await ws.accept()
        conn = DeviceConn(ws=ws, device_id=dev["device_id"])
        try:
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    break
                if msg.get("bytes") is not None:
                    await ws.send_text(json.dumps({"v": 1, "type": "error", "code": "binary_unsupported"}))
                    continue
                text = msg.get("text") or ""
                if len(text) > 65536:
                    await ws.close(code=1009)
                    break
                try:
                    frame = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(frame, dict):
                    continue
                kind = frame.get("type")
                if not conn.hello:
                    if kind != "hello":
                        await ws.close(code=4400)
                        break
                    if frame.get("device_id") not in (None, conn.device_id):
                        await ws.close(code=4403)
                        break
                    conn.hello = True
                    conn.fw = str(frame.get("fw_version") or "")[:40]
                    await hub.register(conn)
                    await ws.send_text(json.dumps({
                        "v": 1, "type": "hello_ack", "session_id": secrets.token_hex(8),
                        "server": f"sarandip-office/{__version__}", "protocol": "sarandip-ws-1",
                        "reply_audio": "pcm_s16le_16000", "tz": str(zone)}))
                    row = store.device(conn.device_id)
                    if row and row["paused"]:  # an admin paused this device: show the pause on the ring
                        await ws.send_text(json.dumps({"v": 1, "type": "led_state", "state": "muted"}))
                    continue
                if kind == "heartbeat":
                    if "muted" in frame:
                        conn.muted = bool(frame["muted"])
                elif kind == "mute":
                    conn.muted = True
                elif kind == "unmute":
                    conn.muted = False
                    row = store.device(conn.device_id)
                    if row and row["paused"]:
                        await ws.send_text(json.dumps({"v": 1, "type": "error", "code": "paused_by_admin"}))
                elif kind == "ping":
                    await ws.send_text(json.dumps({"v": 1, "type": "pong"}))
                elif kind == "tts_played":
                    tid = frame.get("turn_id")
                    if isinstance(tid, str) and store.turn(tid, conn.device_id):
                        store.set_turn_status(tid, "played")
                elif kind == "tts_dropped":
                    tid = frame.get("turn_id")
                    if isinstance(tid, str) and store.turn(tid, conn.device_id):
                        # The agent may POST /bloco/reply again for this turn (see docs/PROTOCOL-SUPPORT.md).
                        store.set_turn_status(tid, "dropped")
        except WebSocketDisconnect:
            pass
        finally:
            hub.unregister(conn)

    return app
