"""``spectrax notifier setup`` and the notifier child process (no Telegram, no torch)."""

from __future__ import annotations

import json
import logging
import stat
import sys
import time

import pytest
import requests
import typer
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from spectrax import cli, interactive, notifier
from spectrax.app import create_app
from spectrax.config import SpectraXSettings
from spectrax.credentials import list_api_keys
from spectrax.paths import notifier_env_path, state_dir
from spectrax.runtime import make_production_lifespan
from spectrax.secrets import MemorySecretsStore

pytestmark = pytest.mark.unit

TOKEN = "123456:secret_Bot-token"


@pytest.fixture
def binary(tmp_path, monkeypatch):
    """Install a fake notifier that records its environment, then runs ``body``."""

    def install(body: str):
        path = tmp_path / "fake-notifier"
        path.write_text(
            f"#!{sys.executable}\nimport json, os, sys, time\n"
            f"open({str(tmp_path / 'part')!r}, 'w').write(json.dumps(dict(os.environ)))\n"
            f"os.rename({str(tmp_path / 'part')!r}, {str(tmp_path / 'env')!r})\n{body}\n"
        )
        path.chmod(0o755)
        monkeypatch.setattr(notifier, "find_binary", lambda: str(path))
        return tmp_path / "env"

    return install


def wait_for(condition):
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def serve(tmp_path):
    """The real app and lifespan, without MediaMTX or detection."""
    settings = SpectraXSettings(
        detection={"port": 8123}, recording={"recordings_dir": str(tmp_path / "rec")}
    )
    lifespan = make_production_lifespan(settings, manage_mediamtx=False, start_detection=False)
    return TestClient(
        create_app(settings=settings, secrets=MemorySecretsStore(), lifespan=lifespan)
    )


def test_runs_with_spectrax_and_stops_with_it(tmp_path, binary, monkeypatch):
    env_file = binary("time.sleep(60)")
    procs = []
    popen = notifier.subprocess.Popen
    monkeypatch.setattr(
        notifier.subprocess, "Popen", lambda *a, **k: procs.append(popen(*a, **k)) or procs[-1]
    )
    notifier_env_path().write_text(
        f"SPECTRAX_URL=http://elsewhere:1\nTELEGRAM_BOT_TOKEN='{TOKEN}'\nTELEGRAM_CHAT_ID='-5'\n"
    )
    with serve(tmp_path):
        wait_for(env_file.exists)
        assert procs[0].poll() is None
    assert procs[0].poll() is not None

    env = json.loads(env_file.read_text())
    assert env["SPECTRAX_URL"] == "http://127.0.0.1:8123"
    assert (env["TELEGRAM_BOT_TOKEN"], env["TELEGRAM_CHAT_ID"]) == (TOKEN, "-5")
    assert env["NOTIFIER_STATE_FILE"] == str(state_dir() / "notifier-state.json")


def test_crash_is_reported_and_spectrax_keeps_running(tmp_path, binary, caplog):
    binary("sys.exit(1)")
    notifier_env_path().write_text("A=b\n")
    with caplog.at_level(logging.ERROR), serve(tmp_path) as client:
        wait_for(lambda: "Telegram notifier stopped (exit code 1)" in caplog.text)
        assert client.get("/login").status_code == 200


