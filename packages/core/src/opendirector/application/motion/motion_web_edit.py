from __future__ import annotations

import copy
from html.parser import HTMLParser
import os
import re
import shutil
import string
import subprocess
from typing import Any

from opendirector.application.motion.motion_generation import _normalize_hex_color
from opendirector.application.motion.motion_skills import read_motion_skill
from opendirector.application.motion.motion_web_render import _strip_outer_stage_wrapper
from opendirector.installation import SOURCE_ROOT

VALID_WEB_ENTER = frozenset({
    "none", "fade", "slide-up", "slide-down", "slide-left", "slide-right",
    "scale", "pop", "typewriter", "wipe-up", "wipe-left", "blur-in", "word-pop", "flip-3d", "zoom-in",
})
VALID_WEB_EXIT = frozenset({
    "none", "fade", "slide-up", "slide-down", "slide-left", "slide-right", "scale", "wipe", "blur-out",
})
VALID_WEB_LOOP = frozenset({"none", "float", "pulse", "breathe", "sway", "shimmer"})

_DANGEROUS_BLOCK_TAGS = frozenset({"script", "iframe", "object", "embed"})
_DANGEROUS_VOID_TAGS = frozenset({"meta", "link"})
_DANGEROUS_ALL_TAGS = _DANGEROUS_BLOCK_TAGS | _DANGEROUS_VOID_TAGS
_ASCII_LOWER_TRANS = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
_JS_URL_RE = re.compile(r"javascript\s*:", re.I)
_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_-]")


class MotionEditInputRejection(dict[str, Any]):
    pass


def _is_ascii_lower_alpha(ch: str) -> bool:
    return "a" <= ch <= "z"


def _strip_inline_event_attrs(html: str) -> str:
    if not html:
        return html
    lower = html.translate(_ASCII_LOWER_TRANS)
    out: list[str] = []
    pos = 0
    i = 0
    n = len(html)
    unclosed_quotes: set[str] = set()
    while i < n:
        if not html[i].isspace():
            i += 1
            continue
        ws_start = i
        while i < n and html[i].isspace():
            i += 1
        if i + 2 >= n or lower[i : i + 2] != "on" or not _is_ascii_lower_alpha(lower[i + 2]):
            continue
        j = i + 3
        while j < n and _is_ascii_lower_alpha(lower[j]):
            j += 1
        k = j
        while k < n and html[k].isspace():
            k += 1
        if k >= n or html[k] != "=":
            i = j
            continue
        k += 1
        while k < n and html[k].isspace():
            k += 1
        if k >= n:
            i = j
            continue
        attr_end: int | None = None
        if html[k] in ('"', "'"):
            q = html[k]
            if q not in unclosed_quotes:
                end_q = html.find(q, k + 1)
                if end_q != -1:
                    attr_end = end_q + 1
                else:
                    unclosed_quotes.add(q)
        if attr_end is None:
            v_start = k
            while k < n and not html[k].isspace() and html[k] != ">":
                k += 1
            if k == v_start:
                i = j
                continue
            attr_end = k
        out.append(html[pos:ws_start])
        pos = attr_end
        i = attr_end
    out.append(html[pos:])
    return "".join(out)


def _strip_dangerous_html_tags(raw_html: str) -> str:
    text = str(raw_html or "")
    if "<" not in text:
        return text
    lower = text.translate(_ASCII_LOWER_TRANS)
    out: list[str] = []
    pos = 0
    n = len(text)
    unclosed_tags: set[str] = set()
    while pos < n:
        lt = lower.find("<", pos)
        if lt == -1:
            out.append(text[pos:])
            break
        tag_start = lt + 1
        tag_end = tag_start
        while tag_end < n and _is_ascii_lower_alpha(lower[tag_end]):
            tag_end += 1
        tag = lower[tag_start:tag_end]
        boundary_ok = tag_end == n or lower[tag_end] in (" ", "\t", "\r", "\n", ">", "/")
        if tag not in _DANGEROUS_ALL_TAGS or not boundary_ok:
            out.append(text[pos : lt + 1])
            pos = lt + 1
            continue
        gt = text.find(">", tag_end)
        if gt == -1:
            out.append(text[pos:])
            break
        out.append(text[pos:lt])
        if tag in _DANGEROUS_BLOCK_TAGS and tag not in unclosed_tags:
            close_token = f"</{tag}"
            search_from = gt + 1
            close_gt = -1
            while True:
                close_idx = lower.find(close_token, search_from)
                if close_idx == -1:
                    unclosed_tags.add(tag)
                    break
                after = close_idx + len(close_token)
                if after < n and lower[after] not in (" ", "\t", "\r", "\n", ">"):
                    search_from = after
                    continue
                cand_gt = text.find(">", after)
                if cand_gt == -1:
                    unclosed_tags.add(tag)
                    break
                close_gt = cand_gt
                break
            pos = (close_gt + 1) if close_gt != -1 else (gt + 1)
        else:
            pos = gt + 1
    return "".join(out)


def _strip_css_comments(css: str) -> str:
    if "/*" not in css:
        return css
    parts: list[str] = []
    pos = 0
    while True:
        start = css.find("/*", pos)
        if start == -1:
            parts.append(css[pos:])
            break
        parts.append(css[pos:start])
        end = css.find("*/", start + 2)
        if end == -1:
            parts.append(css[start:])
            break
        pos = end + 2
    return "".join(parts)


def _iter_css_rules(cleaned_css: str) -> list[tuple[str, str]]:
    rules: list[tuple[str, str]] = []
    pos = 0
    n = len(cleaned_css)
    open_idx = cleaned_css.find("{", 0)
    close_idx = -1
    while open_idx != -1 and pos < n:
        if close_idx <= open_idx:
            close_idx = cleaned_css.find("}", open_idx + 1)
            if close_idx == -1:
                break
        next_open = cleaned_css.find("{", open_idx + 1)
        if next_open != -1 and next_open < close_idx:
            pos = open_idx + 1
            open_idx = next_open
            continue
        prefix = cleaned_css[pos:open_idx]
        cut = max(prefix.rfind("}"), prefix.rfind("@"))
        selector = prefix[cut + 1 :] if cut != -1 else prefix
        if selector:
            rules.append((selector, cleaned_css[open_idx + 1 : close_idx]))
        pos = close_idx + 1
        open_idx = next_open if next_open == -1 or next_open >= pos else cleaned_css.find("{", pos)
    return rules


def _strip_html_comments(html: str) -> str:
    if "<!--" not in html:
        return html
    parts: list[str] = []
    pos = 0
    while True:
        start = html.find("<!--", pos)
        if start == -1:
            parts.append(html[pos:])
            break
        parts.append(html[pos:start])
        end = html.find("-->", start + 4)
        if end == -1:
            parts.append(html[start:])
            break
        pos = end + 3
    return "".join(parts)


def _strip_html_tags(html: str) -> str:
    if "<" not in html:
        return html
    parts: list[str] = []
    pos = 0
    n = len(html)
    while pos < n:
        start = html.find("<", pos)
        if start == -1:
            parts.append(html[pos:])
            break
        end = html.find(">", start + 1)
        if end == -1:
            parts.append(html[pos:])
            break
        if end == start + 1:
            parts.append(html[pos : end + 1])
            pos = end + 1
            continue
        parts.append(html[pos:start])
        pos = end + 1
    return "".join(parts)


def _strip_js_comments_and_strings(src: str) -> str:
    out: list[str] = []
    i = 0
    n = len(src)
    has_block_end = True
    unclosed_quotes: set[str] = set()
    while i < n:
        ch = src[i]
        if ch == "/" and i + 1 < n:
            nxt = src[i + 1]
            if nxt == "/":
                nl = src.find("\n", i + 2)
                out.append(" ")
                i = n if nl == -1 else nl
                continue
            if nxt == "*" and has_block_end:
                end = src.find("*/", i + 2)
                if end != -1:
                    out.append(" ")
                    i = end + 2
                    continue
                has_block_end = False
        elif ch in ("'", '"', "`") and ch not in unclosed_quotes:
            j = i + 1
            found = False
            while j < n:
                c = src[j]
                if c == "\\":
                    j += 2
                    continue
                if c == ch:
                    out.append(" ")
                    i = j + 1
                    found = True
                    break
                j += 1
            if found:
                continue
            unclosed_quotes.add(ch)
        out.append(ch)
        i += 1
    return "".join(out)


def _default_empty_web_doc() -> dict[str, Any]:
    return {
        "version": 1,
        "baseWidth": 1920,
        "baseHeight": 1080,
        "theme": {
            "background": "#0B1120",
            "backgroundGradientTo": "#131C33",
            "accentColor": "#D6A85A",
            "textColor": "#F2F5FA",
            "surfaceColor": "#151E35",
            "borderColor": "#263352",
        },
        "html": "",
        "css": "",
        "script": "",
        "overrides": {},
    }


def _sanitize_html_fragment(raw_html: str) -> str:
    cleaned = _strip_dangerous_html_tags(str(raw_html or ""))
    cleaned = _strip_inline_event_attrs(cleaned)
    cleaned = _JS_URL_RE.sub("", cleaned)
    cleaned = _strip_outer_stage_wrapper(cleaned)
    return cleaned.strip()[:131072]


