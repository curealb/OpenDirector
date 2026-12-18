from __future__ import annotations

import math
import re
from typing import Any
from urllib.parse import urlsplit

from opendirector.domain.projects import ProjectError
from opendirector.integrations.chat_completions import ChatCompletions, structured_output_max_tokens as _motion_max_tokens

MAX_INLINE_IMAGE_DATA_URL_LEN = 3_000_000
_RASTER_IMAGE_DATA_URL_RE = re.compile(
    r"^data:image/(?:png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=\s]+$",
    re.I,
)
_RGB_NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$")


def _parse_rgb_color(text: str) -> tuple[str, str, str, str | None] | None:
    lower = text.lower()
    if lower.startswith("rgba(") and text.endswith(")"):
        inner = text[5:-1]
    elif lower.startswith("rgb(") and text.endswith(")"):
        inner = text[4:-1]
    else:
        return None
    parts = [part.strip() for part in inner.split(",")]
    if len(parts) not in (3, 4):
        return None
    if not all(_RGB_NUM_RE.fullmatch(part) for part in parts[:3]):
        return None
    if len(parts) == 4:
        if parts[3] and not _RGB_NUM_RE.fullmatch(parts[3]):
            return None
        return parts[0], parts[1], parts[2], parts[3]
    return parts[0], parts[1], parts[2], None


def _motion_thinking(config: dict, requested: str | None = None) -> str:
    clean = (requested or "auto").strip().lower()
    if clean in {"off", "low", "medium", "high"}:
        return clean

    hostname = (urlsplit(str(config.get("url") or "")).hostname or "").lower()
    model_id = str(config.get("modelId") or "").lower()
    if hostname == "api.deepseek.com" or "deepseek" in model_id:
        return "low" if "reasoner" in model_id else "off"
    return "auto"


def _is_valid_image_data_url(value: Any, max_len: int = MAX_INLINE_IMAGE_DATA_URL_LEN) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_len:
        return None
    if not _RASTER_IMAGE_DATA_URL_RE.match(cleaned):
        return None
    return cleaned


def _finite_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def _normalize_hex_color(value: Any, fallback: str) -> str:
    if isinstance(value, str):
        s = value.strip()
        if re.match(r"^#[0-9a-fA-F]{6}$", s):
            return s.upper()
        if re.match(r"^#[0-9a-fA-F]{3}$", s):
            return ("#" + s[1] * 2 + s[2] * 2 + s[3] * 2).upper()
        if re.match(r"^#[0-9a-fA-F]{8}$", s):
            if int(s[7:9], 16) == 0:
                return fallback
            return s[:7].upper()
        if re.match(r"^#[0-9a-fA-F]{4}$", s):
            if int(s[4], 16) == 0:
                return fallback
            return ("#" + s[1] * 2 + s[2] * 2 + s[3] * 2).upper()
        rgb = _parse_rgb_color(s)
        if rgb:
            r = _finite_float(rgb[0])
            g = _finite_float(rgb[1])
            b = _finite_float(rgb[2])
            alpha_raw = rgb[3]
            if r is not None and g is not None and b is not None:
                if alpha_raw is not None:
                    a = _finite_float(alpha_raw)
                    if a is None or a <= 0.01:
                        return fallback
                ri = max(0, min(255, int(round(r))))
                gi = max(0, min(255, int(round(g))))
                bi = max(0, min(255, int(round(b))))
                return f"#{ri:02X}{gi:02X}{bi:02X}"
    return fallback


class MotionGeneration:
    def __init__(self, model_configs: Any, chat_provider: ChatCompletions | None = None):
        self.model_configs = model_configs
        self.chat = chat_provider or ChatCompletions()

    def _resolve_agent_model(self, model_id: str | None) -> dict:
        clean_id = (model_id or "").strip()
        if clean_id:
            return self.model_configs.resolve(clean_id, "agent")
        public_models = [m for m in self.model_configs.list() if m.get("kind") == "agent"]
        if not public_models:
            raise ProjectError(
                "未配置可用的对话/智能体模型，请先在「模型设置」中添加 Agent 模型。",
                409,
                code="motion_model_missing",
            )
        return self.model_configs.resolve(public_models[0]["id"], "agent")
