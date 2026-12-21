from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from agent_video.api import create_app
from agent_video.errors import PermanentError
from agent_video.media.ffmpeg import FFmpegRunner
from agent_video.pipeline.app_context import build_context
from agent_video.pipeline.orchestrator import Supervisor

from conftest import ScriptedLLM, storyboard_response


@pytest.mark.asyncio
async def test_one_chapter_split_into_two_episodes(tmp_project, settings):
    llm = ScriptedLLM([storyboard_response("ep01", 2), storyboard_response("ep02", 1)])
    ctx = build_context(tmp_project, settings=settings, llm=llm)
    sup = Supervisor(ctx)
    try:
        ch = await sup.create_chapter("ch01", title="第一章 雨夜", summary="男主雨夜重逢", text="正文" * 40, generate=False)
        assert ch["chapter_no"] == 1
        r1 = await sup.storyboard_chapter("ch01", "ep01", summary="上集", part_no=1, range_start=0, range_end=40)
        r2 = await sup.storyboard_chapter("ch01", "ep02", summary="下集", part_no=2, range_start=40, range_end=80)
        assert r1["scenes"] == 2 and r2["scenes"] == 1
        assert ctx.repo.get_task("ep01")["status"] == "TEXT_DONE"
        assert ctx.repo.get_task("ep02")["status"] == "TEXT_DONE"
        used = ctx.repo.list_chapter_episodes("ch01")
        assert {u["episode_id"] for u in used} == {"ep01", "ep02"}
        script = json.loads(ctx.paths.script_json_path("ep02").read_text(encoding="utf-8"))
        assert script["source_chapters"][0]["chapter_id"] == "ch01"
        assert script["source_chapters"][0]["range_start"] == 40
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_multi_chapters_combined_into_one_episode(tmp_project, settings):
    llm = ScriptedLLM([storyboard_response("ep01", 2)])
    ctx = build_context(tmp_project, settings=settings, llm=llm)
    sup = Supervisor(ctx)
    try:
        await sup.create_chapter("ch01", title="第一章", summary="a", text="第一章内容", generate=False)
        await sup.create_chapter("ch02", title="第二章", summary="b", text="第二章内容", generate=False)
        res = await sup.storyboard_chapter(["ch01", "ch02"], "ep01", summary="合章")
        assert res["scenes"] == 2
        script = json.loads(ctx.paths.script_json_path("ep01").read_text(encoding="utf-8"))
        assert [c["chapter_id"] for c in script["source_chapters"]] == ["ch01", "ch02"]
        assert "第一章内容" in script["chapter_text"] and "第二章内容" in script["chapter_text"]
        assert ctx.repo.episode_source_text("ep01") == "第一章内容\n\n第二章内容"
        with pytest.raises(PermanentError):  # 该集已有分镜，不允许重复生成
            await sup.storyboard_chapter(["ch01"], "ep01")
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_create_episode_auto_creates_linked_chapter(tmp_project, settings):
    llm = ScriptedLLM([storyboard_response("ep01", 1)])
    ctx = build_context(tmp_project, settings=settings, llm=llm)
    sup = Supervisor(ctx)
    try:
        await sup.create_episode("ep01", "概要", chapter_text="正文内容")
        chapters = ctx.repo.list_chapters(settings.project_name)
        assert len(chapters) == 1 and chapters[0]["text"] == "正文内容"
        links = ctx.repo.list_episode_chapters("ep01")
        assert links[0]["chapter_id"] == chapters[0]["id"]
    finally:
        ctx.close()


def _client(tmp_project, settings, responses):
    llm = ScriptedLLM(responses)
    ctx = build_context(tmp_project, settings=settings, llm=llm)
    return TestClient(create_app(ctx)), ctx


