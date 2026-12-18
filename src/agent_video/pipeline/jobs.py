"""APScheduler 定时任务（中间件）：每日备份、过期清理、失联心跳清理。

由 FastAPI lifespan 在 `serve` 启动时拉起（settings.scheduler.enabled），容器/单机通用。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from ..ops import backup_project

logger = logging.getLogger("agent_video.jobs")


def _utc_cutoff(**delta) -> str:
    return (datetime.now(timezone.utc) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


def prune_runtime(ctx) -> dict:
    """清理过期 agent_events、残留 .tmp（>1h）、失联 worker 心跳。"""
    s = ctx.settings
    cutoff = _utc_cutoff(days=max(1, int(s.events.retain_days)))
    deleted_events = ctx.db.execute("DELETE FROM agent_events WHERE created_at < ?", (cutoff,)).rowcount
    removed_tmp = 0
    skip = {".git", "node_modules", "web", ".venv", ".pytest_cache"}
    for p in ctx.root.rglob("*.tmp"):
        if any(part in skip for part in p.relative_to(ctx.root).parts):
            continue
        try:
            if time.time() - p.stat().st_mtime > 3600:
                p.unlink()
                removed_tmp += 1
        except OSError:
            continue
    hb_cutoff = _utc_cutoff(seconds=max(30, int(s.scheduler.stale_heartbeat_sec)))
    removed_hb = ctx.db.execute("DELETE FROM worker_heartbeats WHERE last_heartbeat < ?", (hb_cutoff,)).rowcount
    result = {
        "events_deleted": int(deleted_events or 0),
        "tmp_removed": removed_tmp,
        "heartbeats_removed": int(removed_hb or 0),
    }
    try:
        ctx.events.publish("scheduler.prune", result)
    except Exception:
        pass
    logger.info("prune_runtime: %s", result)
    return result


def run_daily_backup(ctx) -> str:
    path = backup_project(ctx)
    try:
        ctx.events.publish("scheduler.backup", {"path": str(path)})
    except Exception:
        pass
    logger.info("daily backup: %s", path)
    return str(path)


def _run_safely(ctx, name: str, fn):
    try:
        return fn()
    except Exception as exc:
        logger.exception("scheduler job %s failed: %s", name, exc)
        try:
            ctx.events.publish("scheduler.error", {"job": name, "error": str(exc)[:300]})
        except Exception:
            pass
        return None


def _parse_hhmm(value: str) -> tuple[int, int]:
    try:
        hh, mm = str(value).split(":")
        return max(0, min(23, int(hh))), max(0, min(59, int(mm)))
    except Exception:
        return 3, 30


def create_scheduler(ctx) -> AsyncIOScheduler:
    cfg = ctx.settings.scheduler
    scheduler = AsyncIOScheduler()  # 默认使用本机时区
    hh, mm = _parse_hhmm(cfg.backup_time)
    scheduler.add_job(
        _run_safely,
        CronTrigger(hour=hh, minute=mm),
        args=(ctx, "daily_backup", lambda: run_daily_backup(ctx)),
        id="daily_backup",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )
    scheduler.add_job(
        _run_safely,
        IntervalTrigger(minutes=max(5, int(cfg.prune_interval_minutes))),
        args=(ctx, "prune_runtime", lambda: prune_runtime(ctx)),
        id="prune_runtime",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    return scheduler
