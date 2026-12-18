from __future__ import annotations

import asyncio
import base64
from io import BytesIO
import json
import math
from pathlib import Path
import struct
import socket
import threading
import subprocess
import time
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

pytestmark = pytest.mark.cpu

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.motion.motion_director_agent import (
    MAX_AGENT_STEPS,
    stream_motion_director_chat,
)
from opendirector.application.motion.motion_web_edit import execute_motion_edit as _execute_director_tool
from opendirector.application.motion.motion_generation import MotionGeneration
from opendirector.application.motion.motion_web_render import (
    _LoopbackWebSocket,
    compile_motion_audio_plan,
    find_chrome_binary,
    find_ffmpeg_binary,
    motion_web_render_manager,
    resolve_motion_media_bindings,
    validate_required_render_media,
)
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.motion_image_gen import generate_motion_image
from opendirector_api.main import create_app

HEADERS = {"X-OpenDirector-Request": "1"}


def _make_png_bytes(rgb: tuple[int, int, int] = (220, 40, 180), size: tuple[int, int] = (128, 128)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, rgb).save(buf, format="PNG")
    return buf.getvalue()


def _create_project_and_session(store: LocalProjects) -> tuple[CreationProjects, CreationAssets, UUID, str]:
    projects = CreationProjects(store)
    assets = CreationAssets(projects)
    pid = uuid4()
    receipt = projects.execute(
        parse_command(
            {
                "commandId": uuid4(),
                "projectId": pid,
                "type": "project.create",
                "payload": {"name": "Wave1 Test Project"},
            }
        )
    )
    assert receipt.status == "applied"
    session = str(uuid4())
    projects.open(pid, session)
    return projects, assets, pid, session


def _register_file_asset(
    assets: CreationAssets,
    pid: UUID,
    session: str,
    name: str,
    raw: bytes,
    kind: str,
) -> str:
    handle = uuid4()
    writer = assets.uploads.begin(pid, handle, session, name, expected_kind=kind)
    try:
        writer.write(raw)
        writer.finish()
    finally:
        writer.abort()
    cmd = parse_command(
        {
            "commandId": uuid4(),
            "projectId": pid,
            "type": "asset.import",
            "payload": {"uploadHandle": handle, "name": name, "expectedKind": kind},
        }
    )
    receipt = assets.execute(cmd, session=session)
    assert receipt.status == "applied"
    asset_change = next(v for v in receipt.changed if v.objectType == "asset")
    return str(asset_change.id)


def test_patch_clips_rejects_unknown_keys_bad_types_locked_and_inverted_timing():
    web = {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "theme": {"background": "#0B1120", "accentColor": "#D6A85A", "textColor": "#F2F5FA"},
        "html": (
            '<div data-clip-id="t1" data-track="text" data-start="1" data-end="5">Hello</div>'
            '<div data-clip-id="bg" data-track="motion" data-start="0" data-locked="true"></div>'
        ),
        "css": "",
        "script": "",
        "overrides": {},
    }

    res, out_web, _, mutated, _ = _execute_director_tool(
        "patch_clips",
        {"patches": [{"id": "t1", "enterStart": 2.0, "backgroundColor": "#FFFFFF"}]},
        working_web=web,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
        language="zh-CN",
    )
    assert res["ok"] is False
    assert mutated is False
    assert out_web == web
    assert "unsupported patch field" in res["error"]

    res2, _, _, mutated2, _ = _execute_director_tool(
        "patch_clips",
        {"patches": [{"id": "t1", "fontSize": "64px"}]},
        working_web=web,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
        language="zh-CN",
    )
    assert res2["ok"] is False
    assert mutated2 is False

    res3, _, _, mutated3, _ = _execute_director_tool(
        "patch_clips",
        {"patches": [{"id": "t1", "start": 6.0, "end": 2.0}]},
        working_web=web,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
        language="zh-CN",
    )
    assert res3["ok"] is False
    assert mutated3 is False
    assert "invalid timing range" in res3["error"]

    res4, _, _, mutated4, _ = _execute_director_tool(
        "patch_clips",
        {"patches": [{"id": "bg", "opacity": 0.5}]},
        working_web=web,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
        language="zh-CN",
    )
    assert res4["ok"] is False
    assert mutated4 is False
    assert "locked" in res4["error"].lower()

    res5, out_web5, _, mutated5, _ = _execute_director_tool(
        "patch_clips",
        {"patches": [{"id": "t1", "fontSize": 64, "start": 1.5, "end": 4.5}]},
        working_web=web,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
        language="zh-CN",
    )
    assert res5["ok"] is True
    assert mutated5 is True
    assert res5["changes"]["t1"] == ["end", "fontSize", "start"]

    res6, _, _, mutated6, _ = _execute_director_tool(
        "patch_clips",
        {"patches": [{"id": "t1", "fontSize": 64}]},
        working_web=out_web5,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
        language="zh-CN",
    )
    assert res6["ok"] is False
    assert mutated6 is False
    assert "t1" in res6.get("unchangedIds", [])


def test_inspect_scene_reads_full_large_script_and_supports_ranges():
    full_script = "\n".join(f"const step_{i} = ctx.progress * {i};" for i in range(1200))
    assert len(full_script) > 30000
    web = {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "theme": {"background": "#0B1120", "accentColor": "#4C7DF5", "textColor": "#FFFFFF"},
        "html": '<h1 data-clip-id="t1" data-track="text" data-editable="text" data-start="0">Title</h1>',
        "css": "",
        "script": full_script,
        "overrides": {},
    }

    res, _, _, _, _ = _execute_director_tool(
        "inspect_scene",
        {"includeSource": True, "sections": ["script"]},
        working_web=web,
        working_duration=18.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
        language="zh-CN",
    )
    assert res["ok"] is True
    assert res["script"] == full_script
    assert "truncated" not in res

    res_chunk, _, _, _, _ = _execute_director_tool(
        "inspect_scene",
        {"includeSource": True, "sections": ["script"], "scriptOffset": 20000, "scriptLimit": 5000},
        working_web=web,
        working_duration=18.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
        language="zh-CN",
    )
    assert res_chunk["script"] == full_script[20000:25000]
    assert res_chunk["scriptRange"]["offset"] == 20000
    assert res_chunk["truncated"]["script"] is True


def test_max_agent_steps_exhaustion_emits_final_synthesis_reply(tmp_path):
    class _LoopingChat:
        def __init__(self):
            self.calls = 0

        async def stream(self, config, payload):
            self.calls += 1
            if "tools" in payload:
                call = {
                    "id": f"call-{self.calls}",
                    "type": "function",
                    "function": {"name": "inspect_scene", "arguments": "{}"},
                }
                yield {"type": "assistant_message", "message": {"role": "assistant", "content": None, "tool_calls": [call]}}
            else:
                yield {"type": "delta", "text": "Synthesized final summary after step budget."}
                yield {"type": "assistant_message", "message": {"role": "assistant", "content": "Synthesized final summary after step budget."}}

    configs = ModelConfigs(tmp_path)
    saved = configs.save(
        "agent",
        "https://example.invalid/v1",
        "test-model",
        "sk-test",
        input_modalities=["text"],
    )
    chat = _LoopingChat()
    mg = MotionGeneration(configs, chat)

    async def _collect():
        out = []
        async for ev in stream_motion_director_chat(
            mg,
            messages=[{"role": "user", "content": "Inspect endlessly"}],
            model_id=saved["id"],
        ):
            out.append(ev)
        return out

    events = asyncio.run(_collect())
    assert chat.calls == MAX_AGENT_STEPS + 1
    deltas = "".join(e["text"] for e in events if e.get("type") == "delta")
    assert "Synthesized final summary" in deltas
    assert any(e.get("type") == "done" for e in events)


def test_motion_chat_accepts_45_messages_without_422(tmp_path):
    class _QuickChat:
        async def stream(self, config, payload):
            yield {"type": "delta", "text": "ok"}
            yield {"type": "assistant_message", "message": {"role": "assistant", "content": "ok"}}

    store = LocalProjects(tmp_path)
    configs = ModelConfigs(store.repository)
    saved = configs.save("agent", "https://example.invalid/v1", "test-model", "sk-test")
    app = create_app(store=store, chat_provider=_QuickChat())
    client = TestClient(app)
    msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"} for i in range(45)]
    msgs.append({"role": "user", "content": "final request"})
    resp = client.post(
        "/api/creation/motion/chat",
        headers=HEADERS,
        json={"messages": msgs, "modelId": saved["id"]},
    )
    assert resp.status_code == 200
    assert '"type": "done"' in resp.text


def test_generate_image_blocks_private_ssrf_and_persists_to_project_assets(tmp_path):
    store = LocalProjects(tmp_path)
    _, assets, pid, _ = _create_project_and_session(store)
    png_bytes = _make_png_bytes((30, 200, 120))

    def _ssrf_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/images/generations"):
            return httpx.Response(200, json={"data": [{"url": "http://127.0.0.1:9999/secret.png"}]})
        raise AssertionError("Private loopback URL should never be requested!")

    res_ssrf = asyncio.run(
        generate_motion_image(
            "a sprite",
            config={"url": "https://api.openai.com/v1", "apiKey": "sk-test", "modelId": "gpt-image-1"},
            transport=httpx.MockTransport(_ssrf_handler),
            project_id=str(pid),
            assets_service=assets,
        )
    )
    assert res_ssrf["ok"] is False
    assert "unsafe" in res_ssrf["error"].lower() or "private" in res_ssrf["error"].lower()

    def _b64_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png_bytes).decode("ascii")}]})

    res_ok = asyncio.run(
        generate_motion_image(
            "a painted hill",
            config={"url": "https://api.openai.com/v1", "apiKey": "sk-test", "modelId": "gpt-image-1"},
            transport=httpx.MockTransport(_b64_handler),
            project_id=str(pid),
            assets_service=assets,
        )
    )
    assert res_ok["ok"] is True
    assert res_ok["url"].startswith(f"/api/creation/projects/{pid}/assets/")
    assert res_ok["url"].endswith("/content")
    assert res_ok["assetId"]
    stream, saved_asset = assets.open_media(pid, UUID(res_ok["assetId"]))
    with stream:
        assert stream.read() == png_bytes
    assert saved_asset.kind == "image"


