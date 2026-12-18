from __future__ import annotations

import asyncio
import base64
import copy
from io import BytesIO
import json
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
from PIL import Image, ImageDraw, ImageFilter
import pytest

from opendirector.application.motion import motion_director_agent as agent_mod
from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.motion.motion_director_agent import (
    _build_director_system_prompt,
    stream_motion_director_chat,
)
from opendirector.application.motion.motion_generation import MotionGeneration
from opendirector.application.motion.motion_reference_assets import (
    decode_image_data_url,
    is_svg_bytes,
    persist_reference_image_bytes,
    prepare_vlm_preview_data_url,
    probe_reference_image,
    sanitize_source_svg,
)
from opendirector.application.motion.motion_skills import discover_motion_skills, read_motion_skill
from opendirector.application.motion.motion_web_render import build_web_motion_render_html
from opendirector.domain.creation.commands import parse_command
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.motion_image_gen import (
    find_image_model_config,
    generate_motion_image,
)

pytestmark = pytest.mark.cpu


def _to_png_bytes(img: Image.Image) -> bytes:
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _to_data_url(raw: bytes, mime: str = "image/png") -> str:
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


def _make_sharp_two_color_logo(*, transparent_bg: bool = True, white_fg: bool = False) -> bytes:
    bg = (0, 0, 0, 0) if transparent_bg else (255, 255, 255, 255)
    im = Image.new("RGBA", (240, 120), bg)
    draw = ImageDraw.Draw(im)
    if white_fg:
        c1 = (250, 252, 255, 255)
        c2 = (225, 232, 240, 255)
    else:
        c1 = (22, 93, 255, 255)
        c2 = (255, 80, 30, 255)
    draw.ellipse([20, 15, 110, 105], fill=c1)
    draw.ellipse([44, 39, 86, 81], fill=bg)
    draw.rectangle([130, 25, 220, 95], fill=c2)
    return _to_png_bytes(im)


def _make_antialiased_opaque_logo() -> bytes:
    hi = Image.new("RGBA", (960, 480), (255, 255, 255, 255))
    draw = ImageDraw.Draw(hi)
    draw.ellipse([80, 60, 440, 420], fill=(22, 93, 255, 255))
    draw.ellipse([176, 156, 344, 324], fill=(255, 255, 255, 255))
    draw.rectangle([520, 100, 880, 380], fill=(255, 80, 30, 255))
    aa = hi.resize((240, 120), Image.Resampling.LANCZOS).convert("RGB")
    return _to_png_bytes(aa)


