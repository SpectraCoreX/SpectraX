"""First-run setup, bare ``spectrax`` and ``credentials edit`` (no torch, no MediaMTX)."""

from __future__ import annotations

import contextlib
import logging
import socket
from pathlib import Path

import pytest
import typer
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from spectrax import cli, config, interactive
from spectrax import credentials as creds
from spectrax.paths import setup_overlay_path
from spectrax.secrets import FileSecretsStore, MemorySecretsStore

pytestmark = pytest.mark.unit

PASSWORD = "first-Password-1"
NEW_PASSWORD = "second-Password-2"


@pytest.fixture
def store(monkeypatch):
    memory = MemorySecretsStore()
    monkeypatch.setattr(cli, "select_secrets_store", lambda: memory)
    return memory


@pytest.fixture
def base_config(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "spectrax.yml"
    path.write_text(
        "cameras: [video/iphone]\nnetwork: {bind: 127.0.0.1}\ndetection: {confidence: 0.7}\n"
        "mediamtx: {managed: false}\n"
    )
    monkeypatch.setattr(config, "default_config_path", lambda: path)
    return path


@pytest.fixture
def served(monkeypatch, base_config, store):
    """Record what would be served instead of starting uvicorn."""
    import uvicorn

    calls = []

    def fake_run(server, sockets):
        server.started = True
        calls.append((server.config.app, {"host": server.config.host}))

    monkeypatch.setattr(uvicorn.Server, "run", fake_run)
    monkeypatch.setattr(cli, "_listen", lambda *_: contextlib.nullcontext())
    # CI has no MediaMTX binary, and nothing is launched here.
    monkeypatch.setattr("spectrax.mediamtx.process.check_installed", lambda: None)
    return calls


@pytest.fixture
def tty(monkeypatch):
    monkeypatch.setattr(interactive, "is_interactive", lambda: True)


def run(*args: str, answers: str = ""):
    return CliRunner().invoke(cli.app, list(args), input=answers)


# --- bare invocation ---------------------------------------------------------


def test_bare_without_tty_serves_and_never_prompts(served, store):
    result = run()
    assert result.exit_code == 0, result.output
    assert len(served) == 1
    assert "password (" not in result.output
    assert creds.get_admin_password_hash(store) is None
    assert not setup_overlay_path().exists()


def test_serve_logs_denied_logins_with_detection_and_recording_off(
    served, base_config, tmp_path, monkeypatch
):
    with base_config.open("a") as f:
        f.write(f"recording: {{enabled: false, recordings_dir: '{tmp_path}'}}\n")
    monkeypatch.setenv("SPECTRAX_DETECTION__ENABLED", "false")
    # A fresh process: no root handlers (pytest installs its own), level WARNING.
    root = logging.getLogger()
    level = root.level
    monkeypatch.setattr(root, "handlers", [])
    root.setLevel(logging.WARNING)

    def deny_one_login(server, sockets):
        server.started = True
        with TestClient(server.config.app, client=("127.0.0.1", 50000)) as client:
            body = {"user": "viewer", "password": "nope", "action": "read", "path": "typo"}
            assert client.post("/internal/mediamtx-auth", json=body).status_code == 401

    monkeypatch.setattr("uvicorn.Server.run", deny_one_login)
    try:
        result = run("serve")
    finally:
        root.setLevel(level)
    assert result.exit_code == 0, result.output
    assert result.output.count("MediaMTX auth denied") == 1
    assert " - spectrax.mediamtx_auth - INFO - MediaMTX auth denied: " in result.output


def test_serve_says_when_the_port_is_taken(base_config, store, monkeypatch):
    monkeypatch.setattr("spectrax.mediamtx.process.check_installed", lambda: None)
    with socket.create_server(("127.0.0.1", 0)) as other:
        port = other.getsockname()[1]
        result = run("serve", "--port", str(port))
    assert result.exit_code == 1
    assert f"Cannot open port {port}" in result.output


def test_bare_first_run_asks_then_serves(served, store, tty):
    result = run(answers=f"{PASSWORD}\n{PASSWORD}\nfront, garden/back\ny\n")
    assert result.exit_code == 0, result.output
    assert creds.verify_admin_password(store, PASSWORD)
    assert yaml.safe_load(setup_overlay_path().read_text()) == {
        "cameras": ["video/front", "garden/back"],
        "network": {"bind": "0.0.0.0"},
    }
    app, kwargs = served[0]
    assert kwargs["host"] == "0.0.0.0"
    assert app.state.settings.cameras == ["video/front", "garden/back"]
    assert PASSWORD not in result.output
    assert PASSWORD not in setup_overlay_path().read_text()


def test_bare_first_run_defaults(served, tty):
    result = run(answers=f"{PASSWORD}\n{PASSWORD}\n\n\n")
    assert result.exit_code == 0, result.output
    app, kwargs = served[0]
    assert kwargs["host"] == "127.0.0.1"
    assert app.state.settings.cameras == ["video/iphone"]


def test_bare_skips_setup_when_password_is_set(served, store, tty):
    creds.set_admin_password(store, PASSWORD)
    assert run().exit_code == 0
    assert len(served) == 1
    assert not setup_overlay_path().exists()


def test_serve_never_prompts_even_on_a_tty(served, store, tty):
    assert run("serve").exit_code == 0
    assert len(served) == 1
    assert creds.get_admin_password_hash(store) is None


def test_aborted_setup_saves_nothing_and_does_not_start(served, store, tty, monkeypatch):
    def ctrl_c(*_args, **_kwargs):
        raise typer.Abort

    monkeypatch.setattr(typer, "confirm", ctrl_c)  # the last question
    result = run(answers=f"{PASSWORD}\n{PASSWORD}\nfront\n")
    assert result.exit_code == 1
    assert served == []
    assert creds.get_admin_password_hash(store) is None
    assert not setup_overlay_path().exists()


def test_help_lists_commands_and_does_not_start(served):
    result = run("--help")
    assert result.exit_code == 0
    for name in ("serve", "setup", "doctor", "credentials"):
        assert name in result.output
    assert served == []


@pytest.mark.parametrize("alias", ["config", "start", "quick"])
def test_deprecated_aliases_serve_with_real_values(served, alias):
    """They call serve() directly, so its defaults must be plain values."""
    result = run(alias)
    assert result.exit_code == 0, result.output
    assert served[0][1]["host"] == "127.0.0.1"
    assert "Detection: True" in result.output


# --- setup -------------------------------------------------------------------


def test_setup_rerun_keeps_password_and_offers_saved_answers(base_config, store, tty):
    creds.set_admin_password(store, PASSWORD)
    before = store.get("admin_password_hash"), store.get("session_signing_key")
    assert run("setup", answers="\nfront\ny\n").exit_code == 0
    result = run("setup", answers="\n\n\n")  # Enter everywhere: nothing changes
    assert result.exit_code == 0, result.output
    assert (store.get("admin_password_hash"), store.get("session_signing_key")) == before
    assert yaml.safe_load(setup_overlay_path().read_text()) == {
        "cameras": ["video/front"],
        "network": {"bind": "0.0.0.0"},
    }


def test_setup_keeps_settings_saved_in_the_browser(base_config, store, tty):
    creds.set_admin_password(store, PASSWORD)
    config.update_setup_overlay(
        {"cameras": ["video/a", "video/b"], "detection": {"enabled": False}}
    )
    assert run("setup", answers="\nfront\ny\n").exit_code == 0
    assert yaml.safe_load(setup_overlay_path().read_text()) == {
        "cameras": ["video/front"],  # replaced, not appended
        "network": {"bind": "0.0.0.0"},
        "detection": {"enabled": False},
    }


def test_overlay_that_would_stop_the_next_start_is_not_written(base_config):
    config.update_setup_overlay({"detection": {"confidence": 0.2}})
    before = setup_overlay_path().read_text()
    with pytest.raises(ValueError):
        config.update_setup_overlay({"detection": {"confidence": 7}})
    assert setup_overlay_path().read_text() == before


def test_setup_is_not_subject_to_the_api_memory_limit(base_config, store, tty):
    creds.set_admin_password(store, PASSWORD)
    config.update_setup_overlay({"recording": {"pre_buffer_seconds": 60}})
    assert run("setup", answers="\na,b,c,d,e,f\n\n").exit_code == 0
    assert len(config.load_settings_or_default().cameras) == 6


BAD_CAMERAS = "cameras: [video/ok, 'cam?token=hunter2']\nnetwork: {bind: 0.0.0.0}\n"


@pytest.mark.parametrize("command", ["serve", "doctor"])
def test_bad_camera_is_explained_without_printing_it(served, base_config, command):
    base_config.write_text(BAD_CAMERAS)
    result = run(command)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)  # a message, not a traceback
    assert "Config load failed" in result.output and "camera 2 " in result.output
    assert "hunter2" not in result.output
    assert served == []


