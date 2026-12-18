"""本地配音适配器：OpenAI 兼容的本地 TTS 服务（POST /audio/speech）。

适配的本地服务（任选其一，自托管、免费）：
- Kokoro-FastAPI（CPU 可跑，推荐入门，默认 http://127.0.0.1:8880/v1）
- openedai-speech / sherpa-onnx / ChatTTS / CosyVoice 的 OpenAI 兼容封装
- 任何实现 `POST {base_url}/audio/speech` 的服务：
    body {"model": ..., "input": text, "voice": voice_id, "response_format": "wav", "speed": 1.0}
    返回音频二进制（wav）

配置示例（config.json）：
  {
    "provider": "local_tts",
    "base_url": "http://127.0.0.1:8880/v1",
    "model": "kokoro",
    "api_key_env": "",
    "concurrency": 2,
    "response_format": "wav",
    "default_voice": "zf_xiaoxiao"
  }
voice_id 在 voice_profiles.json 中按 voice_type 配置；本地服务无需 key 时 api_key_env 留空即可。
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx

from ..errors import ContentValidationError, PermanentError
from ..models.provider_io import AudioResult, TTSRequest
from ._http import check_status, resolve_secret
from .base import TTSProvider


class LocalTTSProvider(TTSProvider):
    name = "local_tts"

    def __init__(self, item, sample_rate: int = 48000, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(item)
        self.extra = dict(getattr(item, "model_extra", None) or {})
        self.base_url = (item.base_url or self.extra.get("base_url") or "http://127.0.0.1:8880/v1").rstrip("/")
        self.model = item.model or self.extra.get("model") or "kokoro"
        self.api_key_env = item.api_key_env or ""
        self.default_voice = str(self.extra.get("default_voice", "zf_xiaoxiao"))
        self.response_format = str(self.extra.get("response_format", "wav"))
        self.sample_rate = int(sample_rate)
        self.timeout = float(self.extra.get("timeout_sec", 120))
        self.transport = transport

    async def synthesize(self, req: TTSRequest) -> AudioResult:
        headers = {"Content-Type": "application/json"}
        key = resolve_secret(self.api_key_env, getattr(self.item, "api_key", "") or self.extra.get("api_key", ""))
        if key:
            headers["Authorization"] = f"Bearer {key}"
        voice = req.voice_id or self.default_voice
        payload: dict = {
            "model": self.model,
            "input": req.text,
            "voice": voice,
            "response_format": self.response_format,
        }
        if req.speed and abs(float(req.speed) - 1.0) > 1e-6:
            payload["speed"] = float(req.speed)

        async with httpx.AsyncClient(
            base_url=self.base_url, timeout=self.timeout, transport=self.transport
        ) as client:
            try:
                r = await client.post("/audio/speech", json=payload, headers=headers)
            except httpx.HTTPError as exc:
                raise PermanentError(
                    f"无法连接本地 TTS 服务 {self.base_url}（请确认服务已启动）: {exc}"
                ) from exc
            check_status(r, "local_tts")
            content = r.content

        if len(content) < 100:
            raise ContentValidationError("local_tts 未返回音频数据（检查 voice_id 与本地服务日志）")
        out = Path(req.output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".tmp")
        tmp.write_bytes(content)
        os.replace(tmp, out)
        return AudioResult(
            file_path=out,
            duration_sec=0.0,  # 由 TTS 阶段用 ffprobe 实测
            cost_est=0.0,  # 本地生成零边际成本
            raw_meta={"provider": "local_tts", "voice_id": voice, "model": self.model},
        )
