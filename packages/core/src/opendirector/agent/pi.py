"""pi coding agent: one `pi --mode json` process per turn over its JSONL event stream."""
import asyncio
import json
import logging
import os
from pathlib import Path
from uuid import UUID

from opendirector.agent.process import terminate
from opendirector.domain.projects import ProjectError

logger = logging.getLogger(__name__)


# A turn only inspects media and edits intermediates; project changes go through the CLI.
TOOLS = 'read,bash,write,edit'
THINKING = ('off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')

APPENDIX = (
    'Video creation work belongs to the OpenDirector project: change it only through the '
    'opendirector command on PATH, never by editing project storage directly. '
    'Pass --operation-id to every command that changes project content.\n'
    'This runtime accepts text and images only. Obtain audio and other media facts through project media commands before '
    'describing them; never claim to have watched a video or heard audio.'
)


def has_session(work: Path, session_id: str) -> bool:
    try:
        identifier = UUID(session_id)
    except (ValueError, TypeError, AttributeError):
        return False
    directory = work.parent / 'pi-sessions'
    if directory.resolve() != directory:
        return False
    for file in directory.glob(f'*_{identifier}.jsonl'):
        if file.is_file() and not file.is_symlink():
            with file.open('rb') as stream:
                try:
                    header = json.loads(stream.readline(16384))
                except ValueError:
                    continue
            if (isinstance(header, dict) and header.get('type') == 'session'
                    and header.get('id') == session_id and header.get('cwd') == str(work)):
                return True
    return False


def command(binary: str, *, session_dir, system: str, model: str | None = None, bundled: bool = False) -> list[str]:
    session_dir.mkdir(parents=True, exist_ok=True)
    args = [binary, '--mode', 'json', '--print']
    if bundled:
        args += ['--no-approve', '--no-extensions', '--no-mcp', '--no-skills',
                 '--no-context-files', '--no-prompt-templates', '--no-themes',
                 '--tools', 'read,powershell' if os.name == 'nt' else 'read,bash']
    else:
        args += ['--approve', '--tools', TOOLS]
    args += ['--session-dir', str(session_dir), '--append-system-prompt', system + '\n\n' + APPENDIX]
    if model:
        args += ['--model', model]
    return args


def _has_visible_content(message: dict) -> bool:
    for part in message.get('content') or []:
        if not isinstance(part, dict):
            continue
        if part.get('type') == 'text' and str(part.get('text') or '').strip():
            return True
        if part.get('type') == 'toolCall':
            return True
    return False


def finish(state: dict) -> None:
    """Raise any deferred terminal error if the stream ended without `agent_settled`."""
    error = state.pop('terminal_error', None)
    if error is not None:
        message, code = error
        raise ProjectError(message, 502, code=code)


def events(raw: dict, state: dict) -> list[dict]:
    """Stream deltas, then take the finished message as authoritative text.

    pi retries and compacts within a turn, so text it reports twice must not be
    appended twice, and an attempt it retried must not fail the turn: wait for
    compaction/retry outcomes and raise only on `agent_settled` (or `finish`).
    """
    kind = raw.get('type')
    if kind == 'agent_start':
        state.pop('terminal_error', None)
        return []
    if kind == 'message_start':
        if (raw.get('message') or {}).get('role') == 'assistant':
            state['shown'] = ''
            state.pop('terminal_error', None)
        return []
    if kind == 'message_update':
        update = raw.get('assistantMessageEvent') or {}
        if update.get('type') == 'text_delta' and update.get('delta'):
            state['shown'] = state.get('shown', '') + update['delta']
            return [{'type': 'delta', 'text': update['delta']}]
        return []
    if kind == 'agent_end':
        if raw.get('willRetry'):
            return []
        assistant = [item for item in raw.get('messages') or []
                     if (item or {}).get('role') == 'assistant']
        last = assistant[-1] if assistant else {}
        if last.get('stopReason') == 'error':
            state['terminal_error'] = (
                last.get('errorMessage') or 'pi 模型调用失败，请检查登录、模型或原生轨迹。',
                None,
            )
        elif last.get('stopReason') == 'length' and not _has_visible_content(last):
            state['terminal_error'] = (
                last.get('errorMessage') or 'Pi 输出达到上下文或长度上限且未生成回复，请新建对话或切换更大上下文的模型。',
                None if last.get('errorMessage') else 'pi_context_limit',
            )
        return []
    if kind == 'compaction_end':
        if raw.get('reason') == 'overflow' and not raw.get('willRetry') and raw.get('errorMessage'):
            state['terminal_error'] = (str(raw['errorMessage']), None)
        return []
    if kind == 'agent_settled':
        finish(state)
        return []
    if kind != 'message_end' or (raw.get('message') or {}).get('role') != 'assistant':
        return []
    message = raw['message']
    if message.get('stopReason') == 'error':
        return []
    text = ''.join(part.get('text', '') for part in message.get('content') or []
                   if part.get('type') == 'text')
    shown = state.get('shown', '')
    state['shown'] = text
    if text == shown:
        return []
    return [{'type': 'delta', 'text': text[len(shown):] if text.startswith(shown) else text}]


def parse_models(output: str) -> list[dict]:
    """The listing is a fixed-width table; no field inside a row contains spaces."""
    rows = [line.split() for line in output.splitlines() if line.strip()]
    if not rows or rows[0][:2] != ['provider', 'model']:
        raise ValueError('unexpected --list-models header')
    choices = []
    for row in rows[1:]:
        if len(row) < 6 or row[-2:] not in (['yes', 'yes'], ['yes', 'no'], ['no', 'yes'], ['no', 'no']):
            raise ValueError(f'unexpected --list-models row: {row}')
        identifier = f'{row[0]}/{row[1]}'
        choices.append({'id': identifier, 'label': identifier,
                        'efforts': list(THINKING) if row[-2] == 'yes' else []})
    return choices


async def _run(binary: str, args: list[str], timeout: float) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        binary, *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True)
    try:
        output, err = await asyncio.wait_for(process.communicate(), timeout)
        if process.returncode:
            detail = next((line.strip() for line in err.decode('utf-8', 'replace').splitlines() if line.strip()), '')[:200]
            logger.warning('pi probe %s exited with %s%s', args, process.returncode, f': {detail}' if detail else '')
        return process.returncode, output.decode('utf-8', 'replace')
    finally:
        await terminate(process, group=True)


async def model_choices(binary: str) -> list[dict]:
    try:
        code, output = await _run(binary, ['--list-models'], 20)
        if code:
            raise ProjectError('读取 Pi 模型列表失败，请检查本机配置。', 503)
        return parse_models(output)
    except (OSError, TimeoutError, ValueError) as error:
        raise ProjectError('无法读取 Pi 模型列表，请检查本机 Pi 配置。', 503) from error


async def readiness(binary: str) -> str:
    try:
        code, _ = await _run(binary, ['--version'], 10)
        if code:
            return 'unknown'
        choices = await model_choices(binary)
    except (OSError, TimeoutError, ProjectError):
        return 'unknown'
    if not choices:
        return 'needs_configuration'
    providers = list(dict.fromkeys(item['id'].split('/', 1)[0] for item in choices))
    try:
        for provider in providers:
            code, _ = await _run(binary, ['auth', 'check', '--provider', provider, '--json'], 20)
            if code == 0:
                return 'ready'
    except (OSError, TimeoutError):
        return 'unknown'
    return 'needs_login'
