"""文模块 TextGraph（LangGraph 1.x 中间件）。

图结构：
    START → generate_storyboard → critic → route:
        pass                    → finalize → END
        revise & attempt<max    → generate_storyboard（携带上次审校问题返工）
        revise 超次数 / reject  → human_review（interrupt 挂起，等人工决策）
                                    真人工 decision:
                                        approve → finalize → END
                                        regenerate/retry → generate_storyboard
                                        其他 → END（人工处理）
节点内部复用现有 storyboard()/review_scenes()（DeepSeek 代理、scripted LLM 均可），
状态检查点通过 LangGraph checkpointer（独立 graph_state.db）持久化，进程重启后可恢复人工中断。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from ...llm.text_engine import review_scenes, storyboard
from ...models.scene import Scene, normalize_scenes
from ..schemas import ReviewReport

logger = logging.getLogger("agent_video.agents.graph")


class TextState(TypedDict, total=False):
    task_id: str
    episode_id: str
    chapter_text: str
    context: str
    max_attempts: int
    attempt: int
    scenes: list[dict[str, Any]]
    critic: dict[str, Any]
    issues: list[dict[str, Any]]
    decision: str
    status: str  # init / generated / failed / waiting_human / ok
    error: str


def graph_db_path(ctx) -> Path:
    return Path(ctx.root) / "graph_state.db"


def graph_thread_id(episode_id: str) -> str:
    return f"text:{episode_id}"


def build_text_graph(ctx, checkpointer: Any | None = None):
    """构建并编译 TextGraph（checkpointer 必传才能支持 interrupt 恢复）。"""

    async def generate_storyboard(state: TextState) -> dict[str, Any]:
        attempt = int(state.get("attempt", 0)) + 1
        context = state.get("context", "")
        issues = state.get("issues") or []
        if attempt > 1 and issues:
            lines = [
                f"- [{i.get('severity', '')}] {i.get('message', '')}（建议：{i.get('suggestion', '')}）"
                for i in issues[:12]
            ]
            context = (
                context
                + "\n\n【上次审校问题清单，请修正后重新输出完整分镜 JSON】\n"
                + "\n".join(lines)
            )
        try:
            scenes = await storyboard(
                ctx.llm,
                task_id=state.get("task_id") or state["episode_id"],
                episode_id=state["episode_id"],
                chapter_text=state["chapter_text"],
                context=context,
            )
            return {
                "scenes": [s.model_dump(mode="json") for s in scenes],
                "attempt": attempt,
                "status": "generated",
                "error": "",
            }
        except Exception as exc:
            logger.warning("TextGraph storyboard 失败: %s", exc)
            return {"attempt": attempt, "status": "failed", "error": str(exc)[:500]}

    async def critic_node(state: TextState) -> dict[str, Any]:
        payload = json.dumps({"scenes": state.get("scenes") or []}, ensure_ascii=False)
        try:
            raw = await review_scenes(
                ctx.llm,
                task_id=state.get("task_id") or state["episode_id"],
                payload=payload,
                context=state.get("context", ""),
            )
            data = ReviewReport.model_validate(raw).model_dump()
        except Exception as exc:
            # 审校失败不丢弃产出，但转人工确认
            data = {
                "verdict": "revise",
                "issues": [{"severity": "medium", "message": f"审校调用失败: {exc}", "suggestion": ""}],
            }
        return {"critic": data, "issues": data.get("issues") or []}

    async def human_review_node(state: TextState) -> dict[str, Any]:
        answer = interrupt(
            {
                "type": "storyboard_review",
                "episode_id": state["episode_id"],
                "attempt": state.get("attempt", 1),
                "verdict": (state.get("critic") or {}).get("verdict"),
                "issues": state.get("issues") or [],
                "scenes_count": len(state.get("scenes") or []),
            }
        )
        if isinstance(answer, dict):
            decision = str(answer.get("decision") or "reject")
        else:
            decision = str(answer or "reject")
        return {"decision": decision}

    async def finalize_node(state: TextState) -> dict[str, Any]:
        try:
            scenes = normalize_scenes(
                [Scene.model_validate(x) for x in (state.get("scenes") or [])],
                state["episode_id"],
            )
            return {"scenes": [s.model_dump(mode="json") for s in scenes], "status": "ok"}
        except Exception as exc:
            return {"error": f"finalize 校验失败: {exc}", "status": "failed"}

    def route_after_generate(state: TextState) -> str:
        return "critic" if state.get("status") != "failed" else "end"

    def route_after_critic(state: TextState) -> str:
        verdict = (state.get("critic") or {}).get("verdict", "pass")
        attempt = int(state.get("attempt", 1))
        max_attempts = int(state.get("max_attempts", 2))
        if verdict == "pass":
            return "pass"
        if verdict == "revise" and attempt < max_attempts:
            return "revise"
        return "human"

    def route_after_human(state: TextState) -> str:
        decision = str(state.get("decision") or "").strip().lower()
        if decision in ("approve", "approved", "ok", "accept"):
            return "approve"
        if decision in ("regenerate", "revise", "retry"):
            return "regen"
        return "end"

    builder = StateGraph(TextState)
    builder.add_node("generate", generate_storyboard)
    builder.add_node("critic", critic_node)
    builder.add_node("human_review", human_review_node)
    builder.add_node("finalize", finalize_node)
    builder.add_edge(START, "generate")
    builder.add_conditional_edges("generate", route_after_generate, {"critic": "critic", "end": END})
    builder.add_conditional_edges(
        "critic", route_after_critic, {"pass": "finalize", "revise": "generate", "human": "human_review"}
    )
    builder.add_conditional_edges(
        "human_review", route_after_human, {"approve": "finalize", "regen": "generate", "end": END}
    )
    builder.add_edge("finalize", END)
    return builder.compile(checkpointer=checkpointer)


def _summarize(result: Any, thread_id: str) -> dict[str, Any]:
    result = dict(result or {})
    interrupts = result.pop("__interrupt__", None)
    values = [getattr(i, "value", i) for i in (interrupts or [])]
    return {
        "thread_id": thread_id,
        "status": "waiting_human" if interrupts else result.get("status", "unknown"),
        "attempt": int(result.get("attempt") or 0),
        "scenes": result.get("scenes") or [],
        "critic": result.get("critic") or {},
        "issues": result.get("issues") or [],
        "decision": result.get("decision") or "",
        "error": result.get("error") or "",
        "interrupt": values,
    }


async def run_text_graph(
    ctx,
    *,
    episode_id: str,
    chapter_text: str,
    context: str = "",
    max_attempts: int = 2,
    task_id: str | None = None,
    checkpointer: Any = None,
    thread_id: str | None = None,
) -> dict[str, Any]:
    """运行 TextGraph；遇到人工审核门时返回 status=waiting_human（状态已存 checkpointer）。"""
    graph = build_text_graph(ctx, checkpointer=checkpointer)
    tid = thread_id or graph_thread_id(episode_id)
    initial: TextState = {
        "task_id": task_id or episode_id,
        "episode_id": episode_id,
        "chapter_text": chapter_text,
        "context": context,
        "max_attempts": max_attempts,
        "attempt": 0,
        "issues": [],
        "decision": "",
        "status": "init",
    }
    result = await graph.ainvoke(initial, config={"configurable": {"thread_id": tid}})
    return _summarize(result, tid)


async def resume_text_graph(
    ctx,
    *,
    episode_id: str,
    decision: str,
    checkpointer: Any = None,
    thread_id: str | None = None,
) -> dict[str, Any]:
    """恢复被 interrupt 挂起的 TextGraph（人审结果：approve / reject / regenerate）。"""
    graph = build_text_graph(ctx, checkpointer=checkpointer)
    tid = thread_id or graph_thread_id(episode_id)
    result = await graph.ainvoke(Command(resume=decision), config={"configurable": {"thread_id": tid}})
    return _summarize(result, tid)


class _NullContext:
    pass


def open_graph_checkpointer(db_path: Path | str):
    """打开 LangGraph AsyncSqliteSaver 上下文（独立 graph_state.db）。"""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _cm():
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        async with AsyncSqliteSaver.from_conn_string(str(db_path)) as saver:
            yield saver

    return _cm()
