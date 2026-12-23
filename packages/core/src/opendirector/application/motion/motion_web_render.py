from __future__ import annotations

import asyncio
import atexit
import base64
from collections import deque
import hashlib
from html.parser import HTMLParser
import json
import logging
import math
import os
import queue
import re
import select
import signal
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterator
from uuid import UUID, uuid4

from opendirector.domain.projects import ProjectError
from opendirector.installation import SOURCE_ROOT, web_root
from opendirector.ports.gateway import gateway
from opendirector.ports.motion_frames import (
    CHROME_RENDER_SEMAPHORE,
    MotionFrameProvider,
    MotionFrameRequest,
    MotionRenderedFrame,
)

logger = logging.getLogger(__name__)

_DATA_URL_RE = re.compile(r"^data:([^;,]+);base64,([A-Za-z0-9+/=\s]+)$", re.I)
_SAFE_DATA_MEDIA_RE = re.compile(r"^data:(?:image|video|audio)/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+$", re.I)
_SAFE_PROJECT_ASSET_CONTENT_RE = re.compile(
    r"^/api/creation/projects/([0-9a-fA-F-]{8,64})/assets/[0-9a-fA-F-]{8,64}/(?:content|browser-image)$"
)
_SAFE_LIBRARY_ITEM_CONTENT_RE = re.compile(r"^/api/library/items/[0-9a-fA-F-]{8,64}/content$")
_SAFE_EXACT_STATIC_PATHS = frozenset(
    {
        "/api/creation/motion/render-assets/three.min.js",
        "/assets/motion-templates/three.min.js",
    }
)
_CHROME_CONCURRENCY_SEMAPHORE = CHROME_RENDER_SEMAPHORE

_MOTION_RENDER_ERROR_MESSAGES: dict[str, str] = {
    "motion_media_missing": "动效引用的媒体资产缺失或无法读取，请重新连接素材节点后重试。",
    "motion_chrome_not_found": "本机未找到 Chrome / Chromium 浏览器，无法渲染 Web 动效。请安装 Chrome 或设置 OPENDIRECTOR_CHROME_BIN。",
    "motion_ffmpeg_not_found": "本机未找到 FFmpeg，无法导出 MP4。请安装 ffmpeg 并确保其在 PATH 中。",
    "motion_render_failed": "Web 动效导出失败。",
    "motion_render_cancelled": "已取消 Web 动效导出。",
    "motion_frame_format": "动效帧尺寸或 PNG 格式不符合要求。",
    "motion_inspect_failed": "动效帧检查失败，请稍后重试。",
    "motion_inspect_cancelled": "动效帧检查已取消。",
    "motion_inspect_timeout": "动效帧检查超时，请重试。",
    "invalid_input": "请求参数无效，请检查字段后重试。",
}


def _loopback_origin(url: str | None) -> tuple[str, str, int] | None:
    raw = str(url or "").strip()
    if not raw:
        return None
    parts = urllib.parse.urlsplit(raw)
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    if scheme != "http" or host not in {"127.0.0.1", "localhost", "::1"}:
        return None
    try:
        port = parts.port or 80
    except ValueError:
        return None
    return (scheme, host, port)


def _canonical_loopback_origin(url: str | None) -> str | None:
    origin = _loopback_origin(url)
    if origin is None:
        return None
    scheme, host, port = origin
    host_fmt = f"[{host}]" if ":" in host else host
    explicit_port = urllib.parse.urlsplit(str(url or "").strip()).port
    if port == 80 and explicit_port is None:
        return f"{scheme}://{host_fmt}"
    return f"{scheme}://{host_fmt}:{port}"


def _same_loopback_origin(url: str | None, base_url: str | None) -> bool:
    base_origin = _loopback_origin(base_url)
    return base_origin is not None and _loopback_origin(url) == base_origin


def _project_ids_match(candidate_pid: str, allowed_project_id: str | None) -> bool:
    if not allowed_project_id:
        return False
    try:
        return UUID(str(candidate_pid)) == UUID(str(allowed_project_id))
    except (TypeError, ValueError):
        return False


def _safe_relative_motion_path(raw_path: str, *, allowed_project_id: str | None = None) -> bool:
    clean = str(raw_path or "").strip()
    if not clean.startswith("/") or clean.startswith("//") or "\\" in clean or "\x00" in clean:
        return False
    parsed = urllib.parse.urlsplit(clean)
    if parsed.scheme or parsed.netloc:
        return False
    decoded = urllib.parse.unquote(parsed.path)
    if ".." in decoded.split("/") or "\\" in decoded or "\x00" in decoded:
        return False
    if decoded in _SAFE_EXACT_STATIC_PATHS or decoded.startswith("/fonts/"):
        return True
    m_asset = _SAFE_PROJECT_ASSET_CONTENT_RE.match(decoded)
    if m_asset:
        return _project_ids_match(m_asset.group(1), allowed_project_id)
    if _SAFE_LIBRARY_ITEM_CONTENT_RE.match(decoded):
        return True
    return False


def _is_allowed_same_origin_motion_path(
    raw_url: str,
    allowed_render_page_path: str | None,
    *,
    allowed_project_id: str | None = None,
) -> bool:
    parsed = urllib.parse.urlsplit(str(raw_url or "").strip())
    decoded = urllib.parse.unquote(parsed.path)
    if ".." in decoded.split("/") or "\\" in decoded or "\x00" in decoded:
        return False
    if allowed_render_page_path and decoded == allowed_render_page_path:
        return True
    return _safe_relative_motion_path(decoded, allowed_project_id=allowed_project_id)


def _is_allowed_file_uri(url: str, allowed_roots: tuple[Path, ...]) -> bool:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != "file":
        return False
    if parts.netloc and parts.netloc.lower() != "localhost":
        return False
    try:
        local_path = Path(urllib.request.url2pathname(urllib.parse.unquote(parts.path))).resolve()
    except Exception:
        return False
    return any(local_path == root or local_path.is_relative_to(root) for root in allowed_roots)


def _default_allowed_file_roots(extra_dirs: list[Path] | None = None) -> tuple[Path, ...]:
    candidates: list[Path] = []
    if SOURCE_ROOT is not None:
        candidates.append(SOURCE_ROOT / "public")
    candidates.append(web_root())
    if _COLD_THREE_DIR is not None:
        candidates.append(_COLD_THREE_DIR)
    if extra_dirs:
        candidates.extend(extra_dirs)
    roots: list[Path] = []
    for item in candidates:
        try:
            resolved = item.resolve()
            if resolved not in roots:
                roots.append(resolved)
        except Exception:
            continue
    return tuple(roots)


class _RenderMediaClipParser(HTMLParser):

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[tuple[str, dict[str, Any] | None]] = []
        self.clips: list[dict[str, Any]] = []
        self._seen_ids: set[str] = set()

    def _current_clip(self) -> dict[str, Any] | None:
        for _tag, clip in reversed(self._stack):
            if clip is not None:
                return clip
        return None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ltag = tag.lower()
        amap = {k.lower(): (v or "") for k, v in attrs}
        cid = amap.get("data-clip-id", "").strip()
        clip_entry: dict[str, Any] | None = None
        if cid and cid not in self._seen_ids:
            self._seen_ids.add(cid)
            clip_entry = {
                "id": cid,
                "tag": ltag,
                "track": amap.get("data-track", "").strip().lower(),
                "start": amap.get("data-start", ""),
                "end": amap.get("data-end", ""),
                "mediaKind": amap.get("data-media-kind", "").strip().lower(),
                "mediaIndex": amap.get("data-media-index", "").strip(),
                "mediaSlot": amap.get("data-media-slot", "").strip(),
                "mediaOffset": amap.get("data-media-offset", "").strip(),
                "hidden": amap.get("data-hidden", "").strip().lower() == "true",
                "mediaEls": [],
            }
            self.clips.append(clip_entry)
        self._stack.append((ltag, clip_entry))

        if ltag in {"video", "img"}:
            owner = clip_entry or self._current_clip()
            el_info = {
                "tag": ltag,
                "mediaIndex": amap.get("data-media-index", "").strip(),
                "mediaSlot": amap.get("data-media-slot", "").strip(),
                "src": amap.get("src", "").strip(),
            }
            if owner is not None:
                owner["mediaEls"].append(el_info)

    def handle_endtag(self, tag: str) -> None:
        ltag = tag.lower()
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == ltag:
                del self._stack[i:]
                break


def _safe_float(val: Any, default: float | None = None) -> float | None:
    try:
        if val is None or val == "":
            return default
        n = float(val)
        return n if n == n and abs(n) != float("inf") else default
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int | None = None) -> int | None:
    try:
        if val is None or val == "":
            return default
        return int(float(val))
    except (TypeError, ValueError):
        return default


def resolve_motion_media_bindings(
    media_bindings: list[dict[str, Any]] | None,
    *,
    project_id: str | None = None,
    base_url: str | None = None,
    assets_service: Any | None = None,
    local_stage_dir: Path | None = None,
) -> list[dict[str, Any]]:
    resolved: list[dict[str, Any]] = []
    clean_base = (base_url or "").rstrip("/")
    pid_uuid: UUID | None = None
    if project_id:
        try:
            pid_uuid = UUID(str(project_id))
        except (TypeError, ValueError):
            pid_uuid = None
    allowed_pid_str = str(pid_uuid) if pid_uuid is not None else None

    for raw in media_bindings or []:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind") or "").strip().lower()
        if kind not in {"image", "video", "audio"}:
            continue
        slot_id = str(raw.get("id") or "").strip()
        title = str(raw.get("title") or "").strip()
        raw_src = str(raw.get("src") or "").strip()
        raw_asset_id = str(raw.get("assetId") or "").strip()

        entry: dict[str, Any] = {
            **raw,
            "id": slot_id,
            "kind": kind,
            "title": title,
            "available": False,
        }
        if raw_asset_id:
            entry["assetId"] = raw_asset_id

        if pid_uuid is not None and raw_asset_id and assets_service is not None:
            try:
                aid_uuid = UUID(raw_asset_id)
                stream, asset = assets_service.open_media(pid_uuid, aid_uuid)
                mime = str(asset.metadata.mimeType or "")
                if not clean_base and local_stage_dir is not None:
                    ext = (
                        ".png"
                        if "png" in mime
                        else ".jpg"
                        if "jpeg" in mime or "jpg" in mime
                        else ".webp"
                        if "webp" in mime
                        else ".mp4"
                        if "mp4" in mime
                        else ".webm"
                        if "webm" in mime
                        else ".mp3"
                        if "mpeg" in mime or "mp3" in mime
                        else ".wav"
                        if "wav" in mime
                        else ".bin"
                    )
                    staged = local_stage_dir / f"asset-{asset.id}{ext}"
                    with stream:
                        if not staged.is_file():
                            with staged.open("wb") as out:
                                shutil.copyfileobj(stream, out, length=1024 * 1024)
                    entry["src"] = staged.resolve().as_uri()
                else:
                    stream.close()
                    rep = (
                        "browser-image"
                        if asset.kind == "image" and mime in {"image/heic", "image/heif"}
                        else "content"
                    )
                    rel = f"/api/creation/projects/{pid_uuid}/assets/{asset.id}/{rep}"
                    entry["src"] = f"{clean_base}{rel}" if clean_base else rel
                entry["available"] = True
                entry["resolvedVia"] = "project_asset"
                entry["resolvedProjectId"] = str(pid_uuid)
                entry["resolvedAssetId"] = str(asset.id)
                entry["mimeType"] = mime
                if asset.metadata.durationSeconds is not None:
                    entry["durationSeconds"] = float(asset.metadata.durationSeconds)
                if asset.metadata.hasAudio is not None:
                    entry["hasAudio"] = bool(asset.metadata.hasAudio)
                resolved.append(entry)
                continue
            except Exception as exc:
                logger.debug("motion_web_render.asset_resolve_failed: %s", exc)
                entry["src"] = ""
                entry["available"] = False
                entry["missingReason"] = "project_asset_unavailable"
                resolved.append(entry)
                continue

        if raw_src.lower().startswith("blob:"):
            entry["src"] = ""
            entry["available"] = False
            entry["missingReason"] = "browser_blob_unresolvable"
            resolved.append(entry)
            continue

        if raw_src.startswith("/"):
            if _safe_relative_motion_path(raw_src, allowed_project_id=allowed_pid_str):
                entry["src"] = f"{clean_base}{raw_src}" if clean_base else raw_src
                entry["available"] = True
                entry["resolvedVia"] = "local_route"
            else:
                entry["src"] = ""
                entry["available"] = False
                entry["missingReason"] = "unsafe_media_source"
        elif _SAFE_DATA_MEDIA_RE.match(raw_src):
            entry["src"] = raw_src
            entry["available"] = True
            entry["resolvedVia"] = "inline_data_url"
        elif _same_loopback_origin(raw_src, clean_base) and _safe_relative_motion_path(
            urllib.parse.urlsplit(raw_src).path,
            allowed_project_id=allowed_pid_str,
        ):
            entry["src"] = raw_src
            entry["available"] = True
            entry["resolvedVia"] = "local_route"
        elif raw_src:
            entry["src"] = ""
            entry["available"] = False
            entry["missingReason"] = "unsafe_media_source"
        else:
            entry["src"] = ""
            entry["available"] = False
            entry["missingReason"] = "missing_source"
        resolved.append(entry)

    return resolved


def _pick_media_binding(
    resolved_bindings: list[dict[str, Any]],
    *,
    kind: str,
    slot_id: str | None = None,
    index: int | None = None,
) -> tuple[dict[str, Any] | None, str]:
    if slot_id:
        for item in resolved_bindings:
            if item.get("id") == slot_id and item.get("kind") == kind:
                return item, f"slot:{slot_id}"
        return None, f"slot:{slot_id}"
    pool = [item for item in resolved_bindings if item.get("kind") == kind]
    if index is not None and 0 <= index < len(pool):
        return pool[index], f"{kind}[{index}]"
    return None, f"{kind}[{index if index is not None else '?'}]"


def _parse_effective_media_clips(
    web: dict[str, Any],
    duration: float,
) -> list[dict[str, Any]]:
    html = str(web.get("html") or "")
    overrides = web.get("overrides") if isinstance(web.get("overrides"), dict) else {}
    parser = _RenderMediaClipParser()
    parser.feed(html)
    parser.close()

    out: list[dict[str, Any]] = []
    for clip in parser.clips:
        cid = clip["id"]
        ov = overrides.get(cid) if isinstance(overrides.get(cid), dict) else {}
        hidden = bool(ov.get("hidden")) if ov.get("hidden") is not None else bool(clip.get("hidden"))
        base_start = _safe_float(clip.get("start"), 0.0) or 0.0
        base_end = _safe_float(clip.get("end"), None)
        start = _safe_float(ov.get("start"), base_start)
        start = 0.0 if start is None else max(0.0, start)
        end = _safe_float(ov.get("end"), base_end)
        end = duration if end is None else max(0.0, min(duration, end))
        base_offset = _safe_float(clip.get("mediaOffset"), 0.0) or 0.0
        offset = _safe_float(ov.get("mediaStartOffset"), base_offset)
        offset = 0.0 if offset is None else max(0.0, offset)

        media_els: list[dict[str, Any]] = clip.get("mediaEls") or []
        chosen_el: dict[str, Any] | None = None
        for el in media_els:
            if el["tag"] == "video" and (el["mediaSlot"] or el["mediaIndex"] != ""):
                chosen_el = el
                break
        if chosen_el is None:
            for el in media_els:
                if el["tag"] == "img" and (el["mediaSlot"] or el["mediaIndex"] != ""):
                    chosen_el = el
                    break
        if chosen_el is None:
            for el in media_els:
                if el["tag"] == "video":
                    chosen_el = el
                    break
        if chosen_el is None and media_els:
            chosen_el = media_els[0]

        if chosen_el is None and clip["mediaKind"] not in {"video", "image"}:
            continue

        kind = (
            "video"
            if (chosen_el and chosen_el["tag"] == "video") or clip["mediaKind"] == "video"
            else "image"
        )
        if (
            chosen_el is not None
            and not chosen_el["mediaSlot"]
            and chosen_el["mediaIndex"] == ""
            and not clip["mediaSlot"]
            and clip["mediaIndex"] == ""
            and ov.get("mediaIndex") is None
            and chosen_el.get("src")
        ):
            continue

        ov_idx = _safe_int(ov.get("mediaIndex"), None)
        slot_id = (
            None
            if ov_idx is not None
            else (chosen_el["mediaSlot"] if chosen_el and chosen_el["mediaSlot"] else clip["mediaSlot"] or None)
        )
        idx = (
            ov_idx
            if ov_idx is not None
            else _safe_int(
                chosen_el["mediaIndex"] if chosen_el and chosen_el["mediaIndex"] != "" else clip["mediaIndex"],
                None,
            )
        )
        if slot_id is None and idx is None:
            continue

        out.append(
            {
                "clipId": cid,
                "kind": kind,
                "hidden": hidden,
                "start": start,
                "end": end,
                "mediaStartOffset": offset,
                "mediaSlot": slot_id,
                "mediaIndex": idx,
            }
        )
    return out


def validate_required_render_media(
    *,
    web: dict[str, Any],
    resolved_bindings: list[dict[str, Any]],
    duration: float,
) -> list[dict[str, Any]]:
    missing: list[dict[str, Any]] = []
    for clip in _parse_effective_media_clips(web, duration):
        if clip["hidden"]:
            continue
        if clip["end"] <= clip["start"] + 1e-3:
            continue
        binding, ref_label = _pick_media_binding(
            resolved_bindings,
            kind=clip["kind"],
            slot_id=clip["mediaSlot"],
            index=clip["mediaIndex"],
        )
        if binding is None or not binding.get("available") or not str(binding.get("src") or "").strip():
            missing.append(
                {
                    "clipId": clip["clipId"],
                    "kind": clip["kind"],
                    "ref": ref_label,
                    "reason": (binding or {}).get("missingReason") or "slot_not_found",
                }
            )
    return missing


