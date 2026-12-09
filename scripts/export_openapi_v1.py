"""Regenerate docs/openapi-v1.json, the frozen /api/v1 contract.

Usage (repo root, venv active):  python scripts/export_openapi_v1.py
tests/test_openapi_contract.py fails until the committed file matches.
"""

import json
from pathlib import Path

from spectrax.app import create_app
from spectrax.config import SpectraXSettings
from spectrax.routes.v1 import v1_openapi
from spectrax.secrets import MemorySecretsStore

OUT = Path(__file__).resolve().parent.parent / "docs" / "openapi-v1.json"

if __name__ == "__main__":
    app = create_app(settings=SpectraXSettings(), secrets=MemorySecretsStore())
    OUT.write_text(json.dumps(v1_openapi(app), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {OUT}")
