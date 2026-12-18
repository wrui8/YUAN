from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from ..errors import ContentValidationError
from ..models.scene import Scene, normalize_scenes
from .client import LLMClient
from .prompts import CRITIC_SYSTEM_PROMPT, STORYBOARD_SYSTEM_PROMPT, WRITER_SYSTEM_PROMPT


def parse_scenes(raw: str, episode_id: str) -> list[Scene]:
    """解析 LLM 输出：支持 {"scenes": [...]}、顶层数组、单镜头对象。校验后强制重写编号。"""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ContentValidationError(f"JSON 解析失败: {exc}") from exc
    if isinstance(data, dict):
        items = data.get("scenes")
        if items is None:
            if "scene_index" in data or "image_prompt" in data:
                items = [data]
            else:
                raise ContentValidationError("缺少 scenes 字段")
    elif isinstance(data, list):
        items = data
    else:
        raise ContentValidationError("JSON 顶层必须是对象或数组")
    if not isinstance(items, list) or not items:
        raise ContentValidationError("scenes 为空")
    try:
        scenes = [Scene.model_validate(x) for x in items]
    except ValidationError as exc:
        raise ContentValidationError(f"分镜 schema 校验失败: {exc}") from exc
    scenes = normalize_scenes(scenes, episode_id)
    for sc in scenes:
        if not sc.image_prompt.strip():
            raise ContentValidationError(f"{sc.scene_id} image_prompt 为空")
    return scenes


async def storyboard(
    client: LLMClient,
    *,
    task_id: str,
    episode_id: str,
    chapter_text: str,
    context: str = "",
    max_attempts: int = 3,
) -> list[Scene]:
    """分镜转换：解析失败带错误回问（最多 max_attempts 次）。"""
    system = STORYBOARD_SYSTEM_PROMPT + (f"\n\n角色卡与设定参考：\n{context}" if context else "")
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": chapter_text},
    ]
    last_err: Exception | None = None
    for attempt in range(max_attempts):
        resp = await client.chat(
            messages,
            task_id=task_id,
            stage="TEXT",
            json_mode=True,
            temperature=0.2 if attempt == 0 else 0.1,
            max_tokens=8192,
        )
        try:
            return parse_scenes(resp.content, episode_id)
        except ContentValidationError as exc:
            last_err = exc
            messages.append({"role": "assistant", "content": resp.content[:8000]})
            messages.append(
                {
                    "role": "user",
                    "content": f"上次输出不合法：{str(exc)[:500]}。请修正后重新输出合法 JSON 对象 {{\"scenes\": [...]}}。",
                }
            )
    raise ContentValidationError(f"分镜 JSON 解析失败（已重试 {max_attempts} 次）: {last_err}")


async def generate_chapter(
    client: LLMClient,
    *,
    task_id: str,
    episode_id: str,
    summary: str,
    context: str = "",
) -> str:
    system = WRITER_SYSTEM_PROMPT + (f"\n\n人设与前情：\n{context}" if context else "")
    resp = await client.chat(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": f"请创作 {episode_id} 的正文。本集概要：\n{summary}"},
        ],
        task_id=task_id,
        stage="TEXT",
        temperature=0.7,
        max_tokens=4096,
    )
    text = (resp.content or "").strip()
    if not text:
        raise ContentValidationError("章节正文为空")
    return text


async def review_scenes(
    client: LLMClient,
    *,
    task_id: str,
    payload: str,
    context: str = "",
) -> dict[str, Any]:
    """CriticAgent 风格的单轮审校调用，返回原始 dict（由调用方按 ReviewReport 校验）。"""
    system = CRITIC_SYSTEM_PROMPT + (f"\n\n角色卡与设定：\n{context}" if context else "")
    resp = await client.chat(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": payload},
        ],
        task_id=task_id,
        stage="TEXT",
        json_mode=True,
        temperature=0.1,
        max_tokens=4096,
    )
    try:
        return json.loads(resp.content)
    except json.JSONDecodeError as exc:
        raise ContentValidationError(f"审校 JSON 解析失败: {exc}") from exc
