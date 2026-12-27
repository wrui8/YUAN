from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from agent_video.agents.memory import ContextBuilder
from agent_video.api import create_app
from agent_video.pipeline.app_context import build_context
from agent_video.storage.bible import ProjectBible, bible_to_text, load_bible, save_bible

from conftest import ScriptedLLM


def test_bible_save_syncs_char_cards(tmp_project, settings):
    ctx = build_context(tmp_project, settings=settings, llm=ScriptedLLM())
    try:
        bible = ProjectBible.model_validate({
            "title": "雨夜重逢", "genre": "都市悬疑", "worldview": "霓虹都市……", "rules": ["不出现真实品牌"],
            "characters": [
                {"name": "男主", "role": "主角", "appearance": "黑色短发", "personality": "冷淡",
                 "speech_style": "短句", "voice_type": "male_young"},
                {"name": "女主", "role": "女主", "appearance": "蓝色雨伞", "voice_type": "female_young"},
            ],
            "outline": {"overall": "三年后重逢",
                        "chapters": [{"chapter_no": 1, "title": "雨夜", "summary": "男主在霓虹街头遇见失踪三年的她"}]},
        })
        save_bible(ctx.paths, bible)
        assert (tmp_project / "bible.json").exists()
        card = json.loads(ctx.paths.char_card_path("男主").read_text(encoding="utf-8"))
        assert card["name"] == "男主" and card["speech_style"] == "短句" and card["voice_type"] == "male_young"
        assert ctx.paths.character_base_dir("女主").exists()
        loaded = load_bible(ctx.paths)
        assert loaded.title == "雨夜重逢" and len(loaded.characters) == 2
        assert loaded.outline.chapters[0].chapter_no == 1
        txt = bible_to_text(loaded)
        assert "霓虹都市" in txt and "男主" in txt and "雨夜" in txt
    finally:
        ctx.close()


def test_bible_load_falls_back_to_char_cards(tmp_project, settings):
    ctx = build_context(tmp_project, settings=settings, llm=ScriptedLLM())
    try:
        card_path = ctx.paths.char_card_path("男主")
        card_path.parent.mkdir(parents=True, exist_ok=True)
        card_path.write_text(json.dumps({"name": "男主", "appearance": "黑发", "voice_type": "male_young"}, ensure_ascii=False), encoding="utf-8")
        bible = load_bible(ctx.paths)
        assert len(bible.characters) == 1 and bible.characters[0].name == "男主"
    finally:
        ctx.close()


def test_context_builder_injects_bible_and_episode_outline(tmp_project, settings):
    ctx = build_context(tmp_project, settings=settings, llm=ScriptedLLM())
    try:
        bible = ProjectBible.model_validate({
            "title": "雨夜重逢",
            "worldview": "近未来霓虹都市世界观",
            "outline": {"chapters": [{"chapter_no": 1, "title": "雨夜", "summary": "男主在霓虹街头遇见失踪三年的她"}]},
            "characters": [{"name": "男主", "appearance": "黑发"}],
        })
        save_bible(ctx.paths, bible)
        text = ContextBuilder(ctx.repo, settings, ctx.paths).project_context(episode_id="ep01")
        assert "近未来霓虹都市世界观" in text
        assert "男主在霓虹街头遇见失踪三年的她" in text
        assert "【本章大纲】" in text
    finally:
        ctx.close()


def _client(tmp_project, settings, responses):
    ctx = build_context(tmp_project, settings=settings, llm=ScriptedLLM(responses))
    return TestClient(create_app(ctx)), ctx


def test_bible_api_get_put_draft(tmp_project, settings):
    draft = {
        "title": "AI 草案", "genre": "都市", "logline": "一句话",
        "worldview": "草案世界观", "characters": [{"name": "男主", "role": "主角", "appearance": "黑发"}],
        "outline": {"overall": "总纲", "chapters": [{"chapter_no": 1, "title": "第一章", "summary": "概要"}]},
    }
    c, ctx = _client(tmp_project, settings, [draft])
    try:
        r = c.post("/api/bible/draft", json={"premise": "雨夜重逢的都市悬疑"})
        assert r.status_code == 200, r.text
        assert r.json()["title"] == "AI 草案"
        r = c.put("/api/bible", json=r.json())
        assert r.status_code == 200, r.text
        assert (tmp_project / "bible.json").exists()
        assert ctx.paths.char_card_path("男主").exists()
        g = c.get("/api/bible").json()
        assert g["worldview"] == "草案世界观" and g["outline"]["chapters"][0]["title"] == "第一章"
    finally:
        ctx.close()


