from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from agent_video.config import ProviderItem
from agent_video.errors import PermanentError
from agent_video.models.provider_io import ImageRequest, TTSRequest
from agent_video.providers.base import ENGINE_LABELS, classify_engine
from agent_video.providers.chain import CircuitBreaker, ProviderChain
from agent_video.providers.image_comfyui import ComfyUIImageProvider
from agent_video.providers.registry import create_provider
from agent_video.providers.tts_local import LocalTTSProvider


def test_engine_classification_and_registry():
    assert classify_engine("comfyui") == "local"
    assert classify_engine("local_tts") == "local"
    assert classify_engine("kenburns") == "local"
    assert classify_engine("fake") == "fake"
    assert classify_engine("wanxiang") == "external"
    assert classify_engine("volcengine") == "external"
    assert classify_engine("minimax") == "external"
    assert classify_engine(None) == "unknown"
    assert ENGINE_LABELS["local"] == "本地"
    assert ENGINE_LABELS["external"] == "外部"
    assert ENGINE_LABELS["fake"] == "测试"

    assert create_provider("image", ProviderItem(provider="comfyui")).name == "comfyui"
    assert create_provider("image", ProviderItem(provider="wanxiang")).name == "wanxiang"
    assert create_provider("tts", ProviderItem(provider="local_tts")).name == "local_tts"
    assert create_provider("tts", ProviderItem(provider="volcengine")).name == "volcengine"
    with pytest.raises(PermanentError):
        create_provider("image", ProviderItem(provider="not_exists"))


def test_chain_fingerprint_and_subset():
    class Dummy:
        pass

    item_a = ProviderItem(provider="comfyui", model="sdxl")
    item_b = ProviderItem(provider="wanxiang", model="wanx2.1")
    chain = ProviderChain("image", [(item_a, Dummy()), (item_b, Dummy())], CircuitBreaker("image"))
    assert chain.fingerprint == "comfyui:sdxl→wanxiang:wanx2.1"
    sub = chain.subset("wanxiang")
    assert sub is not None and sub.fingerprint == "wanxiang:wanx2.1"
    assert chain.subset("none") is None


@pytest.mark.asyncio
async def test_comfyui_provider_workflow_upload_and_download(tmp_path):
    workflow = Path("workflows/sdxl_ipadapter_api.json").resolve()
    assert workflow.exists()
    calls = {"prompt": None, "uploads": 0, "history": 0, "view_params": None}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/upload/image"):
            calls["uploads"] += 1
            return httpx.Response(200, json={"name": "ref_uploaded.png"})
        if url.endswith("/prompt"):
            calls["prompt"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json={"prompt_id": "p123"})
        if "/history/p123" in url:
            calls["history"] += 1
            if calls["history"] < 2:
                return httpx.Response(200, json={})
            return httpx.Response(
                200,
                json={
                    "p123": {
                        "outputs": {
                            "7": {"images": [{"filename": "out_001.png", "subfolder": "", "type": "output"}]}
                        }
                    }
                },
            )
        if "/view" in url:
            calls["view_params"] = dict(request.url.params)
            return httpx.Response(200, content=b"\x89PNG\r\n" + b"0" * 400)
        return httpx.Response(404)

    item = ProviderItem(
        provider="comfyui",
        base_url="http://127.0.0.1:8188",
        **{"workflow_file": str(workflow), "poll_interval_sec": 0.01, "poll_timeout_sec": 5},
    )
    provider = ComfyUIImageProvider(item, transport=httpx.MockTransport(handler))
    ref = tmp_path / "front.png"
    ref.write_bytes(b"\x89PNG" + b"\x00" * 64)
    out = tmp_path / "ep01_sc001.png"
    req = ImageRequest(
        scene_id="ep01_sc001",
        prompt="anime style, rainy street, neon lights",
        reference_images=[ref],
        aspect_ratio="9:16",
        resolution="1080x1920",
        output_path=out,
    )
    result = await provider.generate(req)

    assert calls["uploads"] == 1
    wf = calls["prompt"]["prompt"]
    # 文本占位符在引号内替换；数值占位符保持整数类型
    assert wf["2"]["inputs"]["text"] == "anime style, rainy street, neon lights"
    assert wf["4"]["inputs"]["width"] == 768 and wf["4"]["inputs"]["height"] == 1344
    assert isinstance(wf["5"]["inputs"]["seed"], int)
    assert wf["10"]["inputs"]["image"] == "ref_uploaded.png"
    assert calls["view_params"]["filename"] == "out_001.png"
    assert out.exists() and out.stat().st_size > 100
    assert result.file_path == out
    assert result.raw_meta["prompt_id"] == "p123"
    assert result.raw_meta["model"] == "sd_xl_base_1.0 + IPAdapter"
    assert result.cost_est == 0.0


@pytest.mark.asyncio
async def test_local_tts_provider(tmp_path):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/audio/speech"
        captured["json"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, content=b"RIFF" + b"\x00" * 400, headers={"Content-Type": "audio/wav"})

    item = ProviderItem(provider="local_tts", base_url="http://127.0.0.1:8880/v1", model="kokoro")
    provider = LocalTTSProvider(item, transport=httpx.MockTransport(handler))
    out = tmp_path / "ep01_sc001_d01.wav"
    req = TTSRequest(scene_id="ep01_sc001", text="你好世界", voice_id="zf_xiaoxiao", speed=1.1, output_path=out)
    res = await provider.synthesize(req)
    assert captured["json"]["input"] == "你好世界"
    assert captured["json"]["voice"] == "zf_xiaoxiao"
    assert captured["json"]["response_format"] == "wav"
    assert captured["json"]["speed"] == pytest.approx(1.1)
    assert out.exists() and out.read_bytes().startswith(b"RIFF")
    assert res.cost_est == 0.0


def test_resolve_secret(monkeypatch):
    from agent_video.providers._http import resolve_secret

    monkeypatch.setenv("MY_TEST_KEY", "sk-env")
    assert resolve_secret("MY_TEST_KEY", "sk-literal") == "sk-literal"  # 配置文件 api_key 优先
    assert resolve_secret("MY_TEST_KEY", "") == "sk-env"  # 其次环境变量
    assert resolve_secret("sk-inline", "") == "sk-inline"  # 容错：api_key_env 直接填密钥
    assert resolve_secret("NOT_EXIST_ENV", "") == ""
    assert resolve_secret("", "") == ""