def test_media_resolution_preserves_slots_fails_missing_and_compiles_timed_audio_plan(tmp_path):
    store = LocalProjects(tmp_path)
    _, assets, pid, session = _create_project_and_session(store)
    img_aid = _register_file_asset(assets, pid, session, "hero.png", _make_png_bytes((220, 40, 180)), "image")

    resolved = resolve_motion_media_bindings(
        [
            {"id": "slot-0", "kind": "image", "title": "broken", "src": "blob:http://127.0.0.1:18000/dead"},
            {"id": "slot-1", "kind": "image", "title": "real", "src": "blob:http://127.0.0.1:18000/live", "assetId": img_aid},
        ],
        project_id=str(pid),
        base_url="http://127.0.0.1:18000",
        assets_service=assets,
    )
    assert len(resolved) == 2
    assert resolved[0]["available"] is False
    assert resolved[0]["missingReason"] == "browser_blob_unresolvable"
    assert resolved[1]["available"] is True
    assert resolved[1]["src"] == f"http://127.0.0.1:18000/api/creation/projects/{pid}/assets/{img_aid}/content"

    web_missing = {
        "html": '<div data-clip-id="c0" data-track="video" data-start="0"><img data-media-index="0" /></div>',
        "overrides": {},
    }
    missing = validate_required_render_media(web=web_missing, resolved_bindings=resolved, duration=4.0)
    assert len(missing) == 1
    assert missing[0]["clipId"] == "c0"

    web_ok = {
        "html": '<div data-clip-id="c1" data-track="video" data-start="0"><img data-media-index="1" /></div>',
        "overrides": {},
    }
    assert validate_required_render_media(web=web_ok, resolved_bindings=resolved, duration=4.0) == []

    video_bindings = [
        {"id": "v0", "kind": "video", "title": "used", "src": "/v0.mp4", "available": True},
        {"id": "v1", "kind": "video", "title": "unused", "src": "/v1.mp4", "available": True},
        {"id": "bgm0", "kind": "audio", "title": "bgm", "src": "/bgm.wav", "available": True},
    ]
    web_audio = {
        "html": (
            '<div data-clip-id="vid-main" data-track="video" data-media-kind="video" data-start="1.0" data-end="2.0" data-media-offset="1.5"><video data-media-index="0"></video></div>'
            '<div data-clip-id="vid-hidden" data-track="video" data-media-kind="video" data-start="0" data-end="3.0"><video data-media-index="1"></video></div>'
        ),
        "overrides": {"vid-hidden": {"hidden": True}},
    }
    plan = compile_motion_audio_plan(
        web=web_audio,
        resolved_bindings=video_bindings,
        duration=3.0,
        audio_volume=0.0,
        video_audio_volume=1.5,
    )
    assert len(plan) == 1
    assert plan[0]["clipId"] == "vid-main"
    assert plan[0]["start"] == 1.0
    assert plan[0]["end"] == 2.0
    assert plan[0]["sourceIn"] == 1.5
    assert plan[0]["volume"] == 1.5


def _dominant_freq_and_rms(ffmpeg_bin: str, mp4_path: Path, start_s: float, dur_s: float) -> tuple[float, float]:
    sr = 16000
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-v",
            "error",
            "-ss",
            f"{start_s:.3f}",
            "-t",
            f"{dur_s:.3f}",
            "-i",
            str(mp4_path),
            "-ac",
            "1",
            "-ar",
            str(sr),
            "-f",
            "s16le",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
    )
    raw = proc.stdout
    n = len(raw) // 2
    if n < 64:
        return 0.0, 0.0
    samples = struct.unpack(f"<{n}h", raw[: n * 2])
    rms = math.sqrt(sum(s * s for s in samples) / n)
    if rms < 50.0:
        return 0.0, rms
    best_freq = 0.0
    best_mag = -1.0
    for f in (440.0, 880.0, 1760.0):
        w = 2.0 * math.pi * f / sr
        cr, ci = 0.0, 0.0
        for idx, s in enumerate(samples):
            ang = w * idx
            cr += s * math.cos(ang)
            ci += s * math.sin(ang)
        mag = math.hypot(cr, ci)
        if mag > best_mag:
            best_mag = mag
            best_freq = f
    return best_freq, rms


def test_wave1_real_headless_chrome_export_audio_sync_stage_upload_and_cancel(tmp_path):
    try:
        find_chrome_binary()
        ffmpeg_bin = find_ffmpeg_binary()
    except ProjectError:
        pytest.skip("Chrome or FFmpeg unavailable")

    store = LocalProjects(tmp_path)
    _, assets, pid, session = _create_project_and_session(store)

    vid_path = tmp_path / "tones.mp4"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x1144AA:s=320x180:d=3:r=15",
            "-f",
            "lavfi",
            "-i",
            "sine=f=440:d=1:r=48000",
            "-f",
            "lavfi",
            "-i",
            "sine=f=880:d=1:r=48000",
            "-f",
            "lavfi",
            "-i",
            "sine=f=1760:d=1:r=48000",
            "-filter_complex",
            "[1:a][2:a][3:a]concat=n=3:v=0:a=1[a]",
            "-map",
            "0:v",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(vid_path),
        ],
        check=True,
    )
    vid_aid = _register_file_asset(assets, pid, session, "tones.mp4", vid_path.read_bytes(), "video")
    img_aid = _register_file_asset(assets, pid, session, "magenta.png", _make_png_bytes((220, 40, 180)), "image")

    import threading
    import uvicorn

    app = create_app(store=store)
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()
    try:
        base_url = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                r = httpx.get(f"{base_url}/api/health", headers=HEADERS, timeout=1.0)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)

        web = {
            "version": 1,
            "baseWidth": 320,
            "baseHeight": 180,
            "theme": {"background": "#000000", "accentColor": "#FFFFFF", "textColor": "#FFFFFF"},
            "html": (
                '<div data-clip-id="bg-img" data-track="video" data-media-kind="image" data-start="0" data-end="2.5" data-enter="none" data-exit="none" '
                'style="position:absolute;inset:0;"><img data-media-index="0" style="width:100%;height:100%;object-fit:cover;" /></div>'
                '<div data-clip-id="tone-vid" data-track="video" data-media-kind="video" data-start="1.0" data-end="2.0" data-media-offset="1.5" data-enter="none" data-exit="none" '
                'style="position:absolute;right:8px;bottom:8px;width:80px;height:45px;"><video data-media-index="0" muted playsinline preload="auto"></video></div>'
            ),
            "css": "",
            "script": "",
            "overrides": {},
        }

        start_resp = httpx.post(
            f"{base_url}/api/creation/motion/render-jobs",
            headers=HEADERS,
            json={
                "projectId": str(pid),
                "web": web,
                "width": 320,
                "height": 180,
                "fps": 10,
                "duration": 2.5,
                "mediaBindings": [
                    {"id": "slot-img", "assetId": img_aid, "kind": "image", "title": "magenta", "src": "blob:http://127.0.0.1/fake-img"},
                    {"id": "slot-vid", "assetId": vid_aid, "kind": "video", "title": "tones", "src": "blob:http://127.0.0.1/fake-vid"},
                ],
                "audioVolume": 1.0,
                "videoAudioVolume": 1.0,
            },
            timeout=15.0,
        )
        assert start_resp.status_code == 200, start_resp.text
        job_id = start_resp.json()["jobId"]

        deadline = time.monotonic() + 30.0
        final_status = None
        while time.monotonic() < deadline:
            st = httpx.get(f"{base_url}/api/creation/motion/render-jobs/{job_id}", headers=HEADERS, timeout=5.0).json()
            if st["status"] in {"done", "failed", "cancelled"}:
                final_status = st
                break
            time.sleep(0.15)
        assert final_status and final_status["status"] == "done", final_status

        out_mp4 = tmp_path / "exported.mp4"
        vid_resp = httpx.get(f"{base_url}/api/creation/motion/render-jobs/{job_id}/video", headers=HEADERS, timeout=15.0)
        assert vid_resp.status_code == 200
        out_mp4.write_bytes(vid_resp.content)

        frame_png = tmp_path / "f0.png"
        subprocess.run(
            [ffmpeg_bin, "-y", "-v", "error", "-ss", "0.3", "-i", str(out_mp4), "-frames:v", "1", str(frame_png)],
            check=True,
        )
        px = Image.open(frame_png).convert("RGB").getpixel((60, 60))
        assert px[0] > 180 and px[1] < 80 and px[2] > 140, f"Expected magenta image pixel, got {px}"

        _f_pre, rms_pre = _dominant_freq_and_rms(ffmpeg_bin, out_mp4, 0.15, 0.55)
        assert rms_pre < 50.0, f"Expected silence before clip start, got rms={rms_pre}"
        f_mid, rms_mid = _dominant_freq_and_rms(ffmpeg_bin, out_mp4, 1.10, 0.30)
        assert rms_mid > 500.0 and f_mid == 880.0, f"Expected 880Hz during offset clip, got f={f_mid} rms={rms_mid}"
        _f_post, rms_post = _dominant_freq_and_rms(ffmpeg_bin, out_mp4, 2.15, 0.25)
        assert rms_post < 50.0, f"Expected silence after clip end, got rms={rms_post}"

        upload_handle = str(uuid4())
        stage_headers = {**HEADERS, "X-OpenDirector-Session": session}
        st1 = httpx.post(
            f"{base_url}/api/creation/motion/render-jobs/{job_id}/stage-upload",
            headers=stage_headers,
            json={"projectId": str(pid), "handle": upload_handle, "name": "motion-out.mp4"},
            timeout=15.0,
        )
        assert st1.status_code == 200, st1.text
        u1 = st1.json()
        assert u1["status"] == "ready"
        assert u1["kind"] == "video"

        st2 = httpx.post(
            f"{base_url}/api/creation/motion/render-jobs/{job_id}/stage-upload",
            headers=stage_headers,
            json={"projectId": str(pid), "handle": upload_handle, "name": "motion-out.mp4"},
            timeout=15.0,
        )
        assert st2.status_code == 200, st2.text
        assert st2.json()["fingerprint"] == u1["fingerprint"]

        cancel_start = httpx.post(
            f"{base_url}/api/creation/motion/render-jobs",
            headers=HEADERS,
            json={
                "projectId": str(pid),
                "web": web,
                "width": 320,
                "height": 180,
                "fps": 30,
                "duration": 10.0,
                "mediaBindings": [
                    {"id": "slot-img", "assetId": img_aid, "kind": "image", "title": "magenta", "src": "blob:http://127.0.0.1/fake-img"},
                    {"id": "slot-vid", "assetId": vid_aid, "kind": "video", "title": "tones", "src": "blob:http://127.0.0.1/fake-vid"},
                ],
            },
            timeout=15.0,
        )
        assert cancel_start.status_code == 200
        cancel_jid = cancel_start.json()["jobId"]
        cancel_tmp = Path(motion_web_render_manager._jobs[cancel_jid]["tmpDir"])
        del_resp = httpx.delete(f"{base_url}/api/creation/motion/render-jobs/{cancel_jid}", headers=HEADERS, timeout=10.0)
        assert del_resp.status_code == 200
        st_cancel = httpx.get(f"{base_url}/api/creation/motion/render-jobs/{cancel_jid}", headers=HEADERS, timeout=5.0).json()
        assert st_cancel["status"] == "cancelled"
        assert not cancel_tmp.exists(), f"Cancelled job leaked tmpDir: {cancel_tmp}"
    finally:
        server.should_exit = True
        srv_thread.join(timeout=5.0)