def _make_photographic_image(w: int = 200, h: int = 140) -> bytes:
    im = Image.new("RGB", (w, h))
    px = im.load()
    assert px is not None
    for y in range(h):
        for x in range(w):
            n = ((x * 37 + y * 91 + (x ^ y) * 13) % 31) - 15
            r = max(0, min(255, int(35 + 205 * (x / max(1, w - 1)) + n)))
            g = max(0, min(255, int(25 + 195 * (y / max(1, h - 1)) - n // 2)))
            b = max(0, min(255, int(225 - 175 * ((x + y) / max(1, w + h - 2)) + (n // 3))))
            px[x, y] = (r, g, b)
    draw = ImageDraw.Draw(im)
    draw.rectangle([28, 42, 92, 138], fill=(22, 26, 34))
    draw.rectangle([40, 56, 56, 76], fill=(252, 232, 170))
    draw.rectangle([66, 56, 82, 76], fill=(248, 224, 158))
    draw.polygon([(118, 138), (154, 48), (188, 138)], fill=(18, 34, 48))
    return _to_png_bytes(im)


def _create_project_and_assets(tmp_path: Path) -> tuple[CreationAssets, UUID]:
    store = LocalProjects(tmp_path)
    projects = CreationProjects(store)
    assets = CreationAssets(projects)
    pid = uuid4()
    receipt = projects.execute(
        parse_command(
            {
                "commandId": uuid4(),
                "projectId": pid,
                "type": "project.create",
                "payload": {"name": "Ref Assets Test"},
            }
        )
    )
    assert receipt.status == "applied"
    return assets, pid


def test_decode_image_data_url_bounds_and_formats():
    png_bytes = _make_sharp_two_color_logo(transparent_bg=True)
    dec = decode_image_data_url(_to_data_url(png_bytes, "image/png"))
    assert dec is not None
    assert dec[0] == png_bytes
    assert dec[1] == "image/png"

    jpg_buf = BytesIO()
    Image.new("RGB", (32, 32), (10, 20, 30)).save(jpg_buf, format="JPEG")
    jpg_dec = decode_image_data_url(_to_data_url(jpg_buf.getvalue(), "image/jpg"))
    assert jpg_dec is not None
    assert jpg_dec[1] == "image/jpeg"

    assert decode_image_data_url(None) is None
    assert decode_image_data_url("data:image/png;base64,NOTVALID!!!") is None
    assert decode_image_data_url("data:text/plain;base64,aGVsbG8=") is None
    assert decode_image_data_url("data:image/png;base64," + base64.b64encode(b"not-an-image").decode("ascii")) is None


def test_probe_reference_image_sharp_logo_blurry_photo_and_vlm_preview():
    logo_opaque = _make_sharp_two_color_logo(transparent_bg=False)
    t0 = time.perf_counter()
    probe = probe_reference_image(logo_opaque)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 250.0
    assert probe["width"] == 240
    assert probe["height"] == 120
    assert probe["aspect"] == 2.0
    assert probe["orientation"] == "landscape"
    assert probe["hasAlpha"] is False
    assert probe["sharpness"] == "sharp"
    assert probe["graphicType"] == "flat_graphic"
    assert probe["hasUniformBorderBackground"] is True
    assert probe["removeBackgroundRecommended"] is True
    assert probe["isBlurry"] is False
    assert probe["recommendedChannels"] == ["mount", "mockup_reference"]

    hexes = [c["hex"] for c in probe["palette"]]
    assert "#165DFF" in hexes
    assert "#FF501E" in hexes
    assert "#FFFFFF" in hexes
    white_entry = next(c for c in probe["palette"] if c["hex"] == "#FFFFFF")
    blue_entry = next(c for c in probe["palette"] if c["hex"] == "#165DFF")
    assert white_entry["isBackgroundCandidate"] is True
    assert blue_entry["isBackgroundCandidate"] is False
    assert blue_entry["rgb"] == [22, 93, 255]
    assert blue_entry["cmyk"] == [91, 64, 0, 0]
    assert blue_entry["coveragePct"] > 5.0

    with Image.open(BytesIO(logo_opaque)) as im:
        blurred = im.convert("RGB").filter(ImageFilter.GaussianBlur(radius=6))
    blur_probe = probe_reference_image(_to_png_bytes(blurred))
    assert blur_probe["sharpness"] == "soft_or_blurry"
    assert blur_probe["isBlurry"] is True
    assert blur_probe["removeBackgroundRecommended"] is False
    assert blur_probe["recommendedChannels"] == ["blurred_backdrop", "mockup_reference"]

    photo_probe = probe_reference_image(_make_photographic_image())
    assert photo_probe["graphicType"] == "photographic"
    assert photo_probe["removeBackgroundRecommended"] is False
    assert photo_probe["recommendedChannels"] == ["mount", "mockup_reference"]

    dark_alpha_raw = _make_sharp_two_color_logo(transparent_bg=True, white_fg=False)
    dark_alpha_orig = _to_data_url(dark_alpha_raw)
    dark_probe = probe_reference_image(dark_alpha_raw)
    assert dark_probe["hasAlpha"] is True
    assert dark_probe["graphicType"] == "flat_graphic"
    assert dark_probe["sharpness"] == "sharp"
    assert dark_probe["removeBackgroundRecommended"] is False
    assert "#165DFF" in [c["hex"] for c in dark_probe["palette"]]

    raw_snapshot = bytes(dark_alpha_raw)
    dark_vlm_url = prepare_vlm_preview_data_url(dark_alpha_raw, dark_alpha_orig)
    assert dark_alpha_raw == raw_snapshot
    assert dark_vlm_url != dark_alpha_orig
    dec_dark_vlm = decode_image_data_url(dark_vlm_url)
    assert dec_dark_vlm is not None
    with Image.open(BytesIO(dec_dark_vlm[0])) as vlm_im:
        assert "A" not in vlm_im.getbands()
        assert vlm_im.convert("RGB").getpixel((0, 0)) == (244, 245, 247)

    white_alpha_raw = _make_sharp_two_color_logo(transparent_bg=True, white_fg=True)
    white_vlm_url = prepare_vlm_preview_data_url(white_alpha_raw, _to_data_url(white_alpha_raw))
    dec_white_vlm = decode_image_data_url(white_vlm_url)
    assert dec_white_vlm is not None
    with Image.open(BytesIO(dec_white_vlm[0])) as vlm_white_im:
        assert vlm_white_im.convert("RGB").getpixel((0, 0)) == (30, 34, 43)

    opaque_url = _to_data_url(logo_opaque)
    assert prepare_vlm_preview_data_url(logo_opaque, opaque_url) == opaque_url


def test_sanitize_source_svg_lossless_preservation_and_security():
    raw_svg = """<?xml version="1.0" encoding="UTF-8"?>
    <!-- Brand Mark -->
    <svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 559 313" onload="alert(1)">
      <defs>
        <linearGradient id="brand-grad" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stop-color="#165dff"/>
          <stop offset="100%" stop-color="#ff501e"/>
        </linearGradient>
      </defs>
      <script>window.pwned = true;</script>
      <foreignObject width="100" height="100"><div>bad</div></foreignObject>
      <g id="mark" onclick="evil()">
        <path d="M22 22 L282 22 L282 290 L22 290 Z" fill="url(#brand-grad)"/>
        <circle cx="150" cy="132" r="54" fill="#0B1330"/>
        <use href="#brand-grad"/>
        <use xlink:href="https://evil.example/payload.svg#x"/>
      </g>
    </svg>"""

    assert is_svg_bytes(raw_svg.encode("utf-8")) is True
    assert is_svg_bytes(_make_sharp_two_color_logo(transparent_bg=True)) is False

    res = sanitize_source_svg(raw_svg)
    assert res["ok"] is True
    assert res["sourceKind"] == "vector_svg"
    assert res["viewBox"] == "0 0 559 313"
    assert res["width"] == 559 and res["height"] == 313
    assert res["orientation"] == "landscape"
    assert res["elementCount"] >= 2

    out_svg = res["svgMarkup"]
    assert 'd="M22 22 L282 22 L282 290 L22 290 Z"' in out_svg
    assert 'cx="150"' in out_svg and 'r="54"' in out_svg
    assert 'fill="url(#brand-grad)"' in out_svg
    assert 'href="#brand-grad"' in out_svg
    assert "<script" not in out_svg.lower()
    assert "foreignobject" not in out_svg.lower()
    assert "onload=" not in out_svg.lower()
    assert "onclick=" not in out_svg.lower()
    assert "evil.example" not in out_svg
    assert "<?xml" not in out_svg

    pal_hexes = [c["hex"] for c in res["palette"]]
    assert "#165DFF" in pal_hexes
    assert "#FF501E" in pal_hexes
    assert "#0B1330" in pal_hexes

    no_vb = sanitize_source_svg('<svg width="300px" height="150px"><rect width="300" height="150" fill="#0af"/></svg>')
    assert no_vb["ok"] is True
    assert no_vb["viewBox"] == "0 0 300 150"
    assert no_vb["palette"][0]["hex"] == "#00AAFF"

    assert sanitize_source_svg("")["ok"] is False
    assert sanitize_source_svg("<div>not svg</div>")["ok"] is False
    assert sanitize_source_svg("<svg><unclosed>")["ok"] is False
    img_only = sanitize_source_svg(
        '<svg viewBox="0 0 100 100"><image href="data:image/png;base64,AAAA" width="100" height="100"/></svg>'
    )
    assert img_only["ok"] is False
    assert img_only["recommendedAction"] == "mount"
    oversized = sanitize_source_svg('<svg viewBox="0 0 100 100"><path d="M0 0 ' + ("L1 1 " * 7000) + 'Z"/></svg>')
    assert oversized["ok"] is False
    assert oversized["recommendedAction"] == "mount"


def test_persist_reference_image_bytes_lossless_mount_and_soft_background_removal(tmp_path: Path):
    logo_alpha = _make_sharp_two_color_logo(transparent_bg=True)

    res_no_proj = persist_reference_image_bytes(logo_alpha)
    assert res_no_proj["ok"] is False

    assets, pid = _create_project_and_assets(tmp_path)
    res_proj = persist_reference_image_bytes(logo_alpha, project_id=str(pid), assets_service=assets)
    assert res_proj["ok"] is True
    assert res_proj["url"].startswith(f"/api/creation/projects/{pid}/assets/")
    assert res_proj["url"].endswith("/content")
    assert res_proj["assetId"]
    assert res_proj["hasAlpha"] is True
    assert res_proj["backgroundRemoved"] is False
    assert res_proj["width"] == 240 and res_proj["height"] == 120
    assert res_proj["aspect"] == 2.0
    assert res_proj["graphicType"] == "flat_graphic"
    assert res_proj["sharpness"] == "sharp"
    assert res_proj["recommendedChannels"] == ["mount", "mockup_reference"]
    stream, saved_asset = assets.open_media(pid, UUID(res_proj["assetId"]))
    with stream:
        raw_saved = stream.read()
    assert raw_saved == logo_alpha
    assert saved_asset.kind == "image"
    assert saved_asset.provenance.source == "upload"

    aa_opaque = _make_antialiased_opaque_logo()
    res_cut = persist_reference_image_bytes(
        aa_opaque,
        remove_background=True,
        project_id=str(pid),
        assets_service=assets,
    )
    assert res_cut["ok"] is True
    assert res_cut["hasAlpha"] is True
    assert res_cut["backgroundRemoved"] is True
    stream_cut, _ = assets.open_media(pid, UUID(res_cut["assetId"]))
    with stream_cut:
        cut_bytes = stream_cut.read()
    with Image.open(BytesIO(cut_bytes)) as cut_im:
        cut_rgba = cut_im.convert("RGBA")
        assert cut_rgba.getpixel((0, 0))[3] == 0
        assert cut_rgba.getpixel((65, 60))[3] == 0
        assert cut_rgba.getpixel((32, 60)) == (22, 93, 255, 255)
        assert cut_rgba.getpixel((175, 60)) == (255, 80, 30, 255)
        semi_pixels = [
            cut_rgba.getpixel((x, y))
            for y in range(12, 108)
            for x in range(18, 112)
            if 20 <= cut_rgba.getpixel((x, y))[3] <= 235
        ]
        assert len(semi_pixels) >= 16, "Expected smooth anti-aliased translucent edge pixels around circle"
        avg_edge_r = sum(p[0] for p in semi_pixels) / len(semi_pixels)
        assert avg_edge_r < 55.0, f"Expected fringe-free decontaminated blue edge, got avg_r={avg_edge_r:.1f}"


def test_find_image_model_config_and_reference_conditioned_image_generation(tmp_path: Path):
    ref_a = _make_sharp_two_color_logo(transparent_bg=True)
    ref_b = _make_sharp_two_color_logo(transparent_bg=False)
    out_png = _to_png_bytes(Image.new("RGBA", (16, 16), (40, 120, 220, 255)))
    out_b64 = base64.b64encode(out_png).decode("ascii")

    class _FakeConfigStore:
        def __init__(self, items: list[dict[str, Any]]) -> None:
            self._items = items

        def catalog_snapshot(self) -> list[tuple[dict[str, Any], dict[str, Any]]]:
            return [(item, dict(item)) for item in self._items]

    moss_cfg = {
        "kind": "image",
        "protocol": "openai",
        "url": "https://api.mosi.cn/v1",
        "modelId": "moss-image-sft-1.0",
        "apiKey": "sk-moss",
    }
    glm_cfg = {
        "kind": "image",
        "protocol": "openai",
        "url": "https://open.bigmodel.cn/api/paas/v4",
        "modelId": "glm-image",
        "apiKey": "sk-glm",
    }
    ark_cfg = {
        "kind": "image",
        "protocol": "volcengine",
        "url": "https://ark.cn-beijing.volces.com/api/plan/v3",
        "modelId": "doubao-seedream-5.0-pro",
        "apiKey": "sk-ark",
    }
    gpt_agent_cfg = {
        "kind": "agent",
        "url": "https://api.openai.com/v1",
        "modelId": "gpt-image-1.5",
        "apiKey": "sk-oai",
    }
    gpt_image_cfg = {
        "kind": "image",
        "protocol": "openai",
        "url": "https://api.openai.com/v1",
        "modelId": "gpt-image-1",
        "apiKey": "sk-oai-img",
    }

    assert find_image_model_config(_FakeConfigStore([moss_cfg, glm_cfg, ark_cfg]), require_edit=True) == ark_cfg
    assert find_image_model_config(_FakeConfigStore([moss_cfg, ark_cfg, gpt_agent_cfg]), require_edit=True) == gpt_agent_cfg
    assert find_image_model_config(_FakeConfigStore([ark_cfg, gpt_image_cfg]), require_edit=True) == gpt_image_cfg
    qwen_omni_cfg = {
        "kind": "image",
        "protocol": "vllm_omni",
        "url": "http://127.0.0.1:8000/v1",
        "modelId": "Qwen/Qwen-Image-2.1",
        "apiKey": "sk-omni",
    }
    minimax_img_cfg = {
        "kind": "image",
        "protocol": "openai",
        "url": "https://api.minimax.cn/v1",
        "modelId": "MiniMax-H3-Image",
        "apiKey": "sk-mm",
    }
    assert find_image_model_config(_FakeConfigStore([moss_cfg, glm_cfg, qwen_omni_cfg]), require_edit=True) == qwen_omni_cfg
    assert find_image_model_config(_FakeConfigStore([moss_cfg, glm_cfg, minimax_img_cfg]), require_edit=True) == minimax_img_cfg

    assets, pid = _create_project_and_assets(tmp_path)
    seen_agent_req: list[tuple[str, str, bytes]] = []

    def _agent_edits_handler(request: httpx.Request) -> httpx.Response:
        seen_agent_req.append((request.method, str(request.url), request.content))
        return httpx.Response(200, json={"data": [{"b64_json": out_b64}]})

    res_agent = asyncio.run(
        generate_motion_image(
            "Matte black coffee cup mockup featuring the uploaded logo",
            config=gpt_agent_cfg,
            size="1536x1024",
            transparent=False,
            reference_images=[ref_a, ref_b],
            transport=httpx.MockTransport(_agent_edits_handler),
            project_id=str(pid),
            assets_service=assets,
        )
    )
    assert res_agent["ok"] is True
    assert res_agent["usedReferenceCount"] == 2
    assert res_agent["url"].startswith(f"/api/creation/projects/{pid}/assets/")
    assert len(seen_agent_req) == 1
    assert seen_agent_req[0][0] == "POST"
    assert seen_agent_req[0][1] == "https://api.openai.com/v1/images/edits"
    body_bytes = seen_agent_req[0][2]
    assert b'name="image[]"' in body_bytes
    assert b'name="background"' in body_bytes
    assert b'name="output_format"' in body_bytes

    seen_oai_img_req: list[tuple[str, bytes]] = []

    def _oai_img_handler(request: httpx.Request) -> httpx.Response:
        seen_oai_img_req.append((str(request.url), request.content))
        return httpx.Response(200, json={"data": [{"b64_json": out_b64}]})

    res_oai_img = asyncio.run(
        generate_motion_image(
            "Studio ceramic mug mockup with the logo printed cleanly",
            config=gpt_image_cfg,
            size="1024x1024",
            transparent=True,
            reference_images=[ref_a, ref_b],
            transport=httpx.MockTransport(_oai_img_handler),
            project_id=str(pid),
            assets_service=assets,
        )
    )
    assert res_oai_img["ok"] is True
    assert res_oai_img["usedReferenceCount"] == 2
    assert res_oai_img["url"].startswith(f"/api/creation/projects/{pid}/assets/")
    assert seen_oai_img_req[0][0] == "https://api.openai.com/v1/images/edits"
    assert b'name="image[]"' in seen_oai_img_req[0][1]
    assert b"transparent" in seen_oai_img_req[0][1]

    seen_ark_payloads: list[dict[str, Any]] = []

    def _ark_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://ark.cn-beijing.volces.com/api/plan/v3/images/generations"
        seen_ark_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"data": [{"b64_json": out_b64}]})

    res_ark = asyncio.run(
        generate_motion_image(
            "Minimalist apparel lookbook featuring the reference emblem",
            config=ark_cfg,
            size="1536x1024",
            reference_images=[ref_a],
            transport=httpx.MockTransport(_ark_handler),
            project_id=str(pid),
            assets_service=assets,
        )
    )
    assert res_ark["ok"] is True
    assert res_ark["usedReferenceCount"] == 1
    assert res_ark["url"].startswith(f"/api/creation/projects/{pid}/assets/")
    assert len(seen_ark_payloads) == 1
    ark_img_field = seen_ark_payloads[0].get("image")
    assert ark_img_field is not None
    if isinstance(ark_img_field, list):
        assert ark_img_field[0].startswith("data:image/png;base64,")
    else:
        assert str(ark_img_field).startswith("data:image/png;base64,")

    res_moss = asyncio.run(
        generate_motion_image(
            "Mockup",
            config=moss_cfg,
            reference_images=[ref_a],
            transport=httpx.MockTransport(lambda _r: pytest.fail("moss-image should not be called for edits")),
            project_id=str(pid),
            assets_service=assets,
        )
    )
    assert res_moss["ok"] is False
    assert "does not support" in res_moss["error"].lower()


def test_end_to_end_motion_director_source_faithful_pipeline_and_prompt_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    catalog = discover_motion_skills()
    md = next(s for s in catalog if s["name"] == "motion-director")
    assert set(md.get("files") or []) == {
        "references/visual-craft-and-choreography.md",
        "references/visual-recipes.md",
        "references/web-motion-cookbook.md",
        "references/cli-workflow.md",
    }
    recipes_txt = read_motion_skill("motion-director", "references/visual-recipes.md")["content"]
    assert "prepare_reference_asset" in recipes_txt
    assert "useReferenceImage" in recipes_txt
    assert "vectorize" not in recipes_txt
    assert "hangtag" not in recipes_txt and "cutouts" not in recipes_txt

    for lang in ("zh-CN", "en-US"):
        prompt = _build_director_system_prompt(catalog, [], lang, width=1920, height=1080, has_image_gen=True)
        assert len(prompt) < 7500, f"Prompt ({lang}) exceeded 7500 chars: {len(prompt)}"

    logo_opaque = _make_sharp_two_color_logo(transparent_bg=False)
    logo_alpha = _make_sharp_two_color_logo(transparent_bg=True)
    assets, pid = _create_project_and_assets(tmp_path)

    configs = ModelConfigs(tmp_path)
    vis_cfg = configs.save("agent", "https://api.openai.com/v1", "gpt-5.6", "sk-oai", input_modalities=["text", "image"])
    configs.save("image", "https://api.mosi.cn/v1", "moss-image-sft-1.0", "sk-moss", protocol="openai")
    configs.save("agent", "https://api.openai.com/v1", "gpt-image-1", "sk-oai-img")

    gen_calls: list[dict[str, Any]] = []

    async def _fake_generate_motion_image(
        prompt: str,
        *,
        config: dict[str, Any] | None,
        size: str = "1024x1024",
        transparent: bool = False,
        quality: str = "medium",
        reference_images: list[bytes] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        project_id: str | None = None,
        assets_service: Any | None = None,
    ) -> dict[str, Any]:
        gen_calls.append({"prompt": prompt, "config": config, "reference_images": reference_images})
        return {
            "ok": True,
            "url": f"/api/creation/projects/{project_id}/assets/mock-mockup-id/content",
            "model": (config or {}).get("modelId", ""),
            "size": size,
            "transparent": transparent,
            "bytes": 4096,
            "usedReferenceCount": len(reference_images or []),
        }

    monkeypatch.setattr(agent_mod, "generate_motion_image", _fake_generate_motion_image)

    seen_raster: list[dict[str, Any]] = []

    class _RasterTurnChat:
        def __init__(self) -> None:
            self.step = 0

        async def stream(self, _cfg: dict[str, Any], payload: dict[str, Any]):
            self.step += 1
            seen_raster.append(copy.deepcopy(payload))
            if self.step == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_mnt_bg",
                                "type": "function",
                                "function": {
                                    "name": "prepare_reference_asset",
                                    "arguments": '{"mode": "mount", "source": "uploaded", "removeBackground": true}',
                                },
                            },
                            {
                                "id": "call_svg_reject",
                                "type": "function",
                                "function": {
                                    "name": "prepare_reference_asset",
                                    "arguments": '{"mode": "svg", "source": "uploaded"}',
                                },
                            },
                            {
                                "id": "call_gen",
                                "type": "function",
                                "function": {
                                    "name": "generate_image",
                                    "arguments": '{"prompt": "Packaging box mockup featuring the mark", "size": "1536x1024", "useReferenceImage": true}',
                                },
                            },
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "Prepared lossless raster mount and mockup."}
                yield {
                    "type": "assistant_message",
                    "message": {"role": "assistant", "content": "Prepared lossless raster mount and mockup."},
                }

    mg_raster = MotionGeneration(configs, _RasterTurnChat())  # type: ignore[arg-type]
    events_r = asyncio.run(
        _collect_events(
            stream_motion_director_chat(
                mg_raster,
                messages=[{"role": "user", "content": "Build a brand film from this PNG logo"}],
                model_id=vis_cfg["id"],
                duration=10.0,
                reference_images=[{"name": "logo-opaque.png", "imageDataUrl": _to_data_url(logo_opaque)}],
                project_id=str(pid),
                assets_service=assets,
            )
        )
    )
    assert any(ev.get("type") == "done" and ev.get("toolCount") == 3 for ev in events_r)

    raster_user_text = seen_raster[0]["messages"][-1]["content"][0]["text"]
    assert "sourceKind=raster_image" in raster_user_text
    assert "removeBackgroundRecommended=true" in raster_user_text
    assert "recommendedChannels=[mount, mockup_reference]" in raster_user_text
    assert "#165DFF" in raster_user_text

    raster_tools = {
        m["tool_call_id"]: json.loads(m["content"])
        for m in seen_raster[1]["messages"]
        if m.get("role") == "tool"
    }
    assert raster_tools["call_mnt_bg"]["ok"] is True
    assert raster_tools["call_mnt_bg"]["backgroundRemoved"] is True
    assert raster_tools["call_mnt_bg"]["hasAlpha"] is True
    assert raster_tools["call_svg_reject"]["ok"] is False
    assert raster_tools["call_svg_reject"]["recommendedAction"] == "mount"
    assert raster_tools["call_gen"]["ok"] is True
    assert gen_calls[0]["config"]["modelId"] == "gpt-image-1"
    assert gen_calls[0]["reference_images"] == [logo_opaque]

    native_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 120">'
        '<circle cx="65" cy="60" r="45" fill="#165DFF"/>'
        '<rect x="130" y="25" width="90" height="70" fill="#FF501E"/>'
        "</svg>"
    )
    seen_svg: list[dict[str, Any]] = []

    class _SvgTurnChat:
        def __init__(self) -> None:
            self.step = 0

        async def stream(self, _cfg: dict[str, Any], payload: dict[str, Any]):
            self.step += 1
            seen_svg.append(copy.deepcopy(payload))
            if self.step == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_native_svg",
                                "type": "function",
                                "function": {
                                    "name": "prepare_reference_asset",
                                    "arguments": '{"mode": "svg", "source": "uploaded"}',
                                },
                            },
                            {
                                "id": "call_native_mnt",
                                "type": "function",
                                "function": {
                                    "name": "prepare_reference_asset",
                                    "arguments": '{"mode": "mount", "source": "uploaded"}',
                                },
                            },
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "Retrieved exact original SVG."}
                yield {
                    "type": "assistant_message",
                    "message": {"role": "assistant", "content": "Retrieved exact original SVG."},
                }

    mg_svg = MotionGeneration(configs, _SvgTurnChat())  # type: ignore[arg-type]
    events_s = asyncio.run(
        _collect_events(
            stream_motion_director_chat(
                mg_svg,
                messages=[{"role": "user", "content": "Animate this SVG logo"}],
                model_id=vis_cfg["id"],
                duration=8.0,
                reference_images=[
                    {
                        "name": "brand.svg",
                        "imageDataUrl": _to_data_url(logo_alpha),
                        "svgSource": native_svg,
                    }
                ],
                project_id=str(pid),
                assets_service=assets,
            )
        )
    )
    assert any(ev.get("type") == "done" and ev.get("toolCount") == 2 for ev in events_s)

    svg_user_text = seen_svg[0]["messages"][-1]["content"][0]["text"]
    assert "sourceKind=vector_svg" in svg_user_text
    assert "recommendedChannels=[svg, mount, mockup_reference]" in svg_user_text
    vlm_img_url = seen_svg[0]["messages"][-1]["content"][1]["image_url"]["url"]
    assert vlm_img_url != _to_data_url(logo_alpha)

    svg_tools = {
        m["tool_call_id"]: json.loads(m["content"])
        for m in seen_svg[1]["messages"]
        if m.get("role") == "tool"
    }
    assert svg_tools["call_native_svg"]["ok"] is True
    assert svg_tools["call_native_svg"]["viewBox"] == "0 0 240 120"
    assert '<circle cx="65" cy="60" r="45" fill="#165DFF"' in svg_tools["call_native_svg"]["svgMarkup"]
    assert svg_tools["call_native_mnt"]["ok"] is True
    assert svg_tools["call_native_mnt"]["hasAlpha"] is True

    persisted_conn = persist_reference_image_bytes(logo_alpha, project_id=str(pid), assets_service=assets)
    conn_aid = persisted_conn["assetId"]
    tiny_jpg_buf = BytesIO()
    Image.new("RGB", (64, 32), (255, 255, 255)).save(tiny_jpg_buf, format="JPEG", quality=75)
    tiny_jpg_data_url = _to_data_url(tiny_jpg_buf.getvalue(), "image/jpeg")
    conn_seen: list[dict[str, Any]] = []

    class _ConnectedImgChat:
        def __init__(self) -> None:
            self.step = 0

        async def stream(self, _cfg: dict[str, Any], payload: dict[str, Any]):
            self.step += 1
            conn_seen.append(copy.deepcopy(payload))
            if self.step == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_conn_mnt",
                                "type": "function",
                                "function": {
                                    "name": "prepare_reference_asset",
                                    "arguments": '{"mode": "mount", "source": "image:0"}',
                                },
                            },
                            {
                                "id": "call_conn_gen",
                                "type": "function",
                                "function": {
                                    "name": "generate_image",
                                    "arguments": '{"prompt": "Mockup from connected image", "useReferenceImage": true, "referenceSource": "image:0"}',
                                },
                            },
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "Connected image processed."}
                yield {
                    "type": "assistant_message",
                    "message": {"role": "assistant", "content": "Connected image processed."},
                }

    gen_calls.clear()
    mg_conn = MotionGeneration(configs, _ConnectedImgChat())  # type: ignore[arg-type]
    conn_events = asyncio.run(
        _collect_events(
            stream_motion_director_chat(
                mg_conn,
                messages=[{"role": "user", "content": "Use connected image 0"}],
                model_id=vis_cfg["id"],
                duration=8.0,
                images=[
                    {
                        "id": "img-0",
                        "title": "Connected Logo",
                        "assetId": conn_aid,
                        "dataUrl": tiny_jpg_data_url,
                        "width": 240,
                        "height": 120,
                    }
                ],
                project_id=str(pid),
                assets_service=assets,
            )
        )
    )
    assert any(ev.get("type") == "done" and ev.get("toolCount") == 2 for ev in conn_events)
    conn_ctx_text = conn_seen[0]["messages"][-1]["content"][0]["text"]
    assert "sourceKind=raster_image" in conn_ctx_text
    assert "hasAlpha=true" in conn_ctx_text
    assert "#165DFF" in conn_ctx_text
    conn_tool_msgs = {
        m["tool_call_id"]: json.loads(m["content"])
        for m in conn_seen[1]["messages"]
        if m.get("role") == "tool"
    }
    assert conn_tool_msgs["call_conn_mnt"]["ok"] is True
    assert conn_tool_msgs["call_conn_mnt"]["width"] == 240
    assert conn_tool_msgs["call_conn_mnt"]["height"] == 120
    assert conn_tool_msgs["call_conn_mnt"]["hasAlpha"] is True
    assert conn_tool_msgs["call_conn_gen"]["ok"] is True
    assert len(gen_calls) == 1 and gen_calls[0]["reference_images"] == [logo_alpha]