def test_voice_profiles_fallback_for_new_types(tmp_path):
    from agent_video.models.character import VoiceProfiles

    p = tmp_path / "voice_profiles.json"
    p.write_text(
        json.dumps(
            {
                "default": {"provider": "local_tts", "voice_id": "zf_xiaoxiao"},
                "male_young": {"provider": "local_tts", "voice_id": "zm_yunxi"},
                "female_young": {"provider": "local_tts", "voice_id": "zf_xiaoxiao"},
                "narrator": {"provider": "local_tts", "voice_id": "zf_xiaobei"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    vp = VoiceProfiles.load(p)
    assert vp.get("male_old").voice_id == "zm_yunxi"  # 老年男 -> 回退青年男
    assert vp.get("male_middle").voice_id == "zm_yunxi"
    assert vp.get("female_teen").voice_id == "zf_xiaoxiao"  # 少女 -> 回退青年女
    assert vp.get("narrator").voice_id == "zf_xiaobei"
    assert vp.get("unknown_type").voice_id == "zf_xiaoxiao"  # 未知 -> default


def test_parse_outline_chapters_from_overall():
    from agent_video.storage.bible import parse_outline_chapters

    text = "第1集《云门初启》 第一句。第二句。\n\n第2章《莫心初鸣》 开始。\n第10章《认主》 终局。"
    chs = parse_outline_chapters(text)
    assert [c.chapter_no for c in chs] == [1, 2, 10]
    assert chs[0].title == "云门初启" and "第一句" in chs[0].summary
    assert chs[1].title == "莫心初鸣"
    assert parse_outline_chapters("没有分章标记") == []
    chs2 = parse_outline_chapters("第1章：雨夜\n正文一。\n第2章 无标题概要")
    assert chs2[0].title == "雨夜" and "正文一" in chs2[0].summary
    assert chs2[1].chapter_no == 2 and chs2[1].summary == "无标题概要"


def test_outline_legacy_episodes_migrates_to_chapters():
    b = ProjectBible.model_validate(
        {"outline": {"episodes": [{"ep_no": 3, "title": "旧集", "summary": "旧概要"}]}}
    )
    assert [(c.chapter_no, c.title) for c in b.outline.chapters] == [(3, "旧集")]
    dumped = b.model_dump(mode="json")
    assert "episodes" not in dumped["outline"]
    assert dumped["outline"]["chapters"][0]["chapter_no"] == 3


def test_api_parse_outline_endpoint(tmp_project, settings):
    c, ctx = _client(tmp_project, settings, [])
    try:
        r = c.post("/api/bible/parse-outline", json={"text": "第1章《云门初启》 开篇。\n第2章《莫心初鸣》 继续。"})
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["count"] == 2
        assert [e["chapter_no"] for e in d["chapters"]] == [1, 2]
        assert d["chapters"][0]["title"] == "云门初启"
    finally:
        ctx.close()


def test_episode_beats_ignores_quote_residue():
    from agent_video.storage.bible import _episode_beats

    beats = _episode_beats("良一深拜入米威门下。米威说：“舍，从今日起你归我管。”章末，莫心自鸣。")
    assert beats == ["良一深拜入米威门下", "米威说：“舍，从今日起你归我管", "章末，莫心自鸣"]


def test_context_builder_injects_prev_chapter_and_foreshadow(tmp_project, settings):
    ctx = build_context(tmp_project, settings=settings, llm=ScriptedLLM())
    try:
        ctx.repo.create_chapter("ch01", settings.project_name, title="第一章", summary="s", text="第一章正文结尾内容。")
        ctx.repo.add_canon_fact(settings.project_name, "铜铃", "伏笔", "庙里的铜铃来历不明")
        ctx.repo.add_canon_fact(settings.project_name, "林深", "常服", "黑色风衣")
        text = ContextBuilder(ctx.repo, settings, ctx.paths).project_context(lore_query="q")
        assert "[上一章结尾]《第一章》" in text and "第一章正文结尾内容" in text
        assert "[未回收伏笔] 铜铃：庙里的铜铃来历不明" in text
        # 续写当前章时排除自身，不把本章当"上一章"
        text2 = ContextBuilder(ctx.repo, settings, ctx.paths).project_context(
            lore_query="q", chapter_id="ch01"
        )
        assert "[上一章结尾]" not in text2
        # 伏笔回收后不再出现
        assert ctx.repo.resolve_foreshadow(settings.project_name, "铜铃") == 1
        assert ctx.repo.open_foreshadow(settings.project_name) == []
    finally:
        ctx.close()


@pytest.mark.asyncio
async def test_ensure_character_anchors_fills_bible(tmp_project, settings):
    from agent_video.agents.bible_draft import ensure_character_anchors
    from agent_video.storage.bible import ProjectBible, load_bible, save_bible

    llm = ScriptedLLM(
        [
            {
                "characters": [
                    {
                        "name": "男主",
                        "appearance_en": "young man with short black hair",
                        "costume_en": "black trench coat",
                    }
                ]
            }
        ]
    )
    ctx = build_context(tmp_project, settings=settings, llm=llm)
    try:
        save_bible(
            ctx.paths,
            ProjectBible.model_validate(
                {
                    "title": "雨夜重逢",
                    "characters": [
                        {"name": "男主", "role": "主角", "appearance": "黑色短发", "default_costume": "黑色风衣"}
                    ],
                }
            ),
        )
        updated = await ensure_character_anchors(ctx.llm, ctx.paths)
        assert updated == ["男主"]
        loaded = load_bible(ctx.paths)
        assert loaded.characters[0].appearance_en == "young man with short black hair"
        assert loaded.characters[0].costume_en == "black trench coat"
        card = json.loads(ctx.paths.char_card_path("男主").read_text(encoding="utf-8"))
        assert card["appearance_en"] == "young man with short black hair"
        assert "英文外貌=young man with short black hair" in bible_to_text(loaded)
        # 已有锚点后不再调用 LLM
        calls_before = len(llm.calls)
        assert await ensure_character_anchors(ctx.llm, ctx.paths) == []
        assert len(llm.calls) == calls_before
    finally:
        ctx.close()