def test_motion_resolve_media_bindings_rejects_unsafe_urls_and_file_uris():
    pid = "11111111-2222-3333-4444-555555555555"
    other_pid = "99999999-8888-7777-6666-555555555555"
    aid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    safe_proj_rel = f"/api/creation/projects/{pid}/assets/{aid}/content"
    other_proj_rel = f"/api/creation/projects/{other_pid}/assets/{aid}/content"
    resolved = resolve_motion_media_bindings(
        [
            {"id": "s1", "kind": "image", "title": "lfi", "src": "file:///etc/passwd"},
            {"id": "s2", "kind": "image", "title": "ssrf", "src": "http://169.254.169.254/latest/meta-data"},
            {"id": "s3", "kind": "image", "title": "ext", "src": "https://evil.example/steal.png"},
            {"id": "s4", "kind": "image", "title": "wrong-port", "src": "http://127.0.0.1:9999/api/creation/projects/a/assets/b/content"},
            {"id": "s5", "kind": "image", "title": "traversal", "src": "/api/creation/projects/../../../etc/passwd"},
            {"id": "s6", "kind": "image", "title": "safe-rel", "src": safe_proj_rel},
            {"id": "s7", "kind": "image", "title": "safe-data", "src": "data:image/png;base64,iVBORw0KGgo="},
            {"id": "s8", "kind": "image", "title": "safe-same-origin", "src": f"http://127.0.0.1:18000{safe_proj_rel}"},
            {"id": "s9", "kind": "image", "title": "api-json", "src": f"/api/creation/projects/{pid}"},
            {"id": "s10", "kind": "image", "title": "cross-proj", "src": other_proj_rel},
        ],
        project_id=pid,
        base_url="http://127.0.0.1:18000",
    )
    by_id = {r["id"]: r for r in resolved}
    for bad in ("s1", "s2", "s3", "s4", "s5", "s9", "s10"):
        assert by_id[bad]["available"] is False
        assert by_id[bad]["missingReason"] == "unsafe_media_source"
        assert by_id[bad]["src"] == ""
    assert by_id["s6"]["available"] is True
    assert by_id["s6"]["src"] == f"http://127.0.0.1:18000{safe_proj_rel}"
    assert by_id["s7"]["available"] is True
    assert by_id["s8"]["available"] is True

    no_proj = resolve_motion_media_bindings(
        [{"id": "s6", "kind": "image", "title": "safe-rel", "src": safe_proj_rel}],
        project_id=None,
        base_url="http://127.0.0.1:18000",
    )
    assert no_proj[0]["available"] is False
    assert no_proj[0]["missingReason"] == "unsafe_media_source"


def test_motion_wheel_allowed_file_roots_handles_none_source_root_and_loopback_parsing(monkeypatch, tmp_path):
    from opendirector.application.motion import motion_web_render as mwr
    from opendirector_api.motion import _is_loopback_base_url

    monkeypatch.setattr(mwr, "SOURCE_ROOT", None)
    roots = mwr._default_allowed_file_roots([tmp_path])
    assert tmp_path.resolve() in roots
    assert len(roots) >= 1

    assert _is_loopback_base_url("http://127.0.0.1:18000") is True
    assert _is_loopback_base_url("http://localhost:8000") is True
    assert _is_loopback_base_url("http://[::1]:8000") is True
    assert _is_loopback_base_url("http://localhost.evil.example") is False
    assert _is_loopback_base_url("https://127.0.0.1:18000") is False
    assert _is_loopback_base_url("http://127.0.0.1.evil.example:8000") is False


def test_motion_chrome_fetch_isolation_never_leaks_desktop_token(tmp_path):
    try:
        find_chrome_binary()
    except ProjectError:
        pytest.skip("Chrome unavailable")

    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading
    import time
    import httpx
    import uvicorn
    from opendirector.application.motion.motion_web_render import inspect_web_motion_frames
    from opendirector_api.main import create_app

    untrusted_hits: list[tuple[str, dict[str, str]]] = []
    trusted_hits: list[tuple[str, dict[str, str]]] = []
    forbidden_api_hits: list[tuple[str, str]] = []

    class UntrustedHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            untrusted_hits.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    untrusted_srv = HTTPServer(("127.0.0.1", 0), UntrustedHandler)
    untrusted_port = untrusted_srv.server_address[1]
    untrusted_thread = threading.Thread(target=untrusted_srv.serve_forever, daemon=True)
    untrusted_thread.start()

    app = create_app(LocalProjects(tmp_path))

    @app.middleware("http")
    async def record_trusted(request, call_next):
        if request.url.path.startswith("/api/creation/motion/render-page/"):
            trusted_hits.append((request.url.path, {k.lower(): v for k, v in request.headers.items()}))
        elif request.url.path in {"/api/model-configs", "/api/settings"}:
            forbidden_api_hits.append((request.method, request.url.path))
        return await call_next(request)

    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"{base_url}/api/health", headers=HEADERS, timeout=1.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)
        web = {
            "version": 1,
            "baseWidth": 640,
            "baseHeight": 360,
            "theme": {"background": "#0B1120", "accentColor": "#4C7DF5", "textColor": "#FFFFFF"},
            "html": (
                f'<img data-clip-id="leak" data-track="motion" data-start="0" data-enter="none" '
                f'src="http://127.0.0.1:{untrusted_port}/steal.png" style="width:10px;height:10px" />'
                f'<img data-clip-id="lfi" data-track="motion" data-start="0" data-enter="none" '
                f'src="file:///etc/hosts" style="width:10px;height:10px" />'
                f'<h1 data-clip-id="t1" data-track="text" data-editable="text" data-start="0" data-enter="none">Safe</h1>'
            ),
            "css": "",
            "script": (
                'fetch("/api/model-configs").catch(() => {});'
                'fetch("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }).catch(() => {});'
            ),
            "overrides": {},
        }
        res = inspect_web_motion_frames(
            web=web,
            width=640,
            height=360,
            fps=30,
            duration=2.0,
            times=[0.5],
            include_image=False,
            base_url=base_url,
            extra_headers={"X-OpenDirector-Request": "1", "X-OpenDirector-Desktop": "secret-desktop-tok"},
        )
        assert res["ok"] is True
        assert len(trusted_hits) >= 1
        assert trusted_hits[0][1].get("x-opendirector-desktop") == "secret-desktop-tok"
        assert untrusted_hits == []
        assert forbidden_api_hits == []
    finally:
        server.should_exit = True
        srv_thread.join(timeout=5.0)
        untrusted_srv.shutdown()
        untrusted_thread.join(timeout=5.0)


