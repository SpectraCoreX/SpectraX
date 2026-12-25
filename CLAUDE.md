# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Layout

The installable package lives under **`src/spectrax/`** (import name `spectrax`).
Install from the repo root with an editable install — do **not** set `PYTHONPATH`.

```
src/spectrax/          # Python package
config/spectrax.yml    # example config (no secrets)
models/                # YOLO weights (gitignored *.pt)
tests/                 # pytest suite
src/spectrax/web/      # built dashboard, generated: never edit by hand
```

## Environment

A `venv/` (or `.venv/`) at the repo root is the expected environment; activate it
before running anything. `scripts/surveillance.sh` auto-activates it.

```bash
python3 -m venv venv && source venv/bin/activate
pip install -e ".[cv,dev]"              # full stack (opencv, torch, etc.)
# or, for API tests only (no torch):
pip install -e ".[web-test,dev]"
```

MediaMTX must be on `PATH` (`brew install mediamtx`); the launcher hard-fails without it.
Config lives in `config/spectrax.yml`; any field can be overridden with a
`SPECTRAX_` env var using `__` for nesting (e.g. `SPECTRAX_NETWORK__BIND=0.0.0.0`).
`spectrax setup` (`cameras`, `network.bind`) and `PATCH /api/v1/system/settings` never edit
that file: they merge changes into `state_dir()/setup.yml` with `update_setup_overlay`. It is
layered over the config file unless `--config` is given. Env vars win over both.
Two more env vars: `SPECTRAX_STATE_DIR` (runtime state; default
`~/Library/Application Support/spectrax` on macOS, `~/.local/share/spectrax`
elsewhere) and `SPECTRAX_SECRETS_BACKEND` (`auto` | `keyring` | `file`).
Credentials are generated at runtime into a `SecretsStore`: with `auto`, macOS
uses the OS keychain (service `video-feed-mediamtx`, name kept for Phase 0
compatibility) and Linux uses a mode-0600 file at `$SPECTRAX_STATE_DIR/secrets.yml`.
Never put them in the config file. `spectrax reset` wipes them.

## Running

From the repo root after editable install:

```bash
spectrax                              # first-run setup if needed (TTY only), then serve
spectrax serve                        # start, never prompts (systemd uses it with --config)
./scripts/surveillance.sh serve       # same, activates the venv first
spectrax doctor
surveillance serve                    # temporary alias for spectrax
```

The CLI is Typer (`src/spectrax/cli.py`; prompts live in `interactive.py`): `serve`,
`setup`, `notifier setup`, `doctor`, `reset`, `admin`, `apikey`, `credentials`. Deprecated aliases: `config`, `start`, `quick`.
Removed: `run`, `detect`.

## Testing

Run pytest from the **repo root** (not a nested package dir):

```bash
pytest
pytest tests/test_auth.py::test_name    # single test
pytest -m unit                          # by marker
```

`pyproject.toml` sets `--strict-markers`, so any new marker must be added to
`[tool.pytest.ini_options].markers`
(`unit, integration, db, recording, detection, slow, requires_mediamtx, api`).
CI uses the slim web-test extra (no torch) and runs characterization/dashboard/auth/layout tests only.

Coverage is sparse and concentrated on DB/recording/storage/auth; many modules
still lack tests. Characterization tests in `tests/test_api_characterization.py`
are the regression net for routes, `tests/test_dashboard.py` for the served UI.

## Style

Ruff config lives in `pyproject.toml` (`ruff check .`, `ruff format .`).
The existing code predates it and is not clean — lint the files you touch;
do not mass-reformat the repo as a side effect of another change.

Otherwise follow the conventions of the file you are editing: 4-space indent,
docstrings on public modules and functions, `typing` annotations, `@dataclass`
for config objects, relative or absolute package imports (`from spectrax…`
or `from .constants import …`).

## Git

Branch off `main` with a type prefix (`docs/`, `feat/`, `fix/`) and merge via PR.
Never commit directly to `main`.

## Gotchas

- **No `sys.path` / `PYTHONPATH` hacks** — use `pip install -e .`.
- **Routes use DI via `app.state` + `api/deps.py`.** Wire services in
  `create_app` / production lifespan (`runtime.py`). New endpoints go in
  `routes/` and take `Depends(get_*)`. See `src/spectrax/routes/README.md`.
  Auth state is per-app too: `app.state.secrets` (SecretsStore),
  `session_signing_key`, `secure_cookies`, `login_attempts`. `credentials.*`
  functions take the store explicitly; there is no module-global store.
