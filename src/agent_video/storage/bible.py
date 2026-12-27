"""项目框架（小说圣经）：世界观 / 背景 / 角色 / 分章大纲等顶层设定。

存储：项目根目录 `bible.json`（人工可编辑）；
保存时会把 `characters` 同步为 `characters/<name>/char_card.json`；
文本/分镜生成时由 ContextBuilder 注入作为固定上下文。

概念说明：大纲是「章」维度的（文本生产单位），章号/章标题/本章概要；
「集」是分镜/视听成片维度（episodes），默认第 N 章≈第 N 集，支持一章拆多集 / 多章合一集。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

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


class OutlineChapter(BaseModel):
    model_config = ConfigDict(extra="allow")

    chapter_no: int = 1
    title: str = ""
    summary: str = ""


# 兼容旧名称（历史代码/数据里叫 OutlineEpisode / ep_no）
OutlineEpisode = OutlineChapter


class BibleOutline(BaseModel):
    model_config = ConfigDict(extra="allow")

    overall: str = ""
    volumes: list[dict[str, Any]] = Field(default_factory=list)
    chapters: list[OutlineChapter] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_episodes(cls, data: Any) -> Any:
        """旧数据兼容：outline.episodes(ep_no) → outline.chapters(chapter_no)。"""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        legacy = data.pop("episodes", None)
        if not data.get("chapters") and isinstance(legacy, list):
            chapters: list[dict[str, Any]] = []
            for item in legacy:
                if not isinstance(item, dict):
                    continue
                it = dict(item)
                if "chapter_no" not in it and "ep_no" in it:
                    it["chapter_no"] = it.pop("ep_no")
                it.pop("ep_no", None)
                chapters.append(it)
            data["chapters"] = chapters
        return data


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
        for anchor_key in ("appearance_en", "costume_en"):
            anchor_val = getattr(ch, anchor_key, None)
            if anchor_val:
                card[anchor_key] = str(anchor_val)
        atomic_write_text(card_path, json.dumps(card, ensure_ascii=False, indent=2))
        synced.append(name)
    return synced


def save_bible(paths, bible: ProjectBible) -> ProjectBible:
    atomic_write_text(
        bible_path(paths), json.dumps(bible.model_dump(mode="json"), ensure_ascii=False, indent=2)
    )
    sync_characters(paths, bible)
    return bible


_OUTLINE_EP_RE = re.compile(r"第\s*(\d+)\s*[集章]\s*(?:[《【「]\s*(?P<bracket>[^》】」\n]*?)\s*[》】」])?")


def parse_outline_chapters(text: str) -> list[OutlineChapter]:
    """从「第N章《标题》正文…」形式的总大纲文本解析出分章大纲列表（自动拆分多章）。

    同时兼容「第N集《标题》…」的历史写法（按章解析，章号=数字）。
    """
    raw = (text or "").strip()
    if not raw:
        return []
    matches = list(_OUTLINE_EP_RE.finditer(raw))
    if not matches:
        return []
    seen: set[int] = set()
    chapters: list[OutlineChapter] = []
    for i, m in enumerate(matches):
        chapter_no = int(m.group(1))
        if chapter_no in seen:
            continue
        seen.add(chapter_no)
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
        chunk = raw[start:end].strip()
        title = (m.group("bracket") or "").strip()
        if not title and chunk:
            mm = re.match(r"^[:：]\s*([^\n。！？]{1,20})\s*[。！？\n]?", chunk)
            if mm:
                title = mm.group(1).strip()
                chunk = chunk[mm.end():].strip()
        summary = re.sub(r"^[\s:：]+", "", chunk).strip()
        if title and summary.startswith(title):
            summary = summary[len(title):].lstrip("：: \n")
        if not summary and not title:
            continue
        chapters.append(OutlineChapter(chapter_no=chapter_no, title=title, summary=summary))
    return sorted(chapters, key=lambda c: c.chapter_no)


def usable_outline_chapters(bible: ProjectBible) -> list[OutlineChapter]:
    """过滤掉空白占位项后的有效分章大纲。"""
    return sorted(
        [c for c in bible.outline.chapters if (c.title or "").strip() or (c.summary or "").strip()],
        key=lambda c: int(c.chapter_no),
    )


# 兼容旧函数名
parse_outline_episodes = parse_outline_chapters
usable_outline_episodes = usable_outline_chapters


def _episode_beats(summary: str) -> list[str]:
    """把本章大纲概要按句拆成可检查的要点 B1/B2/...（过滤引号等纯标点残片）。"""
    text = (summary or "").strip()
    if not text:
        return []
    chunks: list[str] = []
    for part in re.split(r"[。！？!?；;\n]+", text):
        c = part.strip().strip("“”‘’\"'「」『』…— ").strip()
        if c and re.search(r"[0-9A-Za-z一-鿿]", c):
            chunks.append(c)
    return chunks or [text]


def bible_to_text(bible: ProjectBible, max_chars: int = 4200, chapter_no: int | None = None) -> str:
    """按优先级装配框架上下文：角色设定/写作铁律/本章大纲优先完整保留，超出预算才裁后面的段。"""
    sep = chr(10)
    sections: list[str] = []
    head: list[str] = []
    if bible.title:
        head.append(f"【作品名】{bible.title}")
    if bible.genre:
        head.append(f"【题材】{bible.genre}")
    if bible.logline:
        head.append(f"【一句话简介】{bible.logline}")
    if bible.tone:
        head.append(f"【整体基调】{bible.tone}")
    if bible.style_guide:
        head.append(f"【画风/文风指南】{bible.style_guide}")
    if head:
        sections.append(sep.join(head))
    rules = [str(r).strip() for r in bible.rules if str(r).strip()]
    if rules:
        sections.append("【写作铁律（必须遵守）】" + sep + sep.join(f"{i + 1}. {r}" for i, r in enumerate(rules)))
    if bible.characters:
        lines = []
        for c in bible.characters:
            row = (
                f"- {c.name}（{c.role}）：外貌={c.appearance}；性格={c.personality}；"
                f"说话风格/口癖={c.speech_style}；常服={c.default_costume}；背景={c.background}"
            )
            if c.costume_images:
                row += "；其他服饰=" + "/".join(str(k) for k in c.costume_images.keys())
            for anchor_key, label in (("appearance_en", "英文外貌"), ("costume_en", "英文服饰")):
                anchor_val = str(getattr(c, anchor_key, "") or "").strip()
                if anchor_val:
                    row += f"；{label}={anchor_val}"
            lines.append(row)
        sections.append("【角色设定（不可更改）】" + sep + sep.join(lines))
    chs = sorted(bible.outline.chapters, key=lambda c: c.chapter_no)
    if chapter_no is not None:
        for c in chs:
            if int(c.chapter_no) == int(chapter_no):
                block = f"【本章大纲】第{chapter_no}章《{c.title}》（必须覆盖全部要点）"
                beats = _episode_beats(c.summary)
                if beats:
                    block += sep + sep.join(f"- B{i + 1} {b}" for i, b in enumerate(beats))
                sections.append(block)
                break
    if bible.worldview:
        sections.append(f"【世界观】{bible.worldview}")
    if bible.background:
        sections.append(f"【故事背景】{bible.background}")
    if bible.outline.overall:
        sections.append(f"【总大纲】{bible.outline.overall}")
    other = [
        f"- 第{c.chapter_no}章《{c.title}》：{c.summary}"
        for c in chs
        if chapter_no is None or int(c.chapter_no) != int(chapter_no)
    ]
    if other:
        sections.append("【其他分章大纲（参考）】" + sep + sep.join(other))
    out: list[str] = []
    used = 0
    for sec in sections:
        remain = max_chars - used - (1 if out else 0)
        if remain <= 20:
            break
        piece = sec if len(sec) <= remain else (sec[: max(0, remain - 1)] + "…")
        out.append(piece)
        used += len(piece) + 1
    return sep.join(out)
