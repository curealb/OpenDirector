"""Submit and recover HappyWan video jobs through the native DashScope API."""
import asyncio
from collections import Counter
from io import BytesIO
import json
import re
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from PIL import Image, UnidentifiedImageError

from opendirector.integrations.downloads import PendingDownload, download_client
from opendirector.domain.providers.happywan import AUDIO_BYTES, IMAGE_BYTES, VIDEO_BYTES, validate_connection, validate_intent
from opendirector.domain.providers import bailian
from opendirector.domain.projects import ProjectError
from opendirector.integrations.generation_errors import protocol_failure, provider_failure, transport_failure
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, auth_headers, trust_environment
from opendirector.integrations.reference_inputs import references, reference_text
from opendirector.integrations.volcengine import _public_result_url, bounded, retry_poll
from opendirector.media.probe import probe, require_ffprobe
from opendirector.ports.execution import report_generation_activity

_LIMITS = {'image': (50, IMAGE_BYTES), 'video': (10, VIDEO_BYTES), 'audio': (10, AUDIO_BYTES)}
_IMAGE_SUFFIXES = {'JPEG': 'jpg', 'PNG': 'png', 'BMP': 'bmp', 'WEBP': 'webp',
                   'TIFF': 'tiff', 'GIF': 'gif', 'HEIF': 'heif', 'HEIC': 'heic'}
_PREFIX = {'image': '图', 'video': '视频', 'audio': '音频'}
_TERMINAL = {'FAILED': 'failed', 'CANCELED': 'cancelled', 'UNKNOWN': 'expired'}
_UPLOAD_BASES = {'cn-beijing': 'https://dashscope.aliyuncs.com/api/v1',
                 'ap-southeast-1': 'https://dashscope-intl.aliyuncs.com/api/v1'}
_TASK_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}')


def _input_error(message):
    return ProjectError(message, 422, code='happywan_media')


def _media_suffix(blob, kind, meta):
    if len(blob) > _LIMITS[kind][1]:
        raise _input_error('HappyWan 参考文件超过单文件大小限制。')
    if kind == 'image':
        try:
            with Image.open(BytesIO(blob)) as image:
                width, height = image.size
                suffix = _IMAGE_SUFFIXES.get(image.format)
                image.verify()
        except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise _input_error('HappyWan 参考图片无法读取。') from None
        if suffix and 240 <= min(width, height) and max(width, height) <= 8000 and max(width, height) <= 8 * min(width, height):
            return suffix, 0
        raise _input_error('HappyWan 图片要求边长 240–8000 像素，长宽比不超过 8:1。')
    facts = probe(blob, '.bin', kind, include_codecs=True, include_container=True)
    seconds = facts['durationSeconds']
    if not 2 <= seconds <= 45.001:
        raise _input_error('HappyWan 参考视频和音频每段须为 2–45 秒，同类总时长最多 45 秒。')
    containers = facts['container'].split(',')
    if kind == 'audio' and ('wav' in containers or 'mp3' in containers):
        return 'wav' if 'wav' in containers else 'mp3', seconds
    if kind == 'video' and 'mp4' in containers:
        width, height = facts['width'], facts['height']
        suffix = 'mov' if facts['majorBrand'] == 'qt' else 'mp4'
        valid_audio = all(codec in {'aac', 'mp3'} or suffix == 'mov' and codec.startswith('pcm_')
                          for codec in facts['audioCodecs'])
        if (facts['codec'] in {'h264', 'hevc'} and valid_audio and 24 <= (facts['frameRate'] or 0) <= 60
                and 240 <= min(width, height) and max(width, height) <= 4096 and max(width, height) <= 8 * min(width, height)):
            return suffix, seconds
    raise _input_error(f'HappyWan 不支持参考文件「{meta["name"]}」的格式、编解码或画面规格。')


