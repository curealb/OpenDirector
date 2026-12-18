from __future__ import annotations

import asyncio
import json
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.cpu
from pydantic import ValidationError

from opendirector.application.motion.motion_director_agent import (
    _build_director_system_prompt,
    _parse_tool_args_lenient,
    stream_motion_director_chat,
)
from opendirector.application.motion.motion_web_edit import (
    _extract_clip_html,
    _lint_motion_composition,
    _parse_web_clips_summary,
    execute_motion_edit as _execute_director_tool,
)
from opendirector.application.motion.motion_generation import MotionGeneration
from opendirector.application.motion.motion_skills import discover_motion_skills, read_motion_skill
from opendirector.application.motion.motion_web_render import (
    _ChromePipeSession,
    build_web_motion_render_html,
    find_chrome_binary,
    find_ffmpeg_binary,
    inspect_web_motion_frames,
    render_web_motion_mp4_sync,
)
from opendirector.domain.creation.editors import MotionWebClipOverride
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.chat_completions import ChatCompletions, chat_payload


def test_wave2_single_source_runtime_and_packaging():
    repo = Path(__file__).resolve().parents[3]
    css_path = repo / "packages/core/src/opendirector/application/motion/motion_runtime/motion-runtime-base.css"
    js_path = repo / "packages/core/src/opendirector/application/motion/motion_runtime/motion-runtime-core.js"
    assert css_path.is_file()
    assert js_path.is_file()

    setup_py = (repo / "setup.py").read_text(encoding="utf-8")
    assert "application/motion/motion_runtime/*" in setup_py
    build_py = (repo / "build_backend.py").read_text(encoding="utf-8")
    assert "motion-skills" in build_py

    html = build_web_motion_render_html(
        web={"baseWidth": 1920, "baseHeight": 1080, "theme": {}, "html": '<div data-clip-id="c1">hi</div>', "css": ""},
        duration=4.0,
        fps=30,
        media_bindings=[],
        locale="en-US",
    )
    assert '<html lang="en-US" data-export-mode="true">' in html
    assert "window.__OD_BOOT__ =" in html
    assert "measureEdgeResize" in html
    assert "syncCssKeyframeAnimations" in html

    ov = MotionWebClipOverride(sourceOffset=1.75, fontFamily="Fusion Pixel")
    assert ov.sourceOffset == 1.75
    with pytest.raises(ValidationError):
        MotionWebClipOverride(fontFamily='Arial"; background: red;')


