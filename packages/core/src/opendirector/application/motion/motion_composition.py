from __future__ import annotations

import asyncio
import copy
import os
from pathlib import Path
from typing import Annotated, Any, Awaitable, Callable, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, TypeAdapter, ValidationError

from opendirector.application.creation.creation_canvas import CreationCanvas
from opendirector.domain.creation.commands import Command, CommandReceipt, Query, parse_command

from opendirector.application.motion.motion_web_edit import (
    MotionEditInputRejection,
    _default_empty_web_doc,
    execute_motion_edit,
    sanitize_web_doc,
)
from opendirector.application.motion.motion_generation import _normalize_hex_color
from opendirector.domain.creation.contract_messages import contract_text
from opendirector.domain.creation.editors import MotionDocument
from opendirector.domain.creation.validation import ContractError
from opendirector.domain.projects import ProjectError

MAX_MOTION_HTML_CHARS = 131072
MAX_MOTION_CSS_CHARS = 131072
MAX_MOTION_SCRIPT_CHARS = 65536

_THEME_REQUIRED_COLOR_KEYS = ("background", "accentColor", "textColor")
_THEME_OPTIONAL_COLOR_KEYS = ("backgroundGradientTo", "surfaceColor", "borderColor")
_THEME_ALL_COLOR_KEYS = (*_THEME_REQUIRED_COLOR_KEYS, *_THEME_OPTIONAL_COLOR_KEYS)


class MotionEditInputError(ProjectError):
    pass


class MotionEditInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    action: Literal["save_files", "set_theme", "upsert_clip", "patch_clips", "patch_css", "patch_script", "remove_clips", "reorder_clip"]
    create: StrictBool = False
    editorId: UUID | None = None
    itemId: UUID | None = None
    expectedVersion: str | None = Field(default=None, max_length=160)
    expectedRevision: StrictInt | None = Field(default=None, ge=1)
    title: str | None = Field(default=None, max_length=255)
    x: float | None = None
    y: float | None = None
    canvasWidth: float | None = Field(default=None, gt=0)
    canvasHeight: float | None = Field(default=None, gt=0)
    width: StrictInt | None = Field(default=None, ge=320, le=3840, multiple_of=2)
    height: StrictInt | None = Field(default=None, ge=240, le=2160, multiple_of=2)
    fps: StrictInt | None = Field(default=None, ge=1, le=60)
    duration: float | None = Field(default=None, ge=0.5, le=300)
    theme: dict[str, Any] | None = None
    background: str | None = None
    backgroundGradientTo: str | None = None
    accentColor: str | None = None
    textColor: str | None = None
    surfaceColor: str | None = None
    borderColor: str | None = None
    html: str | None = Field(default=None, max_length=MAX_MOTION_HTML_CHARS)
    css: str | None = Field(default=None, max_length=MAX_MOTION_CSS_CHARS)
    script: str | None = Field(default=None, max_length=MAX_MOTION_SCRIPT_CHARS)
    clipId: str | None = Field(default=None, max_length=120)
    removeIds: list[Annotated[str, Field(max_length=120)]] | None = Field(default=None, max_length=128)
    ids: list[Annotated[str, Field(max_length=120)]] | None = Field(default=None, max_length=128)
    clearOverrides: StrictBool = False
    unlock: StrictBool = False
    patches: list[dict[str, Any]] | None = Field(default=None, max_length=128)
    find: str | None = Field(default=None, max_length=MAX_MOTION_CSS_CHARS)
    replace: str | None = Field(default=None, max_length=MAX_MOTION_CSS_CHARS)
    replaceAll: StrictBool = False
    position: Literal["front", "back", "forward", "backward"] | None = None


