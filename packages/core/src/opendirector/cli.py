"""Command-line access to OpenDirector's shared project services."""
import time

# The agent measures how much of a tool call is interpreter start-up and import
# time, so the clock has to be anchored before the imports below: anchoring it
# after them would hide the very cost being measured. It stays anchored there
# for the whole process, and each request says whether it is the process's
# first, because a command that waits in a loop must not bill its earlier waits
# as start-up.
STARTED = time.monotonic()

from contextlib import redirect_stdout
from enum import Enum
import errno
from hashlib import sha256
import inspect
import json
import os
from pathlib import Path
import socket
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID, uuid4, uuid5

import httpx
from pydantic import ValidationError
import typer
from typer._click.core import ParameterSource
from typer._click.exceptions import UsageError
from typer.core import TyperCommand

from opendirector.agent.skill_resources import SKILL_ENGLISH, helper_script, present
from opendirector.agent.canvas_links import canvas_link_guide
from opendirector.agent.command_help import COMMANDS, PLAN_COMPLETE_STEP_HELP, PLAN_SAVE_HELP, command_help
from opendirector.domain.creation.assets import (
    ASSET_DOWNLOAD_ENGLISH, ASSET_REVISION_HEADER, AssetDownloadFile, AssetDownloadReceipt,
)
from opendirector.domain.creation.commands import COMMAND_MODELS, command_fingerprint, parse_command
from opendirector.domain.creation.contract_messages import CONTRACT_MESSAGES, contract_message, kebab
from opendirector.domain.memory_errors import observation_error_message
from opendirector.domain.projects import ProjectError
from opendirector.domain.timeline_errors import timeline_error, timeline_error_message
from opendirector.domain.library.url_import import url_import_error, url_import_message
from opendirector.infrastructure.rename import rename_path
from opendirector.ports.files import CHUNK_BYTES, copy_verified_asset, stream_identity

# Set once this process has told the transport how it started, so later requests
# from the same process are not charged that start-up again.
_STARTUP_REPORTED = False

app = typer.Typer(no_args_is_help=True, help="Start OpenDirector and create or edit projects.",
    epilog="Run opendirector COMMAND --help for subcommands and usage. "
           "Place --project, --url and other global options before the command.")
GROUP_HELP = {
    "skill": "Browse installed skills or select a project with --project. / 浏览内置技能或通过 --project 指定工程。",
    "workshop": "Read and operate character replacement workshops shared with the UI.",
    "project": "List, inspect, create, rename, trash or restore projects.",
    "model": "Inspect available model configurations and input capabilities.",
    "voice": "List, create or delete voices on a configured speech service.",
    "asset": "Import or download files and manage registered project assets.",
    "canvas": "Display, arrange, hide and configure canvas items.",
    "video": "Create video generation nodes or trim a source video.",
    "audio": "Transcribe audio or video recordings and inspect transcription tasks.",
    "job": "Inspect, wait for, cancel or recover generation jobs.",
    "receipt": "Inspect persisted receipts for earlier commands or operation IDs.",
    "artifact": "Register files from the active agent execution directory.",
    "generation-spec": "Create, edit and restore generation settings and prompts.",
    "reference": "Add, update, restore or remove generation input references.",
    "generation": "Submit a configured generation task.",
    "result": "Select a generated result for adoption.",
    "editor": "Create and save editable media documents.",
    "timeline": "Discover resources for editable timelines.",
    "motion": "Inspect skills, inspect or edit scenes, preview frames and render Web Motion documents.",
    "pipeline": "Plan, run, pause, resume, cancel and retry canvas Pipelines.",
    "group": "Save and publish segment run plans.",
    "history": "Undo or redo reversible project operations.",
    "creation": "Apply multiple project operations atomically.",
    "plan": "Save or update a versioned plan snapshot for the active agent task.",
    "observation": "Record explicit bounded media observations into project memory.",
}
groups: dict[str, typer.Typer] = {}


def group(name: str) -> typer.Typer:
    if name not in groups:
        groups[name] = typer.Typer(no_args_is_help=True, help=GROUP_HELP[name])
        app.add_typer(groups[name], name=name)
    return groups[name]


# Discovery must not fall behind the parser: commands that are not built from a
# command model are described from the registered click command itself.
HIDDEN_COMMANDS = frozenset({"mcp", "capabilities", "serve", "dev", "desktop", "migration", "update", "version"})


def registered_commands():
    """Every registered subcommand with the fields it requires."""
    from typer.main import get_command

    def describe(label, command):
        parameters = [parameter for parameter in command.params if parameter.name not in {"help", "ctx"}]
        required = sorted(parameter.name for parameter in parameters if parameter.required)
        options = [" ".join(getattr(parameter, "opts", ()) or ()) or str(parameter.name).upper()
                   for parameter in parameters]
        summary = (command.help or (command.callback.__doc__ if command.callback else "") or "").strip()
        return {"command": label, "summary": summary.splitlines()[0] if summary else "",
                "required": required, "options": options}

    entries = []

    def walk(label, command):
        children = getattr(command, "commands", None)
        if isinstance(children, dict):
            for sub, child in children.items():
                walk(f"{label} {sub}", child)
        else:
            entries.append(describe(label, command))

    for name, command in get_command(app).commands.items():
        walk(name, command)
    return [entry for entry in entries if entry["command"] not in HIDDEN_COMMANDS]


def _call_with_identity(call, *args, identity=None, **arguments):
    if identity is not None:
        arguments["identity"] = identity
    return call(*args, **arguments)


@group("timeline").command("default-font", help="Find the bundled timeline font without opening a project.")
def timeline_default_font():
    from opendirector.installation import default_timeline_font
    path = default_timeline_font()
    try:
        manifest = json.loads((path.parent / "manifest.json").read_text(encoding="utf-8"))
        fingerprint = "sha256:" + sha256(path.read_bytes()).hexdigest()
        if fingerprint != manifest["fingerprint"]:
            raise timeline_error('timeline_bundled_font_fingerprint', 409)
    except (OSError, ValueError, KeyError):
        raise timeline_error('timeline_bundled_font_unavailable', 409) from None
    emit(dict(path=str(path), version=manifest["version"], fingerprint=fingerprint))


@group("timeline").command("export", help="Export an exact saved revision as a portable editable .timeline.zip.")
def timeline_export(ctx: typer.Context, editor_id: Annotated[UUID, typer.Option()],
                    revision: Annotated[int, typer.Option(min=1)], output: Annotated[Path, typer.Option()]):
    client = ctx.obj
    client.command = ctx.command_path
    if client.live:
        emit(_call_with_identity(client.call, "timeline_package_export", dict(editorId=str(editor_id), revision=revision, path=str(output)),
                                 identity=getattr(client, "operation_id", None)))
        return
    with client.http.stream("GET", client.path(f"/timelines/{editor_id}/package"), params={"revision": revision}) as response:
        if not response.is_success:
            response.read()
            raise client.response_error(response)
        # Exclusive creation keeps a failed download from overwriting a user's file.
        try:
            with output.open("xb") as stream:
                for chunk in response.iter_bytes(): stream.write(chunk)
        except BaseException:
            # An existing destination is never ours to remove.
            if not isinstance(sys.exc_info()[1], FileExistsError): output.unlink(missing_ok=True)
            raise
    emit(dict(path=str(output), editorId=str(editor_id), revision=revision))


def _cli_motion_msg(zh: str, en: str) -> str:
    return zh if os.environ.get("OPENDIRECTOR_LANGUAGE", "en-US").lower().startswith("zh") else en


def _motion_api_request(client, method: str, path: str, **kwargs):
    try:
        return client.request(method, path, **kwargs)
    except httpx.RequestError as error:
        message = _cli_motion_msg(
            "motion 子命令需要正在运行的 API，请启动 API 并检查 OPENDIRECTOR_API_URL。",
            "motion commands require a running API. Start the API and check OPENDIRECTOR_API_URL.",
        )
        raise ProjectError(f"{message} {error.request.url}", status=503, code="motion_api_unavailable") from error


def _motion_editor_payload(client, editor_id: UUID, *, snap: dict | None = None) -> dict:
    snap = snap if snap is not None else client.snapshot()
    project_id = str((snap.get("project") or {}).get("id") or (client.project if client.project is not None else "")).strip()
    if not project_id:
        raise ProjectError(
            _cli_motion_msg("缺少目标项目 ID，请通过 --project 指定。", "Target project ID is required; pass --project UUID."),
            status=400,
            code="invalid_project",
        )
    doc = next(
        (d for d in snap.get("editorDocuments", []) if str(d.get("id")) == str(editor_id) and d.get("kind") == "motion"),
        None,
    )
    if doc is None:
        raise ProjectError(
            _cli_motion_msg("未找到对应的动效编辑文档。", "Motion editor document not found."),
            status=404,
            code="missing_object",
        )
    data = doc.get("data") or {}
    web = data.get("web")
    if not isinstance(web, dict) or not str(web.get("html") or "").strip():
        raise ProjectError(
            _cli_motion_msg("动效编辑文档尚未包含可渲染的 Web 画面内容。", "Motion editor document does not contain renderable Web content."),
            status=422,
            code="invalid_input",
        )
    bindings = []
    for item in data.get("inputs") or []:
        asset = item.get("asset") or {}
        kind = asset.get("kind")
        if kind not in {"image", "video", "audio"}:
            continue
        bindings.append(
            {
                "id": str(item.get("id") or ""),
                "assetId": str(asset.get("assetId") or ""),
                "kind": kind,
                "title": str(item.get("title") or ""),
                "src": "",
            }
        )
    return {
        "projectId": project_id,
        "web": web,
        "width": int(data.get("width") or 1920),
        "height": int(data.get("height") or 1080),
        "fps": int(data.get("fps") or 30),
        "duration": float(data.get("duration") or 8.0),
        "mediaBindings": bindings,
        "audioVolume": float(data.get("audioVolume") if data.get("audioVolume") is not None else 1.0),
        "videoAudioVolume": float(data.get("videoAudioVolume") if data.get("videoAudioVolume") is not None else 1.0),
    }


@group("motion").command("skills", help="List built-in Web Motion Director skills and how to read them.")
def motion_skills(ctx: typer.Context):
    client = ctx.obj
    client.command = ctx.command_path
    if client.live:
        emit(_call_with_identity(client.call, "motion_skills", {}, identity=getattr(client, "operation_id", None)))
        return
    try:
        emit(_motion_api_request(client, "GET", "/api/creation/motion/skills"))
    except ProjectError as exc:
        if exc.code != "motion_api_unavailable":
            raise
        from opendirector.application.motion.motion_skills import motion_skills_catalog

        emit(motion_skills_catalog())


@group("motion").command("skill-read", help="Read a Web Motion Director skill (SKILL.md by default) or one of its reference files.")
def motion_skill_read(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Motion Director skill name, e.g. motion-director.")],
    file: Annotated[
        str | None,
        typer.Option("--file", help="Optional relative file path inside the skill, e.g. references/web-motion-cookbook.md."),
    ] = None,
):
    client = ctx.obj
    client.command = ctx.command_path
    if client.live:
        args: dict[str, object] = {"name": name}
        if file is not None:
            args["file"] = file
        emit(_call_with_identity(client.call, "motion_skill_read", args, identity=getattr(client, "operation_id", None)))
        return
    try:
        params = {"file": file} if file is not None else None
        emit(_motion_api_request(client, "GET", f"/api/creation/motion/skills/{quote(name, safe='')}", params=params))
    except ProjectError as exc:
        if exc.code != "motion_api_unavailable":
            raise
        from opendirector.application.motion.motion_skills import get_motion_skill_or_raise

        emit(get_motion_skill_or_raise(name, file))


def _read_cli_text_source(path: Path, *, max_bytes: int = 524288) -> str:
    if str(path) == "-":
        raw = sys.stdin.buffer.read(max_bytes + 1)
    else:
        with path.open("rb") as stream:
            raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"File {path} exceeds {max_bytes} bytes.")
    return raw.decode("utf-8-sig")


def _live_exec_path_arg(path: Path) -> str:
    if path.is_absolute():
        return str(path)
    cwd_cand = Path.cwd() / path
    if os.path.lexists(cwd_cand):
        return os.path.abspath(cwd_cand)
    return str(path)


def _resolve_motion_project_id(client) -> UUID:
    if client.project is not None:
        return UUID(str(client.project))
    snap = client.snapshot()
    raw = str((snap.get("project") or {}).get("id") or "").strip()
    if not raw:
        raise ProjectError(
            _cli_motion_msg("缺少目标项目 ID，请通过 --project 指定。", "Target project ID is required; pass --project UUID."),
            status=400,
            code="invalid_project",
        )
    return UUID(raw)


def _execute_cli_motion_edit(client, action: str, arguments: dict[str, object]) -> None:
    operation = getattr(client, "operation_id", None)
    if client.live:
        live_args = {k: v for k, v in arguments.items() if v is not None}
        live_args["action"] = action
        if operation is not None:
            live_args["operationId"] = str(operation)
        value = _call_with_identity(client.call, "motion_edit", live_args, identity=operation)
        emit(_enrich_motion_publish_receipt(client, value))
        return

    operation = operation or uuid4()
    params = dict(arguments)
    if params.get("htmlPath") is not None:
        params["html"] = _read_cli_text_source(Path(str(params["htmlPath"])))
    if params.get("cssPath") is not None:
        params["css"] = _read_cli_text_source(Path(str(params["cssPath"])))
    if params.get("scriptPath") is not None:
        params["script"] = _read_cli_text_source(Path(str(params["scriptPath"])))
    if params.get("patchesPath") is not None:
        raw_patches = json.loads(_read_cli_text_source(Path(str(params["patchesPath"]))))
        if not isinstance(raw_patches, list):
            raise ValueError("--file must contain a JSON array of clip patch objects.")
        params["patches"] = raw_patches

    project_id = _resolve_motion_project_id(client)
    for key in ("htmlPath", "cssPath", "scriptPath", "patchesPath"):
        params.pop(key, None)
    client.open()
    value = _motion_api_request(client, "POST", "/api/creation/motion/edit", json={
        "projectId": str(project_id), "commandId": str(operation),
        "edit": {"action": action, **{k: v for k, v in params.items() if v is not None}},
    })
    emit(_enrich_motion_publish_receipt(client, value))


@group("motion").command("scene", help="Inspect a Motion document clip summary, theme, input slots, and optional scoped source without an edit lease.")
def motion_scene(
    ctx: typer.Context,
    editor_id: Annotated[UUID, typer.Option(help="Motion editor document UUID.")],
    revision: Annotated[int | None, typer.Option(min=1, help="Optional historical document revision.")] = None,
    include_source: Annotated[bool, typer.Option("--include-source", help="Include HTML/CSS/script source sections (enabled automatically with --clip-id or --section/--sections).")] = False,
    clip_id: Annotated[str | None, typer.Option("--clip-id", help="Scope HTML/CSS source to a single data-clip-id.")] = None,
    section: Annotated[
        list[str] | None,
        typer.Option("--section", "--sections", help="Limit source sections to html, css, or script (repeatable)."),
    ] = None,
    script_offset: Annotated[int, typer.Option(min=0, help="Character offset when reading script source.")] = 0,
    script_limit: Annotated[int, typer.Option(min=1000, max=65536, help="Maximum script characters to return.")] = 65536,
):
    client = ctx.obj
    client.command = ctx.command_path
    clean_sections: list[str] | None = None
    if section:
        invalid_sec = [s for s in section if s not in {"html", "css", "script"}]
        if invalid_sec:
            raise typer.BadParameter(f"--section accepts only html, css, or script (got {', '.join(invalid_sec)}).")
        clean_sections = list(section)
    effective_include_source = include_source or bool(clip_id) or bool(clean_sections)
    if client.live:
        args: dict[str, object] = {
            "editorId": str(editor_id),
            "includeSource": effective_include_source,
            "scriptOffset": script_offset,
            "scriptLimit": script_limit,
        }
        if revision is not None:
            args["revision"] = revision
        if clip_id is not None:
            args["clipId"] = clip_id
        if clean_sections:
            args["sections"] = clean_sections
        emit(_call_with_identity(client.call, "motion_scene", args, identity=getattr(client, "operation_id", None)))
        return
    from opendirector.application.motion.motion_composition import inspect_motion_document_scene

    doc = client.query("object.get", objectId=str(editor_id), **({"revision": revision} if revision is not None else {}))
    emit(
        inspect_motion_document_scene(
            doc,
            include_source=effective_include_source,
            clip_id=clip_id,
            sections=clean_sections,
            script_offset=script_offset,
            script_limit=script_limit,
        )
    )


