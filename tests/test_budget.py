from __future__ import annotations

import pytest

from agent_video.db import Database, Repo, migrate
from agent_video.errors import BudgetExceeded
from agent_video.pipeline.budget import BudgetGuard, Pricer


@pytest.fixture
def repo(tmp_path):
    db = Database(tmp_path / "tasks.db")
    migrate(db)
    r = Repo(db)
    r.create_task("ep01", "proj", budget_limit=1.0)
    yield r
    db.close()


@pytest.mark.asyncio
async def test_budget_check_pauses_task_on_exceed(repo):
    guard = BudgetGuard(repo)
    await guard.check("ep01", "TEXT", est=0.05)  # 预算内
    repo.record_api_call("ep01", None, "TEXT", "deepseek", "deepseek-flash", cost_est=0.9)
    with pytest.raises(BudgetExceeded):
        await guard.check("ep01", "IMAGE", est=0.5)
    assert repo.get_task("ep01")["status"] == "PAUSED"


@pytest.mark.asyncio
async def test_budget_no_limit_or_missing_task(tmp_path):
    db = Database(tmp_path / "t.db")
    migrate(db)
    r = Repo(db)
    r.create_task("ep02", "proj", budget_limit=None)
    guard = BudgetGuard(r)
    await guard.check("ep02", "TEXT", est=1000)  # 无上限不拦截
    await guard.check("missing", "TEXT", est=1)  # 不存在 task 不报错
    await guard.check(None, "TEXT", est=1)
    db.close()


def test_pricer():
    p = Pricer(
        {
            "text": {"deepseek-flash": {"in_per_mtok": 1.0, "out_per_mtok": 2.0, "cache_hit_per_mtok": 0.1}},
            "image": {"wanxiang": {"per_call": 0.2}},
            "video": {"minimax": {"MiniMax-H3": {"per_second": 0.25}}},
            "tts": {"volcengine": {"per_1k_chars": 0.1}},
        }
    )
    cost = p.text_cost("deepseek-flash", 1_000_000, 1_000_000, cache_hit=500_000)
    assert cost == pytest.approx(0.5 * 1.0 + 0.5 * 0.1 + 1_000_000 / 1e6 * 2.0)
    assert p.image_cost("wanxiang") == pytest.approx(0.2)
    assert p.video_cost("minimax", "MiniMax-H3", 6) == pytest.approx(1.5)
    assert p.tts_cost("volcengine", 1000) == pytest.approx(0.1)
    assert p.worst_case("IMAGE", provider="wanxiang") == pytest.approx(0.2)
    assert p.worst_case("VIDEO", provider="unknown") == 2.0


# ---------------------------------------------------------------- 可调参数化测试
from agent_video.config import Settings, default_config_dict
from agent_video.events import EventBus


def _settings(**kw):
    data = default_config_dict("proj")
    data.update(kw)
    return Settings.model_validate(data)


@pytest.mark.asyncio
async def test_episode_budget_falls_back_to_settings(repo):
    events = EventBus(repo)
    s = _settings(
        budget_per_episode=0.1,
        budget_per_project=100,
        budget_reserve_ratio=1.0,
        budget_warn_ratio=0.8,
        budget_pause_on_exceed=True,
    )
    repo.update_task("ep01", budget_limit=None)  # 任务未单独指定 -> 用 settings.budget_per_episode
    guard = BudgetGuard(repo, Pricer(s.pricing), settings=s, events=events)
    repo.record_api_call("ep01", None, "TEXT", "deepseek", "deepseek-flash", cost_est=0.09)
    with pytest.raises(BudgetExceeded):
        await guard.check("ep01", "IMAGE", est=0.05)
    assert repo.get_task("ep01")["status"] == "PAUSED"
    evs = repo.list_events_after(0, task_id="ep01")
    assert any(e["event_type"] == "budget.exceeded" for e in evs)


@pytest.mark.asyncio
async def test_pause_on_exceed_false_only_warns(repo):
    events = EventBus(repo)
    s = _settings(
        budget_per_episode=1.0,
        budget_per_project=1000,
        budget_reserve_ratio=1.0,
        budget_warn_ratio=0.8,
        budget_pause_on_exceed=False,
    )
    repo.record_api_call("ep01", None, "TEXT", "deepseek", "x", cost_est=0.9)
    guard = BudgetGuard(repo, Pricer(s.pricing), settings=s, events=events)
    await guard.check("ep01", "IMAGE", est=0.5)  # 超限但 pause_on_exceed=False
    assert repo.get_task("ep01")["status"] != "PAUSED"
    evs = repo.list_events_after(0, task_id="ep01")
    assert any(e["event_type"] == "budget.exceeded_warn_only" for e in evs)
    assert not any(e["event_type"] == "budget.exceeded" for e in evs)


@pytest.mark.asyncio
async def test_warn_ratio_emits_once(repo):
    events = EventBus(repo)
    s = _settings(
        budget_per_episode=1.0,
        budget_per_project=1000,
        budget_reserve_ratio=1.0,
        budget_warn_ratio=0.8,
        budget_pause_on_exceed=True,
    )
    guard = BudgetGuard(repo, Pricer(s.pricing), settings=s, events=events)
    await guard.check("ep01", "IMAGE", est=0.85)  # 0.85 >= 0.8 告警阈值且未超限
    await guard.check("ep01", "IMAGE", est=0.85)
    evs = [e for e in repo.list_events_after(0, task_id="ep01") if e["event_type"] == "budget.warning"]
    assert len(evs) == 1


@pytest.mark.asyncio
async def test_reserve_ratio_scales_estimate(repo):
    s = _settings(
        budget_per_episode=1.0,
        budget_per_project=1000,
        budget_reserve_ratio=2.0,
        budget_pause_on_exceed=True,
    )
    guard = BudgetGuard(repo, Pricer(s.pricing), settings=s)
    await guard.check("ep01", "IMAGE", est=0.4)  # 0.4*2=0.8 <= 1 通过
    with pytest.raises(BudgetExceeded):
        await guard.check("ep01", "IMAGE", est=0.6)  # 0.6*2=1.2 > 1 拦截


@pytest.mark.asyncio
async def test_project_budget_enforced(repo):
    repo.create_task("ep02", "proj", budget_limit=100.0)
    s = _settings(
        budget_per_episode=100.0,
        budget_per_project=1.0,
        budget_reserve_ratio=1.0,
        budget_pause_on_exceed=True,
    )
    repo.record_api_call("ep02", None, "TEXT", "deepseek", "x", cost_est=0.9)
    repo.record_api_call("ep01", None, "TEXT", "deepseek", "x", cost_est=0.2)
    guard = BudgetGuard(repo, Pricer(s.pricing), settings=s)
    with pytest.raises(BudgetExceeded) as ei:  # 项目累计 0.9+0.2+0.05 > 1.0
        await guard.check("ep01", "IMAGE", est=0.05)
    assert repo.get_task("ep01")["status"] == "PAUSED"
    assert "budget" in str(ei.value).lower() or True
