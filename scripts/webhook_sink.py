#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""A tiny stand-in agent for trying the server. Standard library only.

  SARANDIP_AGENT_WEBHOOK_SECRET=... python3 scripts/webhook_sink.py [port]

It verifies the HMAC signature, prints the turn (text and ids, no audio exists at this point) and answers
{"reply": "..."} so the device speaks right away. A real agent can answer with an empty 2xx and call the
turn's reply_url later instead.
"""

import hashlib
import hmac
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

SECRET = os.environ.get("SARANDIP_AGENT_WEBHOOK_SECRET", "")


def valid(body: bytes, ts: str, sig: str) -> bool:
    if not SECRET:
        return True
    try:
        if abs(time.time() - int(ts)) > 300:
            return False
    except ValueError:
        return False
    mac = hmac.new(SECRET.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest("v1=" + mac, sig or "")


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if not valid(body, self.headers.get("X-Sarandip-Timestamp", ""), self.headers.get("X-Sarandip-Signature", "")):
            self.send_response(401)
            self.end_headers()
            return
        turn = json.loads(body)
        print(f"[{turn['turn_id']}] {turn['device_id']}: {turn['text']}", flush=True)
        out = json.dumps({"reply": f"I heard: {turn['text']}"[:200]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8742
    print(f"webhook sink on 127.0.0.1:{port}")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
