# SpectraX Architecture

**Status:** reflects Phases 0–3 and the Phase 4 dashboard. HTTP reference: [API.md](API.md).

## Overview

SpectraX is a **modular monolith**:

1. **MediaMTX** — RTSP/RTSPS/HLS ingest (child process by default, or external unit).
2. **Python core** — one process: FastAPI (uvicorn) + detector threads + recording manager.
3. **Clients** — browser dashboard (session cookie) or machine clients (bearer API keys).

```
cameras ──rtsps──▶ MediaMTX
                     │
                     ▼ pull
              spectrax serve (uvicorn main process)
              ┌─────────────────────────────────────┐
              │ lifespan: secrets, MediaMTX?, DB,   │
              │           DetectorManager           │
              │ FastAPI create_app + app.state DI    │
              │ routes → Depends(get_*)             │
              └─────────────────────────────────────┘
                    │ cookie / Bearer
                    ▼
              browser · future modules
```

## Repository layout

```
SpectraX/
├── pyproject.toml              # package metadata, ruff, pytest, entry points
├── config/spectrax.yml         # example config (no secrets)
├── models/                     # YOLO weights (gitignored *.pt)
├── src/spectrax/
│   ├── cli.py                  # Typer: serve, setup, doctor, admin, apikey, reset, credentials
│   ├── interactive.py          # prompts: first-run setup, credentials edit
│   ├── app.py                  # create_app() factory
│   ├── runtime.py              # production lifespan (MediaMTX + detection stack)
│   ├── config.py               # SpectraXSettings (pydantic-settings) + MediaMTX YAML helpers
│   ├── secrets.py              # SecretsStore: file / keyring / memory
│   ├── credentials.py          # domain API over SecretsStore
│   ├── auth_gate.py            # middleware, session, bearer, rate limit
│   ├── paths.py                # project_root, state_dir, default config/TLS/models
│   ├── api/deps.py             # get_recordings_api, get_detector_manager, …
│   ├── routes/                 # /api/v1, MediaMTX callback, dashboard files
│   ├── detection/              # detector + DetectorConfig + backends/ seam
│   ├── recording/              # RecordingsAPI (db) + RecordingManager
│   ├── mediamtx/               # process launch/stop
│   ├── visualizer.py           # legacy start_visualizer bridge
│   └── web/                    # built dashboard (scripts/build_dashboard.sh), committed
├── tests/                      # pytest (web-test CI suite + full-stack locals)
├── deploy/systemd/             # spectrax.service, mediamtx.service
└── scripts/                    # surveillance.sh (launcher), build_dashboard.sh, export_openapi_v1.py
```

## Process topology

### Development / default (`mediamtx.managed: true`)

```bash
spectrax serve --config config/spectrax.yml
```

- **Main process:** uvicorn + FastAPI.
- **Lifespan startup:** secrets/settings → recording DB → detectors → optional MediaMTX child →
  optional `spectrax-notifier` child.
  `serve` opens its port before startup, so an auth request that MediaMTX sends early waits for
  the answer instead of failing: some camera apps give up after one refusal. MediaMTX starts
  after the model is loaded, to keep that wait below its timeout. The detectors' first RTSP
  attempt fails; the capture loop retries every `detection.stream.reconnect_interval` seconds.
- **Lifespan shutdown:** stop the notifier → stop detectors → close DB → terminate MediaMTX.
- No daemon-thread API server; no `os._exit` watchdog.

### Production Linux (`mediamtx.managed: false`)

- systemd `mediamtx.service` + `spectrax.service` (`After=mediamtx.service`).
  MediaMTX's config must point `authHTTPAddress` at the core's loopback port; until the
  core is serving, every stream connection is denied (see `deploy/README.md`).
- `spectrax serve --no-mediamtx` or config `mediamtx.managed: false`.
- Secrets: `SPECTRAX_SECRETS_BACKEND=file`, `SPECTRAX_STATE_DIR=/var/lib/spectrax`.

See `deploy/README.md`.

## Core modules

| Module | Role |
|--------|------|
| `cli.py` | Operator interface |
| `app.py` | App factory, middleware, exception handlers |
| `runtime.py` | Production lifespan wiring |
| `config.py` | `SpectraXSettings`, `load_settings`, MediaMTX `write_cfg` |
| `secrets.py` / `credentials.py` | Secrets backends + admin/API-key/stream secrets |
| `auth_gate.py` | Auth middleware (cookie or Bearer) |
| `api/deps.py` | DI accessors on `request.app.state` |
| `detection/` | YOLO + supervision pipeline |
| `recording/` | SQLite + clip buffering |
| `mediamtx/` | Subprocess control |
| `notifier.py` | Telegram setup, `spectrax-notifier` child process |
| `routes/*` | HTTP surface (no module-level setters) |

