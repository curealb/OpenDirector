"""Run the installed CLI over actual MCP pipes against an isolated listening API."""
import asyncio
import json
import socket
import subprocess
import os
import sysconfig
from uuid import uuid4

import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector_api.main import create_app


pytestmark = [pytest.mark.cpu, pytest.mark.merge]


def test_mcp_stdio_project_and_generation(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDIRECTOR_DESKTOP_DATA", str(tmp_path / "desktop"))
    for name in ("PROJECT_ID", "SESSION", "AGENT_SOCKET", "AGENT_HOST"):
        monkeypatch.delenv("OPENDIRECTOR_" + name, raising=False)
    root = tmp_path / "exchange"
    root.mkdir()
    (tmp_path / "plan.txt").write_text("private", encoding="utf-8")
    (root / "plan.txt").write_text("A sunset", encoding="utf-8")
    model = ModelConfigs(tmp_path).save("video", "http://127.0.0.1:1/v1",
        "FastVideo/FastVideo-FastH3-Omni-8-Step-V1", "",
        connection_type="self_hosted", protocol="vllm_omni", auth_mode="none", video_adapter="fasth3")
    project = str(uuid4())

    async def check(url):
        monkeypatch.setenv("PATH", sysconfig.get_path("scripts"), prepend=os.pathsep)
        cmd = ["opendirector", "--url", url]
        config = json.loads(subprocess.check_output([*cmd, "mcp", "config", "--files-root", str(root)]))
        assert config["mcpServers"]["opendirector"] == {
            "command": "opendirector", "args": ["--url", url, "mcp", "--files-root", str(root.resolve())]
        }
        params = StdioServerParameters(**config["mcpServers"]["opendirector"])
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools = {tool.name for tool in (await client.list_tools()).tools}
            assert {"asset_import", "generation_submit", "canvas_add_material", "project_list"} <= tools
            assert not {"skill_exec", "serve", "project_trash", "migration_run"} & tools

            async def call(tool, *, error=False, **args):
                result = await client.call_tool(tool, {"projectId": project, **args})
                assert result.isError == error, result.content[0].text
                return result.structuredContent

            assert (await call("project_create", name="stdio test"))["status"] == "applied"
            rejected = await call("asset_import", file="../plan.txt", kind="text", error=True)
            assert "configured directory" in rejected["error"]
            imported = await call("asset_import", file="plan.txt", kind="text")
            operation = str(uuid4())
            args = dict(asset=imported["assetId"], x=12, y=23, operationId=operation)
            item = await call("canvas_add_material", **args)
            assert (await call("canvas_add_material", **args))["itemId"] == item["itemId"]
            await call("canvas_add_material", **dict(args, x=5), error=True)
            obj = await call("query_object_get", objectId=item["itemId"])
            assert obj["position"] == {"x": 12, "y": 23}
            video = await call("video_create", model=model["id"], prompt="A sunset", duration=5,
                               x=420, y=10, reference_item=[item["itemId"]])
            assert video["next"]["tool"] == "generation_submit"
            stale = dict(video["next"]["arguments"], operationId=str(uuid4()), expectedSpecRevision=999,
                         expectedVersions=[dict(objectType="canvas_item", id=video["itemId"], revision=1)])
            denied = await call("generation_submit", error=True, **stale)
            assert not denied.get("jobIds")
            assert (await call("project_show", summary=True))["jobs"] == []
            submitted = await call("generation_submit", **video["next"]["arguments"])
            assert submitted["status"] == "accepted"
            job, = submitted["jobIds"]

        params.args = ["--url", url, "--project", project, "mcp", "--toolset", "video"]
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            draft = await client.call_tool("video_create", dict(model=model["id"], prompt="Second draft",
                                                                duration=5, x=840, y=10, reference_item=[item["itemId"]]))
            assert not draft.isError and "next" not in draft.structuredContent

        params.args = ["--url", url, "--project", project, "mcp", "--read-only"]
        params.env = {"OPENDIRECTOR_LANGUAGE": "zh-CN"}
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert not {"project_list", "project_create", "asset_import", "generation_submit"} & tools.keys()
            assert "工程" in tools["project_show"].description
            assert (await client.call_tool("project_show", {"projectId": str(uuid4())})).isError
            assert (await client.call_tool("generation_submit", {})).isError
            snapshot = (await client.call_tool("project_show", {})).structuredContent
            assert snapshot["references"][0]["source"]["id"] == item["itemId"]
            assert [j["id"] for j in snapshot["jobs"]] == [job]
            assert (await client.call_tool("job_show", {"job_id": job})).structuredContent["id"] == job

    run_with_api(tmp_path, check)


def test_mcp_unicode_and_large_motion(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDIRECTOR_DESKTOP_DATA", str(tmp_path / "desktop"))
    monkeypatch.setenv("PATH", sysconfig.get_path("scripts"), prepend=os.pathsep)
    project = str(uuid4())

    async def check(url):
        params = StdioServerParameters(command="opendirector", args=["--url", url, "mcp", "--toolset", "core",
                                                                  "--toolset", "motion"],
                                       env={"OPENDIRECTOR_LANGUAGE": "zh-CN", "PYTHONUTF8": "0"})
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()

            async def call(tool, **args):
                response = await client.call_tool(tool, dict(projectId=project, **args))
                assert not response.isError, response.content[0].text[:500]
                return response.structuredContent

            title = "星海 🎬"
            await call("project_create", name=title)
            assert (await call("project_show", summary=True))["project"]["name"] == title
            payload = dict(markdown="# 星海 🌏", title=title, x=0, y=0, operationId=str(uuid4()))
            first = await call("canvas_text_create", **payload)
            assert (await call("canvas_text_create", **payload))["itemId"] == first["itemId"]
            assert (await call("canvas_text_show", id=first["itemId"]))["text"] == payload["markdown"]
            stars = "".join(f'<circle cx="{n % 640}" cy="{n // 640}" r="1"><title>星</title></circle>'
                            for n in range(2350))
            html = f'<div data-clip-id="hero" data-track="shape" data-start="0" data-end="5"><svg>{stars}</svg></div>'
            assert len(html.encode()) > 131072
            saved = await call("motion_save_files", create=True, html=html, duration=5)
            scene = await call("query_object_get", objectId=saved["editorId"])
            assert scene["data"]["web"]["html"] == html

    run_with_api(tmp_path, check)


def run_with_api(tmp_path, check):
    async def run():
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            server = uvicorn.Server(uvicorn.Config(create_app(LocalProjects(tmp_path)), lifespan="off",
                                                   log_level="error", ws="none"))
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(60):
                    while not server.started:
                        if task.done():
                            await task
                        await asyncio.sleep(0.02)
                    await check(f"http://127.0.0.1:{listener.getsockname()[1]}")
            finally:
                server.should_exit = True
                await task

    asyncio.run(run())


def test_mcp_toolset_boundaries_and_schemas(tmp_path):
    from jsonschema import Draft202012Validator
    from opendirector.mcp_server import Settings, catalog

    subset = catalog(Settings(None, None, ("timeline", "editor")))
    assert set(subset) == {"timeline_create", "editor_create", "editor_save"}
    exposed = catalog(Settings(None, None, ("all",), tmp_path))
    assert {"timeline_export", "asset_download", "creation_batch", "motion_render"} <= exposed.keys()
    assert not {"skill_exec", "migration_run", "model_local", "project_trash"} & exposed.keys()
    for route in exposed.values():
        Draft202012Validator.check_schema(route.tool.inputSchema)