def test_binary_that_cannot_run_does_not_stop_spectrax(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(notifier, "find_binary", lambda: str(tmp_path / "missing"))
    notifier_env_path().write_text("A=b\n")
    with serve(tmp_path) as client:
        assert client.get("/login").status_code == 200
    assert "Could not start the Telegram notifier" in caplog.text


def test_not_started_unless_set_up_and_installed(monkeypatch):
    monkeypatch.setattr(notifier.subprocess, "Popen", lambda *a, **k: pytest.fail("started"))
    monkeypatch.setattr(notifier, "find_binary", lambda: "/bin/true")
    assert notifier.launch(SpectraXSettings()) is None
    assert "spectrax notifier setup" in notifier.status()[1]

    notifier_env_path().write_text("A=b\n")
    monkeypatch.setattr(notifier, "find_binary", lambda: None)
    assert notifier.launch(SpectraXSettings()) is None
    assert "not installed" in notifier.status()[1]


# --- setup ------------------------------------------------------------------


@pytest.fixture
def store(monkeypatch):
    memory = MemorySecretsStore()
    monkeypatch.setattr(cli, "select_secrets_store", lambda: memory)
    monkeypatch.setattr(interactive, "is_interactive", lambda: True)
    return memory


@pytest.fixture
def telegram(monkeypatch):
    """Answers for each Bot API method, used in order; the last one repeats."""
    answers = {
        "getMe": [{"ok": True, "result": {"username": "my_bot"}}],
        "getUpdates": [
            {"ok": True, "result": [{"message": {"chat": {"id": 42, "first_name": "Sam"}}}]}
        ],
    }

    def get(url, timeout):
        queue = answers[url.rsplit("/", 1)[1]]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):
            raise answer
        return type("Response", (), {"json": lambda self: answer})()

    monkeypatch.setattr(notifier.requests, "get", get)
    return answers


def setup(answers: str):
    result = CliRunner().invoke(cli.app, ["notifier", "setup"], input=answers)
    assert TOKEN not in result.output
    return result


def test_setup_saves_a_private_file_and_a_read_key(store, telegram):
    result = setup(f"{TOKEN}\n\ny\ny\n")
    assert result.exit_code == 0, result.output
    path = notifier_env_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    values = notifier.dotenv_values(path)
    assert (values["TELEGRAM_BOT_TOKEN"], values["TELEGRAM_CHAT_ID"]) == (TOKEN, "42")
    assert values["SPECTRAX_API_KEY"] not in result.output
    assert [k["scope"] for k in list_api_keys(store)] == ["read"]


def test_setup_again_replaces_the_key_and_keeps_other_choices(store, telegram):
    notifier_env_path().write_text("NOTIFIER_COOLDOWN_SECONDS=60\nNOTIFIER_SEND_PHOTOS=0\n")
    for _ in range(2):
        assert setup(f"{TOKEN}\n\n\n\n").exit_code == 0  # Enter accepts the picture default
    values = notifier.dotenv_values(notifier_env_path())
    assert (values["NOTIFIER_COOLDOWN_SECONDS"], values["NOTIFIER_SEND_PHOTOS"]) == ("60", "0")
    assert len(list_api_keys(store)) == 1


def test_setup_asks_again_after_every_kind_of_failure(store, telegram):
    telegram["getMe"].insert(0, {"ok": False, "description": "Unauthorized"})
    telegram["getMe"].insert(0, requests.ConnectionError(f"/bot{TOKEN}/getMe"))
    stranger = {"message": {"chat": {"id": 7, "first_name": "Stranger"}}}
    telegram["getUpdates"][:0] = [{"ok": True, "result": []}, {"ok": True, "result": [stranger]}]
    result = setup(f"nonsense\n{TOKEN}\n{TOKEN}\n{TOKEN}\n\n\nn\n\ny\ny\n")
    assert result.exit_code == 0, result.output
    for text in ("not a bot token", "Cannot reach Telegram", "Unauthorized", "No message found"):
        assert text in result.output
    assert notifier.dotenv_values(notifier_env_path())["TELEGRAM_CHAT_ID"] == "42"


def test_cancelled_setup_changes_nothing(store, telegram):
    telegram["getUpdates"].insert(0, typer.Abort())  # Ctrl+C
    assert setup(f"{TOKEN}\n\n").exit_code != 0
    assert not notifier_env_path().exists()
    assert list_api_keys(store) == []


def test_reset_removes_the_telegram_secrets(store):
    notifier_env_path().write_text("A=b\n")
    assert CliRunner().invoke(cli.app, ["reset"]).exit_code == 0
    assert not notifier_env_path().exists()
