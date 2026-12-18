from __future__ import annotations

import base64
from collections import deque
from io import BytesIO
import logging
import math
import re
from typing import Any
from uuid import uuid4
import xml.etree.ElementTree as ET

from PIL import Image, ImageChops, ImageStat

from opendirector.domain.creation.assets import AssetProvenance
from opendirector.domain.projects import ProjectError
from opendirector.integrations.motion_image_gen import (
    _normalize_png_bytes,
    _register_generated_project_asset,
)

logger = logging.getLogger(__name__)

_MAX_DATA_URL_CHARS = 16_000_000
_MAX_DECODED_IMAGE_BYTES = 12 * 1024 * 1024
_MAX_SOURCE_SVG_CHARS = 32_000
_DATA_URL_RE = re.compile(
    r"^data:(image/(?:png|jpe?g|webp|gif));base64,([A-Za-z0-9+/=\s]+)$",
    re.I,
)
_XML_DECL_OR_DOCTYPE_RE = re.compile(
    r"<\?xml[\s\S]*?\?>|<!DOCTYPE[\s\S]*?>|<!--[\s\S]*?-->",
    re.I,
)
_SVG_HEX_RE = re.compile(r"#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![0-9a-fA-F])")
_SVG_NUM_RE = re.compile(r"([+-]?(?:\d+\.?\d*|\.\d+))")
_UNSAFE_SVG_TAGS = frozenset({
    "script",
    "foreignobject",
    "iframe",
    "object",
    "embed",
    "meta",
    "link",
    "audio",
    "video",
    "image",
})
_SVG_GEOMETRY_TAGS = frozenset({
    "path",
    "circle",
    "ellipse",
    "rect",
    "polygon",
    "polyline",
    "line",
    "text",
    "tspan",
    "use",
})
_UNSAFE_CSS_URL_RE = re.compile(r"url\(\s*['\"]?\s*(?!#)[^)]+\)", re.I)
_UNSAFE_CSS_EXPR_RE = re.compile(r"(?:javascript\s*:|expression\s*\(|@import\b)", re.I)


def _detect_raster_mime(raw: bytes) -> str | None:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def is_svg_bytes(raw: bytes | None) -> bool:
    if not raw or len(raw) > _MAX_SOURCE_SVG_CHARS * 2:
        return False
    head = raw[:512].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if head.startswith(b"<svg"):
        return True
    if head.startswith(b"<?xml") or head.startswith(b"<!--") or head.startswith(b"<!doctype"):
        return b"<svg" in raw[:4096].lower()
    return False


def decode_image_data_url(data_url: str | None) -> tuple[bytes, str] | None:
    if not isinstance(data_url, str):
        return None
    cleaned = data_url.strip()
    if not cleaned or len(cleaned) > _MAX_DATA_URL_CHARS:
        return None
    match = _DATA_URL_RE.match(cleaned)
    if not match:
        return None
    declared_mime = match.group(1).lower()
    if declared_mime == "image/jpg":
        declared_mime = "image/jpeg"
    b64_body = re.sub(r"\s+", "", match.group(2))
    if not b64_body:
        return None
    try:
        raw = base64.b64decode(b64_body, validate=True)
    except Exception:
        return None
    if not raw or len(raw) > _MAX_DECODED_IMAGE_BYTES:
        return None
    detected = _detect_raster_mime(raw)
    if detected is None:
        return None
    return raw, detected or declared_mime


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def _rgb_to_cmyk(rgb: tuple[int, int, int]) -> list[int]:
    r, g, b = rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0
    k = 1.0 - max(r, g, b)
    if k >= 1.0 - 1e-9:
        return [0, 0, 0, 100]
    inv = 1.0 / (1.0 - k)
    c = int(round((1.0 - r - k) * inv * 100.0))
    m = int(round((1.0 - g - k) * inv * 100.0))
    y = int(round((1.0 - b - k) * inv * 100.0))
    ki = int(round(k * 100.0))
    return [max(0, min(100, c)), max(0, min(100, m)), max(0, min(100, y)), max(0, min(100, ki))]


def _hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    body = hex_str.lstrip("#")
    if len(body) == 3:
        body = "".join(ch * 2 for ch in body)
    return int(body[0:2], 16), int(body[2:4], 16), int(body[4:6], 16)


