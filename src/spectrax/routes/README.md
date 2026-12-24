# Route modules

FastAPI routers for the SpectraX dashboard API. Wired by `create_app()` in
`spectrax.app` — **not** by module-level setters.

## Structure

```
routes/
├── __init__.py
├── auth.py          # POST /auth/login, /auth/logout
├── pages.py         # GET /login, /, /recordings.html
├── video.py         # GET /video/stream, /video/jpeg/{id}
├── files.py         # GET /recordings/{path}
├── recordings.py    # /api/recordings CRUD
├── statistics.py    # /api/alerts, stats, streams
├── settings.py      # /api/v1/system/settings handlers (registered by v1.py)
└── v1.py            # /api/v1 module contract (re-registers the handlers above)
```

## /api/v1

`v1.py` is the versioned contract. It re-registers the legacy handlers with
`router.add_api_route(path, handler, response_model=...)`; the few wrappers only
adapt paths or add a 404. Put new logic in the domain handler or service, never in `v1.py`.

- Response models live in `spectrax/api/models.py`. Every v1 JSON route needs one
  (`tests/test_api_v1.py` enforces it).
- `router` carries `Depends(require_read)`; only `POST /api/v1/auth/login` sits on
  `public_router`. Admin routes add `require_admin` in the handler.
- Errors under `/api/v1` use `{"error": {"code", "message"}}` (`spectrax/api/errors.py`,
  handlers in `create_app`). Legacy routes keep `{"detail": ...}`.
- `GET /events` and `GET /events/stream` (SSE) live in `v1.py` and read from the
  `EventBus` (`spectrax/events.py`, `Depends(get_event_bus)`). Publish new event types with
  `bus.publish(type, stream_id, data)` from where the thing happens; add the type to
  `events.EventType`. `publish` is thread-safe and never blocks on SSE clients.
- `GET`/`PATCH /system/settings` (admin) live in `settings.py`. To make another setting
  editable, add it to `EditableSettings` and, with a range, to `SettingsPatch` in
  `api/models.py`. Never add ports, `bind`, TLS, `codec`, `recordings_dir` or passwords.
- After changing a v1 route or model, run `python scripts/export_openapi_v1.py` and commit
  `docs/openapi-v1.json`. Breaking changes go to `/api/v2`.

Legacy (non-v1) paths are deprecated and are removed after the dashboard moves to
`/api/v1` (Phase 4).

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

All routes except login page + `/auth/login` + `/auth/logout` + `/api/v1/auth/login` require auth via
`AuthMiddleware` and/or `Depends(require_*)`.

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
