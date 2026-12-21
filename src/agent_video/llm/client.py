from __future__ import annotations

import asyncio
import os
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, Field

from ..config import TextProviderConfig
from ..db.repo import Repo
from ..errors import PermanentError, RateLimitError, TransientError
from ..pipeline.budget import BudgetGuard, Pricer
from ..providers._http import resolve_secret


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: str = "{}"


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_hit_tokens: int = 0


class LLMResponse(BaseModel):
    content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    finish_reason: str | None = None
    cost_est: float = 0.0


class LLMClient(Protocol):
    async def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> LLMResponse: ...


class DeepSeekClient:
    """DeepSeek（OpenAI 兼容协议）异步客户端：重试 / 用量记账 / JSON 模式 / 思考模式。"""

    def __init__(
        self,
        cfg: TextProviderConfig,
        pricer: Pricer | None = None,
        repo: Repo | None = None,
        budget: BudgetGuard | None = None,
        http_client: httpx.AsyncClient | None = None,
    ):
        self.cfg = cfg
        self.pricer = pricer or Pricer()
        self.repo = repo
        self.budget = budget
        self.api_key = resolve_secret(cfg.api_key_env, getattr(cfg, "api_key", ""))
        self._client = http_client or httpx.AsyncClient(
            base_url=cfg.base_url.rstrip("/"), timeout=cfg.timeout_sec
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        task_id: str | None = None,
        scene_id: str | None = None,
        stage: str = "TEXT",
        model: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        json_mode: bool = False,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        high_quality: bool = False,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        model_name = model or (self.cfg.high_model if high_quality else self.cfg.model)
        payload: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "max_tokens": int(max_tokens),
        }
        using_thinking = False
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if high_quality or reasoning_effort:
            payload["reasoning_effort"] = reasoning_effort or "high"
            using_thinking = True  # 思考模式下 temperature 等参数无效，不传
        elif json_mode:
            payload["temperature"] = min(float(temperature), 0.2)
        else:
            payload["temperature"] = float(temperature)
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        if using_thinking:
            payload.pop("temperature", None)
        if not using_thinking and bool(getattr(self.cfg, "disable_thinking", False)):
            payload["thinking"] = {"type": "disabled"}

        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        if not self.api_key:
            raise PermanentError(f"缺少 API Key：请设置环境变量 {self.cfg.api_key_env}")

        if self.budget is not None:
            await self.budget.check(task_id, stage, model=model_name)

        last_exc: Exception | None = None
        attempts = max(1, int(self.cfg.max_retry))
        for attempt in range(attempts):
            try:
                r = await self._client.post("/chat/completions", json=payload, headers=headers)
            except httpx.TimeoutException as exc:
                last_exc = TransientError(f"LLM 超时: {exc}")
                await asyncio.sleep(min(2 ** attempt, 8))
                continue
            except httpx.HTTPError as exc:
                last_exc = TransientError(f"LLM 连接错误: {exc}")
                await asyncio.sleep(min(2 ** attempt, 8))
                continue

            if r.status_code == 429:
                retry_after = None
                try:
                    retry_after = float(r.headers.get("Retry-After", ""))
                except ValueError:
                    retry_after = None
                last_exc = RateLimitError("LLM 限流 429", retry_after=retry_after)
                await asyncio.sleep(retry_after if retry_after else min(2 ** attempt, 8))
                continue
            if r.status_code >= 500:
                last_exc = TransientError(f"LLM 服务端错误 {r.status_code}")
                await asyncio.sleep(min(2 ** attempt, 8))
                continue
            if r.status_code in (401, 402, 403):
                raise PermanentError(f"LLM 鉴权/余额错误 {r.status_code}: {r.text[:300]}")
            if r.status_code >= 400:
                raise PermanentError(f"LLM 请求错误 {r.status_code}: {r.text[:300]}")
            return self._parse_response(r.json(), model_name, task_id, scene_id, stage)

        raise last_exc or TransientError("LLM 调用失败")

    def _parse_response(
        self,
        data: dict[str, Any],
        model_name: str,
        task_id: str | None,
        scene_id: str | None,
        stage: str,
    ) -> LLMResponse:
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        tool_calls: list[ToolCall] = []
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function") or {}
            tool_calls.append(
                ToolCall(
                    id=str(tc.get("id") or ""),
                    name=str(fn.get("name") or ""),
                    arguments=str(fn.get("arguments") or "{}"),
                )
            )
        u = data.get("usage") or {}
        hit = u.get("prompt_cache_hit_tokens")
        if hit is None:
            hit = ((u.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0
        usage = Usage(
            prompt_tokens=int(u.get("prompt_tokens") or 0),
            completion_tokens=int(u.get("completion_tokens") or 0),
            cache_hit_tokens=int(hit or 0),
        )
        cost = self.pricer.text_cost(model_name, usage.prompt_tokens, usage.completion_tokens, usage.cache_hit_tokens)
        if self.repo is not None:
            try:
                self.repo.record_api_call(
                    task_id=task_id,
                    scene_id=scene_id,
                    stage=stage,
                    provider=self.cfg.provider,
                    model=model_name,
                    cost_est=cost,
                    tokens_in=usage.prompt_tokens,
                    tokens_out=usage.completion_tokens,
                    cache_hit_tokens=usage.cache_hit_tokens,
                    ok=1,
                )
            except Exception:
                pass
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=choice.get("finish_reason"),
            cost_est=cost,
        )
