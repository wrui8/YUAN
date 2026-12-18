"""Provider 适配器共用的 HTTP 工具：错误归类、data URL、下载、轮询。"""

from __future__ import annotations

import asyncio
import base64
import mimetypes
import os
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from ..errors import ContentPolicyError, PermanentError, RateLimitError, TransientError

_POLICY_HINTS = ("content", "sensitive", "policy", "safety", "审核", "敏感", "违规")


def resolve_secret(env_name: str | None, literal: str | None = "") -> str:
    """密钥解析：优先配置文件里直接写的 api_key，其次环境变量（env_name 指向的变量名）。

    兼容容错：若 api_key_env 被直接填成了密钥本身（以 sk- 开头），也可识别。
    """
    if literal and str(literal).strip():
        return str(literal).strip()
    name = str(env_name or "").strip()
    if not name:
        return ""
    val = os.environ.get(name, "")
    if val:
        return val
    if name.startswith("sk-"):
        return name
    return ""


def check_status(resp: httpx.Response, provider: str = "") -> None:
    """把 HTTP 错误映射为统一错误分类（配合 failover / 熔断）。"""
    code = resp.status_code
    if code < 400:
        return
    try:
        body = resp.text[:500]
    except Exception:
        body = ""
    if code == 429:
        retry_after = None
        try:
            retry_after = float(resp.headers.get("Retry-After", ""))
        except ValueError:
            retry_after = None
        raise RateLimitError(f"{provider} 429: {body[:200]}", retry_after=retry_after)
    if code >= 500:
        raise TransientError(f"{provider} {code}: {body[:200]}")
    if code in (401, 403):
        raise PermanentError(f"{provider} 鉴权失败 {code}: {body[:200]}")
    low = body.lower()
    if any(k in low for k in _POLICY_HINTS):
        raise ContentPolicyError(f"{provider} 内容审核拒绝: {body[:200]}")
    raise PermanentError(f"{provider} 请求失败 {code}: {body[:200]}")


def file_to_data_url(path: Path) -> str:
    p = Path(path)
    mime = mimetypes.guess_type(p.name)[0] or "image/png"
    return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode("ascii")


async def download_file(client: httpx.AsyncClient, url: str, out_path: Path) -> Path:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    async with client.stream("GET", url) as r:
        if r.status_code >= 400:
            raise TransientError(f"下载失败 {r.status_code}: {url[:160]}")
        with open(tmp, "wb") as f:
            async for chunk in r.aiter_bytes():
                f.write(chunk)
    os.replace(tmp, out)
    return out


async def poll_task(
    fetch: Callable[[], Awaitable[Any]],
    *,
    is_done: Callable[[Any], bool],
    is_failed: Callable[[Any], bool],
    timeout: float = 1200.0,
    interval: float = 4.0,
    provider: str = "",
) -> Any:
    """通用异步任务轮询：超时抛 TransientError（可 failover），失败抛 PermanentError。"""
    deadline = time.monotonic() + timeout
    while True:
        data = await fetch()
        if is_done(data):
            return data
        if is_failed(data):
            raise PermanentError(f"{provider} 任务失败: {str(data)[:300]}")
        if time.monotonic() > deadline:
            raise TransientError(f"{provider} 任务超时 ({int(timeout)}s)")
        await asyncio.sleep(interval)
