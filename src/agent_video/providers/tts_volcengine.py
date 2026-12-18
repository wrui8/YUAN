"""火山引擎 / 豆包语音合成大模型（v3 单向流式接口）适配器。

接口：POST https://openspeech.bytedance.com/api/v3/tts/unidirectional
鉴权（请求头）：
  X-Api-App-Id      应用 ID        ← 环境变量由 config extra 的 app_id_env 指定（默认 VOLC_TTS_APP_ID）
  X-Api-Access-Key  访问令牌       ← 环境变量由 config 的 api_key_env 指定（默认 VOLC_TTS_ACCESS_KEY）
  X-Api-Resource-Id 资源 ID（默认 volc.service_type.10029）
  X-Api-Request-Id  每次请求唯一 UUID
响应：逐行 JSON，字段 data 为 base64 音频分片，累加后写入 WAV（format=wav）。

配置示例（config.json）：
  {"provider": "volcengine", "api_key_env": "VOLC_TTS_ACCESS_KEY",
   "app_id_env": "VOLC_TTS_APP_ID", "resource_id": "volc.service_type.10029", "concurrency": 4}
音色：每个角色的 voice_id 填豆包音色 ID（如 zh_female_xiaohe_uranus_bigtts / zh_male_...），
      在项目根目录 voice_profiles.json 中按 voice_type 配置。
"""

from __future__ import annotations

import base64
import json
import os
from uuid import uuid4

import httpx

from ..errors import ContentPolicyError, ContentValidationError, PermanentError, RateLimitError, TransientError
from ..models.provider_io import AudioResult, TTSRequest
from ._http import resolve_secret
from .base import TTSProvider


class VolcengineTTSProvider(TTSProvider):
    name = "volcengine"

    def __init__(self, item, sample_rate: int = 48000):
        super().__init__(item)
        self.extra = dict(getattr(item, "model_extra", None) or {})
        self.api_key_env = item.api_key_env or "VOLC_TTS_ACCESS_KEY"
        self.app_id_env = str(self.extra.get("app_id_env") or "VOLC_TTS_APP_ID")
        self.resource_id = str(self.extra.get("resource_id") or "volc.service_type.10029")
        self.base_url = (item.base_url or "https://openspeech.bytedance.com").rstrip("/")
        self.sample_rate = int(sample_rate)
        self.default_speaker = str(self.extra.get("default_speaker") or "zh_female_xiaohe_uranus_bigtts")

    async def synthesize(self, req: TTSRequest) -> AudioResult:
        app_id = str(getattr(self.item, "app_id", "") or self.extra.get("app_id", "") or os.environ.get(self.app_id_env, ""))
        token = resolve_secret(
            self.api_key_env, getattr(self.item, "api_key", "") or self.extra.get("api_key", "")
        )
        if not app_id or not token:
            raise PermanentError(
                f"缺少火山 TTS 环境变量：{self.app_id_env} / {self.api_key_env}（应用 ID 与 Access Key）"
            )
        speech_rate = int(round((float(req.speed or 1.0) - 1.0) * 100))
        body = {
            "user": {"uid": "agent-video"},
            "req_params": {
                "text": req.text,
                "speaker": req.voice_id or self.default_speaker,
                "audio_params": {
                    "format": "wav",
                    "sample_rate": self.sample_rate,
                    "speech_rate": max(-50, min(100, speech_rate)),
                },
            },
        }
        headers = {
            "X-Api-App-Id": app_id,
            "X-Api-Access-Key": token,
            "X-Api-Resource-Id": self.resource_id,
            "X-Api-Request-Id": str(uuid4()),
            "Content-Type": "application/json",
        }
        audio = bytearray()
        async with httpx.AsyncClient(base_url=self.base_url, timeout=120) as client:
            async with client.stream("POST", "/api/v3/tts/unidirectional", json=body, headers=headers) as r:
                if r.status_code >= 400:
                    text = (await r.aread()).decode("utf-8", errors="replace")[:500]
                    if r.status_code == 429:
                        raise RateLimitError(f"火山 TTS 429: {text[:200]}")
                    if r.status_code >= 500:
                        raise TransientError(f"火山 TTS {r.status_code}: {text[:200]}")
                    low = text.lower()
                    if any(k in low for k in ("sensitive", "policy", "审核", "敏感", "违规")):
                        raise ContentPolicyError(f"火山 TTS 内容审核拒绝: {text[:200]}")
                    raise PermanentError(f"火山 TTS 请求失败 {r.status_code}: {text[:200]}")
                async for line in r.aiter_lines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    data_b64 = obj.get("data")
                    if data_b64:
                        try:
                            audio.extend(base64.b64decode(data_b64))
                        except Exception:
                            pass
                    code = obj.get("code")
                    if code not in (None, 0, 20000000):
                        msg = str(obj.get("message") or "")
                        if any(k in msg.lower() for k in ("sensitive", "policy", "审核", "敏感", "违规")):
                            raise ContentPolicyError(f"火山 TTS 内容审核拒绝({code}): {msg[:200]}")
                        raise PermanentError(f"火山 TTS 错误 code={code}: {msg[:200]}")

        if len(audio) < 100:
            raise ContentValidationError("火山 TTS 未返回音频数据（检查 voice_id / 资源 ID / 配额）")
        out = req.output_path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(bytes(audio))
        return AudioResult(
            file_path=out,
            duration_sec=0.0,  # 由 TTS 阶段用 ffprobe 实测
            cost_est=0.0,
            raw_meta={
                "provider": "volcengine",
                "model": str(self.item.model or self.extra.get("model") or "doubao-tts-v3"),
                "voice_id": req.voice_id,
            },
        )
