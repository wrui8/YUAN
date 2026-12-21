"""框架 Tab 的 AI 辅助：根据一句话灵感/题材生成完整的项目框架草案。"""

from __future__ import annotations

import json
import logging

from ..errors import ContentValidationError
from ..llm.client import LLMClient
from ..llm.prompts import BIBLE_DRAFT_SYSTEM_PROMPT, CHAR_ANCHOR_SYSTEM_PROMPT
from ..storage.bible import ProjectBible

logger = logging.getLogger("agent_video.agents.bible_draft")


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


async def ensure_character_anchors(client: LLMClient, paths) -> list[str]:
    """为缺少英文外貌/服饰锚点的角色自动生成锚点并回写 bible.json 与角色卡（P5）。

    锚点后续会被原样拼进每个镜头的 image_prompt，保证同一角色在全片长得一样。
    """
    from ..storage.bible import load_bible, save_bible

    bible = load_bible(paths)
    missing = [
        c
        for c in bible.characters
        if c.name.strip()
        and (
            not str(getattr(c, "appearance_en", "") or "").strip()
            or not str(getattr(c, "costume_en", "") or "").strip()
        )
    ]
    if not missing:
        return []
    payload = json.dumps(
        [
            {
                "name": c.name,
                "role": c.role,
                "appearance": c.appearance,
                "default_costume": c.default_costume,
                "personality": c.personality,
            }
            for c in missing
        ],
        ensure_ascii=False,
    )
    messages = [
        {"role": "system", "content": CHAR_ANCHOR_SYSTEM_PROMPT},
        {"role": "user", "content": payload},
    ]
    try:
        resp = await client.chat(
            messages, task_id=None, stage="TEXT", json_mode=True, temperature=0.2, max_tokens=2048
        )
        data = json.loads(resp.content or "")
    except Exception as exc:
        logger.warning("角色英文锚点生成失败（忽略）: %s", exc)
        return []
    items = data.get("characters") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    by_name = {c.name.strip(): c for c in missing}
    updated: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        c = by_name.get(name)
        if c is None:
            continue
        app_en = str(item.get("appearance_en") or "").strip()
        cos_en = str(item.get("costume_en") or "").strip()
        if app_en and not str(getattr(c, "appearance_en", "") or "").strip():
            setattr(c, "appearance_en", app_en)
        if cos_en and not str(getattr(c, "costume_en", "") or "").strip():
            setattr(c, "costume_en", cos_en)
        updated.append(name)
    if updated:
        save_bible(paths, bible)
    return updated