- **Two class filters that look alike**: `detection.filters.classes` controls
  what is *detected*, `recording.record_objects` controls what is *recorded*.
  `null` or `[]` means "all" for both (settings normalize `[]` → `None`).
- **Cameras always run**: `detection.enabled: false` keeps `DetectorManager` and the live view, but
  loads no model and registers no stream with the recorder. Only `serve --no-detection` skips them.
- **Two images per camera**: `live.mjpeg` plays `live_frames` 0.5 s late (never modify a frame in
  it), because Wi-Fi cameras send frames in groups, and draws matching `overlays`; `snapshot.jpg` is `latest_frame`, the processed frame its boxes came from.
  Set `latest_frame` before publishing a detection: Telegram fetches the snapshot on the event.
- **`recording.codec` must be `avc1`** — `mp4v` produces clips the browser
  player cannot play. Re-verify playback after any OpenCV bump.
- **RTSPS uses a self-signed cert** generated at runtime (`server.crt` /
  `server.key` at the repo root, gitignored); clients will show security
  warnings. Detectors skip verification, so `build_viewer_rtsp_urls` must only
  ever return loopback URLs. The generated `mediamtx.yml` is written under `state_dir()` and holds
  no stream passwords. API auth is session cookie or bearer API key (Phase 0).
- **MediaMTX stream auth is an HTTP callback** (`authMethod: http` →
  `POST /internal/mediamtx-auth`, `routes/mediamtx_auth.py`). Only loopback TCP
  peers may call it (403 otherwise; `X-Forwarded-For` ignored); it bypasses
  session/bearer auth. So `network.bind` must be `127.0.0.1`, `0.0.0.0`, `::1`
  or `::` — a specific LAN IP is rejected. MediaMTX listeners bind to the same
  address. `serve` opens its port before startup and starts MediaMTX after the
  detectors, so that a camera's auth check waits instead of failing: camera apps give up after
  a refusal. Detectors' first RTSP attempt fails; the capture loop's reconnect covers it.
- **Passwords changed by the CLI reach a running server** because the secrets stores read
  their backend on every call; do not cache values. The exception is the viewer password,
  which detectors hold in their URL until a restart. `set_admin_password` also rotates the
  session signing key. Stream passwords cannot contain `:` (MediaMTX rejects them).
- **Telegram alerts** run as a child process (`notifier.py`) only if `state_dir()/notifier.env`
  exists. Use a scratch `SPECTRAX_STATE_DIR` for manual runs, or real alerts are sent.
- **Path helpers** for config/models/TLS live in `spectrax.paths` — do not
  reintroduce `Path(__file__).parent.parent / "config"`.
- **`/api/v1` is the module contract** (`routes/v1.py`, models in `api/models.py`).
  `docs/openapi-v1.json` is frozen: after changing a v1 route, run
  `python scripts/export_openapi_v1.py` or `test_openapi_contract.py` fails.
  There are no un-versioned routes; handlers in `routes/{auth,recordings,statistics,video,files}.py`
  have no router of their own and are registered by `v1.py`.
  The `/internal` callback must stay out of the schema (`include_in_schema=False`).
  When code and docs disagree, trust the code and update docs in the same PR.
- **The dashboard is a static export** of the separate UI repo, committed in `src/spectrax/web/`.
  Update it only with `scripts/build_dashboard.sh <ui-checkout> [commit]`, then restart.
  `routes/pages.py` serves it as `app.router.default`, not as a mount at `/`, which would hide
  v1's 405s and slash redirects. File list and CSP hashes are computed at startup.
- **Public paths** are in `auth_gate.PUBLIC_PATHS` plus `/_next/`. The middleware must use
  `request.scope["path"]`: `request.url.path` depends on the client's `Host` header.
- **No CORS**: the UI is same-origin, and cross-origin `PATCH`/`DELETE` must stay impossible.
- **Events** (`spectrax/events.py`): `EventBus.publish` runs on detector/recorder
  threads, inserts into the `events` table of `recordings.db` (WAL), then fans out
  to SSE queues via `call_soon_threadsafe`. Never `await` or do network I/O in it.
  SSE tests must end the stream themselves (see `tests/test_api_events.py`).
