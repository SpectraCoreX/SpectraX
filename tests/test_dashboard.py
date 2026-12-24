"""The built dashboard: login redirect, public files, headers and unknown paths."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from fastapi.testclient import TestClient

from spectrax import credentials as creds_mod
from spectrax.routes import pages
from tests.conftest import create_test_app

pytestmark = pytest.mark.api

PASSWORD = "test-password-123"
PAGES = ("/", "/live-feed/", "/recordings/", "/system-config/")
BROWSER = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
FILES = {
    "/" + path.relative_to(pages.WEB_DIR).as_posix()
    for path in pages.WEB_DIR.rglob("*")
    if path.is_file()
}
STATIC = {path for path in FILES if path.startswith("/_next/static/")}


@pytest.fixture
def anonymous():
    with TestClient(create_test_app(), follow_redirects=False) as client:
        yield client


@pytest.fixture
def signed_in(anonymous):
    assert anonymous.post("/api/v1/auth/login", json={"password": PASSWORD}).status_code == 200
    return anonymous


class _InlineScripts(HTMLParser):
    """Collects the text of every ``<script>`` without a ``src``."""

    def __init__(self, html: str):
        super().__init__()
        self.scripts: list[str] = []
        self._inside = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self._inside = tag == "script" and "src" not in dict(attrs)
        if self._inside:
            self.scripts.append("")

    def handle_endtag(self, tag):
        self._inside = False

    def handle_data(self, data):
        if self._inside:
            self.scripts[-1] += data


# --- pages ----------------------------------------------------------------


@pytest.mark.parametrize("path", PAGES)
@pytest.mark.parametrize("headers", [{}, BROWSER])
def test_page_needs_a_session(anonymous, path, headers):
    r = anonymous.get(path, headers=headers)
    assert r.status_code == 303
    location = urlsplit(r.headers["location"])
    assert (location.netloc, location.path) == ("", "/login/")
    assert parse_qs(location.query) == {"next": [path]}


@pytest.mark.parametrize("path", PAGES)
def test_page_is_served_with_a_session(signed_in, path):
    r = signed_in.get(path)
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/html; charset=utf-8"
    assert r.content == (pages.WEB_DIR / path.strip("/") / "index.html").read_bytes()


@pytest.mark.parametrize("path", PAGES)
def test_page_data_needs_a_session_but_is_not_redirected(anonymous, path):
    """Next fetches index.txt from scripts; a 401 makes it load the page, which redirects."""
    assert anonymous.get(f"{path}index.txt").status_code == 401
    anonymous.post("/api/v1/auth/login", json={"password": PASSWORD})
    assert anonymous.get(f"{path}index.txt").status_code == 200


def test_page_without_the_slash_redirects_to_it(signed_in):
    r = signed_in.get("/recordings?camera=front%20door")
    assert r.status_code == 307
    assert r.headers["location"] == "/recordings/?camera=front%20door"


def test_bearer_key_can_read_pages_and_a_bad_key_is_rejected(anonymous):
    raw = creds_mod.create_api_key(anonymous.app.state.secrets, "k", scope="read")
    assert anonymous.get("/", headers={"Authorization": f"Bearer {raw}"}).status_code == 200
    assert anonymous.get("/", headers={"Authorization": "Bearer sx_no"}).status_code == 401


@pytest.mark.parametrize(
    "address",
    [
        "/recordings/?camera=front%20door&page=2",
        "/recordings/?next=//evil.example",
        "/caf%C3%A9/",
        "/a%3Fb/",  # an encoded "?" stays part of the path
        "/x%0D%0ASet-Cookie/",
        "/%22%3E%3Cscript%3E/",
    ],
)
def test_next_holds_the_whole_address_in_one_parameter(anonymous, address):
    r = anonymous.get(address, headers=BROWSER)
    assert r.status_code == 303
    location = r.headers["location"]
    assert re.fullmatch(r"/login/\?next=[\w.~%-]+", location, re.ASCII)
    assert parse_qs(urlsplit(location).query) == {"next": [address]}


# --- public files ---------------------------------------------------------


def test_only_the_login_page_and_its_assets_are_public(anonymous):
    paths = FILES | {"/login/", *PAGES}
    public = {path for path in paths if anonymous.get(path).status_code == 200}
    assert public == {"/login/", "/favicon.ico"} | STATIC
    r = anonymous.get("/login?next=%2Frecordings%2F")
    assert (r.status_code, r.headers["location"]) == (307, "/login/?next=%2Frecordings%2F")


def _raw_get(raw_path: str, host: bytes = b"localhost") -> tuple[int, bytes]:
    """GET without an HTTP client, because clients resolve ``..`` before sending."""
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": unquote(raw_path),
        "raw_path": raw_path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", host)],
        "client": ("127.0.0.1", 1),
        "server": ("localhost", 80),
    }
    asyncio.run(create_test_app()(scope, receive, send))
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return sent[0]["status"], body


@pytest.mark.parametrize(
    "path",
    [
        "/_next/../index.html",
        "/_next/%2e%2e/recordings/index.html",
        "/_next/..%2findex.html",
        "/_next/%3F/../../index.html",
        "/_next/..%5c..%5cindex.html",
        "/_next/../../app.py",
        "/_next/%2e%2e/%2e%2e/app.py",
        "/_next//etc/passwd",
        "/_next/%00",
        "/_next/",
        "/_next/static/",
        "/_next/static/chunks",
        "/_next/static/chunks/",
    ],
)
def test_no_traversal_and_no_directory_listing(path):
    not_found = (pages.WEB_DIR / "404.html").read_bytes()
    assert _raw_get(path) == (404, not_found)


def test_forged_host_header_does_not_make_a_page_public():
    status, _ = _raw_get("/recordings/index.txt", host=b"x/login/?")
    assert status == 401


# --- headers --------------------------------------------------------------


def test_only_hashed_assets_are_cached(signed_in):
    assert STATIC
    for path in STATIC:
        cache = signed_in.get(path).headers["cache-control"]
        assert cache == "public, max-age=31536000, immutable", path
    others = ["/login/", "/login", "/recordings/index.txt", "/favicon.ico", "/nope",
              "/_next/static/chunks/old.js", *PAGES]
    for path in others:
        assert signed_in.get(path).headers["cache-control"] == "no-cache", path
    signed_in.cookies.clear()
    assert signed_in.get("/").headers["cache-control"] == "no-cache"  # login redirect


@pytest.mark.parametrize("path", [*PAGES, "/login/", "/nope"])
def test_csp_allows_exactly_the_inline_scripts_of_the_page(signed_in, path):
    r = signed_in.get(path)
    policy = dict(
        part.strip().split(" ", 1) for part in r.headers["content-security-policy"].split(";")
    )
    script_src = policy.pop("script-src").split()
    assert policy == {
        "default-src": "'self'",
        "style-src": "'self' 'unsafe-inline'",
        "img-src": "'self' data:",
        "object-src": "'none'",
        "base-uri": "'none'",
        "frame-ancestors": "'none'",
        "form-action": "'self'",
    }
    scripts = _InlineScripts(r.text).scripts
    assert scripts
    digests = [base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() for s in scripts]
    assert script_src[0] == "'self'"
    assert set(script_src[1:]) == {f"'sha256-{digest}'" for digest in digests}


# --- unknown paths --------------------------------------------------------


def test_unknown_path_gets_the_404_page(signed_in):
    r = signed_in.get("/nope")
    assert r.status_code == 404
    assert r.content == (pages.WEB_DIR / "404.html").read_bytes()


def test_unknown_api_path_and_other_methods_do_not_get_html(signed_in):
    r = signed_in.get("/api/v1/nope", headers=BROWSER)
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")
    r = signed_in.post("/recordings/")
    assert (r.status_code, r.json()) == (404, {"detail": "Not Found"})


def test_dashboard_does_not_change_how_v1_paths_match(signed_in):
    """It answers only what no route matched, unlike a mount at ``/``."""
    assert signed_in.get("/api/v1/auth/login").status_code == 405
    r = signed_in.get("/api/v1/recordings/")
    assert (r.status_code, urlsplit(r.headers["location"]).path) == (307, "/api/v1/recordings")


def test_head_sends_headers_only(signed_in):
    r = signed_in.head("/recordings/")
    assert (r.status_code, r.content) == (200, b"")
    assert "content-security-policy" in r.headers


# --- build ----------------------------------------------------------------


def test_missing_build_shows_an_error_page_and_keeps_the_api(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(pages, "WEB_DIR", tmp_path / "web")
    app = create_test_app()
    assert "scripts/build_dashboard.sh" in caplog.text
    with TestClient(app, follow_redirects=False) as client:
        assert client.get("/", headers=BROWSER).headers["location"] == "/login/?next=%2F"
        r = client.get("/login/", headers=BROWSER)
        assert r.status_code == 503
        assert "scripts/build_dashboard.sh" in r.text
        assert str(tmp_path) not in r.text
        login = client.post("/api/v1/auth/login", json={"password": PASSWORD})
        assert login.status_code == 200
        assert client.get("/api/v1/system/health").status_code == 200
        assert client.get("/favicon.ico").status_code == 404


def test_build_records_its_ui_commit():
    commit = (pages.WEB_DIR / "ui-commit.txt").read_text(encoding="utf-8")
    assert re.fullmatch(r"[0-9a-f]{40}\n", commit)


def test_gitignore_hides_no_built_file():
    """Rules such as ``recordings/`` would drop part of the build from a commit."""
    result = subprocess.run(
        ["git", "ls-files", "-oi", "--exclude-standard", str(pages.WEB_DIR)],
        cwd=Path(__file__).parent, capture_output=True, text=True,
    )
    if result.returncode:
        pytest.skip("not a git checkout")
    assert [f for f in result.stdout.splitlines() if not f.endswith(".DS_Store")] == []
