from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from opendirector.application.motion import motion_director_agent as mda
from opendirector.application.motion.motion_director_agent import (
    MOTION_DIRECTOR_TOOLS,
    stream_motion_director_chat,
)
from opendirector.application.motion.motion_generation import MotionGeneration
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.web_search import (
    _parse_github_target,
    is_deepseek_api_url,
    is_openai_api_url,
    run_web_fetch,
    run_web_search,
)

pytestmark = pytest.mark.cpu


def test_provider_url_matchers_and_github_target_validation() -> None:
    assert is_deepseek_api_url("https://api.deepseek.com/v1") is True
    assert is_deepseek_api_url("https://api.deepseek.com") is True
    assert is_deepseek_api_url("https://api.deepseek.com.evil.example/v1") is False
    assert is_deepseek_api_url("ftp://api.deepseek.com/v1") is False
    assert is_openai_api_url("https://api.openai.com/v1") is True
    assert is_openai_api_url("https://evil.example/api.openai.com") is False

    assert _parse_github_target("https://github.com/vllm-project/vllm") == {
        "kind": "repo",
        "owner": "vllm-project",
        "repo": "vllm",
        "ref": "",
        "path": "",
    }
    assert _parse_github_target("https://github.com/vllm-project/vllm.git") == {
        "kind": "repo",
        "owner": "vllm-project",
        "repo": "vllm",
        "ref": "",
        "path": "",
    }
    assert _parse_github_target("https://github.com/vllm-project/vllm/blob/main/docs/design.md") == {
        "kind": "blob",
        "owner": "vllm-project",
        "repo": "vllm",
        "ref": "main",
        "path": "docs/design.md",
    }
    assert _parse_github_target("https://github.com/topics/llm") is None
    assert _parse_github_target("https://github.com/../..") is None
    assert _parse_github_target("https://github.com/vllm-project/vllm/blob/main/../../etc/passwd") is None


def test_run_web_search_deepseek_native_and_exa_mcp_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("TAVILY_API_KEY", "EXA_API_KEY", "BOCHA_API_KEY", "SERPER_API_KEY", "BRAVE_SEARCH_API_KEY"):
        monkeypatch.delenv(key, raising=False)

    ds_calls: list[httpx.Request] = []

    def ds_handler(request: httpx.Request) -> httpx.Response:
        ds_calls.append(request)
        assert str(request.url) == "https://api.deepseek.com/v1/tools/search"
        assert request.headers["authorization"] == "Bearer ds-secret-key"
        body = json.loads(request.content.decode("utf-8"))
        assert body == {"query": "vllm PagedAttention github", "count": 4}
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "vllm-project/vllm: High-throughput LLM serving",
                        "site_name": "GitHub",
                        "date": "2026-03-01",
                        "url": "https://github.com/vllm-project/vllm",
                        "summary": "vLLM uses PagedAttention for non-contiguous KV cache blocks and shared prefixes.",
                        "snippet": "Short snippet",
                    }
                ]
            },
        )

    res_ds = asyncio.run(
        run_web_search(
            "vllm PagedAttention github",
            max_results=4,
            active_config={
                "url": "https://api.deepseek.com/v1",
                "apiKey": "ds-secret-key",
                "modelId": "deepseek-flash",
            },
            transport=httpx.MockTransport(ds_handler),
        )
    )
    assert res_ds["ok"] is True
    assert res_ds["provider"] == "deepseek_search"
    assert len(ds_calls) == 1
    assert res_ds["results"][0]["url"] == "https://github.com/vllm-project/vllm"
    assert "PagedAttention" in res_ds["results"][0]["snippet"]
    assert res_ds["results"][0]["site"] == "GitHub"
    assert res_ds["results"][0]["date"] == "2026-03-01"

    def fallback_to_exa_mcp_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u == "https://api.openai.com/v1/responses":
            return httpx.Response(401, json={"error": {"message": "invalid_api_key"}})
        if u == "https://mcp.exa.ai/mcp":
            sse_payload = {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "Title: vllm-project/vllm\n"
                                "URL: https://github.com/vllm-project/vllm/\n"
                                "Published: 2026-01-15\n"
                                "Author: N/A\n"
                                "Highlights:\n"
                                "# vllm-project/vllm\n"
                                "PagedAttention KV cache engine.\n"
                                "---\n"
                                "Prefix caching enabled.\n\n"
                                "Title: PagedAttention Docs\n"
                                "URL: https://docs.vllm.ai/en/latest/design/paged_attention.html\n"
                                "Published: N/A\n"
                                "Highlights:\n"
                                "Block table maps logical KV blocks to physical blocks.\n"
                            ),
                        }
                    ]
                },
            }
            body_str = f"event: message\ndata: {json.dumps(sse_payload)}\n\n"
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=body_str.encode("utf-8"),
            )
        return httpx.Response(404)

    res_exa = asyncio.run(
        run_web_search(
            "vllm paged attention",
            active_config={
                "url": "https://api.openai.com/v1",
                "apiKey": "sk-expired-secret",
                "modelId": "gpt-5.6-luna",
            },
            transport=httpx.MockTransport(fallback_to_exa_mcp_handler),
        )
    )
    assert res_exa["ok"] is True
    assert res_exa["provider"] == "exa_mcp"
    assert res_exa["warnings"] == ["openai_web_search:http_401"]
    assert "sk-expired-secret" not in json.dumps(res_exa)
    assert len(res_exa["results"]) == 2
    assert res_exa["results"][0]["url"] == "https://github.com/vllm-project/vllm/"
    assert "Prefix caching enabled." in res_exa["results"][0]["snippet"]
    assert res_exa["results"][0]["date"] == "2026-01-15"
    assert res_exa["results"][1]["title"] == "PagedAttention Docs"


