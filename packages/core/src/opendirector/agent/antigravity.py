"""Antigravity CLI: one `agy` print process per turn over its stream-json events."""
import asyncio
import json
from pathlib import Path

from opendirector.agent.process import terminate
from opendirector.domain.projects import ProjectError


APPENDIX = (
    'Video creation work belongs to the OpenDirector project: change it only through the '
    'opendirector command on PATH, never by editing project storage directly or with built-in '
    'image generation. For every command that changes project content, place --operation-id <UUID> '
    'immediately after opendirector and before the subcommand, using a valid UUID rather than a '
    'custom label (for example: opendirector --operation-id <UUID> editor create --file payload.json).\n'
    'When calling opendirector ... --help-field, always single-quote any path containing shell '
    'metacharacters such as [] or @ (for example: '
    "opendirector editor create --help-field 'payload.document@motion.data.inputs.[]').\n"
    'Other commands run in the terminal sandbox. Run each opendirector command by itself '
    '(without shell chaining, pipes, or command substitution) outside the sandbox, because '
    'it connects to the running OpenDirector app and only opendirector is allowed there.\n'
    'For local visual inspection, use the native read_file tool on image files. '
    'Extract video frames into the execution directory with FFmpeg before viewing them. '
    'Obtain audio and other media facts through project media commands before describing them; '
    'never claim to have watched a video or heard audio.\n'
)


def settings(work: Path) -> str:
    return json.dumps({
        'agentMode': '',
        'enableTerminalSandbox': True,
        'toolPermission': 'proceed-in-sandbox',
        'permissions': {
            'allow': ['command(opendirector)', 'read_file(*)', f'write_file({work}/)'],
            'deny': ['execute_url(*)', 'download_url(*)'],
        },
    })


def command(binary: str, work: Path, *, model: str | None = None,
            session_id: str | None = None) -> list[str]:
    args = [binary, '--input-format', 'stream-json', '--output-format', 'stream-json',
            '--disable-slash-commands', '--settings', settings(work), '-p=']
    if model:
        args += ['--model', model]
    if session_id:
        args += ['--conversation', session_id]
    return args


def message(prompt: str) -> bytes:
    return (json.dumps({'event': 'user', 'message': {'content': prompt}}, ensure_ascii=False) + '\n').encode()


def conversation_available(session_id: str, home: Path | None = None) -> bool:
    folder = (home or Path.home()) / '.gemini/antigravity-cli/conversations'
    return (folder / f'{session_id}.db').is_file()


def _denied(actions) -> str:
    names = []
    for item in actions or []:
        if isinstance(item, dict):
            label = item.get('action') or ''
            if item.get('display_name'):
                label += f'（{item["display_name"]}）'
            names.append(label)
    return '、'.join(name for name in names if name) or '工具调用'


def events(raw: dict, state: dict) -> list[dict]:
    kind = raw.get('event')
    if kind == 'step_update':
        step = raw.get('step_update') or {}
        delta = step.get('text_delta')
        if step.get('step_type') != 'agent_response' or not delta:
            return []
        steps = state.setdefault('steps', {})
        index = step.get('step_index')
        text = delta
        if index not in steps and state.get('shown'):
            text = '\n\n' + delta
        steps[index] = steps.get(index, '') + delta
        state['last'] = index
        state['shown'] = state.get('shown', '') + text
        return [{'type': 'delta', 'text': text}]
    if kind != 'result':
        return []
    result = raw.get('result') or {}
    status = result.get('status')
    if status != 'SUCCESS':
        detail = str(result.get('error') or status or '')
        if _logged_out(detail):
            raise ProjectError('Antigravity CLI 未登录或登录已过期，请在终端运行 agy 完成登录后重试。', 401,
                               code='antigravity_login')
        raise ProjectError(f'Antigravity 运行失败（{status}）：{detail}', 502, code='antigravity_failed')
    response = result.get('response') or ''
    if not response.strip():
        if result.get('denied_actions'):
            raise ProjectError(f'Antigravity 请求的{_denied(result["denied_actions"])}超出 OpenDirector 的放行范围，已被拒绝，本轮没有回复。',
                               502, code='antigravity_denied')
        raise ProjectError('Antigravity 本轮没有返回回复，请查看原生轨迹。', 502, code='antigravity_empty')
    shown = state.get('shown', '')
    last = state.get('steps', {}).get(state.get('last'), '')
    if not shown:
        return [{'type': 'delta', 'text': response}]
    for base in (last, shown):
        if base and response.startswith(base):
            rest = response[len(base):]
            return [{'type': 'delta', 'text': rest}] if rest.strip() else []
    if response.strip() in (last.strip(), shown.strip()):
        return []
    state['shown'] = response
    return [{'type': 'replace', 'text': response}]


def parse_models(output: str) -> list[dict]:
    choices = []
    for line in output.splitlines():
        if '\t' not in line:
            continue
        identifier, label = (part.strip() for part in line.split('\t', 1))
        if not identifier:
            raise ValueError(f'unexpected models row: {line!r}')
        choices.append({'id': identifier, 'label': label or identifier, 'efforts': []})
    return choices


async def _run(binary: str, args: list[str], timeout: float) -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        binary, *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True)
    try:
        output, error = await asyncio.wait_for(process.communicate(), timeout)
        return process.returncode, output.decode('utf-8', 'replace'), error.decode('utf-8', 'replace')
    finally:
        await terminate(process, group=True)


def _logged_out(text: str) -> bool:
    text = text.lower()
    return 'authentication' in text or 'not logged in' in text or 'sign in' in text


async def model_choices(binary: str) -> list[dict]:
    try:
        code, output, error = await _run(binary, ['models'], 30)
    except (OSError, TimeoutError) as failure:
        raise ProjectError('无法读取 Antigravity 模型列表，请检查本机 agy 配置。', 503,
                           code='antigravity_models') from failure
    if code:
        if _logged_out(output + error):
            raise ProjectError('Antigravity CLI 未登录或登录已过期，请在终端运行 agy 完成登录后重试。', 401,
                               code='antigravity_login')
        raise ProjectError('读取 Antigravity 模型列表失败，请检查本机 agy 配置。', 503, code='antigravity_models')
    try:
        return parse_models(output)
    except ValueError as failure:
        raise ProjectError('无法读取 Antigravity 模型列表，请检查本机 agy 配置。', 503,
                           code='antigravity_models') from failure


async def readiness(binary: str) -> str:
    try:
        code, _, _ = await _run(binary, ['--version'], 10)
        if code:
            return 'unknown'
        choices = await model_choices(binary)
    except ProjectError as error:
        return 'needs_login' if error.status == 401 else 'unknown'
    except (OSError, TimeoutError):
        return 'unknown'
    return 'ready' if choices else 'needs_configuration'
