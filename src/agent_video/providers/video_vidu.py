"""Vidu 图生视频适配器（ent/v2/img2video）。

鉴权：Authorization: Token <VIDU_API_KEY>
流程：POST /ent/v2/img2video（images 传 data URL）→ 轮询 GET /ent/v2/tasks/{task_id}/creations
     → state=success 时取 creations[0].url 下载。

配置示例（config.json）：
  {"provider": "vidu", "model": "viduq1", "duration_options": [4, 8],
   "api_key_env": "VIDU_API_KEY", "concurrency": 2, "resolution": "1080p",
   "base_url": "https://api.vidu.cn"}
注：海外站 base_url 用 https://api.vidu.com；duration 可选值以所选模型为准（常见 4 / 8 秒）。
"""

from __future__ import annotations

import os

import httpx

from ..errors import PermanentError
from ..models.provider_io import VideoRequest, VideoResult
from ._http import check_status, download_file, file_to_data_url, poll_task, resolve_secret
from .base import VideoProvider

_MOTION_PROMPTS = {
    "static": "subtle breathing, minimal movement, static camera",
    "slow_pan_left": "camera slowly panning to the left",
    "slow_pan_right": "camera slowly panning to the right",
    "zoom_in": "slow zoom in, push toward the subject",
    "zoom_out": "slow zoom out, pull away from the subject",
    "parallax": "slow parallax movement with subtle depth shift",
}


class ViduVideoProvider(VideoProvider):
    name = "vidu"

    def __init__(self, item):
        super().__init__(item)
        self.extra = dict(getattr(item, "model_extra", None) or {})
        self.api_key_env = item.api_key_env or "VIDU_API_KEY"
        self.model = item.model or "viduq1"
        self.base_url = (item.base_url or "https://api.vidu.cn").rstrip("/")
        self.duration_options = list(item.duration_options or [4, 8])

    async def generate(self, req: VideoRequest) -> VideoResult:
        api_key = resolve_secret(self.api_key_env, getattr(self.item, "api_key", "") or self.extra.get("api_key", ""))
        if not api_key:
            raise PermanentError(f"缺少环境变量 {self.api_key_env}（Vidu API Key）")
        duration = int(req.duration_bucket_sec or self.duration_options[0])
        payload: dict = {
            "model": self.model,
            "images": [file_to_data_url(req.image_path)],
            "duration": duration,
            "resolution": str(self.extra.get("resolution", "1080p")),
        }
        prompt = req.motion_prompt or _MOTION_PROMPTS.get(req.camera_move)
        if prompt:
            payload["prompt"] = prompt
        if self.extra.get("movement_amplitude"):
            payload["movement_amplitude"] = self.extra["movement_amplitude"]
        headers = {"Authorization": f"Token {api_key}", "Content-Type": "application/json"}
        async with httpx.AsyncClient(base_url=self.base_url, timeout=120, follow_redirects=True) as client:
            r = await client.post("/ent/v2/img2video", json=payload, headers=headers)
            check_status(r, "Vidu")
            data = r.json()
            task_id = data.get("task_id") or (data.get("data") or {}).get("task_id")
            if not task_id:
                raise PermanentError(f"Vidu 未返回 task_id: {str(data)[:300]}")

            async def fetch():
                resp = await client.get(f"/ent/v2/tasks/{task_id}/creations", headers={"Authorization": f"Token {api_key}"})
                check_status(resp, "Vidu")
                return resp.json()

            def _state(d: dict) -> str:
                return str(d.get("state") or (d.get("data") or {}).get("state") or "").lower()

            final = await poll_task(
                fetch,
                is_done=lambda d: _state(d) == "success",
                is_failed=lambda d: _state(d) in ("failed", "fail", "canceled"),
                timeout=float(self.extra.get("poll_timeout_sec", 1200)),
                interval=float(self.extra.get("poll_interval_sec", 4)),
                provider="Vidu",
            )
            creations = final.get("creations") or (final.get("data") or {}).get("creations") or []
            url = None
            if creations:
                url = creations[0].get("url") or creations[0].get("cover_url")
            if not url:
                raise PermanentError(f"Vidu 任务成功但无结果 URL: {str(final)[:300]}")
            await download_file(client, url, req.output_path)

        return VideoResult(
            file_path=req.output_path,
            bucket_sec=duration,
            cost_est=0.0,
            raw_meta={"task_id": task_id, "model": self.model},
        )