def test_run_web_fetch_github_repo_404_rate_limit_and_deepseek_fallback() -> None:
    def gh_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u == "https://api.github.com/repos/vllm-project/vllm":
            return httpx.Response(
                200,
                json={
                    "full_name": "vllm-project/vllm",
                    "description": "A high-throughput and memory-efficient LLM engine",
                    "stargazers_count": 48000,
                    "language": "Python",
                    "homepage": "https://docs.vllm.ai",
                    "topics": ["llm", "inference"],
                },
            )
        if u == "https://api.github.com/repos/vllm-project/vllm/readme":
            return httpx.Response(200, text="## Overview\n\nvLLM implements PagedAttention and prefix sharing.")
        if u == "https://api.github.com/repos/vllm-project/vllm-gr":
            return httpx.Response(404, json={"message": "Not Found"})
        if u == "https://api.github.com/repos/vllm-project/vllm-gr/readme":
            return httpx.Response(404, json={"message": "Not Found"})
        if u == "https://api.github.com/repos/org/rate-limited":
            return httpx.Response(403, json={"message": "API rate limit exceeded"})
        if u == "https://api.github.com/repos/org/rate-limited/readme":
            return httpx.Response(403, json={"message": "API rate limit exceeded"})
        if u == "https://raw.githubusercontent.com/org/rate-limited/HEAD/README.md":
            return httpx.Response(200, text="# Rate Limited Repo\n\nRecovered via raw README.")
        return httpx.Response(404)

    transport = httpx.MockTransport(gh_handler)

    ok_repo = asyncio.run(run_web_fetch("github.com/vllm-project/vllm", transport=transport))
    assert ok_repo["ok"] is True
    assert ok_repo["provider"] == "github"
    assert "Stars: 48000" in ok_repo["content"]
    assert "PagedAttention and prefix sharing" in ok_repo["content"]

    missing_repo = asyncio.run(run_web_fetch("https://github.com/vllm-project/vllm-gr", transport=transport))
    assert missing_repo["ok"] is False
    assert missing_repo["provider"] == "github"
    assert missing_repo["statusCode"] == 404

    raw_fallback = asyncio.run(run_web_fetch("https://github.com/org/rate-limited", transport=transport))
    assert raw_fallback["ok"] is True
    assert raw_fallback["provider"] == "github_raw"
    assert raw_fallback["warnings"] == ["github_api:http_403"]
    assert "Recovered via raw README." in raw_fallback["content"]

    def ds_then_direct_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u == "https://api.deepseek.com/v1/tools/fetch":
            return httpx.Response(504, text="gateway timeout")
        if u == "https://93.184.216.34/docs":
            assert request.headers["host"] == "docs.example.com"
            assert request.extensions.get("sni_hostname") == "docs.example.com"
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text=(
                    "<html><head><title>Engine Guide</title>"
                    '<meta name="description" content="Zero-copy KV paging">'
                    "<style>.x{color:red}</style><script>alert(1)</script></head>"
                    "<body><h1>Architecture</h1><p>Shared prefix blocks.</p>"
                    "<pre><code>block_size = 16</code></pre></body></html>"
                ),
            )
        return httpx.Response(404)

    async def fake_public_resolver(target_url: str) -> tuple[httpx.URL, dict[str, str], dict[str, Any]]:
        parsed = httpx.URL(target_url)
        return (
            parsed.copy_with(host="93.184.216.34"),
            {"Host": parsed.host, "Connection": "close"},
            {"sni_hostname": parsed.host},
        )

    fetched_html = asyncio.run(
        run_web_fetch(
            "https://docs.example.com/docs",
            active_config={
                "url": "https://api.deepseek.com/v1",
                "apiKey": "ds-key",
                "modelId": "deepseek-flash",
            },
            transport=httpx.MockTransport(ds_then_direct_handler),
            resolve_public=fake_public_resolver,
        )
    )
    assert fetched_html["ok"] is True
    assert fetched_html["provider"] == "direct"
    assert fetched_html["title"] == "Engine Guide"
    assert fetched_html["warnings"] == ["deepseek_fetch:http_504"]
    assert "alert(1)" not in fetched_html["content"]
    assert "Zero-copy KV paging" in fetched_html["content"]
    assert "# Architecture" in fetched_html["content"]
    assert "block_size = 16" in fetched_html["content"]


