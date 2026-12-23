from __future__ import annotations

import asyncio
import base64
import copy
from io import BytesIO
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

pytestmark = pytest.mark.cpu

from opendirector.application.motion import motion_director_agent as agent_mod
from opendirector.application.motion.motion_director_agent import (
    MOTION_DIRECTOR_TOOLS,
    _build_director_system_prompt,
    _extract_inspect_defect_keys,
    stream_motion_director_chat,
)
from opendirector.application.motion.motion_reference_assets import decode_image_data_url, probe_reference_image
from opendirector.application.motion.motion_generation import MotionGeneration
from opendirector.application.motion.motion_skills import discover_motion_skills, read_motion_skill
from opendirector.application.motion.motion_web_render import (
    MotionInspectSession,
    _build_labeled_filmstrip_data_url,
    _compute_frame_pixel_metrics,
    _compute_legibility_report,
    _compute_motion_summary,
    _compute_seam_report,
    find_chrome_binary,
    inspect_web_motion_frames,
)
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector_api import motion as motion_api_mod
from opendirector_api.motion import motion_routes


def _make_png_bytes(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (width, height), rgb).save(buf, format="PNG")
    return buf.getvalue()


def _decode_data_url_image(data_url: str) -> Image.Image:
    assert data_url.startswith("data:image/jpeg;base64,")
    raw = base64.b64decode(data_url.split(",", 1)[1])
    im = Image.open(BytesIO(raw))
    assert im.format == "JPEG"
    return im


def test_contact_sheet_2d_grids_jpeg_and_seam_amber_bar():
    t16 = [(f"t={i * 0.5:.2f}s", _make_png_bytes(960, 540, (20 + i * 25, 40, 80))) for i in range(8)]

    im_ov3 = _decode_data_url_image(_build_labeled_filmstrip_data_url(t16[:3], mode="overview"))
    assert im_ov3.size == (1088, 224)

    im_ov4 = _decode_data_url_image(_build_labeled_filmstrip_data_url(t16[:4], mode="overview"))
    assert im_ov4.size == (820, 508)
    assert im_ov4.height <= 512

    im_r6 = _decode_data_url_image(_build_labeled_filmstrip_data_url(t16[:6], mode="range"))
    assert im_r6.size == (1016, 426)

    im_r8 = _decode_data_url_image(_build_labeled_filmstrip_data_url(t16[:8], mode="range"))
    assert im_r8.size == (1452, 452)

    im_s4 = _decode_data_url_image(
        _build_labeled_filmstrip_data_url(t16[:4], mode="seam", seam_index=2, seam_label="CUT @ t=2.00s")
    )
    assert im_s4.size == (804, 510)
    r, g, b = im_s4.getpixel((400, 248))
    assert r > 200 and g > 120 and b < 60, f"Expected amber #F59E0B cut bar, got {(r, g, b)}"

    t9 = [(f"t={i * 0.5:.2f}s", _make_png_bytes(540, 960, (30, 50 + i * 20, 90))) for i in range(8)]

    im_p4 = _decode_data_url_image(_build_labeled_filmstrip_data_url(t9[:4], mode="overview"))
    assert im_p4.size == (1012, 466)

    im_p6 = _decode_data_url_image(_build_labeled_filmstrip_data_url(t9[:6], mode="range"))
    assert im_p6.size == (728, 902)

    im_ps4 = _decode_data_url_image(
        _build_labeled_filmstrip_data_url(t9[:4], mode="seam", seam_index=2, seam_label="CUT @ t=2.00s")
    )
    assert im_ps4.size == (1014, 466)
    r_v, g_v, b_v = im_ps4.getpixel((506, 200))
    assert r_v > 200 and g_v > 120 and b_v < 60, f"Expected vertical amber cut bar, got {(r_v, g_v, b_v)}"

    im_m16 = _decode_data_url_image(
        _build_labeled_filmstrip_data_url(t16[:3], mode="mobile", mobile_sheet=True, stage_width=1920, stage_height=1080)
    )
    assert im_m16.size == (1088, 224)

    im_m9 = _decode_data_url_image(
        _build_labeled_filmstrip_data_url(t9[:3], mode="mobile", mobile_sheet=True, stage_width=1080, stage_height=1920)
    )
    assert im_m9.size == (1088, 662)


