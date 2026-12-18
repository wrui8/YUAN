"""通义万相（DashScope）生图适配器。

协议：POST /api/v1/services/aigc/text2image/image-synthesis（异步任务）→ GET /api/v1/tasks/{task_id} 轮询。
鉴权：Authorization: Bearer <DASHSCOPE_API_KEY>
配置示例（config.json）：
  {"provider": "wanxiang", "model": "wanx2.1-t2i-turbo", "api_key_env": "DASHSCOPE_API_KEY", "concurrency": 3}
可选 extra 字段：
  "negative_prompt": "...", "size": "928*1664"（覆盖默认 9:16 尺寸）, "use_ref_img": true
注：参考图（ref_img）能力与所用模型版本相关，若模型不支持会返回 400，可在 config 设 "use_ref_img": false。
"""

from __future__ import annotations

import os

import httpx

from ..errors import PermanentError
from ..models.provider_io import ImageRequest, ImageResult
from ._http import check_status, download_file, file_to_data_url, poll_task, resolve_secret
from .base import ImageProvider

_SIZES_BY_ASPECT = {
    "9:16": "928*1664",
    "16:9": "1664*928",
    "1:1": "1328*1328",
    "4:3": "1472*1104",
    "3:4": "1104*1472",
}


class WanxiangImageProvider(ImageProvider):
    name = "wanxiang"

    def __init__(self, item):
        super().__init__(item)
        extra = dict(getattr(item, "model_extra", None) or {})
        self.extra = extra
        self.api_key_env = item.api_key_env or "DASHSCOPE_API_KEY"
        self.model = item.model or "wanx2.1-t2i-turbo"
        self.base_url = (item.base_url or "https://dashscope.aliyuncs.com").rstrip("/")

    def _size(self, req: ImageRequest) -> str:
        if self.extra.get("size"):
            return str(self.extra["size"])
        return _SIZES_BY_ASPECT.get(req.aspect_ratio, "928*1664")

    async def generate(self, req: ImageRequest) -> ImageResult:
        api_key = resolve_secret(self.api_key_env, getattr(self.item, "api_key", "") or self.extra.get("api_key", ""))
        if not api_key:
            raise PermanentError(f"缺少环境变量 {self.api_key_env}（通义万相 DASHSCOPE_API_KEY）")

        inp: dict = {"prompt": req.prompt}
        if self.extra.get("negative_prompt"):
            inp["negative_prompt"] = self.extra["negative_prompt"]
        if req.reference_images and self.extra.get("use_ref_img", True):
            inp["ref_img"] = file_to_data_url(req.reference_images[0])

        payload = {
            "model": self.model,
            "input": inp,
            "parameters": {"size": self._size(req), "n": 1},
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "X-DashScope-Async": "enable",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(base_url=self.base_url, timeout=120, follow_redirects=True) as client:
            r = await client.post("/api/v1/services/aigc/text2image/image-synthesis", json=payload, headers=headers)
            check_status(r, "通义万相")
            data = r.json()
            output = data.get("output") or {}
            task_id = output.get("task_id")
            if not task_id:
                raise PermanentError(f"通义万相未返回 task_id: {str(data)[:300]}")

            async def fetch():
                resp = await client.get(f"/api/v1/tasks/{task_id}", headers={"Authorization": f"Bearer {api_key}"})
                check_status(resp, "通义万相")
                return resp.json()

            final = await poll_task(
                fetch,
                is_done=lambda d: (d.get("output") or {}).get("task_status") == "SUCCEEDED",
                is_failed=lambda d: (d.get("output") or {}).get("task_status") in ("FAILED", "CANCELED", "UNKNOWN"),
                timeout=float(self.extra.get("poll_timeout_sec", 300)),
                interval=float(self.extra.get("poll_interval_sec", 3)),
                provider="通义万相",
            )
            results = (final.get("output") or {}).get("results") or []
            if not results or not results[0].get("url"):
                raise PermanentError(f"通义万相任务成功但无结果 URL: {str(final)[:300]}")
            await download_file(client, results[0]["url"], req.output_path)

        return ImageResult(
            file_path=req.output_path,
            cost_est=0.0,  # 由 pipeline 按 config.pricing.image.wanxiang 估算
            raw_meta={"task_id": task_id, "model": self.model, "url": results[0]["url"]},
        )
