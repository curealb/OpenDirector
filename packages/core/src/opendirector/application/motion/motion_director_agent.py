from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
from pathlib import Path
import re
import threading
from typing import Any, AsyncIterator
from uuid import UUID

from opendirector.application.motion.motion_generation import (
    MotionGeneration,
    _is_valid_image_data_url,
    _motion_max_tokens,
    _motion_thinking,
)
from opendirector.application.motion.motion_reference_assets import (
    decode_image_data_url,
    is_svg_bytes,
    persist_reference_image_bytes,
    prepare_vlm_preview_data_url,
    probe_reference_image,
    sanitize_source_svg,
)
from opendirector.application.motion.motion_skills import (
    discover_motion_skills,
    read_motion_skill,
)
from opendirector.application.motion.motion_web_render import (
    MotionInspectSession,
    inspect_web_motion_frames,
)
from opendirector.domain.projects import ProjectError
from opendirector.integrations.chat_completions import chat_payload
from opendirector.integrations.motion_image_gen import (
    find_image_model_config,
    generate_motion_image,
)
from opendirector.integrations.web_search import (
    is_openai_api_url,
    run_web_fetch,
    run_web_search,
)
from opendirector.application.motion.motion_web_edit import (
    VALID_WEB_ENTER,
    VALID_WEB_EXIT,
    VALID_WEB_LOOP,
    _default_empty_web_doc,
    _parse_web_clips_summary,
    execute_motion_edit,
    sanitize_web_doc,
)

logger = logging.getLogger(__name__)

MAX_AGENT_STEPS = 12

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
            "description": "Search the live web on demand for verified real-world facts, open-source projects, technical documentation, scientific details, dates, or statistics. Returns ranked titles, URLs, and snippets. When the user already provides a URL or `github.com/<owner>/<repo>` path, or when a search result URL needs deeper reading, call `web_fetch` instead of guessing.",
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
            "name": "web_fetch",
            "description": "Fetch and read a specific public HTTP(S) web page or `github.com/<owner>/<repo>` repository/file URL as clean Markdown (including GitHub repository metadata and README). Call directly whenever the user provides a URL or repository address, or to inspect a specific page returned by `web_search`.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Public HTTP(S) URL or `github.com/<owner>/<repo>` path to fetch."},
                    "maxChars": {"type": "integer", "minimum": 500, "maximum": 24000, "description": "Optional maximum characters of cleaned Markdown content to return (default 8000)."},
                },
                "required": ["url"],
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



_is_openai_api_url = is_openai_api_url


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

            async def _run_web_search_tool(p_args: dict[str, Any]) -> tuple[dict[str, Any], str]:
                q = str(p_args.get("query") or "").strip()
                max_res = p_args.get("maxResults")
                res = await run_web_search(
                    q,
                    language=_infer_text_language(q, fallback=user_lang),
                    max_results=int(max_res) if isinstance(max_res, int) and not isinstance(max_res, bool) else 5,
                    active_config=config,
                )
                prov = str(res.get("provider") or "web")
                n_hits = len(res.get("results") or [])
                summ = f"{n_hits} sources · {prov}" if res.get("ok") else "search failed"
                return res, summ

            async def _run_web_fetch_tool(p_args: dict[str, Any]) -> tuple[dict[str, Any], str]:
                target_url = str(p_args.get("url") or "").strip()
                max_ch = p_args.get("maxChars")
                res = await run_web_fetch(
                    target_url,
                    max_chars=int(max_ch) if isinstance(max_ch, int) and not isinstance(max_ch, bool) else 8000,
                    active_config=config,
                )
                prov = str(res.get("provider") or "web")
                n_chars = len(str(res.get("content") or ""))
                summ = f"{n_chars} chars · {prov}" if res.get("ok") else "fetch failed"
                return res, summ

            _PARALLEL_IO_TOOLS = frozenset({"web_search", "web_fetch", "generate_image", "read_motion_skill", "prepare_reference_asset"})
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
                        res, summ = await _run_web_search_tool(p_args)
                        return item["call_id"], res, summ
                    if fn_n == "web_fetch":
                        res, summ = await _run_web_fetch_tool(p_args)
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
                        result_dict, summary = await _run_web_search_tool(parsed_args)
                        mutated = False
                    elif fn_name == "web_fetch":
                        result_dict, summary = await _run_web_fetch_tool(parsed_args)
                        mutated = False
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
                        result_dict, working_web, working_duration, mutated, summary = execute_motion_edit(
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
                            else (32000 if fn_name == "web_fetch" else (28000 if fn_name == "inspect_frames" else 16000))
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
