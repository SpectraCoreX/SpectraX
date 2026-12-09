"""Frozen /api/v1 contract: the live schema must match docs/openapi-v1.json.

Regenerate after an intentional, additive change:

    python scripts/export_openapi_v1.py
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from spectrax.routes.v1 import v1_openapi
from tests.conftest import create_test_app

pytestmark = pytest.mark.api

SPEC_PATH = Path(__file__).resolve().parent.parent / "docs" / "openapi-v1.json"


def test_v1_schema_matches_committed_spec():
    committed = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    live = v1_openapi(create_test_app())
    assert live == committed, (
        "/api/v1 OpenAPI drifted from docs/openapi-v1.json. Breaking changes need "
        "/api/v2; for additive changes run: python scripts/export_openapi_v1.py"
    )


def test_committed_spec_only_has_v1_paths():
    committed = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    assert committed["paths"]
    assert all(p.startswith("/api/v1/") for p in committed["paths"])
