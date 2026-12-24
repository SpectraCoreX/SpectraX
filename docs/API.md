# SpectraX API Reference

**Base URL:** `http://127.0.0.1:8080` (or host/port from `network.bind` + `detection.port`).

**Auth required** on almost all routes. The module contract is `/api/v1` (Phase 3); see [API v1](#api-v1-module-contract).

**Legacy paths** (everything outside `/api/v1`) are deprecated and will be removed once the dashboard moves to `/api/v1` (Phase 4). They keep working unchanged until then.

## Authentication

### Session cookie (browser)

```http
POST /auth/login
Content-Type: application/json

{"password":"<admin password>"}
```

- Success: `200` + `Set-Cookie` session (`HttpOnly`, `SameSite=Strict`; `Secure` only if configured).
- Wrong password: `401`.
- Admin password not set: `503` (fail-closed).
- Rate limited: `429` after repeated failures.

```http
POST /auth/logout
```

Clears the session cookie.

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
| `admin` | Everything `read` does + `DELETE /api/recordings/{id}`, `DELETE /api/v1/recordings/{id}` and `GET`/`PATCH /api/v1/system/settings` |

### Public routes (no auth)

- `GET /login` — login HTML page
- `POST /auth/login`, `POST /auth/logout`
- `POST /api/v1/auth/login` (`POST /api/v1/auth/logout` requires a session or key)

All other routes return **401** without a valid session or bearer key.

### Examples

```bash
# Cookie session
curl -c jar -b jar -X POST http://127.0.0.1:8080/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"password":"…"}'
curl -c jar -b jar http://127.0.0.1:8080/api/recordings

# Bearer
export KEY=sx_…
curl -H "Authorization: Bearer $KEY" http://127.0.0.1:8080/status
```

## Error format

`/api/v1` routes return one envelope for every error (401, 403, 404, 409, 422, 500, 503):

```json
{"error": {"code": "not_found", "message": "Recording 42 not found"}}
```

`code` is the HTTP status phrase in snake_case (`unauthorized`, `forbidden`, `not_found`, `conflict`,
`unprocessable_entity`, `internal_server_error`, `service_unavailable`, `too_many_requests`).
Validation messages name the offending field (`query.limit: …`).

Legacy routes keep FastAPI's `{"detail": "…"}`; unhandled errors on legacy routes return
`{"error": {"code": "internal", "message": "Internal server error"}}`. Neither shape carries
stack traces or filesystem paths.

---

## API v1 (module contract)

The frozen contract for modules. The OpenAPI document is committed at
[`docs/openapi-v1.json`](openapi-v1.json); regenerate it with
`python scripts/export_openapi_v1.py` after an additive change.
`tests/test_openapi_contract.py` fails when the live schema drifts from that file.
Breaking changes go to `/api/v2`.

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
| GET | `/api/v1/events` | read | `EventList` | `/api/alerts` (partly) |
| GET | `/api/v1/events/stream` | read | SSE (`text/event-stream`) | — |
| GET | `/api/v1/system/health` | read | `Health` | — |
| GET | `/api/v1/system/status` | read | `SystemStatus` | `/status` |
| GET | `/api/v1/system/config` | read | `RedactedConfig` (no `security`) | — |
| GET | `/api/v1/system/settings` | **admin** | `SettingsState` | — |
| PATCH | `/api/v1/system/settings` | **admin** | `SettingsState` | — |

Notes:

- Query parameters for `/api/v1/recordings`, `/stats/objects`, `/stats/time` and
  `/stats/summary` match their legacy equivalents (`stream_id`, `limit`, `offset`,
  `start_date`, `end_date`, `object_type`, `min_confidence`, `sort_by`, `sort_order`, `days`).
- `/recordings` also takes `stream_name` (exact match, for example `iphone` for the camera
  `video/iphone`). Use it to list a camera's clips: stream ids change on every start.
- `by_camera` in `/stats/summary` is keyed by stream id, so a camera has one entry per server
  run. Group the entries by their `stream_name` to get totals per camera.
- `total_size_bytes` in `/stats/summary` is the disk space used by the matching clips and
  their thumbnails. Missing files count as 0.
- If the recordings database fails, `/recordings` and `/stats` routes return `500`, never an
  empty result. `/streams` keeps working, with `recording_stats: null`.
- v1 recording payloads omit server file paths and legacy `file_url`/`thumbnail_url`; fetch
  media through `/api/v1/recordings/{id}/video` and `/thumbnail`.
- Unknown stream ids return `404` (legacy `/video/jpeg/{id}` returns a placeholder frame).
- `/system/health` reports `degraded` when the detector manager or recordings DB is not wired,
  or when any configured camera is offline (`streams_online` < `streams_total`). Each stream
  also reports `online`.
- Not in v1: `GET /api/alerts` (superseded by `/api/v1/events`) and `/internal/mediamtx-auth`
  (MediaMTX's private auth callback, see [Internal](#internal-mediamtx-auth-callback)).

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

## Legacy routes (deprecated)

**Legacy paths** (everything outside `/api/v1`) are deprecated and will be removed once the dashboard moves to `/api/v1` (Phase 4). They keep working unchanged until then.

## Pages

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| GET | `/login` | public | Login form |
| GET | `/` | read | Live viewer |
| GET | `/recordings.html` | read | Recordings UI |

---

## System

### GET /status

Detector status for one feed (`?feed=`) or all.

**Auth:** read  
**503** if detector manager not started.

### GET /feeds

```json
{
  "feeds": {
    "<id>": {"id": "…", "name": "…", "source": "rtsp://***@…"}
  },
  "default": "<id>"
}
```

**Auth:** read

---

## Video

### GET /video/stream

MJPEG stream with detection overlay.

**Query:** `feed` (optional detector id)  
**Auth:** read (cookie required for `<img src>` in browser)  
**503** if no detector.

### GET /video/jpeg/{detector_id}

Single JPEG frame. **Auth:** read.

---

## Recordings API

### GET /api/recordings

List recordings with filters.

**Query parameters (common):**

| Param | Notes |
|-------|--------|
| `stream_id` | Filter by stream |
| `stream_name` | Filter by camera name (exact match) |
| `limit` / `offset` | Pagination |
| `start_date` / `end_date` | Time range |
| `object_type` | Class name |
| `min_confidence` | Float |
| `sort_by` | `timestamp` \| `confidence` \| `duration` |
| `sort_order` | `asc` \| `desc` |

**Auth:** read

### GET /api/recordings/{id}

Recording detail (includes relative `file_url` / `thumbnail_url` when possible).  
**Auth:** read · **404** if missing.

### DELETE /api/recordings/{id}

Delete recording row and files. **Auth:** **admin** only · **404** if missing.

### GET /api/recordings/stats

Aggregate recording statistics. **Auth:** read.

---

## Statistics

| Method | Path | Auth |
|--------|------|------|
| GET | `/api/alerts` | read |
| GET | `/api/stats/objects` | read |
| GET | `/api/stats/times` | read |
| GET | `/api/streams` | read (needs detector; recording stats optional) |

---

## Files

### GET /recordings/{file_path:path}

Serve a file under the configured recordings directory.

**Auth:** read  
**Security:** path traversal blocked; allowlist `.mp4`, `.jpg`, `.jpeg`, `.png`, `.webm`.

---

## Removed / not present

| Endpoint | Status |
|----------|--------|
| `GET /paths` | **Removed** (Phase 0) — was unauthenticated side-server |
| `POST /auth/verify` | **Removed** — MediaMTX stream verify, not API auth |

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

CORS allows same-host dashboard origins derived from bind/port (not open `*`). Prefer same-origin dashboard at the detection port.

## OpenAPI

While the app is running, interactive docs (if enabled by FastAPI defaults):

- `http://127.0.0.1:8080/docs`
- `http://127.0.0.1:8080/openapi.json`

The frozen `/api/v1` contract for external modules is [`docs/openapi-v1.json`](openapi-v1.json).