## Dependency injection

Routes **must not** use module globals / `set_*` setters.

```python
# app.state populated by create_app / lifespan
app.state.settings
app.state.config_file          # --config path or None; set = settings API is read-only
app.state.recordings_api
app.state.recordings_dir
app.state.detector_manager
app.state.secrets              # SecretsStore (select_secrets_store() if not passed)
app.state.session_signing_key  # optional override; else read from secrets
app.state.secure_cookies
app.state.login_attempts       # per-app login rate-limit state

# routes
from spectrax.api.deps import get_recordings_api, get_detector_manager
```

Tests use `create_app(...)` / `tests.conftest.create_test_app` without MediaMTX or torch.

## Dashboard

A static Next.js export from a separate UI repository, committed in `src/spectrax/web/`.
`scripts/build_dashboard.sh` rebuilds it and records the UI commit in `ui-commit.txt`.
`routes/pages.py` serves it as the router's fallback, so it only answers paths that no route
matched and cannot shadow `/api/v1`.

- The file list and the CSP script hashes are read once at startup. Requests must match a listed
  file exactly, which rules out path traversal and directory listings.
- `AuthMiddleware` protects every page except the login page and its assets. Browsers without a
  session go to `/login/?next=<path>`.
- It is same-origin, so there is no CORS setup. That is part of the CSRF protection, together
  with the `SameSite=Strict` cookie.

## Configuration

- **Files:** `config/spectrax.yml`, then `state_dir()/setup.yml` (from `spectrax setup` and `PATCH /api/v1/system/settings`) → `SpectraXSettings`. `--config` replaces both.
- **Env:** `SPECTRAX_` + nested `__` (e.g. `SPECTRAX_NETWORK__BIND=0.0.0.0`).
- **Secrets never in YAML** — `SecretsStore` only.
- Class filters: `null` or `[]` → “all” (`list[str] | None`).

## Auth model (Phase 0)

| Mechanism | Use |
|-----------|-----|
| Admin password (argon2) | Dashboard login → signed session cookie (`HttpOnly`, `SameSite=Strict`) |
| API keys (`sx_…`, SHA-256 hashed) | Machine clients; scopes `read` / `admin` |
| Fail-closed | No admin hash → login **503** |
| Keychain service name | Still `video-feed-mediamtx` (compat) |
| Stream auth (Phase 3) | MediaMTX holds no passwords: `authMethod: http` asks `POST /internal/mediamtx-auth` (loopback peers only; publisher may publish, viewer may read) |

## Data flow

1. Cameras publish RTSPS to MediaMTX.
2. Detectors pull RTSP(S) with viewer credentials.
3. The live view (MJPEG) shows every camera frame 0.5 s late, with or without detection. If
   `detection.enabled`, YOLO + ByteTrack process recent frames at their own speed → boxes on
   the live view, events and recording triggers.
4. Clips + metadata → SQLite under `recordings_dir`.
5. `/api/v1` serves JSON, clips and streams behind auth. The dashboard is a client of it.

## Testing

| Suite | Command |
|-------|---------|
| CI (slim) | `pip install -e ".[web-test,dev]"` + characterization/dashboard/auth/config/secrets/app/runtime/layout tests |
| Full stack | `pip install -e ".[cv,dev]"` + recording/db/supervision tests |

Markers: `unit`, `api`, `db`, `recording`, `detection`, `slow`, `requires_mediamtx`, `integration`.

## Roadmap (see docs/PLAN.md)

| Phase | Status |
|-------|--------|
| 0 Security | Done |
| 1 Repackage (`src/spectrax`) | Done |
| 2 DI + lifespan + CLI | Done |
| 3 `/api/v1` + SSE EventBus + MediaMTX auth callback | Done |
| 4 Docs, dashboard on `/api/v1`, first external module | Dashboard done; the module lives in its own repository |

## Contributing

1. Branch off `main` with type prefix (`feat/`, `fix/`, `docs/`).
2. Prefer TDD for new behavior; keep the characterization tests green.
3. Lint only files you touch (`ruff check --select E,F,B`); no mass reformat.
4. Never commit secrets or `*.pt` weights.
