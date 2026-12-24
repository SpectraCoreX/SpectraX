"""Event log + live fan-out (PLAN §3.1): the ``events`` table, ``EventBus``, SSE framing.

``publish`` runs on detector/recorder threads: it inserts the row (the DB assigns the
monotonic id), then hands the envelope to each subscriber's event loop with
``call_soon_threadsafe``. It never blocks on a subscriber; one whose queue is full is
dropped and gets a ``None`` sentinel so its SSE stream ends and the client reconnects
with ``Last-Event-ID``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Awaitable, Callable, Literal, Optional

logger = logging.getLogger("spectrax.events")

EventType = Literal[
    "detection.started",
    "detection.updated",
    "recording.completed",
    "stream.online",
    "stream.offline",
]

ENVELOPE_VERSION = 1
DETECTION_UPDATE_SECONDS = 5.0  # min gap between detection.* events per stream
KEEPALIVE_SECONDS = 15.0
REPLAY_PAGE = 500

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    v INTEGER NOT NULL,
    type TEXT NOT NULL,
    ts TEXT NOT NULL,
    stream_id TEXT,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_stream_id ON events(stream_id);
"""


def _envelope(row: tuple) -> dict[str, Any]:
    id_, v, type_, ts, stream_id, data = row
    return {
        "v": v, "id": str(id_), "type": type_, "ts": ts,
        "stream_id": stream_id, "data": json.loads(data),
    }


class EventBus:
    """Persist events to SQLite and fan them out to asyncio subscribers."""

    def __init__(self, db_path: str, *, retention_days: int = 30, queue_size: int = 256):
        self.retention_days = retention_days
        self._queue_size = queue_size
        self._lock = threading.Lock()
        self._subs: dict[asyncio.Queue, asyncio.AbstractEventLoop] = {}
        self._ending = False
        self._detection_state: dict[str, tuple[float, float]] = {}  # last_seen, last_emit
        self._clock = time.monotonic
        # Own connection on the recordings DB; WAL lets it write alongside the recorder.
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- write side (any thread) -------------------------------------------

    def publish(self, type: EventType, stream_id: Optional[str], data: dict) -> dict[str, Any]:
        """Insert the event, then schedule delivery to every subscriber. Returns the envelope."""
        ts = datetime.now(timezone.utc).isoformat()
        payload = json.dumps(data)
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO events (v, type, ts, stream_id, data) VALUES (?, ?, ?, ?, ?)",
                (ENVELOPE_VERSION, type, ts, stream_id, payload),
            )
            self._conn.commit()
            event = _envelope((cur.lastrowid, ENVELOPE_VERSION, type, ts, stream_id, payload))
            # Scheduled under the lock so every subscriber sees ids in order.
            for queue, loop in list(self._subs.items()):
                try:
                    loop.call_soon_threadsafe(self._deliver, queue, event)
                except RuntimeError:  # loop closed without unsubscribing
                    del self._subs[queue]
        return event

    def detection(self, stream_id: str, objects: list[dict], stream_name: str) -> Optional[str]:
        """Publish ``detection.started`` / throttled ``detection.updated``; return the type sent.

        A gap longer than ``DETECTION_UPDATE_SECONDS`` without detections starts a new run.
        """
        now = self._clock()
        last_seen, last_emit = self._detection_state.get(stream_id, (float("-inf"),) * 2)
        if now - last_seen > DETECTION_UPDATE_SECONDS:
            type_: Optional[EventType] = "detection.started"
        elif now - last_emit >= DETECTION_UPDATE_SECONDS:
            type_ = "detection.updated"
        else:
            type_ = None
        self._detection_state[stream_id] = (now, now if type_ else last_emit)
        if type_:
            self.publish(type_, stream_id, {"objects": objects, "stream_name": stream_name})
        return type_

    def prune(self) -> int:
        """Delete events older than ``retention_days``; return the number removed."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=self.retention_days)).isoformat()
        with self._lock:
            removed = self._conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,)).rowcount
            self._conn.commit()
        if removed:
            logger.info("Pruned %d events older than %d days", removed, self.retention_days)
        return removed

    # --- read side ----------------------------------------------------------

    def query(
        self,
        *,
        after_id: int = 0,
        type: Optional[str] = None,
        stream_id: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Events with id > ``after_id``, oldest first."""
        sql = "SELECT id, v, type, ts, stream_id, data FROM events WHERE id > ?"
        params: list[Any] = [after_id]
        if type:
            sql += " AND type = ?"
            params.append(type)
        if stream_id:
            sql += " AND stream_id = ?"
            params.append(stream_id)
        sql += " ORDER BY id LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_envelope(r) for r in rows]

    # --- subscribers (event loop thread) ------------------------------------

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=self._queue_size)
        if self._ending:
            queue.put_nowait(None)
            return queue
        with self._lock:
            self._subs[queue] = asyncio.get_running_loop()
        return queue

    def end_streams(self) -> None:
        """End every SSE stream, open or new; clients catch up with ``Last-Event-ID``."""
        self._ending = True
        for queue in list(self._subs):
            self._end(queue)

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        with self._lock:
            self._subs.pop(queue, None)

    def _deliver(self, queue: asyncio.Queue, event: dict[str, Any]) -> None:
        if queue not in self._subs:
            return
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            logger.warning("Dropping slow event subscriber (%d events queued)", queue.qsize())
            self._end(queue)

    def _end(self, queue: asyncio.Queue) -> None:
        self.unsubscribe(queue)
        if queue.full():
            while not queue.empty():
                queue.get_nowait()
        queue.put_nowait(None)


def _sse(event: dict[str, Any]) -> str:
    return f"id: {event['id']}\nevent: {event['type']}\ndata: {json.dumps(event)}\n\n"


async def sse_stream(
    bus: EventBus,
    queue: asyncio.Queue,
    after_id: Optional[int],
    is_disconnected: Callable[[], Awaitable[bool]],
    keepalive: float = KEEPALIVE_SECONDS,
) -> AsyncIterator[str]:
    """Yield SSE frames: replay ids > ``after_id`` from the DB, then live events.

    ``queue`` must be subscribed *before* this runs so nothing published during replay
    is missed; live events already replayed are skipped by id. Always unsubscribes.
    """
    try:
        last = after_id
        while last is not None:
            rows = bus.query(after_id=last, limit=REPLAY_PAGE)
            for event in rows:
                last = int(event["id"])
                yield _sse(event)
            if len(rows) < REPLAY_PAGE:
                break
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), keepalive)
            except asyncio.TimeoutError:
                if await is_disconnected():
                    return
                yield ": keepalive\n\n"
                continue
            if event is None:  # dropped as a slow consumer, or shutting down
                return
            if last is not None and int(event["id"]) <= last:
                continue
            last = int(event["id"])
            yield _sse(event)
    finally:
        bus.unsubscribe(queue)