@group("motion").command("save-files", help="Create a Motion document (and optional canvas node) or replace its composition from local HTML/CSS/JS files.")
def motion_save_files(
    ctx: typer.Context,
    editor_id: Annotated[UUID | None, typer.Option(help="Existing Motion editor UUID (or new deterministic UUID with --create).")] = None,
    create: Annotated[bool, typer.Option("--create", help="Create a new Motion document instead of updating an existing one.")] = False,
    expected_revision: Annotated[int | None, typer.Option(min=1, help="Expected revision when updating an existing Motion document.")] = None,
    expected_version: Annotated[str | None, typer.Option(help="Expected version editor_document:<UUID>:<revision> when updating.")] = None,
    html_file: Annotated[Path | None, typer.Option(help="HTML/SVG stage markup file path (- reads stdin).")] = None,
    html: Annotated[str | None, typer.Option(help="Inline HTML/SVG stage markup.")] = None,
    css_file: Annotated[Path | None, typer.Option(help="Scoped CSS3 stylesheet file path.")] = None,
    css: Annotated[str | None, typer.Option(help="Inline CSS3 stylesheet.")] = None,
    script_file: Annotated[Path | None, typer.Option(help="Deterministic per-frame JS body file path.")] = None,
    script: Annotated[str | None, typer.Option(help="Inline per-frame JS body.")] = None,
    theme: Annotated[str | None, typer.Option(help="Optional theme JSON object (e.g. '{\"background\":\"#0B1120\",\"accentColor\":\"#D6A85A\",\"textColor\":\"#F2F5FA\"}').")] = None,
    width: Annotated[int | None, typer.Option(min=320, max=3840, help="Stage width in even pixels.")] = None,
    height: Annotated[int | None, typer.Option(min=240, max=2160, help="Stage height in even pixels.")] = None,
    fps: Annotated[int | None, typer.Option(min=1, max=60, help="Frames per second.")] = None,
    duration: Annotated[float | None, typer.Option(min=0.5, max=300.0, help="Duration in seconds.")] = None,
    x: Annotated[float | None, typer.Option(help="Canvas X coordinate when creating a visible Motion node.")] = None,
    y: Annotated[float | None, typer.Option(help="Canvas Y coordinate when creating a visible Motion node.")] = None,
    canvas_width: Annotated[float | None, typer.Option(help="Canvas card width when creating a Motion node.")] = None,
    canvas_height: Annotated[float | None, typer.Option(help="Canvas card height when creating a Motion node.")] = None,
    title: Annotated[str | None, typer.Option(help="Canvas node title when creating a Motion node.")] = None,
    item_id: Annotated[UUID | None, typer.Option(help="Optional deterministic canvas item UUID when creating a Motion node.")] = None,
):
    client = ctx.obj
    client.command = ctx.command_path
    if html_file is not None and html is not None:
        raise typer.BadParameter("Pass either --html-file or --html, not both.")
    if css_file is not None and css is not None:
        raise typer.BadParameter("Pass either --css-file or --css, not both.")
    if script_file is not None and script is not None:
        raise typer.BadParameter("Pass either --script-file or --script, not both.")
    if html_file is None and html is None:
        raise typer.BadParameter("Pass --html-file or --html.")
    if (x is None) != (y is None):
        raise typer.BadParameter("Pass both --x and --y when placing a Motion canvas node.")

    parsed_theme = None
    if theme is not None:
        parsed_theme = json.loads(theme)
        if not isinstance(parsed_theme, dict):
            raise typer.BadParameter("--theme must be a JSON object.")

    args: dict[str, object] = {
        "create": create or (editor_id is None),
        "editorId": str(editor_id) if editor_id is not None else None,
        "itemId": str(item_id) if item_id is not None else None,
        "expectedRevision": expected_revision,
        "expectedVersion": expected_version,
        "theme": parsed_theme,
        "width": width,
        "height": height,
        "fps": fps,
        "duration": duration,
        "x": x,
        "y": y,
        "canvasWidth": canvas_width,
        "canvasHeight": canvas_height,
        "title": title,
        "html": html,
        "css": css,
        "script": script,
    }
    for key_file, key_inline, key_path in (
        (html_file, "html", "htmlPath"),
        (css_file, "css", "cssPath"),
        (script_file, "script", "scriptPath"),
    ):
        if key_file is not None:
            if str(key_file) == "-":
                args[key_inline] = _read_cli_text_source(key_file)
            elif client.live:
                args[key_path] = _live_exec_path_arg(key_file)
            else:
                args[key_path] = str(key_file)
    _execute_cli_motion_edit(client, "save_files", args)


@group("motion").command("set-theme", help="Update Motion stage theme colors and/or duration without rewriting HTML or CSS.")
def motion_set_theme(
    ctx: typer.Context,
    editor_id: Annotated[UUID, typer.Option(help="Motion editor document UUID.")],
    expected_revision: Annotated[int | None, typer.Option(min=1, help="Expected current editor_document revision.")] = None,
    expected_version: Annotated[str | None, typer.Option(help="Expected version editor_document:<UUID>:<revision>.")] = None,
    background: Annotated[str | None, typer.Option(help="Primary background color (#RRGGBB).")] = None,
    background_gradient_to: Annotated[str | None, typer.Option(help="Secondary gradient color (#RRGGBB or 'none' to clear).")] = None,
    accent_color: Annotated[str | None, typer.Option(help="Primary accent color (#RRGGBB).")] = None,
    text_color: Annotated[str | None, typer.Option(help="Primary ink color (#RRGGBB).")] = None,
    surface_color: Annotated[str | None, typer.Option(help="Surface tint color (#RRGGBB or 'none' to clear).")] = None,
    border_color: Annotated[str | None, typer.Option(help="Hairline border color (#RRGGBB or 'none' to clear).")] = None,
    duration: Annotated[float | None, typer.Option(min=0.5, max=300.0, help="Updated duration in seconds.")] = None,
):
    client = ctx.obj
    client.command = ctx.command_path
    _execute_cli_motion_edit(
        client,
        "set_theme",
        {
            "editorId": str(editor_id),
            "expectedRevision": expected_revision,
            "expectedVersion": expected_version,
            "background": background,
            "backgroundGradientTo": background_gradient_to,
            "accentColor": accent_color,
            "textColor": text_color,
            "surfaceColor": surface_color,
            "borderColor": border_color,
            "duration": duration,
        },
    )


@group("motion").command("upsert-clip", help="Insert or replace a single [data-clip-id] HTML block and optional scoped CSS.")
def motion_upsert_clip(
    ctx: typer.Context,
    editor_id: Annotated[UUID, typer.Option(help="Motion editor document UUID.")],
    clip_id: Annotated[str, typer.Option("--clip-id", help="Target data-clip-id identifier.")],
    expected_revision: Annotated[int | None, typer.Option(min=1, help="Expected current editor_document revision.")] = None,
    expected_version: Annotated[str | None, typer.Option(help="Expected version editor_document:<UUID>:<revision>.")] = None,
    html_file: Annotated[Path | None, typer.Option(help="Clip HTML snippet file (- reads stdin).")] = None,
    html: Annotated[str | None, typer.Option(help="Inline clip HTML snippet.")] = None,
    css_file: Annotated[Path | None, typer.Option(help="Optional scoped CSS snippet file.")] = None,
    css: Annotated[str | None, typer.Option(help="Optional inline scoped CSS snippet.")] = None,
    remove_id: Annotated[list[str] | None, typer.Option("--remove-id", help="Additional clip IDs to remove atomically (repeatable).")] = None,
    clear_overrides: Annotated[bool, typer.Option("--clear-overrides", help="Clear existing non-lane overrides for this clip.")] = False,
    unlock: Annotated[bool, typer.Option("--unlock", help="Allow modifying or removing locked clip(s) when authorized.")] = False,
):
    client = ctx.obj
    client.command = ctx.command_path
    if (html_file is None) == (html is None):
        raise typer.BadParameter("Pass exactly one of --html-file or --html.")
    if css_file is not None and css is not None:
        raise typer.BadParameter("Pass either --css-file or --css, not both.")
    args: dict[str, object] = {
        "editorId": str(editor_id),
        "clipId": clip_id,
        "expectedRevision": expected_revision,
        "expectedVersion": expected_version,
        "html": html,
        "css": css,
        "removeIds": list(remove_id) if remove_id else None,
        "clearOverrides": clear_overrides,
        "unlock": unlock,
    }
    if html_file is not None:
        if str(html_file) == "-":
            args["html"] = _read_cli_text_source(html_file)
        elif client.live:
            args["htmlPath"] = _live_exec_path_arg(html_file)
        else:
            args["htmlPath"] = str(html_file)
    if css_file is not None:
        if str(css_file) == "-":
            args["css"] = _read_cli_text_source(css_file)
        elif client.live:
            args["cssPath"] = _live_exec_path_arg(css_file)
        else:
            args["cssPath"] = str(css_file)
    _execute_cli_motion_edit(client, "upsert_clip", args)


@group("motion").command("patch-clips", help="Apply non-destructive timing, copy, typography, or layout overrides to one or more clips.")
def motion_patch_clips(
    ctx: typer.Context,
    editor_id: Annotated[UUID, typer.Option(help="Motion editor document UUID.")],
    expected_revision: Annotated[int | None, typer.Option(min=1, help="Expected current editor_document revision.")] = None,
    expected_version: Annotated[str | None, typer.Option(help="Expected version editor_document:<UUID>:<revision>.")] = None,
    patches: Annotated[str | None, typer.Option(help="JSON array of clip patch objects, e.g. '[{\"id\":\"hero\",\"dy\":-24}]'.")] = None,
    file: Annotated[Path | None, typer.Option(help="JSON file containing an array of clip patch objects (- reads stdin).")] = None,
    unlock: Annotated[bool, typer.Option("--unlock", help="Allow modifying locked clip(s) when authorized.")] = False,
):
    client = ctx.obj
    client.command = ctx.command_path
    if (patches is None) == (file is None):
        raise typer.BadParameter("Pass exactly one of --patches or --file.")
    args: dict[str, object] = {
        "editorId": str(editor_id),
        "expectedRevision": expected_revision,
        "expectedVersion": expected_version,
        "unlock": unlock,
    }
    if patches is not None:
        parsed = json.loads(patches)
        if not isinstance(parsed, list):
            raise typer.BadParameter("--patches must be a JSON array.")
        args["patches"] = parsed
    elif file is not None:
        if str(file) == "-":
            parsed = json.loads(_read_cli_text_source(file))
            if not isinstance(parsed, list):
                raise typer.BadParameter("--file stdin must contain a JSON array.")
            args["patches"] = parsed
        elif client.live:
            args["patchesPath"] = _live_exec_path_arg(file)
        else:
            args["patchesPath"] = str(file)
    _execute_cli_motion_edit(client, "patch_clips", args)


@group("motion").command("patch-css", help="Patch a targeted snippet in web.css or replace web.css from a file.")
def motion_patch_css(
    ctx: typer.Context,
    editor_id: Annotated[UUID, typer.Option(help="Motion editor document UUID.")],
    expected_revision: Annotated[int | None, typer.Option(min=1, help="Expected current editor_document revision.")] = None,
    expected_version: Annotated[str | None, typer.Option(help="Expected version editor_document:<UUID>:<revision>.")] = None,
    find: Annotated[str | None, typer.Option(help="Exact CSS snippet to find in web.css.")] = None,
    replace: Annotated[str | None, typer.Option(help="Replacement CSS snippet.")] = None,
    replace_all: Annotated[bool, typer.Option("--replace-all", help="Replace all occurrences of --find.")] = False,
    css_file: Annotated[Path | None, typer.Option(help="Replace entire web.css from file (- reads stdin).")] = None,
    css: Annotated[str | None, typer.Option(help="Replace entire web.css from inline string.")] = None,
):
    client = ctx.obj
    client.command = ctx.command_path
    has_find = find is not None
    has_full = css_file is not None or css is not None
    if has_find == has_full:
        raise typer.BadParameter("Pass either --find/--replace or --css-file/--css.")
    if css_file is not None and css is not None:
        raise typer.BadParameter("Pass either --css-file or --css, not both.")
    args: dict[str, object] = {
        "editorId": str(editor_id),
        "expectedRevision": expected_revision,
        "expectedVersion": expected_version,
        "find": find,
        "replace": replace if replace is not None else ("" if has_find else None),
        "replaceAll": replace_all,
        "css": css,
    }
    if css_file is not None:
        if str(css_file) == "-":
            args["css"] = _read_cli_text_source(css_file)
        elif client.live:
            args["cssPath"] = _live_exec_path_arg(css_file)
        else:
            args["cssPath"] = str(css_file)
    _execute_cli_motion_edit(client, "patch_css", args)


@group("motion").command("patch-script", help="Patch a targeted snippet in web.script or replace web.script from a file.")
def motion_patch_script(
    ctx: typer.Context,
    editor_id: Annotated[UUID, typer.Option(help="Motion editor document UUID.")],
    expected_revision: Annotated[int | None, typer.Option(min=1, help="Expected current editor_document revision.")] = None,
    expected_version: Annotated[str | None, typer.Option(help="Expected version editor_document:<UUID>:<revision>.")] = None,
    find: Annotated[str | None, typer.Option(help="Exact JS snippet to find in web.script.")] = None,
    replace: Annotated[str | None, typer.Option(help="Replacement JS snippet.")] = None,
    replace_all: Annotated[bool, typer.Option("--replace-all", help="Replace all occurrences of --find.")] = False,
    script_file: Annotated[Path | None, typer.Option(help="Replace entire web.script from file (- reads stdin).")] = None,
    script: Annotated[str | None, typer.Option(help="Replace entire web.script from inline string.")] = None,
):
    client = ctx.obj
    client.command = ctx.command_path
    has_find = find is not None
    has_full = script_file is not None or script is not None
    if has_find == has_full:
        raise typer.BadParameter("Pass either --find/--replace or --script-file/--script.")
    if script_file is not None and script is not None:
        raise typer.BadParameter("Pass either --script-file or --script, not both.")
    args: dict[str, object] = {
        "editorId": str(editor_id),
        "expectedRevision": expected_revision,
        "expectedVersion": expected_version,
        "find": find,
        "replace": replace if replace is not None else ("" if has_find else None),
        "replaceAll": replace_all,
        "script": script,
    }
    if script_file is not None:
        if str(script_file) == "-":
            args["script"] = _read_cli_text_source(script_file)
        elif client.live:
            args["scriptPath"] = _live_exec_path_arg(script_file)
        else:
            args["scriptPath"] = str(script_file)
    _execute_cli_motion_edit(client, "patch_script", args)


@group("motion").command("remove-clips", help="Remove one or more [data-clip-id] elements and their scoped CSS/overrides.")
def motion_remove_clips(
    ctx: typer.Context,
    editor_id: Annotated[UUID, typer.Option(help="Motion editor document UUID.")],
    clip_id: Annotated[list[str], typer.Option("--clip-id", help="Clip ID to remove (repeatable).")],
    expected_revision: Annotated[int | None, typer.Option(min=1, help="Expected current editor_document revision.")] = None,
    expected_version: Annotated[str | None, typer.Option(help="Expected version editor_document:<UUID>:<revision>.")] = None,
    unlock: Annotated[bool, typer.Option("--unlock", help="Allow removing locked clip(s) when authorized.")] = False,
):
    client = ctx.obj
    client.command = ctx.command_path
    _execute_cli_motion_edit(
        client,
        "remove_clips",
        {
            "editorId": str(editor_id),
            "expectedRevision": expected_revision,
            "expectedVersion": expected_version,
            "ids": list(clip_id),
            "unlock": unlock,
        },
    )


@group("motion").command("reorder-clip", help="Move a [data-clip-id] layer to front, back, forward, or backward.")
def motion_reorder_clip(
    ctx: typer.Context,
    editor_id: Annotated[UUID, typer.Option(help="Motion editor document UUID.")],
    clip_id: Annotated[str, typer.Option("--clip-id", help="Clip ID to reorder.")],
    position: Annotated[Literal["front", "back", "forward", "backward"], typer.Option("--position", help="Target stacking order: front, back, forward, or backward.")],
    expected_revision: Annotated[int | None, typer.Option(min=1, help="Expected current editor_document revision.")] = None,
    expected_version: Annotated[str | None, typer.Option(help="Expected version editor_document:<UUID>:<revision>.")] = None,
    unlock: Annotated[bool, typer.Option("--unlock", help="Allow reordering a locked clip when authorized.")] = False,
):
    client = ctx.obj
    client.command = ctx.command_path
    _execute_cli_motion_edit(
        client,
        "reorder_clip",
        {
            "editorId": str(editor_id),
            "expectedRevision": expected_revision,
            "expectedVersion": expected_version,
            "clipId": clip_id,
            "position": position,
            "unlock": unlock,
        },
    )


def _parse_csv_floats(raw: str | None, flag: str) -> list[float] | None:
    if raw is None or not raw.strip():
        return None
    try:
        vals = [float(part.strip()) for part in raw.split(",") if part.strip()]
    except ValueError:
        raise typer.BadParameter(f"{flag} expects comma-separated numbers (e.g. 0.5,2.4,5.0).") from None
    if not vals:
        raise typer.BadParameter(f"{flag} expects at least one number.")
    return vals


def _parse_csv_ints(raw: str | None, flag: str) -> list[int] | None:
    if raw is None or not raw.strip():
        return None
    try:
        vals = [int(part.strip()) for part in raw.split(",") if part.strip()]
    except ValueError:
        raise typer.BadParameter(f"{flag} expects comma-separated integers (e.g. 0,30,60).") from None
    if not vals:
        raise typer.BadParameter(f"{flag} expects at least one integer.")
    return vals