async def edit_motion_document(projects, project_id: UUID, command_id: UUID, edit: MotionEditInput,
                               *, session: str, source: str,
                               execute: Callable[[Command], Awaitable[CommandReceipt]] | None = None) -> dict[str, Any]:
    params = edit.model_dump(mode="json", exclude_unset=True)
    is_create = edit.create or (edit.action == "save_files" and edit.editorId is None)
    item_id = None
    if is_create:
        if edit.action != "save_files":
            raise MotionEditInputError(contract_text("motion_create_action"), 422, code="motion_create_action")
        editor_id = edit.editorId or uuid5(command_id, "motion-editor")
        document, result = build_new_motion_document(
            project_id=project_id, editor_id=editor_id, html=edit.html or "", css=edit.css or "",
            script=edit.script or "", theme=edit.theme, width=edit.width or 1920,
            height=edit.height or 1080, fps=edit.fps or 30, duration=edit.duration or 8.0,
        )
        command = {"type": "editor.create", "payload": {"document": document}}
        if edit.x is not None or edit.y is not None or edit.itemId is not None:
            if edit.x is None or edit.y is None:
                raise MotionEditInputError(contract_text("motion_position_required"), 422, code="motion_position_required")
            item_id = edit.itemId or uuid5(command_id, "motion-item")
            command = {"type": "creation.batch", "payload": {"operations": [command, {
                "type": "canvas.show", "payload": {"item": {
                    "id": str(item_id), "projectId": str(project_id), "kind": "motion", "title": edit.title or "",
                    "position": {"x": edit.x, "y": edit.y},
                    "width": edit.canvasWidth or 352.0, "height": edit.canvasHeight or 198.0,
                    "binding": {"role": "editor", "objectRef": {"id": str(editor_id), "kind": "motion"}},
                }},
            }]}}
        revision = 1
    else:
        if edit.editorId is None:
            raise MotionEditInputError(contract_text("motion_editor_required"), 422, code="motion_editor_required")
        editor_id = edit.editorId
        version = parse_motion_expected_version(editor_id, expected_version=edit.expectedVersion,
                                                expected_revision=edit.expectedRevision)
        revision = version["revision"]
        try:
            document = await CreationCanvas(projects).query(TypeAdapter(Query).validate_python({
                "type": "object.get", "projectId": project_id, "queryId": uuid5(command_id, "motion-basis"),
                "objectId": editor_id, "revision": revision,
            }))
        except (ContractError, ProjectError) as exc:
            err_code = exc.issue.code if isinstance(exc, ContractError) else exc.code
            if err_code != "missing_object":
                raise
            current = await CreationCanvas(projects).query(TypeAdapter(Query).validate_python({
                "type": "object.get", "projectId": project_id, "queryId": uuid5(command_id, "motion-current"),
                "objectId": editor_id,
            }))
            _ensure_motion_document_dict(current)
            current_rev = int(current.get("revision") or 1)
            if current_rev != revision:
                raise ProjectError(
                    contract_text("revision_conflict", current=current_rev, expected=revision),
                    409,
                    code="revision_conflict",
                ) from None
            document = current
        document, result = apply_motion_document_edit(
            document, "replace_composition" if edit.action == "save_files" else edit.action, params)
        command = {"type": "editor.save", "payload": {"document": document}, "expectedVersions": [version]}
    request = parse_command({**command, "commandId": command_id, "projectId": project_id})
    if execute is None:
        receipt = await asyncio.to_thread(projects.execute, request, session=session, source=source)
    else:
        receipt = await execute(request)
    value = receipt.model_dump(mode="json")
    if receipt.status == "rejected":
        if receipt.issues:
            value["code"] = receipt.issues[0].code
        return value
    revision = next((c.revision for c in receipt.changed if c.objectType == "editor_document" and c.id == editor_id), revision)
    return {**value, "editorId": str(editor_id), "revision": revision,
            "expectedVersion": f"editor_document:{editor_id}:{revision}", "edit": result,
            **({"itemId": str(item_id)} if item_id else {})}


def _empty_web_doc_for_size(width: int, height: int) -> dict[str, Any]:
    return {**_default_empty_web_doc(), "baseWidth": int(width), "baseHeight": int(height)}


def validate_motion_source_lengths(*, html: str | None = None, css: str | None = None, script: str | None = None) -> None:
    for section, value, limit in (("html", html, MAX_MOTION_HTML_CHARS), ("css", css, MAX_MOTION_CSS_CHARS),
                                  ("script", script, MAX_MOTION_SCRIPT_CHARS)):
        if value is not None and len(value) > limit:
            raise ProjectError(contract_text("motion_source_limit", section=section, limit=limit, size=len(value)),
                               422, code="motion_source_limit")


def _validate_stage_spec(*, width=None, height=None, fps=None, duration=None) -> None:
    MotionEditInput.model_validate({"action": "save_files", **{key: value for key, value in
        (("width", width), ("height", height), ("fps", fps), ("duration", duration)) if value is not None}})


