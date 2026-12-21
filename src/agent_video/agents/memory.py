from __future__ import annotations

import json
import re

from ..config import Settings
from ..db.repo import Repo
from ..storage.paths import ProjectPaths


class ContextBuilder:
    """上下文组装器：固定前缀（人设/世界观/大纲）→ 检索事实 → 情景摘要 → 当前输入。"""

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
        max_chars: int = 6000,
    ) -> str:
        parts: list[str] = []
        if self.paths is not None:
            try:
                from ..storage.bible import bible_to_text, load_bible

                bible = load_bible(self.paths)
                bt = bible_to_text(bible)
                if bt:
                    parts.append(bt)
                for ep_key in {str(task_id or ""), str(episode_id or "")}:
                    m = re.search(r"(\d+)", ep_key)
                    if not m:
                        continue
                    n = int(m.group(1))
                    for e in bible.outline.episodes:
                        if int(e.ep_no) == n:
                            parts.append(f"【本集大纲】第{n}集《{e.title}》：{e.summary}")
                            break
            except Exception:
                pass
        for card in self.character_cards():
            parts.append(
                "[角色] {name}：外貌={appearance}；性格={personality}；服饰={costume}".format(
                    name=card.get("name", ""),
                    appearance=card.get("appearance", ""),
                    personality=card.get("personality", ""),
                    costume=card.get("default_costume", ""),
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
        if lore_query:
            facts = self.repo.search_canon(self.settings.project_name, lore_query, limit=5)
            for f in facts:
                parts.append(f"[事实] {f['subject']} {f['predicate']} = {f['value']}")
        return "\n".join(parts)[:max_chars]