async def _collect_events(agen):
    return [ev async for ev in agen]


def test_editability_contract_prompt_budget_and_structural_lint_rules():
    from opendirector.application.motion.motion_director_agent import WEB_MOTION_CRAFT_CONTRACT
    from opendirector.application.motion.motion_web_edit import (
        _ClipInventoryParser,
        _lint_motion_composition,
    )

    assert "inset: 0" in WEB_MOTION_CRAFT_CONTRACT
    assert 'data-track="text" data-editable="text"' in WEB_MOTION_CRAFT_CONTRACT
    cookbook = read_motion_skill("motion-director", "references/web-motion-cookbook.md")
    assert cookbook["ok"] is True
    assert "[data-clip-id] { inset: 0 }" in cookbook["content"]
    catalog = discover_motion_skills()
    md = next(s for s in catalog if s["name"] == "motion-director")
    assert set(md.get("files") or []) == {
        "references/visual-craft-and-choreography.md",
        "references/visual-recipes.md",
        "references/web-motion-cookbook.md",
        "references/cli-workflow.md",
    }
    for lang in ("zh-CN", "en-US"):
        prompt = _build_director_system_prompt(catalog, [], lang, width=1920, height=1080, has_image_gen=True)
        assert len(prompt) < 7500, f"System prompt ({lang}) exceeded 7500 chars: {len(prompt)}"

    global_inset_compound_web = {
        "baseWidth": 1920,
        "baseHeight": 1080,
        "html": (
            '<div data-clip-id="bg-1" data-track="motion" data-start="0" data-end="6" data-locked="true"></div>'
            '<div data-clip-id="hero-mark" data-track="motion" data-start="0" data-end="6"><svg viewBox="0 0 100 100"></svg></div>'
            '<div data-clip-id="cap-1" data-track="text" data-editable="text" data-start="0.2" data-end="4.5">'
            '  <div class="rail"><h2>Headline</h2><p>Subtitle</p></div>'
            '</div>'
        ),
        "css": "[data-clip-id] { position: absolute; inset: 0; }",
        "script": "",
    }
    lints_13 = "\n".join(_lint_motion_composition(global_inset_compound_web, 6.0))
    assert "global `[data-clip-id] { inset: 0 }` rule" in lints_13
    assert "Compound text clip(s)" in lints_13
    assert "cap-1" in lints_13

    whole_scene_bundle_web = {
        "baseWidth": 1920,
        "baseHeight": 1080,
        "html": (
            '<div class="scene" data-clip-id="s1" data-track="motion" data-start="0" data-end="3">'
            '  <div class="panel"><h1>Brand Launch</h1><p>Minimal craft</p></div>'
            '</div>'
            '<div class="scene" data-clip-id="s2" data-track="motion" data-start="3" data-end="6">'
            '  <div class="panel"><h2>Act Two</h2></div>'
            '</div>'
        ),
        "css": ".scene { position: absolute; inset: 0; }",
        "script": "",
    }
    lints_14 = "\n".join(_lint_motion_composition(whole_scene_bundle_web, 6.0))
    assert "all 2 unlocked foreground clip(s) use full-stage `inset: 0`" in lints_14
    assert 'Zero `data-track="text"` clips found' in lints_14

    clean_web = {
        "baseWidth": 1920,
        "baseHeight": 1080,
        "html": (
            '<div class="bg" data-clip-id="ground" data-track="motion" data-start="0" data-end="6" data-locked="true"></div>'
            '<div class="mark" data-clip-id="hero-mark" data-track="motion" data-start="0" data-end="6"><svg viewBox="0 0 200 100"></svg></div>'
            '<h1 class="headline" data-clip-id="hero-title" data-track="text" data-editable="text" data-start="0.2" data-end="4.5" data-enter="fade">'
            '  <span class="od-word-token">Craft</span><br/><span class="od-word-token">Motion</span>'
            '</h1>'
        ),
        "css": (
            ".bg { position: absolute; inset: 0; background: var(--bg); }\n"
            ".mark { position: absolute; left: 160px; top: 180px; width: 420px; height: 210px; }\n"
            ".headline { position: absolute; left: 160px; top: 440px; width: 880px; font-size: 72px; }"
        ),
        "script": "",
    }
    lints_clean = "\n".join(_lint_motion_composition(clean_web, 6.0))
    assert "inset: 0" not in lints_clean
    assert 'Zero `data-track="text"`' not in lints_clean
    assert "Compound text clip(s)" not in lints_clean

    p_lines = _ClipInventoryParser()
    p_lines.feed(
        '<h1 data-clip-id="t-lines" data-track="text" data-editable="text" data-start="0" data-end="4">'
        "Line 1<br/>Line 2</h1>"
    )
    assert len(p_lines.clips) == 1
    assert p_lines.clips[0]["textParts"] == ["Line 1", "Line 2"]
    assert p_lines.clips[0]["hasChildElements"] is False

    void_then_compound_web = {
        "baseWidth": 1920,
        "baseHeight": 1080,
        "html": (
            '<div class="bg" data-clip-id="ground" data-track="motion" data-start="0" data-end="4" data-locked="true"></div>'
            '<div class="cap" data-clip-id="cap-1" data-track="text" data-editable="text" data-start="0" data-end="4">'
            'Line 1<br/><div class="rail"><h2>Sub</h2></div></div>'
        ),
        "css": ".bg { position: absolute; inset: 0; } .cap { position: absolute; left: 80px; top: 80px; width: 600px; }",
        "script": "",
    }
    lints_void_compound = "\n".join(_lint_motion_composition(void_then_compound_web, 4.0))
    assert "Compound text clip(s)" in lints_void_compound
    assert "cap-1" in lints_void_compound