def test_motion_summary_seam_report_and_legibility_unit():
    tl_dom = {
        "hasCanvas": False,
        "clips": [{"id": "title", "track": "text", "start": 0.0, "end": 4.0, "locked": False}],
    }
    moving_frames = [
        {
            "time": i * 0.2,
            "frame": i * 6,
            "activeClips": [
                {"id": "title", "status": "ok", "opacity": 1.0, "box": {"x": 100.0 + x, "y": 100.0, "w": 200.0, "h": 60.0}}
            ],
        }
        for i, x in enumerate([0, 20, 40, 260, 240, 265])
    ]
    ms_move = _compute_motion_summary(moving_frames, clip_id=None, timeline_summary=tl_dom, pixel_metrics=None)
    assert ms_move["isStaticAcrossRange"] is False
    assert ms_move["entities"][0]["id"] == "title"
    assert ms_move["entities"][0]["reversals"] >= 2
    assert any("velocity spike" in w for w in ms_move.get("stutterWarnings") or [])
    assert any("reversals" in w for w in ms_move.get("stutterWarnings") or [])

    tl_canvas = {
        "hasCanvas": True,
        "clips": [{"id": "scene", "track": "motion", "start": 0.0, "end": 4.0, "locked": False}],
    }
    static_dom_frames = [
        {
            "time": i * 0.5,
            "frame": i * 15,
            "activeClips": [{"id": "scene", "status": "ok", "opacity": 1.0, "box": {"x": 0.0, "y": 0.0, "w": 1920.0, "h": 1080.0}}],
        }
        for i in range(4)
    ]
    ms_canvas_no_img = _compute_motion_summary(static_dom_frames, clip_id=None, timeline_summary=tl_canvas, pixel_metrics=None)
    assert ms_canvas_no_img["isStaticAcrossRange"] is None
    assert ms_canvas_no_img["staticCheckNote"] == "canvas_requires_pixel_check"

    flash_tiles = [
        ("t=0.0", _make_png_bytes(64, 36, (20, 20, 20))),
        ("t=0.5", _make_png_bytes(64, 36, (240, 240, 240))),
        ("t=1.0", _make_png_bytes(64, 36, (25, 25, 25))),
        ("t=1.5", _make_png_bytes(64, 36, (30, 30, 30))),
    ]
    pm_flash = _compute_frame_pixel_metrics(flash_tiles)
    ms_canvas_img = _compute_motion_summary(static_dom_frames, clip_id=None, timeline_summary=tl_canvas, pixel_metrics=pm_flash)
    assert ms_canvas_img["isStaticAcrossRange"] is False
    assert len(ms_canvas_img.get("flashSpikes") or []) == 1
    assert ms_canvas_img["flashSpikes"][0]["time"] == 0.5

    tl_hold = {
        "hasCanvas": False,
        "clips": [{"id": "hero", "track": "text", "start": 0.0, "end": 4.0, "locked": False, "hold": True}],
    }
    hold_frames = [
        {"time": i * 0.5, "frame": i * 15, "activeClips": [{"id": "hero", "status": "ok", "opacity": 1.0, "box": {"x": 200.0, "y": 200.0, "w": 400.0, "h": 80.0}}]}
        for i in range(3)
    ]
    ms_hold = _compute_motion_summary(hold_frames, clip_id=None, timeline_summary=tl_hold, pixel_metrics=None)
    assert ms_hold["isStaticAcrossRange"] is False
    assert ms_hold["staticCheckNote"] == "intentional_data_hold"

    tl_pan = {"clips": [{"id": "pan", "track": "motion", "start": 0.0, "end": 4.0, "locked": False}]}
    smooth_pan_frames = [
        {"time": 1.80, "frame": 54, "activeClips": [{"id": "pan", "status": "ok", "opacity": 1.0, "box": {"x": 100.0, "y": 200.0, "w": 100.0, "h": 100.0}}]},
        {"time": 1.95, "frame": 59, "activeClips": [{"id": "pan", "status": "ok", "opacity": 1.0, "box": {"x": 190.0, "y": 200.0, "w": 100.0, "h": 100.0}}]},
        {"time": 2.05, "frame": 62, "activeClips": [{"id": "pan", "status": "ok", "opacity": 1.0, "box": {"x": 250.0, "y": 200.0, "w": 100.0, "h": 100.0}}]},
        {"time": 2.20, "frame": 66, "activeClips": [{"id": "pan", "status": "ok", "opacity": 1.0, "box": {"x": 340.0, "y": 200.0, "w": 100.0, "h": 100.0}}]},
    ]
    sr_smooth = _compute_seam_report(smooth_pan_frames, clip_id=None, seam_at=2.0, detected_seams=[2.0], timeline_summary=tl_pan, pixel_metrics=None)
    assert sr_smooth["seamJump"] is False

    teleport_frames = [
        {"time": 1.80, "frame": 54, "activeClips": [{"id": "pan", "status": "ok", "opacity": 1.0, "box": {"x": 100.0, "y": 200.0, "w": 100.0, "h": 100.0}}]},
        {"time": 1.95, "frame": 59, "activeClips": [{"id": "pan", "status": "ok", "opacity": 1.0, "box": {"x": 102.0, "y": 200.0, "w": 100.0, "h": 100.0}}]},
        {"time": 2.05, "frame": 62, "activeClips": [{"id": "pan", "status": "ok", "opacity": 1.0, "box": {"x": 260.0, "y": 200.0, "w": 100.0, "h": 100.0}}]},
        {"time": 2.20, "frame": 66, "activeClips": [{"id": "pan", "status": "ok", "opacity": 1.0, "box": {"x": 262.0, "y": 200.0, "w": 100.0, "h": 100.0}}]},
    ]
    sr_jump = _compute_seam_report(teleport_frames, clip_id=None, seam_at=2.0, detected_seams=[2.0], timeline_summary=tl_pan, pixel_metrics=None)
    assert sr_jump["seamJump"] is True
    assert sr_jump["persistingClips"][0]["jumped"] is True

    frame_typos = [
        (
            0.5,
            [
                {"clipId": "ok-body", "label": ".ok", "text": "Readable 28px body", "stageFontPx": 28.0, "fontPxAt360": 5.25, "shortSidePct": 2.59, "overflowing": False, "safeZoneBleed": False},
                {"clipId": "tiny", "label": ".tiny", "text": "Too small caption", "stageFontPx": 20.0, "fontPxAt360": 3.75, "shortSidePct": 1.85, "overflowing": True, "safeZoneBleed": True},
            ],
            [
                {"aKey": "a:1", "bKey": "b:1", "aClipId": "a", "bClipId": "b", "overlapRatio": 0.45},
                {"aKey": "c:1", "bKey": "d:1", "aClipId": "c", "bClipId": "d", "overlapRatio": 0.30},
            ],
        ),
        (
            1.5,
            [
                {"clipId": "ok-body", "label": ".ok", "text": "Readable 28px body", "stageFontPx": 28.0, "fontPxAt360": 5.25, "shortSidePct": 2.59, "overflowing": False, "safeZoneBleed": False},
            ],
            [
                {"aKey": "a:1", "bKey": "b:1", "aClipId": "a", "bClipId": "b", "overlapRatio": 0.50},
            ],
        ),
    ]
    leg = _compute_legibility_report(frame_typos, width=1920, height=1080)
    assert leg["referencePhoneWidth"] == 360
    assert leg["belowFloorCount"] == 1
    assert leg["belowFloorTexts"][0]["clipId"] == "tiny"
    assert leg["textOverflowCount"] == 1
    assert leg["safeZoneBleedCount"] == 1
    assert len(leg["textOverlapPairs"]) == 1 and leg["textOverlapPairs"][0]["pair"] == ["a", "b"]
    assert len(leg["transientOverlaps"]) == 1 and leg["transientOverlaps"][0]["pair"] == ["c", "d"]


