"""CLI runtimes use native skills and a turn-scoped business CLI."""
import asyncio
from contextlib import AsyncExitStack, suppress
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import getproxies
from uuid import UUID, uuid4

from opendirector.agent.capabilities import declared_model_input_modalities
from opendirector.agent.model_gateway import ModelGateway
from opendirector.agent import antigravity, cli_transport, deepseek, pi, windows_media, windows_powershell
from opendirector.agent.cli_discovery import cli_executable
from opendirector.agent.context import RunContext
from opendirector.agent.canvas_links import canvas_link_rule
from opendirector.agent.citations import search_sources
from opendirector.agent.gateway import ToolGateway
from opendirector.agent.process import ProcessCleanupError, terminate
from opendirector.agent.tools import (
    AUTO_MODE_GUIDANCE,
    CLI_DISCOVERY,
    ROOT,
    SUGGESTED_REPLIES,
    SYSTEM,
    build_ask_mode_guidance,
    runtime_instructions,
)
from opendirector.installation import BUNDLED
from opendirector.agent.skill_snapshot import prepare_skills
from opendirector.agent.directory_links import link_directory, unlink_directory
from opendirector.agent.owner_rights import native_owner_access
from opendirector.domain.projects import ProjectError
from opendirector.integrations.chat_completions import ChatCompletions


BUNDLED_INSTALL_ERROR = ('内置 Agent 依赖安装不完整或无法运行，请重新执行 pip install --force-reinstall opendirector；源码安装使用 pip install -e .。')
GIT_DEPENDENCY_ERROR = '内置 Agent 需要 Git：请安装 Git 并确保 git 在 PATH 中，然后重启服务。'
WAITING_EXIT_GRACE_SECONDS = 10


def bundled_engine() -> str:
    return 'pi' if (BUNDLED / 'pi').is_dir() else 'opencode'


async def git_available() -> bool:
    try:
        process = await asyncio.create_subprocess_exec(
            'git', '--version', stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True)
    except OSError:
        return False
    try:
        await asyncio.wait_for(process.communicate(), 5)
    except (OSError, TimeoutError):
        await terminate(process, group=True)
        return False
    return process.returncode == 0


def pi_entry() -> Path:
    return BUNDLED / 'pi/dist/bundle/cli.js'


def version_command(binary: str) -> tuple[list[str], dict[str, str]]:
    if bundled_engine() == 'pi':
        return [binary, str(pi_entry()), '--version'], {**os.environ, 'ELECTRON_RUN_AS_NODE': '1', 'PI_OFFLINE': '1'}
    return [binary, '--version'], dict(os.environ)


def executable(runtime: str) -> str | None:
    if runtime == 'default':
        if bundled_engine() == 'pi':
            host = os.environ.get('OPENDIRECTOR_DESKTOP_EXECUTABLE') or os.environ.get('OPENDIRECTOR_PI_NODE')
            return host if host and Path(host).is_absolute() and Path(host).is_file() and pi_entry().is_file() else None
        for name in ('opencode.exe', 'opencode'):
            path = ROOT / 'node_modules/opencode-ai/bin' / name
            if path.is_file():
                return str(path)
        path = BUNDLED / 'bin' / ('opencode.exe' if os.name == 'nt' else 'opencode')
        return str(path) if path.is_file() else None
    return cli_executable({'deepseek': 'dsh', 'antigravity': 'agy', 'workbuddy': 'codebuddy'}.get(runtime, runtime))


_CODEX_ISOLATION: dict[tuple[str, ...], tuple[str, ...]] = {}


def codex_environment(base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    if sys.platform == 'win32':
        # This is an independent CLI launch, not a registered Desktop Core child.
        # Inheriting the registration selects a runner that cannot start this CLI's shell.
        env.pop('CODEX_WINDOWS_REGISTERED_CORE', None)
        env.pop('CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY', None)
    if sys.platform == 'win32' and not (env.get('HTTPS_PROXY') or env.get('ALL_PROXY')):
        # A Windows system proxy need not be exported to the CLI process.
        if proxy := getproxies().get('https'):
            env['HTTPS_PROXY'] = proxy
    return env


def codex_isolation_flags(binary: str | tuple[str, ...]) -> tuple[str, ...]:
    """Optional codex flags this CLI accepts.

    Isolation flags vary across releases, and an unsupported flag prevents the
    CLI from starting. Keep rollouts on disk so later turns can resume them.
    """
    launcher = (binary,) if isinstance(binary, str) else binary
    cached = _CODEX_ISOLATION.get(launcher)
    if cached is not None:
        return cached
    wanted = ('--ignore-user-config', '--ignore-rules')
    try:
        probe = subprocess.run([*launcher, 'exec', '--help'], capture_output=True,
                               timeout=20, stdin=subprocess.DEVNULL)
        # Help text can contain bytes outside the console code page.
        help_text = (probe.stdout + probe.stderr).decode('utf-8', 'replace')
    except (OSError, subprocess.SubprocessError):
        help_text = ''
    flags = tuple(flag for flag in wanted if flag in help_text)
    _CODEX_ISOLATION[launcher] = flags
    return flags


def codex_session_available(session_id: str) -> bool:
    home = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))
    return any(path.is_file() for folder in ('sessions', 'archived_sessions')
               for path in (home / folder).glob(f'**/*{session_id}*.jsonl'))


