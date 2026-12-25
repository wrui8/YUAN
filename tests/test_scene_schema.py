from __future__ import annotations

import json

import pytest

from agent_video.errors import ContentValidationError
from agent_video.llm.client import LLMResponse
from agent_video.llm.text_engine import (
    GLOBAL_KEY,
    generate_chapter,
    parse_locks,
    parse_scenes,
    storyboard,
    validate_and_fix,
)
from agent_video.models.scene import Scene, normalize_scenes, scene_hash

from conftest import ScriptedLLM, scene_json, storyboard_response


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


# ---------------------------------------------------------------- 设定锁（P1/P2）

LOCK_CONTEXT = """【作品名】雨夜重逢
【写作铁律（必须遵守）】
1. 不出现真实品牌
【角色设定（不可更改）】
- 林深（主角）：外貌=黑色短发；性格=冷淡；说话风格/口癖=短句；常服=黑色风衣；背景=侦探；其他服饰=校服；英文外貌=short black hair；英文服饰=black trench coat
【本集大纲】第1集《雨夜》（必须覆盖全部要点）
- B1 雨夜重逢
- B2 真相浮现
"""


def _lock_scene(
    idx: int = 1,
    *,
    char_name: str = "林深",
    costume: str = "黑色风衣",
    speaker: str | None = "林深",
    beats: list[str] | None = None,
) -> dict:
    return {
        "episode_id": "ep01",
        "scene_index": idx,
        "scene_id": f"ep01_sc{idx:03d}",
        "duration_sec": 3,
        "shot_type": "medium_shot",
        "camera_move": "slow_pan_right",
        "characters": [{"name": char_name, "pose": "站立", "expression": "平静", "costume": costume}],
        "scene_description": "雨夜街道",
        "image_prompt": "young man in black trench coat on a rainy street, short black hair, neon lights",
        "dialogues": [{"speaker": speaker, "type": "dialogue", "emotion": "平静", "text": f"第{idx}句"}],
        "covered_beats": beats if beats is not None else ["B1", "B2"],
    }


def test_parse_locks_from_context():
    locks = parse_locks(LOCK_CONTEXT)
    assert list(locks.characters) == ["林深"]
    lock = locks.characters["林深"]
    assert lock.default_costume == "黑色风衣"
    assert lock.allowed_costumes == ["黑色风衣", "校服"]
    assert lock.appearance_en == "short black hair"
    assert lock.costume_en == "black trench coat"
    assert locks.beats == ["B1", "B2"]
    assert parse_locks("").active is False
    # 追加的 [角色] 卡在【角色设定】段末尾也能解析；审校问题清单不被误识别
    more = LOCK_CONTEXT + "[角色] 苏晚：定位=女主；外貌=长发；口癖=轻声；服饰=白色连衣裙\n【上次审校问题清单】\n- [medium] 镜头太少（建议：补充镜头）\n"
    locks2 = parse_locks(more)
    assert set(locks2.characters) == {"林深", "苏晚"}
    assert locks2.characters["苏晚"].default_costume == "白色连衣裙"
    tail_chars = "【角色设定（不可更改）】\n- 林深（主角）：外貌=黑短发；常服=黑色风衣\n[角色] 苏晚：定位=女主；服饰=白色连衣裙"
    assert set(parse_locks(tail_chars).characters) == {"林深", "苏晚"}


def test_validate_and_fix_autofix_costume_and_speaker():
    locks = parse_locks(LOCK_CONTEXT)
    sc1 = Scene.model_validate(_lock_scene(1, costume=""))
    sc2 = Scene.model_validate(_lock_scene(2, costume="白色外套"))
    sc3 = Scene.model_validate(_lock_scene(3, speaker="林深"))
    sc3.characters = []  # speaker 是已知角色 -> 自动补入 characters
    res = validate_and_fix([sc1, sc2, sc3], locks)
    assert sc1.characters[0].costume == "黑色风衣"  # 空 costume 补默认
    assert sc2.characters[0].costume == "黑色风衣"  # 与角色卡不一致改回
    assert [c.name for c in sc3.characters] == ["林深"]
    assert sc3.characters[0].costume == "黑色风衣"
    assert res.issues == {}
    assert len(res.fixed) >= 3


def test_validate_and_fix_reports_unknown_character_and_missing_beats():
    locks = parse_locks(LOCK_CONTEXT)
    sc1 = Scene.model_validate(_lock_scene(1, char_name="神秘人", speaker="神秘人", beats=["B1"]))
    sc2 = Scene.model_validate(_lock_scene(2, beats=["B1"]))
    res = validate_and_fix([sc1, sc2], locks)
    assert any("不在角色卡名单" in e for e in res.issues["ep01_sc001"])
    assert res.issues.get("ep01_sc002") is None
    assert GLOBAL_KEY in res.issues and "B2" in res.issues[GLOBAL_KEY][0]


