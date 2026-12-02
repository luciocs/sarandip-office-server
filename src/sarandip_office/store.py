# SPDX-License-Identifier: AGPL-3.0-only
"""SQLite state: devices (token hashes only), pairing codes, claims, and turn status.

Audio, transcripts and reply text are never stored. A turn row is an id and a status.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time

from sarandip_office.security import (
    claim_verifier,
    new_pairing_code,
    new_token,
    normalize_code,
    sha256_hex,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
  device_id TEXT PRIMARY KEY, token_sha256 TEXT NOT NULL, fw_version TEXT, paired_by TEXT NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS pairing_codes (
  code_sha256 TEXT PRIMARY KEY, device_id TEXT, expires_at INTEGER, used_at INTEGER, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS claims (
  device_id TEXT PRIMARY KEY, salt BLOB NOT NULL, verifier TEXT NOT NULL, secret_sha256 TEXT, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS turns (
  turn_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, status TEXT NOT NULL, created_at INTEGER NOT NULL);
"""


class Store:
    def __init__(self, path: str) -> None:
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript(SCHEMA)

    def _q(self, sql: str, args: tuple = ()):  # one statement, autocommit
        with self.lock:
            return self.db.execute(sql, args)

    # devices
    def device_for_token(self, token: str):
        row = self._q("SELECT * FROM devices WHERE token_sha256=? AND revoked=0", (sha256_hex(token),)).fetchone()
        return dict(row) if row else None

    def device(self, device_id: str):
        row = self._q("SELECT * FROM devices WHERE device_id=?", (device_id,)).fetchone()
        return dict(row) if row else None

    def device_count(self) -> int:
        return self._q("SELECT COUNT(*) FROM devices WHERE revoked=0").fetchone()[0]

    def issue_token(self, device_id: str, fw_version: str | None, paired_by: str) -> str:
        """Create or replace the device. The previous token stops working."""
        token = new_token()
        self._q(
            "INSERT INTO devices(device_id, token_sha256, fw_version, paired_by, revoked, paused, created_at) "
            "VALUES(?,?,?,?,0,0,?) ON CONFLICT(device_id) DO UPDATE SET token_sha256=excluded.token_sha256, "
            "fw_version=excluded.fw_version, paired_by=excluded.paired_by, revoked=0",
            (device_id, sha256_hex(token), (fw_version or "")[:40], paired_by, int(time.time())),
        )
        return token

    def set_paused(self, device_id: str, paused: bool) -> bool:
        """Pause or resume ambient listening for one device (an admin 'room pause')."""
        return self._q("UPDATE devices SET paused=? WHERE device_id=? AND revoked=0", (1 if paused else 0, device_id)).rowcount > 0

    def revoke(self, device_id: str) -> bool:
        return self._q("UPDATE devices SET revoked=1 WHERE device_id=? AND revoked=0", (device_id,)).rowcount > 0

    # pairing codes
    def create_pairing_code(self, ttl_s: int, device_id: str | None = None, permanent: bool = False) -> str:
        code = new_pairing_code()
        now = int(time.time())
        if permanent and device_id:
            self._q("DELETE FROM pairing_codes WHERE device_id=? AND expires_at IS NULL", (device_id,))
        self._q(
            "INSERT INTO pairing_codes(code_sha256, device_id, expires_at, used_at, created_at) VALUES(?,?,?,NULL,?)",
            (sha256_hex(normalize_code(code)), device_id, None if permanent else now + ttl_s, now),
        )
        return code

    def redeem_pairing_code(self, code: str, device_id: str) -> str:
        """Return 'ok', 'unknown', 'expired' or 'used'. A permanent code stays usable by its device."""
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM pairing_codes WHERE code_sha256=?", (sha256_hex(normalize_code(code)),)
            ).fetchone()
            if row is None:
                return "unknown"
            if row["device_id"] and row["device_id"] != device_id:
                return "unknown"
            if row["expires_at"] is None:  # permanent
                return "ok"
            if row["used_at"] is not None:
                return "used"
            if row["expires_at"] < time.time():
                return "expired"
            self.db.execute(
                "UPDATE pairing_codes SET used_at=? WHERE code_sha256=?", (int(time.time()), row["code_sha256"])
            )
            return "ok"

    def sweep_codes(self) -> None:
        self._q(
            "DELETE FROM pairing_codes WHERE expires_at IS NOT NULL AND expires_at < ?", (int(time.time()) - 86400,)
        )

    # claims (on-device codes, trust on first use)
    def claim_for(self, device_id: str):
        row = self._q("SELECT * FROM claims WHERE device_id=?", (device_id,)).fetchone()
        return dict(row) if row else None

    def claim_count(self) -> int:
        return self._q("SELECT COUNT(*) FROM claims").fetchone()[0]

    def check_claim(self, device_id: str, code: str, device_secret: str | None) -> bool:
        row = self.claim_for(device_id)
        if row is None:
            return False
        if claim_verifier(device_id, code, row["salt"]) != row["verifier"]:
            return False
        if row["secret_sha256"] and sha256_hex(device_secret or "") != row["secret_sha256"]:
            return False
        return True

    def add_claim(self, device_id: str, code: str, device_secret: str | None) -> None:
        salt = os.urandom(16)
        self._q(
            "INSERT OR REPLACE INTO claims(device_id, salt, verifier, secret_sha256, created_at) VALUES(?,?,?,?,?)",
            (device_id, salt, claim_verifier(device_id, code, salt),
             sha256_hex(device_secret) if device_secret else None, int(time.time())),
        )

    def list_claims(self) -> list[dict]:
        return [dict(r) | {"salt": None, "verifier": None} for r in self._q("SELECT * FROM claims").fetchall()]

    def forget_claim(self, device_id: str) -> bool:
        return self._q("DELETE FROM claims WHERE device_id=?", (device_id,)).rowcount > 0

    # turns
    def add_turn(self, turn_id: str, device_id: str, status: str = "pending") -> None:
        self._q("INSERT INTO turns VALUES(?,?,?,?)", (turn_id, device_id, status, int(time.time())))

    def turn(self, turn_id: str, device_id: str):
        row = self._q("SELECT * FROM turns WHERE turn_id=? AND device_id=?", (turn_id, device_id)).fetchone()
        return dict(row) if row else None

    def set_turn_status(self, turn_id: str, status: str) -> None:
        self._q("UPDATE turns SET status=? WHERE turn_id=?", (status, turn_id))

    def pending_turns(self, device_id: str) -> int:
        return self._q(
            "SELECT COUNT(*) FROM turns WHERE device_id=? AND status IN ('pending','sending')", (device_id,)
        ).fetchone()[0]

    def sweep_turns(self, older_than_s: int) -> None:
        self._q("DELETE FROM turns WHERE created_at < ?", (int(time.time()) - older_than_s,))
