from __future__ import annotations

import pytest

from agent_video.db import Database, Repo, migrate
from agent_video.errors import PermissionDenied
from agent_video.pipeline.budget import BudgetGuard
from agent_video.tools import ToolGateway, ToolRegistry, ToolSpec, build_default_registry


@pytest.fixture
def repo(tmp_path):
    db = Database(tmp_path / "tasks.db")
    migrate(db)
    r = Repo(db)
    r.create_task("ep01", "proj", budget_limit=100.0)
    yield r
    db.close()


def make_gateway(repo, settings, tmp_path, registry=None):
    registry = registry or build_default_registry()
    return ToolGateway(
        registry,
        repo,
        settings=settings,
        paths=None,
        budget=BudgetGuard(repo),
        cache_dir=tmp_path / "cache",
    )


@pytest.mark.asyncio
async def test_permission_matrix_denies_critic_write(repo, settings, tmp_path):
    gw = make_gateway(repo, settings, tmp_path)
    with pytest.raises(PermissionDenied):
        await gw.execute(agent="CriticAgent", tool="propose_scene_edit", args={"scene_id": "s1"}, task_id="ep01")
    calls = repo.db.query("SELECT * FROM tool_calls WHERE agent='CriticAgent'")
    assert calls and calls[-1]["status"] == "DENIED"


@pytest.mark.asyncio
async def test_schemas_for_agent_filters_tools(repo, settings, tmp_path):
    gw = make_gateway(repo, settings, tmp_path)
    critic_tools = {t["function"]["name"] for t in gw.tool_schemas("CriticAgent", None)}
    assert "character.read" in critic_tools
    assert "propose_scene_edit" not in critic_tools
    story_tools = {t["function"]["name"] for t in gw.tool_schemas("CriticAgent", ("character.read", "propose_scene_edit"))}
    assert story_tools == {"character.read"}


@pytest.mark.asyncio
async def test_idempotent_hash_cache_tool(repo, settings, tmp_path):
    counter = {"n": 0}

    async def handler(args, ctx):
        counter["n"] += 1
        return {"value": args["x"] * 2, "call": counter["n"]}

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            "test.double",
            "double x",
            side_effect="external_call",
            idempotency="hash_cache",
            args_schema={"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]},
            handler=handler,
        )
    )
    gw = make_gateway(repo, settings, tmp_path, registry=reg)
    r1 = await gw.execute(agent="CriticAgent", tool="test.double", args={"x": 3}, task_id="ep01")
    r2 = await gw.execute(agent="CriticAgent", tool="test.double", args={"x": 3}, task_id="ep01")
    r3 = await gw.execute(agent="CriticAgent", tool="test.double", args={"x": 4}, task_id="ep01")
    assert r1 == {"value": 6, "call": 1}
    assert r2 == r1  # 命中缓存
    assert counter["n"] == 2
    assert r3 == {"value": 8, "call": 2}
    statuses = [row["status"] for row in repo.db.query("SELECT status FROM tool_calls ORDER BY id")]
    assert statuses == ["OK", "CACHED", "OK"]


@pytest.mark.asyncio
async def test_schema_validate_and_ask_human(repo, settings, tmp_path):
    gw = make_gateway(repo, settings, tmp_path)
    ok = await gw.execute(
        agent="StoryboardAgent",
        tool="schema.validate",
        args={"kind": "scene", "data": {"scene_index": 1, "shot_type": "drone"}},
        task_id="ep01",
    )
    assert ok["valid"] is False
    aid_res = await gw.execute(
        agent="CriticAgent",
        tool="ask_human",
        args={"question": "是否接受这版分镜？", "options": ["接受", "重做"]},
        task_id="ep01",
    )
    approval = repo.get_approval(aid_res["approval_id"])
    assert approval["gate"] == "AGENT_ESCALATION"
    assert approval["status"] == "PENDING"