def test_inspect_frames_validation_http_and_prompt_budget(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_inspect_frames_validation_http_and_prompt_budget(tmp_path, monkeypatch)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_style_reference_image_dimensions_and_filmstrip_comparison_prompt(tmp_path, monkeypatch)


def check_inspect_frames_validation_http_and_prompt_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    catalog = discover_motion_skills()
    md = next(s for s in catalog if s["name"] == "motion-director")
    assert set(md.get("files") or []) == {
        "references/visual-craft-and-choreography.md",
        "references/visual-recipes.md",
        "references/web-motion-cookbook.md",
        "references/cli-workflow.md",
    }
    for lang in ("zh-CN", "en-US"):
        prompt = _build_director_system_prompt(catalog, [], lang, width=1080, height=1920, has_image_gen=True)
        assert len(prompt) < 7500, f"Prompt budget breached for {lang}: {len(prompt)} chars"

    inspect_tool = next(t["function"] for t in MOTION_DIRECTOR_TOOLS if t["function"]["name"] == "inspect_frames")
    props = inspect_tool["parameters"]["properties"]
    for key in ("mode", "range", "count", "seamAt", "mobilePreview", "clipId", "targets", "times", "frameIndices", "includeImage"):
        assert key in props

    web = {"html": '<div data-clip-id="a">Hi</div>', "css": ""}
    assert inspect_web_motion_frames(web=web, duration=6.0, mode="invalid")["ok"] is False
    assert inspect_web_motion_frames(web=web, duration=6.0, time_range=[3.0, 2.0])["ok"] is False
    assert inspect_web_motion_frames(web=web, duration=6.0, time_range=[2.0, 2.0])["ok"] is False
    assert inspect_web_motion_frames(web=web, duration=6.0, fps=30, time_range=[1.0, 1.01])["ok"] is False
    assert inspect_web_motion_frames(web=web, duration=6.0, seam_at=9.0)["ok"] is False
    assert inspect_web_motion_frames(web=web, duration=6.0, count=9)["ok"] is False

    seen_http: list[dict[str, Any]] = []

    def _fake_inspect(**kwargs):
        seen_http.append(kwargs)
        return {"ok": True, "mode": kwargs.get("mode") or "overview", "frames": []}

    monkeypatch.setattr(motion_api_mod, "inspect_web_motion_frames", _fake_inspect)
    configs = ModelConfigs(tmp_path)
    mg = MotionGeneration(configs, None)  # type: ignore[arg-type]
    app = FastAPI()
    app.include_router(motion_routes(mg))
    client = TestClient(app)

    r_ok = client.post(
        "/api/creation/motion/inspect-frames",
        json={
            "web": web,
            "mode": "range",
            "range": [0.5, 2.5],
            "count": 6,
            "mobilePreview": True,
            "times": [0.5, 0.9, 1.3, 1.7, 2.1, 2.5],
            "includeImage": True,
        },
    )
    assert r_ok.status_code == 200 and r_ok.json()["ok"] is True
    assert seen_http[-1]["mode"] == "range"
    assert seen_http[-1]["time_range"] == [0.5, 2.5]
    assert seen_http[-1]["count"] == 6
    assert seen_http[-1]["mobile_preview"] is True
    assert len(seen_http[-1]["times"]) == 6

    r_too_many = client.post(
        "/api/creation/motion/inspect-frames",
        json={"web": web, "times": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]},
    )
    assert r_too_many.status_code == 422


def test_director_agent_inspect_v2_session_cache_multisheet_folding_and_antiloop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    calls: list[dict[str, Any]] = []
    closed_sessions: list[MotionInspectSession] = []
    orig_close = MotionInspectSession.close

    def _tracked_close(self: MotionInspectSession) -> None:
        closed_sessions.append(self)
        orig_close(self)

    monkeypatch.setattr(MotionInspectSession, "close", _tracked_close)

    def _fake_inspect(**kwargs):
        calls.append(kwargs)
        out: dict[str, Any] = {
            "ok": True,
            "mode": kwargs.get("mode") or "overview",
            "inputHash": "abcd1234",
            "width": 1920,
            "height": 1080,
            "fps": 30,
            "duration": 6.0,
            "clipId": kwargs.get("clip_id"),
            "frames": [
                {
                    "time": 1.0,
                    "frame": 30,
                    "activeClips": [{"id": "bad-box", "status": "clipped_out", "opacity": 1.0, "box": {"x": -100, "y": 10, "w": 80, "h": 40}}],
                    "runtimeErrors": [],
                    "mediaWarnings": [],
                }
            ],
            "legibility": {
                "referencePhoneWidth": 360,
                "belowFloorCount": 1,
                "belowFloorTexts": [{"clipId": "sub", "text": "Tiny", "stageFontPx": 16.0, "fontPxAt360": 3.0, "shortSidePct": 1.48}],
                "textOverflowCount": 0,
                "safeZoneBleedCount": 0,
                "textOverlapPairs": [],
            },
        }
        if kwargs.get("include_image"):
            out["filmstripDataUrl"] = "data:image/jpeg;base64,PRIMARYSHEET"
            out["filmstripLabel"] = "[overview 2x2] stage"
            if kwargs.get("mobile_preview"):
                out["mobileFilmstripDataUrl"] = "data:image/jpeg;base64,MOBILESHEET"
                out["mobileFilmstripLabel"] = "[mobile 360px 3x1] stage"
        return out

    monkeypatch.setattr(agent_mod, "inspect_web_motion_frames", _fake_inspect)

    seen_msgs: list[list[dict[str, Any]]] = []

    class _MultiStepChat:
        def __init__(self) -> None:
            self.step = 0

        async def stream(self, _cfg: dict[str, Any], payload: dict[str, Any]):
            self.step += 1
            seen_msgs.append(copy.deepcopy(payload["messages"]))
            if self.step == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "if-1",
                                "type": "function",
                                "function": {
                                    "name": "inspect_frames",
                                    "arguments": json.dumps({"mode": "overview", "mobilePreview": True, "includeImage": True}),
                                },
                            }
                        ],
                    },
                }
            elif self.step == 2:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "if-2-cached",
                                "type": "function",
                                "function": {
                                    "name": "inspect_frames",
                                    "arguments": json.dumps({"mode": "overview", "mobilePreview": True, "includeImage": True}),
                                },
                            },
                            {
                                "id": "patch-1",
                                "type": "function",
                                "function": {
                                    "name": "patch_clips",
                                    "arguments": json.dumps({"patches": [{"id": "bad-box", "dx": 10}]}),
                                },
                            },
                        ],
                    },
                }
            elif self.step == 3:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "if-3-post",
                                "type": "function",
                                "function": {
                                    "name": "inspect_frames",
                                    "arguments": json.dumps({"mode": "overview", "mobilePreview": True, "includeImage": True}),
                                },
                            }
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "Done."}
                yield {"type": "assistant_message", "message": {"role": "assistant", "content": "Done."}}

    configs = ModelConfigs(tmp_path)
    vis_cfg = configs.save("agent", "https://api.openai.com/v1", "gpt-5.6", "sk-oai", input_modalities=["text", "image"])
    mg = MotionGeneration(configs, _MultiStepChat())  # type: ignore[arg-type]
    web = {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "html": '<div data-clip-id="bad-box" data-track="motion" data-start="0">box</div>',
        "css": "",
        "script": "",
        "overrides": {},
    }

    async def _run():
        return [
            ev
            async for ev in stream_motion_director_chat(
                mg,
                messages=[{"role": "user", "content": "Inspect and fix"}],
                model_id=vis_cfg["id"],
                duration=6.0,
                current_web=web,
            )
        ]

    events = asyncio.run(_run())
    assert any(ev.get("type") == "done" for ev in events)
    assert len(calls) == 2
    assert isinstance(calls[0]["chrome_session"], MotionInspectSession)
    assert calls[0]["chrome_session"] is calls[1]["chrome_session"]
    assert calls[0]["chrome_session"] in closed_sessions

    step2_tool = next(m for m in seen_msgs[1] if m.get("tool_call_id") == "if-1")
    step2_tool_json = json.loads(step2_tool["content"])
    assert step2_tool_json["filmstripAttached"] is True
    assert step2_tool_json["mobileFilmstripAttached"] is True
    assert "persistedFindings" not in step2_tool_json
    assert "PRIMARYSHEET" not in step2_tool["content"] and "MOBILESHEET" not in step2_tool["content"]
    step2_user_img = seen_msgs[1][-1]
    img_urls = [p["image_url"]["url"] for p in step2_user_img["content"] if p.get("type") == "image_url"]
    assert img_urls == ["data:image/jpeg;base64,PRIMARYSHEET", "data:image/jpeg;base64,MOBILESHEET"]

    step4_if1 = next(m for m in seen_msgs[3] if m.get("tool_call_id") == "if-1")
    assert "Superseded by newer" in step4_if1["content"]
    step4_if3 = next(m for m in seen_msgs[3] if m.get("tool_call_id") == "if-3-post")
    step4_if3_json = json.loads(step4_if3["content"])
    assert "clipped_out:bad-box" in step4_if3_json.get("persistedFindings", [])
    assert any(k.startswith("belowFloorCount:") for k in step4_if3_json.get("persistedFindings", []))
    assert "clipped_out:bad-box" in _extract_inspect_defect_keys(step4_if3_json)


