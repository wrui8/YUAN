"""本地生图适配器：ComfyUI HTTP API（/upload/image → /prompt → /history 轮询 → /view 取图）。

配置示例（config.json，本地 8GB 4060 建议 SDXL + IP-Adapter Plus，concurrency=1）：
  {
    "provider": "comfyui",
    "base_url": "http://127.0.0.1:8188",
    "workflow_file": "workflows/sdxl_ipadapter_api.json",
    "concurrency": 1,
    "steps": 25,
    "cfg": 6.0,
    "negative_prompt": "low quality, blurry, deformed hands, watermark, text",
    "poll_timeout_sec": 600,
    "poll_interval_sec": 2
  }

workflow 文件是 ComfyUI「Save (API Format)」导出的 JSON，支持占位符替换：
  文本类（放在引号内）: {{PROMPT}} {{NEGATIVE_PROMPT}} {{REF_IMAGE_1}} {{REF_IMAGE_2}} ...
  数值类（不要加引号）: {{WIDTH}} {{HEIGHT}} {{SEED}} {{STEPS}} {{CFG}}
参考图会先 POST /upload/image 上传，{{REF_IMAGE_n}} 替换为上传后的文件名；
没有参考图时对应占位符替换为空字符串（如使用 IP-Adapter 节点，请确保有角色基准图，否则改用无参考图 workflow）。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import httpx

from ..errors import ContentValidationError, PermanentError
from ..models.provider_io import ImageRequest, ImageResult
from ..util import sha256_hex
from ._http import check_status, poll_task
from .base import ImageProvider

_NATIVE_SIZES = {
    "9:16": (768, 1344),
    "16:9": (1344, 768),
    "1:1": (1024, 1024),
    "3:4": (896, 1152),
    "4:3": (1152, 896),
}


def _json_escape(value: str) -> str:
    """转义为可嵌入 JSON 字符串引号内部的文本（不含首尾引号）。"""
    return json.dumps(str(value), ensure_ascii=False)[1:-1]


class ComfyUIImageProvider(ImageProvider):
    name = "comfyui"

    def __init__(self, item, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(item)
        self.extra = dict(getattr(item, "model_extra", None) or {})
        self.base_url = (item.base_url or self.extra.get("base_url") or "http://127.0.0.1:8188").rstrip("/")
        self.workflow_file = self.extra.get("workflow_file")
        self.negative_prompt = str(
            self.extra.get("negative_prompt", "low quality, blurry, deformed hands, watermark, text")
        )
        self.steps = int(self.extra.get("steps", 25))
        self.cfg = float(self.extra.get("cfg", 6.0))
        self.max_ref_images = int(self.extra.get("max_ref_images", 2))
        self.poll_timeout = float(self.extra.get("poll_timeout_sec", 600))
        self.poll_interval = float(self.extra.get("poll_interval_sec", 2))
        self.transport = transport

    def _size(self, req: ImageRequest) -> tuple[int, int]:
        if self.extra.get("width") and self.extra.get("height"):
            return int(self.extra["width"]), int(self.extra["height"])
        return _NATIVE_SIZES.get(req.aspect_ratio, (768, 1344))

    def _load_workflow_text(self) -> str:
        if not self.workflow_file:
            raise PermanentError(
                "comfyui 需要配置 workflow_file（ComfyUI 导出 API Format 的 workflow JSON，见 workflows/ 目录模板）"
            )
        p = Path(str(self.workflow_file))
        if not p.exists():
            raise PermanentError(f"ComfyUI workflow 文件不存在: {p}")
        return p.read_text(encoding="utf-8")

    def _extract_model(self, workflow: dict) -> str:
        """子类模型名：优先 item.model；否则从 workflow 提取 checkpoint 名（+ IPAdapter 标记）。"""
        if self.item.model:
            return str(self.item.model)
        ckpts: list[str] = []
        has_ipadapter = False
        for node in workflow.values():
            if not isinstance(node, dict):
                continue
            ctype = str(node.get("class_type") or "")
            if ctype == "CheckpointLoaderSimple":
                name = str((node.get("inputs") or {}).get("ckpt_name") or "")
                if name:
                    ckpts.append(Path(name).stem)
            if "IPAdapter" in ctype:
                has_ipadapter = True
        label = " + ".join(ckpts) if ckpts else "comfyui-workflow"
        if has_ipadapter:
            label += " + IPAdapter"
        return label

    def _render_workflow(self, text: str, req: ImageRequest, ref_names: list[str], width: int, height: int, seed: int) -> dict:
        subs: dict[str, str] = {
            "PROMPT": _json_escape(req.prompt),
            "NEGATIVE_PROMPT": _json_escape(self.negative_prompt),
            "WIDTH": str(width),
            "HEIGHT": str(height),
            "SEED": str(seed),
            "STEPS": str(self.steps),
            "CFG": f"{self.cfg:g}",
            "REF_IMAGE": _json_escape(ref_names[0]) if ref_names else "",
        }
        for i in range(1, self.max_ref_images + 1):
            subs[f"REF_IMAGE_{i}"] = _json_escape(ref_names[i - 1]) if i <= len(ref_names) else ""
        rendered = text
        for key, val in subs.items():
            rendered = rendered.replace("{{" + key + "}}", val)
        try:
            wf = json.loads(rendered)
        except json.JSONDecodeError as exc:
            raise ContentValidationError(f"ComfyUI workflow 替换占位符后不是合法 JSON: {exc}") from exc
        if not isinstance(wf, dict) or not wf:
            raise ContentValidationError("ComfyUI workflow 必须是 API Format 的节点字典")
        return wf

    async def generate(self, req: ImageRequest) -> ImageResult:
        wf_text = self._load_workflow_text()
        width, height = self._size(req)
        seed = int(sha256_hex(f"{req.scene_id}|{req.prompt}")[:8], 16) % (2 ** 31)

        async with httpx.AsyncClient(
            base_url=self.base_url, timeout=120, transport=self.transport
        ) as client:
            ref_names: list[str] = []
            for ref in req.reference_images[: self.max_ref_images]:
                ref_path = Path(ref)
                if not ref_path.exists():
                    continue
                files = {"image": (ref_path.name, ref_path.read_bytes(), "image/png")}
                resp = await client.post("/upload/image", files=files, data={"overwrite": "true"})
                check_status(resp, "ComfyUI upload")
                name = (resp.json() or {}).get("name") or ref_path.name
                ref_names.append(str(name))

            workflow = self._render_workflow(wf_text, req, ref_names, width, height, seed)
            model_label = self._extract_model(workflow)
            r = await client.post("/prompt", json={"prompt": workflow, "client_id": "agent-video"})
            check_status(r, "ComfyUI")
            data = r.json() or {}
            prompt_id = data.get("prompt_id")
            if not prompt_id:
                raise PermanentError(f"ComfyUI 未返回 prompt_id: {str(data)[:300]}")

            async def fetch():
                resp = await client.get(f"/history/{prompt_id}")
                check_status(resp, "ComfyUI")
                return resp.json() or {}

            def _state(hist: dict) -> str:
                entry = hist.get(prompt_id)
                if not entry:
                    return "pending"
                if (entry.get("status") or {}).get("status_str") == "error":
                    return "error"
                if entry.get("outputs"):
                    return "done"
                return "pending"

            hist = await poll_task(
                fetch,
                is_done=lambda h: _state(h) == "done",
                is_failed=lambda h: _state(h) == "error",
                timeout=self.poll_timeout,
                interval=self.poll_interval,
                provider="ComfyUI",
            )
            outputs = hist[prompt_id].get("outputs") or {}
            image_info = None
            for node_out in outputs.values():
                for img in node_out.get("images") or []:
                    if img.get("filename"):
                        image_info = img
                        break
                if image_info:
                    break
            if not image_info:
                raise PermanentError(f"ComfyUI 执行完成但没有输出图片: {str(outputs)[:300]}")
            resp2 = await client.get(
                "/view",
                params={
                    "filename": image_info["filename"],
                    "subfolder": image_info.get("subfolder", ""),
                    "type": image_info.get("type", "output"),
                },
            )
            check_status(resp2, "ComfyUI")
            content = resp2.content

        if len(content) < 100:
            raise ContentValidationError("ComfyUI 返回的图片内容为空")
        out = Path(req.output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".tmp")
        tmp.write_bytes(content)
        os.replace(tmp, out)
        return ImageResult(
            file_path=out,
            cost_est=0.0,  # 本地生成零边际成本
            raw_meta={
                "provider": "comfyui",
                "model": model_label,
                "prompt_id": prompt_id,
                "seed": seed,
                "size": [width, height],
                "ref_images": ref_names,
                "workflow_file": str(self.workflow_file),
            },
        )
