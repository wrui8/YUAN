from __future__ import annotations

import sqlite3

import pytest

from agent_video.db import Database, Repo, migrate
from agent_video.models.scene import Scene
from agent_video.util import now_iso

from conftest import scene_json


@pytest.fixture
def repo(tmp_path):
    db = Database(tmp_path / "tasks.db")
    migrate(db)
    r = Repo(db)
    r.create_task("ep01", "proj", budget_limit=100.0)
    scenes = [Scene.model_validate(scene_json(1)), Scene.model_validate(scene_json(2))]
    scenes = [Scene.model_validate({**s.model_dump(), "scene_id": f"ep01_sc{i:03d}", "scene_index": i, "episode_id": "ep01"}) for i, s in enumerate(scenes, 1)]
    r.add_scenes("ep01", scenes)
    yield r
    db.close()


def test_migrate_idempotent(tmp_path):
    db = Database(tmp_path / "x.db")
    migrate(db)
    migrate(db)
    assert db.scalar("SELECT COUNT(*) FROM sqlite_master WHERE type='table'") > 4
    db.close()


def test_claim_and_stage_flow(repo):
    assert repo.pending_scene_ids("ep01", "TTS") == ["ep01_sc001", "ep01_sc002"]
    assert repo.claim_scene_stage("ep01_sc001", "TTS") is True
    assert repo.claim_scene_stage("ep01_sc001", "TTS") is False  # 不能重复领取
    assert repo.pending_scene_ids("ep01", "TTS") == ["ep01_sc002"]
    repo.mark_stage_done("ep01_sc001", "TTS")
    assert repo.get_stage_state("ep01_sc001", "TTS")["status"] == "DONE"
    assert repo.get_scene("ep01_sc001")["status"] == "TTS_DONE"
    assert repo.stage_has_unfinished("ep01", "TTS") is True
    repo.claim_scene_stage("ep01_sc002", "TTS")
    repo.mark_stage_done("ep01_sc002", "TTS")
    assert repo.stage_has_unfinished("ep01", "TTS") is False


def test_retry_counting_to_manual(repo):
    s = "ep01_sc001"
    assert repo.claim_scene_stage(s, "IMAGE")
    assert repo.record_stage_failure(s, "IMAGE", "boom 1", max_retry=3) == "RETRYING"
    assert repo.claim_scene_stage(s, "IMAGE")
    assert repo.record_stage_failure(s, "IMAGE", "boom 2", max_retry=3) == "RETRYING"
    assert repo.claim_scene_stage(s, "IMAGE")
    assert repo.record_stage_failure(s, "IMAGE", "boom 3", max_retry=3) == "FAILED_MANUAL"
    st = repo.get_stage_state(s, "IMAGE")
    assert st["retry_count"] == 3
    assert st["status"] == "FAILED_MANUAL"
    assert repo.pending_scene_ids("ep01", "IMAGE") == ["ep01_sc002"]


def test_reset_running_states(repo):
    repo.claim_scene_stage("ep01_sc001", "TTS")
    repo.create_run("r1", "ep01", "TEXT", "CriticAgent", "deepseek-flash")
    n = repo.reset_running_states()
    assert n == 1
    assert repo.get_stage_state("ep01_sc001", "TTS")["status"] == "RETRYING"
    assert repo.get_run("r1")["status"] == "FAILED"


def test_cascade_invalidation_on_edit(repo):
    sid = "ep01_sc001"
    repo.approve_task("ep01")
    repo.claim_scene_stage(sid, "TTS")
    repo.mark_stage_done(sid, "TTS")
    repo.upsert_asset(sid, "tts", "episodes/ep01/audio/ep01_sc001_vo.wav", duration_sec=2.0)
    repo.upsert_asset(sid, "image", "episodes/ep01/images/ep01_sc001.png")
    current = repo.get_scene_model(sid)

    # 内容不变：不触发
    assert repo.apply_scene_edit(sid, current) is False
    assert repo.get_asset(sid, "tts") is not None

    changed = current.model_copy(update={"image_prompt": "a totally new prompt for the scene"})
    assert repo.apply_scene_edit(sid, changed) is True
    assert repo.list_assets(sid) == []
    assert repo.get_stage_state(sid, "TTS")["status"] == "PENDING"
    assert repo.get_stage_state(sid, "COMPOSE")["status"] == "PENDING"
    assert repo.get_scene(sid)["status"] == "PENDING"
    assert repo.get_task("ep01")["approved_at"] is None  # 撤销审核


def test_assets_and_cache_and_events(repo):
    repo.upsert_asset("ep01_sc001", "image", "a.png", meta={"k": 1})
    repo.upsert_asset("ep01_sc001", "image", "b.png")
    assert repo.get_asset("ep01_sc001", "image")["file_path"] == "b.png"
    repo.upsert_asset("ep01_sc001", "tts_line", "d01.wav", variant="d01", duration_sec=1.0)
    repo.upsert_asset("ep01_sc001", "tts_line", "d02.wav", variant="d02", duration_sec=1.0)
    assert len(repo.list_assets("ep01_sc001")) == 3
    repo.put_cache("k1", "tts", "cache/tts/k1.wav")
    assert repo.get_cache("k1")["file_path"] == "cache/tts/k1.wav"
    eid = repo.add_event("task.status", {"status": "TEXT_DONE"}, task_id="ep01")
    evs = repo.list_events_after(0, task_id="ep01")
    assert evs[-1]["id"] == eid


def test_asset_provider_columns(repo):
    repo.upsert_asset(
        "ep01_sc001", "image", "a.png", provider="comfyui", model="sdxl", engine="local"
    )
    a = repo.get_asset("ep01_sc001", "image")
    assert (a["provider"], a["model"], a["engine"]) == ("comfyui", "sdxl", "local")
    repo.upsert_asset(
        "ep01_sc001", "image", "b.png", provider="wanxiang", model="wanx2.1-t2i-turbo", engine="external"
    )
    b = repo.get_asset("ep01_sc001", "image")
    assert (b["provider"], b["engine"]) == ("wanxiang", "external")


def test_canon_facts_conflict_and_search(repo):
    r1 = repo.add_canon_fact("proj", "男主", "左眼有疤", "true", "ep01_sc001")
    assert r1["conflict"] is False and r1["status"] == "CONFIRMED"
    r2 = repo.add_canon_fact("proj", "男主", "左眼有疤", "false", "ep01_sc002")
    assert r2["conflict"] is True and r2["status"] == "CONFLICT"
    # 短查询走 LIKE 回退
    assert len(repo.search_canon("proj", "男主")) >= 1
    # 长查询走 FTS5 trigram
    hits = repo.search_canon("proj", "左眼有疤")
    assert any(h["predicate"] == "左眼有疤" for h in hits)


def test_prompt_versions_and_api_calls(repo):
    v1 = repo.ensure_prompt_version("CriticAgent", "prompt A")
    assert v1 == 1
    assert repo.ensure_prompt_version("CriticAgent", "prompt A") == 1  # 同内容复用
    assert repo.ensure_prompt_version("CriticAgent", "prompt B") == 2
    assert repo.get_active_prompt("CriticAgent")["version"] == 2
    repo.record_api_call("ep01", "ep01_sc001", "TEXT", "deepseek", "deepseek-flash", tokens_in=100, tokens_out=20, cost_est=0.5)
    assert repo.get_task("ep01")["cost_actual"] == pytest.approx(0.5)
    rows = repo.cost_summary("stage")
    assert rows[0]["key"] == "TEXT" and rows[0]["cost"] == pytest.approx(0.5)