def check_style_reference_image_dimensions_and_filmstrip_comparison_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    png_768x420 = _make_png_bytes(768, 420, (24, 96, 200))
    ref_data_url = "data:image/png;base64," + base64.b64encode(png_768x420).decode("ascii")
    decoded = decode_image_data_url(ref_data_url)
    assert decoded is not None
    probed = probe_reference_image(decoded[0])
    assert (probed["width"], probed["height"]) == (768, 420)
    assert decode_image_data_url("data:image/png;base64,NOTVALID!!!") is None
    assert decode_image_data_url(None) is None

    catalog = discover_motion_skills()
    md = next(s for s in catalog if s["name"] == "motion-director")
    assert set(md.get("files") or []) == {
        "references/visual-craft-and-choreography.md",
        "references/visual-recipes.md",
        "references/web-motion-cookbook.md",
        "references/cli-workflow.md",
    }
    recipes_txt = read_motion_skill("motion-director", "references/visual-recipes.md")["content"]
    craft_txt = read_motion_skill("motion-director", "references/visual-craft-and-choreography.md")["content"]
    assert "viewBox" in recipes_txt and "height: auto" in recipes_txt
    assert "hangtag" not in recipes_txt and "cutouts" not in recipes_txt
    assert "natural aspect ratio" in craft_txt
    assert "phone screen" not in craft_txt
    for lang in ("zh-CN", "en-US"):
        assert len(_build_director_system_prompt(catalog, [], lang, width=1920, height=1080, has_image_gen=True)) < 7500

    def _fake_inspect(**_kwargs):
        return {
            "ok": True,
            "mode": "overview",
            "inputHash": "refhash1",
            "width": 1920,
            "height": 1080,
            "fps": 30,
            "duration": 8.0,
            "frames": [{"time": 1.0, "frame": 30, "activeClips": [], "runtimeErrors": [], "mediaWarnings": []}],
            "filmstripDataUrl": "data:image/jpeg;base64,REFFILMSTRIP",
            "filmstripLabel": "[overview 3x1] stage",
        }

    monkeypatch.setattr(agent_mod, "inspect_web_motion_frames", _fake_inspect)
    configs = ModelConfigs(tmp_path)
    vis_cfg = configs.save("agent", "https://api.openai.com/v1", "gpt-5.6", "sk-oai", input_modalities=["text", "image"])

    def _run_chat(style_img: str | None) -> list[list[dict[str, Any]]]:
        seen: list[list[dict[str, Any]]] = []

        class _OneInspectChat:
            def __init__(self) -> None:
                self.step = 0

            async def stream(self, _cfg: dict[str, Any], payload: dict[str, Any]):
                self.step += 1
                seen.append(copy.deepcopy(payload["messages"]))
                if self.step == 1:
                    yield {
                        "type": "assistant_message",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_ref_if",
                                    "type": "function",
                                    "function": {"name": "inspect_frames", "arguments": '{"includeImage": true}'},
                                }
                            ],
                        },
                    }
                else:
                    yield {"type": "delta", "text": "Checked."}
                    yield {"type": "assistant_message", "message": {"role": "assistant", "content": "Checked."}}

        mg = MotionGeneration(configs, _OneInspectChat())  # type: ignore[arg-type]

        async def _collect():
            return [
                ev
                async for ev in stream_motion_director_chat(
                    mg,
                    messages=[{"role": "user", "content": "Trace the attached brand mark cleanly"}],
                    model_id=vis_cfg["id"],
                    duration=8.0,
                    current_web={"html": '<div data-clip-id="m" data-track="motion"></div>', "css": ""},
                    reference_images=[{"name": "brand-mark.png", "imageDataUrl": style_img}] if style_img else [],
                )
            ]

        asyncio.run(_collect())
        return seen

    seen_with_ref = _run_chat(ref_data_url)
    user_text_with_ref = seen_with_ref[0][-1]["content"][0]["text"]
    assert "768x420" in user_text_with_ref
    assert "1.83:1" in user_text_with_ref
    assert "landscape" in user_text_with_ref
    assert "<svg viewBox>" not in user_text_with_ref
    filmstrip_caption_with_ref = seen_with_ref[1][-1]["content"][0]["text"]
    assert "natural proportions" in filmstrip_caption_with_ref
    assert "cutouts/anchors" not in filmstrip_caption_with_ref
    assert "attached reference image" in filmstrip_caption_with_ref

    seen_without_ref = _run_chat(None)
    filmstrip_caption_without_ref = seen_without_ref[1][-1]["content"][0]["text"]
    assert "attached reference image" not in filmstrip_caption_without_ref


