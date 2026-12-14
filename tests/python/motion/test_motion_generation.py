from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.cpu
from fastapi import FastAPI
from fastapi.testclient import TestClient

from opendirector.application.motion import motion_skills
from opendirector.application.motion.motion_web_edit import (
    _sanitize_html_fragment,
    sanitize_web_doc,
)
from opendirector.application.motion.motion_generation import MotionGeneration
from opendirector.application.motion.motion_web_render import (
    build_web_motion_render_html,
    find_chrome_binary,
    find_ffmpeg_binary,
    render_web_motion_mp4_sync,
)
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.chat_completions import ChatCompletions, chat_payload
from opendirector_api.localization import localized_error_for_language
from opendirector_api.motion import motion_routes


def test_chat_payload_uses_max_completion_tokens_for_openai_gpt5():
    openai_payload = chat_payload(
        {"modelId": "gpt-5.6-luna", "url": "https://api.openai.com/v1"},
        [{"role": "user", "content": "hi"}],
        "auto",
        max_tokens=1024,
    )
    assert openai_payload["max_completion_tokens"] == 1024
    assert "max_tokens" not in openai_payload

    generic_payload = chat_payload(
        {"modelId": "qwen3-coder", "url": "https://api.example.com/v1"},
        [{"role": "user", "content": "hi"}],
        "auto",
        max_tokens=2048,
    )
    assert generic_payload["max_tokens"] == 2048
    assert "max_completion_tokens" not in generic_payload


def test_deepseek_thinking_reserves_reasoning_token_headroom():
    ds_cfg = {"modelId": "deepseek-flash", "url": "https://api.deepseek.com/v1"}
    default_payload = chat_payload(ds_cfg, [{"role": "user", "content": "hi"}], "auto")
    assert default_payload["thinking"] == {"type": "enabled"}
    assert default_payload["reasoning_effort"] == "high"
    assert default_payload["max_tokens"] == 8192
    assert "max_completion_tokens" not in default_payload

    auto_payload = chat_payload(ds_cfg, [{"role": "user", "content": "hi"}], "auto", reserve_reasoning=True)
    assert auto_payload["max_tokens"] == 32768

    high_payload = chat_payload(
        ds_cfg,
        [{"role": "user", "content": "hi"}],
        "high",
        max_tokens=8192,
        reserve_reasoning=True,
    )
    assert high_payload["reasoning_effort"] == "max"
    assert high_payload["max_tokens"] == 57344

    low_payload = chat_payload(
        ds_cfg,
        [{"role": "user", "content": "hi"}],
        "low",
        max_tokens=8192,
        reserve_reasoning=True,
    )
    assert low_payload["reasoning_effort"] == "low"
    assert low_payload["max_tokens"] == 24576


def test_chat_completions_stream_handles_empty_finish_reason_and_length_errors():
    cfg = {"modelId": "deepseek-flash", "url": "https://api.deepseek.com/v1", "apiKey": "k"}

    def ok_handler(request):
        body = (
            'data: {"choices":[{"delta":{"reasoning_content":"plan"},"finish_reason":""}]}\n\n'
            'data: {"choices":[{"delta":{"content":"hello"},"finish_reason":""}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            'data: [DONE]\n\n'
        )
        return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})

    async def collect(handler):
        provider = ChatCompletions(httpx.MockTransport(handler))
        return [
            ev
            async for ev in provider.stream(
                cfg,
                {"model": "deepseek-flash", "messages": [], "stream": True, "max_tokens": 8192},
            )
        ]

    events = asyncio.run(collect(ok_handler))
    assert events == [{"type": "thinking"}, {"type": "delta", "text": "hello"}]

    def thinking_exhausted_handler(request):
        body = (
            'data: {"choices":[{"delta":{"reasoning_content":"long thought"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n'
            'data: [DONE]\n\n'
        )
        return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})

    with pytest.raises(ProjectError) as exc_thinking:
        asyncio.run(collect(thinking_exhausted_handler))
    assert exc_thinking.value.status == 502
    assert exc_thinking.value.code == "chat_thinking_length_limit"
    en_msg = localized_error_for_language(
        "en-US", chinese=str(exc_thinking.value), status=502, code=exc_thinking.value.code
    )
    assert "reasoning exhausted" in en_msg

    def output_truncated_handler(request):
        body = (
            'data: {"choices":[{"delta":{"content":"partial"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n'
            'data: [DONE]\n\n'
        )
        return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})

    with pytest.raises(ProjectError) as exc_output:
        asyncio.run(collect(output_truncated_handler))
    assert exc_output.value.code == "chat_output_length_limit"
    en_out = localized_error_for_language(
        "en-US", chinese=str(exc_output.value), status=502, code=exc_output.value.code
    )
    assert "truncated" in en_out


def test_web_motion_html_sanitizer_strips_unsafe_tags_and_attrs():
    dirty = (
        '<div data-clip-id="t1" onclick="alert(1)" data-track="text">Hello</div>'
        '<script>evil()</script><iframe src="https://bad.example"></iframe>'
        '<a href="javascript:alert(2)">link</a>'
    )
    clean = _sanitize_html_fragment(dirty)
    assert "<script" not in clean.lower()
    assert "<iframe" not in clean.lower()
    assert "onclick" not in clean.lower()
    assert "javascript:" not in clean.lower()
    assert 'data-clip-id="t1"' in clean

    doc = sanitize_web_doc(
        {
            "baseWidth": 1920,
            "baseHeight": 1080,
            "theme": {
                "background": "#090e1a",
                "accentColor": "not-a-color",
                "textColor": "#f4f7fc",
            },
            "html": dirty,
            "css": ".t1 { color: var(--ink); }",
            "overrides": {
                "t1": {"scale": 10.0, "dx": 50, "enterEffect": "flip-3d"},
            },
        }
    )
    assert doc["theme"]["background"] == "#090E1A"
    assert doc["theme"]["accentColor"] == "#D6A85A"
    assert doc["overrides"]["t1"]["scale"] == 5.0
    assert doc["overrides"]["t1"]["dx"] == 50.0
    assert doc["overrides"]["t1"]["enterEffect"] == "flip-3d"


