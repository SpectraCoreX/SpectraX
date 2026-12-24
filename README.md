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
- **API + dashboard** — Session cookie (browser) or bearer API keys (machines)
- **Deploy targets** — macOS and Linux (including headless via file secrets)

## Requirements

- **Python ≥ 3.11**
- **MediaMTX** on `PATH` (`brew install mediamtx`, or [releases](https://github.com/bluenviron/mediamtx/releases))
- 4GB+ RAM (more for multi-camera)

## Quick start

### 1. Install (once)

```bash
brew install mediamtx      # Linux: use the MediaMTX releases page

git clone https://github.com/SpectraCoreX/SpectraX.git
cd SpectraX
python3.12 -m venv venv
source venv/bin/activate   # Windows: .\venv\Scripts\activate
pip install -e ".[cv,dev]"
```

### 2. Start

```bash
source venv/bin/activate   # in every new terminal
spectrax
```

The first run asks three questions, then starts:

| Question | Answer |
|----------|--------|
| Dashboard password | At least 8 characters. You sign in to the dashboard with it |
| Camera names | For example `iphone, front-door`. A plain `iphone` becomes `video/iphone` |
| Allow other devices on your network? | **Yes** if a camera is a phone or another device. **No** keeps everything on this computer |

Later runs start right away. The first start also downloads the YOLO model set in
`detection.model`. Press Ctrl+C to stop; shutdown takes about 10 seconds.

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

Open `http://127.0.0.1:8080/login` and sign in with the dashboard password. The port is
`detection.port` in the config. Clips are saved in `~/video-feed-recordings`.

## Change settings and passwords

| To change | Run | Takes effect |
|-----------|-----|--------------|
| Cameras, network access | `spectrax setup` | After a restart |
| Dashboard password | `spectrax credentials edit` | At once. Every browser has to sign in again |
| Camera password | `spectrax credentials edit` | On the next connection. Update it in the camera app |
| Viewer password (VLC, HLS) | `spectrax credentials edit` | At once for viewers. Restart SpectraX so its detector uses it |
| Everything else | Edit `config/spectrax.yml` | After a restart |

Passwords are typed at hidden prompts and stored in the macOS Keychain, or in a private
file on Linux, never in the config. `spectrax credentials edit` can also generate a random
camera or viewer password. `spectrax reset` wipes every password and API key.

## Troubleshooting

Start with `spectrax doctor`. It checks the installation and shows the config files in use.

| Problem | Check |
|---------|-------|
| Phone cannot connect | Run `spectrax setup` and allow other devices, then restart. Check the computer's firewall |
| Camera reports an authentication error | Use the `publisher` login, not the dashboard password. A wrong camera name in the URL gives the same error. Compare all three with `spectrax credentials show-stream` and the URL printed at startup |
| Camera edit in `config/spectrax.yml` has no effect | `spectrax setup` answers override it. Run `spectrax setup` again |
| Login returns 503 | No dashboard password is set. Run `spectrax setup` |
| Detection is slow | Set `detection.model` to `yolov8n.pt`, the fastest model |

The server log has a `MediaMTX auth denied` line for each refused login, and `camera=unknown` in it means the camera name is wrong.

## Install options

| Command | Use |
|---------|-----|
| `pip install -e ".[cv,dev]"` | Full stack (torch, OpenCV, YOLO) + tests |
| `pip install -e ".[web-test,dev]"` | API/auth tests only (no torch) — used by CI |
| `pip install -e ".[cv]"` | Runtime without dev tools |

Lockfiles: `requirements.lock.txt` (full), `requirements-web-test.lock.txt` (slim).

## Configuration

Main file: **`config/spectrax.yml`** (no secrets in YAML). `spectrax setup` leaves it
unchanged and saves cameras and `network.bind` to `setup.yml` in the state directory. Those
two settings then override the main file, unless you pass `--config`. `spectrax` and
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
spectrax admin set-password
spectrax apikey create --name notifier --scope read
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
| Browser dashboard | `POST /auth/login` with admin password → `HttpOnly` session cookie |
| Scripts / modules | `Authorization: Bearer sx_…` (`read` or `admin` scope) |
| Admin password unset | Login returns **503** (API is not open) |

```bash
# Session (cookie jar)
curl -c jar -b jar -X POST http://127.0.0.1:8080/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"password":"your-admin-password"}'
curl -c jar -b jar http://127.0.0.1:8080/api/recordings

# Bearer
curl -H "Authorization: Bearer sx_…" http://127.0.0.1:8080/status
```

Default bind is **`127.0.0.1`**. Only use `0.0.0.0` after admin password + API keys are set.

## REST API

Base URL: `http://127.0.0.1:8080` (or your `detection.port`).

### `/api/v1` (module contract)

| Method | Path | Auth | Response model | Legacy equivalent |
|--------|------|------|----------------|-------------------|
| POST | `/api/v1/auth/login` | public, rate-limited | `LoginResponse` | `POST /auth/login` |
| POST | `/api/v1/auth/logout` | read | `LogoutResponse` | `POST /auth/logout` |
| GET | `/api/v1/streams` | read | `StreamList` | `/api/streams`, `/feeds` |
| GET | `/api/v1/streams/{stream_id}` | read | `Stream` | `/status?feed=` |
| GET | `/api/v1/streams/{stream_id}/live.mjpeg` | read | MJPEG | `/video/stream?feed=` |
| GET | `/api/v1/streams/{stream_id}/snapshot.jpg` | read | JPEG | `/video/jpeg/{id}` |
| GET | `/api/v1/recordings` | read | `RecordingList` | `/api/recordings` |
| GET | `/api/v1/recordings/{recording_id}` | read | `Recording` | `/api/recordings/{id}` |
| GET | `/api/v1/recordings/{recording_id}/video` | read | MP4 | `/recordings/{path}` |
| GET | `/api/v1/recordings/{recording_id}/thumbnail` | read | JPEG | `/recordings/{path}` |
| DELETE | `/api/v1/recordings/{recording_id}` | **admin** | `DeleteResult` | `DELETE /api/recordings/{id}` |
| GET | `/api/v1/stats/objects` | read | `ObjectStatsResponse` | `/api/stats/objects` |
| GET | `/api/v1/stats/time` | read | `TimeStatsResponse` | `/api/stats/times` |
| GET | `/api/v1/stats/streams/{stream_id}` | read | `StreamRecordingStats` | — |
| GET | `/api/v1/stats/summary` | read | `RecordingSummary` | `/api/recordings/stats` |
| GET | `/api/v1/system/health` | read | `Health` | — |
| GET | `/api/v1/system/status` | read | `SystemStatus` | `/status` |
| GET | `/api/v1/system/config` | read | `RedactedConfig` (no `security`) | — |

v1 errors use `{"error": {"code", "message"}}`. Frozen OpenAPI: [docs/openapi-v1.json](docs/openapi-v1.json)
(regenerate with `python scripts/export_openapi_v1.py`).

### Legacy routes (deprecated)

**Legacy paths** (everything outside `/api/v1`) are deprecated and will be removed once the dashboard moves to `/api/v1` (Phase 4). They keep working unchanged until then.

| Method | Path | Auth | Notes |
|--------|------|------|-------|
| POST | `/auth/login` | rate-limited | Sets session cookie |
| POST | `/auth/logout` | — | Clears cookie |
| GET | `/login` | public | Login page |
| GET | `/` | read | Viewer |
| GET | `/recordings.html` | read | Recordings UI |
| GET | `/status` | read | Detector status |
| GET | `/feeds` | read | Feed list |
| GET | `/video/stream` | read | MJPEG (cookie works in `<img>`) |
| GET | `/video/jpeg/{id}` | read | Single JPEG |
| GET | `/api/recordings` | read | List/filter |
| GET | `/api/recordings/{id}` | read | Detail |
| DELETE | `/api/recordings/{id}` | **admin** | Delete clip |
| GET | `/api/recordings/stats` | read | Stats |
| GET | `/api/alerts` | read | Alerts |
| GET | `/api/stats/objects` | read | Object stats |
| GET | `/api/stats/times` | read | Time stats |
| GET | `/api/streams` | read | Streams + recording stats |
| GET | `/recordings/{path}` | read | File/thumbnail (path-safe) |

`/paths` was removed in Phase 0. Events: `GET /api/v1/events` (history) and
`GET /api/v1/events/stream` (SSE with `Last-Event-ID` replay).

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
│   └── templates/
├── tests/
├── deploy/systemd/         # spectrax.service + mediamtx.service
└── scripts/surveillance.sh
```

## Production (Linux)

See [deploy/README.md](deploy/README.md):

- `mediamtx.managed: false` + dual systemd units
- `SPECTRAX_SECRETS_BACKEND=file` and `SPECTRAX_STATE_DIR=/var/lib/spectrax`

## Development & tests

```bash
pip install -e ".[web-test,dev]"
pytest tests/test_api_characterization.py tests/test_api_v1.py \
  tests/test_openapi_contract.py tests/test_auth.py \
  tests/test_config_model.py tests/test_secrets_store.py \
  tests/test_app_factory.py tests/test_runtime.py tests/test_package_layout.py \
  tests/test_setup_cli.py
```

CI runs that suite on Ubuntu × Python 3.11/3.12 (no torch).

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
