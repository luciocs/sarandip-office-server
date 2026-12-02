# SPDX-License-Identifier: AGPL-3.0-only
"""WAV and PCM helpers, a test-only transcript codec, and a small multipart parser.

Audio is handled in memory only. Nothing here writes to disk.
"""

from __future__ import annotations

import array
import struct

# Test-only. The fake STT recognizes this pattern so the server can run offline.
# Four marker samples, one length sample, then one int16 per UTF-8 byte.
_DEV_MAGIC = (21000, -21000, 21000, -21000)
_DEV_MAX_BYTES = 400


class AudioError(ValueError):
    pass


def encode_dev_transcript(text: str, *, sample_rate: int = 16000, pad_ms: int = 300) -> bytes:
    """Pack a UTF-8 string into PCM so the fake STT can round-trip offline.

    Not a device-protocol feature. Production providers ignore these samples.
    """

    data = text.encode("utf-8")
    if len(data) > _DEV_MAX_BYTES:
        raise ValueError(f"dev transcript longer than {_DEV_MAX_BYTES} bytes")
    samples = list(_DEV_MAGIC) + [len(data)] + [byte for byte in data]
    if pad_ms:
        samples.extend([0] * int(sample_rate * pad_ms / 1000))
    buf = array.array("h", samples)
    if buf.itemsize != 2:
        raise RuntimeError("unexpected int size")
    if array.array("h").itemsize and _needs_swap():
        buf.byteswap()
    return buf.tobytes()


def decode_dev_transcript(pcm: bytes) -> str | None:
    if len(pcm) < 12:
        return None
    count = len(pcm) // 2
    buf = array.array("h")
    buf.frombytes(pcm[: count * 2])
    if _needs_swap():
        buf.byteswap()
    if tuple(buf[:4]) != _DEV_MAGIC:
        return None
    length = buf[4]
    if length < 0 or length > _DEV_MAX_BYTES or 5 + length > len(buf):
        return None
    raw = bytes(int(buf[5 + i]) & 0xFF for i in range(length))
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _needs_swap() -> bool:
    return array.array("h", [1]).tobytes()[0] != 1


