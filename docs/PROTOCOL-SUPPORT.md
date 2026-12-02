# Protocol coverage

This server implements the device-facing protocol **`sarandip-ws-1`** used by the firmware in
[`sarandip-device`](https://github.com/luciocs/sarandip-device). The wire document is
[`PROTOCOL.md`](https://github.com/luciocs/sarandip-casa-server/blob/main/PROTOCOL.md) in `sarandip-casa-server`
(Apache-2.0). This page lists what the office server implements from it, and where it differs.

| Section | Endpoint | Status |
|---|---|---|
| 2.1 | `POST /v1/admin/pairing-codes` (short-lived and permanent per device), `DELETE` | create: yes. `DELETE` of a code: not implemented (codes expire; use revoke) |
| 2.2 | `POST /v1/devices/pair`, including on-device claim codes | yes. Claim mode is **off** by default here (`SARANDIP_CLAIM_MODE=first\|open`, `SARANDIP_CLAIM_DEVICE_IDS`) |
| 2 | `POST /v1/admin/devices/revoke`, `GET/DELETE /v1/admin/claims` | yes |
| 3 | `X-Device-Token`, `X-Device-Id`, `Authorization: Bearer` | yes (constant-time, hashes only) |
| 4 | `GET /bloco/config` | yes. `ambient_listen` is `off` unless the operator opted that device in (see below) |
| 5 | `POST /bloco/wake-log` | accepted, nothing stored |
| 6 | `POST /bloco/turn` | yes: multipart `wake` + `audio`, or a single `audio/wav` body for button turns; 1 MiB and 15 s limits; `200` streamed WAV, `204`, `400/401/413/415/502` |
| 7 | `GET /v1/devices/stream` WebSocket | yes: `hello`/`hello_ack`, `heartbeat`, `mute`/`unmute`, `ping`/`pong`, `tts_start` + binary PCM + `tts_end`, `tts_played`, `tts_dropped`, close codes `4000`, `4400`, `4403`, and `401` before upgrade |
| 7 | server-initiated welcome message | not implemented |
| 7 | automatic resend after `tts_dropped` (`busy_turn`) | not implemented: the turn is marked `dropped` and your agent may `POST /bloco/reply` for it again |
| 8 | `POST /bloco/reply` | yes: Bearer `SARANDIP_REPLY_SECRET`, or the turn-scoped `reply_url` token |
| 9 | `GET /v1/devices/status` | yes |
| 10 | clock fields in the agent request | yes (`timezone`, `local_date`, `weekday`, `local_time`, `utc_offset`, `local_datetime`) |
| 10 | fast-path memory / "routine" LLM | not included. Your agent answers |
| 14 | firmware hosting and signing | not included: `GET /bloco/ota` always answers `204` (nothing to install) and `POST /bloco/ota/status` answers `204` |

Differences from the home server: single process with SQLite instead of Cloudflare Durable Objects, and no fast LLM
in the turn path. A turn is `STT -> decision hook -> your agent`. If your agent answers inside the webhook response,
the device speaks that answer immediately; otherwise the device speaks `SARANDIP_ACK_TEXT` and your agent answers
later through `reply_url`.

## Ambient listening (additive)

`POST /bloco/ambient` is the ambient uplink the firmware already speaks (its code is in `sarandip-device`, behind the
`sarandip-s3-ambient` build). It is **opt-in per device**: the server lists the device in `SARANDIP_AMBIENT_DEVICE_IDS`
and `SARANDIP_AMBIENT_ACK_CONSENT=true`; otherwise it answers `403 ambient_disabled` and `/bloco/config` says
`ambient_listen: "off"`. For an opted-in device the config says `ambient_listen: "on"`, `ambient_enabled: 1`,
`max_utterance_ms: 8000`, `max_bytes: 2000000`.

- Request: one WAV (PCM16 mono 16 kHz, at most 8 s and 2 MB), `X-Device-Token` required.
- Response `200`: `{"ok": true, "decision": "...", "reason_code": "..."}`. Decisions: `forwarded`, `dropped_decider`,
  `discarded_empty`, `discarded_silence`, `forward_failed`, and `dropped_muted` / `dropped_paused`, which make the
  device stop capturing and show the pause ring. The response never carries text. `401`, `403`, `400`, `413`, `502` as
  for turns.
- Mute: segments from a device that reported `mute` over the WebSocket are refused before transcription. Pause:
  `POST /v1/admin/devices/pause` (admin) sets `paused`, pushes `led_state: muted` over the WebSocket (and `idle_off` on
  resume), and answers `error: paused_by_admin` if the device sends `unmute`.
- The device's pause probe (100 ms of digital silence) gets `discarded_silence` once the pause is lifted.
- `GET /v1/devices/status` also reports `ambient` and `paused`.

Not implemented: the asynchronous `202 queued` variant of the ambient contract (the answer is always synchronous).