@group("motion").command("inspect", help="Inspect rendered frames and layout diagnostics for a saved Motion document.")
def motion_inspect(
    ctx: typer.Context,
    editor_id: Annotated[UUID, typer.Option(help="Motion editor document UUID.")],
    mode: Annotated[Literal["overview", "range", "seam", "mobile"] | None, typer.Option(help="Sampling mode; inferred from --seam-at/--range/--mobile-preview when omitted.")] = None,
    clip_id: Annotated[str | None, typer.Option("--clip-id", help="Focus sampling around a specific data-clip-id.")] = None,
    target: Annotated[list[str] | None, typer.Option("--target", "--targets", help="Additional CSS selector to measure in frame diagnostics (repeatable).")] = None,
    times: Annotated[str | None, typer.Option("--times", help="Comma-separated sample timestamps in seconds, e.g. 0.5,2.4,5.8.")] = None,
    frame_indices: Annotated[str | None, typer.Option("--frame-indices", help="Comma-separated exact 0-based frame indices, e.g. 0,30,60.")] = None,
    time_range: Annotated[str | None, typer.Option("--range", help="Start and end seconds as START,END, e.g. 1.0,3.5.")] = None,
    count: Annotated[int | None, typer.Option(min=2, max=8, help="Number of sampled frames in overview/range mode (2..8).")] = None,
    seam_at: Annotated[float | None, typer.Option("--seam-at", min=0.0, help="Transition timestamp in seconds for seam inspection.")] = None,
    mobile_preview: Annotated[bool, typer.Option("--mobile-preview", help="Include a 360px phone-legibility contact sheet.")] = False,
    include_image: Annotated[bool, typer.Option("--include-image", help="Include Base64 filmstripDataUrl in JSON stdout.")] = False,
    output_dir: Annotated[Path | None, typer.Option("--output-dir", help="Write labeled JPEG contact sheets into this directory instead of inline Base64.")] = None,
):
    client = ctx.obj
    client.command = ctx.command_path
    parsed_times = _parse_csv_floats(times, "--times")
    parsed_indices = _parse_csv_ints(frame_indices, "--frame-indices")
    parsed_range = _parse_csv_floats(time_range, "--range")
    if parsed_range is not None and len(parsed_range) != 2:
        raise typer.BadParameter("--range expects exactly two comma-separated numbers: START,END.")

    if client.live:
        args: dict[str, object] = {
            "editorId": str(editor_id),
            "includeImage": include_image,
            "mobilePreview": mobile_preview,
        }
        if mode is not None:
            args["mode"] = mode
        if clip_id is not None:
            args["clipId"] = clip_id
        if target:
            args["targets"] = list(target)
        if parsed_times is not None:
            args["times"] = parsed_times
        if parsed_indices is not None:
            args["frameIndices"] = parsed_indices
        if parsed_range is not None:
            args["range"] = parsed_range
        if count is not None:
            args["count"] = count
        if seam_at is not None:
            args["seamAt"] = seam_at
        if output_dir is not None:
            args["outputDir"] = str(output_dir)
        emit(_call_with_identity(client.call, "motion_inspect", args, identity=getattr(client, "operation_id", None)), compact=True)
        return

    snap = client.snapshot()
    doc_entry = next(
        (d for d in snap.get("editorDocuments", []) if str(d.get("id")) == str(editor_id) and d.get("kind") == "motion"),
        None,
    )
    revision = int((doc_entry or {}).get("revision") or 1)
    body = _motion_editor_payload(client, editor_id, snap=snap)
    body.pop("audioVolume", None)
    body.pop("videoAudioVolume", None)
    if mode is not None:
        body["mode"] = mode
    if clip_id is not None:
        body["clipId"] = clip_id
    if target:
        body["targets"] = list(target)
    if parsed_times is not None:
        body["times"] = parsed_times
    if parsed_indices is not None:
        body["frameIndices"] = parsed_indices
    if parsed_range is not None:
        body["range"] = parsed_range
    if count is not None:
        body["count"] = count
    if seam_at is not None:
        body["seamAt"] = seam_at
    if mobile_preview:
        body["mobilePreview"] = True
    body["includeImage"] = include_image or (output_dir is not None)
    res = _motion_api_request(client, "POST", "/api/creation/motion/inspect-frames", json=body)
    if output_dir is not None and isinstance(res, dict) and res.get("ok"):
        from opendirector.application.motion.motion_composition import write_motion_inspect_sheets

        output_dir.mkdir(parents=True, exist_ok=True)

        def _write_local_sheet(chosen: Path, img_bytes: bytes) -> None:
            with chosen.open("xb") as dst:
                dst.write(img_bytes)

        res = write_motion_inspect_sheets(
            res,
            output_dir,
            revision=revision,
            include_image=include_image,
            writer=_write_local_sheet,
        )
    emit(res, compact=True)
    if isinstance(res, dict) and res.get("ok") is False:
        raise typer.Exit(1)


def _enrich_motion_publish_receipt(client, value: dict) -> dict:
    if value.get("status") == "rejected":
        emit(value)
        raise typer.Exit(1)
    canvas_versions = {
        item["id"]: item["revision"]
        for item in value.get("changed", [])
        if item.get("objectType") == "canvas_item"
    }
    if not canvas_versions:
        return value
    enriched = {**value, "canvasItems": []}
    try:
        for item_id, revision in canvas_versions.items():
            item = client.query("object.get", objectId=item_id, revision=revision)
            enriched["canvasItems"].append(
                {
                    **{
                        field: item[field]
                        for field in ("id", "kind", "revision", "parentId", "position", "width", "height", "visible")
                    },
                    **({"autoLayout": item["autoLayout"]} if item.get("autoLayout") else {}),
                    "coordinateSpace": "canvas" if item["parentId"] is None else "parent",
                }
            )
    except (ProjectError, OSError, httpx.HTTPError) as error:
        enriched["geometryReadError"] = str(error)
    return enriched


def _stream_motion_download(client, url_path: str, output: Path) -> None:
    try:
        with client.http.stream("GET", url_path) as response:
            if not response.is_success:
                response.read()
                raise client.response_error(response)
            try:
                with output.open("xb") as stream:
                    for chunk in response.iter_bytes():
                        stream.write(chunk)
            except BaseException:
                if not isinstance(sys.exc_info()[1], FileExistsError):
                    output.unlink(missing_ok=True)
                raise
    except httpx.RequestError as error:
        message = _cli_motion_msg(
            "下载动效导出视频需要正在运行的 API，请检查 OPENDIRECTOR_API_URL。",
            "Downloading the rendered Motion MP4 requires a running API. Check OPENDIRECTOR_API_URL.",
        )
        raise ProjectError(f"{message} {error.request.url}", status=503, code="motion_api_unavailable") from error


@group("motion").command(
    "render",
    help="Export a final Motion document to MP4, publish a linked video result, or both. Use motion inspect for iterative review before export.",
)
def motion_render(
    ctx: typer.Context,
    editor_id: Annotated[
        UUID | None,
        typer.Option(help="Motion editor document UUID; inferred from --publish-item-id when omitted."),
    ] = None,
    output: Annotated[Path | None, typer.Option(help="New local MP4 output path.")] = None,
    publish_item_id: Annotated[
        UUID | None,
        typer.Option(help="Source Motion canvas item UUID; publishes the rendered MP4 as a linked video node."),
    ] = None,
    title: Annotated[
        str | None,
        typer.Option(help="Published video node and asset title; defaults to <Motion title>.mp4."),
    ] = None,
    timeout: Annotated[float, typer.Option(min=5.0, max=600.0, help="Maximum wait in seconds (not milliseconds).")] = 300.0,
):
    if output is None and publish_item_id is None:
        raise typer.BadParameter("Pass --output, --publish-item-id, or both.")
    if editor_id is None and publish_item_id is None:
        raise typer.BadParameter("Pass --editor-id or --publish-item-id.")
    client = ctx.obj
    client.command = ctx.command_path
    if client.live:
        arguments: dict[str, object] = {"timeout": timeout}
        if editor_id is not None:
            arguments["editorId"] = str(editor_id)
        if output is not None:
            arguments["path"] = str(output)
        if publish_item_id is not None:
            arguments["publishItemId"] = str(publish_item_id)
        if title is not None:
            arguments["title"] = title
        if client.operation_id is not None:
            arguments["operationId"] = str(client.operation_id)
        value = client.call("motion_render", arguments, identity=client.operation_id)
        if publish_item_id is not None:
            value = _enrich_motion_publish_receipt(client, value)
        emit(value)
        return
    operation = client.operation_id or uuid4()
    resolved_editor_id = editor_id
    if publish_item_id is not None:
        if client.project is None:
            raise ProjectError("Select a project with --project UUID.")
        client.open()
        prep = _motion_api_request(
            client,
            "POST",
            "/api/creation/motion/publish-prepare",
            json={
                "projectId": str(client.project),
                "itemId": str(publish_item_id),
                "editorId": str(editor_id) if editor_id is not None else None,
                "commandId": str(operation),
                "title": title,
            },
        )
        if prep.get("replayed"):
            if output is not None:
                if prep.get("status") == "applied" and prep.get("assetId"):
                    if os.path.lexists(output):
                        asset = client.request("GET", client.path(f"/assets/{prep['assetId']}"))
                        digest = sha256()
                        with output.open("rb") as stream:
                            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                                digest.update(chunk)
                        if asset["fingerprint"] != "sha256:" + digest.hexdigest():
                            raise ProjectError(
                                "Operation ID was already used with different file content.",
                                409,
                                code="command_conflict",
                            )
                    else:
                        _stream_motion_download(client, client.path(f"/assets/{prep['assetId']}/content"), output)
                prep = {**prep, "path": str(output)}
            emit(_enrich_motion_publish_receipt(client, prep))
            return
        resolved_editor_id = UUID(str(prep["editorId"]))
    assert resolved_editor_id is not None
    if output is not None and os.path.lexists(output):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(output))
    body = _motion_editor_payload(client, resolved_editor_id)
    started = _motion_api_request(client, "POST", "/api/creation/motion/render-jobs", json=body)
    job_id = str(started["jobId"])
    deadline = time.monotonic() + timeout
    status = started
    while status.get("status") not in {"done", "failed", "cancelled"}:
        if time.monotonic() >= deadline:
            try:
                client.http.delete(f"/api/creation/motion/render-jobs/{job_id}")
            except Exception:
                pass
            raise ProjectError(
                _cli_motion_msg("动效导出等待超时。", "Timed out waiting for Web Motion MP4 render."),
                status=504,
                code="motion_render_failed",
            )
        time.sleep(0.5)
        status = _motion_api_request(client, "GET", f"/api/creation/motion/render-jobs/{job_id}")
    if status.get("status") != "done":
        err_code = str(
            status.get("errorCode")
            or ("motion_render_cancelled" if status.get("status") == "cancelled" else "motion_render_failed")
        )
        raise ProjectError(
            str(status.get("error") or _cli_motion_msg("Web 动效导出失败。", "Web Motion MP4 render failed.")),
            status=500,
            code=err_code,
        )
    if output is not None:
        _stream_motion_download(client, f"/api/creation/motion/render-jobs/{job_id}/video", output)
    if publish_item_id is not None:
        published = _motion_api_request(
            client,
            "POST",
            f"/api/creation/motion/render-jobs/{job_id}/publish",
            json={
                "projectId": str(client.project),
                "itemId": str(publish_item_id),
                "editorId": str(resolved_editor_id),
                "commandId": str(operation),
                "title": title,
            },
        )
        if output is not None:
            published = {**published, "path": str(output)}
        emit(_enrich_motion_publish_receipt(client, published))
        return
    emit(
        dict(
            jobId=job_id,
            editorId=str(resolved_editor_id),
            path=str(output),
            width=body["width"],
            height=body["height"],
            fps=body["fps"],
            duration=body["duration"],
        )
    )


@group("timeline").command("import", help="Import an editable bundle; default creates a new timeline.")
def timeline_import(ctx: typer.Context, file: Path, operation_id: Annotated[UUID, typer.Option()],
                    replace_editor: Annotated[UUID | None, typer.Option()] = None,
                    expected_revision: Annotated[int | None, typer.Option(min=1)] = None):
    from opendirector.domain.creation.timeline_packages import TimelinePackageImportRequest
    from opendirector.infrastructure.creation_files import file_identity
    client = ctx.obj
    client.command = ctx.command_path
    fingerprint, _ = file_identity(file)
    arguments = dict(operationId=str(operation_id), archiveFingerprint=fingerprint,
        replaceEditorId=str(replace_editor) if replace_editor else None, expectedRevision=expected_revision)
    handle = uuid5(operation_id, "archive-upload")
    request = TimelinePackageImportRequest.model_validate({**arguments, 'uploadHandle': handle})
    if client.live:
        value = client.call("timeline_package_import", {**arguments, 'path': str(file)}, identity=operation_id)
    else:
        client.open()
        try:
            client.request("GET", client.path(f"/timeline-package-imports/{operation_id}"))
            existing = True
        except ProjectError as error:
            if error.status != 404: raise
            existing = False
        if not existing:
            with file.open('rb') as stream:
                client.request("PUT", client.path(f"/uploads/{handle}"), content=stream,
                    headers={"X-Asset-Name": quote(file.name, safe=''), "X-Asset-Kind": "file"})
        value = client.request("POST", client.path("/timeline-package-imports"), json=request.model_dump(mode='json'))
    emit(value)
    if value['status'] != 'applied': raise typer.Exit(1)


@group("audio").command("transcribe", help="Transcribe one audio or video asset into text. Speaker segments depend on the model. Query the returned task ID.")
def audio_transcribe(ctx: typer.Context, asset_id: Annotated[UUID, typer.Option()],
                     operation_id: Annotated[UUID, typer.Option()],
                     model: Annotated[UUID | None, typer.Option(help='Speech recognition model configuration ID; prefers a ready model when omitted.')] = None):
    client = ctx.obj
    client.command = ctx.command_path
    if client.live:
        value = client.call('audio_transcribe', dict(taskId=str(operation_id), sourceAssetId=str(asset_id),
            **({'modelConfigId': str(model)} if model else {})), identity=operation_id)
    else:
        client.open()
        value = client.request('POST', client.path('/tool-tasks'), json=dict(id=str(operation_id),
            tool='audio-transcribe', sourceAssetIds=[str(asset_id)], parameters={},
            **({'modelConfigIds': {'audio.transcribe': str(model)}} if model else {})))
    emit(value)


@group("audio").command("transcription-task", help="Query a transcription task, request cancellation or publish its outputs.")
def transcription_task(ctx: typer.Context, task_id: Annotated[UUID, typer.Argument()],
                       action: Annotated[Literal['get', 'cancel', 'publish'], typer.Option()] = 'get'):
    tool_task_command(ctx, 'transcription_task', 'audio-transcribe', 'Select a transcription task.', task_id, action)


@group("video").command("compress", help="Compress one asset in the background; keeps the original. Query the returned task ID.")
def video_compress(ctx: typer.Context, asset_id: Annotated[UUID, typer.Option()],
                   operation_id: Annotated[UUID, typer.Option()],
                   preset: Annotated[Literal['quality', 'balanced', 'small', 'preview'], typer.Option()] = 'balanced'):
    client = ctx.obj
    client.command = ctx.command_path
    if client.live:
        value = client.call('video_compress', dict(taskId=str(operation_id), sourceAssetId=str(asset_id), preset=preset), identity=operation_id)
    else:
        client.open()
        value = client.request('POST', client.path('/tool-tasks'), json=dict(id=str(operation_id),
            tool='video-compress', sourceAssetIds=[str(asset_id)], parameters={'preset': preset}))
    emit(value)


def tool_task_command(ctx: typer.Context, name: str, tool: str, refusal: str, task_id: UUID, action: str):
    client = ctx.obj
    client.command = ctx.command_path
    if client.live:
        value = _call_with_identity(client.call, name, dict(taskId=str(task_id), action=action),
                                    identity=getattr(client, 'operation_id', None))
    else:
        value = client.request('GET', client.path(f'/tool-tasks/{task_id}'))
        if value['tool'] != tool:
            raise ProjectError(refusal, 422)
        if action != 'get':
            client.open()
            suffix = 'cancel' if action == 'cancel' else 'placement'
            value = client.request('POST', client.path(f'/tool-tasks/{task_id}/{suffix}'),
                json={'state': 'placed', 'policy': 'explicit'} if action == 'publish' else {})
    emit(value)


@group("video").command("compression-task", help="Query a compression task, request cancellation or publish its successful output.")
def compression_task(ctx: typer.Context, task_id: Annotated[UUID, typer.Argument()],
                     action: Annotated[Literal['get', 'cancel', 'publish'], typer.Option()] = 'get'):
    tool_task_command(ctx, 'compression_task', 'video-compress', 'Select a video compression task.', task_id, action)


@group("video").command("structure-reference", help="Render one video as a structure reference in the background; keeps the original. Query the returned task ID.")
def video_structure_reference(ctx: typer.Context, asset_id: Annotated[UUID, typer.Option()],
                              operation_id: Annotated[UUID, typer.Option()],
                              resolution: Annotated[Literal['480P', '720P'], typer.Option()] = '480P',
                              subjects: Annotated[str, typer.Option(help='Comma-separated subjects to color; people when omitted.')] = ''):
    client = ctx.obj
    client.command = ctx.command_path
    if client.live:
        value = client.call('video_structure_reference', dict(taskId=str(operation_id), sourceAssetId=str(asset_id),
                                                              resolution=resolution, subjects=subjects), identity=operation_id)
    else:
        client.open()
        value = client.request('POST', client.path('/tool-tasks'), json=dict(id=str(operation_id),
            tool='video-structure-reference', sourceAssetIds=[str(asset_id)], parameters={'resolution': resolution, 'prompt': subjects}))
    emit(value)


@group("video").command("structure-reference-task", help="Query a structure reference task, request cancellation or publish its successful output.")
def structure_reference_task(ctx: typer.Context, task_id: Annotated[UUID, typer.Argument()],
                             action: Annotated[Literal['get', 'cancel', 'publish'], typer.Option()] = 'get'):
    tool_task_command(ctx, 'structure_reference_task', 'video-structure-reference', 'Select a structure reference task.', task_id, action)


