"""Shared test fixtures for telephony-mcp."""

import asyncio
import os
import socket
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

# Load .env if python-dotenv is available, without failing when it is absent.
try:
    from dotenv import load_dotenv

    load_dotenv(REPO_ROOT / ".env")
except Exception:  # pragma: no cover - optional convenience only
    pass


def _port_open(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def ari_available() -> bool:
    """True when the ARI HTTP server answers on the configured host and port."""
    url = os.getenv("ASTERISK_ARI_URL", "http://localhost:8088/ari")
    host = url.split("//", 1)[-1].split("/")[0]
    if ":" in host:
        hostname, port_s = host.rsplit(":", 1)
        port = int(port_s)
    else:
        hostname, port = host, 80
    return _port_open(hostname, port)


requires_ari = pytest.mark.skipif(
    not ari_available(),
    reason="Asterisk ARI not reachable (docker compose up -d in the repo root)",
)


@pytest.fixture(scope="session")
def ari_config() -> dict[str, str]:
    return {
        "url": os.getenv("ASTERISK_ARI_URL", "http://localhost:8088/ari"),
        "user": os.getenv("ASTERISK_ARI_USER", "robofang"),
        "password": os.getenv("ASTERISK_ARI_PASS", "robofang_pass"),
        "app": "robofang",
    }


@pytest.fixture(scope="session")
def event_loop_policy():
    return asyncio.DefaultEventLoopPolicy()