def pcm_duration_ms(pcm: bytes, sample_rate: int) -> int:
    if sample_rate <= 0:
        return 0
    return int((len(pcm) // 2) * 1000 / sample_rate)


def peak(pcm: bytes) -> int:
    """Largest absolute sample value (0 for digital silence)."""
    n = len(pcm) // 2
    if n == 0:
        return 0
    buf = array.array("h")
    buf.frombytes(pcm[: n * 2])
    if _needs_swap():
        buf.byteswap()
    return max(abs(min(buf)), abs(max(buf)))


def downmix_to_mono(pcm: bytes, channels: int) -> bytes:
    if channels == 1:
        return pcm
    if channels < 1:
        raise AudioError("invalid channel count")
    frame = channels
    n = len(pcm) // 2
    samples = struct.unpack(f"<{n}h", pcm[: n * 2])
    frames = n // frame
    out = array.array("h")
    for i in range(frames):
        chunk = samples[i * frame : (i + 1) * frame]
        out.append(int(max(-32768, min(32767, sum(chunk) / frame))))
    if _needs_swap():
        out.byteswap()
    return out.tobytes()


def resample_linear(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    if src_rate == dst_rate or src_rate <= 0:
        return pcm
    n = len(pcm) // 2
    if n == 0:
        return b""
    samples = array.array("h")
    samples.frombytes(pcm[: n * 2])
    if _needs_swap():
        samples.byteswap()
    out_n = max(1, int(round(n * dst_rate / src_rate)))
    out = array.array("h")
    last = n - 1
    for i in range(out_n):
        pos = i * (n - 1) / max(out_n - 1, 1) if out_n > 1 else 0
        i0 = int(pos)
        i1 = min(i0 + 1, last)
        frac = pos - i0
        val = samples[i0] * (1 - frac) + samples[i1] * frac
        out.append(int(max(-32768, min(32767, round(val)))))
    if _needs_swap():
        out.byteswap()
    return out.tobytes()


def parse_wav(blob: bytes) -> tuple[int, int, bytes]:
    """Return (sample_rate, channels, pcm16le). Tolerates 0xFFFFFFFF streaming sizes."""

    if len(blob) < 44 or blob[0:4] != b"RIFF" or blob[8:12] != b"WAVE":
        raise AudioError("not a wav")
    offset = 12
    fmt_rate = None
    fmt_channels = None
    fmt_bits = None
    fmt_audio = None
    data = None
    while offset + 8 <= len(blob):
        chunk_id = blob[offset : offset + 4]
        chunk_size = struct.unpack_from("<I", blob, offset + 4)[0]
        start = offset + 8
        # Streaming WAV uses 0xFFFFFFFF. Read until the buffer ends.
        if chunk_size == 0xFFFFFFFF or start + chunk_size > len(blob):
            chunk = blob[start:]
            next_offset = len(blob)
        else:
            chunk = blob[start : start + chunk_size]
            next_offset = start + chunk_size + (chunk_size % 2)
        if chunk_id == b"fmt " and len(chunk) >= 16:
            fmt_audio, fmt_channels, fmt_rate, _byte_rate, _align, fmt_bits = struct.unpack_from(
                "<HHIIHH", chunk, 0
            )
        elif chunk_id == b"data":
            data = chunk
            break
        offset = next_offset
    if data is None or fmt_rate is None or fmt_channels is None or fmt_bits is None:
        raise AudioError("wav missing fmt or data")
    if fmt_audio != 1 or fmt_bits != 16:
        raise AudioError("only PCM16 wav is accepted")
    pcm = downmix_to_mono(data[: len(data) // 2 * 2], fmt_channels)
    return fmt_rate, 1, pcm


def wav_bytes(pcm: bytes, sample_rate: int = 16000) -> bytes:
    """A normal (sized) WAV. The legacy response uses streaming_wav_header instead."""

    header = streaming_wav_header(sample_rate)
    # Replace the two 0xFFFFFFFF sizes with real lengths for files we keep in memory
    # only long enough to hand to a client. Nothing here is written to disk.
    data_size = len(pcm)
    riff_size = 36 + data_size
    patched = bytearray(header)
    struct.pack_into("<I", patched, 4, riff_size)
    struct.pack_into("<I", patched, 40, data_size)
    return bytes(patched) + pcm


def streaming_wav_header(sample_rate: int = 16000, channels: int = 1, bits: int = 16) -> bytes:
    """WAV header with RIFF and data sizes set to 0xFFFFFFFF.

    The current firmware plays until the HTTP body closes and does not trust
    a predeclared length. Both size fields are 0xFFFFFFFF so either reader works.
    """

    byte_rate = sample_rate * channels * bits // 8
    block_align = channels * bits // 8
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        0xFFFFFFFF,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits,
        b"data",
        0xFFFFFFFF,
    )



def parse_multipart(content_type: str, body: bytes) -> dict[str, bytes]:
    """Parse multipart/form-data into {part name: bytes}. Small and strict: no file names, no nesting."""

    marker = "boundary="
    idx = content_type.find(marker)
    if idx < 0:
        raise AudioError("multipart without boundary")
    boundary = content_type[idx + len(marker) :].split(";")[0].strip().strip('"')
    if not boundary or len(boundary) > 200:
        raise AudioError("bad multipart boundary")
    delim = b"--" + boundary.encode("ascii", "ignore")
    parts: dict[str, bytes] = {}
    for chunk in body.split(delim)[1:]:
        if chunk.startswith(b"--"):
            break
        chunk = chunk.removeprefix(b"\r\n")
        head, sep, payload = chunk.partition(b"\r\n\r\n")
        if not sep:
            continue
        payload = payload.removesuffix(b"\r\n")
        name = None
        for line in head.split(b"\r\n"):
            low = line.lower()
            if low.startswith(b"content-disposition:"):
                for token in line.decode("latin-1").split(";"):
                    token = token.strip()
                    if token.lower().startswith("name="):
                        name = token[5:].strip().strip('"')
        if name:
            parts[name] = payload
    return parts
