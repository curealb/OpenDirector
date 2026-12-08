from __future__ import annotations

import asyncio
from html.parser import HTMLParser
import json
import logging
import os
import re
from typing import Any, Awaitable, Callable
from urllib.parse import quote, urlparse, urlsplit

import httpx

from opendirector.integrations.http_settings import public_target, trust_environment

logger = logging.getLogger(__name__)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_WS_RE = re.compile(r"\s+")
_MULTI_NL_RE = re.compile(r"\n{3,}")
_BARE_HOST_URL_RE = re.compile(r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:/[^\s]*)?$")
_GH_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
_EXA_BLOCK_RE = re.compile(r"(?m)^Title:\s+")
_USER_AGENT = "OpenDirector/0.1.7 (https://github.com/ThinkFlowLab/OpenDirector; httpx)"
_MAX_FETCH_BYTES = 2 * 1024 * 1024

_GITHUB_RESERVED_OWNERS = frozenset(
    {
        "about",
        "account",
        "apps",
        "codespaces",
        "collections",
        "contact",
        "customer-stories",
        "enterprise",
        "events",
        "explore",
        "features",
        "gist",
        "issues",
        "login",
        "marketplace",
        "new",
        "notifications",
        "orgs",
        "organizations",
        "pricing",
        "pulls",
        "readme",
        "search",
        "security",
        "sessions",
        "settings",
        "signup",
        "site",
        "sponsors",
        "team",
        "topics",
        "trending",
        "users",
    }
)

_SKIP_HTML_TAGS = frozenset({"script", "style", "noscript", "svg", "template", "canvas"})
_BLOCK_HTML_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "dd",
        "details",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "form",
        "header",
        "hr",
        "main",
        "nav",
        "ol",
        "p",
        "section",
        "summary",
        "table",
        "tr",
        "ul",
    }
)
_HEADING_LEVELS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


class _UnsafeFetchTargetError(Exception):
    pass


class _UnresolvedFetchTargetError(Exception):
    pass


class _FetchPayloadTooLargeError(Exception):
    pass


class _RedirectError(Exception):
    def __init__(self, message: str, final_url: str) -> None:
        super().__init__(message)
        self.message = message
        self.final_url = final_url