def test_web_motion_director_skills_and_streaming_tools(tmp_path: Path, monkeypatch):
    custom_root = tmp_path / ".opendirector" / "motion-skills" / "aurora-promo"
    custom_root.mkdir(parents=True)
    (custom_root / "SKILL.md").write_text(
        "---\nname: aurora-promo\ndescription: Aurora glass promo directing rules\n---\n# Aurora Promo\nUse #090E1A and crisp wipe-up.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(motion_skills, "data_root", lambda: tmp_path)

    found = motion_skills.public_motion_skills()
    names = [s["name"] for s in found]
    assert "aurora-promo" in names
    assert "motion-director" in names
    assert motion_skills.read_motion_skill("aurora-promo")["ok"] is True
    assert motion_skills.read_motion_skill("aurora-promo", "../../etc/passwd")["ok"] is False

    director_meta = next(s for s in found if s["name"] == "motion-director")
    assert "references/visual-craft-and-choreography.md" in director_meta["files"]
    assert "references/web-motion-cookbook.md" in director_meta["files"]
    director_doc = motion_skills.read_motion_skill("motion-director")
    assert director_doc["ok"] is True
    assert "CONSULT vs EXECUTE" in director_doc["content"]
    assert "Focused Verification, Revisions & Delivery" in director_doc["content"]
    cookbook = motion_skills.read_motion_skill("motion-director", "references/web-motion-cookbook.md")
    assert cookbook["ok"] is True
    assert "data-clip-id" in cookbook["content"]

    step_calls = {"count": 0}

    class FakeWebDirectorChat:
        async def stream(self, config, payload):
            step_calls["count"] += 1
            assert payload.get("tools")
            if step_calls["count"] == 1:
                sys_prompt = payload["messages"][0]["content"]
                assert "SKILL: motion-director (LOADED BY DEFAULT)" in sys_prompt
                assert "CONSULT vs EXECUTE" in sys_prompt
                assert "`aurora-promo`" in sys_prompt
                assert "SKILL: aurora-promo (LOADED BY DEFAULT)" not in sys_prompt
            yield {"type": "thinking"}
            if step_calls["count"] == 1:
                tool_calls = [
                    {
                        "id": "call_skill_1",
                        "type": "function",
                        "function": {
                            "name": "read_motion_skill",
                            "arguments": json.dumps({"name": "aurora-promo"}),
                        },
                    },
                    {
                        "id": "call_comp_2",
                        "type": "function",
                        "function": {
                            "name": "replace_composition",
                            "arguments": json.dumps(
                                {
                                    "duration": 8.0,
                                    "theme": {
                                        "background": "#090E1A",
                                        "backgroundGradientTo": "#131D35",
                                        "accentColor": "#38BDF8",
                                        "textColor": "#F8FAFC",
                                    },
                                    "html": (
                                        '<div class="vid" data-clip-id="vid-1" data-track="video" data-media-kind="video" data-media-index="0" data-name="Promo Footage" data-start="0">'
                                        '<video data-media-index="0" muted playsinline preload="auto"></video></div>'
                                        '<h1 class="hero" data-clip-id="title-1" data-track="text" data-editable="text" data-name="Hero Title" data-start="0.2" data-enter="wipe-up">2026 Aurora</h1>'
                                        '<div class="glass" data-clip-id="card-1" data-track="motion" data-name="Glass KPI" data-start="0.4" data-enter="flip-3d">99.4%</div>'
                                    ),
                                    "css": ".hero { position:absolute; left:120px; top:380px; font-size:120px; color:var(--ink); }",
                                }
                            ),
                        },
                    },
                    {
                        "id": "call_patch_3",
                        "type": "function",
                        "function": {
                            "name": "patch_clips",
                            "arguments": json.dumps(
                                {
                                    "patches": [
                                        {"id": "title-1", "text": "2026 Aurora Launch", "scale": 1.1}
                                    ]
                                }
                            ),
                        },
                    },
                ]
                yield {
                    "type": "assistant_message",
                    "message": {"role": "assistant", "content": None, "tool_calls": tool_calls},
                }
            else:
                yield {"type": "delta", "text": "已按极光玻璃美学编排完成。"}
                yield {
                    "type": "assistant_message",
                    "message": {"role": "assistant", "content": "已按极光玻璃美学编排完成。"},
                }

    configs = ModelConfigs(tmp_path)
    created = configs.save("agent", "https://api.deepseek.com/v1", "deepseek-flash", "sk-test")
    service = MotionGeneration(configs, FakeWebDirectorChat())
    app = FastAPI()
    app.include_router(motion_routes(service))
    client = TestClient(app)

    skills_resp = client.get("/api/creation/motion/skills")
    assert skills_resp.status_code == 200
    assert any(s["name"] == "aurora-promo" for s in skills_resp.json()["skills"])

    chat_resp = client.post(
        "/api/creation/motion/chat",
        json={
            "messages": [{"role": "user", "content": "按极光玻璃风格做一段 8 秒片头"}],
            "modelId": created["id"],
            "language": "zh-CN",
            "duration": 6.0,
        },
    )
    assert chat_resp.status_code == 200
    events = [
        json.loads(line[6:])
        for line in chat_resp.text.splitlines()
        if line.startswith("data: ")
    ]
    event_types = [e["type"] for e in events]
    assert "thinking" in event_types
    assert event_types.count("tool_start") == 3
    assert event_types.count("tool_end") == 3
    assert "web_update" in event_types
    assert "delta" in event_types
    assert events[-1]["type"] == "done"
    assert events[-1]["toolCount"] == 3
    assert events[-1]["webUpdated"] is True

    last_web_evt = [e for e in events if e["type"] == "web_update"][-1]
    assert last_web_evt["duration"] == 8.0
    assert last_web_evt["web"]["theme"]["accentColor"] == "#38BDF8"
    assert 'data-clip-id="vid-1"' in last_web_evt["web"]["html"]
    assert last_web_evt["web"]["overrides"]["title-1"]["text"] == "2026 Aurora Launch"
    assert last_web_evt["web"]["overrides"]["title-1"]["scale"] == 1.1


def test_web_motion_headless_chrome_ffmpeg_render_mp4(tmp_path: Path):
    try:
        find_chrome_binary()
        find_ffmpeg_binary()
    except ProjectError:
        pytest.skip("Local Chrome or FFmpeg not available")

    web = {
        "version": 1,
        "baseWidth": 640,
        "baseHeight": 360,
        "theme": {
            "background": "#090E1A",
            "backgroundGradientTo": "#131D35",
            "accentColor": "#E0B354",
            "textColor": "#F4F7FC",
        },
        "html": (
            '<div class="glass" data-clip-id="card" data-track="motion" data-start="0" data-enter="flip-3d" data-enter-dur="0.4">'
            '<h1 data-clip-id="title" data-track="text" data-editable="text" data-start="0" data-enter="wipe-up" data-enter-dur="0.35">2026 WEB MOTION</h1>'
            "</div>"
        ),
        "css": (
            ".glass { position:absolute; inset:48px; border-radius:20px; display:flex; align-items:center; justify-content:center;"
            " background:rgba(255,255,255,0.08); border:1px solid rgba(255,255,255,0.18); backdrop-filter:blur(16px); }"
            "h1 { margin:0; font-size:46px; font-weight:800; color:var(--accent); }"
        ),
        "script": "",
        "overrides": {"title": {"dx": 10, "scale": 1.05}},
    }

    html_doc = build_web_motion_render_html(web=web, duration=0.6, fps=10, media_bindings=[])
    assert "window.__OD_MOTION__" in html_doc
    assert "2026 WEB MOTION" in html_doc

    out_mp4 = tmp_path / "web_motion_test.mp4"
    raw = asyncio.run(
        render_web_motion_mp4_sync(
            web=web,
            width=640,
            height=360,
            fps=10,
            duration=0.6,
            media_bindings=[],
            audio_sources=[],
            audio_volume=1.0,
            video_audio_volume=1.0,
        )
    )
    out_mp4.write_bytes(raw)
    assert out_mp4.is_file()
    assert len(raw) > 2000
    assert b"ftyp" in raw[:32]

    ffprobe_res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,width,height",
            "-of",
            "json",
            str(out_mp4),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(ffprobe_res.stdout)
    stream = info["streams"][0]
    assert stream["codec_name"] == "h264"
    assert stream["width"] == 640
    assert stream["height"] == 360


def test_openai_gpt5_gpt6_tools_use_responses_api_and_stream_progress():
    captured_requests: list[tuple[str, dict]] = []

    def responses_handler(request: httpx.Request):
        body_json = json.loads(request.content.decode("utf-8"))
        captured_requests.append((str(request.url), body_json))
        sse = (
            'event: response.output_item.added\n'
            'data: {"type":"response.output_item.added","item":{"type":"reasoning","id":"rs_1"}}\n\n'
            'event: response.output_item.added\n'
            'data: {"type":"response.output_item.added","item":{"type":"function_call","id":"fc_1","call_id":"call_oai_1","name":"replace_composition","arguments":""}}\n\n'
            'event: response.function_call_arguments.delta\n'
            'data: {"type":"response.function_call_arguments.delta","item_id":"fc_1","delta":"{\\"html\\":\\"<h1 data-clip-id=\\\\\\"t1\\\\\\">Hi</h1>\\",\\"css\\":\\"h1{color:red}\\"}"}\n\n'
            'event: response.function_call_arguments.done\n'
            'data: {"type":"response.function_call_arguments.done","item_id":"fc_1","arguments":"{\\"html\\":\\"<h1 data-clip-id=\\\\\\"t1\\\\\\">Hi</h1>\\",\\"css\\":\\"h1{color:red}\\"}"}\n\n'
            'event: response.output_item.done\n'
            'data: {"type":"response.output_item.done","item":{"type":"function_call","id":"fc_1","call_id":"call_oai_1","name":"replace_composition","arguments":"{\\"html\\":\\"<h1 data-clip-id=\\\\\\"t1\\\\\\">Hi</h1>\\",\\"css\\":\\"h1{color:red}\\"}"}}\n\n'
            'event: response.completed\n'
            'data: {"type":"response.completed","response":{"status":"completed","output":[]}}\n\n'
        )
        return httpx.Response(200, text=sse, headers={"Content-Type": "text/event-stream"})

    cfg = {"modelId": "gpt-6.2-astra", "url": "https://api.openai.com/v1", "apiKey": "sk-oai"}
    payload = chat_payload(
        cfg,
        [
            {"role": "system", "content": "System director rules"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Build opener"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,abc"}},
                ],
            },
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_prev",
                        "type": "function",
                        "function": {"name": "inspect_scene", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_prev", "content": '{"ok":true}'},
        ],
        "low",
        max_tokens=4096,
    )
    payload["tools"] = [
        {
            "type": "function",
            "function": {
                "name": "replace_composition",
                "description": "Replace web composition",
                "parameters": {"type": "object", "properties": {"html": {"type": "string"}}},
            },
        }
    ]
    payload["tool_choice"] = "auto"

    async def collect():
        provider = ChatCompletions(httpx.MockTransport(responses_handler))
        return [ev async for ev in provider.stream(cfg, payload)]

    events = asyncio.run(collect())
    assert len(captured_requests) == 1
    req_url, req_body = captured_requests[0]
    assert req_url == "https://api.openai.com/v1/responses"
    assert req_body["instructions"] == "System director rules"
    assert req_body["reasoning"] == {"effort": "low"}
    assert req_body["max_output_tokens"] == 4096
    assert req_body["store"] is False
    assert req_body["tools"][0]["name"] == "replace_composition"
    assert req_body["input"][0]["content"][1] == {"type": "input_image", "image_url": "data:image/jpeg;base64,abc"}
    assert req_body["input"][1]["type"] == "function_call"
    assert req_body["input"][2]["type"] == "function_call_output"

    assert any(ev["type"] == "thinking" for ev in events)
    assert any(ev["type"] == "tool_call_delta" and ev["name"] == "replace_composition" for ev in events)
    assistant_ev = next(ev for ev in events if ev["type"] == "assistant_message")
    assert assistant_ev["message"]["tool_calls"][0]["id"] == "call_oai_1"
    assert assistant_ev["message"]["tool_calls"][0]["function"]["name"] == "replace_composition"