def test_wave2_structural_html_editor_ignores_comments_and_handles_real_css_zindex():
    html = (
        '<!-- <div data-clip-id="hero">commented fake <div></div> -->\n'
        '<div id="bg-card" class="card-layer" data-clip-id="bg" data-start="0">BG</div>\n'
        '<div id="hero-card" class="hero-layer" data-clip-id="hero" data-start="0">'
        '<!-- <div>unclosed comment div -->'
        '<span data-clip-id="hero-child">Child</span>'
        '</div>'
    )
    css = (
        ".card-layer { position: absolute; z-index: 40; }\n"
        ".hero-layer { position: absolute; z-index: 12; }\n"
        "/* clip:hero-child:start */\n.hc { color: red; }\n/* clip:hero-child:end */"
    )
    web = {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "theme": {"background": "#0B1120", "accentColor": "#D6A85A", "textColor": "#F2F5FA"},
        "html": html,
        "css": css,
        "script": "",
        "overrides": {"hero-child": {"dx": 10}},
    }

    extracted = _extract_clip_html(html, "hero")
    assert extracted is not None
    assert "hero-card" in extracted
    assert "hero-child" in extracted
    assert "commented fake" not in extracted

    clips = {c["id"]: c for c in _parse_web_clips_summary(web, 6.0)}
    assert clips["bg"]["zIndex"] == 40
    assert clips["hero"]["zIndex"] == 12

    res_z, web_z, _, mutated, _ = _execute_director_tool(
        "reorder_clip",
        {"id": "hero", "position": "front"},
        working_web=web,
        working_duration=6.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert mutated and res_z["ok"] is True
    assert res_z["zIndex"] == 41

    res_up, web_up, _, mutated_up, _ = _execute_director_tool(
        "upsert_clip_html",
        {
            "id": "hero",
            "html": '<!-- updated hero -->\n<div data-clip-id="wrong-id" class="hero-layer">Updated</div>',
        },
        working_web=web_z,
        working_duration=6.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert mutated_up and res_up["ok"] is True and res_up["mode"] == "replaced"
    assert web_up["html"].count('data-clip-id="hero"') == 2
    assert "wrong-id" not in web_up["html"]

    res_rm, web_rm, _, mutated_rm, _ = _execute_director_tool(
        "remove_clips",
        {"ids": ["hero"]},
        working_web=web,
        working_duration=6.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert mutated_rm and res_rm["ok"] is True
    assert "hero-card" not in web_rm["html"]
    assert "hero-child" not in (web_rm.get("overrides") or {})
    assert "clip:hero-child:start" not in web_rm["css"]


def test_wave3_prompt_budget_recipes_lint_and_lenient_json():
    catalog = discover_motion_skills()
    md = next((s for s in catalog if s["name"] == "motion-director"), None)
    assert md is not None
    files = set(md.get("files") or [])
    assert files == {
        "references/visual-craft-and-choreography.md",
        "references/visual-recipes.md",
        "references/web-motion-cookbook.md",
        "references/cli-workflow.md",
    }
    recipe_doc = read_motion_skill("motion-director", "references/visual-recipes.md")
    assert recipe_doc["ok"] is True
    assert "ctx.clipT" in recipe_doc["content"]
    craft_doc = read_motion_skill("motion-director", "references/visual-craft-and-choreography.md")
    assert craft_doc["ok"] is True
    assert "overlap" in craft_doc["content"].lower()

    for lang in ("zh-CN", "en-US"):
        prompt = _build_director_system_prompt(
            catalog,
            [],
            lang,
            width=1080,
            height=1920,
            has_image_gen=True,
        )
        assert len(prompt) < 7500, f"System prompt ({lang}) should stay lean (<7500): {len(prompt)} chars"
        assert "1080x1920" in prompt
        assert "IS configured" in prompt
        assert "ANTI-PPT" not in prompt

    from opendirector.application.motion.motion_web_edit import _validate_frame_script
    assert _validate_frame_script("(ctx) => { const t = ctx.t; }") is not None
    assert _validate_frame_script("ctx => { ctx.clip('a'); }") is not None
    assert _validate_frame_script("function(ctx) { ctx.clip('a'); }") is not None
    assert _validate_frame_script("function render(ctx) { ctx.clip('a'); }") is not None
    assert _validate_frame_script("const eo = (p) => 1 - Math.pow(1 - p, 4); const t = ctx.t;") is None
    assert _validate_frame_script("((ctx) => { const t = ctx.t; })(ctx);") is None
    assert _validate_frame_script("function run(c) { return c.t; } const x = run(ctx);") is None

    bad_web = {
        "html": '<div data-clip-id="a">中文标题</div><div data-clip-id="a"><img src="https://cdn.example.com/a.png" /></div>',
        "css": ".t { font-style: italic; }",
        "script": "ctx.clip('a').style.translate = '10px 0';",
    }
    lints = _lint_motion_composition(bad_web, 6.0)
    joined = "\n".join(lints)
    assert "Duplicate data-clip-id" in joined
    assert "External http(s) URL" in joined
    assert "style.translate/scale/rotate" in joined
    assert "font-style: italic" in joined

    pacing_web = {
        "baseWidth": 1920,
        "baseHeight": 1080,
        "html": (
            '<div data-clip-id="cap-1" data-track="text" data-name="章节一" data-start="0.7" data-end="1.4" data-enter="slide-up" data-enter-dur="0.5">第一章标题</div>'
            '<div data-clip-id="cap-2" data-track="text" data-name="章节二" data-start="1.2" data-end="3.0" data-enter="slide-up">第二章标题</div>'
            '<div data-clip-id="box-1" data-track="motion" data-name="区块一" data-start="0.8" data-end="3.0" data-enter="slide-up"></div>'
            '<div data-clip-id="box-2" data-track="motion" data-name="区块二" data-start="3.5" data-end="5.0" data-enter="slide-up"></div>'
            '<div data-clip-id="end-1" data-track="motion" data-name="尾标" data-start="11.5" data-end="14.0" data-enter="slide-up"></div>'
        ),
        "css": "",
        "script": "",
    }
    craft_joined = "\n".join(_lint_motion_composition(pacing_web, 14.0))
    assert "Opening frame may look empty" in craft_joined
    assert "Short settled text hold" in craft_joined
    assert "Sequential text overlap" in craft_joined
    assert "Static dead stretch" in craft_joined
    assert "Uniform entrance detected" in craft_joined

    repaired = _parse_tool_args_lenient('{"html": "<div>\nhello</div>", "css": ".a{}",}')
    assert repaired["html"] == "<div>\nhello</div>"
    assert repaired["css"] == ".a{}"


def test_wave3_proxied_deepseek_thinking_off_and_sse_keepalive():
    proxied = {"modelId": "deepseek-v3.2", "url": "https://proxy.example.com/v1"}
    pl_off = chat_payload(proxied, [{"role": "user", "content": "hi"}], "off")
    assert pl_off.get("thinking") == {"type": "disabled"}

    async def _handler(_request: httpx.Request) -> httpx.Response:
        sse = (
            "data: :keepalive\n\n"
            "data: OPENROUTER PROCESSING\n\n"
            'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    async def _run():
        client = ChatCompletions(transport=httpx.MockTransport(_handler))
        cfg = {"url": "https://proxy.example.com/v1", "modelId": "test-model", "apiKey": "k"}
        chunks = []
        async for ev in client.stream(cfg, {"model": "test-model", "messages": [{"role": "user", "content": "hi"}], "stream": True}):
            if ev.get("type") == "delta":
                chunks.append(ev["text"])
        return "".join(chunks)

    assert asyncio.run(_run()) == "ok"


def test_wave3_parallel_io_tools_and_context_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    configs = ModelConfigs(tmp_path)
    agent = configs.save("agent", "https://api.example.com/v1", "gpt-5", "sk-test")

    captured_payloads: list[dict[str, Any]] = []
    step = {"n": 0}

    class _FakeChat:
        async def stream(self, _cfg: dict[str, Any], payload: dict[str, Any]):
            captured_payloads.append(json.loads(json.dumps(payload)))
            step["n"] += 1
            if step["n"] == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {"id": "ws-1", "type": "function", "function": {"name": "web_search", "arguments": '{"query":"q1"}'}},
                            {"id": "ws-2", "type": "function", "function": {"name": "web_search", "arguments": '{"query":"q2"}'}},
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "done"}
                yield {"type": "assistant_message", "message": {"role": "assistant", "content": "done"}}

    async def _slow_search(query: str, **_kwargs):
        await asyncio.sleep(0.18)
        return {"ok": True, "provider": "mock", "results": [{"title": query}]}

    monkeypatch.setattr("opendirector.application.motion.motion_director_agent.run_web_search", _slow_search)

    mg = MotionGeneration(configs, _FakeChat())  # type: ignore[arg-type]
    web = {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "theme": {"background": "#0B1120", "accentColor": "#D6A85A", "textColor": "#F2F5FA"},
        "html": '<h1 data-clip-id="headline" data-track="text" data-editable="text" data-start="0">Hello</h1>',
        "css": "",
        "script": "",
        "overrides": {},
    }

    async def _run():
        t0 = time.monotonic()
        events = []
        async for ev in stream_motion_director_chat(
            mg,
            messages=[
                {"role": "user", "content": "Brief text already sent earlier"},
                {"role": "assistant", "content": "ok"},
                {"role": "user", "content": "follow-up check"},
            ],
            model_id=agent["id"],
            current_web=web,
            script_error="ReferenceError: foo is not defined",
            texts=[{"title": "Brief", "content": "Brief text already sent earlier"}],
        ):
            events.append(ev)
        return events, time.monotonic() - t0

    events, elapsed = asyncio.run(_run())
    assert any(e.get("type") == "done" and e.get("toolCount") == 2 for e in events)
    assert elapsed < 0.34, f"Expected parallel execution (<0.34s), got {elapsed:.3f}s"

    last_user_msg = captured_payloads[0]["messages"][-1]["content"]
    assert "Current Clips Digest" in last_user_msg
    assert "headline (text" in last_user_msg
    assert "LIVE STAGE SCRIPT ERROR: ReferenceError: foo is not defined" in last_user_msg
    assert "Connected Prompt / Script Text nodes" not in last_user_msg


def test_wave2_wave3_real_headless_chrome(tmp_path: Path):
    try:
        chrome_bin = find_chrome_binary()
        ffmpeg_bin = find_ffmpeg_binary()
    except Exception:
        pytest.skip("Local Chrome or FFmpeg not available")

    web = {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "theme": {"background": "#0B1120", "accentColor": "#D6A85A", "textColor": "#F2F5FA"},
        "html": (
            '<div id="c-inline" data-clip-id="c-inline" data-start="0" '
            'style="position:absolute;left:100px;top:100px;width:240px;height:80px;color:#FF0000;background-image:linear-gradient(90deg,#111,#444);">Inline</div>\n'
            '<div id="cut-a" data-clip-id="cut-a" data-start="0" data-end="2" data-enter="none" data-exit="none" '
            'style="position:absolute;left:100px;top:240px;width:200px;height:60px;">Cut A</div>\n'
            '<div id="cut-b" data-clip-id="cut-b" data-start="2" data-end="4" data-enter="none" data-exit="none" '
            'style="position:absolute;left:100px;top:240px;width:200px;height:60px;">Cut B</div>\n'
            '<div id="c-shim" data-clip-id="c-shim" data-start="0" data-loop="shimmer" '
            'style="position:absolute;left:400px;top:100px;width:200px;height:60px;background:#334155;">Shimmer</div>\n'
            '<div id="c-kf" data-clip-id="c-kf" data-start="0" class="kf-mover">KF</div>\n'
            '<div id="c-bottom" data-clip-id="c-bottom" data-start="0" '
            'style="position:absolute;left:100px;bottom:80px;width:300px;height:120px;background:#1e293b;">Bottom</div>\n'
            '<div id="c-center" data-clip-id="c-center" data-start="0" '
            'style="position:absolute;left:50%;top:400px;transform:translateX(-50%);width:400px;height:100px;background:#1e293b;">Center</div>\n'
            '<div id="c-split" data-clip-id="c-split" data-start="2" data-enter="none" '
            'style="position:absolute;left:600px;top:600px;width:200px;height:60px;">Split</div>\n'
        ),
        "css": (
            "@keyframes slideX { from { transform: translateX(0px); } to { transform: translateX(400px); } }\n"
            ".kf-mover { position: absolute; left: 100px; top: 500px; width: 120px; height: 60px; background: #38bdf8; animation: slideX 2s linear both; }\n"
        ),
        "script": (
            "const sp = ctx.clip('c-split');\n"
            "if (sp) sp.setAttribute('data-seen-clipt', ctx.clipT('c-split').toFixed(2));\n"
        ),
        "overrides": {
            "c-split": {"sourceOffset": 2.0},
        },
    }
    html = build_web_motion_render_html(web=web, duration=4.0, fps=30, media_bindings=[])
    html_file = tmp_path / "runtime_check.html"
    html_file.write_text(html, encoding="utf-8")

    chrome = _ChromePipeSession(chrome_bin, 1920, 1080)
    try:
        chrome.start()
        chrome.send("Page.navigate", {"url": html_file.as_uri()}, chrome.session_id)
        for _ in range(80):
            r = chrome.send(
                "Runtime.evaluate",
                {"expression": "Boolean(window.__OD_MOTION__ && window.__OD_MOTION__.measureEdgeResize)", "returnByValue": True},
                chrome.session_id,
            )
            if r.get("result", {}).get("value") is True:
                break
            time.sleep(0.05)

        check_js = """
        (async () => {
          const M = window.__OD_MOTION__;
          await M.seekAndReady(2.0);
          const inlineEl = document.getElementById('c-inline');
          const baseColor = getComputedStyle(inlineEl).color;
          const baseBgImg = getComputedStyle(inlineEl).backgroundImage;

          M.setOverrides({ 'c-inline': { bgColor: '#22C55E' }, 'c-split': { sourceOffset: 2.0 } });
          const ovBgImg = getComputedStyle(inlineEl).backgroundImage;
          const ovBgColor = getComputedStyle(inlineEl).backgroundColor;
          M.setOverrides({ 'c-split': { sourceOffset: 2.0 } });
          const restoredBgImg = getComputedStyle(inlineEl).backgroundImage;
          const restoredColor = getComputedStyle(inlineEl).color;

          await M.seekAndReady(2.0);
          const cutAVis = getComputedStyle(document.getElementById('cut-a')).visibility;
          const cutBVis = getComputedStyle(document.getElementById('cut-b')).visibility;

          const shimFilter = getComputedStyle(document.getElementById('c-shim')).filter;

          await M.seekAndReady(1.0);
          const kfRect1 = document.getElementById('c-kf').getBoundingClientRect().left;
          await new Promise(r => setTimeout(r, 120));
          await M.seekAndReady(1.0);
          const kfRect2 = document.getElementById('c-kf').getBoundingClientRect().left;

          const bAnchor = M.getOppositeEdgePoint('c-bottom', 'n');
          const bFix = M.measureEdgeResize('c-bottom', { edge: 'n', nextH: 220, origDx: 0, origDy: 0, anchorX: bAnchor.x, anchorY: bAnchor.y });
          M.setOverrides({ 'c-bottom': { height: 220, dx: bFix.dx, dy: bFix.dy }, 'c-split': { sourceOffset: 2.0 } });
          const bAnchorAfter = M.getOppositeEdgePoint('c-bottom', 'n');

          const cAnchor = M.getOppositeEdgePoint('c-center', 'e');
          const cFix = M.measureEdgeResize('c-center', { edge: 'e', nextW: 560, origDx: 0, origDy: 0, anchorX: cAnchor.x, anchorY: cAnchor.y });
          M.setOverrides({ 'c-center': { width: 560, dx: cFix.dx, dy: cFix.dy }, 'c-split': { sourceOffset: 2.0 } });
          const cAnchorAfter = M.getOppositeEdgePoint('c-center', 'e');

          await M.seekAndReady(2.5);
          const seenClipT = document.getElementById('c-split').getAttribute('data-seen-clipt');

          return {
            baseColor, baseBgImg, ovBgImg, ovBgColor, restoredBgImg, restoredColor,
            cutAVis, cutBVis, shimFilter,
            kfRect1, kfRect2,
            bDriftY: Math.abs(bAnchorAfter.y - bAnchor.y),
            cDriftX: Math.abs(cAnchorAfter.x - cAnchor.x),
            seenClipT,
          };
        })()
        """
        res = chrome.send("Runtime.evaluate", {"expression": check_js, "awaitPromise": True, "returnByValue": True}, chrome.session_id)
        val = res["result"]["value"]
        assert val["baseColor"] == "rgb(255, 0, 0)"
        assert "linear-gradient" in val["baseBgImg"]
        assert val["ovBgImg"] == "none"
        assert val["ovBgColor"] == "rgb(34, 197, 94)"
        assert "linear-gradient" in val["restoredBgImg"]
        assert val["restoredColor"] == "rgb(255, 0, 0)"
        assert val["cutAVis"] == "hidden" and val["cutBVis"] == "visible"
        assert "brightness" in val["shimFilter"]
        assert abs(val["kfRect1"] - val["kfRect2"]) < 0.5
        assert abs((val["kfRect1"] - 100.0) - 200.0) < 2.0
        assert val["bDriftY"] < 1.0, f"Bottom-anchored resize drifted by {val['bDriftY']}px"
        assert val["cDriftX"] < 1.0, f"Centered resize drifted by {val['cDriftX']}px"
        assert val["seenClipT"] == "2.50"
    finally:
        chrome.close()

    t_insp0 = time.monotonic()
    insp = inspect_web_motion_frames(
        web=web,
        width=1920,
        height=1080,
        fps=30,
        duration=4.0,
        clip_id="c-kf",
        times=[0.5, 1.0, 1.5],
        include_image=True,
    )
    insp_elapsed = time.monotonic() - t_insp0
    assert insp["ok"] is True
    assert len(insp["frames"]) == 3
    assert str(insp.get("filmstripDataUrl") or "").startswith("data:image/jpeg;base64,")
    assert insp["frames"][2]["clip"]["box"]["x"] > insp["frames"][0]["clip"]["box"]["x"] + 150.0
    print(f"[BENCH] single-pass inspect_frames (3 frames + filmstrip): {insp_elapsed:.2f}s")

    t_exp0 = time.monotonic()
    mp4_bytes = asyncio.run(
        render_web_motion_mp4_sync(
            web=web,
            width=1920,
            height=1080,
            fps=30,
            duration=2.0,
        )
    )
    exp_elapsed = time.monotonic() - t_exp0
    assert len(mp4_bytes) > 8000
    out_mp4 = tmp_path / "bench_1080p.mp4"
    out_mp4.write_bytes(mp4_bytes)
    ffprobe = str(Path(ffmpeg_bin).with_name("ffprobe"))
    probe = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,nb_frames", "-of", "json", str(out_mp4)],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(probe.stdout)["streams"][0]
    assert int(info["width"]) == 1920 and int(info["height"]) == 1080
    assert int(info["nb_frames"]) == 60
    print(f"[BENCH] 1080p 60f lossless PNG+pipe export: {exp_elapsed:.2f}s ({exp_elapsed / 60 * 1000:.1f} ms/frame)")


def test_motion_offline_three_bundle_and_web_root_resolution(tmp_path: Path, monkeypatch):
    from opendirector.application.motion import motion_web_render as mwr

    fake_web_root = tmp_path / "bundled_web"
    fake_three = fake_web_root / "assets" / "motion-templates" / "three.min.js"
    fake_three.parent.mkdir(parents=True)
    fake_three.write_text("var THREE={REVISION:'test'};", encoding="utf-8")
    monkeypatch.setattr(mwr, "web_root", lambda: fake_web_root)
    assert mwr.resolve_bundled_static_file("assets/motion-templates/three.min.js") == fake_three

    empty_web_root = tmp_path / "empty_web"
    monkeypatch.setattr(mwr, "web_root", lambda: empty_web_root)
    monkeypatch.setattr(mwr, "_COLD_THREE_PATH", None)
    real_dist_three = (mwr.SOURCE_ROOT / "dist" / "assets" / "motion-templates" / "three.min.js") if mwr.SOURCE_ROOT else None
    if real_dist_three and real_dist_three.is_file():
        resolved = mwr.resolve_bundled_static_file("assets/motion-templates/three.min.js")
        assert resolved == real_dist_three
        head = resolved.read_text(encoding="utf-8", errors="ignore")[:240]
        assert "var THREE=" in head and "WebGLRenderer" in resolved.read_text(encoding="utf-8", errors="ignore")

    three_web = {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "theme": {"background": "#0B1120", "accentColor": "#4C7DF5", "textColor": "#FFFFFF"},
        "html": '<canvas id="scene" data-clip-id="c3d" data-track="motion" data-start="0"></canvas>',
        "css": "",
        "script": "const scene = new THREE.Scene();",
        "overrides": {},
    }
    rendered_html = mwr.build_web_motion_render_html(
        web=three_web,
        duration=4.0,
        fps=30,
        media_bindings=[],
        base_url=None,
    )
    assert 'src="file://' in rendered_html
    assert 'three.min.js"></script>' in rendered_html
    assert 'src="/assets/motion-templates/' not in rendered_html


def test_measure_rects_rotated_clips_and_child_obb_chrome(tmp_path: Path):
    try:
        chrome_bin = find_chrome_binary()
    except Exception:
        pytest.skip("Local Chrome not available")
    web = {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "theme": {"background": "#F2EDE3", "accentColor": "#C9432A", "textColor": "#16202B"},
        "html": (
            '<div id="c-rot" data-clip-id="c-rot" data-start="0" data-enter="none" '
            'style="position:absolute;left:220px;top:160px;width:420px;height:120px;background:#16202B;color:#fff;'
            'transform-origin:0% 45%;transform:rotate(-11deg);">Tilted Card</div>\n'
            '<div id="c-stack" data-clip-id="c-stack" data-start="0" data-enter="none" class="yp-block">'
            '  <span class="ylp" style="--dx:222px;--dy:-144px">2026</span>'
            '  <span class="ylp" style="--dx:148px;--dy:-96px">2026</span>'
            '  <span class="ylp" style="--dx:74px;--dy:-48px">2026</span>'
            '  <span class="ylp" style="--dx:0px;--dy:0px">2026</span>'
            '</div>\n'
            '<div id="c-flow" data-clip-id="c-flow" data-start="0" data-enter="none" '
            'style="position:absolute;left:200px;top:820px;width:900px;">'
            '  <span style="font-size:42px;">Inside Wrapper</span>'
            '</div>\n'
            '<div id="c-centered" data-clip-id="c-centered" data-start="0" data-enter="none" '
            'style="position:absolute;left:960px;top:540px;width:400px;height:100px;background:#334155;'
            'transform:translate(-50%,-50%);">Centered</div>\n'
        ),
        "css": (
            ".yp-block { position:absolute; left:160px; top:452px; width:1220px; height:460px; }\n"
            ".yp-block .ylp { position:absolute; left:var(--dx); top:var(--dy); margin:0; padding:0;"
            " font-size:370px; font-weight:900; line-height:0.86; white-space:nowrap;"
            " transform-origin:0% 45%; transform:rotate(-11deg); }\n"
        ),
        "script": "",
        "overrides": {},
    }
    html = build_web_motion_render_html(web=web, duration=4.0, fps=30, media_bindings=[])
    html_file = tmp_path / "rotated_obb_check.html"
    html_file.write_text(html, encoding="utf-8")

    chrome = _ChromePipeSession(chrome_bin, 1920, 1080)
    try:
        chrome.start()
        chrome.send("Page.navigate", {"url": html_file.as_uri()}, chrome.session_id)
        for _ in range(80):
            r = chrome.send(
                "Runtime.evaluate",
                {"expression": "Boolean(window.__OD_MOTION__ && window.__OD_MOTION__.measureRects)", "returnByValue": True},
                chrome.session_id,
            )
            if r.get("result", {}).get("value") is True:
                break
            time.sleep(0.05)

        check_js = """
        (async () => {
          const M = window.__OD_MOTION__;
          await M.seekAndReady(1.0);
          const before = M.measureRects().rects;

          const rotRect = before['c-rot'];
          const rotAnchor = M.getOppositeEdgePoint('c-rot', 'e');
          const rotResize = M.measureEdgeResize('c-rot', {
            edge: 'e', nextW: 540, origDx: 0, origDy: 0, anchorX: rotAnchor.x, anchorY: rotAnchor.y,
          });
          M.setOverrides({ 'c-rot': { width: 540, dx: rotResize.dx, dy: rotResize.dy } });
          const rotAnchorAfter = M.getOppositeEdgePoint('c-rot', 'e');

          M.setOverrides({ 'c-rot': { rotation: 11 } });
          const rotLevel = M.measureRects().rects['c-rot'];

          M.setOverrides({});
          const stackBefore = M.measureRects().rects['c-stack'];
          const stackCx0 = stackBefore.x + stackBefore.w * 0.5;
          const stackCy0 = stackBefore.y + stackBefore.h * 0.5;

          const rx = stackCx0 - stackBefore.pivotX;
          const ry = stackCy0 - stackBefore.pivotY;
          const dRad = (11 * Math.PI) / 180;
          const rotDx = Math.round(rx - (rx * Math.cos(dRad) - ry * Math.sin(dRad)));
          const rotDy = Math.round(ry - (rx * Math.sin(dRad) + ry * Math.cos(dRad)));
          M.setOverrides({ 'c-stack': { rotation: 11, dx: rotDx, dy: rotDy } });
          const stackRotated = M.measureRects().rects['c-stack'];
          const stackRotDrift = Math.hypot(
            (stackRotated.x + stackRotated.w * 0.5) - stackCx0,
            (stackRotated.y + stackRotated.h * 0.5) - stackCy0,
          );

          M.setOverrides({});
          const rad0 = (stackBefore.rotation * Math.PI) / 180;
          const offX = -stackBefore.w * 0.5 * Math.cos(rad0) + stackBefore.h * 0.5 * Math.sin(rad0);
          const offY = -stackBefore.w * 0.5 * Math.sin(rad0) - stackBefore.h * 0.5 * Math.cos(rad0);
          const nwBefore = { x: stackCx0 + offX, y: stackCy0 + offY };
          const k = 1.3;
          const scDx = Math.round((nwBefore.x - stackBefore.pivotX) * (1 - k));
          const scDy = Math.round((nwBefore.y - stackBefore.pivotY) * (1 - k));
          M.setOverrides({ 'c-stack': { scale: k, dx: scDx, dy: scDy } });
          const stackScaled = M.measureRects().rects['c-stack'];
          const scCx = stackScaled.x + stackScaled.w * 0.5;
          const scCy = stackScaled.y + stackScaled.h * 0.5;
          const scRad = (stackScaled.rotation * Math.PI) / 180;
          const nwAfter = {
            x: scCx - stackScaled.w * 0.5 * Math.cos(scRad) + stackScaled.h * 0.5 * Math.sin(scRad),
            y: scCy - stackScaled.w * 0.5 * Math.sin(scRad) - stackScaled.h * 0.5 * Math.cos(scRad),
          };
          const stackScaleCornerDrift = Math.hypot(nwAfter.x - nwBefore.x, nwAfter.y - nwBefore.y);

          M.setOverrides({});
          const cenBefore = M.measureRects().rects['c-centered'];
          const cenAnchor = { x: cenBefore.x, y: cenBefore.y };
          const cenK = 1.4;
          const cenDx = Math.round((cenAnchor.x - cenBefore.pivotX) * (1 - cenK));
          const cenDy = Math.round((cenAnchor.y - cenBefore.pivotY) * (1 - cenK));
          M.setOverrides({ 'c-centered': { scale: cenK, dx: cenDx, dy: cenDy } });
          const cenAfter = M.measureRects().rects['c-centered'];
          const cenCornerDrift = Math.hypot(cenAfter.x - cenAnchor.x, cenAfter.y - cenAnchor.y);

          return {
            rotRect,
            rotEdgeDrift: Math.hypot(rotAnchorAfter.x - rotAnchor.x, rotAnchorAfter.y - rotAnchor.y),
            rotLevelAngle: rotLevel.rotation,
            stackBefore,
            stackRotatedAngle: stackRotated.rotation,
            stackRotDrift,
            stackScaleCornerDrift,
            flowRect: before['c-flow'],
            cenCornerDrift,
          };
        })()
        """
        res = chrome.send(
            "Runtime.evaluate",
            {"expression": check_js, "awaitPromise": True, "returnByValue": True},
            chrome.session_id,
        )
        val = res["result"]["value"]
        assert abs(val["rotRect"]["rotation"] - (-11.0)) < 0.2
        assert abs(val["rotRect"]["w"] - 420.0) < 1.0
        assert abs(val["rotRect"]["h"] - 120.0) < 1.0
        assert val["rotEdgeDrift"] < 1.0, f"Rotated edge resize drifted {val['rotEdgeDrift']}px"
        assert abs(val["rotLevelAngle"]) < 0.2

        assert abs(val["stackBefore"]["rotation"] - (-11.0)) < 0.2
        assert val["stackBefore"]["y"] < 300.0, f"Stack OBB missed upper rotated layers: {val['stackBefore']}"
        assert val["stackBefore"]["y"] + val["stackBefore"]["h"] < 760.0
        assert abs(val["stackRotatedAngle"]) < 0.2
        assert val["stackRotDrift"] < 2.0, f"Stack pivot-compensated rotation drifted {val['stackRotDrift']}px"
        assert val["stackScaleCornerDrift"] < 2.0, f"Stack pivot-compensated scale drifted {val['stackScaleCornerDrift']}px"

        assert abs(val["flowRect"]["w"] - 900.0) < 1.0
        assert abs(val["flowRect"]["rotation"]) < 0.2

        assert val["cenCornerDrift"] < 2.0, f"Centered translate(-50%,-50%) corner scale drifted {val['cenCornerDrift']}px"
    finally:
        chrome.close()