def _host_of(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme.lower() not in {"http", "https"}:
        return ""
    return (parts.hostname or "").rstrip(".").lower()


def is_openai_api_url(raw: Any) -> bool:
    return _host_of(raw) == "api.openai.com"


def is_deepseek_api_url(raw: Any) -> bool:
    return _host_of(raw) == "api.deepseek.com"


def _has_bearer_key(config: dict[str, Any] | None) -> bool:
    return bool(
        isinstance(config, dict)
        and config.get("authMode") != "none"
        and str(config.get("apiKey") or "").strip()
    )


def _deepseek_tools_url(base_url: str, tool_path: str) -> str:
    parts = urlsplit(base_url.strip())
    return f"{parts.scheme}://{parts.netloc}/v1/tools/{tool_path.lstrip('/')}"


def _clean_text(text: str | None, limit: int = 420) -> str:
    cleaned = _WS_RE.sub(" ", _HTML_TAG_RE.sub("", str(text or ""))).strip()
    if len(cleaned) > limit:
        return cleaned[: limit - 1].rstrip() + "…"
    return cleaned


def _truncate_markdown(text: str, limit: int) -> tuple[str, bool]:
    normalized = _MULTI_NL_RE.sub("\n\n", text.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if len(normalized) <= limit:
        return normalized, False
    return normalized[: max(1, limit - 1)].rstrip() + "…", True


def _safe_http_url(url: str | None) -> str:
    raw = str(url or "").strip()
    if not raw or re.search(r"[\x00-\x20\x7f]", raw):
        return ""
    try:
        parsed = urlparse(raw)
        if (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and parsed.username is None
            and parsed.password is None
        ):
            return raw
    except Exception:
        pass
    return ""


def _normalize_input_url(raw: str | None) -> str:
    candidate = str(raw or "").strip()
    if not candidate:
        return ""
    if not candidate.startswith(("http://", "https://")) and _BARE_HOST_URL_RE.match(candidate):
        candidate = f"https://{candidate}"
    return _safe_http_url(candidate)


class _HtmlMarkdownExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.meta_description = ""
        self.chunks: list[str] = []
        self._in_title = False
        self._skip_depth = 0
        self._in_pre = False
        self._in_code = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._skip_depth > 0:
            if t in _SKIP_HTML_TAGS:
                self._skip_depth += 1
            return
        if t in _SKIP_HTML_TAGS:
            self._skip_depth = 1
            return
        if t == "title":
            self._in_title = True
            return
        if t == "meta":
            attr_map = {str(k or "").lower(): str(v or "") for k, v in attrs}
            key = (attr_map.get("name") or attr_map.get("property") or "").lower()
            content = attr_map.get("content", "").strip()
            if content and key in {"description", "og:description"} and not self.meta_description:
                self.meta_description = content
            return
        if t in _HEADING_LEVELS:
            hashes = "#" * _HEADING_LEVELS[t]
            self.chunks.append(f"\n\n{hashes} ")
        elif t == "li":
            self.chunks.append("\n- ")
        elif t == "br":
            self.chunks.append("\n")
        elif t == "pre":
            self._in_pre = True
            self.chunks.append("\n\n```\n")
        elif t == "code" and not self._in_pre:
            self._in_code = True
            self.chunks.append("`")
        elif t in {"td", "th"}:
            self.chunks.append(" | ")
        elif t in _BLOCK_HTML_TAGS:
            self.chunks.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._skip_depth > 0:
            if t in _SKIP_HTML_TAGS:
                self._skip_depth = max(0, self._skip_depth - 1)
            return
        if t == "title":
            self._in_title = False
            return
        if t == "pre":
            self._in_pre = False
            self.chunks.append("\n```\n\n")
        elif t == "code" and self._in_code:
            self._in_code = False
            self.chunks.append("`")
        elif t in _HEADING_LEVELS or t in _BLOCK_HTML_TAGS:
            self.chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        if self._in_pre:
            self.chunks.append(data)
            return
        collapsed = _WS_RE.sub(" ", data)
        if collapsed.strip():
            self.chunks.append(collapsed)
        elif self.chunks and not self.chunks[-1].endswith((" ", "\n", "`")):
            self.chunks.append(" ")


def _html_to_markdown(raw_html: str) -> tuple[str, str]:
    parser = _HtmlMarkdownExtractor()
    parser.feed(raw_html)
    parser.close()
    title = _clean_text("".join(parser.title_parts), 200)
    raw_lines = "".join(parser.chunks).splitlines()
    cleaned_lines: list[str] = []
    in_fence = False
    for line in raw_lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            cleaned_lines.append("```")
            continue
        if in_fence:
            cleaned_lines.append(line.rstrip())
            continue
        compact = re.sub(r"[ \t]+", " ", line).strip()
        if compact in {"|", "| |"}:
            continue
        if compact.startswith("| "):
            compact = compact[2:].strip()
        cleaned_lines.append(compact)
    body = _MULTI_NL_RE.sub("\n\n", "\n".join(cleaned_lines)).strip()
    if parser.meta_description and parser.meta_description not in body[:600]:
        desc = _clean_text(parser.meta_description, 400)
        body = f"> {desc}\n\n{body}".strip() if body else desc
    return title, body


def _reconstruct_openalex_abstract(inv_index: Any, limit: int = 360) -> str:
    if not isinstance(inv_index, dict) or not inv_index:
        return ""
    words: dict[int, str] = {}
    for word, positions in inv_index.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and 0 <= pos < 200:
                words[pos] = word
    if not words:
        return ""
    text = " ".join(words[idx] for idx in sorted(words))
    return _clean_text(text, limit=limit)


async def _search_tavily(
    client: httpx.AsyncClient,
    api_key: str,
    query: str,
    max_results: int,
    warnings: list[str],
) -> dict[str, Any] | None:
    resp = await client.post(
        "https://api.tavily.com/search",
        json={
            "api_key": api_key,
            "query": query,
            "max_results": max_results,
            "include_answer": True,
            "search_depth": "basic",
        },
        timeout=15.0,
    )
    if resp.status_code != 200:
        warnings.append(f"tavily:http_{resp.status_code}")
        return None
    data = resp.json()
    results: list[dict[str, str]] = []
    for item in data.get("results") or []:
        url = _safe_http_url(item.get("url"))
        title = _clean_text(item.get("title"), 160)
        snippet = _clean_text(item.get("content"), 420)
        if title or snippet:
            results.append({"title": title, "url": url, "snippet": snippet, "source": "tavily"})
    summary = _clean_text(data.get("answer"), 900)
    if not results and not summary:
        return None
    return {"ok": True, "query": query, "provider": "tavily", "summary": summary, "results": results[:max_results]}


async def _search_exa_api(
    client: httpx.AsyncClient,
    api_key: str,
    query: str,
    max_results: int,
    warnings: list[str],
) -> dict[str, Any] | None:
    resp = await client.post(
        "https://api.exa.ai/search",
        headers={"x-api-key": api_key, "Content-Type": "application/json"},
        json={
            "query": query,
            "numResults": max_results,
            "contents": {"highlights": {"numSentences": 3}},
        },
        timeout=15.0,
    )
    if resp.status_code != 200:
        warnings.append(f"exa:http_{resp.status_code}")
        return None
    data = resp.json()
    results: list[dict[str, str]] = []
    for item in (data.get("results") or [])[:max_results]:
        url = _safe_http_url(item.get("url"))
        title = _clean_text(item.get("title") or (urlparse(url).netloc if url else ""), 180)
        highlights = item.get("highlights")
        raw_snip = " ".join(str(h) for h in highlights if h) if isinstance(highlights, list) else str(item.get("text") or "")
        snippet = _clean_text(raw_snip, 520)
        if title or snippet:
            entry: dict[str, str] = {"title": title, "url": url, "snippet": snippet, "source": "exa"}
            pub = _clean_text(item.get("publishedDate"), 40)
            if pub:
                entry["date"] = pub
            results.append(entry)
    if not results:
        return None
    return {"ok": True, "query": query, "provider": "exa", "summary": "", "results": results}


async def _search_bocha(
    client: httpx.AsyncClient,
    api_key: str,
    query: str,
    max_results: int,
    warnings: list[str],
) -> dict[str, Any] | None:
    resp = await client.post(
        "https://api.bochaai.com/v1/web-search",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"query": query, "summary": True, "count": max_results},
        timeout=15.0,
    )
    if resp.status_code != 200:
        warnings.append(f"bocha:http_{resp.status_code}")
        return None
    body = resp.json()
    web_pages = ((body.get("data") or {}).get("webPages") or {}).get("value") or []
    results: list[dict[str, str]] = []
    for item in web_pages[:max_results]:
        url = _safe_http_url(item.get("url"))
        title = _clean_text(item.get("name"), 160)
        snippet = _clean_text(item.get("summary") or item.get("snippet"), 420)
        if title or snippet:
            results.append({"title": title, "url": url, "snippet": snippet, "source": "bocha"})
    if not results:
        return None
    return {"ok": True, "query": query, "provider": "bocha", "summary": "", "results": results}


async def _search_serper(
    client: httpx.AsyncClient,
    api_key: str,
    query: str,
    language: str,
    max_results: int,
    warnings: list[str],
) -> dict[str, Any] | None:
    resp = await client.post(
        "https://google.serper.dev/search",
        headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
        json={"q": query, "hl": "zh-cn" if language == "zh-CN" else "en", "num": max_results},
        timeout=15.0,
    )
    if resp.status_code != 200:
        warnings.append(f"serper:http_{resp.status_code}")
        return None
    data = resp.json()
    results: list[dict[str, str]] = []
    for item in (data.get("organic") or [])[:max_results]:
        url = _safe_http_url(item.get("link"))
        title = _clean_text(item.get("title"), 160)
        snippet = _clean_text(item.get("snippet"), 420)
        if title or snippet:
            results.append({"title": title, "url": url, "snippet": snippet, "source": "serper"})
    if not results:
        return None
    return {"ok": True, "query": query, "provider": "serper", "summary": "", "results": results}


async def _search_brave(
    client: httpx.AsyncClient,
    api_key: str,
    query: str,
    max_results: int,
    warnings: list[str],
) -> dict[str, Any] | None:
    resp = await client.get(
        "https://api.search.brave.com/res/v1/web/search",
        headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
        params={"q": query, "count": max_results},
        timeout=15.0,
    )
    if resp.status_code != 200:
        warnings.append(f"brave:http_{resp.status_code}")
        return None
    data = resp.json()
    results: list[dict[str, str]] = []
    for item in ((data.get("web") or {}).get("results") or [])[:max_results]:
        url = _safe_http_url(item.get("url"))
        title = _clean_text(item.get("title"), 160)
        snippet = _clean_text(item.get("description"), 420)
        if title or snippet:
            results.append({"title": title, "url": url, "snippet": snippet, "source": "brave"})
    if not results:
        return None
    return {"ok": True, "query": query, "provider": "brave", "summary": "", "results": results}


async def _search_deepseek(
    client: httpx.AsyncClient,
    deepseek_config: dict[str, Any],
    query: str,
    max_results: int,
    warnings: list[str],
) -> dict[str, Any] | None:
    base_url = str(deepseek_config.get("url") or "").strip()
    api_key = str(deepseek_config.get("apiKey") or "").strip()
    if not base_url or not api_key:
        return None
    endpoint = _deepseek_tools_url(base_url, "search")
    resp = await client.post(
        endpoint,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"query": query[:128], "count": max_results},
        timeout=20.0,
    )
    if resp.status_code != 200:
        logger.warning("web_search.deepseek_search.http_%s", resp.status_code)
        warnings.append(f"deepseek_search:http_{resp.status_code}")
        return None
    data = resp.json()
    results: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for item in (data.get("results") or [])[:max_results]:
        if not isinstance(item, dict):
            continue
        url = _safe_http_url(item.get("url"))
        if url and url in seen_urls:
            continue
        if url:
            seen_urls.add(url)
        title = _clean_text(item.get("title") or (urlparse(url).netloc if url else ""), 180)
        snippet = _clean_text(item.get("summary") or item.get("snippet"), 700)
        if not title and not snippet:
            continue
        entry: dict[str, str] = {
            "title": title,
            "url": url,
            "snippet": snippet,
            "source": "deepseek_search",
        }
        date_val = _clean_text(item.get("date"), 40)
        if date_val:
            entry["date"] = date_val
        site_val = _clean_text(item.get("site_name"), 60)
        if site_val:
            entry["site"] = site_val
        results.append(entry)
    if not results:
        return None
    return {
        "ok": True,
        "query": query,
        "provider": "deepseek_search",
        "summary": "",
        "results": results,
    }


