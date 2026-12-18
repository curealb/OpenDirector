"""Antigravity CLI: one `agy` print process per turn over its stream-json events."""
import asyncio
import json
import re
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


ARGUMENTS = {
    'run_command': ('CommandLine',),
    'read_file': ('Path', 'StartLine', 'EndLine'),
    'write_file': ('Path',),
    'edit_file': ('Path',),
    'search_web': ('query',),
}
HIDDEN_TOOLS = {'update_steps'}
STATUS = {'ACTIVE': 'running', 'DONE': 'complete', 'ERROR': 'failed'}
RESULT_LIMIT = 65536
DENIED = 'antigravity_denied_action'
DENIED_TEXT = '已拒绝：超出 OpenDirector 的放行范围。'
_EXIT = re.compile(r'^Command exited with code (-?\d+)\.?$', re.MULTILINE)


def note_bridge(event: dict, state: dict) -> None:
    key = event.get('id')
    if event.get('type') == 'tool' and event.get('status') == 'running' and str(key).startswith('cli:'):
        state['bridge'] = state.get('bridge', 0) + 1
        state.setdefault('callIds', set()).add(str(event.get('callId') or key).removeprefix('cli:'))


def _exit_code(output: str) -> int | None:
    match = _EXIT.search(output[:512])
    return int(match.group(1)) if match else None


def _first_output_line(output: str) -> str:
    _, _, rest = output.partition('Command output:')
    return next((line.strip() for line in rest.splitlines() if line.strip()), '')


def _permission_denied(message: str) -> bool:
    text = message.lower()
    return 'denied permission' in text or 'permission check failed' in text


def _tool(step: dict, state: dict) -> list[dict]:
    info = step.get('tool_info') if isinstance(step.get('tool_info'), dict) else {}
    name = info.get('name') or step.get('tool_name')
    status = STATUS.get(step.get('state'))
    index = step.get('step_index')
    if not isinstance(name, str) or not status or name in HIDDEN_TOOLS:
        return []
    clean = state.get('redact') or str
    parameters = info.get('parameters') if isinstance(info.get('parameters'), dict) else {}
    command = parameters.get('CommandLine') if name == 'run_command' else None
    opened = state.setdefault('opened', {})
    if isinstance(command, str) and 'opendirector' in command:
        if status == 'running':
            if opened and index not in opened:
                state.setdefault('overlapping', set()).update([*opened, index])
            opened[index] = (state.get('bridge', 0), info.get('callId') or step.get('callId'))
            return []
        overlap = index in state.get('overlapping', set())
        if overlap:
            state['overlapping'].discard(index)
        start, saved_id = opened.pop(index, (state.get('bridge', 0), None))
        call_id = info.get('callId') or step.get('callId') or saved_id
        if call_id is not None and str(call_id).removeprefix('cli:') in state.get('callIds', set()):
            return []
        if call_id is None and not overlap and state.get('bridge', 0) > start:
            return []
    output = clean(info.get('output')) if isinstance(info.get('output'), str) else ''
    event = {'type': 'tool', 'id': f'antigravity:{step.get("conversation_id") or state.get("session", "")}:{index}',
             'name': name, 'status': status,
             'arguments': {key: clean(value) if isinstance(value := parameters[key], str) else value
                           for key in ARGUMENTS.get(name, ()) if key in parameters}}
    if status != 'running':
        event['result'] = output[:RESULT_LIMIT]
        event['resultTruncated'] = len(output) > RESULT_LIMIT
    error = info.get('error')
    message = clean(str(error.get('message') or error.get('type') or '') if isinstance(error, dict) else str(error or ''))
    code = _exit_code(output) if name == 'run_command' and status == 'complete' else None
    if code:
        event['status'] = 'failed'
        line = _first_output_line(output)
        event['error'] = (f'Command exited with code {code}' + (f': {line}' if line else '.'))[:200]
    elif status == 'failed' and _permission_denied(message):
        event['error'], event['code'] = DENIED_TEXT, DENIED
        state['denied_shown'] = state.get('denied_shown', 0) + 1
    elif status == 'failed':
        event['error'] = (message or 'Tool step failed.')[:200]
    return [event]


def _denied_rows(result: dict, state: dict) -> list[dict]:
    actions = [item for item in result.get('denied_actions') or [] if isinstance(item, dict)]
    session = result.get('conversation_id') or ''
    clean = state.get('redact') or str
    return [{'type': 'tool', 'id': f'antigravity:{session}:denied:{position}',
             'name': item.get('action') or 'tool', 'status': 'failed',
             'arguments': {'displayName': clean(str(item['display_name']))} if item.get('display_name') else {},
             'error': DENIED_TEXT, 'code': DENIED}
            for position, item in enumerate(actions) if position >= state.get('denied_shown', 0)]


def events(raw: dict, state: dict) -> list[dict]:
    kind = raw.get('event')
    if kind == 'init':
        state['session'] = raw.get('conversation_id') or ''
        return []
    if kind == 'step_update':
        step = raw.get('step_update') or {}
        if step.get('step_type') == 'tool':
            return _tool(step, state)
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
    denied = _denied_rows(result, state)
    response = result.get('response') or ''
    if not response.strip():
        if result.get('denied_actions'):
            state['failure'] = ProjectError(
                f'Antigravity 请求的{_denied(result["denied_actions"])}超出 OpenDirector 的放行范围，已被拒绝，本轮没有回复。',
                502, code='antigravity_denied')
        else:
            state['failure'] = ProjectError('Antigravity 本轮没有返回回复，请查看原生轨迹。', 502,
                                            code='antigravity_empty')
        return denied
    return denied + _reconcile(response, state)


def _reconcile(response: str, state: dict) -> list[dict]:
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
