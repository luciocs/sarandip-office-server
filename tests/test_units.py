# SPDX-License-Identifier: AGPL-3.0-only
import pytest

from sarandip_office.audio import AudioError, parse_multipart, parse_wav, wav_bytes, encode_dev_transcript, decode_dev_transcript
from sarandip_office.decide import PassThroughDecider, Utterance, load_decider
from sarandip_office.hub import _frames
from sarandip_office.security import check_reply_token, reply_token
from sarandip_office.settings import Settings, is_weak_secret


def test_wav_roundtrip_and_streaming_sizes():
    pcm = b"\x01\x00\x02\x00" * 100
    rate, ch, out = parse_wav(wav_bytes(pcm, 16000))
    assert (rate, ch, out) == (16000, 1, pcm)
    hdr = bytearray(wav_bytes(pcm)[:44])
    hdr[4:8] = hdr[40:44] = b"\xff\xff\xff\xff"
    assert parse_wav(bytes(hdr) + pcm)[2] == pcm
    with pytest.raises(AudioError):
        parse_wav(b"nope" * 20)


def test_dev_codec():
    assert decode_dev_transcript(encode_dev_transcript("olá, mundo")) == "olá, mundo"
    assert decode_dev_transcript(b"\x00" * 100) is None


def test_multipart_parser():
    body = b'--b\r\nContent-Disposition: form-data; name="wake"\r\n\r\nAAA\r\n--b\r\nContent-Disposition: form-data; name="audio"\r\n\r\nB\r\nB\r\n--b--\r\n'
    assert parse_multipart("multipart/form-data; boundary=b", body) == {"wake": b"AAA", "audio": b"B\r\nB"}
    with pytest.raises(AudioError):
        parse_multipart("multipart/form-data", body)


def test_frames_are_even_bounded_and_avoid_adpcm_markers():
    frames = _frames(b"SA" + b"\x00" * 20000 + b"x")
    assert all(len(f) % 2 == 0 and len(f) <= 8192 for f in frames)
    assert frames[0][:2] != b"SA"


def test_reply_token_scope_and_expiry():
    t = reply_token("s" * 20, "t_1", "dev", 2_000_000_000)
    assert check_reply_token("s" * 20, t, "dev", now=1.0) == "t_1"
    assert check_reply_token("s" * 20, t, "other", now=1.0) is None
    assert check_reply_token("s" * 20, t, "dev", now=2_000_000_001) is None
    assert check_reply_token("x" * 20, t, "dev", now=1.0) is None
    assert check_reply_token("s" * 20, "garbage", "dev") is None


def test_default_decider_forwards_everything():
    d = load_decider("passthrough")
    assert isinstance(d, PassThroughDecider)
    assert d.decide(Utterance("anything", "d", "en", "t_1")).forward is True
    with pytest.raises(RuntimeError):
        load_decider("no_such_module:Thing")


def test_prod_refuses_weak_or_missing_settings():
    s = Settings(env="prod")
    with pytest.raises(RuntimeError) as e:
        s.validate()
    msg = str(e.value)
    for name in ("ADMIN_TOKEN", "REPLY_SECRET", "PUBLIC_BASE_URL", "STT_PROVIDER", "TTS_PROVIDER", "AGENT_ADAPTER"):
        assert name in msg
    good = Settings(env="prod", admin_token="a" * 24, reply_secret="b" * 24, public_base_url="https://x.example.com",
                    stt_provider="openai", tts_provider="openai", openai_api_key="k" * 8, agent_adapter="webhook",
                    agent_webhook_url="https://agent.example.com/h", agent_webhook_secret="c" * 24)
    good.validate()
    assert is_weak_secret("dev-secret-that-is-long-enough") and is_weak_secret("short")


def test_settings_from_env():
    s = Settings.from_env({"SARANDIP_PORT": "9000", "SARANDIP_CLAIM_DEVICE_IDS": "a, b", "SARANDIP_PUBLIC_BASE_URL": "https://h.example.com/"})
    assert s.port == 9000 and s.claim_device_ids == ["a", "b"] and s.public_base_url == "https://h.example.com"