def test_motion_bilingual_errors_and_desktop_activity_and_cli_commands(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from typer.testing import CliRunner
    from opendirector.cli import _motion_editor_payload, app as cli_app, registered_commands
    from opendirector_api.main import create_app

    store = LocalProjects(tmp_path)
    app = create_app(store)
    client = TestClient(app)

    r_zh = client.get(
        "/api/creation/motion/render-jobs/does-not-exist",
        headers={**HEADERS, "Accept-Language": "zh-CN"},
    )
    assert r_zh.status_code == 404
    assert "未找到" in r_zh.json()["detail"]

    r_en = client.get(
        "/api/creation/motion/render-jobs/does-not-exist",
        headers={**HEADERS, "Accept-Language": "en-US"},
    )
    assert r_en.status_code == 404
    assert r_en.json()["detail"] == "Render job not found."

    activity = app.state.desktop_activity()
    assert set(activity.keys()) == {"agents", "generations", "tools"}
    assert isinstance(activity["tools"], int)

    cmd_names = {entry["command"] for entry in registered_commands()}
    assert {"motion skills", "motion inspect", "motion render"} <= cmd_names

    fake_mp4 = tmp_path / "done.mp4"
    fake_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    owner_pid = uuid4()
    other_pid = uuid4()
    fake_job_id = uuid4().hex
    with motion_web_render_manager._lock:
        motion_web_render_manager._jobs[fake_job_id] = {
            "jobId": fake_job_id,
            "projectId": str(owner_pid),
            "status": "done",
            "frame": 1,
            "totalFrames": 1,
            "percent": 100,
            "error": None,
            "outputPath": str(fake_mp4),
            "updatedAt": time.monotonic(),
        }
    try:
        r_mismatch = client.post(
            f"/api/creation/motion/render-jobs/{fake_job_id}/stage-upload",
            headers={**HEADERS, "X-OpenDirector-Session": str(uuid4()), "Accept-Language": "en-US"},
            json={"projectId": str(other_pid), "handle": str(uuid4()), "name": "clip.mp4"},
        )
        assert r_mismatch.status_code == 403
        assert r_mismatch.json()["code"] == "motion_render_project_mismatch"
    finally:
        with motion_web_render_manager._lock:
            motion_web_render_manager._jobs.pop(fake_job_id, None)

    editor_id = uuid4()
    live_pid = uuid4()

    class _FakeLiveClient:
        project = None

        def snapshot(self):
            return {
                "project": {"id": str(live_pid)},
                "editorDocuments": [
                    {
                        "id": str(editor_id),
                        "kind": "motion",
                        "data": {
                            "width": 1280,
                            "height": 720,
                            "fps": 30,
                            "duration": 3.0,
                            "web": {"version": 1, "baseWidth": 1280, "baseHeight": 720, "html": '<h1 data-clip-id="t1">Hi</h1>', "css": "", "script": ""},
                        },
                    }
                ],
            }

    payload = _motion_editor_payload(_FakeLiveClient(), editor_id)
    assert payload["projectId"] == str(live_pid)

    monkeypatch.setenv("OPENDIRECTOR_LANGUAGE", "en-US")
    with pytest.raises(ProjectError) as exc_en:
        _motion_editor_payload(_FakeLiveClient(), uuid4())
    assert str(exc_en.value) == "Motion editor document not found."

    runner = CliRunner()
    orig_client_cls = httpx.Client

    class _AsgiBridgeClient:
        def __init__(self, *args, **kwargs):
            self._inner = TestClient(app, headers=kwargs.get("headers") or {})

        def request(self, method, url, **kwargs):
            return self._inner.request(method, url, **kwargs)

        def stream(self, method, url, **kwargs):
            resp = self._inner.request(method, url, **kwargs)

            class _StreamCtx:
                def __enter__(self_ctx):
                    return resp

                def __exit__(self_ctx, *a):
                    return False

            return _StreamCtx()

        def close(self):
            self._inner.close()

    monkeypatch.setattr(httpx, "Client", _AsgiBridgeClient)
    try:
        res_skills = runner.invoke(cli_app, ["--url", "http://127.0.0.1:18000", "motion", "skills"])
        assert res_skills.exit_code == 0, res_skills.output
        skills_json = json.loads(res_skills.output)
        assert any(s["name"] == "motion-director" for s in skills_json["skills"])

        projects, _assets, pid, _sess = _create_project_and_session(store)
        ed_id = uuid4()
        projects.execute(
            parse_command(
                {
                    "commandId": uuid4(),
                    "projectId": pid,
                    "type": "editor.create",
                    "payload": {
                        "document": {
                            "id": ed_id,
                            "projectId": pid,
                            "kind": "motion",
                            "data": {
                                "width": 640,
                                "height": 360,
                                "fps": 30,
                                "duration": 2.0,
                                "web": {
                                    "version": 1,
                                    "baseWidth": 640,
                                    "baseHeight": 360,
                                    "theme": {"background": "#0B1120", "accentColor": "#4C7DF5", "textColor": "#FFFFFF"},
                                    "html": '<h1 data-clip-id="t1" data-track="text" data-start="0">CLI</h1>',
                                    "css": "",
                                    "script": "",
                                },
                            },
                        },
                    },
                }
            ),
            session=_sess,
        )

        import opendirector_api.motion as motion_api_mod

        monkeypatch.setattr(
            motion_api_mod,
            "inspect_web_motion_frames",
            lambda **kw: {"ok": True, "mode": kw.get("mode"), "frames": [{"time": 0.5, "frame": 15}]},
        )
        res_inspect = runner.invoke(
            cli_app,
            ["--project", str(pid), "--url", "http://127.0.0.1:18000", "motion", "inspect", "--editor-id", str(ed_id)],
        )
        assert res_inspect.exit_code == 0, res_inspect.output
        assert json.loads(res_inspect.output)["ok"] is True

        stub_job_id = uuid4().hex
        stub_mp4 = tmp_path / "stub_out.mp4"
        stub_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42stub")
        with motion_web_render_manager._lock:
            motion_web_render_manager._jobs[stub_job_id] = {
                "jobId": stub_job_id,
                "projectId": str(pid),
                "status": "done",
                "frame": 60,
                "totalFrames": 60,
                "percent": 100,
                "error": None,
                "outputPath": str(stub_mp4),
                "updatedAt": time.monotonic(),
            }
        monkeypatch.setattr(
            motion_web_render_manager,
            "start_job",
            lambda **kw: {"jobId": stub_job_id, "status": "done", "percent": 100},
        )
        out_mp4 = tmp_path / "cli_rendered.mp4"
        try:
            res_render = runner.invoke(
                cli_app,
                [
                    "--project",
                    str(pid),
                    "--url",
                    "http://127.0.0.1:18000",
                    "motion",
                    "render",
                    "--editor-id",
                    str(ed_id),
                    "--output",
                    str(out_mp4),
                ],
            )
            assert res_render.exit_code == 0, res_render.output
            render_json = json.loads(res_render.output)
            assert render_json["jobId"] == stub_job_id
            assert out_mp4.read_bytes() == b"\x00\x00\x00\x18ftypmp42stub"
        finally:
            with motion_web_render_manager._lock:
                motion_web_render_manager._jobs.pop(stub_job_id, None)
    finally:
        monkeypatch.setattr(httpx, "Client", orig_client_cls)


def test_motion_script_validator_never_executes_host_code_and_static_file_blocks_traversal(tmp_path, monkeypatch):
    from opendirector.application.motion import motion_web_edit as agent_mod
    from opendirector.application.motion import motion_web_render as mwr

    sentinel = tmp_path / "rce_sentinel.txt"
    payload = (
        f'const p = ctx.constructor.constructor("return process")();'
        f'p.mainModule.require("fs").writeFileSync({json.dumps(str(sentinel))}, "PWNED");'
    )
    agent_mod._validate_frame_script(payload)
    assert not sentinel.exists()

    monkeypatch.setattr(agent_mod, "SOURCE_ROOT", None)
    assert agent_mod._validate_frame_script("const x = ctx.t * 2;") is None
    assert agent_mod._validate_frame_script("const x = (;") is not None

    assert mwr.resolve_bundled_static_file("../../../../../etc/hosts") is None
    assert mwr.resolve_bundled_static_file("assets/motion-templates/../../../../../etc/hosts") is None
    html = mwr.build_web_motion_render_html(
        web={"version": 1, "baseWidth": 640, "baseHeight": 360, "html": '<h1 data-clip-id="t1">Hi</h1>', "css": "", "script": ""},
        duration=2.0,
        fps=30,
        media_bindings=[],
        base_url="http://127.0.0.1:18000",
    )
    assert 'http-equiv="Content-Security-Policy"' in html
    assert "connect-src blob: data:;" in html


def test_motion_chat_sse_bilingual_error_localization_and_sanitization(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from opendirector.infrastructure.model_configs import ModelConfigs
    from opendirector_api.motion import motion_routes

    def _parse_sse_events(body: str) -> list[dict]:
        events: list[dict] = []
        for chunk in body.split("\n\n"):
            for line in chunk.splitlines():
                if line.startswith("data:"):
                    events.append(json.loads(line[5:].strip()))
        return events

    configs = ModelConfigs(tmp_path)

    class _FailingChat:
        def __init__(self, exc: Exception):
            self._exc = exc

        async def stream(self, config, payload):
            if False:
                yield {}
            raise self._exc

    app_empty = FastAPI()
    app_empty.include_router(motion_routes(MotionGeneration(configs, _FailingChat(RuntimeError("unused")))))
    client_empty = TestClient(app_empty)

    r_missing_en = client_empty.post(
        "/api/creation/motion/chat",
        headers={**HEADERS, "Accept-Language": "en-US"},
        json={"messages": [{"role": "user", "content": "Make intro"}], "language": "en-US"},
    )
    assert r_missing_en.status_code == 200
    ev_missing_en = _parse_sse_events(r_missing_en.text)
    assert ev_missing_en[-1]["type"] == "error"
    assert "No chat/agent model is configured" in ev_missing_en[-1]["message"]

    r_missing_zh = client_empty.post(
        "/api/creation/motion/chat",
        headers={**HEADERS, "Accept-Language": "zh-CN"},
        json={"messages": [{"role": "user", "content": "做个片头"}], "language": "zh-CN"},
    )
    ev_missing_zh = _parse_sse_events(r_missing_zh.text)
    assert ev_missing_zh[-1]["type"] == "error"
    assert "未配置" in ev_missing_zh[-1]["message"]

    saved_cfg = configs.save("agent", "https://api.example.com/v1", "gpt-5", "sk-test")

    app_filter = FastAPI()
    app_filter.include_router(
        motion_routes(
            MotionGeneration(
                configs,
                _FailingChat(ProjectError("模型回复被内容安全规则拦截，请调整描述后重试。", 502, code="chat_content_filtered")),
            )
        )
    )
    client_filter = TestClient(app_filter)

    r_empty_en = client_filter.post(
        "/api/creation/motion/chat",
        headers={**HEADERS, "Accept-Language": "en-US"},
        json={"modelId": saved_cfg["id"], "messages": [{"role": "user", "content": "   "}], "language": "en-US"},
    )
    ev_empty_en = _parse_sse_events(r_empty_en.text)
    assert ev_empty_en[-1]["message"] == "Enter a motion instruction before sending."

    r_empty_zh = client_filter.post(
        "/api/creation/motion/chat",
        headers={**HEADERS, "Accept-Language": "zh-CN"},
        json={"modelId": saved_cfg["id"], "messages": [{"role": "user", "content": "   "}], "language": "zh-CN"},
    )
    ev_empty_zh = _parse_sse_events(r_empty_zh.text)
    assert "请输入动效指令" in ev_empty_zh[-1]["message"]

    r_filter_en = client_filter.post(
        "/api/creation/motion/chat",
        headers={**HEADERS, "Accept-Language": "en-US"},
        json={"modelId": saved_cfg["id"], "messages": [{"role": "user", "content": "Animate"}], "language": "en-US"},
    )
    ev_filter_en = _parse_sse_events(r_filter_en.text)
    assert "content safety rules" in ev_filter_en[-1]["message"]

    app_crash = FastAPI()
    app_crash.include_router(
        motion_routes(MotionGeneration(configs, _FailingChat(RuntimeError("SECRET_INTERNAL_STACK_12345"))))
    )
    client_crash = TestClient(app_crash)
    r_crash_en = client_crash.post(
        "/api/creation/motion/chat",
        headers={**HEADERS, "Accept-Language": "en-US"},
        json={"modelId": saved_cfg["id"], "messages": [{"role": "user", "content": "Animate"}], "language": "en-US"},
    )
    ev_crash_en = _parse_sse_events(r_crash_en.text)
    assert ev_crash_en[-1]["message"] == "Motion Director chat failed. Please try again."
    assert "SECRET_INTERNAL_STACK_12345" not in ev_crash_en[-1]["message"]

    r_crash_zh = client_crash.post(
        "/api/creation/motion/chat",
        headers={**HEADERS, "Accept-Language": "zh-CN"},
        json={"modelId": saved_cfg["id"], "messages": [{"role": "user", "content": "做动效"}], "language": "zh-CN"},
    )
    ev_crash_zh = _parse_sse_events(r_crash_zh.text)
    assert "对话失败" in ev_crash_zh[-1]["message"]
    assert "SECRET_INTERNAL_STACK_12345" not in ev_crash_zh[-1]["message"]


def test_render_job_status_propagates_error_code_and_localizes_specific_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import opendirector.application.motion.motion_web_render as mwr
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from opendirector.application.motion.motion_generation import MotionGeneration
    from opendirector.infrastructure.model_configs import ModelConfigs
    from opendirector_api.motion import motion_routes

    mgr = mwr.MotionWebRenderManager()
    mgr._jobs["job-chrome-err"] = {
        "jobId": "job-chrome-err",
        "projectId": None,
        "status": "failed",
        "frame": 0,
        "totalFrames": 30,
        "percent": 0,
        "error": "未找到 Chrome 浏览器。",
        "errorCode": "motion_chrome_not_found",
        "cancelled": False,
        "cancelEvent": None,
        "doneEvent": None,
        "chrome": None,
        "ffmpegProc": None,
        "tmpDir": str(tmp_path),
        "outputPath": str(tmp_path / "out.mp4"),
        "updatedAt": 0.0,
    }
    raw_status = mgr.get_status("job-chrome-err")
    assert raw_status["errorCode"] == "motion_chrome_not_found"

    monkeypatch.setattr("opendirector_api.motion.motion_web_render_manager", mgr)
    app = FastAPI()
    app.include_router(motion_routes(MotionGeneration(ModelConfigs(tmp_path), object())))
    client = TestClient(app)

    r_en = client.get(
        "/api/creation/motion/render-jobs/job-chrome-err",
        headers={**HEADERS, "Accept-Language": "en-US"},
    )
    assert r_en.status_code == 200
    body_en = r_en.json()
    assert body_en["errorCode"] == "motion_chrome_not_found"
    assert "Chrome or Chromium is required" in body_en["error"]

    r_zh = client.get(
        "/api/creation/motion/render-jobs/job-chrome-err",
        headers={**HEADERS, "Accept-Language": "zh-CN"},
    )
    assert r_zh.status_code == 200
    assert "Chrome" in r_zh.json()["error"]


def test_inspect_frames_route_sanitizes_unexpected_errors_and_localizes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import opendirector.application.motion.motion_web_render as mwr
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from opendirector.application.motion.motion_generation import MotionGeneration
    from opendirector.domain.projects import ProjectError
    from opendirector.infrastructure.model_configs import ModelConfigs
    from opendirector_api.motion import motion_routes

    app = FastAPI()
    app.include_router(motion_routes(MotionGeneration(ModelConfigs(tmp_path), object())))
    client = TestClient(app)

    def _raise_missing_chrome() -> str:
        raise ProjectError("本机未找到 Chrome。", status=503, code="motion_chrome_not_found")

    monkeypatch.setattr(mwr, "find_chrome_binary", _raise_missing_chrome)
    payload = {"web": {"html": '<div data-clip-id="a">Hi</div>', "css": ""}, "duration": 2.0}
    r_chrome_en = client.post(
        "/api/creation/motion/inspect-frames",
        headers={**HEADERS, "Accept-Language": "en-US"},
        json=payload,
    )
    assert r_chrome_en.status_code == 200
    assert r_chrome_en.json()["ok"] is False
    assert r_chrome_en.json()["errorCode"] == "motion_chrome_not_found"
    assert "Chrome or Chromium is required" in r_chrome_en.json()["error"]

    class _CrashingChrome:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("/private/secret/local/path/crash_token_999")

        def close(self) -> None:
            pass

    monkeypatch.setattr(mwr, "find_chrome_binary", lambda: "/fake/chrome")
    monkeypatch.setattr(mwr, "_ChromePipeSession", _CrashingChrome)

    r_err_en = client.post(
        "/api/creation/motion/inspect-frames",
        headers={**HEADERS, "Accept-Language": "en-US"},
        json=payload,
    )
    assert r_err_en.status_code == 200
    body_en = r_err_en.json()
    assert body_en["ok"] is False
    assert body_en["errorCode"] == "motion_inspect_failed"
    assert body_en["error"] == "Frame inspection failed. Please try again."
    assert "crash_token_999" not in body_en["error"]

    r_err_zh = client.post(
        "/api/creation/motion/inspect-frames",
        headers={**HEADERS, "Accept-Language": "zh-CN"},
        json=payload,
    )
    assert r_err_zh.status_code == 200
    body_zh = r_err_zh.json()
    assert body_zh["ok"] is False
    assert "动效帧检查失败" in body_zh["error"]
    assert "crash_token_999" not in body_zh["error"]

    def _raise_directly(**_kwargs: object) -> dict:
        raise RuntimeError("UNCAUGHT_ROUTE_SECRET_777")

    monkeypatch.setattr("opendirector_api.motion.inspect_web_motion_frames", _raise_directly)
    r_direct_en = client.post(
        "/api/creation/motion/inspect-frames",
        headers={**HEADERS, "Accept-Language": "en-US"},
        json=payload,
    )
    assert r_direct_en.status_code == 200
    direct_en = r_direct_en.json()
    assert direct_en["ok"] is False
    assert direct_en["errorCode"] == "motion_inspect_failed"
    assert direct_en["error"] == "Frame inspection failed. Please try again."
    assert "UNCAUGHT_ROUTE_SECRET_777" not in direct_en["error"]

    r_direct_zh = client.post(
        "/api/creation/motion/inspect-frames",
        headers={**HEADERS, "Accept-Language": "zh-CN"},
        json=payload,
    )
    assert r_direct_zh.status_code == 200
    direct_zh = r_direct_zh.json()
    assert direct_zh["ok"] is False
    assert direct_zh["errorCode"] == "motion_inspect_failed"
    assert "动效帧检查失败" in direct_zh["error"]
    assert "UNCAUGHT_ROUTE_SECRET_777" not in direct_zh["error"]


def test_generate_motion_image_checks_project_storage_before_provider_call() -> None:
    import httpx
    from opendirector.integrations.motion_image_gen import generate_motion_image

    http_calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        http_calls.append(str(request.url))
        return httpx.Response(200, json={"data": []})

    result = asyncio.run(
        generate_motion_image(
            "minimal vector icon",
            config={
                "kind": "image",
                "url": "https://api.example.com/v1",
                "modelId": "gpt-image-1",
                "apiKey": "sk-test",
            },
            transport=httpx.MockTransport(_handler),
            project_id=None,
            assets_service=None,
        )
    )
    assert result["ok"] is False
    assert "Project asset storage is required" in result["error"]
    assert http_calls == []


def test_stream_responses_done_events_enforce_tool_arg_bounds() -> None:
    import httpx
    from opendirector.domain.projects import ProjectError
    from opendirector.integrations.chat_completions import ChatCompletions

    oversized_args = "a" * (1024 * 1024 + 16)
    payloads = [
        (
            f"event: response.output_item.added\n"
            f'data: {json.dumps({"type": "response.output_item.added", "item": {"type": "function_call", "id": "fc-0", "call_id": "call-0", "name": "write_motion", "arguments": oversized_args}})}\n\n'
        ).encode("utf-8"),
        (
            f"event: response.output_item.added\n"
            f'data: {json.dumps({"type": "response.output_item.added", "item": {"type": "function_call", "id": "fc-0b", "call_id": "c" * 201, "name": "write_motion", "arguments": "{}"}})}\n\n'
        ).encode("utf-8"),
        (
            f"event: response.output_item.added\n"
            f'data: {json.dumps({"type": "response.output_item.added", "item": {"type": "function_call", "id": "fc-0c", "call_id": "call-0c", "name": "n" * 101, "arguments": "{}"}})}\n\n'
        ).encode("utf-8"),
        (
            f"event: response.output_item.done\n"
            f'data: {json.dumps({"type": "response.output_item.done", "item": {"type": "function_call", "id": "fc-1", "call_id": "call-1", "name": "write_motion", "arguments": oversized_args}})}\n\n'
        ).encode("utf-8"),
        (
            f"event: response.output_item.added\n"
            f'data: {json.dumps({"type": "response.output_item.added", "item": {"type": "function_call", "id": "fc-2", "call_id": "call-2", "name": "write_motion", "arguments": ""}})}\n\n'
            f"event: response.function_call_arguments.done\n"
            f'data: {json.dumps({"type": "response.function_call_arguments.done", "item_id": "fc-2", "arguments": oversized_args})}\n\n'
        ).encode("utf-8"),
    ]
    cfg = {
        "url": "https://api.openai.com/v1",
        "apiKey": "sk-test",
        "modelId": "gpt-5",
    }
    req_payload = {
        "model": "gpt-5",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{"type": "function", "function": {"name": "write_motion", "parameters": {"type": "object"}}}],
    }

    for sse_payload in payloads:
        def _make_handler(body: bytes):
            def _handler(_request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)
            return _handler

        client = ChatCompletions(transport=httpx.MockTransport(_make_handler(sse_payload)))

        async def _consume(c: ChatCompletions = client) -> None:
            async for _ in c.stream(cfg, req_payload):
                pass

        with pytest.raises(ProjectError):
            asyncio.run(_consume())


def test_render_html_csp_reconstructs_validated_loopback_origin() -> None:
    from opendirector.application.motion.motion_web_render import build_web_motion_render_html

    html = build_web_motion_render_html(
        web={"html": '<div data-clip-id="a">Hi</div>', "css": ""},
        duration=2.0,
        fps=30,
        media_bindings=[],
        base_url="http://127.0.0.1:18000/extra/path?bad=;script-src%20*",
    )
    assert "img-src blob: data: http://127.0.0.1:18000;" in html
    assert "/extra/path" not in html
    assert "script-src%20*" not in html


def test_openai_search_url_matching_and_html_script_stripping() -> None:
    from opendirector.application.motion.motion_director_agent import _is_openai_api_url
    from opendirector.application.motion.motion_web_render import _strip_script_elements

    assert _is_openai_api_url("https://api.openai.com/v1") is True
    assert _is_openai_api_url("https://evil.example/api.openai.com/v1") is False
    assert _is_openai_api_url("https://api.openai.com.evil.example/v1") is False
    assert _is_openai_api_url("javascript://api.openai.com") is False

    deep_nested = "alert(deep)"
    for _ in range(20):
        deep_nested = f"<scr<script></script>ipt>{deep_nested}</script>"

    cleaned = _strip_script_elements(
        '<svg viewBox="0 0 100 100"><defs><linearGradient id="g"></linearGradient></defs></svg>'
        '<div data-clip-id="a">A &amp; B</div>'
        "<script>evil()</script >"
        '<SCRIPT type="text/javascript">x</script\t>'
        "<<script></script>script>alert(2)<</script>/script>"
        "<<script></script>script>alert(3)</script>"
        "<scr<script></script>ipt>alert(4)</scr<script></script>ipt>"
        + deep_nested
        + "<script>unclosed"
    )
    assert '<linearGradient id="g">' in cleaned
    assert '<div data-clip-id="a">A &amp; B</div>' in cleaned
    assert "<script" not in cleaned.lower()
    assert "</script" not in cleaned.lower()
    assert "evil()" not in cleaned
    assert "alert(2)" not in cleaned
    assert "alert(3)" not in cleaned
    assert "alert(4)" not in cleaned
    assert "alert(deep)" not in cleaned
    assert "unclosed" not in cleaned

    assert _strip_script_elements("\u0130<script>alert(1)</script>") == "\u0130"
    assert (
        _strip_script_elements('<script>var s = "\u0130";</script><div id="a">Hello</div>')
        == '<div id="a">Hello</div>'
    )


def test_motion_chat_requires_edit_lease_for_asset_writes_and_emits_asset_registered(tmp_path: Path, monkeypatch) -> None:
    from opendirector.agent.tools import AgentTools
    from opendirector.application.motion import motion_director_agent as mda
    from opendirector.application.motion.motion_web_render import motion_web_render_manager

    store = LocalProjects(tmp_path)
    projects, assets, pid, owner_session = _create_project_and_session(store)
    configs = ModelConfigs(store.repository)
    agent_cfg = configs.save("agent", "https://example.invalid/v1", "test-agent", "sk-agent")
    configs.save("image", "https://api.openai.com/v1", "gpt-image-1", "sk-img")

    png_bytes = _make_png_bytes((20, 140, 220))
    provider_calls = 0

    orig_gen = mda.generate_motion_image

    async def _mocked_gen_image(prompt: str, **kwargs):
        nonlocal provider_calls
        def _handler(_req: httpx.Request) -> httpx.Response:
            nonlocal provider_calls
            provider_calls += 1
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png_bytes).decode("ascii")}]})
        return await orig_gen(prompt, **{**kwargs, "transport": httpx.MockTransport(_handler)})

    monkeypatch.setattr(mda, "generate_motion_image", _mocked_gen_image)

    class _ImgAndComposeChat:
        def __init__(self) -> None:
            self.step = 0
            self.last_url = ""

        async def stream(self, _cfg, payload):
            self.step += 1
            if self.step == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-img-1",
                                "type": "function",
                                "function": {"name": "generate_image", "arguments": json.dumps({"prompt": "hero badge"})},
                            }
                        ],
                    },
                }
            elif self.step == 2:
                tool_msg = json.loads(payload["messages"][-1]["content"])
                if not tool_msg.get("ok"):
                    yield {
                        "type": "assistant_message",
                        "message": {"role": "assistant", "content": f"lease rejected: {tool_msg.get('errorCode')}"},
                    }
                    return
                self.last_url = tool_msg["url"]
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call-comp-1",
                                "type": "function",
                                "function": {
                                    "name": "replace_composition",
                                    "arguments": json.dumps(
                                        {
                                            "html": f'<div data-clip-id="hero"><img src="{self.last_url}" /></div>',
                                            "css": '[data-clip-id="hero"] { position:absolute; inset:0; }',
                                        }
                                    ),
                                },
                            }
                        ],
                    },
                }
            else:
                yield {"type": "assistant_message", "message": {"role": "assistant", "content": "done"}}

    app_unleased = create_app(store=store, chat_provider=_ImgAndComposeChat())
    with TestClient(app_unleased) as client:
        resp_no_lease = client.post(
            "/api/creation/motion/chat",
            headers={"X-OpenDirector-Request": "1", "X-OpenDirector-Session": str(uuid4())},
            json={"projectId": str(pid), "modelId": agent_cfg["id"], "messages": [{"role": "user", "content": "add badge"}]},
        )
        assert resp_no_lease.status_code == 200
        assert "session_expired" in resp_no_lease.text
        assert provider_calls == 0
        assert len(projects.snapshot(pid).assets) == 0

    app_leased = create_app(store=store, chat_provider=_ImgAndComposeChat())
    with TestClient(app_leased) as client:
        resp_ok = client.post(
            "/api/creation/motion/chat",
            headers={"X-OpenDirector-Request": "1", "X-OpenDirector-Session": owner_session},
            json={"projectId": str(pid), "modelId": agent_cfg["id"], "messages": [{"role": "user", "content": "add badge"}]},
        )
        assert resp_ok.status_code == 200
        sse_events = [json.loads(line[5:]) for line in resp_ok.text.splitlines() if line.startswith("data:")]
        assert any(ev.get("type") == "asset_registered" for ev in sse_events)
        web_ev = next(ev for ev in sse_events if ev.get("type") == "web_update")
        assert 'data-media-slot="motion-asset-' in web_ev["web"]["html"]
        assert provider_calls == 1
        snap_after = projects.snapshot(pid)
        assert len(snap_after.assets) == 1
        assert snap_after.assets[0].provenance.source == "manual"

        token = motion_web_render_manager.register_page("<!doctype html><html><body>ok</body></html>")
        page_resp = client.get(f"/api/creation/motion/render-page/{token}", headers=HEADERS)
        assert page_resp.status_code == 200
        assert page_resp.headers["content-security-policy"].startswith("sandbox allow-scripts allow-same-origin;")
        assert page_resp.headers["cache-control"] == "no-store"

        bad_inspect = client.post(
            "/api/creation/motion/inspect-frames",
            headers={**HEADERS, "Accept-Language": "en-US"},
            json={"web": {"baseWidth": "not-an-int", "html": "<div>x</div>"}},
        )
        assert bad_inspect.status_code == 200
        assert bad_inspect.json()["ok"] is False
        assert bad_inspect.json()["errorCode"] == "invalid_input"

        bad_render = client.post(
            "/api/creation/motion/render-jobs",
            headers={**HEADERS, "Accept-Language": "en-US"},
            json={"web": {"baseWidth": "not-an-int", "html": "<div>x</div>"}},
        )
        assert bad_render.status_code == 400

    tmp_mp4_dir = tmp_path / "stage-conflict-job"
    tmp_mp4_dir.mkdir(parents=True, exist_ok=True)
    fake_mp4 = tmp_mp4_dir / "out.mp4"
    fake_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")
    with motion_web_render_manager._lock:
        motion_web_render_manager._jobs["job-conflict-test"] = {
            "jobId": "job-conflict-test",
            "projectId": str(pid),
            "status": "done",
            "frame": 1,
            "totalFrames": 1,
            "percent": 100,
            "error": None,
            "errorCode": None,
            "outputPath": str(fake_mp4),
            "tmpDir": str(tmp_mp4_dir),
        }
    handle = uuid4()
    writer = assets.uploads.begin(pid, handle, owner_session, "existing.png", expected_kind="image")
    try:
        writer.write(png_bytes)
        writer.finish()
    finally:
        writer.abort()

    with TestClient(create_app(store=store)) as client:
        conflict_resp = client.post(
            "/api/creation/motion/render-jobs/job-conflict-test/stage-upload",
            headers={"X-OpenDirector-Request": "1", "X-OpenDirector-Session": owner_session},
            json={"projectId": str(pid), "handle": str(handle), "name": "different.mp4"},
        )
        assert conflict_resp.status_code == 409

    tools = AgentTools(projects, None, configs)
    skills_res = asyncio.run(tools.execute(pid, uuid4(), owner_session, "c1", "motion_skills", {}, [], None, execution_directory=tmp_path))
    assert isinstance(skills_res, dict)
    assert any(s["name"] == "motion-director" for s in skills_res["skills"])


