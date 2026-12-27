from __future__ import annotations

import asyncio
import json
import logging
import shutil
from typing import Any
from uuid import uuid4

from ..agents.memory import ContextBuilder
from ..config import Settings
from ..db.repo import Repo
from ..errors import BudgetExceeded, ContentValidationError, PermanentError
from ..events.bus import EventBus
from ..llm.text_engine import extract_chapter_memory, generate_chapter, polish_text
from ..models.enums import STAGE_DONE_STATUS
from ..models.scene import Scene, normalize_scenes
from ..providers.base import ENGINE_LABELS
from ..util import atomic_write_text, now_iso
from .app_context import AppContext
from .scheduler import run_stage_scenes
from .stages import compose_episode, process_scene_image, process_scene_tts, process_scene_video

logger = logging.getLogger("agent_video.pipeline.orchestrator")

_STAGE_KINDS: dict[str, list[str]] = {
    "TTS": ["tts_line", "tts"],
    "IMAGE": ["image"],
    "VIDEO": ["video"],
    "COMPOSE": [],
}


class Supervisor:
    """编排器：任务级流程推进 + 审核门 + 阶段 worker 池 + 合成 + 级联失效。"""

    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self._batch_jobs: dict[str, dict[str, Any]] = {}
        self._batch_task: asyncio.Task | None = None

    @property
    def repo(self) -> Repo:
        return self.ctx.repo

    @property
    def settings(self) -> Settings:
        return self.ctx.settings

    @property
    def events(self) -> EventBus:
        return self.ctx.events

    # ------------------------------------------------------------ text helpers
    async def _ensure_anchors(self) -> None:
        """P5：为缺英文外貌/服饰锚点的角色自动补全（失败不阻断）。"""
        try:
            from ..agents.bible_draft import ensure_character_anchors

            await ensure_character_anchors(self.ctx.llm, self.ctx.paths)
        except Exception as exc:
            logger.warning("角色英文锚点补全失败（忽略）: %s", exc)

    async def _generate_scenes(
        self, *, task_id: str, episode_id: str, chapter_text: str, context: str
    ) -> tuple[list[Scene], dict[str, Any]]:
        """P3/P4：分镜走 TextGraph（生成 → Critic 审校 → 带问题返工 → 超限接受）。"""
        from langgraph.checkpoint.memory import MemorySaver

        from ..agents.graph.text_graph import run_text_graph

        res = await run_text_graph(
            self.ctx,
            episode_id=episode_id,
            chapter_text=chapter_text,
            context=context,
            max_attempts=2,
            task_id=task_id,
            checkpointer=MemorySaver(),
        )
        critic = res.get("critic") or {}
        self.events.publish(
            "storyboard.critic",
            {
                "verdict": critic.get("verdict", ""),
                "issues": len(critic.get("issues") or []),
                "attempts": int(res.get("attempt") or 0),
                "status": res.get("status", ""),
            },
            task_id=task_id,
        )
        raw = res.get("scenes") or []
        if not raw:
            raise ContentValidationError(f"分镜生成失败: {res.get('error') or res.get('status')}")
        scenes = normalize_scenes([Scene.model_validate(x) for x in raw], episode_id)
        return scenes, critic

    async def _extract_memory(self, chapter_id: str, text: str, context: str) -> None:
        """P6：章节生成后自动抽取 canon 事实/伏笔/摘要写入记忆库（失败不阻断）。"""
        if not (text or "").strip():
            return
        try:
            data = await extract_chapter_memory(
                self.ctx.llm, task_id=chapter_id, chapter_text=text, context=context
            )
        except Exception as exc:
            logger.warning("章节记忆抽取失败（不阻断）: %s", exc)
            return
        summary = (data.get("summary") or "").strip()
        if summary:
            try:
                self.repo.upsert_episode_summary(chapter_id, summary[:1000])
            except Exception:
                pass
        for fact in data.get("facts") or []:
            try:
                self.repo.add_canon_fact(
                    self.settings.project_name,
                    fact["subject"],
                    fact["predicate"],
                    fact["value"],
                    source_scene=chapter_id,
                )
            except Exception:
                continue
        for kw in data.get("resolved_foreshadow") or []:
            try:
                self.repo.resolve_foreshadow(self.settings.project_name, kw)
            except Exception:
                continue

    # --------------------------------------------------------- 章节生成 / 润色 / 批量
    async def generate_chapter_text(self, chapter_id: str) -> dict[str, Any]:
        """为已建章（可为空正文）生成正文：带设定锁/前情 + Critic 审校 + 记忆抽取。"""
        repo = self.repo
        row = repo.get_chapter(chapter_id)
        if row is None:
            raise PermanentError(f"章节不存在: {chapter_id}")
        summary = row.get("summary") or row.get("title") or chapter_id
        context = ContextBuilder(repo, self.settings, self.ctx.paths).project_context(
            lore_query=summary, chapter_id=chapter_id
        )
        text = await generate_chapter(
            self.ctx.llm, task_id=chapter_id, episode_id=chapter_id, summary=summary, context=context
        )
        updated = repo.update_chapter(chapter_id, text=text, status="DRAFT")
        await self._extract_memory(chapter_id, text, context)
        self.events.publish("chapter.updated", {"chapter_id": chapter_id})
        return updated or row

    async def polish_chapter(
        self, chapter_id: str, instruction: str, selection: str | None = None
    ) -> dict[str, Any]:
        """AI 微调润色：只返回预览结果（不落库），由前端确认后 PUT 应用到章节。"""
        repo = self.repo
        row = repo.get_chapter(chapter_id)
        if row is None:
            raise PermanentError(f"章节不存在: {chapter_id}")
        ins = (instruction or "").strip()
        if not ins:
            raise PermanentError("请填写修改要求（例如：更贴合角色口癖 / 精简到 1800 字）")
        full_text = row.get("text") or ""
        if not full_text.strip():
            raise PermanentError("本章还没有正文，无法润色")
        sel = selection or ""
        scope = "selection" if sel.strip() else "chapter"
        source = sel if scope == "selection" else full_text
        if scope == "selection" and source not in full_text:
            raise PermanentError("选中的文字与当前正文不一致，请重新选择后再试")
        context = ContextBuilder(repo, self.settings, self.ctx.paths).project_context(
            lore_query=row.get("summary") or "", chapter_id=chapter_id
        )
        result = await polish_text(
            self.ctx.llm,
            task_id=chapter_id,
            instruction=ins,
            text=source,
            context=context,
            summary=row.get("summary") or "",
        )
        return {
            "chapter_id": chapter_id,
            "scope": scope,
            "instruction": ins,
            "original": source,
            "text": result["text"],
            "notes": result.get("notes", ""),
        }

    # ---------------------------------------------------------------- batch jobs
    def outline_chapters(self) -> tuple[list[Any], bool]:
        """返回 (有效分章大纲列表, 是否由总大纲文本自动解析而来)。

        分章大纲列表为空/全是空白占位时，自动尝试从「总大纲」里按
        「第N章《标题》正文…」（也兼容「第N集」写法）格式拆分出多章。
        """
        from ..storage.bible import load_bible, parse_outline_chapters, usable_outline_chapters

        bible = load_bible(self.ctx.paths)
        chapters = usable_outline_chapters(bible)
        if chapters:
            return chapters, False
        parsed = parse_outline_chapters(bible.outline.overall)
        return parsed, bool(parsed)

    def batch_plan(self) -> list[dict[str, Any]]:
        """按框架分章大纲列出每章的建章/正文/分镜状态（供批量面板使用）。"""
        outline_chs, _ = self.outline_chapters()
        chapters = self.repo.list_chapters(self.settings.project_name)
        by_no: dict[int, dict[str, Any]] = {}
        by_title: dict[str, dict[str, Any]] = {}
        for c in chapters:
            try:
                by_no[int(c.get("chapter_no") or 0)] = c
            except Exception:
                pass
            title_key = str(c.get("title") or "").strip()
            if title_key:
                by_title.setdefault(title_key, c)
        tasks = {t["id"]: t for t in self.repo.list_tasks()}
        plan: list[dict[str, Any]] = []
        for oc in sorted(outline_chs, key=lambda c: int(c.chapter_no)):
            ch_no = int(oc.chapter_no)
            ep_id = f"ep{ch_no:02d}"  # 默认第 N 章 ≈ 第 N 集（分镜/成片维度）
            title_key = (oc.title or "").strip()
            ch = by_no.get(ch_no) or (by_title.get(title_key) if title_key else None)
            text = str(ch.get("text") or "").strip() if ch else ""
            task = tasks.get(ep_id)
            plan.append(
                {
                    "chapter_no": ch_no,
                    "episode_id": ep_id,
                    "title": title_key,
                    "summary": oc.summary or "",
                    "chapter_id": ch["id"] if ch else None,
                    "chapter_title": (ch.get("title") or "") if ch else "",
                    "has_text": bool(text),
                    "text_length": len(text),
                    "episode_status": (task.get("status") or "") if task else "",
                    "has_scenes": bool(task and self.repo.list_scenes(ep_id)),
                }
            )
        return plan

    def get_batch_job(self, job_id: str) -> dict[str, Any] | None:
        job = self._batch_jobs.get(job_id)
        return json.loads(json.dumps(job, ensure_ascii=False)) if job else None

    def latest_batch_job(
        self, kind: str | None = None, running_only: bool = False
    ) -> dict[str, Any] | None:
        jobs = list(self._batch_jobs.values())
        if kind:
            jobs = [j for j in jobs if j.get("kind") == kind]
        if running_only:
            jobs = [j for j in jobs if j.get("status") == "running"]
        if not jobs:
            return None
        return json.loads(json.dumps(jobs[-1], ensure_ascii=False))

    def _publish_batch(self, job: dict[str, Any], event: str = "batch.progress") -> None:
        self.events.publish(
            event,
            {
                "job_id": job["job_id"],
                "kind": job["kind"],
                "status": job["status"],
                "total": job["total"],
                "done": job["done"],
                "failed": job["failed"],
                "skipped": job["skipped"],
                "current_no": job.get("current_no"),
            },
        )

    async def start_batch(self, kind: str, chapter_nos: list[int] | None = None) -> dict[str, Any]:
        """启动后台批量任务：chapters=按分章大纲逐章生成正文；storyboard=按章对应集逐集生成分镜。"""
        if any(j.get("status") == "running" for j in self._batch_jobs.values()):
            raise PermanentError("已有批量任务在运行中，请等待完成或先点击停止")
        kind = (kind or "").strip().lower()
        if kind not in ("chapters", "storyboard"):
            raise PermanentError(f"未知批量类型: {kind}")
        outline_chs, parsed_from_overall = self.outline_chapters()
        if parsed_from_overall:
            from ..storage.bible import load_bible, save_bible

            bible = load_bible(self.ctx.paths)
            bible.outline.chapters = outline_chs
            save_bible(self.ctx.paths, bible)
            self.events.publish("bible.outline_parsed", {"chapters": len(outline_chs)})
            logger.info("已从总大纲自动解析 %d 章写入分章大纲", len(outline_chs))
        plan = self.batch_plan()
        if not plan:
            raise PermanentError(
                "框架里还没有分章大纲：请先到「框架」Tab 填写分章大纲"
                "（或在「总大纲」里按「第1章《标题》正文…」格式粘贴，系统会自动识别拆成多章）"
            )
        if chapter_nos:
            wanted = {int(n) for n in chapter_nos}
            plan = [p for p in plan if p["chapter_no"] in wanted]
            if not plan:
                raise PermanentError("所选章节不在框架分章大纲中")
        items: list[dict[str, Any]] = []
        for p in plan:
            if kind == "chapters":
                status = "skipped" if p["has_text"] else "pending"
            else:
                status = "skipped" if p["has_scenes"] else "pending"
            items.append(
                {
                    "chapter_no": p["chapter_no"],
                    "episode_id": p["episode_id"],
                    "title": p["title"],
                    "status": status,
                    "chapter_id": p["chapter_id"],
                    "error": "",
                }
            )
        job_id = f"batch_{kind}_{uuid4().hex[:8]}"
        unit = "章" if kind == "chapters" else "集"
        job: dict[str, Any] = {
            "job_id": job_id,
            "kind": kind,
            "unit": unit,
            "status": "running",
            "total": len(items),
            "done": 0,
            "failed": 0,
            "skipped": sum(1 for i in items if i["status"] == "skipped"),
            "current_no": None,
            "stop_requested": False,
            "items": items,
            "message": "",
            "started_at": now_iso(),
            "finished_at": None,
        }
        self._batch_jobs[job_id] = job
        if len(self._batch_jobs) > 30:
            for old_id in list(self._batch_jobs.keys())[:-30]:
                if self._batch_jobs[old_id].get("status") != "running":
                    self._batch_jobs.pop(old_id, None)
        if not any(i["status"] == "pending" for i in items):
            job["status"] = "done"
            job["finished_at"] = now_iso()
            job["message"] = f"所选{unit}均已处理过，无需重复生成"
            self._publish_batch(job, "batch.done")
            return self.get_batch_job(job_id) or job
        if kind == "chapters":
            self._batch_task = asyncio.create_task(self._run_batch_chapters(job, plan))
        else:
            self._batch_task = asyncio.create_task(self._run_batch_storyboard(job, plan))
        self._publish_batch(job, "batch.started")
        return self.get_batch_job(job_id) or job

    def stop_batch(self, job_id: str) -> dict[str, Any]:
        job = self._batch_jobs.get(job_id)
        if job is None:
            raise PermanentError("批量任务不存在或已过期")
        if job.get("status") == "running":
            job["stop_requested"] = True
            unit = job.get("unit") or ("章" if job.get("kind") == "chapters" else "集")
            job["message"] = f"已请求停止：当前{unit}完成后停止，其余保持待处理"
        return self.get_batch_job(job_id) or job

    def _finish_batch(self, job: dict[str, Any]) -> None:
        if job.get("stop_requested"):
            job["status"] = "stopped"
        elif job["failed"] and job["done"] == 0:
            job["status"] = "failed"
        else:
            job["status"] = "done"
        job["current_no"] = None
        job["finished_at"] = now_iso()
        unit = job.get("unit") or ("章" if job.get("kind") == "chapters" else "集")
        if not job.get("message"):
            job["message"] = f"完成 {job['done']} {unit}，失败 {job['failed']} {unit}，跳过 {job['skipped']} {unit}"
        self._publish_batch(job, "batch.done")

    async def _run_batch_chapters(self, job: dict[str, Any], plan: list[dict[str, Any]]) -> None:
        try:
            for item, p in zip(job["items"], plan):
                if item["status"] != "pending":
                    continue
                if job["stop_requested"]:
                    break
                job["current_no"] = item["chapter_no"]
                item["status"] = "running"
                self._publish_batch(job)
                try:
                    chapter_id = item.get("chapter_id")
                    if not chapter_id:
                        ch_id = self.repo.next_chapter_id()
                        title = p["title"] or f"第{item['chapter_no']}章"
                        ch = self.repo.create_chapter(
                            ch_id,
                            self.settings.project_name,
                            chapter_no=int(item["chapter_no"]),
                            title=title,
                            summary=p["summary"] or "",
                            text="",
                            status="DRAFT",
                        )
                        self.events.publish(
                            "chapter.created", {"chapter_id": ch_id, "chapter_no": ch["chapter_no"]}
                        )
                        chapter_id = ch_id
                        item["chapter_id"] = ch_id
                    await self.generate_chapter_text(chapter_id)
                    item["status"] = "done"
                    job["done"] += 1
                except Exception as exc:
                    logger.warning("批量生成第 %s 章正文失败: %s", item["chapter_no"], exc)
                    item["status"] = "failed"
                    item["error"] = str(exc)[:300]
                    job["failed"] += 1
                self._publish_batch(job)
        finally:
            self._finish_batch(job)

    async def _run_batch_storyboard(self, job: dict[str, Any], plan: list[dict[str, Any]]) -> None:
        try:
            for item, p in zip(job["items"], plan):
                if item["status"] != "pending":
                    continue
                if job["stop_requested"]:
                    break
                job["current_no"] = item["chapter_no"]
                item["status"] = "running"
                self._publish_batch(job)
                try:
                    chapter_id = item.get("chapter_id") or p.get("chapter_id")
                    if not chapter_id:
                        raise PermanentError("未找到对应章节（请先批量生成正文）")
                    await self.storyboard_chapter(
                        chapter_id,
                        p["episode_id"],
                        summary=p.get("summary") or "",
                    )
                    item["status"] = "done"
                    job["done"] += 1
                except Exception as exc:
                    logger.warning("批量生成第 %s 集分镜失败: %s", item["chapter_no"], exc)
                    item["status"] = "failed"
                    item["error"] = str(exc)[:300]
                    job["failed"] += 1
                self._publish_batch(job)
        finally:
            self._finish_batch(job)

    # -------------------------------------------------------------- recovery
    def recover(self) -> int:
        """启动恢复：清理残留 RUNNING 状态（崩溃/断电后续跑）。"""
        n = self.repo.reset_running_states()
        if n:
            self.events.publish("task.recovered", {"reset": n})
        return n

    # ------------------------------------------------------------- text stage
    async def create_episode(
        self,
        task_id: str,
        summary: str,
        *,
        chapter_text: str | None = None,
        budget_limit: float | None = None,
    ) -> dict[str, Any]:
        repo = self.repo
        if repo.get_task(task_id):
            raise PermanentError(f"任务已存在: {task_id}")
        self.ctx.paths.ensure_episode_dirs(task_id)
        repo.create_task(
            task_id,
            project=self.settings.project_name,
            budget_limit=self.settings.budget_per_episode if budget_limit is None else float(budget_limit),
            status="TEXT_GENERATING",
        )
        repo.update_task(task_id, stage="TEXT")
        self.events.publish("task.status", {"status": "TEXT_GENERATING"}, task_id=task_id)
        await self._ensure_anchors()
        context = ContextBuilder(repo, self.settings, self.ctx.paths).project_context(
            episode_id=task_id, lore_query=summary
        )
        try:
            if chapter_text is None:
                chapter_text = await generate_chapter(
                    self.ctx.llm, task_id=task_id, episode_id=task_id, summary=summary, context=context
                )
            scenes, critic = await self._generate_scenes(
                task_id=task_id, episode_id=task_id, chapter_text=chapter_text, context=context
            )
        except Exception as exc:
            repo.set_task_status(task_id, "FAILED")
            self.events.publish("task.status", {"status": "FAILED", "error": str(exc)[:300]}, task_id=task_id)
            raise
        repo.upsert_episode_summary(task_id, summary[:2000])
        repo.add_scenes(task_id, scenes)
        # 文本以章为单位：自动建一章并与本集关联（script.json 记录来源章）
        source_chapters: list[dict[str, Any]] = []
        try:
            cid = repo.next_chapter_id()
            repo.create_chapter(
                cid, self.settings.project_name, title=f"{task_id} 文本", summary=summary,
                text=chapter_text, status="FINAL",
            )
            repo.link_episode_chapter(task_id, cid)
            source_chapters = [{"chapter_id": cid, "part_no": 1}]
        except Exception:  # pragma: no cover
            source_chapters = []
        script = {
            "episode_id": task_id,
            "summary": summary,
            "chapter_text": chapter_text,
            "source_chapters": source_chapters,
            "scenes": [s.model_dump(mode="json") for s in scenes],
        }
        atomic_write_text(
            self.ctx.paths.script_json_path(task_id), json.dumps(script, ensure_ascii=False, indent=2)
        )
        repo.set_task_status(task_id, "TEXT_DONE", stage="TEXT")
        self.events.publish("task.status", {"status": "TEXT_DONE", "scenes": len(scenes)}, task_id=task_id)
        return {"task_id": task_id, "scenes": len(scenes), "status": "TEXT_DONE", "critic": critic}

    def approve(self, task_id: str) -> dict[str, Any]:
        task = self.repo.get_task(task_id)
        if not task:
            raise PermanentError(f"任务不存在: {task_id}")
        updated = self.repo.approve_task(task_id)
        self.events.publish("task.status", {"status": "APPROVED"}, task_id=task_id)
        return updated or task

    async def draft_bible(self, premise: str) -> dict[str, Any]:
        """框架 Tab：按一句话灵感生成完整框架草案（世界观/角色/分章大纲）。"""
        from ..agents.bible_draft import draft_bible as _draft

        data = await _draft(self.ctx.llm, premise=premise)
        self.events.publish("bible.drafted", {"title": data.get("title", "")})
        return data

    # ---------------------------------------------------- 文模块：章节（章维度）
    async def create_chapter(
        self,
        chapter_id: str | None = None,
        *,
        title: str = "",
        summary: str = "",
        chapter_no: int | None = None,
        text: str | None = None,
        generate: bool = True,
        status: str = "DRAFT",
    ) -> dict[str, Any]:
        repo = self.repo
        cid = chapter_id or repo.next_chapter_id()
        if repo.get_chapter(cid):
            raise PermanentError(f"章节已存在: {cid}")
        text_final = text if text is not None else ""
        gen_context = ""
        generated = text is None and generate
        if generated:
            if not summary:
                raise PermanentError("生成正文需要先提供 summary（本章概要）")
            gen_context = ContextBuilder(repo, self.settings, self.ctx.paths).project_context(
                lore_query=summary, chapter_id=cid
            )
            text_final = await generate_chapter(
                self.ctx.llm, task_id=cid, episode_id=cid, summary=summary, context=gen_context
            )
        ch = repo.create_chapter(
            cid,
            self.settings.project_name,
            chapter_no=chapter_no,
            title=title,
            summary=summary,
            text=text_final,
            status=status,
        )
        if generated:
            await self._extract_memory(cid, text_final, gen_context)
        self.events.publish("chapter.created", {"chapter_id": cid, "chapter_no": ch["chapter_no"]})
        return ch

    async def continue_chapter(self, chapter_id: str, instruction: str = "") -> dict[str, Any]:
        repo = self.repo
        row = repo.get_chapter(chapter_id)
        if row is None:
            raise PermanentError(f"章节不存在: {chapter_id}")
        context = ContextBuilder(repo, self.settings, self.ctx.paths).project_context(
            lore_query=row.get("summary") or "", chapter_id=chapter_id
        )
        tail = (row.get("text") or "")[-1500:]
        ask = "请按人设与本章概要续写/完善本章正文（直接输出完整正文）。"
        if instruction:
            ask += f" 额外要求：{instruction}"
        if tail:
            ask += f"\n\n当前正文末尾：\n{tail}"
        new_text = await generate_chapter(
            self.ctx.llm,
            task_id=chapter_id,
            episode_id=chapter_id,
            summary=f"{row.get('summary') or ''}\n{ask}",
            context=context,
        )
        updated = repo.update_chapter(chapter_id, text=new_text, status="DRAFT")
        await self._extract_memory(chapter_id, new_text, context)
        self.events.publish("chapter.updated", {"chapter_id": chapter_id})
        return updated or row

    def update_chapter(self, chapter_id: str, **fields: Any) -> dict[str, Any]:
        repo = self.repo
        if repo.get_chapter(chapter_id) is None:
            raise PermanentError(f"章节不存在: {chapter_id}")
        allowed = {
            k: v for k, v in fields.items() if k in ("title", "summary", "text", "status") and v is not None
        }
        updated = repo.update_chapter(chapter_id, **allowed)
        if "text" in allowed:
            affected = [r["episode_id"] for r in repo.list_chapter_episodes(chapter_id)]
            self.events.publish(
                "chapter.updated", {"chapter_id": chapter_id, "affected_episodes": affected}
            )
        return updated or repo.get_chapter(chapter_id)  # type: ignore[return-value]

    def delete_chapter(self, chapter_id: str) -> dict[str, Any]:
        """删除章节（不删除已生成的集与分镜；只解除章↔集关联）。"""
        repo = self.repo
        if repo.get_chapter(chapter_id) is None:
            raise PermanentError(f"章节不存在: {chapter_id}")
        repo.delete_chapter(chapter_id)
        self.events.publish("chapter.deleted", {"chapter_id": chapter_id})
        return {"deleted": chapter_id}

    async def storyboard_chapter(
        self,
        chapter_ids: str | list[str],
        episode_id: str | None = None,
        *,
        summary: str = "",
        part_no: int = 1,
        range_start: int | None = None,
        range_end: int | None = None,
        budget_limit: float | None = None,
    ) -> dict[str, Any]:
        """由一章或多章（可指定片段范围）生成某一集的分镜：一章可拆多集 / 多章可合一集。"""
        repo = self.repo
        ids = [chapter_ids] if isinstance(chapter_ids, str) else list(chapter_ids)
        if not ids:
            raise PermanentError("至少需要一个章节")
        chapters: list[dict[str, Any]] = []
        for cid in ids:
            ch = repo.get_chapter(cid)
            if ch is None:
                raise PermanentError(f"章节不存在: {cid}")
            chapters.append(ch)

        if episode_id is None:
            n = 1
            while repo.get_task(f"ep{n:02d}"):
                n += 1
            episode_id = f"ep{n:02d}"
        task_id = episode_id
        if repo.get_task(task_id) is None:
            self.ctx.paths.ensure_episode_dirs(task_id)
            repo.create_task(
                task_id,
                project=self.settings.project_name,
                budget_limit=self.settings.budget_per_episode if budget_limit is None else float(budget_limit),
                status="TEXT_GENERATING",
            )
        elif repo.list_scenes(task_id):
            raise PermanentError(f"该集已有分镜（{task_id}）；如需重做请新建集或先处理现有分镜")
        else:
            repo.set_task_status(task_id, "TEXT_GENERATING", stage="TEXT")

        single = len(chapters) == 1
        parts: list[str] = []
        for ch in chapters:
            text = ch.get("text") or ""
            if single and (range_start is not None or range_end is not None):
                text = text[range_start:range_end]
            parts.append(text)
        chapter_text = "\n\n".join(parts)
        if not chapter_text.strip():
            repo.set_task_status(task_id, "FAILED")
            raise PermanentError("章节正文为空，无法生成分镜")
        summary_use = summary or "；".join((c.get("summary") or c.get("title") or c["id"]) for c in chapters)
        await self._ensure_anchors()
        context = ContextBuilder(repo, self.settings, self.ctx.paths).project_context(
            episode_id=task_id, lore_query=summary_use
        )
        try:
            scenes, critic = await self._generate_scenes(
                task_id=task_id, episode_id=task_id, chapter_text=chapter_text, context=context
            )
        except Exception as exc:
            repo.set_task_status(task_id, "FAILED")
            self.events.publish("task.status", {"status": "FAILED", "error": str(exc)[:300]}, task_id=task_id)
            raise
        repo.upsert_episode_summary(task_id, summary_use[:2000])
        repo.add_scenes(task_id, scenes)
        source_chapters: list[dict[str, Any]] = []
        for i, ch in enumerate(chapters, start=1):
            rs = range_start if single else None
            re_ = range_end if single else None
            repo.link_episode_chapter(task_id, ch["id"], part_no=part_no, range_start=rs, range_end=re_, seq=i)
            source_chapters.append(
                {"chapter_id": ch["id"], "part_no": part_no, "range_start": rs, "range_end": re_}
            )
        script = {
            "episode_id": task_id,
            "summary": summary_use,
            "chapter_text": chapter_text,
            "source_chapters": source_chapters,
            "scenes": [s.model_dump(mode="json") for s in scenes],
        }
        atomic_write_text(
            self.ctx.paths.script_json_path(task_id), json.dumps(script, ensure_ascii=False, indent=2)
        )
        repo.set_task_status(task_id, "TEXT_DONE", stage="TEXT")
        self.events.publish(
            "task.status", {"status": "TEXT_DONE", "scenes": len(scenes), "chapters": ids}, task_id=task_id
        )
        return {
            "task_id": task_id,
            "chapter_ids": ids,
            "scenes": len(scenes),
            "status": "TEXT_DONE",
            "critic": critic,
        }

    # ------------------------------------------------------------ scene edits
    def edit_scene(self, scene_id: str, new_scene: Scene) -> bool:
        row = self.repo.get_scene(scene_id)
        if row is None:
            raise PermanentError(f"镜头不存在: {scene_id}")
        data = new_scene.model_dump(mode="json")
        data["scene_id"] = scene_id
        data["episode_id"] = row["task_id"]
        data["scene_index"] = row["scene_index"]
        fixed = Scene.model_validate(data)
        changed = self.repo.apply_scene_edit(scene_id, fixed)
        if changed:
            self.events.publish(
                "scene.edited", {"cascaded": True}, task_id=row["task_id"], scene_id=scene_id
            )
        return changed

    def rerun_scene(self, scene_id: str, stages: list[str] | None = None) -> list[str]:
        row = self.repo.get_scene(scene_id)
        if row is None:
            raise PermanentError(f"镜头不存在: {scene_id}")
        task_id = row["task_id"]
        stages = [s.upper() for s in (stages or ["TTS", "IMAGE", "VIDEO", "COMPOSE"])]
        now = now_iso()
        with self.repo.db.transaction() as conn:
            for st in stages:
                if st not in _STAGE_KINDS:
                    continue
                conn.execute(
                    "UPDATE scene_stage_state SET status='PENDING', retry_count=0, last_error=NULL, updated_at=? "
                    "WHERE scene_id=? AND stage=?",
                    (now, scene_id, st),
                )
                for kind in _STAGE_KINDS[st]:
                    conn.execute("DELETE FROM assets WHERE scene_id=? AND kind=?", (scene_id, kind))
            conn.execute(
                "UPDATE scenes SET status='PENDING', updated_at=? WHERE id=?", (now, scene_id)
            )
        self.repo.update_task(task_id, status="TEXT_DONE", stage=None)
        self.events.publish("scene.rerun", {"stages": stages}, task_id=task_id, scene_id=scene_id)
        return stages

    def _archive_stage_assets(self, scene_id: str, stage: str) -> list[str]:
        """显式换引擎重跑前，把旧产物归档到同目录 history/{provider}_{文件名}。"""
        archived: list[str] = []
        root = self.ctx.root.resolve()
        for kind in _STAGE_KINDS.get(stage, []):
            rows = self.repo.db.query(
                "SELECT * FROM assets WHERE scene_id = ? AND kind = ?", (scene_id, kind)
            )
            for a in rows:
                src = self.ctx.paths.abs(a["file_path"])
                if not src.exists():
                    continue
                prov = a.get("provider") or a.get("engine") or "prev"
                hist_dir = src.parent / "history"
                hist_dir.mkdir(parents=True, exist_ok=True)
                dst = hist_dir / f"{prov}_{src.name}"
                shutil.move(str(src), str(dst))
                try:
                    archived.append(dst.resolve().relative_to(root).as_posix())
                except ValueError:
                    archived.append(str(dst))
        return archived

    async def rerun_scene_with_provider(self, scene_id: str, stage: str, provider: str) -> dict[str, Any]:
        """显式指定引擎（本地/云）立即重跑单镜头某阶段：归档旧文件 → 重置 → 用指定 provider 重跑。"""
        row = self.repo.get_scene(scene_id)
        if row is None:
            raise PermanentError(f"镜头不存在: {scene_id}")
        stage = stage.upper()
        if stage not in ("TTS", "IMAGE"):
            raise PermanentError("指定 provider 重跑目前支持 TTS / IMAGE 阶段")
        task_id = row["task_id"]
        chain = self.ctx.chains["tts" if stage == "TTS" else "image"]
        if chain.subset(provider) is None:
            raise PermanentError(
                f"provider {provider} 不在 {stage} 的 chain 中（当前 chain: {chain.fingerprint}）"
            )
        archived = self._archive_stage_assets(scene_id, stage)
        now = now_iso()
        with self.repo.db.transaction() as conn:
            conn.execute(
                "UPDATE scene_stage_state SET status='PENDING', retry_count=0, last_error=NULL, updated_at=? "
                "WHERE scene_id=? AND stage=?",
                (now, scene_id, stage),
            )
            for kind in _STAGE_KINDS[stage]:
                conn.execute("DELETE FROM assets WHERE scene_id=? AND kind=?", (scene_id, kind))
            conn.execute("UPDATE scenes SET status='PENDING', updated_at=? WHERE id=?", (now, scene_id))
        self.events.publish(
            "scene.rerun",
            {"stages": [stage], "provider": provider, "archived": archived},
            task_id=task_id,
            scene_id=scene_id,
        )
        if not self.repo.claim_scene_stage(scene_id, stage):
            return {"scene_id": scene_id, "stage": stage, "provider": provider, "status": "SKIPPED"}
        try:
            if stage == "TTS":
                await process_scene_tts(
                    scene_id,
                    repo=self.repo,
                    settings=self.settings,
                    paths=self.ctx.paths,
                    chain=self.ctx.chains["tts"],
                    voice_profiles=self.ctx.voice_profiles,
                    runner=self.ctx.runner,
                    budget=self.ctx.budget,
                    pricer=self.ctx.pricer,
                    cache=self.ctx.cache,
                    prefer_provider=provider,
                )
            else:
                await process_scene_image(
                    scene_id,
                    repo=self.repo,
                    settings=self.settings,
                    paths=self.ctx.paths,
                    chain=self.ctx.chains["image"],
                    budget=self.ctx.budget,
                    pricer=self.ctx.pricer,
                    cache=self.ctx.cache,
                    prefer_provider=provider,
                )
        except Exception as exc:
            status = self.repo.record_stage_failure(scene_id, stage, str(exc), self.settings.max_retry)
            return {
                "scene_id": scene_id,
                "stage": stage,
                "provider": provider,
                "status": status,
                "error": str(exc)[:500],
                "archived": archived,
            }
        self.repo.mark_stage_done(scene_id, stage)
        return {"scene_id": scene_id, "stage": stage, "provider": provider, "status": "DONE", "archived": archived}

    # -------------------------------------------------------------- run stages
    async def _tts_worker(self, scene_id: str) -> None:
        await process_scene_tts(
            scene_id,
            repo=self.repo,
            settings=self.settings,
            paths=self.ctx.paths,
            chain=self.ctx.chains["tts"],
            voice_profiles=self.ctx.voice_profiles,
            runner=self.ctx.runner,
            budget=self.ctx.budget,
            pricer=self.ctx.pricer,
            cache=self.ctx.cache,
        )

    async def _image_worker(self, scene_id: str) -> None:
        await process_scene_image(
            scene_id,
            repo=self.repo,
            settings=self.settings,
            paths=self.ctx.paths,
            chain=self.ctx.chains["image"],
            budget=self.ctx.budget,
            pricer=self.ctx.pricer,
            cache=self.ctx.cache,
        )

    async def _video_worker(self, scene_id: str) -> None:
        await process_scene_video(
            scene_id,
            repo=self.repo,
            settings=self.settings,
            paths=self.ctx.paths,
            chain=self.ctx.chains["video"],
            runner=self.ctx.runner,
            budget=self.ctx.budget,
            pricer=self.ctx.pricer,
        )

    async def _run_stage(self, task_id: str, stage: str, worker, concurrency: int) -> None:
        generating = f"{stage}_GENERATING"
        self.repo.set_task_status(task_id, generating, stage=stage)
        self.events.publish("task.status", {"status": generating, "stage": stage}, task_id=task_id)
        for _ in range(max(1, self.settings.max_retry)):
            pending = self.repo.pending_scene_ids(task_id, stage)
            if not pending:
                break
            await run_stage_scenes(
                task_id=task_id,
                stage=stage,
                scene_ids=pending,
                worker=worker,
                repo=self.repo,
                settings=self.settings,
                concurrency=concurrency,
                events=self.events,
            )
        if not self.repo.stage_has_unfinished(task_id, stage):
            self.repo.set_task_status(task_id, STAGE_DONE_STATUS[stage], stage=stage)

    async def _run_compose(self, task_id: str) -> dict[str, Any] | None:
        repo = self.repo
        repo.set_task_status(task_id, "COMPOSITING", stage="COMPOSE")
        self.events.publish("task.status", {"status": "COMPOSITING"}, task_id=task_id)
        scenes = repo.list_scenes(task_id)
        video_ok = bool(scenes) and all(
            (repo.get_stage_state(s["id"], "VIDEO") or {}).get("status") == "DONE" for s in scenes
        )
        if not video_ok:
            self.events.publish(
                "task.status", {"status": "COMPOSE_SKIPPED", "reason": "部分镜头未完成 VIDEO 阶段"}, task_id=task_id
            )
            return None
        claimed = [s["id"] for s in scenes if repo.claim_scene_stage(s["id"], "COMPOSE")]
        try:
            result = await compose_episode(
                task_id, repo=repo, settings=self.settings, paths=self.ctx.paths, runner=self.ctx.runner
            )
        except Exception as exc:
            for sid in claimed:
                repo.record_stage_failure(sid, "COMPOSE", str(exc), self.settings.max_retry)
            raise
        for sid in claimed:
            repo.mark_stage_done(sid, "COMPOSE")
        return result

    async def run_episode(self, task_id: str, stages: list[str] | None = None) -> dict[str, Any]:
        """运行整集（一条龙，stages=None，需已审核）或仅运行指定阶段（声/图/大结果模块独立运行）。"""
        repo = self.repo
        task = repo.get_task(task_id)
        if not task:
            raise PermanentError(f"任务不存在: {task_id}")
        full = stages is None
        req = [s.upper() for s in (stages or ["TTS", "IMAGE", "VIDEO", "COMPOSE"])]
        unknown = [s for s in req if s not in ("TTS", "IMAGE", "VIDEO", "COMPOSE")]
        if unknown:
            raise PermanentError(f"未知阶段: {unknown}")
        if full and not task.get("approved_at"):
            raise PermanentError("分镜尚未审核通过：请先 approve（控制台 G2 审核门）再运行")
        repo.reset_running_states()
        outputs: dict[str, Any] | None = None
        try:
            if "TTS" in req:
                await self._run_stage(task_id, "TTS", self._tts_worker, self.ctx.chains["tts"].first_concurrency(4))
            if "IMAGE" in req:
                await self._run_stage(
                    task_id, "IMAGE", self._image_worker, self.ctx.chains["image"].first_concurrency(4)
                )
            if "VIDEO" in req:
                await self._run_stage(
                    task_id, "VIDEO", self._video_worker, self.ctx.chains["video"].first_concurrency(2)
                )
            if "COMPOSE" in req:
                try:
                    outputs = await self._run_compose(task_id)
                except BudgetExceeded:
                    raise
                except Exception as exc:
                    self.events.publish(
                        "task.status", {"status": "COMPOSE_FAILED", "error": str(exc)[:300]}, task_id=task_id
                    )
        except BudgetExceeded:
            self.events.publish("task.status", {"status": "PAUSED"}, task_id=task_id)
            return {"task": repo.get_task(task_id), "status": "PAUSED", "outputs": None}

        scenes = repo.list_scenes(task_id)
        all_done = bool(scenes) and all(
            (repo.get_stage_state(s["id"], "COMPOSE") or {}).get("status") == "DONE" for s in scenes
        )
        failures = repo.stage_failures(task_id)
        if all_done:
            status = "DONE"
            repo.set_task_status(task_id, status)
        elif failures or full:
            status = "PARTIAL_FAILED"
            repo.set_task_status(task_id, status)
        else:
            cur = repo.get_task(task_id)
            status = cur["status"] if cur else "UNKNOWN"
        self.events.publish(
            "task.status", {"status": status, "outputs": outputs or {}, "stages": req}, task_id=task_id
        )
        return {
            "task": repo.get_task(task_id),
            "status": status,
            "outputs": outputs,
            "failures": failures,
            "stages": req,
        }

    # ---------------------------------------------------------------- status
    def status(self, task_id: str) -> dict[str, Any]:
        task = self.repo.get_task(task_id)
        if not task:
            raise PermanentError(f"任务不存在: {task_id}")
        rows = self.repo.list_scenes(task_id)
        states = self.repo.list_stage_states(task_id)
        by_scene: dict[str, dict[str, Any]] = {}
        for st in states:
            by_scene.setdefault(st["scene_id"], {})[st["stage"]] = {
                "status": st["status"],
                "retry_count": st["retry_count"],
                "last_error": st["last_error"],
            }
        scenes = []
        for r in rows:
            assets = [
                {
                    "kind": a["kind"],
                    "variant": a["variant"],
                    "file_path": a["file_path"],
                    "duration_sec": a["duration_sec"],
                    "provider": a["provider"],
                    "model": a["model"],
                    "engine": a["engine"],
                    "engine_label": ENGINE_LABELS.get(a["engine"] or "unknown", "未知"),
                }
                for a in self.repo.list_assets(r["id"])
            ]
            scenes.append(
                {
                    "scene_id": r["id"],
                    "scene_index": r["scene_index"],
                    "status": r["status"],
                    "final_duration_sec": r["final_duration_sec"],
                    "scene": json.loads(r["shot_json"]),
                    "stages": by_scene.get(r["id"], {}),
                    "assets": assets,
                }
            )
        return {"task": task, "scenes": scenes, "output_dir": str(self.ctx.paths.episode_output_dir(task_id))}