class HappyWanVideoGeneration:
    def __init__(self, store, transport=None, poll_interval=15, retry_delays=(.5, 1)):
        self.store, self.transport = store, transport
        self.poll_interval, self.retry_delays = poll_interval, retry_delays

    def validate(self, kind, config):
        validate_connection(config)
        if kind != 'video' or not config.get('apiKey'):
            raise ProjectError('请配置百炼工作空间的 API Key。', 422, code='happywan_connection')
        require_ffprobe()

    def prepare_inputs(self, project_id, task, config, *, complete=True):
        self.validate(task['kind'], config)
        mode = task.get('videoMode', 'first_frame')
        facts, text_context = {}, []
        for blob, meta, kind in references(self.store, project_id, task['referenceIds']):
            identity = str(meta['id'])
            if kind == 'text':
                text_context.append(reference_text(blob))
            elif kind in _LIMITS:
                suffix, duration = _media_suffix(blob, kind, meta)
                facts[identity] = (kind, suffix, duration)
            else:
                raise _input_error('HappyWan 支持图片、视频和音频参考。')
        bindings = task.get('happywanReferences') or task.get('referenceRoles') or [
            {'assetId': key, 'role': 'reference'} for key in facts]
        media, tags, frames = [], {}, set()
        counts, durations = Counter(), Counter()
        for binding in bindings:
            asset_id = binding['assetId']
            if asset_id not in facts:
                continue
            kind, suffix, duration = facts[asset_id]
            role = binding['role']
            if mode == 'first_frame':
                if role == 'reference' and len(facts) == 1:
                    role = 'first_frame'
                if kind != 'image' or role not in {'first_frame', 'last_frame'} or role in frames:
                    raise _input_error('每个首尾帧槽位只接受一张图，且与普通媒体参考互斥。')
                frames.add(role)
            elif role == 'reference':
                role = f'reference_{kind}'
            else:
                raise _input_error('首尾帧槽位需要使用首尾帧模式。')
            counts[kind] += 1
            durations[kind] += duration
            if counts[kind] > _LIMITS[kind][0] or durations[kind] > 45.001:
                raise _input_error('HappyWan 参考数量或同类素材总时长超过限制。')
            tag = f'{_PREFIX[kind]}{counts[kind]}'
            tags[(binding.get('referenceId'), asset_id, binding.get('subjectRole'))] = tag
            tags.setdefault(asset_id, tag)
            media.append((asset_id, role, kind, suffix))
        validate_intent({'videoMode': mode}, [kind for _, _, kind, _ in media], submitting=complete)
        content = task.get('happywanPromptContent', task.get('promptContent'))
        if content is None:
            prompt = task['prompt']
        else:
            prompt = ''.join(part['text'] if part['type'] == 'text' else
                             tags.get((part.get('referenceId'), part['assetId'], part.get('subjectRole')))
                             or tags.get(part['assetId'], part['name']) for part in content)
        if text_context:
            prompt = '\n'.join([prompt, *text_context]).strip()
        if len(prompt) > 25000 or complete and not prompt.strip() and (not media or mode in {'edit', 'extend'}):
            raise ProjectError('请提供有效的 HappyWan 提示词或参考素材。编辑和续写须填写指令，提示词最多 25000 字符。',
                               422, code='happywan_prompt')
        if mode == 'first_frame':
            media.sort(key=lambda item: item[1] == 'last_frame')
        return prompt, media

    def _client(self, config):
        return httpx.AsyncClient(transport=self.transport, event_hooks=MODEL_HTTP_HOOKS,
            trust_env=trust_environment(config['url'], config=config), timeout=httpx.Timeout(240, connect=15),
            follow_redirects=False)

    async def _json(self, client, config, method, path, stage, *, async_headers=None, **kwargs):
        base = bailian.native_api_base(config['url'])
        if path == '/uploads':
            hostname = urlsplit(base).hostname
            if hostname == 'dashscope.aliyuncs.com':
                base = _UPLOAD_BASES['cn-beijing']
            elif hostname == 'dashscope-intl.aliyuncs.com':
                base = _UPLOAD_BASES['ap-southeast-1']
            else:
                region = hostname.split('.')[1]
                base = _UPLOAD_BASES.get(region, base)
        secrets = (config.get('apiKey', ''),)
        try:
            async with client.stream(method, base + path, headers={**auth_headers(config), **(async_headers or {})},
                                     **kwargs) as response:
                body = bytearray()
                async for part in response.aiter_bytes():
                    body.extend(part)
                    if len(body) > 1024 * 1024:
                        raise protocol_failure(stage)
                try:
                    value = json.loads(body)
                except (ValueError, UnicodeError):
                    value = None
                if response.status_code >= 300 or isinstance(value, dict) and value.get('code'):
                    raise provider_failure(value or {}, stage=stage, http_status=response.status_code,
                                           headers=response.headers, secrets=secrets)
                if not isinstance(value, dict):
                    raise protocol_failure(stage)
                return value
        except httpx.TimeoutException:
            raise transport_failure(stage, timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure(stage) from None

    async def _upload(self, client, config, source, suffix, policy):
        filename = f'{uuid4().hex}.{suffix}'
        blob = source[0]
        host = urlsplit(policy['upload_host'])
        if (host.scheme != 'https' or not host.hostname or not host.hostname.endswith('.aliyuncs.com')
                or host.username or host.password or host.port not in {None, 443}):
            raise protocol_failure('prepare')
        key = f'{policy["upload_dir"].rstrip("/")}/{filename}'
        form = {
            'OSSAccessKeyId': policy['oss_access_key_id'], 'Signature': policy['signature'], 'policy': policy['policy'],
            'key': key, 'x-oss-object-acl': policy['x_oss_object_acl'],
            'x-oss-forbid-overwrite': policy['x_oss_forbid_overwrite'], 'success_action_status': '200',
        }
        try:
            async with client.stream('POST', policy['upload_host'], data=form,
                                     files={'file': (filename, blob)}) as response:
                if response.status_code not in {200, 204}:
                    raise provider_failure({}, stage='prepare', http_status=response.status_code)
        except httpx.TimeoutException:
            raise transport_failure('prepare', timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure('prepare') from None
        return f'oss://{key}'

    async def _submit(self, client, config, task):
        prompt, media = await asyncio.to_thread(self.prepare_inputs, task['projectId'], task, config)
        data, headers = {}, {'X-DashScope-Async': 'enable'}
        if prompt:
            data['prompt'] = prompt
        if media:
            policy = (await self._json(client, config, 'GET', '/uploads', 'prepare',
                      params={'action': 'getPolicy', 'model': config['modelId']}))['data']
            urls = {}
            for asset_id, _, _, suffix in media:
                if asset_id not in urls:
                    source = await asyncio.to_thread(lambda: next(references(self.store, task['projectId'], [asset_id])))
                    urls[asset_id] = await self._upload(client, config, source, suffix, policy)
                    del source
            data['media'] = [{'type': role, 'url': urls[asset_id]} for asset_id, role, _, _ in media]
            headers['X-DashScope-OssResourceResolve'] = 'enable'
        return await self._json(client, config, 'POST', '/services/aigc/video-generation/video-synthesis', 'submit',
            async_headers=headers, json={'model': config['modelId'], 'input': data, 'parameters': task['parameters']})

    async def generate(self, config, task, submitted, *, result_ready=None, extra_ready=None):
        stage = 'prepare'
        try:
            async with self._client(config) as client:
                external_id = task.get('externalTaskId')
                if not external_id:
                    value = await self._submit(client, config, task)
                    stage = 'submit'
                    external_id = value['output']['task_id']
                    if not _TASK_ID.fullmatch(external_id) or config['apiKey'] in external_id:
                        raise protocol_failure(stage)
                    request_id = value.get('request_id')
                    if (not isinstance(request_id, str) or not _TASK_ID.fullmatch(request_id)
                            or config['apiKey'] in request_id):
                        request_id = None
                    await submitted(external_id, request_id=request_id)
                stage = 'poll'
                if not _TASK_ID.fullmatch(external_id):
                    raise protocol_failure(stage)
                while True:
                    value = await retry_poll(lambda: self._json(client, config, 'GET', f'/tasks/{external_id}', stage),
                                             self.retry_delays)
                    remote = value['output']
                    if remote['task_id'] != external_id:
                        raise protocol_failure(stage)
                    status = remote['task_status']
                    if status in _TERMINAL:
                        raise provider_failure({**remote, 'request_id': value.get('request_id'), 'status': _TERMINAL[status]},
                                               stage=stage, http_status=200, secrets=(config['apiKey'],))
                    if status == 'SUCCEEDED':
                        suffix = task['parameters'].get('output_format', 'mp4')
                        url = remote['video_url']
                        self._validate_result_url(url)
                        tail = None
                        if task['parameters'].get('return_last_frame') and extra_ready:
                            tail = remote.get('last_frame_url')
                            self._validate_result_url(tail)
                        pending = None
                        if result_ready:
                            pending = await result_ready(suffix, url)
                        if tail is not None:
                            await extra_ready('last_frame', None, None, 'jpg', tail)
                        if isinstance(pending, PendingDownload):
                            return suffix, pending
                        return await self.resume_result(config, suffix, url)
                    if status not in {'PENDING', 'RUNNING'}:
                        raise protocol_failure(stage)
                    report_generation_activity(stage='queued' if status == 'PENDING' else 'running')
                    await asyncio.sleep(self.poll_interval)
        except (ValueError, TypeError, KeyError, AttributeError):
            raise protocol_failure(stage) from None

    @staticmethod
    def _validate_result_url(url):
        if not isinstance(url, str) or len(url) > 16384 or urlsplit(url).scheme != 'https':
            raise protocol_failure('download')

    async def resume_result(self, config, suffix, url):
        self._validate_result_url(url)
        try:
            pinned, headers, extensions = await _public_result_url(url)
            async with download_client(pinned=True, transport=self.transport, event_hooks=MODEL_HTTP_HOOKS,
                    trust_env=trust_environment(config['url'], config=config), timeout=httpx.Timeout(240, connect=15)) as client:
                async with client.stream('GET', pinned, headers=headers, extensions=extensions) as response:
                    return suffix, await bounded(response, stage='download', secrets=(config.get('apiKey', ''),))
        except httpx.TimeoutException:
            raise transport_failure('download', timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure('download') from None

    async def cancel(self, config, external_id):
        if not _TASK_ID.fullmatch(external_id):
            raise protocol_failure('cancel')
        async with self._client(config) as client:
            await self._json(client, config, 'POST', f'/tasks/{external_id}/cancel', 'cancel')
