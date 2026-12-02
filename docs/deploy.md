# Deploying

The server speaks plain HTTP and binds to `127.0.0.1` by default. **The device firmware only connects to `https://`
servers**, so terminate TLS in front of it and forward both normal requests and WebSocket upgrades
(`/v1/devices/stream`) to port 8741. Any of these work: Caddy, nginx, Traefik, or a tunnel product. Set
`SARANDIP_PUBLIC_BASE_URL` to the public `https://` address; the pairing response and `reply_url` use it.

Caddy (automatic certificates):

```
office.example.com {
  reverse_proxy 127.0.0.1:8741
}
```

nginx needs the WebSocket headers:

```
location / {
  proxy_pass http://127.0.0.1:8741;
  proxy_http_version 1.1;
  proxy_set_header Upgrade $http_upgrade;
  proxy_set_header Connection "upgrade";
  proxy_set_header Host $host;
  proxy_set_header X-Forwarded-For $remote_addr;
  proxy_read_timeout 3600s;
}
```

The turn response is a streamed WAV with unknown length; do not buffer responses on the proxy
(`proxy_buffering off` on nginx) so playback starts quickly.

## Checklist

- `SARANDIP_ENV=prod` and every secret set to a random value of 16+ characters
  (`openssl rand -hex 24`).
- Real STT and TTS providers; a real agent adapter. The server refuses to start otherwise.
- The `data` volume holds only token hashes, pairing code hashes and turn ids. Back it up if you do not want to re-pair
  devices; there is nothing else to restore.
- Ambient listening: `POST /v1/admin/devices/pause {"device_id": "...", "paused": true}` stops it at once; remove the
  device from `SARANDIP_AMBIENT_DEVICE_IDS` and restart to opt it out for good.
- Revoke a lost or resold device: `POST /v1/admin/devices/revoke {"device_id": "..."}` with the admin token.
- Access logs of the server contain request paths. The `reply_url` query token is turn-scoped and expires after
  `SARANDIP_REPLY_TTL_S`, but keep proxy logs private.
- Run a single worker process: WebSocket connections are held in memory. Scaling to many rooms and offices is what the
  hosted service does.
