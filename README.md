# Sarandip office server

The open server for [Sarandip](https://github.com/luciocs/sarandip-device) office devices. A device listens for a wake
word on the device itself, records only after the wake word, a button or a touch pad, and sends the question here.
This server transcribes it with the speech provider you choose, hands the text to **your own agent**, and plays the
answer back on the device.

```mermaid
flowchart LR
  dev["Sarandip device"] -- "HTTPS turn (wake clip + question WAV)" --> srv["office server"]
  srv --> stt["STT provider (pluggable)"]
  stt --> hook["decision hook (pass-through)"]
  hook --> agent["your agent: webhook or adapter"]
  agent -- "reply now, or POST /bloco/reply later" --> srv
  srv --> tts["TTS provider (pluggable)"]
  tts -- "WAV in the response, or PCM over the WebSocket" --> dev
```

- Speaks the open device protocol `sarandip-ws-1`, the same one the firmware in
  [`sarandip-device`](https://github.com/luciocs/sarandip-device) uses (see [docs/PROTOCOL-SUPPORT.md](docs/PROTOCOL-SUPPORT.md)).
- One company, one process, SQLite. Python 3.11+, FastAPI. A small code base you can read in an afternoon.
- Speech providers: `fake` (offline, for a first run), `openai`, `elevenlabs`, or your own class.
- Agents: a signed JSON webhook to any HTTPS endpoint, or your own adapter class. Nothing here assumes a
  particular agent product.
- **Audio and transcripts are never written to disk.** The database holds device token hashes, pairing codes and turn
  ids with a status. [Privacy invariants](#privacy) are tested.

## Open core: what is open and what is paid

Sarandip is open core. This repository, the [device firmware and cases](https://github.com/luciocs/sarandip-device)
and the [home server](https://github.com/luciocs/sarandip-casa-server) are open. You can build the device, run this
server for your company and connect any agent, without paying us anything.

| | Open (this repository, AGPL-3.0) | Paid (Sarandip hosted service) |
|---|---|---|
| Device protocol, pairing, revoke, OTA-compatible endpoints | yes | yes |
| Speech-to-text and text-to-speech providers | yes, pluggable | managed, tuned |
| Hand-off to your agent (webhook / adapter) | yes | yes |
| **Decision model: what is company business and what is dropped** | a pass-through hook ([`decide.py`](src/sarandip_office/decide.py)) that forwards everything | **a model tuned per company** |
| Many rooms, many offices, fleet management and an admin panel | no (one process, no panel) | yes |
| Consent, retention and audit tooling | no | yes |
| Integration with the company's knowledge base ("company brain") | no | yes |
| Hosting, updates, monitoring, support, ready-made devices | self-hosted | yes |

In short: the **hosted layer** (many rooms, admin, privacy tooling, integrations, operations) and the **per-company
decision model** are what we charge for. Everything needed to run a single office device against your own agent is
here. The hook is real: `SARANDIP_DECIDER=your_package:YourClass` lets you plug in your own filter.

## Quick start (no keys needed)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # then set SARANDIP_ADMIN_TOKEN to something random (16+ characters)
set -a && . ./.env && set +a
pytest                          # 40 tests, offline
sarandip-office                 # listens on 127.0.0.1:8741
```

The development defaults use the offline `fake` speech providers and the `echo` agent, which speaks the transcript
back. With real devices you need real providers and an agent; set them in `.env`.

Create a pairing code and pair a device (the firmware does the second call itself from its setup page):

```bash
curl -s -X POST http://127.0.0.1:8741/v1/admin/pairing-codes -H "Authorization: Bearer $SARANDIP_ADMIN_TOKEN"
# {"pairing_code":"AB3D-EF7H","expires_in":600, ...}
```

Try an agent locally: `python3 scripts/webhook_sink.py` and set `SARANDIP_AGENT_ADAPTER=webhook`,
`SARANDIP_AGENT_WEBHOOK_URL=http://127.0.0.1:8742/hook` (https is required in prod).

## Run for real

1. Pick providers and an agent ([docs/agent-adapters.md](docs/agent-adapters.md)); set `SARANDIP_ENV=prod`. In prod
   the server refuses to start on missing or weak secrets, `fake` providers, the `echo` agent or a non-https base URL.
2. `docker compose up -d --build`, then put a TLS reverse proxy in front ([docs/deploy.md](docs/deploy.md)).
   The device firmware only talks to `https://` servers.
3. Create a pairing code, join the device's `Sarandip-Setup` Wi-Fi, enter the code and your server URL.

## Configuration

Everything is an environment variable; [`.env.example`](.env.example) lists them all with placeholders. Secrets are
never read from files in the repository.

## Privacy

- Capture happens on the device, only after the wake word, the button or the touch pad. The firmware keeps ambient
  listening off and the mute switch always wins. This server cannot turn ambient listening on.
- Audio is processed in memory. Transcripts go to your agent and to nowhere else; they are not stored or logged.
- A turn row is an id and a status, swept after a day. Replies are held only while the TTS runs.
- Webhooks are HMAC-signed; reply links are turn-scoped and expire (`SARANDIP_REPLY_TTL_S`, default 15 minutes).
- Whatever your agent and speech providers do with the text is governed by *their* terms, and so is your legal basis
  for recording people at work. Tell the people in the room.

## Layout

```
src/sarandip_office/  app.py (routes), hub.py (WebSocket), providers.py, adapters.py, decide.py, store.py, security.py
tests/                offline tests, no network
scripts/              webhook_sink.py, a toy agent
docs/                 protocol coverage, agent adapters, deployment, CLA
```

## License

GNU AGPL-3.0-only (see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE)). If you run a modified version as a network
service, the AGPL requires you to offer your users the source of your modified version. Contributions need the
[CLA](docs/CLA.md) (see [CONTRIBUTING.md](CONTRIBUTING.md)). The name and logo are covered by
[TRADEMARKS.md](TRADEMARKS.md).