def test_run_web_fetch_blocks_private_targets_and_private_redirects() -> None:
    for blocked in (
        "http://127.0.0.1:18000/api/model-configs",
        "http://localhost:8000/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.1/admin",
        "http://[::1]:18000/",
    ):
        res = asyncio.run(run_web_fetch(blocked))
        assert res["ok"] is False
        assert "non-public" in res["error"]

    from opendirector.integrations.web_search import _UnsafeFetchTargetError

    async def redirect_guard(target_url: str) -> tuple[httpx.URL, dict[str, str], dict[str, Any]]:
        parsed = httpx.URL(target_url)
        if parsed.host in {"127.0.0.1", "localhost"}:
            raise _UnsafeFetchTargetError()
        return (
            parsed.copy_with(host="93.184.216.34"),
            {"Host": parsed.host, "Connection": "close"},
            {"sni_hostname": parsed.host},
        )

    def redirect_to_loopback(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://127.0.0.1:18000/internal"})

    redir_res = asyncio.run(
        run_web_fetch(
            "https://public.example.com/start",
            transport=httpx.MockTransport(redirect_to_loopback),
            resolve_public=redirect_guard,
        )
    )
    assert redir_res["ok"] is False
    assert "non-public" in redir_res["error"]


def test_motion_director_does_not_borrow_unrelated_openai_key_and_runs_web_fetch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool_names = {t["function"]["name"] for t in MOTION_DIRECTOR_TOOLS}
    assert {"web_search", "web_fetch"} <= tool_names

    store = LocalProjects(tmp_path)
    configs = ModelConfigs(store.repository)
    configs.save("agent", "https://api.openai.com/v1", "gpt-5.6-luna", "sk-stale-openai-401")
    ds_entry = configs.save("agent", "https://api.deepseek.com/v1", "deepseek-flash", "sk-live-deepseek")

    seen_search_configs: list[dict[str, Any] | None] = []
    seen_fetch_calls: list[tuple[str, dict[str, Any] | None]] = []

    async def fake_search(query: str, *, active_config: dict[str, Any] | None = None, **_kwargs: Any) -> dict[str, Any]:
        seen_search_configs.append(active_config)
        return {
            "ok": True,
            "provider": "deepseek_search",
            "results": [{"title": query, "url": "https://github.com/vllm-project/vllm", "snippet": "PagedAttention"}],
        }

    async def fake_fetch(url: str, *, active_config: dict[str, Any] | None = None, **_kwargs: Any) -> dict[str, Any]:
        seen_fetch_calls.append((url, active_config))
        return {
            "ok": True,
            "url": url,
            "provider": "github",
            "title": "vllm-project/vllm",
            "content": "# vllm\nPagedAttention and shared prefix KV cache.",
        }

    monkeypatch.setattr(mda, "run_web_search", fake_search)
    monkeypatch.setattr(mda, "run_web_fetch", fake_fetch)

    class _ParallelWebChat:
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
                            {
                                "id": "ws-1",
                                "type": "function",
                                "function": {"name": "web_search", "arguments": '{"query":"vllm PagedAttention"}'},
                            },
                            {
                                "id": "wf-1",
                                "type": "function",
                                "function": {
                                    "name": "web_fetch",
                                    "arguments": '{"url":"github.com/vllm-project/vllm","maxChars":4000}',
                                },
                            },
                        ],
                    },
                }
            else:
                yield {"type": "delta", "text": "Verified README."}
                yield {"type": "assistant_message", "message": {"role": "assistant", "content": "Verified README."}}

    mg = MotionGeneration(configs, _ParallelWebChat())

    async def _collect() -> list[dict[str, Any]]:
        return [
            ev
            async for ev in stream_motion_director_chat(
                mg,
                model_id=ds_entry["id"],
                messages=[{"role": "user", "content": "介绍一下 github.com/vllm-project/vllm"}],
            )
        ]

    events = asyncio.run(_collect())
    assert len(seen_search_configs) == 1
    assert seen_search_configs[0] is not None
    assert seen_search_configs[0]["url"] == "https://api.deepseek.com/v1"
    assert seen_search_configs[0]["apiKey"] == "sk-live-deepseek"

    assert len(seen_fetch_calls) == 1
    assert seen_fetch_calls[0][0] == "github.com/vllm-project/vllm"
    assert seen_fetch_calls[0][1] is not None
    assert seen_fetch_calls[0][1]["url"] == "https://api.deepseek.com/v1"

    tool_ends = {ev["name"]: ev for ev in events if ev.get("type") == "tool_end"}
    assert tool_ends["web_search"]["status"] == "complete"
    assert tool_ends["web_search"]["summary"] == "1 sources · deepseek_search"
    assert tool_ends["web_fetch"]["status"] == "complete"
    assert tool_ends["web_fetch"]["summary"].endswith("chars · github")


