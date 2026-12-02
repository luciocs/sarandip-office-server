# SPDX-License-Identifier: AGPL-3.0-only
"""Open device WebSockets and late-reply audio delivery (protocol sarandip-ws-1, section 7)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field

from fastapi import WebSocket

FRAME_BYTES = 8192  # 256 ms of PCM16 mono 16 kHz


@dataclass
class DeviceConn:
    ws: WebSocket
    device_id: str
    hello: bool = False
    muted: bool = False
    fw: str = ""
    stream: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _frames(pcm: bytes) -> list[bytes]:
    pcm = pcm[: len(pcm) // 2 * 2]
    out = [bytearray(pcm[i : i + FRAME_BYTES]) for i in range(0, len(pcm), FRAME_BYTES)]
    # A frame must never start with the ADPCM markers "SA" or "S1": nudge the first byte by one LSB.
    for f in out:
        if f[:2] in (b"SA", b"S1"):
            f[0] = 0x52
    return [bytes(f) for f in out]


class Hub:
    def __init__(self) -> None:
        self.conns: dict[str, DeviceConn] = {}

    async def register(self, conn: DeviceConn) -> None:
        old = self.conns.get(conn.device_id)
        self.conns[conn.device_id] = conn
        if old is not None:
            try:
                await old.ws.close(code=4000, reason="replaced")
            except Exception:
                pass

    def unregister(self, conn: DeviceConn) -> None:
        if self.conns.get(conn.device_id) is conn:
            del self.conns[conn.device_id]

    def get(self, device_id: str) -> DeviceConn | None:
        return self.conns.get(device_id)

    async def close_device(self, device_id: str, code: int = 4403) -> None:
        conn = self.conns.pop(device_id, None)
        if conn is not None:
            try:
                await conn.ws.close(code=code)
            except Exception:
                pass

    async def send_reply(self, device_id: str, turn_id: str, pcm: bytes) -> tuple[str, int]:
        """Send tts_start, binary PCM frames and tts_end. One reply at a time per device.

        Returns (status, audio_ms) where status is delivered, offline or muted.
        """
        conn = self.conns.get(device_id)
        if conn is None or not conn.hello:
            return "offline", 0
        if conn.muted:
            return "muted", 0
        async with conn.lock:
            conn.stream += 1
            n = conn.stream
            ms = int(len(pcm) // 2 * 1000 / 16000)
            await conn.ws.send_text(
                json.dumps({"v": 1, "type": "tts_start", "stream": n, "phase": "final", "turn_id": turn_id,
                            "format": "pcm_s16le", "sample_rate": 16000})
            )
            for frame in _frames(pcm):
                await conn.ws.send_bytes(frame)
            await conn.ws.send_text(
                json.dumps({"v": 1, "type": "tts_end", "stream": n, "phase": "final", "turn_id": turn_id,
                            "audio_ms": ms})
            )
        return "delivered", ms
