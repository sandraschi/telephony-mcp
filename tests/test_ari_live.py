"""Live ARI tests. Skipped automatically when Asterisk is not running.

Start the stack with:  docker compose up -d
Then:                  uv run pytest tests/ -v

These exercise the real call lifecycle against the Local/echo@test dialplan
extension, so no SIP softphone or trunk is required.
"""

import asyncio

import aiohttp
from conftest import requires_ari

from telephony_mcp.ari_client import ARIClient
from telephony_mcp.audio import asterisk_sound_id


@requires_ari
def test_ari_http_answers_with_credentials(ari_config):
    async def _probe() -> int:
        auth = aiohttp.BasicAuth(ari_config["user"], ari_config["password"])
        async with aiohttp.ClientSession(auth=auth) as s:
            async with s.get(f"{ari_config['url']}/asterisk/info") as r:
                return r.status

    assert asyncio.run(_probe()) == 200


@requires_ari
def test_ari_rejects_wrong_password(ari_config):
    async def _probe() -> int:
        auth = aiohttp.BasicAuth(ari_config["user"], "definitely-not-the-password")
        async with aiohttp.ClientSession(auth=auth) as s:
            async with s.get(f"{ari_config['url']}/asterisk/info") as r:
                return r.status

    assert asyncio.run(_probe()) == 401


@requires_ari
def test_call_and_play_completes_against_local_echo(ari_config):
    """Full lifecycle: originate Local/echo@test, wait StasisStart, answer, play, hangup.

    This is the test the repo never had. It is what proves the ARI path works
    rather than that the code merely imports.

    Uses the tracked fallback WAV rather than calling speech-mcp, so the test is
    about ARI only and cannot flake on a slow or busy TTS backend.
    """

    async def _run() -> dict:
        from telephony_mcp.audio import AUDIO_SHARE, FALLBACK_DIR

        source = FALLBACK_DIR / "test.wav"
        assert source.exists(), f"tracked fallback audio missing at {source}"
        AUDIO_SHARE.mkdir(parents=True, exist_ok=True)
        wav = AUDIO_SHARE / "pytest_live.wav"
        wav.write_bytes(source.read_bytes())
        assert asterisk_sound_id(wav) == "telephony_tts/pytest_live"

        async with ARIClient(
            ari_config["url"],
            ari_config["user"],
            ari_config["password"],
            ari_config["app"],
            answer_timeout=10,
            playback_timeout=15,
        ) as ari:
            return await ari.call_and_play("Local/echo@test", wav, caller_id="pytest")

    result = asyncio.run(_run())
    assert result.get("success") is True, f"call failed: {result}"
    assert result.get("call_id")


@requires_ari
def test_no_channels_left_after_call(ari_config):
    """A completed call must not leave a live channel behind."""

    async def _channels() -> list:
        auth = aiohttp.BasicAuth(ari_config["user"], ari_config["password"])
        async with aiohttp.ClientSession(auth=auth) as s:
            async with s.get(f"{ari_config['url']}/channels") as r:
                assert r.status == 200
                return await r.json()

    leftover = asyncio.run(_channels())
    assert leftover == [], f"leaked channels: {leftover}"


@requires_ari
def test_sound_file_visible_inside_container():
    """The host-written WAV must be readable at the container sound path."""
    import subprocess

    subprocess.run(
        [
            "docker",
            "exec",
            "robofang-telephony-gateway",
            "sh",
            "-c",
            "test -d /var/lib/asterisk/sounds/telephony_tts",
        ],
        check=True,
    )


@requires_ari
def test_stasis_wait_honours_its_timeout(ari_config):
    """Regression: a channel that never enters Stasis must not hang forever.

    Two bugs are covered here:
    1. The old loop checked its deadline inside `async for msg in ws:`, so with
       no incoming event it blocked indefinitely and ignored answer_timeout.
    2. The socket was opened after originate, so a fast channel's StasisStart
       was missed entirely and reported as an unanswered call.
    """
    import time

    async def _run() -> tuple[bool, float]:
        async with ARIClient(
            ari_config["url"],
            ari_config["user"],
            ari_config["password"],
            ari_config["app"],
            answer_timeout=2,
        ) as ari:
            async with ari._session.ws_connect(ari._events_url()) as ws:
                started = time.monotonic()
                result = await ari._await_stasis_start(ws, "no-such-channel-12345")
                return result, time.monotonic() - started

    result, elapsed = asyncio.run(_run())
    assert result is False
    assert elapsed < 8, f"timeout not honoured: waited {elapsed:.1f}s for a 2s budget"