def test_motion_director_search_language_and_honest_non_rollback_warning(tmp_path: Path, monkeypatch) -> None:
    from opendirector.application.motion import motion_director_agent as mda
    from opendirector.application.motion.motion_generation import MotionGeneration

    store = LocalProjects(tmp_path)
    configs = ModelConfigs(store.repository)
    agent_cfg = configs.save("agent", "https://example.invalid/v1", "test-agent", "sk-agent")

    seen_search_langs: list[str] = []

    async def _fake_search(q: str, *, language: str = "zh-CN", **kwargs):
        seen_search_langs.append(language)
        return {"ok": True, "provider": "fixture", "results": [{"title": q, "url": "https://example.org", "snippet": "ok"}]}

    monkeypatch.setattr(mda, "run_web_search", _fake_search)
    monkeypatch.setattr(
        mda,
        "inspect_web_motion_frames",
        lambda **kwargs: {
            "ok": True,
            "mode": "overview",
            "frameCount": 1,
            "frames": [{"time": 0.5, "activeClips": []}],
            "runtimeErrors": ["ReferenceError: badVar is not defined"],
        },
    )

    class _SearchAndBrokenScriptChat:
        def __init__(self) -> None:
            self.step = 0

        async def stream(self, _cfg, _payload):
            self.step += 1
            if self.step == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "ws-1",
                                "type": "function",
                                "function": {"name": "web_search", "arguments": json.dumps({"query": "水墨动画配色"})},
                            },
                            {
                                "id": "rc-1",
                                "type": "function",
                                "function": {
                                    "name": "replace_composition",
                                    "arguments": json.dumps(
                                        {
                                            "html": '<div data-clip-id="c1">水墨</div>',
                                            "css": '[data-clip-id="c1"]{position:absolute;inset:0;}',
                                            "script": "ctx.stage.dataset.v = String(ctx.t);",
                                        }
                                    ),
                                },
                            },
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
                                "id": "if-1",
                                "type": "function",
                                "function": {"name": "inspect_frames", "arguments": json.dumps({"mode": "overview"})},
                            }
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
                                "id": "ps-1",
                                "type": "function",
                                "function": {"name": "patch_script", "arguments": json.dumps({"script": "ctx.stage.dataset.v = '2';"})},
                            }
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "已完成水墨动效。"}
                yield {"type": "assistant_message", "message": {"role": "assistant", "content": "已完成水墨动效。"}}

    mg = MotionGeneration(configs, chat_provider=_SearchAndBrokenScriptChat())

    async def _collect():
        out = []
        async for ev in mda.stream_motion_director_chat(
            mg,
            messages=[{"role": "user", "content": "请制作一段水墨动效"}],
            model_id=agent_cfg["id"],
            language="en-US",
        ):
            out.append(ev)
        return out

    events = asyncio.run(_collect())
    assert seen_search_langs == ["zh-CN"]
    deltas = "".join(ev["text"] for ev in events if ev.get("type") == "delta")
    assert "当前没有可回滚的历史验收版本" in deltas
    assert "已自动回滚到上一版" not in deltas
    assert "Runtime script error detected" not in deltas


