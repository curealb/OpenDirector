"""Local MCP transport. Only explicitly registered creative commands are routable."""
from dataclasses import dataclass
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryFile
from typing import get_args
from uuid import UUID, uuid4

import anyio
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from typer.main import get_command

from opendirector import cli
from opendirector.domain.creation.commands import Query


GROUPS = {
    "project": {
        "?list": "列出工程", "?show": "读取工程，summary=true 时省略 view 和 item_id", "create": "创建工程", "rename": "重命名工程",
    },
    "asset": {
        "?read": "读取工程素材", "write-text": "创建文本素材，文件名需带扩展名，如 plan.txt", "import": "从授权目录导入素材",
        "download": "下载素材至授权目录", "update-metadata": "修改素材信息", "delete": "删除素材",
    },
    "model": {"?list": "查找模型配置", "?show": "读取模型能力及配置"},
    "canvas": {
        "add-material": "在画布上添加素材", "create-generation": "创建生成节点和引用",
        "move": "移动画布元素", "update": "更新画布元素", "hide": "隐藏画布元素", "show": "显示画布元素",
        "configure": "配置画布元素", "materialize": "将节点转为素材", "apply-version": "应用历史版本",
        "export-version": "将历史版本放到画布上", "attach-editor": "关联编辑器", "detach-editor": "解除编辑器关联",
        "layout-runs": "排列运行节点", "layout-pipelines": "排列流水线", "convert-compatible": "转换兼容素材",
        "text create": "用 Markdown 创建文本节点", "?text show": "读取文本节点", "text update": "更新文本节点",
        "text resize": "调整文本节点尺寸",
    },
    "generation": {"?precheck": "检查生成配置", "submit": "提交生成并返回任务身份，随后用 job_wait 查询"},
    "generation-spec": {"create": "创建生成配置", "update": "完整替换生成配置", "restore": "恢复生成配置",
                        "set-prompt": "更新提示词"},
    "reference": {"add": "添加引用", "update": "修改引用", "restore": "恢复引用", "remove": "删除引用"},
    "result": {"select": "采用指定结果"},
    "video": {"create": "创建可编辑视频节点，尚未提交生成", "trim": "裁剪视频", "compress": "压缩视频",
              "compression-task": "管理压缩任务", "blockout": "生成分镜预演", "blockout-task": "管理预演任务",
              "structure-reference": "创建结构参考", "structure-reference-task": "管理结构参考任务"},
    "audio": {"transcribe": "转录音频", "transcription-task": "管理转录任务"},
    "job": {"?show": "查询任务和交付结果", "?wait": "等待指定任务或工程全部任务，超时可继续等待",
            "cancel": "请求取消任务", "recover": "恢复原任务"},
    "receipt": {"?show": "按操作身份查询回执"},
    "editor": {"create": "创建编辑文档", "save": "保存编辑文档"},
    "timeline": {"create": "创建时间线", "export": "导出指定版本的可编辑时间线压缩包", "import": "导入时间线压缩包"},
    "history": {"undo": "撤销操作", "redo": "重做操作"},
    "creation": {"batch": "原子提交一组工程操作"},
    "pipeline": {"start": "启动流水线", "pause": "暂停流水线", "resume": "继续流水线", "cancel": "取消流水线",
                 "retry": "重试流水线", "adopt": "采用流水线结果"},
    "group": {"assemble": "组装结果", "save-run-plan": "保存分组计划", "publish-run": "发布分组执行",
              "configure-assembly": "配置组装"},
    "motion": {"?scene": "读取动效场景", "save-files": "保存动效源码", "set-theme": "设置主题",
               "upsert-clip": "创建或更新片段", "patch-clips": "修改片段", "patch-css": "修改样式",
               "patch-script": "修改脚本", "remove-clips": "移除片段", "reorder-clip": "重排片段",
               "render": "渲染动效视频"},
}
CORE = set("""project_list project_show project_create asset_read asset_write_text asset_import model_list model_show
canvas_add_material canvas_text_create canvas_text_show canvas_text_update canvas_move video_create generation_precheck
generation_submit job_show job_wait receipt_show query_object_get query_asset_search result_select timeline_export""".split())
FILES = {"asset_import", "asset_download", "timeline_import", "timeline_export"}
GLOBAL = {"project_list", "model_list", "model_show"}
MESSAGES = {
    "group": ("Unknown toolset", "未知工具组"),
    "path": ("Use a file inside the configured directory.", "请使用授权目录内的文件。"),
    "output": ("Invalid or oversized CLI result. Check the receipt before retrying.", "命令结果无效或过大，请先查询回执再重试。"),
    "tool": ("Tool unavailable", "工具不可用"),
    "operation": ("Reuse this UUID only for identical retries.", "仅在相同输入重试时复用这个操作 UUID。"),
    "size": ("CLI input exceeds 16 MiB. Split the request.", "命令输入超过 16 MiB，请拆分请求。"),
    "start": ("Could not start the CLI.", "无法启动命令行工具。"),
}


