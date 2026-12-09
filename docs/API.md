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
| `admin` | Everything `read` does + `DELETE /api/recordings/{id}` and `DELETE /api/v1/recordings/{id}` |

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

`/api/v1` routes return one envelope for every error (401, 403, 404, 422, 500, 503):

```json
{"error": {"code": "not_found", "message": "Recording 42 not found"}}
```

`code` is the HTTP status phrase in snake_case (`unauthorized`, `forbidden`, `not_found`,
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
| GET | `/api/v1/system/health` | read | `Health` | — |
| GET | `/api/v1/system/status` | read | `SystemStatus` | `/status` |
| GET | `/api/v1/system/config` | read | `RedactedConfig` (no `security`) | — |

Notes:

- Query parameters for `/api/v1/recordings`, `/stats/objects`, `/stats/time` and
  `/stats/summary` match their legacy equivalents (`stream_id`, `limit`, `offset`,
  `start_date`, `end_date`, `object_type`, `min_confidence`, `sort_by`, `sort_order`, `days`).
- v1 recording payloads omit server file paths and legacy `file_url`/`thumbnail_url`; fetch
  media through `/api/v1/recordings/{id}/video` and `/thumbnail`.
- Unknown stream ids return `404` (legacy `/video/jpeg/{id}` returns a placeholder frame).
- `/system/health` reports `degraded` when the detector manager or recordings DB is not wired.
- Not in v1 yet: `GET /api/alerts` (superseded by `/api/v1/events`, next PR) and the
  events/SSE and `/internal/mediamtx-auth` endpoints.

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
| `/api/v1/events`, SSE `/api/v1/events/stream` | **Phase 3** — next PR |
| `/internal/mediamtx-auth` | **Phase 3** — later PR |

---

## CORS

CORS allows same-host dashboard origins derived from bind/port (not open `*`). Prefer same-origin dashboard at the detection port.

## OpenAPI

While the app is running, interactive docs (if enabled by FastAPI defaults):

- `http://127.0.0.1:8080/docs`
- `http://127.0.0.1:8080/openapi.json`

The frozen `/api/v1` contract for external modules is [`docs/openapi-v1.json`](openapi-v1.json).
