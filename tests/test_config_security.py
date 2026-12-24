"""Unit tests for Phase 0 network/security config helpers."""

from io import StringIO
from contextlib import redirect_stdout

import pytest
import yaml

from spectrax.config import SpectraXSettings, create_config
from spectrax.utils import print_urls


pytestmark = pytest.mark.unit


def test_rtsp_encryption_strict_when_tls_present():
    cfg = create_config(
        "127.0.0.1",
        ["video/cam"],
        8080,
        tls_key="/tmp/key.pem",
        tls_cert="/tmp/cert.pem",
    )
    assert cfg["rtspEncryption"] == "strict"


def test_default_bind_is_loopback():
    assert SpectraXSettings().network.bind == "127.0.0.1"


def test_print_urls_redacts_passwords():
    creds = {
        "publish_user": "publisher",
        "publish_pass": "super-pub-pass-XYZ",
        "read_user": "viewer",
        "read_pass": "super-view-pass-ABC",
    }
    buf = StringIO()
    with redirect_stdout(buf):
        print_urls("127.0.0.1", ["video/cam"], creds, rtsps=True)
    # Ensure secrets are not interpolated into URLs in the function body
    import inspect

    from spectrax import utils as u

    src = inspect.getsource(u.print_urls)
    assert "user:pass@" not in src
    assert "creds['publish_pass']" not in src
    assert "creds['read_pass']" not in src


@pytest.mark.parametrize(
    "tls, shown, hidden",
    [
        (True, "rtsps://192.0.2.5:8322/video/cam", "rtsp://"),
        (False, "rtsp://192.0.2.5:8554/video/cam", "rtsps://"),
    ],
)
def test_print_urls_shows_only_the_active_rtsp_scheme(capsys, tls, shown, hidden):
    creds = {"publish_user": "publisher", "read_user": "viewer"}
    print_urls("192.0.2.5", ["video/cam"], creds, rtsps=tls)
    out = capsys.readouterr().out
    assert out.count(f"URL: {shown}\n") == 2  # publishing and viewing
    assert hidden not in out
    assert ("RTSPS" in out) is tls
    assert "spectrax credentials show-stream" in out
    assert "surveillance" not in out


def _cfg(bind="127.0.0.1", **kw):
    return create_config(bind, ["video/cam"], 8080, **kw)


def test_config_uses_http_auth_and_no_passwords(memory_secrets):
    from spectrax.credentials import get_credentials

    creds = get_credentials(memory_secrets)
    text = yaml.safe_dump(_cfg())
    cfg = yaml.safe_load(text)
    assert cfg["authMethod"] == "http"
    assert cfg["authHTTPAddress"] == "http://127.0.0.1:8080/internal/mediamtx-auth"
    assert cfg["authHTTPExclude"] == []
    assert "authInternalUsers" not in cfg
    assert creds["publish_pass"] not in text and creds["read_pass"] not in text
    assert "pass" not in text


def test_config_binds_listeners_to_network_bind():
    cfg = _cfg("0.0.0.0", tls_key="/k.pem", tls_cert="/c.pem")
    assert cfg["rtspAddress"] == "0.0.0.0:8554"
    assert cfg["rtspsAddress"] == "0.0.0.0:8322"
    assert cfg["hlsAddress"] == "0.0.0.0:8888"
    assert cfg["authHTTPAddress"].startswith("http://127.0.0.1:8080/")
    assert cfg["rtspEncryption"] == "strict"
    for unused in ("rtmp", "webrtc", "srt", "api", "metrics", "pprof", "playback"):
        assert cfg[unused] is False, unused


def test_config_ipv6_bind_uses_brackets_and_v6_loopback_callback():
    cfg = create_config("::", ["video/cam"], 9000)
    assert cfg["rtspAddress"] == "[::]:8554"
    assert cfg["authHTTPAddress"] == "http://[::1]:9000/internal/mediamtx-auth"


def test_config_rejects_specific_lan_bind():
    # The core would listen only on that IP, so MediaMTX could not reach the
    # callback on loopback (and a non-loopback peer is refused).
    with pytest.raises(ValueError, match="network.bind"):
        create_config("192.168.1.5", ["video/cam"], 8080)