def compile_motion_audio_plan(
    *,
    web: dict[str, Any],
    resolved_bindings: list[dict[str, Any]],
    duration: float,
    audio_volume: float = 1.0,
    video_audio_volume: float = 1.0,
) -> list[dict[str, Any]]:
    safe_dur = max(0.1, float(duration))
    bgm_vol = max(0.0, min(2.0, float(audio_volume)))
    vid_vol = max(0.0, min(2.0, float(video_audio_volume)))
    spans: list[dict[str, Any]] = []

    if bgm_vol > 0.001:
        audio_bindings = [b for b in resolved_bindings if b.get("kind") == "audio"]
        for idx, b in enumerate(audio_bindings):
            if not b.get("available"):
                continue
            spans.append(
                {
                    "kind": "audio",
                    "clipId": None,
                    "slotId": b.get("id") or f"audio-{idx}",
                    "mediaIndex": idx,
                    "start": 0.0,
                    "end": safe_dur,
                    "sourceIn": 0.0,
                    "volume": bgm_vol,
                    "loop": True,
                    "binding": b,
                }
            )

    if vid_vol > 0.001:
        for clip in _parse_effective_media_clips(web, safe_dur):
            if clip["kind"] != "video" or clip["hidden"]:
                continue
            span_start = max(0.0, min(safe_dur, float(clip["start"])))
            span_end = max(0.0, min(safe_dur, float(clip["end"])))
            if span_end <= span_start + 0.01:
                continue
            binding, _ = _pick_media_binding(
                resolved_bindings,
                kind="video",
                slot_id=clip["mediaSlot"],
                index=clip["mediaIndex"],
            )
            if binding is None or not binding.get("available"):
                continue
            spans.append(
                {
                    "kind": "video",
                    "clipId": clip["clipId"],
                    "slotId": binding.get("id") or "",
                    "mediaIndex": clip["mediaIndex"],
                    "start": round(span_start, 4),
                    "end": round(span_end, 4),
                    "sourceIn": round(max(0.0, float(clip["mediaStartOffset"])), 4),
                    "volume": vid_vol,
                    "loop": False,
                    "binding": binding,
                }
            )

    return spans


def find_chrome_binary() -> str:
    env_bin = (os.environ.get("OPENDIRECTOR_CHROME_BIN") or "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin
    candidates: list[str | None] = [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        shutil.which("google-chrome"),
        shutil.which("google-chrome-stable"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("chrome"),
        shutil.which("msedge"),
    ]
    if os.name == "nt":
        for env_key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            root = (os.environ.get(env_key) or "").strip()
            if not root:
                continue
            base = Path(root)
            candidates.extend(
                [
                    str(base / "Google" / "Chrome" / "Application" / "chrome.exe"),
                    str(base / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                    str(base / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"),
                    str(base / "Chromium" / "Application" / "chrome.exe"),
                ]
            )
    for item in candidates:
        if item and Path(item).is_file():
            return str(item)
    raise ProjectError(
        "Web 动效导出需要本机安装 Chrome、Chromium 或 Edge，或通过 OPENDIRECTOR_CHROME_BIN 指定浏览器路径。",
        status=503,
        code="motion_chrome_not_found",
    )


def find_ffmpeg_binary() -> str:
    for item in (
        (os.environ.get("OPENDIRECTOR_FFMPEG_BIN") or "").strip(),
        shutil.which("ffmpeg"),
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
    ):
        if item and Path(item).is_file():
            return str(item)
    raise ProjectError(
        "Web 动效导出需要安装 FFmpeg 并将其加入 PATH。",
        status=503,
        code="motion_ffmpeg_not_found",
    )


def _escape_script_close(text: str) -> str:
    return re.sub(r"</script", "<\\/script", text, flags=re.I)


def _escape_style_close(text: str) -> str:
    return re.sub(r"</style", "<\\/style", text, flags=re.I)


def _strip_outer_stage_wrapper(html: str) -> str:
    s = str(html or "").strip()
    m = re.match(r"^<div\b([^>]*)>([\s\S]*)</div>\s*$", s, re.I)
    if not m:
        return s
    attrs, inner = m.group(1), m.group(2)
    if not re.search(r'\bid\s*=\s*["\']stage["\']', attrs, re.I):
        return s
    if re.search(r"\b(?:data-clip-id|class|style)\s*=", attrs, re.I):
        return s
    depth = 1
    for tok in re.finditer(r"<(/?)div\b[^>]*>", inner, re.I):
        if tok.group(1):
            depth -= 1
            if depth == 0:
                return s
        else:
            depth += 1
    return inner.strip() if depth == 1 else s


_COLD_THREE_LOCK = threading.Lock()
_COLD_THREE_DIR: Path | None = None
_COLD_THREE_PATH: Path | None = None


def _ensure_cold_three_bundle() -> Path | None:
    global _COLD_THREE_DIR, _COLD_THREE_PATH
    if _COLD_THREE_PATH is not None and _COLD_THREE_PATH.is_file():
        return _COLD_THREE_PATH
    if SOURCE_ROOT is None or not (SOURCE_ROOT / "node_modules" / "three").is_dir():
        return None
    node = shutil.which("node")
    if not node:
        return None
    with _COLD_THREE_LOCK:
        if _COLD_THREE_PATH is not None and _COLD_THREE_PATH.is_file():
            return _COLD_THREE_PATH
        if _COLD_THREE_DIR is None or not _COLD_THREE_DIR.is_dir():
            _COLD_THREE_DIR = Path(tempfile.mkdtemp(prefix="opendirector-motion-vendor-"))
            atexit.register(shutil.rmtree, str(_COLD_THREE_DIR), True)
        cache_dir = _COLD_THREE_DIR
        out_path = cache_dir / "three.min.js"
        tmp_path = cache_dir / f"three-{os.getpid()}-{uuid4().hex[:8]}.min.js"
        script = (
            "import { build } from 'esbuild';"
            "await build({"
            "entryPoints:['three'],bundle:true,minify:true,format:'iife',globalName:'THREE',"
            "platform:'browser',target:'es2020',legalComments:'inline',outfile:process.argv[1]"
            "});"
        )
        try:
            subprocess.run(
                [node, "--input-type=module", "-e", script, str(tmp_path)],
                cwd=SOURCE_ROOT,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=30,
            )
            tmp_path.replace(out_path)
            three_license = SOURCE_ROOT / "node_modules" / "three" / "LICENSE"
            if three_license.is_file():
                shutil.copy2(three_license, cache_dir / "LICENSE")
            _COLD_THREE_PATH = out_path
            return out_path
        except Exception as exc:
            logger.warning("Failed to build cold Three.js bundle: %s", exc)
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            return None


def resolve_bundled_static_file(rel_path: str) -> Path | None:
    clean = str(rel_path or "").strip().lstrip("/")
    if not clean or "\\" in clean or "\x00" in clean or ".." in clean.split("/"):
        return None
    roots: list[Path] = [web_root()]
    if SOURCE_ROOT is not None:
        roots.append(SOURCE_ROOT / "dist")
        roots.append(SOURCE_ROOT / "public")
    for root in roots:
        try:
            root_resolved = root.resolve()
            cand = (root_resolved / clean).resolve()
            if cand.is_relative_to(root_resolved) and cand.is_file():
                return cand
        except OSError:
            continue
    if clean == "assets/motion-templates/three.min.js":
        return _ensure_cold_three_bundle()
    if clean == "assets/motion-templates/LICENSE" and SOURCE_ROOT is not None:
        three_license = SOURCE_ROOT / "node_modules" / "three" / "LICENSE"
        if three_license.is_file():
            return three_license.resolve()
    return None


def _resolve_bundled_static_url(base_url: str | None, rel_path: str) -> str:
    clean = rel_path.lstrip("/")
    canonical_origin = _canonical_loopback_origin(base_url) if base_url else None
    if canonical_origin:
        if clean == "assets/motion-templates/three.min.js" and not (web_root() / clean).is_file():
            return f"{canonical_origin}/api/creation/motion/render-assets/three.min.js"
        return f"{canonical_origin}/{clean}"
    found = resolve_bundled_static_file(clean)
    if found is not None:
        return found.as_uri()
    return f"/{clean}"


def _resolve_bundled_pixel_font_url(base_url: str | None) -> str:
    return _resolve_bundled_static_url(base_url, "fonts/fusion-pixel-12px-proportional-zh_hans.woff2")


_RUNTIME_ASSET_CACHE: dict[str, str] = {}


def _load_motion_runtime_asset(filename: str) -> str:
    cached = _RUNTIME_ASSET_CACHE.get(filename)
    if cached is not None:
        return cached
    asset_path = Path(__file__).resolve().parent / "motion_runtime" / filename
    content = asset_path.read_text(encoding="utf-8")
    _RUNTIME_ASSET_CACHE[filename] = content
    return content


_ASCII_LOWER_TABLE = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "abcdefghijklmnopqrstuvwxyz",
)


def _is_script_tag_boundary(lower: str, index: int) -> bool:
    if index >= len(lower):
        return True
    ch = ord(lower[index])
    return ch <= 32 or ch == 47 or ch == 62


def _find_tag_close(html: str, start: int) -> int:
    quote = ""
    for idx in range(start, len(html)):
        ch = html[idx]
        if quote:
            if ch == quote:
                quote = ""
        elif ch in {'"', "'"}:
            quote = ch
        elif ch == ">":
            return idx
    return -1


def _strip_script_elements_once(html: str) -> str:
    lower = html.translate(_ASCII_LOWER_TABLE)
    out: list[str] = []
    idx = 0
    length = len(html)
    while idx < length:
        lt = html.find("<", idx)
        if lt < 0:
            out.append(html[idx:])
            break
        out.append(html[idx:lt])
        if lower.startswith("<script", lt) and _is_script_tag_boundary(lower, lt + 7):
            open_end = _find_tag_close(html, lt + 7)
            if open_end < 0:
                break
            if html[lt + 7 : open_end].rstrip().endswith("/"):
                idx = open_end + 1
                continue
            search_from = open_end + 1
            closed_at = -1
            while search_from < length:
                close_start = lower.find("</script", search_from)
                if close_start < 0:
                    break
                if _is_script_tag_boundary(lower, close_start + 8):
                    close_end = html.find(">", close_start + 8)
                    closed_at = close_end + 1 if close_end >= 0 else length
                    break
                search_from = close_start + 8
            if closed_at < 0:
                break
            idx = closed_at
            continue
        if lower.startswith("</script", lt) and _is_script_tag_boundary(lower, lt + 8):
            close_end = html.find(">", lt + 8)
            idx = close_end + 1 if close_end >= 0 else length
            continue
        out.append("<")
        idx = lt + 1
    return "".join(out)


def _strip_script_elements(raw_html: str) -> str:
    if not raw_html:
        return ""
    prev = ""
    cur = str(raw_html)
    while cur != prev:
        prev = cur
        cur = _strip_script_elements_once(cur)
    return cur


def _validate_render_web_doc(web: Any) -> dict[str, Any]:
    if not isinstance(web, dict):
        raise ProjectError("请求参数无效，请检查字段后重试。", status=400, code="invalid_input")
    raw_bw = web.get("baseWidth")
    raw_bh = web.get("baseHeight")
    if raw_bw is None:
        base_w = 1920
    elif isinstance(raw_bw, bool) or _safe_int(raw_bw, None) is None:
        raise ProjectError("请求参数无效，请检查字段后重试。", status=400, code="invalid_input")
    else:
        base_w = int(_safe_int(raw_bw, 1920) or 1920)
        if not 128 <= base_w <= 3840:
            raise ProjectError("请求参数无效，请检查字段后重试。", status=400, code="invalid_input")

    if raw_bh is None:
        base_h = 1080
    elif isinstance(raw_bh, bool) or _safe_int(raw_bh, None) is None:
        raise ProjectError("请求参数无效，请检查字段后重试。", status=400, code="invalid_input")
    else:
        base_h = int(_safe_int(raw_bh, 1080) or 1080)
        if not 128 <= base_h <= 2160:
            raise ProjectError("请求参数无效，请检查字段后重试。", status=400, code="invalid_input")

    raw_html = web.get("html", "")
    raw_css = web.get("css", "")
    raw_script = web.get("script", "")
    raw_overrides = web.get("overrides")
    if (
        (raw_html is not None and (not isinstance(raw_html, str) or len(raw_html) > 131072))
        or (raw_css is not None and (not isinstance(raw_css, str) or len(raw_css) > 131072))
        or (raw_script is not None and (not isinstance(raw_script, str) or len(raw_script) > 65536))
        or (raw_overrides is not None and (not isinstance(raw_overrides, dict) or len(raw_overrides) > 128))
    ):
        raise ProjectError("请求参数无效，请检查字段后重试。", status=400, code="invalid_input")
    return {
        "baseWidth": base_w,
        "baseHeight": base_h,
        "theme": web.get("theme") if isinstance(web.get("theme"), dict) else {},
        "overrides": raw_overrides if isinstance(raw_overrides, dict) else {},
        "html": str(raw_html or ""),
        "css": str(raw_css or ""),
        "script": str(raw_script or ""),
        "transparentBackground": bool(web.get("transparentBackground", False)),
    }


def build_web_motion_csp_policy(base_url: str | None = None, *, include_sandbox: bool = False) -> str:
    origin_clean = _canonical_loopback_origin(base_url) if base_url else None
    if origin_clean is not None:
        core = (
            f"default-src 'none'; "
            f"script-src 'unsafe-inline' 'unsafe-eval' {origin_clean}; "
            f"style-src 'unsafe-inline'; "
            f"img-src blob: data: {origin_clean}; "
            f"media-src blob: data: {origin_clean}; "
            f"font-src data: {origin_clean}; "
            f"connect-src blob: data:; "
            f"base-uri 'none'; form-action 'none'; frame-ancestors 'none';"
        )
    else:
        core = (
            "default-src 'none'; "
            "script-src 'unsafe-inline' 'unsafe-eval' file:; "
            "style-src 'unsafe-inline'; "
            "img-src blob: data: file:; "
            "media-src blob: data: file:; "
            "font-src data: file:; "
            "connect-src blob: data:; "
            "base-uri 'none'; form-action 'none';"
        )
    if include_sandbox:
        return f"sandbox allow-scripts allow-same-origin; {core}"
    return core


def build_web_motion_render_html(
    *,
    web: dict[str, Any],
    duration: float,
    fps: int,
    media_bindings: list[dict[str, Any]],
    base_url: str | None = None,
    locale: str = "zh-CN",
    transparent: bool | None = None,
) -> str:
    validated = _validate_render_web_doc(web)
    base_w = validated["baseWidth"]
    base_h = validated["baseHeight"]
    theme = validated["theme"]
    overrides = validated["overrides"]
    raw_html = validated["html"]
    raw_css = validated["css"]
    raw_script = validated["script"]
    effective_transparent = (
        bool(validated.get("transparentBackground", False))
        if transparent is None
        else bool(transparent)
    )

    safe_html = _strip_outer_stage_wrapper(_strip_script_elements(raw_html))
    safe_css = _escape_style_close(raw_css)
    pixel_font_url = _resolve_bundled_pixel_font_url(base_url)
    needs_three = bool(re.search(r"\bTHREE\b", raw_script))
    three_url = _resolve_bundled_static_url(base_url, "assets/motion-templates/three.min.js")
    three_tag = f'<script src="{three_url}"></script>\n' if needs_three else ""
    if not base_url:
        def _rewrite_asset_attr(m: re.Match[str]) -> str:
            return f'{m.group(1)}{_resolve_bundled_static_url(None, m.group(2))}{m.group(3)}'
        safe_html = re.sub(r'(\bsrc=["\'])(/assets/motion-templates/[^"\']+)(["\'])', _rewrite_asset_attr, safe_html)

    boot_data: dict[str, Any] = {
        "baseWidth": base_w,
        "baseHeight": base_h,
        "duration": float(duration),
        "fps": int(fps),
        "initialTime": 0.0,
        "theme": theme,
        "overrides": overrides,
        "script": raw_script,
        "mediaBindings": media_bindings,
        "interactive": False,
        "exportMode": True,
    }
    if effective_transparent:
        boot_data["transparent"] = True
    boot_payload = _escape_script_close(json.dumps(boot_data, ensure_ascii=False))

    base_css = _escape_style_close(
        _load_motion_runtime_asset("motion-runtime-base.css")
        .replace("__PIXEL_FONT_URL__", pixel_font_url)
        .replace("__BASE_WIDTH__", str(base_w))
        .replace("__BASE_HEIGHT__", str(base_h))
    )
    runtime_js = _escape_script_close(_load_motion_runtime_asset("motion-runtime-core.js"))
    lang = "en-US" if locale == "en-US" else "zh-CN"
    csp_policy = build_web_motion_csp_policy(base_url, include_sandbox=False)
    transparent_attr = ' data-transparent="true"' if effective_transparent else ""

    return (
        f'<!doctype html>\n'
        f'<html lang="{lang}" data-export-mode="true"{transparent_attr}>\n'
        f'<head>\n'
        f'<meta charset="utf-8" />\n'
        f'<meta http-equiv="Content-Security-Policy" content="{csp_policy}" />\n'
        f'{three_tag}'
        f'<style id="od-base-css">\n{base_css}\n</style>\n'
        f'<style id="od-user-css">\n{safe_css}\n</style>\n'
        f'</head>\n'
        f'<body>\n'
        f'<div id="od-viewport"><div id="stage">{safe_html}</div></div>\n'
        f'<script>window.__OD_BOOT__ = {boot_payload};</script>\n'
        f'<script>\n{runtime_js}\n</script>\n'
        f'</body>\n'
        f'</html>'
    )


_WS_URL_RE = re.compile(r"DevTools listening on (ws://[^\s]+)")


def _kill_tree(proc):
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=0.3)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError, AttributeError):
        pass
    if proc.poll() is None:
        proc.kill()


class _LoopbackWebSocket:

    def __init__(self, ws_url: str, timeout: float = 30.0, check=None) -> None:
        self._check = check
        self._timeout = timeout
        parsed = urllib.parse.urlparse(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode("ascii"))

        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = self._receive(sock, 4096)
            if not chunk:
                sock.close()
                raise RuntimeError("Chrome CDP WebSocket handshake closed")
            buf.extend(chunk)

        header_end = buf.index(b"\r\n\r\n")
        header_bytes = bytes(buf[:header_end])
        leftover = bytearray(buf[header_end + 4 :])
        if b" 101 " not in header_bytes.split(b"\r\n", 1)[0]:
            sock.close()
            raise RuntimeError(f"Chrome CDP WebSocket handshake failed: {header_bytes[:160]!r}")

        expected_accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept.encode("ascii") not in header_bytes:
            sock.close()
            raise RuntimeError("Chrome CDP WebSocket accept key mismatch")

        self._sock = sock
        self._buf = leftover

    def _receive(self, sock, count):
        deadline = time.monotonic() + self._timeout
        while True:
            if self._check:
                self._check()
            if select.select([sock], [], [], 0.05)[0]:
                return sock.recv(count)
            if time.monotonic() >= deadline:
                raise TimeoutError("Chrome CDP WebSocket timeout")

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._receive(self._sock, max(65536, n - len(self._buf)))
            if not chunk:
                raise RuntimeError("Chrome CDP WebSocket closed unexpectedly")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        length = len(payload)
        mask = os.urandom(4)
        header = bytearray([0x81])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _send_pong(self, payload: bytes) -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x8A, 0x80 | length]) + mask
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def recv_text(self) -> str:
        chunks: list[bytes] = []
        while True:
            b1, b2 = self._read_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else None
            data = self._read_exact(length) if length else b""
            if mask is not None:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if opcode == 0x8:
                raise RuntimeError("Chrome CDP WebSocket closed by browser")
            if opcode == 0x9:
                self._send_pong(data)
                continue
            if opcode == 0xA:
                continue
            chunks.append(data)
            if fin:
                return b"".join(chunks).decode("utf-8")

    def close(self) -> None:
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self._sock.close()
        except Exception:
            pass


