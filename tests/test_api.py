from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from agent_video.api import create_app
from agent_video.pipeline.app_context import build_context

from conftest import ScriptedLLM, storyboard_response


@pytest.fixture
def client(tmp_project, settings):
    llm = ScriptedLLM([storyboard_response("ep01", 2)])
    ctx = build_context(tmp_project, settings=settings, llm=llm)
    app = create_app(ctx)
    with TestClient(app) as c:
        yield c, ctx
    ctx.close()


def test_health_overview_and_settings(client):
    c, ctx = client
    assert c.get("/api/health").json()["ok"] is True
    ov = c.get("/api/overview").json()
    assert "tasks_total" in ov
    st = c.get("/api/settings").json()
    assert "settings" in st and "env_configured" in st
    doc = c.get("/api/doctor").json()
    assert any(d["name"] == "ffmpeg" for d in doc)


def test_episode_lifecycle_via_api(client):
    c, ctx = client
    r = c.post("/api/episodes", json={"task_id": "ep01", "summary": "雨夜重逢", "chapter_text": "正文"})
    assert r.status_code == 200, r.text
    assert r.json()["scenes"] == 2

    eps = c.get("/api/episodes").json()
    assert any(e["id"] == "ep01" for e in eps)

    detail = c.get("/api/episodes/ep01").json()
    scenes = detail["scenes"]
    assert len(scenes) == 2
    assert scenes[0]["stages"]["TTS"]["status"] == "PENDING"

    # 编辑分镜触发级联失效
    s0 = scenes[0]["scene"]
    s0["image_prompt"] = "updated prompt for api test"
    r = c.put("/api/scenes/ep01_sc001", json={"scene": s0})
    assert r.status_code == 200 and r.json()["changed"] is True

    # 审核
    assert c.post("/api/episodes/ep01/approve").status_code == 200
    detail = c.get("/api/episodes/ep01").json()
    assert detail["task"]["approved_at"] is not None

    # 费用与运行列表
    assert "rows" in c.get("/api/costs").json()
    assert isinstance(c.get("/api/runs").json(), list)

    # 媒体路径穿越防护
    assert c.get("/media/../config.json").status_code == 404
    assert c.get("/media/nonexistent.png").status_code == 404


def test_rerun_scene_via_api(client):
    c, ctx = client
    c.post("/api/episodes", json={"task_id": "ep01", "summary": "s", "chapter_text": "正文"})
    r = c.post("/api/scenes/ep01_sc001/rerun", json={"stages": ["IMAGE"]})
    assert r.status_code == 200
    assert r.json()["stages"] == ["IMAGE"]
    st = ctx.repo.get_stage_state("ep01_sc001", "IMAGE")
    assert st["status"] == "PENDING"


def test_budget_params_api_and_persist(client):
    c, ctx = client
    b = c.get("/api/budget").json()
    assert b["budget_per_episode"] == ctx.settings.budget_per_episode
    assert b["budget_pause_on_exceed"] is True
    assert "project_spent" in b

    r = c.put(
        "/api/budget",
        json={
            "budget_per_episode": 12.5,
            "budget_per_project": 500,
            "budget_warn_ratio": 0.7,
            "budget_reserve_ratio": 1.5,
            "budget_pause_on_exceed": False,
        },
    )
    assert r.status_code == 200, r.text
    b2 = r.json()
    assert b2["budget_per_episode"] == 12.5
    assert b2["budget_warn_ratio"] == 0.7
    assert b2["budget_reserve_ratio"] == 1.5
    assert b2["budget_pause_on_exceed"] is False
    # 已写回 config.json
    import json as _json

    saved = _json.loads((ctx.root / "config.json").read_text(encoding="utf-8"))
    assert saved["budget_per_episode"] == 12.5
    assert saved["budget_pause_on_exceed"] is False
    # 事件已广播
    evs = ctx.repo.list_events_after(0)
    assert any(e["event_type"] == "budget.updated" for e in evs)


def test_episode_budget_override_via_api(client):
    c, ctx = client
    r = c.post(
        "/api/episodes",
        json={"task_id": "ep01", "summary": "s", "chapter_text": "正文", "budget_limit": 7.5},
    )
    assert r.status_code == 200, r.text
    assert ctx.repo.get_task("ep01")["budget_limit"] == pytest.approx(7.5)
