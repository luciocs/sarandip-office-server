# Connecting your agent

Every accepted turn becomes an `AgentTurn` (see `src/sarandip_office/adapters.py`):

```json
{
  "text": "is the meeting room free",
  "turn_id": "t_89e2cd8cdd4712cb",
  "device_id": "dev_office01",
  "spoken_at": "2026-12-01T21:30:00Z",
  "timezone": "UTC", "local_date": "2026-12-01", "weekday": "Tuesday", "local_time": "21:30",
  "utc_offset": "+00:00", "local_datetime": "Tuesday, 01 December 2026, 21:30",
  "language": "en", "source": "device",
  "reply_url": "https://office.example.com/bloco/reply?t=<turn-scoped token>", "reply_auth": "url"
}
```

Use the clock fields for "today" and "now" instead of converting UTC yourself. The text is the only thing about the
speaker that is sent: no audio, no voice identification.

## Webhook adapter (`SARANDIP_AGENT_ADAPTER=webhook`)

The server `POST`s that JSON to `SARANDIP_AGENT_WEBHOOK_URL` (https required in prod; redirects are not followed;
5xx and transport errors are retried twice, 4xx are not). Headers:

- `X-Sarandip-Event: turn.created`
- `X-Sarandip-Timestamp: <unix seconds>`
- `X-Sarandip-Signature: v1=<hex HMAC-SHA256(secret, "<timestamp>." + raw body)>` when `SARANDIP_AGENT_WEBHOOK_SECRET` is set

Verify the signature over the raw bytes and reject timestamps older than 5 minutes
(`sarandip_office.security.verify_body` does this; `scripts/webhook_sink.py` shows it with the standard library).

Answer in one of two ways:

1. **Now.** Return `2xx` with `{"reply": "Short spoken answer"}` (up to 500 characters, no markdown). The device speaks it
   in the same HTTP response.
2. **Later.** Return any `2xx`. The device says `SARANDIP_ACK_TEXT` ("On it."), and your agent then calls
   `POST <reply_url>` with `{"turn_id": "...", "device_id": "...", "text": "..."}` and no other credential: the URL
   carries a turn-scoped, expiring token. The reply is sent over the device's WebSocket (`200 delivered`; `503 offline`
   if the device is not connected; `409 muted | already_delivered`; `404 unknown_turn`; `410 expired`).
   Alternatively send `Authorization: Bearer $SARANDIP_REPLY_SECRET` instead of using the link's token. Keep that
   secret in a secret store, never in prompt or routine text.

If delivery fails, the device says `SARANDIP_AGENT_FAILED_TEXT`.

## Your own adapter

```python
# my_agent.py
from sarandip_office.adapters import AgentAdapter, AgentResult, AgentTurn

class MyAgent(AgentAdapter):
    def __init__(self, settings):          # or no arguments
        self.settings = settings

    def send(self, turn: AgentTurn) -> AgentResult:
        answer = ask_my_agent(turn.text)   # blocking is fine: it runs in a worker thread
        return AgentResult(accepted=True, reply_text=answer)
```

Set `SARANDIP_AGENT_ADAPTER=my_agent:MyAgent` and make sure the module is importable. Speech providers
(`STTProvider`, `TTSProvider` in `providers.py`) are extended the same way with `SARANDIP_STT_PROVIDER=pkg.mod:Class`.

## The decision hook

`SARANDIP_DECIDER=passthrough` (default) forwards every transcript. A custom decider implements
`decide(utterance) -> Decision(forward, reason)`; a dropped utterance gets a `204` and is not stored. This is where
Sarandip's hosted per-company decision model plugs in; the open server does not include that model.