@group("video").command("blockout", help="Rebuild one video as a 3D blockout in the background; keeps the original. Query the returned task ID.")
def video_blockout(ctx: typer.Context, asset_id: Annotated[UUID, typer.Option()],
                   operation_id: Annotated[UUID, typer.Option()]):
    client = ctx.obj
    client.command = ctx.command_path
    if client.live:
        value = client.call('video_blockout', dict(taskId=str(operation_id), sourceAssetId=str(asset_id)), identity=operation_id)
    else:
        client.open()
        value = client.request('POST', client.path('/tool-tasks'), json=dict(id=str(operation_id),
            tool='video-blockout', sourceAssetIds=[str(asset_id)], parameters={}))
    emit(value)


@group("video").command("blockout-task", help="Query a video blockout task, request cancellation or publish its successful outputs.")
def blockout_task(ctx: typer.Context, task_id: Annotated[UUID, typer.Argument()],
                  action: Annotated[Literal['get', 'cancel', 'publish'], typer.Option()] = 'get'):
    tool_task_command(ctx, 'blockout_task', 'video-blockout', 'Select a video blockout task.', task_id, action)


class _CliCallError(ProjectError):
    def __init__(self, message: str, status: int = 400, *, code: str | None = None,
                 guidance: str | None = None, receipt_command: str | None = None):
        super().__init__(message, status, code=code)
        self.guidance = guidance
        self.receipt_command = receipt_command


class Client:
    def __init__(self, project, url, session, operation_id, take_over=False):
        self.project = project
        self.take_over = take_over
        self.command = "opendirector"
        self.session = str(session or uuid4())
        self.operation_id = operation_id
        self.gateway = dict(os.environ)
        self.live = bool(self.gateway.get("OPENDIRECTOR_AGENT_SOCKET") or self.gateway.get("OPENDIRECTOR_AGENT_HOST"))
        self.opened = False
        self.owns_session = session is None
        self._url = url
        self._http = None

    @property
    def http(self):
        if self._http is None:
            if self._url is None:
                chinese = os.environ.get('OPENDIRECTOR_LANGUAGE', '').lower().startswith('zh')
                message = ('当前数据目录没有可发现的服务。请启动 OpenDirector，或通过 --url 指定服务地址。'
                           if chinese else 'No server was found for this data directory. Start OpenDirector or specify --url.')
                raise ProjectError(message, 409, code='workspace_server_unavailable')
            self._http = httpx.Client(base_url=self._url, trust_env=False, timeout=120,
                headers={"X-OpenDirector-Request": "1", "X-OpenDirector-Session": self.session,
                         "Accept-Language": os.environ.get('OPENDIRECTOR_LANGUAGE', 'en-US')})
        return self._http

    @http.setter
    def http(self, value):
        self._http = value

    @staticmethod
    def response_error(response):
        try:
            value = response.json()
        except ValueError:
            value = None
        code = value.get('code') if isinstance(value, dict) else None
        if isinstance(value, dict) and isinstance(value.get('detail'), str):
            message = value['detail']
        else:
            message = response.text
        if not message.strip():
            message = f"HTTP {response.status_code} from {response.url}"
        return ProjectError(message, response.status_code, code=code if isinstance(code, str) else None)

    def request(self, method, path, **kwargs):
        response = self.http.request(method, path, **kwargs)
        if not response.is_success:
            raise self.response_error(response)
        return response.json()

    def path(self, suffix=""):
        if self.project is None:
            raise ProjectError("Select a project with --project UUID.")
        return f"/api/creation/projects/{self.project}{suffix}"

    def call(self, name, arguments, *, identity=None):
        global _STARTUP_REPORTED
        if not self.live:
            raise ProjectError("This operation requires an active agent execution context.")
        endpoint = self.gateway.get("OPENDIRECTOR_AGENT_HOST")
        connection = (socket.create_connection((endpoint, int(self.gateway["OPENDIRECTOR_AGENT_PORT"])), timeout=15)
                      if endpoint else socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
        with connection:
            connection.settimeout(SOCKET_TIMEOUT)
            if not endpoint:
                connection.connect(self.gateway["OPENDIRECTOR_AGENT_SOCKET"])
            first = not _STARTUP_REPORTED
            _STARTUP_REPORTED = True
            connection.sendall((json.dumps({
                "id": str(identity or uuid4()), "cliCommand": self.command, "projectId": str(self.project) if self.project else None, "name": name, "arguments": arguments,
                "timing": {"startedAt": STARTED, "sentAt": time.monotonic(), "firstCall": first},
            }) + "\n").encode())
            with connection.makefile("rb") as reader:
                response = json.loads(reader.readline(64 * 1024 * 1024))
        if response.get("error"):
            detail = response.get("value") if isinstance(response.get("value"), dict) else {}
            guidance = detail.get("guidance") if isinstance(detail.get("guidance"), str) else None
            receipt_command = detail.get("receiptCommand") if isinstance(detail.get("receiptCommand"), str) else None
            if guidance or receipt_command:
                raise _CliCallError(response["error"], code=response.get('code'),
                                    guidance=guidance, receipt_command=receipt_command)
            raise ProjectError(response["error"], code=response.get('code'))
        return response["value"]

    def models(self, *, identity=None):
        return (_call_with_identity(self.call, "read_project", {}, identity=identity)["models"] if self.live else
                self.request("GET", "/api/model-configs"))

    def snapshot(self, *, identity=None):
        return (_call_with_identity(self.call, "read_project", {}, identity=identity)["project"] if self.live else
                self.request("GET", self.path()))

    def turn_references(self, identities):
        context = self.call("read_project", {"referenceIds": list(dict.fromkeys(str(value) for value in identities))})
        return context["turnReferences"]

    def open(self):
        if not self.live and not self.opened:
            if self.take_over:
                self.request("POST", self.path("/edit-session"), headers={"X-OpenDirector-Persistent": "false"})
            elif self.owns_session or self.request("GET", self.path("/edit-session"))["mode"] != "edit":
                self.request("POST", self.path("/open"), headers={"X-OpenDirector-Client-Kind": "cli"})
            self.opened = True

    def execute(self, kind, payload, versions=(), preview=None, *, identity=None, read_geometry=True):
        operation = identity or self.operation_id or uuid4()
        arguments = dict(type=kind, payload=payload, expectedVersions=list(versions), expectedPreview=preview)
        if self.live:
            value = self.call("execute_command", arguments, identity=operation)
        else:
            command = parse_command({**arguments, "commandId": operation, "projectId": self.project})
            if kind not in {'project.create', 'project.trash', 'project.restore'}:
                self.open()
            # An accepted project.trash removes the directory and stores no
            # receipt, so repeating it (including with the same --operation-id)
            # is a 404. That 404 is reported here. The workspace maps it to
            # success only because the project it already listed is gone; a CLI
            # caller can pass a wrong id, and there is no receipt to replay.
            value = self.request("POST", self.path("/commands"), json=command.model_dump(mode="json"))
        if value.get("status") == "rejected":
            for issue in value.get("issues", []):
                message = contract_message(issue["code"], os.environ.get("OPENDIRECTOR_LANGUAGE", "en-US"),
                                           issue["message"])
                if message:
                    issue["message"] = message
            emit(value)
            raise typer.Exit(1)
        if value.get("status") == "accepted" and value.get("jobIds"):
            wait_command = ["opendirector"]
            if not self.live:
                wait_command.extend(["--url", str(httpx.URL(self._url)).rstrip("/")])
            wait_command.extend(["--project", value["projectId"], "job", "wait", *value["jobIds"], "--timeout", "60"])
            value = {**value, "next": {
                "description": "Wait for every accepted job in one call. On timeout, run the same wait command again.",
                "commands": [shlex.join(wait_command)],
            }}
        canvas_versions = {item["id"]: item["revision"] for item in value.get("changed", [])
                           if item["objectType"] == "canvas_item"}
        if kind.startswith("canvas."):
            for version in versions:
                if version["objectType"] == "canvas_item":
                    canvas_versions.setdefault(version["id"], version["revision"])
            canvas_item = payload.get("item")
            if canvas_item is not None:
                canvas_versions.setdefault(canvas_item["id"], canvas_item.get("revision", 1))
        if read_geometry and canvas_versions:
            value = {**value, "canvasItems": []}
            try:
                for item_id, revision in canvas_versions.items():
                    item = self.query("object.get", objectId=item_id, revision=revision)
                    value["canvasItems"].append({
                        **{field: item[field] for field in
                           ("id", "kind", "revision", "parentId", "position", "width", "height", "visible")},
                        **({"autoLayout": item["autoLayout"]} if item.get("autoLayout") else {}),
                        "coordinateSpace": "canvas" if item["parentId"] is None else "parent",
                    })
            except (ProjectError, OSError, httpx.HTTPError) as error:
                value["geometryReadError"] = str(error)
        return value

    def query(self, kind, *, identity=None, **arguments):
        result = (_call_with_identity(self.call, "query", {"type": kind, **arguments}, identity=identity) if self.live else
            self.request("POST", self.path("/queries"),
                json={"type": kind, "queryId": str(uuid4()), "projectId": str(self.project), **arguments}))
        if kind == "job.get" and result.get("status") == "succeeded" and result.get("asset"):
            views = self.query("job.status", objectIds=[result["id"]], waitSeconds=0)["jobs"]
            delivery = views[0].get("delivery") if views else None
            if delivery is not None:
                result = {**result, "delivery": delivery}
        return result


@app.callback()
def options(ctx: typer.Context,
            project: Annotated[UUID | None, typer.Option(envvar="OPENDIRECTOR_PROJECT_ID", help="Target project UUID.")] = None,
            url: Annotated[str | None, typer.Option(envvar="OPENDIRECTOR_API_URL", help="Running OpenDirector server.")] = None,
            session: Annotated[UUID | None, typer.Option(envvar="OPENDIRECTOR_SESSION", help="Existing authorized edit session.")] = None,
            operation_id: Annotated[UUID | None, typer.Option(help="Stable identity for safe replay or a confirmed plan step.")] = None,
            take_over: Annotated[bool, typer.Option("--take-over",
                help="Switch the editing window to preview. Normal writes can collaborate without takeover. Agents need user consent.")] = False):
    from opendirector.infrastructure.server_discovery import workspace_server_url
    if ctx.invoked_subcommand in {"update", "version"}:
        if ctx.get_parameter_source("url") != ParameterSource.COMMANDLINE:
            return
        client = Client(None, url, None, None)
    else:
        client = Client(project, url if ctx.invoked_subcommand == "mcp" else url or workspace_server_url(),
                        session, operation_id, take_over)
    ctx.obj = client

    def close():
        try:
            if client.opened and client.owns_session:
                client.request("DELETE", f"/api/creation/sessions/{client.session}")
        finally:
            if client._http is not None:
                client._http.close()
    ctx.call_on_close(close)


class LogLevel(str, Enum):
    debug = "debug"
    info = "info"
    warning = "warning"
    error = "error"
    critical = "critical"


PortOption = Annotated[int, typer.Option(min=1, max=65535, help="Local API port.")]
WebPortOption = Annotated[int, typer.Option(min=1, max=65535, help="Vite development port.")]
VideoGatewayOption = Annotated[Path | None, typer.Option(
    "--video-gateway", exists=True, dir_okay=False, readable=True,
    help="Video gateway configuration to start with the application; defaults to .opendirector/video-gateway.yaml in the "
         "data directory when that file exists. / 随应用启动的视频转发层配置；默认使用数据目录中已存在的 "
         ".opendirector/video-gateway.yaml。")]


JsonOutput = Annotated[bool, typer.Option("--json", help="Print JSON. / 输出 JSON。")]


@app.command("version", help="Show the local version, or the server version with --url. / 查看本地或 --url 指定服务的版本。")
def version(ctx: typer.Context, json_output: JsonOutput = False):
    from opendirector.cli_updates import report
    report(ctx.obj, "version", json_output)


@app.command("update", help="Check for updates without installing. / 检查更新，不执行安装。")
def update(ctx: typer.Context,
           check: Annotated[bool, typer.Option("--check", help="Show a summary. / 仅显示检查摘要。")] = False,
           dry_run: Annotated[bool, typer.Option("--dry-run", help="Preview upgrade steps. / 预览升级步骤。")] = False,
           json_output: JsonOutput = False):
    from opendirector.cli_updates import report
    if check and dry_run:
        raise typer.BadParameter("Choose --check or --dry-run. / 请只选 --check 或 --dry-run。")
    report(ctx.obj, "check" if check else "dry-run" if dry_run else "update", json_output)


@app.command("desktop", help="Open the desktop application installed with this terminal command. / 打开此终端命令所属的桌面应用。")
def desktop():
    executable = os.environ.get('OPENDIRECTOR_DESKTOP_EXECUTABLE')
    if not executable or not Path(executable).is_file():
        raise typer.BadParameter('Install the command from the desktop application menu. / 请从桌面应用菜单安装终端命令。')
    subprocess.Popen([executable], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


migration_cli = typer.Typer(no_args_is_help=True,
                            help="Check or copy legacy Desktop projects. / 检测或复制旧版桌面工程。")
app.add_typer(migration_cli, name='migration')


def _local_migration():
    from opendirector.infrastructure.legacy_migration import LegacyMigration
    from opendirector.installation import data_root, legacy_workspace
    if os.environ.get('OPENDIRECTOR_AGENT_SOCKET') or os.environ.get('OPENDIRECTOR_AGENT_HOST'):
        raise typer.BadParameter('Run migration from a user terminal. / 请在用户终端运行迁移。')
    return LegacyMigration(data_root(), legacy_workspace())


@migration_cli.command('detect', help='Inspect the legacy workspace without writing. / 只读检测旧版工作区。')
def migration_detect():
    emit(_local_migration().detect())


@migration_cli.command('run', help='Copy and verify legacy projects. / 复制并校验旧版工程。')
def migration_run(yes: Annotated[bool, typer.Option('--yes', help='Confirm copying. / 确认复制。')] = False,
                  preferred: Annotated[UUID | None, typer.Option(help='Copy this project first. / 优先复制此工程。')] = None):
    from threading import Event
    from opendirector.infrastructure.legacy_migration import MigrationProblem, migration_reason
    if not yes:
        raise typer.BadParameter('Run migration detect, then confirm with --yes. / 请先检测，再使用 --yes 确认。')
    try:
        result = _local_migration().run(stop=Event(), preferred=str(preferred) if preferred else None,
                                        report=lambda value: typer.echo(json.dumps(value, ensure_ascii=False), err=True))
    except MigrationProblem as error:
        emit({'code': migration_reason(error)})
        raise typer.Exit(1) from None
    emit(result)
    if result.get('settingsReason') or any(item['status'] in {'failed', 'skipped', 'conflict'} for item in result['results']):
        raise typer.Exit(1)


def skill_content(ctx: typer.Context, name: str | None = None, path: str | None = None):
    client = ctx.obj
    client.command = ctx.command_path
    params = {key: value for key, value in (("name", name), ("path", path)) if value is not None}
    if client.live:
        return client.call("skill_content", params)
    if client.project is not None:
        result = client.request("GET", client.path("/assistant/skills"), params=params)
        if name is None:
            return {"skills": result}
        if not isinstance(result, dict):
            raise ProjectError("服务端不支持读取技能，请更新 OpenDirector。", 409, code="skill_server_outdated")
        return result
    from opendirector.agent.skills import installed_catalog

    return present(installed_catalog(), name, path)


@group("skill").command("list", help="List available creative skills. / 列出可用创作技能。")
def skill_list(ctx: typer.Context):
    emit(skill_content(ctx))


@group("skill").command("show", help="Read instructions and list resources. / 查看技能说明和资源清单。")
def skill_show(ctx: typer.Context, name: str):
    emit(skill_content(ctx, name))


@group("skill").command("read", help="Read a UTF-8 resource by relative path. / 按相对路径读取 UTF-8 资源。")
def skill_read(ctx: typer.Context, name: str, path: str):
    emit(skill_content(ctx, name, path))


@group("skill").command("exec", context_settings={"allow_extra_args": True},
    help="Run an installed Python helper locally. Pass arguments after --. / 在本机运行内置脚本，用 -- 分隔脚本参数。")
def skill_exec(ctx: typer.Context, name: str, script: str):
    from opendirector.agent.skills import installed_catalog

    catalog = installed_catalog()
    path = helper_script(catalog, name, script)
    if ctx.obj.live or ctx.obj.project is not None:
        selected = skill_content(ctx, name)
        if selected.get("source") != "builtin" or selected.get("digest") != present(catalog, name)["digest"]:
            raise ProjectError("所选技能与本机内置版本不一致。", 409, code="skill_version_mismatch")
    raise typer.Exit(subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(path), *ctx.args],
                                    check=False).returncode)


@app.command("serve", help="Start the API and serve the built application.")
def serve(port: PortOption = 8000, web_port: WebPortOption = 5173, log_level: LogLevel = LogLevel.info,
          video_gateway: VideoGatewayOption = None):
    from opendirector.launcher import start
    raise typer.Exit(start("serve", port, web_port, log_level.value, video_gateway))


@app.command("dev", help="Start the API and Vite development server.")
def dev(port: PortOption = 8000, web_port: WebPortOption = 5173, log_level: LogLevel = LogLevel.info,
        video_gateway: VideoGatewayOption = None):
    from opendirector.launcher import start
    raise typer.Exit(start("dev", port, web_port, log_level.value, video_gateway))


def emit(value, *, compact=False):
    if isinstance(value, dict) and "changed" in value:
        value = dict(value)
        for object_type, field in (("asset", "assetIds"), ("canvas_item", "itemIds"), ("generation_spec", "specIds")):
            identities = [item["id"] for item in value["changed"] if item["objectType"] == object_type]
            if identities:
                value[field] = identities
                if len(identities) == 1:
                    value[field[:-1]] = identities[0]
    typer.echo(json.dumps(value, ensure_ascii=False, indent=None if compact else 2,
                         separators=(",", ":") if compact else None))


