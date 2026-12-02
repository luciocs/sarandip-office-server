# Sarandip office server

The open server for [Sarandip](https://github.com/luciocs/sarandip-device) office devices. A device listens for a wake
word on the device itself, records after the wake word, a button or a touch pad, and sends the question here.
This server transcribes it with the speech provider you choose, hands the text to **your own agent**, and plays the
answer back on the device. Optionally, and only after you opt in device by device, a device can also send
**ambient** speech segments ([Ambient listening](#ambient-listening-opt-in)); those are transcribed and passed to your
decision hook and your agent, with no audio back.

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
- **Audio and transcripts are never written to disk.** The database holds device token hashes, pairing codes, turn
  ids with a status and a pause flag. [Privacy invariants](#privacy) are tested.

## Open core: what is open and what is paid

Sarandip is open core. This repository, the [device firmware and cases](https://github.com/luciocs/sarandip-device)
and the [home server](https://github.com/luciocs/sarandip-casa-server) are open. You can build the device, run this
server for your company and connect any agent, without paying us anything.

| | Open (this repository, AGPL-3.0) | Paid (Sarandip hosted service) |
|---|---|---|
| Device protocol, pairing, revoke, OTA-compatible endpoints | yes | yes |
| Speech-to-text and text-to-speech providers | yes, pluggable | managed, tuned |
| Hand-off to your agent (webhook / adapter) | yes | yes |
| Ambient listening: segments from devices you opted in, with LED indicator, mute and pause | yes, **off by default**, per device | yes, with managed consent and retention settings |
| **Decision model: what is company business and what is dropped** | a hook ([`decide.py`](src/sarandip_office/decide.py)) with a pass-through and a keyword rule as examples: no relevance model, no prompts, no eval | **a model tuned per company** (relevance filter, discards the rest) |
| Many rooms, many offices, fleet management and an admin panel | no (one process, no panel) | yes |
| Consent, retention and audit tooling | no | yes |
| Integration with the company's knowledge base ("company brain") | no | yes |
| Hosting, updates, monitoring, support, ready-made devices | self-hosted | yes |

In short: the **hosted layer** (many rooms, admin, privacy tooling, integrations, operations) and the **per-company
decision model** are what we charge for. Everything needed to run a single office device against your own agent,
ambient listening included, is here. The hook is real: `SARANDIP_DECIDER=your_package:YourClass` lets you plug in
your own filter. A hosted Sarandip filter exists for the case where ambient audio should not simply be forwarded
([how to plug in your own](docs/agent-adapters.md#the-decision-hook)).

## Quick start (no keys needed)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # then set SARANDIP_ADMIN_TOKEN to something random (16+ characters)
set -a && . ./.env && set +a
pytest                          # offline, no keys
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

## Ambient listening (opt-in)

Ambient listening means a device sends speech it was **not** asked to listen to: no wake word, button or touch.
It is the most privacy-sensitive thing this project does, so it is off by default and takes three deliberate steps:

1. **Firmware.** Build the device firmware with ambient allowed (`pio run -e sarandip-s3-ambient`, i.e.
   `-DSARANDIP_AMBIENT_ALLOWED=1`). A stock build ignores every server key and never captures ambient audio.
2. **Server, per device.** List the device: `SARANDIP_AMBIENT_DEVICE_IDS=dev_office01` (names only; `*` is refused).
3. **Server, consent statement.** `SARANDIP_AMBIENT_ACK_CONSENT=true`. The server refuses to start with devices
   listed and no confirmation. Setting it means you have read the notes below and informed the people in the room.

Then `GET /bloco/config` tells that device `ambient_listen: "on"`; every other device stays `"off"`.

What the system does while it is on:

- **Visible indicator.** The firmware breathes the LED ring whenever ambient is enabled and the device is not muted or
  paused, and no server setting can dim or blank it (brightness has a floor, the disabled-LED mask is ignored).
  Turns still show their own colours.
- **Mute wins.** The physical mute switch stops capture on the device; the server also refuses segments from a muted
  device (`dropped_muted`) before transcribing them.
- **Pause.** `POST /v1/admin/devices/pause {"device_id": "...", "paused": true}` stops capture for that device: the
  ring turns to the red pause pattern, segments get `dropped_paused`, and the device cannot lift an admin pause.
  Resume with `"paused": false`. Removing the device from the list takes effect when it next fetches its config
  (within 5 minutes; use pause for an immediate stop).
- **Nothing written to disk.** Segments live in the device's RAM and in this server's memory while they are
  transcribed. They create no database row and no file; the transcript is passed to the decision hook and the agent and
  is not logged. The response to the device carries only a coarse code (`forwarded`, `dropped_decider`,
  `discarded_empty`, `dropped_muted`, ...).
- **Decision hook.** Each transcript goes through `Decider.decide(utterance)` with `source="ambient"` before it can reach
  your agent. The default is **pass-through: it forwards everything the room says.** `SARANDIP_DECIDER=keywords` with
  `SARANDIP_DECIDER_KEYWORDS=printer,ticket` is a small rule example. Write your own with
  `SARANDIP_DECIDER=your_package:YourClass` ([guide](docs/agent-adapters.md#the-decision-hook)). Sarandip's per-company
  relevance model is **not** in this repository; a hosted filter exists for teams that want it.
- Segments are at most 8 s, 16 kHz mono; the agent gets `source: "ambient"` and no reply link, and any answer it
  returns is ignored.

### Consent and recording laws

This is general information, not legal advice, and it is not complete. Laws on recording and processing speech differ by
country, state, workplace and context, and they change. Ask a qualified lawyer, and your data protection officer if you
have one, before switching ambient listening on anywhere people other than you are present.

- **Data protection (for example LGPD in Brazil, GDPR in the EU and UK).** Speech and transcripts are personal data,
  and can include sensitive data. Rules of this kind typically ask for a lawful basis for each purpose, a clear notice to
  the people affected, collecting no more than needed, limited retention, security measures, and ways for people to
  exercise their rights. Consent in the workplace is often hard to show as freely given; some bases need an assessment.
  Processors you use for transcription and for your agent usually need an agreement, and transfers abroad may have
  conditions. Some regimes expect an impact assessment for systematic monitoring.
- **Recording and interception laws.** Some places allow recording a conversation if **one party** to it consents
  (often the person recording, if they take part); others need **all parties** ("two-party" or "all-party" consent), and
  some treat recording conversations you are not part of as interception regardless. A device that listens to a room
  records conversations among people who may not have agreed. The rules also differ for audio in public versus private
  spaces, for visitors and for remote participants.
- **Workplace rules.** Works councils, unions, employment contracts and sector rules can add their own requirements.

Practical habits that help in any jurisdiction: tell everyone in the room before you switch it on, put a notice where
people can see it, keep the ring visible, say what is done with the text and for how long, give an easy way to pause or
turn it off (the mute switch and the pause call exist for that), keep the decision hook strict, and review your agent's
own storage and retention. The authors give no warranty, and you are responsible for how you deploy this software (see
the license).

## Configuration

Everything is an environment variable; [`.env.example`](.env.example) lists them all with placeholders. Secrets are
never read from files in the repository.

## Privacy

- By default capture happens on the device only after the wake word, the button or the touch pad. Ambient listening is
  off unless you opt a device in as described above; the mute switch always wins and a visible indicator is on while it
  runs.
- Audio is processed in memory. Transcripts go to your decision hook and your agent and to nowhere else; they are not
  stored or logged.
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
