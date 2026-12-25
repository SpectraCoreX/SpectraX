# SpectraX Configuration Guide

**Updated:** 2026-12-24  
**Config file:** `config/spectrax.yml`

Secrets (admin password, API keys, MediaMTX stream passwords, session signing key)
are **never** stored in this file. They live in the secrets store (macOS keychain by
default, or a mode-0600 file under `$SPECTRAX_STATE_DIR` on headless Linux).

---

## Quick start

Run `spectrax`. The first run in a terminal asks for the dashboard password, camera names
and network access, then starts. `spectrax setup` asks again. `spectrax serve` never asks.

### Which file wins

From weakest to strongest:

1. `config/spectrax.yml`
2. `$SPECTRAX_STATE_DIR/setup.yml`, written by `spectrax setup` (`cameras` and
   `network.bind`) and by [`PATCH /api/v1/system/settings`](API.md#settings). Each changes
   only its own fields and keeps the rest. Comments in this file are not kept.
3. `SPECTRAX_*` environment variables

With `--config FILE`, that file replaces 1 and 2. Startup and `spectrax doctor` print the
files in use. If an edit in `config/spectrax.yml` has no effect, `setup.yml` may override it:
change the setting where you saved it, or delete `setup.yml` to drop all saved settings.

Env overrides: nested keys with `SPECTRAX_` + `__`, e.g.:

```bash
export SPECTRAX_DETECTION__PORT=9090
export SPECTRAX_NETWORK__BIND=127.0.0.1
export SPECTRAX_SECRETS_BACKEND=file   # or keyring | auto
export SPECTRAX_STATE_DIR=~/.local/share/spectrax
```

---

## cameras

```yaml
cameras:
  - video/front-door
  - video/backyard
```

Logical MediaMTX path names. Each becomes an RTSP/RTSPS/HLS path. The part after the last
`/` labels recordings, so keep it unique. Names can hold letters, digits, `-` and `_`, with
`/` between parts. SpectraX does not start with any other entry, such as a full URL; the
error gives its position in the list. Fix the file or run `spectrax setup`. Setup also turns
a plain `iphone` into `video/iphone`.

---

## network

```yaml
network:
  bind: "127.0.0.1"
```

| Value | Meaning |
|-------|---------|
| `127.0.0.1` | Localhost only (**default**, recommended) |
| `0.0.0.0` | All interfaces — only after admin password + auth are configured |

MediaMTX listeners (RTSP 8554, RTSPS 8322, HLS 8888) bind to the same address. Other
addresses (a specific LAN IP) are rejected at startup: MediaMTX authenticates streams by
calling the core on loopback, which needs the core listening on `127.0.0.1`/`::1`.

There is **no** `api_port` / `/paths` server anymore (removed Phase 0).

Dashboard/API port is `detection.port` (default 8080).

---

## detection

```yaml
detection:
  enabled: true
  port: 8080
  model: "yolov8n.pt"
  confidence: 0.4
  resolution:
    width: 960
    height: 540
  stream:
    buffer_size: 10
    reconnect_interval: 5
  filters:
    # null or [] = all classes; list = only those classes
    classes: ["person", "car"]
    min_area: null
    max_area: null
  tracking:
    enabled: true
    track_thresh: 0.25
    track_buffer: 30
    match_thresh: 0.8
    frame_rate: 30
```

| Field | Notes |
|-------|--------|
| `enabled` | `false` = live view only: no model, detection events or new recordings. `serve --no-detection` also skips the cameras |
| `model` | Filename in `models/`, downloaded there by Ultralytics if missing; or a path such as `./custom.pt` |
| `confidence` | 0.0–1.0 |
| `filters.classes` | **null/`[]` = detect all**; non-empty = whitelist |
| `stream.buffer_size` | Frames that can wait for detection, which skips those that get too old for the live view. No effect on the live view |
| `tracking` | ByteTrack via supervision |
| `tracking.track_buffer` | Counts processed frames, not seconds. On a GPU more frames are processed per second, so the same value covers less time |

Detection runs on the Mac GPU or on CUDA when available, else on the CPU. The log shows which.

Models live in repo-root `models/` (see `models/README.md`). A model file in the working
directory is only used if you write its path, because loading a `.pt` file can run code.

---

## appearance

```yaml
appearance:
  box:
    thickness: 2
    color: "yellow"    # green, red, blue, yellow, white, black, roboflow
  label:
    text_scale: 0.5
    text_thickness: 1
    text_padding: 10
    position: "top_left"
    border_radius: 0
```

Controls on-stream annotators only (not recording filters).

---

## recording

```yaml
recording:
  enabled: true
  min_confidence: 0.5
  pre_buffer_seconds: 10
  post_buffer_seconds: 20
  max_storage_gb: 10.0
  recordings_dir: "~/video-feed-recordings"
  # null or [] = record all detections; list = only those classes
  record_objects: ["person", "car"]
  codec: "avc1"
```

| Field | Notes |
|-------|--------|
| `record_objects` | **Independent of** `detection.filters.classes` |
| `codec` | Must be **`avc1`** for HTML5 browser playback (`mp4v` will not play reliably) |
| `recordings_dir` | `~` is expanded |

---

## events

```yaml
events:
  retention_days: 30
```

Events (`GET /api/v1/events`, SSE `/api/v1/events/stream`) are stored in the `events`
table of `recordings.db` under `recording.recordings_dir`. Rows older than
`retention_days` (minimum 1) are deleted at startup and then every hour.

---

## security

```yaml
security:
  use_tls: true
  tls_key: ""    # empty → default server.key at project root if present
  tls_cert: ""
```

With TLS enabled and key/cert available, MediaMTX is written with
`rtspEncryption: strict` (RTSPS only for encrypted paths).

---

## mediamtx

```yaml
mediamtx:
  managed: true
```

| Value | Behavior |
|-------|----------|
| `true` (default) | `spectrax serve` lifespan spawns MediaMTX as a child |
| `false` | Expect external MediaMTX (systemd); use `serve --no-mediamtx` |

Generated config when managed: `$SPECTRAX_STATE_DIR/mediamtx.yml`.

---

## Telegram alerts

`spectrax notifier setup` saves the bot token, the chat, a read API key and the picture choice
in `$SPECTRAX_STATE_DIR/notifier.env` (mode `0600`). When that file exists and
`spectrax-notifier` is installed (`pip install -e ".[notifier]"`), `spectrax serve` runs it as
a child process. If it exits with an error, SpectraX logs that and keeps running.

Optional settings go in the same file and are listed in the
[notifier README](https://github.com/SpectraCoreX/spectrax-notifier#settings). To turn alerts
off, delete the file and restart SpectraX.

---

## Secrets & credentials

| Secret | How to manage |
|--------|----------------|
| Admin dashboard password | `spectrax credentials edit` or `spectrax admin set-password` |
| API keys | `spectrax apikey create\|list\|revoke` |
| MediaMTX publisher/viewer | Auto-generated; reveal with `spectrax credentials show-stream`, change with `spectrax credentials edit` |
| Telegram bot token | `spectrax notifier setup` |
| Session signing key | Auto-generated in secrets store |
| Wipe all | `spectrax reset` |

What a password change does to a running server:

| Password | Effect |
|----------|--------|
| Dashboard | Immediate. Every browser has to sign in again. API keys keep working |
| Camera (`publisher`) | Immediate for new connections. A camera already streaming stays connected until it reconnects |
| Viewer (`viewer`) | Immediate for new connections. Restart SpectraX, because its detector keeps the old password |

Stream passwords are 8 to 40 characters: unaccented letters, digits and symbols, without
spaces or colons (MediaMTX rejects a colon). Percent-encode symbols such as `@` or `/` when
you put the password in a URL.

Backends:

| Backend | When |
|---------|------|
| `keyring` | Default on macOS (`auto`) |
| `file` | Default on Linux headless (`$SPECTRAX_STATE_DIR/secrets.yml`, mode `0600`) |
| `memory` | Tests only |

Keychain **service name** remains `video-feed-mediamtx` for compatibility with Phase 0 secrets.

---

## Validation

Invalid YAML or out-of-range values fail at load time via pydantic (`SpectraXSettings`).
Run `spectrax doctor` to verify Python, MediaMTX, config, state dir, and admin password presence.

---

## Related

- [README](../README.md) — install and CLI overview  
- [API.md](API.md) — HTTP surface  
- [deploy/README.md](../deploy/README.md) — systemd  
- [PLAN.md](PLAN.md) — modernization roadmap  
