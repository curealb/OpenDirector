from __future__ import annotations

import math
import re
from typing import Any
from urllib.parse import urlsplit

from opendirector.domain.projects import ProjectError
from opendirector.integrations.chat_completions import CHAT_MAX_TOKENS, ChatCompletions, token_limit_field

MOTION_EXTENDED_HOSTS = frozenset({
    "api.deepseek.com",
    "api.openai.com",
    "api.anthropic.com",
    "open.bigmodel.cn",
    "dashscope.aliyuncs.com",
    "api.moonshot.cn",
    "api.kimi.com",
    "ark.cn-beijing.volces.com",
    "api.atlascloud.ai",
})

MAX_INLINE_IMAGE_DATA_URL_LEN = 3_000_000
_RASTER_IMAGE_DATA_URL_RE = re.compile(
    r"^data:image/(?:png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=\s]+$",
    re.I,
)
_RGB_COLOR_RE = re.compile(
    r"^rgba?\(\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)(?:\s*,\s*([+-]?\d*(?:\.\d+)?))?\s*\)$",
    re.I,
)


def _motion_max_tokens(config: dict, thinking: str | None = None) -> int:
    hostname = (urlsplit(str(config.get("url") or "")).hostname or "").lower()
    model_id = str(config.get("modelId") or "").lower()
    thinking_off = (thinking or "auto").strip().lower() in {"off", "none", "disabled"}
    if token_limit_field(config) == "max_completion_tokens":
        return 65536 if thinking == "high" else 32768
    if hostname == "api.deepseek.com" or "deepseek" in model_id:
        high_cap_model = any(tag in model_id for tag in ("flash", "reasoner", "v4"))
        if thinking_off:
            return 32768 if high_cap_model else 16384
        if high_cap_model and (thinking or "").strip().lower() == "high":
            return 131072
        return 65536 if high_cap_model else 32768
    if hostname in MOTION_EXTENDED_HOSTS:
        return 16384
    return CHAT_MAX_TOKENS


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
        rgb = _RGB_COLOR_RE.match(s)
        if rgb:
            r = _finite_float(rgb.group(1))
            g = _finite_float(rgb.group(2))
            b = _finite_float(rgb.group(3))
            alpha_raw = rgb.group(4)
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
