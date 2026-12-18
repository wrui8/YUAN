from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from ..db.repo import Repo


class EventBus:
    """进程内事件总线 + agent_events 持久化（SSE 断线可按 Last-Event-ID 补发）。"""

    def __init__(self, repo: Repo):
        self.repo = repo
        self._subs: set[asyncio.Queue] = set()

    def publish(
        self,
        event_type: str,
        payload: dict[str, Any] | None = None,
        *,
        task_id: str | None = None,
        scene_id: str | None = None,
        run_id: str | None = None,
    ) -> int:
        event_id = self.repo.add_event(event_type, payload or {}, task_id=task_id, scene_id=scene_id, run_id=run_id)
        event = {
            "id": event_id,
            "event_type": event_type,
            "payload": payload or {},
            "task_id": task_id,
            "scene_id": scene_id,
            "run_id": run_id,
        }
        for q in list(self._subs):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:  # pragma: no cover
                pass
        return event_id

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue]:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._subs.add(q)
        try:
            yield q
        finally:
            self._subs.discard(q)

    def events_after(self, last_id: int = 0, task_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        return self.repo.list_events_after(last_id=last_id, task_id=task_id, limit=limit)