def test_setup_repairs_a_bad_camera(base_config, store, tty):
    creds.set_admin_password(store, PASSWORD)
    base_config.write_text(BAD_CAMERAS)
    # The empty answer asks again: accepting a default would drop the other cameras.
    result = run("setup", answers="\n\nfront,back\n\n")
    assert result.exit_code == 0, result.output
    assert "camera 2 " in result.output
    assert "hunter2" not in result.output
    settings = config.load_settings_or_default()
    assert settings.cameras == ["video/front", "video/back"]
    assert settings.network.bind == "0.0.0.0"  # the saved answer is still the default
    assert base_config.read_text() == BAD_CAMERAS


def test_setup_stops_early_on_errors_it_cannot_repair(base_config, store, tty, monkeypatch):
    monkeypatch.setenv("SPECTRAX_CAMERAS", '["cam?token=hunter2"]')
    result = run("setup")
    assert result.exit_code == 1
    assert "Config load failed" in result.output and "camera 1 " in result.output
    assert "hunter2" not in result.output
    assert not setup_overlay_path().exists()


def test_serve_tells_the_app_about_the_config_flag(served, tmp_path):
    explicit = tmp_path / "mine.yml"
    explicit.write_text("mediamtx: {managed: false}\n")
    assert run("serve").exit_code == 0
    assert run("serve", "--config", str(explicit)).exit_code == 0
    assert [app.state.config_file for app, _ in served] == [None, explicit]


