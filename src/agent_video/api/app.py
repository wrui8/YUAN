from __future__ import annotations

import asyncio
import json
import logging
import os
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..config import validate_settings
from ..models.scene import Scene
from ..ops import backup_project, run_doctor
from ..pipeline.app_context import AppContext
from ..pipeline.orchestrator import Supervisor
from ..util import now_iso


class CreateEpisodeBody(BaseModel):
    task_id: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    chapter_text: str | None = None
    budget_limit: float | None = Field(default=None, gt=0)


class BudgetParamsBody(BaseModel):
    budget_per_episode: float | None = Field(default=None, gt=0)
    budget_per_project: float | None = Field(default=None, gt=0)
    budget_warn_ratio: float | None = Field(default=None, ge=0, le=1)
    budget_reserve_ratio: float | None = Field(default=None, ge=1, le=3)
    budget_pause_on_exceed: bool | None = None


class SceneEditBody(BaseModel):
    scene: dict[str, Any]


class RerunBody(BaseModel):
    stages: list[str] | None = None
    provider: str | None = None


class DecideBody(BaseModel):
    decision: str
    note: str = ""


class RunBody(BaseModel):
    stages: list[str] | None = None


class ChapterCreateBody(BaseModel):
    chapter_id: str | None = None
    title: str = ""
    summary: str = ""
    text: str | None = None
    generate: bool = True
    chapter_no: int | None = None


class ChapterUpdateBody(BaseModel):
    title: str | None = None
    summary: str | None = None
    text: str | None = None
    status: str | None = None


class BibleDraftBody(BaseModel):
    premise: str = Field(min_length=1)


class StoryboardBody(BaseModel):
    chapter_ids: list[str] | None = None
    episode_id: str | None = None
    summary: str = ""
    part_no: int = 1
    range_start: int | None = None
    range_end: int | None = None
    budget_limit: float | None = None


class PolishBody(BaseModel):
    instruction: str = Field(min_length=1)
    selection: str | None = None


class BatchBody(BaseModel):
    kind: str = "chapters"  # chapters=批量生成正文（按章）/ storyboard=批量生成分镜（按集）
    chapter_nos: list[int] | None = None


class ParseOutlineBody(BaseModel):
    text: str | None = None


def _sse_progress(event: dict[str, Any]) -> str:
    if "payload_json" in event:  # 来自 DB 补发
        etype = event.get("event_type", "message")
        data = event.get("payload_json") or "{}"
        event_id = event.get("id")
    else:  # 来自 EventBus 实时
        etype = event.get("event_type", "message")
        data = json.dumps(event.get("payload") or {}, ensure_ascii=False)
        event_id = event.get("id")
    return f"id: {event_id}\nevent: {etype}\ndata: {data}\n\n"


def _redact_secrets(obj: Any) -> Any:
    """递归脱敏 api_key 以及形如 sk- 的密钥字符串（避免 /api/settings 回显）。"""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k == "api_key" or (isinstance(v, str) and v.startswith("sk-")):
                out[k] = "***" if v else ""
            else:
                out[k] = _redact_secrets(v)
        return out
    if isinstance(obj, list):
        return [_redact_secrets(x) for x in obj]
    return obj


logger = logging.getLogger("agent_video.api")


