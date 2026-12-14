from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Header, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.concurrency import run_in_threadpool

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.creation.creation_media_publication import (
    prepare_motion_publication,
    publish_rendered_motion_mp4,
)
from opendirector.application.motion.motion_director_agent import stream_motion_director_chat
from opendirector.application.motion.motion_composition import MotionEditInput, edit_motion_document
from opendirector.application.motion.motion_generation import MotionGeneration
from opendirector.application.motion.motion_skills import (
    get_motion_skill_or_raise,
    motion_skills_catalog,
)
from opendirector.application.motion.motion_web_render import (
    inspect_web_motion_frames,
    motion_web_render_manager,
    resolve_bundled_static_file,
)
from opendirector.domain.creation.assets import UploadInfo
from opendirector.domain.generation import GenerationError
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_files import file_identity
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.ports.files import CHUNK_BYTES
from opendirector.ports.gateway import gateway
from opendirector_api.localization import localized_error, localized_error_for_language, localized_receipt

logger = logging.getLogger(__name__)

_CHINESE_MOTION_ERROR_BY_CODE: dict[str, str] = {
    "motion_model_missing": "未配置对话 / Agent 模型，请先在「模型设置」中添加 Agent 模型。",
    "motion_empty_message": "请输入动效指令后再发送。",
    "motion_media_missing": "动效引用的媒体资产缺失或无法读取，请重新连接素材节点后重试。",
    "motion_chrome_not_found": "本机未找到 Chrome / Chromium 浏览器，无法渲染 Web 动效。请安装 Chrome 或设置 OPENDIRECTOR_CHROME_BIN。",
    "motion_ffmpeg_not_found": "本机未找到 FFmpeg，无法导出 MP4。请安装 ffmpeg 并确保其在 PATH 中。",
    "motion_render_not_found": "未找到对应的动效导出任务。",
    "motion_render_not_ready": "动效导出任务尚未完成。",
    "motion_render_missing": "动效导出视频文件不存在。",
    "motion_render_failed": "Web 动效导出失败。",
    "motion_render_cancelled": "已取消 Web 动效导出。",
    "motion_render_project_mismatch": "该导出任务不属于目标项目。",
    "motion_inspect_failed": "动效帧检查失败，请稍后重试。",
    "motion_inspect_cancelled": "动效帧检查已取消。",
    "motion_inspect_timeout": "动效帧检查超时，请重试。",
    "motion_skill_not_found": "未找到请求的动效导演技能或参考文件。",
    "motion_skill_invalid": "动效导演技能读取参数无效。",
    "motion_edit_failed": "动效编辑未通过校验，请检查片段或脚本内容后重试。",
    "motion_chat_failed": "AI 动效导演对话失败，请稍后重试。",
    "motion_output_length_limit": "本次生成的动效代码超过模型单次输出长度上限而被截断。建议将左下角「思考强度」调低或关闭，或分步生成。",
    "motion_thinking_length_limit": "模型思考过程耗尽了单次输出上限，未能输出动效代码。请将左下角「思考强度」调为「关闭」或「低」后重试。",
    "chat_content_filtered": "模型回复被内容安全规则拦截，请调整描述后重试。",
    "chat_incomplete_response": "模型回复未正常完成，已生成内容已保留，请重试。",
    "invalid_input": "请求参数无效，请检查字段后重试。",
    "invalid_project": "项目或资产标识无效。",
    "missing_object": "请求的对象不存在。",
    "not_found": "请求的对象不存在。",
    "session_expired": "工程已关闭或会话已过期，请重新打开后保存。",
    "command_conflict": "该标识已用于不同输入，请使用新的标识。",
    "reference_invalid": "动效来源已变化。",
    "revision_conflict": "动效输出与已保存的版本不一致。",
    "role_restricted": "该节点当前不允许此操作。",
    "storage_busy": "此动效发布正在进行，请等待结果。",
    "storage_unavailable": "项目存储服务不可用，请稍后重试。",
}

_SAFE_MOTION_ERROR_CODES: dict[str, str] = {code: code for code in _CHINESE_MOTION_ERROR_BY_CODE}