def test_setup_rerun_can_change_password(base_config, store, tty):
    creds.set_admin_password(store, PASSWORD)
    result = run("setup", answers=f"n\n{NEW_PASSWORD}\n{NEW_PASSWORD}\n\n\n")
    assert result.exit_code == 0, result.output
    assert creds.verify_admin_password(store, NEW_PASSWORD)
    assert NEW_PASSWORD not in result.output


def test_setup_asks_again_on_bad_input(base_config, store, tty):
    answers = f"short\nshort\n{PASSWORD}\n{PASSWORD}\nbad name!\nfront,front\nfront\nmaybe\nn\n"
    result = run("setup", answers=answers)
    assert result.exit_code == 0, result.output
    assert "at least 8 characters" in result.output
    assert "bad name!" in result.output
    assert "Error" in result.output
    assert creds.verify_admin_password(store, PASSWORD)
    assert yaml.safe_load(setup_overlay_path().read_text())["cameras"] == ["video/front"]


@pytest.mark.parametrize("args", [("setup",), ("credentials", "edit")])
def test_interactive_commands_refuse_without_tty(base_config, store, args):
    result = run(*args, answers=f"1\n{PASSWORD}\n{PASSWORD}\n")
    assert result.exit_code == 1
    assert "terminal" in result.output
    assert creds.get_admin_password_hash(store) is None


def test_parse_cameras():
    assert interactive.parse_cameras(" iphone , video/back-door,garden/a_1,") == [
        "video/iphone",
        "video/back-door",
        "garden/a_1",
    ]


@pytest.mark.parametrize(
    "value",
    ["", " , ", "/a", "a/", "a//b", "../x", "~a", "a b", "a@b", "a?b", "caf\u00e9", "a\nb",
     "a,a", "a,video/a", "a,A", "garden/a,video/a"],
)
def test_parse_cameras_rejects(value):
    # The last path segment names recordings, so it has to be unique too.
    with pytest.raises(ValueError):
        interactive.parse_cameras(value)


# --- config overlay ----------------------------------------------------------


