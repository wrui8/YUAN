from __future__ import annotations

import json

import pytest

from agent_video.errors import ContentValidationError
from agent_video.llm.client import LLMResponse
from agent_video.llm.text_engine import parse_scenes, storyboard
from agent_video.models.scene import Scene, normalize_scenes, scene_hash

from conftest import scene_json, storyboard_response


def test_parse_scenes_wrapper_and_normalization():
    raw = json.dumps(storyboard_response("ep02", 3))
    scenes = parse_scenes(raw, "ep02")
    assert [s.scene_index for s in scenes] == [1, 2, 3]
    assert [s.scene_id for s in scenes] == ["ep02_sc001", "ep02_sc002", "ep02_sc003"]
    assert all(s.episode_id == "ep02" for s in scenes)


def test_parse_scenes_accepts_top_level_array_and_fixes_ids():
    items = [scene_json(99, "ep09"), scene_json(5, "ep09")]
    items[0]["scene_id"] = "bad_id"
    scenes = parse_scenes(json.dumps(items), "ep09")
    assert [s.scene_index for s in scenes] == [1, 2]
    assert scenes[0].scene_id == "ep09_sc001"


def test_parse_scenes_rejects_invalid():
    with pytest.raises(ContentValidationError):
        parse_scenes("not json", "ep01")
    with pytest.raises(ContentValidationError):
        parse_scenes(json.dumps({"scenes": []}), "ep01")
    bad = scene_json(1)
    bad["shot_type"] = "drone_shot"
    with pytest.raises(ContentValidationError):
        parse_scenes(json.dumps({"scenes": [bad]}), "ep01")
    bad2 = scene_json(1)
    bad2["image_prompt"] = "   "
    with pytest.raises(ContentValidationError):
        parse_scenes(json.dumps({"scenes": [bad2]}), "ep01")


def test_scene_hash_stable_and_normalize():
    a = Scene.model_validate(scene_json(1))
    b = Scene.model_validate(scene_json(1))
    assert scene_hash(a) == scene_hash(b)
    c = Scene.model_validate({**scene_json(1), "image_prompt": "different prompt here"})
    assert scene_hash(a) != scene_hash(c)
    normalized = normalize_scenes([c, a], "ep01")
    assert [s.scene_index for s in normalized] == [1, 2]
    assert [s.scene_id for s in normalized] == ["ep01_sc001", "ep01_sc002"]


@pytest.mark.asyncio
async def test_storyboard_repair_loop():
    class RepairLLM:
        def __init__(self):
            self.calls = 0

        async def chat(self, messages, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(content="{broken json", usage={"prompt_tokens": 10, "completion_tokens": 5})
            return LLMResponse(
                content=json.dumps(storyboard_response("ep01", 2), ensure_ascii=False),
                usage={"prompt_tokens": 10, "completion_tokens": 5},
            )

    llm = RepairLLM()
    scenes = await storyboard(llm, task_id="ep01", episode_id="ep01", chapter_text="章节正文")
    assert len(scenes) == 2
    assert llm.calls == 2


@pytest.mark.asyncio
async def test_storyboard_raises_after_retries():
    class BadLLM:
        async def chat(self, messages, **kwargs):
            return LLMResponse(content="oops")

    with pytest.raises(ContentValidationError):
        await storyboard(BadLLM(), task_id="ep01", episode_id="ep01", chapter_text="x", max_attempts=2)
