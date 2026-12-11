"""Tests for the readiness probes that back telephony_status."""

import asyncio
import os

from conftest import requires_ari

from telephony_mcp.ari_client import probe_ari
from telephony_mcp.audio import probe_tts


def _ari():
    return (
        os.getenv("ASTERISK_ARI_URL", "http://localhost:8088/ari"),
        os.getenv("ASTERISK_ARI_USER", "robofang"),
        os.getenv("ASTERISK_ARI_PASS", "robofang_pass"),
    )


@requires_ari
def test_probe_ari_reports_reachable():
    url, user, password = _ari()
    result = asyncio.run(probe_ari(url, user, password))
    assert result["reachable"] is True
    assert result["http_status"] == 200
    assert result["version"], "Asterisk version should be reported"


@requires_ari
def test_probe_ari_rejects_bad_password():
    url, user, _ = _ari()
    result = asyncio.run(probe_ari(url, user, "wrong-password"))
    assert result["reachable"] is False
    assert result["http_status"] == 401


def test_probe_ari_reports_unreachable_host():
    result = asyncio.run(probe_ari("http://127.0.0.1:59999/ari", "u", "p", timeout=1.0))
    assert result["reachable"] is False
    assert "error" in result


def test_probe_tts_reports_unreachable_port():
    result = asyncio.run(probe_tts("http://127.0.0.1:59999", timeout=1.0))
    assert result["reachable"] is False


def test_probe_tts_default_targets_speech_mcp_not_fleetwatcher():
    """10918 is fleetwatcher-mcp. The TTS default must never point there."""
    result = asyncio.run(probe_tts())
    assert "10918" not in result["base_url"], (
        "SPEECHOPS_BASE_URL still points at fleetwatcher-mcp's port"
    )