def summarize(snapshot):
    """Identity and status of every object, without bodies the agent rarely needs."""
    return {
        "project": {key: snapshot["project"][key] for key in ("id", "name", "revision") if key in snapshot["project"]},
        "counts": {key: len(snapshot.get(key, ())) for key in
                   ("assets", "generationSpecs", "references", "canvasItems", "editorDocuments", "jobs", "results")},
        "assets": [{"id": asset["id"], "kind": asset["kind"], "name": asset["name"],
                    "durationSeconds": asset.get("metadata", {}).get("durationSeconds"),
                    "width": asset.get("metadata", {}).get("width"), "height": asset.get("metadata", {}).get("height")}
                   for asset in snapshot.get("assets", ())],
        "canvasItems": [{"id": item["id"], "revision": item["revision"], "kind": item.get("kind"),
                         "title": item.get("title"), "visible": item.get("visible", True),
                         **({"autoLayout": item["autoLayout"]} if item.get("autoLayout") else {}),
                         "binding": {"role": item["binding"]["role"],
                                     "objectRef": item["binding"].get("objectRef", {}).get("id") or
                                                  item["binding"].get("objectRef", {}).get("assetId")} }
                        for item in snapshot.get("canvasItems", ())],
        "generationSpecs": [{"id": spec["id"], "revision": spec["revision"],
                             "modelConfigId": spec.get("modelConfigId"), "currentResultId": spec.get("currentResultId"),
                             "purpose": spec.get("purpose")} for spec in snapshot.get("generationSpecs", ())],
        "jobs": [{"id": job["id"], "revision": job["revision"], "status": job["status"], "phase": job.get("phase")}
                 for job in snapshot.get("jobs", ())],
        "results": [{"id": result["id"], "assetId": result["asset"]["assetId"], "jobId": result["jobId"]}
                    for result in snapshot.get("results", ())],
        # Identities only: reference.update and reference.remove take a reference
        # ID, and editor.save takes an editor ID, so dropping these would make
        # the summary the one read that cannot start an edit.
        "references": [{"id": reference["id"], "revision": reference["revision"],
                        "targetSpecId": reference["targetSpecId"], "binding": reference["binding"],
                        "role": reference.get("role"), "order": reference.get("order"),
                        "active": reference.get("active", True)}
                       for reference in snapshot.get("references", ())],
        "editorDocuments": [{"id": document["id"], "revision": document["revision"],
                             "kind": document.get("kind"), "title": document.get("title")}
                            for document in snapshot.get("editorDocuments", ())],
        "canvasLinks": canvas_link_guide(),
    }


@group("project").command("show", help="Read the current authoritative project snapshot, a compact summary, or specific canvas items.")
def project_show(ctx: typer.Context,
                 summary: Annotated[bool, typer.Option("--summary", help="Print identities, revisions and status without full records.")] = False,
                 view: Annotated[Literal["full", "summary"], typer.Option("--view", help="Server-side full snapshot or compact object summary.")] = "full",
                 item_id: Annotated[list[UUID] | None, typer.Option("--item-id", help="Scope output to specific canvas item UUIDs. Repeat for multiple items.")] = None):
    client = ctx.obj
    client.command = ctx.command_path
    if summary and (view != "full" or item_id):
        raise typer.BadParameter("Do not combine --summary with --view summary or --item-id.")
    if summary:
        if client.live:
            context = _call_with_identity(client.call, "read_project", {}, identity=getattr(client, "operation_id", None))
            value = summarize(context["project"])
            emit({**value, "turnReferences": context.get("turnReferences", [])})
        else:
            emit(summarize(client.snapshot()))
        return
    if view == "full" and not item_id:
        if client.live:
            context = _call_with_identity(client.call, "read_project", {}, identity=getattr(client, "operation_id", None))
            emit({**context["project"], "turnReferences": context.get("turnReferences", [])})
        else:
            emit(client.snapshot())
        return
    if client.live:
        args: dict[str, object] = {"view": view}
        if item_id:
            args["itemIds"] = [str(item) for item in item_id]
        context = _call_with_identity(client.call, "read_project", args, identity=getattr(client, "operation_id", None))
        emit({**context["project"], "turnReferences": context.get("turnReferences", [])})
    else:
        emit(client.query("project.get", view=view, itemIds=[str(item) for item in (item_id or ())]))


@group("generation").command("precheck", help="Validate and estimate generation configurations without creating jobs.")
def generation_precheck(ctx: typer.Context,
                        spec_id: Annotated[list[UUID], typer.Option(help="Target generation spec UUID. Repeat for batch precheck.")]):
    ctx.obj.command = ctx.command_path
    result = _call_with_identity(ctx.obj.query, "generation.precheck", identity=getattr(ctx.obj, "operation_id", None),
                                 specIds=[str(item) for item in spec_id])
    emit(result)
    if not result.get("allReady", False):
        raise typer.Exit(1)


@group("project").command("list", help="List available projects.")
def project_list(ctx: typer.Context):
    if ctx.obj.live:
        raise ProjectError("Agent execution is scoped to its current project. Use opendirector project show.")
    emit(ctx.obj.request("GET", "/api/creation/projects"))


def select_model(models, selector):
    try:
        identity = str(UUID(selector))
    except ValueError:
        identity = None
    matches = [model for model in models if model["id"] == identity] if identity else []
    if not matches:
        matches = [model for model in models if model["modelId"] == selector]
    if not matches:
        raise ProjectError(f"Model {selector!r} was not found. Run opendirector model list --search {shlex.quote(selector)}.")
    if len(matches) > 1:
        candidates = [{key: model[key] for key in ("id", "modelId", "kind", "url")} for model in matches]
        raise ProjectError("Multiple model configurations match. Select a configuration UUID. Candidates: " +
                           json.dumps(candidates, ensure_ascii=False))
    return matches[0]


@group('model').command('local', help='List local deployments or start and stop an installed model.')
def model_local(ctx: typer.Context, action: Literal['list', 'start', 'stop'] = 'list',
                recipe: str | None = None, deployment: str | None = None) -> None:
    client = ctx.obj
    client.command = ctx.command_path
    if action == 'list':
        if recipe or deployment:
            raise typer.BadParameter('Use --recipe and --deployment with start or stop.')
        emit(_call_with_identity(client.call, 'local_models', {}, identity=getattr(client, "operation_id", None)) if client.live
             else client.request('GET', '/api/local-models/inventory'))
        return
    if not recipe or not deployment:
        raise typer.BadParameter('Select --recipe and --deployment from model local.')
    arguments = {'action': action, 'recipeId': recipe, 'deploymentId': deployment}
    emit(client.call('local_model_control', arguments) if client.live else
         client.request('POST', '/api/local-models/control', json=arguments))


@group('model').command('availability', help='Read model operation availability; optionally refresh declarations without running models.')
def model_availability(ctx: typer.Context,
                       refresh: Annotated[bool, typer.Option(help='Query configured services using automatic-check preferences.')] = False,
                       model: Annotated[list[UUID] | None, typer.Option(help='Restrict to saved model configuration UUIDs.')] = None,
                       manual: Annotated[bool, typer.Option(help='Explicitly check selected models even when automatic checks are disabled. Requires --refresh and --model.')] = False):
    client = ctx.obj
    client.command = ctx.command_path
    if manual and (not refresh or not model):
        raise typer.BadParameter('--manual requires --refresh and --model')
    arguments = {'manual': manual}
    if model:
        arguments['configIds'] = [str(item) for item in model]
    if client.live:
        emit(_call_with_identity(client.call, 'model_availability', {**arguments, 'refresh': refresh},
                                 identity=getattr(client, "operation_id", None)))
    elif refresh:
        emit(client.request('POST', '/api/model-configs/availability', json=arguments))
    else:
        emit(client.request('GET', '/api/model-configs/availability'))


@group("model").command("list", help="Find model configurations by media kind or model name.")
def model_list(ctx: typer.Context,
               kind: Annotated[Literal["agent", "image", "video", "audio", "vision"] | None,
                               typer.Option(help="Filter by model kind.")] = None,
               search: Annotated[str, typer.Option(help="Case-insensitive substring of model name or configuration UUID.")] = ""):
    ctx.obj.command = ctx.command_path
    emit([model for model in _call_with_identity(ctx.obj.models, identity=getattr(ctx.obj, "operation_id", None))
          if (kind is None or model["kind"] == kind)
          and (search.casefold() in model["modelId"].casefold() or search.casefold() in model["id"].casefold())])


@group("model").command("show", help="Read one model's configuration and supported input/output capabilities.")
def model_show(ctx: typer.Context,
               selector: Annotated[str, typer.Argument(help="Configuration UUID or unique exact model name.")]):
    client = ctx.obj
    client.command = ctx.command_path
    selected = select_model(client.models(), selector)
    if client.live and getattr(client, 'operation_id', None) is not None:
        client.models(identity=client.operation_id)
    emit(selected)


@group("asset").command("linked", help="Manage linked originals on the Desktop Host. Selection opens the desktop file picker.")
def linked_media(ctx: typer.Context,
                 action: Annotated[str, typer.Argument(help="status, select, cancel, retry, relink, folder, consolidate or operation")],
                 targets: Annotated[str, typer.Option(help="JSON array of assetId, commandId, bindingVersion and operationId.")] = "[]",
                 import_id: Annotated[UUID | None, typer.Option()] = None,
                 operation_id: Annotated[UUID | None, typer.Option()] = None):
    from opendirector.application.library.linked_changes import LinkedRequest
    client = ctx.obj
    try:
        value = LinkedRequest(action=action, targets=json.loads(targets), importId=import_id, operationId=operation_id)
    except ValueError as error:
        raise ProjectError("Invalid linked media request.", 422, code="invalid_input") from error
    body = value.model_dump(mode="json")
    if client.live:
        emit(_call_with_identity(client.call, "linked_media", body, identity=client.operation_id))
        return
    if action not in {"status", "operation"}:
        client.open()
    def request(payload):
        return client.request("POST", client.path("/linked-media/actions"), json=payload)
    result = request(body)
    if client.opened and client.owns_session:
        renew_at = time.monotonic()
        def wait(receipt):
            nonlocal renew_at
            while receipt.get("status") in {"queued", "running", "preparing", "ready", "registering", "registered"} and not receipt.get("errorCode"):
                if time.monotonic() >= renew_at:
                    if client.take_over:
                        client.request("PUT", f"/api/creation/sessions/{client.session}", json={"projectId": str(client.project)})
                    else:
                        client.request("POST", client.path("/open"), headers={"X-OpenDirector-Client-Kind": "cli"})
                    renew_at = time.monotonic() + 20
                time.sleep(1)
                if receipt.get("importId"):
                    receipt = client.request("GET", client.path("/linked-imports/" + receipt["importId"]))
                else:
                    receipt = request(dict(action="operation", operationId=receipt["operationId"]))
            return receipt
        for key in ("tasks", "operations"):
            if key in result:
                result[key] = [wait(entry) for entry in result[key]]
        result = wait(result)
    emit(result)


@group("asset").command("import", help="Register a local file as a project asset.")
def asset_import(ctx: typer.Context,
                 file: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True, help="Path of a downloaded local file in the execution directory.")],
                 kind: Annotated[str, typer.Option(help="Expected media kind, e.g. image or video.")],
                 name: Annotated[str | None, typer.Option(help="Asset display name.")] = None,
                 source_item_id: Annotated[UUID | None, typer.Option(help="Source canvas node of a derived Agent artifact.")] = None,
                 source_asset_id: Annotated[UUID | None, typer.Option(help="Asset read from the source canvas node before preparing the artifact.")] = None):
    client = ctx.obj
    client.command = ctx.command_path
    if (source_item_id is None) != (source_asset_id is None):
        raise ProjectError("Specify both --source-item-id and --source-asset-id for canvas provenance.")
    if source_item_id is not None and not client.live:
        raise ProjectError("Recording canvas provenance with asset import requires an active agent execution context.")
    receipt = import_local_file(client, file, kind, name, source_item_id=source_item_id, source_asset_id=source_asset_id)
    emit(receipt)
    if receipt.get("status") == "rejected":
        raise typer.Exit(1)


def _receipt_asset(client, created):
    arguments = {"objectId": created["id"]}
    if created.get("revision") is not None:
        arguments["revision"] = created["revision"]
    return client.query("object.get", **arguments)


def _verify_live_import_replay(client, file, operation):
    try:
        receipt = client.query("receipt.get", objectId=str(operation))
    except ProjectError as error:
        if error.code == "missing_receipt":
            return
        raise
    created = next((item for item in receipt.get("changed", []) if item.get("objectType") == "asset"), None)
    if created is None:
        return
    asset = _receipt_asset(client, created)
    with file.open("rb") as stream:
        fingerprint, _ = stream_identity(stream)
    if asset.get("fingerprint") != fingerprint:
        from opendirector.agent.gateway import (
            COMMAND_CONFLICT_ZH, _command_conflict_guidance, _command_conflict_receipt_command,
        )
        call_id = f"cli:{operation}"
        raise _CliCallError(
            COMMAND_CONFLICT_ZH, 409, code="command_conflict",
            guidance=_command_conflict_guidance(call_id),
            receipt_command=_command_conflict_receipt_command(call_id),
        )


def import_local_file(client, file, kind, name, operation=None, handle=None, *, source_item_id=None, source_asset_id=None):
    if client.live:
        artifact_payload = {"path": str(file), "name": name or file.name, "expectedKind": kind}
        if source_item_id is not None:
            artifact_payload.update(sourceItemId=str(source_item_id), sourceAssetId=str(source_asset_id))
        operation = operation or getattr(client, "operation_id", None)
        if operation is not None:
            _verify_live_import_replay(client, file, operation)
        return client.execute("artifact.publish", artifact_payload, identity=operation)
    operation = operation or client.operation_id or uuid4()
    handle = handle or operation
    payload = {"uploadHandle": str(handle), "name": name or file.name, "expectedKind": kind}
    previous = client.http.get(client.path(f"/receipts/{operation}"))
    if previous.status_code == 200:
        receipt = previous.json()
        command = parse_command({"type": "asset.import", "commandId": operation,
                                 "projectId": client.project, "payload": payload})
        if receipt["inputFingerprint"] != command_fingerprint(command):
            raise ProjectError("Operation ID was already used with different import arguments.", 409, code="command_conflict")
        created = next((item for item in receipt["changed"] if item["objectType"] == "asset"), None)
        if created:
            asset = _receipt_asset(client, created)
            with file.open("rb") as stream:
                fingerprint, _ = stream_identity(stream)
            if asset["fingerprint"] != fingerprint:
                raise ProjectError("Operation ID was already used with different file content.", 409, code="command_conflict")
        return receipt
    if previous.status_code != 404:
        raise ProjectError(previous.text, previous.status_code)
    client.open()
    with file.open("rb") as stream:
        client.request("PUT", client.path(f"/uploads/{handle}"),
            headers={"X-Asset-Name": quote(name or file.name), "X-Asset-Kind": kind}, content=stream)
    return client.execute("asset.import", payload, identity=operation)


@group("asset").command("import-url", help="Download the single video on a supported web page and register it as a video asset.",
    epilog="Example: opendirector --project PROJECT_UUID asset import-url \"https://commons.wikimedia.org/wiki/File:EXAMPLE.webm\" "
           "Then show it on the canvas with canvas add-material.")
def asset_import_url(ctx: typer.Context,
                     url: Annotated[str, typer.Argument(help="Page of one video on a site yt-dlp supports (no playlists or live streams).")],
                     name: Annotated[str | None, typer.Option(help="Asset display name; defaults to the page title.")] = None,
                     output_dir: Annotated[Path | None, typer.Option(file_okay=False,
                         help="Keep the downloaded file in this directory. In an Agent turn it defaults to ./downloads "
                              "in the execution directory; otherwise a temporary directory is removed afterwards.")] = None):
    import tempfile
    from opendirector.infrastructure.creation_uploads import upload_asset_id
    from opendirector.media.downloads import download_video, validate_url, video_filename
    client = ctx.obj
    client.command = ctx.command_path
    url = validate_url(url)
    operation = client.operation_id or uuid4()
    handle = uuid5(operation, url)
    if not client.live:
        if client.project is None:
            raise ProjectError("Select a project with --project UUID.")
        previous = client.http.get(client.path(f"/receipts/{operation}"))
        if previous.status_code == 200:
            receipt = previous.json()
            asset = next((item for item in receipt["changed"] if item["objectType"] == "asset"), None)
            if receipt["status"] != "rejected" and (asset is None or asset["id"] != str(upload_asset_id(client.project, handle))):
                raise url_import_error('url_import_operation_conflict')
            emit({**receipt, "assetId": asset["id"] if asset else None, "replayed": True})
            if receipt["status"] == "rejected":
                raise typer.Exit(1)
            return
        if previous.status_code != 404:
            raise ProjectError(previous.text, previous.status_code)
    keep = output_dir or (Path.cwd() / "downloads" if client.live else None)
    with tempfile.TemporaryDirectory(prefix="opendirector-url-") as temporary:
        folder = (keep / str(operation)) if keep else Path(temporary)
        folder.mkdir(parents=True, exist_ok=True)
        record = folder / "source.json"
        page = json.loads(record.read_text(encoding="utf-8")) if record.is_file() else None
        if page is not None and page["url"] != url:
            raise url_import_error('url_import_operation_conflict')
        if page is None or not (folder / page["file"]).is_file():
            video = download_video(url, folder)
            page = {"url": url, "page": video.url, "title": video.title, "site": video.site,
                    "durationSeconds": video.duration, "file": video.path.name}
            record.write_text(json.dumps(page, ensure_ascii=False), encoding="utf-8")
        path = folder / page["file"]
        receipt = import_local_file(client, path, "video", name or video_filename(page["title"], path.suffix or ".mp4"),
                                    operation, handle)
    asset = next((item for item in receipt.get("changed", []) if item["objectType"] == "asset"), None)
    emit({**receipt, "assetId": asset["id"] if asset else None,
          "source": {"url": page["page"], "title": page["title"], "site": page["site"], "durationSeconds": page["durationSeconds"]},
          **({"file": str(path)} if keep else {})})
    if receipt.get("status") == "rejected":
        raise typer.Exit(1)