def command(runtime: str, work: Path, socket: str, token: str, model: str | None,
            model_url: str, catalog: list[dict], *, input_modalities: list[str] | None = None,
            bridge_env: dict[str, str] | None = None,
            native_directory: Path | None = None) -> tuple[list[str], dict[str, str]]:
    binary = executable(runtime)
    if binary is None:
        raise ProjectError(BUNDLED_INSTALL_ERROR if runtime == 'default' else f'{runtime} CLI 未安装，请先安装。', 503)
    bundled = runtime == 'default'
    if bundled:
        runtime = bundled_engine()
    env = cli_transport.environment(work, socket, bridge_env)
    if runtime == 'codex':
        env = codex_environment(env)
    if runtime == 'opencode':
        config = {'autoupdate': False, 'default_agent': 'opendirector',
            'agent': {'opendirector': {'mode': 'primary', 'prompt': SYSTEM}},
            'skills': {'paths': [str(work / '.agents/skills')]},
            'permission': {'*': 'deny', 'bash': 'allow', 'read': 'allow',
                'external_directory': 'allow',
                'skill': {'*': 'deny', **{item['name']: 'allow' for item in catalog}}},
            'mcp': {}}
        if bundled:
            # OpenDirector owns conversation titles. The native title is unused
            # and would submit a second paid model request on a fresh greeting.
            config['agent']['title'] = {'disable': True}
            config['provider'] = {'opendirector': {'npm': '@ai-sdk/openai-compatible', 'name': 'OpenDirector',
                'options': {'baseURL': model_url, 'apiKey': '{env:OPENDIRECTOR_MODEL_KEY}'},
                'models': {model: {'name': model, 'modalities': {'input': input_modalities or ['text'], 'output': ['text']}}}}}
            env.update(XDG_CONFIG_HOME=str(work), OPENDIRECTOR_MODEL_KEY=token)
        env.update(OPENCODE_DISABLE_EXTERNAL_SKILLS='1', OPENCODE_DISABLE_CLAUDE_CODE_SKILLS='1', OPENCODE_CONFIG_CONTENT=json.dumps(config))
        # OpenCode uses inherited PWD when resolving its local directory.
        env['PWD'] = str(native_directory or work)
        args = [binary, 'run', '--dir', str(native_directory or work), '--pure', '--format', 'json', '--agent', 'opendirector']
        if model:
            args += ['--model', f'opendirector/{model}' if bundled else model]
        return args, env
    if runtime == 'pi' and bundled:
        from opendirector.agent.bundled_pi import configure
        env['ELECTRON_RUN_AS_NODE'] = '1'
        model_id = configure(Path(socket).parent, env, model=model, model_url=model_url,
                             token=token, input_modalities=input_modalities or ['text'])
        args = pi.command(binary, session_dir=work.parent / 'pi-sessions',
                          system=runtime_instructions(runtime), model=model_id, bundled=True)
        if catalog:
            args += ['--skill', str(work / '.agents/skills')]
        return [binary, str(pi_entry()), *args[1:]], env
    if runtime == 'pi':
        args = pi.command(binary, session_dir=work.parent.parent / 'pi-sessions' / 'native',
                          system=runtime_instructions(runtime), model=model)
        return args, env
    if runtime == 'antigravity':
        return antigravity.command(binary, work, model=model), env
    entry_prefix: list[str] = []
    if runtime == 'workbuddy' and sys.platform == 'win32':
        launcher = Path(binary)
        if launcher.suffix.lower() in {'.cmd', '.bat'}:
            entry = launcher.parent / 'node_modules/@tencent-ai/codebuddy-code/bin/codebuddy'
            node = shutil.which('node')
            if entry.is_file() and node:
                binary, entry_prefix = node, [str(entry)]
    if runtime == 'codex':
        settings = ['features.shell_tool=true', 'features.apply_patch_freeform=false', 'web_search="disabled"',
            'sandbox_workspace_write.network_access=true',
            'skills.bundled.enabled=false', f'developer_instructions={json.dumps(SYSTEM)}']
        if sys.platform == 'win32':
            # --ignore-user-config also removes windows.sandbox. Without a
            # Windows backend Codex downgrades workspace-write to read-only.
            settings.append('windows.sandbox="elevated"')
        args = [binary, 'exec', '--json', '--skip-git-repo-check', *codex_isolation_flags(binary), '--sandbox', 'workspace-write']
        for setting in settings:
            args += ['-c', setting]
    else:
        plugin = work / 'plugin'
        (plugin / '.claude-plugin').mkdir(parents=True, exist_ok=True)
        (plugin / '.claude-plugin/plugin.json').write_text(json.dumps({'name': 'opendirector', 'version': '0.1.10'}))
        skill_root = work / '.agents/skills'
        skill_root.mkdir(parents=True, exist_ok=True)
        unlink_directory(plugin / 'skills')
        link_directory(plugin / 'skills', skill_root)
        shell = 'PowerShell' if runtime == 'workbuddy' and sys.platform == 'win32' else 'Bash'
        tools = f'Skill,{shell},Read'
        allowed = ['Skill(opendirector:*)', shell, 'Read']
        if runtime == 'workbuddy':
            tools += ',ViewImage'
            allowed.append('ViewImage')
        args = [binary, '-p', '--verbose', '--system-prompt', SYSTEM,
            '--output-format', 'stream-json', '--plugin-dir', str(plugin), '--tools', tools,
            '--strict-mcp-config', '--mcp-config', json.dumps({'mcpServers': {}}),
            '--allowedTools', *allowed,
            '--permission-mode', 'dontAsk', '--setting-sources', '']
    if runtime == 'workbuddy':
        args += ['--input-format', 'stream-json', '--replay-user-messages']
    if model:
        args += ['--model', model]
    if entry_prefix:
        args = [args[0], *entry_prefix, *args[1:]]
    return args, env


