from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_video.errors import PermanentError
from agent_video.media.ffmpeg import FFmpegRunner
from agent_video.pipeline.app_context import build_context
from agent_video.pipeline.orchestrator import Supervisor

from conftest import ScriptedLLM, make_settings, storyboard_response

pytestmark = pytest.mark.skipif(
    not FFmpegRunner().available, reason="本机无 ffmpeg/ffprobe，跳过集成测试"
)


def _ctx(tmp_project, settings, llm):
    return build_context(tmp_project, settings=settings, llm=llm)


@pytest.mark.asyncio
async def test_full_episode_end_to_end(tmp_project, settings):
    llm = ScriptedLLM([storyboard_response("ep01", 2)])
    ctx = _ctx(tmp_project, settings, llm)
    sup = Supervisor(ctx)
    try:
        created = await sup.create_episode("ep01", "雨夜重逢", chapter_text="章节正文内容……")
        assert created["scenes"] == 3 or created["scenes"] == 2
        assert created["scenes"] == 2
        assert ctx.repo.get_task("ep01")["status"] == "TEXT_DONE"
        assert ctx.paths.script_json_path("ep01").exists()

        # 未审核不能跑
        with pytest.raises(PermanentError):
            await sup.run_episode("ep01")

        sup.approve("ep01")
        result = await sup.run_episode("ep01")
        assert result["status"] == "DONE"
        outputs = result["outputs"]
        assert outputs is not None
        out_1080 = ctx.root / outputs["output_1080"]
        out_720 = ctx.root / outputs["output_720"]
        srt = ctx.root / outputs["srt"]
        ass = ctx.root / outputs["ass"]
        for p in (out_1080, out_720, srt, ass):
            assert p.exists() and p.stat().st_size > 0, p

        srt_text = srt.read_text(encoding="utf-8")
        assert "第1句台词" in srt_text
        assert "-->" in srt_text
        ass_text = ass.read_text(encoding="utf-8")
        assert "[V4+ Styles]" in ass_text
        assert "Narration" in ass_text  # 第二镜头有旁白

        dur = await ctx.runner.probe_duration(out_1080)
        scenes = ctx.repo.list_scenes("ep01")
        total_scene = sum(float(s["final_duration_sec"] or 0) for s in scenes)
        assert dur > 1.0
        assert abs(dur - total_scene) < 1.0

        # 产物齐全
        for s in scenes:
            sid = s["id"]
            assert ctx.repo.get_asset(sid, "image") is not None
            video = ctx.repo.get_asset(sid, "video")
            assert video is not None
            assert json.loads(video["meta_json"])["degraded"] is False
            tts = ctx.repo.get_asset(sid, "tts")
            assert tts is not None
            meta = json.loads(tts["meta_json"])
            scene_obj = json.loads(s["shot_json"])
            assert len(meta["line_timings"]) == len(scene_obj["dialogues"])
            assert tts["duration_sec"] == pytest.approx(float(s["final_duration_sec"]))
            # 来源元数据（大类 engine + 子类 model）写入 assets 列
            image_asset = ctx.repo.get_asset(sid, "image")
            assert (image_asset["provider"], image_asset["engine"], image_asset["model"]) == (
                "fake",
                "fake",
                "fake-image",
            )
            assert (video["provider"], video["engine"], video["model"]) == ("fake", "fake", "fake-video")
            assert (tts["provider"], tts["engine"], tts["model"]) == ("fake", "fake", "fake-tts")

        info = await ctx.runner.probe(out_1080)
        vstreams = [st for st in info["streams"] if st["codec_type"] == "video"]
        astreams = [st for st in info["streams"] if st["codec_type"] == "audio"]
        assert vstreams and astreams
        assert int(vstreams[0]["width"]) == settings.width
        assert int(vstreams[0]["height"]) == settings.height
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_kenburns_fallback_when_video_disabled(tmp_project):
    settings = make_settings(providers={
        "text": {"provider": "deepseek", "model": "deepseek-flash", "model_high": "", "api_key_env": "DEEPSEEK_API_KEY"},
        "image": {"chain": [{"provider": "fake", "concurrency": 2}]},
        "video": {"enabled": False, "chain": [], "fallback": "kenburns"},
        "tts": {"chain": [{"provider": "fake", "concurrency": 2}]},
    })
    llm = ScriptedLLM([storyboard_response("ep01", 1)])
    ctx = _ctx(tmp_project, settings, llm)
    sup = Supervisor(ctx)
    try:
        await sup.create_episode("ep01", "测试", chapter_text="正文")
        sup.approve("ep01")
        result = await sup.run_episode("ep01")
        assert result["status"] == "DONE"
        video = ctx.repo.get_asset("ep01_sc001", "video")
        meta = json.loads(video["meta_json"])
        assert meta["degraded"] is True
        assert "video.enabled=false" in meta["reason"]
        assert video["provider"] == "kenburns" and video["engine"] == "local"
        assert video["model"] == "KenBurns"
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_rerun_scene_with_provider_archives_history(tmp_project, settings):
    llm = ScriptedLLM([storyboard_response("ep01", 1)])
    ctx = _ctx(tmp_project, settings, llm)
    sup = Supervisor(ctx)
    try:
        await sup.create_episode("ep01", "测试", chapter_text="正文")
        sup.approve("ep01")
        assert (await sup.run_episode("ep01"))["status"] == "DONE"
        old_image = ctx.root / ctx.repo.get_asset("ep01_sc001", "image")["file_path"]
        assert old_image.exists()

        res = await sup.rerun_scene_with_provider("ep01_sc001", "IMAGE", "fake")
        assert res["status"] == "DONE"
        assert res["provider"] == "fake"
        assert res["archived"] and any("history/fake_" in p for p in res["archived"])
        assert (ctx.root / res["archived"][0]).exists()
        asset = ctx.repo.get_asset("ep01_sc001", "image")
        assert asset["provider"] == "fake" and asset["engine"] == "fake"
        assert ctx.repo.get_stage_state("ep01_sc001", "IMAGE")["status"] == "DONE"

        # 不在 chain 中的 provider：报错且不破坏现有产物
        with pytest.raises(PermanentError):
            await sup.rerun_scene_with_provider("ep01_sc001", "IMAGE", "not_exists")
        assert ctx.repo.get_asset("ep01_sc001", "image") is not None
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_cascade_edit_and_rerun(tmp_project, settings):
    llm = ScriptedLLM([storyboard_response("ep01", 1)])
    ctx = _ctx(tmp_project, settings, llm)
    sup = Supervisor(ctx)
    try:
        await sup.create_episode("ep01", "测试", chapter_text="正文")
        sup.approve("ep01")
        assert (await sup.run_episode("ep01"))["status"] == "DONE"

        scene = ctx.repo.get_scene_model("ep01_sc001")
        changed = scene.model_copy(update={"image_prompt": "a brand new cinematic prompt here"})
        assert sup.edit_scene("ep01_sc001", changed) is True
        assert ctx.repo.list_assets("ep01_sc001") == []
        assert ctx.repo.get_task("ep01")["approved_at"] is None

        # 级联后重新审核并重跑
        sup.approve("ep01")
        assert (await sup.run_episode("ep01"))["status"] == "DONE"
        assert ctx.repo.get_asset("ep01_sc001", "image") is not None

        # 单镜头重跑部分阶段
        stages = sup.rerun_scene("ep01_sc001", ["IMAGE", "VIDEO", "COMPOSE"])
        assert stages == ["IMAGE", "VIDEO", "COMPOSE"]
        assert ctx.repo.get_stage_state("ep01_sc001", "IMAGE")["status"] == "PENDING"
        assert ctx.repo.get_stage_state("ep01_sc001", "TTS")["status"] == "DONE"
        assert ctx.repo.get_asset("ep01_sc001", "image") is None
        assert (await sup.run_episode("ep01"))["status"] == "DONE"
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_recover_resets_running(tmp_project, settings):
    llm = ScriptedLLM([storyboard_response("ep01", 2)])
    ctx = _ctx(tmp_project, settings, llm)
    sup = Supervisor(ctx)
    try:
        await sup.create_episode("ep01", "测试", chapter_text="正文")
        ctx.repo.claim_scene_stage("ep01_sc001", "TTS")
        ctx.repo.claim_scene_stage("ep01_sc002", "TTS")
        n = sup.recover()
        assert n == 2
        assert ctx.repo.get_stage_state("ep01_sc001", "TTS")["status"] == "RETRYING"
        assert len(ctx.repo.pending_scene_ids("ep01", "TTS")) == 2
    finally:
        ctx.close()