@group("canvas").command("optimize-prompt", help="Rewrite an image or video prompt with the node's references and a configured text model; does not edit the canvas.")
def optimize_prompt(ctx: typer.Context,
                    item: Annotated[UUID, typer.Option(help="Image or video canvas item ID.")],
                    prompt: Annotated[str, typer.Option(help="Draft to refine; use [[OD_REF_n]] for inline reference tokens.")],
                    inline_reference: Annotated[list[UUID] | None, typer.Option(help="Reference IDs in inline marker order.")] = None):
    client = ctx.obj
    client.command = ctx.command_path
    data = {"prompt": prompt, "inlineReferences": [str(value) for value in inline_reference or []]}
    if client.live:
        emit(client.call("prompt_optimize", {"itemId": str(item), **data}))
    else:
        emit(client.request("POST", client.path(f"/items/{item}/optimize-prompt"), json=data))


@group("asset").command("read", help="Read project text, DOCX, XLSX or CSV as JSON without downloading a file.")
def asset_read(ctx: typer.Context, id: Annotated[UUID, typer.Option(help="Registered project asset ID.")]) -> None:
    client = ctx.obj
    client.command = ctx.command_path
    if client.live:
        value = _call_with_identity(client.call, "read", {"path": f"asset:{id}"}, identity=client.operation_id)
    else:
        value = client.request("GET", client.path(f"/assets/{id}/text"))
    emit(value, compact=True)


@group("canvas").command("storyboard-preview", help="Preview grouped text shots without editing the project.",
    epilog='JSON: {"title":"Film","overview":"Night","scenes":[{"title":"Shop","shots":[{"number":"01",'
           '"durationMs":4000,"text":"Door opens","sources":[{"assetId":"UUID","locator":"P4"}]}]}]}')
def storyboard_preview(ctx: typer.Context,
                       file: Annotated[Path, typer.Option(help="UTF-8 JSON up to 512 KiB. Use - for stdin.")],
                       shot: Annotated[int | None, typer.Option(help="One-based position across all scenes.")] = None,
                       save: Annotated[Path | None, typer.Option(help="Save the full draft to a new file.")] = None):
    from opendirector.domain.creation.project import ProjectSnapshot
    from opendirector.domain.creation.storyboard import Storyboard, prepare_storyboard, storyboard_error

    client = ctx.obj
    client.command = ctx.command_path
    try:
        plan = Storyboard.model_validate_json(_read_cli_text_source(file))
    except ValueError as error:
        raise storyboard_error('storyboard_input') from error
    batch, result = prepare_storyboard(ProjectSnapshot.model_validate(client.snapshot()), plan, shot)
    if save is not None:
        if shot is not None:
            raise storyboard_error('storyboard_save')
        try:
            with open(save, 'x', encoding='utf-8', opener=lambda path, flags: os.open(path, flags, 0o600)) as output:
                output.write(batch.model_dump_json())
        except OSError as error:
            raise storyboard_error('storyboard_save') from error
    emit(result)


def _storyboard_draft(file, version):
    from opendirector.domain.creation.storyboard import confirmed_storyboard, storyboard_error

    try:
        return confirmed_storyboard(_read_cli_text_source(file, max_bytes=4 * 1024 * 1024), version)
    except (OSError, ValueError) as error:
        raise storyboard_error('storyboard_draft') from error


@group("canvas").command("storyboard-diff", help="Compare proposed shot text with the placed draft and current canvas.",
    epilog='Example file: {"changes":[{"itemId":"UUID","text":"New shot with original citations"}]}')
def storyboard_diff_command(
    ctx: typer.Context,
    draft: Annotated[Path, typer.Option(help="Saved draft used for placement.")],
    version: Annotated[UUID, typer.Option(help="Original confirmed version.")],
    file: Annotated[Path, typer.Option(help="1–12 shot changes in UTF-8 JSON, up to 512 KiB.")],
):
    from opendirector.domain.creation.project import ProjectSnapshot
    from opendirector.domain.creation.storyboard import StoryboardRevision, storyboard_diff, storyboard_error

    client = ctx.obj
    client.command = ctx.command_path
    payload, _ = _storyboard_draft(draft, version)
    try:
        revision = StoryboardRevision.model_validate_json(_read_cli_text_source(file))
    except (OSError, ValueError) as error:
        raise storyboard_error('storyboard_revision') from error
    snapshot = ProjectSnapshot.model_validate(client.snapshot())

    def read_text(key):
        try:
            return text_content(client, key)
        except ProjectError as error:
            if error.status != 404:
                raise
            return None
        except ValueError:
            return None

    emit(storyboard_diff(snapshot, payload, revision, read_text), compact=True)


@group("canvas").command("storyboard-place", help="Place a saved text storyboard after explicit confirmation.")
def storyboard_place(ctx: typer.Context,
                     file: Annotated[Path, typer.Option(help="Draft from storyboard-preview --save.")],
                     confirmed_version: Annotated[UUID, typer.Option(help="Version the user approved for placement.")]):
    client = ctx.obj
    client.command = ctx.command_path
    batch, fingerprint = _storyboard_draft(file, confirmed_version)
    emit(client.execute('creation.batch', batch.model_dump(mode='json'), preview=fingerprint,
                        identity=client.operation_id or confirmed_version, read_geometry=False), compact=True)


@group("asset").command("download", help="Download the original bytes of an exact project asset revision to a new file.")
def asset_download(ctx: typer.Context,
                   id: Annotated[UUID, typer.Option(help="Registered project asset ID.")],
                   revision: Annotated[int, typer.Option(min=1, help="Exact saved asset revision from a project query.")],
                   output: Annotated[Path, typer.Option(help="New output file. In Agent Shell it must be inside the execution directory.")]) -> None:
    client = ctx.obj
    client.command = ctx.command_path
    request = AssetDownloadFile(assetId=id, revision=revision, path=str(output))
    if client.live:
        emit(_call_with_identity(client.call, "asset_download", request.model_dump(mode="json"),
                                 identity=getattr(client, "operation_id", None)))
        return

    with client.http.stream("GET", client.path(f"/assets/{id}/content"), params={"revision": revision}) as response:
        if not response.is_success:
            response.read()
            raise client.response_error(response)
        if response.headers.get(ASSET_REVISION_HEADER) != str(revision):
            raise ProjectError("服务未确认请求的素材版本，请更新 OpenDirector 服务后重试。", 502,
                               code="asset_download_version_unconfirmed")
        receipt = AssetDownloadReceipt(assetId=id, revision=revision, path=request.path,
            fingerprint=response.headers.get("ETag", "").strip('"'),
            mimeType=response.headers.get("Content-Type", "").partition(";")[0].strip(),
            size=int(response.headers.get("Content-Length", "-1")))
        with TemporaryDirectory(prefix=".opendirector-asset-", dir=output.parent) as staging:
            staged = Path(staging) / "download"
            with staged.open("wb") as stream:
                copy_verified_asset(response.iter_bytes(chunk_size=CHUNK_BYTES), stream,
                                    size=receipt.size, fingerprint=receipt.fingerprint)
            try:
                rename_path(staged, output)
            except ProjectError as error:
                if error.status == 409 and os.path.lexists(output):
                    raise ProjectError(f"输出文件已存在，请选择新路径：{output}", 409,
                                       code="asset_download_destination_exists") from None
                raise
    emit(receipt.model_dump(mode="json"))


@group("canvas").command("add-material", help="Display a registered asset as a new canvas item.")
def add_material(ctx: typer.Context, asset: Annotated[UUID, typer.Option(help="Registered project asset ID.")],
                 x: Annotated[float, typer.Option(help="Canvas X coordinate. Choose using the current item positions and sizes.")],
                 y: Annotated[float, typer.Option(help="Canvas Y coordinate. Choose using the current item positions and sizes.")],
                 item_id: Annotated[UUID | None, typer.Option(help="New canvas item UUID.")] = None,
                 title: Annotated[str | None, typer.Option(help="Node title shown on the canvas and in the timeline media library; defaults to the asset name.")] = None):
    client = ctx.obj
    client.command = ctx.command_path
    snapshot = client.snapshot()
    source = next((value for value in snapshot["assets"] if value["id"] == str(asset)), None)
    if source is None:
        raise ProjectError("Asset is not registered in this project.")
    reference = {key: source[key] for key in ("revision", "fingerprint", "kind")}
    reference["assetId"] = source["id"]
    emit(client.execute("canvas.show", {"item": {
        "id": str(item_id or client.operation_id or uuid4()), "projectId": snapshot["project"]["id"],
        "kind": source["kind"], "title": (source["name"] if title is None else title)[:255], "position": {"x": x, "y": y},
        "binding": {"role": "material", "objectRef": reference},
    }}))


@group("canvas").command("convert-compatible",
    help="Convert an incompatible video node (e.g. MKV with AC-3 audio) into a browser-compatible MP4 version while keeping the original in node history.")
def convert_compatible(ctx: typer.Context,
                       item: Annotated[UUID, typer.Option(help="Target video canvas item UUID.")],
                       wait: Annotated[bool, typer.Option(help="Wait until conversion finishes.")] = True,
                       timeout: Annotated[float, typer.Option(help="Maximum seconds to wait when --wait is enabled.")] = 600.0):
    client = ctx.obj
    client.command = ctx.command_path
    task = client.request("POST", client.path(f"/items/{item}/video-compatibility"))
    if wait:
        deadline = time.monotonic() + timeout
        while task.get("status") in {"queued", "running"}:
            if time.monotonic() >= deadline:
                raise ProjectError("Timed out waiting for compatible video conversion.", 504)
            time.sleep(0.5)
            task = client.request("GET", client.path(f"/video-compatibility/{task['id']}"))
        if task.get("status") == "failed":
            raise ProjectError(task.get("error") or "Video conversion failed.", 422)
    emit(task)


text_app = typer.Typer(no_args_is_help=True,
    help="Create, read, edit and resize UTF-8 Markdown text nodes. Dimensions use canvas coordinate units, independent of zoom.",
    epilog="Text assets are limited to 1 MiB of UTF-8 bytes (manualText also has a 1,048,576-character bound). "
           "Output is JSON; show includes complete source in text. Writes return status, itemId and canvasItems "
           "with committed revisions and dimensions. Rejected locks/conflicts exit 1; usage errors exit 2. "
           "Use show to read the latest revision before updating; keep your file on a conflict. "
           "Text registration and canvas publication have separate receipts: a failed publication can leave an "
           "unbound asset. Retry identical input with the same global --operation-id to reuse it.")
group("canvas").add_typer(text_app, name="text")

MarkdownFile = Annotated[Path, typer.Option(help="UTF-8 Markdown file, not JSON; - reads standard input. Maximum 1 MiB.")]
TextWidth = Annotated[float, typer.Option(help="Width in canvas coordinate units, independent of viewport zoom; must be positive.")]
TextHeight = Annotated[float, typer.Option(help="Height in canvas coordinate units, independent of viewport zoom; must be positive.")]
TextVersion = Annotated[str, typer.Option(help="Required canvas_item:UUID:revision from text show. Stale revisions are rejected; read again and merge your file.")]


def markdown_file(file):
    from opendirector.ports.files import MAX_CREATION_TEXT_BYTES
    if str(file) == "-":
        content = sys.stdin.buffer.read(MAX_CREATION_TEXT_BYTES + 1)
    else:
        with file.open("rb") as stream:
            content = stream.read(MAX_CREATION_TEXT_BYTES + 1)
    if len(content) > MAX_CREATION_TEXT_BYTES:
        raise ValueError("Markdown must not exceed 1 MiB of UTF-8 bytes.")
    return content.decode("utf-8")


def text_content(client, asset_id):
    from opendirector.ports.files import MAX_CREATION_TEXT_BYTES
    content = bytearray()
    try:
        with client.http.stream("GET", client.path(f"/assets/{asset_id}/content")) as response:
            if not response.is_success:
                response.read()
                raise client.response_error(response)
            for chunk in response.iter_bytes(chunk_size=65536):
                if len(content) + len(chunk) > MAX_CREATION_TEXT_BYTES:
                    raise ValueError("Markdown must not exceed 1 MiB of UTF-8 bytes.")
                content.extend(chunk)
    except httpx.RequestError as error:
        message = ("canvas text show 读取完整 Markdown 源码需要正在运行的 API，请启动 API 并检查 OPENDIRECTOR_API_URL。"
                   if os.environ.get('OPENDIRECTOR_LANGUAGE', 'en-US').lower().startswith('zh') else
                   "canvas text show requires a running API to read the complete Markdown source. Start the API and check OPENDIRECTOR_API_URL.")
        raise ProjectError(f"{message} {error.request.url}", 503, code='asset_text_api_unavailable') from error
    return content.decode("utf-8")


def text_item(client, item_id, revision=None, *, identity=None):
    item = _call_with_identity(client.query, "object.get", identity=identity,
                               objectId=str(item_id), **({"revision": revision} if revision else {}))
    if item.get("kind") != "text" or "binding" not in item:
        raise ValueError("--id must identify a text canvas item.")
    return item


def text_version(item_id, expected_version):
    try:
        kind, identity, revision = expected_version.split(":")
        if kind != "canvas_item" or UUID(identity) != item_id or int(revision) < 1:
            raise ValueError()
    except (ValueError, AttributeError):
        raise ValueError("--expected-version must be canvas_item:<same item ID>:<positive revision>.") from None
    return dict(objectType=kind, id=str(item_id), revision=int(revision))


def text_asset(client, item):
    binding = item["binding"]
    if binding["role"] == "material":
        return binding["objectRef"]
    if binding["role"] == "generation":
        if binding.get("materialOverride"):
            return binding["materialOverride"]
        spec = client.query("object.get", objectId=binding["objectRef"]["id"])
        if spec.get("currentResultId"):
            return client.query("object.get", objectId=spec["currentResultId"])["asset"]
    return None


def write_markdown(client, text, operation, *, previous=None, versions=()):
    receipt = client.execute("asset.writeText", {"name": "text.md", "text": text,
        "previousAsset": previous}, [*versions, *([dict(objectType="asset", id=previous["assetId"],
            revision=previous["revision"])] if previous else [])], identity=uuid5(operation, "text-asset"))
    asset_version = next(item for item in receipt["changed"] if item["objectType"] == "asset")
    asset = client.query("object.get", objectId=asset_version["id"], revision=asset_version["revision"])
    return {"assetId": asset["id"], **{key: asset[key] for key in ("kind", "fingerprint", "revision")}}


@text_app.command("create", help="Create an editable text node from a Markdown file or stdin.",
    epilog="Example: opendirector --project PROJECT_UUID canvas text create --file notes.md --x 20 --y 40 --width 480 --height 320")
def text_create(ctx: typer.Context, file: MarkdownFile,
                x: Annotated[float, typer.Option(help="Canvas X coordinate, independent of viewport zoom.")],
                y: Annotated[float, typer.Option(help="Canvas Y coordinate, independent of viewport zoom.")],
                width: TextWidth = 352, height: TextHeight = 198,
                title: Annotated[str | None, typer.Option(help="Optional text node title.")] = None,
                item_id: Annotated[UUID | None, typer.Option(help="Optional stable canvas item UUID.")] = None):
    from opendirector.domain.creation.canvas import TextCanvasItem
    client = ctx.obj
    client.command = ctx.command_path
    operation = client.operation_id or uuid4()
    item = TextCanvasItem.model_validate(dict(id=str(item_id or uuid5(operation, "text-item")),
        projectId=client.project, kind="text", title=title or "", position=dict(x=x, y=y),
        width=width, height=height, binding=dict(role="empty"))).model_dump(mode="json")
    asset = write_markdown(client, markdown_file(file), operation)
    item["binding"] = dict(role="material", objectRef=asset)
    emit(client.execute("canvas.show", {"item": item}, identity=operation))


@text_app.command("show", help="Read complete Markdown source, dimensions and canvas_item revision as JSON; no editing lease.",
    epilog="Example: opendirector --project PROJECT_UUID canvas text show --id ITEM_UUID")
def text_show(ctx: typer.Context, id: Annotated[UUID, typer.Option(help="Text canvas item ID.")]):
    client = ctx.obj
    client.command = ctx.command_path
    item = text_item(client, id)
    asset = text_asset(client, item)
    text = item["binding"].get("manualText") or ""
    if asset:
        text = text_content(client, asset["assetId"])
    result = dict(status="ok", itemId=item["id"], revision=item["revision"],
        expectedVersion=f"canvas_item:{item['id']}:{item['revision']}",
        width=item["width"], height=item["height"], coordinateSpace="canvas", text=text)
    if client.live and getattr(client, 'operation_id', None) is not None:
        text_item(client, id, item['revision'], identity=client.operation_id)
    emit(result)


@text_app.command("update", help="Replace Markdown source via asset.writeText and canvas.materialize, preserving dimensions.",
    epilog="Example: opendirector --project PROJECT_UUID canvas text update --id ITEM_UUID --file - --expected-version canvas_item:ITEM_UUID:1")