def native_line(line: bytes) -> tuple[dict | None, str | None]:
    text = line.decode('utf-8', errors='replace').strip()
    if not text:
        return None, None
    try:
        raw = json.loads(text)
    except ValueError:
        return None, text
    return (raw, None) if isinstance(raw, dict) else (None, text)


def redacted(text: str, config, token: str = '') -> str:
    if token:
        text = text.replace(token, '[redacted]')
    secret = (config or {}).get('apiKey')
    return text.replace(secret, '[redacted]') if secret else text


def limited(text: str, config, token: str = '', limit: int = 200) -> str:
    return redacted(text, config, token)[:limit]


def cli_detail(detail: str | None, config, token: str = '') -> str:
    return f' CLI 输出：{limited(detail, config, token)}' if detail else ''


CLAUDE_PROTOCOL = frozenset({'claude', 'workbuddy'})

EVENT_TYPES = {
    'opencode': {'step_start', 'step_finish', 'tool_use', 'text', 'reasoning',
                 'error', 'diagnostic', 'session'},
    'codex': {'thread.started', 'turn.started', 'turn.completed', 'turn.failed',
              'item.started', 'item.updated', 'item.completed', 'error'},
    'claude': {'system', 'assistant', 'user', 'result', 'stream_event', 'error'},
    'workbuddy': {'system', 'assistant', 'user', 'result', 'stream_event', 'error'},
    'pi': {'session', 'agent_start', 'agent_end', 'agent_settled', 'turn_start', 'turn_end',
           'message_start', 'message_update', 'message_end', 'tool_execution_start',
           'tool_execution_update', 'tool_execution_end', 'compaction_start',
           'compaction_end', 'auto_retry_start', 'auto_retry_end'},
    'antigravity': {'init', 'step_update', 'result', 'error'},
}


def reported_model(runtime: str, raw: dict) -> str | None:
    if runtime in CLAUDE_PROTOCOL and raw.get('type') == 'system' and raw.get('subtype') == 'init':
        model = raw.get('model')
    elif runtime == 'deepseek' and isinstance(raw.get('result'), dict):
        options = raw['result'].get('configOptions') or []
        select = next((item for item in options if isinstance(item, dict) and item.get('id') == 'model'), {})
        choices = [choice for group in select.get('options') or [] if isinstance(group, dict)
                   for choice in group.get('options', [group]) if isinstance(choice, dict)]
        current = select.get('currentValue')
        model = next((choice.get('name') for choice in choices if current and choice.get('value') == current), None)
    else:
        model = None
    return model if isinstance(model, str) and model else None


