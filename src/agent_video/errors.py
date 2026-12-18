"""统一错误分类（与《Agent 架构文档》§4 / 详细设计 §6.11 对应）。"""

from __future__ import annotations


class AgentVideoError(Exception):
    """所有业务异常基类。"""


class TransientError(AgentVideoError):
    """瞬时错误：超时、连接重置、5xx，可重试。"""


class RateLimitError(TransientError):
    """429 / QPS 限流。retry_after 为供应商建议等待秒数。"""

    def __init__(self, message: str = "rate limited", retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class ContentValidationError(AgentVideoError):
    """内容校验失败：JSON 非法、schema 不符、产物尺寸/时长异常。可带提示重试。"""


class ContentPolicyError(AgentVideoError):
    """供应商内容审核拒绝。"""


class PermanentError(AgentVideoError):
    """永久错误：401/402/400 参数错误，不重试。"""


class BudgetExceeded(AgentVideoError):
    """预算守卫拦截，任务进入 PAUSED。"""

    def __init__(self, task_id: str, actual: float, limit: float):
        super().__init__(f"task {task_id} budget exceeded: actual={actual:.2f} limit={limit:.2f}")
        self.task_id = task_id
        self.actual = actual
        self.limit = limit


class PermissionDenied(AgentVideoError):
    """Agent 调用了权限矩阵之外的工具。"""


class ToolError(AgentVideoError):
    """工具执行失败（非瞬时）。"""


class FFmpegError(AgentVideoError):
    """ffmpeg / ffprobe 子进程失败。"""


class ProviderUnavailable(AgentVideoError):
    """所有 Provider 均不可用（熔断 / 未配置）。"""
