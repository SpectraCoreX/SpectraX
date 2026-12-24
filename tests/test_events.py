"""EventBus: persisted event log, thread-safe fan-out, throttling, retention.

Slim CI env: no cv2/torch. Async tests drive real ``asyncio.Queue`` subscribers.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest

from spectrax.events import EventBus

pytestmark = pytest.mark.unit


@pytest.fixture
def bus(test_db_path):
    b = EventBus(test_db_path)
    yield b
    b.close()


def test_publish_persists_row_and_returns_envelope(bus, test_db_path):
    event = bus.publish("stream.online", "cam1", {"name": "cam1"})
    assert event["v"] == 1 and event["type"] == "stream.online"
    assert event["stream_id"] == "cam1" and event["data"] == {"name": "cam1"}
    assert isinstance(event["id"], str)
    with sqlite3.connect(test_db_path) as conn:
        row = conn.execute("SELECT id, v, type, stream_id, data FROM events").fetchone()
    assert row == (int(event["id"]), 1, "stream.online", "cam1", '{"name": "cam1"}')


def test_ids_are_monotonic_and_query_filters(bus):
    ids = [
        int(bus.publish(t, s, {})["id"])
        for t, s in [("stream.online", "a"), ("stream.online", "b"), ("stream.offline", "a")]
    ]
    assert ids == sorted(ids) and len(set(ids)) == 3
    assert [e["id"] for e in bus.query(after_id=ids[0])] == [str(i) for i in ids[1:]]
    assert [e["stream_id"] for e in bus.query(type="stream.online")] == ["a", "b"]
    assert [e["type"] for e in bus.query(stream_id="a")] == ["stream.online", "stream.offline"]
    assert len(bus.query(limit=1)) == 1


def test_db_uses_wal(bus, test_db_path):
    with sqlite3.connect(test_db_path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


@pytest.mark.asyncio
async def test_publish_from_thread_reaches_subscriber(bus):
    queue = bus.subscribe()
    thread = threading.Thread(target=bus.publish, args=("stream.offline", "cam1", {}))
    thread.start()
    event = await asyncio.wait_for(queue.get(), 1.0)
    thread.join()
    assert event["type"] == "stream.offline"
    assert bus.query()[0] == event


@pytest.mark.asyncio
async def test_slow_subscriber_is_dropped_without_blocking(test_db_path):
    bus = EventBus(test_db_path, queue_size=2)
    slow, fast = bus.subscribe(), bus.subscribe()
    for _ in range(3):
        bus.publish("stream.online", "cam1", {})
        await asyncio.sleep(0)  # let call_soon_threadsafe deliveries run
        await fast.get()
    assert slow.get_nowait() is None  # buffered events dropped, end-of-stream sentinel
    bus.publish("stream.online", "cam1", {})
    assert (await asyncio.wait_for(fast.get(), 1.0))["type"] == "stream.online"
    assert slow.empty()
    bus.close()


def test_detection_throttle(bus):
    clock = iter([0.0, 1.0, 5.5, 6.0, 30.0])
    bus._clock = lambda: next(clock)
    types = [bus.detection("cam1", [{"class": "person"}], "Cam One") for _ in range(5)]
    assert types == [
        "detection.started",  # t=0 first sighting
        None,  # t=1 throttled
        "detection.updated",  # t=5.5 >= interval since last emit
        None,  # t=6 throttled
        "detection.started",  # t=30 gap > interval: a new detection run
    ]
    assert [e["type"] for e in bus.query()] == [t for t in types if t]


def test_prune_deletes_rows_older_than_retention(test_db_path):
    bus = EventBus(test_db_path, retention_days=30)
    bus.publish("stream.online", "cam1", {})
    old = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
    bus._conn.execute(
        "INSERT INTO events (v, type, ts, stream_id, data)"
        " VALUES (1, 'stream.offline', ?, 'cam1', '{}')",
        (old,),
    )
    bus._conn.commit()
    assert bus.prune() == 1
    assert [e["type"] for e in bus.query()] == ["stream.online"]
    bus.close()


def test_retention_setting_defaults_to_30_days():
    from spectrax.config import SpectraXSettings

    assert SpectraXSettings().events.retention_days == 30
    assert SpectraXSettings(events={"retention_days": 7}).events.retention_days == 7


def test_events_table_shares_recordings_db(test_db_path):
    """The bus adds its table to an existing DB without touching other tables."""
    with sqlite3.connect(test_db_path) as conn:
        conn.execute("CREATE TABLE recordings (id INTEGER PRIMARY KEY)")
    bus = EventBus(test_db_path)
    bus.close()
    bus = EventBus(test_db_path)  # idempotent re-open
    with sqlite3.connect(test_db_path) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"recordings", "events"} <= tables
    bus.close()
