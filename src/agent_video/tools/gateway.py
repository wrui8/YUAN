from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Sequence

from ..config import Settings
from ..db.repo import Repo
from ..errors import PermissionDenied, ToolError
from ..pipeline.budget import BudgetGuard
from ..storage.paths import ProjectPaths
from ..util import atomic_write_text, canonical_json, sha256_hex
from .registry import ToolContext, ToolRegistry, ToolSpec


class ToolGateway:
    """所有 Agent 副作用的唯一出口：权限 → 预算预检 → 幂等缓存 → 执行 → 审计。"""

    def __init__(
        self,
        registry: ToolRegistry,
        repo: Repo,
        *,
        settings: Settings | None = None,
        paths: ProjectPaths | None = None,
        budget: BudgetGuard | None = None,
        cache_dir: Path | None = None,
    ):
        self.registry = registry
        self.repo = repo
        self.settings = settings
        self.paths = paths
        self.budget = budget
        self.cache_dir = Path(cache_dir) if cache_dir else None

    def tool_schemas(self, agent: str, names: Sequence[str] | None = None) -> list[dict[str, Any]]:
        return self.registry.schemas_for(agent, names)

    def _cache_path(self, key: str) -> Path | None:
        if self.cache_dir is None:
            return None
        return self.cache_dir / "tools" / f"{key}.json"

    async def execute(
        self,
        *,
        agent: str,
        tool: str,
        args: dict[str, Any] | None,
        task_id: str,
        scene_id: str | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        args = args or {}
        spec: ToolSpec | None = self.registry.get(tool)
        args_hash = sha256_hex(canonical_json(args))
        if spec is None:
            self.repo.log_tool_call(agent, tool, args_hash, "DENIED", run_id, task_id, scene_id, error="unknown tool")
            raise ToolError(f"未知工具: {tool}")
        if not self.registry.allowed(spec, agent):
            self.repo.log_tool_call(
                agent, tool, args_hash, "DENIED", run_id, task_id, scene_id, error="permission denied"
            )
            raise PermissionDenied(f"Agent {agent} 无权限调用工具 {tool}")

        idem_key: str | None = None
        cache_path: Path | None = None
        if spec.idempotency == "hash_cache":
            idem_key = sha256_hex(f"{tool}|{canonical_json(args)}")
            cache_path = self._cache_path(idem_key)
            if cache_path is not None and cache_path.exists():
                try:
                    result = json.loads(cache_path.read_text(encoding="utf-8"))
                    self.repo.log_tool_call(
                        agent, tool, args_hash, "CACHED", run_id, task_id, scene_id, idem_key
                    )
                    return result
                except Exception:
                    pass

        if spec.cost_est > 0 and self.budget is not None:
            await self.budget.check(task_id, "TOOL", est=spec.cost_est)

        if spec.handler is None:
            raise ToolError(f"工具未注册处理器: {tool}")

        ctx = ToolContext(
            repo=self.repo,
            settings=self.settings,  # type: ignore[arg-type]
            paths=self.paths,
            task_id=task_id,
            agent=agent,
            scene_id=scene_id,
            run_id=run_id,
        )
        t0 = time.perf_counter()
        try:
            result = await spec.handler(args, ctx)
        except PermissionDenied:
            self.repo.log_tool_call(agent, tool, args_hash, "DENIED", run_id, task_id, scene_id, error="denied")
            raise
        except Exception as exc:
            duration = int((time.perf_counter() - t0) * 1000)
            self.repo.log_tool_call(
                agent, tool, args_hash, "FAILED", run_id, task_id, scene_id,
                duration_ms=duration, error=str(exc)[:500],
            )
            raise
        duration = int((time.perf_counter() - t0) * 1000)
        self.repo.log_tool_call(
            agent, tool, args_hash, "OK", run_id, task_id, scene_id,
            idem_key, spec.cost_est, duration,
        )
        if cache_path is not None:
            try:
                atomic_write_text(cache_path, json.dumps(result, ensure_ascii=False))
            except Exception:
                pass
        return result