def _normalize_theme_updates(base_theme, updates) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(updates, dict):
        raise MotionEditInputError(contract_text("motion_theme_object"), 422, code="motion_theme_object")
    theme = dict(base_theme or _default_empty_web_doc()["theme"])
    unknown = sorted(set(updates) - set(_THEME_ALL_COLOR_KEYS))
    if unknown:
        raise MotionEditInputError(contract_text("motion_theme_fields", fields=", ".join(unknown),
                                   allowed=", ".join(_THEME_ALL_COLOR_KEYS)), 422, code="motion_theme_fields")
    changed = []
    for key, raw in updates.items():
        if key in _THEME_REQUIRED_COLOR_KEYS and raw is None:
            continue
        if key in _THEME_OPTIONAL_COLOR_KEYS and (raw is None or isinstance(raw, str) and raw.strip().lower() in {"", "none", "null"}):
            if key in theme:
                theme.pop(key)
                changed.append(key)
            continue
        normalized = _normalize_hex_color(raw, "")
        if not normalized:
            raise MotionEditInputError(contract_text("motion_theme_color", field=key), 422, code="motion_theme_color")
        if theme.get(key) != normalized:
            changed.append(key)
        theme[key] = normalized
    return theme, changed


def parse_motion_expected_version(
    editor_id: UUID | str,
    *,
    expected_version: str | None = None,
    expected_revision: int | None = None,
) -> dict[str, Any]:
    target_id = UUID(str(editor_id))
    parsed_rev = None
    if expected_version:
        try:
            kind, raw_id, raw_revision = expected_version.split(":")
            parsed_rev = int(raw_revision)
            if kind != "editor_document" or UUID(raw_id) != target_id or parsed_rev < 1:
                raise ValueError
        except (ValueError, TypeError):
            raise MotionEditInputError(contract_text("motion_version_invalid", editor=target_id), 422,
                               code="motion_version_invalid") from None
    if expected_revision is not None:
        if type(expected_revision) is not int or expected_revision < 1 or parsed_rev is not None and parsed_rev != expected_revision:
            raise MotionEditInputError(contract_text("motion_version_invalid", editor=target_id), 422,
                               code="motion_version_invalid")
        parsed_rev = expected_revision
    if parsed_rev is None:
        entry = f'{{"objectType":"editor_document","id":"{target_id}","revision":REVISION}}'
        opt = f"--expected-version editor_document:{target_id}:REVISION"
        raise MotionEditInputError(
            contract_text("version_required", entries=entry, options=opt),
            422,
            code="version_required",
        )
    return {"objectType": "editor_document", "id": str(target_id), "revision": parsed_rev}


