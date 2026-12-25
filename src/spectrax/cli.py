"""Thin Typer CLI: serve, setup, apikey, admin, reset, doctor, credentials.

Bare ``spectrax`` runs setup when needed, then serve.

Deprecated aliases: config, start, quick → serve.
Removed: run, detect (use serve).
"""

from __future__ import annotations

import logging
import os
import shutil
import socket
import sys
from pathlib import Path
from typing import Annotated, List, Optional

import typer

from spectrax import interactive, notifier
from spectrax.credentials import (
    create_api_key,
    get_admin_password_hash,
    list_api_keys,
    reset_creds,
    revoke_api_key,
    set_admin_password,
)
from spectrax.paths import notifier_env_path, setup_overlay_path, state_dir
from spectrax.secrets import select_secrets_store
from spectrax.utils import show_stream_credentials

app = typer.Typer(
    add_completion=False,
    help="SpectraX surveillance core",
    pretty_exceptions_show_locals=False,  # they include the config and passwords
)
admin_app = typer.Typer(help="Admin dashboard password management")
apikey_app = typer.Typer(help="API key management for machine clients")
credentials_app = typer.Typer(help="Change passwords, reveal stream credentials (TTY)")
notifier_app = typer.Typer(help="Telegram alerts")
app.add_typer(notifier_app, name="notifier")
app.add_typer(admin_app, name="admin")
app.add_typer(apikey_app, name="apikey")
app.add_typer(credentials_app, name="credentials")


def _listen(bind: str, port: int) -> socket.socket:
    """Open the server's port. Connections wait there until uvicorn accepts them."""
    family = socket.AF_INET6 if ":" in bind else socket.AF_INET
    return socket.create_server((bind, port), family=family)


def _load_settings(config_file: Optional[Path]):
    """Print which config files are in effect, then load them."""
    from spectrax.config import config_files, load_settings_or_default

    files = config_files(config_file)
    typer.echo("Config files:" if files else "Config files: none (built-in defaults)")
    for file in files:
        is_overlay = config_file is None and file == setup_overlay_path()
        note = "  (saved by setup or the browser, overrides the file above)" if is_overlay else ""
        typer.echo(f"  {file}{note}")
    return load_settings_or_default(config_file)


@app.callback(invoke_without_command=True)
def main(ctx: typer.Context):
    """SpectraX surveillance core. Without a command: set up if needed, then start."""
    if ctx.invoked_subcommand is not None:
        return
    if interactive.is_interactive():
        store = select_secrets_store()
        if not get_admin_password_hash(store):
            interactive.run_setup(store)
    serve()


@app.command()
def setup():
    """Ask for the dashboard password, cameras and network access again."""
    interactive.require_interactive()
    interactive.run_setup(select_secrets_store())
    typer.echo("Start SpectraX with: spectrax (restart it if it is already running)")


