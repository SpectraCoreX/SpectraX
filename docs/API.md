# SpectraX API Reference

**Base URL:** `http://127.0.0.1:8080` (or host/port from `network.bind` + `detection.port`).

**Auth required** on almost all routes. The module contract is `/api/v1` (Phase 3); see [API v1](#api-v1-module-contract).

## Authentication

### Session cookie (browser)

```http
POST /api/v1/auth/login
Content-Type: application/json

{"password":"<admin password>"}
```

- Success: `200` + `Set-Cookie` session (`HttpOnly`, `SameSite=Strict`; `Secure` only if configured).
- Wrong password: `401`.
- Admin password not set: `503` (fail-closed).
- Rate limited: `429` after repeated failures.

```http
POST /api/v1/auth/logout
```

Clears the session cookie. Needs a session or key.

### Bearer API key (machines)

```http
Authorization: Bearer sx_<secret>
```

Keys are created with:

```bash
spectrax apikey create --name my-client --scope read   # or admin
```

Only the raw key is shown once; storage is SHA-256 hashed.

| Scope | Capabilities |
|-------|----------------|
| `read` | GET endpoints, streams, files |
| `admin` | Everything `read` does + `DELETE /api/v1/recordings/{id}` and `GET`/`PATCH /api/v1/system/settings` |

### Public routes (no auth)

- `POST /api/v1/auth/login`
- `/login`, `/login/`, `/_next/*` and `/favicon.ico`: the login page and the scripts, styles
  and fonts it needs
- `/docs`, `/docs/oauth2-redirect`, `/redoc` and `/openapi.json`: generated API docs

Everything else, including unknown paths, returns **401** without a valid session or key.
Browser page requests are redirected to `/login/?next=<path>` instead. The one exception is
[`/internal/mediamtx-auth`](#internal-mediamtx-auth-callback), which has its own check.

### Examples

```bash
# Cookie session
curl -c jar -b jar -X POST http://127.0.0.1:8080/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"password":"…"}'
curl -c jar -b jar http://127.0.0.1:8080/api/v1/recordings

# Bearer
export KEY=sx_…
curl -H "Authorization: Bearer $KEY" http://127.0.0.1:8080/api/v1/system/status
```

## Error format

`/api/v1` routes return one envelope for every error (401, 403, 404, 409, 422, 500, 503):

```json
{"error": {"code": "not_found", "message": "Recording 42 not found"}}
```

`code` is the HTTP status phrase in snake_case (`unauthorized`, `forbidden`, `not_found`, `conflict`,
`unprocessable_entity`, `internal_server_error`, `service_unavailable`, `too_many_requests`).
Validation messages name the offending field (`query.limit: …`).

Paths outside `/api/v1` use FastAPI's `{"detail": "…"}`. Neither shape carries stack traces or
filesystem paths.

---

## API v1 (module contract)

The frozen contract for modules. The OpenAPI document is committed at
[`docs/openapi-v1.json`](openapi-v1.json); regenerate it with
`python scripts/export_openapi_v1.py` after an additive change.
`tests/test_openapi_contract.py` fails when the live schema drifts from that file.
Breaking changes go to `/api/v2`.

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
| GET | `/api/v1/events` | read | `EventList` |
| GET | `/api/v1/events/stream` | read | SSE (`text/event-stream`) |
| GET | `/api/v1/system/health` | read | `Health` |
| GET | `/api/v1/system/status` | read | `SystemStatus` |
| GET | `/api/v1/system/config` | read | `RedactedConfig` (no `security`) |
| GET | `/api/v1/system/settings` | **admin** | `SettingsState` |
| PATCH | `/api/v1/system/settings` | **admin** | `SettingsState` |

Notes:

- `/recordings` takes `stream_id`, `limit` (1 to 1000, default 100), `offset`, `start_date`,
  `end_date`, `object_type`, `min_confidence`, `sort_by` (`timestamp`, `confidence` or
  `duration`) and `sort_order` (`asc` or `desc`). `/stats/objects` and `/stats/summary` take
  `stream_id`, `start_date` and `end_date`; `/stats/time` takes `stream_id`, `object_type` and
  `days`.
- `/recordings` also takes `stream_name` (exact match, for example `iphone` for the camera
  `video/iphone`). Use it to list a camera's clips: stream ids change on every start.
- `by_camera` in `/stats/summary` is keyed by stream id, so a camera has one entry per server
  run. Group the entries by their `stream_name` to get totals per camera.
- `total_size_bytes` in `/stats/summary` is the disk space used by the matching clips and
  their thumbnails. Missing files count as 0.
- If the recordings database fails, `/recordings` and `/stats` routes return `500`, never an
  empty result. `/streams` keeps working, with `recording_stats: null`.
- Recording payloads omit server file paths; fetch media through `/api/v1/recordings/{id}/video` and `/thumbnail`.
- Unknown stream ids return `404`.
- `/system/health` reports `degraded` when the detector manager or recordings DB is not wired,
  or when any configured camera is offline (`streams_online` < `streams_total`). Each stream
  also reports `online`. `detectors` means that the cameras are running, also with
  `detection.enabled: false`; it is `false` with `serve --no-detection` or without the `cv` extra.
- With `detection.enabled: false` the streams, `live.mjpeg` and `snapshot.jpg` keep working. Each
  stream then reports `model: ""`, `detections: 0`, `buffer_usage: 0` and `tracking_enabled: false`.
- `live.mjpeg` runs 0.5 seconds late, because cameras on Wi-Fi send frames in groups and the delay
  lets SpectraX show them at an even speed. It draws the boxes of the latest processed frame up to
  the one shown. Boxes more than 2 seconds older than the frame are not drawn.
- `snapshot.jpg` is the latest processed frame with its own boxes. Without detection, or before
  the first processed frame, it is the newest camera frame.
- Clips are served only from the recordings directory, and only as `.mp4`, `.webm`, `.jpg`,
  `.jpeg` or `.png`.

### Settings

`GET /api/v1/system/settings` returns the **saved** settings. The running ones
(`/api/v1/system/config`) follow after a restart.

```json
{
  "settings": {
    "cameras": ["video/iphone"],
    "detection": {
      "enabled": true,
      "confidence": 0.4,
      "resolution": {"width": 960, "height": 540},
      "model": "yolov8l.pt"
    },
    "recording": {
      "enabled": true,
      "min_confidence": 0.5,
      "pre_buffer_seconds": 10,
      "post_buffer_seconds": 20,
      "max_storage_gb": 10.0,
      "record_objects": ["person", "car"]
    }
  },
  "locked": {"detection.confidence": "env"},
  "restart_required": false,
  "detection_models": ["yolov8n.pt", "yolov8s.pt", "yolov8m.pt", "yolov8l.pt", "yolov8x.pt"],
  "detection_models_on_disk": ["yolov8l.pt"]
}
```

- `locked` names the fields that cannot be changed here, and why: `env` (a `SPECTRAX_*`
  variable sets it) or `config_file` (the server runs with `--config`, which locks every field).
- `restart_required` is true while the saved settings differ from the running ones.
- `detection_models_on_disk` lists the models the server can load without a download, from
  `models/`. Any other model is downloaded there at the next start. **If
  that download fails, for example offline, SpectraX does not start** until the weights are
  in `models/` or the model is changed.
- A hand-written camera entry that is not a plain camera name can hold a password. SpectraX
  does not start with one. If it is added while the server runs, this route returns `500`
  until the list is replaced with `PATCH` or `spectrax setup`.

`PATCH /api/v1/system/settings` takes the content of `settings`, with only the fields to
change, and returns the same body as `GET`. Lists replace the saved list. The changes are
saved to `setup.yml` in the state directory and apply after a restart.

```json
{"cameras": ["video/front", "garden/back"], "detection": {"confidence": 0.5}}
```

| Field | Accepted |
|-------|----------|
| `cameras` | 1 to 64 names, same rules as `spectrax setup`; `iphone` is saved as `video/iphone` |
| `detection.confidence`, `recording.min_confidence` | 0 to 1 |
| `detection.resolution` | `width` 160 to 3840, `height` 120 to 2160 |
| `detection.model` | one of `detection_models`; see `detection_models_on_disk` above |
| `recording.pre_buffer_seconds` | 0 to 60 |
| `recording.post_buffer_seconds` | 1 to 300 |
| `recording.max_storage_gb` | 1 to 100000. Lowering it deletes the oldest recordings after the restart |
| `recording.record_objects` | up to 100 class names; `null` or `[]` = all |

The pre-buffer keeps raw frames in memory, so the saved settings are also checked together:
`width × height × 3 × 30 fps × pre_buffer_seconds × cameras` may not exceed 4 GiB while
detection and recording are both enabled. A camera faster than 30 fps uses more than this
estimate. If a hand-written config is already over the limit, changes that do not raise the
estimate are still accepted.

Errors, in all cases with nothing saved: **409** if a field in the request is locked, **422**
for unknown fields, wrong types, values out of range and settings over the memory limit, **500** if the saved files are damaged
(run `spectrax doctor`).

If MediaMTX runs as an external service, add new cameras to its `paths` too.

### Events

Every event is persisted to the `events` table in the recordings DB, then pushed to live
SSE clients. `GET /api/v1/events` and the SSE stream read the same rows and use the same
envelope:

```json
{"v": 1, "id": "42", "type": "detection.started", "ts": "2026-12-09T10:00:00.123456+00:00",
 "stream_id": "<stream id>", "data": {"objects": [{"class": "person", "confidence": 0.91, "bbox": [1, 2, 30, 40]}],
  "stream_name": "<camera name>"}}
```

- `id` is a monotonic integer sent as a string. `ts` is ISO-8601 UTC. `v` is the envelope
  version. `stream_id` matches the ids from `/api/v1/streams`.
- Ids are allocated per process run, so a stream's id changes when the server restarts.
  To match events to a camera across restarts, use `data.stream_name`.

| `type` | When | `data` |
|--------|------|--------|
| `stream.online` | the first frame is read after start or after a drop | `name`, `stream_name` |
| `stream.offline` | a connect or frame read fails, or the detector stops | `name`, `stream_name` |
| `detection.started` | first detection on a stream after 5 s with none | `objects`, `stream_name` |
| `detection.updated` | detections continue; at most one every 5 s per stream | `objects`, `stream_name` |
| `recording.completed` | a clip is finalized and saved | `recording_id`, `stream_name`, `duration`, `confidence`, `objects` |

Events older than `events.retention_days` (default 30) are deleted at startup and then
hourly by the recorder's cleanup loop.

**`GET /api/v1/events`** returns `{"events": [...]}`, oldest first. Query parameters:
`type`, `stream_id`, `after_id` (default 0, returns ids greater than this) and `limit`
(1–1000, default 100). To page, pass the last `id` you received as `after_id`.

**`GET /api/v1/events/stream`** is Server-Sent Events. Each message has this form:

```text
id: 42
event: detection.started
data: {"v": 1, "id": "42", "type": "detection.started", ...}
```

- Without `Last-Event-ID`, the stream sends only events published after you connect.
- With a `Last-Event-ID: N` header (or the `?last_event_id=N` query fallback), the server
  first replays every stored event with id > N, then continues live. The server subscribes
  before it replays and skips live events it already replayed, so the boundary has no gap
  and no duplicate. Browsers' `EventSource` sends `Last-Event-ID` on reconnect.
- The server sends a `: keepalive` comment every 15 s.
- A client that falls 256 events behind is disconnected. Reconnect with `Last-Event-ID`
  to resume from the DB.

```bash
curl -N -H "Authorization: Bearer sx_…" http://127.0.0.1:8080/api/v1/events/stream
# resume after event 41
curl -N -H "Authorization: Bearer sx_…" -H "Last-Event-ID: 41" \
  http://127.0.0.1:8080/api/v1/events/stream
```

---

## Dashboard

SpectraX serves the dashboard on the same port, as static files that use only `/api/v1`.

- Pages: `/`, `/live-feed/`, `/recordings/` and `/system-config/`. They need a session or key.
- An address without the final slash redirects to the one with it. Unknown paths return the
  404 page with status 404.
- `/_next/static/*` is sent with `Cache-Control: public, max-age=31536000, immutable`,
  everything else with `no-cache`.
- Pages have a `Content-Security-Policy` that allows only their own scripts.
- If the dashboard files are missing, page requests return 503 with an explanation, and the
  API keeps working.

---

## Removed

These paths return 404, or 401 without a session or key. So a script that still logs in at
`POST /auth/login` gets 401 even with the right password: change that address first.

| Removed | Use |
|---------|-----|
| `POST /auth/login` | `POST /api/v1/auth/login` |
| `POST /auth/logout` | `POST /api/v1/auth/logout` (needs a session or key) |
| `GET /recordings.html` | `/recordings/` |
| `GET /status` | `GET /api/v1/system/status` (streams are under `streams`) |
| `GET /status?feed={id}` | `GET /api/v1/streams/{id}` |
| `GET /feeds`, `GET /api/streams` | `GET /api/v1/streams` |
| `GET /video/stream?feed={id}` | `GET /api/v1/streams/{id}/live.mjpeg` (the id is required) |
| `GET /video/jpeg/{id}` | `GET /api/v1/streams/{id}/snapshot.jpg` |
| `GET /api/recordings` | `GET /api/v1/recordings` |
| `GET /api/recordings/{id}` | `GET /api/v1/recordings/{id}` |
| `DELETE /api/recordings/{id}` | `DELETE /api/v1/recordings/{id}` |
| `GET /api/recordings/stats` | `GET /api/v1/stats/summary` |
| `GET /api/stats/objects` | `GET /api/v1/stats/objects` |
| `GET /api/stats/times` | `GET /api/v1/stats/time` |
| `GET /api/alerts` | `GET /api/v1/recordings?min_confidence=0.5`, or `GET /api/v1/events` |
| `GET /recordings/{file}` | `GET /api/v1/recordings/{id}/video` and `/thumbnail` |

v1 errors are `{"error": {"code", "message"}}`, not `{"detail"}`. `GET /paths` and
`POST /auth/verify` were removed earlier and have no replacement.

---

## Internal: MediaMTX auth callback

`POST /internal/mediamtx-auth` — called by MediaMTX (`authMethod: http`) for every
publish/read attempt. Not part of the API contract and hidden from OpenAPI.

**Auth:** none, but only a **loopback TCP peer** (`127.0.0.1` / `::1`) may call it. Any
other peer gets **403**, even with a valid session or stream credentials;
`X-Forwarded-For` is ignored.

Body (sent by MediaMTX): `{"user", "password", "ip", "action", "path", "protocol", "id", "query"}`.

| Credentials | Allowed actions (configured `cameras` paths only) |
|-------------|----------------------------------------------------|
| publisher | `publish` |
| viewer | `read`, `playback` |
| anything else, empty, `api` / `metrics` / `pprof`, unknown path | denied |

Returns **200** to allow, **401** to deny. With empty credentials MediaMTX turns the 401
into an auth challenge, so RTSP clients that probe without credentials retry with them.
Denials are logged at INFO with user, ip and action (never the password).

---

## CORS

SpectraX sends no CORS headers: the dashboard is served from the same origin, and pages on other
origins cannot read the API. Scripts and servers are not affected.

## OpenAPI

While the app is running, interactive docs (if enabled by FastAPI defaults):

- `http://127.0.0.1:8080/docs`
- `http://127.0.0.1:8080/openapi.json`

The frozen `/api/v1` contract for external modules is [`docs/openapi-v1.json`](openapi-v1.json).