class _ChromePipeSession:

    def __init__(
        self,
        chrome_bin: str,
        width: int,
        height: int,
        *,
        cancel_event: threading.Event | None = None,
    ):
        self.chrome_bin = chrome_bin
        self.width = width
        self.height = height
        self.cancel_event = cancel_event
        self.user_data_dir = tempfile.mkdtemp(prefix="od-web-motion-chrome-")
        self.proc: subprocess.Popen[bytes] | None = None
        self._ws: _LoopbackWebSocket | None = None
        self._next_id = 1
        self.session_id: str | None = None
        self._close_lock = threading.Lock()
        self._stderr_tail: deque[str] = deque(maxlen=64)
        self._ws_url: str | None = None
        self._ws_ready = threading.Event()
        self._stderr_thread: threading.Thread | None = None
        self._allowed_origin: tuple[str, str, int] | None = None
        self._allowed_render_page_path: str | None = None
        self._scoped_headers: dict[str, str] = {}
        self._allowed_file_roots: tuple[Path, ...] = ()
        self._allowed_project_id: str | None = None
        self._main_target_id: str | None = None
        self._fetch_enabled = False

    def _drain_stderr(self, pipe: Any) -> None:
        try:
            for line_b in iter(pipe.readline, b""):
                line = line_b.decode("utf-8", errors="replace").strip()
                if line:
                    self._stderr_tail.append(line)
                    if self._ws_url is None:
                        m = _WS_URL_RE.search(line)
                        if m:
                            self._ws_url = m.group(1)
                            self._ws_ready.set()
        except Exception:
            pass
        finally:
            self._ws_ready.set()
            try:
                pipe.close()
            except Exception:
                pass

    def _check_cancelled(self) -> None:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise RuntimeError("Operation cancelled")

    def start(self) -> None:
        self._check_cancelled()
        chrome_args = [
            self.chrome_bin,
            "--headless=new",
            "--remote-debugging-port=0",
            "--no-first-run",
            "--no-default-browser-check",
            "--no-proxy-server",
            "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1, EXCLUDE localhost, EXCLUDE ::1",
            "--block-new-web-contents",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--enforce-webrtc-ip-permission-check",
            "--disable-background-networking",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--disable-sync",
            "--disable-extensions",
            "--hide-scrollbars",
            "--mute-audio",
        ]
        if sys.platform.startswith("linux") or os.environ.get("OPENDIRECTOR_CHROME_NO_SANDBOX") == "1":
            chrome_args.extend(["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"])
        chrome_args.extend(
            [
                f"--window-size={max(self.width, 800)},{max(self.height, 600)}",
                f"--user-data-dir={self.user_data_dir}",
                "about:blank",
            ]
        )
        self.proc = subprocess.Popen(
            chrome_args,
            start_new_session=os.name != "nt",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

        assert self.proc.stderr is not None
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            args=(self.proc.stderr,),
            name="od-chrome-stderr",
            daemon=True,
        )
        self._stderr_thread.start()

        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if self.cancel_event is not None and self.cancel_event.is_set():
                self.close()
                raise RuntimeError("Operation cancelled")
            if self._ws_ready.wait(timeout=0.05):
                break
            if self.proc.poll() is not None:
                break

        if not self._ws_url:
            tail = " | ".join(list(self._stderr_tail)[-4:])
            raise RuntimeError(f"Headless Chrome did not emit DevTools URL ({tail})")

        self._check_cancelled()
        self._ws = _LoopbackWebSocket(self._ws_url, timeout=30.0, check=self._check_cancelled)

        targets = self.send("Target.getTargets")
        page = next((t for t in targets.get("targetInfos", []) if t.get("type") == "page"), None)
        if page is None:
            created = self.send("Target.createTarget", {"url": "about:blank"})
            target_id = created["targetId"]
        else:
            target_id = page["targetId"]
        self._main_target_id = str(target_id)
        attached = self.send("Target.attachToTarget", {"targetId": target_id, "flatten": True})
        self.session_id = attached["sessionId"]
        try:
            self.send(
                "Target.setAutoAttach",
                {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True},
            )
        except Exception:
            pass
        self.send("Page.enable", {}, self.session_id)
        self.send("Runtime.enable", {}, self.session_id)
        self.send(
            "Emulation.setDeviceMetricsOverride",
            {"width": self.width, "height": self.height, "deviceScaleFactor": 1, "mobile": False},
            self.session_id,
        )

    def configure_network_policy(
        self,
        *,
        base_url: str | None,
        headers: dict[str, str] | None,
        allowed_file_roots: tuple[Path, ...] = (),
        allowed_render_page_path: str | None = None,
        allowed_project_id: str | None = None,
    ) -> None:
        self._allowed_origin = _loopback_origin(base_url)
        self._allowed_render_page_path = allowed_render_page_path
        self._allowed_project_id = allowed_project_id
        self._scoped_headers = {str(k): str(v) for k, v in (headers or {}).items() if k and v is not None}
        self._allowed_file_roots = tuple(r.resolve() for r in allowed_file_roots)
        if not self._fetch_enabled:
            self.send(
                "Fetch.enable",
                {
                    "patterns": [
                        {"urlPattern": "*"},
                    ]
                },
                self.session_id,
            )
            self._fetch_enabled = True

    def _send_fire_and_forget(self, method: str, params: dict[str, Any], session_id: str | None = None) -> None:
        ws = self._ws
        if ws is None:
            return
        msg_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"id": msg_id, "method": method, "params": params}
        if session_id:
            payload["sessionId"] = session_id
        ws.send_text(json.dumps(payload, separators=(",", ":")))

    def _handle_event(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        params = msg.get("params")
        ev_session = msg.get("sessionId") or self.session_id
        if method == "Page.javascriptDialogOpening":
            self._send_fire_and_forget("Page.handleJavaScriptDialog", {"accept": False}, ev_session)
            return
        if method == "Target.attachedToTarget" and isinstance(params, dict):
            tinfo = params.get("targetInfo")
            child_tid = tinfo.get("targetId") if isinstance(tinfo, dict) else None
            if child_tid and str(child_tid) != self._main_target_id:
                self._send_fire_and_forget("Target.closeTarget", {"targetId": str(child_tid)})
            return
        if method == "Page.frameNavigated" and self._fetch_enabled and isinstance(params, dict):
            frame = params.get("frame")
            if isinstance(frame, dict) and not frame.get("parentId"):
                nav_url = str(frame.get("url") or "")
                if nav_url and nav_url != "about:blank":
                    allowed_nav = False
                    if self._allowed_origin is not None and _loopback_origin(nav_url) == self._allowed_origin:
                        allowed_nav = _is_allowed_same_origin_motion_path(
                            nav_url,
                            self._allowed_render_page_path,
                            allowed_project_id=self._allowed_project_id,
                        )
                    elif self._allowed_origin is None and nav_url.lower().startswith("file://"):
                        allowed_nav = _is_allowed_file_uri(nav_url, self._allowed_file_roots)
                    if not allowed_nav:
                        self._send_fire_and_forget("Page.stopLoading", {}, ev_session)
                        self._send_fire_and_forget("Page.navigate", {"url": "about:blank"}, ev_session)
            return
        if method != "Fetch.requestPaused":
            return
        if not isinstance(params, dict):
            return
        request_id = params.get("requestId")
        req = params.get("request")
        if not request_id or not isinstance(req, dict):
            return
        req_url = str(req.get("url") or "")
        req_method = str(req.get("method") or "GET").upper()
        if (
            self._allowed_origin is not None
            and req_method in {"GET", "HEAD"}
            and _loopback_origin(req_url) == self._allowed_origin
            and _is_allowed_same_origin_motion_path(
                req_url,
                self._allowed_render_page_path,
                allowed_project_id=self._allowed_project_id,
            )
        ):
            continue_params: dict[str, Any] = {"requestId": request_id}
            if self._scoped_headers:
                merged: dict[str, str] = {}
                key_map: dict[str, str] = {}
                for k, v in (req.get("headers") or {}).items():
                    ks = str(k)
                    if not ks or ks.startswith(":"):
                        continue
                    merged[ks] = str(v)
                    key_map[ks.lower()] = ks
                for k, v in self._scoped_headers.items():
                    existing = key_map.get(k.lower())
                    if existing and existing != k:
                        merged.pop(existing, None)
                    merged[k] = v
                    key_map[k.lower()] = k
                continue_params["headers"] = [{"name": k, "value": v} for k, v in merged.items()]
            self._send_fire_and_forget("Fetch.continueRequest", continue_params, ev_session)
            return
        if (
            self._allowed_origin is None
            and req_url.lower().startswith("file://")
            and _is_allowed_file_uri(req_url, self._allowed_file_roots)
        ):
            self._send_fire_and_forget("Fetch.continueRequest", {"requestId": request_id}, ev_session)
            return
        self._send_fire_and_forget(
            "Fetch.failRequest",
            {"requestId": request_id, "errorReason": "BlockedByClient"},
            ev_session,
        )

    def pump_events(self, wait_seconds: float = 0.05) -> None:
        ws = self._ws
        if ws is None:
            time.sleep(wait_seconds)
            return
        deadline = time.monotonic() + max(0.0, wait_seconds)
        while True:
            self._check_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if ws._buf:
                raw = ws.recv_text()
                self._handle_event(json.loads(raw))
                continue
            ready, _, _ = select.select([ws._sock], [], [], min(remaining, 0.02))
            if not ready:
                continue
            raw = ws.recv_text()
            self._handle_event(json.loads(raw))

    def send(self, method: str, params: dict[str, Any] | None = None, session_id: str | None = None) -> dict[str, Any]:
        self._check_cancelled()
        ws = self._ws
        if ws is None:
            raise RuntimeError("Chrome CDP WebSocket is closed")
        msg_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"id": msg_id, "method": method, "params": params or {}}
        if session_id:
            payload["sessionId"] = session_id
        ws.send_text(json.dumps(payload, separators=(",", ":")))

        while True:
            self._check_cancelled()
            msg = json.loads(ws.recv_text())
            if msg.get("id") == msg_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP error {msg['error'].get('code')}: {msg['error'].get('message')}")
                return msg.get("result") or {}
            self._handle_event(msg)

    def close(self) -> None:
        with self._close_lock:
            ws = self._ws
            self._ws = None
            proc = self.proc
            self.proc = None
        if ws is not None:
            ws.close()
        try:
            if proc is not None and proc.poll() is None:
                _kill_tree(proc)
                proc.wait(timeout=0.2)
        except Exception:
            pass
        shutil.rmtree(self.user_data_dir, ignore_errors=True)


def _materialize_audio_source(
    src: str,
    base_url: str | None,
    tmp_dir: Path,
    name: str,
    extra_headers: dict[str, str] | None = None,
    *,
    binding: dict[str, Any] | None = None,
    assets_service: Any | None = None,
    allowed_project_id: str | None = None,
) -> Path | None:
    if binding and assets_service is not None:
        pid = binding.get("resolvedProjectId")
        aid = binding.get("resolvedAssetId")
        if pid and aid:
            try:
                stream, asset = assets_service.open_media(UUID(str(pid)), UUID(str(aid)))
                with stream:
                    mime = str(asset.metadata.mimeType or "").lower()
                    ext = (
                        ".mp4"
                        if "mp4" in mime
                        else ".webm"
                        if "webm" in mime
                        else ".mp3"
                        if "mpeg" in mime or "mp3" in mime
                        else ".wav"
                        if "wav" in mime
                        else ".m4a"
                        if "mp4a" in mime or "aac" in mime
                        else ".bin"
                    )
                    dest = tmp_dir / f"{name}{ext}"
                    with dest.open("wb") as out:
                        shutil.copyfileobj(stream, out, length=1024 * 1024)
                    return dest
            except Exception as exc:
                logger.warning("motion_web_render.materialize_project_audio_failed: %s", exc)
                return None

    if not src:
        return None
    m = _DATA_URL_RE.match(src.strip())
    if m:
        raw = base64.b64decode(m.group(2))
        ext = ".mp4" if "mp4" in m.group(1) else ".mp3" if "mpeg" in m.group(1) else ".wav"
        dest = tmp_dir / f"{name}{ext}"
        dest.write_bytes(raw)
        return dest
    url = src
    if src.startswith("/") and base_url and _safe_relative_motion_path(src, allowed_project_id=allowed_project_id):
        url = f"{base_url.rstrip('/')}{src}"
    if _same_loopback_origin(url, base_url) and _safe_relative_motion_path(
        urllib.parse.urlsplit(url).path,
        allowed_project_id=allowed_project_id,
    ):
        dest = tmp_dir / f"{name}.bin"
        headers = {"X-OpenDirector-Request": "1", **(extra_headers or {})}
        req = urllib.request.Request(url, headers=headers)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=15) as resp:
            with dest.open("wb") as out:
                shutil.copyfileobj(resp, out, length=1024 * 1024)
        return dest
    return None


def _file_has_audio_stream(ffmpeg_bin: str, path: Path) -> bool:
    ffprobe = shutil.which("ffprobe") or str(Path(ffmpeg_bin).with_name("ffprobe"))
    if not Path(ffprobe).is_file():
        return True
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        return "audio" in (proc.stdout or "")
    except Exception:
        return False