def test_warm_session_closes_browser_when_start_fails(monkeypatch: pytest.MonkeyPatch):
    from opendirector.application.motion import motion_web_render as mwr

    closed_instances: list[Any] = []

    class _FailingChromeSession:
        def __init__(self, chrome_bin: str, width: int, height: int, *, cancel_event=None) -> None:
            self.proc = None
            self._ws = None
            self.session_id = None
            self.cancel_event = cancel_event

        def start(self) -> None:
            raise RuntimeError("Simulated mid-boot DevTools handshake failure")

        def close(self) -> None:
            closed_instances.append(self)

    monkeypatch.setattr(mwr, "find_chrome_binary", lambda: "/fake/chrome")
    monkeypatch.setattr(mwr, "_ChromePipeSession", _FailingChromeSession)

    session = MotionInspectSession()
    res = inspect_web_motion_frames(
        web={"html": '<div data-clip-id="a">Hi</div>', "css": ""},
        duration=4.0,
        chrome_session=session,
    )
    assert res["ok"] is False
    assert res["errorCode"] == "motion_inspect_failed"
    assert "mid-boot DevTools handshake failure" not in res["error"]
    assert len(closed_instances) == 1
    assert session._chrome is None
    assert session.boot_count == 0


def _require_chrome() -> None:
    try:
        find_chrome_binary()
    except Exception:
        pytest.skip("Local Chrome not available")


def test_chrome_inspect_visible_clip_under_hidden_ancestor():
    check_chrome_inspect_visible_clip_under_hidden_ancestor()
    check_chrome_clip_opacity_uses_overrides_and_inner_css_after_seek()
    check_chrome_warm_inspect_session_reuse_and_cleanup()


def test_chrome_inspect_geometry_without_paint_frames(monkeypatch):
    from opendirector.application.motion import motion_web_render as mwr

    start = mwr._ChromePipeSession.start

    def start_without_animation_frames(chrome):
        start(chrome)
        chrome.send(
            "Page.addScriptToEvaluateOnNewDocument",
            {"source": "window.requestAnimationFrame = () => 1;"},
            chrome.session_id,
        )

    monkeypatch.setattr(mwr._ChromePipeSession, "start", start_without_animation_frames)
    check_chrome_inspect_visible_clip_under_hidden_ancestor()


def check_chrome_inspect_visible_clip_under_hidden_ancestor():
    _require_chrome()
    web = {
        "version": 1,
        "baseWidth": 640,
        "baseHeight": 360,
        "html": (
            '<div style="visibility:hidden"><div data-clip-id="visible" data-track="text" '
            'data-enter="none" style="visibility:visible;font-size:32px">Visible title</div></div>'
            '<div style="display:none"><div data-clip-id="no-box" data-track="text" '
            'data-enter="none">No box</div></div>'
            '<div style="opacity:0"><div data-clip-id="transparent" data-track="text" '
            'data-enter="none">Transparent</div></div>'
            '<div style="visibility:hidden"><div data-clip-id="inherited" data-track="text" '
            'data-enter="none">Inherited hidden title</div></div>'
            '<div data-clip-id="collapsed" data-track="text" data-enter="none" '
            '>Collapsed title</div>'
        ),
        "css": (
            '[data-clip-id="inherited"] { visibility: inherit !important; }'
            '[data-clip-id="collapsed"] { visibility: collapse !important; }'
        ),
        "script": "",
    }
    result = inspect_web_motion_frames(web=web, width=640, height=360, duration=2, times=[1])
    assert result["ok"], result
    active, = result["frames"][0]["activeClips"]
    assert (active["id"], active["status"]) == ("visible", "ok")
    assert result["legibility"]["minStageFontPx"] == pytest.approx(32, abs=0.5)


def check_chrome_clip_opacity_uses_overrides_and_inner_css_after_seek():
    _require_chrome()
    from opendirector.application.motion.motion_web_edit import execute_motion_edit

    web = {
        "baseWidth": 320, "baseHeight": 180,
        "html": '<div data-clip-id="panel" data-enter="none" data-exit="none"><div class="inner"></div></div>',
        "css": '[data-clip-id] { position:absolute;left:40px;top:40px;width:160px;height:80px;opacity:0.1; } '
               '.inner { width:100%;height:100%;background:#ffffff;opacity:0.2; }',
        "script": "",
    }
    session = MotionInspectSession()
    try:
        for css_opacity in ("0.1", "0.8"):
            web["css"] = web["css"].replace("opacity:0.1", f"opacity:{css_opacity}")
            result = inspect_web_motion_frames(web=web, width=320, height=180, duration=1.0,
                                              clip_id="panel", targets=[".inner"], times=[0.3, 0.7],
                                              chrome_session=session)
            assert result["ok"], result
            for frame in result["frames"]:
                assert frame["clip"]["opacity"] == 1.0
                assert frame["targets"][0]["opacity"] == pytest.approx(0.2)
        receipt, updated, _, _, _ = execute_motion_edit(
            "patch_clips", {"patches": [{"id": "panel", "opacity": 0.4}]},
            working_web=web, working_duration=1.0, selected_ids=[], connected_texts=[],
            connected_images=[], connected_videos=[], audio_titles=[],
        )
        assert receipt["ok"], receipt
        result = inspect_web_motion_frames(web=updated, width=320, height=180, duration=1.0,
                                          clip_id="panel", targets=[".inner"], times=[0.3, 0.7],
                                          chrome_session=session)
        assert result["ok"], result
        for frame in result["frames"]:
            assert frame["clip"]["opacity"] == pytest.approx(0.4)
            assert frame["targets"][0]["opacity"] == pytest.approx(0.08)
    finally:
        session.close()