def _extract_input_views(data: dict[str, Any]) -> tuple[
    list[dict[str, Any]],
    list[dict[str, str]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[str],
]:
    slots: list[dict[str, Any]] = []
    texts: list[dict[str, str]] = []
    images: list[dict[str, Any]] = []
    videos: list[dict[str, Any]] = []
    audios: list[str] = []
    for item in data.get("inputs") or []:
        if not isinstance(item, dict):
            continue
        asset = item.get("asset") if isinstance(item.get("asset"), dict) else {}
        kind = str(asset.get("kind") or "")
        slot_id = str(item.get("id") or "")
        title = str(item.get("title") or "")
        slots.append(
            {
                "id": slot_id,
                "kind": kind,
                "assetId": str(asset.get("assetId") or ""),
                "revision": asset.get("revision"),
                "title": title,
            }
        )
        if kind == "text":
            texts.append({"title": title or slot_id, "content": ""})
        elif kind == "image":
            images.append({"title": title or slot_id, "width": None, "height": None})
        elif kind == "video":
            videos.append({"title": title or slot_id, "width": None, "height": None, "durationSeconds": None})
        elif kind == "audio":
            audios.append(title or slot_id)
    return slots, texts, images, videos, audios


def _ensure_motion_document_dict(document: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(document, dict) or document.get("kind") != "motion":
        raise ProjectError(contract_text("motion_kind_invalid"), 422, code="motion_kind_invalid")
    return document


def inspect_motion_document_scene(
    document: dict[str, Any],
    *,
    include_source: bool = False,
    clip_id: str | None = None,
    sections: list[str] | None = None,
    script_offset: int = 0,
    script_limit: int = 65536,
) -> dict[str, Any]:
    doc = _ensure_motion_document_dict(document)
    editor_id = str(doc["id"])
    revision = int(doc.get("revision") or 1)
    data = doc.get("data") if isinstance(doc.get("data"), dict) else {}
    width = int(data.get("width") or 1920)
    height = int(data.get("height") or 1080)
    fps = int(data.get("fps") or 30)
    duration = float(data.get("duration") or 8.0)
    working_web = (
        copy.deepcopy(data["web"])
        if isinstance(data.get("web"), dict)
        else _empty_web_doc_for_size(width, height)
    )
    slots, texts, images, videos, audios = _extract_input_views(data)
    effective_include_source = bool(include_source or clip_id or sections)
    snap, _, _, _, _ = execute_motion_edit(
        "inspect_scene",
        {
            "includeSource": effective_include_source,
            "clipId": clip_id,
            "sections": sections,
            "scriptOffset": script_offset,
            "scriptLimit": script_limit,
        },
        working_web=working_web,
        working_duration=duration,
        selected_ids=[],
        connected_texts=texts,
        connected_images=images,
        connected_videos=videos,
        audio_titles=audios,
    )
    return {
        "status": "ok",
        "editorId": editor_id,
        "revision": revision,
        "expectedVersion": f"editor_document:{editor_id}:{revision}",
        "width": width,
        "height": height,
        "fps": fps,
        "inputSlots": slots,
        **snap,
    }


def _raise_motion_edit_error(result: dict[str, Any], *, script_from_input: bool) -> None:
    if result.get("errorCode") == "role_restricted":
        clips = ", ".join(str(cid) for cid in (result.get("lockedIds") or ())) or "-"
        raise ProjectError(contract_text("role_restricted", clips=clips), 422, code="role_restricted")
    reason = str(result.get("errorReason") or "motion_edit_failed")
    raw_args = result.get("errorArgs") if isinstance(result.get("errorArgs"), dict) else {}
    known_input_reason = reason in {"motion_html_empty", "motion_patches_empty", "motion_upsert_args_invalid",
                                    "motion_patch_args_invalid", "motion_ids_empty"}
    rejected_input = isinstance(result, MotionEditInputRejection) and (
        reason != "motion_script_invalid" or script_from_input
    )
    error_type = MotionEditInputError if known_input_reason or rejected_input else ProjectError
    raise error_type(contract_text(reason, **raw_args), 422, code=reason)


def _validate_motion_document(candidate: dict[str, Any]) -> dict[str, Any]:
    try:
        return MotionDocument.model_validate(candidate).model_dump(mode="json")
    except ValidationError as exc:
        fields = ", ".join(
            dict.fromkeys(
                ".".join(str(p) for p in err["loc"]) or "document"
                for err in exc.errors(include_input=False, include_url=False)
            )
        )
        raise ProjectError(contract_text("motion_document_invalid", fields=fields), 422, code="motion_document_invalid") from None


def write_motion_inspect_sheets(
    inspect_res: dict[str, Any],
    target_dir: Path,
    *,
    revision: int,
    include_image: bool,
    writer: Callable[[Path, bytes], None],
) -> dict[str, Any]:
    from opendirector.application.motion.motion_reference_assets import decode_image_data_url

    out_copy = dict(inspect_res)
    for url_key, path_key, stem in (
        ("filmstripDataUrl", "filmstripPath", f"filmstrip-r{revision}"),
        ("mobileFilmstripDataUrl", "mobileFilmstripPath", f"filmstrip-mobile-r{revision}"),
    ):
        raw_url = out_copy.get(url_key)
        if not isinstance(raw_url, str) or not raw_url.startswith("data:image/"):
            continue
        decoded = decode_image_data_url(raw_url)
        if decoded is None:
            continue
        img_bytes, mime = decoded
        ext = ".png" if "png" in mime else ".jpg"
        chosen: Path | None = None
        for idx in range(1, 100):
            suffix = "" if idx == 1 else f"-{idx}"
            cand_file = target_dir / f"{stem}{suffix}{ext}"
            if not os.path.lexists(cand_file):
                chosen = cand_file
                break
        if chosen is None:
            raise ProjectError(contract_text("motion_inspect_sheet_limit"), 409, code="motion_inspect_sheet_limit")
        writer(chosen, img_bytes)
        out_copy = {path_key: str(chosen), **out_copy}
        if not include_image:
            out_copy.pop(url_key, None)
    return out_copy


def build_new_motion_document(
    *,
    project_id: UUID | str,
    editor_id: UUID | str,
    html: str,
    css: str = "",
    script: str = "",
    theme: dict[str, Any] | None = None,
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    duration: float = 8.0,
    inputs: list[dict[str, Any]] | None = None,
    input_connections: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    validate_motion_source_lengths(html=html, css=css, script=script)
    _validate_stage_spec(width=width, height=height, fps=fps, duration=duration)
    base_web = _empty_web_doc_for_size(width, height)
    merged_theme = base_web["theme"]
    if theme is not None:
        merged_theme, _ = _normalize_theme_updates(base_web["theme"], theme)
    res, next_web, next_dur, _, _ = execute_motion_edit(
        "replace_composition",
        {
            "html": html,
            "css": css,
            "script": script,
            "theme": merged_theme,
            "duration": round(float(duration), 2),
        },
        working_web=base_web,
        working_duration=round(float(duration), 2),
        selected_ids=[],
        connected_texts=[],
        connected_images=[],
        connected_videos=[],
        audio_titles=[],
    )
    if not res.get("ok"):
        _raise_motion_edit_error(res, script_from_input=True)
    next_web["baseWidth"] = width
    next_web["baseHeight"] = height
    next_web = sanitize_web_doc(next_web, fallback=base_web)
    candidate: dict[str, Any] = {
        "id": str(UUID(str(editor_id))),
        "projectId": str(UUID(str(project_id))),
        "kind": "motion",
        "revision": 1,
        "inputConnections": list(input_connections or ()),
        "data": {
            "width": width,
            "height": height,
            "fps": fps,
            "duration": next_dur,
            "web": next_web,
            **({"inputs": list(inputs)} if inputs else {}),
        },
    }
    return _validate_motion_document(candidate), res


def apply_motion_document_edit(
    document: dict[str, Any], action: str, params: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    doc = _ensure_motion_document_dict(document)
    data = copy.deepcopy(doc["data"])
    width, height = params.get("width") or data["width"], params.get("height") or data["height"]
    fps = params.get("fps") or data["fps"]
    _validate_stage_spec(width=width, height=height, fps=fps, duration=params.get("duration"))
    web = copy.deepcopy(data.get("web") or _empty_web_doc_for_size(width, height))
    args = {key: value for key, value in params.items() if value is not None}
    if action == "replace_composition":
        args.update(css=params.get("css") if params.get("css") is not None else web.get("css", ""),
                    script=params.get("script") if params.get("script") is not None else web.get("script", ""))
        if params.get("theme") is not None:
            args["theme"], _ = _normalize_theme_updates(web.get("theme"), params["theme"])
    elif action == "set_theme":
        colors = {key: params[key] for key in _THEME_ALL_COLOR_KEYS if key in params}
        if not colors and params.get("duration") is None:
            raise MotionEditInputError(contract_text("motion_theme_empty"), 422, code="motion_theme_empty")
        theme, _ = _normalize_theme_updates(web.get("theme"), colors)
        args.update({key: theme.get(key) for key in colors})
    elif action in {"upsert_clip", "reorder_clip"}:
        args["id"] = params.get("clipId")
    elif action not in {"patch_clips", "patch_css", "patch_script", "remove_clips"}:
        raise ProjectError(contract_text("motion_action_invalid", action=action), 422, code="motion_action_invalid")

    validate_motion_source_lengths(html=args.get("html"), css=args.get("css"), script=args.get("script"))
    if action in {"patch_css", "patch_script"} and args.get("find"):
        section = "css" if action == "patch_css" else "script"
        source = web.get(section, "")
        replaced = source.replace(args["find"], args.get("replace", ""), -1 if args.get("replaceAll") else 1)
        validate_motion_source_lengths(**{section: replaced})
    _, texts, images, videos, audios = _extract_input_views(data)
    result, next_web, duration, _, _ = execute_motion_edit(
        {"set_theme": "set_scene_theme", "upsert_clip": "upsert_clip_html"}.get(action, action), args,
        working_web=web, working_duration=data["duration"], selected_ids=[], connected_texts=texts,
        connected_images=images, connected_videos=videos, audio_titles=audios,
    )
    if not result.get("ok"):
        _raise_motion_edit_error(result, script_from_input=params.get("script") is not None)
    next_web.update(baseWidth=width, baseHeight=height)
    validate_motion_source_lengths(html=next_web.get("html"), css=next_web.get("css"), script=next_web.get("script"))
    updated = {**doc, "data": {**data, "width": width, "height": height, "fps": fps,
                               "duration": duration, "web": next_web}}
    return _validate_motion_document(updated), result