def test_chat_completions_tool_call_delta_and_generation_error_sse_no_crash(tmp_path: Path):
    from opendirector.domain.generation import GenerationError, GenerationFailure

    def ds_tool_handler(request: httpx.Request):
        body = (
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_ds_1","type":"function","function":{"name":"replace_composition","arguments":""}}]},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"{\\"html\\":\\"<h1>Hi</h1>\\",\\"css\\":\\"\\"}"}}]},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}\n\n'
            'data: [DONE]\n\n'
        )
        return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})

    async def run_stream(cfg):
        provider = ChatCompletions(httpx.MockTransport(ds_tool_handler))
        return [
            ev
            async for ev in provider.stream(
                cfg,
                {"model": cfg["modelId"], "messages": [], "stream": True, "tools": [{"type": "function", "function": {"name": "replace_composition"}}]},
            )
        ]

    generic_events = asyncio.run(run_stream({"modelId": "qwen3", "url": "https://api.example.com/v1", "apiKey": "k"}))
    assert any(ev["type"] == "tool_call_delta" and ev["id"] == "call_ds_1" for ev in generic_events)
    generic_msg = next(ev["message"] for ev in generic_events if ev["type"] == "assistant_message")
    assert "reasoning_content" not in generic_msg

    assert all(s["name"] != "motion-design" for s in motion_skills.public_motion_skills())

    class FailingChat:
        async def stream(self, config, payload):
            assert "motion-design" not in payload["messages"][0]["content"]
            raise GenerationError(
                GenerationFailure(
                    category="input",
                    stage="submit",
                    message="生成服务拒绝了输入内容或参数。",
                    suggestion="请检查参数。",
                    httpStatus=400,
                )
            )
            yield  # pragma: no cover

    configs = ModelConfigs(tmp_path)
    created = configs.save("agent", "https://api.openai.com/v1", "gpt-5.6-luna", "sk-test")
    service = MotionGeneration(configs, FailingChat())
    app = FastAPI()
    app.include_router(motion_routes(service))
    client = TestClient(app)

    resp = client.post(
        "/api/creation/motion/chat",
        json={
            "messages": [{"role": "user", "content": "测试错误处理"}],
            "modelId": created["id"],
            "language": "zh-CN",
            "duration": 6.0,
        },
    )
    assert resp.status_code == 200
    events = [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: ")]
    assert len(events) == 1
    assert events[0]["type"] == "error"
    assert "生成服务拒绝了输入内容或参数" in events[0]["message"]


def test_deepseek_motion_max_tokens_and_truncated_tool_call_cleanup(tmp_path: Path):
    from opendirector.application.motion.motion_generation import _motion_max_tokens

    ds_flash = {"modelId": "deepseek-flash", "url": "https://api.deepseek.com/v1"}
    assert _motion_max_tokens(ds_flash, "off") == 32768
    assert _motion_max_tokens(ds_flash, "medium") == 65536
    assert _motion_max_tokens(ds_flash, "high") == 131072
    assert _motion_max_tokens({"modelId": "deepseek-chat", "url": "https://api.deepseek.com/v1"}, "off") == 16384
    assert _motion_max_tokens({"modelId": "deepseek-chat", "url": "https://api.deepseek.com/v1"}, "low") == 32768

    class TruncatingToolChat:
        async def stream(self, config, payload):
            assert payload["max_tokens"] == 32768
            yield {"type": "tool_call_delta", "id": "call_trunc_1", "name": "replace_composition", "chars": 0}
            raise ProjectError("模型回复达到最大输出长度限制而提前截断。", 502, code="chat_output_length_limit")

    configs = ModelConfigs(tmp_path)
    created = configs.save("agent", "https://api.deepseek.com/v1", "deepseek-flash", "sk-ds")
    service = MotionGeneration(configs, TruncatingToolChat())
    app = FastAPI()
    app.include_router(motion_routes(service))
    client = TestClient(app)

    resp = client.post(
        "/api/creation/motion/chat",
        json={
            "messages": [{"role": "user", "content": "生成超长 5 幕大片"}],
            "modelId": created["id"],
            "language": "zh-CN",
            "duration": 15.0,
        },
    )
    assert resp.status_code == 200
    events = [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: ")]
    assert [e["type"] for e in events] == ["tool_start", "tool_end", "error"]
    assert events[1]["id"] == "call_trunc_1"
    assert events[1]["status"] == "failed"
    assert "思考强度" in events[2]["message"]
    assert "增大最大输出长度" not in events[2]["message"]


def test_director_patch_clips_and_system_prompt_capabilities(tmp_path: Path):
    from opendirector.application.motion.motion_director_agent import _build_director_system_prompt
    from opendirector.application.motion.motion_web_edit import execute_motion_edit as _execute_director_tool
    from opendirector.application.motion.motion_skills import discover_motion_skills

    base_web = {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "theme": {"background": "#0B1120", "accentColor": "#4C7DF5", "textColor": "#FFFFFF"},
        "html": '<h1 data-clip-id="px-species" data-track="text" data-editable="text" data-start="0">水黾</h1>',
        "css": "",
        "script": "",
        "overrides": {},
    }
    patch_res, patched_web, _, patched_flag, _ = _execute_director_tool(
        "patch_clips",
        {"patches": [{"id": "px-species", "text": "负子蝽"}]},
        working_web=base_web,
        working_duration=8.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
        language="zh-CN",
    )
    assert patch_res["ok"] is True
    assert patched_flag is True
    assert patched_web["overrides"]["px-species"]["text"] == "负子蝽"

    sys_prompt = _build_director_system_prompt(discover_motion_skills(), [], "zh-CN")
    assert "Fusion Pixel" in sys_prompt
    assert "THREE" in sys_prompt
    assert "ANTI-PPT" not in sys_prompt


def test_web_search_and_generate_image_tools(tmp_path: Path):
    import base64
    from uuid import UUID, uuid4
    from opendirector.application.library.creation_assets import CreationAssets
    from opendirector.domain.creation.commands import parse_command
    from opendirector.infrastructure.creation_projects import CreationProjects
    from opendirector.infrastructure.local_projects import LocalProjects
    from opendirector.integrations.web_search import run_web_search
    from opendirector.integrations.motion_image_gen import generate_motion_image

    def oai_search_handler(request: httpx.Request):
        assert str(request.url) == "https://api.openai.com/v1/responses"
        body = json.loads(request.content.decode("utf-8"))
        assert body["tools"] == [{"type": "web_search"}]
        return httpx.Response(
            200,
            json={
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": "普小仰蝽学名为 Anisops ogasawarensis，实验容器 10x10x10cm。",
                                "annotations": [
                                    {
                                        "type": "url_citation",
                                        "title": "台湾科展报告",
                                        "url": "https://www.ntsec.edu.tw/science/detail.aspx?sid=13273",
                                    }
                                ],
                            }
                        ],
                    }
                ]
            },
        )

    res_oai = asyncio.run(
        run_web_search(
            "普小仰蝽 捕食 孑孓",
            language="zh-CN",
            openai_config={"url": "https://api.openai.com/v1", "apiKey": "sk-test", "modelId": "gpt-5.6-luna"},
            transport=httpx.MockTransport(oai_search_handler),
        )
    )
    assert res_oai["ok"] is True
    assert res_oai["provider"] == "openai_web_search"
    assert "Anisops ogasawarensis" in res_oai["summary"]
    assert res_oai["results"][0]["url"].startswith("https://www.ntsec.edu.tw/")

    def free_search_handler(request: httpx.Request):
        host = request.url.host or ""
        if host == "wikipedia.org" or host.endswith(".wikipedia.org"):
            return httpx.Response(
                200,
                json={
                    "query": {
                        "pages": {
                            "1": {
                                "index": 1,
                                "title": "小仰蝽属",
                                "extract": "小仰蝽属（学名：Anisops）为仰蝽科水生捕食昆虫。",
                                "fullurl": "https://zh.wikipedia.org/wiki/Anisops",
                            }
                        }
                    }
                },
            )
        if host == "api.openalex.org":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Predation by Notonecta on mosquito larvae",
                            "publication_year": 1970,
                            "doi": "https://doi.org/10.1000/test",
                            "abstract_inverted_index": {"Notonecta": [0], "eats": [1], "larvae": [2]},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    res_free = asyncio.run(
        run_web_search(
            "小仰蝽",
            language="zh-CN",
            openai_config=None,
            transport=httpx.MockTransport(free_search_handler),
        )
    )
    assert res_free["ok"] is True
    assert res_free["provider"] == "wikipedia_openalex"
    assert any("小仰蝽属" in r["title"] for r in res_free["results"])
    assert any("Notonecta eats larvae" in r["snippet"] for r in res_free["results"])

    from io import BytesIO
    from PIL import Image as _PilImage

    _buf = BytesIO()
    _PilImage.new("RGBA", (2, 2), (255, 64, 128, 255)).save(_buf, format="PNG")
    tiny_png = base64.b64encode(_buf.getvalue()).decode("ascii")

    def img_handler(request: httpx.Request):
        assert str(request.url) == "https://api.openai.com/v1/images/generations"
        body = json.loads(request.content.decode("utf-8"))
        assert body["background"] == "transparent"
        return httpx.Response(200, json={"data": [{"b64_json": tiny_png}]})

    projects = CreationProjects(LocalProjects(tmp_path))
    assets = CreationAssets(projects)
    pid = uuid4()
    projects.execute(
        parse_command({"commandId": uuid4(), "projectId": pid, "type": "project.create", "payload": {"name": "img-test"}})
    )

    res_no_proj = asyncio.run(
        generate_motion_image(
            "pixel sprite",
            config={"url": "https://api.openai.com/v1", "apiKey": "sk-test", "modelId": "gpt-image-2.6-flare"},
            transparent=True,
            transport=httpx.MockTransport(img_handler),
        )
    )
    assert res_no_proj["ok"] is False

    res_err = asyncio.run(
        generate_motion_image(
            "pixel sprite",
            config={"url": "https://api.openai.com/v1", "apiKey": "sk-test", "modelId": "gpt-image-2.6-flare"},
            transport=httpx.MockTransport(lambda _r: httpx.Response(502, text="SENSITIVE_UPSTREAM_BODY_LEAK")),
            project_id=str(pid),
            assets_service=assets,
        )
    )
    assert res_err["ok"] is False
    assert "SENSITIVE_UPSTREAM_BODY_LEAK" not in res_err["error"]

    res_img = asyncio.run(
        generate_motion_image(
            "pixel sprite",
            config={"kind": "image", "protocol": "openai", "url": "https://api.openai.com/v1", "apiKey": "sk-test", "modelId": "gpt-image-2.6-flare"},
            transparent=True,
            transport=httpx.MockTransport(img_handler),
            project_id=str(pid),
            assets_service=assets,
        )
    )
    assert res_img["ok"] is True
    assert res_img["url"].startswith(f"/api/creation/projects/{pid}/assets/")
    assert res_img["url"].endswith("/content")
    stream, saved_asset = assets.open_media(pid, UUID(res_img["assetId"]))
    with stream:
        assert stream.read() == _buf.getvalue()
    assert saved_asset.provenance.source == "manual"
    assert saved_asset.provenance.toolTaskId is not None
    assert saved_asset.provenance.prompt == "pixel sprite"

    ark_seen: list[dict] = []

    def ark_t2i_handler(request: httpx.Request):
        ark_seen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"data": [{"b64_json": tiny_png}]})

    res_ark_t2i = asyncio.run(
        generate_motion_image(
            "editorial mountain illustration",
            config={
                "kind": "image",
                "protocol": "volcengine",
                "url": "https://ark.cn-beijing.volces.com/api/plan/v3",
                "apiKey": "sk-ark",
                "modelId": "doubao-seedream-5.0-pro",
            },
            transport=httpx.MockTransport(ark_t2i_handler),
            project_id=str(pid),
            assets_service=assets,
        )
    )
    assert res_ark_t2i["ok"] is True
    assert len(ark_seen) == 1
    assert ark_seen[0]["model"] == "doubao-seedream-5.0-pro"