def test_local_edit_lock_enforcement_override_diff_and_video_lint_and_prompt_language():
    from opendirector.application.motion.motion_web_edit import (
        _lint_motion_composition,
        execute_motion_edit as _execute_director_tool,
    )

    base_web = {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "theme": {"background": "#0B1120", "accentColor": "#4C7DF5", "textColor": "#FFFFFF"},
        "html": (
            '<div class="bg" data-clip-id="ground" data-track="motion" data-start="0" data-end="8" data-locked="true"></div>'
            '<h1 class="t1" data-clip-id="title-1" data-track="text" data-editable="text" data-start="0.2" data-end="4.0">Original</h1>'
        ),
        "css": ".bg { position: absolute; inset: 0; } .t1 { position: absolute; left: 80px; top: 80px; }",
        "script": "",
        "overrides": {
            "title-1": {"start": 0.5, "end": 5.2, "text": "User Custom Copy", "lane": 1},
        },
    }

    res_up_lock, _, _, mut1, _ = _execute_director_tool(
        "upsert_clip_html",
        {"id": "ground", "html": '<div data-clip-id="ground" data-track="motion" data-start="0"></div>'},
        working_web=base_web,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert res_up_lock["ok"] is False and mut1 is False and "locked" in res_up_lock["error"].lower()

    res_rm_lock, _, _, mut2, _ = _execute_director_tool(
        "remove_clips",
        {"ids": ["ground"]},
        working_web=base_web,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert res_rm_lock["ok"] is False and mut2 is False and "locked" in res_rm_lock["error"].lower()

    res_re_lock, _, _, mut3, _ = _execute_director_tool(
        "reorder_clip",
        {"id": "ground", "position": "front"},
        working_web=base_web,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert res_re_lock["ok"] is False and mut3 is False and "locked" in res_re_lock["error"].lower()

    res_rm_unlock, rm_web, _, mut_rm_u, _ = _execute_director_tool(
        "remove_clips",
        {"ids": ["ground"], "unlock": True},
        working_web=base_web,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert res_rm_unlock["ok"] is True and mut_rm_u is True and res_rm_unlock["removedIds"] == ["ground"]
    assert 'data-clip-id="ground"' not in rm_web["html"]

    res_keep, next_web, _, mut_keep, _ = _execute_director_tool(
        "upsert_clip_html",
        {
            "id": "title-1",
            "html": '<h1 class="t1 is-bold" data-clip-id="title-1" data-track="text" data-editable="text" data-start="0.2" data-end="4.0">Original</h1>',
        },
        working_web=base_web,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert res_keep["ok"] is True and mut_keep is True
    kept_ov = next_web["overrides"]["title-1"]
    assert kept_ov["start"] == 0.5
    assert kept_ov["end"] == 5.2
    assert kept_ov["text"] == "User Custom Copy"
    assert kept_ov["lane"] == 1

    res_chg, chg_web, _, _, _ = _execute_director_tool(
        "upsert_clip_html",
        {
            "id": "title-1",
            "html": '<h1 class="t1" data-clip-id="title-1" data-track="text" data-editable="text" data-start="0.2" data-end="6.5">Updated Copy</h1>',
        },
        working_web=base_web,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert res_chg["ok"] is True
    chg_ov = chg_web["overrides"]["title-1"]
    assert chg_ov["start"] == 0.5 and chg_ov["lane"] == 1
    assert "end" not in chg_ov and "text" not in chg_ov

    vid_web = {
        "baseWidth": 1920,
        "baseHeight": 1080,
        "html": (
            '<div data-clip-id="v0" data-track="video" data-media-kind="video" data-media-index="0" data-start="0" data-end="8">'
            '<video data-media-index="0" muted playsinline></video></div>'
            '<h2 data-clip-id="t0" data-track="text" data-editable="text" data-start="0.3" data-end="7.5">Studio Footage</h2>'
        ),
        "css": '[data-clip-id="v0"] { position: absolute; inset: 0; } [data-clip-id="t0"] { position: absolute; left: 80px; bottom: 80px; }',
        "script": "",
    }
    vid_lints = "\n".join(_lint_motion_composition(vid_web, 8.0))
    assert "Static dead stretch" not in vid_lints

    catalog = discover_motion_skills()
    extra_catalog = [
        *catalog,
        {
            "name": "extra-style-bible",
            "description": "Optional on-demand style bible",
            "source": "workspace",
            "dirPath": "",
            "filePath": "",
            "files": [],
        },
    ]
    zh_prompt = _build_director_system_prompt(extra_catalog, [], "zh-CN", width=1920, height=1080, has_image_gen=True)
    assert "extra-style-bible" in zh_prompt
    assert "SKILL: extra-style-bible (LOADED BY DEFAULT)" not in zh_prompt
    assert "same language as the user's message" in zh_prompt


def test_multi_reference_images_request_validation_and_director_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from opendirector_api.motion import MotionChatRequest
    from pydantic import ValidationError

    logo_opaque = _make_sharp_two_color_logo(transparent_bg=False)
    logo_alpha = _make_sharp_two_color_logo(transparent_bg=True)
    native_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 90">'
        '<rect x="10" y="15" width="70" height="60" fill="#165DFF"/>'
        '<circle cx="130" cy="45" r="30" fill="#FF501E"/>'
        "</svg>"
    )
    opaque_url = _to_data_url(logo_opaque)
    alpha_url = _to_data_url(logo_alpha)

    assert "styleReferenceImage" not in MotionChatRequest.model_fields
    assert "styleReferenceSvg" not in MotionChatRequest.model_fields
    ok_req = MotionChatRequest(
        messages=[{"role": "user", "content": "Combine these 3 references"}],
        referenceImages=[
            {"name": "brand-a.png", "imageDataUrl": opaque_url},
            {"name": "brand-b.png", "imageDataUrl": alpha_url},
            {"name": "mark.svg", "imageDataUrl": alpha_url, "svgSource": native_svg},
        ],
    )
    assert len(ok_req.referenceImages) == 3

    with pytest.raises(ValidationError):
        MotionChatRequest(
            messages=[{"role": "user", "content": "Too many refs"}],
            referenceImages=[{"name": f"r{i}.png", "imageDataUrl": opaque_url} for i in range(7)],
        )

    with pytest.raises(ValidationError):
        MotionChatRequest(
            messages=[{"role": "user", "content": "Bad svg"}],
            referenceImages=[{"name": "bad.svg", "imageDataUrl": alpha_url, "svgSource": "<div>nope</div>"}],
        )

    configs = ModelConfigs(tmp_path)
    vis_cfg = configs.save(
        "agent",
        "https://api.openai.com/v1",
        "gpt-5.6-luna",
        "sk-test",
        input_modalities=["text", "image"],
    )
    configs.save("image", "https://api.openai.com/v1", "gpt-image-1", "sk-img")

    assets, pid = _create_project_and_assets(tmp_path)

    gen_calls: list[dict[str, Any]] = []

    async def _fake_generate_motion_image(prompt: str, **kwargs: Any) -> dict[str, Any]:
        gen_calls.append({"prompt": prompt, **kwargs})
        return {
            "ok": True,
            "url": "/api/creation/motion/generated-assets/multi.png",
            "model": "gpt-image-1",
            "size": kwargs.get("size", "1536x1024"),
            "usedReferenceCount": len(kwargs.get("reference_images") or []),
        }

    monkeypatch.setattr(
        "opendirector.application.motion.motion_director_agent.generate_motion_image",
        _fake_generate_motion_image,
    )

    seen_payloads: list[dict[str, Any]] = []

    class _MultiRefChat:
        def __init__(self) -> None:
            self.step = 0

        async def stream(self, _cfg: dict[str, Any], payload: dict[str, Any]):
            self.step += 1
            seen_payloads.append(copy.deepcopy(payload))
            if self.step == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_mnt_0",
                                "type": "function",
                                "function": {
                                    "name": "prepare_reference_asset",
                                    "arguments": '{"mode": "mount", "source": "uploaded:0", "removeBackground": true}',
                                },
                            },
                            {
                                "id": "call_svg_2",
                                "type": "function",
                                "function": {
                                    "name": "prepare_reference_asset",
                                    "arguments": '{"mode": "svg", "source": "uploaded:2"}',
                                },
                            },
                            {
                                "id": "call_gen_multi",
                                "type": "function",
                                "function": {
                                    "name": "generate_image",
                                    "arguments": '{"prompt": "Hero packaging blending both marks", "size": "1536x1024", "useReferenceImage": true, "referenceSources": ["uploaded:0", "uploaded:1"]}',
                                },
                            },
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "Used all three attached references."}
                yield {
                    "type": "assistant_message",
                    "message": {"role": "assistant", "content": "Used all three attached references."},
                }

    mg = MotionGeneration(configs, _MultiRefChat())  # type: ignore[arg-type]
    events = asyncio.run(
        _collect_events(
            stream_motion_director_chat(
                mg,
                messages=[{"role": "user", "content": "Blend all three attached references"}],
                model_id=vis_cfg["id"],
                duration=8.0,
                reference_images=[
                    {"name": "brand-a.png", "imageDataUrl": opaque_url},
                    {"name": "brand-b.png", "imageDataUrl": alpha_url},
                    {"name": "mark.svg", "imageDataUrl": alpha_url, "svgSource": native_svg},
                ],
                project_id=str(pid),
                assets_service=assets,
            )
        )
    )
    assert any(ev.get("type") == "done" and ev.get("toolCount") == 3 for ev in events)

    user_parts = seen_payloads[0]["messages"][-1]["content"]
    assert isinstance(user_parts, list)
    image_parts = [p for p in user_parts if isinstance(p, dict) and p.get("type") == "image_url"]
    assert len(image_parts) == 3
    user_text = user_parts[0]["text"]
    assert "source='uploaded:0'" in user_text and "brand-a.png" in user_text
    assert "source='uploaded:1'" in user_text and "brand-b.png" in user_text
    assert "source='uploaded:2'" in user_text and "mark.svg" in user_text and "sourceKind=vector_svg" in user_text

    tool_results = {
        m["tool_call_id"]: json.loads(m["content"])
        for m in seen_payloads[1]["messages"]
        if m.get("role") == "tool"
    }
    assert tool_results["call_mnt_0"]["ok"] is True
    assert tool_results["call_mnt_0"]["backgroundRemoved"] is True
    assert tool_results["call_svg_2"]["ok"] is True
    assert tool_results["call_svg_2"]["viewBox"] == "0 0 180 90"
    assert tool_results["call_gen_multi"]["ok"] is True
    assert tool_results["call_gen_multi"]["usedReferenceCount"] == 2
    assert gen_calls[0]["reference_images"] == [logo_opaque, logo_alpha]
