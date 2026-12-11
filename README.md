# Telephony-MCP (SIP Gateway)

<p align="center">
  <a href="https://github.com/casey/just"><img src="https://img.shields.io/badge/just-ready_to_go-7c5cfc.svg?style=flat-square&logo=just&logoColor=white" alt="Just"></a>
  <a href="https://github.com/astral-sh/ruff"><img src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json" alt="Ruff"></a>
  <a href="https://python.org"><img src="https://img.shields.io/badge/Python-3.13+-3776AB.svg?style=flat-square&logo=python&logoColor=white" alt="Python"></a>
  <a href="https://biomejs.dev"><img src="https://img.shields.io/badge/Linted_with-Biome-60a5fa.svg?style=flat-square&logo=biome&logoColor=white" alt="Biome"></a>
  <a href="https://github.com/PrefectHQ/fastmcp"><img src="https://img.shields.io/badge/FastMCP-3.4-7c5cfc.svg?style=flat-square" alt="FastMCP"></a>
</p>

> **[Installation Guide](INSTALL.md)** - quick start, manual setup, and troubleshooting

**Digital telephony bridge for the RoboFang fleet: outbound calls and spoken
messages over SIP, driven by MCP tools.**

Telephony-MCP is a modular FastMCP server that lets fleet agents place outbound
calls through Asterisk without an air-gapped hardware loop. It serves the
"Clean Bridge" role for the RoboFang fleet: an agent calls a tool, the tool
synthesises speech, and Asterisk delivers it to the PSTN.

## Status

Read this before deploying. The project is honest about what is built.

| Capability | State |
|---|---|
| Outbound call: originate, answer, play synthesised speech, hang up (ARI) | **Implemented** and covered by a live test |
| Text-to-speech via speech-mcp, normalised to 8 kHz mono for Asterisk | **Implemented** |
| Pre-recorded fallback audio when TTS is unreachable | **Implemented** (German, tracked in `audio/fallback/`) |
| Contact book (JSON) and SQLite call audit log | **Implemented** |
| Measured readiness probes (ARI and TTS) via `telephony_status` | **Implemented** |
| Web dashboard (Starlette + React) | **Present, unverified** in this pass |
| Twilio provider (calls and SMS) | **Present, unverified** in this pass |
| Bidirectional audio (hearing the caller) | **Planned** - Stage 2 |
| DTMF handling / IVR | **Planned** - Stage 2 |
| Conversation loop (STT to LLM to TTS) | **Planned** - Stage 3 |
| Real SIP trunk registration | **Planned** - ships placeholder config only |

**Emergency dispatch is not implemented.** The project once described itself as
"Level 4 Autonomous Emergency Dispatch". It is not. There is no dispatch logic,
no confirmation step and no verified failure mode. Do not use this to place
emergency calls. It places outbound announcement calls, and today that is all.

