from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any
from urllib.parse import urlparse

import httpx

from opendirector.integrations.http_settings import trust_environment

logger = logging.getLogger(__name__)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_WS_RE = re.compile(r"\s+")
_USER_AGENT = "OpenDirector/0.1.6 (https://github.com/ThinkFlowLab/OpenDirector; httpx)"


def _clean_text(text: str | None, limit: int = 420) -> str:
    cleaned = _WS_RE.sub(" ", _HTML_TAG_RE.sub("", str(text or ""))).strip()
    if len(cleaned) > limit:
        return cleaned[: limit - 1].rstrip() + "…"
    return cleaned


def _safe_http_url(url: str | None) -> str:
    raw = str(url or "").strip()
    try:
        parsed = urlparse(raw)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            return raw
    except Exception:
        pass
    return ""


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


async def _search_bocha(
    client: httpx.AsyncClient,
    api_key: str,
    query: str,
    max_results: int,
) -> dict[str, Any] | None:
    resp = await client.post(
        "https://api.bochaai.com/v1/web-search",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={"query": query, "summary": True, "count": max_results},
        timeout=15.0,
    )
    if resp.status_code != 200:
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
) -> dict[str, Any] | None:
    resp = await client.post(
        "https://google.serper.dev/search",
        headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
        json={"q": query, "hl": "zh-cn" if language == "zh-CN" else "en", "num": max_results},
        timeout=15.0,
    )
    if resp.status_code != 200:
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
) -> dict[str, Any] | None:
    resp = await client.get(
        "https://api.search.brave.com/res/v1/web/search",
        headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
        params={"q": query, "count": max_results},
        timeout=15.0,
    )
    if resp.status_code != 200:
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


async def _search_openai_responses(
    client: httpx.AsyncClient,
    openai_config: dict[str, Any],
    query: str,
    language: str,
    max_results: int,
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
            "error": "No matching public search results found. Try shorter or English scientific keywords, or configure TAVILY_API_KEY / BOCHA_API_KEY / an OpenAI agent model.",
            "results": [],
        }
    return {
        "ok": True,
        "query": query,
        "provider": "wikipedia_openalex",
        "summary": "",
        "results": results[:max_results],
    }


async def run_web_search(
    query: str,
    *,
    language: str = "zh-CN",
    max_results: int = 5,
    openai_config: dict[str, Any] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    clean_q = _clean_text(query, 240)
    if not clean_q:
        return {"ok": False, "error": "`query` must be a non-empty search string.", "results": []}
    limit = max(1, min(8, int(max_results or 5)))

    client_kwargs: dict[str, Any] = {
        "timeout": 30.0,
        "follow_redirects": False,
        "trust_env": trust_environment("https://en.wikipedia.org"),
        "headers": {"User-Agent": _USER_AGENT},
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    async with httpx.AsyncClient(**client_kwargs) as client:
        for env_key, fn in (
            ("TAVILY_API_KEY", lambda k: _search_tavily(client, k, clean_q, limit)),
            ("BOCHA_API_KEY", lambda k: _search_bocha(client, k, clean_q, limit)),
            ("SERPER_API_KEY", lambda k: _search_serper(client, k, clean_q, language, limit)),
            ("BRAVE_SEARCH_API_KEY", lambda k: _search_brave(client, k, clean_q, limit)),
        ):
            val = (os.environ.get(env_key) or "").strip()
            if not val:
                continue
            try:
                res = await fn(val)
                if res and res.get("ok"):
                    return res
            except Exception as exc:
                logger.warning("web_search.%s.failed: %s", env_key.lower(), exc)

        if openai_config:
            try:
                oa_url = str(openai_config.get("url") or "").strip()
                oa_trust = trust_environment(oa_url, config=openai_config) if oa_url else client_kwargs["trust_env"]
                oa_kwargs = {
                    **client_kwargs,
                    "follow_redirects": False,
                    "trust_env": oa_trust if transport is None else client_kwargs["trust_env"],
                }
                async with httpx.AsyncClient(**oa_kwargs) as oa_client:
                    res = await _search_openai_responses(oa_client, openai_config, clean_q, language, limit)
                if res and res.get("ok"):
                    return res
            except Exception as exc:
                logger.warning("web_search.openai_responses.failed: %s", exc)

        return await _search_public_knowledge(client, clean_q, language, limit)