async def _search_openai_responses(
    client: httpx.AsyncClient,
    openai_config: dict[str, Any],
    query: str,
    language: str,
    max_results: int,
    warnings: list[str],
) -> dict[str, Any] | None:
    base_url = str(openai_config.get("url") or "").strip().rstrip("/")
    api_key = str(openai_config.get("apiKey") or "").strip()
    model_id = str(openai_config.get("modelId") or "").strip()
    if not base_url or not api_key or not model_id:
        return None
    endpoint = base_url if base_url.endswith("/responses") else f"{base_url}/responses"
    instructions = (
        "你是一个严谨的事实检索助手。使用联网搜索查证问题，并用简体中文输出 4-6 条简洁、可核实的要点（保留准确学名、数据、条件和来源，绝不编造）。"
        if language == "zh-CN"
        else "You are a concise fact-checking search helper. Use web search and return 4-6 verified bullet points with exact names, figures, and conditions."
    )
    payload: dict[str, Any] = {
        "model": model_id,
        "instructions": instructions,
        "input": query,
        "tools": [{"type": "web_search"}],
        "max_output_tokens": 900,
        "store": False,
    }
    lower_mid = model_id.lower()
    if lower_mid.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4")):
        payload["reasoning"] = {"effort": "low"}

    resp = await client.post(
        endpoint,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=30.0,
    )
    if resp.status_code != 200:
        logger.warning("web_search.openai_responses.http_%s", resp.status_code)
        warnings.append(f"openai_web_search:http_{resp.status_code}")
        return None
    data = resp.json()
    summary_parts: list[str] = []
    results: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for item in data.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for part in item.get("content") or []:
            if not isinstance(part, dict) or part.get("type") != "output_text":
                continue
            txt = str(part.get("text") or "").strip()
            if txt:
                summary_parts.append(txt)
            for ann in part.get("annotations") or []:
                if not isinstance(ann, dict) or ann.get("type") != "url_citation":
                    continue
                url = _safe_http_url(ann.get("url"))
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                results.append(
                    {
                        "title": _clean_text(ann.get("title") or urlparse(url).netloc, 160),
                        "url": url,
                        "snippet": "",
                        "source": "openai_web_search",
                    }
                )
    summary = "\n".join(summary_parts).strip()[:2400]
    if not summary and not results:
        return None
    return {
        "ok": True,
        "query": query,
        "provider": "openai_web_search",
        "summary": summary,
        "results": results[:max_results],
    }


def _parse_exa_mcp_text(raw_text: str, max_results: int) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    chunks = _EXA_BLOCK_RE.split(raw_text)
    for chunk in chunks[1:]:
        lines = chunk.splitlines()
        if not lines:
            continue
        title_line = lines[0].strip()
        url_val = ""
        pub_val = ""
        body_start = 1
        for idx, line in enumerate(lines[1:7], start=1):
            if line.startswith("URL:"):
                url_val = _safe_http_url(line[4:].strip())
                body_start = idx + 1
            elif line.startswith("Published:"):
                cand = line[10:].strip()
                if cand and cand.upper() != "N/A":
                    pub_val = _clean_text(cand, 40)
                body_start = max(body_start, idx + 1)
            elif line.startswith("Author:"):
                body_start = max(body_start, idx + 1)
            elif line.startswith(("Highlights:", "Text:")):
                rest = line.split(":", 1)[1].strip()
                if rest:
                    lines[idx] = rest
                    body_start = idx
                else:
                    body_start = idx + 1
                break
        if not url_val or url_val in seen_urls:
            continue
        seen_urls.add(url_val)
        body_lines = [ln for ln in lines[body_start:] if ln.strip() != "---"]
        snippet = _clean_text(" ".join(body_lines), 600)
        title = _clean_text(title_line or urlparse(url_val).netloc, 180)
        entry: dict[str, str] = {
            "title": title,
            "url": url_val,
            "snippet": snippet,
            "source": "exa_mcp",
        }
        if pub_val:
            entry["date"] = pub_val
        results.append(entry)
        if len(results) >= max_results:
            break
    return results