def _rgb_dist_sq(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    dr = a[0] - b[0]
    dg = a[1] - b[1]
    db = a[2] - b[2]
    return dr * dr + dg * dg + db * db


def _hist_percentile(hist: list[int], pct: float) -> float:
    total = sum(hist)
    if total <= 0:
        return 0.0
    target = total * pct
    acc = 0
    for val, cnt in enumerate(hist):
        acc += cnt
        if acc >= target:
            return float(val)
    return 255.0


def _hist_top_mean(hist: list[int], top_fraction: float, *, min_val: int = 0) -> float:
    total = sum(hist[min_val:])
    if total <= 0:
        return 0.0
    take = max(1, int(math.ceil(total * top_fraction)))
    rem = take
    weighted = 0.0
    for val in range(len(hist) - 1, min_val - 1, -1):
        cnt = hist[val]
        if cnt <= 0:
            continue
        use = cnt if cnt < rem else rem
        weighted += val * use
        rem -= use
        if rem <= 0:
            break
    return weighted / take


def _estimate_foreground_luminance(rgba: Image.Image) -> float:
    work = rgba.copy()
    if max(work.width, work.height) > 128:
        work.thumbnail((128, 128), Image.Resampling.BILINEAR)
    raw = work.tobytes()
    lum_sum = 0.0
    count = 0
    for i in range(0, len(raw), 4):
        if raw[i + 3] >= 64:
            lum_sum += 0.299 * raw[i] + 0.587 * raw[i + 1] + 0.114 * raw[i + 2]
            count += 1
    if count == 0:
        return 128.0
    return lum_sum / count


def _vlm_backdrop_rgba(avg_lum: float) -> tuple[int, int, int, int]:
    return (30, 34, 43, 255) if avg_lum >= 175.0 else (244, 245, 247, 255)


def _detect_uniform_border_color(
    rgba: Image.Image,
    tolerance: int = 24,
) -> tuple[tuple[int, int, int] | None, float]:
    w, h = rgba.size
    if w < 3 or h < 3:
        return None, 0.0
    raw = rgba.tobytes()
    border_colors: list[tuple[int, int, int]] = []
    border_total = 0
    for x in range(w):
        for y in (0, h - 1):
            off = (y * w + x) * 4
            border_total += 1
            if raw[off + 3] >= 200:
                border_colors.append((raw[off], raw[off + 1], raw[off + 2]))
    for y in range(1, h - 1):
        for x in (0, w - 1):
            off = (y * w + x) * 4
            border_total += 1
            if raw[off + 3] >= 200:
                border_colors.append((raw[off], raw[off + 1], raw[off + 2]))
    if not border_colors or border_total == 0:
        return None, 0.0

    buckets: dict[tuple[int, int, int], list[tuple[int, int, int]]] = {}
    for col in border_colors:
        key = (col[0] >> 4, col[1] >> 4, col[2] >> 4)
        buckets.setdefault(key, []).append(col)
    best_group = max(buckets.values(), key=len)
    bg_r = sum(c[0] for c in best_group) // len(best_group)
    bg_g = sum(c[1] for c in best_group) // len(best_group)
    bg_b = sum(c[2] for c in best_group) // len(best_group)

    tol_sq = tolerance * tolerance
    matching = sum(1 for col in border_colors if _rgb_dist_sq(col, (bg_r, bg_g, bg_b)) <= tol_sq)
    return (bg_r, bg_g, bg_b), matching / border_total


def probe_reference_image(raw_bytes: bytes) -> dict[str, Any]:
    with Image.open(BytesIO(raw_bytes)) as opened:
        orig_w, orig_h = int(opened.width), int(opened.height)
        if orig_w <= 0 or orig_h <= 0 or orig_w * orig_h > 25_000_000:
            raise ValueError("Reference image dimensions are invalid or exceed the 25 MP pixel limit.")
        rgba = opened.convert("RGBA")

    aspect = round(orig_w / max(1, orig_h), 3)
    orientation = "landscape" if aspect > 1.12 else ("portrait" if aspect < 0.89 else "square")
    min_alpha, _max_alpha = rgba.getchannel("A").getextrema()
    has_alpha = bool(min_alpha < 250)

    if max(orig_w, orig_h) > 256:
        sharp_im = rgba.copy()
        sharp_im.thumbnail((256, 256), Image.Resampling.BILINEAR)
    else:
        sharp_im = rgba

    if has_alpha:
        fg_lum = _estimate_foreground_luminance(sharp_im)
        bg_rgba = _vlm_backdrop_rgba(fg_lum)
        bg = Image.new("RGBA", sharp_im.size, bg_rgba)
        gray = Image.alpha_composite(bg, sharp_im).convert("L")
    else:
        gray = sharp_im.convert("L")

    aw, ah = gray.size
    gray_hist = gray.histogram()
    p02 = _hist_percentile(gray_hist, 0.02)
    p98 = _hist_percentile(gray_hist, 0.98)
    lum_range = max(0.0, p98 - p02)

    if lum_range < 10.0 or aw < 4 or ah < 4:
        sharpness = "sharp"
    else:
        gx1 = ImageChops.difference(gray.crop((1, 0, aw, ah)), gray.crop((0, 0, aw - 1, ah)))
        gy1 = ImageChops.difference(gray.crop((0, 1, aw, ah)), gray.crop((0, 0, aw, ah - 1)))
        h1_x = gx1.histogram()
        h1_y = gy1.histogram()
        h1 = [h1_x[i] + h1_y[i] for i in range(256)]

        top_g1_all = _hist_top_mean(h1, 0.005)
        active_pixels = sum(h1[4:])
        top_g1_active = _hist_top_mean(h1, 0.10, min_val=4) if active_pixels >= 8 else top_g1_all
        eff_g1 = max(top_g1_all, top_g1_active)
        norm_g1 = eff_g1 / max(24.0, lum_range)

        if aw > 6 and ah > 6:
            gx3 = ImageChops.difference(gray.crop((3, 0, aw, ah)), gray.crop((0, 0, aw - 3, ah)))
            gy3 = ImageChops.difference(gray.crop((0, 3, aw, ah)), gray.crop((0, 0, aw, ah - 3)))
            h3_x = gx3.histogram()
            h3_y = gy3.histogram()
            h3 = [h3_x[i] + h3_y[i] for i in range(256)]
            top_g3_all = _hist_top_mean(h3, 0.005)
            active3 = sum(h3[4:])
            top_g3_active = _hist_top_mean(h3, 0.10, min_val=4) if active3 >= 8 else top_g3_all
            eff_g3 = max(top_g3_all, top_g3_active, 1.0)
            tightness = min(1.0, eff_g1 / eff_g3)
        else:
            tightness = 1.0

        if norm_g1 < 0.21 or (norm_g1 < 0.28 and tightness < 0.54):
            sharpness = "soft_or_blurry"
        elif norm_g1 >= 0.42 and tightness >= 0.65:
            sharpness = "sharp"
        else:
            sharpness = "medium"

    if max(sharp_im.width, sharp_im.height) > 160:
        pal_im = sharp_im.copy()
        pal_im.thumbnail((160, 160), Image.Resampling.BILINEAR)
    else:
        pal_im = sharp_im

    pw, ph = pal_im.size
    pal_raw = pal_im.tobytes()
    opaque_rgb = bytearray()
    border_opaque: list[tuple[int, int, int]] = []
    border_total = 0
    border_transparent = 0

    for y in range(ph):
        row_off = y * pw * 4
        is_tb = y == 0 or y == ph - 1
        for x in range(pw):
            idx = row_off + x * 4
            r, g, b, a = pal_raw[idx], pal_raw[idx + 1], pal_raw[idx + 2], pal_raw[idx + 3]
            if a >= 128:
                opaque_rgb.append(r)
                opaque_rgb.append(g)
                opaque_rgb.append(b)
            if is_tb or x == 0 or x == pw - 1:
                border_total += 1
                if a < 128:
                    border_transparent += 1
                else:
                    border_opaque.append((r, g, b))

    n_opaque = len(opaque_rgb) // 3
    palette: list[dict[str, Any]] = []
    graphic_type = "flat_graphic"

    if n_opaque > 0:
        opaque_strip = Image.frombytes("RGB", (n_opaque, 1), bytes(opaque_rgb))
        q8 = opaque_strip.quantize(colors=8, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
        q8_rgb = q8.convert("RGB")
        diff_stat = ImageStat.Stat(ImageChops.difference(opaque_strip, q8_rgb))
        recon_mae = sum(diff_stat.mean) / 3.0

        exact_colors = opaque_strip.getcolors(maxcolors=4096)
        raw_clusters: list[tuple[int, tuple[int, int, int]]] = []
        if exact_colors is not None:
            raw_clusters = [(int(cnt), (int(col[0]), int(col[1]), int(col[2]))) for cnt, col in exact_colors]
        else:
            q24 = opaque_strip.quantize(colors=24, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
            pal_bytes = q24.getpalette() or []
            q_counts = q24.getcolors(maxcolors=256) or []
            for cnt, pidx in q_counts:
                base = int(pidx) * 3
                if base + 2 < len(pal_bytes):
                    raw_clusters.append(
                        (int(cnt), (int(pal_bytes[base]), int(pal_bytes[base + 1]), int(pal_bytes[base + 2])))
                    )

        raw_clusters.sort(key=lambda item: item[0], reverse=True)

        merge_sq = 28 * 28
        merged: list[list[Any]] = []
        for cnt, rgb in raw_clusters:
            matched_cluster = None
            for cl in merged:
                if _rgb_dist_sq(cl[1], rgb) < merge_sq:
                    matched_cluster = cl
                    break
            if matched_cluster is not None:
                matched_cluster[0] += cnt
            else:
                merged.append([cnt, rgb])

        merged.sort(key=lambda item: item[0], reverse=True)
        top5 = merged[:5]
        top5_coverage = sum(cl[0] for cl in top5) / max(1, n_opaque)

        border_mostly_transparent = border_total > 0 and (border_transparent / border_total) >= 0.45
        for cnt, rgb in top5:
            cov_pct = round(100.0 * cnt / n_opaque, 1)
            if cov_pct < 0.5 and len(palette) >= 1:
                continue
            is_bg = False
            if not border_mostly_transparent and border_total > 0:
                bg_matches = sum(1 for brgb in border_opaque if _rgb_dist_sq(brgb, rgb) <= merge_sq)
                if bg_matches / border_total >= 0.35:
                    is_bg = True
            palette.append(
                {
                    "hex": _rgb_to_hex(rgb),
                    "rgb": [rgb[0], rgb[1], rgb[2]],
                    "cmyk": _rgb_to_cmyk(rgb),
                    "coveragePct": cov_pct,
                    "isBackgroundCandidate": is_bg,
                }
            )

        if recon_mae <= 8.5 and top5_coverage >= 0.78:
            graphic_type = "flat_graphic"
        elif recon_mae >= 14.5 or (recon_mae >= 10.0 and top5_coverage < 0.62) or (
            exact_colors is None and recon_mae >= 9.5 and top5_coverage < 0.75
        ):
            graphic_type = "photographic"
        else:
            graphic_type = "illustrated_or_rich"

    _border_rgb, border_uniform_ratio = _detect_uniform_border_color(pal_im, tolerance=24)
    has_uniform_border_bg = (not has_alpha) and border_uniform_ratio >= 0.60
    remove_bg_recommended = bool(
        has_uniform_border_bg
        and graphic_type == "flat_graphic"
        and sharpness in {"sharp", "medium"}
        and len(palette) >= 2
    )

    is_blurry = sharpness == "soft_or_blurry"
    if is_blurry:
        recommended_channels = ["blurred_backdrop", "mockup_reference"]
    else:
        recommended_channels = ["mount", "mockup_reference"]

    return {
        "width": orig_w,
        "height": orig_h,
        "aspect": aspect,
        "orientation": orientation,
        "hasAlpha": has_alpha,
        "sharpness": sharpness,
        "graphicType": graphic_type,
        "palette": palette,
        "hasUniformBorderBackground": has_uniform_border_bg,
        "removeBackgroundRecommended": remove_bg_recommended,
        "recommendedChannels": recommended_channels,
        "isBlurry": is_blurry,
    }


def prepare_vlm_preview_data_url(raw_bytes: bytes, orig_data_url: str) -> str:
    with Image.open(BytesIO(raw_bytes)) as opened:
        rgba = opened.convert("RGBA")
    min_alpha, _ = rgba.getchannel("A").getextrema()
    if min_alpha >= 250:
        return orig_data_url

    avg_lum = _estimate_foreground_luminance(rgba)
    bg_rgba = _vlm_backdrop_rgba(avg_lum)
    if max(rgba.width, rgba.height) > 1024:
        rgba = rgba.copy()
        rgba.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
    bg = Image.new("RGBA", rgba.size, bg_rgba)
    composited = Image.alpha_composite(bg, rgba).convert("RGB")

    png_buf = BytesIO()
    composited.save(png_buf, format="PNG", optimize=True)
    png_bytes = png_buf.getvalue()
    if len(png_bytes) <= 260_000:
        return "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")

    jpg_buf = BytesIO()
    composited.save(jpg_buf, format="JPEG", quality=88, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(jpg_buf.getvalue()).decode("ascii")


def _parse_svg_length(raw: str | None) -> float | None:
    if not raw:
        return None
    s = raw.strip().lower()
    if not s or s.endswith("%"):
        return None
    m = _SVG_NUM_RE.match(s)
    if not m:
        return None
    try:
        val = float(m.group(1))
    except ValueError:
        return None
    return val if math.isfinite(val) and val > 0 else None


def _sanitize_svg_element_tree(elem: ET.Element) -> None:
    for child in list(elem):
        tag_local = child.tag.split("}")[-1].lower() if isinstance(child.tag, str) else ""
        if not tag_local or tag_local in _UNSAFE_SVG_TAGS:
            elem.remove(child)
            continue
        if tag_local == "style" and child.text:
            if _UNSAFE_CSS_EXPR_RE.search(child.text) or _UNSAFE_CSS_URL_RE.search(child.text):
                child.text = _UNSAFE_CSS_URL_RE.sub("none", _UNSAFE_CSS_EXPR_RE.sub("", child.text))
        _sanitize_svg_element_tree(child)

    for attr_name in list(elem.attrib.keys()):
        local_attr = attr_name.split("}")[-1].lower()
        val = str(elem.attrib.get(attr_name) or "").strip()
        if local_attr.startswith("on"):
            del elem.attrib[attr_name]
            continue
        if local_attr in {"href", "src"}:
            if not val.startswith("#"):
                del elem.attrib[attr_name]
                continue
        if _UNSAFE_CSS_EXPR_RE.search(val) or _UNSAFE_CSS_URL_RE.search(val):
            cleaned_val = _UNSAFE_CSS_URL_RE.sub("none", _UNSAFE_CSS_EXPR_RE.sub("", val)).strip()
            if cleaned_val:
                elem.attrib[attr_name] = cleaned_val
            else:
                del elem.attrib[attr_name]


def sanitize_source_svg(raw_svg: str) -> dict[str, Any]:
    if not isinstance(raw_svg, str) or not raw_svg.strip():
        return {"ok": False, "error": "Empty SVG document."}
    stripped = raw_svg
    while True:
        next_stripped = _XML_DECL_OR_DOCTYPE_RE.sub("", stripped)
        if next_stripped == stripped:
            break
        stripped = next_stripped
    stripped = stripped.strip()
    if not stripped or "<svg" not in stripped.lower():
        return {"ok": False, "error": "Input is not a valid SVG document."}
    if len(stripped) > _MAX_SOURCE_SVG_CHARS:
        return {
            "ok": False,
            "recommendedAction": "mount",
            "error": (
                f"Uploaded SVG exceeds the {_MAX_SOURCE_SVG_CHARS}-character inline limit ({len(stripped)} chars). "
                "Use prepare_reference_asset(mode='mount') to display it directly as an image."
            ),
        }

    try:
        ET.register_namespace("", "http://www.w3.org/2000/svg")
        ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
        root = ET.fromstring(stripped)
    except ET.ParseError:
        return {"ok": False, "error": "Failed to parse SVG XML."}

    root_tag = root.tag.split("}")[-1].lower() if isinstance(root.tag, str) else ""
    if root_tag != "svg":
        return {"ok": False, "error": f"Expected root <svg> element, found <{root_tag or 'unknown'}>."}

    _sanitize_svg_element_tree(root)

    vb_raw = (root.attrib.get("viewBox") or root.attrib.get("viewbox") or "").strip()
    vb_nums = [float(x) for x in _SVG_NUM_RE.findall(vb_raw)] if vb_raw else []
    attr_w = _parse_svg_length(root.attrib.get("width"))
    attr_h = _parse_svg_length(root.attrib.get("height"))

    if len(vb_nums) >= 4 and vb_nums[2] > 0 and vb_nums[3] > 0:
        width = round(vb_nums[2], 2)
        height = round(vb_nums[3], 2)
        view_box = f"{vb_nums[0]:g} {vb_nums[1]:g} {vb_nums[2]:g} {vb_nums[3]:g}"
    elif attr_w and attr_h:
        width = round(attr_w, 2)
        height = round(attr_h, 2)
        view_box = f"0 0 {width:g} {height:g}"
        root.attrib["viewBox"] = view_box
    else:
        width = 512.0
        height = 512.0
        view_box = "0 0 512 512"
        root.attrib["viewBox"] = view_box

    if "preserveAspectRatio" not in root.attrib:
        root.attrib["preserveAspectRatio"] = "xMidYMid meet"

    element_count = 0
    hex_counts: dict[str, int] = {}
    for elem in root.iter():
        tag_local = elem.tag.split("}")[-1].lower() if isinstance(elem.tag, str) else ""
        if tag_local in _SVG_GEOMETRY_TAGS:
            element_count += 1
        for k in ("fill", "stroke", "stop-color", "style"):
            v = elem.attrib.get(k)
            if not v:
                continue
            for m in _SVG_HEX_RE.finditer(v):
                body = m.group(1)
                if len(body) == 3:
                    body = "".join(ch * 2 for ch in body)
                hx = "#" + body.upper()
                hex_counts[hx] = hex_counts.get(hx, 0) + 1
        if tag_local == "style" and elem.text:
            for m in _SVG_HEX_RE.finditer(elem.text):
                body = m.group(1)
                if len(body) == 3:
                    body = "".join(ch * 2 for ch in body)
                hx = "#" + body.upper()
                hex_counts[hx] = hex_counts.get(hx, 0) + 1

    if element_count == 0:
        return {
            "ok": False,
            "recommendedAction": "mount",
            "error": (
                "Uploaded SVG contains no standalone vector geometry after sanitization "
                "(it may only wrap an embedded raster `<image>`). "
                "Use prepare_reference_asset(mode='mount') to display it directly as an image."
            ),
        }

    palette: list[dict[str, Any]] = []
    total_hits = max(1, sum(hex_counts.values()))
    for hx, cnt in sorted(hex_counts.items(), key=lambda kv: kv[1], reverse=True)[:8]:
        rgb = _hex_to_rgb(hx)
        palette.append(
            {
                "hex": hx,
                "rgb": [rgb[0], rgb[1], rgb[2]],
                "cmyk": _rgb_to_cmyk(rgb),
                "coveragePct": round(100.0 * cnt / total_hits, 1),
                "isBackgroundCandidate": False,
            }
        )

    svg_markup = ET.tostring(root, encoding="unicode")
    if len(svg_markup) > _MAX_SOURCE_SVG_CHARS:
        return {
            "ok": False,
            "recommendedAction": "mount",
            "error": (
                f"Sanitized SVG exceeds the {_MAX_SOURCE_SVG_CHARS}-character inline limit ({len(svg_markup)} chars). "
                "Use prepare_reference_asset(mode='mount') to display it directly as an image."
            ),
        }

    aspect = round(width / max(1e-3, height), 3)
    orientation = "landscape" if aspect > 1.12 else ("portrait" if aspect < 0.89 else "square")
    return {
        "ok": True,
        "sourceKind": "vector_svg",
        "svgMarkup": svg_markup,
        "viewBox": view_box,
        "width": int(round(width)) if abs(width - round(width)) < 1e-3 else width,
        "height": int(round(height)) if abs(height - round(height)) < 1e-3 else height,
        "aspect": aspect,
        "orientation": orientation,
        "elementCount": element_count,
        "svgChars": len(svg_markup),
        "palette": palette,
    }


def _remove_uniform_border_background_soft(
    rgba: Image.Image,
    *,
    tolerance: int = 24,
    remove_interior_holes: bool = False,
) -> tuple[Image.Image, bool]:
    w, h = rgba.size
    if w < 3 or h < 3:
        return rgba, False

    bg_rgb, uniform_ratio = _detect_uniform_border_color(rgba, tolerance=tolerance)
    if bg_rgb is None or uniform_ratio < 0.60:
        return rgba, False

    bg_r, bg_g, bg_b = bg_rgb
    buf = bytearray(rgba.tobytes())
    n_px = w * h
    bg_mask = bytearray(n_px)
    tol_sq = tolerance * tolerance

    q: deque[int] = deque()
    for x in range(w):
        for y in (0, h - 1):
            p = y * w + x
            if not bg_mask[p]:
                off = p * 4
                if buf[off + 3] >= 200:
                    dr, dg, db = buf[off] - bg_r, buf[off + 1] - bg_g, buf[off + 2] - bg_b
                    if dr * dr + dg * dg + db * db <= tol_sq:
                        bg_mask[p] = 1
                        q.append(p)
    for y in range(1, h - 1):
        for x in (0, w - 1):
            p = y * w + x
            if not bg_mask[p]:
                off = p * 4
                if buf[off + 3] >= 200:
                    dr, dg, db = buf[off] - bg_r, buf[off + 1] - bg_g, buf[off + 2] - bg_b
                    if dr * dr + dg * dg + db * db <= tol_sq:
                        bg_mask[p] = 1
                        q.append(p)

    while q:
        p = q.popleft()
        x = p % w
        y = p // w
        if x > 0:
            np = p - 1
            if not bg_mask[np]:
                noff = np * 4
                dr, dg, db = buf[noff] - bg_r, buf[noff + 1] - bg_g, buf[noff + 2] - bg_b
                if dr * dr + dg * dg + db * db <= tol_sq:
                    bg_mask[np] = 1
                    q.append(np)
        if x + 1 < w:
            np = p + 1
            if not bg_mask[np]:
                noff = np * 4
                dr, dg, db = buf[noff] - bg_r, buf[noff + 1] - bg_g, buf[noff + 2] - bg_b
                if dr * dr + dg * dg + db * db <= tol_sq:
                    bg_mask[np] = 1
                    q.append(np)
        if y > 0:
            np = p - w
            if not bg_mask[np]:
                noff = np * 4
                dr, dg, db = buf[noff] - bg_r, buf[noff + 1] - bg_g, buf[noff + 2] - bg_b
                if dr * dr + dg * dg + db * db <= tol_sq:
                    bg_mask[np] = 1
                    q.append(np)
        if y + 1 < h:
            np = p + w
            if not bg_mask[np]:
                noff = np * 4
                dr, dg, db = buf[noff] - bg_r, buf[noff + 1] - bg_g, buf[noff + 2] - bg_b
                if dr * dr + dg * dg + db * db <= tol_sq:
                    bg_mask[np] = 1
                    q.append(np)

    if remove_interior_holes:
        hole_tol = min(tolerance, 16)
        hole_tol_sq = hole_tol * hole_tol
        for p in range(n_px):
            if bg_mask[p]:
                continue
            off = p * 4
            if buf[off + 3] < 200:
                continue
            dr, dg, db = buf[off] - bg_r, buf[off + 1] - bg_g, buf[off + 2] - bg_b
            if dr * dr + dg * dg + db * db <= hole_tol_sq:
                bg_mask[p] = 1

    orig_rgb = bytes(buf)

    removed_count = 0
    for p in range(n_px):
        if bg_mask[p]:
            off = p * 4
            buf[off] = 0
            buf[off + 1] = 0
            buf[off + 2] = 0
            buf[off + 3] = 0
            removed_count += 1

    if removed_count == 0 or removed_count == n_px:
        return rgba, False

    ring_mask = bytearray(n_px)
    ring_pixels: list[int] = []
    for y in range(h):
        row = y * w
        for x in range(w):
            p = row + x
            if bg_mask[p]:
                continue
            if (
                (x > 0 and bg_mask[p - 1])
                or (x + 1 < w and bg_mask[p + 1])
                or (y > 0 and bg_mask[p - w])
                or (y + 1 < h and bg_mask[p + w])
            ):
                ring_mask[p] = 1
                ring_pixels.append(p)

    ring2_pixels: list[int] = []
    for p in ring_pixels:
        x = p % w
        y = p // w
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < w and 0 <= ny < h:
                np = ny * w + nx
                if not bg_mask[np] and not ring_mask[np]:
                    ring_mask[np] = 2
                    ring2_pixels.append(np)

    for p in (*ring_pixels, *ring2_pixels):
        x = p % w
        y = p // w
        off = p * 4
        pr, pg, pb, pa = orig_rgb[off], orig_rgb[off + 1], orig_rgb[off + 2], orig_rgb[off + 3]
        if pa < 32:
            continue

        best_dist_sq = -1
        fr, fg, fb = pr, pg, pb
        y0, y1 = max(0, y - 2), min(h - 1, y + 2)
        x0, x1 = max(0, x - 2), min(w - 1, x + 2)
        found_interior = False
        for ny in range(y0, y1 + 1):
            nrow = ny * w
            for nx in range(x0, x1 + 1):
                np = nrow + nx
                if bg_mask[np]:
                    continue
                is_interior = ring_mask[np] == 0
                if found_interior and not is_interior:
                    continue
                noff = np * 4
                nr, ng, nb = orig_rgb[noff], orig_rgb[noff + 1], orig_rgb[noff + 2]
                dsq = (nr - bg_r) ** 2 + (ng - bg_g) ** 2 + (nb - bg_b) ** 2
                if (is_interior and not found_interior) or dsq > best_dist_sq:
                    found_interior = found_interior or is_interior
                    best_dist_sq = dsq
                    fr, fg, fb = nr, ng, nb

        if best_dist_sq < 32 * 32:
            continue

        fbr, fbg, fbb = fr - bg_r, fg - bg_g, fb - bg_b
        pbr, pbg, pbb = pr - bg_r, pg - bg_g, pb - bg_b
        t = (pbr * fbr + pbg * fbg + pbb * fbb) / float(best_dist_sq)
        if t <= 0.0:
            buf[off] = 0
            buf[off + 1] = 0
            buf[off + 2] = 0
            buf[off + 3] = 0
            continue
        if t >= 0.94:
            continue

        proj_r = bg_r + t * fbr
        proj_g = bg_g + t * fbg
        proj_b = bg_b + t * fbb
        perp_sq = (pr - proj_r) ** 2 + (pg - proj_g) ** 2 + (pb - proj_b) ** 2
        if perp_sq > 18.0 * 18.0:
            continue

        new_a = max(0, min(255, int(round(t * pa))))
        if new_a <= 6:
            buf[off] = 0
            buf[off + 1] = 0
            buf[off + 2] = 0
            buf[off + 3] = 0
        else:
            buf[off] = fr
            buf[off + 1] = fg
            buf[off + 2] = fb
            buf[off + 3] = new_a

    return Image.frombytes("RGBA", (w, h), bytes(buf)), True


def persist_reference_image_bytes(
    raw_bytes: bytes,
    *,
    remove_background: bool = False,
    project_id: str | None = None,
    assets_service: Any | None = None,
    name_prefix: str = "motion-ref",
    session: str | None = None,
    require_session: bool = False,
) -> dict[str, Any]:
    probe = probe_reference_image(raw_bytes)
    background_removed = False

    if remove_background and not probe["hasAlpha"]:
        with Image.open(BytesIO(raw_bytes)) as opened:
            rgba = opened.convert("RGBA")
        cleaned_rgba, removed = _remove_uniform_border_background_soft(
            rgba,
            tolerance=24,
            remove_interior_holes=(probe["graphicType"] == "flat_graphic"),
        )
        if removed:
            buf = BytesIO()
            cleaned_rgba.save(buf, format="PNG", optimize=True)
            png_bytes = buf.getvalue()
            background_removed = True
        else:
            png_bytes = _normalize_png_bytes(raw_bytes)
    else:
        png_bytes = _normalize_png_bytes(raw_bytes)

    safe_prefix = re.sub(r"[^a-zA-Z0-9_-]", "-", str(name_prefix or "motion-ref").strip())[:40].strip("-") or "motion-ref"
    filename = f"{uuid4().hex[:20]}.png"
    asset_name = f"{safe_prefix}-{filename}"
    asset_id: str | None = None
    url: str

    if not project_id or assets_service is None:
        return {
            "ok": False,
            "error": "Project asset storage is required to persist reference images.",
        }

    try:
        asset_id, url = _register_generated_project_asset(
            png_bytes,
            project_id=project_id,
            assets_service=assets_service,
            name=asset_name,
            provenance=AssetProvenance(source="upload"),
            session=session,
            require_session=require_session,
        )
    except ProjectError as exc:
        return {"ok": False, "error": str(exc), "errorCode": exc.code or "session_expired"}
    except Exception as exc:
        logger.warning("motion_reference_assets.project_asset_register_failed: %s", exc)
        return {
            "ok": False,
            "error": "Failed to persist reference image into project asset storage.",
        }

    out: dict[str, Any] = {
        "ok": True,
        "url": url,
        "assetId": asset_id,
        "slotId": f"motion-asset-{asset_id[:12]}",
        "name": asset_name,
        "width": probe["width"],
        "height": probe["height"],
        "aspect": probe["aspect"],
        "hasAlpha": bool(probe["hasAlpha"] or background_removed),
        "backgroundRemoved": background_removed,
        "bytes": len(png_bytes),
        "palette": probe["palette"],
        "graphicType": probe["graphicType"],
        "sharpness": probe["sharpness"],
        "recommendedChannels": probe["recommendedChannels"],
    }
    return out