def test_overlay_precedence(base_config, tmp_path, monkeypatch):
    config.write_setup_overlay(["video/front"], "0.0.0.0")
    settings = config.load_settings_or_default()
    assert settings.cameras == ["video/front"]
    assert settings.network.bind == "0.0.0.0"
    assert settings.detection.confidence == 0.7  # rest of the default config survives
    assert config.config_files() == [base_config, setup_overlay_path()]

    explicit = tmp_path / "mine.yml"
    explicit.write_text("cameras: [video/mine]\n")
    settings = config.load_settings_or_default(explicit)
    assert settings.cameras == ["video/mine"]
    assert settings.network.bind == "127.0.0.1"
    assert config.config_files(explicit) == [explicit]

    monkeypatch.setenv("SPECTRAX_NETWORK__BIND", "127.0.0.1")
    monkeypatch.setenv("SPECTRAX_CAMERAS", '["video/env"]')
    settings = config.load_settings_or_default()
    assert settings.network.bind == "127.0.0.1"
    assert settings.cameras == ["video/env"]


@pytest.mark.parametrize("command", ["serve", "doctor"])
def test_config_files_in_effect_are_printed(served, command, tmp_path):
    config.write_setup_overlay(["video/front"], "127.0.0.1")
    assert str(setup_overlay_path()) in run(command).output
    explicit = tmp_path / "mine.yml"
    explicit.write_text("mediamtx: {managed: false}\n")
    output = run(command, "--config", str(explicit)).output
    assert str(explicit) in output
    assert str(setup_overlay_path()) not in output


# --- credentials edit --------------------------------------------------------


@pytest.fixture
def full_store(store):
    creds.set_admin_password(store, PASSWORD)
    creds.get_credentials(store)
    creds.create_api_key(store, name="notifier")
    return store


ALL = set(creds.ALL_SECRET_LABELS)


def _edit(full_store, answers):
    before = {label: full_store.get(label) for label in ALL}
    result = run("credentials", "edit", answers=answers)
    assert result.exit_code == 0, result.output
    changed = {label for label in ALL if full_store.get(label) != before[label]}
    for label in ALL:
        assert full_store.get(label) not in result.output
    return result, changed


def test_edit_dashboard_password_only(full_store, tty):
    result, changed = _edit(full_store, f"1\n{NEW_PASSWORD}\n{NEW_PASSWORD}\n\n")
    assert changed == {"admin_password_hash", "session_signing_key"}
    assert creds.verify_admin_password(full_store, NEW_PASSWORD)
    assert NEW_PASSWORD not in result.output


@pytest.mark.parametrize(("choice", "label"), [("2", "publisher"), ("3", "viewer")])
def test_edit_stream_password_only(full_store, tty, choice, label):
    chosen = "p@ss/w%r#d?"
    result, changed = _edit(full_store, f"{choice}\nn\n{chosen}\n{chosen}\n\n")
    assert changed == {label}
    assert full_store.get(label) == chosen
    assert ("Restart" in result.output) == (label == "viewer")

    _, changed = _edit(full_store, f"{choice}\ny\n\n")  # random
    assert changed == {label}
    assert len(full_store.get(label)) == 32


@pytest.mark.parametrize("bad", ["short", "x" * 41, "has space1", "has:colon", "p\u00e4ssword1"])
def test_edit_stream_password_asks_again(full_store, tty, bad):
    _, changed = _edit(full_store, f"3\nn\n{bad}\n{bad}\n{NEW_PASSWORD}\n{NEW_PASSWORD}\n\n")
    assert changed == {"viewer"}
    assert full_store.get("viewer") == NEW_PASSWORD


def test_edit_quit_changes_nothing(full_store, tty):
    assert _edit(full_store, "\n")[1] == set()


# --- live effect on a running server ----------------------------------------


def test_password_change_in_another_process_signs_browsers_out(tmp_path):
    """Two stores on one file stand for the running server and the CLI."""
    from spectrax.app import create_app

    path = tmp_path / "secrets.yml"
    cli_store = FileSecretsStore(path)
    creds.set_admin_password(cli_store, PASSWORD)
    app = create_app(
        settings=config.SpectraXSettings(),
        secrets=FileSecretsStore(path),
        recordings_dir=str(tmp_path),
        enable_auth=True,
        secure_cookies=False,
    )
    with TestClient(app) as client:
        login = {"password": PASSWORD}
        assert client.post("/api/v1/auth/login", json=login).status_code == 200
        assert client.get("/api/v1/system/health").status_code == 200
        creds.set_admin_password(cli_store, NEW_PASSWORD)
        assert client.get("/api/v1/system/health").status_code == 401
        assert client.post("/api/v1/auth/login", json=login).status_code == 401
        assert client.post("/api/v1/auth/login", json={"password": NEW_PASSWORD}).status_code == 200
