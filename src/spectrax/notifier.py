"""Telegram alerts: setup, and running ``spectrax-notifier`` as a child process.

The notifier is a separate package (https://github.com/SpectraCoreX/spectrax-notifier).
It runs only if ``notifier_env_path()`` exists, which ``spectrax notifier setup`` writes.
A notifier problem is logged and never stops SpectraX.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import requests
import typer
from dotenv import dotenv_values

from spectrax.config import SpectraXSettings, host_port, loopback_host
from spectrax.credentials import create_api_key, revoke_api_key
from spectrax.paths import notifier_env_path, state_dir
from spectrax.secrets import SecretsStore

logger = logging.getLogger("spectrax.notifier")

BINARY = "spectrax-notifier"
API_KEY_NAME = "telegram-notifier"
TELEGRAM_API = "https://api.telegram.org"
INSTALL_HINT = 'Install it with: pip install -e ".[notifier]"'


def find_binary() -> str | None:
    """Path of ``spectrax-notifier``, looking next to this Python before ``PATH``."""
    return shutil.which(BINARY, path=str(Path(sys.executable).parent)) or shutil.which(BINARY)


def status() -> tuple[bool, str]:
    """Whether Telegram alerts will run, and a line for the user saying so."""
    if not notifier_env_path().is_file():
        return False, "off (turn on with: spectrax notifier setup)"
    if find_binary() is None:
        return False, f"off, {BINARY} is not installed. {INSTALL_HINT}"
    return True, "on"


# --- child process --------------------------------------------------------


def launch(settings: SpectraXSettings) -> subprocess.Popen | None:
    """Start the notifier if it is set up and installed. Returns None otherwise."""
    if not status()[0]:
        return None
    url = f"http://{host_port(loopback_host(settings.network.bind), settings.detection.port)}"
    saved = {k: v for k, v in dotenv_values(notifier_env_path(), interpolate=False).items() if v}
    env = {
        **os.environ,
        "NOTIFIER_STATE_FILE": str(state_dir() / "notifier-state.json"),
        **saved,
        "SPECTRAX_URL": url,  # always this server, also when --port changes it
    }
    proc = subprocess.Popen([find_binary()], env=env)
    threading.Thread(target=_report_exit, args=(proc,), daemon=True).start()
    logger.info("Telegram notifier started pid=%s", proc.pid)
    return proc


def _report_exit(proc: subprocess.Popen) -> None:
    code = proc.wait()
    # 0 is Ctrl+C, which the notifier receives too; the signals are stop() and an early Ctrl+C.
    if code not in (0, -signal.SIGTERM, -signal.SIGINT):
        logger.error(
            "Telegram notifier stopped (exit code %s), see its message above. SpectraX keeps "
            "running without Telegram alerts until it is restarted.",
            code,
        )


def stop(proc: subprocess.Popen, timeout: float = 5.0) -> None:
    """Stop the notifier. It may already have exited."""
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()


# --- setup ----------------------------------------------------------------


def _telegram(token: str, method: str) -> Any:
    """Call the Bot API. Errors never include the token, which is part of the URL."""
    try:
        body = requests.get(f"{TELEGRAM_API}/bot{token}/{method}", timeout=15).json()
    except (requests.RequestException, ValueError):
        raise ValueError("Cannot reach Telegram. Check the internet connection.") from None
    if not body.get("ok"):
        raise ValueError(f"Telegram refused the request: {body.get('description', 'no reason')}")
    return body["result"]


def _ask_bot() -> tuple[str, str]:
    """Ask for the bot token until Telegram accepts it. Returns it and the bot's username."""
    while True:
        token = typer.prompt("Bot token (hidden)", hide_input=True).strip()
        if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token):
            typer.secho("That is not a bot token. It looks like 123456:ABC...", fg="red")
            continue
        try:
            return token, _telegram(token, "getMe")["username"]
        except ValueError as e:
            typer.secho(str(e), fg="red")


def _ask_chat(token: str) -> str:
    """Find the chat that last wrote to the bot, and have the user confirm it."""
    while True:
        typer.prompt("Press Enter when you have sent it", default="", show_default=False)
        try:
            updates = _telegram(token, "getUpdates")
        except ValueError as e:
            typer.secho(str(e), fg="red")
            continue
        chats = [
            update[kind]["chat"]
            for update in updates
            for kind in ("message", "channel_post", "my_chat_member")
            if kind in update
        ]
        if not chats:
            typer.secho("No message found yet. Send one to the bot and try again.", fg="yellow")
            continue
        chat = chats[-1]
        name = chat.get("title") or chat.get("username") or chat.get("first_name") or chat["id"]
        # Anyone can write to a bot, so the last chat may be a stranger's.
        if typer.confirm(f"Send the alerts to {name!r}?", default=True):
            return str(chat["id"])
        typer.echo("Send another message from the chat you want.")


def run_setup(store: SecretsStore) -> None:
    """Ask for the Telegram bot, chat and pictures, then save them with a new API key."""
    path = notifier_env_path()
    saved = dotenv_values(path, interpolate=False) if path.is_file() else {}

    typer.secho("Telegram alerts setup", bold=True)
    typer.echo("In Telegram, open @BotFather, send /newbot and follow the steps.")
    typer.echo("It replies with a bot token. Paste it here.\n")
    token, username = _ask_bot()
    typer.echo(f"\nNow open https://t.me/{username} and send the bot any message.")
    typer.echo("For a group, add the bot to it and send /start there.")
    chat_id = _ask_chat(token)
    photos = typer.confirm(
        "Include a camera picture in detection alerts? Pictures are uploaded to Telegram",
        default=saved.get("NOTIFIER_SEND_PHOTOS", "1") not in ("0", "false"),
    )

    revoke_api_key(store, API_KEY_NAME)  # left over from an earlier setup
    values = {
        **saved,
        "SPECTRAX_API_KEY": create_api_key(store, API_KEY_NAME, scope="read"),
        "TELEGRAM_BOT_TOKEN": token,
        "TELEGRAM_CHAT_ID": chat_id,
        "NOTIFIER_SEND_PHOTOS": "1" if photos else "0",
    }
    _write_private(path, values)
    typer.secho(f"\nSaved to {path}", fg="green")
    if find_binary() is None:
        typer.secho(f"{BINARY} is not installed yet. {INSTALL_HINT}", fg="yellow")
    typer.echo("Alerts start with SpectraX. Restart it if it is already running.")


def _write_private(path: Path, values: dict[str, str | None]) -> None:
    """Write an env file only its owner can read."""
    path.unlink(missing_ok=True)  # so that the mode below also applies to an existing file
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.writelines(f"{name}='{value}'\n" for name, value in values.items() if value)
