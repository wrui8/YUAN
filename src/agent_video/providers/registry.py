from __future__ import annotations

import logging

from ..config import ProviderItem, Settings
from ..db.repo import Repo
from ..errors import PermanentError
from ..media.ffmpeg import FFmpegRunner
from .base import ImageProvider, ProviderBase, TTSProvider, VideoProvider
from .chain import CircuitBreaker, ProviderChain
from .fake import FakeImageProvider, FakeTTSProvider, FakeVideoProvider
from .image_comfyui import ComfyUIImageProvider
from .image_wanxiang import WanxiangImageProvider
from .tts_local import LocalTTSProvider
from .tts_volcengine import VolcengineTTSProvider
from .video_minimax import MinimaxVideoProvider
from .video_vidu import ViduVideoProvider

logger = logging.getLogger("agent_video.providers")


def create_provider(
    capability: str,
    item: ProviderItem,
    *,
    runner: FFmpegRunner | None = None,
    settings: Settings | None = None,
) -> ProviderBase:
    """按 provider 名构建适配器。

    生图：本地 comfyui（ComfyUI API）/ 云 wanxiang（通义万相）
    配音：本地 local_tts（OpenAI 兼容 /audio/speech）/ 云 volcengine（火山/豆包 TTS）
    视频：云 minimax（Hailuo）/ vidu；本地降级 kenburns
    测试：fake
    本地与云可同时列入 chain，按顺序 failover。
    """
    name = (item.provider or "").lower()
    if name == "fake":
        if capability == "image":
            return FakeImageProvider(item)
        if capability == "video":
            if runner is None or settings is None:
                raise PermanentError("FakeVideoProvider 需要 runner 与 settings")
            return FakeVideoProvider(item, runner, settings)
        if capability == "tts":
            sample_rate = settings.providers.tts.sample_rate if settings else 48000
            return FakeTTSProvider(item, sample_rate=sample_rate)
    if capability == "image" and name == "wanxiang":
        return WanxiangImageProvider(item)
    if capability == "image" and name == "comfyui":
        return ComfyUIImageProvider(item)
    if capability == "video" and name == "minimax":
        return MinimaxVideoProvider(item)
    if capability == "video" and name == "vidu":
        return ViduVideoProvider(item)
    if capability == "tts" and name == "volcengine":
        sample_rate = settings.providers.tts.sample_rate if settings else 48000
        return VolcengineTTSProvider(item, sample_rate=sample_rate)
    if capability == "tts" and name in ("local_tts", "openai_tts"):
        sample_rate = settings.providers.tts.sample_rate if settings else 48000
        return LocalTTSProvider(item, sample_rate=sample_rate)
    raise PermanentError(
        f"Provider '{item.provider}' 未接入 {capability} 适配器；"
        f"当前内置: fake / wanxiang·comfyui(image) / minimax·vidu(video) / volcengine·local_tts(tts)。"
    )


def build_chains(settings: Settings, repo: Repo | None, runner: FFmpegRunner | None = None) -> dict[str, ProviderChain]:
    r = settings.resilience
    chains: dict[str, ProviderChain] = {}
    configs = {
        "image": settings.providers.image,
        "video": settings.providers.video,
        "tts": settings.providers.tts,
    }
    for capability, cfg in configs.items():
        entries: list[tuple[ProviderItem, ProviderBase]] = []
        for item in cfg.items():
            try:
                provider = create_provider(capability, item, runner=runner, settings=settings)
            except Exception as exc:
                logger.warning("provider 初始化跳过 %s/%s: %s", capability, item.provider, exc)
                continue
            entries.append((item, provider))
        breaker = CircuitBreaker(
            capability,
            repo,
            fail_threshold=r.circuit_fail_threshold,
            window_size=r.circuit_window_size,
            window_fail_threshold=r.circuit_window_fail_threshold,
            open_sec=r.circuit_open_sec,
        )
        chains[capability] = ProviderChain(capability, entries, breaker)
    return chains