def test_chrome_range_burst_moving_vs_static_and_canvas_guard():
    _require_chrome()

    moving_web = {
        "baseWidth": 1280,
        "baseHeight": 720,
        "html": '<div id="dot" data-clip-id="mover" data-track="motion" data-start="0" data-end="4" data-enter="none" style="position:absolute;left:80px;top:280px;width:90px;height:90px;border-radius:50%;background:#38bdf8;"></div>',
        "css": "",
        "script": "const el = ctx.clip('mover'); if (el) el.style.transform = `translate3d(${(ctx.t * 220).toFixed(1)}px, 0, 0)`;",
    }
    res_move = inspect_web_motion_frames(
        web=moving_web,
        width=1280,
        height=720,
        fps=30,
        duration=4.0,
        mode="range",
        time_range=[0.2, 2.2],
        count=6,
        include_image=True,
    )
    assert res_move["ok"] is True, res_move
    assert res_move["mode"] == "range"
    assert len(res_move["frames"]) == 6
    assert res_move["motionSummary"]["isStaticAcrossRange"] is False
    assert res_move["motionSummary"]["entities"][0]["pathPx"] > 350.0
    im_move = _decode_data_url_image(res_move["filmstripDataUrl"])
    assert im_move.width > 900 and im_move.height > 350

    static_web = {
        "baseWidth": 1280,
        "baseHeight": 720,
        "html": '<div data-clip-id="still" data-track="motion" data-start="0" data-end="4" data-enter="none" style="position:absolute;left:300px;top:280px;width:160px;height:90px;background:#f59e0b;"></div>',
        "css": "",
        "script": "",
    }
    res_static = inspect_web_motion_frames(
        web=static_web,
        width=1280,
        height=720,
        fps=30,
        duration=4.0,
        mode="range",
        time_range=[0.5, 2.5],
        count=6,
        include_image=False,
    )
    assert res_static["ok"] is True
    assert res_static["motionSummary"]["isStaticAcrossRange"] is True

    canvas_web = {
        "baseWidth": 640,
        "baseHeight": 360,
        "html": '<div data-clip-id="cv" data-track="motion" data-start="0" data-end="3" data-enter="none" style="position:absolute;inset:0;"><canvas id="c" width="640" height="360"></canvas></div>',
        "css": "",
        "script": (
            "const c = ctx.root.querySelector('#c');\n"
            "if (c) {\n"
            "  const g = c.getContext('2d');\n"
            "  g.fillStyle = '#0f172a'; g.fillRect(0, 0, 640, 360);\n"
            "  g.fillStyle = '#f8fafc'; g.fillRect(Math.round(ctx.t * 180), 80, 140, 180);\n"
            "}\n"
        ),
    }
    res_cv_no_img = inspect_web_motion_frames(
        web=canvas_web,
        width=640,
        height=360,
        fps=30,
        duration=3.0,
        mode="range",
        time_range=[0.2, 2.2],
        count=4,
        include_image=False,
    )
    assert res_cv_no_img["ok"] is True
    assert res_cv_no_img["motionSummary"]["isStaticAcrossRange"] is None
    assert res_cv_no_img["motionSummary"]["staticCheckNote"] == "canvas_requires_pixel_check"

    res_cv_img = inspect_web_motion_frames(
        web=canvas_web,
        width=640,
        height=360,
        fps=30,
        duration=3.0,
        mode="range",
        time_range=[0.2, 2.2],
        count=4,
        include_image=True,
    )
    assert res_cv_img["ok"] is True
    assert res_cv_img["motionSummary"]["isStaticAcrossRange"] is False
    assert max(res_cv_img["motionSummary"]["pixelDeltaMean"]) > 2.0


def test_chrome_seam_jump_blank_flash_and_double_exposure():
    check_chrome_seam_jump_blank_flash_and_double_exposure()
    check_chrome_mobile_360px_legibility_16x9_and_9x16()


def check_chrome_seam_jump_blank_flash_and_double_exposure():
    _require_chrome()

    clean_web = {
        "baseWidth": 1280,
        "baseHeight": 720,
        "html": (
            '<div data-clip-id="beat-1" data-track="text" data-start="0" data-end="2" data-enter="none" data-exit="none" '
            'style="position:absolute;left:120px;top:240px;font-size:64px;color:#fff;">Beat One</div>'
            '<div data-clip-id="beat-2" data-track="text" data-start="2" data-end="4" data-enter="none" data-exit="none" '
            'style="position:absolute;left:120px;top:240px;font-size:64px;color:#38bdf8;">Beat Two</div>'
        ),
        "css": "",
        "script": "",
    }
    res_clean = inspect_web_motion_frames(
        web=clean_web, width=1280, height=720, fps=30, duration=4.0, mode="seam", include_image=True
    )
    assert res_clean["ok"] is True, res_clean
    sr = res_clean["seamReport"]
    assert abs(sr["seamAt"] - 2.0) < 0.01
    assert 2.0 in sr["detectedSeams"]
    assert sr["seamJump"] is False
    assert sr["blankFlashDetected"] is False
    assert sr["doubleExposureClips"] == []
    assert any(c["id"] == "beat-1" for c in sr["exitingClips"])
    assert any(c["id"] == "beat-2" for c in sr["enteringClips"])
    assert "seamPixelDelta" in sr
    im_seam = _decode_data_url_image(res_clean["filmstripDataUrl"])
    assert im_seam.size == (804, 510)
    r, g, b = im_seam.getpixel((400, 248))
    assert r > 200 and g > 120 and b < 60

    gap_web = {
        "baseWidth": 1280,
        "baseHeight": 720,
        "html": (
            '<div data-clip-id="g1" data-track="text" data-start="0" data-end="1.9" data-enter="none" data-exit="none" '
            'style="position:absolute;left:120px;top:240px;font-size:64px;color:#fff;">Part 1</div>'
            '<div data-clip-id="g2" data-track="text" data-start="2.1" data-end="4" data-enter="none" data-exit="none" '
            'style="position:absolute;left:120px;top:240px;font-size:64px;color:#fff;">Part 2</div>'
        ),
        "css": "",
        "script": "",
    }
    res_gap = inspect_web_motion_frames(
        web=gap_web, width=1280, height=720, fps=30, duration=4.0, seam_at=2.0, include_image=False
    )
    assert res_gap["ok"] is True
    assert res_gap["seamReport"]["blankFlashDetected"] is True

    jump_web = {
        "baseWidth": 1280,
        "baseHeight": 720,
        "html": (
            '<div data-clip-id="jumper" data-track="motion" data-start="0" data-end="4" data-enter="none" '
            'style="position:absolute;left:120px;top:200px;width:120px;height:120px;background:#ef4444;"></div>'
        ),
        "css": "",
        "script": "const el = ctx.clip('jumper'); if (el) el.style.transform = ctx.t >= 2.0 ? 'translateX(220px)' : 'translateX(0px)';",
    }
    res_jump = inspect_web_motion_frames(
        web=jump_web, width=1280, height=720, fps=30, duration=4.0, seam_at=2.0, include_image=False
    )
    assert res_jump["ok"] is True
    assert res_jump["seamReport"]["seamJump"] is True

    de_web = {
        "baseWidth": 1280,
        "baseHeight": 720,
        "html": (
            '<div data-clip-id="t1" data-track="text" data-start="0" data-end="2.3" data-enter="none" data-exit="none" '
            'style="position:absolute;left:120px;top:200px;font-size:56px;color:#fff;">First Line</div>'
            '<div data-clip-id="t2" data-track="text" data-start="1.8" data-end="4.0" data-enter="none" data-exit="none" '
            'style="position:absolute;left:120px;top:200px;font-size:56px;color:#38bdf8;">Second Line</div>'
        ),
        "css": "",
        "script": "",
    }
    res_de = inspect_web_motion_frames(
        web=de_web, width=1280, height=720, fps=30, duration=4.0, seam_at=2.0, include_image=False
    )
    assert res_de["ok"] is True
    assert len(res_de["seamReport"]["doubleExposureClips"]) == 1
    assert res_de["seamReport"]["doubleExposureClips"][0]["pair"] == ["t1", "t2"]


