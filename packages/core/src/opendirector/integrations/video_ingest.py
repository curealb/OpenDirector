import asyncio
import os
import tempfile
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

import httpx

from opendirector.domain.library.assets import MAX_ASSET_BYTES
from opendirector.domain.projects import ProjectError
from opendirector.integrations.http_settings import public_target
from opendirector.media.downloads import download_video


MIN_VIDEO_SECONDS = 4
MAX_VIDEO_SECONDS = 6 * 60
DIRECT_SUFFIXES = {"mp4", "mov", "m4v", "webm", "mkv"}
CONTENT_TYPES = {
    "mp4": "video/mp4",
    "mov": "video/quicktime",
    "m4v": "video/mp4",
    "webm": "video/webm",
    "mkv": "video/x-matroska",
}


class VideoSource(NamedTuple):
    url: str | None
    data: bytes | None
    suffix: str = "mp4"
    content_type: str = "video/mp4"


def _invalid(message):
    return ProjectError(message, 422, code="audio_video_link_url")


def _check_link(url):
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        raise _invalid("视频链接必须是公开的 http(s) 地址。")
    return parts


def looks_direct(url):
    suffix = os.path.splitext(urlsplit(url).path)[1].lstrip(".").lower()
    return suffix in DIRECT_SUFFIXES


async def _head_content_type(client, url, *, secrets=()):
    current = httpx.URL(url)
    for _ in range(6):
        pinned, headers, extensions = await public_target(
            current,
            unsafe=lambda: _invalid("视频链接不能指向内网或本机地址。"),
            unresolved=lambda: _invalid("视频链接的域名无法解析，请确认它可以公开访问。"),
        )
        headers = {**headers, "Range": "bytes=0-0"}
        extensions["model_secrets"] = secrets
        async with client.stream(
            "GET", pinned, headers=headers, extensions=extensions, follow_redirects=False
        ) as response:
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    return ""
                try:
                    current = current.join(location)
                except httpx.InvalidURL:
                    return ""
                continue
            if response.status_code >= 400:
                return ""
            return response.headers.get("content-type", "").split(";")[0].strip().lower()
    return ""


def _duration(value):
    if value is None or MIN_VIDEO_SECONDS <= value <= MAX_VIDEO_SECONDS:
        return
    raise ProjectError(
        f"视频链接需为 {MIN_VIDEO_SECONDS} 秒至 {MAX_VIDEO_SECONDS // 60} 分钟的视频。",
        422,
        code="audio_video_link_duration",
    )


def _download_failure(error):
    if error.code == "url_import_private":
        return _invalid("视频链接不能指向内网或本机地址。")
    if error.code == "url_import_too_long":
        return ProjectError(
            f"视频链接需为 {MIN_VIDEO_SECONDS} 秒至 {MAX_VIDEO_SECONDS // 60} 分钟的视频。",
            422,
            code="audio_video_link_duration",
        )
    if error.code == "url_import_too_large":
        return ProjectError(
            "视频超过 50 MB，请改用较短的视频或直接上传视频。",
            413,
            code="audio_video_link_size",
        )
    if error.code in {"url_import_unsupported", "url_import_unavailable",
                      "url_import_playlist", "url_import_live"}:
        return ProjectError(
            "这个网页视频不支持服务端转存，请改用视频直链或上传视频。",
            422,
            code="audio_video_link_unsupported",
        )
    return ProjectError(
        "视频下载失败，请确认链接公开且可下载。",
        422,
        code="audio_video_link_download",
    )


def _download_page_video(url):
    try:
        with tempfile.TemporaryDirectory(prefix="od-video-") as folder:
            video = download_video(
                url,
                Path(folder),
                max_bytes=MAX_ASSET_BYTES,
                max_seconds=MAX_VIDEO_SECONDS,
            )
            _duration(video.duration)
            suffix = video.path.suffix.lstrip(".").lower()
            return VideoSource(
                None,
                video.path.read_bytes(),
                suffix or "mp4",
                CONTENT_TYPES.get(suffix, "video/mp4"),
            )
    except ProjectError as error:
        if error.code.startswith("url_import_"):
            raise _download_failure(error) from None
        raise


async def ark_video_source(client, url, *, secrets=()):
    parts = _check_link(url)
    try:
        content_type = await _head_content_type(client, url, secrets=secrets)
    except ProjectError:
        raise
    except httpx.HTTPError:
        content_type = ""
    suffix = parts.path.rsplit(".", 1)[-1].lower() if looks_direct(url) else "mp4"
    if (
        content_type.startswith("video/")
        or content_type == "application/octet-stream"
        or (looks_direct(url) and not content_type)
    ):
        return VideoSource(url, None, suffix, CONTENT_TYPES[suffix])
    return await asyncio.to_thread(_download_page_video, url)