_CHINESE_GENERATION_FAILURE_BY_CATEGORY: dict[str, tuple[str, str]] = {
    "input": ("motion_provider_input", "生成服务拒绝了输入内容或参数。请检查生成要求、参数和模型支持范围。"),
    "reference": ("motion_provider_reference", "生成服务拒绝了参考素材。请更换符合服务要求的参考素材后重试。"),
    "authentication": ("motion_provider_authentication", "生成服务鉴权失败。请在模型设置中检查 API Key。"),
    "permission": ("motion_provider_permission", "生成服务拒绝了访问请求。请检查 API Key、模型调用权限和服务安全策略。"),
    "quota": ("motion_provider_quota", "模型账户余额或套餐额度不足。请核对账户余额和套餐额度。"),
    "rate_limit": ("motion_provider_rate_limit", "模型服务繁忙或请求受限。请稍后再试。"),
    "temporary": ("motion_provider_temporary", "生成服务暂时不可用，请稍后重试。"),
    "submission_unknown": ("motion_provider_temporary", "生成请求状态未知，请稍后重试。"),
    "local": ("motion_chat_failed", "本地动效请求准备失败，请检查配置后重试。"),
    "protocol": ("motion_provider_protocol", "模型服务返回了异常响应，请检查模型配置后重试。"),
    "provider": ("motion_provider_error", "模型服务未能完成当前操作，请稍后重试。"),
}

_RASTER_IMAGE_DATA_URL_RE = re.compile(
    r"^data:image/(?:png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=\s]+$",
    re.I,
)


