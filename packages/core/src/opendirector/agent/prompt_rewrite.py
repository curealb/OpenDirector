"""One-shot prompt completion in a native CLI with project tools disabled."""

import asyncio
from base64 import b64decode
import json
from io import BytesIO
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from PIL import Image

from opendirector.agent import native
from opendirector.agent.process import terminate
from opendirector.domain.projects import ProjectError
from opendirector.media.character_workshop import workspace as video_workspace


async def resolve_model(runtime, model):
    """Resolve the Codex default model without importing the runtime module.

    `agent.runtime` imports `agent.tools`, which reaches this module through the
    prompt optimization service, so a top-level runtime import would cycle.
    """
    if runtime != 'codex' or model:
        return model
    from opendirector.agent.catalog import codex_default_choice
    return (await codex_default_choice()).get('id')


async def prepare_model(selection):
    """Verify one-shot execution and pin a configured Codex default before admission."""
    await asyncio.to_thread(cli_args, selection.runtime)
    model = await resolve_model(selection.runtime, selection.runtimeModel or None)
    if selection.runtime == 'codex' and not model:
        raise ProjectError('无法确认 Codex 默认模型，请在右侧 Agent 中明确选择模型。', 409)
    return selection.model_copy(update={'modelId': None, 'runtimeModel': model})


def cli_args(runtime):
    # A request chooses one of these adapters. It never names the executable
    # to look up or any component of its installation path.
    if runtime == 'codex':
        binary = native.executable('codex')
        command = 'codex'
        package_entry = 'node_modules/@openai/codex/bin/codex.js'
    elif runtime == 'claude':
        binary = native.executable('claude')
        command = 'claude'
        package_entry = 'node_modules/@anthropic-ai/claude-code/bin/claude.exe'
    else:
        raise ProjectError('右侧 Agent 的 CLI 暂不支持独立的提示词优化，请在右侧切换 Agent 或模型。',
                           409, code='prompt_optimization_cli_unsupported')
    if not binary:
        raise ProjectError('提示词优化需要已安装并登录右侧 Agent 的 CLI。', 503, code='prompt_optimization_cli')
    # Discovery supplies an installed launcher. Do not resolve a relative
    # executable against the temporary prompt directory.
    path = Path(binary)
    if path.is_absolute() and (os.name != 'nt' or path.suffix.lower() == '.exe') and path.is_file():
        return [binary]
    # Execute only the known npm entry inside the discovered Windows
    # installation. Never relay request arguments through a batch wrapper.
    if (os.name == 'nt' and path.is_absolute() and path.is_file()
            and path.stem.lower() == command and path.suffix.lower() in {'.bat', '.cmd'}):
        root = path.parent.resolve()
        entry = (root / package_entry).resolve()
        if entry.is_relative_to(root) and entry.is_file():
            if command == 'claude':
                return [str(entry)]
            node = shutil.which('node.exe')
            if node and Path(node).is_absolute() and Path(node).is_file():
                return [node, str(entry)]
    raise ProjectError('提示词优化需要可直接运行的 Agent CLI，请检查安装。', 503, code='prompt_optimization_cli')


def stage_codex_image(work: Path, number: int, url: str) -> Path:
    header, encoded = url.split(',', 1)
    data = b64decode(encoded, validate=True)
    if header == 'data:image/jpeg;base64':
        path = work / f'reference-{number}.jpg'
    else:
        path = work / f'reference-{number}.png'
        if header != 'data:image/png;base64':
            with Image.open(BytesIO(data)) as image:
                image.thumbnail((2048, 2048))
                image.convert('RGBA').save(path, 'PNG')
            return path
    path.write_bytes(data)
    return path


def codex_input(args, work, parts):
    text = []
    images = 0
    for part in parts:
        if part['type'] == 'text':
            text.append(part['text'])
            continue
        images += 1
        file = stage_codex_image(work, images, part['image_url']['url'])
        args += ['--image', str(file)]
        text.append(f'[Attached image {images}]')
    return '\n\n'.join(text)


