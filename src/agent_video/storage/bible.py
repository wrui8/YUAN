"""项目框架（小说圣经）：世界观 / 背景 / 角色 / 分集大纲等顶层设定。

存储：项目根目录 `bible.json`（人工可编辑）；
保存时会把 `characters` 同步为 `characters/<name>/char_card.json`；
文本/分镜生成时由 ContextBuilder 注入作为固定上下文。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..util import atomic_write_text


class BibleCharacter(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    role: str = "配角"
    age: str = ""
    gender: str = ""
    appearance: str = ""
    personality: str = ""
    speech_style: str = ""
    default_costume: str = ""
    voice_type: str = "default"
    background: str = ""
    base_images: list[str] = Field(default_factory=list)
    costume_images: dict[str, list[str]] = Field(default_factory=dict)


class OutlineEpisode(BaseModel):
    model_config = ConfigDict(extra="allow")

    ep_no: int = 1
    title: str = ""
    summary: str = ""


class BibleOutline(BaseModel):
    model_config = ConfigDict(extra="allow")

    overall: str = ""
    volumes: list[dict[str, Any]] = Field(default_factory=list)
    episodes: list[OutlineEpisode] = Field(default_factory=list)


class ProjectBible(BaseModel):
    model_config = ConfigDict(extra="allow")

    title: str = ""
    genre: str = ""
    logline: str = ""
    tone: str = ""
    style_guide: str = ""
    worldview: str = ""
    background: str = ""
    rules: list[str] = Field(default_factory=list)
    outline: BibleOutline = Field(default_factory=BibleOutline)
    characters: list[BibleCharacter] = Field(default_factory=list)


def bible_path(paths) -> Path:
    return Path(paths.root) / "bible.json"


def _char_from_card(card: dict[str, Any]) -> BibleCharacter:
    return BibleCharacter(
        name=str(card.get("name") or "未命名"),
        role=str(card.get("role") or "配角"),
        age=str(card.get("age") or ""),
        gender=str(card.get("gender") or ""),
        appearance=str(card.get("appearance") or ""),
        personality=str(card.get("personality") or ""),
        speech_style=str(card.get("speech_style") or ""),
        default_costume=str(card.get("default_costume") or ""),
        voice_type=str(card.get("voice_type") or "default"),
        background=str(card.get("background") or ""),
        base_images=list(card.get("base_images") or []),
        costume_images=dict(card.get("costume_images") or {}),
    )


def load_bible(paths) -> ProjectBible:
    """读取 bible.json；不存在时用已有角色卡初始化一份空的框架。"""
    p = bible_path(paths)
    if p.exists():
        try:
            return ProjectBible.model_validate(json.loads(p.read_text(encoding="utf-8") or "{}"))
        except Exception:
            pass
    bible = ProjectBible()
    for cp in paths.list_character_cards():
        try:
            card = json.loads(cp.read_text(encoding="utf-8"))
        except Exception:
            continue
        bible.characters.append(_char_from_card(card))
    return bible


def sync_characters(paths, bible: ProjectBible) -> list[str]:
    """把框架里的角色同步为 characters/<name>/char_card.json（保留 base_images/costume_images）。"""
    synced: list[str] = []
    for ch in bible.characters:
        name = ch.name.strip()
        if not name:
            continue
        card_path = paths.char_card_path(name)
        card_path.parent.mkdir(parents=True, exist_ok=True)
        paths.character_base_dir(name).mkdir(parents=True, exist_ok=True)
        paths.character_costume_dir(name).mkdir(parents=True, exist_ok=True)
        card = {
            "name": name,
            "role": ch.role,
            "age": ch.age,
            "gender": ch.gender,
            "appearance": ch.appearance,
            "default_costume": ch.default_costume,
            "voice_type": ch.voice_type,
            "base_images": list(ch.base_images or []),
            "costume_images": dict(ch.costume_images or {}),
            "personality": ch.personality,
            "speech_style": ch.speech_style,
            "background": ch.background,
            "synced_from": "bible.json",
        }
        atomic_write_text(card_path, json.dumps(card, ensure_ascii=False, indent=2))
        synced.append(name)
    return synced


def save_bible(paths, bible: ProjectBible) -> ProjectBible:
    atomic_write_text(
        bible_path(paths), json.dumps(bible.model_dump(mode="json"), ensure_ascii=False, indent=2)
    )
    sync_characters(paths, bible)
    return bible


def bible_to_text(bible: ProjectBible, max_chars: int = 3500) -> str:
    """把框架转成提示词上下文文本（固定前缀的一部分）。"""
    parts: list[str] = []
    if bible.title:
        parts.append(f"【作品名】{bible.title}")
    if bible.genre:
        parts.append(f"【题材】{bible.genre}")
    if bible.logline:
        parts.append(f"【一句话简介】{bible.logline}")
    if bible.tone:
        parts.append(f"【整体基调】{bible.tone}")
    if bible.style_guide:
        parts.append(f"【画风/文风指南】{bible.style_guide}")
    if bible.worldview:
        parts.append(f"【世界观】{bible.worldview}")
    if bible.background:
        parts.append(f"【故事背景】{bible.background}")
    sep = chr(10)
    if bible.rules:
        parts.append("【写作铁律】" + sep + sep.join(f"- {r}" for r in bible.rules if str(r).strip()))
    if bible.outline.overall:
        parts.append(f"【总大纲】{bible.outline.overall}")
    eps = sorted(bible.outline.episodes, key=lambda e: e.ep_no)
    if eps:
        lines = [f"- 第{e.ep_no}集《{e.title}》：{e.summary}" for e in eps]
        parts.append("【分集大纲】" + sep + sep.join(lines))
    if bible.characters:
        lines = []
        for c in bible.characters:
            lines.append(
                f"- {c.name}（{c.role}）：外貌={c.appearance}；性格={c.personality}；"
                f"说话风格={c.speech_style}；常服={c.default_costume}；背景={c.background}"
            )
        parts.append("【角色设定】" + sep + sep.join(lines))
    return sep.join(parts)[:max_chars]