def localized(pair):
    return pair[int(os.getenv("OPENDIRECTOR_LANGUAGE", "").lower().startswith("zh"))]


@dataclass(frozen=True)
class Settings:
    project: UUID | None
    url: str | None
    groups: tuple[str, ...] = ()
    root: Path | None = None
    read_only: bool = False

    def __post_init__(self):
        for group in self.groups:
            if group not in GROUPS and group not in {"core", "all", "query"}:
                raise ValueError(f"{localized(MESSAGES['group'])}: {group}")

    def prefix(self):
        args = []
        if self.url:
            args.extend(["--url", self.url])
        if self.project:
            args.extend(["--project", str(self.project)])
        return args

    def config(self):
        args = [*self.prefix(), "mcp"]
        for group in self.groups:
            args.extend(["--toolset", group])
        if self.root:
            args.extend(["--files-root", str(self.root)])
        if self.read_only:
            args.append("--read-only")
        return {"mcpServers": {"opendirector": {"command": "opendirector", "args": args}}}


def parameter_schema(param):
    kind = param.type.name.split()[0]
    value = {"type": {"int": "integer", "float": "number", "boolean": "boolean"}.get(kind, "string")}
    if kind == "uuid":
        value["format"] = "uuid"
    if kind == "choice":
        value["enum"] = list(param.type.choices)
    for bound, key in (("min", "minimum"), ("max", "maximum")):
        if getattr(param.type, bound, None) is not None:
            value[key] = getattr(param.type, bound)
    if param.multiple or param.nargs == -1:
        value = {"type": "array", "items": value, "minItems": 1}
    if param.help:
        value["description"] = param.help
    return value


@dataclass
class Route:
    tool: types.Tool
    path: tuple[str, ...]
    params: dict
    document: bool = False
    query: str | None = None

    def invocation(self, settings, arguments):
        values = dict(arguments)
        args = settings.prefix()
        if "projectId" in values:
            args.extend(["--project", str(UUID(values.pop("projectId")))])
        operation = None
        if "operationId" in self.tool.inputSchema["properties"]:
            operation = str(UUID(values.pop("operationId"))) if "operationId" in values else str(uuid4())
            args.extend(["--operation-id", operation])
        args.extend(self.path)
        if self.document:
            body = {k: values.pop(k) for k in ("expectedVersions", "expectedPreview") if k in values}
            return [*args, "--file", "-"], json.dumps(dict(body, payload=values)).encode(), operation
        if self.query:
            return [*args, self.query, "--file", "-"], json.dumps(values).encode(), operation

        data = b""
        positional = []
        if "markdown" in values:
            data = values.pop("markdown").encode()
            args.extend(["--file", "-"])
        for key, param in self.params.items():
            if key not in values:
                continue
            value = values[key]
            if param.type.name in {"file", "path", "directory"}:
                path = (settings.root / value).resolve()
                if not path.is_relative_to(settings.root) or path == settings.root:
                    raise ValueError(localized(MESSAGES["path"]))
                value = str(path)
            if getattr(param, "is_flag", False):
                if value:
                    args.append(param.opts[0])
                elif param.secondary_opts:
                    args.append(param.secondary_opts[0])
                continue
            for item in value if isinstance(value, list) else [value]:
                if param.param_type_name == "argument":
                    positional.append(str(item))
                else:
                    args.append(f"{param.opts[0]}={item}")
        if positional:
            args.extend(["--", *positional])
        return args, data, operation