def _claude_result(records):
    result = next((row for row in reversed(records) if row.get('type') == 'result'), {})
    if result.get('subtype') != 'success' or result.get('is_error'):
        return ''
    text = result.get('result')
    if not isinstance(text, str) or not text.strip():
        return ''
    message_id = None
    parts = []
    for row in records:
        if row.get('type') != 'assistant' or not isinstance(row.get('message'), dict):
            continue
        current = row['message'].get('id')
        if not current or current != message_id:
            parts.clear()
            message_id = current
        parts.extend(event['text'] for event in native.text_events('claude', row) if event['type'] == 'delta')
    return ''.join(parts) if parts and text == parts[-1] else text


async def rewrite(runtime, model, thinking, messages, *, before_dispatch=None, on_model=None, timeout=None):
    args = cli_args(runtime)
    model = await resolve_model(runtime, model)
    rules, user = (message['content'] for message in messages)
    parts = [{'type': 'text', 'text': user}] if isinstance(user, str) else user
    video = [part for part in parts if part['type'] == 'video_url']
    with (video_workspace() if video else TemporaryDirectory(prefix='od-prompt-cli-')) as directory:
        work = Path(directory)
        servers = {}
        if video:
            url, = (part['video_url']['url'] for part in video)
            prefix, separator, encoded = url.partition(',')
            if prefix != 'data:video/mp4;base64' or not separator:
                raise ValueError('Expected a single inline MP4 clip')
            clip = work / 'source.mp4'
            clip.write_bytes(b64decode(encoded, validate=True))
            servers['workshop_video'] = dict(command=sys.executable,
                args=['-m', 'opendirector.agent.video_inspection', str(clip)],
                env={'PYTHONPATH': str(Path(__file__).resolve().parents[2]), 'PATH': os.environ.get('PATH', '')})
            parts = [part if part['type'] != 'video_url' else {'type': 'text',
                'text': f'Complete source video attached as a local MP4: {clip}. Read it with inspect_clip.'}
                for part in parts]
        env = native.codex_environment() if runtime == 'codex' else None
        if runtime == 'codex':
            if os.name == 'nt':
                env.pop('CODEX_WINDOWS_REGISTERED_CORE', None)
                env.pop('CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY', None)
            flags = await asyncio.to_thread(native.codex_isolation_flags, tuple(args))
            args += ['exec', '--json', '--ephemeral', '--skip-git-repo-check', *flags, '--sandbox', 'read-only',
                    '-c', 'approval_policy="never"', '-c', 'features.shell_tool=false',
                    '-c', 'features.apply_patch_freeform=false', '-c', 'web_search="disabled"',
                    '-c', 'skills.bundled.enabled=false', '-c', 'mcp_servers={}',
                    '-c', f'developer_instructions={json.dumps(rules, ensure_ascii=False)}']
            if video:
                server = servers['workshop_video']
                for key in ('command', 'args'):
                    args += ['-c', f'mcp_servers.workshop_video.{key}={json.dumps(server[key], ensure_ascii=False)}']
                for key, value in server['env'].items():
                    args += ['-c', f'mcp_servers.workshop_video.env.{key}={json.dumps(value, ensure_ascii=False)}']
                args += ['-c', 'mcp_servers.workshop_video.required=true',
                         '-c', 'mcp_servers.workshop_video.enabled_tools=["inspect_clip"]',
                         '-c', 'mcp_servers.workshop_video.tools.inspect_clip.approval_mode="approve"']
            if os.name == 'nt':
                args += ['-c', 'windows.sandbox="elevated"']
            if thinking != 'auto':
                args += ['-c', f'model_reasoning_effort={json.dumps(thinking)}']
            if model:
                args += ['--model', model]
            data = codex_input(args, work, parts)
            if before_dispatch is not None and any(part['type'] == 'image_url' for part in parts):
                await before_dispatch()
            args += ['--', '-']
        else:
            args += ['-p', '--verbose', '--input-format', 'stream-json', '--output-format', 'stream-json',
                    '--no-session-persistence', '--tools', '', '--strict-mcp-config',
                    '--mcp-config', json.dumps({'mcpServers': servers}), '--system-prompt', rules]
            if video:
                args += ['--setting-sources', '', '--allowedTools', 'mcp__workshop_video__inspect_clip']
            else:
                args += ['--setting-sources', 'user', '--settings', '{"disableAllHooks":true}', '--disable-slash-commands']
            if thinking != 'auto':
                args += ['--effort', thinking]
            if model:
                args += ['--model', model]
            content = [part if part['type'] == 'text' else {'type': 'image', 'source': {
                'type': 'base64', 'media_type': 'image/jpeg', 'data': part['image_url']['url'].split(',', 1)[1]
            }} for part in parts]
            data = json.dumps({'type': 'user', 'message': {'role': 'user', 'content': content}}, ensure_ascii=False)
        process = None
        dispatched = False
        try:
            async with asyncio.timeout(timeout):
                try:
                    process = await asyncio.create_subprocess_exec(*args, cwd=work, env=env,
                        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL, start_new_session=True, limit=64 * 1024 * 1024)
                except OSError as error:
                    raise ProjectError('提示词优化需要可直接运行的 Agent CLI，请检查安装。', 503,
                        code='prompt_optimization_cli') from error
                if before_dispatch is not None:
                    await before_dispatch()
                dispatched = True
                process.stdin.write((data + '\n').encode())
                process.stdin.close()
                records = await _read_turn(process, runtime, on_model)
        except TimeoutError as error:
            if dispatched:
                raise
            raise ProjectError('Harness 启动超时，尚未发送生成请求。', 502, code='harness_request_failed') from error
        finally:
            if process is not None:
                await terminate(process, group=True)
        if video and not (work / 'clip-inspected').is_file():
            raise ProjectError('Harness 未读取完整片段的画面序列。', 502, code='prompt_optimization_cli')
        if runtime == 'codex' and any(row.get('type') == 'turn.completed' for row in records):
            for row in reversed(records):
                item = row.get('item')
                if (row.get('type') == 'item.completed' and isinstance(item, dict)
                        and item.get('type') == 'agent_message' and isinstance(item.get('text'), str)):
                    return item['text']
        if runtime == 'claude':
            return _claude_result(records)
        return ''


