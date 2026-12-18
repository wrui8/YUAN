from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from ..config import ProviderItem
from ..db.repo import Repo
from ..errors import (
    BudgetExceeded,
    ContentPolicyError,
    PermanentError,
    ProviderUnavailable,
    RateLimitError,
    TransientError,
)
from .base import ProviderBase


def _iso_to_ts(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except Exception:
        return 0.0


def _ts_to_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class CircuitBreaker:
    """按 provider 熔断：连续失败 / 窗口失败达到阈值后打开 open_sec 秒，到期半开放行 1 次探测。"""

    def __init__(
        self,
        capability: str,
        repo: Repo | None = None,
        fail_threshold: int = 3,
        window_size: int = 10,
        window_fail_threshold: int = 5,
        open_sec: int = 60,
    ):
        self.capability = capability
        self.repo = repo
        self.fail_threshold = max(1, fail_threshold)
        self.window_size = max(1, window_size)
        self.window_fail_threshold = max(1, window_fail_threshold)
        self.open_sec = max(1, open_sec)
        self._state: dict[str, dict[str, Any]] = {}

    def _get(self, provider: str) -> dict[str, Any]:
        if provider not in self._state:
            st = {"consecutive_fail": 0, "window_ok": 0, "window_fail": 0, "open_until": 0.0}
            if self.repo is not None:
                row = self.repo.get_provider_health(provider, self.capability)
                if row:
                    st["consecutive_fail"] = int(row.get("consecutive_fail") or 0)
                    st["window_ok"] = int(row.get("window_ok") or 0)
                    st["window_fail"] = int(row.get("window_fail") or 0)
                    st["open_until"] = _iso_to_ts(row.get("circuit_open_until"))
            self._state[provider] = st
        return self._state[provider]

    def _save(self, provider: str, st: dict[str, Any]) -> None:
        if self.repo is not None:
            try:
                self.repo.save_provider_health(
                    provider,
                    self.capability,
                    st["consecutive_fail"],
                    st["window_ok"],
                    st["window_fail"],
                    _ts_to_iso(st["open_until"]) if st["open_until"] else None,
                )
            except Exception:
                pass

    def is_open(self, provider: str) -> bool:
        st = self._get(provider)
        now = time.time()
        if st["open_until"] > now:
            return True
        if st["open_until"] and st["open_until"] <= now:
            # 半开：放行一次探测；若再次失败 consecutive 立刻回到阈值并重新打开
            st["open_until"] = 0.0
            st["consecutive_fail"] = max(0, self.fail_threshold - 1)
            self._save(provider, st)
        return False

    def record_success(self, provider: str) -> None:
        st = self._get(provider)
        st["consecutive_fail"] = 0
        st["window_ok"] += 1
        if st["window_ok"] + st["window_fail"] > self.window_size:
            st["window_ok"], st["window_fail"] = 1, 0
        self._save(provider, st)

    def record_failure(self, provider: str) -> None:
        st = self._get(provider)
        st["consecutive_fail"] += 1
        st["window_fail"] += 1
        if st["consecutive_fail"] >= self.fail_threshold or st["window_fail"] >= self.window_fail_threshold:
            st["open_until"] = time.time() + self.open_sec
        self._save(provider, st)


class ProviderChain:
    """failover 链：按顺序尝试 provider；熔断中的跳过；瞬时错误切下一个；预算/内容审核错误直接抛出。"""

    def __init__(
        self,
        capability: str,
        entries: list[tuple[ProviderItem, ProviderBase]],
        breaker: CircuitBreaker,
    ):
        self.capability = capability
        self.entries = entries
        self.breaker = breaker

    @property
    def empty(self) -> bool:
        return not self.entries

    def first_concurrency(self, default: int = 2) -> int:
        return self.entries[0][0].concurrency if self.entries else default

    @property
    def fingerprint(self) -> str:
        """整条 chain 的签名（含 provider:model 顺序），用作缓存键的一部分：换引擎不会误命中旧缓存。"""
        return "→".join(f"{item.provider}:{item.model or ''}" for item, _ in self.entries)

    def subset(self, provider: str) -> "ProviderChain | None":
        """显式指定引擎重跑：取出匹配 provider 的子链（共享熔断器），没有则返回 None。"""
        name = (provider or "").lower()
        entries = [(item, prov) for item, prov in self.entries if item.provider.lower() == name]
        if not entries:
            return None
        return ProviderChain(self.capability, entries, self.breaker)

    def first_duration_options(self) -> list[int]:
        for item, provider in self.entries:
            opts = list(item.duration_options or getattr(provider, "duration_options", []) or [])
            if opts:
                return opts
        return []

    def is_available(self) -> bool:
        if not self.entries:
            return False
        return any(not self.breaker.is_open(item.provider) for item, _ in self.entries)

    async def run(self, method: str, *args: Any, **kwargs: Any) -> tuple[Any, str]:
        last_exc: Exception | None = None
        for item, provider in self.entries:
            name = item.provider
            if self.breaker.is_open(name):
                last_exc = ProviderUnavailable(f"provider {name} 熔断中")
                continue
            try:
                result = await getattr(provider, method)(*args, **kwargs)
            except (BudgetExceeded, ContentPolicyError, PermanentError):
                raise
            except (TransientError, RateLimitError, ProviderUnavailable) as exc:
                self.breaker.record_failure(name)
                last_exc = exc
                continue
            except Exception as exc:
                self.breaker.record_failure(name)
                last_exc = exc
                continue
            else:
                self.breaker.record_success(name)
                return result, name
        raise last_exc or ProviderUnavailable(f"{self.capability}: 无可用 Provider（chain 为空或全部熔断）")
