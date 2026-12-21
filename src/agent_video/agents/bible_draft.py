"""框架 Tab 的 AI 辅助：根据一句话灵感/题材生成完整的项目框架草案。"""

from __future__ import annotations

import json

from ..errors import ContentValidationError
from ..llm.client import LLMClient
from ..llm.prompts import BIBLE_DRAFT_SYSTEM_PROMPT
from ..storage.bible import ProjectBible


def _parse(content: str) -> dict:
    try:
        data = json.loads(content or "")
    except json.JSONDecodeError as exc:
        raise ContentValidationError(f"框架草案 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise ContentValidationError("框架草案顶层必须是 JSON 对象")
    return ProjectBible.model_validate(data).model_dump(mode="json")


async def draft_bible(client: LLMClient, *, premise: str) -> dict:
    """调用 LLM 生成框架草案，用 ProjectBible 校验后返回 dict。

    质量优先：先走思考模式（reasoning_effort=high；max_tokens 需给足，否则思考阶段会吃光配额导致 content 为空）；
    若思考模式输出为空/解析失败，自动兜底重试一次非思考模式（更快更省）。
    """
    messages = [
        {"role": "system", "content": BIBLE_DRAFT_SYSTEM_PROMPT},
        {"role": "user", "content": premise},
    ]
    errors: list[str] = []
    try:
        resp = await client.chat(
            messages, task_id=None, stage="TEXT", json_mode=True, high_quality=True, max_tokens=16384
        )
        if (resp.content or "").strip():
            return _parse(resp.content)
        errors.append("思考模式返回空内容")
    except Exception as exc:
        errors.append(f"思考模式失败: {exc}")
    resp = await client.chat(
        messages, task_id=None, stage="TEXT", json_mode=True, temperature=0.3, max_tokens=8192
    )
    if (resp.content or "").strip():
        try:
            return _parse(resp.content)
        except Exception as exc:
            errors.append(f"非思考模式解析失败: {exc}")
    raise ContentValidationError("框架草案生成失败：" + "；".join(errors)[:400])
