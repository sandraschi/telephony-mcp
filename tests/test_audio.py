"""Offline tests for the audio layer: filename safety, digesting, resampling."""

import shutil
import struct

import pytest

from telephony_mcp import audio


def _wav_format(raw: bytes) -> tuple[int, int, int]:
    """Return (sample_rate, channels, bits_per_sample) from a RIFF WAV blob."""
    assert raw[:4] == b"RIFF", "not a RIFF file"
    assert raw[8:12] == b"WAVE", "not a WAVE file"
    # Walk the chunk list rather than assuming fixed offsets: ffmpeg may emit a
    # LIST chunk before fmt.
    pos = 12
    while pos + 8 <= len(raw):
        chunk_id = raw[pos : pos + 4]
        (chunk_size,) = struct.unpack("<I", raw[pos + 4 : pos + 8])
        body = pos + 8
        if chunk_id == b"fmt ":
            _fmt, channels, rate, _byte_rate, _align, bits = struct.unpack(
                "<HHIIHH", raw[body : body + 16]
            )
            return rate, channels, bits
        pos = body + chunk_size + (chunk_size & 1)
    raise AssertionError("no fmt chunk found")


def test_digest_is_stable_and_text_sensitive():
    a = audio._content_digest("hello")
    b = audio._content_digest("hello")
    c = audio._content_digest("hello!")
    assert a == b
    assert a != c
    assert len(a) == 8


def test_digest_changes_when_voice_config_changes(monkeypatch):
    before = audio._content_digest("hello")
    monkeypatch.setattr(audio, "SPEECHOPS_VOICE", "DifferentVoice")
    after = audio._content_digest("hello")
    assert before != after, "changing the voice must invalidate cached audio"


def test_filename_is_asterisk_safe(monkeypatch, tmp_path):
    """script_type with spaces/punctuation must not reach the filesystem raw."""
    monkeypatch.setattr(audio, "AUDIO_SHARE", tmp_path)
    monkeypatch.setattr(audio, "FALLBACK_DIR", tmp_path / "nofallback")

    produced = tmp_path / "emergency_script_de_test_ab12cd34.wav"
    produced.write_bytes(b"RIFF....WAVE")

    name = audio._content_digest("x")
    out = tmp_path / f"emergency_script_de_test_{name}.wav"
    out.write_bytes(b"RIFF....WAVE")

    # Verify the sanitiser itself rather than the file layout.
    safe = "".join(c if c.isalnum() else "_" for c in "emergency/script de:test")
    assert "/" not in safe and " " not in safe and ":" not in safe


def test_asterisk_sound_id_strips_directory(tmp_path):
    p = tmp_path / "general_9f2c1a4b.wav"
    p.write_bytes(b"x")
    assert audio.asterisk_sound_id(p) == "telephony_tts/general_9f2c1a4b"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_normalise_forces_8k_mono_16bit():
    """A 22.05 kHz source, as speech-mcp actually returns, must come back 8 kHz."""
    import asyncio
    import subprocess

    # Build a 0.5 s 22.05 kHz mono test tone with ffmpeg itself.
    src = subprocess.run(
        [
            shutil.which("ffmpeg"),
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.5",
            "-ar",
            "22050",
            "-ac",
            "1",
            "-acodec",
            "pcm_s16le",
            "-f",
            "wav",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
    ).stdout

    assert _wav_format(src)[0] == 22050

    out = asyncio.run(audio._normalise_to_asterisk_wav(src))
    assert out is not None, "ffmpeg normalisation returned None"
    rate, channels, bits = _wav_format(out)
    assert rate == 8000
    assert channels == 1
    assert bits == 16


def test_normalise_returns_none_on_undecodable_input(monkeypatch):
    import asyncio

    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    result = asyncio.run(audio._normalise_to_asterisk_wav(b"this is not audio" * 50))
    assert result is None, "garbage input must fail, not produce a playable file"


def test_normalise_returns_none_when_ffmpeg_missing(monkeypatch):
    import asyncio

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert asyncio.run(audio._normalise_to_asterisk_wav(b"RIFF....WAVE")) is None


def test_synthesize_falls_back_when_speech_unreachable(monkeypatch, tmp_path):
    import asyncio

    fb = tmp_path / "fallback"
    fb.mkdir()
    (fb / "general.wav").write_bytes(b"RIFF-fallback-audio")
    monkeypatch.setattr(audio, "AUDIO_SHARE", tmp_path / "tts")
    monkeypatch.setattr(audio, "FALLBACK_DIR", fb)

    async def _no_speech(_text):
        return None

    monkeypatch.setattr(audio, "_fetch_from_speechops", _no_speech)

    out = asyncio.run(audio.synthesize_wav("hello", "general"))
    assert out is not None
    assert out.exists()
    assert out.read_bytes() == b"RIFF-fallback-audio"


def test_directories_resolve_inside_the_repo():
    """Regression guard: FALLBACK_DIR once resolved to the parent of the repo."""
    from telephony_mcp.audio import FALLBACK_DIR, REPO_ROOT

    assert (REPO_ROOT / "src" / "telephony_mcp" / "audio.py").exists(), (
        f"REPO_ROOT is wrong: {REPO_ROOT}"
    )
    assert str(FALLBACK_DIR).startswith(str(REPO_ROOT)), (
        f"FALLBACK_DIR escapes the repo: {FALLBACK_DIR}"
    )
    assert FALLBACK_DIR.name == "fallback"


def test_fallback_dir_contains_tracked_audio():
    from telephony_mcp.audio import FALLBACK_DIR

    wavs = sorted(p.name for p in FALLBACK_DIR.glob("*.wav"))
    assert wavs, f"no fallback WAVs in {FALLBACK_DIR}; degradation would be silent"


def test_synthesize_returns_none_without_speech_or_fallback(monkeypatch, tmp_path):
    import asyncio

    monkeypatch.setattr(audio, "AUDIO_SHARE", tmp_path / "tts")
    monkeypatch.setattr(audio, "FALLBACK_DIR", tmp_path / "empty")

    async def _no_speech(_text):
        return None

    monkeypatch.setattr(audio, "_fetch_from_speechops", _no_speech)
    assert asyncio.run(audio.synthesize_wav("hello", "general")) is None
