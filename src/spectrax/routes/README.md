# Route modules

Handlers for `/api/v1`, the MediaMTX callback and the dashboard files. Wired by `create_app()`
in `spectrax.app` — **not** by module-level setters.

## Structure

```
routes/
├── __init__.py
├── v1.py            # /api/v1 module contract: registers the handlers below
├── auth.py          # login, logout
├── video.py         # MJPEG stream, single frame
├── files.py         # clip and thumbnail files (traversal and extension checks)
├── recordings.py    # recordings list, detail, delete, summary
├── statistics.py    # object and time stats, stream status
├── settings.py      # /api/v1/system/settings
├── mediamtx_auth.py # POST /internal/mediamtx-auth (loopback only)
└── pages.py         # the built dashboard in spectrax/web/
```

## /api/v1

`v1.py` is the versioned contract. It registers handlers from the domain modules with
`router.add_api_route(path, handler, response_model=...)`; the few wrappers only
look up files or add a 404. Put new logic in the domain handler or service, never in `v1.py`.

- Response models live in `spectrax/api/models.py`. Every v1 JSON route needs one
  (`tests/test_api_v1.py` enforces it).
- `router` carries `Depends(require_read)`; only `POST /api/v1/auth/login` sits on
  `public_router`. Admin routes add `require_admin` in the handler.
- Errors under `/api/v1` use `{"error": {"code", "message"}}` (`spectrax/api/errors.py`,
  handlers in `create_app`). Other paths use `{"detail": ...}`.
- `GET /events` and `GET /events/stream` (SSE) live in `v1.py` and read from the
  `EventBus` (`spectrax/events.py`, `Depends(get_event_bus)`). Publish new event types with
  `bus.publish(type, stream_id, data)` from where the thing happens; add the type to
  `events.EventType`. `publish` is thread-safe and never blocks on SSE clients.
- `GET`/`PATCH /system/settings` (admin) live in `settings.py`. To make another setting
  editable, add it to `EditableSettings` and, with a range, to `SettingsPatch` in
  `api/models.py`. Never add ports, `bind`, TLS, `codec`, `recordings_dir` or passwords.
- After changing a v1 route or model, run `python scripts/export_openapi_v1.py` and commit
  `docs/openapi-v1.json`. Breaking changes go to `/api/v2`.

## Dashboard

`pages.py` serves the static export in `spectrax/web/` as `app.router.default`, so it only sees
requests that no route matched. Files must match the list made at startup exactly. HTML gets a
CSP with the hashes of its inline scripts; only `/_next/static/*` is cached. Rebuild the files
with `scripts/build_dashboard.sh`.

## Dependency injection

Dependencies come from `spectrax.api.deps` and `request.app.state`:

```python
from fastapi import Depends
from spectrax.api.deps import get_recordings_api, get_detector_manager, get_recordings_dir
from spectrax.auth_gate import require_read, require_admin
```

| Dep | Source |
|-----|--------|
| `get_recordings_api` | `app.state.recordings_api` (503 if missing) |
| `get_recordings_dir` | `app.state.recordings_dir` |
| `get_detector_manager` | `app.state.detector_manager` |
| `get_config_file` | `app.state.config_file` (`--config` path, or None) |
| `get_secrets` | `app.state.secrets` (SecretsStore) |
| `get_event_bus` | `app.state.event_bus` (503 if missing) |
| `require_read` / `require_admin` | Session cookie or Bearer key |

**Do not** reintroduce `set_detector_manager` / `set_recordings_*` globals.

## Auth

Everything except `auth_gate.PUBLIC_PATHS`, `/_next/*` and the MediaMTX callback requires auth via
`AuthMiddleware`; v1 routes also have `Depends(require_*)`. Browsers that ask for a page without
a session are redirected to `/login/?next=<path>`.

- DELETE recordings requires **admin** scope.
- MJPEG uses the session cookie (browsers cannot set `Authorization` on `<img>`).

## App factory

```python
from spectrax.app import create_app
from spectrax.config import load_settings

app = create_app(settings=load_settings("config/spectrax.yml"), ...)
```

Production: `spectrax serve` uses `spectrax.runtime.make_production_lifespan` to
populate `app.state` at startup.

## Tests

Use `tests.conftest.create_test_app(...)` — builds a real `create_app` with
in-memory secrets and optional `RecordingsAPI` / `event_bus`, no MediaMTX/torch.
SSE tests drive the ASGI app directly and send `http.disconnect` after a bounded read
(`tests/test_api_events.py`); `TestClient` streaming does not end on its own.