def _normalize_optional_data_url(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _is_loopback_base_url(base_url: str) -> bool:
    parts = urlsplit(str(base_url or "").strip())
    return parts.scheme.lower() == "http" and (parts.hostname or "").lower() in {"127.0.0.1", "localhost", "::1"}


class MotionTextInput(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    title: str = Field(default="", max_length=255)
    content: str = Field(default="", max_length=64000)


class MotionImageInput(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    id: str = Field(default="", max_length=120)
    assetId: str | None = Field(default=None, max_length=64)
    mimeType: str | None = Field(default=None, max_length=128)
    title: str = Field(default="", max_length=255)
    width: int | None = Field(default=None, ge=1, le=16384)
    height: int | None = Field(default=None, ge=1, le=16384)
    src: str | None = Field(default=None, max_length=8_000_000)
    dataUrl: str | None = Field(default=None, max_length=3_000_000)

    @field_validator("dataUrl")
    @classmethod
    def _clean_data_url(cls, value: str | None) -> str | None:
        return _normalize_optional_data_url(value)


class MotionVideoInput(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    id: str = Field(default="", max_length=120)
    assetId: str | None = Field(default=None, max_length=64)
    mimeType: str | None = Field(default=None, max_length=128)
    title: str = Field(default="", max_length=255)
    width: int | None = Field(default=None, ge=1, le=16384)
    height: int | None = Field(default=None, ge=1, le=16384)
    durationSeconds: float | None = Field(default=None, gt=0, le=3600)
    src: str | None = Field(default=None, max_length=8_000_000)
    dataUrl: str | None = Field(default=None, max_length=3_000_000)

    @field_validator("dataUrl")
    @classmethod
    def _clean_data_url(cls, value: str | None) -> str | None:
        return _normalize_optional_data_url(value)


class MotionChatMessage(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=32000)


class MotionReferenceAttachment(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    name: str | None = Field(default=None, max_length=120)
    imageDataUrl: str = Field(max_length=3_000_000)
    svgSource: str | None = Field(default=None, max_length=250_000)

    @field_validator("imageDataUrl")
    @classmethod
    def _validate_image_data_url(cls, value: str) -> str:
        cleaned = _normalize_optional_data_url(value)
        if cleaned is None or not _RASTER_IMAGE_DATA_URL_RE.match(cleaned):
            raise ValueError("imageDataUrl must be a valid PNG, JPEG, WebP, or GIF base64 data URL")
        return cleaned

    @field_validator("svgSource")
    @classmethod
    def _validate_svg_source(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if "<svg" not in cleaned.lower():
            raise ValueError("svgSource must be a valid SVG document")
        return cleaned


class MotionChatRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    projectId: str | None = Field(default=None, max_length=64)
    messages: list[MotionChatMessage] = Field(min_length=1, max_length=100)
    modelId: str | None = Field(default=None, max_length=128)
    thinking: Literal["auto", "off", "low", "medium", "high"] = Field(default="auto")
    language: Literal["zh-CN", "en-US"] = Field(default="zh-CN")
    width: int = Field(default=1920, ge=128, le=3840)
    height: int = Field(default=1080, ge=128, le=2160)
    fps: int = Field(default=30, ge=1, le=60)
    duration: float = Field(default=8.0, ge=1.0, le=300.0)
    currentWeb: dict[str, Any] | None = Field(default=None)
    selectedElementIds: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=24)
    scriptError: str | None = Field(default=None, max_length=1000)
    skills: list[Annotated[str, Field(max_length=120)]] = Field(default_factory=list, max_length=6)
    pinnedSkills: list[Annotated[str, Field(max_length=120)]] = Field(default_factory=list, max_length=6)
    texts: list[MotionTextInput] = Field(default_factory=list, max_length=16)
    images: list[MotionImageInput] = Field(default_factory=list, max_length=8)
    videos: list[MotionVideoInput] = Field(default_factory=list, max_length=8)
    audioTitles: list[Annotated[str, Field(max_length=255)]] = Field(default_factory=list, max_length=8)
    referenceImages: list[MotionReferenceAttachment] = Field(default_factory=list, max_length=6)
    styleApplyLayout: bool = Field(default=True)
    styleDirective: str | None = Field(default=None, max_length=12000)


class MotionWebRenderMediaInput(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    id: str = Field(default="", max_length=120)
    assetId: str | None = Field(default=None, max_length=64)
    mimeType: str | None = Field(default=None, max_length=128)
    kind: Literal["image", "video", "audio"]
    title: str = Field(default="", max_length=255)
    src: str = Field(default="", max_length=8_000_000)


class MotionWebRenderRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    projectId: str | None = Field(default=None, max_length=64)
    web: dict[str, Any]
    width: int = Field(default=1920, ge=128, le=3840)
    height: int = Field(default=1080, ge=128, le=2160)
    fps: int = Field(default=30, ge=1, le=60)
    duration: float = Field(default=8.0, ge=0.5, le=300.0)
    mediaBindings: list[MotionWebRenderMediaInput] = Field(default_factory=list, max_length=24)
    audioVolume: float = Field(default=1.0, ge=0.0, le=2.0)
    videoAudioVolume: float = Field(default=1.0, ge=0.0, le=2.0)


class MotionStageUploadRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    projectId: UUID
    handle: UUID
    name: str = Field(min_length=1, max_length=255)


class MotionPublishRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    projectId: UUID
    itemId: UUID
    editorId: UUID | None = None
    commandId: UUID
    title: str | None = Field(default=None, max_length=255)


class MotionEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    projectId: UUID
    commandId: UUID
    edit: MotionEditInput


class MotionInspectFramesRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    projectId: str | None = Field(default=None, max_length=64)
    web: dict[str, Any]
    width: int = Field(default=1920, ge=128, le=3840)
    height: int = Field(default=1080, ge=128, le=2160)
    fps: int = Field(default=30, ge=1, le=60)
    duration: float = Field(default=8.0, ge=0.5, le=300.0)
    clipId: str | None = Field(default=None, max_length=100)
    targets: list[Annotated[str, Field(max_length=160)]] = Field(default_factory=list, max_length=8)
    times: list[Annotated[float, Field(ge=0.0, le=300.0)]] = Field(default_factory=list, max_length=8)
    frameIndices: list[Annotated[int, Field(ge=0, le=18000)]] = Field(default_factory=list, max_length=8)
    includeImage: bool = Field(default=False)
    mode: Literal["overview", "range", "seam", "mobile"] | None = Field(default=None)
    range: list[Annotated[float, Field(ge=0.0, le=300.0)]] | None = Field(default=None, min_length=2, max_length=2)
    count: int | None = Field(default=None, ge=2, le=8)
    seamAt: float | None = Field(default=None, ge=0.0, le=300.0)
    mobilePreview: bool = Field(default=False)
    mediaBindings: list[MotionWebRenderMediaInput] = Field(default_factory=list, max_length=24)


def motion_routes(
    motion_generation: MotionGeneration,
    projects: CreationProjects | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/creation/motion", tags=["motion"])
    _assets_cache: list[CreationAssets | None] = [CreationAssets(projects) if projects is not None else None]
    _assets_lock = threading.Lock()

    def _get_creation_assets() -> CreationAssets | None:
        if _assets_cache[0] is not None:
            return _assets_cache[0]
        configs = getattr(motion_generation, "model_configs", None) or getattr(motion_generation, "configs", None)
        repo = getattr(configs, "repository", None)
        if repo is None:
            cfg_dir = getattr(configs, "directory", None)
            if cfg_dir is not None:
                repo = cfg_dir.parent
        if repo is None:
            return None
        with _assets_lock:
            if _assets_cache[0] is None:
                try:
                    _assets_cache[0] = CreationAssets(CreationProjects(LocalProjects(repo)))
                except Exception:
                    return None
        return _assets_cache[0]

    @router.get("/skills")
    async def list_motion_skills():
        return motion_skills_catalog()

    @router.get("/skills/{skill_name}")
    async def get_motion_skill(skill_name: str, file: str | None = None):
        return await run_in_threadpool(get_motion_skill_or_raise, skill_name, file)

    @router.post("/edit")
    async def edit_motion(body: MotionEditRequest, request: Request, x_opendirector_session: UUID = Header()):
        if projects is None:
            raise ProjectError("项目存储服务不可用，请稍后重试。", 503, code="storage_unavailable")
        value = await edit_motion_document(projects, body.projectId, body.commandId, body.edit,
                                           session=str(x_opendirector_session), source="ui")
        for issue in value.get("issues", []):
            issue["message"] = localized_error(request, chinese=issue["message"], status=422, code=issue["code"])
        return value

    @router.post("/chat")
    async def chat_motion_director(body: MotionChatRequest, request: Request):
        base_url = str(request.base_url).rstrip("/")
        extra_headers = {"X-OpenDirector-Request": "1"}
        desktop_token = request.headers.get("x-opendirector-desktop")
        if desktop_token:
            extra_headers["X-OpenDirector-Desktop"] = desktop_token
        session_header = (request.headers.get("x-opendirector-session") or "").strip() or None
        if session_header:
            extra_headers["X-OpenDirector-Session"] = session_header
        assets_svc = _get_creation_assets() if body.projectId else None

        async def event_stream():
            try:
                async for event in stream_motion_director_chat(
                    motion_generation,
                    messages=[m.model_dump() for m in body.messages],
                    model_id=body.modelId,
                    thinking=body.thinking,
                    language=body.language,
                    width=body.width,
                    height=body.height,
                    fps=body.fps,
                    duration=body.duration,
                    current_web=body.currentWeb,
                    selected_element_ids=body.selectedElementIds,
                    script_error=body.scriptError,
                    pinned_skills=list(dict.fromkeys([*body.skills, *body.pinnedSkills])),
                    texts=[item.model_dump() for item in body.texts],
                    images=[item.model_dump() for item in body.images],
                    videos=[item.model_dump() for item in body.videos],
                    audio_titles=body.audioTitles,
                    reference_images=[item.model_dump() for item in body.referenceImages],
                    style_apply_layout=body.styleApplyLayout,
                    style_directive=body.styleDirective,
                    render_base_url=base_url if _is_loopback_base_url(base_url) else None,
                    render_headers=extra_headers,
                    project_id=body.projectId,
                    assets_service=assets_svc,
                    session=session_header,
                    require_session=bool(body.projectId),
                ):
                    if await request.is_disconnected():
                        break
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            except asyncio.CancelledError:
                raise
            except GenerationError as exc:
                lang_pref = request.headers.get("accept-language") or body.language
                err_code, chinese_msg = _CHINESE_GENERATION_FAILURE_BY_CATEGORY.get(
                    exc.details.category,
                    ("motion_provider_error", "模型服务未能完成当前操作，请稍后重试。"),
                )
                err_msg = localized_error_for_language(lang_pref, chinese=chinese_msg, status=exc.status, code=err_code)
                yield f"data: {json.dumps({'type': 'error', 'message': err_msg}, ensure_ascii=False)}\n\n"
            except ProjectError as exc:
                lang_pref = request.headers.get("accept-language") or body.language
                raw_code = exc.code or "motion_chat_failed"
                if raw_code == "chat_output_length_limit":
                    raw_code = "motion_output_length_limit"
                elif raw_code == "chat_thinking_length_limit":
                    raw_code = "motion_thinking_length_limit"
                err_code = _SAFE_MOTION_ERROR_CODES.get(raw_code, "motion_chat_failed")
                chinese_msg = _CHINESE_MOTION_ERROR_BY_CODE[err_code]
                err_msg = localized_error_for_language(lang_pref, chinese=chinese_msg, status=exc.status, code=err_code)
                yield f"data: {json.dumps({'type': 'error', 'message': err_msg}, ensure_ascii=False)}\n\n"
            except Exception:
                lang_pref = request.headers.get("accept-language") or body.language
                err_msg = localized_error_for_language(
                    lang_pref,
                    chinese="AI 动效导演对话失败，请稍后重试。",
                    status=500,
                    code="motion_chat_failed",
                )
                yield f"data: {json.dumps({'type': 'error', 'message': err_msg}, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/inspect-frames")
    async def inspect_motion_frames(body: MotionInspectFramesRequest, request: Request):
        base_url = str(request.base_url).rstrip("/")
        extra_headers = {"X-OpenDirector-Request": "1"}
        desktop_token = request.headers.get("x-opendirector-desktop")
        if desktop_token:
            extra_headers["X-OpenDirector-Desktop"] = desktop_token
        visual_bindings = [m.model_dump() for m in body.mediaBindings if m.kind in {"image", "video"}]
        assets_svc = _get_creation_assets() if body.projectId else None
        cancel_ev = threading.Event()
        watch_done = asyncio.Event()

        async def _watch_disconnect() -> None:
            while not watch_done.is_set():
                try:
                    if await request.is_disconnected():
                        cancel_ev.set()
                        return
                except Exception:
                    return
                try:
                    await asyncio.wait_for(watch_done.wait(), timeout=0.2)
                except asyncio.TimeoutError:
                    continue

        watcher = asyncio.create_task(_watch_disconnect())
        try:
            result = await asyncio.to_thread(
                inspect_web_motion_frames,
                web=body.web,
                width=body.width,
                height=body.height,
                fps=body.fps,
                duration=body.duration,
                clip_id=body.clipId,
                targets=body.targets or None,
                times=body.times or None,
                frame_indices=body.frameIndices or None,
                include_image=body.includeImage,
                mode=body.mode,
                time_range=body.range,
                count=body.count,
                seam_at=body.seamAt,
                mobile_preview=body.mobilePreview,
                media_bindings=visual_bindings,
                base_url=base_url if _is_loopback_base_url(base_url) else None,
                extra_headers=extra_headers,
                project_id=body.projectId,
                assets_service=assets_svc,
                cancel_event=cancel_ev,
            )
            if isinstance(result, dict) and result.get("ok") is False:
                out = dict(result)
                raw_code = str(out.get("errorCode") or out.get("code") or "motion_inspect_failed")
                err_code = _SAFE_MOTION_ERROR_CODES.get(raw_code, "motion_inspect_failed")
                err_status = 400 if err_code == "invalid_input" else 500
                chinese_msg = _CHINESE_MOTION_ERROR_BY_CODE[err_code]
                out["errorCode"] = err_code
                out["error"] = localized_error(
                    request,
                    chinese=chinese_msg,
                    status=err_status,
                    code=err_code,
                )
                return out
            return result
        except asyncio.CancelledError:
            cancel_ev.set()
            raise
        except ProjectError as exc:
            err_code = _SAFE_MOTION_ERROR_CODES.get(exc.code or "", "motion_inspect_failed")
            chinese_msg = _CHINESE_MOTION_ERROR_BY_CODE[err_code]
            return {
                "ok": False,
                "errorCode": err_code,
                "error": localized_error(request, chinese=chinese_msg, status=exc.status, code=err_code),
            }
        except Exception:
            logger.exception("motion_api.inspect_frames_failed")
            return {
                "ok": False,
                "errorCode": "motion_inspect_failed",
                "error": localized_error(
                    request,
                    chinese="动效帧检查失败，请稍后重试。",
                    status=500,
                    code="motion_inspect_failed",
                ),
            }
        finally:
            watch_done.set()
            watcher.cancel()

    @router.get("/render-assets/three.min.js")
    async def get_motion_render_three():
        path = await run_in_threadpool(resolve_bundled_static_file, "assets/motion-templates/three.min.js")
        if path is None:
            return Response(status_code=404, content="Not found")
        return FileResponse(
            path=str(path),
            media_type="application/javascript",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @router.get("/render-assets/LICENSE")
    async def get_motion_render_three_license():
        path = await run_in_threadpool(resolve_bundled_static_file, "assets/motion-templates/LICENSE")
        if path is None:
            return Response(status_code=404, content="Not found")
        return FileResponse(
            path=str(path),
            media_type="text/plain; charset=utf-8",
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @router.get("/render-page/{token}")
    async def get_motion_render_page(token: str):
        bundle = motion_web_render_manager.get_page_bundle(token)
        if bundle is None:
            return Response(status_code=404, content="Not found")
        html, csp = bundle
        return HTMLResponse(
            content=html,
            headers={
                "Content-Security-Policy": csp,
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.post("/render-jobs")
    async def start_motion_render_job(body: MotionWebRenderRequest, request: Request):
        base_url = str(request.base_url).rstrip("/")
        extra_headers = {"X-OpenDirector-Request": "1"}
        desktop_token = request.headers.get("x-opendirector-desktop")
        if desktop_token:
            extra_headers["X-OpenDirector-Desktop"] = desktop_token
        visual_bindings = [m.model_dump() for m in body.mediaBindings if m.kind in {"image", "video"}]
        audio_sources = [m.model_dump() for m in body.mediaBindings if m.kind in {"audio", "video"}]
        assets_svc = _get_creation_assets() if body.projectId else None
        return await run_in_threadpool(
            lambda: motion_web_render_manager.start_job(
                web=body.web,
                width=body.width,
                height=body.height,
                fps=body.fps,
                duration=body.duration,
                media_bindings=visual_bindings,
                audio_sources=audio_sources,
                audio_volume=body.audioVolume,
                video_audio_volume=body.videoAudioVolume,
                base_url=base_url if _is_loopback_base_url(base_url) else None,
                extra_headers=extra_headers,
                project_id=body.projectId,
                assets_service=assets_svc,
            )
        )

    @router.get("/render-jobs/{job_id}")
    async def get_motion_render_job(job_id: str, request: Request):
        status = dict(motion_web_render_manager.get_status(job_id))
        if status.get("status") == "failed" and status.get("error"):
            err_code = _SAFE_MOTION_ERROR_CODES.get(str(status.get("errorCode") or ""), "motion_render_failed")
            status["error"] = localized_error(
                request,
                chinese=_CHINESE_MOTION_ERROR_BY_CODE[err_code],
                status=500,
                code=err_code,
            )
        return status

    @router.get("/render-jobs/{job_id}/video")
    async def download_motion_render_video(job_id: str):
        out_path = motion_web_render_manager.get_video_path(job_id)
        return FileResponse(
            path=str(out_path),
            media_type="video/mp4",
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/render-jobs/{job_id}/stage-upload", response_model=UploadInfo)
    async def stage_motion_render_upload(
        job_id: str,
        body: MotionStageUploadRequest,
        x_opendirector_session: UUID = Header(),
    ):
        out_path = motion_web_render_manager.get_video_path(
            job_id,
            expected_project_id=str(body.projectId),
        )
        assets_svc = _get_creation_assets()
        if assets_svc is None:
            raise ProjectError("项目存储服务不可用，请稍后重试。", status=503, code="storage_unavailable")

        def _stage() -> UploadInfo:
            session_str = str(x_opendirector_session)
            out_fingerprint, _ = file_identity(out_path)
            expected_name = gateway().asset_name(body.name)
            try:
                existing = assets_svc.uploads.info(body.projectId, body.handle, session_str)
            except ProjectError as exc:
                if exc.status != 404:
                    raise
                existing = None
            if existing is not None and existing.status in {"ready", "registered"}:
                if existing.fingerprint != out_fingerprint or existing.name != expected_name:
                    raise ProjectError(
                        "该上传标识已用于不同文件，请使用新的上传标识。",
                        status=409,
                        code="command_conflict",
                    )
                return existing
            writer = assets_svc.uploads.begin(
                body.projectId,
                body.handle,
                session_str,
                body.name,
                expected_kind="video",
            )
            try:
                with out_path.open("rb") as stream:
                    while chunk := stream.read(CHUNK_BYTES):
                        writer.write(chunk)
                return writer.finish()
            finally:
                writer.abort()

        return await run_in_threadpool(_stage)

    @router.post("/publish-prepare")
    async def prepare_motion_render_publication(
        body: MotionPublishRequest,
        request: Request,
        x_opendirector_session: UUID = Header(),
    ):
        assets_svc = _get_creation_assets()
        if assets_svc is None:
            raise ProjectError("项目存储服务不可用，请稍后重试。", status=503, code="storage_unavailable")
        replayed, value = await run_in_threadpool(
            lambda: prepare_motion_publication(
                assets_svc.projects,
                body.projectId,
                command_id=body.commandId,
                item_id=body.itemId,
                editor_id=body.editorId,
                title=body.title,
                session=str(x_opendirector_session),
                source="ui",
            )
        )
        if replayed:
            receipt, meta = value
            return {
                "replayed": True,
                **localized_receipt(request, receipt).model_dump(mode="json"),
                **meta,
                "editorId": meta["sourceEditorId"],
            }
        owner, original = value
        return {
            "replayed": False,
            "itemId": str(owner.id),
            "editorId": str(original.id),
            "width": int(original.data.width),
            "height": int(original.data.height),
            "fps": int(original.data.fps),
            "duration": float(original.data.duration),
        }

    @router.post("/render-jobs/{job_id}/publish")
    async def publish_motion_render_job(
        job_id: str,
        body: MotionPublishRequest,
        request: Request,
        x_opendirector_session: UUID = Header(),
    ):
        out_path = motion_web_render_manager.get_video_path(
            job_id,
            expected_project_id=str(body.projectId),
        )
        assets_svc = _get_creation_assets()
        if assets_svc is None:
            raise ProjectError("项目存储服务不可用，请稍后重试。", status=503, code="storage_unavailable")
        receipt, meta = await run_in_threadpool(
            lambda: publish_rendered_motion_mp4(
                assets_svc.projects,
                body.projectId,
                item_id=body.itemId,
                editor_id=body.editorId,
                mp4_path=out_path,
                command_id=body.commandId,
                title=body.title,
                session=str(x_opendirector_session),
                source="ui",
            )
        )
        return {
            **localized_receipt(request, receipt).model_dump(mode="json"),
            **meta,
            "editorId": meta["sourceEditorId"],
            "jobId": job_id,
        }

    @router.delete("/render-jobs/{job_id}")
    async def cancel_motion_render_job(job_id: str):
        await run_in_threadpool(motion_web_render_manager.cancel_job, job_id)
        return {"ok": True}

    return router