def text_update(ctx: typer.Context, id: Annotated[UUID, typer.Option(help="Text canvas item ID.")],
                file: MarkdownFile, expected_version: TextVersion):
    client = ctx.obj
    client.command = ctx.command_path
    version = text_version(id, expected_version)
    item = text_item(client, id, version["revision"])
    operation = client.operation_id or uuid4()
    previous = text_asset(client, item)
    # shortcut: asset registration is a separate commit, use a shared atomic command if rollback across publication becomes required.
    asset = write_markdown(client, markdown_file(file), operation, previous=previous, versions=[version])
    emit(client.execute("canvas.materialize", dict(itemId=str(id), asset=asset,
        discardGenerationDraft=True), [version], identity=operation))


@text_app.command("resize", help="Resize a text node through canvas.update without changing Markdown.",
    epilog="Example: opendirector --project PROJECT_UUID canvas text resize --id ITEM_UUID --width 640 --height 400 --expected-version canvas_item:ITEM_UUID:2")
def text_resize(ctx: typer.Context, id: Annotated[UUID, typer.Option(help="Text canvas item ID.")],
                width: TextWidth, height: TextHeight, expected_version: TextVersion):
    client = ctx.obj
    client.command = ctx.command_path
    version = text_version(id, expected_version)
    text_item(client, id, version["revision"])
    emit(client.execute("canvas.update", dict(itemId=str(id), width=width, height=height), [version]))


@group("video").command("create", help="Create a visible, editable video generation node with its input references.")
def video_create(ctx: typer.Context,
                 model: Annotated[str, typer.Option(help="Video model configuration UUID or unique exact model name from opendirector model list.")],
                 prompt: Annotated[str, typer.Option(help="Video generation prompt.")],
                 duration: Annotated[float, typer.Option(min=0, help="Video duration in seconds, e.g. 6.583333. Fractional values require model inputRules.fractionalDuration; inspect model list for supported ranges. Native H3 accepts 4-15 seconds and aligns frames upward to 17k+5 at 24 fps (15 seconds becomes 362 frames).")],
                 x: Annotated[float, typer.Option(help="Canvas X coordinate. Choose using the current item positions and sizes.")],
                 y: Annotated[float, typer.Option(help="Canvas Y coordinate. Choose using the current item positions and sizes.")],
                 first_frame: Annotated[UUID | None, typer.Option(help="Source image canvas item for first-frame mode.")] = None,
                 last_frame: Annotated[UUID | None, typer.Option(help="Source image canvas item for the final frame.")] = None,
                 video_operation: Annotated[Literal['edit', 'extend'] | None, typer.Option(help="Supply the source video via --reference-item. Repeat for supported guides. Muse extension uses the first video as source.")] = None,
                 auto_duration: Annotated[bool, typer.Option(help="Let HappyWan select the output duration.")] = False,
                 resolution: Annotated[str | None, typer.Option(help="Video resolution from model list, e.g. 4K.")] = None,
                 aspect_ratio: Annotated[str | None, typer.Option(help="Video aspect ratio, e.g. 17:9 for DCI 4K.")] = None,
                 dynamic_range: Annotated[Literal['sdr', 'hdr'] | None, typer.Option(help="Bailian HappyWan Prime 4K dynamic range.")] = None,
                 output_format: Annotated[Literal['mp4', 'mov'] | None, typer.Option(help="HappyWan output container.")] = None,
                 return_last_frame: Annotated[bool, typer.Option(help="Save the final frame as a separate image.")] = False,
                 reference_item: Annotated[list[UUID] | None, typer.Option(help="Source canvas items for reference mode. Repeat for multiple inputs.")] = None,
                 keyframe: Annotated[list[str] | None, typer.Option(help="Pin an image canvas item at a moment of the output, as ITEM_UUID@SECONDS (e.g. 3f2a...@1.25). Repeat for several keyframes. Needs reference mode, at least one --reference-item, and a model whose inputRules.maxKeyframes is set.")] = None):
    client = ctx.obj
    client.command = ctx.command_path
    config = select_model([value for value in client.models() if value["kind"] == "video"], model)
    frames = [(item, role) for item, role in ((first_frame, "first_frame"), (last_frame, "last_frame")) if item]
    if frames and (reference_item or keyframe or video_operation):
        raise ProjectError("Choose frame slots or reference items for the selected video mode.")
    if any(role == "last_frame" for _, role in frames) and "last_frame" not in (config["inputRules"].get("frameRoles") or ()):
        raise ProjectError("The selected model does not support a final-frame input.")
    muse = config["inputRules"].get("profile") == "higgsfield-muse-video-2.0"
    if video_operation and (not reference_item or keyframe or
                            (video_operation == "extend" and not muse and len(reference_item) != 1)):
        raise ProjectError("Video editing and extension require one source video.")
    pinned = []
    for value in keyframe or []:
        item, _, seconds = value.partition("@")
        try:
            pinned.append((UUID(item), round(float(seconds) * 1000)))
        except (ValueError, OverflowError):
            raise ProjectError(f"--keyframe expects ITEM_UUID@SECONDS, got {value!r}.") from None
        if pinned[-1][1] < 0:
            raise ProjectError("--keyframe time must not be negative.")
    if pinned and not config["inputRules"].get("maxKeyframes"):
        raise ProjectError("Selected model does not support keyframes (inputRules.maxKeyframes is not set).")
    allowed = config["inputRules"]["videoModes"]
    if video_operation:
        mode = video_operation
    elif frames:
        mode = "first_frame"
    elif reference_item or pinned:
        mode = "reference"
    else:
        mode = allowed[0]
    if mode not in allowed:
        raise ProjectError(f"Selected model allows video modes {allowed}; requested {mode}.")
    snapshot = client.snapshot()
    operation = client.operation_id or uuid4()
    spec_id, item_id = str(uuid5(operation, "spec")), str(uuid5(operation, "item"))
    project_id = snapshot["project"]["id"]
    references = []
    source_kinds = []
    for index, (source_id, role) in enumerate(frames or [(item, "reference") for item in reference_item or []]):
        source = next((item for item in snapshot["canvasItems"] if item["id"] == str(source_id)), None)
        if source is None:
            raise ProjectError(f"Source canvas item {source_id} is not in this project.")
        if video_operation:
            source_kinds.append(source["kind"])
        references.append({"id": str(uuid5(operation, f"reference-{index}")), "projectId": project_id,
            "targetSpecId": spec_id, "role": role,
            "order": index, "binding": "follow_current", "source": {"id": str(source_id)}})
    if muse and video_operation:
        from opendirector.domain.providers.higgsfield import validate_muse_media
        validate_muse_media(mode, source_kinds)
    elif video_operation and (source_kinds.count("video") != 1 or not set(source_kinds) <= {"video", "image", "audio", "text"}):
        raise ProjectError("Video editing and extension require one source video.")
    for source_id, milliseconds in pinned:
        if not any(item["id"] == str(source_id) and item["kind"] == "image" for item in snapshot["canvasItems"]):
            raise ProjectError(f"Keyframe canvas item {source_id} is not an image in this project.")
        index = len(references)
        references.append({"id": str(uuid5(operation, f"reference-{index}")), "projectId": project_id,
            "targetSpecId": spec_id, "role": "keyframe", "frameTimeMs": milliseconds,
            "order": index, "binding": "follow_current", "source": {"id": str(source_id)}})
    parameters = {"videoMode": mode, "durationSeconds": None if auto_duration or (mode == "edit" and not muse) else duration}
    if auto_duration:
        parameters["autoDuration"] = True
    if resolution:
        parameters["resolution"] = resolution
    if aspect_ratio:
        parameters["aspectRatio"] = aspect_ratio
    if dynamic_range:
        parameters["dynamicRange"] = dynamic_range
    if output_format:
        parameters["outputFormat"] = output_format
    if return_last_frame:
        parameters["returnLastFrame"] = True
    receipt = client.execute("canvas.createGeneration", {
        "spec": {"id": spec_id, "projectId": project_id, "kind": "video", "purpose": "generation",
                 "modelConfigId": config["id"], "prompt": prompt,
                 "parameters": parameters},
        "item": {"id": item_id, "projectId": project_id, "kind": "video",
                 "position": {"x": x, "y": y},
                 "binding": {"role": "generation", "objectRef": {"id": spec_id}}},
        "references": references,
    }, identity=operation)
    changed = {item["objectType"]: item for item in receipt["changed"]}
    spec_revision = changed["generation_spec"]["revision"]
    item_revision = changed["canvas_item"]["revision"]
    submit_id = str(uuid5(operation, "submit"))
    submit = ["opendirector", "--project", project_id, "--operation-id", submit_id, "generation", "submit",
              "--spec-id", spec_id, "--expected-spec-revision", str(spec_revision),
              "--origin-item-id", item_id,
              "--expected-version", f"generation_spec:{spec_id}:{spec_revision}",
              "--expected-version", f"canvas_item:{item_id}:{item_revision}"]
    emit({**receipt, "specId": spec_id, "itemId": item_id,
          "next": {"description": "Submit this configured video generation.",
                   "command": shlex.join(submit),
                   "arguments": {"operationId": submit_id, "specId": spec_id, "expectedSpecRevision": spec_revision,
                                 "originItemId": item_id, "expectedVersions": [changed["generation_spec"], changed["canvas_item"]]}}})


@group("job").command("show", help="Read job status once. Use job wait to wait for completion.")
def job_show(ctx: typer.Context, job_id: UUID):
    ctx.obj.command = ctx.command_path
    emit(_call_with_identity(ctx.obj.query, "job.get", identity=getattr(ctx.obj, "operation_id", None), objectId=str(job_id)))


TERMINAL_JOB_STATES = frozenset({"succeeded", "failed", "cancelled", "interrupted"})
WAIT_WINDOW = 60  # Seconds of waiting answered by one server call.
# One wait window must fit inside the agent socket read timeout with room for
# the snapshot read that answers it, so the timeout is derived, not guessed.
SOCKET_TIMEOUT = WAIT_WINDOW + 60


@group("job").command("wait", help="Wait for one or more jobs to finish; one server call per wait window, not per job.")
def job_wait(ctx: typer.Context, job_ids: Annotated[list[UUID] | None, typer.Argument(
                 help="Generation job IDs. Omit them with --all.")] = None,
             all_jobs: Annotated[bool, typer.Option("--all", help="Wait for every unfinished job in this project.")] = False,
             timeout: Annotated[float, typer.Option(min=0, help="Maximum wait in seconds.")] = 300):
    client = ctx.obj
    client.command = ctx.command_path
    if not job_ids and not all_jobs:
        raise typer.BadParameter("Pass job IDs or --all.")
    ids = [str(identity) for identity in (job_ids or ())]
    deadline = time.monotonic() + timeout
    # The first answer also freezes the wait group: the server keeps reporting
    # the same jobs, so a job that fails while we wait is still named below.
    while True:
        remaining = max(0.0, deadline - time.monotonic())
        result = client.query("job.status", objectIds=ids,
            waitSeconds=min(WAIT_WINDOW, remaining), until="all")
        jobs = result.get("jobs", [])
        if not job_ids:
            ids = [job["id"] for job in jobs]
        failed = [job for job in jobs if job["status"] in TERMINAL_JOB_STATES and job["status"] != "succeeded"]
        settled = all(job["status"] in TERMINAL_JOB_STATES for job in jobs)
        if settled:
            if jobs and not failed and getattr(client, "live", False) and getattr(client, "operation_id", None):
                client.call("query", {"type": "job.status", "objectIds": ids, "waitSeconds": 0, "until": "all"},
                            identity=client.operation_id)
            report = {"jobs": jobs, "completed": len(jobs) - len(failed), "failed": len(failed)}
            if not jobs:
                report["note"] = ("No job in this project is still running. "
                                  "project show --summary lists every job and its final status.")
            elif failed:
                report["note"] = "These jobs did not succeed; errorDetails names the cause and recovery says whether it can resume."
            emit(report)
            if failed:
                raise typer.Exit(1)
            return
        if time.monotonic() >= deadline:
            emit({"jobs": jobs, "completed": len(jobs) - len([job for job in jobs if job["status"] not in TERMINAL_JOB_STATES]),
                "failed": len(failed), "timeout": True})
            raise typer.Exit(2)


@group("receipt").command("show", help="Read the persisted receipt for a command ID or this turn's --operation-id.")
def receipt_show(ctx: typer.Context,
                 operation_id: Annotated[UUID, typer.Argument(help="Command ID or operation ID from an earlier attempt.")]):
    client = ctx.obj
    client.command = ctx.command_path
    emit(_call_with_identity(client.query, "receipt.get", identity=getattr(client, "operation_id", None),
                             objectId=str(operation_id)) if client.live
         else client.request("GET", client.path(f"/receipts/{operation_id}")))


@app.command("capabilities", help="List every business command with its required fields; one call replaces per-command --help discovery.")
def capabilities(compact: Annotated[bool, typer.Option("--compact", help="Only names, summaries and required fields.")] = False):
    from typing import get_args
    from opendirector.domain.creation.commands import Query as QueryModel
    commands = []
    for kind, model in COMMAND_MODELS.items():
        if kind not in COMMANDS:
            continue
        namespace, action = kind.split(".", 1)
        schema = model.model_fields["payload"].annotation.model_json_schema()
        branches = schema.get("anyOf") or schema.get("oneOf")
        entry = {"command": f"{kebab(namespace)} {kebab(action)}", "type": kind,
                 "summary": (model.__doc__ or "").strip().splitlines()[0],
                 "required": sorted({field for branch in branches or (schema,)
                                     for field in branch.get("required", ())})}
        if branches:
            entry["branches"] = [branch.get("description", branch.get("title", "variant")) for branch in branches]
        versions = [version["objectType"] for version in
                    command_help(model.model_json_schema(), "", UUID(int=0))["example"].get("expectedVersions", [])]
        if versions:
            entry["expectedVersions"] = versions
        if not compact:
            entry["fields"] = list(schema.get("properties", {}))
        commands.append(entry)
    known = {entry["command"] for entry in commands}
    for command in registered_commands():
        if command["command"] not in known:
            entry = {"command": command["command"], "summary": command["summary"],
                     "required": command["required"]}
            if not compact:
                entry["options"] = command["options"]
            commands.append(entry)
    commands.sort(key=lambda entry: entry["command"])
    queries = sorted({type_name for model in get_args(get_args(QueryModel)[0])
                      for type_name in getattr(model.model_fields["type"].annotation, "__args__", ())})
    emit({"commands": commands, "queries": queries,
          "canvasLinks": canvas_link_guide(),
          "wait": "opendirector job wait --all",
          "next": "Accepted receipts return ready-to-run next commands with current revisions."})


@app.command("query", help="Read project objects, versions, previews or execution status.")
def query(ctx: typer.Context, kind: str,
          object_id: Annotated[UUID | None, typer.Option()] = None,
          file: Annotated[Path | None, typer.Option(help="Additional query arguments as JSON; use - for stdin.")] = None):
    ctx.obj.command = ctx.command_path
    if kind == "asset":
        raise ValueError("Unknown query type 'asset'. Use query object.get --object-id <asset-id> to read the asset, "
                         "or query asset.preview --object-id <asset-id> for preview access.")
    arguments = read_file(file) if file else {}
    if object_id:
        arguments["objectId"] = str(object_id)
    arguments.pop("identity", None)
    operation_id = getattr(ctx.obj, "operation_id", None)
    if operation_id is not None:
        arguments["identity"] = operation_id
    emit(ctx.obj.query(kind, **arguments))


@app.command(
    "ask-user",
    help="Submit 1 to 4 structured decision questions for the user and pause the active task segment.",
    epilog=(
        'Example JSON for --file:\n'
        '{\n'
        '  "questions": [\n'
        '    {\n'
        '      "id": "duration",\n'
        '      "question": "视频成片的目标时长是多少？",\n'
        '      "multiSelect": false,\n'
        '      "required": true,\n'
        '      "options": [\n'
        '        {"id": "8s", "label": "8 秒", "impact": "采用紧凑的三镜头叙事，适合快速展示核心画面。"},\n'
        '        {"id": "5s", "label": "5 秒", "impact": "浓缩为单主镜头与结尾定格，节奏最快。"},\n'
        '        {"id": "15s", "label": "15 秒", "impact": "展开完整起承转合，留出环境铺垫与呼吸感。"}\n'
        '      ]\n'
        '    }\n'
        '  ]\n'
        '}\n'
        'Options are ordered from highest recommendation to lowest. Do not include (Recommended) or （推荐） in label.'
    ),
)
def ask_user_command(
    ctx: typer.Context,
    file: Annotated[Path, typer.Option(help="UTF-8 JSON file with questions (1-4 items); use - for stdin.")],
):
    from opendirector.agent.decisions import AskUserInput
    client = ctx.obj
    client.command = ctx.command_path
    body = AskUserInput.model_validate(read_file(file)).model_dump(mode="json")
    emit(client.call("ask_user", body, identity=client.operation_id))


@group("observation").command(
    "record",
    help="Record an explicit bounded media observation for a current project asset into project memory.",
    epilog='Example JSON for --file: '
           '{"assetRef":{"assetId":"UUID","revision":1,"fingerprint":"sha256:...","kind":"image"},'
           '"purpose":"composition","structured":{"summary":"centered portrait"},'
           '"confidence":0.8,"method":"vision-model"}',
)
def observation_record_command(
    ctx: typer.Context,
    file: Annotated[Path, typer.Option(help="UTF-8 JSON file with assetRef, purpose, structured, confidence and method; use - for stdin.")],
):
    from opendirector.domain.memory import ObservationRecordInput
    client = ctx.obj
    client.command = ctx.command_path
    payload = ObservationRecordInput.model_validate(read_file(file)).model_dump(mode="json")
    emit(client.call("observation_record", payload, identity=client.operation_id))


