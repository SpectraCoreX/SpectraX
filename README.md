# SpectraX — Unified Surveillance System

SpectraX is a local surveillance core: MediaMTX RTSP/HLS ingest, YOLO object detection,
event-based recording, and an authenticated FastAPI dashboard/API.

> ⚠️ SpectraX uses a self-signed certificate for RTSPS by default, which can trigger
> security warnings in clients. For production, replace it with a CA-signed cert.

## What it does

- **Streaming** — RTSP / RTSPS / HLS via [MediaMTX](https://github.com/bluenviron/mediamtx)
- **Detection** — [Ultralytics YOLOv8](https://github.com/ultralytics/ultralytics) +
  [Roboflow supervision](https://github.com/roboflow/supervision) (ByteTrack, annotators)
- **Recording** — Event clips with pre/post buffers, SQLite metadata, browser-playable `avc1`
- **Alerts** — Telegram messages with a picture, through
  [spectrax-notifier](https://github.com/SpectraCoreX/spectrax-notifier)
- **API + dashboard** — Session cookie (browser) or bearer API keys (machines)
- **Deploy targets** — macOS and Linux (including headless via file secrets)

## Requirements

- **Python ≥ 3.11**
- **MediaMTX** on `PATH` (`brew install mediamtx`, or [releases](https://github.com/bluenviron/mediamtx/releases))
- 4GB+ RAM (more for multi-camera)

## Quick start

Prefer to have an AI agent do it? See [Instructions for AI agents](#instructions-for-ai-agents).

### 1. Install (once)

```bash
brew install mediamtx      # Linux: use the MediaMTX releases page

git clone https://github.com/SpectraCoreX/SpectraX.git
cd SpectraX
python3.12 -m venv venv
source venv/bin/activate
pip install -e ".[cv,notifier]"
```

### 2. Start

```bash
source venv/bin/activate   # in every new terminal
spectrax
```

This one command starts everything: cameras, detection, recording, the dashboard and, once
you have set them up in step 5, the Telegram alerts. The first run asks three questions:

| Question | Answer |
|----------|--------|
| Dashboard password | At least 8 characters. You sign in to the dashboard with it |
| Camera names | For example `iphone, front-door`. A plain `iphone` becomes `video/iphone` |
| Allow other devices on your network? | **Yes** if a camera is a phone or another device. **No** keeps everything on this computer |

Later runs start right away. The first start also downloads the YOLO model set in
`detection.model`. Press Ctrl+C to stop
everything.

> With network access on, the dashboard is served to your network over plain HTTP. Use it
> only on a network you trust.

### 3. Connect a camera

Show the camera login in a second terminal:

```bash
spectrax credentials show-stream
```

In an RTSP publishing app on the phone or camera, enter:

| Field | Value |
|-------|-------|
| URL | `rtsps://<computer-ip>:8322/video/iphone` (startup prints the URL for each camera) |
| User | `publisher` |
| Password | The publisher password from `show-stream` |

This is not the dashboard password: SpectraX generates a separate one for cameras. To choose
your own, run `spectrax credentials edit`. The app must accept a self-signed certificate.

No camera at hand? Publish a video file instead:

```bash
ffmpeg -re -stream_loop -1 -i some-video.mp4 -an -c:v libx264 -pix_fmt yuv420p \
  -f rtsp -rtsp_transport tcp \
  "rtsps://publisher:<publisher-password>@127.0.0.1:8322/video/iphone"
```

### 4. Watch

Open `http://127.0.0.1:8080` and sign in with the dashboard password. The port is
`detection.port` in the config. Clips are saved in `~/video-feed-recordings`.

### 5. Get Telegram alerts

```bash
spectrax notifier setup
```

It shows how to create a Telegram bot, then asks for its token, finds your chat and asks
whether to include pictures, which are uploaded to Telegram. Restart SpectraX afterwards.
From then on the alerts start and stop with it.

## Instructions for AI agents

To have an AI coding agent install SpectraX, give it this repository's address and ask it to
follow this section.

Agent, follow these steps in order. Stop and tell the user if a check fails.

1. Check the requirements: `git`, `openssl`, Python 3.11 or 3.12, and `mediamtx` on `PATH`. On
   macOS, install MediaMTX with `brew install mediamtx`. On Linux, use its
   [releases page](https://github.com/bluenviron/mediamtx/releases). Ask before you install
   anything system-wide.
2. Install. The download is large, because it includes PyTorch:
   ```bash
   git clone https://github.com/SpectraCoreX/SpectraX.git
   cd SpectraX
   python3.12 -m venv venv
   venv/bin/pip install -e ".[cv,notifier]"
   ```
   Check: `venv/bin/spectrax --help` works and `venv/bin/spectrax-notifier` exists.
3. Ask the user to run these in their own terminal, in the SpectraX folder. You cannot run
   them: they need a terminal and ask for secrets. The second one is only for Telegram alerts.
   ```bash
   venv/bin/spectrax setup
   venv/bin/spectrax notifier setup
   ```
4. Run `venv/bin/spectrax doctor`. Check: it exits with code 0 and its output contains
   `Admin password is set` and, if the user wanted alerts, `Telegram alerts: on`.
5. Ask the user to start `venv/bin/spectrax` in their own terminal and keep it open. The first
   start downloads a detection model. Check: `curl -s -o /dev/null -w '%{http_code}'
   http://127.0.0.1:8080/login/` prints `200`.
6. Help the user connect a camera with [step 3 of the quick start](#3-connect-a-camera). They
   run `venv/bin/spectrax credentials show-stream` themselves, because it shows passwords.

Rules:

- Never ask the user to paste a password, bot token or API key into the chat.
- Never print or commit files from the state folder (`~/Library/Application Support/spectrax`
  on macOS, `~/.local/share/spectrax` on Linux). They hold secrets.
- Change settings with `spectrax setup` or `config/spectrax.yml`. Never put a secret in that file.
- Do not run `spectrax reset`. It deletes every password and API key.
- Do not stop a running SpectraX without asking. It may be recording.
- Do not set `PYTHONPATH`, and do not edit `src/spectrax/web/`, which is generated.

## Change settings and passwords

| To change | Run | Takes effect |
|-----------|-----|--------------|
| Cameras, network access | `spectrax setup` | After a restart |
| Dashboard password | `spectrax credentials edit` | At once. Every browser has to sign in again |
| Camera password | `spectrax credentials edit` | On the next connection. Update it in the camera app |
| Viewer password (VLC, HLS) | `spectrax credentials edit` | At once for viewers. Restart SpectraX so its detector uses it |
| Telegram bot, chat, pictures | `spectrax notifier setup` | After a restart |
| Everything else | Edit `config/spectrax.yml` | After a restart |

Passwords are typed at hidden prompts and stored in the macOS Keychain, or in a private
file on Linux, never in the config. `spectrax credentials edit` can also generate a random
camera or viewer password. `spectrax reset` wipes every password, API key
and the Telegram setup.

## Troubleshooting

Start with `spectrax doctor`. It checks the installation and shows the config files in use.

| Problem | Check |
|---------|-------|
| Phone cannot connect | Run `spectrax setup` and allow other devices, then restart. Check the computer's firewall |
| Camera reports an authentication error | Use the `publisher` login, not the dashboard password. A wrong camera name in the URL gives the same error. Compare all three with `spectrax credentials show-stream` and the URL printed at startup |
| Camera edit in `config/spectrax.yml` has no effect | The saved `setup.yml` overrides it. Run `spectrax setup` again |
| Login returns 503 | No dashboard password is set. Run `spectrax setup` |
| No Telegram alerts | `spectrax doctor` shows whether they are on. If they are, look for `Telegram` in the server log |
| Every alert arrives twice | A second `spectrax-notifier` is running. SpectraX starts its own, so stop the other one |
| Detection is slow | Set `detection.model` to `yolov8n.pt`, the fastest model |

The server log has a `MediaMTX auth denied` line for each refused login, and `camera=unknown` in it means the camera name is wrong.

## Install options

| Command | Use |
|---------|-----|
| `pip install -e ".[cv,notifier]"` | Everything a user needs, with Telegram alerts |
| `pip install -e ".[cv,dev]"` | Full stack (torch, OpenCV, YOLO) + tests |
| `pip install -e ".[web-test,dev]"` | API/auth tests only (no torch) — used by CI |
| `pip install -e ".[cv]"` | Runtime without dev tools |

Lockfiles: `requirements.lock.txt` (full), `requirements-web-test.lock.txt` (slim).

## Configuration

Main file: **`config/spectrax.yml`** (no secrets in YAML). `spectrax setup` and the settings
API leave it unchanged and save to `setup.yml` in the state directory. Settings saved there
override the main file, unless you pass `--config`. `spectrax` and
`spectrax doctor` print the files in use.

```yaml
cameras:
  - video/front-door

network:
  bind: "127.0.0.1"    # loopback default; 0.0.0.0 only after auth is configured

detection:
  enabled: true
  port: 8080
  model: "yolov8n.pt"
  confidence: 0.4

recording:
  enabled: true
  codec: "avc1"        # required for browser playback
  recordings_dir: "~/video-feed-recordings"

mediamtx:
  managed: true        # false when MediaMTX is a separate systemd unit

security:
  use_tls: true
```

Env overrides use nested `SPECTRAX_*` keys, e.g. `SPECTRAX_DETECTION__PORT=9090`.

See [Configuration Guide](docs/CONFIGURATION_GUIDE.md).

## CLI

```bash
spectrax                                      # set up if needed, then start
spectrax setup                                # answer the setup questions again
spectrax serve                                # start, never ask (for services)
spectrax serve --config my.yml                # use only this config file
spectrax serve --no-mediamtx                  # external MediaMTX unit
spectrax doctor
spectrax notifier setup                       # connect Telegram alerts
spectrax admin set-password
spectrax apikey create --name my-script --scope read
spectrax apikey list
spectrax apikey revoke <id>
spectrax credentials show-stream
spectrax credentials edit                     # change one password
spectrax reset                                # wipe all secrets
```

Deprecated aliases: `config`, `start`, `quick` → `serve`.  
Removed: `run`, `detect`.

Console scripts: `spectrax` and temporary alias `surveillance`.

## Authentication

| Client | How |
|--------|-----|
| Browser dashboard | `POST /api/v1/auth/login` with admin password → `HttpOnly` session cookie |
| Scripts / modules | `Authorization: Bearer sx_…` (`read` or `admin` scope) |
| Admin password unset | Login returns **503** (API is not open) |

```bash
# Session (cookie jar)
curl -c jar -b jar -X POST http://127.0.0.1:8080/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"password":"your-admin-password"}'
curl -c jar -b jar http://127.0.0.1:8080/api/v1/recordings

# Bearer
curl -H "Authorization: Bearer sx_…" http://127.0.0.1:8080/api/v1/system/status
```

Default bind is **`127.0.0.1`**. Only use `0.0.0.0` after admin password + API keys are set.

## REST API

Base URL: `http://127.0.0.1:8080` (or your `detection.port`).

### `/api/v1` (module contract)

| Method | Path | Auth | Response model |
|--------|------|------|----------------|
| POST | `/api/v1/auth/login` | public, rate-limited | `LoginResponse` |
| POST | `/api/v1/auth/logout` | read | `LogoutResponse` |
| GET | `/api/v1/streams` | read | `StreamList` |
| GET | `/api/v1/streams/{stream_id}` | read | `Stream` |
| GET | `/api/v1/streams/{stream_id}/live.mjpeg` | read | MJPEG |
| GET | `/api/v1/streams/{stream_id}/snapshot.jpg` | read | JPEG |
| GET | `/api/v1/recordings` | read | `RecordingList` |
| GET | `/api/v1/recordings/{recording_id}` | read | `Recording` |
| GET | `/api/v1/recordings/{recording_id}/video` | read | MP4 |
| GET | `/api/v1/recordings/{recording_id}/thumbnail` | read | JPEG |
| DELETE | `/api/v1/recordings/{recording_id}` | **admin** | `DeleteResult` |
| GET | `/api/v1/stats/objects` | read | `ObjectStatsResponse` |
| GET | `/api/v1/stats/time` | read | `TimeStatsResponse` |
| GET | `/api/v1/stats/streams/{stream_id}` | read | `StreamRecordingStats` |
| GET | `/api/v1/stats/summary` | read | `RecordingSummary` |
| GET | `/api/v1/system/health` | read | `Health` |
| GET | `/api/v1/system/status` | read | `SystemStatus` |
| GET | `/api/v1/system/config` | read | `RedactedConfig` (no `security`) |
| GET | `/api/v1/system/settings` | **admin** | `SettingsState` |
| PATCH | `/api/v1/system/settings` | **admin** | `SettingsState` |

v1 errors use `{"error": {"code", "message"}}`. Frozen OpenAPI: [docs/openapi-v1.json](docs/openapi-v1.json)
(regenerate with `python scripts/export_openapi_v1.py`).

The un-versioned routes (`/auth/login`, `/api/recordings`, `/status` and others) were removed
with the old dashboard. [docs/API.md](docs/API.md#removed) lists what replaces each one.
Events: `GET /api/v1/events` (history) and `GET /api/v1/events/stream` (SSE with
`Last-Event-ID` replay).

Full reference: [docs/API.md](docs/API.md).

## Layout (after Phase 1–2)

```
SpectraX/
├── pyproject.toml
├── config/spectrax.yml
├── models/                 # YOLO weights (*.pt gitignored)
├── src/spectrax/
│   ├── cli.py              # Typer entry
│   ├── app.py              # create_app()
│   ├── runtime.py          # lifespan: MediaMTX + detection
│   ├── config.py           # SpectraXSettings
│   ├── secrets.py          # File / keyring / memory stores
│   ├── auth_gate.py
│   ├── api/deps.py         # FastAPI Depends
│   ├── routes/
│   ├── detection/
│   ├── recording/
│   ├── mediamtx/
│   └── web/                # built dashboard (scripts/build_dashboard.sh)
├── tests/
├── deploy/systemd/         # spectrax.service + mediamtx.service
└── scripts/                # surveillance.sh, build_dashboard.sh, export_openapi_v1.py
```

## Production (Linux)

See [deploy/README.md](deploy/README.md):

- `mediamtx.managed: false` + dual systemd units
- `SPECTRAX_SECRETS_BACKEND=file` and `SPECTRAX_STATE_DIR=/var/lib/spectrax`

## Development & tests

```bash
pip install -e ".[web-test,dev]"
pytest tests/test_api_characterization.py tests/test_dashboard.py tests/test_api_v1.py \
  tests/test_openapi_contract.py tests/test_auth.py \
  tests/test_config_model.py tests/test_secrets_store.py \
  tests/test_app_factory.py tests/test_runtime.py tests/test_package_layout.py \
  tests/test_setup_cli.py
```

CI runs that suite on Ubuntu × Python 3.11/3.12 (no torch).

### Dashboard

The dashboard is a static Next.js export, committed in `src/spectrax/web/` and shipped in the
package. Do not edit those files. To update them from a checkout of the UI repository (needs
Node.js and npm), run this, then restart SpectraX:

```bash
scripts/build_dashboard.sh ../perimeter-ui            # the checkout's current commit
scripts/build_dashboard.sh ../perimeter-ui <commit>   # or another one
```

It builds committed code only and records the UI commit in `src/spectrax/web/ui-commit.txt`.

## Documentation

| Doc | Audience |
|-----|----------|
| [Configuration Guide](docs/CONFIGURATION_GUIDE.md) | Operators |
| [API Documentation](docs/API.md) | Integrators |
| [Architecture](docs/ARCHITECTURE.md) | Contributors |
| [Tracking guide](docs/tracking_usage_guide.md) | Tracking feature |
| [Modernization plan](docs/PLAN.md) | Roadmap (Phase 0–3 done) |
| [Deploy](deploy/README.md) | systemd / headless |

## License

See [LICENSE](LICENSE).

## Acknowledgments

- [MediaMTX](https://github.com/bluenviron/mediamtx)
- [Ultralytics YOLOv8](https://github.com/ultralytics/ultralytics)
- [Roboflow Supervision](https://github.com/roboflow/supervision)
- [ByteTrack](https://github.com/ifzhang/ByteTrack)
- [FastAPI](https://fastapi.tiangolo.com/)