def event_like(runtime: str, raw: dict) -> bool:
    kind = raw.get('event') if runtime == 'antigravity' else raw.get('type')
    if not isinstance(kind, str):
        return False
    kinds = EVENT_TYPES.get(runtime)
    if kinds is None:
        return True
    if kind not in kinds:
        return False
    if runtime == 'codex' and kind.startswith('item.'):
        return isinstance(raw.get('item'), dict)
    if runtime in CLAUDE_PROTOCOL and kind == 'assistant':
        message = raw.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        return isinstance(content, list) and all(
            isinstance(part, dict)
            and (part.get('type') != 'text' or isinstance(part.get('text'), str))
            for part in content)
    if runtime == 'opencode' and kind == 'text':
        part = raw.get('part')
        return isinstance(part, dict) and isinstance(part.get('text'), str)
    if runtime == 'pi' and kind.startswith('message_'):
        return isinstance(raw.get('message'), dict)
    if runtime == 'antigravity' and kind == 'step_update':
        return isinstance(raw.get('step_update'), dict)
    if runtime == 'antigravity' and kind == 'result':
        return isinstance(raw.get('result'), dict)
    return True


def codex_failure_code(error) -> str | None:
    info = error.get('codexErrorInfo') if isinstance(error, dict) else None
    if isinstance(info, dict):
        info = next(iter(info), None)
    if info == 'unauthorized':
        return 'harness_authentication'
    if info == 'usageLimitExceeded':
        return 'harness_quota'
    return None


def codex_terminal_failure(raw: dict) -> str | None:
    if raw.get('type') == 'turn.failed' or (raw.get('type') == 'error' and raw.get('willRetry') is False):
        return codex_failure_code(raw.get('error'))
    return None


def check_cli_login(runtime: str, raw: dict) -> None:
    if runtime == 'codex' and codex_terminal_failure(raw) == 'harness_authentication':
        raise ProjectError('请重新登录 Codex。', 401, code='agent_cli_login')
    if runtime in CLAUDE_PROTOCOL and raw.get('error') == 'authentication_failed':
        raise ProjectError('Claude Code 登录已过期，请在终端执行 claude auth login 后重试。' if runtime == 'claude'
                           else 'WorkBuddy 登录已过期，请在终端运行 codebuddy 并执行 /login 后重试。', 401,
                           code='agent_cli_login')


def cli_turn_failed(raw: dict) -> bool:
    return raw.get('type') == 'turn.failed' or (raw.get('type') == 'result' and bool(raw.get('is_error')))


def text_events(runtime: str, raw: dict) -> list[dict]:
    check_cli_login(runtime, raw)
    kind = raw.get('type')
    if runtime == 'codex' and kind == 'error':
        # Codex also emits this event while reconnecting. Wait for turn.failed or process exit.
        return []
    if kind == 'error' or cli_turn_failed(raw):
        raise ProjectError(f'{runtime} 运行失败，请检查登录、模型或原生轨迹。', 502)
    if runtime == 'opencode' and kind == 'text':
        part = raw.get('part')
        text = part.get('text') if isinstance(part, dict) else None
        return [{'type': 'delta', 'text': text}] if isinstance(text, str) else []
    if runtime == 'codex' and kind == 'item.completed' and (raw.get('item') or {}).get('type') == 'agent_message':
        return [{'type': 'delta', 'text': (raw.get('item') or {}).get('text', '')}]
    if runtime == 'codex' and (sources := search_sources(raw)):
        return [{'type': 'sources', 'sources': sources}]
    if runtime in CLAUDE_PROTOCOL and kind == 'assistant':
        message = raw.get('message')
        content = message.get('content') if isinstance(message, dict) else None
        return [{'type': 'delta', 'text': part['text']} for part in content or []
                if isinstance(part, dict) and part.get('type') == 'text'
                and isinstance(part.get('text'), str)]
    return []


class _RunQueue(asyncio.Queue):
    def __init__(self, maxsize):
        super().__init__(maxsize)
        self.closed = False
        self.space = asyncio.Event()

    async def put(self, item):
        while not self.closed and self.full():
            self.space.clear()
            await self.space.wait()
        if not self.closed:
            self.put_nowait(item)

    def get_nowait(self):
        item = super().get_nowait()
        self.space.set()
        return item

    def close(self):
        self.closed = True
        while not self.empty():
            self.get_nowait()
        self.space.set()


async def _close_process(process, pump, stderr_task, pending, primary=None):
    try:
        if process is not None:
            try:
                await terminate(process, group=True)
            except ProcessCleanupError:
                if primary is None or isinstance(primary, (GeneratorExit, asyncio.CancelledError)):
                    raise
    finally:
        readers = [task for task in (pump, stderr_task) if task is not None]
        for task in readers:
            task.cancel()
        await asyncio.gather(*readers, *pending, return_exceptions=True)


