# src/telephony_mcp/audio.py
#
# Audio synthesis layer for telephony-mcp.
#
# Strategy:
#   1. Call speech-mcp TTS REST API (GET /api/v1/tts/wav).
#   2. Normalise the result to Asterisk-safe 8 kHz mono 16-bit PCM WAV via ffmpeg.
#      speech-mcp returns whatever rate the provider produced (pyttsx3 and Gemini
#      both return 22.05-24 kHz), and ARI playback of a mismatched rate is
#      unreliable or silent.
#   3. If speech-mcp is unreachable or fails, fall back to a pre-recorded WAV.
#   4. Write into the directory mounted into the Asterisk container so the file is
#      addressable as sound:telephony_tts/<stem>.
#
# The output filename carries a digest of (text, provider, voice), so concurrent
# or repeated calls never overwrite each other's audio and a config change
# invalidates stale files.

import asyncio
import hashlib
import logging
import os
import shutil
from pathlib import Path
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

# Repo root: this file is <repo>/src/telephony_mcp/audio.py, so three parents up.
REPO_ROOT = Path(__file__).resolve().parent.parent.parent

# Where synthesized WAVs land - must be mounted into the Asterisk container.
# Map container path /var/lib/asterisk/sounds/telephony_tts -> this host dir.
AUDIO_SHARE = Path(os.getenv("TELEPHONY_AUDIO_SHARE", str(REPO_ROOT / "audio" / "tts")))

# Pre-recorded degradation audio. Previously derived with four parent hops,
# which landed one directory ABOVE the repo, so the fallback never resolved and
# every TTS failure produced a silent call.
FALLBACK_DIR = Path(os.getenv("TELEPHONY_FALLBACK_DIR", str(REPO_ROOT / "audio" / "fallback")))

# speech-mcp backend. Port 10909 per mcp-central-docs/operations/WEBAPP_PORTS.md.
# The previous default (10918) belonged to fleetwatcher-mcp, so every TTS call
# was going to the wrong service.
SPEECHOPS_BASE = os.getenv("SPEECHOPS_BASE_URL", "http://localhost:10909")
SPEECHOPS_PROVIDER = os.getenv("SPEECHOPS_TTS_PROVIDER", "gemini")
SPEECHOPS_VOICE = os.getenv("SPEECHOPS_TTS_VOICE", "Kore")
SPEECHOPS_TIMEOUT = int(os.getenv("SPEECHOPS_TIMEOUT_S", "10"))

# Asterisk-safe output: 8 kHz, mono, signed 16-bit little-endian PCM.
ASTERISK_RATE = "8000"
ASTERISK_CHANNELS = "1"
ASTERISK_CODEC = "pcm_s16le"

# Normalising a 10 second clip takes well under this; the cap stops a hung
# ffmpeg from blocking the call path forever.
FFMPEG_TIMEOUT_S = 20


def asterisk_sound_id(wav_path: Path) -> str:
    """Return the ARI sound: URI for a WAV written by this module.

    Example: ``sound:telephony_tts/general_9f2c1a4b``
    """
    return f"telephony_tts/{wav_path.stem}"


async def probe_tts(base_url: str | None = None, timeout: float = 4.0) -> dict[str, Any]:
    """Check whether the speech-mcp TTS backend is reachable.

    Returns ``{"reachable": bool, ...}``. Used by telephony_status so readiness
    is measured rather than assumed.
    """
    base = (base_url or SPEECHOPS_BASE).rstrip("/")
    try:
        client_timeout = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=client_timeout) as session:
            async with session.get(f"{base}/health") as resp:
                return {
                    "reachable": resp.status == 200,
                    "http_status": resp.status,
                    "base_url": base,
                }
    except Exception as e:
        return {
            "reachable": False,
            "base_url": base,
            "error": f"{type(e).__name__}: {e}",
        }


