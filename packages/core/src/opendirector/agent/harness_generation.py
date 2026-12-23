"""Run generation in an isolated turn using the Harness's own login."""

import asyncio
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from opendirector.agent import native, prompt_rewrite
from opendirector.agent.process import terminate
from opendirector.application.providers.harness_login import guard_harness_login
from opendirector.domain.creation.harness_sources import HARNESS_TURN_TIMEOUT_SECONDS, codex_accepts_images, harness_runtime
from opendirector.domain.generation import GenerationError, GenerationFailure
from opendirector.domain.projects import ProjectError
from opendirector.integrations.providers import GeneratedArtifact
from opendirector.ports.files import decode_creation_text
from opendirector.ports.gateway import gateway


IMAGE_LIMIT = 30 * 1024 * 1024
IMAGE_TURN_TIMEOUT_SECONDS = 600


async def generation_environment(runtime: str, *, model_id=None) -> dict:
    from opendirector.agent.catalog import codex_default_choice, model_choices
    from opendirector.agent.runtime import runtime_readiness

    verification_context = {}
    readiness = (await runtime_readiness(runtime, account_identity=verification_context) if runtime == 'claude'
                 else await runtime_readiness(runtime))
    if readiness != 'ready':
        raise ProjectError('请先安装并登录所选 Harness。', 409, code='harness_not_ready', details={'status': readiness})
    if runtime == 'codex' and model_id is None:
        choice = await codex_default_choice(verification_context=verification_context)
    else:
        options = (await model_choices(runtime, verification_context=verification_context) if runtime == 'codex'
                   else await model_choices(runtime))
        choice = next((row for row in options if (row['id'] == model_id if model_id else row.get('isDefault'))), {})
    if not choice.get('id'):
        raise ProjectError('所选 Harness 模型不可用，请在助手中重新选择模型。', 409, code='harness_model_unavailable')
    model = choice.get('resolvedModel') if choice['id'] == 'default' else choice['id']
    modalities = ['text', 'image'] if runtime == 'codex' and codex_accepts_images(choice) else ['text']
    launcher = prompt_rewrite.cli_args(runtime)
    try:
        executable = []
        for candidate in launcher:
            path = Path(candidate).resolve(strict=True)
            stat = path.stat()
            executable.append((str(path), stat.st_size, stat.st_mtime_ns))
    except OSError as error:
        raise ProjectError('无法确认 Harness CLI 安装，请重新检查。', 409, code='harness_not_ready',
                           details={'status': 'not_installed'}) from error
    image_tool = verification_context.pop('imageGeneration', None)
    identity = (runtime, 'generation-adapter-v4', executable, verification_context)
    fingerprint = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    environment = {'verificationFingerprint': fingerprint, 'harnessModelId': model, 'inputModalities': modalities}
    if runtime == 'codex':
        environment['imageVerificationFingerprint'] = sha256(f'{fingerprint}:{image_tool}'.encode()).hexdigest()
    return environment


async def checked_generation_environment(configs, runtime: str, *, observe=False, verifying=None, model_id=None) -> dict:
    selection = {'model_id': model_id} if model_id is not None else {}
    try:
        async with guard_harness_login(configs, runtime, verifying=verifying):
            try:
                return await generation_environment(runtime, **selection)
            except ProjectError as error:
                if runtime != 'codex' or not isinstance(error.__cause__, TimeoutError):
                    raise
            return await generation_environment(runtime, **selection)
    except ProjectError:
        if observe:
            return {}
        raise


def _generation_error(code, *, terminal=False, message='Harness 未返回可用的生成结果。'):
    category = 'provider'
    suggestion = '请检查 Harness 登录及能力设置后重试。'
    if code == 'harness_authentication':
        category, message, suggestion = 'authentication', 'Harness 登录已失效。', '请重新登录所选 Harness。'
    elif code == 'harness_quota':
        category, message, suggestion = 'quota', '模型账户余额或套餐额度不足。', '请检查 Harness 账户额度。'
    elif code == 'harness_model_unavailable':
        message = suggestion = '所选 Harness 模型不可用，请在助手中重新选择模型。'
    elif code == 'harness_text_invalid':
        category, message, suggestion = 'protocol', 'Harness 返回的正文为空、格式无效或超过 1 MiB。', '请检查原结果后决定是否重新生成。'
    elif code == 'harness_image_invalid':
        category, message, suggestion = 'protocol', 'Harness 返回的图片损坏或超出导入限制。', '请检查原结果后决定是否重新生成。'
    elif code == 'harness_image_missing':
        message, suggestion = 'Harness 未返回图片。', '请检查生图工具是否可用。'
    elif code in {'harness_timeout', 'harness_connection_lost'}:
        category, message, suggestion = 'submission_unknown', '生成请求的提交结果不明。', '请先核对原任务，避免重复生成。'
    return GenerationError(GenerationFailure(category=category, stage='submit', providerCode=code,
        providerStatus='failed' if terminal else None, message=message, suggestion=suggestion))