def test_duplicate_outer_stage_wrapper_unwrapped_and_scoped():
    from opendirector.application.motion.motion_web_edit import sanitize_web_doc
    from opendirector.application.motion.motion_web_render import build_web_motion_render_html

    nested = '<div id="stage">\n  <h1 data-clip-id="t1" data-track="text">所见，即所连。</h1>\n  <div data-clip-id="box">ok</div>\n</div>'
    clean = sanitize_web_doc({"html": nested, "css": "#stage { background: #06070A; }"})
    assert '<div id="stage">' not in clean["html"]
    assert 'data-clip-id="t1"' in clean["html"]

    siblings = '<div id="stage"><div class="a">1</div></div><div class="b">2</div>'
    kept = sanitize_web_doc({"html": siblings, "css": ""})
    assert '<div class="b">2</div>' in kept["html"]

    rendered = build_web_motion_render_html(
        web={"baseWidth": 1920, "baseHeight": 1080, "html": nested, "css": "", "theme": {}},
        duration=6.0,
        fps=30,
        media_bindings=[],
    )
    assert "#od-viewport > #stage {" in rendered
    assert "#od-viewport > #stage #stage {" in rendered
    assert rendered.count('id="stage"') == 1


def test_connected_prompt_texts_preserve_full_length_beyond_600_chars(tmp_path):
    from opendirector.application.motion.motion_director_agent import stream_motion_director_chat
    from opendirector.application.motion.motion_web_edit import execute_motion_edit as _execute_director_tool
    from opendirector.application.motion.motion_generation import MotionGeneration
    from opendirector.infrastructure.model_configs import ModelConfigs

    long_tail = "TAIL_MARKER_PART_TWO_TIMELINE_REVEAL_1080P"
    long_prompt = ("第一幕开场镜头与细节描述。" * 60) + "\n" + long_tail
    assert len(long_prompt) > 750

    snap, _, _, _, _ = _execute_director_tool(
        "inspect_scene",
        {},
        working_web={"baseWidth": 1920, "baseHeight": 1080, "html": "", "css": "", "theme": {}},
        working_duration=6.0,
        selected_ids=[],
        connected_texts=[{"title": "03 · 两段式分镜", "content": long_prompt}],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
        language="zh-CN",
    )
    assert long_tail in snap["connectedInputs"]["texts"][0]["content"]

    captured_messages = []

    class CaptureChat:
        async def stream(self, config, payload):
            captured_messages.append(payload["messages"])
            yield {"type": "delta", "text": "收到分镜，已按完整提示词执行。"}

    configs = ModelConfigs(tmp_path)
    agent = configs.save("agent", "https://api.openai.com/v1", "gpt-test", "sk-test")
    svc = MotionGeneration(configs, CaptureChat())

    async def _run():
        events = []
        async for ev in stream_motion_director_chat(
            svc,
            messages=[{"role": "user", "content": "按连入提示词生成：03 · 两段式分镜"}],
            model_id=agent["id"],
            texts=[{"title": "03 · 两段式分镜", "content": long_prompt}],
        ):
            events.append(ev)
        return events

    asyncio.run(_run())
    assert captured_messages
    last_user_msg = captured_messages[0][-1]["content"]
    assert isinstance(last_user_msg, str)
    assert long_tail in last_user_msg
    assert "never paste raw prompt instructions onto the stage" in last_user_msg

    captured_messages.clear()

    async def _run_prefilled():
        async for _ in stream_motion_director_chat(
            svc,
            messages=[{"role": "user", "content": long_prompt}],
            model_id=agent["id"],
            texts=[{"title": "03 · 两段式分镜", "content": long_prompt}],
        ):
            pass

    asyncio.run(_run_prefilled())
    assert captured_messages
    dedup_msg = captured_messages[0][-1]["content"]
    assert dedup_msg.count(long_tail) == 1


