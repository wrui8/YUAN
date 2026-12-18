from __future__ import annotations

import time

import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent_video.agents.graph.text_graph import (
    open_graph_checkpointer,
    resume_text_graph,
    run_text_graph,
)
from agent_video.pipeline.app_context import build_context
from agent_video.pipeline.jobs import create_scheduler, prune_runtime

from conftest import ScriptedLLM, storyboard_response


def _ctx(tmp_project, settings, responses):
    return build_context(tmp_project, settings=settings, llm=ScriptedLLM(responses))


@pytest.mark.asyncio
async def test_text_graph_pass_path(tmp_project, settings):
    ctx = _ctx(tmp_project, settings, [storyboard_response("ep01", 2), {"verdict": "pass", "issues": []}])
    try:
        res = await run_text_graph(ctx, episode_id="ep01", chapter_text="雨夜正文", checkpointer=MemorySaver())
        assert res["status"] == "ok"
        assert len(res["scenes"]) == 2
        assert res["scenes"][0]["scene_id"] == "ep01_sc001"
        assert res["critic"]["verdict"] == "pass"
        assert res["attempt"] == 1
        assert res["thread_id"] == "text:ep01"
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_text_graph_critic_revise_loop(tmp_project, settings):
    llm_responses = [
        storyboard_response("ep01", 2),
        {"verdict": "revise", "issues": [{"severity": "medium", "message": "镜头太少", "suggestion": "增加特写"}]},
        storyboard_response("ep01", 3),
        {"verdict": "pass", "issues": []},
    ]
    ctx = _ctx(tmp_project, settings, llm_responses)
    try:
        res = await run_text_graph(
            ctx, episode_id="ep01", chapter_text="雨夜正文", max_attempts=2, checkpointer=MemorySaver()
        )
        assert res["status"] == "ok"
        assert len(res["scenes"]) == 3
        assert res["attempt"] == 2
        assert len(ctx.llm.calls) == 4  # storyboard, critic, storyboard(带问题返工), critic
        # 第二次 storyboard 的上下文里带上了上次审校的问题
        second_call_messages = ctx.llm.calls[2]["messages"]
        assert "镜头太少" in second_call_messages[0]["content"]
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_text_graph_interrupt_and_resume_memory(tmp_project, settings):
    ctx = _ctx(
        tmp_project,
        settings,
        [storyboard_response("ep01", 2), {"verdict": "reject", "issues": [{"severity": "high", "message": "OOC"}]}],
    )
    try:
        saver = MemorySaver()
        res = await run_text_graph(
            ctx, episode_id="ep01", chapter_text="正文", max_attempts=1, checkpointer=saver
        )
        assert res["status"] == "waiting_human"
        assert res["interrupt"] and res["interrupt"][0]["type"] == "storyboard_review"
        res2 = await resume_text_graph(ctx, episode_id="ep01", decision="approve", checkpointer=saver)
        assert res2["status"] == "ok"
        assert len(res2["scenes"]) == 2
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_text_graph_sqlite_checkpoint_survives_reopen(tmp_project, settings):
    db = tmp_project / "graph_state.db"
    ctx = _ctx(
        tmp_project,
        settings,
        [storyboard_response("ep01", 2), {"verdict": "reject", "issues": []}],
    )
    try:
        async with open_graph_checkpointer(db) as saver:
            res = await run_text_graph(
                ctx, episode_id="ep01", chapter_text="正文", max_attempts=1, checkpointer=saver
            )
            assert res["status"] == "waiting_human"
        assert db.exists()
        # 模拟进程重启：重新打开新的 saver / 新 graph 从 checkpoint 恢复人工中断
        async with open_graph_checkpointer(db) as saver2:
            res2 = await resume_text_graph(ctx, episode_id="ep01", decision="approve", checkpointer=saver2)
            assert res2["status"] == "ok"
            assert len(res2["scenes"]) == 2
    finally:
        ctx.close()


def test_prune_runtime_cleans_old_records(tmp_project, settings):
    ctx = _ctx(tmp_project, settings, [])
    try:
        ctx.db.execute(
            "INSERT INTO agent_events (event_type, payload_json, created_at) VALUES (?,?,?)",
            ("old.event", "{}", "2020-01-01T00:00:00Z"),
        )
        ctx.db.execute(
            "INSERT INTO worker_heartbeats (worker_id, pid, last_heartbeat) VALUES (?,?,?)",
            ("w-dead", 1, "2020-01-01T00:00:00Z"),
        )
        tmp = tmp_project / "stale.tmp"
        tmp.write_text("x", encoding="utf-8")
        old = time.time() - 7200
        import os

        os.utime(tmp, (old, old))
        res = prune_runtime(ctx)
        assert res["events_deleted"] >= 1
        assert res["heartbeats_removed"] >= 1
        assert res["tmp_removed"] >= 1
        assert not tmp.exists()
    finally:
        ctx.close()


def test_create_scheduler_registers_jobs(tmp_project, settings):
    ctx = _ctx(tmp_project, settings, [])
    try:
        sched = create_scheduler(ctx)
        ids = {job.id for job in sched.get_jobs()}
        assert {"daily_backup", "prune_runtime"} <= ids
    finally:
        ctx.close()


def test_env_overrides_for_container(monkeypatch, tmp_project):
    from agent_video.config import load_settings

    monkeypatch.setenv("AV_SUBTITLE_FONT_FILE", "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc")
    monkeypatch.setenv("AV_SERVER_HOST", "0.0.0.0")
    monkeypatch.setenv("AV_SERVER_PORT", "9000")
    monkeypatch.setenv("AV_SCHEDULER_ENABLED", "1")
    s = load_settings(tmp_project)
    assert s.subtitle_config.font_file == "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"
    assert s.server.host == "0.0.0.0" and s.server.port == 9000
    assert s.scheduler.enabled is True
