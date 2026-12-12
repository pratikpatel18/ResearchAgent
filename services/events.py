"""EventBus: every event is persisted to run_events (per-run seq = the SSE id) and subscribers are woken.
Subscribers always read from the database, so replay, ordering and Last-Event-ID survive a restart."""
import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import text

from services import trace_service as ts

FINAL = "run_finished"


class EventBus:
    def __init__(self, sessionmaker: Any):
        self._sm = sessionmaker
        self._subs: dict[uuid.UUID, set[asyncio.Queue[None]]] = {}

    async def publish(self, run_id: uuid.UUID, event: str, data: dict[str, Any]) -> int:
        async with self._sm() as s:
            seq = await ts.insert_event(s, run_id, event, data)
        for q in list(self._subs.get(run_id, ())):
            q.put_nowait(None)
        return seq

    async def subscribe(self, run_id: uuid.UUID, after_seq: int = 0) -> AsyncIterator[tuple[int, str, dict[str, Any]]]:
        """Replay everything after `after_seq`, then live events, ending after `run_finished`."""
        q: asyncio.Queue[None] = asyncio.Queue()
        self._subs.setdefault(run_id, set()).add(q)  # registered before the first read, so nothing is missed
        last = after_seq
        try:
            while True:
                async with self._sm() as s:
                    rows = (await s.execute(text("SELECT seq, event, data FROM run_events WHERE run_id = :r AND seq > :a "
                                                 "ORDER BY seq"), {"r": run_id, "a": last})).all()
                for seq, event, data in rows:
                    last = seq
                    yield seq, event, data
                    if event == FINAL:
                        return
                if not rows:
                    await q.get()
                while not q.empty():
                    q.get_nowait()
        finally:
            self._subs[run_id].discard(q)
            if not self._subs[run_id]:
                del self._subs[run_id]