@pytest.mark.parametrize("transport", ["http", "agent-shell"])
def test_cli_motion_render_publishes_linked_result_to_source_motion_node(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    transport: str,
) -> None:
    try:
        find_chrome_binary()
        ffmpeg_bin = find_ffmpeg_binary()
    except ProjectError:
        pytest.skip("Chrome or FFmpeg unavailable")

    from hashlib import sha256
    import os
    import shutil
    import socket
    import sys
    from tempfile import TemporaryDirectory
    import uvicorn
    import opendirector
    from opendirector.agent import cli_transport
    from opendirector.agent.context import RunContext
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.tools import AgentTools

    ffprobe_bin = shutil.which("ffprobe")
    store = LocalProjects(tmp_path)
    projects, _assets, pid, session = _create_project_and_session(store)
    configs = ModelConfigs(store.repository)

    render_starts = 0
    orig_start_job = motion_web_render_manager.start_job

    def _counted_start_job(*args, **kwargs):
        nonlocal render_starts
        render_starts += 1
        return orig_start_job(*args, **kwargs)

    monkeypatch.setattr(motion_web_render_manager, "start_job", _counted_start_job)

    async def _invoke_cli(prefix: list[str], env: dict[str, str], cwd: Path, *args: str, expected_code: int = 0) -> dict:
        proc = await asyncio.create_subprocess_exec(
            *prefix,
            "--project",
            str(pid),
            *args,
            cwd=cwd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), 90)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        assert proc.returncode == expected_code, (proc.returncode, stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace"))
        return json.loads(stdout.decode("utf-8"))

    async def _exercise_e2e_flow(prefix: list[str], env: dict[str, str], cwd: Path) -> None:
        logo_file = cwd / "brand-logo.png"
        logo_file.write_bytes(_make_png_bytes((76, 125, 245), (160, 160)))
        imp = await _invoke_cli(prefix, env, cwd, "asset", "import", "brand-logo.png", "--kind", "image")
        logo_asset_id = imp["assetId"]
        snap0 = await _invoke_cli(prefix, env, cwd, "project", "show")
        logo_asset = next(a for a in snap0["assets"] if a["id"] == logo_asset_id)
        logo_ref = {
            "assetId": logo_asset["id"],
            "revision": logo_asset["revision"],
            "fingerprint": logo_asset["fingerprint"],
            "kind": "image",
        }

        editor_id = str(uuid4())
        motion_item_id = str(uuid4())
        ed_doc = {
            "id": editor_id,
            "projectId": str(pid),
            "kind": "motion",
            "data": {
                "width": 640,
                "height": 360,
                "fps": 10,
                "duration": 1.0,
                "inputs": [
                    {
                        "id": "slot-logo",
                        "title": "brand-logo.png",
                        "asset": logo_ref,
                    }
                ],
                "web": {
                    "version": 1,
                    "baseWidth": 640,
                    "baseHeight": 360,
                    "theme": {"background": "#0B1120", "accentColor": "#4C7DF5", "textColor": "#FFFFFF"},
                    "html": (
                        '<div data-clip-id="card" data-track="motion" data-start="0" data-end="1.0" '
                        'style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;gap:16px">'
                        '<img data-clip-id="logo" data-track="motion" data-media-slot="slot-logo" '
                        'style="width:72px;height:72px;object-fit:contain" />'
                        '<h1 data-clip-id="headline" data-track="text" data-editable="text" '
                        'style="font-size:36px;color:#FFFFFF;margin:0">OpenDirector CLI</h1>'
                        "</div>"
                    ),
                    "css": "",
                    "script": "ctx.stage.style.opacity = String(0.6 + 0.4 * Math.min(1, ctx.t));",
                },
            },
        }
        created_ed = await _invoke_cli(prefix, env, cwd, "editor", "create", "--document", json.dumps(ed_doc))
        assert created_ed["status"] == "applied"

        shown_motion = await _invoke_cli(
            prefix,
            env,
            cwd,
            "canvas",
            "show",
            "--item",
            json.dumps(
                {
                    "id": motion_item_id,
                    "projectId": str(pid),
                    "kind": "motion",
                    "title": "Brand Intro",
                    "position": {"x": 120.0, "y": 80.0},
                    "width": 352.0,
                    "height": 198.0,
                    "binding": {
                        "role": "editor",
                        "objectRef": {"objectType": "editor_document", "id": editor_id, "kind": "motion"},
                    },
                }
            ),
        )
        assert shown_motion["status"] == "applied"

        publish_op = str(uuid4())
        published = await _invoke_cli(
            prefix,
            env,
            cwd,
            "--operation-id",
            publish_op,
            "motion",
            "render",
            "--publish-item-id",
            motion_item_id,
            "--title",
            "Brand Intro Linked.mp4",
            "--output",
            "linked-copy.mp4",
        )
        assert published["status"] == "applied"
        assert render_starts == 1
        assert published["sourceItemId"] == motion_item_id
        assert published["sourceEditorId"] == editor_id
        output_item_id = published["outputItemId"]
        published_asset_id = published["assetId"]
        exec_doc_id = published["executionDocumentId"]
        assert output_item_id != motion_item_id
        assert exec_doc_id != editor_id

        geom = next(item for item in published["canvasItems"] if item["id"] == output_item_id)
        assert geom["kind"] == "video"
        assert geom["visible"] is True
        assert geom["coordinateSpace"] == "canvas"
        assert geom["position"] == {"x": 572.0, "y": 80.0}
        assert geom["width"] == 352.0
        assert geom["height"] == 198.0

        local_mp4 = cwd / "linked-copy.mp4"
        assert local_mp4.is_file() and local_mp4.stat().st_size > 256
        if ffprobe_bin:
            probe = subprocess.run(
                [
                    ffprobe_bin,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=width,height",
                    "-of",
                    "json",
                    str(local_mp4),
                ],
                check=True,
                capture_output=True,
                timeout=15,
            )
            stream_info = json.loads(probe.stdout)["streams"][0]
            assert (stream_info["width"], stream_info["height"]) == (640, 360)
        assert ffmpeg_bin

        persisted = CreationProjects(LocalProjects(tmp_path)).snapshot(pid)
        out_item = next(item for item in persisted.canvasItems if str(item.id) == output_item_id)
        assert out_item.kind == "video"
        assert out_item.title == "Brand Intro Linked.mp4"
        assert out_item.binding.role == "material"
        assert str(out_item.binding.objectRef.assetId) == published_asset_id

        out_asset = next(asset for asset in persisted.assets if str(asset.id) == published_asset_id)
        assert out_asset.fingerprint == "sha256:" + sha256(local_mp4.read_bytes()).hexdigest()
        assert out_asset.provenance.source == "rendered"
        assert str(out_asset.provenance.sourceItemId) == motion_item_id
        assert str(out_asset.provenance.editorDocumentId) == exec_doc_id
        assert out_asset.provenance.editorRevision == 1
        assert [str(ref.assetId) for ref in out_asset.provenance.sources] == [logo_asset_id]

        exec_doc = next(doc for doc in persisted.editorDocuments if str(doc.id) == exec_doc_id)
        orig_doc = next(doc for doc in persisted.editorDocuments if str(doc.id) == editor_id)
        assert exec_doc.kind == "motion"
        assert exec_doc.revision == 1
        assert exec_doc.inputConnections == ()
        assert exec_doc.data == orig_doc.data

        replayed = await _invoke_cli(
            prefix,
            env,
            cwd,
            "--operation-id",
            publish_op,
            "motion",
            "render",
            "--publish-item-id",
            motion_item_id,
            "--title",
            "Brand Intro Linked.mp4",
            "--output",
            "linked-copy.mp4",
        )
        assert replayed["commandId"] == published["commandId"]
        if transport == "http":
            assert replayed["replayed"] is True
        assert replayed["outputItemId"] == output_item_id
        assert replayed["assetId"] == published_asset_id
        assert render_starts == 1
        assert len(CreationProjects(LocalProjects(tmp_path)).snapshot(pid).assets) == 2

        conflict = await _invoke_cli(
            prefix,
            env,
            cwd,
            "--operation-id",
            publish_op,
            "motion",
            "render",
            "--publish-item-id",
            motion_item_id,
            "--title",
            "Different Title.mp4",
            expected_code=1,
        )
        assert conflict["error"]
        assert render_starts == 1

        locked = await _invoke_cli(
            prefix,
            env,
            cwd,
            "canvas",
            "update",
            "--item-id",
            motion_item_id,
            "--locked",
            "true",
            "--expected-version",
            f"canvas_item:{motion_item_id}:1",
        )
        assert locked["status"] == "applied"

        blocked = await _invoke_cli(
            prefix,
            env,
            cwd,
            "--operation-id",
            str(uuid4()),
            "motion",
            "render",
            "--publish-item-id",
            motion_item_id,
            expected_code=1,
        )
        assert blocked["code"] == "role_restricted"
        assert render_starts == 1
        assert len(CreationProjects(LocalProjects(tmp_path)).snapshot(pid).assets) == 2
        return publish_op, motion_item_id, output_item_id, published_asset_id

    base_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("OPENDIRECTOR_") or k in {"OPENDIRECTOR_CHROME_BIN", "OPENDIRECTOR_FFMPEG_BIN"}
    }
    base_env["PYTHONPATH"] = str(Path(opendirector.__file__).resolve().parents[1])

    async def _run_http() -> None:
        store.release(session)
        work = tmp_path / "cli-http-work"
        work.mkdir()
        env = dict(base_env)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            host, port = listener.getsockname()
            env["OPENDIRECTOR_API_URL"] = f"http://{host}:{port}"
            app = create_app(store)
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        if serving.done():
                            await serving
                            pytest.fail("API exited before listening")
                        await asyncio.sleep(0.02)
                await _exercise_e2e_flow([sys.executable, "-m", "opendirector.cli"], env, work)
            finally:
                server.should_exit = True
                await asyncio.wait_for(serving, 10)

    async def _run_agent_shell() -> None:
        with store.transaction() as db:
            directory, _, _ = projects._load(db, pid)
        turn = uuid4()
        work = directory / "agent-runs" / str(turn) / "work"
        work.mkdir(parents=True)
        run = RunContext(
            runtime="codex",
            project_id=pid,
            turn_id=turn,
            session=session,
            directory=directory,
            config=None,
            messages=[],
            selected_skills=[],
        )
        gateway = ToolGateway(AgentTools(projects, None, configs), run)
        gateway.execution_directory = work
        queue: asyncio.Queue = asyncio.Queue()
        saved_env = dict(os.environ)
        os.environ.clear()
        os.environ.update(base_env)
        try:
            with TemporaryDirectory(prefix="od-motion-", dir=None if os.name == "nt" else "/tmp") as temporary:
                async with cli_transport.turn_environment(work, gateway, queue, temporary) as env:
                    env["OPENDIRECTOR_API_URL"] = "http://127.0.0.1:1"
                    launcher = work / ".opendirector-bin" / ("opendirector.cmd" if os.name == "nt" else "opendirector")
                    prefix = [os.environ["COMSPEC"], "/d", "/c", str(launcher)] if os.name == "nt" else [str(launcher)]
                    publish_op, motion_item_id, output_item_id, published_asset_id = await _exercise_e2e_flow(prefix, env, work)
            turn2 = uuid4()
            work2 = directory / "agent-runs" / str(turn2) / "work"
            work2.mkdir(parents=True)
            run2 = RunContext(
                runtime="codex",
                project_id=pid,
                turn_id=turn2,
                session=session,
                directory=directory,
                config=None,
                messages=[],
                selected_skills=[],
            )
            gateway2 = ToolGateway(AgentTools(projects, None, configs), run2)
            gateway2.execution_directory = work2
            queue2: asyncio.Queue = asyncio.Queue()
            with TemporaryDirectory(prefix="od-motion-t2-", dir=None if os.name == "nt" else "/tmp") as temporary2:
                async with cli_transport.turn_environment(work2, gateway2, queue2, temporary2) as env2:
                    env2["OPENDIRECTOR_API_URL"] = "http://127.0.0.1:1"
                    launcher2 = work2 / ".opendirector-bin" / ("opendirector.cmd" if os.name == "nt" else "opendirector")
                    prefix2 = [os.environ["COMSPEC"], "/d", "/c", str(launcher2)] if os.name == "nt" else [str(launcher2)]
                    cross_turn_replay = await _invoke_cli(
                        prefix2,
                        env2,
                        work2,
                        "--operation-id",
                        publish_op,
                        "motion",
                        "render",
                        "--publish-item-id",
                        motion_item_id,
                        "--title",
                        "Brand Intro Linked.mp4",
                        "--output",
                        "turn2-copy.mp4",
                    )
                    assert cross_turn_replay["replayed"] is True
                    assert cross_turn_replay["outputItemId"] == output_item_id
                    assert cross_turn_replay["assetId"] == published_asset_id
                    assert (work2 / "turn2-copy.mp4").is_file()
                    assert render_starts == 1
        finally:
            os.environ.clear()
            os.environ.update(saved_env)

    asyncio.run(_run_http() if transport == "http" else _run_agent_shell())