async def synthesize_wav(text: str, script_type: str = "emergency") -> Path | None:
    """Synthesize text to an Asterisk-playable WAV file.

    Returns the absolute Path on success, None if both speech-mcp and the
    pre-recorded fallback are unavailable.

    The returned path is inside AUDIO_SHARE, so the ARI sound URI is
    ``asterisk_sound_id(path)``.
    """
    AUDIO_SHARE.mkdir(parents=True, exist_ok=True)

    # Sanitise filename: strip non-alphanum so Asterisk will not choke.
    safe_type = "".join(c if c.isalnum() else "_" for c in script_type) or "general"
    digest = _content_digest(text)
    out_path = AUDIO_SHARE / f"{safe_type}_{digest}.wav"

    # --- Try speech-mcp ---
    raw = await _fetch_from_speechops(text)
    if raw:
        wav_bytes = await _normalise_to_asterisk_wav(raw)
        if wav_bytes:
            out_path.write_bytes(wav_bytes)
            logger.info(
                "TTS WAV written via speech-mcp: %s (%d bytes)",
                out_path,
                len(wav_bytes),
            )
            return out_path
        logger.error("ffmpeg normalisation failed; refusing to ship a bad-rate WAV")

    # --- Fallback: pre-recorded ---
    fallback = FALLBACK_DIR / f"{safe_type}.wav"
    if fallback.exists():
        shutil.copy2(fallback, out_path)
        logger.warning("speech-mcp unavailable - using fallback WAV: %s", fallback)
        return out_path

    logger.error(
        "No audio available: speech-mcp failed and no fallback at %s. Call will connect silently.",
        fallback,
    )
    return None


def _content_digest(text: str) -> str:
    """Stable short digest over the text and the TTS configuration in use."""
    payload = "\x00".join((text, SPEECHOPS_PROVIDER, SPEECHOPS_VOICE))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:8]


async def _fetch_from_speechops(text: str) -> bytes | None:
    """Call speech-mcp /api/v1/tts/wav and return raw audio bytes, or None on failure."""
    url = f"{SPEECHOPS_BASE}/api/v1/tts/wav"
    params = {
        "text": text,
        "provider": SPEECHOPS_PROVIDER,
        "voice_id": SPEECHOPS_VOICE,
    }
    try:
        timeout = aiohttp.ClientTimeout(total=SPEECHOPS_TIMEOUT)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, params=params) as resp:
                if resp.status == 200:
                    return await resp.read()
                body = await resp.text()
                logger.warning("speech-mcp TTS returned %s: %s", resp.status, body[:200])
                return None
    except Exception as e:
        logger.warning("speech-mcp unreachable at %s: %s", SPEECHOPS_BASE, e)
        return None


async def _normalise_to_asterisk_wav(raw: bytes) -> bytes | None:
    """Transcode arbitrary audio bytes to 8 kHz mono 16-bit PCM WAV.

    Accepts WAV, MP3 or anything else ffmpeg can decode, because speech-mcp
    returns MP3 for some providers (elevenlabs) and native-rate WAV for others.

    Returns None if ffmpeg is missing or fails, rather than returning audio at a
    rate Asterisk will play as garbage.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        logger.error(
            "ffmpeg not found on PATH - cannot normalise audio to 8 kHz mono. "
            "Install ffmpeg or set SPEECHOPS_TTS_PROVIDER to a provider that "
            "already emits 8 kHz mono WAV."
        )
        return None

    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        "pipe:0",
        "-ar",
        ASTERISK_RATE,
        "-ac",
        ASTERISK_CHANNELS,
        "-acodec",
        ASTERISK_CODEC,
        "-f",
        "wav",
        "pipe:1",
    ]

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(input=raw), timeout=FFMPEG_TIMEOUT_S)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            logger.error("ffmpeg timed out after %ss", FFMPEG_TIMEOUT_S)
            return None
    except FileNotFoundError:
        logger.error("ffmpeg executable could not be started")
        return None
    except Exception as e:
        logger.error("ffmpeg normalisation exception: %s", e)
        return None

    if proc.returncode != 0 or not out:
        logger.error(
            "ffmpeg failed (rc=%s): %s", proc.returncode, err.decode("utf-8", "replace")[:300]
        )
        return None

    return out
