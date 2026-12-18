from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

from ..config import Settings
from ..db.repo import Repo
from ..errors import BudgetExceeded
from ..events.bus import EventBus


async def run_stage_scenes(
    *,
    task_id: str,
    stage: str,
    scene_ids: list[str],
    worker: Callable[[str], Awaitable[Any]],
    repo: Repo,
    settings: Settings,
    concurrency: int = 4,
    events: EventBus | None = None,
) -> dict[str, int]:
    """阶段 worker 池：信号量限流并发 + 原子领取 + 失败记录（重试计数）。"""
    sem = asyncio.Semaphore(max(1, int(concurrency)))
    results = {"done": 0, "failed": 0, "manual": 0}

    async def one(scene_id: str) -> None:
        async with sem:
            if not repo.claim_scene_stage(scene_id, stage):
                return
            if events is not None:
                events.publish("scene.status", {"stage": stage, "status": "RUNNING"}, task_id=task_id, scene_id=scene_id)
            try:
                await worker(scene_id)
            except BudgetExceeded:
                raise
            except Exception as exc:
                status = repo.record_stage_failure(scene_id, stage, str(exc), settings.max_retry)
                results["failed"] += 1
                if status == "FAILED_MANUAL":
                    results["manual"] += 1
                if events is not None:
                    events.publish(
                        "scene.status",
                        {"stage": stage, "status": status, "error": str(exc)[:300]},
                        task_id=task_id,
                        scene_id=scene_id,
                    )
                return
            repo.mark_stage_done(scene_id, stage)
            results["done"] += 1
            if events is not None:
                events.publish("scene.status", {"stage": stage, "status": "DONE"}, task_id=task_id, scene_id=scene_id)

    outcomes = await asyncio.gather(*(one(sid) for sid in scene_ids), return_exceptions=True)
    for o in outcomes:
        if isinstance(o, BudgetExceeded):
            raise o
        if isinstance(o, Exception):
            raise o
    return results