def test_api_chapters_and_storyboard(tmp_project, settings):
    c, ctx = _client(tmp_project, settings, [storyboard_response("ep01", 2)])
    try:
        r = c.post(
            "/api/chapters",
            json={"title": "第一章", "summary": "雨夜重逢", "text": "正文内容……", "generate": False},
        )
        assert r.status_code == 200, r.text
        cid = r.json()["id"]
        assert cid == "ch01"
        lst = c.get("/api/chapters").json()
        assert lst[0]["id"] == "ch01" and lst[0]["used_in"] == [] and "text" not in lst[0]
        r = c.put(f"/api/chapters/{cid}", json={"title": "第一章 雨夜", "status": "FINAL"})
        assert r.status_code == 200 and r.json()["title"] == "第一章 雨夜"
        r = c.post(f"/api/chapters/{cid}/storyboard", json={"episode_id": "ep07", "summary": "上集"})
        assert r.status_code == 200, r.text
        assert r.json()["task_id"] == "ep07" and r.json()["scenes"] == 2
        detail = c.get("/api/episodes/ep07").json()
        assert detail["chapters"][0]["chapter_id"] == cid
        assert c.get("/api/chapters").json()[0]["used_in"][0]["episode_id"] == "ep07"
    finally:
        ctx.close()


@pytest.mark.skipif(not FFmpegRunner().available, reason="需要 ffmpeg")
def test_api_stage_scoped_run_without_approval(tmp_project, settings):
    c, ctx = _client(tmp_project, settings, [storyboard_response("ep01", 2)])
    try:
        r = c.post("/api/episodes", json={"task_id": "ep01", "summary": "s", "chapter_text": "正文"})
        assert r.status_code == 200, r.text
        # 阶段级运行（声/图模块独立运行）无需先过审核门
        r = c.post("/api/episodes/ep01/run", json={"stages": ["TTS"]})
        assert r.status_code == 200, r.text
        assert ctx.repo.get_stage_state("ep01_sc001", "TTS")["status"] == "DONE"
        assert ctx.repo.get_stage_state("ep01_sc001", "IMAGE")["status"] == "PENDING"
        # 一条龙（整集）仍需审核
        r = c.post("/api/episodes/ep01/run")
        assert r.status_code == 400
        # 单独跑图
        r = c.post("/api/episodes/ep01/run", json={"stages": ["IMAGE"]})
        assert r.status_code == 200, r.text
        assert ctx.repo.get_stage_state("ep01_sc001", "IMAGE")["status"] == "DONE"
        assert ctx.repo.get_stage_state("ep01_sc001", "VIDEO")["status"] == "PENDING"
    finally:
        ctx.close()


def test_api_delete_chapter(tmp_project, settings):
    c, ctx = _client(tmp_project, settings, [])
    try:
        r = c.post("/api/chapters", json={"title": "临时章", "summary": "s", "text": "正文", "generate": False})
        assert r.status_code == 200, r.text
        cid = r.json()["id"]
        r = c.delete(f"/api/chapters/{cid}")
        assert r.status_code == 200, r.text
        assert r.json()["deleted"] == cid
        assert c.get(f"/api/chapters/{cid}").status_code == 404
        assert c.get("/api/chapters").json() == []
        # 重复删除 -> 400
        assert c.delete(f"/api/chapters/{cid}").status_code == 400
    finally:
        ctx.close()


def test_api_export_chapter_txt_and_episode_zip(tmp_project, settings):
    import io
    import zipfile

    c, ctx = _client(tmp_project, settings, [storyboard_response("ep01", 2)])
    try:
        r = c.post("/api/chapters", json={"title": "第一章 雨夜", "summary": "s", "text": "第一章正文内容", "generate": False})
        assert r.status_code == 200, r.text
        cid = r.json()["id"]
        r = c.get(f"/api/chapters/{cid}/export")
        assert r.status_code == 200
        assert "第一章正文内容" in r.text
        assert "attachment" in r.headers.get("content-disposition", "")

        r = c.post("/api/episodes", json={"task_id": "ep01", "summary": "雨夜", "chapter_text": "正文"})
        assert r.status_code == 200, r.text
        r = c.get("/api/episodes/ep01/export")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/zip")
        zf = zipfile.ZipFile(io.BytesIO(r.content))
        assert "script.json" in zf.namelist()

        assert c.get("/api/chapters/nope/export").status_code == 404
        assert c.get("/api/episodes/nope/export").status_code == 404
    finally:
        ctx.close()