async def _read_turn(process, runtime, on_model):
    records = []
    model_rejected = False
    while True:
        try:
            line = await process.stdout.readline()
        except (OSError, ValueError) as error:
            raise ProjectError('生成请求的提交结果不明。', 502, code='harness_connection_lost') from error
        if not line:
            break
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(event, dict):
            continue
        records.append(event)
        event_type = event.get('type')
        native.check_cli_login(runtime, event)
        if on_model and (reported := native.reported_model(runtime, event)):
            on_model(reported)
        if runtime == 'codex' and native.codex_terminal_failure(event) == 'harness_quota':
            raise ProjectError('模型账户余额或套餐额度不足。', 409, code='harness_quota')
        if runtime == 'codex' and event_type in {'error', 'turn.failed'}:
            error = event.get('error')
            detail = error.get('message') if isinstance(error, dict) else error
            if 'model is not supported when using Codex with a ChatGPT account' in str(event.get('message') or detail):
                model_rejected = True
        if native.cli_turn_failed(event):
            if model_rejected:
                break
            raise ProjectError('Harness 未能完成此请求，请检查登录与工具设置。', 502, code='harness_request_failed')
        completed = (event_type == 'turn.completed' if runtime == 'codex' else
                     event_type == 'result' and event.get('subtype') == 'success' and not event.get('is_error'))
        if completed:
            return records
    if model_rejected:
        raise ProjectError('所选模型不支持当前 Codex 登录账户。', 409, code='prompt_optimization_cli_model')
    raise ProjectError('生成请求的提交结果不明。', 502, code='harness_connection_lost')
