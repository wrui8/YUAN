from __future__ import annotations

from abc import ABC, abstractmethod

from ..config import ProviderItem
from ..models.provider_io import (
    AudioResult,
    ImageRequest,
    ImageResult,
    TTSRequest,
    VideoRequest,
    VideoResult,
)

# 本地（不花钱）引擎的 provider 名；其余非 fake 视为外部 API
LOCAL_PROVIDERS = frozenset({"comfyui", "local_tts", "openai_tts", "kenburns"})

# 大类展示名：assets.engine -> 中文标签
ENGINE_LABELS = {
    "local": "本地",
    "external": "外部",
    "fake": "测试",
    "unknown": "未知",
}


def classify_engine(provider: str | None) -> str:
    """把 provider 名归类为大类：local / external / fake，用于 assets.engine 列与 UI 来源徽标。"""
    if not provider:
        return "unknown"
    p = provider.lower()
    if p == "fake":
        return "fake"
    if p in LOCAL_PROVIDERS:
        return "local"
    return "external"


class ProviderBase(ABC):
    name: str = "base"

    def __init__(self, item: ProviderItem | None = None):
        self.item = item or ProviderItem(provider=self.name)
        self.model = self.item.model


class ImageProvider(ProviderBase):
    name = "base"

    @abstractmethod
    async def generate(self, req: ImageRequest) -> ImageResult: ...


class VideoProvider(ProviderBase):
    name = "base"
    duration_options: list[int] = []

    @abstractmethod
    async def generate(self, req: VideoRequest) -> VideoResult: ...


class TTSProvider(ProviderBase):
    name = "base"

    @abstractmethod
    async def synthesize(self, req: TTSRequest) -> AudioResult: ...