Full plan: [`mcp-central-docs/projects/telephony-mcp/COMPLETION_PLAN.md`](https://github.com/sandraschi/mcp-central-docs/blob/main/projects/telephony-mcp/COMPLETION_PLAN.md).

## Key Features

- **Clean Bridge architecture**: Asterisk ARI handles signalling and media.
  Audio is synthesised, normalised to 8 kHz mono 16-bit PCM, and played through
  ARI rather than injected by a separate media server.
- **Provider agnostic**: factory pattern over `AsteriskProvider` (sovereign, local
  SIP) and `TwilioProvider` (cloud).
- **Measured readiness**: `telephony_status` probes ARI and the TTS backend and
  reports `ready`, `audio_ready` and `degraded` instead of assuming success.
- **Quality gates**: Ruff, Biome and Semgrep, plus a pytest suite that includes a
  live call-lifecycle test.

## Architecture

Telephony-MCP manages a containerised **Asterisk 22** stack. Signalling runs over
PJSIP; call control and media use the Asterisk REST Interface (ARI) over HTTP and
WebSocket, with ARI's HTTP server enabled on port 8088.

### Call flow

1. A fleet agent calls `make_call(contact, message)`.
2. The contact name or E.164 number is resolved from the contact store.
3. The message is sent to speech-mcp TTS and the audio is normalised to 8 kHz
   mono 16-bit WAV; if TTS is unavailable a pre-recorded fallback is used.
4. ARI originates the channel, waits for `StasisStart`, answers, plays the audio,
   waits for `PlaybackFinished`, and hangs up.
5. The attempt is written to the SQLite audit log.

## Getting Started

### 1. Prerequisites

- [Docker & Docker Compose](https://docs.docker.com/get-docker/)
- [uv package manager](https://github.com/astral-sh/uv)
- **ffmpeg** on PATH (required for audio normalisation)
- speech-mcp running on port 10909 (optional: without it the fallback audio is used)

### 2. Configure

```powershell
Copy-Item .env.example .env
```

The defaults work against the bundled Asterisk container. The ARI password in
`.env` must match `[robofang] password` in `asterisk/ari.conf`.

### 3. Start the stack

```powershell
docker compose up -d
```

Verify ARI is up before placing calls:

```powershell
docker exec robofang-telephony-gateway asterisk -rx "http show status"
# expect: Server Enabled and Bound to 0.0.0.0:8088
```

### 4. Install and run the server

```powershell
uv sync
uv run telephony-mcp
```

### 5. Verify it actually works

```powershell
uv run pytest tests -v
```

The suite includes a live call lifecycle test against the `Local/echo@test`
dialplan extension, so no SIP softphone and no trunk are needed. Live tests skip
automatically when Asterisk is not running.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `TELEPHONY_PROVIDER` | `asterisk` | `asterisk` or `twilio` |
| `ASTERISK_ARI_URL` | `http://localhost:8088/ari` | ARI base URL |
| `ASTERISK_ARI_USER` | `robofang` | ARI user (`asterisk/ari.conf`) |
| `ASTERISK_ARI_PASS` | `robofang_pass` | ARI password, must match `ari.conf` |
| `ASTERISK_OUTBOUND_ENDPOINT` | `provider-endpoint` | PJSIP endpoint in `asterisk/pjsip.conf` |
| `SPEECHOPS_BASE_URL` | `http://localhost:10909` | speech-mcp backend (**not** 10918) |
| `SPEECHOPS_TTS_PROVIDER` | `windows` | `windows` works offline; `gemini` needs a key |
| `SPEECHOPS_TTS_VOICE` | `default` | Voice id for the selected provider |

## SIP trunk

`asterisk/pjsip.conf` ships a provider block with placeholder values
(`YOUR_SIP_DOMAIN`, `YOUR_USER`, `YOUR_PASSWORD`). It cannot register until real
credentials are supplied. Any SIP trunk provider works; the configuration is not
specific to one country. Without a trunk, calls can only reach local endpoints
such as `Local/echo@test` or a registered softphone.

## Security

- `asterisk/http.conf` binds the ARI HTTP server to `0.0.0.0` inside the
  container so a published host port can reach it. **Do not expose port 8088
  beyond localhost or a trusted LAN without TLS and authentication review.**
- ARI credentials live in `.env` (gitignored) and `asterisk/ari.conf`.
  `telephony_status` reports whether the password is set but never returns it.
- Never commit `.env`.

## Development

```powershell
uv run ruff check .
uv run ruff format --check .
uv run pytest tests -q
```

## Fleet ecosystem

| Layer | Repo | What it provides | Hardware |
|---|---|---|---|
| **Voice** | **telephony-mcp** (you are here) | PSTN calls via SIP trunk | Asterisk container |
| **Data** | [4g-usb-phone-mcp](https://github.com/sandraschi/4g-usb-phone-mcp) | Signal telemetry, SMS, band lock | Huawei E3372 |
| **RF** | `sdr-mcp` (planned) | Raw spectrum, private cell | RTL-SDR v4 / HackRF |

Telephony-mcp places calls over the LTE link that 4g-usb-phone-mcp monitors and
controls. In a field deployment, 4g-usb-phone-mcp checks signal quality before a
call is placed, avoiding failed PSTN attempts on a poor link. See
[4g-usb-phone-mcp](https://github.com/sandraschi/4g-usb-phone-mcp) for
integration scenarios.

`send_sms` exists here for the Twilio path only. For the LTE link, SMS belongs to
`4g-usb-phone-mcp`.

---

Engineering the digital bridge for autonomous agency.
