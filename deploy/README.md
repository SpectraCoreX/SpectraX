# Deploying SpectraX

## Linux (systemd)

1. Install MediaMTX and Python ≥3.11.
2. Create user/dirs and install the package into a venv under `/opt/spectrax`.
3. Copy `config/spectrax.yml` → `/etc/spectrax/spectrax.yml` and set:
   ```yaml
   mediamtx:
     managed: false
   ```
4. Set secrets backend:
   ```bash
   export SPECTRAX_STATE_DIR=/var/lib/spectrax
   export SPECTRAX_SECRETS_BACKEND=file
   spectrax admin set-password
   ```
5. Write `/etc/spectrax/mediamtx.yml`. MediaMTX holds no stream passwords: it asks the
   core over HTTP for every publish/read, so the file needs no secrets but must point at
   the core's port (`detection.port`, default 8080) on loopback:
   ```yaml
   authMethod: http
   authHTTPAddress: http://127.0.0.1:8080/internal/mediamtx-auth
   authHTTPExclude: []
   rtspAddress: 127.0.0.1:8554     # same host as network.bind
   rtspsAddress: 127.0.0.1:8322
   hlsAddress: 127.0.0.1:8888
   rtspTransports: [tcp]
   rtmp: false
   webrtc: false
   srt: false
   paths:
     video/camera-1: {source: publisher}   # one entry per camera in spectrax.yml
   ```
   Add `rtspEncryption: strict` plus `rtspServerKey`/`rtspServerCert` for RTSPS. The
   managed mode writes the same keys to `$SPECTRAX_STATE_DIR/mediamtx.yml`; compare with it.
   `network.bind` must be `127.0.0.1` or `0.0.0.0`: the core only accepts the callback
   from a loopback peer.
6. Install units from `deploy/systemd/` into `/etc/systemd/system/`, then:
   ```bash
   systemctl daemon-reload
   systemctl enable --now mediamtx spectrax
   ```
   Dependency: MediaMTX denies every stream connection until `spectrax` is serving, since
   each one is checked through the callback. `spectrax.service` starts after
   `mediamtx.service`; cameras and detectors retry until the core is up.

## macOS / development

```bash
brew install mediamtx
python3.12 -m venv venv && source venv/bin/activate
pip install -e ".[cv,dev]"
spectrax admin set-password
spectrax doctor
spectrax serve --config config/spectrax.yml
```

Default secrets backend on macOS is the OS keychain (service name
`video-feed-mediamtx` for compatibility).

## Docs

- [README](../README.md)
- [Configuration](../docs/CONFIGURATION_GUIDE.md)
- [API](../docs/API.md)
- [Architecture](../docs/ARCHITECTURE.md)