def test_exa_api_key_search_and_web_fetch_size_binary_and_slash_ref_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in ("TAVILY_API_KEY", "BOCHA_API_KEY", "SERPER_API_KEY", "BRAVE_SEARCH_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("EXA_API_KEY", "exa-test-key")

    def exa_api_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.exa.ai/search"
        assert request.headers["x-api-key"] == "exa-test-key"
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "vLLM PagedAttention Architecture",
                        "url": "https://docs.vllm.ai/paged-attention",
                        "highlights": ["Logical KV blocks map to physical blocks.", "Shared prefixes avoid copies."],
                        "publishedDate": "2026-02-10",
                    }
                ]
            },
        )

    res_exa_key = asyncio.run(
        run_web_search("vllm paged attention", transport=httpx.MockTransport(exa_api_handler))
    )
    assert res_exa_key["ok"] is True
    assert res_exa_key["provider"] == "exa"
    assert res_exa_key["results"][0]["date"] == "2026-02-10"
    assert "Shared prefixes avoid copies." in res_exa_key["results"][0]["snippet"]

    oversized_body = b"A" * (2 * 1024 * 1024 + 64)

    def bounds_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u == "https://93.184.216.34/huge.txt":
            return httpx.Response(200, headers={"content-type": "text/plain"}, content=oversized_body)
        if u == "https://93.184.216.34/poster.png":
            return httpx.Response(200, headers={"content-type": "image/png"}, content=b"\x89PNG\r\n\x1a\n")
        if u == "https://93.184.216.34/weights.bin":
            return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"GGUF\x00\x01\x02\x03")
        if u.startswith("https://api.github.com/repos/org/proj/contents/huge.md"):
            return httpx.Response(200, headers={"content-type": "text/plain"}, content=oversized_body)
        if u.startswith("https://api.github.com/repos/org/proj/contents/model.safetensors"):
            return httpx.Response(200, headers={"content-type": "text/plain"}, content=b"BIN\x00\x00WEIGHTS")
        if u.startswith("https://api.github.com/repos/org/proj/contents/v1/README.md"):
            return httpx.Response(404, json={"message": "Not Found"})
        if u == "https://raw.githubusercontent.com/org/proj/release/v1/README.md":
            return httpx.Response(200, headers={"content-type": "text/plain"}, text="# Release v1\n\nSlash branch README.")
        return httpx.Response(404)

    async def fake_public_resolver(target_url: str) -> tuple[httpx.URL, dict[str, str], dict[str, Any]]:
        parsed = httpx.URL(target_url)
        return (
            parsed.copy_with(host="93.184.216.34"),
            {"Host": parsed.host, "Connection": "close"},
            {"sni_hostname": parsed.host},
        )

    transport = httpx.MockTransport(bounds_handler)

    direct_huge = asyncio.run(
        run_web_fetch("https://cdn.example.com/huge.txt", transport=transport, resolve_public=fake_public_resolver)
    )
    assert direct_huge["ok"] is False
    assert "2 MB text fetch limit" in direct_huge["error"]

    direct_png = asyncio.run(
        run_web_fetch("https://cdn.example.com/poster.png", transport=transport, resolve_public=fake_public_resolver)
    )
    assert direct_png["ok"] is False
    assert "Unsupported binary content-type 'image/png'" in direct_png["error"]

    direct_nul = asyncio.run(
        run_web_fetch("https://cdn.example.com/weights.bin", transport=transport, resolve_public=fake_public_resolver)
    )
    assert direct_nul["ok"] is False
    assert "Unsupported binary content-type" in direct_nul["error"]

    gh_huge = asyncio.run(
        run_web_fetch("https://github.com/org/proj/blob/main/huge.md", transport=transport, resolve_public=None)
    )
    assert gh_huge["ok"] is False
    assert gh_huge["provider"] == "github"
    assert "2 MB text fetch limit" in gh_huge["error"]

    gh_bin = asyncio.run(
        run_web_fetch("https://github.com/org/proj/blob/main/model.safetensors", transport=transport, resolve_public=None)
    )
    assert gh_bin["ok"] is False
    assert gh_bin["provider"] == "github"
    assert "Unsupported binary content-type" in gh_bin["error"]

    gh_slash_branch = asyncio.run(
        run_web_fetch("https://github.com/org/proj/blob/release/v1/README.md", transport=transport, resolve_public=None)
    )
    assert gh_slash_branch["ok"] is True
    assert gh_slash_branch["provider"] == "github_raw"
    assert "Slash branch README." in gh_slash_branch["content"]


