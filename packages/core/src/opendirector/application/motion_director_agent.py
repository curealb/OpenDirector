from __future__ import annotations

import asyncio
import copy
import hashlib
from html.parser import HTMLParser
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Any, AsyncIterator
from urllib.parse import urlsplit
from uuid import UUID

from opendirector.application.motion_generation import (
    MotionGeneration,
    _is_valid_image_data_url,
    _motion_max_tokens,
    _motion_thinking,
    _normalize_hex_color,
)
from opendirector.application.motion_reference_assets import (
    decode_image_data_url,
    is_svg_bytes,
    persist_reference_image_bytes,
    prepare_vlm_preview_data_url,
    probe_reference_image,
    sanitize_source_svg,
)
from opendirector.application.motion_skills import (
    discover_motion_skills,
    read_motion_skill,
)
from opendirector.application.motion_web_render import (
    MotionInspectSession,
    _strip_outer_stage_wrapper,
    inspect_web_motion_frames,
)
from opendirector.domain.projects import ProjectError
from opendirector.installation import SOURCE_ROOT
from opendirector.integrations.chat_completions import chat_payload
from opendirector.integrations.motion_image_gen import (
    find_image_model_config,
    generate_motion_image,
)
from opendirector.integrations.web_search import run_web_search

logger = logging.getLogger(__name__)

MAX_AGENT_STEPS = 12

VALID_WEB_ENTER = frozenset({
    "none", "fade", "slide-up", "slide-down", "slide-left", "slide-right",
    "scale", "pop", "typewriter", "wipe-up", "wipe-left", "blur-in", "word-pop", "flip-3d", "zoom-in",
})
VALID_WEB_EXIT = frozenset({
    "none", "fade", "slide-up", "slide-down", "slide-left", "slide-right", "scale", "wipe", "blur-out",
})
VALID_WEB_LOOP = frozenset({"none", "float", "pulse", "breathe", "sway", "shimmer"})

_DANGEROUS_TAG_RE = re.compile(r"<(?:script|iframe|object|embed|meta|link)\b[^>]*>[\s\S]*?</(?:script|iframe|object|embed)>|<(?:script|iframe|object|embed|meta|link)\b[^>]*/?>", re.I)
_INLINE_EVENT_RE = re.compile(r"\s+on[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", re.I)
_JS_URL_RE = re.compile(r"javascript\s*:", re.I)
_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_-]")


WEB_MOTION_CRAFT_CONTRACT = """WEB MOTION ENGINE SCHEMA:
- Author inner HTML5 + CSS3 + SVG inside `#stage` (never wrap in `<div id="stage">`).
- Clips: `data-clip-id` (unique kebab-id), `data-track="text|motion|video"`, `data-name`, `data-start`, optional `data-end` (`> start`), `data-enter`/`-dur`, `data-exit`/`-dur`, `data-loop`. Give foreground visuals tight-bounded boxes (NEVER `[data-clip-id] { inset: 0 }` or bundling ground + visuals + copy into one full-stage clip); put headlines/captions in separate leaf `data-track="text" data-editable="text"` clips; keep full-bleed grounds/scrims `data-locked="true"` (never lock video/image clips).
- Media: `<video data-media-index="i" muted playsinline preload="auto"></video>` or `<img data-media-index="i" alt="..." />` in a `data-track="video"` clip.
- CSS vars: `--bg`, `--bg-2`, `--accent`, `--ink`, `--surface`, `--border` (`#RRGGBB`); UNITLESS `--t`, `--duration`, `--progress`, `--clip-t`, `--clip-p`, `--enter-p` (no `s`/`ms` in `calc()`).
- Optional `script(ctx)`: `{ root, THREE, t, duration, progress, fps, frame, width, height, theme, clamp, lerp, ease, easeOut, easeOutBack, spring, interpolate, rng, clip(id), clipT(id), clipP(id), clipInfo(id), setCounter(...) }`. Never clobber `[data-clip-id]` root `style.translate/scale/rotate`.
"""