# Annotated keeps plain defaults: main() and the deprecated aliases call this directly.
@app.command()
def serve(
    config_file: Annotated[
        Optional[Path], typer.Option("--config", "-c", help="Path to spectrax.yml")
    ] = None,
    host: Annotated[Optional[str], typer.Option("--host", help="Override bind address")] = None,
    port: Annotated[Optional[int], typer.Option("--port", help="Override dashboard port")] = None,
    no_mediamtx: Annotated[
        bool, typer.Option("--no-mediamtx", help="Do not spawn MediaMTX (use external unit)")
    ] = False,
    no_detection: Annotated[
        bool,
        typer.Option("--no-detection", help="Skip cameras, detection and recording (API only)"),
    ] = False,
):
    """Start SpectraX (API is the main process; lifespan owns MediaMTX + detectors)."""
    import uvicorn

    from spectrax.app import create_app
    from spectrax.runtime import make_production_lifespan
    from spectrax.utils import print_urls
    from spectrax.credentials import get_credentials
    from spectrax.utils import detect_host_ip

    try:
        settings = _load_settings(config_file)
    except ValueError as e:
        typer.secho(f"Config load failed: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from e
    store = select_secrets_store()
    updates = {}
    if host is not None:
        updates["network"] = settings.network.model_copy(update={"bind": host})
    if port is not None:
        updates["detection"] = settings.detection.model_copy(update={"port": port})
    if updates:
        settings = settings.model_copy(update=updates)

    manage_mediamtx = (not no_mediamtx) and settings.mediamtx.managed
    if manage_mediamtx:
        from spectrax.mediamtx.process import check_installed, MediaMTXError

        try:
            check_installed()
        except MediaMTXError as e:
            typer.secho(str(e), fg=typer.colors.RED)
            raise typer.Exit(1) from e

    lifespan = make_production_lifespan(
        settings,
        manage_mediamtx=manage_mediamtx,
        start_detection=not no_detection,
    )
    application = create_app(
        settings=settings,
        config_file=config_file,
        secrets=store,
        recordings_dir=settings.recording.expanded_recordings_dir(),
        enable_auth=True,
        secure_cookies=False,
        lifespan=lifespan,
    )

    bind = settings.network.bind
    dash_port = settings.detection.port
    display_host = detect_host_ip() if bind in ("0.0.0.0", "::") else bind
    typer.secho(
        f"Starting SpectraX at http://{display_host}:{dash_port}",
        fg=typer.colors.GREEN,
        bold=True,
    )
    typer.echo(f"  Config cameras: {', '.join(settings.cameras)}")
    typer.echo(f"  MediaMTX managed: {manage_mediamtx}")
    typer.echo(f"  Detection: {settings.detection.enabled and not no_detection}")
    typer.echo(f"  Telegram alerts: {notifier.status()[1]}")
    try:
        creds = get_credentials(store)
    except Exception as e:
        typer.secho(f"Cannot load stream credentials: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from e
    print_urls(display_host, list(settings.cameras), creds, rtsps=settings.security.use_tls)
    typer.secho("Press Ctrl+C to stop.\n", fg=typer.colors.BRIGHT_BLACK)

    # Same format as the detector and recorder, whose own basicConfig is then a no-op.
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )
    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host=bind,
            port=dash_port,
            log_level="info",
            timeout_keep_alive=2,
            timeout_graceful_shutdown=5,
        )
    )
    # Open the port before startup. MediaMTX asks us about every camera that connects, and some
    # camera apps give up after one refusal, so the question must wait rather than fail.
    try:
        sock = _listen(bind, dash_port)
    except OSError as e:
        typer.secho(
            f"Cannot open port {dash_port}: {e.strerror}. Is SpectraX already running?",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(1) from e
    try:
        with sock:
            server.run(sockets=[sock])
    except KeyboardInterrupt:
        pass  # uvicorn has already shut down
    if not server.started:
        raise typer.Exit(3)  # startup failed; uvicorn logged why


@app.command()
def doctor(
    config_file: Optional[Path] = typer.Option(None, "--config", "-c"),
):
    """Check environment, config, and secrets readiness."""
    ok = True
    if sys.version_info < (3, 11):
        typer.secho("Python ≥3.11 required", fg=typer.colors.RED)
        ok = False
    else:
        typer.secho(f"Python {sys.version.split()[0]} OK", fg=typer.colors.GREEN)

    if shutil.which("mediamtx"):
        typer.secho("mediamtx on PATH OK", fg=typer.colors.GREEN)
    else:
        typer.secho("mediamtx not found on PATH", fg=typer.colors.RED)
        ok = False

    try:
        settings = _load_settings(config_file)
        typer.secho(
            f"Config OK (bind={settings.network.bind}, port={settings.detection.port}, "
            f"mediamtx.managed={settings.mediamtx.managed})",
            fg=typer.colors.GREEN,
        )
    except Exception as e:
        typer.secho(f"Config load failed: {e}", fg=typer.colors.RED)
        ok = False

    sd = state_dir()
    if sd.exists() and os.access(sd, os.W_OK):
        typer.secho(f"State dir writable: {sd}", fg=typer.colors.GREEN)
    else:
        typer.secho(f"State dir not writable: {sd}", fg=typer.colors.RED)
        ok = False

    if get_admin_password_hash(select_secrets_store()):
        typer.secho("Admin password is set", fg=typer.colors.GREEN)
    else:
        typer.secho(
            "Admin password NOT set (run: spectrax admin set-password)",
            fg=typer.colors.YELLOW,
        )

    typer.echo(f"Telegram alerts: {notifier.status()[1]}")

    raise typer.Exit(0 if ok else 1)


@app.command()
def config(
    config_file: Optional[Path] = typer.Option(None, "--config", "-c"),
):
    """Deprecated alias for ``serve``."""
    typer.secho(
        "Note: 'config' is deprecated; use 'spectrax serve'.",
        fg=typer.colors.YELLOW,
        err=True,
    )
    serve(config_file=config_file)


@app.command()
def start(
    paths: List[str] = typer.Option([], "--path", "-p"),
    bind: str = typer.Option("127.0.0.1", "--bind"),
    detector_port: int = typer.Option(8080, "--detector-port"),
    no_detector: bool = typer.Option(False, "--no-detector"),
):
    """Deprecated alias for ``serve`` (flags mapped best-effort)."""
    typer.secho(
        "Note: 'start' is deprecated; use 'spectrax serve'.",
        fg=typer.colors.YELLOW,
        err=True,
    )
    # Best-effort mapping; cameras from --path are ignored (use config file).
    if paths:
        typer.secho(
            "Warning: --path is ignored on the start alias; set cameras in config/spectrax.yml",
            fg=typer.colors.YELLOW,
            err=True,
        )
    serve(host=bind, port=detector_port, no_detection=no_detector)


@app.command()
def quick(
    cameras: int = typer.Option(1, "--cameras", "-n"),
    detector: bool = typer.Option(True, "--detector/--no-detector"),
):
    """Deprecated quick start → ``serve`` with N default camera paths."""
    typer.secho(
        "Note: 'quick' is deprecated; use 'spectrax serve'.",
        fg=typer.colors.YELLOW,
        err=True,
    )
    from spectrax.config import SpectraXSettings
    import tempfile
    import yaml

    paths = [f"video/camera-{i + 1}" for i in range(cameras)]
    data = SpectraXSettings(
        cameras=paths,
        detection={"enabled": detector},
    ).model_dump()
    tmp = Path(tempfile.mkdtemp(prefix="spectrax-quick-")) / "spectrax.yml"
    tmp.write_text(yaml.safe_dump(data), encoding="utf-8")
    serve(config_file=tmp, no_detection=not detector)


@app.command()
def reset():
    """Clear all stored secrets (stream, admin, API keys, session signing key, Telegram)."""
    reset_creds(select_secrets_store())
    notifier_env_path().unlink(missing_ok=True)
    typer.echo("🔑 All credentials reset; stream secrets regenerate on next run.")
    typer.echo("   Re-set admin password: spectrax admin set-password")
    typer.echo("   Set up Telegram alerts again: spectrax notifier setup")


@admin_app.command("set-password")
def admin_set_password(
    password: Optional[str] = typer.Option(
        None, "--password", "-p", help="Admin password (prompted if omitted)", hide_input=True
    ),
):
    """Set the dashboard admin password (argon2-hashed)."""
    if not password:
        password = typer.prompt("Admin password", hide_input=True, confirmation_prompt=True)
    try:
        set_admin_password(select_secrets_store(), password)
    except ValueError as e:
        typer.secho(str(e), fg=typer.colors.RED)
        raise typer.Exit(1) from e
    typer.secho("Admin password saved. Every browser has to sign in again.", fg=typer.colors.GREEN)


@notifier_app.callback()
def notifier_main():
    """Telegram alerts."""


@notifier_app.command("setup")
def notifier_setup():
    """Connect a Telegram bot. Alerts then start together with SpectraX."""
    interactive.require_interactive()
    notifier.run_setup(select_secrets_store())


@apikey_app.command("create")
def apikey_create(
    name: str = typer.Option(..., "--name", "-n"),
    scope: str = typer.Option("read", "--scope", "-s", help="read or admin"),
):
    """Create an API key. Raw key is printed once."""
    try:
        raw = create_api_key(select_secrets_store(), name=name, scope=scope)
    except ValueError as e:
        typer.secho(str(e), fg=typer.colors.RED)
        raise typer.Exit(1) from e
    typer.secho(
        "API key created. Store it now — it will not be shown again:",
        fg=typer.colors.YELLOW,
    )
    typer.echo(raw)


@apikey_app.command("list")
def apikey_list():
    """List API keys (metadata only)."""
    keys = list_api_keys(select_secrets_store(), include_revoked=True)
    if not keys:
        typer.echo("No API keys.")
        return
    for k in keys:
        status = "revoked" if k.get("revoked_at") else "active"
        typer.echo(
            f"  {k.get('id')}  name={k.get('name')}  scope={k.get('scope')}  "
            f"status={status}  created={k.get('created_at')}"
        )


@apikey_app.command("revoke")
def apikey_revoke(key_id: str = typer.Argument(..., help="Key id or name to revoke")):
    """Revoke an API key by id or name."""
    if revoke_api_key(select_secrets_store(), key_id):
        typer.secho(f"Revoked: {key_id}", fg=typer.colors.GREEN)
    else:
        typer.secho(f"Key not found: {key_id}", fg=typer.colors.RED)
        raise typer.Exit(1)


@credentials_app.command("edit")
def credentials_edit():
    """Change the dashboard, camera or viewer password, one at a time."""
    interactive.require_interactive()
    interactive.edit_credentials(select_secrets_store())


@credentials_app.command("show-stream")
def credentials_show_stream(
    force: bool = typer.Option(False, "--force", help="Allow non-TTY print"),
):
    """Print MediaMTX publisher/viewer passwords (TTY only by default)."""
    show_stream_credentials(select_secrets_store(), force=force)


if __name__ == "__main__":
    app()