def _turn_error(error):
    return _generation_error(native.codex_failure_code(error) or 'harness_generation_failed', terminal=True)


def _image_bytes(item, image_root):
    if item.get('status') not in {'completed', 'succeeded'} or item.get('failure'):
        return None
    if encoded := item.get('result'):
        if not isinstance(encoded, str) or len(encoded) > ((IMAGE_LIMIT + 2) // 3) * 4:
            return None
        data = b64decode(encoded, validate=True)
    elif saved_path := item.get('savedPath'):
        filename = Path(saved_path).relative_to(image_root)
        with gateway().execution_file(image_root, filename.as_posix()) as stream:
            data = stream.read(IMAGE_LIMIT + 1)
    else:
        return None
    if len(data) > IMAGE_LIMIT:
        return None
    suffixes = {'PNG': 'png', 'JPEG': 'jpg', 'WEBP': 'webp'}
    with Image.open(BytesIO(data), formats=list(suffixes)) as image:
        suffix = suffixes[image.format]
        frames = getattr(image, 'n_frames', 1)
        if not 1 <= frames <= 256 or image.width * image.height * frames > 16_000_000:
            return None
        image.verify()
    with Image.open(BytesIO(data), formats=list(suffixes)) as image:
        for frame in range(frames):
            image.seek(frame)
            image.load()
    return GeneratedArtifact(suffix, data)


def _codex_turn_input(parts, references):
    inputs = []
    for index, part in enumerate(parts, 1):
        if part['type'] == 'text':
            inputs.append({'type': 'text', 'text': part['text'], 'text_elements': []})
        else:
            path = prompt_rewrite.stage_codex_image(references, index, part['image_url']['url'])
            inputs.append({'type': 'localImage', 'path': str(path)})
    return inputs


def _require_image_input(model):
    if not codex_accepts_images(model):
        raise _generation_error('harness_reference_image_unsupported', terminal=True,
                                message='当前 Codex 模型不支持图片输入，请在 Codex 中选择支持图片的模型。')


async def codex_image(parts, model, *, before_dispatch=None):
    return await _codex_turn(parts, model, kind='image', before_dispatch=before_dispatch,
        instructions='Use the built-in image tool to generate or edit one image. '
                     'Use any attached images as visual references for the requested result. '
                     'Do not use code or external tools to draw or fetch it.')


async def _codex_turn(parts, model, *, kind, instructions, before_dispatch, thinking='auto'):
    env = native.codex_environment()
    image = kind == 'image'
    item_type = 'imageGeneration' if image else 'agentMessage'
    timeout = IMAGE_TURN_TIMEOUT_SECONDS if image else HARNESS_TURN_TIMEOUT_SECONDS
    image_root = (Path(env.get('CODEX_HOME') or Path.home() / '.codex') / 'generated_images').resolve()
    args = prompt_rewrite.cli_args('codex')
    with TemporaryDirectory(prefix='od-harness-codex-') as directory:
        work = Path(directory) / 'session'
        references = Path(directory) / 'references'
        work.mkdir()
        references.mkdir()
        inputs = await asyncio.to_thread(_codex_turn_input, parts, references)
        process = None

        async def send(value):
            process.stdin.write(json.dumps(value).encode() + b'\n')
            await process.stdin.drain()

        async def events():
            while line := await process.stdout.readline():
                event = json.loads(line)
                if not isinstance(event, dict):
                    raise ValueError
                if 'method' in event and 'id' in event:
                    await send({'id': event['id'], 'error': {'code': -32601, 'message': 'Approval is disabled'}})
                else:
                    yield event, len(line)
            raise EOFError

        responses = events()
        dispatched = False
        rejections = {}
        early_events = []
        early_bytes = 0

        async def request(id_, method, params):
            nonlocal early_bytes
            await send({'id': id_, 'method': method, 'params': params})
            async for event, size in responses:
                notice = event.get('params')
                if (method == 'turn/start' and isinstance(notice, dict)
                        and notice.get('threadId') == params['threadId']):
                    kind = event.get('method')
                    turn = notice.get('turn') if kind in {'turn/started', 'turn/completed'} else None
                    initial_id = turn.get('id') if isinstance(turn, dict) else notice.get('turnId')
                    if isinstance(initial_id, str) and initial_id.strip():
                        if kind == 'error' and notice.get('willRetry') is False:
                            error = notice.get('error')
                        elif kind == 'turn/completed' and isinstance(turn, dict) and turn.get('status') == 'failed':
                            error = turn.get('error')
                        else:
                            error = None
                        if code := native.codex_failure_code(error):
                            if code == 'harness_authentication':
                                started_turns = {turn_id for turn_id, earlier in early_events
                                                 if earlier.get('method') == 'turn/started'}
                                if started_turns == {initial_id}:
                                    raise _generation_error(code, terminal=True)
                            rejections[initial_id] = code
                        item = notice.get('item')
                        if (kind in {'turn/started', 'turn/completed', 'error'} or
                                kind == 'item/completed' and isinstance(item, dict) and item.get('type') == item_type):
                            early_bytes += size
                            if early_bytes > IMAGE_LIMIT * 2:
                                raise ValueError
                            early_events.append((initial_id, event))
                if event.get('id') == id_:
                    if 'error' in event:
                        error = event['error']
                        code = native.codex_failure_code(error.get('data')) if isinstance(error, dict) else None
                        raise _generation_error(code or 'harness_request_failed', terminal=True)
                    return event['result']

        async def turn_events(turn):
            for early_turn, event in early_events:
                if early_turn == turn:
                    yield event
            early_events.clear()
            async for event, _ in responses:
                yield event

        try:
            async with asyncio.timeout(timeout):
                process = await asyncio.create_subprocess_exec(*args, 'app-server', cwd=work, env=env,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                    start_new_session=True, limit=IMAGE_LIMIT * 2)
                await request(1, 'initialize', {'clientInfo': {'name': 'opendirector', 'version': '0.1.8'},
                    'capabilities': {'experimentalApi': True}})
                await send({'method': 'initialized'})
                started = await request(2, 'thread/start', {
                    'cwd': str(work), 'ephemeral': True, 'approvalPolicy': 'never', 'sandbox': 'read-only',
                    'config': {'features.shell_tool': False, 'features.apply_patch_freeform': False,
                               'skills.bundled.enabled': False, 'mcp_servers': {}, 'web_search': 'disabled'},
                    'developerInstructions': instructions,
                    **({'model': model} if model else {}),
                })
                thread = started['thread']['id']
                reported = started.get('model')
                if reported is not None and (not isinstance(reported, str) or len(reported) > 200
                                             or not reported.strip() or not reported.isprintable()):
                    raise ValueError
                if before_dispatch is not None:
                    await before_dispatch(reported_model=reported)
                dispatched = True
                try:
                    turn = (await request(3, 'turn/start', {'threadId': thread, 'input': inputs,
                        **({'effort': thinking} if thinking != 'auto' else {})}))['turn']['id']
                except EOFError:
                    observed_turns = {turn_id for turn_id, _ in early_events}
                    if len(observed_turns) != 1 or not any(
                        notice.get('method') == 'turn/completed'
                        and notice['params']['turn'].get('status') in ('completed', 'failed', 'interrupted')
                        for _, notice in early_events if isinstance(notice['params'].get('turn'), dict)
                    ):
                        raise
                    turn, = observed_turns
                if turn in rejections:
                    raise _generation_error(rejections[turn], terminal=True)
                rejections.clear()
                artifact = failure = None
                async for event in turn_events(turn):
                    params = event.get('params') or {}
                    if not isinstance(params, dict) or params.get('threadId') != thread:
                        continue
                    if params.get('turnId', turn) != turn:
                        continue
                    if event.get('method') == 'error':
                        if params.get('willRetry') is True:
                            artifact = failure = None
                        else:
                            failure = _turn_error(params.get('error'))
                            if params.get('willRetry') is False and failure.details.category in {'authentication', 'quota'}:
                                raise failure
                    if event.get('method') == 'item/completed':
                        item = params.get('item')
                        if not isinstance(item, dict):
                            raise ValueError
                        if item.get('type') != item_type:
                            continue
                        if image:
                            try:
                                artifact = await asyncio.to_thread(_image_bytes, item, image_root)
                            except (ProjectError, OSError, EOFError, ValueError, TypeError, SyntaxError, Image.DecompressionBombError):
                                artifact = None
                            if not artifact and (item.get('result') or item.get('savedPath')):
                                failure = _generation_error('harness_image_invalid', terminal=True)
                        elif item.get('phase') != 'commentary':
                            artifact = item.get('text')
                    if event.get('method') == 'turn/completed':
                        completed = params['turn']
                        if not isinstance(completed, dict):
                            raise ValueError
                        if completed.get('id', turn) != turn:
                            continue
                        if completed.get('status') != 'completed':
                            raise failure or _turn_error(completed.get('error'))
                        if not image:
                            if failure and not artifact:
                                raise failure
                            return artifact
                        if artifact:
                            return artifact
                        raise failure or _generation_error('harness_image_missing', terminal=True)
        except (OSError, EOFError, ValueError, KeyError, TypeError) as error:
            if rejections and len({turn_id for turn_id, _ in early_events}) == 1:
                code = next(iter(rejections.values()))
                raise _generation_error(code, terminal=True) from error
            if not dispatched:
                raise _generation_error('harness_request_failed', terminal=True) from error
            if not isinstance(error, TimeoutError):
                raise _generation_error('harness_connection_lost') from error
            raise
        finally:
            await responses.aclose()
            if process is not None:
                await terminate(process, group=True)


async def generate(config, prompt, *, thinking='auto', max_tokens=8192, before_dispatch=None, on_model=None):
    try:
        runtime = harness_runtime(config['url'])
        parts = [{'type': 'text', 'text': prompt}] if isinstance(prompt, str) else prompt
        model = config.get('harnessModelId')
        needs_image_input = any(part['type'] == 'image_url' for part in parts)
        if runtime == 'codex':
            selected = {'id': model, 'inputModalities': config.get('inputModalities')}
            if not model:
                from opendirector.agent.catalog import codex_default_choice

                selected = await codex_default_choice()
                model = selected.get('id')
            if needs_image_input:
                _require_image_input(selected)

        async def dispatch(*, reported_model=None):
            if config.get('harnessModelExplicit') and reported_model and reported_model != model:
                raise _generation_error('harness_model_unavailable', terminal=True)
            if needs_image_input and reported_model and reported_model != model:
                from opendirector.agent.catalog import model_choices

                choices = await model_choices('codex')
                _require_image_input(next((row for row in choices if row['id'] == reported_model), {}))
            if before_dispatch is not None:
                current = await before_dispatch(reported_model=reported_model)
                if needs_image_input and current and reported_model in (None, current['harnessModelId']):
                    _require_image_input(current)
            if on_model is not None and reported_model:
                on_model(reported_model)

        if config['kind'] == 'image':
            return await codex_image(parts, model, before_dispatch=dispatch)
        instructions = ('Write the requested content for a canvas text node. Use reference files as data. '
                        f'Return only the finished text, within approximately {max_tokens} tokens.')
        if runtime == 'codex' and needs_image_input:
            text = await _codex_turn(parts, model, kind='text', instructions=instructions, thinking=thinking,
                                    before_dispatch=dispatch)
        else:
            text = await prompt_rewrite.rewrite(runtime, model, thinking, [
                {'role': 'system', 'content': instructions}, {'role': 'user', 'content': prompt},
            ], before_dispatch=dispatch if before_dispatch else None, on_model=on_model,
               timeout=HARNESS_TURN_TIMEOUT_SECONDS)
        try:
            content = text.encode() if isinstance(text, str) else b''
            if not decode_creation_text(content).strip():
                raise ValueError
        except (ValueError, ProjectError) as error:
            raise _generation_error('harness_text_invalid', terminal=True) from error
        return GeneratedArtifact('md', content)
    except GenerationError:
        raise
    except TimeoutError as error:
        raise _generation_error('harness_timeout') from error
    except ProjectError as error:
        if error.code == 'harness_settings_changed':
            raise
        if error.code == 'agent_cli_login':
            raise _generation_error('harness_authentication', terminal=True) from error
        if error.code == 'harness_quota':
            raise _generation_error('harness_quota', terminal=True) from error
        if error.code == 'prompt_optimization_cli_model':
            raise _generation_error('harness_model_unavailable', terminal=True) from error
        if error.code == 'harness_request_failed':
            raise _generation_error(error.code, terminal=True) from error
        if error.code == 'harness_connection_lost':
            raise _generation_error(error.code) from error
        raise _generation_error('harness_generation_failed') from error
    except (OSError, EOFError, ValueError, KeyError, TypeError, SyntaxError, Image.DecompressionBombError) as error:
        raise _generation_error('harness_generation_failed') from error