async def _search_exa_mcp(
    client: httpx.AsyncClient,
    query: str,
    max_results: int,
    warnings: list[str],
) -> dict[str, Any] | None:
    resp = await client.post(
        "https://mcp.exa.ai/mcp",
        headers={
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "web_search_exa",
                "arguments": {"query": query, "numResults": max_results},
            },
        },
        timeout=15.0,
    )
    if resp.status_code != 200:
        if resp.status_code != 404:
            warnings.append(f"exa_mcp:http_{resp.status_code}")
        return None
    payloads: list[dict[str, Any]] = []
    ct = (resp.headers.get("content-type") or "").lower()
    raw_body = resp.text
    if "text/event-stream" in ct or raw_body.lstrip().startswith("event:"):
        for line in raw_body.splitlines():
            if line.startswith("data:"):
                data_str = line[5:].strip()
                if data_str:
                    try:
                        obj = json.loads(data_str)
                        if isinstance(obj, dict):
                            payloads.append(obj)
                    except ValueError:
                        continue
    else:
        try:
            obj = resp.json()
            if isinstance(obj, dict):
                payloads.append(obj)
        except ValueError:
            return None

    results: list[dict[str, str]] = []
    for obj in payloads:
        res_block = obj.get("result")
        if not isinstance(res_block, dict) or res_block.get("isError"):
            continue
        for item in res_block.get("content") or []:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                results.extend(_parse_exa_mcp_text(item["text"], max_results - len(results)))
                if len(results) >= max_results:
                    break
        if len(results) >= max_results:
            break
    if not results:
        return None
    return {
        "ok": True,
        "query": query,
        "provider": "exa_mcp",
        "summary": "",
        "results": results[:max_results],
    }


async def _wiki_query_host(
    client: httpx.AsyncClient,
    host: str,
    query: str,
    limit: int,
) -> list[dict[str, str]]:
    try:
        resp = await client.get(
            f"https://{host}/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": query,
                "gsrlimit": limit,
                "prop": "extracts|info",
                "exintro": 1,
                "explaintext": 1,
                "exchars": 320,
                "inprop": "url",
                "format": "json",
                "utf8": 1,
            },
            timeout=10.0,
        )
        if resp.status_code != 200:
            return []
        pages = ((resp.json().get("query") or {}).get("pages") or {}).values()
        ordered = sorted(pages, key=lambda p: int(p.get("index", 999)))
        out: list[dict[str, str]] = []
        for p in ordered[:limit]:
            title = _clean_text(p.get("title"), 140)
            extract = _clean_text(p.get("extract"), 360)
            url = _safe_http_url(p.get("fullurl"))
            if title and (extract or url):
                out.append({"title": title, "url": url, "snippet": extract, "source": host})
        return out
    except Exception:
        return []


async def _openalex_query(
    client: httpx.AsyncClient,
    query: str,
    limit: int,
) -> list[dict[str, str]]:
    try:
        resp = await client.get(
            "https://api.openalex.org/works",
            params={"search": query, "per-page": limit},
            timeout=10.0,
        )
        if resp.status_code != 200:
            return []
        out: list[dict[str, str]] = []
        for work in (resp.json().get("results") or [])[:limit]:
            title = _clean_text(work.get("title"), 180)
            year = work.get("publication_year")
            doi = _safe_http_url(work.get("doi")) or _safe_http_url(work.get("id"))
            abstract = _reconstruct_openalex_abstract(work.get("abstract_inverted_index"), limit=360)
            prefix = f"[{year}] " if year else ""
            if title:
                out.append(
                    {
                        "title": f"{prefix}{title}",
                        "url": doi,
                        "snippet": abstract or "Academic reference via OpenAlex.",
                        "source": "openalex",
                    }
                )
        return out
    except Exception:
        return []


async def _search_public_knowledge(
    client: httpx.AsyncClient,
    query: str,
    language: str,
    max_results: int,
) -> dict[str, Any]:
    has_cjk = bool(_CJK_RE.search(query))
    tokens = [tok for tok in re.split(r"[\s,，、；;]+", query.strip()) if len(tok) >= 2]
    tasks = [
        _wiki_query_host(client, "zh.wikipedia.org" if (has_cjk or language == "zh-CN") else "en.wikipedia.org", query, 3),
        _openalex_query(client, query, 3),
    ]
    if has_cjk:
        tasks.append(_wiki_query_host(client, "en.wikipedia.org", query, 2))
    batches = await asyncio.gather(*tasks, return_exceptions=True)

    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for batch in batches:
        if not isinstance(batch, list):
            continue
        for item in batch:
            key = item.get("url") or item.get("title") or ""
            if key and key not in seen:
                seen.add(key)
                results.append(item)

    if not results and tokens:
        head_q = tokens[0]
        fallback_hits = await _wiki_query_host(
            client,
            "zh.wikipedia.org" if has_cjk else "en.wikipedia.org",
            head_q,
            3,
        )
        for item in fallback_hits:
            key = item.get("url") or item.get("title") or ""
            if key and key not in seen:
                seen.add(key)
                results.append(item)

    if not results:
        return {
            "ok": False,
            "query": query,
            "provider": "wikipedia_openalex",
            "error": "No matching search results found across configured or public providers.",
            "results": [],
        }
    return {
        "ok": True,
        "query": query,
        "provider": "wikipedia_openalex",
        "summary": "",
        "results": results[:max_results],
    }


