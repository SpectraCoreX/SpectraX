"""Project path resolution for package, config, models, TLS, and state dir.

After the ``src/spectrax`` layout, data files live at the repository root
(``config/``, ``models/``, ``server.key``), not next to the Python package.
Runtime state (secrets file, generated mediamtx.yml) uses ``state_dir()``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Tuple


def project_root() -> Path:
    """Return the repository / install project root.

    Walks up from this file looking for ``pyproject.toml`` (name spectrax when
    present). Falls back to two parents above the package directory
    (``src/spectrax`` → repo root in a normal checkout).
    """
    here = Path(__file__).resolve().parent
    for candidate in (here, *here.parents):
        pyproject = candidate / "pyproject.toml"
        if not pyproject.is_file():
            continue
        try:
            text = pyproject.read_text(encoding="utf-8")
        except OSError:
            return candidate
        # Prefer the spectrax project file if several pyproject.toml exist.
        if 'name = "spectrax"' in text or "name = 'spectrax'" in text:
            return candidate
        return candidate
    # src/spectrax → repo root
    return here.parent.parent


def default_config_path() -> Path:
    """Path to the example/default YAML config (``config/spectrax.yml``)."""
    return project_root() / "config" / "spectrax.yml"


def setup_overlay_path() -> Path:
    """Settings saved by ``spectrax setup`` and the settings API, over the default config."""
    return state_dir() / "setup.yml"


def notifier_env_path() -> Path:
    """Settings and secrets of the Telegram notifier, saved by ``spectrax notifier setup``."""
    return state_dir() / "notifier.env"


def default_tls_paths() -> Tuple[Path, Path]:
    """Default MediaMTX TLS key/cert paths at the project root."""
    root = project_root()
    return root / "server.key", root / "server.crt"


def models_dir() -> Path:
    """Directory used for packaged / checked-in YOLO model weights."""
    return project_root() / "models"


def state_dir() -> Path:
    """Runtime state directory (secrets, generated configs).

    Override with ``SPECTRAX_STATE_DIR``. Defaults:
    - macOS: ``~/Library/Application Support/spectrax``
    - else: ``~/.local/share/spectrax``
    """
    override = os.environ.get("SPECTRAX_STATE_DIR")
    if override:
        path = Path(override).expanduser()
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / "spectrax"
    else:
        path = Path.home() / ".local" / "share" / "spectrax"
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path