def test_github_fast_path_enforces_per_hop_public_target_before_contacting_transport() -> None:
    from opendirector.integrations.web_search import _UnsafeFetchTargetError

    contacted: list[tuple[str, str, str | None]] = []
    checked_urls: list[str] = []

    host_ip_map = {
        "github.com": "140.82.121.4",
        "api.github.com": "140.82.121.6",
        "raw.githubusercontent.com": "185.199.108.133",
    }

    async def strict_resolver(target_url: str) -> tuple[httpx.URL, dict[str, str], dict[str, Any]]:
        checked_urls.append(target_url)
        parsed = httpx.URL(target_url)
        pinned_ip = host_ip_map.get(parsed.host)
        if not pinned_ip:
            raise _UnsafeFetchTargetError()
        return (
            parsed.copy_with(host=pinned_ip),
            {"Host": parsed.host, "Connection": "close"},
            {"sni_hostname": parsed.host},
        )

    def mock_github_transport(request: httpx.Request) -> httpx.Response:
        host_hdr = request.headers.get("host", "")
        sni_ext = request.extensions.get("sni_hostname")
        contacted.append((str(request.url), host_hdr, sni_ext))
        path = request.url.path
        if request.url.host not in {"140.82.121.6", "185.199.108.133"}:
            raise AssertionError(f"Unpinned or non-public destination contacted: {request.url}")
        if path == "/repos/org/evil-redirect":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:18000/api/model-configs"})
        if path == "/repos/org/evil-redirect/readme":
            return httpx.Response(404)
        if path == "/repos/org/evil-dns-redirect":
            return httpx.Response(301, headers={"location": "https://private.internal.example/secret"})
        if path == "/repos/org/evil-dns-redirect/readme":
            return httpx.Response(404)
        if path in {"/repos/org/raw-evil", "/repos/org/raw-evil/readme"}:
            return httpx.Response(403, json={"message": "rate limit"})
        if path == "/org/raw-evil/HEAD/README.md":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
        if path == "/repos/org/renamed":
            return httpx.Response(301, headers={"location": "https://api.github.com/repositories/42"})
        if path == "/repositories/42":
            return httpx.Response(
                200,
                json={
                    "full_name": "org/new-name",
                    "description": "Renamed repository",
                    "stargazers_count": 99,
                    "language": "Python",
                },
            )
        if path == "/repos/org/renamed/readme":
            return httpx.Response(301, headers={"location": "https://api.github.com/repositories/42/readme"})
        if path == "/repositories/42/readme":
            return httpx.Response(200, text="# Renamed Repo\n\nValidated per hop.")
        return httpx.Response(404)

    transport = httpx.MockTransport(mock_github_transport)

    blocked_api_calls: list[httpx.Request] = []

    async def reject_api_host(target_url: str) -> tuple[httpx.URL, dict[str, str], dict[str, Any]]:
        parsed = httpx.URL(target_url)
        if parsed.host == "github.com":
            return (
                parsed.copy_with(host="140.82.121.4"),
                {"Host": "github.com", "Connection": "close"},
                {"sni_hostname": "github.com"},
            )
        raise _UnsafeFetchTargetError()

    res_pre_req = asyncio.run(
        run_web_fetch(
            "https://github.com/org/never-sent",
            transport=httpx.MockTransport(lambda req: blocked_api_calls.append(req) or httpx.Response(200)),
            resolve_public=reject_api_host,
        )
    )
    assert res_pre_req["ok"] is False
    assert res_pre_req["provider"] == "github"
    assert blocked_api_calls == []

    contacted.clear()
    res_loopback_hop = asyncio.run(
        run_web_fetch("https://github.com/org/evil-redirect", transport=transport, resolve_public=strict_resolver)
    )
    assert res_loopback_hop["ok"] is False
    assert res_loopback_hop["provider"] == "github"
    assert "non-public" in res_loopback_hop["error"]
    assert all("127.0.0.1" not in url for url, _, _ in contacted)

    contacted.clear()
    res_dns_hop = asyncio.run(
        run_web_fetch("https://github.com/org/evil-dns-redirect", transport=transport, resolve_public=strict_resolver)
    )
    assert res_dns_hop["ok"] is False
    assert res_dns_hop["provider"] == "github"
    assert all("private.internal" not in url and "private.internal" not in (host or "") for url, host, _ in contacted)

    contacted.clear()
    res_raw_hop = asyncio.run(
        run_web_fetch("https://github.com/org/raw-evil", transport=transport, resolve_public=strict_resolver)
    )
    assert res_raw_hop["ok"] is False
    assert res_raw_hop["provider"] == "github"
    assert all("169.254.169.254" not in url for url, _, _ in contacted)

    contacted.clear()
    checked_urls.clear()
    res_valid_rename = asyncio.run(
        run_web_fetch("https://github.com/org/renamed", transport=transport, resolve_public=strict_resolver)
    )
    assert res_valid_rename["ok"] is True
    assert res_valid_rename["provider"] == "github"
    assert "Validated per hop." in res_valid_rename["content"]
    assert "https://api.github.com/repositories/42" in checked_urls
    assert "https://api.github.com/repositories/42/readme" in checked_urls
    assert len(contacted) == 4
    assert all(url.startswith("https://140.82.121.6/") for url, _, _ in contacted)
    assert all(host == "api.github.com" and sni == "api.github.com" for _, host, sni in contacted)
