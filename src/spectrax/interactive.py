"""Terminal prompts: first-run setup and credential editing.

Passwords are only read through hidden prompts and never printed.
"""

from __future__ import annotations

import re
import sys
from typing import Callable, List

import click
import typer

from spectrax.config import load_settings_or_default, write_setup_overlay
from spectrax.credentials import (
    get_admin_password_hash,
    rand_secret,
    set_admin_password,
    set_stream_password,
    validate_admin_password,
    validate_stream_password,
)
from spectrax.secrets import LABEL_PUBLISHER, LABEL_VIEWER, SecretsStore

_CAMERA_NAME = re.compile(r"[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*")

_STREAM_PASSWORDS = {
    "2": (
        LABEL_PUBLISHER,
        "Camera password",
        "New camera connections need it from now on. Cameras already streaming stay\n"
        "connected until they reconnect, so update the password in each camera app.",
    ),
    "3": (
        LABEL_VIEWER,
        "Viewer password",
        "Restart SpectraX if it is running: its detector keeps the old password until\n"
        "then and cannot reconnect. Other viewers (VLC, HLS) need the new one now.",
    ),
}


def is_interactive() -> bool:
    """True when there is a person at a terminal to answer prompts."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def require_interactive() -> None:
    """Exit with an error when prompts cannot be answered."""
    if not is_interactive():
        typer.secho(
            "This command asks questions, so it needs a terminal.", fg=typer.colors.RED, err=True
        )
        raise typer.Exit(1)


def parse_cameras(value: str) -> List[str]:
    """Parse comma-separated camera names; a plain ``iphone`` becomes ``video/iphone``.

    The names become MediaMTX paths and URL parts. Recordings are labelled with
    the last part only, so that part must be unique.
    """
    names = [name.strip() for name in value.split(",") if name.strip()]
    if not names:
        raise ValueError("Enter at least one camera name.")
    cameras: List[str] = []
    seen: set[str] = set()
    for name in names:
        if not _CAMERA_NAME.fullmatch(name):
            raise ValueError(
                f"Invalid camera name {name!r}: use letters, digits, - and _ "
                "(with / between parts, e.g. video/front-door)."
            )
        label = name.rsplit("/", 1)[-1]
        if label.lower() in seen:
            raise ValueError(f"Camera name {label!r} is used twice.")
        seen.add(label.lower())
        cameras.append(name if "/" in name else f"video/{name}")
    return cameras


def _cameras_value(value: str) -> List[str]:
    try:
        return parse_cameras(value)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e


def _prompt_password(label: str, validate: Callable[[str], None]) -> str:
    """Ask for a hidden, confirmed password until ``validate`` accepts it."""
    while True:
        password = typer.prompt(label, hide_input=True, confirmation_prompt=True)
        try:
            validate(password)
        except ValueError as e:
            typer.secho(str(e), fg=typer.colors.RED)
        else:
            return password


def run_setup(store: SecretsStore) -> None:
    """Ask for the dashboard password, cameras and LAN access, then save them."""
    settings = load_settings_or_default()
    typer.secho("SpectraX setup", bold=True)
    typer.echo("Press Enter to accept the value in brackets.\n")

    password = None
    if not get_admin_password_hash(store) or not typer.confirm(
        "Keep the current dashboard password?", default=True
    ):
        password = _prompt_password(
            "Dashboard password (at least 8 characters, hidden)", validate_admin_password
        )
    cameras = typer.prompt(
        "Camera names, separated by commas",
        default=", ".join(settings.cameras),
        value_proc=_cameras_value,
    )
    lan = typer.confirm(
        "Allow other devices on your network to connect (needed for a phone camera)?",
        default=settings.network.bind in ("0.0.0.0", "::"),
    )

    # Save only after every answer is in. The password goes last: having one is
    # what marks setup as done.
    path = write_setup_overlay(cameras, "0.0.0.0" if lan else "127.0.0.1")
    if password is not None:
        set_admin_password(store, password)
    typer.secho(f"\nSaved cameras and network access to {path}", fg=typer.colors.GREEN)
    typer.echo("Change them with: spectrax setup")
    typer.echo("Change passwords with: spectrax credentials edit\n")


def edit_credentials(store: SecretsStore) -> None:
    """Menu that changes one password at a time and leaves the rest alone."""
    while True:
        typer.echo("Which password do you want to change?")
        typer.echo("  1) Dashboard (browser login)")
        typer.echo("  2) Camera (user 'publisher', sends video)")
        typer.echo("  3) Viewer (user 'viewer', watches in VLC or HLS)")
        typer.echo("  q) Quit")
        choice = typer.prompt("Choice", default="q", type=click.Choice(["1", "2", "3", "q"]))
        if choice == "q":
            return
        if choice == "1":
            _edit_dashboard_password(store)
        else:
            _edit_stream_password(store, *_STREAM_PASSWORDS[choice])
        typer.echo("")


def _edit_dashboard_password(store: SecretsStore) -> None:
    set_admin_password(
        store,
        _prompt_password(
            "New dashboard password (at least 8 characters, hidden)", validate_admin_password
        ),
    )
    typer.secho("Dashboard password changed.", fg=typer.colors.GREEN)
    typer.echo("It works at once, no restart needed. Every browser has to sign in again.")


def _edit_stream_password(store: SecretsStore, label: str, name: str, effect: str) -> None:
    if typer.confirm("Generate a new random password?", default=True):
        password = rand_secret()
    else:
        password = _prompt_password(
            f"New {name.lower()} (8 to 40 characters, hidden)", validate_stream_password
        )
    set_stream_password(store, label, password)
    typer.secho(f"{name} changed.", fg=typer.colors.GREEN)
    typer.echo(effect)
    typer.echo("Show it with: spectrax credentials show-stream")
