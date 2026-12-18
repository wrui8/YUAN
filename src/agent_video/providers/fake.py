"""本地 Fake Provider：零外部依赖，用于测试、演示与离线跑通整条链路。

- FakeTTSProvider：纯 stdlib wave 生成静音 WAV，时长 ≈ 字数 / 4（4 字/秒）
- FakeImageProvider：Pillow 生成渐变色 PNG
- FakeVideoProvider：ffmpeg 由静态图生成指定档位时长的 mp4
"""

from __future__ import annotations

import wave
from pathlib import Path

from ..config import ProviderItem, Settings
from ..errors import ContentValidationError
from ..models.provider_io import (
    AudioResult,
    ImageRequest,
    ImageResult,
    TTSRequest,
    VideoRequest,
    VideoResult,
)
from .base import ImageProvider, TTSProvider, VideoProvider


class FakeTTSProvider(TTSProvider):
    name = "fake"

    def __init__(self, item: ProviderItem | None = None, sample_rate: int = 48000):
        super().__init__(item or ProviderItem(provider="fake"))
        self.sample_rate = sample_rate

    @staticmethod
    def estimate_duration(text: str) -> float:
        return max(0.4, len(text) / 4.0)

    async def synthesize(self, req: TTSRequest) -> AudioResult:
        duration = max(0.4, self.estimate_duration(req.text) / max(0.1, float(req.speed or 1.0)))
        out = Path(req.output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        frames = int(round(duration * self.sample_rate))
        with wave.open(str(out), "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(self.sample_rate)
            wf.writeframes(b"\x00\x00\x00\x00" * frames)
        return AudioResult(file_path=out, duration_sec=frames / self.sample_rate, cost_est=0.0, raw_meta={"fake": True, "model": "fake-tts"})


class FakeImageProvider(ImageProvider):
    name = "fake"

    def __init__(self, item: ProviderItem | None = None):
        super().__init__(item or ProviderItem(provider="fake"))

    async def generate(self, req: ImageRequest) -> ImageResult:
        from PIL import Image, ImageDraw

        try:
            w, h = (int(x) for x in req.resolution.lower().split("x"))
        except Exception:
            w, h = 1080, 1920
        img = Image.new("RGB", (w, h), (24, 32, 64))
        draw = ImageDraw.Draw(img)
        for y in range(h):
            shade = int(40 + 120 * (y / max(1, h)))
            draw.line([(0, y), (w, y)], fill=(shade // 2, shade // 3, min(255, shade + 40)))
        draw.text((max(8, w // 20), max(8, h // 20)), req.scene_id, fill=(255, 255, 255))
        out = Path(req.output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out, format="PNG")
        return ImageResult(file_path=out, cost_est=0.0, raw_meta={"fake": True, "model": "fake-image", "size": [w, h]})


class FakeVideoProvider(VideoProvider):
    name = "fake"
    duration_options = [4, 6, 10]

    def __init__(self, item: ProviderItem | None, runner, settings: Settings):
        super().__init__(item or ProviderItem(provider="fake", duration_options=[4, 6, 10]))
        self.runner = runner
        self.settings = settings
        if self.item.duration_options:
            self.duration_options = list(self.item.duration_options)

    async def generate(self, req: VideoRequest) -> VideoResult:
        if not Path(req.image_path).exists():
            raise ContentValidationError(f"静态图不存在: {req.image_path}")
        bucket = int(req.duration_bucket_sec or (self.duration_options[0] if self.duration_options else 4))
        out = Path(req.output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        fps, w, h = self.settings.video_fps, self.settings.width, self.settings.height
        await self.runner.run(
            [
                "-hide_banner", "-loglevel", "error", "-y",
                "-loop", "1", "-framerate", str(fps),
                "-i", str(req.image_path),
                "-t", str(bucket),
                "-vf", f"fps={fps},scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},format=yuv420p",
                "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p",
                str(out),
            ]
        )
        return VideoResult(file_path=out, bucket_sec=bucket, cost_est=0.0, raw_meta={"fake": True, "model": "fake-video"})