@group("plan").command(
    "save",
    help=PLAN_SAVE_HELP,
    epilog=(
        'Example JSON for --file (plain strings default to kind "write"; use objects for "read" or "inspection"):\n'
        '{\n'
        '  "summary": "12 秒视频创作方案，最后留 3 秒空镜。",\n'
        '  "steps": [{"content": "读取画布现状", "kind": "read"}, "前 9 秒展开主体叙事", "结尾 3 秒保留空镜画面"]\n'
        '}'
    ),
)
def plan_save_command(
    ctx: typer.Context,
    file: Annotated[Path | None, typer.Option(help="UTF-8 JSON file with summary and steps; use - for stdin.")] = None,
    summary: Annotated[str | None, typer.Option(help="Complete updated plan summary or Markdown text.")] = None,
    step: Annotated[list[str] | None, typer.Option(help="Repeat for each ordered plan step.")] = None,
):
    from opendirector.agent.decisions import UpdatePlanInput
    client = ctx.obj
    client.command = ctx.command_path
    body = read_file(file) if file is not None else {}
    if summary is not None:
        body["summary"] = summary
    if step:
        body["steps"] = list(step)
    payload = UpdatePlanInput.model_validate(body).model_dump(mode="json")
    emit(client.call("update_plan", payload, identity=client.operation_id))


@group("plan").command(
    "complete-step",
    help=PLAN_COMPLETE_STEP_HELP,
)
def plan_complete_step_command(
    ctx: typer.Context,
    step: Annotated[str, typer.Option(help="Plan step ID, e.g. step-1.")],
    summary: Annotated[str, typer.Option(help="Concise result of the inspection.")],
):
    from opendirector.agent.decisions import CompleteStepInput
    client = ctx.obj
    client.command = ctx.command_path
    payload = CompleteStepInput.model_validate({"stepId": step, "summary": summary}).model_dump(mode="json")
    emit(client.call("complete_step", payload, identity=client.operation_id))


def read_file(path):
    if str(path) == "-":
        source = sys.stdin.buffer.read().decode("utf-8-sig")
    else:
        source = path.read_text(encoding="utf-8-sig")
    value = json.loads(source)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object.")
    return value


class LazyEpilogCommand(TyperCommand):
    @property
    def epilog(self):
        if callable(self._epilog):
            self._epilog = self._epilog()
        return self._epilog

    @epilog.setter
    def epilog(self, value):
        self._epilog = value


def register_command(kind, model):
    namespace, action = kind.split(".", 1)
    payload = model.model_fields["payload"].annotation
    parameters = [
        inspect.Parameter("ctx", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=typer.Context),
        inspect.Parameter("file", inspect.Parameter.KEYWORD_ONLY, default=None,
            annotation=Annotated[Path | None, typer.Option(help="Command JSON file with payload and expectedVersions; - reads stdin.")]),
    ]
    for field_name, field in payload.model_fields.items():
        name = field.alias or field_name
        description = field.description if field.description is not None else name
        flags = ["--" + kebab(name)]
        if kind == "video.trim" and name in {"startSeconds", "endSeconds"}:
            flags.append("--" + name.removesuffix("Seconds"))
        if name == "spec":
            description += " JSON object, not a spec ID. Overrides the entire payload.spec from --file."
        if kind == "generationSpec.update" and name == "spec":
            description += " Full replacement: copy the current spec, change intended fields, and keep all other fields."
        parameters.append(inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, default=None,
            annotation=Annotated[str | None, typer.Option(*flags, help=description)]))
    parameters.append(inspect.Parameter("help_field", inspect.Parameter.KEYWORD_ONLY, default=None,
        annotation=Annotated[str | None, typer.Option(help="Expand a structured field path from this command's help.")]))
    parameters.append(inspect.Parameter("expected_version", inspect.Parameter.KEYWORD_ONLY, default=None,
        annotation=Annotated[list[str] | None, typer.Option(help="Repeat object_type:UUID:revision for each changed existing object.")]))
    if kind == "canvas.createGeneration":
        parameters.append(inspect.Parameter("turn_reference", inspect.Parameter.KEYWORD_ONLY, default=None,
            annotation=Annotated[list[UUID] | None, typer.Option(help="Append a pinned reference by chat reference ID. Repeat in input order.")]))
    if kind == "video.trim":
        parameters.append(inspect.Parameter("turn_reference", inspect.Parameter.KEYWORD_ONLY, default=None,
            annotation=Annotated[UUID | None, typer.Option(help="Chat reference ID of the video source. Use this or supply the source item ID and AssetRef.")]))

    def execute(ctx, file=None, expected_version=None, help_field=None, turn_reference=None, **values):
        ctx.obj.command = ctx.command_path
        if help_field is not None:
            emit(command_help(model.model_json_schema(), help_field, ctx.obj.project or UUID(int=0)))
            return
        body = read_file(file) if file else {"payload": {}}
        if body.get("type", kind) != kind:
            raise ValueError("Command file type does not match this subcommand.")
        arguments = dict(body.get("payload", {}))
        if any(value is not None for value in values.values()):
            properties = payload.model_json_schema().get("properties", {})
            for name, value in values.items():
                if value is not None:
                    definition = properties[name]
                    alternatives = definition.get("anyOf", definition.get("oneOf", [definition]))
                    accepts_string = any(option.get("type") == "string" for option in alternatives)
                    if accepts_string and (value != "null" or len(alternatives) == 1):
                        arguments[name] = value
                    else:
                        try:
                            arguments[name] = json.loads(value)
                        except json.JSONDecodeError as error:
                            hint = (" --spec needs a complete JSON object, not a configuration ID. Put the ID in payload.spec.id; "
                                    "if --file already contains it, omit --spec.") if name == "spec" else ""
                            raise ValueError(f"--{kebab(name)}: invalid JSON at column {error.colno}.{hint} "
                                             f"Inspect --help-field payload.{name}.") from None
        if kind == "generationSpec.update" and isinstance(arguments.get("spec"), dict):
            required = ("purpose", "modelConfigId", "prompt", "promptContent", "parameters", "currentResultId")
            missing = [f"payload.spec.{field}" for field in required if field not in arguments["spec"]]
            if missing:
                raise ValueError("generationSpec.update replaces the complete configuration; missing fields: " +
                                 ", ".join(missing) + ". Read the current spec with query object.get --object-id <spec-id>, "
                                 "change only intended fields, and submit the full spec with its current expected version. "
                                 "Use explicit null to clear nullable fields.")
        versions = list(body.get("expectedVersions", []))
        for value in expected_version or []:
            object_type, identity, revision = value.split(":")
            versions.append({"objectType": object_type, "id": str(UUID(identity)), "revision": int(revision)})
        if kind == "generation.submit" and arguments.get("specId") and arguments.get("expectedSpecRevision") is not None:
            spec = {"objectType": "generation_spec", "id": str(UUID(str(arguments["specId"]))),
                    "revision": int(arguments["expectedSpecRevision"])}
            if not any(version["objectType"] == spec["objectType"] and str(version["id"]) == spec["id"] for version in versions):
                versions.append(spec)
        operation = ctx.obj.operation_id or uuid4()
        if kind == "canvas.createGeneration" and turn_reference:
            spec = arguments.get("spec")
            if not isinstance(spec, dict) or not {"id", "projectId"} <= spec.keys():
                raise ValueError("Chat references require payload.spec.id and payload.spec.projectId.")
            references = arguments.get("references", [])
            if not isinstance(references, list) or any(not isinstance(value, dict) for value in references):
                raise ValueError("payload.references must be an array of reference objects.")
            order = max((reference.get("order", 0) for reference in references), default=-1) + 1
            arguments["references"] = [*references, *(
                {**ref["pinned"], "id": str(uuid5(operation, f"chat:{ref['id']}")),
                 "projectId": spec["projectId"], "targetSpecId": spec["id"], "order": index}
                for index, ref in enumerate(ctx.obj.turn_references(turn_reference), start=order))]
        if kind == "video.trim" and turn_reference is not None:
            if {"sourceItemId", "source"} & arguments.keys():
                raise typer.BadParameter("Use --turn-reference or supply the source item ID and AssetRef.")
            reference, = ctx.obj.turn_references([turn_reference])
            if "sourceItemId" not in reference:
                raise typer.BadParameter("This chat reference has no canvas node. Select a source video node.")
            arguments.update(sourceItemId=reference["sourceItemId"], source=reference["asset"])
        emit(ctx.obj.execute(kind, arguments, versions, body.get("expectedPreview"), identity=operation))
    execute.__signature__ = inspect.Signature(parameters)

    def epilog():
        help = command_help(model.model_json_schema(), "", UUID(int=0))
        return ("Example command document for --file:\n" + json.dumps(help["example"], ensure_ascii=False, indent=2) +
                "\nUse --help-field payload to inspect structured fields and branches.")

    description = model.__doc__
    if kind == "generation.submit":
        description += " Accepted receipts return job wait commands; use them to wait for completion."
    group(kebab(namespace)).command(kebab(action), cls=LazyEpilogCommand, help=description,
        epilog=epilog if kind in COMMANDS else None)(execute)


for command_type, command_model in COMMAND_MODELS.items():
    if command_type in COMMANDS or command_type in {"project.create", "project.trash", "project.restore"}:
        register_command(command_type, command_model)


@group('workshop').command('run', help='Read a workshop, or submit an action JSON file. Actions: save, detect, anchor, split, merge, keep, deleteResult, prompt, generate, generateBatch, frame, resume, cancel, adopt, exportTimeline, download. exportTimeline creates a new editable timeline node; download creates the same timeline document for browser rendering without a canvas node. generateBatch admits the selected segmentIds together. split/merge edit both tracks; keep requires replaceConfirmed for occupied results. prompt compiles without video submission. Include revision and a stable operationId. Use editor create and canvas show to create a character_workshop document/node.')
def workshop_run(ctx: typer.Context, editor_id: UUID, file: Annotated[Path | None, typer.Option(help='JSON action request, or omit for read.')] = None):
    client = ctx.obj
    value = json.loads(file.read_text(encoding='utf-8')) if file else None
    if client.live:
        args = {'editorId': str(editor_id)}
        if value is not None:
            args['request'] = value
        emit(_call_with_identity(client.call, 'workshop', args, identity=client.operation_id))
    else:
        if value is not None:
            client.open()
        emit(client.request('POST' if value is not None else 'GET', client.path(f'/workshops/{editor_id}'), **({'json':value} if value is not None else {})))


@app.command("mcp", help="Serve MCP over stdio or print client config. / 启动 MCP 标准输入输出服务或打印客户端配置。")
def mcp_entry(ctx: typer.Context,
              action: Annotated[Literal["config"] | None, typer.Argument()] = None,
              toolset: Annotated[list[str] | None, typer.Option("--toolset", help="Repeat to combine groups. / 可重复指定工具组。")] = None,
              files_root: Annotated[Path | None, typer.Option(exists=True, file_okay=False, resolve_path=True,
                  help="Allow local import/export under this directory. / 允许在此目录内导入导出。")] = None,
              read_only: Annotated[bool, typer.Option("--read-only", help="Queries only. / 只读。")] = False):
    from opendirector.mcp_server import Settings, serve_stdio
    settings = Settings(ctx.obj.project, ctx.obj._url, tuple(toolset or ()), files_root, read_only)
    if action == "config":
        emit(settings.config())
        return
    import anyio
    anyio.run(serve_stdio, settings)


def main():
    try:
        result = app(prog_name="opendirector", standalone_mode=False)
        raise SystemExit(result if isinstance(result, int) else 0)
    except UsageError as error:
        typer.echo(error.format_message(), err=True)
        if error.ctx is not None:
            with redirect_stdout(sys.stderr):
                typer.echo(error.ctx.get_help(), err=True)
        raise SystemExit(error.exit_code)
    except ValidationError as error:
        language = os.environ.get('OPENDIRECTOR_LANGUAGE', 'en-US')
        emit({"error": [{"field": ".".join(str(part) for part in item["loc"]),
                         "reason": contract_message(item["type"], language, item["msg"],
                                                    item.get("ctx", {}).get("fields")) or item["msg"],
                         **({"code": item["type"]} if item["type"] in CONTRACT_MESSAGES else {})}
                        for item in error.errors(include_input=False, include_url=False)]})
        raise SystemExit(1)
    except (ProjectError, OSError, ValueError, httpx.HTTPError) as error:
        value = {"error": str(error)}
        if isinstance(error, ProjectError):
            value['code'] = error.code
            guidance = error.guidance if isinstance(error, _CliCallError) else None
            receipt_command = error.receipt_command if isinstance(error, _CliCallError) else None
            language = os.environ.get('OPENDIRECTOR_LANGUAGE', 'en-US')
            translated = timeline_error_message(error.code, language) or observation_error_message(error.code, language)
            if not language.lower().startswith('zh'):
                translated = translated or ASSET_DOWNLOAD_ENGLISH.get(error.code) or SKILL_ENGLISH.get(error.code)
                if translated is None and error.code == 'missing_receipt':
                    translated = 'No committed receipt was found for this command or operation ID.'
                elif (translated is None and error.code == 'command_conflict'
                      and (isinstance(error, _CliCallError) or any('\u3400' <= ch <= '\u9fff' for ch in str(error)))):
                    command_hint = receipt_command or 'opendirector receipt show <operation-id>'
                    translated = (
                        'This project ID is already in use.' if str(error) == '该工程标识已经使用。' else
                        f'This operation ID was already used with different input. Omit --operation-id or pass a new UUID '
                        f'for changed input, or run `{command_hint}` to inspect the original receipt.'
                    )
            value['error'] = (translated or url_import_message(error.code, language, str(error))
                              or contract_message(error.code, language, str(error)) or str(error))
            if guidance:
                value['guidance'] = guidance
            if receipt_command:
                value['receiptCommand'] = receipt_command
        emit(value)
        raise SystemExit(1)


@group('voice').command('list', help='Read the voice library and model requirements. For large MOSS libraries use --page-size 150.')
def voice_list(ctx: typer.Context,
               model: Annotated[UUID, typer.Option(help='Speech model configuration UUID.')],
               page_size: Annotated[int | None, typer.Option(min=1, max=150, help='MOSS voices per page. Omit to read the full library.')] = None,
               after: Annotated[str | None, typer.Option(help='Continue from the previous nextCursor using --page-size and --connection.')] = None,
               connection: Annotated[str | None, typer.Option(help='Connection ID from the previous page.')] = None):
    client = ctx.obj
    client.command = ctx.command_path
    arguments = {'modelConfigId': str(model)}
    if page_size is not None: arguments['pageSize'] = page_size
    if after is not None: arguments['after'] = after
    if connection is not None: arguments['connectionId'] = connection
    emit(_call_with_identity(client.call, 'voice_list', arguments, identity=getattr(client, "operation_id", None)) if client.live
         else client.request('GET', '/api/voices', params=arguments))


@group('voice').command('create', help='Upload an authorized recording to the speech model voice library.')
def voice_create(ctx: typer.Context,
                 file: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
                 model: Annotated[UUID, typer.Option(help='Speech model configuration UUID.')],
                 connection: Annotated[str, typer.Option(help='Connection identity from voice list.')],
                 name: Annotated[str, typer.Option(help='Readable voice name.')],
                 consent: Annotated[str | None, typer.Option(help='Consent recording ID (required by vLLM-Omni).')] = None,
                 ref_text: Annotated[str | None, typer.Option(help='Accurate transcript, required by some models.')] = None,
                 speaker_description: Annotated[str | None, typer.Option(help='Optional provider voice description.')] = None):
    client = ctx.obj
    client.command = ctx.command_path
    fields = dict(connectionId=connection, name=name)
    if consent is not None: fields['consent'] = consent
    if ref_text is not None: fields['refText'] = ref_text
    if speaker_description is not None: fields['speakerDescription'] = speaker_description
    if client.live:
        emit(client.call('voice_create', {**fields, 'modelConfigId': str(model), 'path': str(file.resolve())},
                         identity=client.operation_id))
    else:
        from opendirector.domain.voices import voice_error
        with file.open('rb') as stream: data = stream.read(10 * 1024 * 1024 + 1)
        if len(data) > 10 * 1024 * 1024: raise voice_error('voice_size', 413)
        emit(client.request('POST', '/api/voices', params={'modelConfigId': str(model)},
                            data=fields, files={'audio_sample': (file.name, data)}))


@group('voice').command('delete', help='Delete a provider-supported uploaded voice with explicit authorization.')
def voice_delete(ctx: typer.Context,
                 voice_id: Annotated[str, typer.Argument(help='Provider voice identity.')],
                 model: Annotated[UUID, typer.Option(help='Speech model configuration UUID.')],
                 connection: Annotated[str, typer.Option(help='Connection identity from voice list.')]):
    client = ctx.obj
    client.command = ctx.command_path
    arguments = dict(modelConfigId=str(model), connectionId=connection, voiceId=voice_id)
    if client.live:
        emit(client.call('voice_delete', arguments, identity=client.operation_id))
    else:
        response = client.http.delete('/api/voices/' + quote(voice_id, safe=''), params={'modelConfigId': str(model), 'connectionId': connection})
        if not response.is_success: raise ProjectError(response.text, response.status_code)
        emit({'deleted': True, 'voiceId': voice_id, 'connectionId': connection})


if __name__ == "__main__":
    main()
