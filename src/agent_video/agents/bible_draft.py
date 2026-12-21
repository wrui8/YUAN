"""框架 Tab 的 AI 辅助：根据一句话灵感/题材生成完整的项目框架草案。"""

from __future__ import annotations

import json

from ..errors import ContentValidationError
from ..llm.client import LLMClient
from ..llm.prompts import BIBLE_DRAFT_SYSTEM_PROMPT
from ..storage.bible import ProjectBible


async def draft_bible(client: LLMClient, *, premise: str) -> dict:
    """调用 LLM 生成框架草案（标题/题材/世界观/背景/角色/分集大纲），用 ProjectBible 校验后返回 dict。"""
    resp = await client.chat(
        [
            {"role": "system", "content": BIBLE_DRAFT_SYSTEM_PROMPT},
            {"role": "user", "content": premise},
        ],
        task_id=None,
        stage="TEXT",
        json_mode=True,
        high_quality=True,
        max_tokens=6144,
    )
    try:
        data = json.loads(resp.content)
    except json.JSONDecodeError as exc:
        raise ContentValidationError(f"框架草案 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise ContentValidationError("框架草案顶层必须是 JSON 对象")
    bible = ProjectBible.model_validate(data)
    return bible.model_dump(mode="json")