def check_chrome_mobile_360px_legibility_16x9_and_9x16():
    _require_chrome()

    web_16 = {
        "baseWidth": 1920,
        "baseHeight": 1080,
        "html": (
            '<div data-clip-id="scaled-wrap" data-track="text" data-start="0" data-end="4" data-enter="none" '
            'style="position:absolute;left:140px;top:140px;transform:scale(0.5);transform-origin:0 0;">'
            '  <div style="font-size:40px;color:#fff;">Scaled 20px effective</div>'
            '</div>'
            '<div data-clip-id="overflow-box" data-track="text" data-start="0" data-end="4" data-enter="none" '
            'style="position:absolute;left:140px;top:260px;width:120px;white-space:nowrap;overflow:hidden;font-size:32px;color:#fff;">'
            '  This text intentionally overflows its fixed box width'
            '</div>'
            '<div data-clip-id="bleed-edge" data-track="text" data-start="0" data-end="4" data-enter="none" '
            'style="position:absolute;left:8px;top:10px;font-size:34px;color:#fff;">Edge Bleed</div>'
            '<div data-clip-id="held-a" data-track="text" data-start="0" data-end="4" data-enter="none" '
            'style="position:absolute;left:600px;top:500px;font-size:42px;color:#fff;">Held Overlap A</div>'
            '<div data-clip-id="held-b" data-track="text" data-start="0" data-end="4" data-enter="none" '
            'style="position:absolute;left:620px;top:510px;font-size:42px;color:#f59e0b;">Held Overlap B</div>'
            '<div data-clip-id="flyer" data-track="text" data-start="0" data-end="4" data-enter="none" '
            'style="position:absolute;left:1100px;top:500px;font-size:42px;color:#38bdf8;">Flying Line</div>'
            '<div data-clip-id="anchor" data-track="text" data-start="0" data-end="4" data-enter="none" '
            'style="position:absolute;left:1100px;top:700px;font-size:42px;color:#fff;">Anchor Line</div>'
        ),
        "css": "",
        "script": (
            "const f = ctx.clip('flyer');\n"
            "if (f) { const dy = Math.abs(ctx.t - 2.2) < 0.25 ? 200 : 0; f.style.transform = `translateY(${dy}px)`; }\n"
        ),
    }
    res_16 = inspect_web_motion_frames(
        web=web_16, width=1920, height=1080, fps=30, duration=4.0, mode="mobile", include_image=True
    )
    assert res_16["ok"] is True, res_16
    assert res_16["mode"] == "mobile"
    im_16 = _decode_data_url_image(res_16["filmstripDataUrl"])
    assert im_16.size == (1088, 224)
    leg = res_16["legibility"]
    assert leg["referencePhoneWidth"] == 360
    assert leg["minStageFontPx"] == pytest.approx(20.0, abs=0.5)
    assert leg["belowFloorCount"] >= 1
    assert leg["textOverflowCount"] >= 1
    assert leg["safeZoneBleedCount"] >= 1
    overflow = next(item for item in leg["overflowingClips"] if item["clipId"] == "overflow-box")
    assert overflow["selector"].startswith("#stage > ")
    assert overflow["box"]["x"] == pytest.approx(140, abs=1)
    assert overflow["box"]["w"] == pytest.approx(120, abs=1)
    assert any(p["pair"] == ["held-a", "held-b"] for p in leg["textOverlapPairs"])
    assert any(p["pair"] == ["anchor", "flyer"] for p in leg.get("transientOverlaps") or [])
    assert not any(p["pair"] == ["anchor", "flyer"] for p in leg["textOverlapPairs"])

    web_9 = {
        "baseWidth": 1080,
        "baseHeight": 1920,
        "html": (
            '<div data-clip-id="p-title" data-track="text" data-start="0" data-end="3" data-enter="none" '
            'style="position:absolute;left:90px;top:300px;font-size:72px;color:#fff;">Portrait Title</div>'
            '<svg data-clip-id="svg-lbl" data-track="motion" data-start="0" data-end="3" data-enter="none" '
            'viewBox="0 0 270 100" style="position:absolute;left:90px;top:600px;width:540px;height:200px;">'
            '  <text x="10" y="60" font-size="20" fill="#38bdf8">SVG Scaled 40px</text>'
            '</svg>'
        ),
        "css": "",
        "script": "",
    }
    res_9 = inspect_web_motion_frames(
        web=web_9, width=1080, height=1920, fps=30, duration=3.0, mode="mobile", include_image=True
    )
    assert res_9["ok"] is True, res_9
    im_9 = _decode_data_url_image(res_9["filmstripDataUrl"])
    assert im_9.size == (1088, 662)
    assert res_9["legibility"]["belowFloorCount"] == 0
    assert res_9["legibility"]["minStageFontPx"] == pytest.approx(40.0, abs=1.0)


def check_chrome_warm_inspect_session_reuse_and_cleanup():
    _require_chrome()

    web_v1 = {
        "baseWidth": 640,
        "baseHeight": 360,
        "html": '<div data-clip-id="hero" data-track="text" data-start="0" data-end="3" data-enter="none" style="position:absolute;left:60px;top:120px;font-size:48px;color:#fff;">V1</div>',
        "css": "",
        "script": "",
    }
    web_v2 = {
        **web_v1,
        "html": '<div data-clip-id="hero" data-track="text" data-start="0" data-end="3" data-enter="none" style="position:absolute;left:180px;top:120px;font-size:48px;color:#38bdf8;">V2</div>',
    }
    session = MotionInspectSession()
    try:
        r1 = inspect_web_motion_frames(
            web=web_v1, width=640, height=360, fps=30, duration=3.0, mode="overview", chrome_session=session
        )
        assert r1["ok"] is True
        assert session.boot_count == 1
        assert session.reuse_count == 0
        assert session.nav_count == 1

        r2 = inspect_web_motion_frames(
            web=web_v1, width=640, height=360, fps=30, duration=3.0, mode="range", count=4, chrome_session=session
        )
        assert r2["ok"] is True and len(r2["frames"]) == 4
        assert session.boot_count == 1
        assert session.reuse_count == 1
        assert session.nav_count == 1

        r3 = inspect_web_motion_frames(
            web=web_v2, width=640, height=360, fps=30, duration=3.0, mode="overview", chrome_session=session
        )
        assert r3["ok"] is True
        assert session.boot_count == 1
        assert session.reuse_count == 2
        assert session.nav_count == 2
        assert r3["frames"][0]["activeClips"][0]["box"]["x"] > r1["frames"][0]["activeClips"][0]["box"]["x"] + 100.0
        tmp_dir_ref = session._tmp_dir
    finally:
        session.close()

    assert session._chrome is None
    assert session._tmp_dir is None
    if tmp_dir_ref is not None:
        assert not tmp_dir_ref.exists()


