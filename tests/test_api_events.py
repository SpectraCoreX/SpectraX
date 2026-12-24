"""``GET /api/v1/events`` history and ``GET /api/v1/events/stream`` (SSE).

SSE is exercised over raw ASGI: the test reads a bounded number of frames, then
sends ``http.disconnect`` so the stream ends deterministically. No cv2/torch.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient

from spectrax import credentials as creds_mod
from spectrax.api import models
from spectrax.events import EventBus, sse_stream
from tests.conftest import create_test_app

pytestmark = pytest.mark.api

STREAM = "/api/v1/events/stream"


@pytest.fixture
def bus(test_db_path):
    b = EventBus(test_db_path)
    yield b
    b.close()


@pytest.fixture
def app(bus):
    return create_test_app(event_bus=bus)


def _auth(app) -> dict[str, str]:
    raw = creds_mod.create_api_key(app.state.secrets, "events-key", scope="read")
    return {"Authorization": f"Bearer {raw}"}


async def _never_disconnected() -> bool:
    return False


async def read_sse(
    app, headers: dict[str, str], count: int, query: str = "", during=None
) -> tuple[int, str, list[dict]]:
    """Open the stream, run ``during`` on a worker thread, read ``count`` frames."""
    disconnect = asyncio.Event()
    requested = False
    sent: asyncio.Queue = asyncio.Queue()

    async def receive():
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "GET", "scheme": "http", "path": STREAM, "raw_path": STREAM.encode(),
        "query_string": query.encode(), "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 5000), "server": ("testserver", 80),
    }
    task = asyncio.create_task(app(scope, receive, sent.put))
    try:
        start = await asyncio.wait_for(sent.get(), 1.0)
        content_type = dict(start.get("headers", [])).get(b"content-type", b"").decode()
        if start["status"] != 200:
            return start["status"], content_type, []
        if during is not None:
            await asyncio.to_thread(during)
        frames: list[dict] = []
        buffer = ""
        while len(frames) < count:
            message = await asyncio.wait_for(sent.get(), 1.0)
            buffer += message.get("body", b"").decode()
            while "\n\n" in buffer:
                frame, buffer = buffer.split("\n\n", 1)
                fields = dict(line.split(": ", 1) for line in frame.splitlines())
                frames.append({**fields, "data": json.loads(fields["data"])})
        return start["status"], content_type, frames
    finally:
        disconnect.set()
        await asyncio.wait_for(task, 1.0)


# --- history --------------------------------------------------------------


def test_events_history_filters(app, bus):
    first = bus.publish("stream.online", "cam1", {})
    bus.publish("stream.online", "cam2", {})
    bus.publish("recording.completed", "cam1", {"recording_id": 3})
    with TestClient(app) as client:
        headers = _auth(app)

        def ids(query: str) -> list[str]:
            r = client.get(f"/api/v1/events{query}", headers=headers)
            assert r.status_code == 200
            return [e.id for e in models.EventList.model_validate(r.json()).events]

        assert ids("") == ["1", "2", "3"]
        assert ids("?type=stream.online") == ["1", "2"]
        assert ids("?stream_id=cam1") == ["1", "3"]
        assert ids(f"?after_id={first['id']}") == ["2", "3"]
        assert ids("?limit=1") == ["1"]
        body = client.get("/api/v1/events?type=recording.completed", headers=headers).json()
        assert body["events"][0] == {
            "v": 1, "id": "3", "type": "recording.completed", "ts": body["events"][0]["ts"],
            "stream_id": "cam1", "data": {"recording_id": 3},
        }


@pytest.mark.parametrize("query", ["?type=bogus", "?limit=0", "?limit=5000", "?after_id=-1"])
def test_events_history_rejects_bad_filters(app, query):
    with TestClient(app) as client:
        r = client.get(f"/api/v1/events{query}", headers=_auth(app))
    assert r.status_code == 422
    assert set(r.json()) == {"error"}


@pytest.mark.parametrize("path", ["/api/v1/events", STREAM])
def test_events_require_auth(app, path):
    with TestClient(app) as client:
        r = client.get(path)
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"


def test_events_503_without_bus():
    app = create_test_app()
    with TestClient(app) as client:
        r = client.get("/api/v1/events", headers=_auth(app))
    assert r.status_code == 503


# --- SSE over HTTP --------------------------------------------------------


@pytest.mark.asyncio
async def test_sse_receives_live_event(app, bus):
    status, content_type, frames = await read_sse(
        app, _auth(app), 1, during=lambda: bus.publish("stream.offline", "cam1", {"reason": "eof"})
    )
    assert status == 200 and content_type.startswith("text/event-stream")
    (frame,) = frames
    assert frame["event"] == "stream.offline"
    assert frame["id"] == frame["data"]["id"]
    assert frame["data"]["data"] == {"reason": "eof"}
    assert not app.state.event_bus._subs  # client disconnect unsubscribed the stream


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["header", "query"])
async def test_sse_replays_after_last_event_id_then_goes_live(app, bus, via):
    first = bus.publish("stream.online", "cam1", {})
    bus.publish("stream.online", "cam2", {})
    headers = _auth(app)
    query = ""
    if via == "header":
        headers["Last-Event-ID"] = first["id"]
    else:
        query = f"last_event_id={first['id']}"
    _, _, frames = await read_sse(
        app, headers, 2, query=query, during=lambda: bus.publish("stream.offline", "cam2", {})
    )
    assert [f["id"] for f in frames] == ["2", "3"]
    assert [f["event"] for f in frames] == ["stream.online", "stream.offline"]


@pytest.mark.asyncio
async def test_sse_unauthenticated_gets_401(app):
    status, _, _ = await read_sse(app, {}, 0)
    assert status == 401


@pytest.mark.asyncio
@pytest.mark.integration
async def test_detection_lands_in_db_and_reaches_sse_client(app, bus, test_db_path):
    """PLAN Phase 3 item 5: a detector-thread detection -> events row -> SSE frame."""
    objects = [{"class": "person", "confidence": 0.91, "bbox": [1, 2, 30, 40]}]
    _, _, frames = await read_sse(
        app, _auth(app), 1, during=lambda: bus.detection("cam1", objects, "Cam One")
    )
    data = {"objects": objects, "stream_name": "Cam One"}
    with sqlite3.connect(test_db_path) as conn:
        rows = conn.execute("SELECT id, type, stream_id, data FROM events").fetchall()
    assert rows == [(1, "detection.started", "cam1", json.dumps(data))]
    (frame,) = frames
    assert (frame["id"], frame["event"]) == ("1", "detection.started")
    assert frame["data"]["data"] == data


# --- SSE generator: replay/live boundary ----------------------------------


@pytest.mark.asyncio
async def test_replay_live_boundary_has_no_gap_or_duplicate(bus):
    first = bus.publish("stream.online", "cam1", {})
    queue = bus.subscribe()
    # Published after subscribe but before replay: in the DB *and* the live queue.
    bus.publish("detection.started", "cam1", {})
    await asyncio.sleep(0)
    stream = sse_stream(bus, queue, int(first["id"]), _never_disconnected)
    frames = [await anext(stream)]  # replay: id 2 from the DB
    threading.Thread(target=bus.publish, args=("stream.offline", "cam1", {})).start()
    frames.append(await asyncio.wait_for(anext(stream), 1.0))  # live: dup id 2 skipped
    await stream.aclose()
    assert [f.split("\n", 1)[0] for f in frames] == ["id: 2", "id: 3"]
    assert queue not in bus._subs  # closing the stream unsubscribes


@pytest.mark.asyncio
async def test_keepalive_and_disconnect(bus):
    disconnected = False

    async def is_disconnected() -> bool:
        return disconnected

    stream = sse_stream(bus, bus.subscribe(), None, is_disconnected, keepalive=0.01)
    assert await anext(stream) == ": keepalive\n\n"
    disconnected = True
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    assert not bus._subs


@pytest.mark.asyncio
async def test_dropped_subscriber_stream_ends(test_db_path):
    bus = EventBus(test_db_path, queue_size=1)
    queue = bus.subscribe()
    for _ in range(2):
        bus.publish("stream.online", "cam1", {})
    await asyncio.sleep(0)
    stream = sse_stream(bus, queue, None, _never_disconnected)
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(anext(stream), 1.0)
    bus.close()


# --- shutdown -------------------------------------------------------------


@pytest.mark.asyncio
async def test_end_streams_sends_queued_events_then_ends_the_stream(bus):
    queue = bus.subscribe()
    bus.publish("stream.online", "cam1", {})
    await asyncio.sleep(0)
    bus.end_streams()
    stream = sse_stream(bus, queue, None, _never_disconnected)
    frames = await asyncio.wait_for(_collect(stream), 1.0)
    assert [f.split("\n", 1)[0] for f in frames] == ["id: 1"]


@pytest.mark.asyncio
async def test_end_streams_ends_a_stream_whose_queue_is_full(test_db_path):
    bus = EventBus(test_db_path, queue_size=1)
    queue = bus.subscribe()
    bus.publish("stream.online", "cam1", {})
    await asyncio.sleep(0)
    bus.end_streams()
    stream = sse_stream(bus, queue, None, _never_disconnected)
    assert await asyncio.wait_for(_collect(stream), 1.0) == []
    bus.close()


@pytest.mark.asyncio
async def test_stream_opened_during_shutdown_ends_after_replay(bus):
    bus.publish("stream.online", "cam1", {})
    bus.end_streams()
    stream = sse_stream(bus, bus.subscribe(), 0, _never_disconnected)
    assert len(await asyncio.wait_for(_collect(stream), 1.0)) == 1


async def _collect(stream) -> list[str]:
    return [frame async for frame in stream]