def catalog(settings):
    commands = get_command(cli.app).commands
    models = {tuple(map(cli.kebab, key.split("."))): model for key, model in cli.COMMAND_MODELS.items()}
    groups = set(settings.groups or ("core",))
    routes = {}

    def add(path, read, zh, query=None, query_model=None):
        name = "_".join(path).replace("-", "_")
        if query:
            name += "_" + cli.kebab(query).replace(".", "_").replace("-", "_")
        if not (groups.intersection({"all", path[0]}) or ("core" in groups and name in CORE)):
            return
        if (settings.read_only and not read) or (settings.project and name in {"project_list", "project_create"}):
            return
        if name in FILES and not settings.root:
            return
        command = commands[path[0]]
        for part in path[1:]:
            command = command.commands[part]
        params = {}
        model = models.get(path) if isinstance(command, cli.LazyEpilogCommand) else None
        if query:
            schema = query_model.model_json_schema()
            for key in ("type", "projectId", "queryId"):
                schema["properties"].pop(key)
                schema["required"].remove(key)
        elif model:
            schema = model.model_fields["payload"].annotation.model_json_schema()
            full = model.model_json_schema()
            version_type = full["properties"]["expectedVersions"]["items"]["$ref"].split("/")[-1]
            schema.setdefault("$defs", {})[version_type] = full["$defs"][version_type]
            for key in ("expectedVersions", "expectedPreview"):
                schema["properties"][key] = full["properties"][key]
        else:
            schema = {"type": "object", "properties": {}, "required": []}
            for p in command.params:
                if p.name == "file" and path[:2] == ("canvas", "text"):
                    schema["properties"]["markdown"] = {"type": "string"}
                    schema["required"].append("markdown")
                    continue
                if p.type.name in {"file", "path", "directory"} and name not in FILES:
                    if not (name == "motion_render" and settings.root and p.name == "output"):
                        continue
                if name == "asset_import" and p.name.startswith("source_"):
                    continue
                params[p.name] = p
                schema["properties"][p.name] = parameter_schema(p)
                if p.required:
                    schema["required"].append(p.name)
        schema["additionalProperties"] = False
        if not settings.project and name not in GLOBAL:
            schema["properties"]["projectId"] = {"type": "string", "format": "uuid"}
            schema.setdefault("required", []).append("projectId")
        if not read and "operation_id" not in params:
            schema["properties"]["operationId"] = {"type": "string", "format": "uuid",
                                                   "description": localized(MESSAGES["operation"])}
        descriptions = {
            "project_show": "Read the project. With summary=true, omit view and item_id.",
            "canvas_text_create": "Create editable text from inline Markdown at x, y.",
            "generation_submit": "Submit a generation job. Use job_wait with the returned job IDs.",
            "asset_write_text": "Write a text asset with an extension such as plan.txt.",
        }
        description = localized((descriptions.get(name, query or command.help or name), zh))
        tool = types.Tool(name=name, description=description, inputSchema=schema,
                          annotations=types.ToolAnnotations(readOnlyHint=read))
        routes[name] = Route(tool, path, params, bool(model), query)

    for group, actions in GROUPS.items():
        for action, zh in actions.items():
            add((group, *action.lstrip("?").split()), action.startswith("?"), zh)
    for model in get_args(get_args(Query)[0]):
        for kind in get_args(model.model_fields["type"].annotation):
            add(("query",), True, f"查询 {kind}", kind, model)
    return routes


def result(value, failed=False):
    return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(value, ensure_ascii=False))],
                                structuredContent=value if isinstance(value, dict) else {"items": value},
                                isError=failed)


async def invoke(route, settings, arguments, available_tools):
    try:
        args, data, operation = route.invocation(settings, arguments)
    except (ValueError, OSError) as exc:
        return result({"error": str(exc)}, True)
    request = json.dumps(args, ensure_ascii=False).encode("utf-8") + b"\n" + data
    if len(request) > 16 * 1024 * 1024:
        return result({"error": localized(MESSAGES["size"])}, True)
    with TemporaryFile() as output, TemporaryFile() as errors:
        try:
            process = await anyio.run_process([sys.executable, "-I", "-X", "utf8", "-m", "opendirector.mcp_worker"],
                                              input=request, stdout=output, stderr=errors, check=False)
        except OSError:
            return result({"error": localized(MESSAGES["start"])}, True)
        output.seek(0)
        raw = output.read(4 * 1024 * 1024 + 1)
        try:
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError
            value = json.loads(raw)
        except ValueError:
            errors.seek(0)
            detail = errors.readline(1024).decode(errors="replace").strip() if process.returncode == 2 else ""
            return result({"error": detail or localized(MESSAGES["output"]), "operationId": operation}, True)
        if operation and isinstance(value, dict):
            value.setdefault("operationId", operation)
        if isinstance(value, dict) and "next" in value:
            scope = {} if settings.project else {"projectId": value.get("projectId")}
            if route.tool.name == "video_create" and "arguments" in value["next"]:
                value["next"] = {"tool": "generation_submit", "arguments": {**scope, **value["next"]["arguments"]}}
            elif value.get("status") == "accepted" and value.get("jobIds"):
                value["next"] = {"tool": "job_wait", "arguments": {**scope, "job_ids": value["jobIds"], "timeout": 30}}
            if value["next"].get("tool") not in available_tools:
                del value["next"]
        return result(value, process.returncode != 0)


async def serve_stdio(settings):
    routes = catalog(settings)
    server = Server("opendirector", version=version("opendirector"))

    @server.list_tools()
    async def list_tools():
        return [route.tool for route in routes.values()]

    @server.call_tool()
    async def call_tool(name, arguments):
        if name not in routes:
            return result({"error": localized(MESSAGES["tool"])}, True)
        return await invoke(routes[name], settings, arguments, routes.keys())

    async with stdio_server() as streams:
        await server.run(*streams, server.create_initialization_options())
