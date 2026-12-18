from __future__ import annotations

import pytest

from agent_video.agents.specs import AGENT_SPECS
from agent_video.pipeline.app_context import build_context

from conftest import ScriptedLLM, make_settings, scene_json, tool_call_response


def _ctx(tmp_project, settings, llm):
    ctx = build_context(tmp_project, settings=settings, llm=llm)
    ctx.repo.create_task("ep01", "testproj", budget_limit=100.0)
    return ctx


@pytest.mark.asyncio
async def test_tool_calling_loop_success(tmp_project, settings):
    llm = ScriptedLLM([tool_call_response("character.read", {"name": "男主"}), {"verdict": "pass", "issues": []}])
    ctx = _ctx(tmp_project, settings, llm)
    try:
        res = await ctx.runtime.run(AGENT_SPECS["CriticAgent"], task_id="ep01", user_input="审查分镜")
        assert res.status == "OK"
        assert res.output["verdict"] == "pass"
        assert res.steps == 2
        # 工具列表里有 character.read，但没有写工具
        offered = {t["function"]["name"] for t in llm.calls[0]["kwargs"]["tools"]}
        assert "character.read" in offered
        assert "propose_scene_edit" not in offered
        run = ctx.repo.get_run(res.run_id)
        assert run["status"] == "OK"
        kinds = [s["kind"] for s in ctx.repo.list_steps(res.run_id)]
        assert "tool_call" in kinds and "assistant" in kinds
        tc = ctx.repo.db.query("SELECT * FROM tool_calls WHERE run_id = ?", (res.run_id,))
        assert tc and tc[0]["tool"] == "character.read" and tc[0]["status"] == "OK"
        assert ctx.repo.load_checkpoint(res.run_id) is not None
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_forbidden_tool_call_is_denied_and_recorded(tmp_project, settings):
    llm = ScriptedLLM([tool_call_response("propose_scene_edit", {"scene_id": "s1"}), {"verdict": "pass", "issues": []}])
    ctx = _ctx(tmp_project, settings, llm)
    try:
        res = await ctx.runtime.run(AGENT_SPECS["CriticAgent"], task_id="ep01", user_input="审查分镜")
        assert res.status == "OK"  # 工具被拒后模型仍给出最终答案
        tc = ctx.repo.db.query("SELECT * FROM tool_calls WHERE run_id = ?", (res.run_id,))
        assert tc and tc[0]["status"] == "DENIED"
        proposals = ctx.repo.list_proposals(task_id="ep01")
        assert proposals == []  # 提案未写入
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_max_steps_escalates_to_human(tmp_project):
    settings = make_settings()
    settings.agents["CriticAgent"].max_steps = 2
    llm = ScriptedLLM(
        [
            tool_call_response("character.read", {}, "c1"),
            tool_call_response("character.read", {}, "c2"),
        ]
    )
    ctx = _ctx(tmp_project, settings, llm)
    try:
        res = await ctx.runtime.run(AGENT_SPECS["CriticAgent"], task_id="ep01", user_input="审查")
        assert res.status == "NEEDS_HUMAN"
        assert ctx.repo.get_run(res.run_id)["status"] == "NEEDS_HUMAN"
        approvals = ctx.repo.list_approvals(status="PENDING")
        assert len(approvals) == 1
        assert approvals[0]["gate"] == "AGENT_ESCALATION"
        assert "最大步数" in approvals[0]["reason"]
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_json_repair_retry(tmp_project, settings):
    llm = ScriptedLLM(["not a json at all", {"verdict": "revise", "issues": [{"severity": "high", "message": "OOC"}]}])
    ctx = _ctx(tmp_project, settings, llm)
    try:
        res = await ctx.runtime.run(AGENT_SPECS["CriticAgent"], task_id="ep01", user_input="审查")
        assert res.status == "OK"
        assert res.output["verdict"] == "revise"
        assert res.steps == 2
        kinds = [s["kind"] for s in ctx.repo.list_steps(res.run_id)]
        assert "repair" in kinds
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_storyboard_agent_output_schema(tmp_project, settings):
    llm = ScriptedLLM([{"scenes": [scene_json(1, "ep01")]}])
    ctx = _ctx(tmp_project, settings, llm)
    try:
        res = await ctx.runtime.run(
            AGENT_SPECS["StoryboardAgent"], task_id="ep01", user_input="将章节转为分镜 JSON"
        )
        assert res.status == "OK"
        assert len(res.output["scenes"]) == 1
        assert res.output["scenes"][0]["scene_id"] == "ep01_sc001"
    finally:
        ctx.close()