def test_validate_frame_script_catches_reference_error_and_preserves_working_script():
    from opendirector.application.motion.motion_web_edit import (
        _validate_frame_script,
        execute_motion_edit as _execute_director_tool,
    )

    valid_script = (
        "const R = ctx.root, T = ctx.t;\n"
        "const segs = Array.from(R.querySelectorAll('.seg'));\n"
        "const A0 = 0.12, AS = 0.08;\n"
        "for (let i = 0; i < segs.length; i++) {\n"
        "  const len = segs[i].getTotalLength();\n"
        "  segs[i].style.strokeDashoffset = (len * (1 - ctx.clamp((T - (A0 + i * AS)) / 0.3, 0, 1))).toFixed(1);\n"
        "}\n"
    )
    assert _validate_frame_script(valid_script) is None

    broken_script = valid_script.replace("const A0 = 0.12, AS = 0.08;\n", "const AT = [0.12, 0.24];\n")
    err = _validate_frame_script(broken_script)
    assert err is not None and "ReferenceError" in err and "A0" in err and "AS" in err

    dead_branch_script = "if (ctx.t > 999) { const fn = () => LATE_UNDEF_VAR; fn(); }"
    err_dead = _validate_frame_script(dead_branch_script)
    assert err_dead is not None and "ReferenceError" in err_dead and "LATE_UNDEF_VAR" in err_dead

    tricky_valid = (
        "const obj = { a: 1, c: 2 };\n"
        "const { a: aliasA, c, d = 3 } = obj;\n"
        "const bag = { aliasA, c, d, t: typeof unknownGlobalFlag };\n"
        "outer: for (const [k, v] of Object.entries(bag)) { if (k === 'x') break outer; }\n"
        "function f1() { return f2(); }\n"
        "function f2() { return aliasA + c; }\n"
        "try { f1(); } catch (err) { const msg = err.message; console.warn(msg); }\n"
    )
    assert _validate_frame_script(tricky_valid) is None

    working_web = {"html": '<div data-clip-id="m" data-track="motion"></div>', "css": "", "script": valid_script}
    res, next_web, next_dur, mutated, _summary = _execute_director_tool(
        "patch_script",
        {"find": "const A0 = 0.12, AS = 0.08;", "replace": "const AT = [0.12, 0.24];"},
        working_web=working_web,
        working_duration=10.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert res["ok"] is False
    assert "ReferenceError" in res["error"] and "A0" in res["error"]
    assert mutated is False
    assert next_web["script"] == valid_script
    assert next_dur == 10.0


def test_final_unverified_script_runtime_error_rolls_back_to_last_clean_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    clean_script = "const el = ctx.clip('m'); if (el) el.style.opacity = '1';"
    bad_dom_script = "const el = ctx.clip('m'); if (el) el.style.opacity = '0.5';"

    probe_calls: list[dict[str, Any]] = []

    def _fake_inspect(**kwargs):
        probe_calls.append(kwargs)
        sc = str((kwargs.get("web") or {}).get("script") or "")
        if "0.5" in sc:
            return {
                "ok": True,
                "mode": "overview",
                "inputHash": "badrev",
                "width": 1920,
                "height": 1080,
                "fps": 30,
                "duration": 8.0,
                "frames": [{"time": 4.0, "frame": 120, "activeClips": [], "runtimeErrors": ["TypeError: null target"], "mediaWarnings": []}],
                "runtimeErrors": ["TypeError: null target"],
            }
        return {
            "ok": True,
            "mode": "overview",
            "inputHash": "cleanrev",
            "width": 1920,
            "height": 1080,
            "fps": 30,
            "duration": 8.0,
            "frames": [{"time": 1.0, "frame": 30, "activeClips": [], "runtimeErrors": [], "mediaWarnings": []}],
            "runtimeErrors": [],
        }

    monkeypatch.setattr(agent_mod, "inspect_web_motion_frames", _fake_inspect)
    configs = ModelConfigs(tmp_path)
    cfg = configs.save("agent", "https://api.openai.com/v1", "gpt-5.6", "sk-oai", input_modalities=["text"])

    class _VerifyThenBreakChat:
        def __init__(self) -> None:
            self.step = 0

        async def stream(self, _cfg: dict[str, Any], _payload: dict[str, Any]):
            self.step += 1
            if self.step == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {"id": "c1", "type": "function", "function": {"name": "inspect_frames", "arguments": "{}"}}
                        ],
                    },
                }
            elif self.step == 2:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "c2",
                                "type": "function",
                                "function": {"name": "patch_script", "arguments": json.dumps({"script": bad_dom_script})},
                            }
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "Done."}
                yield {"type": "assistant_message", "message": {"role": "assistant", "content": "Done."}}

    mg = MotionGeneration(configs, _VerifyThenBreakChat())  # type: ignore[arg-type]

    async def _collect():
        return [
            ev
            async for ev in stream_motion_director_chat(
                mg,
                messages=[{"role": "user", "content": "Tweak opacity"}],
                model_id=cfg["id"],
                duration=8.0,
                current_web={"html": '<div data-clip-id="m" data-track="motion"></div>', "css": "", "script": clean_script},
            )
        ]

    events = asyncio.run(_collect())
    web_updates = [ev for ev in events if ev.get("type") == "web_update"]
    assert len(web_updates) == 2
    assert web_updates[0]["web"]["script"] == bad_dom_script
    assert web_updates[-1]["web"]["script"] == clean_script
    deltas = "".join(ev.get("text") or "" for ev in events if ev.get("type") == "delta")
    assert "回滚" in deltas or "rolled back" in deltas
    assert len(probe_calls) == 2
