from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ProviderItem(BaseModel):
    """单一 Provider 配置（failover 链中的一个节点）。"""

    model_config = ConfigDict(extra="allow")

    provider: str
    model: str = ""
    api_key_env: str = ""
    api_key: str = ""  # 可直接写密钥（优先于环境变量；config.json 已被 .gitignore 忽略）
    app_id: str = ""  # 火山 TTS 可直接写 App ID
    concurrency: int = Field(default=2, ge=1)
    duration_options: list[int] = Field(default_factory=list)
    base_url: str = ""


class TextProviderConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    provider: str = "deepseek"
    model: str = "deepseek-flash"
    model_high: str = ""
    base_url: str = "https://api.deepseek.com"
    api_key_env: str = "DEEPSEEK_API_KEY"
    api_key: str = ""  # 可直接写密钥（优先级高于环境变量；注意 config.json 已在 .gitignore，勿提交仓库）
    timeout_sec: int = 120
    max_retry: int = 3
    concurrency: int = 2
    # 部分 OpenAI 兼容代理（如 LiteLLM 转发 deepseek-v4-flash）默认带思考模式（reasoning_content），
    # 设为 True 会在普通调用里附带 {"thinking": {"type": "disabled"}} 关闭，省 token 提速
    disable_thinking: bool = False

    @property
    def high_model(self) -> str:
        """无 pro 时回退 flash。"""
        return self.model_high or self.model


class MediaProviderConfig(BaseModel):
    """image / video：支持 failover 链（chain）或单 provider 简写。"""

    model_config = ConfigDict(extra="allow")

    enabled: bool = True
    provider: str = ""
    model: str = ""
    api_key_env: str = ""
    concurrency: int = 2
    duration_options: list[int] = Field(default_factory=list)
    chain: list[ProviderItem] = Field(default_factory=list)
    fallback: str = ""

    def items(self) -> list[ProviderItem]:
        if self.chain:
            return list(self.chain)
        if self.provider:
            return [
                ProviderItem(
                    provider=self.provider,
                    model=self.model,
                    api_key_env=self.api_key_env,
                    concurrency=self.concurrency,
                    duration_options=self.duration_options,
                )
            ]
        return []


class TTSProviderConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    provider: str = ""
    model: str = ""
    api_key_env: str = ""
    concurrency: int = 4
    chain: list[ProviderItem] = Field(default_factory=list)
    voices_file: str = "voice_profiles.json"
    narrator_voice_type: str = "narrator"
    sample_rate: int = 48000

    def items(self) -> list[ProviderItem]:
        if self.chain:
            return list(self.chain)
        if self.provider:
            return [
                ProviderItem(
                    provider=self.provider,
                    model=self.model,
                    api_key_env=self.api_key_env,
                    concurrency=self.concurrency,
                )
            ]
        return []


class ProvidersConfig(BaseModel):
    model_config = ConfigDict(extra="allow")

    text: TextProviderConfig = Field(default_factory=TextProviderConfig)
    image: MediaProviderConfig = Field(default_factory=MediaProviderConfig)
    video: MediaProviderConfig = Field(default_factory=lambda: MediaProviderConfig(enabled=True, fallback="kenburns"))
    tts: TTSProviderConfig = Field(default_factory=TTSProviderConfig)


class PathsConfig(BaseModel):
    db: str = "tasks.db"
    logs: str = "logs"
    cache: str = "cache"


class TTSConfig(BaseModel):
    speed: float = 1.0
    volume: float = 0.9
    pause_between_lines_sec: float = 0.3
    tail_pad_sec: float = 0.3


class SubtitleConfig(BaseModel):
    font_file: str = "C:/Windows/Fonts/simhei.ttf"
    font_size: int = 36
    outline_color: str = "black"
    position: str = "bottom"
    max_chars_per_line: int = 14


class AgentConfig(BaseModel):
    max_steps: int = Field(default=4, ge=1)
    max_tokens: int = Field(default=16000, ge=256)
    max_cost_cny: float = Field(default=0.5, ge=0)
    temperature: float = Field(default=0.2, ge=0, le=2)
    model: str = ""
    max_tool_calls: int = 12


class ResilienceConfig(BaseModel):
    circuit_fail_threshold: int = 3
    circuit_window_size: int = 10
    circuit_window_fail_threshold: int = 5
    circuit_open_sec: int = 60
    heartbeat_interval_sec: int = 10
    worker_stuck_sec: int = 30
    disk_free_min_gb: float = 2.0
    max_active_tasks: int = 1
    retry_backoff_base: float = 1.0