def test_director_inspect_scene_full_source_scoped_css_replace_and_patch_script(tmp_path):
    from opendirector.application.motion.motion_director_agent import stream_motion_director_chat
    from opendirector.application.motion.motion_web_edit import execute_motion_edit as _execute_director_tool
    from opendirector.application.motion.motion_generation import MotionGeneration
    from opendirector.infrastructure.model_configs import ModelConfigs

    base_css = (
        ".sb-stage{position:relative;height:296px;overflow:hidden;}\n"
        ".sb-floor{position:absolute;left:24px;right:24px;bottom:62px;height:1px;}\n"
        + ("/* padding-css-rule */ .pad{opacity:1;}\n" * 460)
        + "\n/* clip:hero-lockup */\n.hero-keep{color:red;}\n"
        + "\n/* clip:sb-3 */\n.sb-3 .old1{transform:none !important;}\n"
        + "\n/* clip:sb-3 */\n.sb-3 .old2{opacity:0 !important;}\n"
    )
    assert len(base_css) > 18000

    mini3_block = (
        "var m3 = Q('[data-role=\"mini3\"]');\n"
        "if (m3) { m3.style.transform = 'translate3d(0,-200px,0)'; }\n"
    )
    base_script = (
        "var T = ctx.t, Q = function(s){ return ctx.root.querySelector(s); };\n"
        + ("// frame animation padding line for beat A/B/C\n" * 140)
        + mini3_block
        + "var outro = Q('#outro');\n"
    )
    assert len(base_script) > 6500
    assert base_script.find("mini3") > 6000

    web = {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "theme": {"background": "#F7F8FC", "accentColor": "#E5483A", "textColor": "#111827"},
        "html": (
            '<div data-clip-id="hero-lockup" data-track="motion" data-start="0" data-end="3">DROP</div>'
            '<div class="sb-3" data-clip-id="sb-3" data-track="motion" data-start="14.65" data-end="18.55">'
            '<span class="sb-floor"></span><span class="mini-o" data-role="mini3"></span></div>'
        ),
        "css": base_css,
        "script": base_script,
        "overrides": {},
    }

    brief, _, _, mutated, _ = _execute_director_tool(
        "inspect_scene",
        {"includeSource": False},
        working_web=web,
        working_duration=34.0,
        selected_ids=["sb-3"],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert brief["ok"] is True and mutated is False
    assert brief["hasScript"] is True
    assert brief["sourceLengths"]["css"] == len(base_css)
    assert brief["sourceLengths"]["script"] == len(base_script)
    assert "script" not in brief

    full, _, _, _, _ = _execute_director_tool(
        "inspect_scene",
        {"includeSource": True},
        working_web=web,
        working_duration=34.0,
        selected_ids=["sb-3"],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert full["ok"] is True
    assert "mini3" in full["script"]
    assert "var outro = Q('#outro');" in full["script"]
    assert "/* clip:sb-3 */" in full["css"]
    assert "truncated" not in full

    w = web
    for turn in range(1, 4):
        res, w, _, mut, _ = _execute_director_tool(
            "upsert_clip_html",
            {
                "id": "sb-3",
                "html": f'<div class="sb-3" data-clip-id="sb-3" data-track="motion" data-start="14.65" data-end="18.55">v{turn}</div>',
                "css": f".sb-3 .dot-v{turn} {{ color: var(--accent); }}",
            },
            working_web=w,
            working_duration=34.0,
            selected_ids=["sb-3"],
            connected_texts=[],
            connected_images=[],
            connected_videos=[],
            audio_titles=[],
        )
        assert res["ok"] is True and mut is True

    assert ".old1" not in w["css"]
    assert ".old2" not in w["css"]
    assert ".dot-v1" not in w["css"]
    assert ".dot-v2" not in w["css"]
    assert ".dot-v3" in w["css"]
    assert w["css"].count("/* clip:sb-3:start */") == 1
    assert w["css"].count("/* clip:sb-3:end */") == 1
    assert "/* clip:hero-lockup */" in w["css"]
    assert ".hero-keep{color:red;}" in w["css"]

    res_clear, w_cleared, _, _, _ = _execute_director_tool(
        "upsert_clip_html",
        {
            "id": "sb-3",
            "html": '<div class="sb-3" data-clip-id="sb-3" data-track="motion">clean</div>',
            "css": "",
        },
        working_web=w,
        working_duration=34.0,
        selected_ids=["sb-3"],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert res_clear["ok"] is True
    assert "clip:sb-3" not in w_cleared["css"]
    assert ".hero-keep{color:red;}" in w_cleared["css"]

    res_rm, w_rm, _, mut_rm, _ = _execute_director_tool(
        "remove_clips",
        {"ids": ["sb-3"]},
        working_web=w,
        working_duration=34.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert res_rm["ok"] is True and mut_rm is True
    assert "clip:sb-3" not in w_rm["css"]
    assert ".dot-v3" not in w_rm["css"]
    assert ".hero-keep{color:red;}" in w_rm["css"]

    miss, _, _, mut_miss, _ = _execute_director_tool(
        "patch_script",
        {"find": "NON_EXISTENT_SNIPPET", "replace": "x"},
        working_web=w,
        working_duration=34.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert miss["ok"] is False and mut_miss is False

    ambig, _, _, mut_ambig, _ = _execute_director_tool(
        "patch_script",
        {"find": "frame animation padding line", "replace": "x"},
        working_web=w,
        working_duration=34.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert ambig["ok"] is False and mut_ambig is False

    patched_res, w_patched, _, mut_patch, _ = _execute_director_tool(
        "patch_script",
        {
            "find": mini3_block,
            "replace": "var m3 = Q('[data-role=\"mini3\"]');\nif (m3) { m3.style.transform = 'translate3d(0,0,0) scale(1.25)'; }\n",
        },
        working_web=w,
        working_duration=34.0,
        selected_ids=["sb-3"],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert patched_res["ok"] is True and mut_patch is True
    assert patched_res["mode"] == "patched"
    assert "scale(1.25)" in w_patched["script"]
    assert "translate3d(0,-200px,0)" not in w_patched["script"]
    assert "var outro = Q('#outro');" in w_patched["script"]

    seen_tool_messages: list[str] = []

    class InspectAndPatchChat:
        def __init__(self):
            self.step = 0

        async def stream(self, config, payload):
            self.step += 1
            for msg in payload["messages"]:
                if msg.get("role") == "tool":
                    seen_tool_messages.append(str(msg.get("content") or ""))
            if self.step == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_insp",
                                "type": "function",
                                "function": {"name": "inspect_scene", "arguments": '{"includeSource":true}'},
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
                                "id": "call_patch",
                                "type": "function",
                                "function": {
                                    "name": "patch_script",
                                    "arguments": json.dumps(
                                        {
                                            "find": mini3_block,
                                            "replace": "var m3 = Q('[data-role=\"mini3\"]');\nif (m3) { m3.style.transform = 'translate3d(0,0,0)'; }\n",
                                        }
                                    ),
                                },
                            }
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "已直接更新第 03 格的帧动画脚本。"}
                yield {
                    "type": "assistant_message",
                    "message": {"role": "assistant", "content": "已直接更新第 03 格的帧动画脚本。"},
                }

    configs = ModelConfigs(tmp_path)
    agent = configs.save("agent", "https://api.deepseek.com/v1", "deepseek-flash", "sk-ds")
    svc = MotionGeneration(configs, InspectAndPatchChat())

    async def _run_stream():
        return [
            ev
            async for ev in stream_motion_director_chat(
                svc,
                messages=[{"role": "user", "content": "修复第 03 格圆点下落并打开成 O"}],
                model_id=agent["id"],
                duration=34.0,
                current_web=web,
                selected_element_ids=["sb-3"],
            )
        ]

    events = asyncio.run(_run_stream())
    assert seen_tool_messages
    insp_payload = seen_tool_messages[0]
    assert len(insp_payload) > 25000
    assert "var outro = Q('#outro');" in insp_payload
    assert "mini3" in insp_payload
    assert not insp_payload.endswith("...(truncated)")

    web_updates = [e for e in events if e["type"] == "web_update"]
    assert len(web_updates) == 1
    assert "translate3d(0,0,0)" in web_updates[0]["web"]["script"]
    assert "translate3d(0,-200px,0)" not in web_updates[0]["web"]["script"]
    patch_start = next(e for e in events if e["type"] == "tool_start" and e["name"] == "patch_script")
    assert patch_start["arguments"]["mode"] == "patch"


def test_director_batch1_lean_inspect_patch_css_script_validation_override_guards_and_render_parity(tmp_path):
    from opendirector.application.motion.motion_director_agent import stream_motion_director_chat
    from opendirector.application.motion.motion_web_edit import execute_motion_edit as _execute_director_tool
    from opendirector.application.motion.motion_generation import MotionGeneration
    from opendirector.application.motion.motion_web_render import build_web_motion_render_html
    from opendirector.infrastructure.model_configs import ModelConfigs

    big_b64 = "A" * 600
    web = {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "theme": {"background": "#0B1120", "accentColor": "#E5483A", "textColor": "#F8FAFC"},
        "html": (
            f'<div data-clip-id="hero" data-track="motion" data-start="0" data-end="3"><img src="data:image/png;base64,{big_b64}" /><span>Hero</span></div>\n'
            '<h1 data-clip-id="leaf-title" data-track="text" data-start="0.2" data-end="5.0" data-enter="slide-up">Hello</h1>\n'
            '<div class="sb-3" data-clip-id="sb-3" data-track="motion" data-start="14.65" data-end="18.55">'
            '<span class="sb-floor"></span><span class="sb-label">Form the O</span></div>'
        ),
        "css": (
            ".sb-floor { position: absolute; left: 24px; right: 24px; bottom: 62px; height: 1px; }\n"
            + ("/* pad */ .x{opacity:1;}\n" * 200)
            + "\n/* clip:hero:start */\n.hero-only { color: blue; }\n/* clip:hero:end */\n"
            + "\n/* clip:sb-3:start */\n.sb-3 .sb-label { color: red; }\n/* clip:sb-3:end */\n"
        ),
        "script": "var t = ctx.t;\n// Note: never call Math.random() here\nvar el = ctx.clip('sb-3');",
        "overrides": {
            "sb-3": {"lane": 2, "start": 10.0, "enterEffect": "fade", "text": "stale"},
            "leaf-title": {"lane": 0, "text": "Old Title"},
        },
    }

    scoped, _, _, _, _ = _execute_director_tool(
        "inspect_scene",
        {"includeSource": True, "clipId": "sb-3", "sections": ["html", "css"]},
        working_web=web,
        working_duration=20.0,
        selected_ids=["sb-3"],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert scoped["ok"] is True
    assert scoped["htmlScope"] == "clip:sb-3"
    assert 'data-clip-id="sb-3"' in scoped["html"]
    assert 'data-clip-id="hero"' not in scoped["html"]
    assert ".sb-floor" in scoped["css"]
    assert ".sb-3 .sb-label" in scoped["css"]
    assert ".hero-only" not in scoped["css"]
    assert "script" not in scoped
    clips_by_id = {c["id"]: c for c in scoped["clips"]}
    assert clips_by_id["leaf-title"]["isSimpleText"] is True
    assert clips_by_id["sb-3"]["isSimpleText"] is False
    assert clips_by_id["hero"]["isSimpleText"] is False

    full_html_only, _, _, _, _ = _execute_director_tool(
        "inspect_scene",
        {"includeSource": True, "sections": ["html"]},
        working_web=web,
        working_duration=20.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert full_html_only["redactedDataUris"] == 1
    assert "[omitted ~" in full_html_only["html"]
    assert big_b64 not in full_html_only["html"]
    assert big_b64 in web["html"]

    css_miss, _, _, mut_miss, _ = _execute_director_tool(
        "patch_css",
        {"find": ".nonexistent{}", "replace": ".ok{}"},
        working_web=web,
        working_duration=20.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert css_miss["ok"] is False and mut_miss is False

    css_ok, web_css, _, mut_css, _ = _execute_director_tool(
        "patch_css",
        {"find": "bottom: 62px;", "replace": "bottom: 58px;"},
        working_web=web,
        working_duration=20.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert css_ok["ok"] is True and mut_css is True
    assert "bottom: 58px;" in web_css["css"]
    assert "bottom: 62px;" not in web_css["css"]

    bad_syntax, _, _, mut_syn, _ = _execute_director_tool(
        "patch_script",
        {"find": "var t = ctx.t;", "replace": "if (ctx.t > 1 {"},
        working_web=web,
        working_duration=20.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert bad_syntax["ok"] is False and mut_syn is False
    assert "syntax error" in bad_syntax["error"].lower()

    bad_rng, _, _, mut_rng, _ = _execute_director_tool(
        "replace_composition",
        {
            "html": '<h1 data-clip-id="t1" data-track="text">Hi</h1>',
            "css": "",
            "script": "var x = Math.random();",
        },
        working_web=web,
        working_duration=6.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert bad_rng["ok"] is False and mut_rng is False
    assert "Math.random" in bad_rng["error"]

    good_script, web_sc, _, mut_sc, _ = _execute_director_tool(
        "patch_script",
        {"find": "var el = ctx.clip('sb-3');", "replace": "var el = ctx.clip('sb-3'); if (el) el.style.opacity = '1';"},
        working_web=web,
        working_duration=20.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert good_script["ok"] is True and mut_sc is True

    bad_text_patch, _, _, mut_btp, _ = _execute_director_tool(
        "patch_clips",
        {"patches": [{"id": "sb-3", "text": "Cannot overwrite compound DOM"}]},
        working_web=web,
        working_duration=20.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert bad_text_patch["ok"] is False and mut_btp is False
    assert "upsert_clip_html" in bad_text_patch["error"]

    good_text_patch, _, _, mut_gtp, _ = _execute_director_tool(
        "patch_clips",
        {"patches": [{"id": "leaf-title", "text": "Updated Leaf"}]},
        working_web=web,
        working_duration=20.0,
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert good_text_patch["ok"] is True and mut_gtp is True

    up_res, web_up, _, mut_up, _ = _execute_director_tool(
        "upsert_clip_html",
        {
            "id": "sb-3",
            "html": '<div class="sb-3" data-clip-id="sb-3" data-track="motion" data-start="14.65" data-enter="slide-up"><span>Fresh O</span></div>',
        },
        working_web=web,
        working_duration=20.0,
        selected_ids=["sb-3"],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert up_res["ok"] is True and mut_up is True
    assert set(up_res["clearedOverrides"]) == {"enterEffect", "text"}
    assert web_up["overrides"]["sb-3"] == {"lane": 2, "start": 10.0}
    assert up_res["activeOverrides"] == {"lane": 2, "start": 10.0}

    captured_tool_hist: list[list[str]] = []

    class TwoInspectChat:
        def __init__(self):
            self.step = 0

        async def stream(self, config, payload):
            self.step += 1
            captured_tool_hist.append(
                [str(m.get("content") or "") for m in payload["messages"] if m.get("role") == "tool"]
            )
            if self.step == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {"id": "c1", "type": "function", "function": {"name": "inspect_scene", "arguments": '{"includeSource":true}'}},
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
                            {"id": "c2", "type": "function", "function": {"name": "inspect_scene", "arguments": '{"includeSource":true,"sections":["script"]}'}},
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "完成检查。"}
                yield {"type": "assistant_message", "message": {"role": "assistant", "content": "完成检查。"}}

    configs = ModelConfigs(tmp_path)
    agent = configs.save("agent", "https://api.deepseek.com/v1", "deepseek-flash", "sk-ds")
    svc = MotionGeneration(configs, TwoInspectChat())

    async def _run_two_inspects():
        return [
            ev
            async for ev in stream_motion_director_chat(
                svc,
                messages=[{"role": "user", "content": "检查场景"}],
                model_id=agent["id"],
                duration=20.0,
                current_web=web,
            )
        ]

    asyncio.run(_run_two_inspects())
    assert len(captured_tool_hist) == 3
    assert len(captured_tool_hist[1][0]) > 4000
    assert "Superseded by newer" in captured_tool_hist[2][0]
    assert len(captured_tool_hist[2][0]) < 200

    multi_hist: list[list[str]] = []

    class MultiScopedInspectChat:
        def __init__(self):
            self.step = 0

        async def stream(self, config, payload):
            self.step += 1
            multi_hist.append([str(m.get("content") or "") for m in payload["messages"] if m.get("role") == "tool"])
            if self.step == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {"id": "m1", "type": "function", "function": {"name": "inspect_scene", "arguments": '{"includeSource":true,"clipId":"hero","sections":["html","css"]}'}},
                            {"id": "m2", "type": "function", "function": {"name": "inspect_scene", "arguments": '{"includeSource":true,"clipId":"sb-3","sections":["html","css"]}'}},
                            {"id": "m3", "type": "function", "function": {"name": "inspect_scene", "arguments": '{"includeSource":true,"sections":["css"]}'}},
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
                            {"id": "m4", "type": "function", "function": {"name": "inspect_scene", "arguments": '{"includeSource":true,"sections":["script"]}'}},
                            {"id": "m5", "type": "function", "function": {"name": "inspect_scene", "arguments": '{"includeSource":false}'}},
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "全部读取完整。"}
                yield {"type": "assistant_message", "message": {"role": "assistant", "content": "全部读取完整。"}}

    svc_multi = MotionGeneration(configs, MultiScopedInspectChat())

    async def _run_multi():
        return [
            ev
            async for ev in stream_motion_director_chat(
                svc_multi,
                messages=[{"role": "user", "content": "查看多个片段源码"}],
                model_id=agent["id"],
                duration=20.0,
                current_web=web,
            )
        ]

    asyncio.run(_run_multi())
    assert len(multi_hist) == 3
    assert len(multi_hist[1]) == 3
    assert all("Superseded by newer" not in c for c in multi_hist[1])
    assert "hero-only" in multi_hist[1][0]
    assert "sb-3" in multi_hist[1][1]
    assert ".sb-floor" in multi_hist[1][2]
    assert len(multi_hist[2]) == 5
    assert all("Superseded by newer" not in c for c in multi_hist[2])

    render_html = build_web_motion_render_html(web=web, duration=6.0, fps=30, media_bindings=[])
    assert "const totalX = dx + tx;" in render_html
    assert "el.style.translate =" in render_html
    assert "if (ov.mediaIndex !== undefined)" in render_html
    assert "hasStructuralChildren" in render_html


def test_director_inspect_frames_tool_routing_for_text_and_vision_models(tmp_path, monkeypatch):
    from opendirector.application.motion import motion_director_agent as agent_mod
    from opendirector.application.motion.motion_generation import MotionGeneration
    from opendirector.infrastructure.model_configs import ModelConfigs

    fake_calls: list[dict] = []

    def fake_inspect(**kwargs):
        fake_calls.append(kwargs)
        out = {
            "ok": True,
            "inputHash": "0123456789abcdef",
            "width": 1920,
            "height": 1080,
            "fps": 30,
            "duration": 6.0,
            "clipId": kwargs.get("clip_id"),
            "frames": [
                {
                    "time": 1.0,
                    "frame": 30,
                    "clip": {"id": "sb-3", "status": "ok", "box": {"x": 100, "y": 100, "w": 320, "h": 240, "right": 420, "bottom": 340}},
                    "targets": [
                        {"selector": ".sb-floor", "matchCount": 1, "status": "collapsed", "box": {"x": 100, "y": 38, "w": 0, "h": 1, "right": 100, "bottom": 39}, "visibleRatio": 0},
                        {"selector": ".sb3-ball", "matchCount": 1, "status": "clipped_out", "box": {"x": 238, "y": -94, "w": 44, "h": 44, "right": 282, "bottom": -50}, "visibleRatio": 0, "clippedBy": ".sb-stage"},
                    ],
                    "runtimeErrors": [],
                    "mediaWarnings": [],
                }
            ],
        }
        if kwargs.get("include_image"):
            out["filmstripDataUrl"] = "data:image/jpeg;base64,/9j/FAKEJPEG"
            out["filmstripLabel"] = "Clip sb-3 at times [1.0]"
        return out

    monkeypatch.setattr(agent_mod, "inspect_web_motion_frames", fake_inspect)

    seen_payloads: list[list[dict]] = []

    class InspectFramesChat:
        def __init__(self):
            self.step = 0

        async def stream(self, config, payload):
            self.step += 1
            seen_payloads.append(copy.deepcopy(payload["messages"]))
            if self.step == 1:
                yield {
                    "type": "assistant_message",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_if_1",
                                "type": "function",
                                "function": {
                                    "name": "inspect_frames",
                                    "arguments": json.dumps(
                                        {"clipId": "sb-3", "targets": [".sb-floor", ".sb3-ball"], "times": [1.0], "includeImage": True}
                                    ),
                                },
                            }
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "已检测到 .sb-floor 坍缩且 .sb3-ball 被裁出。"}
                yield {"type": "assistant_message", "message": {"role": "assistant", "content": "已检测到 .sb-floor 坍缩且 .sb3-ball 被裁出。"}}

    import copy

    configs = ModelConfigs(tmp_path)
    ds_cfg = configs.save("agent", "https://api.deepseek.com/v1", "deepseek-flash", "sk-ds", input_modalities=["text"])
    svc_text = MotionGeneration(configs, InspectFramesChat())
    asyncio.run(
        _collect_async(
            agent_mod.stream_motion_director_chat(
                svc_text,
                messages=[{"role": "user", "content": "检查第 03 格为什么空了"}],
                model_id=ds_cfg["id"],
                duration=6.0,
                current_web={"html": '<div data-clip-id="sb-3" data-track="motion"></div>', "css": ""},
            )
        )
    )
    assert len(fake_calls) == 1
    assert fake_calls[0]["include_image"] is False
    step2_msgs = seen_payloads[-1]
    tool_msg = next(m for m in step2_msgs if m.get("role") == "tool")
    assert "clipped_out" in tool_msg["content"]
    assert "FAKEJPEG" not in tool_msg["content"]
    assert all(not isinstance(m.get("content"), list) for m in step2_msgs)

    fake_calls.clear()
    seen_payloads.clear()
    vis_cfg = configs.save("agent", "https://api.openai.com/v1", "gpt-5.6-luna", "sk-oai", input_modalities=["text", "image"])
    svc_vis = MotionGeneration(configs, InspectFramesChat())
    asyncio.run(
        _collect_async(
            agent_mod.stream_motion_director_chat(
                svc_vis,
                messages=[{"role": "user", "content": "检查第 03 格并看帧"}],
                model_id=vis_cfg["id"],
                duration=6.0,
                current_web={"html": '<div data-clip-id="sb-3" data-track="motion"></div>', "css": ""},
            )
        )
    )
    assert len(fake_calls) == 1
    assert fake_calls[0]["include_image"] is True
    step2_vis = seen_payloads[-1]
    tool_msg_v = next(m for m in step2_vis if m.get("role") == "tool")
    assert "filmstripAttached" in tool_msg_v["content"]
    assert "FAKEJPEG" not in tool_msg_v["content"]
    last_msg = step2_vis[-1]
    assert last_msg["role"] == "user" and isinstance(last_msg["content"], list)
    assert any(p.get("type") == "image_url" and "FAKEJPEG" in p["image_url"]["url"] for p in last_msg["content"])

    from opendirector_api import motion as motion_api_mod

    monkeypatch.setattr(motion_api_mod, "inspect_web_motion_frames", fake_inspect)
    app = FastAPI()
    app.include_router(motion_routes(svc_text))
    client = TestClient(app)
    resp = client.post(
        "/api/creation/motion/inspect-frames",
        json={
            "web": {"html": '<div data-clip-id="sb-3"></div>', "css": ""},
            "clipId": "sb-3",
            "targets": [".sb-floor", ".sb3-ball"],
            "times": [1.0],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["frames"][0]["targets"][1]["status"] == "clipped_out"


async def _collect_async(agen):
    return [item async for item in agen]


def test_web_motion_headless_chrome_inspect_frames_reproduces_sb3_good_bad_and_stationary():
    from opendirector.application.motion.motion_web_render import inspect_web_motion_frames

    try:
        find_chrome_binary()
    except Exception:
        pytest.skip("Local Chrome not available")

    good_html = (
        '<div class="sb-3" data-clip-id="sb-3" data-track="motion" data-start="0.0" data-end="3.0" data-enter="none">'
        '  <div class="sb-stage">'
        '    <span class="sb-floor"></span>'
        '    <div class="sb3-mover" data-role="mover"><span class="sb3-ball" data-role="ball"></span></div>'
        '  </div>'
        '</div>'
    )
    good_css = (
        ".sb-3 { position: absolute; left: 120px; top: 120px; width: 320px; height: 240px; }\n"
        ".sb-stage { position: relative; width: 320px; height: 240px; overflow: hidden; background: #f8fafc; }\n"
        ".sb-floor { position: absolute; left: 24px; right: 24px; bottom: 62px; height: 1px; background: #94a3b8; }\n"
        ".sb3-mover { position: absolute; left: 50%; bottom: 63px; width: 44px; height: 44px; margin-left: -22px; }\n"
        ".sb3-ball { display: block; width: 44px; height: 44px; border-radius: 50%; background: #e5483a; transform-origin: 50% 100%; }\n"
    )
    good_script = (
        "var mv = ctx.root.querySelector('[data-role=\"mover\"]');\n"
        "var bl = ctx.root.querySelector('[data-role=\"ball\"]');\n"
        "if (mv && bl) {\n"
        "  var p = ctx.clamp((ctx.t - 0.1) / 0.9, 0, 1);\n"
        "  var y = -90 * (1 - p * p);\n"
        "  mv.style.transform = 'translate3d(0,' + y.toFixed(2) + 'px,0)';\n"
        "  var openP = ctx.clamp((ctx.t - 1.2) / 0.8, 0, 1);\n"
        "  var sc = 1 + 0.8 * openP;\n"
        "  bl.style.transform = 'scale(' + sc.toFixed(3) + ')';\n"
        "}\n"
    )
    good_res = inspect_web_motion_frames(
        web={"baseWidth": 640, "baseHeight": 480, "html": good_html, "css": good_css, "script": good_script},
        width=640,
        height=480,
        fps=30,
        duration=3.0,
        clip_id="sb-3",
        targets=[".sb-floor", ".sb3-ball"],
        times=[0.25, 1.0, 2.2],
        include_image=True,
    )
    assert good_res["ok"] is True, good_res
    assert good_res["inputHash"]
    assert good_res.get("filmstripDataUrl", "").startswith("data:image/jpeg;base64,")
    f_fall, f_land, f_open = good_res["frames"]
    floor_fall = f_fall["targets"][0]
    ball_fall = f_fall["targets"][1]
    floor_land = f_land["targets"][0]
    ball_land = f_land["targets"][1]
    ball_open = f_open["targets"][1]
    assert floor_fall["status"] == "ok" and abs(floor_fall["box"]["w"] - 272.0) <= 1.5
    assert ball_fall["status"] == "ok" and ball_land["status"] == "ok"
    assert ball_land["box"]["bottom"] > ball_fall["box"]["bottom"] + 40.0
    assert abs(ball_land["box"]["bottom"] - floor_land["box"]["y"]) <= 2.0
    assert ball_open["box"]["w"] > ball_land["box"]["w"] + 25.0
    assert abs(ball_open["box"]["bottom"] - floor_land["box"]["y"]) <= 2.0

    bad_html = (
        '<div class="sb-3" data-clip-id="sb-3" data-track="motion" data-start="0.0" data-end="3.0" data-enter="none">'
        '  <div class="sb-stage">'
        '    <span class="sb-floor"><span class="sb3-ball"></span></span>'
        '  </div>'
        '</div>'
    )
    bad_css = (
        good_css
        + ".sb-3 .sb-floor { position: relative !important; overflow: visible !important; }\n"
        + ".sb-3 .sb3-ball { position: absolute; left: 50%; bottom: 100%; margin-left: -22px; transform: translateY(-60px); }\n"
    )
    bad_res = inspect_web_motion_frames(
        web={"baseWidth": 640, "baseHeight": 480, "html": bad_html, "css": bad_css, "script": ""},
        width=640,
        height=480,
        fps=30,
        duration=3.0,
        clip_id="sb-3",
        targets=[".sb-floor", ".sb3-ball"],
        times=[0.5, 1.5],
        include_image=False,
    )
    assert bad_res["ok"] is True
    assert "filmstripDataUrl" not in bad_res
    bad_floor = bad_res["frames"][0]["targets"][0]
    bad_ball = bad_res["frames"][0]["targets"][1]
    assert bad_floor["status"] in {"collapsed", "clipped_out"} and bad_floor["box"]["w"] < 1.0
    assert bad_ball["status"] == "clipped_out" and bad_ball["visibleRatio"] == 0
    assert bad_ball["clippedBy"] == ".sb-stage"

    stat_script = (
        "var bl = ctx.root.querySelector('[data-role=\"ball\"]');\n"
        "if (bl) { bl.style.transform = 'scale(' + (1 + ctx.clamp(ctx.t, 0, 1)).toFixed(3) + ')'; }\n"
        "if (ctx.t > 1.5) { missingInspectFn(); }\n"
    )
    stat_res = inspect_web_motion_frames(
        web={"baseWidth": 640, "baseHeight": 480, "html": good_html, "css": good_css, "script": stat_script},
        width=640,
        height=480,
        fps=30,
        duration=3.0,
        clip_id="sb-3",
        targets=[".sb-floor", ".sb3-ball"],
        times=[0.25, 1.0, 2.0],
        include_image=False,
    )
    assert stat_res["ok"] is True
    s0, s1 = stat_res["frames"][0]["targets"][1], stat_res["frames"][1]["targets"][1]
    assert abs(s1["box"]["bottom"] - s0["box"]["bottom"]) <= 0.5
    assert s1["box"]["w"] > s0["box"]["w"] + 15.0
    assert any("missingInspectFn" in err for err in stat_res.get("runtimeErrors", []))


def test_css_unitless_time_calc_lint_and_patch_css_warnings():
    from opendirector.application.motion.motion_director_agent import _build_director_system_prompt
    from opendirector.application.motion.motion_web_edit import (
        _lint_motion_composition,
        execute_motion_edit as _execute_director_tool,
    )
    from opendirector.application.motion.motion_skills import discover_motion_skills

    base_html = (
        '<div class="yr-block" data-clip-id="b1-year" data-track="motion" '
        'data-start="0.1" data-end="3.0" data-enter="none" data-exit="none">'
        '<span class="yr-l yr-l1">2026</span>'
        "</div>"
    )

    broken_css = """
    .yr-l {
      --d: 0.05s;
      --r: 0.60s;
      --p: clamp(0, calc((var(--clip-t) - var(--d)) / var(--r)), 1);
      transform: rotate(calc(-9.5deg + (1 - var(--p)) * -12deg));
    }
    .yr-l1 {
      --wp: clamp(0, calc((var(--clip-t) - 0.34s) / 0.46s), 1);
    }
    """
    warns = _lint_motion_composition({"html": base_html, "css": broken_css, "script": ""}, 3.0)
    assert any("IACVT" in w and "--clip-t" in w and "--d" in w for w in warns), warns
    assert any("0.34s" in w or "0.46s" in w for w in warns), warns

    patch_res, _, _, mutated, _ = _execute_director_tool(
        "patch_css",
        {"css": broken_css},
        working_web={"baseWidth": 1920, "baseHeight": 1080, "html": base_html, "css": "", "script": "", "overrides": {}},
        working_duration=3.0,
        selected_ids=["b1-year"],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    assert patch_res["ok"] is True and mutated is True
    assert any("IACVT" in w for w in patch_res.get("lintWarnings", [])), patch_res

    valid_css = """
    .yr-l {
      --d: 0.05;
      --r: 0.60;
      --p: clamp(0, calc((var(--clip-t) - var(--d)) / var(--r)), 1);
      transform: rotate(calc(-9.5deg + (1 - var(--p)) * -12deg));
      animation-delay: calc(var(--clip-t) * -1s);
    }
    .yr-l1 {
      --wp: clamp(0, calc((var(--clip-t) - 0.34) / 0.46), 1);
      transition-delay: calc(1s * var(--t));
    }
    """
    clean_warns = _lint_motion_composition({"html": base_html, "css": valid_css, "script": ""}, 3.0)
    assert not any("IACVT" in w for w in clean_warns), clean_warns

    skills = discover_motion_skills()
    for lang in ("zh-CN", "en-US"):
        sp = _build_director_system_prompt(skills, [], lang)
        assert len(sp) < 7500, f"{lang} prompt too long: {len(sp)}"
        assert "UNITLESS" in sp


def test_deepseek_thinking_cap_and_parallel_tool_call_limit():
    from opendirector.application.motion.motion_generation import _motion_max_tokens, _motion_thinking
    from opendirector.integrations.chat_completions import ChatCompletions, chat_payload

    ds_flash = {"modelId": "deepseek-flash", "url": "https://api.deepseek.com/v1"}
    gpt6 = {"modelId": "gpt-6.2-astra", "url": "https://api.openai.com/v1"}
    eff_ds = _motion_thinking(ds_flash, "high")
    assert eff_ds == "high"
    assert _motion_max_tokens(ds_flash, eff_ds) == 131072
    ds_payload = chat_payload(ds_flash, [], thinking=eff_ds, max_tokens=_motion_max_tokens(ds_flash, eff_ds), reserve_reasoning=True)
    assert ds_payload["reasoning_effort"] == "max"
    assert ds_payload["max_tokens"] == 131072
    assert _motion_thinking(gpt6, "high") == "high"

    chunks = []
    for idx in range(10):
        chunks.append(
            "data: "
            + json.dumps(
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": idx,
                                        "id": f"call_{idx}",
                                        "type": "function",
                                        "function": {"name": "prepare_reference_asset", "arguments": '{"mode":"mount"}'},
                                    }
                                ]
                            },
                            "finish_reason": None,
                        }
                    ]
                }
            )
            + "\n\n"
        )
    chunks.append('data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}\n\n')
    chunks.append("data: [DONE]\n\n")
    sse_body = "".join(chunks)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=sse_body, headers={"content-type": "text/event-stream"})

    chat_client = ChatCompletions(transport=httpx.MockTransport(_handler))

    async def _collect_stream():
        out = []
        async for ev in chat_client.stream(
            {"url": "https://api.deepseek.com/v1", "apiKey": "sk-test", "modelId": "deepseek-flash"},
            {"model": "deepseek-flash", "messages": [], "stream": True, "tools": [{"type": "function", "function": {"name": "prepare_reference_asset"}}]},
        ):
            out.append(ev)
        return out

    stream_events = asyncio.run(_collect_stream())
    asst_ev = next(e for e in stream_events if e.get("type") == "assistant_message")
    assert len(asst_ev["message"]["tool_calls"]) == 10


def test_motion_api_redacts_exception_text_and_localizes_provider_errors(tmp_path: Path, monkeypatch):
    from opendirector.domain.generation import GenerationError, GenerationFailure
    from opendirector.domain.projects import ProjectError
    from opendirector_api import motion as motion_api

    secret_gen = "INTERNAL_SECRET_GEN_TRACE_9876"
    secret_proj = "INTERNAL_SECRET_PROJ_TRACE_9876"
    secret_inspect = "INTERNAL_SECRET_INSPECT_TRACE_9876"
    secret_skill = "INTERNAL_SECRET_SKILL_PATH_9876"

    class SecretGenerationFailingChat:
        async def stream(self, config, payload):
            raise GenerationError(
                GenerationFailure(
                    category="input",
                    stage="submit",
                    message=secret_gen,
                    suggestion=secret_gen,
                    httpStatus=400,
                )
            )
            yield  # pragma: no cover

    configs = ModelConfigs(tmp_path)
    created = configs.save("agent", "https://api.openai.com/v1", "gpt-5.6-luna", "sk-test")
    app = FastAPI()
    app.include_router(motion_routes(MotionGeneration(configs, SecretGenerationFailingChat())))
    client = TestClient(app)

    for lang, expected_substr in (
        ("zh-CN", "生成服务拒绝了输入内容或参数"),
        ("en-US", "The model service rejected the input or parameters."),
    ):
        resp = client.post(
            "/api/creation/motion/chat",
            headers={"Accept-Language": lang},
            json={
                "messages": [{"role": "user", "content": "test"}],
                "modelId": created["id"],
                "language": lang,
                "duration": 6.0,
            },
        )
        assert resp.status_code == 200
        events = [json.loads(line[6:]) for line in resp.text.splitlines() if line.startswith("data: ")]
        assert len(events) == 1
        assert events[0]["type"] == "error"
        assert expected_substr in events[0]["message"]
        assert secret_gen not in events[0]["message"]

    class SecretProjectFailingChat:
        async def stream(self, config, payload):
            raise ProjectError(secret_proj, status=400, code="motion_empty_message")
            yield  # pragma: no cover

    app_proj = FastAPI()
    app_proj.include_router(motion_routes(MotionGeneration(configs, SecretProjectFailingChat())))
    client_proj = TestClient(app_proj)
    resp_proj = client_proj.post(
        "/api/creation/motion/chat",
        headers={"Accept-Language": "en-US"},
        json={
            "messages": [{"role": "user", "content": "test"}],
            "modelId": created["id"],
            "language": "en-US",
            "duration": 6.0,
        },
    )
    assert resp_proj.status_code == 200
    events_proj = [json.loads(line[6:]) for line in resp_proj.text.splitlines() if line.startswith("data: ")]
    assert events_proj[0]["type"] == "error"
    assert secret_proj not in events_proj[0]["message"]
    assert "Enter a motion instruction" in events_proj[0]["message"]

    def _raising_inspect(**_kwargs):
        raise ProjectError(secret_inspect, status=500, code="motion_inspect_failed")

    monkeypatch.setattr(motion_api, "inspect_web_motion_frames", _raising_inspect)
    resp_insp = client.post(
        "/api/creation/motion/inspect-frames",
        headers={"Accept-Language": "en-US"},
        json={
            "web": {"baseWidth": 640, "baseHeight": 360, "html": "<div>x</div>", "css": "", "script": ""},
            "width": 640,
            "height": 360,
            "fps": 30,
            "duration": 2.0,
        },
    )
    assert resp_insp.status_code == 200
    body_insp = resp_insp.json()
    assert body_insp["ok"] is False
    assert secret_inspect not in json.dumps(body_insp)
    assert body_insp["errorCode"] == "motion_inspect_failed"

    orig_open = Path.open

    def _boom_open(self: Path, *args, **kwargs):
        if self.name == "SKILL.md":
            raise OSError(secret_skill)
        return orig_open(self, *args, **kwargs)

    catalog = motion_skills.discover_motion_skills()
    assert catalog
    first_skill = catalog[0]["name"]
    monkeypatch.setattr(motion_skills, "discover_motion_skills", lambda: catalog)
    monkeypatch.setattr(Path, "open", _boom_open)
    skill_res = motion_skills.read_motion_skill(first_skill, "SKILL.md")
    assert skill_res["ok"] is False
    assert skill_res["error"] == "Failed to read skill file."
    assert secret_skill not in json.dumps(skill_res)
