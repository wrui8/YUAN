from __future__ import annotations

import json
import re

from ..config import Settings
from ..db.repo import Repo
from ..storage.paths import ProjectPaths

_EP_ID_RE = re.compile(r"^\s*ep(?:isode)?[_-]?(\d+)\s*$", re.IGNORECASE)


def _episode_no_from_id(*ids: str | None) -> int | None:
    for k in ids:
        m = _EP_ID_RE.match(str(k or ""))
        if m:
            return int(m.group(1))
    return None


def _resolve_chapter_no(bible, task_id=None, episode_id=None, lore_query=None) -> int | None:
    """解析当前要用的「章号」：显式 epNN/chNN 优先；否则用摘要/标题匹配分章大纲。

    避免 ch03 被误当第 3 集之类的情况（chNN/epNN 数字对应章号，便于分镜时按同号取本章大纲）。
    """
    n = _episode_no_from_id(task_id, episode_id)
    if n is not None:
        return n
    q = str(lore_query or "").strip()
    if not q:
        return None
    for c in bible.outline.chapters:
        s = (c.summary or "").strip()
        t = (c.title or "").strip()
        if s and (q.startswith(s[:15]) or s[:15] in q or q in s):
            return int(c.chapter_no)
        if t and t in q:
            return int(c.chapter_no)
    return None


class ContextBuilder:
    """上下文组装器：固定前缀（框架圣经：角色/铁律/本章大纲）→ 其他角色卡 → 前情 → 事实检索。"""

    def __init__(self, repo: Repo, settings: Settings, paths: ProjectPaths | None = None):
        self.repo = repo
        self.settings = settings
        self.paths = paths

    def character_cards(self) -> list[dict]:
        cards: list[dict] = []
        if self.paths is None:
            return cards
        for p in self.paths.list_character_cards():
            try:
                cards.append(json.loads(p.read_text(encoding="utf-8")))
            except Exception:
                continue
        return cards

    def project_context(
        self,
        *,
        task_id: str | None = None,
        episode_id: str | None = None,
        lore_query: str | None = None,
        max_chars: int = 6500,
        chapter_id: str | None = None,
    ) -> str:
        parts: list[str] = []
        covered_names: set[str] = set()
        if self.paths is not None:
            try:
                from ..storage.bible import bible_to_text, load_bible

                bible = load_bible(self.paths)
                chapter_no = _resolve_chapter_no(bible, task_id, episode_id, lore_query)
                bt = bible_to_text(bible, max_chars=4200, chapter_no=chapter_no)
                if bt:
                    parts.append(bt)
                covered_names = {c.name.strip() for c in bible.characters if c.name.strip()}
            except Exception:
                pass
        for card in self.character_cards():
            name = str(card.get("name") or "").strip()
            if name and name in covered_names:
                continue
            parts.append(
                "[角色] {name}：定位={role}；外貌={appearance}；性格={personality}；口癖={speech}；服饰={costume}；背景={background}".format(
                    name=name,
                    role=card.get("role", ""),
                    appearance=card.get("appearance", ""),
                    personality=card.get("personality", ""),
                    speech=card.get("speech_style", ""),
                    costume=card.get("default_costume", ""),
                    background=card.get("background", ""),
                )
            )
        if episode_id:
            s = self.repo.get_episode_summary(episode_id)
            if s:
                parts.append(f"[本集前情] {s}")
        if task_id and task_id != episode_id:
            s = self.repo.get_episode_summary(task_id)
            if s:
                parts.append(f"[本集前情] {s}")
        # 记忆闭环：上一章结尾 + 未回收伏笔（chapter_id 用于续写时排除当前章自身）
        try:
            prev = None
            for ch in reversed(self.repo.list_chapters(self.settings.project_name)):
                if chapter_id and ch["id"] == chapter_id:
                    continue
                if (ch.get("text") or "").strip():
                    prev = ch
                    break
            if prev is not None:
                tail = (prev["text"] or "").strip()[-500:]
                parts.append(f"[上一章结尾]《{prev.get('title') or prev['id']}》 {tail}")
        except Exception:
            pass
        try:
            for f in self.repo.open_foreshadow(self.settings.project_name, limit=6):
                parts.append(f"[未回收伏笔] {f['subject']}：{f['value']}")
        except Exception:
            pass
        if lore_query:
            facts = self.repo.search_canon(self.settings.project_name, lore_query, limit=5)
            for f in facts:
                parts.append(f"[事实] {f['subject']} {f['predicate']} = {f['value']}")
        # 按块装配（优先保留前面整块），避免全局截断把本章大纲/角色卡从中间切断
        out: list[str] = []
        used = 0
        for part in parts:
            remain = max_chars - used - (1 if out else 0)
            if remain <= 20:
                break
            piece = part if len(part) <= remain else (part[: max(0, remain - 1)] + "…")
            out.append(piece)
            used += len(piece) + 1
        return "\n".join(out)