class MemoryConfig(BaseModel):
    rolling_summary_threshold_tokens: int = 24000
    fts_enabled: bool = True
    vector_search: bool = False


class EventsConfig(BaseModel):
    retain_days: int = 30
    max_rows: int = 500000


class NotificationsConfig(BaseModel):
    webhooks: list[str] = Field(default_factory=list)
    desktop_toast: bool = False


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    auth_token_env: str = "AV_AUTH_TOKEN"


class SchedulerConfig(BaseModel):
    """APScheduler 定时任务（每日备份 / 过期清理 / 失联心跳清理）。"""

    enabled: bool = True
    backup_time: str = "03:30"  # 本地时区 HH:MM
    backup_retain_days: int = 14
    prune_interval_minutes: int = 60
    stale_heartbeat_sec: int = 120


class Settings(BaseModel):
    model_config = ConfigDict(extra="allow")

    project_name: str = "project"
    aspect_ratio: str = "9:16"
    resolution: str = "1080x1920"
    art_style_prefix: str = "anime style, cinematic lighting, highly detailed"
    video_fps: int = 24
    max_retry: int = 3
    min_shot_sec: float = 2.0
    budget_per_project: float = 2000.0
    budget_per_episode: float = 100.0
    budget_unit: str = "CNY"
    budget_warn_ratio: float = Field(default=0.8, ge=0.0, le=1.0)
    budget_pause_on_exceed: bool = True
    budget_reserve_ratio: float = Field(default=1.2, ge=1.0, le=3.0)

    providers: ProvidersConfig = Field(default_factory=ProvidersConfig)
    pricing: dict[str, Any] = Field(default_factory=dict)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    tts_config: TTSConfig = Field(default_factory=TTSConfig)
    subtitle_config: SubtitleConfig = Field(default_factory=SubtitleConfig)
    agents: dict[str, AgentConfig] = Field(default_factory=dict)
    resilience: ResilienceConfig = Field(default_factory=ResilienceConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    events: EventsConfig = Field(default_factory=EventsConfig)
    notifications: NotificationsConfig = Field(default_factory=NotificationsConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)

    def agent_cfg(self, agent_name: str) -> AgentConfig:
        return self.agents.get(agent_name) or self.agents.get("default") or AgentConfig()

    @property
    def width(self) -> int:
        return int(self.resolution.split("x")[0])

    @property
    def height(self) -> int:
        return int(self.resolution.split("x")[1])


def default_config_dict(project_name: str = "project") -> dict[str, Any]:
    return {
        "project_name": project_name,
        "aspect_ratio": "9:16",
        "resolution": "1080x1920",
        "art_style_prefix": "anime style, cinematic lighting, highly detailed",
        "video_fps": 24,
        "max_retry": 3,
        "min_shot_sec": 2.0,
        "budget_per_project": 2000,
        "budget_per_episode": 100,
        "budget_unit": "CNY",
        "budget_warn_ratio": 0.8,
        "budget_pause_on_exceed": True,
        "budget_reserve_ratio": 1.2,
        "providers": {
            "text": {
                "provider": "deepseek",
                "model": "deepseek-flash",
                "model_high": "",
                "base_url": "https://api.deepseek.com",
                "api_key_env": "DEEPSEEK_API_KEY",
                "timeout_sec": 120,
                "max_retry": 3,
                "concurrency": 2,
            },
            "image": {"chain": [{"provider": "fake", "concurrency": 4}]},
            "video": {
                "enabled": True,
                "chain": [{"provider": "fake", "concurrency": 2, "duration_options": [4, 6, 10]}],
                "fallback": "kenburns",
            },
            "tts": {
                "chain": [{"provider": "fake", "concurrency": 4}],
                "voices_file": "voice_profiles.json",
                "narrator_voice_type": "narrator",
                "sample_rate": 48000,
            },
        },
        "pricing": {
            "text": {"deepseek-flash": {"in_per_mtok": 0.5, "out_per_mtok": 2.0}},
            "image": {"fake": {"per_call": 0.0}, "wanxiang": {"per_call": 0.2}},
            "video": {
                "fake": {"per_second": 0.0},
                "minimax": {"MiniMax-H3": {"per_second": 0.25}},
            },
            "tts": {"fake": {"per_1k_chars": 0.0}, "volcengine": {"per_1k_chars": 0.1}},
        },
        "paths": {"db": "tasks.db", "logs": "logs", "cache": "cache"},
        "tts_config": {"speed": 1.0, "volume": 0.9, "pause_between_lines_sec": 0.3, "tail_pad_sec": 0.3},
        "subtitle_config": {
            "font_file": "C:/Windows/Fonts/simhei.ttf",
            "font_size": 36,
            "outline_color": "black",
            "position": "bottom",
            "max_chars_per_line": 14,
        },
        "agents": {
            "default": {"max_steps": 4, "max_tokens": 16000, "max_cost_cny": 0.5, "temperature": 0.2},
            "StoryboardAgent": {"max_steps": 4, "max_tokens": 16000, "max_cost_cny": 0.5, "temperature": 0.2},
            "CriticAgent": {"max_steps": 6, "max_tokens": 16000, "max_cost_cny": 0.5, "temperature": 0.1},
            "WriterAgent": {"max_steps": 4, "max_tokens": 24000, "max_cost_cny": 1.0, "temperature": 0.7},
        },
        "resilience": {
            "circuit_fail_threshold": 3,
            "circuit_open_sec": 60,
            "heartbeat_interval_sec": 10,
            "worker_stuck_sec": 30,
            "disk_free_min_gb": 2,
            "max_active_tasks": 1,
        },
        "memory": {"rolling_summary_threshold_tokens": 24000, "fts_enabled": True, "vector_search": False},
        "events": {"retain_days": 30, "max_rows": 500000},
        "notifications": {"webhooks": [], "desktop_toast": False},
        "server": {"host": "127.0.0.1", "port": 8000, "auth_token_env": "AV_AUTH_TOKEN"},
        "scheduler": {
            "enabled": True,
            "backup_time": "03:30",
            "backup_retain_days": 14,
            "prune_interval_minutes": 60,
            "stale_heartbeat_sec": 120,
        },
    }


def _apply_env_overrides(settings: Settings) -> Settings:
    """容器/部署环境变量覆盖（优先级高于 config.json，便于 Docker 镜像复用同一份项目配置）。"""
    import os

    font = os.environ.get("AV_SUBTITLE_FONT_FILE")
    if font:
        settings.subtitle_config.font_file = font
    host = os.environ.get("AV_SERVER_HOST")
    if host:
        settings.server.host = host
    port = os.environ.get("AV_SERVER_PORT")
    if port:
        try:
            settings.server.port = int(port)
        except ValueError:
            pass
    sched = os.environ.get("AV_SCHEDULER_ENABLED")
    if sched is not None:
        settings.scheduler.enabled = sched.strip().lower() in ("1", "true", "yes", "on")
    return settings


def load_settings(project_root: Path | str, config_file: str | Path | None = None) -> Settings:
    """从项目根目录读取 config.json；缺省字段用默认值补齐；再应用环境变量覆盖。"""
    root = Path(project_root)
    cfg_path = Path(config_file) if config_file else root / "config.json"
    if cfg_path.exists():
        raw = json.loads(cfg_path.read_text(encoding="utf-8") or "{}")
    else:
        raw = {}
    return _apply_env_overrides(Settings.model_validate(raw))


def validate_settings(settings: Settings) -> list[str]:
    """返回配置问题列表（空列表 = 通过）。"""
    problems: list[str] = []
    if settings.max_retry < 1:
        problems.append("max_retry 必须 >= 1")
    if settings.video_fps < 1:
        problems.append("video_fps 必须 >= 1")
    try:
        w, h = settings.resolution.lower().split("x")
        if int(w) <= 0 or int(h) <= 0:
            problems.append(f"resolution 非法: {settings.resolution}")
    except Exception:
        problems.append(f"resolution 格式应为 宽x高: {settings.resolution}")
    if settings.aspect_ratio not in {"9:16", "16:9", "1:1", "4:3"}:
        problems.append(f"aspect_ratio 非推荐值: {settings.aspect_ratio}")
    if settings.budget_per_episode <= 0:
        problems.append("budget_per_episode 必须 > 0")
    for name, agent in settings.agents.items():
        if agent.max_steps < 1:
            problems.append(f"agents.{name}.max_steps 必须 >= 1")
    if not settings.providers.text.api_key_env:
        problems.append("providers.text.api_key_env 不能为空")
    return problems