class NativeRuntime:
    def __init__(self, provider=None):
        self.transport = provider.transport if isinstance(provider, ChatCompletions) else None

    async def stream(self, run: RunContext, gateway: ToolGateway):
        project_id, turn_id = run.project_id, run.turn_id
        directory, config, context = run.directory, run.config, run.messages
        selected, thinking = run.selected_skills, run.thinking
        runtime, runtime_model, catalog = (bundled_engine() if run.runtime == 'default' else run.runtime), run.runtime_model, run.skills
        selection = {'model': runtime_model, 'thinking': thinking}
        embedded_pi = run.runtime == 'default' and runtime == 'pi'
        if embedded_pi:
            selection['engine'] = runtime
        if config:
            selection.update(config=config.get('id'), modelId=config['modelId'])
        session_id = run.native_session_id(selection)
        session_directory = run.native_session_directory() if session_id else None
        if session_id and session_directory is None:
            # Unverifiable session directories cannot be resumed. Preserve the
            # old session and start with authoritative conversation context.
            session_id = None
        if embedded_pi and session_id and not pi.has_session(session_directory, session_id):
            session_id = None
            session_directory = None
        if session_id and (runtime == 'codex' and not codex_session_available(session_id)
                or runtime == 'antigravity' and not antigravity.conversation_available(session_id)):
            # Retain the validated workspace while rebuilding a missing native
            # conversation from the full authoritative history.
            session_id = None
        queue = _RunQueue(maxsize=128)
        pending = set()
        token = secrets.token_urlsafe(32)
        process = pump = stderr_task = waiting_guard = None
        with TemporaryDirectory(prefix='od-agent-', dir=None if os.name == 'nt' else '/tmp') as temporary:
            reuse_workspace = session_directory is not None and runtime in {'codex', 'claude', 'workbuddy', 'deepseek', 'pi', 'antigravity'}
            candidate_work = run.work_directory()
            if reuse_workspace:
                work = session_directory
            elif not candidate_work.exists():
                work = candidate_work
            else:
                work = run.work_directory(uuid4())
            gateway.execution_directory = work
            # OpenCode emits session events in the session's original instance
            # directory. Keep that engine directory stable, while the gateway,
            # CLI, skills and all published outputs remain scoped to this turn.
            native_work = session_directory or work
            server = model_server = model = None
            permissions = AsyncExitStack()
            try:
                try:
                    work.mkdir(parents=True, exist_ok=reuse_workspace)
                    if runtime == 'deepseek':
                        # A fresh tree is initialized before copying files. A saved
                        # session already has its standing projection; only lease
                        # its ancestors and validate the populated tree on resume.
                        await permissions.enter_async_context(native_owner_access(work,
                            **({'initialized': True} if reuse_workspace else {})))
                except PermissionError as error:
                    if runtime == 'deepseek':
                        raise deepseek.access_failure(work, 'dsh_workspace_denied') from error
                    raise
                if runtime == 'opencode':
                    try:
                        git = await asyncio.create_subprocess_exec(
                            'git', 'init', '--quiet', '--template=', cwd=work,
                            stdin=asyncio.subprocess.DEVNULL,
                            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
                        )
                    except OSError as error:
                        raise ProjectError(GIT_DEPENDENCY_ERROR, 503,
                                           code='agent_dependency_unavailable') from error
                    _, error = await git.communicate()
                    if git.returncode:
                        raise ProjectError(f'无法初始化画布执行目录：{error.decode(errors="replace").strip()}', 503)
                roots = prepare_skills(work, catalog)
                roots += [Path(item['filePath']).resolve().parent for item in catalog]
                gateway.roots = roots
                endpoint = str(Path(temporary) / 'cli.sock')
                server, bridge_env = await cli_transport.start_server(gateway, queue, endpoint, pending)
                if run.runtime == 'default':
                    model = ModelGateway(
                        config, thinking, token, str(project_id), str(turn_id), self.transport,
                        trace_path=directory / 'agent-runs' / f'{turn_id}.model.jsonl',
                        attachments=run.image_attachments,
                    )
                model_server = await asyncio.start_server(model.connect, '127.0.0.1', 0) if model else None
                model_url = f'http://127.0.0.1:{model_server.sockets[0].getsockname()[1]}' if model_server else ''
                deepseek_server = None
                if runtime == 'deepseek':
                    env = cli_transport.environment(work, endpoint, bridge_env)
                    args, _, deepseek_server = deepseek.command(work, endpoint, token, bridge_env)
                else:
                    args, env = command(run.runtime, work, endpoint, token,
                        config['modelId'] if config else runtime_model, model_url, catalog, bridge_env=bridge_env,
                        **({'native_directory': native_work} if runtime == 'opencode' else {}),
                        **({'input_modalities': declared_model_input_modalities(run.runtime, config)} if run.runtime == 'default' else {}))
                if os.name == 'nt':
                    permissions.enter_context(windows_media.turn_launchers(work, env))
                if runtime == 'opencode':
                    await windows_powershell.configure_opencode(args[0], native_work, env, Path(temporary))
                if thinking != 'auto' and runtime == 'codex':
                    args += ['-c', f'model_reasoning_effort={json.dumps(thinking)}']
                elif thinking != 'auto' and runtime in CLAUDE_PROTOCOL:
                    args += ['--effort', thinking]
                elif thinking != 'auto' and runtime == 'pi' and not embedded_pi:
                    args += ['--thinking', thinking]
                if session_id and runtime != 'deepseek':
                    if runtime == 'antigravity':
                        args += ['--conversation', session_id]
                    elif runtime == 'codex':
                        args += ['resume', session_id, '-']
                    elif runtime == 'pi':
                        args += ['--session-id', session_id]
                    else:
                        args += ['--session' if runtime == 'opencode' else '--resume', session_id]
                mode_guidance = ''
                if run.mode == 'ask' and run.task_stage == 'planning':
                    mode_guidance = build_ask_mode_guidance(run.current_plan)
                elif run.mode == 'auto' and run.task_stage == 'running':
                    mode_guidance = AUTO_MODE_GUIDANCE
                include_suggestions = (
                    run.mode == 'auto'
                    and run.task_stage not in {'planning', 'waiting_input', 'resuming', 'waiting_confirmation'}
                )
                execution_context = (f'Execution directory: {work}\nNative session directory: {native_work}\n'
                    'Set the native shell workdir to this execution directory for file and media operations. '
                    'Prefer OpenDirector commands for media work. Use inherited PATH for other tools. '
                    'If a tool cannot start or access is denied, do not retry or try alternate paths. '
                    'Use an available project command or report the limitation. '
                    'Read source assets at their supplied absolute paths; do not move or modify them. '
                    'Write all intermediate files and outputs into the execution directory. '
                    + CLI_DISCOVERY
                    + mode_guidance
                    + (SUGGESTED_REPLIES if include_suggestions else '')
                    + (('\n' + canvas_link_rule()) if session_id else ''))
                prompt = execution_context + '\n' + json.dumps(context[-1:] if session_id else context, ensure_ascii=False)
                skill_instruction = ''
                if selected:
                    name = selected[0]
                    if runtime == 'codex':
                        prompt = f'${name}\n' + prompt
                    elif runtime in CLAUDE_PROTOCOL:
                        prompt = f'/opendirector:{name}\n' + prompt
                    elif runtime == 'deepseek':
                        skill_instruction = f'Use the native skill tool to load {name} from {work / ".agents/skills"} before proceeding.'
                    elif runtime in {'pi', 'antigravity'}:
                        prompt = f'Read and follow {work / ".agents/skills" / name / "SKILL.md"} before proceeding.\n' + prompt
                    else:
                        prompt = f'Use the native skill tool to load {name} before proceeding.\n' + prompt
                env['OPENDIRECTOR_PROJECT_ID'] = str(run.project_id)
                try:
                    process = await asyncio.create_subprocess_exec(*args, cwd=native_work, env=env,
                        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE, start_new_session=True, limit=64 * 1024 * 1024)
                except OSError as error:
                    if runtime == 'deepseek' and isinstance(error, PermissionError):
                        raise deepseek.access_failure(work, 'dsh_launch_denied') from error
                    if run.runtime == 'default':
                        raise ProjectError(BUNDLED_INSTALL_ERROR, 503, code='agent_dependency_unavailable') from error
                    raise
                stderr_lines = []
                stderr_bytes = 0
                async def drain_stderr():
                    nonlocal stderr_bytes
                    pending = b''
                    while chunk := await process.stderr.read(4096):
                        pending += chunk
                        while (edge := pending.find(b'\n')) >= 0:
                            line, pending = pending[:edge], pending[edge + 1:]
                            text = redacted(line.decode('utf-8', errors='replace'), config, token) + '\n'
                            stderr_lines.append(text)
                            stderr_bytes += len(text)
                            while stderr_bytes > 8192 and len(stderr_lines) > 1:
                                stderr_bytes -= len(stderr_lines.pop(0))
                        if len(pending) > 8192:
                            pending = b''
                    if pending:
                        stderr_lines.append(redacted(pending.decode('utf-8', errors='replace'), config, token))
                stderr_task = asyncio.create_task(drain_stderr())
                if runtime != 'deepseek' and run.on_dispatched is not None:
                    await run.on_dispatched()
                if runtime == 'antigravity':
                    instructions = '' if session_id else runtime_instructions(runtime) + '\n' + antigravity.APPENDIX + '\n'
                    process.stdin.write(antigravity.message(instructions + prompt))
                    await process.stdin.drain()
                    process.stdin.close()
                elif runtime != 'deepseek':
                    if runtime == 'workbuddy':
                        message = {'type': 'user', 'message': {'role': 'user',
                            'content': [{'type': 'text', 'text': prompt}]}}
                        process.stdin.write((json.dumps(message, ensure_ascii=False) + '\n').encode())
                    else:
                        process.stdin.write(prompt.encode() + b'\n')
                    await process.stdin.drain()
                    process.stdin.close()
                async def record_exit():
                    await stderr_task
                    diagnostic = ''.join(stderr_lines)[-8192:]
                    await queue.put({'native': {'type': 'diagnostic', 'stderr': diagnostic,
                                                'exitCode': process.returncode}})
                terminated_for_waiting = False
                async def finish_waiting():
                    nonlocal terminated_for_waiting
                    await gateway.waiting_event.wait()
                    with suppress(TimeoutError):
                        await asyncio.wait_for(process.wait(), WAITING_EXIT_GRACE_SECONDS)
                        return
                    terminated_for_waiting = True
                    await terminate(process, group=True)

                waiting_guard = asyncio.create_task(finish_waiting()) if hasattr(gateway, 'waiting_event') else None
                async def output():
                    nonlocal terminated_for_waiting
                    try:
                        reported_session = None
                        saw_completion_event = False
                        plain, parsed = None, False
                        if runtime == 'deepseek':
                            async def observe(raw):
                                nonlocal terminated_for_waiting
                                await queue.put({'native': raw})
                                if hasattr(gateway, 'attempted_after_waiting') and gateway.attempted_after_waiting.is_set():
                                    terminated_for_waiting = True
                                    await terminate(process, group=True)
                            blocks = [execution_context] if session_id else [SYSTEM, execution_context]
                            if skill_instruction:
                                blocks.append(skill_instruction)
                            if not session_id and context[:-1]:
                                blocks.append('Conversation history\n' + json.dumps(context[:-1], ensure_ascii=False))
                            if context:
                                blocks.append('Current user request\n' + context[-1]['content'])
                            try:
                                reported_session = await deepseek.run(
                                    process, work, blocks, runtime_model, thinking, deepseek_server, observe,
                                    session_id, before_prompt=run.on_dispatched,
                                )
                                saw_completion_event = reported_session is not None
                            except ProjectError:
                                if not terminated_for_waiting:
                                    raise
                        else:
                            while line := await process.stdout.readline():
                                raw, text = native_line(line)
                                if raw is None or not event_like(runtime, raw):
                                    if text is None and raw is None:
                                        continue
                                    text = text if text is not None else json.dumps(raw, ensure_ascii=False)
                                    diagnostic = limited(text, config, token, 2000)
                                    if plain is None:
                                        plain = diagnostic
                                    await queue.put({'native': {'type': 'diagnostic',
                                        'stdout': diagnostic}})
                                    continue
                                parsed = True
                                previous_session = reported_session
                                if runtime == 'codex' and raw['type'] == 'thread.started':
                                    reported_session = raw.get('thread_id')
                                elif runtime == 'opencode':
                                    reported_session = raw.get('sessionID') or reported_session
                                elif runtime in CLAUDE_PROTOCOL:
                                    reported_session = raw.get('session_id') or reported_session
                                elif runtime == 'pi' and raw['type'] == 'session':
                                    reported_session = raw.get('id') or reported_session
                                elif runtime == 'antigravity' and raw.get('event') == 'init':
                                    reported_session = raw.get('conversation_id') or reported_session
                                event_type = raw.get('type')
                                if runtime == 'antigravity' and raw.get('event') == 'result':
                                    result = raw.get('result') or {}
                                    saw_completion_event = result.get('status') == 'SUCCESS' and bool((result.get('response') or '').strip())
                                elif runtime == 'codex' and event_type == 'turn.completed':
                                    saw_completion_event = True
                                elif runtime == 'opencode' and event_type == 'step_finish':
                                    saw_completion_event = raw.get('part', {}).get('reason') == 'stop'
                                elif runtime in CLAUDE_PROTOCOL and event_type == 'result' and not raw.get('is_error'):
                                    saw_completion_event = True
                                elif runtime == 'pi' and event_type == 'agent_end':
                                    assistant = [item for item in raw.get('messages') or []
                                                 if (item or {}).get('role') == 'assistant']
                                    last = assistant[-1] if assistant else {}
                                    if last.get('stopReason') != 'error':
                                        saw_completion_event = True
                                elif run.mode == 'auto' and run.task_stage == 'running' and event_type in {'item.completed', 'text', 'assistant', 'message_end'}:
                                    saw_completion_event = True
                                if (previous_session and reported_session != previous_session
                                        or session_id and reported_session and reported_session != session_id):
                                    raise ProjectError('Harness 返回了不同的会话 ID。', 502)
                                await queue.put({'native': raw})
                                if hasattr(gateway, 'attempted_after_waiting') and gateway.attempted_after_waiting.is_set():
                                    terminated_for_waiting = True
                                    await terminate(process, group=True)
                                    break
                        exit_code = await process.wait()
                        if exit_code and not terminated_for_waiting:
                            await record_exit()
                            raise ProjectError(f'{runtime} 进程退出（{process.returncode}），请检查 CLI 登录和配置。'
                                               f'{cli_detail(plain, config, token)}', 502, code='agent_cli_exit')
                        if runtime != 'deepseek' and not parsed and not terminated_for_waiting:
                            await record_exit()
                            raise ProjectError(f'{runtime} 未返回可识别的输出，请检查 CLI 登录和配置。'
                                               f'{cli_detail(plain, config, token)}', 502,
                                               code='agent_cli_output_invalid')
                        return reported_session if saw_completion_event and not terminated_for_waiting else None
                    except ProjectError:
                        if runtime == 'deepseek' and process.returncode and not terminated_for_waiting:
                            await record_exit()
                        raise
                    finally:
                        await queue.put(None)
                pump = asyncio.create_task(output())
                run_dir = directory / 'agent-runs'
                run_dir.mkdir(exist_ok=True)
                native_calls = {}
                workspace_blocked = False
                pi_state = {}
                antigravity_state = {'redact': lambda text: redacted(text, config, token)}
                with (run_dir / f'{turn_id}.{runtime}.jsonl').open('a', encoding='utf-8') as trace:
                    while (event := await queue.get()) is not None:
                        trace.write(json.dumps(event, ensure_ascii=False) + '\n')
                        trace.flush()
                        if 'native' in event:
                            if reported := reported_model(runtime, event['native']):
                                yield {'type': 'model', 'model': reported}
                            for item in (deepseek.events(event['native'], native_calls) if runtime == 'deepseek'
                                    else pi.events(event['native'], pi_state) if runtime == 'pi'
                                    else antigravity.events(event['native'], antigravity_state) if runtime == 'antigravity'
                                    else text_events(runtime, event['native'])):
                                if runtime == 'deepseek' and item['type'] == 'tool':
                                    workspace_blocked = deepseek.workspace_denied(event['native'], work)
                                yield item
                            if runtime == 'antigravity' and (failure := antigravity_state.pop('failure', None)):
                                raise failure
                        else:
                            if runtime == 'antigravity':
                                antigravity.note_bridge(event, antigravity_state)
                            if event.get('type') == 'tool':
                                workspace_blocked = False
                            yield event
                    completed_session = await pump
                    if runtime == 'pi':
                        pi.finish(pi_state)
                    if workspace_blocked:
                        raise deepseek.access_failure(work, 'dsh_sandbox_denied')
                    if completed_session:
                        run.save_native_session(completed_session, selection,
                            engine_directory=native_work,
                            work_turn_id=UUID(native_work.parent.name))
            finally:
                primary = sys.exc_info()[1]
                if waiting_guard is not None:
                    waiting_guard.cancel()
                    await asyncio.gather(waiting_guard, return_exceptions=True)
                try:
                    queue.close()
                    await gateway.close()
                    if server:
                        server.close()
                        for task in pending:
                            task.cancel()
                        await server.wait_closed()
                    if model_server:
                        model.closed = True
                        model_server.close()
                        for task in model.active:
                            task.cancel()
                        await asyncio.gather(*model.active, return_exceptions=True)
                        await model_server.wait_closed()
                        model.close()
                    if runtime == 'deepseek' and pump and not pump.done():
                        pump.cancel()
                        await asyncio.gather(pump, return_exceptions=True)
                finally:
                    try:
                        await _close_process(process, pump, stderr_task, pending, primary)
                    finally:
                        await permissions.__aexit__(*sys.exc_info())