def _probe_audio_duration(ffmpeg_bin: str, path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe") or str(Path(ffmpeg_bin).with_name("ffprobe"))
    if not Path(ffprobe).is_file():
        return None
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=duration:format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        for line in (proc.stdout or "").splitlines():
            val = _safe_float(line.strip(), None)
            if val is not None and val > 0.01:
                return val
    except Exception:
        pass
    return None


def _drain_pipe_to_deque(pipe: Any, tail: deque[str]) -> None:
    try:
        for line_b in iter(pipe.readline, b""):
            line = line_b.decode("utf-8", errors="replace").strip()
            if line:
                tail.append(line)
    except Exception:
        pass
    finally:
        try:
            pipe.close()
        except Exception:
            pass


class MotionWebRenderManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._render_pages: dict[str, tuple[float, str, str]] = {}
        self._jobs: dict[str, dict[str, Any]] = {}

    def register_page(self, html: str, csp: str | None = None) -> str:
        token = uuid4().hex
        policy = csp or build_web_motion_csp_policy(None, include_sandbox=True)
        with self._lock:
            self._prune_locked()
            self._render_pages[token] = (time.monotonic(), html, policy)
        return token

    def get_page(self, token: str) -> str | None:
        with self._lock:
            entry = self._render_pages.get(token)
            return entry[1] if entry else None

    def get_page_bundle(self, token: str) -> tuple[str, str] | None:
        with self._lock:
            entry = self._render_pages.get(token)
            return (entry[1], entry[2]) if entry else None

    def remove_page(self, token: str) -> None:
        with self._lock:
            self._render_pages.pop(token, None)

    def _prune_locked(self) -> None:
        now = time.monotonic()
        expired_pages = [k for k, (ts, _, _) in self._render_pages.items() if now - ts > 600]
        for k in expired_pages:
            self._render_pages.pop(k, None)
        expired_jobs = [
            jid
            for jid, job in self._jobs.items()
            if job.get("status") in {"done", "failed", "cancelled"} and now - job.get("updatedAt", now) > 600
        ]
        for jid in expired_jobs:
            job = self._jobs.pop(jid, None)
            if job and job.get("tmpDir"):
                shutil.rmtree(job["tmpDir"], ignore_errors=True)

    def start_job(
        self,
        *,
        web: dict[str, Any],
        width: int,
        height: int,
        fps: int,
        duration: float,
        media_bindings: list[dict[str, Any]],
        audio_sources: list[dict[str, Any]],
        audio_volume: float,
        video_audio_volume: float,
        base_url: str | None,
        extra_headers: dict[str, str] | None = None,
        project_id: str | None = None,
        assets_service: Any | None = None,
    ) -> dict[str, Any]:
        _validate_render_web_doc(web)
        chrome_bin = find_chrome_binary()
        ffmpeg_bin = find_ffmpeg_binary()
        request_headers = {"X-OpenDirector-Request": "1", **(extra_headers or {})}

        safe_w = max(128, min(3840, int(width) // 2 * 2))
        safe_h = max(128, min(2160, int(height) // 2 * 2))
        safe_fps = max(1, min(60, int(fps)))
        safe_dur = max(0.5, min(300.0, float(duration)))
        total_frames = max(1, int(round(safe_dur * safe_fps)))

        combined_inputs: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str, str]] = set()
        for item in [*(media_bindings or []), *(audio_sources or [])]:
            if not isinstance(item, dict):
                continue
            k = (str(item.get("kind") or ""), str(item.get("id") or ""), str(item.get("assetId") or item.get("src") or ""))
            if k in seen_keys:
                continue
            seen_keys.add(k)
            combined_inputs.append(item)

        tmp_dir = Path(tempfile.mkdtemp(prefix="od-web-motion-mp4-"))
        try:
            resolved_all = resolve_motion_media_bindings(
                combined_inputs,
                project_id=project_id,
                base_url=base_url,
                assets_service=assets_service,
                local_stage_dir=tmp_dir if not base_url else None,
            )
            resolved_visual = [m for m in resolved_all if m.get("kind") in {"image", "video"}]

            missing_media = validate_required_render_media(
                web=web,
                resolved_bindings=resolved_all,
                duration=safe_dur,
            )
            if missing_media:
                details = "; ".join(f"{m['clipId']} -> {m['ref']} ({m['reason']})" for m in missing_media[:4])
                raise ProjectError(
                    f"导出的动效引用了缺失或不可读取的关联素材：{details}",
                    status=422,
                    code="motion_media_missing",
                )

            audio_plan = compile_motion_audio_plan(
                web=web,
                resolved_bindings=resolved_all,
                duration=safe_dur,
                audio_volume=audio_volume,
                video_audio_volume=video_audio_volume,
            )

            job_id = uuid4().hex
            out_mp4 = tmp_dir / "output.mp4"

            html = build_web_motion_render_html(
                web=web,
                duration=safe_dur,
                fps=safe_fps,
                media_bindings=resolved_visual,
                base_url=base_url,
            )
            page_token = self.register_page(
                html,
                build_web_motion_csp_policy(base_url, include_sandbox=True),
            )
        except BaseException:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise

        cancel_event = threading.Event()
        done_event = threading.Event()
        job: dict[str, Any] = {
            "jobId": job_id,
            "projectId": str(project_id) if project_id else None,
            "status": "running",
            "frame": 0,
            "totalFrames": total_frames,
            "percent": 0,
            "error": None,
            "errorCode": None,
            "cancelled": False,
            "cancelEvent": cancel_event,
            "doneEvent": done_event,
            "chrome": None,
            "ffmpegProc": None,
            "tmpDir": str(tmp_dir),
            "outputPath": str(out_mp4),
            "updatedAt": time.monotonic(),
        }
        with self._lock:
            self._prune_locked()
            self._jobs[job_id] = job

        def _worker() -> None:
            chrome: _ChromePipeSession | None = None
            ffmpeg_proc: subprocess.Popen[bytes] | None = None
            ffmpeg_stderr_tail: deque[str] = deque(maxlen=64)
            ffmpeg_stderr_thread: threading.Thread | None = None
            sem_acquired = False
            try:
                while not sem_acquired:
                    if cancel_event.is_set():
                        return
                    sem_acquired = _CHROME_CONCURRENCY_SEMAPHORE.acquire(timeout=0.1)

                chrome = _ChromePipeSession(chrome_bin, safe_w, safe_h, cancel_event=cancel_event)
                with self._lock:
                    job["chrome"] = chrome
                chrome.start()
                chrome.send("Network.enable", {}, chrome.session_id)
                render_page_path = f"/api/creation/motion/render-page/{page_token}" if base_url else None
                chrome.configure_network_policy(
                    base_url=base_url,
                    headers=request_headers,
                    allowed_file_roots=_default_allowed_file_roots([tmp_dir]),
                    allowed_render_page_path=render_page_path,
                    allowed_project_id=project_id,
                )
                if base_url:
                    target_url = f"{base_url.rstrip('/')}/api/creation/motion/render-page/{page_token}"
                else:
                    html_file = tmp_dir / "index.html"
                    html_file.write_text(html, encoding="utf-8")
                    target_url = html_file.as_uri()
                chrome.send("Page.navigate", {"url": target_url}, chrome.session_id)

                deadline = time.monotonic() + 20.0
                motion_ready = False
                while time.monotonic() < deadline:
                    if cancel_event.is_set():
                        return
                    ready = chrome.send(
                        "Runtime.evaluate",
                        {"expression": "Boolean(window.__OD_MOTION__)", "returnByValue": True},
                        chrome.session_id,
                    )
                    if ready.get("result", {}).get("value") is True:
                        motion_ready = True
                        break
                    chrome.pump_events(0.08)
                if not motion_ready:
                    raise RuntimeError("Motion render page did not initialize window.__OD_MOTION__")

                chrome.send(
                    "Runtime.evaluate",
                    {
                        "expression": "document.fonts ? document.fonts.ready.then(() => true).catch(() => true) : true",
                        "awaitPromise": True,
                        "returnByValue": True,
                    },
                    chrome.session_id,
                )

                input_paths: list[Path] = []
                input_durations: list[float | None] = []
                input_index_by_key: dict[str, int] = {}
                scheduled_spans: list[tuple[int, dict[str, Any]]] = []

                for span_idx, span in enumerate(audio_plan):
                    if cancel_event.is_set():
                        return
                    binding = span["binding"]
                    dedup_key = str(binding.get("resolvedAssetId") or binding.get("src") or f"span-{span_idx}")
                    if dedup_key not in input_index_by_key:
                        p = _materialize_audio_source(
                            str(binding.get("src") or ""),
                            base_url,
                            tmp_dir,
                            f"aud-{len(input_paths)}",
                            extra_headers=request_headers,
                            binding=binding,
                            assets_service=assets_service,
                            allowed_project_id=project_id,
                        )
                        if p and _file_has_audio_stream(ffmpeg_bin, p):
                            input_index_by_key[dedup_key] = len(input_paths)
                            input_paths.append(p)
                            input_durations.append(_probe_audio_duration(ffmpeg_bin, p))
                        else:
                            input_index_by_key[dedup_key] = -1
                    mapped_idx = input_index_by_key[dedup_key]
                    if mapped_idx >= 0:
                        media_dur = input_durations[mapped_idx]
                        src_in = float(span["sourceIn"])
                        if not span["loop"] and media_dur is not None and src_in >= media_dur - 0.01:
                            continue
                        scheduled_spans.append((mapped_idx, span))

                cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-v",
                    "error",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "png",
                    "-framerate",
                    str(safe_fps),
                    "-i",
                    "pipe:0",
                ]
                for audio_path in input_paths:
                    cmd.extend(["-i", str(audio_path)])

                if scheduled_spans:
                    parts: list[str] = [f"anullsrc=r=48000:cl=stereo,atrim=0:{safe_dur:.4f}[asilent]"]
                    labels: list[str] = ["[asilent]"]
                    for s_i, (in_idx, span) in enumerate(scheduled_spans):
                        ff_in = in_idx + 1
                        span_dur = max(0.01, float(span["end"]) - float(span["start"]))
                        src_in = max(0.0, float(span["sourceIn"]))
                        delay_ms = max(0, int(round(float(span["start"]) * 1000.0)))
                        vol = max(0.0, min(2.0, float(span["volume"])))
                        media_dur = input_durations[in_idx]
                        chain: list[str] = ["aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"]
                        if span["loop"] and media_dur is not None and media_dur < span_dur + src_in:
                            chain.append("aloop=loop=-1:size=2000000000")
                        chain.append(f"atrim=start={src_in:.4f}:duration={span_dur:.4f}")
                        chain.append("asetpts=PTS-STARTPTS")
                        chain.append(f"volume={vol:.4f}")
                        if delay_ms > 0:
                            chain.append(f"adelay={delay_ms}|{delay_ms}")
                        lbl = f"a{s_i}"
                        parts.append(f"[{ff_in}:a]{','.join(chain)}[{lbl}]")
                        labels.append(f"[{lbl}]")
                    parts.append(
                        f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:dropout_transition=0:normalize=0,alimiter=limit=0.98[aout]"
                    )
                    cmd.extend(
                        [
                            "-filter_complex",
                            ";".join(parts),
                            "-map",
                            "0:v:0",
                            "-map",
                            "[aout]",
                            "-c:a",
                            "aac",
                            "-b:a",
                            "192k",
                        ]
                    )

                cmd.extend(
                    [
                        "-t",
                        f"{safe_dur:.3f}",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "fast",
                        "-crf",
                        "18",
                        "-pix_fmt",
                        "yuv420p",
                        "-movflags",
                        "+faststart",
                        str(out_mp4),
                    ]
                )

                ffmpeg_proc = subprocess.Popen(
                    cmd,
                    start_new_session=os.name != "nt",
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                with self._lock:
                    job["ffmpegProc"] = ffmpeg_proc
                assert ffmpeg_proc.stdin is not None
                if ffmpeg_proc.stderr is not None:
                    ffmpeg_stderr_thread = threading.Thread(
                        target=_drain_pipe_to_deque,
                        args=(ffmpeg_proc.stderr, ffmpeg_stderr_tail),
                        name="od-ffmpeg-stderr",
                        daemon=True,
                    )
                    ffmpeg_stderr_thread.start()

                def _capture_png_fast(params: dict[str, Any], allow_fast: bool) -> tuple[dict[str, Any], bool]:
                    if allow_fast:
                        try:
                            return (
                                chrome.send(
                                    "Page.captureScreenshot",
                                    {**params, "optimizeForSpeed": True},
                                    chrome.session_id,
                                ),
                                True,
                            )
                        except RuntimeError as exc:
                            if "optimizeForSpeed" in str(exc) or "Invalid parameters" in str(exc) or "invalid" in str(exc).lower():
                                logger.debug("motion_web_render.optimizeForSpeed_fallback: %s", exc)
                            else:
                                raise
                    return (
                        chrome.send(
                            "Page.captureScreenshot",
                            params,
                            chrome.session_id,
                        ),
                        False,
                    )

                frame_queue: queue.Queue[str | None] = queue.Queue(maxsize=4)
                writer_err: list[Exception] = []

                def _pipe_writer() -> None:
                    try:
                        assert ffmpeg_proc is not None and ffmpeg_proc.stdin is not None
                        while True:
                            item = frame_queue.get()
                            if item is None:
                                break
                            if cancel_event.is_set():
                                continue
                            png_bytes = base64.b64decode(item)
                            if cancel_event.is_set():
                                continue
                            ffmpeg_proc.stdin.write(png_bytes)
                    except Exception as exc:
                        if not cancel_event.is_set():
                            writer_err.append(exc)

                writer_thread = threading.Thread(
                    target=_pipe_writer,
                    name=f"od-ffmpeg-pipe-{job_id[:8]}",
                    daemon=True,
                )
                writer_thread.start()

                supports_fast_png = True
                try:
                    for f_idx in range(total_frames):
                        if cancel_event.is_set():
                            return
                        if writer_err:
                            raise writer_err[0]
                        t_sec = min(safe_dur, f_idx / safe_fps)
                        chrome.send(
                            "Runtime.evaluate",
                            {
                                "expression": f"window.__OD_MOTION__.seekAndReady({t_sec:.6f}, {{ singleRaf: true }})",
                                "awaitPromise": True,
                                "returnByValue": True,
                                "timeout": 5000,
                            },
                            chrome.session_id,
                        )
                        shot, supports_fast_png = _capture_png_fast(
                            {"format": "png", "fromSurface": True},
                            supports_fast_png,
                        )
                        if cancel_event.is_set():
                            return
                        if writer_err:
                            raise writer_err[0]
                        b64_data = shot.get("data") or ""
                        while not cancel_event.is_set():
                            if writer_err:
                                raise writer_err[0]
                            try:
                                frame_queue.put(b64_data, timeout=0.1)
                                break
                            except queue.Full:
                                continue
                        with self._lock:
                            job["frame"] = f_idx + 1
                            job["percent"] = min(96, int(round(((f_idx + 1) / total_frames) * 96)))
                            job["updatedAt"] = time.monotonic()
                finally:
                    if cancel_event.is_set():
                        while True:
                            try:
                                frame_queue.get_nowait()
                            except queue.Empty:
                                break
                    try:
                        frame_queue.put(None, timeout=1.0)
                    except queue.Full:
                        pass
                    writer_thread.join(timeout=10.0)

                if cancel_event.is_set():
                    return
                if writer_err:
                    raise writer_err[0]

                ffmpeg_proc.stdin.close()
                rc = ffmpeg_proc.wait(timeout=60)
                if ffmpeg_stderr_thread is not None:
                    ffmpeg_stderr_thread.join(timeout=2.0)
                if cancel_event.is_set():
                    return
                if rc != 0 or not out_mp4.is_file():
                    stderr_out = " | ".join(list(ffmpeg_stderr_tail)[-6:])
                    raise RuntimeError(f"FFmpeg failed (rc={rc}): {stderr_out or 'no output'}")
                with self._lock:
                    job["status"] = "done"
                    job["percent"] = 100
                    job["updatedAt"] = time.monotonic()
            except Exception as exc:
                if not cancel_event.is_set():
                    logger.exception("motion_web_render.failed")
                    err_code = exc.code if isinstance(exc, ProjectError) and exc.code else "motion_render_failed"
                    with self._lock:
                        job["status"] = "failed"
                        job["error"] = _MOTION_RENDER_ERROR_MESSAGES.get(err_code, "Web 动效导出失败。")
                        job["errorCode"] = err_code
                        job["updatedAt"] = time.monotonic()
            finally:
                self.remove_page(page_token)
                with self._lock:
                    job["chrome"] = None
                    job["ffmpegProc"] = None
                if ffmpeg_proc is not None:
                    try:
                        if ffmpeg_proc.stdin and not ffmpeg_proc.stdin.closed:
                            ffmpeg_proc.stdin.close()
                    except Exception:
                        pass
                    try:
                        if ffmpeg_proc.poll() is None:
                            _kill_tree(ffmpeg_proc)
                            ffmpeg_proc.wait(timeout=3)
                    except Exception:
                        pass
                if chrome is not None:
                    chrome.close()
                if sem_acquired:
                    _CHROME_CONCURRENCY_SEMAPHORE.release()
                should_cleanup_tmp = False
                with self._lock:
                    if cancel_event.is_set():
                        job["cancelled"] = True
                        job["status"] = "cancelled"
                        job["updatedAt"] = time.monotonic()
                        should_cleanup_tmp = True
                    elif job["status"] == "failed":
                        should_cleanup_tmp = True
                if should_cleanup_tmp:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                done_event.set()

        thread = threading.Thread(target=_worker, name=f"od-web-motion-{job_id[:8]}", daemon=True)
        thread.start()
        return self.get_status(job_id)

    def active_job_count(self) -> int:
        with self._lock:
            return sum(1 for job in self._jobs.values() if job.get("status") == "running")

    def get_status(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise ProjectError("未找到对应的动效导出任务。", status=404, code="motion_render_not_found")
            return {
                "jobId": job["jobId"],
                "status": job["status"],
                "frame": job["frame"],
                "totalFrames": job["totalFrames"],
                "percent": job["percent"],
                "progress": round(float(job["percent"]) / 100.0, 4),
                "error": job["error"],
                "errorCode": job.get("errorCode"),
            }

    def cancel_job(self, job_id: str) -> None:
        chrome_to_close: _ChromePipeSession | None = None
        ffmpeg_to_kill: subprocess.Popen[bytes] | None = None
        done_event: threading.Event | None = None
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job["cancelled"] = True
            cancel_ev = job.get("cancelEvent")
            if isinstance(cancel_ev, threading.Event):
                cancel_ev.set()
            chrome_to_close = job.get("chrome")
            ffmpeg_to_kill = job.get("ffmpegProc")
            done_event = job.get("doneEvent")
            job["updatedAt"] = time.monotonic()
        if ffmpeg_to_kill is not None:
            try:
                if ffmpeg_to_kill.poll() is None:
                    _kill_tree(ffmpeg_to_kill)
            except Exception:
                pass
        if chrome_to_close is not None:
            chrome_to_close.close()
        if done_event is not None:
            done_event.wait(timeout=0.25)
        with self._lock:
            job = self._jobs.get(job_id)
            if job and job["status"] == "running":
                job["status"] = "cancelled"
                job["updatedAt"] = time.monotonic()

    def get_video_path(self, job_id: str, *, expected_project_id: str | None = None) -> Path:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                raise ProjectError("未找到对应的动效导出任务。", status=404, code="motion_render_not_found")
            if expected_project_id is not None:
                job_project = str(job.get("projectId") or "").strip().lower()
                if not job_project or job_project != str(expected_project_id).strip().lower():
                    raise ProjectError(
                        "导出的视频任务不属于当前项目。",
                        status=403,
                        code="motion_render_project_mismatch",
                    )
            if job["status"] != "done":
                raise ProjectError("动效导出任务尚未完成。", status=409, code="motion_render_not_ready")
            out_path = Path(job["outputPath"])
        if not out_path.is_file():
            raise ProjectError("导出的视频文件不存在。", status=404, code="motion_render_missing")
        return out_path

    def read_video_bytes(self, job_id: str) -> bytes:
        return self.get_video_path(job_id).read_bytes()

    def shutdown(self) -> None:
        with self._lock:
            job_ids = list(self._jobs.keys())
            self._render_pages.clear()
        for jid in job_ids:
            try:
                self.cancel_job(jid)
            except Exception:
                pass
        with self._lock:
            tmp_dirs = [job.get("tmpDir") for job in self._jobs.values() if job.get("tmpDir")]
            self._jobs.clear()
        for td in tmp_dirs:
            shutil.rmtree(td, ignore_errors=True)


motion_web_render_manager = MotionWebRenderManager()


def _compute_inspect_input_hash(
    *,
    web: dict[str, Any],
    width: int,
    height: int,
    fps: int,
    duration: float,
    media_bindings: list[dict[str, Any]],
) -> str:
    payload = {
        "width": width,
        "height": height,
        "fps": fps,
        "duration": round(duration, 3),
        "web": web,
        "media": [(m.get("kind"), m.get("id"), str(m.get("src") or "")[:120]) for m in media_bindings],
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _detect_incomplete_media(web: dict[str, Any], resolved_bindings: list[dict[str, Any]], duration: float) -> list[str]:
    missing = validate_required_render_media(web=web, resolved_bindings=resolved_bindings, duration=duration)
    out: list[str] = []
    for item in missing:
        label = f"{item['clipId']}:{item['ref']}({item['reason']})"
        if label not in out:
            out.append(label)
    return out


MAX_INSPECT_FRAMES = 8
VALID_INSPECT_MODES = frozenset({"overview", "range", "seam", "mobile"})


class MotionInspectSession:

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._chrome: _ChromePipeSession | None = None
        self._viewport: tuple[int, int] | None = None
        self._loaded_input_hash: str | None = None
        self._page_token: str | None = None
        self._tmp_dir: Path | None = None
        self._closed = False
        self.boot_count = 0
        self.reuse_count = 0
        self.nav_count = 0

    def _reset_locked(self) -> None:
        chrome = self._chrome
        self._chrome = None
        self._viewport = None
        self._loaded_input_hash = None
        page_token = self._page_token
        self._page_token = None
        tmp_dir = self._tmp_dir
        self._tmp_dir = None
        if page_token:
            motion_web_render_manager.remove_page(page_token)
        if chrome is not None:
            chrome.close()
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def close(self) -> None:
        chrome_ref = self._chrome
        if chrome_ref is not None:
            chrome_ref.close()
        with self._lock:
            self._closed = True
            self._reset_locked()


def _plan_filmstrip_grid(
    count: int,
    src_w: int,
    src_h: int,
    *,
    mode: str = "overview",
    mobile_sheet: bool = False,
) -> tuple[int, int, int, int]:
    n = max(1, int(count))
    is_portrait = src_h > src_w * 1.15

    if mobile_sheet:
        cols = n if n <= 4 else min(3, n)
        rows = math.ceil(n / cols)
        return cols, rows, min(360, max(1, int(src_w))), 2400

    if mode == "seam":
        if is_portrait:
            if n <= 4:
                return n, 1, 250, 444
            cols = math.ceil(n / 2)
            return cols, 2, 240, 427
        if n <= 3:
            return n, 1, 360, 320
        if n == 4:
            return 2, 2, 400, 225
        if n <= 6:
            return 3, 2, 336, 210
        return 4, 2, 360, 210

    if is_portrait:
        if n <= 4:
            return n, 1, 250, 444
        if n <= 6:
            return 3, 2, 240, 427
        return 4, 2, 240, 427

    if n <= 3:
        return n, 1, 360, 320
    if n == 4:
        return 2, 2, 408, 230
    if n <= 6:
        return 3, 2, 336, 210
    return 4, 2, 360, 210


def _load_filmstrip_font(size: int = 12) -> Any:
    try:
        from PIL import ImageFont
    except Exception:
        return None
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        try:
            return ImageFont.load_default()
        except Exception:
            return None
    except Exception:
        return None


def _build_labeled_filmstrip_data_url(
    tiles: list[tuple[str, bytes]],
    *,
    crop_box: dict[str, float] | None = None,
    capture_scale: float = 1.0,
    mode: str = "overview",
    seam_index: int | None = None,
    seam_label: str | None = None,
    mobile_sheet: bool = False,
    stage_width: int | None = None,
    stage_height: int | None = None,
) -> str | None:
    if not tiles:
        return None
    try:
        from io import BytesIO
        from PIL import Image, ImageDraw
    except Exception:
        return None

    s_cap = max(0.05, float(capture_scale))
    cropped_raw: list[tuple[str, Any]] = []
    for label, png_bytes in tiles:
        img = Image.open(BytesIO(png_bytes)).convert("RGB")
        if crop_box is not None and not mobile_sheet:
            left = max(0, min(img.width - 1, int(round(float(crop_box["x"]) * s_cap))))
            top = max(0, min(img.height - 1, int(round(float(crop_box["y"]) * s_cap))))
            right = max(left + 1, min(img.width, int(round((float(crop_box["x"]) + float(crop_box["w"])) * s_cap))))
            bottom = max(top + 1, min(img.height, int(round((float(crop_box["y"]) + float(crop_box["h"])) * s_cap))))
            if right - left >= 4 and bottom - top >= 4:
                img = img.crop((left, top, right, bottom))
        cropped_raw.append((label, img))

    first_w, first_h = cropped_raw[0][1].size
    ref_w = min(first_w, int(stage_width)) if (mobile_sheet and stage_width) else first_w
    cols, rows, max_tile_w, max_tile_h = _plan_filmstrip_grid(
        len(cropped_raw),
        ref_w,
        first_h,
        mode=mode,
        mobile_sheet=mobile_sheet,
    )

    decoded: list[tuple[str, Any]] = []
    for label, img in cropped_raw:
        if mobile_sheet:
            target_w = min(max_tile_w, img.width)
            scale = target_w / max(1, img.width)
        else:
            scale = min(1.0, max_tile_w / max(1, img.width), max_tile_h / max(1, img.height))
        if scale < 0.999:
            new_w = max(1, int(round(img.width * scale)))
            new_h = max(1, int(round(img.height * scale)))
            img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
        decoded.append((label, img))

    header_h = 22
    gap = 4
    amber = (245, 158, 11)
    amber_bg = (30, 27, 20)
    slate_bg = (15, 23, 42)
    divider_bg = (30, 41, 59)

    has_seam_cut = mode == "seam" and seam_index is not None and 0 < seam_index < len(decoded)
    horiz_cut_after_row: int | None = None
    vert_cut_before_idx: int | None = None
    if has_seam_cut:
        assert seam_index is not None
        if rows >= 2 and seam_index % cols == 0:
            horiz_cut_after_row = (seam_index // cols) - 1
        else:
            vert_cut_before_idx = seam_index

    cut_bar_h = 16
    vert_cut_w = 6

    tile_w = max(im.width for _, im in decoded)
    tile_h = max(im.height for _, im in decoded)
    cell_h = header_h + tile_h

    col_x: list[int] = []
    x_pos = 0
    vert_cut_col: int | None = (vert_cut_before_idx % cols) if vert_cut_before_idx is not None else None
    for c in range(cols):
        if c > 0:
            if vert_cut_col is not None and c == vert_cut_col:
                x_pos += vert_cut_w
            else:
                x_pos += gap
        col_x.append(x_pos)
        x_pos += tile_w
    total_w = x_pos

    row_y: list[int] = []
    y_pos = 0
    horiz_cut_y: int | None = None
    for r in range(rows):
        if r > 0:
            if horiz_cut_after_row is not None and (r - 1) == horiz_cut_after_row:
                horiz_cut_y = y_pos
                y_pos += cut_bar_h
            else:
                y_pos += gap
        row_y.append(y_pos)
        y_pos += cell_h
    total_h = y_pos

    canvas = Image.new("RGB", (total_w, total_h), slate_bg)
    draw = ImageDraw.Draw(canvas)
    font_main = _load_filmstrip_font(12)
    font_small = _load_filmstrip_font(10)

    for r in range(rows):
        if r > 0 and horiz_cut_after_row != (r - 1):
            gy = row_y[r] - gap
            draw.rectangle([0, gy, total_w - 1, gy + gap - 1], fill=divider_bg)
    for c in range(1, cols):
        if vert_cut_col is None or c != vert_cut_col:
            gx = col_x[c] - gap
            draw.rectangle([gx, 0, gx + gap - 1, total_h - 1], fill=divider_bg)

    for idx, (label, im) in enumerate(decoded):
        r = idx // cols
        c = idx % cols
        x0 = col_x[c]
        y0 = row_y[r]
        draw.rectangle([x0, y0, x0 + tile_w - 1, y0 + header_h - 1], fill=slate_bg)
        label_fill = (254, 243, 199) if (has_seam_cut and seam_index is not None and idx >= seam_index) else (226, 232, 240)
        text_kwargs = {"font": font_main} if font_main is not None else {}
        draw.text((x0 + 6, y0 + 4), label[:48], fill=label_fill, **text_kwargs)
        paste_x = x0 + max(0, (tile_w - im.width) // 2)
        paste_y = y0 + header_h + max(0, (tile_h - im.height) // 2)
        canvas.paste(im, (paste_x, paste_y))

    if horiz_cut_y is not None:
        draw.rectangle([0, horiz_cut_y, total_w - 1, horiz_cut_y + cut_bar_h - 1], fill=amber_bg)
        draw.rectangle([0, horiz_cut_y, total_w - 1, horiz_cut_y + 3], fill=amber)
        bar_txt = seam_label or "CUT SEAM"
        txt_kw = {"font": font_small or font_main} if (font_small or font_main) is not None else {}
        draw.text((8, horiz_cut_y + 4), bar_txt[:64], fill=amber, **txt_kw)
    elif vert_cut_before_idx is not None and vert_cut_col is not None and vert_cut_col > 0:
        vx = col_x[vert_cut_col] - vert_cut_w
        vr = vert_cut_before_idx // cols
        vy0 = 0 if rows == 1 else row_y[vr]
        vy1 = (total_h - 1) if rows == 1 else (row_y[vr] + cell_h - 1)
        draw.rectangle([vx, vy0, vx + vert_cut_w - 1, vy1], fill=amber)

    buf = BytesIO()
    canvas.save(buf, format="JPEG", quality=82, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _compute_frame_pixel_metrics(tiles: list[tuple[str, bytes]]) -> dict[str, Any] | None:
    if not tiles:
        return None
    try:
        from io import BytesIO
        from PIL import Image
    except Exception:
        return None

    grays: list[bytes] = []
    mean_lumas: list[float] = []
    for _lbl, png_bytes in tiles:
        im = Image.open(BytesIO(png_bytes)).convert("L").resize((64, 36), Image.Resampling.BILINEAR)
        raw = im.tobytes()
        grays.append(raw)
        mean_lumas.append(round(sum(raw) / max(1, len(raw)), 2))

    deltas: list[float] = []
    for idx in range(1, len(grays)):
        prev_b, cur_b = grays[idx - 1], grays[idx]
        mad = sum(abs(a - b) for a, b in zip(prev_b, cur_b)) / max(1, len(cur_b))
        deltas.append(round(mad, 2))
    return {"grays": grays, "meanLumas": mean_lumas, "pixelDeltaMean": deltas}


def _detect_timeline_seams(timeline_summary: dict[str, Any] | None, duration: float) -> list[float]:
    if not isinstance(timeline_summary, dict):
        return []
    clips = timeline_summary.get("clips")
    if not isinstance(clips, list):
        return []

    def _collect(only_unlocked: bool) -> list[float]:
        raw_pts: list[float] = []
        for c in clips:
            if not isinstance(c, dict):
                continue
            if only_unlocked and c.get("locked"):
                continue
            for key in ("start", "end"):
                v = _safe_float(c.get(key), None)
                if v is not None and 0.15 < v < duration - 0.15:
                    raw_pts.append(round(v, 3))
        raw_pts.sort()
        dedup: list[float] = []
        for pt in raw_pts:
            if not dedup or (pt - dedup[-1]) > 0.05:
                dedup.append(pt)
        return dedup[:16]

    seams = _collect(only_unlocked=True)
    return seams if seams else _collect(only_unlocked=False)


def _extract_frame_entity_states(
    frame: dict[str, Any],
    *,
    clip_id: str | None,
    clip_meta: dict[str, dict[str, Any]],
    include_locked: bool = False,
) -> dict[str, dict[str, Any]]:
    states: dict[str, dict[str, Any]] = {}
    if clip_id:
        clip_obj = frame.get("clip")
        if isinstance(clip_obj, dict) and isinstance(clip_obj.get("box"), dict):
            b = clip_obj["box"]
            active = bool(clip_obj.get("active", clip_obj.get("status") not in {"inactive", "missing"}))
            op = _safe_float(clip_obj.get("opacity"), 1.0 if active else 0.0) or 0.0
            states[clip_id] = {
                "active": active,
                "cx": float(b["x"]) + float(b["w"]) * 0.5,
                "cy": float(b["y"]) + float(b["h"]) * 0.5,
                "w": float(b["w"]),
                "h": float(b["h"]),
                "opacity": op,
                "track": (clip_meta.get(clip_id) or {}).get("track", "motion"),
                "hold": bool((clip_meta.get(clip_id) or {}).get("hold")),
            }
        for tgt in frame.get("targets") or []:
            if not isinstance(tgt, dict) or not isinstance(tgt.get("box"), dict):
                continue
            sel = str(tgt.get("selector") or "").strip()
            if not sel:
                continue
            b = tgt["box"]
            active = bool(tgt.get("active", tgt.get("status") not in {"inactive", "hidden", "missing"}))
            op = _safe_float(tgt.get("opacity"), 1.0 if active else 0.0) or 0.0
            states[sel] = {
                "active": active,
                "cx": float(b["x"]) + float(b["w"]) * 0.5,
                "cy": float(b["y"]) + float(b["h"]) * 0.5,
                "w": float(b["w"]),
                "h": float(b["h"]),
                "opacity": op,
                "track": (clip_meta.get(clip_id) or {}).get("track", "motion"),
                "hold": bool((clip_meta.get(clip_id) or {}).get("hold")),
            }
        return states

    for ac in frame.get("activeClips") or []:
        if not isinstance(ac, dict) or not isinstance(ac.get("box"), dict):
            continue
        cid = str(ac.get("id") or "").strip()
        if not cid:
            continue
        meta = clip_meta.get(cid) or {}
        if not include_locked and meta.get("locked"):
            continue
        b = ac["box"]
        active = ac.get("status") != "inactive"
        op = _safe_float(ac.get("opacity"), 1.0 if active else 0.0) or 0.0
        states[cid] = {
            "active": active,
            "cx": float(b["x"]) + float(b["w"]) * 0.5,
            "cy": float(b["y"]) + float(b["h"]) * 0.5,
            "w": float(b["w"]),
            "h": float(b["h"]),
            "opacity": op,
            "track": meta.get("track", "motion"),
            "locked": bool(meta.get("locked")),
            "hold": bool(meta.get("hold")),
        }
    return states


def _compute_motion_summary(
    frames_out: list[dict[str, Any]],
    *,
    clip_id: str | None,
    timeline_summary: dict[str, Any] | None,
    pixel_metrics: dict[str, Any] | None,
) -> dict[str, Any]:
    clips_list = (timeline_summary or {}).get("clips") if isinstance(timeline_summary, dict) else []
    clip_meta = {
        str(c["id"]): c
        for c in (clips_list or [])
        if isinstance(c, dict) and c.get("id")
    }
    has_canvas = bool((timeline_summary or {}).get("hasCanvas")) if isinstance(timeline_summary, dict) else False

    per_frame_states = [
        _extract_frame_entity_states(f, clip_id=clip_id, clip_meta=clip_meta, include_locked=False)
        for f in frames_out
    ]
    all_ids: list[str] = []
    for st in per_frame_states:
        for eid in st:
            if eid not in all_ids:
                all_ids.append(eid)
    if not all_ids and not clip_id:
        per_frame_states = [
            _extract_frame_entity_states(f, clip_id=None, clip_meta=clip_meta, include_locked=True)
            for f in frames_out
        ]
        for st in per_frame_states:
            for eid in st:
                if eid not in all_ids:
                    all_ids.append(eid)

    entities: list[dict[str, Any]] = []
    stutter_warnings: list[str] = []
    dom_static = True
    all_hold = bool(all_ids)

    for eid in all_ids:
        actives: list[bool] = []
        opacities: list[float] = []
        active_pts: list[tuple[float, float, float, float]] = []
        step_dists: list[float] = []
        step_vecs: list[tuple[float, float]] = []
        track = "motion"
        is_hold = False

        prev_active_pt: tuple[float, float] | None = None
        for st_map in per_frame_states:
            obs = st_map.get(eid)
            if obs is None or not obs["active"]:
                actives.append(False)
                opacities.append(0.0)
                prev_active_pt = None
                continue
            track = str(obs.get("track") or track)
            if obs.get("hold"):
                is_hold = True
            actives.append(True)
            opacities.append(float(obs["opacity"]))
            cx, cy, w, h = float(obs["cx"]), float(obs["cy"]), float(obs["w"]), float(obs["h"])
            active_pts.append((cx, cy, w, h))
            if prev_active_pt is not None:
                dx = cx - prev_active_pt[0]
                dy = cy - prev_active_pt[1]
                dist = math.hypot(dx, dy)
                step_dists.append(dist)
                if dist >= 2.0:
                    step_vecs.append((dx, dy))
            prev_active_pt = (cx, cy)

        if not is_hold:
            all_hold = False

        path_px = round(sum(step_dists), 1)
        net_px = (
            round(math.hypot(active_pts[-1][0] - active_pts[0][0], active_pts[-1][1] - active_pts[0][1]), 1)
            if len(active_pts) >= 2
            else 0.0
        )
        max_step_px = round(max(step_dists, default=0.0), 1)
        if active_pts:
            ws = [p[2] for p in active_pts]
            hs = [p[3] for p in active_pts]
            max_size_delta = round(max(max(ws) - min(ws), max(hs) - min(hs)), 1)
        else:
            max_size_delta = 0.0
        opacity_span = round(max(opacities, default=0.0) - min(opacities, default=0.0), 3)
        active_changed = len(set(actives)) > 1

        reversals = 0
        for vi in range(1, len(step_vecs)):
            px, py = step_vecs[vi - 1]
            cx_v, cy_v = step_vecs[vi]
            p_mag = math.hypot(px, py)
            c_mag = math.hypot(cx_v, cy_v)
            if p_mag > 0 and c_mag > 0:
                cos_ang = (px * cx_v + py * cy_v) / (p_mag * c_mag)
                if cos_ang < -0.5:
                    reversals += 1

        moved = (path_px >= 1.5) or (max_size_delta >= 1.5) or (opacity_span >= 0.03) or active_changed
        if moved:
            dom_static = False

        non_zero_steps = sorted(s for s in step_dists if s >= 1.0)
        if len(non_zero_steps) >= 3:
            med_step = non_zero_steps[len(non_zero_steps) // 2]
            if med_step > 0 and (max_step_px / med_step) > 3.5 and max_step_px >= 12.0:
                stutter_warnings.append(
                    f"{eid}: abrupt velocity spike (maxStep {max_step_px}px vs median {med_step:.1f}px)"
                )
        if reversals >= 2 and track == "text":
            stutter_warnings.append(f"{eid}: {reversals} direction reversals on text")

        entities.append(
            {
                "id": eid,
                "pathPx": path_px,
                "netPx": net_px,
                "maxStepPx": max_step_px,
                "maxSizeDeltaPx": max_size_delta,
                "opacitySpan": opacity_span,
                "reversals": reversals,
                "_score": path_px + max_size_delta + opacity_span * 100.0 + (20.0 if active_changed else 0.0),
                "_moving": moved,
            }
        )

    entities.sort(key=lambda item: item["_score"], reverse=True)
    moving_count = sum(1 for e in entities if e["_moving"])
    top_entities = [
        {k: v for k, v in e.items() if not k.startswith("_")}
        for e in entities[:8]
    ]

    pixel_deltas: list[float] | None = None
    flash_spikes: list[dict[str, Any]] = []
    if isinstance(pixel_metrics, dict):
        pixel_deltas = pixel_metrics.get("pixelDeltaMean")
        lumas = pixel_metrics.get("meanLumas") or []
        if len(lumas) >= 3:
            for idx in range(1, len(lumas) - 1):
                prev_l, cur_l, next_l = float(lumas[idx - 1]), float(lumas[idx]), float(lumas[idx + 1])
                if abs(cur_l - prev_l) >= 45.0 and abs(cur_l - next_l) >= 45.0 and abs(prev_l - next_l) <= 25.0:
                    flash_spikes.append(
                        {
                            "time": frames_out[idx]["time"],
                            "frame": frames_out[idx]["frame"],
                            "luma": round(cur_l, 1),
                            "neighborLuma": round((prev_l + next_l) * 0.5, 1),
                        }
                    )

    static_note: str | None = None
    is_static: bool | None
    if dom_static and all_hold and not has_canvas:
        is_static = False
        static_note = "intentional_data_hold"
    elif dom_static and has_canvas:
        if pixel_deltas is not None and len(pixel_deltas) >= 1:
            is_static = max(pixel_deltas) < 0.4
            if not is_static:
                static_note = "canvas_motion_detected_via_pixels"
        else:
            is_static = None
            static_note = "canvas_requires_pixel_check"
    else:
        is_static = dom_static

    summary: dict[str, Any] = {
        "frameCount": len(frames_out),
        "spanSeconds": round(float(frames_out[-1]["time"]) - float(frames_out[0]["time"]), 3),
        "isStaticAcrossRange": is_static,
        "movingEntityCount": moving_count,
        "entities": top_entities,
    }
    if static_note:
        summary["staticCheckNote"] = static_note
    if stutter_warnings:
        summary["stutterWarnings"] = stutter_warnings[:6]
    if pixel_deltas is not None:
        summary["pixelDeltaMean"] = pixel_deltas
    if flash_spikes:
        summary["flashSpikes"] = flash_spikes[:4]
    if frames_out and float(frames_out[0]["time"]) <= 0.05 and not clip_id:
        if not per_frame_states[0]:
            summary["frame0Empty"] = True
    return summary


def _compute_seam_report(
    frames_out: list[dict[str, Any]],
    *,
    clip_id: str | None,
    seam_at: float,
    detected_seams: list[float],
    timeline_summary: dict[str, Any] | None,
    pixel_metrics: dict[str, Any] | None,
) -> dict[str, Any]:
    clips_list = (timeline_summary or {}).get("clips") if isinstance(timeline_summary, dict) else []
    clip_meta = {
        str(c["id"]): c
        for c in (clips_list or [])
        if isinstance(c, dict) and c.get("id")
    }

    pre_indices = [i for i, f in enumerate(frames_out) if float(f["time"]) < seam_at - 1e-6]
    post_indices = [i for i, f in enumerate(frames_out) if float(f["time"]) >= seam_at - 1e-6]
    pre_idx = pre_indices[-1] if pre_indices else 0
    post_idx = post_indices[0] if post_indices else (len(frames_out) - 1)
    pre_outer_idx = pre_indices[0] if len(pre_indices) >= 2 else None
    post_outer_idx = post_indices[-1] if len(post_indices) >= 2 else None

    pre_map = _extract_frame_entity_states(frames_out[pre_idx], clip_id=clip_id, clip_meta=clip_meta, include_locked=False)
    post_map = _extract_frame_entity_states(frames_out[post_idx], clip_id=clip_id, clip_meta=clip_meta, include_locked=False)
    pre_outer_map = (
        _extract_frame_entity_states(frames_out[pre_outer_idx], clip_id=clip_id, clip_meta=clip_meta, include_locked=False)
        if pre_outer_idx is not None
        else None
    )
    post_outer_map = (
        _extract_frame_entity_states(frames_out[post_outer_idx], clip_id=clip_id, clip_meta=clip_meta, include_locked=False)
        if post_outer_idx is not None
        else None
    )

    exiting: list[dict[str, Any]] = []
    entering: list[dict[str, Any]] = []
    persisting: list[dict[str, Any]] = []
    seam_jump = False

    dt_seam = max(0.01, float(frames_out[post_idx]["time"]) - float(frames_out[pre_idx]["time"]))
    all_ids = list(dict.fromkeys([*pre_map.keys(), *post_map.keys()]))

    for cid in all_ids:
        a = pre_map.get(cid)
        b = post_map.get(cid)
        a_vis = bool(a and a["active"] and a["opacity"] > 0.02)
        b_vis = bool(b and b["active"] and b["opacity"] > 0.02)

        if a_vis and not b_vis:
            assert a is not None
            pre_op = round(float(a["opacity"]), 3)
            entry: dict[str, Any] = {"id": cid, "preOpacity": pre_op}
            if pre_op >= 0.75:
                entry["abruptVanish"] = True
            exiting.append(entry)
        elif b_vis and not a_vis:
            assert b is not None
            post_op = round(float(b["opacity"]), 3)
            entry = {"id": cid, "postOpacity": post_op}
            if post_op >= 0.75:
                entry["abruptAppear"] = True
            entering.append(entry)
        elif a_vis and b_vis:
            assert a is not None and b is not None
            jump_px = round(math.hypot(float(b["cx"]) - float(a["cx"]), float(b["cy"]) - float(a["cy"])), 1)
            size_jump_px = round(max(abs(float(b["w"]) - float(a["w"])), abs(float(b["h"]) - float(a["h"]))), 1)
            op_jump = round(abs(float(b["opacity"]) - float(a["opacity"])), 3)

            v_seam = jump_px / dt_seam
            v_outer_candidates: list[float] = []
            if pre_outer_map is not None and pre_outer_idx is not None and cid in pre_outer_map and pre_outer_map[cid]["active"]:
                po = pre_outer_map[cid]
                dt_pre = max(0.01, float(frames_out[pre_idx]["time"]) - float(frames_out[pre_outer_idx]["time"]))
                v_outer_candidates.append(math.hypot(float(a["cx"]) - float(po["cx"]), float(a["cy"]) - float(po["cy"])) / dt_pre)
            if post_outer_map is not None and post_outer_idx is not None and cid in post_outer_map and post_outer_map[cid]["active"]:
                po2 = post_outer_map[cid]
                dt_post = max(0.01, float(frames_out[post_outer_idx]["time"]) - float(frames_out[post_idx]["time"]))
                v_outer_candidates.append(math.hypot(float(po2["cx"]) - float(b["cx"]), float(po2["cy"]) - float(b["cy"])) / dt_post)

            if v_outer_candidates:
                v_outer = max(v_outer_candidates)
                pos_discontinuous = jump_px > 48.0 and v_seam > max(2.2 * v_outer, 120.0)
            else:
                pos_discontinuous = jump_px > 48.0
            op_discontinuous = op_jump > 0.5
            jumped = pos_discontinuous or op_discontinuous
            if jumped:
                seam_jump = True

            p_entry: dict[str, Any] = {
                "id": cid,
                "seamJumpPx": jump_px,
                "sizeJumpPx": size_jump_px,
                "opacityJump": op_jump,
            }
            if jumped:
                p_entry["jumped"] = True
            persisting.append(p_entry)

    def _max_fg_opacity(st_map: dict[str, dict[str, Any]] | None) -> float:
        if not st_map:
            return 0.0
        return max((float(v["opacity"]) for v in st_map.values() if v.get("active")), default=0.0)

    blank_flash = False
    if len(frames_out) >= 3:
        first_op = _max_fg_opacity(
            _extract_frame_entity_states(frames_out[0], clip_id=clip_id, clip_meta=clip_meta, include_locked=False)
        )
        last_op = _max_fg_opacity(
            _extract_frame_entity_states(frames_out[-1], clip_id=clip_id, clip_meta=clip_meta, include_locked=False)
        )
        if first_op >= 0.25 and last_op >= 0.25:
            for mid_idx in range(1, len(frames_out) - 1):
                mid_op = _max_fg_opacity(
                    _extract_frame_entity_states(frames_out[mid_idx], clip_id=clip_id, clip_meta=clip_meta, include_locked=False)
                )
                if mid_op < 0.08:
                    blank_flash = True
                    break

    double_exposure: list[dict[str, Any]] = []
    seen_de_pairs: set[tuple[str, str]] = set()
    for check_idx in dict.fromkeys([pre_idx, post_idx]):
        st_map = _extract_frame_entity_states(frames_out[check_idx], clip_id=clip_id, clip_meta=clip_meta, include_locked=False)
        active_texts = [
            (cid, obs)
            for cid, obs in st_map.items()
            if obs.get("active")
            and float(obs.get("opacity", 0.0)) > 0.25
            and (clip_meta.get(cid) or {}).get("track") == "text"
        ]
        for i in range(len(active_texts)):
            id_a, obs_a = active_texts[i]
            ma = clip_meta.get(id_a) or {}
            for j in range(i + 1, len(active_texts)):
                id_b, obs_b = active_texts[j]
                mb = clip_meta.get(id_b) or {}
                sa, ea = float(ma.get("start", 0.0)), float(ma.get("end", 0.0))
                sb, eb = float(mb.get("start", 0.0)), float(mb.get("end", 0.0))
                if sa > sb:
                    first_id, first_obs, first_s, first_e = id_b, obs_b, sb, eb
                    second_id, second_obs, second_s, second_e = id_a, obs_a, sa, ea
                else:
                    first_id, first_obs, first_s, first_e = id_a, obs_a, sa, ea
                    second_id, second_obs, second_s, second_e = id_b, obs_b, sb, eb
                if (
                    (second_s - first_s) > 0.35
                    and (first_e - second_s) > 0.01
                    and first_e < second_e - 0.1
                    and abs(first_e - seam_at) <= 0.85
                    and abs(second_s - seam_at) <= 0.85
                ):
                    pair_key = (first_id, second_id)
                    if pair_key not in seen_de_pairs:
                        seen_de_pairs.add(pair_key)
                        double_exposure.append(
                            {
                                "pair": [first_id, second_id],
                                "time": frames_out[check_idx]["time"],
                                "opacities": [
                                    round(float(first_obs["opacity"]), 2),
                                    round(float(second_obs["opacity"]), 2),
                                ],
                            }
                        )

    report: dict[str, Any] = {
        "seamAt": round(float(seam_at), 3),
        "preTime": frames_out[pre_idx]["time"],
        "postTime": frames_out[post_idx]["time"],
        "detectedSeams": detected_seams,
        "exitingClips": exiting[:12],
        "enteringClips": entering[:12],
        "persistingClips": persisting[:12],
        "seamJump": seam_jump,
        "blankFlashDetected": blank_flash,
        "doubleExposureClips": double_exposure[:6],
    }

    if isinstance(pixel_metrics, dict):
        lumas = pixel_metrics.get("meanLumas") or []
        grays = pixel_metrics.get("grays") or []
        if pre_idx < len(lumas) and post_idx < len(lumas) and pre_idx != post_idx:
            report["seamLumaJump"] = round(float(lumas[post_idx]) - float(lumas[pre_idx]), 2)
        if pre_idx < len(grays) and post_idx < len(grays) and pre_idx != post_idx:
            ga, gb = grays[pre_idx], grays[post_idx]
            report["seamPixelDelta"] = round(sum(abs(x - y) for x, y in zip(ga, gb)) / max(1, len(gb)), 2)

    return report


def _compute_legibility_report(
    frame_typos: list[tuple[float, list[dict[str, Any]], list[dict[str, Any]]]],
    *,
    width: int,
    height: int,
) -> dict[str, Any]:
    short_side = min(max(1, int(width)), max(1, int(height)))
    floor_stage_px = round(short_side * 0.026, 1)
    floor_threshold_px = round(short_side * 0.026) - 0.1

    min_stage_px: float | None = None
    min_360_px: float | None = None
    min_short_pct: float | None = None
    below_floor_map: dict[tuple[str, str], dict[str, Any]] = {}
    overflow_keys: set[tuple[str, str]] = set()
    bleed_keys: set[tuple[str, str]] = set()
    overflow_map: dict[tuple[str, str], dict[str, Any]] = {}
    bleed_map: dict[tuple[str, str], dict[str, Any]] = {}
    overlap_counts: dict[tuple[str, str], dict[str, Any]] = {}

    n_frames = len(frame_typos)
    for sample_t, items, overlaps in frame_typos:
        for item in items:
            if not isinstance(item, dict):
                continue
            s_px = _safe_float(item.get("stageFontPx"), None)
            p360 = _safe_float(item.get("fontPxAt360"), None)
            spct = _safe_float(item.get("shortSidePct"), None)
            cid = str(item.get("clipId") or item.get("label") or "")
            txt = str(item.get("text") or "").strip()
            key = (cid, txt[:36])
            if s_px is not None:
                min_stage_px = s_px if min_stage_px is None else min(min_stage_px, s_px)
                if s_px < floor_threshold_px:
                    prev = below_floor_map.get(key)
                    if prev is None or s_px < float(prev["stageFontPx"]):
                        below_floor_map[key] = {
                            "clipId": cid or None,
                            "text": txt[:36],
                            "stageFontPx": round(s_px, 1),
                            "fontPxAt360": round(p360, 2) if p360 is not None else round(s_px * 360.0 / max(1, width), 2),
                            "shortSidePct": round(spct, 2) if spct is not None else round((s_px / short_side) * 100.0, 2),
                        }
            if p360 is not None:
                min_360_px = p360 if min_360_px is None else min(min_360_px, p360)
            if spct is not None:
                min_short_pct = spct if min_short_pct is None else min(min_short_pct, spct)
            if item.get("overflowing"):
                overflow_keys.add(key)
                ov_rec = overflow_map.get(key)
                if ov_rec is None:
                    overflow_map[key] = {
                        "clipId": cid or None,
                        "text": txt[:48],
                        "frames": 1,
                        "times": [sample_t],
                        **{k: item[k] for k in ("selector", "box") if k in item},
                        **({"stageFontPx": round(s_px, 1)} if s_px is not None else {}),
                    }
                else:
                    ov_rec["frames"] += 1
                    if sample_t not in ov_rec["times"]:
                        ov_rec["times"].append(sample_t)
            if item.get("safeZoneBleed"):
                bleed_keys.add(key)
                bl_rec = bleed_map.get(key)
                if bl_rec is None:
                    bleed_map[key] = {
                        "clipId": cid or None,
                        "text": txt[:48],
                        "frames": 1,
                        "times": [sample_t],
                        **{k: item[k] for k in ("selector", "box") if k in item},
                        **({"stageFontPx": round(s_px, 1)} if s_px is not None else {}),
                    }
                else:
                    bl_rec["frames"] += 1
                    if sample_t not in bl_rec["times"]:
                        bl_rec["times"].append(sample_t)

        seen_this_frame: set[tuple[str, str]] = set()
        for ov in overlaps:
            if not isinstance(ov, dict):
                continue
            ak = str(ov.get("aKey") or ov.get("aClipId") or "")
            bk = str(ov.get("bKey") or ov.get("bClipId") or "")
            if not ak or not bk:
                continue
            pk = (ak, bk) if ak <= bk else (bk, ak)
            if pk in seen_this_frame:
                continue
            seen_this_frame.add(pk)
            rec = overlap_counts.get(pk)
            ratio = _safe_float(ov.get("overlapRatio"), 0.0) or 0.0
            a_lbl = str(ov.get("aClipId") or ak)
            b_lbl = str(ov.get("bClipId") or bk)
            pair_lbls = [a_lbl, b_lbl] if a_lbl <= b_lbl else [b_lbl, a_lbl]
            if rec is None:
                overlap_counts[pk] = {
                    "pair": pair_lbls,
                    "frames": 1,
                    "maxOverlapRatio": round(ratio, 2),
                    "times": [sample_t],
                }
            else:
                rec["frames"] += 1
                rec["maxOverlapRatio"] = max(rec["maxOverlapRatio"], round(ratio, 2))
                rec["times"].append(sample_t)

    below_sorted = sorted(below_floor_map.values(), key=lambda x: float(x["stageFontPx"]))
    overflow_sorted = sorted(
        overflow_map.values(),
        key=lambda x: (-int(x["frames"]), float(x["times"][0]) if x["times"] else 0.0, str(x.get("clipId") or "")),
    )
    bleed_sorted = sorted(
        bleed_map.values(),
        key=lambda x: (-int(x["frames"]), float(x["times"][0]) if x["times"] else 0.0, str(x.get("clipId") or "")),
    )

    held_overlaps: list[dict[str, Any]] = []
    transient_overlaps: list[dict[str, Any]] = []
    for rec in sorted(overlap_counts.values(), key=lambda r: (-int(r["frames"]), -float(r["maxOverlapRatio"]))):
        if n_frames >= 2 and int(rec["frames"]) < 2:
            transient_overlaps.append(rec)
        else:
            held_overlaps.append(rec)

    out: dict[str, Any] = {
        "referencePhoneWidth": 360,
        "floorStageFontPx": floor_stage_px,
        "minStageFontPx": round(min_stage_px, 1) if min_stage_px is not None else None,
        "minEffectiveFontPxAt360": round(min_360_px, 2) if min_360_px is not None else None,
        "minShortSidePct": round(min_short_pct, 2) if min_short_pct is not None else None,
        "belowFloorCount": len(below_sorted),
        "belowFloorTexts": below_sorted[:5],
        "textOverflowCount": len(overflow_keys),
        "overflowingClips": overflow_sorted[:8],
        "safeZoneBleedCount": len(bleed_keys),
        "safeZoneBleedClips": bleed_sorted[:8],
        "textOverlapPairs": held_overlaps[:4],
    }
    if transient_overlaps:
        out["transientOverlaps"] = transient_overlaps[:4]
    return out


def inspect_web_motion_frames(
    *,
    web: dict[str, Any],
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    duration: float = 6.0,
    clip_id: str | None = None,
    targets: list[str] | None = None,
    times: list[float] | None = None,
    frame_indices: list[int] | None = None,
    include_image: bool = False,
    mode: str | None = None,
    time_range: list[float] | tuple[float, float] | None = None,
    count: int | None = None,
    seam_at: float | None = None,
    mobile_preview: bool = False,
    chrome_session: MotionInspectSession | None = None,
    media_bindings: list[dict[str, Any]] | None = None,
    base_url: str | None = None,
    extra_headers: dict[str, str] | None = None,
    deadline_seconds: float = 15.0,
    project_id: str | None = None,
    assets_service: Any | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    try:
        _validate_render_web_doc(web)
    except ProjectError as exc:
        return {
            "ok": False,
            "errorCode": exc.code or "invalid_input",
            "error": _MOTION_RENDER_ERROR_MESSAGES.get(exc.code or "invalid_input", "请求参数无效，请检查字段后重试。"),
        }
    safe_w = max(128, min(3840, int(width)))
    safe_h = max(128, min(2160, int(height)))
    safe_fps = max(1, min(60, int(fps)))
    safe_dur = max(0.5, min(300.0, float(duration)))
    clean_clip_id = str(clip_id or "").strip() or None
    clean_targets = [str(s).strip() for s in (targets or []) if str(s).strip()][:8]
    raw_visual = [m for m in (media_bindings or []) if isinstance(m, dict) and m.get("kind") in {"image", "video"}]
    inspect_stage_dir: Path | None = None
    if not base_url and raw_visual and project_id and assets_service is not None:
        inspect_stage_dir = Path(tempfile.mkdtemp(prefix="od-web-inspect-media-"))
    bindings = resolve_motion_media_bindings(
        raw_visual,
        project_id=project_id,
        base_url=base_url,
        assets_service=assets_service,
        local_stage_dir=inspect_stage_dir,
    )
    input_hash = _compute_inspect_input_hash(
        web=web,
        width=safe_w,
        height=safe_h,
        fps=safe_fps,
        duration=safe_dur,
        media_bindings=bindings,
    )

    clean_mode: str | None = None
    if mode is not None:
        clean_mode = str(mode).strip().lower()
        if clean_mode not in VALID_INSPECT_MODES:
            return {
                "ok": False,
                "errorCode": "invalid_input",
                "error": f"无效的检查模式 '{mode}'，仅支持 overview、range、seam 或 mobile。",
                "inputHash": input_hash,
            }

    clean_range: tuple[float, float] | None = None
    if time_range is not None:
        if not isinstance(time_range, (list, tuple)) or len(time_range) != 2:
            return {
                "ok": False,
                "errorCode": "invalid_input",
                "error": "`range` 必须为包含起止秒数的二元数组 [startSec, endSec]。",
                "inputHash": input_hash,
            }
        r0 = _safe_float(time_range[0], None) if not isinstance(time_range[0], bool) else None
        r1 = _safe_float(time_range[1], None) if not isinstance(time_range[1], bool) else None
        min_span = 1.0 / safe_fps
        if r0 is None or r1 is None or r0 < 0.0 or r1 > safe_dur + 1e-3 or r0 >= r1:
            return {
                "ok": False,
                "errorCode": "invalid_input",
                "error": f"无效的 `range` [{time_range[0]}, {time_range[1]}]：需满足 0 <= start < end <= {safe_dur:.2f}s。",
                "inputHash": input_hash,
            }
        if (r1 - r0) < min_span - 1e-6:
            return {
                "ok": False,
                "errorCode": "invalid_input",
                "error": f"无效的 `range` 跨度（{r1 - r0:.4f}s）：至少需覆盖 1 帧（{min_span:.4f}s）。",
                "inputHash": input_hash,
            }
        clean_range = (max(0.0, r0), min(safe_dur, r1))

    clean_seam_at: float | None = None
    if seam_at is not None:
        sv = _safe_float(seam_at, None) if not isinstance(seam_at, bool) else None
        if sv is None or sv < 0.0 or sv > safe_dur + 1e-3:
            return {
                "ok": False,
                "errorCode": "invalid_input",
                "error": f"无效的 `seamAt`（{seam_at}）：需在 [0, {safe_dur:.2f}s] 范围内。",
                "inputHash": input_hash,
            }
        clean_seam_at = max(0.0, min(safe_dur, sv))

    clean_count: int | None = None
    if count is not None:
        if not isinstance(count, int) or isinstance(count, bool) or count < 2 or count > MAX_INSPECT_FRAMES:
            return {
                "ok": False,
                "errorCode": "invalid_input",
                "error": f"无效的 `count`（{count}）：需为 2 到 {MAX_INSPECT_FRAMES} 之间的整数。",
                "inputHash": input_hash,
            }
        clean_count = count

    if clean_mode is not None:
        eff_mode = clean_mode
    elif clean_seam_at is not None:
        eff_mode = "seam"
    elif clean_range is not None:
        eff_mode = "range"
    elif mobile_preview and not times and not frame_indices:
        eff_mode = "mobile"
    else:
        eff_mode = "overview"

    incomplete_media = _detect_incomplete_media(web, bindings, safe_dur)

    try:
        chrome_bin = find_chrome_binary()
    except ProjectError as exc:
        err_code = exc.code or "motion_chrome_not_found"
        return {
            "ok": False,
            "error": _MOTION_RENDER_ERROR_MESSAGES.get(err_code, "动效帧检查失败，请稍后重试。"),
            "code": err_code,
            "errorCode": err_code,
            "inputHash": input_hash,
        }

    request_headers = {"X-OpenDirector-Request": "1", **(extra_headers or {})}
    start_mono = time.monotonic()
    deadline = start_mono + max(3.0, min(30.0, float(deadline_seconds)))
    sem_acquired = False

    oneshot_page_token: str | None = None
    oneshot_tmp_dir: Path | None = None
    oneshot_chrome: _ChromePipeSession | None = None

    def _run_with_chrome(chrome: _ChromePipeSession, *, is_warm_session: bool) -> dict[str, Any]:
        nonlocal deadline
        tl_res = chrome.send(
            "Runtime.evaluate",
            {
                "expression": "window.__OD_MOTION__.getTimelineSummary ? window.__OD_MOTION__.getTimelineSummary() : null",
                "returnByValue": True,
                "timeout": 5000,
            },
            chrome.session_id,
        )
        timeline_summary = tl_res.get("result", {}).get("value")
        if not isinstance(timeline_summary, dict):
            timeline_summary = None

        clip_interval: dict[str, Any] | None = None
        if clean_clip_id:
            iv_res = chrome.send(
                "Runtime.evaluate",
                {
                    "expression": f"window.__OD_MOTION__.getClipInterval({json.dumps(clean_clip_id)})",
                    "returnByValue": True,
                    "timeout": 5000,
                },
                chrome.session_id,
            )
            iv_val = iv_res.get("result", {}).get("value")
            if isinstance(iv_val, dict):
                clip_interval = iv_val

        detected_seams = _detect_timeline_seams(timeline_summary, safe_dur)
        resolved_seam_at: float | None = clean_seam_at
        if eff_mode == "seam" and resolved_seam_at is None:
            resolved_seam_at = detected_seams[0] if detected_seams else round(safe_dur * 0.5, 3)

        sample_times: list[float] = []
        if frame_indices:
            for f in frame_indices[:MAX_INSPECT_FRAMES]:
                if isinstance(f, (int, float)) and not isinstance(f, bool):
                    t_sec = max(0.0, min(safe_dur, int(f) / safe_fps))
                    sample_times.append(round(t_sec, 3))
        elif times:
            for t in times[:MAX_INSPECT_FRAMES]:
                if isinstance(t, (int, float)) and not isinstance(t, bool):
                    sample_times.append(round(max(0.0, min(safe_dur, float(t))), 3))
        elif eff_mode == "seam" or resolved_seam_at is not None:
            seam_t = resolved_seam_at if resolved_seam_at is not None else round(safe_dur * 0.5, 3)
            resolved_seam_at = seam_t
            seam_n = clean_count if clean_count is not None else 4
            dt1 = max(0.01, 1.0 / safe_fps)
            if seam_n <= 2:
                offsets = [-0.05, 0.05]
            elif seam_n == 3:
                offsets = [-0.15, 0.0, 0.15]
            elif seam_n == 4:
                offsets = [-0.20, -0.05, 0.05, 0.20]
            elif seam_n == 5:
                offsets = [-0.20, -0.05, 0.0, 0.05, 0.20]
            elif seam_n == 6:
                offsets = [-0.25, -0.10, -dt1, dt1, 0.10, 0.25]
            else:
                offsets = [-0.30, -0.15, -0.06, -dt1, dt1, 0.06, 0.15, 0.30][:seam_n]
            for off in offsets:
                cand = round(max(0.0, min(safe_dur, seam_t + off)), 3)
                if not sample_times or abs(cand - sample_times[-1]) > 1e-4:
                    sample_times.append(cand)
        elif eff_mode == "range" or clean_range is not None:
            if clean_range is not None:
                r0, r1 = clean_range
            elif clip_interval and clip_interval.get("found"):
                r0, r1 = float(clip_interval["start"]), float(clip_interval["end"])
            else:
                r0, r1 = 0.0, safe_dur
            n_req = min(MAX_INSPECT_FRAMES, clean_count if clean_count is not None else 6)
            for idx_s in range(n_req):
                frac = idx_s / max(1, n_req - 1)
                cand = round(max(0.0, min(safe_dur, r0 + (r1 - r0) * frac)), 3)
                if not sample_times or abs(cand - sample_times[-1]) > 1e-4:
                    sample_times.append(cand)
        elif eff_mode == "mobile":
            n_mob = min(4, clean_count if clean_count is not None else 3)
            ratios = {
                2: (0.25, 0.75),
                3: (0.20, 0.55, 0.85),
                4: (0.15, 0.40, 0.65, 0.88),
            }.get(n_mob, (0.20, 0.55, 0.85))
            if clip_interval and clip_interval.get("found"):
                s0, e0 = float(clip_interval["start"]), float(clip_interval["end"])
                span = max(0.1, e0 - s0)
                sample_times = [round(min(safe_dur, s0 + span * r), 3) for r in ratios]
            else:
                sample_times = [round(safe_dur * r, 3) for r in ratios]
        else:
            if clean_count is not None and clean_count != 3:
                ratios_ov = [0.15 + 0.70 * (i / max(1, clean_count - 1)) for i in range(clean_count)]
            else:
                ratios_ov = [0.25, 0.55, 0.85]
            if clip_interval and clip_interval.get("found"):
                s0 = float(clip_interval["start"])
                e0 = float(clip_interval["end"])
                span = max(0.1, e0 - s0)
                sample_times = [round(min(safe_dur, s0 + span * r), 3) for r in ratios_ov]
            else:
                sample_times = [round(safe_dur * r, 3) for r in ratios_ov]
        if not sample_times:
            sample_times = [0.0]

        if len(sample_times) > 4:
            deadline = max(deadline, start_mono + min(30.0, max(float(deadline_seconds), 18.0)))

        should_measure_typo = (eff_mode in {"overview", "mobile"}) or bool(mobile_preview)
        max_dim = max(1.0, float(max(safe_w, safe_h)))
        use_clip_crop = bool(clean_clip_id) and eff_mode != "mobile"
        capture_scale = min(1.0, (1280.0 if use_clip_crop else 960.0) / max_dim)

        frames_out: list[dict[str, Any]] = []
        frame_typos: list[tuple[float, list[dict[str, Any]], list[dict[str, Any]]]] = []
        all_runtime_errors: list[str] = []
        all_media_warnings: list[str] = []
        captured_tiles: list[tuple[str, bytes]] = []
        supports_fast_png = True

        for sample_idx, t_sec in enumerate(sample_times):
            if cancel_event is not None and cancel_event.is_set():
                return {
                    "ok": False,
                    "errorCode": "motion_inspect_cancelled",
                    "error": "Frame inspection cancelled.",
                    "inputHash": input_hash,
                }
            if time.monotonic() >= deadline:
                return {
                    "ok": False,
                    "errorCode": "motion_inspect_timeout",
                    "error": "Frame inspection exceeded deadline before completing all samples.",
                    "inputHash": input_hash,
                    "partialFrames": frames_out,
                }
            frame_opts = {
                "clipId": clean_clip_id,
                "targets": clean_targets,
                "singleRaf": sample_idx > 0,
                "waitForPaint": include_image,
                "measureTypography": should_measure_typo,
            }
            ev = chrome.send(
                "Runtime.evaluate",
                {
                    "expression": f"window.__OD_MOTION__.inspectFrame({t_sec:.6f}, {json.dumps(frame_opts, ensure_ascii=False)})",
                    "awaitPromise": True,
                    "returnByValue": True,
                    "timeout": 5000,
                },
                chrome.session_id,
            )
            val = ev.get("result", {}).get("value")
            if isinstance(val, dict):
                raw_typo = val.pop("typography", None)
                raw_overlaps = val.pop("textOverlaps", None)
                if should_measure_typo:
                    frame_typos.append(
                        (
                            float(val.get("time", t_sec)),
                            raw_typo if isinstance(raw_typo, list) else [],
                            raw_overlaps if isinstance(raw_overlaps, list) else [],
                        )
                    )
                frames_out.append(val)
                for err in val.get("runtimeErrors") or []:
                    if err not in all_runtime_errors:
                        all_runtime_errors.append(err)
                for warn in val.get("mediaWarnings") or []:
                    if warn not in all_media_warnings:
                        all_media_warnings.append(warn)
                if include_image and time.monotonic() < deadline:
                    shot_params = {
                        "format": "png",
                        "fromSurface": True,
                        "clip": {
                            "x": 0.0,
                            "y": 0.0,
                            "width": float(safe_w),
                            "height": float(safe_h),
                            "scale": capture_scale,
                        },
                    }
                    if supports_fast_png:
                        try:
                            shot = chrome.send(
                                "Page.captureScreenshot",
                                {**shot_params, "optimizeForSpeed": True},
                                chrome.session_id,
                            )
                        except RuntimeError:
                            supports_fast_png = False
                            shot = chrome.send("Page.captureScreenshot", shot_params, chrome.session_id)
                    else:
                        shot = chrome.send("Page.captureScreenshot", shot_params, chrome.session_id)
                    if shot.get("data"):
                        t_disp = float(val.get("time", t_sec))
                        f_disp = int(val.get("frame", round(t_sec * safe_fps)))
                        if eff_mode == "seam" and resolved_seam_at is not None:
                            rel = t_disp - resolved_seam_at
                            sign = "+" if rel >= 0 else ""
                            lbl = f"{sign}{rel:.2f}s (t={t_disp:.2f}s)"
                        else:
                            lbl = f"t={t_disp:.2f}s (f{f_disp})"
                        captured_tiles.append((lbl, base64.b64decode(shot["data"])))

        pixel_metrics = _compute_frame_pixel_metrics(captured_tiles) if len(captured_tiles) >= 2 else None

        crop_box: dict[str, float] | None = None
        filmstrip_data_url: str | None = None
        filmstrip_label: str | None = None
        mobile_filmstrip_data_url: str | None = None
        mobile_filmstrip_label: str | None = None
        mobile_sheet_reused_primary = False

        if include_image and frames_out and captured_tiles:
            if use_clip_crop:
                boxes = [
                    f["clip"]["box"]
                    for f in frames_out
                    if isinstance(f.get("clip"), dict)
                    and isinstance(f["clip"].get("box"), dict)
                    and float(f["clip"]["box"].get("w") or 0) >= 8
                    and float(f["clip"]["box"].get("h") or 0) >= 8
                ]
            else:
                boxes = []
            if boxes:
                pad = 16.0
                min_x = max(0.0, min(float(b["x"]) for b in boxes) - pad)
                min_y = max(0.0, min(float(b["y"]) for b in boxes) - pad)
                max_x = min(float(safe_w), max(float(b["right"]) for b in boxes) + pad)
                max_y = min(float(safe_h), max(float(b["bottom"]) for b in boxes) + pad)
                cw = max(64.0, max_x - min_x)
                ch = max(64.0, max_y - min_y)
                if min_x + cw > safe_w:
                    min_x = max(0.0, safe_w - cw)
                if min_y + ch > safe_h:
                    min_y = max(0.0, safe_h - ch)
                crop_box = {"x": round(min_x, 1), "y": round(min_y, 1), "w": round(cw, 1), "h": round(ch, 1)}
            else:
                crop_box = {"x": 0.0, "y": 0.0, "w": float(safe_w), "h": float(safe_h)}

            seam_index: int | None = None
            seam_bar_label: str | None = None
            if eff_mode == "seam" and resolved_seam_at is not None:
                seam_index = sum(1 for f in frames_out if float(f["time"]) < resolved_seam_at - 1e-6)
                seam_bar_label = f"CUT @ t={resolved_seam_at:.2f}s"

            is_mobile_primary = eff_mode == "mobile"
            ref_crop_w = int(round(crop_box["w"] * capture_scale)) if (crop_box and not is_mobile_primary) else int(round(safe_w * capture_scale))
            ref_crop_h = int(round(crop_box["h"] * capture_scale)) if (crop_box and not is_mobile_primary) else int(round(safe_h * capture_scale))
            cols, rows, _, _ = _plan_filmstrip_grid(
                len(captured_tiles),
                min(safe_w, ref_crop_w) if is_mobile_primary else ref_crop_w,
                ref_crop_h,
                mode=eff_mode,
                mobile_sheet=is_mobile_primary,
            )
            grid_tag = f"{cols}x{rows}"

            filmstrip_data_url = _build_labeled_filmstrip_data_url(
                captured_tiles,
                crop_box=None if is_mobile_primary else crop_box,
                capture_scale=capture_scale,
                mode=eff_mode,
                seam_index=seam_index,
                seam_label=seam_bar_label,
                mobile_sheet=is_mobile_primary,
                stage_width=safe_w,
                stage_height=safe_h,
            )
            if filmstrip_data_url:
                t_list = [f["time"] for f in frames_out]
                if eff_mode == "seam" and resolved_seam_at is not None:
                    half_span = max(abs(t_list[0] - resolved_seam_at), abs(t_list[-1] - resolved_seam_at))
                    filmstrip_label = f"[seam {grid_tag} · ±{half_span:.2f}s around t={resolved_seam_at:.2f}s] {clean_clip_id or 'stage'}"
                elif eff_mode == "range":
                    filmstrip_label = f"[range {grid_tag} · {t_list[0]:.2f}–{t_list[-1]:.2f}s] {clean_clip_id or 'stage'}"
                elif eff_mode == "mobile":
                    filmstrip_label = f"[mobile 360px {grid_tag} · {safe_w}x{safe_h}] times {t_list}"
                else:
                    filmstrip_label = f"[overview {grid_tag}] {clean_clip_id or 'stage'} at times {t_list}"

            if mobile_preview and not is_mobile_primary:
                is_portrait_stage = safe_h > safe_w * 1.15
                primary_already_360 = (
                    eff_mode == "overview"
                    and not use_clip_crop
                    and not is_portrait_stage
                    and len(captured_tiles) <= 3
                )
                if primary_already_360:
                    mobile_sheet_reused_primary = True
                else:
                    if len(captured_tiles) > 3:
                        pick_indices = [0, len(captured_tiles) // 2, len(captured_tiles) - 1]
                        mob_tiles = [captured_tiles[i] for i in pick_indices]
                        mob_times = [frames_out[i]["time"] for i in pick_indices]
                    else:
                        mob_tiles = captured_tiles
                        mob_times = [f["time"] for f in frames_out]
                    mobile_filmstrip_data_url = _build_labeled_filmstrip_data_url(
                        mob_tiles,
                        crop_box=None,
                        capture_scale=capture_scale,
                        mode="mobile",
                        mobile_sheet=True,
                        stage_width=safe_w,
                        stage_height=safe_h,
                    )
                    if mobile_filmstrip_data_url:
                        mobile_filmstrip_label = f"[mobile 360px {len(mob_tiles)}x1 · {safe_w}x{safe_h}] times {mob_times}"

        result: dict[str, Any] = {
            "ok": True,
            "mode": eff_mode,
            "inputHash": input_hash,
            "width": safe_w,
            "height": safe_h,
            "fps": safe_fps,
            "duration": round(safe_dur, 2),
            "frames": frames_out,
        }
        if clean_clip_id:
            result["clipId"] = clean_clip_id
        if clip_interval is not None:
            result["clipInterval"] = clip_interval
        if len(frames_out) >= 2:
            result["motionSummary"] = _compute_motion_summary(
                frames_out,
                clip_id=clean_clip_id,
                timeline_summary=timeline_summary,
                pixel_metrics=pixel_metrics,
            )
        if (eff_mode == "seam" or resolved_seam_at is not None) and frames_out:
            result["seamReport"] = _compute_seam_report(
                frames_out,
                clip_id=clean_clip_id,
                seam_at=resolved_seam_at if resolved_seam_at is not None else frames_out[0]["time"],
                detected_seams=detected_seams,
                timeline_summary=timeline_summary,
                pixel_metrics=pixel_metrics,
            )
        if should_measure_typo and frame_typos:
            result["legibility"] = _compute_legibility_report(frame_typos, width=safe_w, height=safe_h)
        if all_runtime_errors:
            result["runtimeErrors"] = all_runtime_errors
        if all_media_warnings:
            result["mediaWarnings"] = all_media_warnings
        if incomplete_media:
            result["incompleteMedia"] = incomplete_media
        if crop_box is not None:
            result["cropBox"] = crop_box
        if filmstrip_data_url:
            result["filmstripDataUrl"] = filmstrip_data_url
            result["filmstripLabel"] = filmstrip_label or f"Clip {clean_clip_id or 'stage'} at times {[f['time'] for f in frames_out]}"
        if mobile_filmstrip_data_url:
            result["mobileFilmstripDataUrl"] = mobile_filmstrip_data_url
            result["mobileFilmstripLabel"] = mobile_filmstrip_label
        if mobile_sheet_reused_primary:
            result["mobileSheetReusedPrimary"] = True
        return result

    def _navigate_and_wait(chrome: _ChromePipeSession, html: str, *, page_token: str | None, tmp_dir: Path) -> bool:
        chrome.send("Network.enable", {}, chrome.session_id)
        render_page_path = f"/api/creation/motion/render-page/{page_token}" if (base_url and page_token) else None
        extra_roots = [tmp_dir, *([inspect_stage_dir] if inspect_stage_dir is not None else [])]
        chrome.configure_network_policy(
            base_url=base_url if (base_url and page_token) else None,
            headers=request_headers,
            allowed_file_roots=_default_allowed_file_roots(extra_roots),
            allowed_render_page_path=render_page_path,
            allowed_project_id=project_id,
        )
        if base_url and page_token:
            target_url = f"{base_url.rstrip('/')}/api/creation/motion/render-page/{page_token}"
        else:
            html_file = tmp_dir / "index.html"
            html_file.write_text(html, encoding="utf-8")
            target_url = html_file.as_uri()
        chrome.send("Page.navigate", {"url": target_url}, chrome.session_id)

        motion_ready = False
        while time.monotonic() < deadline:
            if cancel_event is not None and cancel_event.is_set():
                return False
            ready = chrome.send(
                "Runtime.evaluate",
                {"expression": "Boolean(window.__OD_MOTION__ && window.__OD_MOTION__.inspectFrame)", "returnByValue": True},
                chrome.session_id,
            )
            if ready.get("result", {}).get("value") is True:
                motion_ready = True
                break
            chrome.pump_events(0.05)
        if not motion_ready:
            return False

        chrome.send(
            "Runtime.evaluate",
            {
                "expression": "document.fonts ? document.fonts.ready.then(() => true).catch(() => true) : true",
                "awaitPromise": True,
                "returnByValue": True,
            },
            chrome.session_id,
        )
        return True

    try:
        while not sem_acquired:
            if cancel_event is not None and cancel_event.is_set():
                return {
                    "ok": False,
                    "errorCode": "motion_inspect_cancelled",
                    "error": "动效帧检查已取消。",
                    "inputHash": input_hash,
                }
            if time.monotonic() >= deadline:
                return {
                    "ok": False,
                    "errorCode": "motion_inspect_timeout",
                    "error": "动效帧检查超时，请重试。",
                    "inputHash": input_hash,
                }
            sem_acquired = _CHROME_CONCURRENCY_SEMAPHORE.acquire(timeout=0.1)

        if chrome_session is not None:
            with chrome_session._lock:
                if chrome_session._closed:
                    chrome_session._closed = False
                chrome = chrome_session._chrome
                reused_chrome = False
                if chrome is not None:
                    alive = (
                        chrome.proc is not None
                        and chrome.proc.poll() is None
                        and chrome._ws is not None
                        and chrome.session_id is not None
                    )
                    if alive:
                        chrome.cancel_event = cancel_event
                        try:
                            probe = chrome.send(
                                "Runtime.evaluate",
                                {"expression": "1", "returnByValue": True},
                                chrome.session_id,
                            )
                            if probe.get("result", {}).get("value") == 1:
                                reused_chrome = True
                            else:
                                alive = False
                        except Exception:
                            alive = False
                    if not alive:
                        chrome_session._reset_locked()
                        chrome = None

                if chrome is None:
                    chrome = _ChromePipeSession(chrome_bin, safe_w, safe_h, cancel_event=cancel_event)
                    chrome_session._chrome = chrome
                    chrome_session._viewport = (safe_w, safe_h)
                    chrome_session._loaded_input_hash = None
                    try:
                        chrome.start()
                    except BaseException:
                        chrome_session._reset_locked()
                        raise
                    chrome_session.boot_count += 1
                else:
                    chrome_session.reuse_count += 1
                    if chrome_session._viewport != (safe_w, safe_h):
                        chrome.send(
                            "Emulation.setDeviceMetricsOverride",
                            {"width": safe_w, "height": safe_h, "deviceScaleFactor": 1, "mobile": False},
                            chrome.session_id,
                        )
                        chrome_session._viewport = (safe_w, safe_h)
                        chrome_session._loaded_input_hash = None

                try:
                    same_doc_fast_path = False
                    if reused_chrome and chrome_session._loaded_input_hash == input_hash:
                        chk = chrome.send(
                            "Runtime.evaluate",
                            {"expression": "Boolean(window.__OD_MOTION__ && window.__OD_MOTION__.inspectFrame)", "returnByValue": True},
                            chrome.session_id,
                        )
                        same_doc_fast_path = chk.get("result", {}).get("value") is True

                    if not same_doc_fast_path:
                        html = build_web_motion_render_html(
                            web=web,
                            duration=safe_dur,
                            fps=safe_fps,
                            media_bindings=bindings,
                            base_url=base_url,
                        )
                        if chrome_session._page_token:
                            motion_web_render_manager.remove_page(chrome_session._page_token)
                            chrome_session._page_token = None
                        if chrome_session._tmp_dir is not None:
                            shutil.rmtree(chrome_session._tmp_dir, ignore_errors=True)
                            chrome_session._tmp_dir = None
                        new_token = (
                            motion_web_render_manager.register_page(
                                html,
                                build_web_motion_csp_policy(base_url, include_sandbox=True),
                            )
                            if base_url
                            else None
                        )
                        new_tmp = Path(tempfile.mkdtemp(prefix="od-web-inspect-"))
                        chrome_session._page_token = new_token
                        chrome_session._tmp_dir = new_tmp
                        ready_ok = _navigate_and_wait(chrome, html, page_token=new_token, tmp_dir=new_tmp)
                        if not ready_ok:
                            chrome_session._reset_locked()
                            if cancel_event is not None and cancel_event.is_set():
                                return {
                                    "ok": False,
                                    "errorCode": "motion_inspect_cancelled",
                                    "error": "动效帧检查已取消。",
                                    "inputHash": input_hash,
                                }
                            return {
                                "ok": False,
                                "errorCode": "motion_inspect_timeout",
                                "error": "动效帧检查超时，请重试。",
                                "inputHash": input_hash,
                            }
                        chrome_session._loaded_input_hash = input_hash
                        chrome_session.nav_count += 1

                    res = _run_with_chrome(chrome, is_warm_session=True)
                    if not res.get("ok"):
                        chrome_session._reset_locked()
                    else:
                        chrome.cancel_event = None
                    return res
                except Exception:
                    chrome_session._reset_locked()
                    raise

        html = build_web_motion_render_html(
            web=web,
            duration=safe_dur,
            fps=safe_fps,
            media_bindings=bindings,
            base_url=base_url,
        )
        oneshot_page_token = (
            motion_web_render_manager.register_page(
                html,
                build_web_motion_csp_policy(base_url, include_sandbox=True),
            )
            if base_url
            else None
        )
        oneshot_tmp_dir = Path(tempfile.mkdtemp(prefix="od-web-inspect-"))
        oneshot_chrome = _ChromePipeSession(chrome_bin, safe_w, safe_h, cancel_event=cancel_event)
        oneshot_chrome.start()
        ready_ok = _navigate_and_wait(oneshot_chrome, html, page_token=oneshot_page_token, tmp_dir=oneshot_tmp_dir)
        if not ready_ok:
            if cancel_event is not None and cancel_event.is_set():
                return {
                    "ok": False,
                    "errorCode": "motion_inspect_cancelled",
                    "error": "动效帧检查已取消。",
                    "inputHash": input_hash,
                }
            return {
                "ok": False,
                "errorCode": "motion_inspect_timeout",
                "error": "动效帧检查超时，请重试。",
                "inputHash": input_hash,
            }
        return _run_with_chrome(oneshot_chrome, is_warm_session=False)
    except ProjectError as exc:
        err_code = exc.code or "motion_inspect_failed"
        return {
            "ok": False,
            "errorCode": err_code,
            "error": _MOTION_RENDER_ERROR_MESSAGES.get(err_code, "动效帧检查失败，请稍后重试。"),
            "inputHash": input_hash,
        }
    except Exception:
        logger.exception("motion_web_render.inspect_frames_failed")
        return {
            "ok": False,
            "errorCode": "motion_inspect_failed",
            "error": "动效帧检查失败，请稍后重试。",
            "inputHash": input_hash,
        }
    finally:
        if oneshot_page_token:
            motion_web_render_manager.remove_page(oneshot_page_token)
        if oneshot_chrome is not None:
            oneshot_chrome.close()
        if sem_acquired:
            _CHROME_CONCURRENCY_SEMAPHORE.release()
        if oneshot_tmp_dir is not None:
            shutil.rmtree(oneshot_tmp_dir, ignore_errors=True)
        if inspect_stage_dir is not None:
            shutil.rmtree(inspect_stage_dir, ignore_errors=True)


async def render_web_motion_mp4_sync(
    *,
    web: dict[str, Any],
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    duration: float = 6.0,
    media_bindings: list[dict[str, Any]] | None = None,
    audio_sources: list[dict[str, Any]] | None = None,
    audio_volume: float = 1.0,
    video_audio_volume: float = 1.0,
    base_url: str | None = None,
    project_id: str | None = None,
    assets_service: Any | None = None,
) -> bytes:
    started = motion_web_render_manager.start_job(
        web=web,
        width=width,
        height=height,
        fps=fps,
        duration=duration,
        media_bindings=media_bindings or [],
        audio_sources=audio_sources or [],
        audio_volume=audio_volume,
        video_audio_volume=video_audio_volume,
        base_url=base_url,
        project_id=project_id,
        assets_service=assets_service,
    )
    job_id = started["jobId"]
    while True:
        st = motion_web_render_manager.get_status(job_id)
        if st["status"] == "done":
            return motion_web_render_manager.read_video_bytes(job_id)
        if st["status"] in {"failed", "cancelled"}:
            err_code = str(
                st.get("errorCode")
                or ("motion_render_cancelled" if st["status"] == "cancelled" else "motion_render_failed")
            )
            raise ProjectError(st.get("error") or "Web 动效导出失败。", status=500, code=err_code)
        await asyncio.sleep(0.15)


def stream_web_motion_frames(
    *,
    web: dict[str, Any],
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    duration: float = 6.0,
    times: list[float] | tuple[float, ...] | None = None,
    transparent: bool | None = None,
    media_bindings: list[dict[str, Any]] | None = None,
    base_url: str | None = None,
    extra_headers: dict[str, str] | None = None,
    project_id: str | None = None,
    assets_service: Any | None = None,
    locale: str = "zh-CN",
    cancel_event: threading.Event | None = None,
    provider: MotionFrameProvider | None = None,
) -> Iterator[MotionRenderedFrame]:
    validated = _validate_render_web_doc(web)
    safe_w = max(128, min(3840, int(width)))
    safe_h = max(128, min(2160, int(height)))
    safe_fps = max(1, min(60, int(fps)))
    safe_dur = max(0.5, min(300.0, float(duration)))
    effective_transparent = (
        bool(validated.get("transparentBackground", False))
        if transparent is None
        else bool(transparent)
    )
    if times is not None:
        sampled_times = tuple(max(0.0, min(safe_dur, float(t))) for t in times)
    else:
        total_frames = max(1, int(round(safe_dur * safe_fps)))
        sampled_times = tuple(min(safe_dur, idx / safe_fps) for idx in range(total_frames))

    effective_base_url = (
        base_url.rstrip("/")
        if (base_url and _loopback_origin(base_url) is not None)
        else None
    )
    active_provider = provider if provider is not None else gateway().motion_frames()
    stage_dir: Path | None = None
    page_token: str | None = None
    try:
        if not effective_base_url and media_bindings:
            stage_dir = Path(tempfile.mkdtemp(prefix="od-motion-frame-assets-"))
        resolved_bindings = resolve_motion_media_bindings(
            media_bindings or [],
            project_id=project_id,
            base_url=effective_base_url,
            assets_service=assets_service,
            local_stage_dir=stage_dir,
        )
        missing_media = validate_required_render_media(
            web=validated,
            resolved_bindings=resolved_bindings,
            duration=safe_dur,
        )
        if missing_media:
            raise ProjectError(
                _MOTION_RENDER_ERROR_MESSAGES["motion_media_missing"],
                status=422,
                code="motion_media_missing",
            )
        html = build_web_motion_render_html(
            web=validated,
            duration=safe_dur,
            fps=safe_fps,
            media_bindings=resolved_bindings,
            base_url=effective_base_url,
            locale=locale,
            transparent=effective_transparent,
        )
        extra_dirs = [stage_dir] if stage_dir is not None else None
        allowed_roots = _default_allowed_file_roots(extra_dirs)
        page_url: str | None = None
        allowed_render_page_path: str | None = None
        if effective_base_url is not None:
            page_token = motion_web_render_manager.register_page(
                html,
                build_web_motion_csp_policy(effective_base_url, include_sandbox=True),
            )
            allowed_render_page_path = f"/api/creation/motion/render-page/{page_token}"
            page_url = f"{effective_base_url}{allowed_render_page_path}"

        scoped_headers: dict[str, str] | None = None
        if effective_base_url is not None:
            scoped_headers = {"X-OpenDirector-Request": "1"}
            if extra_headers:
                scoped_headers.update(extra_headers)

        request = MotionFrameRequest(
            html=html,
            width=safe_w,
            height=safe_h,
            times=sampled_times,
            transparent=effective_transparent,
            base_url=effective_base_url,
            extra_headers=scoped_headers,
            allowed_file_roots=allowed_roots,
            allowed_render_page_path=allowed_render_page_path,
            allowed_project_id=project_id,
            page_url=page_url,
        )
        yield from active_provider.render_frames(request, cancel_event=cancel_event)
    finally:
        if page_token is not None:
            motion_web_render_manager.remove_page(page_token)
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)
