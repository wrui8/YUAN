"""MiniMax（海螺 Hailuo）图生视频适配器（v1 接口：POST /v1/video_generation）。

鉴权：Authorization: Bearer <MINIMAX_API_KEY>
流程：提交任务（first_frame_image 传 data URL）→ 轮询 /v1/query/video_generation 拿 file_id
     → /v1/files/retrieve 拿 download_url → 下载。

配置示例（config.json）：
  {"provider": "minimax", "model": "MiniMax-Hailuo-2.3",
   "duration_options": [6, 10], "api_key_env": "MINIMAX_API_KEY", "concurrency": 2,
   "resolution": "768P", "base_url": "https://api.minimax.cn"}
注：
- 若使用 MiniMax-H3（/v2/video_generation，多模态 content 入参），接口字段不同，请按官方文档调整 _build_payload / 提交路径。
- duration_options 必须与所选模型实际档位一致（Hailuo-2.3 为 6/10 秒；Hailuo-02 为 6/10 秒；512P 支持 6/10）。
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


class MinimaxVideoProvider(VideoProvider):
    name = "minimax"

    def __init__(self, item):
        super().__init__(item)
        self.extra = dict(getattr(item, "model_extra", None) or {})
        self.api_key_env = item.api_key_env or "MINIMAX_API_KEY"
        self.model = item.model or "MiniMax-Hailuo-2.3"
        self.base_url = (item.base_url or "https://api.minimax.cn").rstrip("/")
        self.duration_options = list(item.duration_options or [6, 10])

    async def generate(self, req: VideoRequest) -> VideoResult:
        api_key = resolve_secret(self.api_key_env, getattr(self.item, "api_key", "") or self.extra.get("api_key", ""))
        if not api_key:
            raise PermanentError(f"缺少环境变量 {self.api_key_env}（MiniMax API Key）")
        duration = int(req.duration_bucket_sec or self.duration_options[0])
        prompt = req.motion_prompt or _MOTION_PROMPTS.get(req.camera_move, _MOTION_PROMPTS["static"])
        payload = {
            "model": self.model,
            "prompt": prompt,
            "first_frame_image": file_to_data_url(req.image_path),
            "duration": duration,
            "resolution": str(self.extra.get("resolution", "768P")),
        }
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        async with httpx.AsyncClient(base_url=self.base_url, timeout=120, follow_redirects=True) as client:
            r = await client.post("/v1/video_generation", json=payload, headers=headers)
            check_status(r, "MiniMax")
            data = r.json()
            task_id = data.get("task_id")
            if not task_id:
                raise PermanentError(f"MiniMax 未返回 task_id: {str(data)[:300]}")

            async def fetch():
                resp = await client.get(
                    "/v1/query/video_generation", params={"task_id": task_id}, headers={"Authorization": f"Bearer {api_key}"}
                )
                check_status(resp, "MiniMax")
                return resp.json()

            final = await poll_task(
                fetch,
                is_done=lambda d: str(d.get("status", "")).lower() == "success",
                is_failed=lambda d: str(d.get("status", "")).lower() in ("fail", "failed"),
                timeout=float(self.extra.get("poll_timeout_sec", 1200)),
                interval=float(self.extra.get("poll_interval_sec", 5)),
                provider="MiniMax",
            )
            file_id = final.get("file_id")
            if not file_id:
                raise PermanentError(f"MiniMax 任务成功但无 file_id: {str(final)[:300]}")
            r2 = await client.get(
                "/v1/files/retrieve", params={"file_id": file_id}, headers={"Authorization": f"Bearer {api_key}"}
            )
            check_status(r2, "MiniMax")
            file_info = (r2.json().get("file") or {})
            url = file_info.get("download_url")
            if not url:
                raise PermanentError(f"MiniMax 未返回 download_url: {str(r2.json())[:300]}")
            await download_file(client, url, req.output_path)

        return VideoResult(
            file_path=req.output_path,
            bucket_sec=duration,
            cost_est=0.0,  # 由 pipeline 按 pricing.video.minimax 估算
            raw_meta={"task_id": task_id, "model": self.model, "file_id": file_id},
        )