def _with_warnings(res: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
    if warnings:
        return {**res, "warnings": list(warnings)}
    return res


async def run_web_search(
    query: str,
    *,
    language: str = "zh-CN",
    max_results: int = 5,
    active_config: dict[str, Any] | None = None,
    openai_config: dict[str, Any] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    clean_q = _clean_text(query, 240)
    if not clean_q:
        return {"ok": False, "error": "`query` must be a non-empty search string.", "results": []}
    limit = max(1, min(8, int(max_results or 5)))
    warnings: list[str] = []

    client_kwargs: dict[str, Any] = {
        "timeout": 30.0,
        "follow_redirects": False,
        "trust_env": trust_environment("https://en.wikipedia.org") if transport is None else False,
        "headers": {"User-Agent": _USER_AGENT},
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    async with httpx.AsyncClient(**client_kwargs) as client:
        for env_key, slug, fn in (
            ("TAVILY_API_KEY", "tavily", lambda k: _search_tavily(client, k, clean_q, limit, warnings)),
            ("EXA_API_KEY", "exa", lambda k: _search_exa_api(client, k, clean_q, limit, warnings)),
            ("BOCHA_API_KEY", "bocha", lambda k: _search_bocha(client, k, clean_q, limit, warnings)),
            ("SERPER_API_KEY", "serper", lambda k: _search_serper(client, k, clean_q, language, limit, warnings)),
            ("BRAVE_SEARCH_API_KEY", "brave", lambda k: _search_brave(client, k, clean_q, limit, warnings)),
        ):
            val = (os.environ.get(env_key) or "").strip()
            if not val:
                continue
            try:
                res = await fn(val)
                if res and res.get("ok"):
                    return _with_warnings(res, warnings)
            except Exception as exc:
                logger.warning("web_search.%s.failed: %s", slug, type(exc).__name__)
                warnings.append(f"{slug}:{type(exc).__name__.lower()}")

        model_cfg = active_config if active_config is not None else openai_config
        if _has_bearer_key(model_cfg) and isinstance(model_cfg, dict):
            cfg_url = str(model_cfg.get("url") or "").strip()
            cfg_trust = trust_environment(cfg_url, config=model_cfg) if (cfg_url and transport is None) else False
            cfg_kwargs = {
                **client_kwargs,
                "follow_redirects": False,
                "trust_env": cfg_trust,
            }
            if is_deepseek_api_url(cfg_url):
                try:
                    async with httpx.AsyncClient(**cfg_kwargs) as ds_client:
                        res = await _search_deepseek(ds_client, model_cfg, clean_q, limit, warnings)
                    if res and res.get("ok"):
                        return _with_warnings(res, warnings)
                except Exception as exc:
                    logger.warning("web_search.deepseek_search.failed: %s", type(exc).__name__)
                    warnings.append(f"deepseek_search:{type(exc).__name__.lower()}")
            elif is_openai_api_url(cfg_url):
                try:
                    async with httpx.AsyncClient(**cfg_kwargs) as oa_client:
                        res = await _search_openai_responses(oa_client, model_cfg, clean_q, language, limit, warnings)
                    if res and res.get("ok"):
                        return _with_warnings(res, warnings)
                except Exception as exc:
                    logger.warning("web_search.openai_responses.failed: %s", type(exc).__name__)
                    warnings.append(f"openai_web_search:{type(exc).__name__.lower()}")

        try:
            exa_res = await _search_exa_mcp(client, clean_q, limit, warnings)
            if exa_res and exa_res.get("ok"):
                return _with_warnings(exa_res, warnings)
        except Exception as exc:
            logger.warning("web_search.exa_mcp.failed: %s", type(exc).__name__)
            warnings.append(f"exa_mcp:{type(exc).__name__.lower()}")

        fallback_res = await _search_public_knowledge(client, clean_q, language, limit)
        return _with_warnings(fallback_res, warnings)


def _parse_github_target(url: str) -> dict[str, str] | None:
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()
    if host not in {"github.com", "www.github.com"}:
        return None
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) < 2:
        return None
    owner = segs[0]
    repo = segs[1][:-4] if segs[1].endswith(".git") else segs[1]
    if owner.lower() in _GITHUB_RESERVED_OWNERS:
        return None
    if not _GH_SLUG_RE.match(owner) or not _GH_SLUG_RE.match(repo):
        return None
    if len(segs) == 2:
        return {"kind": "repo", "owner": owner, "repo": repo, "ref": "", "path": ""}
    mode = segs[2].lower()
    if mode in {"tree", "blob"} and len(segs) >= 4:
        ref = segs[3]
        sub_segs = segs[4:]
        if ref in {".", ".."} or any(s in {".", ".."} for s in sub_segs):
            return None
        subpath = "/".join(sub_segs)
        if not subpath:
            return {"kind": "repo", "owner": owner, "repo": repo, "ref": ref, "path": ""}
        return {"kind": mode, "owner": owner, "repo": repo, "ref": ref, "path": subpath}
    return None


_BINARY_CONTENT_TYPE_PREFIXES = (
    "image/",
    "video/",
    "audio/",
    "font/",
    "application/octet-stream",
    "application/pdf",
    "application/zip",
    "application/gzip",
    "application/x-tar",
    "application/wasm",
)


def _is_binary_content_type(ct: str) -> bool:
    lowered = ct.lower().strip()
    return any(lowered.startswith(prefix) for prefix in _BINARY_CONTENT_TYPE_PREFIXES)


async def _read_bounded_bytes(resp: httpx.Response, limit: int = _MAX_FETCH_BYTES) -> bytes:
    cl = resp.headers.get("content-length")
    if cl and cl.strip().isdigit() and int(cl.strip()) > limit:
        raise _FetchPayloadTooLargeError()
    buf = bytearray()
    async for chunk in resp.aiter_bytes():
        buf.extend(chunk)
        if len(buf) > limit:
            raise _FetchPayloadTooLargeError()
    return bytes(buf)


def _decode_text_bytes(raw_bytes: bytes, encoding: str | None) -> str | None:
    if b"\x00" in raw_bytes[:8192]:
        return None
    enc = encoding or "utf-8"
    try:
        return raw_bytes.decode(enc, errors="replace")
    except LookupError:
        return raw_bytes.decode("utf-8", errors="replace")


async def _stream_public_text(
    client: httpx.AsyncClient,
    target_url: str,
    *,
    resolver: Callable[[str], Awaitable[tuple[httpx.URL, dict[str, str], dict[str, Any]]]] | None,
    headers: dict[str, str] | None = None,
    params: dict[str, str] | None = None,
    timeout: float | httpx.Timeout = 12.0,
) -> tuple[int, str, str, str | None, str | None]:
    current = httpx.URL(target_url, params=params) if params else httpx.URL(target_url)
    final_url = str(current)
    for _ in range(6):
        req_headers: dict[str, str] = {"User-Agent": _USER_AGENT}
        if headers:
            req_headers.update(headers)
        req_target: httpx.URL = current
        req_extensions: dict[str, Any] = {}
        if resolver is not None:
            pinned, pin_headers, pin_extensions = await resolver(str(current))
            req_target = pinned
            req_headers.update(pin_headers)
            req_extensions.update(pin_extensions)
        async with client.stream(
            "GET",
            req_target,
            headers=req_headers,
            extensions=req_extensions,
            timeout=timeout,
        ) as resp:
            if resp.is_redirect:
                loc = resp.headers.get("location")
                if not loc:
                    raise _RedirectError("Redirect missing Location header.", final_url)
                try:
                    joined = current.join(loc)
                except httpx.InvalidURL:
                    raise _RedirectError("Invalid redirect URL.", final_url) from None
                safe_next = _safe_http_url(str(joined))
                if not safe_next:
                    raise _RedirectError("Redirect pointed to an unsupported URL scheme.", final_url)
                current = httpx.URL(safe_next)
                final_url = safe_next
                continue
            ct = (resp.headers.get("content-type") or "").lower()
            if resp.status_code != 200:
                return resp.status_code, final_url, ct, None, None
            if _is_binary_content_type(ct):
                return 200, final_url, ct, None, (ct.split(";", 1)[0] or "application/octet-stream")
            raw_bytes = await _read_bounded_bytes(resp, _MAX_FETCH_BYTES)
            decoded = _decode_text_bytes(raw_bytes, resp.encoding)
            if decoded is None:
                return 200, final_url, ct, None, (ct.split(";", 1)[0] or "application/octet-stream")
            return 200, final_url, ct, decoded, None
    raise _RedirectError("Too many HTTP redirects.", final_url)


async def _fetch_github_public(
    client: httpx.AsyncClient,
    url: str,
    gh: dict[str, str],
    max_chars: int,
    warnings: list[str],
    *,
    resolver: Callable[[str], Awaitable[tuple[httpx.URL, dict[str, str], dict[str, Any]]]] | None,
) -> dict[str, Any] | None:
    owner = gh["owner"]
    repo = gh["repo"]
    ref = gh["ref"]
    subpath = gh["path"]
    q_owner = quote(owner, safe="")
    q_repo = quote(repo, safe="")
    gh_headers = {"Accept": "application/vnd.github+json", "User-Agent": _USER_AGENT}
    raw_headers = {"Accept": "application/vnd.github.raw+json", "User-Agent": _USER_AGENT}

    if gh["kind"] == "repo":
        readme_params = {"ref": ref} if ref else None
        meta_task = _stream_public_text(
            client,
            f"https://api.github.com/repos/{q_owner}/{q_repo}",
            resolver=resolver,
            headers=gh_headers,
        )
        readme_task = _stream_public_text(
            client,
            f"https://api.github.com/repos/{q_owner}/{q_repo}/readme",
            resolver=resolver,
            headers=raw_headers,
            params=readme_params,
        )
        (meta_code, _m_url, _m_ct, meta_text, _m_bin), (readme_code, _r_url, _r_ct, readme_body, _r_bin) = await asyncio.gather(
            meta_task,
            readme_task,
        )
        if meta_code == 404:
            return {
                "ok": False,
                "url": url,
                "provider": "github",
                "statusCode": 404,
                "error": f"GitHub repository '{owner}/{repo}' was not found (HTTP 404) or is private.",
            }
        if meta_code == 200 and meta_text:
            meta = json.loads(meta_text)
            full_name = str(meta.get("full_name") or f"{owner}/{repo}")
            desc = str(meta.get("description") or "").strip()
            homepage = _safe_http_url(meta.get("homepage"))
            stars = meta.get("stargazers_count")
            lang = str(meta.get("language") or "").strip()
            topics = [str(t) for t in (meta.get("topics") or []) if isinstance(t, str)][:10]
            header_lines = [f"# {full_name}"]
            if desc:
                header_lines.append(desc)
            facts: list[str] = []
            if stars is not None:
                facts.append(f"Stars: {stars}")
            if lang:
                facts.append(f"Language: {lang}")
            if homepage:
                facts.append(f"Homepage: {homepage}")
            if topics:
                facts.append(f"Topics: {', '.join(topics)}")
            if facts:
                header_lines.append(" · ".join(facts))
            readme_text = readme_body.strip() if (readme_code == 200 and readme_body) else ""
            combined = "\n\n".join(header_lines)
            if readme_text:
                combined = f"{combined}\n\n---\n\n{readme_text}"
            content, truncated = _truncate_markdown(combined, max_chars)
            return {
                "ok": True,
                "url": url,
                "provider": "github",
                "title": f"{full_name}: {desc}"[:200] if desc else full_name,
                "content": content,
                "truncated": truncated,
            }
        warnings.append(f"github_api:http_{meta_code}")
        raw_ref = quote(ref or "HEAD", safe="")
        for candidate_name in ("README.md", "readme.md", "README.rst"):
            raw_code, _rc_url, _rc_ct, raw_text, _rc_bin = await _stream_public_text(
                client,
                f"https://raw.githubusercontent.com/{q_owner}/{q_repo}/{raw_ref}/{candidate_name}",
                resolver=resolver,
            )
            if raw_code == 200 and raw_text and raw_text.strip():
                content, truncated = _truncate_markdown(raw_text, max_chars)
                return {
                    "ok": True,
                    "url": url,
                    "provider": "github_raw",
                    "title": f"{owner}/{repo}",
                    "content": content,
                    "truncated": truncated,
                }
        return None

    q_path = "/".join(quote(seg, safe="") for seg in subpath.split("/") if seg)
    q_ref = quote(ref, safe="")
    api_url = f"https://api.github.com/repos/{q_owner}/{q_repo}/contents/{q_path}"
    code, _api_furl, ct, body_text, bin_mime = await _stream_public_text(
        client,
        api_url,
        resolver=resolver,
        headers=raw_headers if gh["kind"] == "blob" else gh_headers,
        params={"ref": ref} if ref else None,
    )
    if bin_mime is not None:
        return {
            "ok": False,
            "url": url,
            "provider": "github",
            "error": f"Unsupported binary content-type '{bin_mime}'.",
        }
    if code == 200 and body_text is not None:
        if "application/json" in ct:
            try:
                listing = json.loads(body_text)
            except ValueError:
                listing = None
            if isinstance(listing, list):
                lines = [f"# {owner}/{repo}/{subpath}"]
                for entry in listing[:120]:
                    if isinstance(entry, dict) and entry.get("name"):
                        kind_tag = "/" if entry.get("type") == "dir" else ""
                        lines.append(f"- `{entry['name']}{kind_tag}`")
                content, truncated = _truncate_markdown("\n".join(lines), max_chars)
                return {
                    "ok": True,
                    "url": url,
                    "provider": "github",
                    "title": f"{owner}/{repo}/{subpath}",
                    "content": content,
                    "truncated": truncated,
                }
        content, truncated = _truncate_markdown(body_text, max_chars)
        return {
            "ok": True,
            "url": url,
            "provider": "github",
            "title": f"{owner}/{repo}/{subpath}",
            "content": content,
            "truncated": truncated,
        }
    if code == 404:
        if gh["kind"] == "blob" and q_ref and "/" in subpath:
            raw_code, _raw_furl, _raw_ct, raw_body, raw_bin = await _stream_public_text(
                client,
                f"https://raw.githubusercontent.com/{q_owner}/{q_repo}/{q_ref}/{q_path}",
                resolver=resolver,
            )
            if raw_bin is not None:
                return {
                    "ok": False,
                    "url": url,
                    "provider": "github_raw",
                    "error": f"Unsupported binary content-type '{raw_bin}'.",
                }
            if raw_code == 200 and raw_body is not None:
                content, truncated = _truncate_markdown(raw_body, max_chars)
                return {
                    "ok": True,
                    "url": url,
                    "provider": "github_raw",
                    "title": f"{owner}/{repo}/{ref}/{subpath}",
                    "content": content,
                    "truncated": truncated,
                }
        if gh["kind"] == "tree" and "/" in subpath:
            return None
        return {
            "ok": False,
            "url": url,
            "provider": "github",
            "statusCode": 404,
            "error": f"GitHub path '{owner}/{repo}/{subpath}' was not found (HTTP 404) or is private.",
        }
    warnings.append(f"github_api:http_{code}")
    if gh["kind"] == "blob" and q_ref:
        raw_code, _raw_furl, _raw_ct, raw_body, raw_bin = await _stream_public_text(
            client,
            f"https://raw.githubusercontent.com/{q_owner}/{q_repo}/{q_ref}/{q_path}",
            resolver=resolver,
        )
        if raw_bin is not None:
            return {
                "ok": False,
                "url": url,
                "provider": "github_raw",
                "error": f"Unsupported binary content-type '{raw_bin}'.",
            }
        if raw_code == 200 and raw_body is not None:
            content, truncated = _truncate_markdown(raw_body, max_chars)
            return {
                "ok": True,
                "url": url,
                "provider": "github_raw",
                "title": f"{owner}/{repo}/{subpath}",
                "content": content,
                "truncated": truncated,
            }
    return None


async def _fetch_deepseek(
    client: httpx.AsyncClient,
    deepseek_config: dict[str, Any],
    url: str,
    max_chars: int,
    warnings: list[str],
) -> dict[str, Any] | None:
    base_url = str(deepseek_config.get("url") or "").strip()
    api_key = str(deepseek_config.get("apiKey") or "").strip()
    if not base_url or not api_key:
        return None
    endpoint = _deepseek_tools_url(base_url, "fetch")
    resp = await client.post(
        endpoint,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"url": url},
        timeout=14.0,
    )
    if resp.status_code != 200:
        logger.warning("web_fetch.deepseek_fetch.http_%s", resp.status_code)
        warnings.append(f"deepseek_fetch:http_{resp.status_code}")
        return None
    data = resp.json()
    raw_content = str(data.get("content") or "").strip()
    if not raw_content:
        return None
    title = _clean_text(data.get("title") or urlparse(url).netloc, 200)
    content, truncated = _truncate_markdown(raw_content, max_chars)
    return {
        "ok": True,
        "url": url,
        "provider": "deepseek_fetch",
        "title": title,
        "content": content,
        "truncated": truncated,
    }


async def _default_public_resolver(url: str) -> tuple[httpx.URL, dict[str, str], dict[str, Any]]:
    return await public_target(
        url,
        unsafe=_UnsafeFetchTargetError,
        unresolved=_UnresolvedFetchTargetError,
    )


async def _fetch_direct_public(
    url: str,
    *,
    max_chars: int,
    resolver: Callable[[str], Awaitable[tuple[httpx.URL, dict[str, str], dict[str, Any]]]] | None,
    transport: httpx.AsyncBaseTransport | None,
) -> dict[str, Any]:
    client_kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(18.0, connect=10.0),
        "follow_redirects": False,
        "trust_env": False,
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    async with httpx.AsyncClient(**client_kwargs) as client:
        try:
            code, final_url, ct, decoded, bin_mime = await _stream_public_text(
                client,
                url,
                resolver=resolver,
                headers={"Accept": "text/markdown, text/html, text/plain, application/xhtml+xml, application/json;q=0.9"},
                timeout=httpx.Timeout(18.0, connect=10.0),
            )
        except _RedirectError as err:
            return {"ok": False, "url": err.final_url, "provider": "direct", "error": err.message}

    if bin_mime is not None:
        return {
            "ok": False,
            "url": final_url,
            "provider": "direct",
            "error": f"Unsupported binary content-type '{bin_mime}'.",
        }
    if code != 200 or decoded is None:
        return {
            "ok": False,
            "url": final_url,
            "provider": "direct",
            "statusCode": code,
            "error": f"Remote page returned HTTP {code}.",
        }

    if "html" in ct or (not ct and "<html" in decoded[:1000].lower()):
        title, md_body = _html_to_markdown(decoded)
    elif "json" in ct:
        title = urlparse(final_url).netloc
        try:
            md_body = json.dumps(json.loads(decoded), ensure_ascii=False, indent=2)
        except ValueError:
            md_body = decoded
    else:
        title = urlparse(final_url).netloc
        md_body = decoded

    content, truncated = _truncate_markdown(md_body, max_chars)
    if not content:
        return {
            "ok": False,
            "url": final_url,
            "provider": "direct",
            "error": "Fetched page contained no readable text content.",
        }
    return {
        "ok": True,
        "url": final_url,
        "provider": "direct",
        "title": title or urlparse(final_url).netloc,
        "content": content,
        "truncated": truncated,
    }


async def run_web_fetch(
    url: str,
    *,
    max_chars: int = 8000,
    active_config: dict[str, Any] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    resolve_public: Callable[[str], Awaitable[tuple[httpx.URL, dict[str, str], dict[str, Any]]]] | None = None,
) -> dict[str, Any]:
    clean_url = _normalize_input_url(url)
    if not clean_url:
        return {"ok": False, "error": "`url` must be a valid public HTTP(S) URL.", "url": str(url or "").strip()[:240]}
    char_limit = max(500, min(24000, int(max_chars or 8000)))
    warnings: list[str] = []

    resolver = resolve_public if resolve_public is not None else (_default_public_resolver if transport is None else None)
    if resolver is not None:
        try:
            await resolver(clean_url)
        except _UnsafeFetchTargetError:
            return {
                "ok": False,
                "url": clean_url,
                "error": "Refused to fetch non-public, loopback, or private network URL.",
            }
        except _UnresolvedFetchTargetError:
            return {
                "ok": False,
                "url": clean_url,
                "error": "Could not resolve hostname for target URL.",
            }

    gh_target = _parse_github_target(clean_url)
    if gh_target is not None:
        gh_kwargs: dict[str, Any] = {
            "timeout": 15.0,
            "follow_redirects": False,
            "trust_env": False,
            "headers": {"User-Agent": _USER_AGENT},
        }
        if transport is not None:
            gh_kwargs["transport"] = transport
        try:
            async with httpx.AsyncClient(**gh_kwargs) as gh_client:
                gh_res = await _fetch_github_public(
                    gh_client,
                    clean_url,
                    gh_target,
                    char_limit,
                    warnings,
                    resolver=resolver,
                )
            if gh_res is not None:
                return _with_warnings(gh_res, warnings)
        except _UnsafeFetchTargetError:
            return _with_warnings(
                {
                    "ok": False,
                    "url": clean_url,
                    "provider": "github",
                    "error": "Redirect target resolved to a non-public or private network address.",
                },
                warnings,
            )
        except _UnresolvedFetchTargetError:
            return _with_warnings(
                {
                    "ok": False,
                    "url": clean_url,
                    "provider": "github",
                    "error": "Could not resolve redirect target hostname.",
                },
                warnings,
            )
        except _RedirectError as err:
            return _with_warnings(
                {
                    "ok": False,
                    "url": err.final_url,
                    "provider": "github",
                    "error": err.message,
                },
                warnings,
            )
        except _FetchPayloadTooLargeError:
            return _with_warnings(
                {
                    "ok": False,
                    "url": clean_url,
                    "provider": "github",
                    "error": "Target response exceeded the 2 MB text fetch limit.",
                },
                warnings,
            )
        except Exception as exc:
            logger.warning("web_fetch.github.failed: %s", type(exc).__name__)
            warnings.append(f"github:{type(exc).__name__.lower()}")

    if (
        gh_target is None
        and _has_bearer_key(active_config)
        and isinstance(active_config, dict)
        and is_deepseek_api_url(active_config.get("url"))
    ):
        ds_url = str(active_config.get("url") or "").strip()
        ds_kwargs: dict[str, Any] = {
            "timeout": 16.0,
            "follow_redirects": False,
            "trust_env": trust_environment(ds_url, config=active_config) if transport is None else False,
            "headers": {"User-Agent": _USER_AGENT},
        }
        if transport is not None:
            ds_kwargs["transport"] = transport
        try:
            async with httpx.AsyncClient(**ds_kwargs) as ds_client:
                ds_res = await _fetch_deepseek(ds_client, active_config, clean_url, char_limit, warnings)
            if ds_res and ds_res.get("ok"):
                return _with_warnings(ds_res, warnings)
        except Exception as exc:
            logger.warning("web_fetch.deepseek_fetch.failed: %s", type(exc).__name__)
            warnings.append(f"deepseek_fetch:{type(exc).__name__.lower()}")

    try:
        direct_res = await _fetch_direct_public(
            clean_url,
            max_chars=char_limit,
            resolver=resolver,
            transport=transport,
        )
        return _with_warnings(direct_res, warnings)
    except _UnsafeFetchTargetError:
        return _with_warnings(
            {
                "ok": False,
                "url": clean_url,
                "provider": "direct",
                "error": "Redirect target resolved to a non-public or private network address.",
            },
            warnings,
        )
    except _UnresolvedFetchTargetError:
        return _with_warnings(
            {
                "ok": False,
                "url": clean_url,
                "provider": "direct",
                "error": "Could not resolve redirect target hostname.",
            },
            warnings,
        )
    except _FetchPayloadTooLargeError:
        return _with_warnings(
            {
                "ok": False,
                "url": clean_url,
                "provider": "direct",
                "error": "Target response exceeded the 2 MB text fetch limit.",
            },
            warnings,
        )
    except Exception as exc:
        logger.warning("web_fetch.direct.failed: %s", type(exc).__name__)
        return _with_warnings(
            {
                "ok": False,
                "url": clean_url,
                "provider": "direct",
                "error": f"Failed to fetch URL ({type(exc).__name__}).",
            },
            warnings,
        )