def test_validate_and_fix_image_prompt_anchor():
    locks = parse_locks(LOCK_CONTEXT)
    sc = Scene.model_validate(_lock_scene(1))
    sc.image_prompt = "a man standing in the rain at night"
    res = validate_and_fix([sc], locks)
    assert res.issues == {}
    assert "short black hair" in sc.image_prompt
    assert "black trench coat" in sc.image_prompt
    assert any("英文锚点" in f for f in res.fixed)


@pytest.mark.asyncio
async def test_storyboard_partial_regeneration_on_lock_issue():
    bad = {"scenes": [_lock_scene(1, char_name="神秘人", speaker="林深"), _lock_scene(2)]}
    fixed = {"scenes": [_lock_scene(1)]}
    llm = ScriptedLLM([bad, fixed])
    scenes = await storyboard(llm, task_id="ep01", episode_id="ep01", chapter_text="正文", context=LOCK_CONTEXT)
    assert len(llm.calls) == 2
    assert len(scenes) == 2
    assert scenes[0].characters[0].name == "林深"
    assert scenes[1].scene_id == "ep01_sc002"
    first_user = llm.calls[0]["messages"][1]["content"]
    assert "输出前逐条自检" in first_user
    second_user = llm.calls[1]["messages"][1]["content"]
    assert "scenes_to_fix" in second_user and "神秘人" in second_user


@pytest.mark.asyncio
async def test_storyboard_missing_beats_regenerates_full():
    first = {"scenes": [_lock_scene(1, beats=["B1"]), _lock_scene(2, beats=["B1"])]}
    second = {"scenes": [_lock_scene(1, beats=["B1"]), _lock_scene(2, beats=["B2"])]}
    llm = ScriptedLLM([first, second])
    scenes = await storyboard(llm, task_id="ep01", episode_id="ep01", chapter_text="正文", context=LOCK_CONTEXT)
    assert len(llm.calls) == 2
    assert len(scenes) == 2
    second_user = llm.calls[1]["messages"][1]["content"]
    assert "请整体修正" in second_user and "B2" in second_user


@pytest.mark.asyncio
async def test_generate_chapter_includes_self_check_tail():
    llm = ScriptedLLM(["正文内容"])
    text = await generate_chapter(llm, task_id="ch01", episode_id="ch01", summary="概要", context=LOCK_CONTEXT)
    assert text == "正文内容"
    user = llm.calls[0]["messages"][1]["content"]
    assert "输出前逐条自检" in user and "B1" in user


@pytest.mark.asyncio
async def test_generate_chapter_critic_revise_loop():
    llm = ScriptedLLM(
        [
            "初稿正文。",
            {"verdict": "revise", "issues": [{"severity": "high", "message": "林深台词不符口癖", "suggestion": "改短句"}]},
            "修订后的正文。",
            {"verdict": "pass", "issues": []},
        ]
    )
    text = await generate_chapter(llm, task_id="ch01", episode_id="ch01", summary="概要", context=LOCK_CONTEXT)
    assert text == "修订后的正文。"
    assert len(llm.calls) == 4
    assert "林深台词不符口癖" in llm.calls[2]["messages"][1]["content"]


@pytest.mark.asyncio
async def test_storyboard_chunks_long_chapter():
    from agent_video.llm.text_engine import _split_chapter_blocks

    long_text = "".join(
        f"第{i}句，雨夜霓虹下的重逢让人心头发紧，他握紧伞柄一步步走近。" for i in range(1, 40)
    )
    blocks = _split_chapter_blocks(long_text)
    assert len(blocks) >= 2
    llm = ScriptedLLM([storyboard_response("ep01", 2) for _ in blocks])
    scenes = await storyboard(llm, task_id="ep01", episode_id="ep01", chapter_text=long_text)
    assert len(llm.calls) == len(blocks)
    assert len(scenes) == 2 * len(blocks)
    assert [s.scene_index for s in scenes] == list(range(1, 2 * len(blocks) + 1))
    assert scenes[0].scene_id == "ep01_sc001"
    assert f"第1/{len(blocks)}块" in llm.calls[0]["messages"][1]["content"]
    assert "上一块最后镜头摘要" in llm.calls[1]["messages"][1]["content"]


@pytest.mark.asyncio
async def test_review_scenes_thinking_fallback_on_empty():
    from agent_video.llm.text_engine import review_scenes

    class FallbackLLM:
        def __init__(self):
            self.kwargs: list[dict] = []

        async def chat(self, messages, **kwargs):
            self.kwargs.append(kwargs)
            if kwargs.get("high_quality"):
                return LLMResponse(content="", usage={"prompt_tokens": 1, "completion_tokens": 0})
            return LLMResponse(content=json.dumps({"verdict": "pass", "issues": []}))

    llm = FallbackLLM()
    report = await review_scenes(llm, task_id="ep01", payload="{}")
    assert report["verdict"] == "pass"
    assert llm.kwargs[0].get("high_quality") is True
    assert not llm.kwargs[1].get("high_quality")
    # 冷却期内下一次调用直接走非思考模式，不再空耗一次 thinking 调用
    report2 = await review_scenes(llm, task_id="ep01", payload="{}")
    assert report2["verdict"] == "pass"
    assert len(llm.kwargs) == 3
    assert not llm.kwargs[2].get("high_quality")

