from __future__ import annotations

import json
import logging
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ValidationError

from ..config import Settings
from ..db.repo import Repo
from ..llm.client import LLMClient
from ..tools.gateway import ToolGateway
from .specs import AgentSpec

logger = logging.getLogger("agent_video.agents")


class AgentResult(BaseModel):
    status: str  # OK / NEEDS_HUMAN / FAILED
    run_id: str
    output: Any = None
    error: str = ""
    cost_est: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    steps: int = 0


class AgentRuntime:
    """有界 tool-calling 循环：step/token/费用三重上限 + 每步检查点 + 结构化输出校验。"""

    def __init__(
        self,
        llm: LLMClient,
        repo: Repo,
        gateway: ToolGateway,
        settings: Settings,
    ):
        self.llm = llm
        self.repo = repo
        self.gateway = gateway
        self.settings = settings

    @staticmethod
    def _compact(messages: list[dict[str, Any]], threshold_tokens: int) -> list[dict[str, Any]]:
        """超阈值时裁剪早期消息（保留 system + 最近 6 条），静态前缀保持稳定。"""
        try:
            chars = sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)
        except Exception:
            return messages
        if chars / 4.0 <= threshold_tokens or len(messages) <= 8:
            return messages
        return [messages[0], {"role": "user", "content": "[早期对话已压缩省略]"}] + messages[-6:]

    def _escalate(
        self,
        *,
        run_id: str,
        task_id: str,
        scene_id: str | None,
        reason: str,
        steps: int,
        tokens_in: int,
        tokens_out: int,
        cost_est: float,
    ) -> AgentResult:
        approval_id = "ap_" + uuid4().hex[:12]
        try:
            self.repo.create_approval(
                approval_id, task_id, "AGENT_ESCALATION", scene_id=scene_id, run_id=run_id, reason=reason
            )
        except Exception:  # pragma: no cover
            pass
        self.repo.finish_run(run_id, "NEEDS_HUMAN", steps, tokens_in, tokens_out, cost_est, error=reason)
        logger.warning("agent escalate", extra={"run_id": run_id, "task_id": task_id, "agent": reason})
        return AgentResult(
            status="NEEDS_HUMAN",
            run_id=run_id,
            error=reason,
            cost_est=cost_est,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            steps=steps,
        )

    async def run(
        self,
        spec: AgentSpec,
        *,
        task_id: str,
        user_input: str,
        scene_id: str | None = None,
        context: str = "",
        stage: str | None = None,
    ) -> AgentResult:
        cfg = self.settings.agent_cfg(spec.name)
        model = cfg.model or self.settings.providers.text.model
        stage_name = stage or spec.stage
        run_id = "r_" + uuid4().hex[:12]
        prompt_version: str | None = None
        try:
            pv = self.repo.ensure_prompt_version(spec.prompt_key, spec.system_prompt)
            prompt_version = f"{spec.prompt_key}@v{pv}"
        except Exception:  # pragma: no cover
            pass
        self.repo.create_run(
            run_id, task_id, stage_name, spec.name, model, scene_id=scene_id, prompt_version=prompt_version
        )
        system_content = spec.system_prompt + (f"\n\n上下文：\n{context}" if context else "")
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_input},
        ]
        tool_schemas = self.gateway.tool_schemas(spec.name, spec.tools) if spec.tools else None
        use_json_mode = tool_schemas is None

        tokens_in = 0
        tokens_out = 0
        cost_est = 0.0
        step_no = 0
        log_seq = 0
        tool_calls_total = 0
        max_steps = max(1, min(cfg.max_steps, 12))
        threshold = self.settings.memory.rolling_summary_threshold_tokens

        def log_step(kind: str, content: str | None = None, tool_name: str | None = None, tokens: int = 0) -> None:
            nonlocal log_seq
            log_seq += 1
            try:
                self.repo.add_step(run_id, log_seq, kind, content, tool_name, tokens)
            except Exception:  # pragma: no cover
                pass

        for step in range(1, max_steps + 1):
            step_no = step
            if tokens_in + tokens_out > cfg.max_tokens:
                return self._escalate(
                    run_id=run_id, task_id=task_id, scene_id=scene_id,
                    reason=f"Token 上限触发（{tokens_in + tokens_out} > {cfg.max_tokens}）",
                    steps=step_no, tokens_in=tokens_in, tokens_out=tokens_out, cost_est=cost_est,
                )
            if cost_est > cfg.max_cost_cny:
                return self._escalate(
                    run_id=run_id, task_id=task_id, scene_id=scene_id,
                    reason=f"费用上限触发（{cost_est:.4f} > {cfg.max_cost_cny}）",
                    steps=step_no, tokens_in=tokens_in, tokens_out=tokens_out, cost_est=cost_est,
                )
            messages = self._compact(messages, threshold)
            try:
                resp = await self.llm.chat(
                    messages,
                    task_id=task_id,
                    scene_id=scene_id,
                    stage=stage_name,
                    model=model,
                    tools=tool_schemas,
                    json_mode=use_json_mode,
                    temperature=cfg.temperature,
                    max_tokens=4096,
                )
            except Exception as exc:
                log_step("error", str(exc)[:1000])
                self.repo.finish_run(run_id, "FAILED", step_no, tokens_in, tokens_out, cost_est, error=str(exc))
                return AgentResult(
                    status="FAILED", run_id=run_id, error=str(exc),
                    cost_est=cost_est, tokens_in=tokens_in, tokens_out=tokens_out, steps=step_no,
                )

            tokens_in += resp.usage.prompt_tokens
            tokens_out += resp.usage.completion_tokens
            cost_est += float(getattr(resp, "cost_est", 0.0) or 0.0)

            if resp.tool_calls:
                messages.append(
                    {
                        "role": "assistant",
                        "content": resp.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {"name": tc.name, "arguments": tc.arguments},
                            }
                            for tc in resp.tool_calls
                        ],
                    }
                )
                for tc in resp.tool_calls:
                    tool_calls_total += 1
                    log_step("tool_call", f"{tc.name}({tc.arguments[:600]})", tool_name=tc.name)
                    try:
                        args = json.loads(tc.arguments or "{}")
                        if not isinstance(args, dict):
                            args = {}
                        result = await self.gateway.execute(
                            agent=spec.name, tool=tc.name, args=args,
                            task_id=task_id, scene_id=scene_id, run_id=run_id,
                        )
                    except Exception as exc:
                        result = {"error": str(exc)[:500]}
                    log_step("tool_result", json.dumps(result, ensure_ascii=False)[:1500], tool_name=tc.name)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": json.dumps(result, ensure_ascii=False)[:4000],
                        }
                    )
                    if tool_calls_total > cfg.max_tool_calls:
                        return self._escalate(
                            run_id=run_id, task_id=task_id, scene_id=scene_id,
                            reason=f"工具调用次数超限（{tool_calls_total}）",
                            steps=step_no, tokens_in=tokens_in, tokens_out=tokens_out, cost_est=cost_est,
                        )
                self.repo.save_checkpoint(run_id, step, {"step": step, "messages": messages[-12:]})
                continue

            content = resp.content or ""
            try:
                data = json.loads(content)
                if not isinstance(data, dict):
                    raise ContentValidationForAgent("顶层必须是 JSON 对象")
                output = spec.output_model.model_validate(data)
            except (json.JSONDecodeError, ValidationError, ContentValidationForAgent) as exc:
                log_step("repair", f"输出校验失败: {str(exc)[:800]}")
                messages.append({"role": "assistant", "content": content[:4000]})
                messages.append(
                    {
                        "role": "user",
                        "content": f"上次输出不符合要求：{str(exc)[:400]}。请只输出符合 schema 的合法 JSON 对象。",
                    }
                )
                self.repo.save_checkpoint(run_id, step, {"step": step, "messages": messages[-12:]})
                continue

            log_step("assistant", content[:2000], tokens=tokens_in + tokens_out)
            self.repo.save_checkpoint(run_id, step, {"step": step, "messages": messages[-12:]})
            self.repo.finish_run(run_id, "OK", step_no, tokens_in, tokens_out, cost_est)
            return AgentResult(
                status="OK",
                run_id=run_id,
                output=output.model_dump(mode="json"),
                cost_est=cost_est,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                steps=step_no,
            )

        return self._escalate(
            run_id=run_id, task_id=task_id, scene_id=scene_id,
            reason=f"达到最大步数 {max_steps}",
            steps=step_no, tokens_in=tokens_in, tokens_out=tokens_out, cost_est=cost_est,
        )


class ContentValidationForAgent(Exception):
    pass