def _sanitize_override(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(raw.get("name"), str) and raw["name"].strip():
        out["name"] = raw["name"].strip()[:120]
    if isinstance(raw.get("text"), str):
        out["text"] = raw["text"][:4000]
    for ck in ("color", "bgColor"):
        if isinstance(raw.get(ck), str) and raw[ck].strip():
            norm = _normalize_hex_color(raw[ck], "")
            if norm:
                out[ck] = norm
    for nk, lo, hi, ndig in (
        ("fontSize", 8.0, 320.0, 1),
        ("lineHeight", 0.8, 2.8, 2),
        ("dx", -3840.0, 3840.0, 1),
        ("dy", -2160.0, 2160.0, 1),
        ("width", 24.0, 3840.0, 1),
        ("height", 16.0, 2160.0, 1),
        ("scale", 0.05, 5.0, 3),
        ("rotation", -360.0, 360.0, 1),
        ("opacity", 0.0, 1.0, 3),
        ("start", 0.0, 300.0, 2),
        ("end", 0.05, 300.0, 2),
        ("enterDuration", 0.05, 30.0, 2),
        ("exitDuration", 0.05, 30.0, 2),
        ("mediaStartOffset", 0.0, 3600.0, 2),
        ("sourceOffset", 0.0, 3600.0, 2),
    ):
        v = raw.get(nk)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[nk] = round(max(lo, min(hi, float(v))), ndig)
    for ik, lo, hi in (("fontWeight", 100, 900), ("mediaIndex", 0, 15), ("zIndex", -100, 1000), ("lane", 0, 200)):
        v = raw.get(ik)
        if isinstance(v, int) and not isinstance(v, bool):
            out[ik] = max(lo, min(hi, v))
    if isinstance(raw.get("fontFamily"), str) and raw["fontFamily"].strip():
        ff = raw["fontFamily"].strip()[:120]
        if not any(ch in ff for ch in ('"', "'", ";", "{", "}", "\n", "\r", "\t")):
            out["fontFamily"] = ff
    if raw.get("align") in {"left", "center", "right"}:
        out["align"] = raw["align"]
    if raw.get("enterEffect") in VALID_WEB_ENTER:
        out["enterEffect"] = raw["enterEffect"]
    if raw.get("exitEffect") in VALID_WEB_EXIT:
        out["exitEffect"] = raw["exitEffect"]
    if raw.get("loopEffect") in VALID_WEB_LOOP:
        out["loopEffect"] = raw["loopEffect"]
    if raw.get("fit") in {"cover", "contain"}:
        out["fit"] = raw["fit"]
    for bk in ("hidden", "locked"):
        if isinstance(raw.get(bk), bool):
            out[bk] = raw[bk]
    return out


def sanitize_web_doc(raw: Any, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    base = copy.deepcopy(fallback) if isinstance(fallback, dict) else _default_empty_web_doc()
    if not isinstance(raw, dict):
        return base
    raw_theme = raw.get("theme") if isinstance(raw.get("theme"), dict) else {}
    has_explicit_theme = isinstance(raw.get("theme"), dict) and bool(raw.get("theme"))
    base_theme = base.get("theme") if isinstance(base.get("theme"), dict) else _default_empty_web_doc()["theme"]
    bg = _normalize_hex_color(raw_theme.get("background") or base_theme.get("background"), "#0B1120")
    theme: dict[str, Any] = {
        "background": bg,
        "accentColor": _normalize_hex_color(raw_theme.get("accentColor") or base_theme.get("accentColor"), "#D6A85A"),
        "textColor": _normalize_hex_color(raw_theme.get("textColor") or base_theme.get("textColor"), "#F2F5FA"),
    }
    bg2_raw = raw_theme.get("backgroundGradientTo") if has_explicit_theme else base_theme.get("backgroundGradientTo")
    if isinstance(bg2_raw, str) and bg2_raw.strip():
        bg2 = _normalize_hex_color(bg2_raw, "")
        if bg2 and bg2 != bg:
            theme["backgroundGradientTo"] = bg2
    for opt_c in ("surfaceColor", "borderColor"):
        val = raw_theme.get(opt_c) if has_explicit_theme else base_theme.get(opt_c)
        if isinstance(val, str) and val.strip():
            norm = _normalize_hex_color(val, "")
            if norm:
                theme[opt_c] = norm

    overrides: dict[str, Any] = {}
    if isinstance(raw.get("overrides"), dict):
        for k, v in raw["overrides"].items():
            cid = _SAFE_ID_RE.sub("-", str(k or "").strip())[:80].strip("-")
            if cid and isinstance(v, dict):
                cleaned = _sanitize_override(v)
                if cleaned:
                    overrides[cid] = cleaned

    bw = raw.get("baseWidth", base.get("baseWidth", 1920))
    bh = raw.get("baseHeight", base.get("baseHeight", 1080))
    return {
        "version": 1,
        "baseWidth": int(max(320, min(3840, bw))) if isinstance(bw, (int, float)) else 1920,
        "baseHeight": int(max(240, min(2160, bh))) if isinstance(bh, (int, float)) else 1080,
        "theme": theme,
        "html": _sanitize_html_fragment(raw.get("html", base.get("html", ""))),
        "css": str(raw.get("css", base.get("css", "")) or "")[:131072],
        "script": str(raw.get("script", base.get("script", "")) or "")[:65536],
        "overrides": overrides,
    }


class _ClipInventoryParser(HTMLParser):

    _VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.clips: list[dict[str, Any]] = []
        self._stack: list[dict[str, Any] | None] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        clip_id = attr_map.get("data-clip-id", "").strip()
        tag_l = tag.lower()
        entry: dict[str, Any] | None = None
        if clip_id:
            entry = {
                "id": clip_id,
                "tag": tag_l,
                "attrs": attr_map,
                "textParts": [],
                "hasMedia": tag_l in {"video", "img"} or "data-media-index" in attr_map,
                "hasChildElements": False,
                "hasRichVisual": tag_l in {"svg", "video", "img", "canvas"},
            }
            for active in reversed(self._stack):
                if active is not None:
                    active["hasChildElements"] = True
                    break
            self.clips.append(entry)
        else:
            for active in reversed(self._stack):
                if active is not None:
                    child_classes = (attr_map.get("class") or "").split()
                    if tag_l != "br" and "od-word-token" not in child_classes:
                        active["hasChildElements"] = True
                    if tag_l in {"svg", "video", "img", "canvas"}:
                        active["hasRichVisual"] = True
                    if tag_l in {"video", "img"}:
                        active["hasMedia"] = True
                        if "data-media-index" in attr_map and "data-media-index" not in active["attrs"]:
                            active["attrs"]["data-media-index"] = attr_map["data-media-index"]
                    break
        if tag_l not in self._VOID_TAGS:
            self._stack.append(entry)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in self._VOID_TAGS:
            return
        if self._stack:
            self._stack.pop()

    def handle_data(self, data: str) -> None:
        txt = data.strip()
        if not txt:
            return
        for active in reversed(self._stack):
            if active is not None:
                active["textParts"].append(txt)
                break


_CSS_ZINDEX_DECL_RE = re.compile(r"(?:^|;)\s*z-index\s*:\s*(-?\d+)\b", re.I)


def _extract_css_z_index_for_clip(css: str, attrs: dict[str, str], clip_id: str) -> int | None:
    inline_style = attrs.get("style") or ""
    if inline_style:
        m = _CSS_ZINDEX_DECL_RE.search(inline_style)
        if m:
            try:
                return max(-100, min(1000, int(m.group(1))))
            except ValueError:
                pass

    if not css:
        return None
    elem_id = (attrs.get("id") or "").strip()
    classes = {c for c in (attrs.get("class") or "").split() if c}
    best_z: int | None = None
    best_spec = -1

    cleaned_css = _strip_css_comments(css)
    for selector_text, decls in _iter_css_rules(cleaned_css):
        zm = _CSS_ZINDEX_DECL_RE.search(decls)
        if not zm:
            continue
        try:
            z_val = max(-100, min(1000, int(zm.group(1))))
        except ValueError:
            continue
        selectors = [s.strip() for s in selector_text.split(",") if s.strip()]
        for sel in selectors:
            tail = re.split(r"[\s>+~]+", sel)[-1]
            tail = re.sub(r"::?[a-zA-Z0-9_-]+(?:\([^()]*\))?", "", tail)
            if not tail:
                continue
            matched = False
            spec = 0
            if f'data-clip-id="{clip_id}"' in tail or f"data-clip-id='{clip_id}'" in tail:
                matched = True
                spec = 30
            elif elem_id and re.search(rf"#{re.escape(elem_id)}(?![a-zA-Z0-9_-])", tail):
                matched = True
                spec = 25
            else:
                sel_classes = re.findall(r"\.([a-zA-Z_-][a-zA-Z0-9_-]*)", tail)
                if sel_classes and all(c in classes for c in sel_classes):
                    matched = True
                    spec = 10 + len(sel_classes)
            if matched and spec >= best_spec:
                best_spec = spec
                best_z = z_val
    return best_z


def _parse_web_clips_summary(web: dict[str, Any], duration: float) -> list[dict[str, Any]]:
    parser = _ClipInventoryParser()
    try:
        parser.feed(str(web.get("html") or ""))
    except Exception:
        pass
    css = str(web.get("css") or "")
    overrides = web.get("overrides") if isinstance(web.get("overrides"), dict) else {}
    out: list[dict[str, Any]] = []
    for idx, raw in enumerate(parser.clips):
        cid = raw["id"]
        attrs = raw["attrs"]
        ov = overrides.get(cid) if isinstance(overrides.get(cid), dict) else {}
        track = attrs.get("data-track") or ("video" if raw["hasMedia"] else ("text" if raw["tag"] in {"h1", "h2", "h3", "h4", "p", "span"} else "motion"))
        text_preview = ov.get("text") if isinstance(ov.get("text"), str) else " ".join(raw["textParts"])[:180]
        try:
            start = float(ov["start"]) if "start" in ov else float(attrs.get("data-start") or 0)
        except ValueError:
            start = 0.0
        try:
            end = float(ov["end"]) if "end" in ov else (float(attrs["data-end"]) if attrs.get("data-end") else duration)
        except ValueError:
            end = duration
        is_simple_text = not raw["hasChildElements"] and not raw["hasRichVisual"] and not raw["hasMedia"]
        base_locked = attrs.get("data-locked", "").strip().lower() == "true"
        locked = bool(ov["locked"]) if "locked" in ov else base_locked
        base_hidden = attrs.get("data-hidden", "").strip().lower() == "true"
        hidden = bool(ov["hidden"]) if "hidden" in ov else base_hidden
        css_z = _extract_css_z_index_for_clip(css, attrs, cid)
        effective_z = ov["zIndex"] if "zIndex" in ov else (css_z if css_z is not None else idx + 1)
        out.append({
            "zIndex": effective_z,
            "id": cid,
            "name": ov.get("name") or attrs.get("data-name") or (text_preview[:28] if text_preview else cid),
            "track": track,
            "tag": raw["tag"],
            "isSimpleText": is_simple_text,
            "start": round(start, 2),
            "end": round(end, 2),
            "enterEffect": ov.get("enterEffect") or attrs.get("data-enter") or "fade",
            "exitEffect": ov.get("exitEffect") or attrs.get("data-exit") or "none",
            **({"locked": True} if locked else {}),
            **({"hidden": True} if hidden else {}),
            **({"mediaIndex": ov["mediaIndex"] if "mediaIndex" in ov else int(attrs["data-media-index"])} if ("mediaIndex" in ov or (attrs.get("data-media-index") or "").isdigit()) else {}),
            **({"text": text_preview} if text_preview else {}),
            **({"overrides": ov} if ov else {}),
        })
    return out


class _ClipSpanLocator(HTMLParser):

    _VOID_TAGS = _ClipInventoryParser._VOID_TAGS

    def __init__(self, html: str) -> None:
        super().__init__(convert_charrefs=False)
        self._html = html
        self._line_offsets: list[int] = [0]
        idx = 0
        while True:
            nl = html.find("\n", idx)
            if nl < 0:
                break
            self._line_offsets.append(nl + 1)
            idx = nl + 1
        self._stack: list[dict[str, Any]] = []
        self.spans: list[dict[str, Any]] = []
        self.first_start_tag_span: tuple[int, int] | None = None

    def _offset(self) -> int:
        line, col = self.getpos()
        base = self._line_offsets[line - 1] if 1 <= line <= len(self._line_offsets) else len(self._html)
        return base + col

    def _record_open(self, tag: str, attrs: list[tuple[str, str | None]], self_closing: bool) -> None:
        start = self._offset()
        raw_tag = self.get_starttag_text() or ""
        end = start + len(raw_tag)
        if self.first_start_tag_span is None:
            self.first_start_tag_span = (start, end)
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        cid = attr_map.get("data-clip-id", "").strip()
        is_void = self_closing or tag_l in self._VOID_TAGS
        if is_void:
            if cid:
                self.spans.append({"id": cid, "start": start, "end": end, "descendants": []})
                for active in self._stack:
                    if active.get("id"):
                        active["descendants"].append(cid)
            return
        frame = {"tag": tag_l, "id": cid or None, "start": start, "descendants": []}
        if cid:
            for active in self._stack:
                if active.get("id"):
                    active["descendants"].append(cid)
        self._stack.append(frame)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._record_open(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._record_open(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        start = self._offset()
        close_gt = self._html.find(">", start)
        end = close_gt + 1 if close_gt >= 0 else len(self._html)
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx]["tag"] == tag_l:
                popped = self._stack[idx:]
                del self._stack[idx:]
                for frame in reversed(popped):
                    if frame.get("id"):
                        self.spans.append(
                            {
                                "id": frame["id"],
                                "start": frame["start"],
                                "end": end,
                                "descendants": list(frame["descendants"]),
                            }
                        )
                break

    def finalize(self) -> None:
        n = len(self._html)
        for frame in reversed(self._stack):
            if frame.get("id"):
                self.spans.append(
                    {
                        "id": frame["id"],
                        "start": frame["start"],
                        "end": n,
                        "descendants": list(frame["descendants"]),
                    }
                )
        self._stack.clear()
        self.spans.sort(key=lambda item: (item["start"], -item["end"]))


def _locate_clip_spans(html: str) -> tuple[list[dict[str, Any]], tuple[int, int] | None]:
    locator = _ClipSpanLocator(html)
    try:
        locator.feed(html)
        locator.close()
    except Exception:
        pass
    locator.finalize()
    return locator.spans, locator.first_start_tag_span


def _ensure_root_clip_id(snippet: str, cid: str) -> str:
    _, first_tag = _locate_clip_spans(snippet)
    if first_tag is None:
        return snippet
    start, end = first_tag
    tag_text = snippet[start:end]
    attr_re = re.compile(r'\bdata-clip-id\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s/>]+)', re.I)
    if attr_re.search(tag_text):
        new_tag = attr_re.sub(f'data-clip-id="{cid}"', tag_text, count=1)
    else:
        new_tag = re.sub(r"^<([a-zA-Z][a-zA-Z0-9:-]*)", rf'<\1 data-clip-id="{cid}"', tag_text, count=1)
    return snippet[:start] + new_tag + snippet[end:]


def _replace_or_remove_clip_in_html(
    html: str,
    target_ids: set[str],
    replacement_by_id: dict[str, str] | None = None,
) -> tuple[str, set[str], set[str]]:
    replacement_by_id = replacement_by_id or {}
    spans, _ = _locate_clip_spans(html)
    selected: list[dict[str, Any]] = []
    for sp in spans:
        if sp["id"] not in target_ids:
            continue
        if any(outer["start"] <= sp["start"] and sp["end"] <= outer["end"] for outer in selected):
            continue
        selected.append(sp)

    if not selected:
        return html.strip(), set(), set()

    selected.sort(key=lambda item: item["start"])
    out_parts: list[str] = []
    pos = 0
    replaced: set[str] = set()
    removed_descendants: set[str] = set()
    for sp in selected:
        out_parts.append(html[pos : sp["start"]])
        cid = sp["id"]
        if cid in replacement_by_id:
            out_parts.append(replacement_by_id[cid])
        else:
            removed_descendants.update(sp.get("descendants") or [])
        replaced.add(cid)
        pos = sp["end"]
    out_parts.append(html[pos:])
    return "".join(out_parts).strip(), replaced, removed_descendants


def _iter_clip_css_markers(css: str) -> list[tuple[int, int, str, str]]:
    markers: list[tuple[int, int, str, str]] = []
    if "/*" not in css:
        return markers
    pos = 0
    while True:
        start = css.find("/*", pos)
        if start == -1:
            break
        end = css.find("*/", start + 2)
        if end == -1:
            break
        body = css[start + 2 : end].strip()
        if body.startswith("clip:"):
            rest = body[5:]
            if rest.endswith(":start"):
                cid = rest[:-6]
                if cid and not any(ch.isspace() or ch in ("*", ":") for ch in cid):
                    markers.append((start, end + 2, cid, "start"))
            elif rest.endswith(":end"):
                cid = rest[:-4]
                if cid and not any(ch.isspace() or ch in ("*", ":") for ch in cid):
                    markers.append((start, end + 2, cid, "end"))
            elif rest and not any(ch.isspace() or ch == "*" for ch in rest):
                markers.append((start, end + 2, rest, "legacy"))
        pos = end + 2
    return markers


def _expand_css_marker_left(css: str, start: int, floor: int) -> int:
    idx = start
    while idx > floor and css[idx - 1] in (" ", "\t"):
        idx -= 1
    while idx > floor and css[idx - 1] == "\n":
        idx -= 1
        if idx > floor and css[idx - 1] == "\r":
            idx -= 1
    return idx


def _expand_css_marker_right(css: str, end: int) -> int:
    n = len(css)
    idx = end
    while idx < n and css[idx] in (" ", "\t"):
        idx += 1
    while idx < n:
        if css[idx] == "\n":
            idx += 1
        elif css[idx : idx + 2] == "\r\n":
            idx += 2
        else:
            break
    return idx


def _remove_scoped_clip_css(existing_css: str, clip_id: str) -> str:
    if not existing_css or not clip_id:
        return existing_css or ""
    markers = _iter_clip_css_markers(existing_css)
    if not markers:
        return existing_css.strip()
    end_indices = [idx for idx, m in enumerate(markers) if m[2] == clip_id and m[3] == "end"]
    out: list[str] = []
    pos = 0
    ep = 0
    i = 0
    while i < len(markers):
        m_start, _, cid, kind = markers[i]
        if cid == clip_id and kind == "start":
            while ep < len(end_indices) and end_indices[ep] <= i:
                ep += 1
            if ep < len(end_indices):
                end_i = end_indices[ep]
                left = _expand_css_marker_left(existing_css, m_start, pos)
                right = _expand_css_marker_right(existing_css, markers[end_i][1])
                out.append(existing_css[pos:left])
                out.append("\n\n")
                pos = right
                i = end_i + 1
                ep += 1
                continue
        i += 1
    out.append(existing_css[pos:])
    cleaned = "".join(out)

    markers2 = _iter_clip_css_markers(cleaned)
    if any(m[2] == clip_id and m[3] == "legacy" for m in markers2):
        out2: list[str] = []
        pos2 = 0
        next_boundary_indices = [idx for idx, m in enumerate(markers2) if m[3] in ("legacy", "start")]
        bp = 0
        i = 0
        while i < len(markers2):
            m_start, m_end, cid, kind = markers2[i]
            if cid == clip_id and kind == "legacy":
                left = _expand_css_marker_left(cleaned, m_start, pos2)
                while bp < len(next_boundary_indices) and next_boundary_indices[bp] <= i:
                    bp += 1
                if bp < len(next_boundary_indices):
                    nxt_i = next_boundary_indices[bp]
                    right = _expand_css_marker_left(cleaned, markers2[nxt_i][0], m_end)
                    i = nxt_i
                else:
                    right = len(cleaned)
                    i = len(markers2)
                out2.append(cleaned[pos2:left])
                out2.append("\n\n")
                pos2 = right
                continue
            i += 1
        out2.append(cleaned[pos2:])
        cleaned = "".join(out2)

    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _upsert_scoped_clip_css(existing_css: str, clip_id: str, extra_css: str) -> str:
    base = _remove_scoped_clip_css(existing_css, clip_id)
    snippet = extra_css.strip()
    if not snippet:
        return base
    block = f"/* clip:{clip_id}:start */\n{snippet}\n/* clip:{clip_id}:end */"
    return f"{base}\n\n{block}" if base else block


_DATA_URI_RE = re.compile(r"(data:image/[a-zA-Z0-9.+-]+;base64,)([A-Za-z0-9+/=\s]{256,})")
_FORBIDDEN_SCRIPT_RE = re.compile(
    r"\b(?:Math\.random|Date\.now|setInterval|setTimeout|requestAnimationFrame|fetch)\s*\(|\bwindow\.location\b"
)


def _redact_inline_data_uris(text: str) -> tuple[str, int]:
    if not text or "base64," not in text:
        return text, 0
    count = 0

    def _sub(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        kb = max(1, round(len(match.group(2)) / 1024))
        return f"{match.group(1)}[omitted ~{kb}KB base64 — preserved on disk]"

    return _DATA_URI_RE.sub(_sub, text), count


def _extract_clip_html(html: str, clip_id: str) -> str | None:
    if not html or not clip_id:
        return None
    spans, _ = _locate_clip_spans(html)
    for sp in spans:
        if sp["id"] == clip_id:
            return html[sp["start"] : sp["end"]]
    return None


def _filter_css_for_clip(css: str, clip_id: str) -> str:
    if not css or not clip_id:
        return css
    markers = _iter_clip_css_markers(css)
    if not markers:
        return css.strip()
    ends_by_cid: dict[str, list[int]] = {}
    for idx, m in enumerate(markers):
        if m[3] == "end":
            ends_by_cid.setdefault(m[2], []).append(idx)
    cursor_by_cid: dict[str, int] = {}
    omitted: list[str] = []
    out: list[str] = []
    pos = 0
    i = 0
    while i < len(markers):
        m_start, _, other_id, kind = markers[i]
        if kind == "start":
            cand_ends = ends_by_cid.get(other_id)
            if cand_ends:
                cp = cursor_by_cid.get(other_id, 0)
                while cp < len(cand_ends) and cand_ends[cp] <= i:
                    cp += 1
                cursor_by_cid[other_id] = cp
                if cp < len(cand_ends):
                    end_i = cand_ends[cp]
                    cursor_by_cid[other_id] = cp + 1
                    left = _expand_css_marker_left(css, m_start, pos)
                    right = _expand_css_marker_right(css, markers[end_i][1])
                    if other_id == clip_id:
                        out.append(css[pos:right])
                    else:
                        out.append(css[pos:left])
                        out.append("\n")
                        omitted.append(other_id)
                    pos = right
                    i = end_i + 1
                    continue
        i += 1
    out.append(css[pos:])
    filtered = "".join(out).strip()
    if omitted:
        filtered += f"\n\n/* (omitted scoped CSS blocks for sibling clips: {', '.join(sorted(set(omitted)))}) */"
    return filtered


_UNINVOKED_ARROW_BLOCK_RE = re.compile(r"^(?:async\s+)?(?:\([^()]*\)|[A-Za-z_$][\w$]*)\s*=>\s*\{")
_UNINVOKED_ARROW_EXPR_RE = re.compile(r"^(?:async\s+)?(?:\([^()]*\)|[A-Za-z_$][\w$]*)\s*=>\s*[^{]")
_UNINVOKED_FUNC_RE = re.compile(r"^(?:async\s+)?function(?:\s+[A-Za-z_$][\w$]*)?\s*\([^()]*\)\s*\{")


def _strip_outer_balanced_parens(text: str) -> str:
    s = text.strip()
    while len(s) >= 2 and s[0] == "(" and s[-1] == ")":
        depth = 0
        wraps_all = True
        for i, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i < len(s) - 1:
                    wraps_all = False
                    break
        if wraps_all and depth == 0:
            s = s[1:-1].strip()
        else:
            break
    return s


def _is_uninvoked_wrapper_script(stripped_script: str) -> bool:
    body = _strip_outer_balanced_parens(stripped_script.strip().rstrip(";").strip())
    if not body:
        return False
    m = _UNINVOKED_ARROW_BLOCK_RE.match(body) or _UNINVOKED_FUNC_RE.match(body)
    if m:
        brace_start = m.end() - 1
        depth = 0
        for i in range(brace_start, len(body)):
            ch = body[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return i == len(body) - 1
        return False
    if _UNINVOKED_ARROW_EXPR_RE.match(body) and ";" not in body:
        return True
    return False


_FRAME_SCRIPT_STATIC_CHECK_JS = r"""
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const src = fs.readFileSync(0, "utf8");
try {
  new vm.Script("(function(ctx) {\n" + src + "\n})");
} catch (error) {
  if (!(error instanceof SyntaxError)) throw error;
  process.stderr.write("SyntaxError: " + error.message + "\n");
  process.exit(3);
}

let ts = null;
for (const cand of [process.env.OD_TS_PATH, "typescript", path.join(process.cwd(), "node_modules", "typescript")]) {
  if (!cand) continue;
  try { ts = require(cand); break; } catch (_) {}
}
if (ts) {
  const STATIC_GLOBALS = new Set([
    "ctx", "arguments", "undefined", "NaN", "Infinity",
    "Math", "Number", "String", "Boolean", "Array", "Object", "JSON", "RegExp",
    "Map", "Set", "WeakMap", "WeakSet", "Symbol", "BigInt", "Promise", "Proxy", "Reflect", "Intl",
    "Error", "TypeError", "RangeError", "ReferenceError", "SyntaxError", "URIError", "EvalError", "AggregateError",
    "Int8Array", "Uint8Array", "Uint8ClampedArray", "Int16Array", "Uint16Array", "Int32Array", "Uint32Array",
    "Float32Array", "Float64Array", "BigInt64Array", "BigUint64Array", "DataView", "ArrayBuffer", "SharedArrayBuffer",
    "parseInt", "parseFloat", "isNaN", "isFinite", "encodeURI", "decodeURI", "encodeURIComponent", "decodeURIComponent",
    "escape", "unescape", "btoa", "atob", "structuredClone", "queueMicrotask",
    "console", "window", "self", "globalThis", "document", "performance", "navigator", "location", "screen",
    "devicePixelRatio", "innerWidth", "innerHeight", "getComputedStyle", "matchMedia", "CSS",
    "Image", "Audio", "Option", "Path2D", "DOMMatrix", "DOMMatrixReadOnly", "DOMPoint", "DOMRect",
    "OffscreenCanvas", "ImageData", "CanvasRenderingContext2D", "WebGLRenderingContext", "WebGL2RenderingContext",
    "HTMLElement", "SVGElement", "SVGPathElement", "HTMLCanvasElement", "HTMLVideoElement", "HTMLImageElement",
    "Node", "Element", "Text", "DocumentFragment", "Event", "CustomEvent", "AbortController",
    "URL", "URLSearchParams", "TextEncoder", "TextDecoder", "THREE"
  ]);
  const sf = ts.createSourceFile("frame.js", "function __od_frame(ctx) {\n" + src + "\n}", ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
  const addBindingNames = (nameNode, targetSet) => {
    if (!nameNode) return;
    if (ts.isIdentifier(nameNode)) targetSet.add(nameNode.text);
    else if (ts.isObjectBindingPattern(nameNode) || ts.isArrayBindingPattern(nameNode)) {
      for (const el of nameNode.elements) if (ts.isBindingElement(el)) addBindingNames(el.name, targetSet);
    }
  };
  const isFnLike = (n) =>
    ts.isFunctionDeclaration(n) || ts.isFunctionExpression(n) || ts.isArrowFunction(n) ||
    ts.isMethodDeclaration(n) || ts.isGetAccessorDeclaration(n) || ts.isSetAccessorDeclaration(n) ||
    ts.isConstructorDeclaration(n);
  const collectHoistedVars = (node, fnScope) => {
    ts.forEachChild(node, (child) => {
      if (isFnLike(child)) {
        if (ts.isFunctionDeclaration(child) && child.name && ts.isIdentifier(child.name)) fnScope.add(child.name.text);
        return;
      }
      if (ts.isVariableDeclarationList(child) && (child.flags & (ts.NodeFlags.Let | ts.NodeFlags.Const)) === 0) {
        for (const decl of child.declarations) addBindingNames(decl.name, fnScope);
      }
      collectHoistedVars(child, fnScope);
    });
  };
  const collectBlockLexicals = (container, blockScope) => {
    for (const st of (container.statements || [])) {
      if (ts.isVariableStatement(st) && (st.declarationList.flags & (ts.NodeFlags.Let | ts.NodeFlags.Const)) !== 0) {
        for (const decl of st.declarationList.declarations) addBindingNames(decl.name, blockScope);
      } else if ((ts.isFunctionDeclaration(st) || ts.isClassDeclaration(st)) && st.name && ts.isIdentifier(st.name)) {
        blockScope.add(st.name.text);
      }
    }
  };
  const isDeclared = (name, stack) => {
    if (STATIC_GLOBALS.has(name)) return true;
    for (let i = stack.length - 1; i >= 0; i--) if (stack[i].has(name)) return true;
    return false;
  };
  const isIdRef = (id) => {
    const p = id.parent;
    if (!p) return false;
    if (ts.isPropertyAccessExpression(p) && p.name === id) return false;
    if (ts.isPropertyAssignment(p) && p.name === id) return false;
    if (ts.isMethodDeclaration(p) && p.name === id) return false;
    if (ts.isPropertyDeclaration(p) && p.name === id) return false;
    if (ts.isGetAccessorDeclaration(p) && p.name === id) return false;
    if (ts.isSetAccessorDeclaration(p) && p.name === id) return false;
    if (ts.isVariableDeclaration(p) && p.name === id) return false;
    if (ts.isParameter(p) && p.name === id) return false;
    if (ts.isBindingElement(p) && (p.name === id || p.propertyName === id)) return false;
    if ((ts.isFunctionDeclaration(p) || ts.isFunctionExpression(p) || ts.isClassDeclaration(p) || ts.isClassExpression(p)) && p.name === id) return false;
    if ((ts.isLabeledStatement(p) || ts.isBreakStatement(p) || ts.isContinueStatement(p)) && p.label === id) return false;
    if (ts.isTypeOfExpression(p) && p.expression === id) return false;
    if (ts.isMetaProperty(p)) return false;
    return true;
  };
  const undefs = [];
  const seenUndef = new Set();
  const walk = (node, stack) => {
    if (isFnLike(node)) {
      const fnScope = new Set();
      if ((ts.isFunctionExpression(node) || ts.isFunctionDeclaration(node)) && node.name && ts.isIdentifier(node.name)) {
        fnScope.add(node.name.text);
      }
      for (const param of (node.parameters || [])) addBindingNames(param.name, fnScope);
      if (node.body) collectHoistedVars(node.body, fnScope);
      if (node.body && ts.isBlock(node.body)) collectBlockLexicals(node.body, fnScope);
      const nextStack = stack.concat([fnScope]);
      for (const param of (node.parameters || [])) {
        if (param.initializer) walk(param.initializer, nextStack);
        if (ts.isObjectBindingPattern(param.name) || ts.isArrayBindingPattern(param.name)) walk(param.name, nextStack);
      }
      if (node.body) {
        if (ts.isBlock(node.body)) ts.forEachChild(node.body, (c) => walk(c, nextStack));
        else walk(node.body, nextStack);
      }
      return;
    }
    if (ts.isBlock(node)) {
      const bScope = new Set();
      collectBlockLexicals(node, bScope);
      const nextStack = stack.concat([bScope]);
      ts.forEachChild(node, (c) => walk(c, nextStack));
      return;
    }
    if (ts.isForStatement(node) || ts.isForInStatement(node) || ts.isForOfStatement(node)) {
      const fScope = new Set();
      const init = node.initializer;
      if (init && ts.isVariableDeclarationList(init) && (init.flags & (ts.NodeFlags.Let | ts.NodeFlags.Const)) !== 0) {
        for (const d of init.declarations) addBindingNames(d.name, fScope);
      }
      const nextStack = stack.concat([fScope]);
      ts.forEachChild(node, (c) => walk(c, nextStack));
      return;
    }
    if (ts.isCatchClause(node)) {
      const cScope = new Set();
      if (node.variableDeclaration) addBindingNames(node.variableDeclaration.name, cScope);
      if (node.block) {
        collectBlockLexicals(node.block, cScope);
        const nextStack = stack.concat([cScope]);
        ts.forEachChild(node.block, (c) => walk(c, nextStack));
      }
      return;
    }
    if (ts.isClassExpression(node) && node.name && ts.isIdentifier(node.name)) {
      const nextStack = stack.concat([new Set([node.name.text])]);
      ts.forEachChild(node, (c) => walk(c, nextStack));
      return;
    }
    if (ts.isCaseBlock(node)) {
      const swScope = new Set();
      for (const cl of node.clauses) collectBlockLexicals(cl, swScope);
      const nextStack = stack.concat([swScope]);
      ts.forEachChild(node, (c) => walk(c, nextStack));
      return;
    }
    if (ts.isIdentifier(node) && isIdRef(node)) {
      if (!isDeclared(node.text, stack) && !seenUndef.has(node.text)) {
        seenUndef.add(node.text);
        const lc = sf.getLineAndCharacterOfPosition(node.getStart(sf));
        undefs.push(node.text + " (line " + lc.line + ")");
      }
      return;
    }
    ts.forEachChild(node, (c) => walk(c, stack));
  };
  if (sf.statements.length > 0) walk(sf.statements[0], []);
  if (undefs.length > 0) {
    process.stderr.write("ReferenceError: " + undefs.slice(0, 3).join(", ") + " is not defined\n");
    process.exit(2);
  }
}
"""


class _FrameScriptInputRejection(str):
    pass


def _validate_frame_script(script: str) -> str | None:
    src = str(script or "").strip()
    if not src:
        return None
    stripped = _strip_js_comments_and_strings(src)
    if _is_uninvoked_wrapper_script(stripped):
        return _FrameScriptInputRejection(
            "Frame `script` is wrapped in an uninvoked function/arrow expression (`(ctx) => { ... }` or `function(ctx) { ... }`), "
            "which evaluates silently and runs nothing under `new Function('ctx', script)`. "
            "Write bare top-level statements directly referencing `ctx`."
        )
    bad = _FORBIDDEN_SCRIPT_RE.search(stripped)
    if bad:
        token = bad.group(0).strip().rstrip("(")
        return _FrameScriptInputRejection(
            f"Non-deterministic or unsafe API `{token}` is forbidden in frame `script`. "
            "Drive all motion deterministically from `ctx.t`, `ctx.progress`, `ctx.rng(seed)`, and easing helpers."
        )
    node_bin = shutil.which("node")
    if node_bin:
        try:
            env: dict[str, str] = {"PATH": os.environ.get("PATH", "")}
            if os.name == "nt" and os.environ.get("SYSTEMROOT"):
                env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
            if SOURCE_ROOT is not None:
                ts_candidate = SOURCE_ROOT / "node_modules" / "typescript"
                if ts_candidate.exists():
                    env["OD_TS_PATH"] = str(ts_candidate)
            proc = subprocess.run(
                [node_bin, "-e", _FRAME_SCRIPT_STATIC_CHECK_JS],
                input=src,
                text=True,
                capture_output=True,
                timeout=3,
                env=env,
            )
            if proc.returncode != 0:
                lines = [ln.strip() for ln in (proc.stderr or "").splitlines() if ln.strip()]
                detail = next(
                    (
                        ln
                        for ln in lines
                        if any(tok in ln for tok in ("ReferenceError", "SyntaxError", "RangeError", "Error:"))
                    ),
                    lines[-1] if lines else "Invalid JavaScript",
                )
                if proc.returncode == 2:
                    return _FrameScriptInputRejection(f"JavaScript reference error in `script`: {detail[:240]}")
                if proc.returncode == 3:
                    return _FrameScriptInputRejection(f"JavaScript syntax error in `script`: {detail[:240]}")
                return f"JavaScript syntax error in `script`: {detail[:240]}"
        except Exception:
            pass
    return None


def _frame_script_rejection(error: str) -> dict[str, Any]:
    result = {"ok": False, "errorReason": "motion_script_invalid", "error": error}
    if isinstance(error, _FrameScriptInputRejection):
        return MotionEditInputRejection(result)
    return result


def _extract_outer_attr_value(snippet: str, attr_name: str) -> str | None:
    m = re.match(r"^\s*<[a-zA-Z][a-zA-Z0-9:-]*\b([^>]*)>", snippet or "", re.S)
    if not m:
        return None
    outer = m.group(1)
    am = re.search(rf"""\b{re.escape(attr_name)}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""", outer, re.I)
    if not am:
        return None
    return (am.group(1) if am.group(1) is not None else (am.group(2) if am.group(2) is not None else am.group(3))).strip()


def _extract_snippet_leaf_text(snippet: str) -> str:
    no_comments = _strip_html_comments(snippet or "")
    return re.sub(r"\s+", " ", _strip_html_tags(no_comments)).strip()


def _reconcile_overrides_after_upsert(
    existing_ov: dict[str, Any],
    snippet: str,
    *,
    previous_snippet: str | None = None,
    clear_all: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    if not existing_ov:
        return {}, []
    if clear_all:
        kept = {"lane": existing_ov["lane"]} if "lane" in existing_ov else {}
        cleared = sorted(k for k in existing_ov if k not in kept)
        return kept, cleared

    next_ov = dict(existing_ov)
    cleared: list[str] = []

    attr_to_ov = (
        ("data-name", "name"),
        ("data-start", "start"),
        ("data-end", "end"),
        ("data-enter", "enterEffect"),
        ("data-enter-dur", "enterDuration"),
        ("data-exit", "exitEffect"),
        ("data-exit-dur", "exitDuration"),
        ("data-loop", "loopEffect"),
    )
    for attr_name, ov_key in attr_to_ov:
        if ov_key not in next_ov:
            continue
        new_val = _extract_outer_attr_value(snippet, attr_name)
        if new_val is None:
            continue
        prev_val = _extract_outer_attr_value(previous_snippet, attr_name) if previous_snippet else None
        if previous_snippet is None or prev_val != new_val:
            next_ov.pop(ov_key, None)
            cleared.append(ov_key)
    if "text" in next_ov:
        new_txt = _extract_snippet_leaf_text(snippet)
        prev_txt = _extract_snippet_leaf_text(previous_snippet) if previous_snippet else None
        if previous_snippet is None or prev_txt != new_txt:
            next_ov.pop("text", None)
            cleared.append("text")
    return next_ov, sorted(cleared)


_EXTERNAL_URL_RE = re.compile(r"(?:https?://)[^\s\"'()<>]+", re.I)
_ROOT_ORTHOGONAL_CLOBBER_RE = re.compile(r"\.style\.(?:translate|scale|rotate)\s*=")
_ITALIC_CSS_RE = re.compile(r"font-style\s*:\s*italic\b", re.I)
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_ATTR_ENTER_DUR_RE = re.compile(r'\bdata-enter-dur\s*=\s*["\']?([0-9.]+)', re.I)
_CSS_INSET_ZERO_RE = re.compile(
    r"(?:^|;)[ \t\r\n]*inset[ \t\r\n]*:[ \t\r\n]*0(?:px|%|rem|em)?(?:[ \t\r\n]+0(?:px|%|rem|em)?){0,3}(?:[ \t\r\n]*!important)?[ \t\r\n]*(?:;|$)",
    re.I,
)
_CSS_EDGE_ZERO_RES = tuple(
    re.compile(rf"(?:^|;)[ \t\r\n]*{edge}[ \t\r\n]*:[ \t\r\n]*0(?:px|%|rem|em)?(?:[ \t\r\n]*!important)?[ \t\r\n]*(?:;|$)", re.I)
    for edge in ("top", "right", "bottom", "left")
)


_VISIBLE_COPY_TAGS = frozenset({"h1", "h2", "h3", "h4", "p"})


def _has_visible_copy_tags(html: str) -> bool:
    if not html or "<" not in html:
        return False
    cleaned = _strip_html_comments(html)
    lower = cleaned.translate(_ASCII_LOWER_TRANS)
    n = len(cleaned)
    depth = 0
    pos = 0
    while pos < n:
        lt = lower.find("<", pos)
        if lt == -1:
            return depth > 0 and bool(cleaned[pos:].strip())
        if depth > 0 and cleaned[pos:lt].strip():
            return True
        gt = lower.find(">", lt + 1)
        if gt == -1:
            return False
        tag_pos = lt + 1
        is_close = tag_pos < gt and lower[tag_pos] == "/"
        if is_close:
            tag_pos += 1
        while tag_pos < gt and lower[tag_pos].isspace():
            tag_pos += 1
        tag_end = tag_pos
        while tag_end < gt and (_is_ascii_lower_alpha(lower[tag_end]) or ("0" <= lower[tag_end] <= "9")):
            tag_end += 1
        tag = lower[tag_pos:tag_end]
        if tag in _VISIBLE_COPY_TAGS:
            boundary_ok = tag_end == gt or lower[tag_end] in (" ", "\t", "\r", "\n", "/")
            if boundary_ok:
                if is_close:
                    if depth > 0:
                        depth -= 1
                elif lower[gt - 1] != "/":
                    depth += 1
        pos = gt + 1
    return False


def _decl_is_full_stage_inset(decls: str) -> bool:
    if not decls:
        return False
    if _CSS_INSET_ZERO_RE.search(decls):
        return True
    return all(rx.search(decls) is not None for rx in _CSS_EDGE_ZERO_RES)


def _selector_tail_matches_clip(tail: str, attrs: dict[str, str], clip_id: str) -> bool:
    elem_id = (attrs.get("id") or "").strip()
    classes = {c for c in (attrs.get("class") or "").split() if c}
    if f'data-clip-id="{clip_id}"' in tail or f"data-clip-id='{clip_id}'" in tail:
        return True
    if elem_id and re.search(rf"#{re.escape(elem_id)}(?![a-zA-Z0-9_-])", tail):
        return True
    sel_classes = re.findall(r"\.([a-zA-Z_-][a-zA-Z0-9_-]*)", tail)
    if sel_classes and all(c in classes for c in sel_classes):
        return True
    return False


def _detect_full_stage_inset_selectors(css: str) -> tuple[bool, list[str]]:
    if not css:
        return False, []
    cleaned = _strip_css_comments(css)
    has_global = False
    inset_tails: list[str] = []
    for selector_text, decls in _iter_css_rules(cleaned):
        if not _decl_is_full_stage_inset(decls):
            continue
        selectors = [s.strip() for s in selector_text.split(",") if s.strip()]
        for sel in selectors:
            tail = re.split(r"[\s>+~]+", sel)[-1]
            tail = re.sub(r"::?[a-zA-Z0-9_-]+(?:\([^()]*\))?", "", tail).strip()
            if not tail:
                continue
            tail_low = tail.translate(_ASCII_LOWER_TRANS)
            if tail_low.endswith("[data-clip-id]"):
                prefix = tail_low[:-14]
                if not prefix or prefix == "*" or all(_is_ascii_lower_alpha(c) or ("0" <= c <= "9") or c in ("_", "-") for c in prefix):
                    has_global = True
            inset_tails.append(tail)
    return has_global, inset_tails


_RUNTIME_UNITLESS_VAR_RE = re.compile(
    r"var\(\s*(--(?:clip-t|clip-source-t|clip-p|enter-p|t|duration|progress|frame))\b"
)
_CSS_MATH_FN_RE = re.compile(r"\b(?:calc|clamp|min|max)\s*\(", re.I)


def _is_css_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch in ("_", "-")


def _parse_css_time_token(text: str, pos: int, *, allow_sign: bool) -> tuple[int, str, str] | None:
    n = len(text)
    i = pos
    if allow_sign and i < n and text[i] in ("+", "-"):
        i += 1
    num_start = i
    if i < n and text[i].isdigit():
        while i < n and text[i].isdigit():
            i += 1
        if i < n and text[i] == ".":
            i += 1
            while i < n and text[i].isdigit():
                i += 1
    elif i + 1 < n and text[i] == "." and text[i + 1].isdigit():
        i += 1
        while i < n and text[i].isdigit():
            i += 1
    else:
        return None
    num = text[num_start:i]
    if i + 2 <= n and text[i : i + 2].lower() == "ms":
        unit = text[i : i + 2]
        end = i + 2
    elif i + 1 <= n and text[i : i + 1].lower() == "s":
        unit = text[i : i + 1]
        end = i + 1
    else:
        return None
    if end < n and _is_css_ident_char(text[end]):
        return None
    return end, num, unit


def _extract_css_time_custom_props(cleaned_css: str) -> dict[str, str]:
    time_props: dict[str, str] = {}
    n = len(cleaned_css)
    pos = 0
    while pos < n:
        end = pos
        while end < n and cleaned_css[end] not in (";", "{", "}"):
            end += 1
        seg = cleaned_css[pos:end]
        pos = end + 1
        colon = seg.find(":")
        if colon == -1:
            continue
        prop = seg[:colon].strip()
        if len(prop) < 3 or not prop.startswith("--") or not all(_is_css_ident_char(c) for c in prop):
            continue
        val = seg[colon + 1 :].strip()
        if val.lower().endswith("!important"):
            val = val[:-10].strip()
        parsed = _parse_css_time_token(val, 0, allow_sign=True)
        if parsed is not None and parsed[0] == len(val):
            time_props.setdefault(prop, val)
    return time_props


def _find_unmultiplied_css_time_literals(expr: str) -> list[str]:
    lits: list[str] = []
    n = len(expr)
    i = 0
    while i < n:
        ch = expr[i]
        if ch in ("+", "-", ".") or ch.isdigit():
            if i == 0 or (not _is_css_ident_char(expr[i - 1]) and expr[i - 1] != "."):
                parsed = _parse_css_time_token(expr, i, allow_sign=True)
                if parsed is not None:
                    end, num, unit = parsed
                    left = i - 1
                    while left >= 0 and expr[left].isspace():
                        left -= 1
                    right = end
                    while right < n and expr[right].isspace():
                        right += 1
                    is_mul = (left >= 0 and expr[left] == "*") or (right < n and expr[right] == "*")
                    if not is_mul:
                        lits.append(f"{num}{unit}")
                    i = end
                    continue
            if ch.isdigit():
                while i < n and expr[i].isdigit():
                    i += 1
                continue
        i += 1
    return lits


def _scan_css_vars_and_mask_multiplied(expr: str) -> tuple[str, list[str]]:
    if "var(" not in expr:
        return expr, []
    unmultiplied: list[str] = []
    out: list[str] = []
    n = len(expr)
    pos = 0
    while pos < n:
        idx = expr.find("var(", pos)
        if idx == -1:
            out.append(expr[pos:])
            break
        j = idx + 4
        while j < n and expr[j].isspace():
            j += 1
        if not expr.startswith("--", j):
            out.append(expr[pos : idx + 4])
            pos = idx + 4
            continue
        k = j + 2
        while k < n and _is_css_ident_char(expr[k]):
            k += 1
        if k == j + 2:
            out.append(expr[pos : idx + 4])
            pos = idx + 4
            continue
        vname = expr[j:k]
        while k < n and expr[k].isspace():
            k += 1
        if k >= n or expr[k] not in (",", ")"):
            out.append(expr[pos : idx + 4])
            pos = idx + 4
            continue
        depth = 1
        end = k
        while end < n and depth > 0:
            if expr[end] == "(":
                depth += 1
            elif expr[end] == ")":
                depth -= 1
                if depth == 0:
                    break
            end += 1
        if depth != 0:
            out.append(expr[pos:])
            break
        close_pos = end + 1
        left = idx - 1
        while left >= 0 and expr[left].isspace():
            left -= 1
        right = close_pos
        while right < n and expr[right].isspace():
            right += 1
        if (left >= 0 and expr[left] == "*") or (right < n and expr[right] == "*"):
            out.append(expr[pos:idx])
            out.append(" ")
        else:
            out.append(expr[pos:close_pos])
            unmultiplied.append(vname)
        pos = close_pos
    return "".join(out), unmultiplied


def _iter_top_level_css_math_exprs(cleaned_css: str) -> list[str]:
    exprs: list[str] = []
    pos = 0
    n = len(cleaned_css)
    while pos < n:
        m = _CSS_MATH_FN_RE.search(cleaned_css, pos)
        if not m:
            break
        start = m.start()
        depth = 0
        i = m.end() - 1
        while i < n:
            ch = cleaned_css[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    exprs.append(cleaned_css[start : i + 1])
                    pos = i + 1
                    break
            i += 1
        else:
            break
    return exprs


def _detect_css_unitless_time_mismatches(css: str) -> list[str]:
    if not css:
        return []
    cleaned = _strip_css_comments(css)
    if not _RUNTIME_UNITLESS_VAR_RE.search(cleaned):
        return []
    time_props = _extract_css_time_custom_props(cleaned)

    issues: list[str] = []
    seen: set[str] = set()
    for expr in _iter_top_level_css_math_exprs(cleaned):
        rv_m = _RUNTIME_UNITLESS_VAR_RE.search(expr)
        if not rv_m:
            continue
        rv_name = rv_m.group(1)
        masked_expr, unmultiplied_vars = _scan_css_vars_and_mask_multiplied(expr)
        for lit in _find_unmultiplied_css_time_literals(masked_expr):
            sig = f"`var({rv_name})` with `{lit}`"
            if sig not in seen:
                seen.add(sig)
                issues.append(sig)
        if time_props:
            for vname in unmultiplied_vars:
                if vname in time_props:
                    sig = f"`var({rv_name})` with `var({vname})` (`{time_props[vname]}`)"
                    if sig not in seen:
                        seen.add(sig)
                        issues.append(sig)
    return issues


def _lint_motion_composition(web: dict[str, Any], duration: float) -> list[str]:
    warnings: list[str] = []
    html = str(web.get("html") or "")
    css = str(web.get("css") or "")
    script = str(web.get("script") or "")
    safe_dur = max(0.1, float(duration or 0.1))

    spans, _ = _locate_clip_spans(html)
    seen_ids: set[str] = set()
    dup_ids: list[str] = []
    enter_dur_by_id: dict[str, float] = {}
    for sp in spans:
        cid = sp["id"]
        if cid in seen_ids and cid not in dup_ids:
            dup_ids.append(cid)
        seen_ids.add(cid)
        open_tag = html[sp["start"] : min(sp["end"], sp["start"] + 420)]
        em = _ATTR_ENTER_DUR_RE.search(open_tag)
        if em:
            try:
                enter_dur_by_id[cid] = float(em.group(1))
            except ValueError:
                pass
    if not seen_ids:
        warnings.append("No [data-clip-id] elements found in html; canvas clips will not be editable or visible on the timeline.")
    if dup_ids:
        warnings.append(f"Duplicate data-clip-id(s) detected: {', '.join(dup_ids[:5])}.")

    ext_html = _EXTERNAL_URL_RE.findall(html)
    ext_css = _EXTERNAL_URL_RE.findall(css)
    if ext_html or ext_css:
        warnings.append("External http(s) URL detected in HTML/CSS; offline export may fail or render blank. Use bundled fonts/assets or generate_image.")

    if script:
        stripped = _strip_js_comments_and_strings(script)
        if _ROOT_ORTHOGONAL_CLOBBER_RE.search(stripped):
            warnings.append("Script assigns `.style.translate/scale/rotate`; use `.style.transform` so user drag/scale/rotate overrides stay intact.")

    if _ITALIC_CSS_RE.search(css) and _CJK_CHAR_RE.search(html):
        warnings.append("`font-style: italic` found alongside CJK text; avoid italicizing CJK characters.")

    time_calc_issues = _detect_css_unitless_time_mismatches(css)
    if time_calc_issues:
        warnings.append(
            f"Invalid CSS calc() mixing unitless runtime time vars (`--clip-t`/`--t`/`--duration`/`--clip-source-t`) with `s`/`ms` time units ({'; '.join(time_calc_issues[:3])}). "
            "Browsers silently drop the entire property as IACVT (`transform: none`, `opacity: 1`, `mask-image: none`) with zero JS errors! "
            "Remove `s`/`ms` from delay/duration numbers and custom vars used in `calc()` (e.g. `--d: 0.05; --r: 0.6; clamp(0, calc((var(--clip-t) - var(--d)) / var(--r)), 1)`), or compute transforms in `script(ctx)`."
        )

    inv_parser = _ClipInventoryParser()
    try:
        inv_parser.feed(html)
    except Exception:
        pass
    raw_by_id = {c["id"]: c for c in inv_parser.clips}

    clips = _parse_web_clips_summary(web, safe_dur)
    visible = [c for c in clips if not c.get("hidden")]
    visible_fg = [c for c in visible if not c.get("locked")]

    has_global_clip_inset, inset_tails = _detect_full_stage_inset_selectors(css)
    unlocked_non_video = [c for c in visible_fg if c.get("track") != "video"]
    all_unlocked_inset = False
    if not has_global_clip_inset and unlocked_non_video:
        def _is_clip_inset(clip_summary: dict[str, Any]) -> bool:
            raw = raw_by_id.get(clip_summary["id"])
            if not raw:
                return False
            attrs = raw["attrs"]
            if _decl_is_full_stage_inset(attrs.get("style") or ""):
                return True
            return any(_selector_tail_matches_clip(t, attrs, clip_summary["id"]) for t in inset_tails)

        if all(_is_clip_inset(c) for c in unlocked_non_video) and (
            len(unlocked_non_video) >= 2
            or bool((raw_by_id.get(unlocked_non_video[0]["id"]) or {}).get("hasChildElements"))
        ):
            all_unlocked_inset = True

    if has_global_clip_inset or all_unlocked_inset:
        reason = (
            "global `[data-clip-id] { inset: 0 }` rule"
            if has_global_clip_inset
            else f"all {len(unlocked_non_video)} unlocked foreground clip(s) use full-stage `inset: 0`"
        )
        warnings.append(
            f"Full-stage unlocked `inset: 0` layout detected ({reason}); this breaks stage hit-testing, dragging, and marquee selection. "
            "Size foreground `[data-clip-id]` boxes tightly around their subjects and keep full-bleed grounds/scrims `data-locked=\"true\"`."
        )

    text_clips = [c for c in visible if c.get("track") == "text"]
    if not any(c.get("track") == "text" for c in clips) and html:
        if _has_visible_copy_tags(html):
            warnings.append(
                "Zero `data-track=\"text\"` clips found despite visible heading/paragraph text (`<h1>`-`<h4>`, `<p>`) in HTML; "
                "separate headlines and captions into leaf `data-track=\"text\" data-editable=\"text\"` clips so copy is editable on stage and in the Text tab."
            )

    compound_text_ids: list[str] = []
    for c in clips:
        raw = raw_by_id.get(c["id"])
        if not raw:
            continue
        is_declared_text = (
            c.get("track") == "text"
            or raw["attrs"].get("data-editable", "").strip().lower() == "text"
        )
        if is_declared_text and (raw["hasChildElements"] or raw["hasRichVisual"]):
            compound_text_ids.append(c["id"])
    if compound_text_ids:
        warnings.append(
            f"Compound text clip(s) wrapping structural child elements ({', '.join(compound_text_ids[:4])}): "
            "`data-track=\"text\"` and `data-editable=\"text\"` must be plain text leaf elements (only `<br>` or `.od-word-token` allowed) "
            "so inline stage editing and `overrides.text` work reliably."
        )

    if len(visible_fg) >= 2 and safe_dur >= 2.0:
        earliest_fg = min(float(c["start"]) for c in visible_fg)
        if earliest_fg > 0.5:
            warnings.append(
                f"Opening frame may look empty: earliest foreground clip starts at {earliest_fg:.2f}s (bring an initial visual in by 0.0–0.4s)."
            )

    short_holds: list[str] = []
    for c in text_clips:
        txt = str(c.get("text") or "").strip()
        if len(txt) < 3:
            continue
        ov = c.get("overrides") if isinstance(c.get("overrides"), dict) else {}
        enter_eff = str(c.get("enterEffect") or "fade")
        if enter_eff == "none":
            enter_dur = 0.0
        elif "enterDuration" in ov and isinstance(ov["enterDuration"], (int, float)):
            enter_dur = float(ov["enterDuration"])
        else:
            enter_dur = enter_dur_by_id.get(c["id"], 0.5)
        settled = (float(c["end"]) - float(c["start"])) - enter_dur
        if settled < 0.85:
            short_holds.append(f"{c['id']} ({settled:.2f}s)")
    if short_holds:
        warnings.append(
            f"Short settled text hold (<0.85s after entrance): {', '.join(short_holds[:4])}. Extend clip span or tighten copy."
        )

    sorted_text = sorted(text_clips, key=lambda c: (float(c["start"]), float(c["end"])))
    overlaps: list[str] = []
    for i in range(len(sorted_text) - 1):
        a, b = sorted_text[i], sorted_text[i + 1]
        a_start, a_end = float(a["start"]), float(a["end"])
        b_start = float(b["start"])
        if b_start > a_start + 0.4 and 0.01 < (a_end - b_start) < 0.65:
            overlaps.append(f"{a['id']}({a_end:.2f}s) vs {b['id']}({b_start:.2f}s)")
    if overlaps:
        warnings.append(
            f"Sequential text overlap detected: {', '.join(overlaps[:3])}. Leave >=0.15s clean handoff gap between sequential text beats."
        )

    has_video_clip = any(c.get("track") == "video" for c in visible)
    has_css_keyframes = "@keyframes" in css.lower()
    if safe_dur >= 6.0 and not script.strip() and not has_video_clip and not has_css_keyframes and len(visible_fg) >= 2:
        events = sorted({0.0, safe_dur} | {
            t for c in visible_fg for t in (float(c["start"]), float(c["end"])) if 0.0 <= t <= safe_dur
        })
        max_gap = 0.0
        gap_span = (0.0, 0.0)
        for i in range(len(events) - 1):
            g = events[i + 1] - events[i]
            if g > max_gap:
                max_gap = g
                gap_span = (events[i], events[i + 1])
        if max_gap > 4.0:
            warnings.append(
                f"Static dead stretch ({max_gap:.1f}s from {gap_span[0]:.1f}s to {gap_span[1]:.1f}s with no clip changes and no script); add visual progression or tighten pacing."
            )

    animated = [c for c in visible_fg if str(c.get("enterEffect") or "none") != "none"]
    if len(animated) >= 5:
        counts: dict[str, int] = {}
        for c in animated:
            eff = str(c.get("enterEffect") or "fade")
            counts[eff] = counts.get(eff, 0) + 1
        top_eff, top_cnt = max(counts.items(), key=lambda kv: kv[1])
        if top_cnt / len(animated) >= 0.8:
            warnings.append(
                f"Uniform entrance detected ({top_cnt}/{len(animated)} clips use `{top_eff}`); vary motion by visual role."
            )

    return warnings


def execute_motion_edit(
    name: str,
    args: dict[str, Any],
    *,
    working_web: dict[str, Any],
    working_duration: float,
    selected_ids: list[str],
    connected_texts: list[dict[str, str]],
    connected_images: list[dict[str, Any]],
    connected_videos: list[dict[str, Any]],
    audio_titles: list[str],
    language: str = "zh-CN",
) -> tuple[dict[str, Any], dict[str, Any], float, bool, str]:
    if name == "read_motion_skill":
        skill_name = str(args.get("name") or "").strip()
        rel_file = str(args.get("file") or "").strip() or None
        res = read_motion_skill(skill_name, rel_file)
        if res.get("ok"):
            return res, working_web, working_duration, False, f"{res['name']} ({res['file']})"
        return res, working_web, working_duration, False, str(res.get("error") or "Skill not found")

    if name == "inspect_scene":
        include_source = bool(args.get("includeSource", False))
        filter_clip_id = str(args.get("clipId") or "").strip() or None
        raw_sections = args.get("sections")
        allowed_sections = {"html", "css", "script"}
        if isinstance(raw_sections, list) and raw_sections:
            wanted_sections = {str(s).strip().lower() for s in raw_sections if str(s).strip().lower() in allowed_sections}
        else:
            wanted_sections = set(allowed_sections)
        if not wanted_sections:
            wanted_sections = set(allowed_sections)

        clips = _parse_web_clips_summary(working_web, working_duration)
        raw_html = str(working_web.get("html") or "")
        raw_css = str(working_web.get("css") or "")
        raw_script = str(working_web.get("script") or "")
        snap: dict[str, Any] = {
            "ok": True,
            "duration": round(float(working_duration), 2),
            "baseWidth": working_web.get("baseWidth", 1920),
            "baseHeight": working_web.get("baseHeight", 1080),
            "theme": working_web.get("theme"),
            "selectedClipIds": selected_ids,
            "hasScript": bool(raw_script.strip()),
            "sourceLengths": {
                "html": len(raw_html),
                "css": len(raw_css),
                "script": len(raw_script),
            },
            "connectedInputs": {
                "texts": [
                    {
                        "index": i,
                        "title": t.get("title", ""),
                        "content": (t.get("content", ""))[:4000],
                    }
                    for i, t in enumerate(connected_texts)
                ],
                "images": [{"index": i, "title": img.get("title", f"image-{i}"), "width": img.get("width"), "height": img.get("height")} for i, img in enumerate(connected_images)],
                "videos": [{"index": i, "title": v.get("title", f"video-{i}"), "width": v.get("width"), "height": v.get("height"), "durationSeconds": v.get("durationSeconds")} for i, v in enumerate(connected_videos)],
                "audios": audio_titles,
            },
            "clipCount": len(clips),
            "clips": clips,
        }
        if include_source:
            html_cap, css_cap, script_cap = 40000, 40000, 65536
            redacted_total = 0
            trunc: dict[str, bool] = {}

            if "html" in wanted_sections:
                html_view = raw_html
                if filter_clip_id:
                    extracted = _extract_clip_html(raw_html, filter_clip_id)
                    if extracted is not None:
                        html_view = extracted
                        snap["htmlScope"] = f"clip:{filter_clip_id}"
                    else:
                        snap["htmlScope"] = "full (clipId not found)"
                html_view, r_h = _redact_inline_data_uris(html_view)
                redacted_total += r_h
                snap["html"] = html_view[:html_cap]
                if len(html_view) > html_cap:
                    trunc["html"] = True

            if "css" in wanted_sections:
                css_view = _filter_css_for_clip(raw_css, filter_clip_id) if filter_clip_id else raw_css
                css_view, r_c = _redact_inline_data_uris(css_view)
                redacted_total += r_c
                snap["css"] = css_view[:css_cap]
                if len(css_view) > css_cap:
                    trunc["css"] = True

            if "script" in wanted_sections and raw_script:
                script_view, r_s = _redact_inline_data_uris(raw_script)
                redacted_total += r_s
                raw_offset = args.get("scriptOffset")
                raw_limit = args.get("scriptLimit")
                s_offset = max(0, int(raw_offset)) if isinstance(raw_offset, int) and not isinstance(raw_offset, bool) else 0
                s_limit = max(1000, min(script_cap, int(raw_limit))) if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) else script_cap
                snap["script"] = script_view[s_offset : s_offset + s_limit]
                if s_offset > 0 or s_offset + s_limit < len(script_view):
                    snap["scriptRange"] = {"offset": s_offset, "length": len(snap["script"]), "total": len(script_view)}
                if s_offset + s_limit < len(script_view):
                    trunc["script"] = True

            if redacted_total > 0:
                snap["redactedDataUris"] = redacted_total
            if trunc:
                snap["truncated"] = trunc
        scope_tag = f" · {filter_clip_id}" if (include_source and filter_clip_id) else ""
        return snap, working_web, working_duration, False, f"{len(clips)} clips · {working_duration:.1f}s{scope_tag}"

    if name == "set_scene_theme":
        next_web = copy.deepcopy(working_web)
        theme = dict(next_web.get("theme") or _default_empty_web_doc()["theme"])
        next_dur = working_duration
        changed: list[str] = []
        for k in ("background", "accentColor", "textColor", "surfaceColor", "borderColor"):
            if k in {"surfaceColor", "borderColor"} and k in args:
                raw_opt = args.get(k)
                if raw_opt is None or (isinstance(raw_opt, str) and raw_opt.strip().lower() in {"", "none", "null"}):
                    theme.pop(k, None)
                    changed.append(f"{k}(cleared)")
                    continue
            if isinstance(args.get(k), str) and args[k].strip():
                norm = _normalize_hex_color(args[k], "")
                if norm:
                    theme[k] = norm
                    changed.append(k)
        if "backgroundGradientTo" in args:
            raw_grad = args.get("backgroundGradientTo")
            if raw_grad is None or (isinstance(raw_grad, str) and raw_grad.strip().lower() in {"", "none", "null"}):
                theme.pop("backgroundGradientTo", None)
                changed.append("backgroundGradientTo(cleared)")
            elif isinstance(raw_grad, str):
                norm = _normalize_hex_color(raw_grad, "")
                if norm:
                    theme["backgroundGradientTo"] = norm
                    changed.append("backgroundGradientTo")
        if isinstance(args.get("duration"), (int, float)) and not isinstance(args.get("duration"), bool):
            d = float(args["duration"])
            if 0.5 <= d <= 300.0:
                next_dur = round(d, 2)
                changed.append(f"duration={next_dur}s")
        next_web["theme"] = theme
        next_web = sanitize_web_doc(next_web)
        return (
            {"ok": True, "updated": changed, "theme": next_web["theme"], "duration": next_dur},
            next_web,
            next_dur,
            bool(changed),
            ", ".join(changed) if changed else "no changes",
        )

    if name == "replace_composition":
        raw_html = _sanitize_html_fragment(str(args.get("html") or ""))
        raw_css = str(args.get("css") or "")[:131072]
        raw_script = str(args.get("script") or "")
        if not raw_html:
            return (
                {"ok": False, "errorReason": "motion_html_empty", "error": "`html` must be a non-empty HTML/SVG string containing [data-clip-id] blocks."},
                working_web,
                working_duration,
                False,
                "empty html",
            )
        script_err = _validate_frame_script(raw_script)
        if script_err:
            return (
                _frame_script_rejection(script_err),
                working_web,
                working_duration,
                False,
                "invalid script",
            )
        next_dur = working_duration
        if isinstance(args.get("duration"), (int, float)) and not isinstance(args.get("duration"), bool):
            d = float(args["duration"])
            if 0.5 <= d <= 300.0:
                next_dur = round(d, 2)
        next_web = sanitize_web_doc(
            {
                "version": 1,
                "baseWidth": working_web.get("baseWidth", 1920),
                "baseHeight": working_web.get("baseHeight", 1080),
                "theme": args.get("theme") if isinstance(args.get("theme"), dict) else working_web.get("theme"),
                "html": raw_html,
                "css": raw_css,
                "script": raw_script,
                "overrides": {},
            },
            fallback=working_web,
        )
        clips = _parse_web_clips_summary(next_web, next_dur)
        lint_warnings = _lint_motion_composition(next_web, next_dur)
        res_obj: dict[str, Any] = {
            "ok": True,
            "clipCount": len(clips),
            "duration": next_dur,
            "clipIds": [c["id"] for c in clips],
        }
        if lint_warnings:
            res_obj["lintWarnings"] = lint_warnings
        return (
            res_obj,
            next_web,
            next_dur,
            True,
            f"{len(clips)} clips · {next_dur}s",
        )

    if name == "patch_clips":
        patches = args.get("patches")
        if not isinstance(patches, list) or not patches:
            return {"ok": False, "errorReason": "motion_patches_empty", "error": "`patches` must be a non-empty list."}, working_web, working_duration, False, "empty patches"
        allowed_fields = frozenset({
            "name", "text", "color", "bgColor", "fontSize", "fontWeight", "fontFamily",
            "align", "lineHeight", "dx", "dy", "width", "height", "scale", "rotation",
            "opacity", "start", "end", "enterEffect", "enterDuration", "exitEffect",
            "exitDuration", "loopEffect", "mediaIndex", "mediaStartOffset", "sourceOffset", "fit",
            "hidden", "locked", "zIndex", "lane",
        })
        float_bounds = {
            "fontSize": (8.0, 320.0),
            "lineHeight": (0.8, 2.8),
            "dx": (-3840.0, 3840.0),
            "dy": (-2160.0, 2160.0),
            "width": (24.0, 3840.0),
            "height": (16.0, 2160.0),
            "scale": (0.05, 5.0),
            "rotation": (-360.0, 360.0),
            "opacity": (0.0, 1.0),
            "start": (0.0, 300.0),
            "end": (0.05, 300.0),
            "enterDuration": (0.05, 30.0),
            "exitDuration": (0.05, 30.0),
            "mediaStartOffset": (0.0, 3600.0),
            "sourceOffset": (0.0, 3600.0),
        }
        int_bounds = {
            "fontWeight": (100, 900),
            "mediaIndex": (0, 15),
            "zIndex": (-100, 1000),
            "lane": (0, 200),
        }
        enum_sets = {
            "align": {"left", "center", "right"},
            "enterEffect": VALID_WEB_ENTER,
            "exitEffect": VALID_WEB_EXIT,
            "loopEffect": VALID_WEB_LOOP,
            "fit": {"cover", "contain"},
        }
        clip_summary_by_id = {c["id"]: c for c in _parse_web_clips_summary(working_web, working_duration)}
        next_web = copy.deepcopy(working_web)
        overrides = dict(next_web.get("overrides") or {})
        patched: list[str] = []
        unchanged: list[str] = []
        missing: list[str] = []
        errors: list[str] = []
        locked_ids: list[str] = []
        input_only = True
        changes_by_id: dict[str, list[str]] = {}
        allow_unlock = bool(args.get("unlock", False))

        for patch in patches:
            if not isinstance(patch, dict):
                errors.append("Patch item must be an object.")
                continue
            raw_id = patch.get("id")
            if not isinstance(raw_id, str) or not raw_id.strip():
                errors.append("Patch item is missing `id`.")
                continue
            cid = raw_id.strip()
            meta = clip_summary_by_id.get(cid)
            if meta is None:
                missing.append(cid)
                continue

            patch_fields = {k: v for k, v in patch.items() if k != "id"}
            if not patch_fields:
                errors.append(f"Clip '{cid}': patch contains no fields besides `id`.")
                continue

            unknown_keys = sorted(k for k in patch_fields if k not in allowed_fields)
            if unknown_keys:
                errors.append(
                    f"Clip '{cid}': unsupported patch field(s): {', '.join(unknown_keys)}. "
                    f"Allowed fields: {', '.join(sorted(allowed_fields))}."
                )
                continue

            if meta.get("locked") and not allow_unlock and patch_fields.get("locked") is not False:
                locked_ids.append(cid)
                errors.append(
                    f"Clip '{cid}' is locked. Pass `unlock: true` or `locked: false` to edit it."
                )
                continue

            before_ov = dict(overrides.get(cid) or {})
            candidate = dict(before_ov)
            field_errors: list[str] = []
            for k, v in patch_fields.items():
                if v is None:
                    candidate.pop(k, None)
                    continue
                if k == "text":
                    if not isinstance(v, str):
                        field_errors.append(f"'{k}' must be a string or null")
                    elif not meta.get("isSimpleText", False):
                        input_only = False
                        field_errors.append(
                            f"Clip '{cid}' is a compound container with child elements — `overrides.text` only applies to simple leaf text clips. Use `upsert_clip_html` to edit text inside '{cid}'."
                        )
                    else:
                        candidate[k] = v
                elif k == "name":
                    if not isinstance(v, str) or not v.strip():
                        field_errors.append(f"'{k}' must be a non-empty string or null")
                    else:
                        candidate[k] = v
                elif k in ("color", "bgColor"):
                    if not isinstance(v, str) or not _normalize_hex_color(v, ""):
                        field_errors.append(f"'{k}' must be a valid 6-digit #RRGGBB hex color or null")
                    else:
                        candidate[k] = v
                elif k == "fontFamily":
                    if (not isinstance(v, str) or not v.strip()
                            or any(ord(ch) < 32 or ch in ('"', "'", ";", "{", "}") for ch in v)):
                        field_errors.append(f"'{k}' must be a valid font family string or null")
                    else:
                        candidate[k] = v
                elif k in float_bounds:
                    lo, hi = float_bounds[k]
                    if not isinstance(v, (int, float)) or isinstance(v, bool) or not (v == v):
                        field_errors.append(f"'{k}' must be a number in [{lo}, {hi}] or null")
                    elif v < lo or v > hi:
                        field_errors.append(f"'{k}'={v} out of bounds [{lo}, {hi}]")
                    else:
                        candidate[k] = v
                elif k in int_bounds:
                    lo, hi = int_bounds[k]
                    if not isinstance(v, int) or isinstance(v, bool):
                        field_errors.append(f"'{k}' must be an integer in [{lo}, {hi}] or null")
                    elif v < lo or v > hi:
                        field_errors.append(f"'{k}'={v} out of bounds [{lo}, {hi}]")
                    else:
                        candidate[k] = v
                elif k in enum_sets:
                    if not isinstance(v, str) or v not in enum_sets[k]:
                        field_errors.append(f"'{k}'='{v}' invalid; expected one of {sorted(enum_sets[k])}")
                    else:
                        candidate[k] = v
                elif k in ("hidden", "locked"):
                    if not isinstance(v, bool):
                        field_errors.append(f"'{k}' must be a boolean or null")
                    else:
                        candidate[k] = v

            if field_errors:
                errors.append(f"Clip '{cid}': " + "; ".join(field_errors))
                continue

            cleaned = _sanitize_override(candidate)
            eff_start = cleaned["start"] if "start" in cleaned else float(meta.get("start", 0.0))
            eff_end = cleaned["end"] if "end" in cleaned else float(meta.get("end", working_duration))
            if ("start" in patch_fields or "end" in patch_fields) and eff_end <= eff_start:
                if patch_fields.get("start") is None or patch_fields.get("end") is None:
                    input_only = False
                errors.append(
                    f"Clip '{cid}': invalid timing range start={eff_start}s >= end={eff_end}s (`end` must be strictly greater than `start`)."
                )
                continue

            before_clean = _sanitize_override(before_ov)
            diff_keys = sorted(
                k for k in (set(before_clean.keys()) | set(cleaned.keys()))
                if before_clean.get(k) != cleaned.get(k)
            )
            if not diff_keys:
                unchanged.append(cid)
                continue

            if cleaned:
                overrides[cid] = cleaned
            else:
                overrides.pop(cid, None)
            patched.append(cid)
            changes_by_id[cid] = diff_keys

        if errors or missing or not patched:
            if errors:
                err_payload: dict[str, Any] = {
                    "ok": False,
                    "error": errors[0],
                    "errors": errors,
                    "missingIds": missing,
                    "unchangedIds": unchanged,
                }
                if locked_ids:
                    err_payload["errorCode"] = "role_restricted"
                    err_payload["lockedIds"] = sorted(set(locked_ids))
                elif input_only and not missing:
                    err_payload = MotionEditInputRejection(err_payload)
                return (
                    err_payload,
                    working_web,
                    working_duration,
                    False,
                    "invalid patch",
                )
            if missing:
                return (
                    {
                        "ok": False,
                        "errorReason": "motion_clip_not_found",
                        "errorArgs": {"clips": ", ".join(missing)},
                        "error": f"No matching clips patched. Missing IDs: {missing}",
                        "missingIds": missing,
                    },
                    working_web,
                    working_duration,
                    False,
                    "no clips matched",
                )
            return (
                {
                    "ok": False,
                    "errorReason": "motion_patch_noop",
                    "error": "Patch produced no effective changes (all supplied values already match current overrides).",
                    "unchangedIds": unchanged,
                },
                working_web,
                working_duration,
                False,
                "no-op patch",
            )

        next_web["overrides"] = overrides
        next_web = sanitize_web_doc(next_web)
        res_payload: dict[str, Any] = {
            "ok": True,
            "patchedIds": patched,
            "changes": changes_by_id,
            "missingIds": missing,
        }
        if unchanged:
            res_payload["unchangedIds"] = unchanged
        return res_payload, next_web, working_duration, True, f"{len(patched)} patched"

    if name == "upsert_clip_html":
        cid = _SAFE_ID_RE.sub("-", str(args.get("id") or "").strip())[:80].strip("-")
        snippet = _sanitize_html_fragment(str(args.get("html") or ""))
        if not cid or not snippet:
            return {"ok": False, "errorReason": "motion_upsert_args_invalid", "error": "`id` and non-empty `html` are required."}, working_web, working_duration, False, "invalid args"
        snippet = _ensure_root_clip_id(snippet, cid)
        remove_set = {str(x).strip() for x in (args.get("removeIds") or []) if str(x).strip()}
        existing_clips = {c["id"]: c for c in _parse_web_clips_summary(working_web, working_duration)}
        locked_targets = sorted(tid for tid in ({cid} | remove_set) if existing_clips.get(tid, {}).get("locked"))
        if locked_targets and not bool(args.get("unlock", False)):
            return (
                {
                    "ok": False,
                    "errorCode": "role_restricted",
                    "lockedIds": locked_targets,
                    "error": (
                        f"Locked clip(s) cannot be modified or removed via upsert_clip_html: {', '.join(locked_targets)}. "
                        "Pass `unlock: true` if the user explicitly requested editing these locked clip(s)."
                    ),
                },
                working_web,
                working_duration,
                False,
                f"locked: {locked_targets[0]}",
            )
        cur_html = str(working_web.get("html") or "")
        existing_spans, _ = _locate_clip_spans(cur_html)
        prev_span = next((sp for sp in existing_spans if sp["id"] == cid), None)
        previous_snippet = cur_html[prev_span["start"] : prev_span["end"]] if prev_span else None
        next_html, replaced, removed_descendants = _replace_or_remove_clip_in_html(
            cur_html,
            target_ids={cid, *remove_set},
            replacement_by_id={cid: snippet},
        )
        if cid not in replaced:
            next_html = f"{next_html}\n{snippet}".strip() if next_html else snippet
        next_css = str(working_web.get("css") or "")
        all_removed = remove_set | removed_descendants
        for rid in all_removed:
            next_css = _remove_scoped_clip_css(next_css, rid)
        if "css" in args and args.get("css") is not None:
            next_css = _upsert_scoped_clip_css(next_css, cid, str(args.get("css") or ""))
        next_overrides = dict(working_web.get("overrides") or {})
        for rid in all_removed:
            next_overrides.pop(rid, None)
        cleared_ov_keys: list[str] = []
        if cid in next_overrides and isinstance(next_overrides[cid], dict):
            reconciled, cleared_ov_keys = _reconcile_overrides_after_upsert(
                next_overrides[cid],
                snippet,
                previous_snippet=previous_snippet,
                clear_all=bool(args.get("clearOverrides", False)),
            )
            if reconciled:
                next_overrides[cid] = reconciled
            else:
                next_overrides.pop(cid, None)
        if len(next_html) > 131072 or len(next_css) > 131072:
            section = "html" if len(next_html) > 131072 else "css"
            size = len(next_html) if section == "html" else len(next_css)
            return {
                "ok": False,
                "errorReason": "motion_source_limit",
                "errorArgs": {"section": section, "limit": 131072, "size": size},
                "error": "The resulting HTML/CSS exceeds 131072 characters. Remove unused content before retrying.",
            }, working_web, working_duration, False, "source too large"
        next_web = sanitize_web_doc({**working_web, "html": next_html, "css": next_css, "overrides": next_overrides})
        lint_warnings = _lint_motion_composition(next_web, working_duration)
        upsert_res: dict[str, Any] = {
            "ok": True,
            "id": cid,
            "mode": "replaced" if cid in replaced else "inserted",
            "removedCount": len(remove_set),
        }
        if cleared_ov_keys:
            upsert_res["clearedOverrides"] = cleared_ov_keys
        if cid in (next_web.get("overrides") or {}):
            upsert_res["activeOverrides"] = next_web["overrides"][cid]
        if lint_warnings:
            upsert_res["lintWarnings"] = lint_warnings
        return (
            upsert_res,
            next_web,
            working_duration,
            True,
            f"{cid} ({'replaced' if cid in replaced else 'inserted'})",
        )

    if name == "patch_css":
        find_raw = args.get("find")
        has_find = isinstance(find_raw, str) and len(find_raw) > 0
        has_full_css = "css" in args and args.get("css") is not None
        if has_find:
            cur_css = str(working_web.get("css") or "")
            count = cur_css.count(find_raw)
            replace_all = bool(args.get("replaceAll", False))
            if count == 0:
                return (
                    {
                        "ok": False,
                        "errorReason": "motion_find_not_found",
                        "errorArgs": {"section": "css"},
                        "error": "Target `find` snippet was not found in current `web.css`. Call `inspect_scene(includeSource=true, sections=[\"css\"])` to read the exact stylesheet before patching.",
                    },
                    working_web,
                    working_duration,
                    False,
                    "find not matched",
                )
            if count > 1 and not replace_all:
                return (
                    {
                        "ok": False,
                        "errorReason": "motion_find_ambiguous",
                        "errorArgs": {"section": "css", "count": count},
                        "error": f"`find` matched {count} times in `web.css`. Provide more surrounding context or pass `replaceAll: true`.",
                    },
                    working_web,
                    working_duration,
                    False,
                    f"ambiguous ({count} matches)",
                )
            replace_str = str(args.get("replace") or "")
            next_css = cur_css.replace(find_raw, replace_str) if replace_all else cur_css.replace(find_raw, replace_str, 1)
            replacements = count if replace_all else 1
            next_web = sanitize_web_doc({**working_web, "css": next_css})
            lint_warnings = _lint_motion_composition(next_web, working_duration)
            patch_res: dict[str, Any] = {
                "ok": True,
                "mode": "patched",
                "replacements": replacements,
                "cssChars": len(next_web["css"]),
            }
            if lint_warnings:
                patch_res["lintWarnings"] = lint_warnings
            return (
                patch_res,
                next_web,
                working_duration,
                True,
                f"patched ({replacements}x · {len(next_web['css'])} chars)",
            )
        if has_full_css:
            next_css = str(args.get("css") or "")
            next_web = sanitize_web_doc({**working_web, "css": next_css})
            lint_warnings = _lint_motion_composition(next_web, working_duration)
            replace_res: dict[str, Any] = {"ok": True, "mode": "replaced", "cssChars": len(next_web["css"])}
            if lint_warnings:
                replace_res["lintWarnings"] = lint_warnings
            return (
                replace_res,
                next_web,
                working_duration,
                True,
                f"replaced ({len(next_web['css'])} chars)",
            )
        return (
            {"ok": False, "errorReason": "motion_patch_args_invalid", "errorArgs": {"section": "css"}, "error": "Provide either `find` + `replace` or `css`."},
            working_web,
            working_duration,
            False,
            "invalid args",
        )

    if name == "patch_script":
        find_raw = args.get("find")
        has_find = isinstance(find_raw, str) and len(find_raw) > 0
        has_full_script = "script" in args and args.get("script") is not None
        if has_find:
            cur_script = str(working_web.get("script") or "")
            count = cur_script.count(find_raw)
            replace_all = bool(args.get("replaceAll", False))
            if count == 0:
                return (
                    {
                        "ok": False,
                        "errorReason": "motion_find_not_found",
                        "errorArgs": {"section": "script"},
                        "error": "Target `find` snippet was not found in current `web.script`. Call `inspect_scene(includeSource=true, sections=[\"script\"])` to read the exact script text before patching.",
                    },
                    working_web,
                    working_duration,
                    False,
                    "find not matched",
                )
            if count > 1 and not replace_all:
                return (
                    {
                        "ok": False,
                        "errorReason": "motion_find_ambiguous",
                        "errorArgs": {"section": "script", "count": count},
                        "error": f"`find` matched {count} times in `web.script`. Provide more surrounding context or pass `replaceAll: true`.",
                    },
                    working_web,
                    working_duration,
                    False,
                    f"ambiguous ({count} matches)",
                )
            replace_str = str(args.get("replace") or "")
            next_script = cur_script.replace(find_raw, replace_str) if replace_all else cur_script.replace(find_raw, replace_str, 1)
            script_err = _validate_frame_script(next_script)
            if script_err:
                return {"ok": False, "errorReason": "motion_script_invalid", "error": script_err}, working_web, working_duration, False, "invalid script"
            replacements = count if replace_all else 1
            next_web = sanitize_web_doc({**working_web, "script": next_script})
            return (
                {"ok": True, "mode": "patched", "replacements": replacements, "scriptChars": len(next_web["script"])},
                next_web,
                working_duration,
                True,
                f"patched ({replacements}x · {len(next_web['script'])} chars)",
            )
        if has_full_script:
            next_script = str(args.get("script") or "")
            script_err = _validate_frame_script(next_script)
            if script_err:
                return _frame_script_rejection(script_err), working_web, working_duration, False, "invalid script"
            next_web = sanitize_web_doc({**working_web, "script": next_script})
            return (
                {"ok": True, "mode": "replaced", "scriptChars": len(next_web["script"])},
                next_web,
                working_duration,
                True,
                f"replaced ({len(next_web['script'])} chars)",
            )
        return (
            {"ok": False, "errorReason": "motion_patch_args_invalid", "errorArgs": {"section": "script"}, "error": "Provide either `find` + `replace` or `script`."},
            working_web,
            working_duration,
            False,
            "invalid args",
        )

    if name == "remove_clips":
        ids = [str(x).strip() for x in (args.get("ids") or []) if str(x).strip()]
        if not ids:
            return {"ok": False, "errorReason": "motion_ids_empty", "error": "`ids` must be a non-empty list."}, working_web, working_duration, False, "no ids"
        existing_clips = {c["id"]: c for c in _parse_web_clips_summary(working_web, working_duration)}
        locked_targets = sorted(cid for cid in set(ids) if existing_clips.get(cid, {}).get("locked"))
        if locked_targets and not bool(args.get("unlock", False)):
            return (
                {
                    "ok": False,
                    "errorCode": "role_restricted",
                    "lockedIds": locked_targets,
                    "error": (
                        f"Locked clip(s) cannot be removed: {', '.join(locked_targets)}. "
                        "Pass `unlock: true` if the user explicitly requested removing these locked clip(s)."
                    ),
                },
                working_web,
                working_duration,
                False,
                f"locked: {locked_targets[0]}",
            )
        next_html, removed, removed_descendants = _replace_or_remove_clip_in_html(
            str(working_web.get("html") or ""),
            target_ids=set(ids),
        )
        next_css = str(working_web.get("css") or "")
        next_overrides = dict(working_web.get("overrides") or {})
        for rid in removed | removed_descendants:
            next_overrides.pop(rid, None)
            next_css = _remove_scoped_clip_css(next_css, rid)
        if len(next_html) > 131072 or len(next_css) > 131072:
            section = "html" if len(next_html) > 131072 else "css"
            size = len(next_html) if section == "html" else len(next_css)
            return {
                "ok": False,
                "errorReason": "motion_source_limit",
                "errorArgs": {"section": section, "limit": 131072, "size": size},
                "error": "The resulting HTML/CSS exceeds 131072 characters. Remove unused content before retrying.",
            }, working_web, working_duration, False, "source too large"
        next_web = sanitize_web_doc({**working_web, "html": next_html, "css": next_css, "overrides": next_overrides})
        return {"ok": True, "removedIds": sorted(removed), "removedCount": len(removed)}, next_web, working_duration, bool(removed), f"removed {len(removed)}"

    if name == "reorder_clip":
        cid = str(args.get("id") or "").strip()
        pos = str(args.get("position") or "").strip()
        clips = _parse_web_clips_summary(working_web, working_duration)
        target = next((c for c in clips if c["id"] == cid), None)
        if target is None:
            return {
                "ok": False,
                "errorReason": "motion_clip_not_found",
                "errorArgs": {"clips": cid},
                "error": f"Clip '{cid}' not found.",
            }, working_web, working_duration, False, "not found"
        if target.get("locked") and not bool(args.get("unlock", False)):
            return (
                {
                    "ok": False,
                    "errorCode": "role_restricted",
                    "lockedIds": [cid],
                    "error": f"Clip '{cid}' is locked and cannot be reordered. Pass `unlock: true` if the user explicitly requested reordering it.",
                },
                working_web,
                working_duration,
                False,
                f"locked: {cid}",
            )
        z_vals = [int(c["zIndex"]) for c in clips]
        cur_z = int(target["zIndex"])
        if pos == "front":
            next_z = max(z_vals, default=1) + 1
        elif pos == "back":
            next_z = min(z_vals, default=1) - 1
        elif pos == "forward":
            above = sorted(z for z in z_vals if z > cur_z)
            next_z = (above[0] + 1) if above else (cur_z + 1)
        elif pos == "backward":
            below = sorted(z for z in z_vals if z < cur_z)
            next_z = (below[-1] - 1) if below else (cur_z - 1)
        else:
            return {
                "ok": False,
                "errorReason": "motion_position_invalid",
                "errorArgs": {"position": pos},
                "error": f"Unknown position '{pos}'.",
            }, working_web, working_duration, False, "invalid position"
        next_web = copy.deepcopy(working_web)
        overrides = dict(next_web.get("overrides") or {})
        cur_ov = dict(overrides.get(cid) or {})
        cur_ov["zIndex"] = max(-100, min(1000, next_z))
        overrides[cid] = cur_ov
        next_web["overrides"] = overrides
        next_web = sanitize_web_doc(next_web)
        return {"ok": True, "id": cid, "zIndex": cur_ov["zIndex"]}, next_web, working_duration, True, f"{cid} -> z:{cur_ov['zIndex']}"

    return {"ok": False, "error": f"Unknown tool '{name}'."}, working_web, working_duration, False, "unknown tool"