MOTION_DIRECTOR_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the web on demand for verified real-world facts, species/scientific details, experiment conditions, dates, or statistics when crafting factual or explainer videos. Call ONLY when factual verification is needed; skip for purely creative, fictional, or visual-styling edits.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Concise search query in the language most likely to yield accurate sources."},
                    "maxResults": {"type": "integer", "description": "Optional number of results to return (1..8, default 5)."},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": "Generate a bespoke PNG image asset (bespoke illustration, stylized backdrop, transparent cutout sprite, OR reference-conditioned physical mockup/packaging/apparel scene when `useReferenceImage: true`) using the configured image model. Returns a local URL you can embed directly in `<img>` or load into Canvas / Three.js WebGL!",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "Detailed visual prompt describing style, subject, angle, lighting, and clean silhouette."},
                    "size": {"type": "string", "enum": ["1024x1024", "1536x1024", "1024x1536"], "description": "Output aspect ratio (1536x1024 for widescreen backdrops, 1024x1024 for sprites/cutouts)."},
                    "transparent": {"type": "boolean", "description": "Set true for transparent-background sprites, characters, or cut-paper standees."},
                    "useReferenceImage": {"type": "boolean", "description": "Set true to condition generation on one or more attached or connected reference images (e.g. realistic physical mockups, packaging, apparel, or styled scenes preserving the reference marks/subjects)."},
                    "referenceSource": {"type": "string", "description": "Optional single reference source when useReferenceImage=true: 'uploaded' (alias for 'uploaded:0'), 'uploaded:0'..'uploaded:5', 'uploaded:all', or 'image:0'..'image:7'."},
                    "referenceSources": {"type": "array", "items": {"type": "string"}, "maxItems": 6, "description": "Optional list of multiple reference sources when useReferenceImage=true (e.g. ['uploaded:0', 'uploaded:1'] or ['uploaded:0', 'image:0'])."},
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "prepare_reference_asset",
            "description": "Prepare an uploaded or connected reference asset losslessly without ever redrawing or rough-tracing it. mode='mount' persists raster PNG/JPG/WebP preserving original pixels & RGBA alpha (optional removeBackground=true knocks out a uniform solid background with fringe-free alpha) and returns a local URL for crisp `<img>` placement, mask/clip-path reveals, or blurred backdrops. mode='svg' returns exact lossless sanitized `<svg>` markup + viewBox + palette ONLY when an original `.svg` source file is attached or connected.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["mount", "svg"],
                        "description": "'mount' for lossless raster image URL (with optional removeBackground); 'svg' for lossless original markup of an uploaded/connected `.svg` file.",
                    },
                    "source": {
                        "type": "string",
                        "description": "Reference source: 'uploaded' (first attached file, alias for 'uploaded:0'), 'uploaded:0'..'uploaded:5' (specific attached reference file), or 'image:0'..'image:7' (connected canvas image node).",
                    },
                    "removeBackground": {
                        "type": "boolean",
                        "description": "For mode='mount' on an opaque flat logo/icon with a uniform solid background: cleanly remove the background into fringe-free transparent RGBA alpha while leaving interior pixels untouched (default false).",
                    },
                },
                "required": ["mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_motion_skill",
            "description": "Read a dedicated Motion Director skill's SKILL.md (or companion reference .md file) for directing workflow, aesthetics, and animation recipes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Exact skill name from available skills catalog."},
                    "file": {"type": "string", "description": "Optional relative filename inside the skill folder (defaults to 'SKILL.md')."},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_scene",
            "description": "Inspect the live Web Motion composition: duration, CSS theme variables, connected media/text/audio inputs, selected clip IDs, sourceLengths/hasScript, and every data-clip-id clip (id, name, track, start, end, enter/exit, isSimpleText, text, overrides). Set includeSource=true when reading raw code — pass `clipId` and/or `sections` (e.g. ['html','css'] or ['script']) to keep responses compact on large compositions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "includeSource": {"type": "boolean", "description": "Include raw html/css/script source strings (default false)."},
                    "clipId": {"type": "string", "description": "Optional data-clip-id filter when includeSource=true: returns only that clip's HTML block and omits unrelated sibling clips' scoped CSS blocks."},
                    "sections": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["html", "css", "script"]},
                        "description": "Optional subset of source sections to include when includeSource=true (defaults to all three).",
                    },
                    "scriptOffset": {"type": "integer", "minimum": 0, "description": "Optional character start offset when reading long scripts in chunks."},
                    "scriptLimit": {"type": "integer", "minimum": 1000, "maximum": 65536, "description": "Optional character length when reading long scripts in chunks."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_frames",
            "description": "Read-only motion-aware frame verification using the actual Web Motion renderer (turn-scoped warm Chrome reuse, 1..8 frames per call, zero edits). Supports 4 modes: 'overview' (default 2D beat grid), 'range' (6–8 frame motion burst strip + motionSummary/stutter/static/canvas pixel-diff check), 'seam' (±0.2s cut-seam strip with amber cut bar + seamReport jump/blank-flash/double-exposure check), and 'mobile' (true 360px phone legibility sheet + typography/safe-zone/overlap report). Pass mobilePreview=true alongside other modes for a companion 360px check. After creating a new composition or full redesign via replace_composition, call ONCE across the full stage (omit clipId, 4 beats) and use range/seam/mobile only when verifying motion, cuts, or phone legibility. Returns stage-space boxes, structured motionSummary/seamReport/legibility/persistedFindings JSON (for both text-only and vision models), and compact JPEG contact sheet(s) for vision models.",
            "parameters": {
                "type": "object",
                "properties": {
                    "clipId": {"type": "string", "description": "Target data-clip-id to inspect (recommended for focused descendant geometry and stable region crop)."},
                    "targets": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Up to 8 clip-scoped CSS selectors for descendant elements to measure (e.g. ['.hero-mark', '.headline', '[data-role=\"subject\"]']). Omit to auto-inspect key structural descendants.",
                    },
                    "times": {
                        "type": "array",
                        "items": {"type": "number"},
                        "description": "1 to 8 absolute composition timestamps in seconds to sample (e.g. [0.6, 2.0, 4.0, 5.5]). Omit to auto-sample based on mode.",
                    },
                    "frameIndices": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "Alternative to `times`: 1 to 8 absolute 0-based frame indices.",
                    },
                    "includeImage": {
                        "type": "boolean",
                        "description": "Include compact 2D JPEG contact sheet(s) when the active model supports image inputs (ignored for text-only models).",
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["overview", "range", "seam", "mobile"],
                        "description": "Inspection mode: 'overview' (default beat grid), 'range' (motion burst), 'seam' (±0.2s cut-seam), or 'mobile' (360px phone legibility). Auto-inferred from seamAt/range/mobilePreview when omitted.",
                    },
                    "range": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 2,
                        "maxItems": 2,
                        "description": "Optional [startSec, endSec] interval for mode='range' (auto-infers mode='range'; defaults to clip interval or full duration if omitted).",
                    },
                    "count": {
                        "type": "integer",
                        "minimum": 2,
                        "maximum": 8,
                        "description": "Number of frames to sample (2..8; defaults: overview=3, range=6, seam=4, mobile=3).",
                    },
                    "seamAt": {
                        "type": "number",
                        "minimum": 0,
                        "description": "Target cut timestamp in seconds for ±0.2s seam check (auto-infers mode='seam'; omit in mode='seam' to auto-pick earliest interior cut).",
                    },
                    "mobilePreview": {
                        "type": "boolean",
                        "description": "When true alongside overview/range/seam, computes full 360px legibility metrics and attaches a companion 360px uncropped phone sheet (for vision models).",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_scene_theme",
            "description": "Update global CSS theme variables (--bg, --bg-2, --accent, --ink, --surface, --border) and/or total video duration in seconds.",
            "parameters": {
                "type": "object",
                "properties": {
                    "background": {"type": "string", "description": "6-digit #RRGGBB background color (--bg)."},
                    "backgroundGradientTo": {"type": "string", "description": "6-digit #RRGGBB gradient end (--bg-2), or empty string to clear."},
                    "accentColor": {"type": "string", "description": "6-digit #RRGGBB accent color (--accent)."},
                    "textColor": {"type": "string", "description": "6-digit #RRGGBB primary ink color (--ink)."},
                    "surfaceColor": {"type": "string", "description": "Optional 6-digit #RRGGBB secondary surface tint (--surface)."},
                    "borderColor": {"type": "string", "description": "Optional 6-digit #RRGGBB hairline border (--border)."},
                    "duration": {"type": "number", "description": "Optional total composition duration in seconds (1..300)."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "replace_composition",
            "description": "Create or completely rebuild the declarative HTML + CSS + SVG Web Motion composition matching the active stage dimensions, plus optional deterministic frame script, theme palette, and duration.",
            "parameters": {
                "type": "object",
                "properties": {
                    "html": {"type": "string", "description": "Stage inner HTML/SVG markup where every editable block has data-clip-id, data-track (text|motion|video), data-name, data-start, optional data-end, data-enter, data-exit."},
                    "css": {"type": "string", "description": "Complete CSS3 stylesheet (Flex/Grid, typography, borders, shadows, SVG styles, using var(--bg), var(--accent), var(--ink), var(--surface), var(--border))."},
                    "script": {"type": "string", "description": "Optional deterministic JS bare-statement body executed via new Function('ctx', script) for counters, SVG draws, or dynamic frame math (write bare statements directly; NEVER wrap in `(ctx) => { ... }`)."},
                    "theme": {
                        "type": "object",
                        "description": "Theme palette { background, backgroundGradientTo?, accentColor, textColor, surfaceColor?, borderColor? } in 6-digit #RRGGBB.",
                    },
                    "duration": {"type": "number", "description": "Total composition duration in seconds (1..300)."},
                },
                "required": ["html", "css"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "patch_clips",
            "description": "Surgically patch one or more clips by data-clip-id via typed non-destructive overrides. Pass null for any field to clear its override. Unknown keys, invalid types, locked clips (unless unlocking via locked:false), or invalid timings (end <= start) are explicitly rejected.",
            "parameters": {
                "type": "object",
                "properties": {
                    "patches": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "id": {"type": "string", "description": "Exact data-clip-id of the clip."},
                                "name": {"type": ["string", "null"], "description": "Display name override."},
                                "text": {"type": ["string", "null"], "description": "Text override (simple leaf text clips only)."},
                                "color": {"type": ["string", "null"], "description": "Foreground color in #RRGGBB."},
                                "bgColor": {"type": ["string", "null"], "description": "Background color in #RRGGBB."},
                                "fontSize": {"type": ["number", "null"], "minimum": 8, "maximum": 320},
                                "fontWeight": {"type": ["integer", "null"], "minimum": 100, "maximum": 900},
                                "fontFamily": {"type": ["string", "null"]},
                                "align": {"type": ["string", "null"], "enum": ["left", "center", "right", None]},
                                "lineHeight": {"type": ["number", "null"], "minimum": 0.8, "maximum": 2.8},
                                "dx": {"type": ["number", "null"], "minimum": -3840, "maximum": 3840},
                                "dy": {"type": ["number", "null"], "minimum": -2160, "maximum": 2160},
                                "width": {"type": ["number", "null"], "minimum": 24, "maximum": 3840},
                                "height": {"type": ["number", "null"], "minimum": 16, "maximum": 2160},
                                "scale": {"type": ["number", "null"], "minimum": 0.05, "maximum": 5.0},
                                "rotation": {"type": ["number", "null"], "minimum": -360, "maximum": 360},
                                "opacity": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
                                "start": {"type": ["number", "null"], "minimum": 0, "maximum": 300},
                                "end": {"type": ["number", "null"], "minimum": 0.05, "maximum": 300},
                                "enterEffect": {"type": ["string", "null"], "enum": [*sorted(VALID_WEB_ENTER), None]},
                                "enterDuration": {"type": ["number", "null"], "minimum": 0.05, "maximum": 30},
                                "exitEffect": {"type": ["string", "null"], "enum": [*sorted(VALID_WEB_EXIT), None]},
                                "exitDuration": {"type": ["number", "null"], "minimum": 0.05, "maximum": 30},
                                "loopEffect": {"type": ["string", "null"], "enum": [*sorted(VALID_WEB_LOOP), None]},
                                "mediaIndex": {"type": ["integer", "null"], "minimum": 0, "maximum": 15},
                                "mediaStartOffset": {"type": ["number", "null"], "minimum": 0, "maximum": 3600},
                                "sourceOffset": {"type": ["number", "null"], "minimum": 0, "maximum": 3600},
                                "fit": {"type": ["string", "null"], "enum": ["cover", "contain", None]},
                                "hidden": {"type": ["boolean", "null"]},
                                "locked": {"type": ["boolean", "null"]},
                                "zIndex": {"type": ["integer", "null"], "minimum": -100, "maximum": 1000},
                                "lane": {"type": ["integer", "null"], "minimum": 0, "maximum": 200},
                            },
                            "required": ["id"],
                        },
                        "description": "Array of { id, ...fields } patch objects.",
                    },
                },
                "required": ["patches"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "upsert_clip_html",
            "description": "Insert a new HTML+SVG clip block into #stage OR replace one specific existing [data-clip-id] block in place (preserving all untouched sibling clips verbatim), plus optional scoped CSS rules (automatically replaces any previous scoped CSS block for this clip ID; use `patch_css` for shared base CSS and `patch_script` for frame-script edits). Locked clips (`[locked]` in digest) are rejected unless `unlock: true` is passed for an explicit user-requested edit.",
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "Exact data-clip-id of the clip to insert or replace."},
                    "html": {"type": "string", "description": "Complete HTML element markup carrying data-clip-id matching `id`."},
                    "css": {"type": "string", "description": "Optional scoped CSS rules for this clip (replaces any prior scoped CSS block for `id`; pass empty string to clear it)."},
                    "clearOverrides": {"type": "boolean", "description": "Optional: clear all non-lane overrides on `id` so rewritten HTML takes full effect (conflicting attributes are already cleared automatically)."},
                    "removeIds": {"type": "array", "items": {"type": "string"}, "description": "Optional sibling clip IDs to delete atomically."},
                    "unlock": {"type": "boolean", "description": "Set true ONLY when the user explicitly asked to edit/replace a [locked] clip (e.g. a locked backdrop, scrim, or overlay); default false protects locked clips."},
                },
                "required": ["id", "html"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "patch_css",
            "description": "Surgically update shared/base rules inside the composition's `web.css` stylesheet without rewriting the whole scene or stacking `!important` overrides. Prefer `find` + `replace` for targeted edits; pass `css` only to replace the entire stylesheet.",
            "parameters": {
                "type": "object",
                "properties": {
                    "find": {"type": "string", "description": "Exact existing substring inside `web.css` to replace (must match verbatim)."},
                    "replace": {"type": "string", "description": "Replacement CSS snippet for `find` (empty string deletes the matched rule)."},
                    "replaceAll": {"type": "boolean", "description": "Replace every occurrence of `find` instead of requiring a single unambiguous match (default false)."},
                    "css": {"type": "string", "description": "Optional full replacement stylesheet when rewriting `web.css` completely."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "patch_script",
            "description": "Surgically update the composition's deterministic frame `script` (bare top-level JS statements executed via `new Function('ctx', script)` — NEVER wrap in `(ctx) => { ... }` or `function(ctx) { ... }`) without rewriting the whole scene. Prefer `find` + `replace` for targeted edits; pass `script` only when setting or rewriting the entire script. Never use Math.random(), Date.now(), timers, or network calls.",
            "parameters": {
                "type": "object",
                "properties": {
                    "find": {"type": "string", "description": "Exact existing substring inside `web.script` to replace (must match verbatim)."},
                    "replace": {"type": "string", "description": "Replacement JS snippet for `find` (empty string deletes the matched block)."},
                    "replaceAll": {"type": "boolean", "description": "Replace every occurrence of `find` instead of requiring a single unambiguous match (default false)."},
                    "script": {"type": "string", "description": "Optional full replacement JS body when creating a script from scratch or rewriting the entire script."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remove_clips",
            "description": "Delete one or more clips from the composition by their data-clip-id. Locked clips (`[locked]` in digest, including locked grounds/scrims/overlays) are protected unless `unlock: true` is passed for an explicit user-requested removal.",
            "parameters": {
                "type": "object",
                "properties": {
                    "ids": {"type": "array", "items": {"type": "string"}},
                    "unlock": {"type": "boolean", "description": "Set true ONLY when the user explicitly asked to remove a [locked] clip (e.g. a locked backdrop, scrim, or highlight overlay); default false protects locked clips."},
                },
                "required": ["ids"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reorder_clip",
            "description": "Adjust a clip's visual z-order layering. Locked clips (`[locked]` in digest) are protected unless `unlock: true` is passed for an explicit user-requested reorder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "position": {"type": "string", "enum": ["front", "back", "forward", "backward"]},
                    "unlock": {"type": "boolean", "description": "Set true ONLY when the user explicitly asked to reorder a [locked] clip; default false protects locked clips."},
                },
                "required": ["id", "position"],
            },
        },
    },
]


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
    cleaned = _DANGEROUS_TAG_RE.sub("", str(raw_html or ""))
    cleaned = _INLINE_EVENT_RE.sub("", cleaned)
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
    base_theme = base.get("theme") if isinstance(base.get("theme"), dict) else _default_empty_web_doc()["theme"]
    bg = _normalize_hex_color(raw_theme.get("background") or base_theme.get("background"), "#0B1120")
    theme: dict[str, Any] = {
        "background": bg,
        "accentColor": _normalize_hex_color(raw_theme.get("accentColor") or base_theme.get("accentColor"), "#D6A85A"),
        "textColor": _normalize_hex_color(raw_theme.get("textColor") or base_theme.get("textColor"), "#F2F5FA"),
    }
    bg2_raw = raw_theme.get("backgroundGradientTo", base_theme.get("backgroundGradientTo"))
    if isinstance(bg2_raw, str) and bg2_raw.strip():
        bg2 = _normalize_hex_color(bg2_raw, "")
        if bg2 and bg2 != bg:
            theme["backgroundGradientTo"] = bg2
    for opt_c in ("surfaceColor", "borderColor"):
        val = raw_theme.get(opt_c, base_theme.get(opt_c))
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


_CSS_COMMENT_RE = re.compile(r"/\*[\s\S]*?\*/")
_CSS_RULE_RE = re.compile(r"([^{}@]+)\{([^{}]*)\}")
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

    cleaned_css = _CSS_COMMENT_RE.sub("", css)
    for match in _CSS_RULE_RE.finditer(cleaned_css):
        decls = match.group(2)
        zm = _CSS_ZINDEX_DECL_RE.search(decls)
        if not zm:
            continue
        try:
            z_val = max(-100, min(1000, int(zm.group(1))))
        except ValueError:
            continue
        selectors = [s.strip() for s in match.group(1).split(",") if s.strip()]
        for sel in selectors:
            tail = re.split(r"[\s>+~]+", sel)[-1]
            tail = re.sub(r"::?[a-zA-Z0-9_-]+(?:\([^)]*\))?", "", tail)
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


def _remove_scoped_clip_css(existing_css: str, clip_id: str) -> str:
    if not existing_css or not clip_id:
        return existing_css or ""
    esc = re.escape(clip_id)
    paired_re = re.compile(
        rf"(?:\r?\n)*[ \t]*/\*\s*clip:{esc}:start\s*\*/[\s\S]*?/\*\s*clip:{esc}:end\s*\*/[ \t]*(?:\r?\n)*",
    )
    cleaned = paired_re.sub("\n\n", existing_css)
    legacy_re = re.compile(
        rf"(?:\r?\n)*[ \t]*/\*\s*clip:{esc}\s*\*/[\s\S]*?(?=(?:\r?\n)*[ \t]*/\*\s*clip:[^\s*]+(?::start)?\s*\*/|\Z)",
    )
    cleaned = legacy_re.sub("\n\n", cleaned)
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
_JS_COMMENT_OR_STR_RE = re.compile(
    r"//[^\n]*|/\*[\s\S]*?\*/|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:\\.|[^`\\])*`"
)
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
    other_paired_re = re.compile(
        r"(?:\r?\n)*[ \t]*/\*\s*clip:([^\s*:]+):start\s*\*/[\s\S]*?/\*\s*clip:\1:end\s*\*/[ \t]*(?:\r?\n)*"
    )
    omitted: list[str] = []

    def _keep_or_omit(match: re.Match[str]) -> str:
        other_id = match.group(1).strip()
        if other_id == clip_id:
            return match.group(0)
        omitted.append(other_id)
        return "\n"

    filtered = other_paired_re.sub(_keep_or_omit, css).strip()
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
new vm.Script("(function(ctx) {\n" + src + "\n})");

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


def _validate_frame_script(script: str) -> str | None:
    src = str(script or "").strip()
    if not src:
        return None
    stripped = _JS_COMMENT_OR_STR_RE.sub(" ", src)
    if _is_uninvoked_wrapper_script(stripped):
        return (
            "Frame `script` is wrapped in an uninvoked function/arrow expression (`(ctx) => { ... }` or `function(ctx) { ... }`), "
            "which evaluates silently and runs nothing under `new Function('ctx', script)`. "
            "Write bare top-level statements directly referencing `ctx`."
        )
    bad = _FORBIDDEN_SCRIPT_RE.search(stripped)
    if bad:
        token = bad.group(0).strip().rstrip("(")
        return (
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
                    return f"JavaScript reference error in `script`: {detail[:240]}"
                return f"JavaScript syntax error in `script`: {detail[:240]}"
        except Exception:
            pass
    return None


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
    no_comments = _HTML_COMMENT_RE.sub("", snippet or "")
    return re.sub(r"\s+", " ", _HTML_TAG_STRIP_RE.sub("", no_comments)).strip()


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
    r"(?:^|;)\s*inset\s*:\s*0(?:px|%|rem|em)?(?:\s+0(?:px|%|rem|em)?){0,3}\s*(?:!important\s*)?(?:;|$)",
    re.I,
)
_CSS_EDGE_ZERO_RES = tuple(
    re.compile(rf"(?:^|;)\s*{edge}\s*:\s*0(?:px|%|rem|em)?\s*(?:!important\s*)?(?:;|$)", re.I)
    for edge in ("top", "right", "bottom", "left")
)
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_VISIBLE_COPY_TAG_RE = re.compile(r"<(?:h[1-4]|p)\b[^>]*>([\s\S]*?)</(?:h[1-4]|p)>", re.I)
_HTML_TAG_STRIP_RE = re.compile(r"<[^>]+>")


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
    cleaned = _CSS_COMMENT_RE.sub("", css)
    has_global = False
    inset_tails: list[str] = []
    for match in _CSS_RULE_RE.finditer(cleaned):
        if not _decl_is_full_stage_inset(match.group(2)):
            continue
        selectors = [s.strip() for s in match.group(1).split(",") if s.strip()]
        for sel in selectors:
            tail = re.split(r"[\s>+~]+", sel)[-1]
            tail = re.sub(r"::?[a-zA-Z0-9_-]+(?:\([^)]*\))?", "", tail).strip()
            if not tail:
                continue
            if re.fullmatch(r"(?:\*|[a-zA-Z0-9_-]+)?\[data-clip-id\]", tail, re.I):
                has_global = True
            inset_tails.append(tail)
    return has_global, inset_tails


_RUNTIME_UNITLESS_VAR_RE = re.compile(
    r"var\(\s*(--(?:clip-t|clip-source-t|clip-p|enter-p|t|duration|progress|frame))\b"
)
_CSS_TIME_CUSTOM_PROP_RE = re.compile(
    r"(--[a-zA-Z0-9_-]+)\s*:\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:ms|s))\s*(?:!important\s*)?(?:;|}|$)",
    re.I,
)
_CSS_MATH_FN_RE = re.compile(r"\b(?:calc|clamp|min|max)\s*\(", re.I)
_CSS_MUL_TIME_LIT_RIGHT_RE = re.compile(r"\*\s*[+-]?(?:\d+\.?\d*|\.\d+)(?:ms|s)(?![a-zA-Z0-9_-])", re.I)
_CSS_MUL_TIME_LIT_LEFT_RE = re.compile(r"(?<![a-zA-Z0-9_-])[+-]?(?:\d+\.?\d*|\.\d+)(?:ms|s)\s*\*", re.I)
_CSS_MUL_VAR_RIGHT_RE = re.compile(r"\*\s*var\(\s*--[a-zA-Z0-9_-]+\s*(?:,[^)]*)?\)")
_CSS_MUL_VAR_LEFT_RE = re.compile(r"var\(\s*--[a-zA-Z0-9_-]+\s*(?:,[^)]*)?\)\s*\*")
_CSS_BARE_TIME_LIT_RE = re.compile(r"(?<![a-zA-Z0-9_-])(\d+\.?\d*|\.\d+)(ms|s)(?![a-zA-Z0-9_-])", re.I)
_CSS_VAR_REF_RE = re.compile(r"var\(\s*(--[a-zA-Z0-9_-]+)\b")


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
    cleaned = _CSS_COMMENT_RE.sub("", css)
    if not _RUNTIME_UNITLESS_VAR_RE.search(cleaned):
        return []
    time_props: dict[str, str] = {}
    for prop, val in _CSS_TIME_CUSTOM_PROP_RE.findall(cleaned):
        time_props.setdefault(prop, val)

    issues: list[str] = []
    seen: set[str] = set()
    for expr in _iter_top_level_css_math_exprs(cleaned):
        rv_m = _RUNTIME_UNITLESS_VAR_RE.search(expr)
        if not rv_m:
            continue
        rv_name = rv_m.group(1)
        check_expr = _CSS_MUL_TIME_LIT_RIGHT_RE.sub(" ", expr)
        check_expr = _CSS_MUL_TIME_LIT_LEFT_RE.sub(" ", check_expr)
        check_expr = _CSS_MUL_VAR_RIGHT_RE.sub(" ", check_expr)
        check_expr = _CSS_MUL_VAR_LEFT_RE.sub(" ", check_expr)

        for tm in _CSS_BARE_TIME_LIT_RE.finditer(check_expr):
            lit = f"{tm.group(1)}{tm.group(2)}"
            sig = f"`var({rv_name})` with `{lit}`"
            if sig not in seen:
                seen.add(sig)
                issues.append(sig)
        if time_props:
            for vm in _CSS_VAR_REF_RE.finditer(check_expr):
                vname = vm.group(1)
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
        stripped = _JS_COMMENT_OR_STR_RE.sub(" ", script)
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
        no_comments = _HTML_COMMENT_RE.sub("", html)
        has_visible_copy = any(
            bool(_HTML_TAG_STRIP_RE.sub("", m.group(1)).strip())
            for m in _VISIBLE_COPY_TAG_RE.finditer(no_comments)
        )
        if has_visible_copy:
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


def _parse_tool_args_lenient(raw_args: str) -> dict[str, Any]:
    text = (raw_args or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError as first_exc:
        repaired = re.sub(r",(\s*[}\]])", r"\1", text)
        out_chars: list[str] = []
        in_str = False
        escaped = False
        for ch in repaired:
            if in_str:
                if escaped:
                    out_chars.append(ch)
                    escaped = False
                elif ch == "\\":
                    out_chars.append(ch)
                    escaped = True
                elif ch == '"':
                    out_chars.append(ch)
                    in_str = False
                elif ch == "\n":
                    out_chars.append("\\n")
                elif ch == "\r":
                    out_chars.append("\\r")
                elif ch == "\t":
                    out_chars.append("\\t")
                else:
                    out_chars.append(ch)
            else:
                if ch == '"':
                    in_str = True
                out_chars.append(ch)
        repaired_text = "".join(out_chars)
        try:
            parsed = json.loads(repaired_text)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            raise first_exc


def _build_director_system_prompt(
    skills_catalog: list[dict[str, Any]],
    pinned_skills: list[str],
    language: str,
    *,
    width: int = 1920,
    height: int = 1080,
    has_image_gen: bool = False,
) -> str:
    loaded_sections: list[str] = []
    skill_index_lines: list[str] = []
    budget_remaining = 9000
    ordered_catalog = sorted(
        skills_catalog,
        key=lambda item: (
            0 if item["name"] == "motion-director" else 1,
            0 if item["name"] in pinned_skills else 1,
            item["name"],
        ),
    )
    for item in ordered_catalog:
        files_note = f" (refs: {', '.join(item['files'])})" if item.get("files") else ""
        skill_index_lines.append(f"- `{item['name']}` [{item['source']}]: {item['description']}{files_note}")
        should_autoload = item["name"] == "motion-director" or item["name"] in pinned_skills
        if should_autoload and budget_remaining > 400:
            doc = read_motion_skill(item["name"])
            if doc.get("ok") and isinstance(doc.get("content"), str):
                content = doc["content"].strip()
                if len(content) > budget_remaining:
                    content = content[:budget_remaining].rstrip() + "\n...(truncated; use read_motion_skill if needed)"
                budget_remaining -= len(content)
                loaded_sections.append(f"### SKILL: {item['name']} (LOADED BY DEFAULT)\n{content}")

    skills_block = "\n".join(skill_index_lines) if skill_index_lines else "- (none)"
    loaded_skills_block = "\n\n" + "\n\n".join(loaded_sections) if loaded_sections else ""

    mx = max(36, int(round(width * 0.05)))
    my = max(24, int(round(height * 0.045)))
    safe_zone = f"canvas {width}x{height}, foreground safe zone x:{mx}..{width - mx}, y:{my}..{height - my}"
    img_cap = (
        "Image generation (`generate_image`) IS configured and available for bespoke sprites/backdrops."
        if has_image_gen
        else "Image generation (`generate_image`) is currently NOT configured (rely on inline SVG/Canvas/CSS or connected media)."
    )
    lang_rule = "Reply concisely in the same language as the user's message."

    return (
        f"You are OpenDirector's interactive **Web Motion Director Agent** ({safe_zone}).\n"
        f"{img_cap} {lang_rule}\n\n"
        f"{WEB_MOTION_CRAFT_CONTRACT}\n"
        f"SKILLS CATALOG:\n{skills_block}{loaded_skills_block}\n"
    )


def _infer_text_language(text: str, fallback: str = "en-US") -> str:
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh-CN"
    if re.search(r"[A-Za-z]", text):
        return "en-US"
    return "zh-CN" if fallback == "zh-CN" else "en-US"


def _infer_user_language(messages: list[dict[str, str]], fallback: str = "en-US") -> str:
    for msg in reversed(messages):
        if isinstance(msg, dict) and msg.get("role") == "user":
            content = str(msg.get("content") or "").strip()
            if content:
                return _infer_text_language(content, fallback=fallback)
    return "zh-CN" if fallback == "zh-CN" else "en-US"


def _bind_registered_asset_slots(web: dict[str, Any], slot_by_url: dict[str, str]) -> dict[str, Any]:
    if not slot_by_url:
        return web
    html = str(web.get("html") or "")
    if not html:
        return web

    def _inject_slot(m: re.Match[str]) -> str:
        full_tag = m.group(0)
        if "data-media-slot=" in full_tag.lower():
            return full_tag
        src_val = m.group(2)
        slot_id = slot_by_url.get(src_val)
        if not slot_id:
            return full_tag
        return f'{m.group(1)} data-media-slot="{slot_id}"{m.group(3)}'

    updated_html = re.sub(
        r'(<img\b[^>]*?\bsrc=["\'])([^"\']+)(["\'][^>]*?>)',
        _inject_slot,
        html,
        flags=re.I,
    )
    if updated_html == html:
        return web
    return {**web, "html": updated_html}


def _execute_director_tool(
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
            if isinstance(args.get(k), str) and args[k].strip():
                norm = _normalize_hex_color(args[k], "")
                if norm:
                    theme[k] = norm
                    changed.append(k)
        if "backgroundGradientTo" in args:
            raw_grad = args.get("backgroundGradientTo")
            if raw_grad is None or (isinstance(raw_grad, str) and not raw_grad.strip()):
                theme.pop("backgroundGradientTo", None)
                changed.append("backgroundGradientTo(cleared)")
            elif isinstance(raw_grad, str):
                norm = _normalize_hex_color(raw_grad, "")
                if norm:
                    theme["backgroundGradientTo"] = norm
                    changed.append("backgroundGradientTo")
        if isinstance(args.get("duration"), (int, float)) and not isinstance(args.get("duration"), bool):
            d = float(args["duration"])
            if 1.0 <= d <= 300.0:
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
                {"ok": False, "error": "`html` must be a non-empty HTML/SVG string containing [data-clip-id] blocks."},
                working_web,
                working_duration,
                False,
                "empty html",
            )
        script_err = _validate_frame_script(raw_script)
        if script_err:
            return (
                {"ok": False, "error": script_err},
                working_web,
                working_duration,
                False,
                "invalid script",
            )
        next_dur = working_duration
        if isinstance(args.get("duration"), (int, float)) and not isinstance(args.get("duration"), bool):
            d = float(args["duration"])
            if 1.0 <= d <= 300.0:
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
            return {"ok": False, "error": "`patches` must be a non-empty list."}, working_web, working_duration, False, "empty patches"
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
        changes_by_id: dict[str, list[str]] = {}

        for patch in patches:
            if not isinstance(patch, dict):
                errors.append("Patch item must be an object.")
                continue
            cid = str(patch.get("id") or "").strip()
            meta = clip_summary_by_id.get(cid)
            if not cid or meta is None:
                if cid:
                    missing.append(cid)
                else:
                    errors.append("Patch item is missing `id`.")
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

            if meta.get("locked") and patch_fields.get("locked") is not False:
                errors.append(
                    f"Clip '{cid}' is locked. Pass `locked: false` to unlock before editing it."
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
                    if not isinstance(v, str) or not v.strip() or any(ch in v for ch in ('"', "'", ";", "{", "}", "\n", "\r", "\t")):
                        field_errors.append(f"'{k}' must be a valid font family string or null")
                    else:
                        candidate[k] = v
                elif k in float_bounds:
                    lo, hi = float_bounds[k]
                    if not isinstance(v, (int, float)) or isinstance(v, bool) or not (v == v):
                        field_errors.append(f"'{k}' must be a number in [{lo}, {hi}] or null")
                    elif float(v) < lo or float(v) > hi:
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
                    if v not in enum_sets[k]:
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

        if not patched:
            if errors:
                return (
                    {"ok": False, "error": errors[0], "errors": errors, "missingIds": missing, "unchangedIds": unchanged},
                    working_web,
                    working_duration,
                    False,
                    "invalid patch",
                )
            if missing:
                return (
                    {"ok": False, "error": f"No matching clips patched. Missing IDs: {missing}", "missingIds": missing},
                    working_web,
                    working_duration,
                    False,
                    "no clips matched",
                )
            return (
                {"ok": False, "error": "Patch produced no effective changes (all supplied values already match current overrides).", "unchangedIds": unchanged},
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
        if errors:
            res_payload["warnings"] = errors
        return res_payload, next_web, working_duration, True, f"{len(patched)} patched"

    if name == "upsert_clip_html":
        cid = _SAFE_ID_RE.sub("-", str(args.get("id") or "").strip())[:80].strip("-")
        snippet = _sanitize_html_fragment(str(args.get("html") or ""))
        if not cid or not snippet:
            return {"ok": False, "error": "`id` and non-empty `html` are required."}, working_web, working_duration, False, "invalid args"
        snippet = _ensure_root_clip_id(snippet, cid)
        remove_set = {str(x).strip() for x in (args.get("removeIds") or []) if str(x).strip()}
        existing_clips = {c["id"]: c for c in _parse_web_clips_summary(working_web, working_duration)}
        locked_targets = sorted(tid for tid in ({cid} | remove_set) if existing_clips.get(tid, {}).get("locked"))
        if locked_targets and not bool(args.get("unlock", False)):
            return (
                {
                    "ok": False,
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
            {"ok": False, "error": "Provide either `find` + `replace` or `css`."},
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
                return {"ok": False, "error": script_err}, working_web, working_duration, False, "invalid script"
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
                return {"ok": False, "error": script_err}, working_web, working_duration, False, "invalid script"
            next_web = sanitize_web_doc({**working_web, "script": next_script})
            return (
                {"ok": True, "mode": "replaced", "scriptChars": len(next_web["script"])},
                next_web,
                working_duration,
                True,
                f"replaced ({len(next_web['script'])} chars)",
            )
        return (
            {"ok": False, "error": "Provide either `find` + `replace` or `script`."},
            working_web,
            working_duration,
            False,
            "invalid args",
        )

    if name == "remove_clips":
        ids = [str(x).strip() for x in (args.get("ids") or []) if str(x).strip()]
        if not ids:
            return {"ok": False, "error": "`ids` must be a non-empty list."}, working_web, working_duration, False, "no ids"
        existing_clips = {c["id"]: c for c in _parse_web_clips_summary(working_web, working_duration)}
        locked_targets = sorted(cid for cid in set(ids) if existing_clips.get(cid, {}).get("locked"))
        if locked_targets and not bool(args.get("unlock", False)):
            return (
                {
                    "ok": False,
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
        next_web = sanitize_web_doc({**working_web, "html": next_html, "css": next_css, "overrides": next_overrides})
        return {"ok": True, "removedIds": sorted(removed), "removedCount": len(removed)}, next_web, working_duration, bool(removed), f"removed {len(removed)}"

    if name == "reorder_clip":
        cid = str(args.get("id") or "").strip()
        pos = str(args.get("position") or "").strip()
        clips = _parse_web_clips_summary(working_web, working_duration)
        target = next((c for c in clips if c["id"] == cid), None)
        if target is None:
            return {"ok": False, "error": f"Clip '{cid}' not found."}, working_web, working_duration, False, "not found"
        if target.get("locked") and not bool(args.get("unlock", False)):
            return (
                {
                    "ok": False,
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
            return {"ok": False, "error": f"Unknown position '{pos}'."}, working_web, working_duration, False, "invalid position"
        next_web = copy.deepcopy(working_web)
        overrides = dict(next_web.get("overrides") or {})
        cur_ov = dict(overrides.get(cid) or {})
        cur_ov["zIndex"] = max(-100, min(1000, next_z))
        overrides[cid] = cur_ov
        next_web["overrides"] = overrides
        next_web = sanitize_web_doc(next_web)
        return {"ok": True, "id": cid, "zIndex": cur_ov["zIndex"]}, next_web, working_duration, True, f"{cid} -> z:{cur_ov['zIndex']}"

    return {"ok": False, "error": f"Unknown tool '{name}'."}, working_web, working_duration, False, "unknown tool"


def _is_openai_api_url(raw: Any) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    parts = urlsplit(text)
    return parts.scheme.lower() in {"http", "https"} and (parts.hostname or "").lower() == "api.openai.com"


def _find_openai_search_config(motion_generation: MotionGeneration, active_config: dict[str, Any]) -> dict[str, Any] | None:
    if _is_openai_api_url(active_config.get("url")) and str(active_config.get("apiKey") or "").strip():
        return active_config
    try:
        cfg_store = getattr(motion_generation, "model_configs", None) or getattr(motion_generation, "configs", None)
        if cfg_store is None:
            return None
        if hasattr(cfg_store, "catalog_snapshot"):
            entries = [private for _public, private in cfg_store.catalog_snapshot()]
        else:
            entries = list(cfg_store.list()) if hasattr(cfg_store, "list") else []
        for item in entries:
            if (
                item.get("kind") == "agent"
                and _is_openai_api_url(item.get("url"))
                and str(item.get("apiKey") or "").strip()
            ):
                return item
    except Exception:
        return None
    return None


def _hash_web_rev(web: dict[str, Any], duration: float) -> str:
    raw = json.dumps(
        {"web": web, "dur": round(float(duration), 3)},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _extract_inspect_defect_keys(result_dict: dict[str, Any]) -> list[str]:
    keys: set[str] = set()
    clip_id = str(result_dict.get("clipId") or "").strip()

    for frame in result_dict.get("frames") or []:
        if not isinstance(frame, dict):
            continue
        clip_obj = frame.get("clip")
        if isinstance(clip_obj, dict) and clip_obj.get("status") in {"clipped_out", "collapsed"}:
            cid = str(clip_obj.get("id") or clip_id or "clip")
            keys.add(f"{clip_obj['status']}:{cid}")
        for tgt in frame.get("targets") or []:
            if isinstance(tgt, dict) and tgt.get("status") in {"clipped_out", "collapsed"}:
                sel = str(tgt.get("selector") or "?")
                keys.add(f"{tgt['status']}:{clip_id or 'stage'}:{sel}")
        for ac in frame.get("activeClips") or []:
            if isinstance(ac, dict) and ac.get("status") in {"clipped_out", "collapsed"}:
                aid = str(ac.get("id") or "?")
                keys.add(f"{ac['status']}:{aid}")

    for err in result_dict.get("runtimeErrors") or []:
        err_s = str(err or "").strip()
        if err_s:
            keys.add(f"runtimeErrors:{err_s[:80]}")

    seam = result_dict.get("seamReport")
    if isinstance(seam, dict):
        s_at = round(float(seam.get("seamAt") or 0.0), 2)
        if seam.get("blankFlashDetected"):
            keys.add(f"blankFlashDetected:{s_at}")
        if seam.get("seamJump"):
            jumped_ids = sorted(
                str(c.get("id") or "?")
                for c in (seam.get("persistingClips") or [])
                if isinstance(c, dict) and c.get("jumped")
            )
            keys.add(f"seamJump:{','.join(jumped_ids[:4]) or s_at}")
        for de in seam.get("doubleExposureClips") or []:
            if isinstance(de, dict) and isinstance(de.get("pair"), list):
                pair_s = "+".join(sorted(str(x) for x in de["pair"]))
                if pair_s:
                    keys.add(f"doubleExposure:{pair_s}")

    leg = result_dict.get("legibility")
    if isinstance(leg, dict):
        if int(leg.get("belowFloorCount") or 0) > 0:
            below_ids = sorted(
                {
                    str(item.get("clipId") or item.get("text") or "?")[:32]
                    for item in (leg.get("belowFloorTexts") or [])
                    if isinstance(item, dict)
                }
            )
            keys.add(f"belowFloorCount:{','.join(below_ids[:4]) or leg['belowFloorCount']}")
        if int(leg.get("textOverflowCount") or 0) > 0:
            keys.add(f"textOverflowCount:{int(leg['textOverflowCount'])}")
        for ov in leg.get("textOverlapPairs") or []:
            if isinstance(ov, dict) and isinstance(ov.get("pair"), list):
                pair_s = "+".join(sorted(str(x) for x in ov["pair"]))
                if pair_s:
                    keys.add(f"textOverlap:{pair_s}")

    ms = result_dict.get("motionSummary")
    if isinstance(ms, dict) and ms.get("isStaticAcrossRange") is True:
        keys.add(f"isStaticAcrossRange:{clip_id or 'stage'}")

    return sorted(keys)


async def stream_motion_director_chat(
    motion_generation: MotionGeneration,
    *,
    messages: list[dict[str, str]],
    model_id: str | None = None,
    thinking: str | None = None,
    language: str = "zh-CN",
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    duration: float = 6.0,
    current_web: dict[str, Any] | None = None,
    selected_element_ids: list[str] | None = None,
    script_error: str | None = None,
    pinned_skills: list[str] | None = None,
    texts: list[dict[str, Any]] | None = None,
    images: list[dict[str, Any]] | None = None,
    videos: list[dict[str, Any]] | None = None,
    audio_titles: list[str] | None = None,
    reference_images: list[dict[str, Any]] | None = None,
    style_apply_layout: bool = True,
    style_directive: str | None = None,
    render_base_url: str | None = None,
    render_headers: dict[str, str] | None = None,
    project_id: str | None = None,
    assets_service: Any | None = None,
    session: str | None = None,
    require_session: bool = False,
) -> AsyncIterator[dict[str, Any]]:
    config = motion_generation._resolve_agent_model(model_id)
    user_lang = _infer_user_language(messages, fallback="en-US")
    registered_turn_assets: dict[str, str] = {}

    modalities = set(config.get("inputModalities") or ("text",))
    effective_thinking = _motion_thinking(config, thinking)
    effective_max_tokens = _motion_max_tokens(config, effective_thinking)

    clean_texts = [
        {"title": str(item.get("title") or "").strip(), "content": str(item.get("content") or "").strip()}
        for item in (texts or [])
        if str(item.get("content") or "").strip()
    ]
    clean_images = [item for item in (images or []) if isinstance(item, dict)]
    clean_videos = [item for item in (videos or []) if isinstance(item, dict)]
    clean_audio = [str(a).strip() for a in (audio_titles or []) if str(a).strip()]
    clean_selected_ids = [str(i).strip() for i in (selected_element_ids or []) if str(i).strip()]
    clean_pinned = [str(s).strip() for s in (pinned_skills or []) if str(s).strip()]

    working_web: dict[str, Any] = sanitize_web_doc(current_web) if isinstance(current_web, dict) else _default_empty_web_doc()
    working_duration = max(1.0, min(300.0, float(duration or 6.0)))

    skills_catalog = discover_motion_skills()
    img_model_cfg = find_image_model_config(
        getattr(motion_generation, "model_configs", None) or getattr(motion_generation, "configs", None)
    )
    system_prompt = _build_director_system_prompt(
        skills_catalog,
        clean_pinned,
        language,
        width=width,
        height=height,
        has_image_gen=img_model_cfg is not None,
    )

    initial_clips = _parse_web_clips_summary(working_web, working_duration)
    theme = working_web.get("theme") or {}
    base_w = int(working_web.get("baseWidth") or width)
    base_h = int(working_web.get("baseHeight") or height)
    is_empty_placeholder_theme = (
        len(initial_clips) == 0
        and str(theme.get("background") or "").upper() in {"", "#0B1120", "#090E1A"}
        and str(theme.get("accentColor") or "").upper() in {"", "#D6A85A"}
    )
    theme_summary = (
        "unset (blank canvas — derive bold ground, ink, and accent colors freely from the subject/brand)"
        if is_empty_placeholder_theme
        else f"bg={theme.get('background')} accent={theme.get('accentColor')} ink={theme.get('textColor')}"
    )
    dim_summary = (
        f"{width}x{height}"
        if (base_w == width and base_h == height)
        else f"stage {base_w}x{base_h} -> export {width}x{height}"
    )
    context_lines = [
        f"[LIVE STUDIO CONTEXT] Canvas: {dim_summary} @ {fps}fps, duration: {working_duration:.1f}s, "
        f"clips: {len(initial_clips)}, hasScript: {bool(str(working_web.get('script') or '').strip())}, "
        f"theme: {theme_summary}.",
    ]
    if script_error and script_error.strip():
        context_lines.append(f"LIVE STAGE SCRIPT ERROR: {script_error.strip()[:400]}")
    if 1 <= len(initial_clips) <= 25:
        digest_lines = []
        for c in initial_clips:
            flags = []
            if c.get("isSimpleText"):
                flags.append("text-editable")
            if c.get("locked"):
                flags.append("locked")
            if c.get("hidden"):
                flags.append("hidden")
            if "mediaIndex" in c:
                flags.append(f"media#{c['mediaIndex']}")
            flag_str = f" [{','.join(flags)}]" if flags else ""
            text_snip = f' "{str(c.get("text") or "")[:40]}"' if c.get("text") else ""
            digest_lines.append(
                f"- {c['id']} ({c['track']}, z:{c['zIndex']}, {c['start']:.1f}-{c['end']:.1f}s){flag_str}: {c['name']}{text_snip}"
            )
        context_lines.append("Current Clips Digest (use directly for simple patch_clips/reorder/remove without calling inspect_scene):\n" + "\n".join(digest_lines))
    if clean_selected_ids:
        sel_names = [
            f"{c['id']} ({c['name']}, {c['track']})"
            for c in initial_clips
            if c["id"] in clean_selected_ids
        ]
        if sel_names:
            context_lines.append(
                f"Currently selected on canvas (advisory — edit only these if user asks about selected item, or edit whole composition if user asks for overall/style/full changes): {', '.join(sel_names)}."
            )
    history = [m for m in messages if m.get("role") in {"user", "assistant"} and str(m.get("content") or "").strip()][-12:]
    if not history:
        raise ProjectError("请输入动效指令后再发送。", status=422, code="motion_empty_message")

    all_history_body = "\n".join(str(m.get("content") or "") for m in history)
    extra_texts = [t for t in clean_texts if t["content"] not in all_history_body]
    if extra_texts:
        context_lines.append(
            "Connected Prompt / Script Text nodes (authoritative creative brief & storyboard instructions from upstream canvas — follow them faithfully; only place explicitly quoted titles/copy on screen, never paste raw prompt instructions onto the stage):\n"
            + "\n".join(
                f"- [{i}] {t['title'] or 'Prompt'}: {t['content'][:4000]}"
                for i, t in enumerate(extra_texts)
            )
        )
    if clean_videos:
        context_lines.append(
            "Connected Video nodes: "
            + ", ".join(
                f"data-media-index={i} ({v.get('title') or f'video-{i}'}, {v.get('width', '?')}x{v.get('height', '?')}, {v.get('durationSeconds', '?')}s)"
                for i, v in enumerate(clean_videos)
            )
        )
    def _load_connected_image_original_bytes(img_entry: dict[str, Any]) -> tuple[bytes | None, str | None]:
        aid_str = str(img_entry.get("assetId") or "").strip()
        if aid_str and project_id and assets_service is not None:
            try:
                stream, _asset = assets_service.open_media(UUID(str(project_id)), UUID(aid_str))
                with stream:
                    data = stream.read(25 * 1024 * 1024 + 1)
                if data and len(data) <= 25 * 1024 * 1024:
                    return data, None
            except Exception as exc:
                logger.debug("connected image assetId read failed (%s): %s", aid_str, exc)
        durl = img_entry.get("dataUrl")
        if isinstance(durl, str) and durl.strip():
            dec = decode_image_data_url(durl)
            if dec is not None:
                return dec[0], None
        return None, "Connected image has no readable original asset or image data."

    if clean_images:
        conn_img_descs: list[str] = []
        for i, img in enumerate(clean_images):
            title = img.get("title") or f"image-{i}"
            dims = f"{img.get('width', '?')}x{img.get('height', '?')}"
            extra_tags: list[str] = []
            c_bytes, _c_err = _load_connected_image_original_bytes(img)
            if c_bytes:
                if is_svg_bytes(c_bytes):
                    c_svg = sanitize_source_svg(c_bytes.decode("utf-8", errors="replace"))
                    if c_svg.get("ok"):
                        extra_tags.append(f"sourceKind=vector_svg, viewBox='{c_svg['viewBox']}'")
                else:
                    try:
                        c_probe = probe_reference_image(c_bytes)
                        dims = f"{c_probe['width']}x{c_probe['height']}"
                        extra_tags.append(
                            f"sourceKind=raster_image, graphicType={c_probe['graphicType']}, "
                            f"sharpness={c_probe['sharpness']}, hasAlpha={'true' if c_probe['hasAlpha'] else 'false'}"
                        )
                        if c_probe.get("removeBackgroundRecommended"):
                            extra_tags.append("removeBackgroundRecommended=true")
                        c_pal = c_probe.get("palette") or []
                        if c_pal:
                            extra_tags.append("palette=[" + ", ".join(c["hex"] for c in c_pal[:4]) + "]")
                    except Exception:
                        pass
            tag_str = f"; {'; '.join(extra_tags)}" if extra_tags else ""
            conn_img_descs.append(f"data-media-index={i} ({title}, {dims}{tag_str})")
        context_lines.append("Connected Image nodes: " + ", ".join(conn_img_descs))
    if clean_audio:
        context_lines.append(f"Connected Audio nodes: {', '.join(clean_audio)}")
    if style_directive and style_directive.strip():
        context_lines.append(
            "Optional Style Direction (apply when creating from scratch or explicitly restyling; do NOT override narrower local edits or a conflicting user brief):\n"
            + style_directive.strip()
        )

    uploaded_refs: list[dict[str, Any]] = []
    for raw_ref in (reference_images or [])[:6]:
        if not isinstance(raw_ref, dict):
            continue
        clean_img = _is_valid_image_data_url(raw_ref.get("imageDataUrl"))
        raw_svg_str = raw_ref.get("svgSource")
        svg_info: dict[str, Any] | None = None
        svg_err: str | None = None
        if isinstance(raw_svg_str, str) and raw_svg_str.strip():
            parsed_svg = sanitize_source_svg(raw_svg_str)
            if parsed_svg.get("ok"):
                svg_info = parsed_svg
            else:
                svg_err = str(parsed_svg.get("error") or "Uploaded SVG could not be used inline.")
        raw_bytes: bytes | None = None
        probe: dict[str, Any] | None = None
        vlm_img: str | None = clean_img
        if clean_img:
            decoded_ref = decode_image_data_url(clean_img)
            if decoded_ref is not None:
                raw_bytes = decoded_ref[0]
                try:
                    probe = probe_reference_image(raw_bytes)
                except Exception:
                    probe = None
                if "image" in modalities:
                    try:
                        vlm_img = prepare_vlm_preview_data_url(raw_bytes, clean_img)
                    except Exception:
                        vlm_img = clean_img
        if clean_img or svg_info is not None:
            ref_name = str(raw_ref.get("name") or "").strip()[:120]
            uploaded_refs.append({
                "index": len(uploaded_refs),
                "name": ref_name,
                "clean_img": clean_img,
                "raw_bytes": raw_bytes,
                "probe": probe,
                "vlm_img": vlm_img,
                "svg_info": svg_info,
                "svg_error": svg_err,
            })

    if uploaded_refs:
        mode_note = (
            "Adapt visual grammar (palette roles, typography, materials, lighting) and spatial structure where it fits the new subject."
            if style_apply_layout
            else "Adapt palette roles, typography, materials, and lighting ONLY (style-only mode; design fresh layout structure for the new subject)."
        )
        ref_lines: list[str] = []
        has_any_svg = False
        has_any_raster = False
        for item in uploaded_refs:
            idx_i = item["index"]
            item_svg = item["svg_info"]
            item_probe = item["probe"]
            item_svg_err = item["svg_error"]
            meta_parts: list[str] = []
            if item["name"]:
                meta_parts.append(f"name='{item['name']}'")
            if item_svg is not None:
                has_any_svg = True
                svg_w = item_svg["width"]
                svg_h = item_svg["height"]
                svg_aspect = float(item_svg["aspect"])
                meta_parts.append("sourceKind=vector_svg")
                meta_parts.append(f"{svg_w}x{svg_h}, aspect {svg_aspect:.2f}:1 {item_svg['orientation']}")
                meta_parts.append(f"viewBox='{item_svg['viewBox']}', elements={item_svg['elementCount']}")
                pal = item_svg.get("palette") or (item_probe.get("palette") if item_probe else []) or []
                if pal:
                    pal_str = ", ".join(f"{c['hex']}({c['coveragePct']}%)" for c in pal[:5])
                    meta_parts.append(f"palette=[{pal_str}]")
                meta_parts.append("recommendedChannels=[svg, mount, mockup_reference]")
            elif item_probe is not None:
                has_any_raster = True
                ref_w = int(item_probe["width"])
                ref_h = int(item_probe["height"])
                ratio = ref_w / max(1, ref_h)
                orient = str(item_probe["orientation"])
                meta_parts.append("sourceKind=raster_image")
                meta_parts.append(f"{ref_w}x{ref_h}, aspect {ratio:.2f}:1 {orient}")
                meta_parts.append(
                    f"graphicType={item_probe['graphicType']}, sharpness={item_probe['sharpness']}, "
                    f"hasAlpha={'true' if item_probe['hasAlpha'] else 'false'}"
                )
                if item_probe.get("removeBackgroundRecommended"):
                    meta_parts.append("removeBackgroundRecommended=true")
                pal = item_probe.get("palette") or []
                if pal:
                    pal_str = ", ".join(
                        f"{c['hex']}({c['coveragePct']}%{' bg' if c.get('isBackgroundCandidate') else ''})"
                        for c in pal[:5]
                    )
                    meta_parts.append(f"palette=[{pal_str}]")
                recs = item_probe.get("recommendedChannels") or []
                if recs:
                    meta_parts.append(f"recommendedChannels=[{', '.join(recs)}]")
                if item_svg_err:
                    meta_parts.append(f"svgFallback='{item_svg_err}'")
            elif item_svg_err:
                meta_parts.append(f"svgFallback='{item_svg_err}'")
            ref_lines.append(f"  - source='uploaded:{idx_i}' ({'; '.join(meta_parts)})")

        rule_parts: list[str] = []
        if has_any_svg:
            rule_parts.append(
                "For vector_svg entries, call prepare_reference_asset(mode='svg', source='uploaded:i') for exact original vector paths."
            )
        if has_any_raster:
            rule_parts.append(
                "For raster_image entries, preserve original pixels via prepare_reference_asset(mode='mount', source='uploaded:i', removeBackground=true/false) — never hand-redraw a raster logo as rough SVG paths."
            )
        if len(uploaded_refs) > 1:
            rule_parts.append(
                "For multi-reference image synthesis, pass generate_image(useReferenceImage=true, referenceSources=['uploaded:0', 'uploaded:1', ...])."
            )
        header = (
            f"Attached Reference Assets ({len(uploaded_refs)} item(s); 'uploaded' aliases 'uploaded:0'): "
            f"{mode_note}"
            + (f" {' '.join(rule_parts)}" if rule_parts else "")
        )
        context_lines.append(header + "\n" + "\n".join(ref_lines))

    context_block = "\n".join(context_lines)

    chat_messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]

    for idx, msg in enumerate(history):
        role = msg["role"]
        text_body = str(msg["content"]).strip()
        is_last_user = idx == len(history) - 1 and role == "user"
        if is_last_user:
            combined_text = f"{context_block}\n\nUSER REQUEST:\n{text_body}"
            image_parts: list[dict[str, Any]] = []
            if "image" in modalities:
                for item in uploaded_refs:
                    if item["vlm_img"]:
                        image_parts.append({"type": "image_url", "image_url": {"url": item["vlm_img"]}})
                for visual in [*clean_videos[:2], *clean_images[:2]][:2]:
                    data_url = _is_valid_image_data_url(visual.get("dataUrl"))
                    if data_url:
                        image_parts.append({"type": "image_url", "image_url": {"url": data_url}})
            if image_parts:
                chat_messages.append({"role": "user", "content": [{"type": "text", "text": combined_text}, *image_parts]})
            else:
                chat_messages.append({"role": "user", "content": combined_text})
        else:
            chat_messages.append({"role": role, "content": text_body})

    total_tool_calls = 0
    web_updated = False
    inflight_tools: dict[str, str] = {}
    large_inspect_entries: list[tuple[int, str | None, frozenset[str], int]] = []
    inspect_frames_msg_indices: list[int] = []
    filmstrip_msg_indices: list[int] = []
    inspect_cache: dict[str, tuple[dict[str, Any], list[tuple[str, str]]]] = {}
    inspect_session = MotionInspectSession()
    web_rev_hash = _hash_web_rev(working_web, working_duration)
    seen_defect_revisions: dict[str, set[str]] = {}

    render_media_bindings: list[dict[str, Any]] = []
    for idx, img in enumerate(clean_images):
        entry_id = str(img.get("id") or f"img-{idx}")
        asset_id = str(img.get("assetId") or "").strip() or None
        src = str(img.get("src") or img.get("dataUrl") or "").strip()
        render_media_bindings.append(
            {
                "id": entry_id,
                "kind": "image",
                "title": str(img.get("title") or ""),
                "src": src,
                **({"assetId": asset_id} if asset_id else {}),
                **({"mimeType": img.get("mimeType")} if img.get("mimeType") else {}),
            }
        )
    for idx, vid in enumerate(clean_videos):
        entry_id = str(vid.get("id") or f"vid-{idx}")
        asset_id = str(vid.get("assetId") or "").strip() or None
        src = str(vid.get("src") or "").strip()
        render_media_bindings.append(
            {
                "id": entry_id,
                "kind": "video",
                "title": str(vid.get("title") or ""),
                "src": src,
                **({"assetId": asset_id} if asset_id else {}),
                **({"mimeType": vid.get("mimeType")} if vid.get("mimeType") else {}),
            }
        )

    finished_with_text = False
    executed_tool_summaries: list[str] = []
    last_clean_state: tuple[dict[str, Any], float] | None = (
        (copy.deepcopy(working_web), working_duration) if initial_clips else None
    )
    last_inspected_rev_hash: str | None = None
    had_inspect_in_turn = False
    inspect_calls_this_turn = 0
    try:
        for _step in range(MAX_AGENT_STEPS):
            steps_remaining_after = MAX_AGENT_STEPS - 1 - _step
            payload = chat_payload(
                config,
                chat_messages,
                thinking=effective_thinking,
                max_tokens=effective_max_tokens,
                reserve_reasoning=True,
            )
            payload["tools"] = MOTION_DIRECTOR_TOOLS
            payload["tool_choice"] = "auto"

            assistant_msg: dict[str, Any] | None = None
            step_text_chunks: list[str] = []
            early_started_ids: set[str] = set()

            async for event in motion_generation.chat.stream(config, payload):
                etype = event.get("type")
                if etype == "thinking":
                    yield {"type": "thinking"}
                elif etype == "tool_call_delta":
                    tc_id = str(event.get("id") or "")
                    tc_name = str(event.get("name") or "")
                    tc_chars = int(event.get("chars") or 0)
                    if tc_id and tc_name:
                        if tc_id not in early_started_ids:
                            early_started_ids.add(tc_id)
                            inflight_tools[tc_id] = tc_name
                            yield {"type": "tool_start", "id": tc_id, "name": tc_name, "arguments": {}}
                        elif tc_chars > 0:
                            size_label = f"{tc_chars / 1000:.1f} KB" if tc_chars >= 1000 else f"{tc_chars} B"
                            yield {"type": "tool_progress", "id": tc_id, "name": tc_name, "summary": size_label}
                elif etype == "delta" and isinstance(event.get("text"), str):
                    step_text_chunks.append(event["text"])
                    yield {"type": "delta", "text": event["text"]}
                elif etype == "assistant_message":
                    assistant_msg = event.get("message")

            if assistant_msg is None:
                assistant_msg = {"role": "assistant", "content": "".join(step_text_chunks) or None}

            tool_calls = assistant_msg.get("tool_calls") or []
            if not tool_calls:
                finished_with_text = True
                break

            chat_messages.append(assistant_msg)
            pending_primary_filmstrips: list[tuple[str, str]] = []
            pending_secondary_filmstrips: list[tuple[str, str]] = []
            step_large_inspect_entries: list[tuple[int, str | None, frozenset[str], int]] = []
            step_inspect_frames_indices: list[int] = []

            prepared_calls: list[dict[str, Any]] = []
            for idx_call, call in enumerate(tool_calls):
                call_id = str(call.get("id") or f"call-{total_tool_calls + idx_call + 1}")
                fn = call.get("function") or {}
                fn_name = str(fn.get("name") or "").strip()
                raw_args = str(fn.get("arguments") or "{}")
                try:
                    parsed_args = _parse_tool_args_lenient(raw_args)
                    prepared_calls.append({
                        "call_id": call_id,
                        "fn_name": fn_name,
                        "raw_args": raw_args,
                        "parsed_args": parsed_args,
                        "parse_error": None,
                    })
                except json.JSONDecodeError:
                    prepared_calls.append({
                        "call_id": call_id,
                        "fn_name": fn_name,
                        "raw_args": raw_args,
                        "parsed_args": None,
                        "parse_error": True,
                    })

            def _parse_uploaded_ref_index(src_norm: str) -> tuple[int | None, str | None]:
                if src_norm == "uploaded":
                    return 0, None
                if src_norm.startswith("uploaded:"):
                    idx_raw = src_norm.split(":", 1)[1].strip()
                    if not idx_raw.isdigit():
                        return None, f"Invalid reference source '{src_norm}'. Expected 'uploaded', 'uploaded:0'..'uploaded:5', or 'image:0'..'image:7'."
                    u_idx = int(idx_raw)
                    if u_idx < 0 or u_idx > 5:
                        return None, f"Reference index out of range in '{src_norm}'. Supported range: uploaded:0..uploaded:5."
                    return u_idx, None
                return None, None

            def _resolve_reference_source_bytes(source_spec: Any) -> tuple[bytes | None, str | None]:
                src = str(source_spec or "uploaded").strip().lower() or "uploaded"
                if src == "uploaded" or src.startswith("uploaded:"):
                    u_idx, parse_err = _parse_uploaded_ref_index(src)
                    if parse_err:
                        return None, parse_err
                    if not uploaded_refs:
                        return (
                            None,
                            "No uploaded reference image is attached in this turn. "
                            "Use source='image:0' to reference a connected canvas image node.",
                        )
                    if u_idx is None or u_idx >= len(uploaded_refs):
                        return (
                            None,
                            f"Uploaded reference '{src}' not found ({len(uploaded_refs)} uploaded reference(s) attached: uploaded:0..uploaded:{len(uploaded_refs) - 1}).",
                        )
                    entry_bytes = uploaded_refs[u_idx].get("raw_bytes")
                    if entry_bytes is not None:
                        return entry_bytes, None
                    return None, f"Uploaded reference 'uploaded:{u_idx}' has no readable raster image bytes."
                if src.startswith("image:"):
                    idx_raw = src.split(":", 1)[1].strip()
                    if not idx_raw.isdigit():
                        return None, f"Invalid reference source '{source_spec}'. Expected 'uploaded', 'uploaded:0'..'uploaded:5', or 'image:0'..'image:7'."
                    img_idx = int(idx_raw)
                    if img_idx < 0 or img_idx > 7:
                        return None, f"Reference index out of range in '{source_spec}'. Supported range: image:0..image:7."
                    if img_idx >= len(clean_images):
                        return None, f"Connected image '{src}' not found ({len(clean_images)} connected image(s) available)."
                    img_entry = clean_images[img_idx]
                    c_bytes, c_err = _load_connected_image_original_bytes(img_entry)
                    if c_bytes is not None:
                        return c_bytes, None
                    return None, c_err or f"Connected image '{src}' has no readable image data or registered project asset."
                return None, f"Invalid reference source '{source_spec}'. Expected 'uploaded', 'uploaded:0'..'uploaded:5', or 'image:0'..'image:7'."

            def _resolve_reference_svg_text(source_spec: Any) -> tuple[str | None, str | None]:
                src = str(source_spec or "uploaded").strip().lower() or "uploaded"
                if src == "uploaded" or src.startswith("uploaded:"):
                    u_idx, parse_err = _parse_uploaded_ref_index(src)
                    if parse_err:
                        return None, parse_err
                    if not uploaded_refs:
                        return (
                            None,
                            "No uploaded reference file is attached in this turn. "
                            "Use source='image:0' to reference a connected canvas image node.",
                        )
                    if u_idx is None or u_idx >= len(uploaded_refs):
                        return (
                            None,
                            f"Uploaded reference '{src}' not found ({len(uploaded_refs)} uploaded reference(s) attached: uploaded:0..uploaded:{len(uploaded_refs) - 1}).",
                        )
                    u_entry = uploaded_refs[u_idx]
                    if u_entry["svg_info"] is not None:
                        return str(u_entry["svg_info"]["svgMarkup"]), None
                    if u_entry["svg_error"]:
                        return None, str(u_entry["svg_error"])
                    if u_entry["raw_bytes"] is not None:
                        return (
                            None,
                            f"Attached reference 'uploaded:{u_idx}' is a raster image, not a native `.svg` file. "
                            "Never trace or redraw raster logos as rough SVG paths — use "
                            f"prepare_reference_asset(mode='mount', source='uploaded:{u_idx}', removeBackground=true/false) to display "
                            "the original pixels intact with clip-path/mask reveals, procedural guide lines, "
                            "and lighting, or generate_image(useReferenceImage=true) for styled mockups.",
                        )
                    return None, f"Uploaded reference 'uploaded:{u_idx}' has no SVG markup."
                if src.startswith("image:"):
                    idx_raw = src.split(":", 1)[1].strip()
                    if not idx_raw.isdigit():
                        return None, f"Invalid reference source '{source_spec}'. Expected 'uploaded', 'uploaded:0'..'uploaded:5', or 'image:0'..'image:7'."
                    img_idx = int(idx_raw)
                    if img_idx < 0 or img_idx > 7:
                        return None, f"Reference index out of range in '{source_spec}'. Supported range: image:0..image:7."
                    if img_idx >= len(clean_images):
                        return None, f"Connected image '{src}' not found ({len(clean_images)} connected image(s) available)."
                    img_entry = clean_images[img_idx]
                    aid_str = str(img_entry.get("assetId") or "").strip()
                    if aid_str and project_id and assets_service is not None:
                        try:
                            stream, _asset = assets_service.open_media(UUID(str(project_id)), UUID(aid_str))
                            with stream:
                                data = stream.read(320_000)
                            if is_svg_bytes(data):
                                return data.decode("utf-8", errors="replace"), None
                        except Exception:
                            logger.warning("connected_image_svg_read_failed")
                            return None, f"Failed to load connected image '{src}' asset."
                    return (
                        None,
                        f"Connected image '{src}' is a raster image, not a native `.svg` file. "
                        "Use prepare_reference_asset(mode='mount', source='" + src + "') to keep its original pixels intact.",
                    )
                return None, f"Invalid reference source '{source_spec}'. Expected 'uploaded', 'uploaded:0'..'uploaded:5', or 'image:0'..'image:7'."

            async def _run_prepare_reference_asset(p_args: dict[str, Any]) -> tuple[dict[str, Any], str]:
                mode = str(p_args.get("mode") or "").strip().lower()
                if mode not in {"mount", "svg"}:
                    return {
                        "ok": False,
                        "error": "`mode` must be 'mount' (raster images) or 'svg' (uploaded/connected `.svg` files).",
                    }, "invalid mode"
                try:
                    if mode == "svg":
                        src_spec = p_args.get("source")
                        src_norm = str(src_spec or "uploaded").strip().lower() or "uploaded"
                        u_idx, _ = _parse_uploaded_ref_index(src_norm)
                        if u_idx is not None and 0 <= u_idx < len(uploaded_refs) and uploaded_refs[u_idx]["svg_info"] is not None:
                            res = dict(uploaded_refs[u_idx]["svg_info"])
                            summ = f"svg · {res.get('elementCount', 0)} els · {res.get('width')}x{res.get('height')}"
                            return res, summ
                        svg_text, err = await asyncio.to_thread(_resolve_reference_svg_text, src_spec)
                        if err or not svg_text:
                            return {
                                "ok": False,
                                "recommendedAction": "mount",
                                "error": err or "No SVG source available.",
                            }, "not an svg"
                        res = await asyncio.to_thread(sanitize_source_svg, svg_text)
                        summ = (
                            f"svg · {res.get('elementCount', 0)} els · {res.get('width')}x{res.get('height')}"
                            if res.get("ok")
                            else str(res.get("error") or "invalid svg")[:80]
                        )
                        return res, summ

                    ref_bytes, err = await asyncio.to_thread(_resolve_reference_source_bytes, p_args.get("source"))
                    if err or not ref_bytes:
                        return {"ok": False, "error": err or "Reference image unavailable."}, "missing reference"
                    remove_bg = bool(p_args.get("removeBackground", False))
                    session_kwargs = (
                        {"session": session, "require_session": require_session}
                        if (require_session or session is not None)
                        else {}
                    )
                    res = await asyncio.to_thread(
                        persist_reference_image_bytes,
                        ref_bytes,
                        remove_background=remove_bg,
                        project_id=project_id,
                        assets_service=assets_service,
                        **session_kwargs,
                    )
                    bg_tag = " · bg-removed" if res.get("backgroundRemoved") else ""
                    alpha_tag = " · alpha" if res.get("hasAlpha") and not bg_tag else ""
                    summ = (
                        f"mount · {res.get('width')}x{res.get('height')}{bg_tag}{alpha_tag}"
                        if res.get("ok")
                        else "mount failed"
                    )
                    return res, summ
                except Exception as exc:
                    logger.warning("prepare_reference_asset.failed: %s", exc)
                    return {"ok": False, "error": "Failed to prepare reference asset."}, "prepare failed"

            async def _run_generate_image_tool(p_args: dict[str, Any]) -> tuple[dict[str, Any], str]:
                use_ref = bool(p_args.get("useReferenceImage", False))
                ref_images: list[bytes] | None = None
                if use_ref:
                    raw_sources = p_args.get("referenceSources")
                    single_source = p_args.get("referenceSource")
                    resolved_bytes: list[bytes] = []
                    if isinstance(raw_sources, list) and len(raw_sources) > 0:
                        for src_entry in raw_sources[:6]:
                            rb, err = await asyncio.to_thread(_resolve_reference_source_bytes, src_entry)
                            if err or not rb:
                                return {"ok": False, "error": err or "Reference image unavailable."}, "missing reference"
                            resolved_bytes.append(rb)
                    elif isinstance(single_source, str) and single_source.strip().lower() == "uploaded:all":
                        resolved_bytes = [
                            item["raw_bytes"] for item in uploaded_refs if item.get("raw_bytes") is not None
                        ]
                        if not resolved_bytes:
                            return {
                                "ok": False,
                                "error": "No uploaded reference image is attached in this turn.",
                            }, "missing reference"
                    elif single_source is not None and str(single_source).strip():
                        rb, err = await asyncio.to_thread(_resolve_reference_source_bytes, single_source)
                        if err or not rb:
                            return {"ok": False, "error": err or "Reference image unavailable."}, "missing reference"
                        resolved_bytes.append(rb)
                    else:
                        resolved_bytes = [
                            item["raw_bytes"] for item in uploaded_refs if item.get("raw_bytes") is not None
                        ]
                        if not resolved_bytes:
                            return {
                                "ok": False,
                                "error": "No uploaded reference image is attached in this turn. Use referenceSource='image:0' to reference a connected canvas image node.",
                            }, "missing reference"
                    ref_images = resolved_bytes
                img_cfg = find_image_model_config(
                    getattr(motion_generation, "model_configs", None) or getattr(motion_generation, "configs", None),
                    require_edit=use_ref,
                )
                session_kwargs = (
                    {"session": session, "require_session": require_session}
                    if (require_session or session is not None)
                    else {}
                )
                res = await generate_motion_image(
                    str(p_args.get("prompt") or ""),
                    config=img_cfg,
                    size=str(p_args.get("size") or "1024x1024"),
                    transparent=bool(p_args.get("transparent", False)),
                    reference_images=ref_images,
                    project_id=project_id,
                    assets_service=assets_service,
                    **session_kwargs,
                )
                ref_tag = f" · ref×{res['usedReferenceCount']}" if res.get("usedReferenceCount") else ""
                summ = (
                    f"{res.get('model')} · {res.get('size')}{ref_tag}"
                    if res.get("ok")
                    else "image gen failed"
                )
                return res, summ

            _PARALLEL_IO_TOOLS = frozenset({"web_search", "generate_image", "read_motion_skill", "prepare_reference_asset"})
            parallel_results: dict[str, tuple[dict[str, Any], str]] = {}
            valid_parallel = [
                item for item in prepared_calls
                if item["parse_error"] is None and item["fn_name"] in _PARALLEL_IO_TOOLS
            ]
            if len(valid_parallel) >= 2 and all(
                item["parse_error"] is not None or item["fn_name"] in _PARALLEL_IO_TOOLS
                for item in prepared_calls
            ):
                for item in valid_parallel:
                    if item["call_id"] not in early_started_ids:
                        inflight_tools[item["call_id"]] = item["fn_name"]
                        yield {"type": "tool_start", "id": item["call_id"], "name": item["fn_name"], "arguments": item["parsed_args"]}
                    else:
                        yield {"type": "tool_progress", "id": item["call_id"], "name": item["fn_name"], "arguments": item["parsed_args"]}

                async def _run_parallel_io(item: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
                    fn_n = item["fn_name"]
                    p_args = item["parsed_args"]
                    if fn_n == "web_search":
                        q = str(p_args.get("query") or "").strip()
                        max_res = p_args.get("maxResults")
                        oai_cfg = _find_openai_search_config(motion_generation, config)
                        res = await run_web_search(
                            q,
                            language=_infer_text_language(q, fallback=user_lang),
                            max_results=int(max_res) if isinstance(max_res, int) and not isinstance(max_res, bool) else 5,
                            openai_config=oai_cfg,
                        )
                        prov = str(res.get("provider") or "web")
                        n_hits = len(res.get("results") or [])
                        summ = f"{n_hits} sources · {prov}" if res.get("ok") else str(res.get("error") or "search failed")[:80]
                        return item["call_id"], res, summ
                    if fn_n == "generate_image":
                        res, summ = await _run_generate_image_tool(p_args)
                        return item["call_id"], res, summ
                    if fn_n == "prepare_reference_asset":
                        res, summ = await _run_prepare_reference_asset(p_args)
                        return item["call_id"], res, summ
                    sk_name = str(p_args.get("name") or "").strip()
                    sk_file = str(p_args.get("file") or "").strip() or None
                    res = read_motion_skill(sk_name, sk_file)
                    summ = f"{res['name']} ({res['file']})" if res.get("ok") else "read skill failed"
                    return item["call_id"], res, summ

                gathered = await asyncio.gather(*(_run_parallel_io(it) for it in valid_parallel))
                for cid_g, res_g, summ_g in gathered:
                    parallel_results[cid_g] = (res_g, summ_g)

            for item in prepared_calls:
                call_id = item["call_id"]
                fn_name = item["fn_name"]
                raw_args = item["raw_args"]
                if item["parse_error"]:
                    if call_id not in early_started_ids:
                        yield {"type": "tool_start", "id": call_id, "name": fn_name, "arguments": {"raw": raw_args[:400]}}
                    inflight_tools.pop(call_id, None)
                    err_res = {"ok": False, "error": "Invalid JSON arguments."}
                    yield {"type": "tool_end", "id": call_id, "name": fn_name, "status": "failed", "summary": "Invalid JSON arguments", "result": json.dumps(err_res, ensure_ascii=False)}
                    chat_messages.append({"role": "tool", "tool_call_id": call_id, "content": json.dumps(err_res, ensure_ascii=False)})
                    total_tool_calls += 1
                    continue

                parsed_args = item["parsed_args"]

                if call_id in parallel_results:
                    result_dict, summary = parallel_results[call_id]
                    mutated = False
                else:
                    ui_args = parsed_args
                    if fn_name == "replace_composition":
                        ui_args = {
                            "duration": parsed_args.get("duration"),
                            "theme": parsed_args.get("theme"),
                            "htmlChars": len(str(parsed_args.get("html") or "")),
                            "cssChars": len(str(parsed_args.get("css") or "")),
                            "hasScript": bool(str(parsed_args.get("script") or "").strip()),
                        }
                    elif fn_name == "upsert_clip_html":
                        ui_args = {
                            "id": parsed_args.get("id"),
                            "htmlChars": len(str(parsed_args.get("html") or "")),
                            "hasCss": bool(str(parsed_args.get("css") or "").strip()),
                        }
                    elif fn_name == "patch_css":
                        if isinstance(parsed_args.get("find"), str) and parsed_args.get("find"):
                            ui_args = {
                                "mode": "patch",
                                "findChars": len(str(parsed_args.get("find") or "")),
                                "replaceChars": len(str(parsed_args.get("replace") or "")),
                            }
                        else:
                            ui_args = {
                                "mode": "replace",
                                "cssChars": len(str(parsed_args.get("css") or "")),
                            }
                    elif fn_name == "inspect_frames":
                        ui_args = {
                            k: parsed_args.get(k)
                            for k in (
                                "clipId",
                                "targets",
                                "times",
                                "frameIndices",
                                "includeImage",
                                "mode",
                                "range",
                                "count",
                                "seamAt",
                                "mobilePreview",
                            )
                            if parsed_args.get(k) is not None
                        }
                    elif fn_name == "patch_script":
                        if isinstance(parsed_args.get("find"), str) and parsed_args.get("find"):
                            ui_args = {
                                "mode": "patch",
                                "findChars": len(str(parsed_args.get("find") or "")),
                                "replaceChars": len(str(parsed_args.get("replace") or "")),
                            }
                        else:
                            ui_args = {
                                "mode": "replace",
                                "scriptChars": len(str(parsed_args.get("script") or "")),
                            }

                    if call_id not in early_started_ids:
                        inflight_tools[call_id] = fn_name
                        yield {"type": "tool_start", "id": call_id, "name": fn_name, "arguments": ui_args}
                    else:
                        yield {"type": "tool_progress", "id": call_id, "name": fn_name, "arguments": ui_args}

                    if fn_name == "web_search":
                        q = str(parsed_args.get("query") or "").strip()
                        max_res = parsed_args.get("maxResults")
                        oai_search_cfg = _find_openai_search_config(motion_generation, config)
                        result_dict = await run_web_search(
                            q,
                            language=_infer_text_language(q, fallback=user_lang),
                            max_results=int(max_res) if isinstance(max_res, int) and not isinstance(max_res, bool) else 5,
                            openai_config=oai_search_cfg,
                        )
                        mutated = False
                        prov = str(result_dict.get("provider") or "web")
                        n_hits = len(result_dict.get("results") or [])
                        summary = f"{n_hits} sources · {prov}" if result_dict.get("ok") else str(result_dict.get("error") or "search failed")[:80]
                    elif fn_name == "generate_image":
                        result_dict, summary = await _run_generate_image_tool(parsed_args)
                        mutated = False
                    elif fn_name == "prepare_reference_asset":
                        result_dict, summary = await _run_prepare_reference_asset(parsed_args)
                        mutated = False
                    elif fn_name == "inspect_frames":
                        want_img = ("image" in modalities) and bool(parsed_args.get("includeImage", True))
                        req_clip_id = str(parsed_args.get("clipId") or "").strip() or None
                        req_targets = parsed_args.get("targets") if isinstance(parsed_args.get("targets"), list) else None
                        req_times = parsed_args.get("times") if isinstance(parsed_args.get("times"), list) else None
                        req_fi = parsed_args.get("frameIndices") if isinstance(parsed_args.get("frameIndices"), list) else None
                        req_mode = str(parsed_args.get("mode") or "").strip().lower() or None
                        req_range = parsed_args.get("range") if isinstance(parsed_args.get("range"), list) else None
                        raw_cnt = parsed_args.get("count")
                        req_count = raw_cnt if isinstance(raw_cnt, int) and not isinstance(raw_cnt, bool) else None
                        raw_seam = parsed_args.get("seamAt")
                        req_seam_at = (
                            float(raw_seam)
                            if isinstance(raw_seam, (int, float)) and not isinstance(raw_seam, bool)
                            else None
                        )
                        req_mobile_preview = bool(parsed_args.get("mobilePreview", False))
                        cache_key = hashlib.sha256(
                            json.dumps(
                                {
                                    "rev": web_rev_hash,
                                    "w": width,
                                    "h": height,
                                    "fps": fps,
                                    "clipId": req_clip_id,
                                    "targets": req_targets,
                                    "times": req_times,
                                    "frameIndices": req_fi,
                                    "mode": req_mode,
                                    "range": req_range,
                                    "count": req_count,
                                    "seamAt": req_seam_at,
                                    "mobilePreview": req_mobile_preview,
                                    "img": want_img,
                                },
                                sort_keys=True,
                                ensure_ascii=False,
                            ).encode("utf-8")
                        ).hexdigest()
                        cached_hit = inspect_cache.get(cache_key)
                        if cached_hit is not None:
                            cached_res, sheets = cached_hit
                            result_dict = copy.deepcopy(cached_res)
                            result_dict["cached"] = True
                        else:
                            cancel_ev = threading.Event()
                            try:
                                result_dict = await asyncio.to_thread(
                                    inspect_web_motion_frames,
                                    web=working_web,
                                    width=width,
                                    height=height,
                                    fps=fps,
                                    duration=working_duration,
                                    clip_id=req_clip_id,
                                    targets=req_targets,
                                    times=req_times,
                                    frame_indices=req_fi,
                                    include_image=want_img,
                                    mode=req_mode,
                                    time_range=req_range,
                                    count=req_count,
                                    seam_at=req_seam_at,
                                    mobile_preview=req_mobile_preview,
                                    chrome_session=inspect_session,
                                    media_bindings=render_media_bindings,
                                    base_url=render_base_url,
                                    extra_headers=render_headers,
                                    project_id=project_id,
                                    assets_service=assets_service,
                                    cancel_event=cancel_ev,
                                )
                            except asyncio.CancelledError:
                                cancel_ev.set()
                                raise
                            filmstrip_url = result_dict.pop("filmstripDataUrl", None)
                            filmstrip_label = result_dict.pop("filmstripLabel", None)
                            mobile_url = result_dict.pop("mobileFilmstripDataUrl", None)
                            mobile_label = result_dict.pop("mobileFilmstripLabel", None)
                            sheets = []
                            if filmstrip_url:
                                sheets.append((str(filmstrip_label or "Frame filmstrip"), str(filmstrip_url)))
                            if mobile_url:
                                sheets.append((str(mobile_label or "Mobile 360px legibility sheet"), str(mobile_url)))
                            if result_dict.get("ok"):
                                if len(inspect_cache) >= 12:
                                    inspect_cache.pop(next(iter(inspect_cache)))
                                inspect_cache[cache_key] = (copy.deepcopy(result_dict), list(sheets))

                        if result_dict.get("ok"):
                            had_inspect_in_turn = True
                            last_inspected_rev_hash = web_rev_hash
                            if cached_hit is None:
                                inspect_calls_this_turn += 1
                            if not (result_dict.get("runtimeErrors") or []):
                                last_clean_state = (copy.deepcopy(working_web), working_duration)
                            if inspect_calls_this_turn >= 2 and steps_remaining_after > 2:
                                result_dict["inspectionBudgetNote"] = (
                                    f"Already ran {inspect_calls_this_turn} frame inspections this turn — "
                                    "batch remaining genuine defects into ONE focused edit pass and wrap up rather than micro-tweaking."
                                )
                            cur_defects = _extract_inspect_defect_keys(result_dict)
                            persisted_findings: list[str] = []
                            for dk in cur_defects:
                                prior_revs = seen_defect_revisions.get(dk)
                                if prior_revs and any(r != web_rev_hash for r in prior_revs):
                                    persisted_findings.append(dk)
                                seen_defect_revisions.setdefault(dk, set()).add(web_rev_hash)
                            if persisted_findings:
                                result_dict["persistedFindings"] = persisted_findings[:10]

                        mutated = False
                        if sheets and ("image" in modalities):
                            result_dict["filmstripAttached"] = True
                            pending_primary_filmstrips.append(sheets[0])
                            if len(sheets) >= 2:
                                result_dict["mobileFilmstripAttached"] = True
                                pending_secondary_filmstrips.append(sheets[1])

                        n_frames = len(result_dict.get("frames") or [])
                        eff_mode_lbl = str(result_dict.get("mode") or req_mode or "overview")
                        err_cnt = len(result_dict.get("runtimeErrors") or [])
                        cached_tag = " · cached" if cached_hit is not None else ""
                        if result_dict.get("ok"):
                            if eff_mode_lbl == "seam":
                                s_at = (result_dict.get("seamReport") or {}).get("seamAt")
                                head = f"seam@{float(s_at):.1f}s" if s_at is not None else "seam"
                            elif eff_mode_lbl == "range":
                                fr_list = result_dict.get("frames") or []
                                head = (
                                    f"range {float(fr_list[0]['time']):.1f}–{float(fr_list[-1]['time']):.1f}s"
                                    if len(fr_list) >= 2
                                    else "range"
                                )
                            elif eff_mode_lbl == "mobile":
                                head = "mobile 360px"
                            else:
                                head = str(result_dict.get("clipId") or "stage")
                            summary = f"{head} · {n_frames}f{cached_tag}" + (f" · {err_cnt} err" if err_cnt else "")
                        else:
                            summary = str(result_dict.get("error") or "inspect failed")[:80]
                    else:
                        result_dict, working_web, working_duration, mutated, summary = _execute_director_tool(
                            fn_name,
                            parsed_args,
                            working_web=working_web,
                            working_duration=working_duration,
                            selected_ids=clean_selected_ids,
                            connected_texts=clean_texts,
                            connected_images=clean_images,
                            connected_videos=clean_videos,
                            audio_titles=clean_audio,
                            language=language,
                        )
                if steps_remaining_after <= 2 and fn_name in {
                    "replace_composition",
                    "upsert_clip_html",
                    "patch_css",
                    "patch_script",
                    "patch_clips",
                    "inspect_frames",
                }:
                    if steps_remaining_after == 2:
                        result_dict["turnBudgetNote"] = "2 tool steps remaining: batch final fixes and verify cleanly."
                    elif steps_remaining_after == 1:
                        result_dict["turnBudgetNote"] = (
                            "1 tool step remaining: verify or apply one safe fix; do NOT start unverified refactors."
                        )
                    else:
                        result_dict["turnBudgetNote"] = "Final tool step reached for this turn."

                total_tool_calls += 1
                ok = bool(result_dict.get("ok"))
                executed_tool_summaries.append(f"{fn_name}: {'ok' if ok else 'failed'} ({summary})")
                result_json = json.dumps(result_dict, ensure_ascii=False)
                max_tool_chars = (
                    120000
                    if fn_name == "inspect_scene"
                    else (
                        40000
                        if fn_name == "prepare_reference_asset"
                        else (
                            36000
                            if fn_name == "read_motion_skill"
                            else (28000 if fn_name == "inspect_frames" else 16000)
                        )
                    )
                )
                tool_msg_content = result_json[:max_tool_chars] + "...(truncated)" if len(result_json) > max_tool_chars else result_json

                inflight_tools.pop(call_id, None)
                yield {
                    "type": "tool_end",
                    "id": call_id,
                    "name": fn_name,
                    "status": "complete" if ok else "failed",
                    "summary": summary,
                    "result": result_json[:4000],
                }

                if (
                    fn_name in {"generate_image", "prepare_reference_asset"}
                    and ok
                    and isinstance(result_dict, dict)
                    and result_dict.get("assetId")
                    and result_dict.get("url")
                ):
                    reg_aid = str(result_dict["assetId"])
                    reg_url = str(result_dict["url"])
                    reg_slot = str(result_dict.get("slotId") or f"motion-asset-{reg_aid[:12]}")
                    reg_title = str(result_dict.get("name") or reg_slot)
                    registered_turn_assets[reg_url] = reg_slot
                    if not any(b.get("id") == reg_slot for b in render_media_bindings):
                        render_media_bindings.append(
                            {
                                "id": reg_slot,
                                "assetId": reg_aid,
                                "kind": "image",
                                "title": reg_title,
                                "src": reg_url,
                            }
                        )
                    yield {
                        "type": "asset_registered",
                        "slotId": reg_slot,
                        "assetId": reg_aid,
                        "url": reg_url,
                        "title": reg_title,
                        "mimeType": "image/png",
                        "width": result_dict.get("width"),
                        "height": result_dict.get("height"),
                    }

                if mutated:
                    if registered_turn_assets:
                        working_web = _bind_registered_asset_slots(working_web, registered_turn_assets)
                    web_updated = True
                    web_rev_hash = _hash_web_rev(working_web, working_duration)
                    inspect_cache.clear()
                    yield {
                        "type": "web_update",
                        "web": working_web,
                        "duration": working_duration,
                    }

                inspect_scene_scope: tuple[str | None, frozenset[str], int] | None = None
                if fn_name == "inspect_scene" and ok and isinstance(parsed_args, dict) and bool(parsed_args.get("includeSource", False)):
                    req_clip_id = str(parsed_args.get("clipId") or "").strip() or None
                    raw_secs = parsed_args.get("sections")
                    req_secs = (
                        frozenset(
                            str(s).strip().lower()
                            for s in raw_secs
                            if str(s).strip().lower() in {"html", "css", "script"}
                        )
                        if isinstance(raw_secs, list) and raw_secs
                        else frozenset({"html", "css", "script"})
                    )
                    if not req_secs:
                        req_secs = frozenset({"html", "css", "script"})
                    raw_off = parsed_args.get("scriptOffset")
                    req_off = int(raw_off) if isinstance(raw_off, int) and not isinstance(raw_off, bool) and raw_off >= 0 else 0
                    inspect_scene_scope = (req_clip_id, req_secs, req_off)

                if fn_name == "replace_composition" and ok and (large_inspect_entries or step_large_inspect_entries):
                    for old_idx, _, _, _ in (*large_inspect_entries, *step_large_inspect_entries):
                        if 0 <= old_idx < len(chat_messages) and chat_messages[old_idx].get("role") == "tool":
                            chat_messages[old_idx]["content"] = json.dumps(
                                {"ok": True, "note": "Superseded by newer `replace_composition` call."},
                                ensure_ascii=False,
                            )
                    large_inspect_entries.clear()
                    step_large_inspect_entries.clear()
                elif inspect_scene_scope is not None and large_inspect_entries:
                    req_clip_id, req_secs, req_off = inspect_scene_scope
                    kept_entries: list[tuple[int, str | None, frozenset[str], int]] = []
                    for entry in large_inspect_entries:
                        old_idx, old_clip_id, old_secs, old_off = entry
                        overlap_secs = req_secs & old_secs
                        same_scope_overlap = (
                            req_clip_id == old_clip_id
                            and bool(overlap_secs)
                            and (req_off == old_off or "script" not in overlap_secs)
                        )
                        full_covers_clip = req_clip_id is None and old_clip_id is not None and old_secs <= req_secs
                        if same_scope_overlap or full_covers_clip:
                            if 0 <= old_idx < len(chat_messages) and chat_messages[old_idx].get("role") == "tool":
                                chat_messages[old_idx]["content"] = json.dumps(
                                    {"ok": True, "note": "Superseded by newer `inspect_scene` call."},
                                    ensure_ascii=False,
                                )
                        else:
                            kept_entries.append(entry)
                    large_inspect_entries = kept_entries

                if fn_name in {"inspect_frames", "replace_composition"} and ok and inspect_frames_msg_indices:
                    for old_idx in inspect_frames_msg_indices:
                        if 0 <= old_idx < len(chat_messages) and chat_messages[old_idx].get("role") == "tool":
                            chat_messages[old_idx]["content"] = json.dumps(
                                {"ok": True, "note": f"Superseded by newer `{fn_name}` call."},
                                ensure_ascii=False,
                            )
                    inspect_frames_msg_indices.clear()

                chat_messages.append({"role": "tool", "tool_call_id": call_id, "content": tool_msg_content})
                if inspect_scene_scope is not None and len(tool_msg_content) > 4000:
                    step_large_inspect_entries.append((len(chat_messages) - 1, *inspect_scene_scope))
                elif fn_name == "inspect_frames" and ok:
                    step_inspect_frames_indices.append(len(chat_messages) - 1)

            if step_large_inspect_entries:
                large_inspect_entries.extend(step_large_inspect_entries)
            if step_inspect_frames_indices:
                inspect_frames_msg_indices.extend(step_inspect_frames_indices)

            all_pending_filmstrips = [*pending_primary_filmstrips, *pending_secondary_filmstrips]
            if all_pending_filmstrips and ("image" in modalities):
                for old_idx in filmstrip_msg_indices:
                    if 0 <= old_idx < len(chat_messages) and chat_messages[old_idx].get("role") == "user":
                        chat_messages[old_idx]["content"] = "[Previous frame inspection filmstrip superseded.]"
                filmstrip_msg_indices.clear()
                attached_sheets = all_pending_filmstrips[:2]
                omitted_sheets = max(0, len(all_pending_filmstrips) - 2)
                caption = (
                    "Rendered frame inspection sheet(s) from the preceding inspect_frames call(s): "
                    + "; ".join(lbl for lbl, _ in attached_sheets)
                )
                if uploaded_refs:
                    caption += (
                        " Check visual fidelity against the attached reference image(s) "
                        "(palette, mood, and—when recreating an attached subject—its natural proportions)."
                    )
                if omitted_sheets > 0:
                    caption += f" ({omitted_sheets} additional sheet(s) omitted due to 2-image per-step cap)."
                parts: list[dict[str, Any]] = [{"type": "text", "text": caption}]
                for _lbl, data_url in attached_sheets:
                    parts.append({"type": "image_url", "image_url": {"url": data_url}})
                chat_messages.append({"role": "user", "content": parts})
                filmstrip_msg_indices.append(len(chat_messages) - 1)

        rollback_error_note: str | None = None
        rollback_error_raw: str | None = None
        did_rollback = False
        if (
            web_updated
            and had_inspect_in_turn
            and web_rev_hash != last_inspected_rev_hash
            and str(working_web.get("script") or "").strip()
        ):
            probe_t = round(max(0.0, min(working_duration, working_duration * 0.5)), 2)
            probe_cancel = threading.Event()
            try:
                probe_res = await asyncio.to_thread(
                    inspect_web_motion_frames,
                    web=working_web,
                    width=width,
                    height=height,
                    fps=fps,
                    duration=working_duration,
                    times=[probe_t],
                    include_image=False,
                    chrome_session=inspect_session,
                    media_bindings=render_media_bindings,
                    base_url=render_base_url,
                    extra_headers=render_headers,
                    project_id=project_id,
                    assets_service=assets_service,
                    cancel_event=probe_cancel,
                )
            except asyncio.CancelledError:
                probe_cancel.set()
                raise
            except Exception:
                probe_res = {"ok": False}

            if probe_res.get("ok"):
                probe_errs = probe_res.get("runtimeErrors") or []
                if probe_errs:
                    err_txt = str(probe_errs[0])[:220]
                    rollback_error_raw = err_txt
                    if last_clean_state is not None:
                        did_rollback = True
                        working_web, working_duration = last_clean_state
                        web_rev_hash = _hash_web_rev(working_web, working_duration)
                        yield {
                            "type": "web_update",
                            "web": working_web,
                            "duration": working_duration,
                        }
                        rollback_error_note = (
                            f"The last unverified script edit threw a runtime error ({err_txt}) and was "
                            "automatically rolled back to the previous verified clean composition."
                        )
                    else:
                        rollback_error_note = (
                            f"Final check detected a runtime script error ({err_txt}); "
                            "no prior verified composition was available to roll back to."
                        )

        if rollback_error_note and finished_with_text:
            if user_lang == "zh-CN":
                warn_line = (
                    f"\n\n> 注意：最后一次未验收的脚本修改触发了运行时错误（{rollback_error_raw}），已自动回滚到上一版已验收的正常版本。"
                    if did_rollback
                    else f"\n\n> 注意：最终检查检测到脚本运行时错误（{rollback_error_raw}）；当前没有可回滚的历史验收版本，请检查或继续修复脚本。"
                )
            else:
                warn_line = f"\n\n> Note: {rollback_error_note}"
            yield {"type": "delta", "text": warn_line}

        if not finished_with_text:
            synth_prompt = (
                "Tool step limit reached for this turn. Do NOT call any tools. "
                "Concisely report what was actually completed based on the tool receipts above, "
                "what remains unverified or unfinished, and suggested next steps."
            )
            if rollback_error_note:
                synth_prompt += f" IMPORTANT: {rollback_error_note} State this clearly and honestly."
            synth_messages = [
                *chat_messages,
                {"role": "user", "content": synth_prompt},
            ]
            synth_text_chunks: list[str] = []
            try:
                synth_payload = chat_payload(
                    config,
                    synth_messages,
                    thinking=effective_thinking,
                    max_tokens=min(effective_max_tokens, 4096),
                    reserve_reasoning=True,
                )
                async for event in motion_generation.chat.stream(config, synth_payload):
                    if event.get("type") == "delta" and isinstance(event.get("text"), str):
                        synth_text_chunks.append(event["text"])
                        yield {"type": "delta", "text": event["text"]}
            except Exception:
                logger.warning("motion_director_chat.final_synthesis_failed", exc_info=True)
            if not "".join(synth_text_chunks).strip():
                receipt_lines = "; ".join(executed_tool_summaries[-6:])
                fallback_msg = (
                    f"已达到本轮最大工具步数（{MAX_AGENT_STEPS} 步），"
                    + ("已将已完成的修改同步到画布。" if web_updated else "画布未发生变更。")
                    + (f"\n执行回执：{receipt_lines}" if receipt_lines else "")
                    if user_lang == "zh-CN"
                    else f"Reached the per-turn tool step limit ({MAX_AGENT_STEPS} steps). "
                    + ("Completed edits have been synced to the canvas." if web_updated else "No canvas edits were committed.")
                    + (f"\nReceipts: {receipt_lines}" if receipt_lines else "")
                )
                yield {"type": "delta", "text": fallback_msg}

        yield {
            "type": "done",
            "modelId": config["id"],
            "modelName": config["modelId"],
            "toolCount": total_tool_calls,
            "webUpdated": web_updated,
            "sceneUpdated": web_updated,
        }
    except ProjectError:
        summary = "request failed"
        for stale_id, stale_name in list(inflight_tools.items()):
            yield {"type": "tool_end", "id": stale_id, "name": stale_name, "status": "failed", "summary": summary}
        inflight_tools.clear()
        raise
    except Exception:
        logger.exception("motion_director_chat.failed")
        summary = "request failed"
        for stale_id, stale_name in list(inflight_tools.items()):
            yield {"type": "tool_end", "id": stale_id, "name": stale_name, "status": "failed", "summary": summary}
        inflight_tools.clear()
        raise
    finally:
        inspect_session.close()