def create_app(ctx: AppContext) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        scheduler = None
        if ctx.settings.scheduler.enabled:
            try:
                from ..pipeline.jobs import create_scheduler

                scheduler = create_scheduler(ctx)
                scheduler.start()
                logger.info("APScheduler started (jobs=%s)", [j.id for j in scheduler.get_jobs()])
            except Exception:  # 调度器起不来不影响主服务
                logger.exception("APScheduler 启动失败")
        try:
            yield
        finally:
            if scheduler is not None:
                try:
                    scheduler.shutdown(wait=False)
                except Exception:
                    pass

    app = FastAPI(title="YUAN作", version="2.0.0", lifespan=lifespan)
    supervisor = Supervisor(ctx)
    app.state.ctx = ctx
    app.state.supervisor = supervisor

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "ffmpeg": ctx.runner.available}

    @app.get("/api/overview")
    async def overview() -> dict[str, Any]:
        tasks = ctx.repo.list_tasks()
        active = [t for t in tasks if t["status"] not in ("DONE", "FAILED")]
        pending = ctx.repo.list_approvals(status="PENDING")
        agg = ctx.repo.db.query_one(
            "SELECT COALESCE(SUM(cost_est),0) AS cost, COUNT(*) AS calls FROM api_calls"
        ) or {"cost": 0, "calls": 0}
        return {
            "tasks_total": len(tasks),
            "active": len(active),
            "pending_approvals": len(pending),
            "total_cost": agg["cost"],
            "api_calls": agg["calls"],
            "tasks": tasks[:20],
        }

    @app.get("/api/episodes")
    async def list_episodes() -> list[dict[str, Any]]:
        return ctx.repo.list_tasks()

    @app.post("/api/episodes")
    async def create_episode(body: CreateEpisodeBody) -> dict[str, Any]:
        try:
            return await supervisor.create_episode(
                body.task_id, body.summary, chapter_text=body.chapter_text, budget_limit=body.budget_limit
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    def _budget_view() -> dict[str, Any]:
        s = ctx.settings
        spent = ctx.repo.project_cost(s.project_name)
        tasks = ctx.repo.list_tasks()
        return {
            "budget_per_episode": s.budget_per_episode,
            "budget_per_project": s.budget_per_project,
            "budget_warn_ratio": s.budget_warn_ratio,
            "budget_reserve_ratio": s.budget_reserve_ratio,
            "budget_pause_on_exceed": s.budget_pause_on_exceed,
            "budget_unit": s.budget_unit,
            "project_name": s.project_name,
            "project_spent": spent,
            "project_remaining": max(0.0, s.budget_per_project - spent),
            "tasks": [
                {
                    "id": t["id"],
                    "status": t["status"],
                    "cost_actual": t["cost_actual"],
                    "budget_limit": t["budget_limit"],
                }
                for t in tasks[:50]
            ],
        }

    @app.get("/api/budget")
    async def get_budget() -> dict[str, Any]:
        return _budget_view()

    @app.put("/api/budget")
    async def update_budget(body: BudgetParamsBody) -> dict[str, Any]:
        s = ctx.settings
        for field in (
            "budget_per_episode",
            "budget_per_project",
            "budget_warn_ratio",
            "budget_reserve_ratio",
            "budget_pause_on_exceed",
        ):
            val = getattr(body, field)
            if val is not None:
                setattr(s, field, val)
        try:
            from ..util import atomic_write_text

            atomic_write_text(ctx.paths.config_path, s.model_dump_json(indent=2))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"写入 config.json 失败: {exc}")
        ctx.events.publish("budget.updated", {
            "budget_per_episode": s.budget_per_episode,
            "budget_per_project": s.budget_per_project,
            "budget_warn_ratio": s.budget_warn_ratio,
            "budget_reserve_ratio": s.budget_reserve_ratio,
            "budget_pause_on_exceed": s.budget_pause_on_exceed,
        })
        return _budget_view()

    @app.get("/api/episodes/{task_id}")
    async def get_episode(task_id: str) -> dict[str, Any]:
        try:
            data = supervisor.status(task_id)
        except Exception as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        data["approvals"] = ctx.repo.list_approvals(task_id=task_id)
        data["approvals"] = [
            {**a, "options": json.loads(a.get("options_json") or "[]")} for a in data["approvals"]
        ]
        data["chapters"] = [
            {k: v for k, v in c.items() if k != "text"} for c in ctx.repo.list_episode_chapters(task_id)
        ]
        return data

    @app.post("/api/episodes/{task_id}/approve")
    async def approve_episode(task_id: str) -> dict[str, Any]:
        try:
            return supervisor.approve(task_id)
        except Exception as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/episodes/{task_id}/run")
    async def run_episode(task_id: str, body: RunBody | None = None) -> dict[str, Any]:
        try:
            return await supervisor.run_episode(task_id, stages=body.stages if body else None)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # ------------------------------------------------------- 框架（项目圣经）API
    @app.get("/api/bible")
    async def get_bible() -> dict[str, Any]:
        from ..storage.bible import load_bible

        return load_bible(ctx.paths).model_dump(mode="json")

    @app.put("/api/bible")
    async def put_bible(body: dict[str, Any]) -> dict[str, Any]:
        from ..storage.bible import ProjectBible, save_bible

        try:
            saved = save_bible(ctx.paths, ProjectBible.model_validate(body))
            ctx.events.publish("bible.saved", {"characters": [c.name for c in saved.characters]})
            return saved.model_dump(mode="json")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/bible/draft")
    async def draft_bible(body: BibleDraftBody) -> dict[str, Any]:
        try:
            return await supervisor.draft_bible(body.premise)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/bible/parse-outline")
    async def parse_outline(body: ParseOutlineBody | None = None) -> dict[str, Any]:
        """把「第N章《标题》正文…」（兼容第N集）文本拆成多章分章大纲（不落库，由前端确认后保存）。"""
        from ..storage.bible import load_bible, parse_outline_chapters

        text = body.text if body is not None and body.text is not None else load_bible(ctx.paths).outline.overall
        chapters = parse_outline_chapters(text or "")
        return {"chapters": [c.model_dump(mode="json") for c in chapters], "count": len(chapters)}

    # ------------------------------------------------------- 文模块：章节 API
    @app.get("/api/chapters")
    async def list_chapters() -> list[dict[str, Any]]:
        rows = ctx.repo.list_chapters(ctx.settings.project_name)
        out = []
        for r in rows:
            item = {k: v for k, v in r.items() if k != "text"}
            item["text_length"] = len(r.get("text") or "")
            item["used_in"] = [
                {"episode_id": x["episode_id"], "part_no": x["part_no"], "status": x.get("status")}
                for x in ctx.repo.list_chapter_episodes(r["id"])
            ]
            out.append(item)
        return out

    @app.post("/api/chapters")
    async def create_chapter(body: ChapterCreateBody) -> dict[str, Any]:
        try:
            return await supervisor.create_chapter(
                body.chapter_id,
                title=body.title,
                summary=body.summary,
                chapter_no=body.chapter_no,
                text=body.text,
                generate=body.generate,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/chapters/{chapter_id}")
    async def get_chapter(chapter_id: str) -> dict[str, Any]:
        ch = ctx.repo.get_chapter(chapter_id)
        if ch is None:
            raise HTTPException(status_code=404, detail="chapter not found")
        ch["used_in"] = ctx.repo.list_chapter_episodes(chapter_id)
        return ch

    @app.put("/api/chapters/{chapter_id}")
    async def update_chapter(chapter_id: str, body: ChapterUpdateBody) -> dict[str, Any]:
        try:
            return supervisor.update_chapter(chapter_id, **body.model_dump(exclude_none=True))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete("/api/chapters/{chapter_id}")
    async def delete_chapter(chapter_id: str) -> dict[str, Any]:
        try:
            return supervisor.delete_chapter(chapter_id)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/chapters/{chapter_id}/export")
    async def export_chapter(chapter_id: str) -> PlainTextResponse:
        """导出章节正文为 TXT（UTF-8）。"""
        ch = ctx.repo.get_chapter(chapter_id)
        if ch is None:
            raise HTTPException(status_code=404, detail="chapter not found")
        title = str(ch.get("title") or chapter_id)
        payload = f"{title}\n\n{ch.get('text') or ''}\n"
        fname = f"{chapter_id}_{title}.txt"
        return PlainTextResponse(
            payload,
            headers={
                "Content-Disposition": (
                    f"attachment; filename=\"{chapter_id}.txt\"; filename*=UTF-8''{quote(fname)}"
                )
            },
        )

    @app.get("/api/episodes/{task_id}/export")
    async def export_episode(task_id: str) -> FileResponse:
        """导出整集 ZIP：成片(1080p/720p) + 字幕 + 图片 + 分镜 script.json。"""
        ep_dir = ctx.paths.episode_dir(task_id)
        if not ep_dir.exists():
            raise HTTPException(status_code=404, detail="episode not found")
        out_dir = ctx.paths.episode_output_dir(task_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        zip_path = out_dir / f"{task_id}_export.zip"
        tmp = zip_path.with_name(zip_path.name + ".tmp")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
            script = ctx.paths.script_json_path(task_id)
            if script.exists():
                zf.write(script, arcname="script.json")
            for sub in ("output", "subs", "images"):
                d = ep_dir / sub
                if not d.exists():
                    continue
                for f in sorted(d.iterdir()):
                    if (
                        not f.is_file()
                        or f.name.endswith((".tmp", ".zip"))
                        or f.name == zip_path.name
                    ):
                        continue
                    zf.write(f, arcname=f"{sub}/{f.name}")
        tmp.replace(zip_path)
        return FileResponse(zip_path, filename=f"{task_id}_export.zip", media_type="application/zip")

    @app.post("/api/chapters/{chapter_id}/continue")
    async def continue_chapter(chapter_id: str) -> dict[str, Any]:
        try:
            return await supervisor.continue_chapter(chapter_id)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/chapters/{chapter_id}/storyboard")
    async def storyboard_chapter(chapter_id: str, body: StoryboardBody | None = None) -> dict[str, Any]:
        body = body or StoryboardBody()
        ids = body.chapter_ids or [chapter_id]
        if chapter_id not in ids:
            ids = [chapter_id, *ids]
        try:
            return await supervisor.storyboard_chapter(
                ids,
                body.episode_id,
                summary=body.summary,
                part_no=body.part_no,
                range_start=body.range_start,
                range_end=body.range_end,
                budget_limit=body.budget_limit,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/chapters/{chapter_id}/polish")
    async def polish_chapter(chapter_id: str, body: PolishBody) -> dict[str, Any]:
        """AI 微调润色：返回预览结果（不落库），前端确认后 PUT /api/chapters/{id} 应用。"""
        try:
            return await supervisor.polish_chapter(chapter_id, body.instruction, selection=body.selection)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # ------------------------------------------------------- 批量生成（大纲驱动）
    @app.get("/api/batch/plan")
    async def batch_plan() -> dict[str, Any]:
        _, parsed_from_overall = supervisor.outline_chapters()
        return {
            "chapters": supervisor.batch_plan(),
            "running_job": supervisor.latest_batch_job(running_only=True),
            "outline_parsed_from_overall": parsed_from_overall,
        }

    @app.get("/api/batch/latest")
    async def batch_latest(kind: str | None = None) -> dict[str, Any] | None:
        return supervisor.latest_batch_job(kind=kind)

    @app.get("/api/batch/active")
    async def batch_active() -> dict[str, Any]:
        """全局进度条用：当前正在跑的批量任务（无则 job=null）。"""
        return {"job": supervisor.latest_batch_job(running_only=True)}

    @app.post("/api/batch")
    async def start_batch(body: BatchBody) -> dict[str, Any]:
        try:
            return await supervisor.start_batch(body.kind, body.chapter_nos)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/batch/{job_id}/stop")
    async def stop_batch(job_id: str) -> dict[str, Any]:
        try:
            return supervisor.stop_batch(job_id)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/batch/{job_id}")
    async def get_batch(job_id: str) -> dict[str, Any]:
        job = supervisor.get_batch_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="批量任务不存在或已过期")
        return job

    @app.put("/api/scenes/{scene_id}")
    async def edit_scene(scene_id: str, body: SceneEditBody) -> dict[str, Any]:
        try:
            scene = Scene.model_validate(body.scene)
            changed = supervisor.edit_scene(scene_id, scene)
            return {"scene_id": scene_id, "changed": changed}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/scenes/{scene_id}/rerun")
    async def rerun_scene(scene_id: str, body: RerunBody | None = None) -> dict[str, Any]:
        try:
            if body and body.provider:
                stages_in = [s.upper() for s in (body.stages or ["IMAGE"])]
                target = next((s for s in stages_in if s in ("TTS", "IMAGE")), None)
                if target is None:
                    raise HTTPException(status_code=400, detail="provider 仅支持 TTS / IMAGE 阶段")
                return await supervisor.rerun_scene_with_provider(scene_id, target, body.provider)
            stages = supervisor.rerun_scene(scene_id, body.stages if body else None)
            return {"scene_id": scene_id, "stages": stages}
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/approvals")
    async def list_approvals(status: str | None = None) -> list[dict[str, Any]]:
        rows = ctx.repo.list_approvals(status=status)
        return [{**a, "options": json.loads(a.get("options_json") or "[]")} for a in rows]

    @app.post("/api/approvals/{approval_id}/decide")
    async def decide_approval(approval_id: str, body: DecideBody) -> dict[str, Any]:
        if ctx.repo.get_approval(approval_id) is None:
            raise HTTPException(status_code=404, detail="approval not found")
        ctx.repo.decide_approval(approval_id, body.decision, body.note)
        return {"ok": True}

    @app.get("/api/runs")
    async def list_runs(task_id: str | None = None) -> list[dict[str, Any]]:
        return ctx.repo.list_runs(task_id)

    @app.get("/api/runs/{run_id}")
    async def get_run(run_id: str) -> dict[str, Any]:
        run = ctx.repo.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        return {"run": run, "steps": ctx.repo.list_steps(run_id)}

    @app.get("/api/costs")
    async def costs(group_by: str = "stage", since: str | None = None) -> dict[str, Any]:
        rows = ctx.repo.cost_summary(group_by=group_by, since=since)
        total = sum(float(r.get("cost") or 0) for r in rows)
        return {"group_by": group_by, "total": total, "rows": rows}

    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        data = _redact_secrets(ctx.settings.model_dump(mode="json"))
        env: dict[str, bool] = {}
        text_cfg = ctx.settings.providers.text
        if text_cfg.api_key_env:
            env[text_cfg.api_key_env] = bool(os.environ.get(text_cfg.api_key_env)) or bool(
                getattr(text_cfg, "api_key", "")
            )
        for cfg in (ctx.settings.providers.image, ctx.settings.providers.video, ctx.settings.providers.tts):
            for item in cfg.items():
                extra = getattr(item, "model_extra", None) or {}
                if item.api_key_env:
                    env[item.api_key_env] = (
                        env.get(item.api_key_env, False)
                        or bool(os.environ.get(item.api_key_env))
                        or bool(item.api_key)
                    )
                app_id_env = extra.get("app_id_env")
                if app_id_env:
                    env[app_id_env] = env.get(app_id_env, False) or bool(os.environ.get(app_id_env)) or bool(item.app_id)
        return {
            "settings": data,
            "env_configured": env,
            "problems": validate_settings(ctx.settings),
        }

    @app.get("/api/doctor")
    async def doctor() -> list[dict[str, Any]]:
        return run_doctor(ctx)

    @app.post("/api/backup")
    async def backup() -> dict[str, Any]:
        path = backup_project(ctx)
        return {"backup": str(path)}

    @app.get("/api/events")
    async def events(
        request: Request,
        last_event_id: int = Header(default=0, alias="Last-Event-ID"),
    ) -> StreamingResponse:
        async def gen():
            cursor = int(last_event_id or 0)
            async with ctx.events.subscribe() as q:
                for ev in ctx.events.events_after(cursor):
                    cursor = int(ev["id"])
                    yield _sse_progress(ev)
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    if int(ev.get("id", 0)) <= cursor:
                        continue
                    cursor = int(ev["id"])
                    yield _sse_progress(ev)

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/media/{rel_path:path}")
    async def media(rel_path: str) -> FileResponse:
        root = ctx.root.resolve()
        target = (root / rel_path).resolve()
        if not target.is_relative_to(root) or not target.exists() or not target.is_file():
            raise HTTPException(status_code=404, detail="not found")
        return FileResponse(
            target,
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    web_candidates = []
    env_web = os.environ.get("AV_WEB_DIST")
    if env_web:
        web_candidates.append(Path(env_web))
    web_candidates.extend(
        [
            ctx.root / "web" / "dist",
            Path.cwd() / "web" / "dist",  # Docker 镜像 WORKDIR /app 下的构建产物
            Path(__file__).resolve().parents[3] / "web" / "dist",  # 源码仓库根目录运行
        ]
    )
    for web_dist in web_candidates:
        if web_dist.exists() and (web_dist / "index.html").exists():
            app.mount("/", StaticFiles(directory=str(web_dist), html=True), name="web")
            break

    return app


__all__ = ["create_app", "Supervisor", "now_iso"]