def test_publish_rendered_motion_mp4_partial_retry_validates_asset_identity(tmp_path: Path):
    from uuid import uuid5

    from opendirector.application.creation.creation_canvas import CreationCanvas
    from opendirector.application.creation.creation_media_publication import publish_rendered_motion_mp4

    ffmpeg_bin = find_ffmpeg_binary()
    if not ffmpeg_bin:
        pytest.skip("FFmpeg is required for MP4 fixture generation")

    mp4_a = tmp_path / "render-a.mp4"
    mp4_b = tmp_path / "render-b.mp4"
    for target, color in ((mp4_a, "0x1E40AF"), (mp4_b, "0x991B1B")):
        subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s=320x180:r=10:d=0.5",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(target),
            ],
            check=True,
            capture_output=True,
            timeout=20,
        )

    store = LocalProjects(tmp_path / "store")
    projects, _assets, pid, session = _create_project_and_session(store)
    editor_id = uuid4()
    motion_item_id = uuid4()
    assert (
        projects.execute(
            parse_command(
                {
                    "commandId": uuid4(),
                    "projectId": pid,
                    "type": "editor.create",
                    "payload": {
                        "document": {
                            "id": editor_id,
                            "projectId": pid,
                            "kind": "motion",
                            "data": {
                                "width": 640,
                                "height": 360,
                                "fps": 10,
                                "duration": 0.5,
                                "web": {
                                    "version": 1,
                                    "baseWidth": 640,
                                    "baseHeight": 360,
                                    "theme": {"background": "#0B1120", "accentColor": "#4C7DF5", "textColor": "#FFFFFF"},
                                    "html": '<h1 data-clip-id="h1" data-track="text">Retry Check</h1>',
                                    "css": "",
                                },
                            },
                        }
                    },
                }
            ),
            session=session,
        ).status
        == "applied"
    )
    assert (
        projects.execute(
            parse_command(
                {
                    "commandId": uuid4(),
                    "projectId": pid,
                    "type": "canvas.show",
                    "payload": {
                        "item": {
                            "id": motion_item_id,
                            "projectId": pid,
                            "kind": "motion",
                            "title": "Retry Motion",
                            "position": {"x": 40.0, "y": 40.0},
                            "width": 352.0,
                            "height": 198.0,
                            "binding": {
                                "role": "editor",
                                "objectRef": {"objectType": "editor_document", "id": editor_id, "kind": "motion"},
                            },
                        }
                    },
                }
            ),
            session=session,
        ).status
        == "applied"
    )

    command_id = uuid4()
    canvas = CreationCanvas(projects)
    handle = uuid5(command_id, "motion-upload")
    import_command_id = uuid5(command_id, "motion-import")
    canvas.assets.stage_output(pid, handle, "Retry Motion.mp4", mp4_a, expected_kind="video")
    imp_receipt = canvas.assets.register(
        parse_command(
            {
                "commandId": import_command_id,
                "projectId": pid,
                "type": "asset.import",
                "payload": {
                    "uploadHandle": handle,
                    "name": "Retry Motion.mp4",
                    "expectedKind": "video",
                },
            }
        ),
        session=session,
        trusted_upload=True,
    )
    assert imp_receipt.status == "applied"

    with pytest.raises(ProjectError) as stale:
        publish_rendered_motion_mp4(
            projects, pid, item_id=motion_item_id, expected_editor_revision=999,
            mp4_path=mp4_a, command_id=uuid4(), session=session,
        )
    assert stale.value.code == "revision_conflict"

    with pytest.raises(ProjectError) as diff_file_err:
        publish_rendered_motion_mp4(
            projects,
            pid,
            item_id=motion_item_id,
            mp4_path=mp4_b,
            command_id=command_id,
            title="Retry Motion.mp4",
            session=session,
        )
    assert diff_file_err.value.code == "command_conflict"
    assert diff_file_err.value.status == 409

    with pytest.raises(ProjectError) as diff_title_err:
        publish_rendered_motion_mp4(
            projects,
            pid,
            item_id=motion_item_id,
            mp4_path=mp4_a,
            command_id=command_id,
            title="Different Title.mp4",
            session=session,
        )
    assert diff_title_err.value.code == "command_conflict"
    assert diff_title_err.value.status == 409

    completed_receipt, meta = publish_rendered_motion_mp4(
        projects,
        pid,
        item_id=motion_item_id,
        mp4_path=mp4_a,
        command_id=command_id,
        title="Retry Motion.mp4",
        session=session,
    )
    assert completed_receipt.status == "applied"
    assert meta["outputItemId"] == str(uuid5(command_id, "motion-output"))


def test_partial_websocket_frame_can_be_stopped_without_waiting_for_timeout():
    left, right = socket.socketpair()
    ws = _LoopbackWebSocket.__new__(_LoopbackWebSocket)
    ws._sock = left
    ws._buf = bytearray()
    ws._timeout = 30
    waiting = threading.Event()
    ws._check = waiting.set
    closed = threading.Event()

    def receive():
        try:
            ws.recv_text()
        except (RuntimeError, ValueError, OSError):
            closed.set()

    with right:
        right.sendall(b'\x81')
        reader = threading.Thread(target=receive, daemon=True)
        reader.start()
        assert waiting.wait(1)
        ws.close()
        reader.join(0.9)
        assert closed.is_set() and not reader.is_alive()
