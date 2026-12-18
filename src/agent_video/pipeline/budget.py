from __future__ import annotations

from typing import Any

from ..config import Settings
from ..db.repo import Repo
from ..errors import BudgetExceeded


class Pricer:
    """按 config.pricing 估算费用（人民币元）。单价为量级参考，仅本地估算。"""

    def __init__(self, pricing: dict[str, Any] | None = None):
        self.pricing = pricing or {}

    def text_cost(self, model: str, tokens_in: int, tokens_out: int, cache_hit: int = 0) -> float:
        p = ((self.pricing.get("text") or {}).get(model) or {}) if isinstance(self.pricing.get("text"), dict) else {}
        hit = max(0, min(int(cache_hit or 0), int(tokens_in or 0)))
        miss = max(0, int(tokens_in or 0) - hit)
        return (
            miss / 1e6 * float(p.get("in_per_mtok", 0.0))
            + hit / 1e6 * float(p.get("cache_hit_per_mtok", 0.0))
            + int(tokens_out or 0) / 1e6 * float(p.get("out_per_mtok", 0.0))
        )

    def image_cost(self, provider: str) -> float:
        p = ((self.pricing.get("image") or {}).get(provider) or {}) if isinstance(self.pricing.get("image"), dict) else {}
        return float(p.get("per_call", 0.0)) if isinstance(p, dict) else 0.0

    def video_cost(self, provider: str, model: str, seconds: float) -> float:
        vp = self.pricing.get("video") or {}
        p = vp.get(provider) if isinstance(vp, dict) else {}
        if isinstance(p, dict) and model and isinstance(p.get(model), dict):
            p = p[model]
        if not isinstance(p, dict):
            return 0.0
        return float(p.get("per_second", 0.0)) * float(seconds)

    def tts_cost(self, provider: str, chars: int) -> float:
        p = ((self.pricing.get("tts") or {}).get(provider) or {}) if isinstance(self.pricing.get("tts"), dict) else {}
        return float(p.get("per_1k_chars", 0.0)) * (int(chars or 0) / 1000.0) if isinstance(p, dict) else 0.0

    def worst_case(self, stage: str, model: str | None = None, provider: str | None = None, units: float = 1.0) -> float:
        """预算预检用的单次最坏估算。"""
        stage = (stage or "").upper()
        if stage == "TEXT":
            return 0.05
        if stage == "TTS":
            return 0.05
        if stage == "IMAGE":
            c = self.image_cost(provider or "")
            return c if c > 0 else 0.5
        if stage == "VIDEO":
            c = self.video_cost(provider or "", model or "", max(units, 4.0))
            return c if c > 0 else 2.0
        return 0.05


class BudgetGuard:
    """防超支守卫（全部参数化，可由用户通过 config / CLI / Web 调整）：

    - 单集预算：任务级 budget_limit 优先，缺省用 settings.budget_per_episode
    - 项目预算：settings.budget_per_project（同一 project 下所有任务累计）
    - 告警比例：settings.budget_warn_ratio（达到预算的该比例时发 budget.warning）
    - 超限动作：settings.budget_pause_on_exceed
        true  → 任务置 PAUSED 并抛 BudgetExceeded（中断调度）
        false → 仅发 budget.exceeded_warn_only 告警事件，不中断
    - 预估冗余：settings.budget_reserve_ratio（把单次最坏估算乘以该倍数再比较，预留重试开销）
    """

    def __init__(
        self,
        repo: Repo,
        pricer: Pricer | None = None,
        settings: Settings | None = None,
        events: Any = None,
    ):
        self.repo = repo
        self.pricer = pricer or Pricer()
        self.settings = settings
        self.events = events
        self._warned: set[str] = set()

    def _emit(self, event_type: str, payload: dict[str, Any], task_id: str | None) -> None:
        if self.events is not None:
            try:
                self.events.publish(event_type, payload, task_id=task_id)
            except Exception:  # pragma: no cover
                pass

    def _cfg(self, name: str, default: Any) -> Any:
        return getattr(self.settings, name, default) if self.settings is not None else default

    async def check(
        self,
        task_id: str | None,
        stage: str,
        est: float | None = None,
        model: str | None = None,
        provider: str | None = None,
    ) -> None:
        if not task_id:
            return
        task = self.repo.get_task(task_id)
        if not task:
            return

        raw_est = self.pricer.worst_case(stage, model=model, provider=provider) if est is None else float(est)
        reserve = float(self._cfg("budget_reserve_ratio", 1.2) or 1.2)
        est_reserved = raw_est * max(1.0, reserve)

        actual = float(task.get("cost_actual") or 0.0)
        ep_limit = task.get("budget_limit")
        if ep_limit is None and self.settings is not None:
            ep_limit = self.settings.budget_per_episode
        project = task.get("project") or ""
        project_actual = self.repo.project_cost(project) if project else 0.0
        proj_limit = self._cfg("budget_per_project", None)
        warn_ratio = float(self._cfg("budget_warn_ratio", 0.8))
        pause_on_exceed = bool(self._cfg("budget_pause_on_exceed", True))

        breaches: list[tuple[str, float, float]] = []
        if ep_limit is not None and actual + est_reserved > float(ep_limit):
            breaches.append(("episode", actual + est_reserved, float(ep_limit)))
        if proj_limit is not None and project_actual + est_reserved > float(proj_limit):
            breaches.append(("project", project_actual + est_reserved, float(proj_limit)))

        if breaches:
            scope, used, limit = breaches[0]
            payload = {
                "scope": scope,
                "stage": stage,
                "used": round(used, 4),
                "limit": limit,
                "pause_on_exceed": pause_on_exceed,
            }
            if pause_on_exceed:
                if task.get("status") != "PAUSED":
                    self.repo.set_task_status(task_id, "PAUSED")
                self._emit("budget.exceeded", payload, task_id)
                raise BudgetExceeded(task_id, used, limit)
            key = f"over:{task_id}:{scope}"
            if key not in self._warned:
                self._warned.add(key)
                self._emit("budget.exceeded_warn_only", payload, task_id)
            return

        # 未超限：检查告警阈值（去重，每个任务/项目只告警一次）
        if ep_limit is not None and float(ep_limit) > 0:
            if actual + est_reserved >= float(ep_limit) * warn_ratio:
                key = f"warn:{task_id}:episode"
                if key not in self._warned:
                    self._warned.add(key)
                    self._emit(
                        "budget.warning",
                        {"scope": "episode", "stage": stage, "used": round(actual + est_reserved, 4), "limit": float(ep_limit)},
                        task_id,
                    )
        if proj_limit is not None and float(proj_limit) > 0 and project:
            if project_actual + est_reserved >= float(proj_limit) * warn_ratio:
                key = f"warn:{project}:project"
                if key not in self._warned:
                    self._warned.add(key)
                    self._emit(
                        "budget.warning",
                        {
                            "scope": "project",
                            "stage": stage,
                            "used": round(project_actual + est_reserved, 4),
                            "limit": float(proj_limit),
                        },
                        task_id,
                    )

    @staticmethod
    def pricer_for(settings: Settings) -> Pricer:
        return Pricer(settings.pricing)
