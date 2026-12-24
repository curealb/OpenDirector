import asyncio
import base64
from io import BytesIO
import json
import re
from urllib.parse import quote, urlsplit

import httpx
from PIL import Image, UnidentifiedImageError

from opendirector.domain.generation import GenerationError
from opendirector.domain.library.assets import MAX_ASSET_BYTES
from opendirector.domain.projects import ProjectError
from opendirector.domain.providers.openrouter import (
    AUDIO_BYTES,
    AUDIO_TYPES,
    IMAGE_BYTES,
    IMAGE_PROFILE,
    IMAGE_TYPES,
    PROMPT_LIMIT,
    REQUEST_BYTES,
    VIDEO_BYTES,
    VIDEO_PROFILE,
    VIDEO_TYPES,
    supports_frame_images,
    validate_image_output,
    validate_model,
    video_parameters,
    wire_resolution,
)
from opendirector.domain.references import project_content
from opendirector.integrations.downloads import PendingDownload, download_client
from opendirector.integrations.generation_errors import checked, protocol_failure, provider_failure, transport_failure
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, auth_headers, trust_environment
from opendirector.integrations.reference_inputs import data_uri, image_type, reference_text, references, request_size
from opendirector.integrations.volcengine import VolcengineGeneration, bounded, endpoint
from opendirector.media.probe import require_ffprobe
from opendirector.ports.execution import report_generation_activity


def _is_openrouter_host(hostname):
    host = (hostname or '').lower().rstrip('.')
    return host == 'openrouter.ai' or host.endswith('.openrouter.ai')


def _is_trusted_origin(url, config):
    if not isinstance(url, str) or not url:
        return False
    base = urlsplit(config['url'])
    target = urlsplit(url)
    if target.username or target.password or target.fragment or not target.hostname:
        return False
    try:
        target.port
    except ValueError:
        return False
    if (base.scheme, base.netloc) == (target.scheme, target.netloc):
        return True
    return (
        target.scheme == 'https'
        and target.port in {None, 443}
        and _is_openrouter_host(base.hostname)
        and _is_openrouter_host(target.hostname)
    )


def _safe_url(url, config, stage, *, require_trusted=False):
    if not isinstance(url, str) or len(url) > 16384 or (config.get('apiKey') and config['apiKey'] in url):
        raise protocol_failure(stage)
    target = urlsplit(url)
    if target.scheme not in {'http', 'https'} or not target.hostname or target.username or target.password or target.fragment:
        raise protocol_failure(stage)
    target.port
    trusted = _is_trusted_origin(url, config)
    if require_trusted and not trusted:
        raise protocol_failure(stage)
    if not trusted and target.scheme != 'https':
        raise protocol_failure(stage)
    return url


def is_credential_free_result_url(url, config):
    try:
        _safe_url(url, config, 'download')
    except (GenerationError, ValueError, TypeError):
        return False
    return not _is_trusted_origin(url, config)


def _task_id(value, config, stage):
    if (
        not isinstance(value, str)
        or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}', value)
        or (config.get('apiKey') and config['apiKey'] in value)
    ):
        raise protocol_failure(stage)
    return value


def _image_suffix(data, stage='submit'):
    if len(data) > MAX_ASSET_BYTES:
        raise ProjectError('生成图片超过 50 MB。', 413)
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if data.startswith(b'\xff\xd8'):
        return 'jpg'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'webp'
    if data.startswith((b'GIF87a', b'GIF89a')):
        return 'gif'
    raise protocol_failure(stage)


def _suffix_from_media_type(value):
    return {'image/jpeg': 'jpg', 'image/jpg': 'jpg', 'image/webp': 'webp', 'image/gif': 'gif'}.get(
        str(value or '').strip().lower(), 'png'
    )


def _decode_data_uri(value, stage='submit'):
    if not isinstance(value, str) or not value.startswith('data:image/') or ';base64,' not in value:
        raise protocol_failure(stage)
    encoded = value.split(';base64,', 1)[1]
    raw = base64.b64decode(encoded, validate=True)
    return _image_suffix(raw, stage), raw


class OpenRouterGeneration(VolcengineGeneration):
    def validate(self, kind, config):
        validate_model({**config, 'kind': kind})
        if kind == 'video':
            require_ffprobe()

    def _validated_image(self, blob):
        mime = image_type(blob)
        try:
            if mime not in IMAGE_TYPES or len(blob) > IMAGE_BYTES:
                raise ValueError('image')
            with Image.open(BytesIO(blob)) as image:
                image.verify()
            with Image.open(BytesIO(blob)) as image:
                image.load()
        except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise ProjectError('OpenRouter 参考图片须为有效的 PNG、JPEG、WebP 或 GIF，单张不超过 20 MB。',
                               422, code='openrouter_image') from None
        return mime

    def _combine_prompt(self, task, texts):
        prompt = project_content(task['promptContent'])[0] if task.get('promptContent') is not None else task['prompt']
        return prompt + ''.join('\n' + text for text in texts) if prompt.strip() else '\n'.join(texts)

    def prepare_inputs(self, project_id, task, config, *, complete=True):
        self.validate(task['kind'], config)
        source = {str(meta['id']): (blob, meta, kind) for blob, meta, kind in references(self.store, project_id, task['referenceIds'])}
        bindings = task.get('referenceRoles') or [{'assetId': key, 'role': 'reference'} for key in source]
        if task['kind'] == 'image':
            images, manifest, texts = [], [], []
            for binding in bindings:
                key = str(binding['assetId'])
                blob, meta, kind = source[key]
                if kind == 'text':
                    texts.append(reference_text(blob))
                    manifest.append({'assetId': key, 'fingerprint': meta['fingerprint'], 'kind': kind, 'role': 'text', 'transmission': 'content'})
                    continue
                if kind != 'image':
                    raise ProjectError('OpenRouter 图片模型仅支持文本和图片参考。', 422, code='openrouter_media')
                mime = self._validated_image(blob)
                images.append(data_uri(blob, mime))
                manifest.append({'assetId': key, 'fingerprint': meta['fingerprint'], 'kind': kind, 'role': 'reference', 'transmission': 'content'})
            if len(images) > 10:
                raise ProjectError('OpenRouter 图片模型最多支持 10 张参考图片。', 422, code='openrouter_media')
            prompt = self._combine_prompt(task, texts)
            if len(prompt) > PROMPT_LIMIT or (complete and not prompt.strip()):
                raise ProjectError('OpenRouter 提示词不能为空，且最多 20,000 字符。', 422, code='openrouter_prompt')
            request_size({'prompt': prompt, 'images': images}, REQUEST_BYTES - 4096)
            return {'profile': IMAGE_PROFILE, 'prompt': prompt, 'images': images, 'references': manifest}

        mode = task.get('videoMode', 'first_frame')
        if mode not in {'first_frame', 'reference'}:
            raise ProjectError('OpenRouter 视频支持文生视频、首尾帧和参考模式。', 422, code='openrouter_parameters')
        media_items, manifest, texts = [], [], []
        counts = {'image': 0, 'video': 0, 'audio': 0}
        for binding in bindings:
            key = str(binding['assetId'])
            blob, meta, kind = source[key]
            if kind == 'text':
                texts.append(reference_text(blob))
                manifest.append({'assetId': key, 'fingerprint': meta['fingerprint'], 'kind': kind, 'role': 'text', 'transmission': 'content'})
                continue
            role = binding.get('role', 'reference')
            if kind == 'image':
                mime = self._validated_image(blob)
            elif kind == 'video':
                mime = meta.get('type')
                if mime not in VIDEO_TYPES or len(blob) > VIDEO_BYTES:
                    raise ProjectError('OpenRouter 参考视频须为 MP4、MOV 或 WebM，单个不超过 50 MB。', 422, code='openrouter_media')
            elif kind == 'audio':
                mime = meta.get('type')
                if mime not in AUDIO_TYPES or len(blob) > AUDIO_BYTES:
                    raise ProjectError('OpenRouter 参考音频须为 MP3、WAV、M4A、OGG 或 FLAC，单个不超过 15 MB。', 422, code='openrouter_media')
            else:
                raise ProjectError('OpenRouter 视频支持文本、图片、视频和音频参考。', 422, code='openrouter_media')
            counts[kind] += 1
            media_items.append({'assetId': key, 'fingerprint': meta['fingerprint'], 'kind': kind, 'role': role, 'uri': data_uri(blob, mime)})
        if counts['image'] > 20 or counts['video'] > 5 or counts['audio'] > 5:
            raise ProjectError('OpenRouter 视频最多支持 20 张图片、5 段视频和 5 段音频参考。', 422, code='openrouter_media')
        frames, input_references = [], []
        if mode == 'first_frame':
            if media_items:
                if not supports_frame_images(config['modelId']):
                    raise ProjectError('当前 OpenRouter 视频模型不支持首尾帧槽位，请切换为参考模式。', 422, code='openrouter_frames')
                slots = {}
                for item in media_items:
                    if item['kind'] != 'image':
                        raise ProjectError('首尾帧模式仅支持图片；视频和音频请切换为参考模式。', 422, code='openrouter_frames')
                    role = 'first_frame' if item['role'] == 'reference' and len(media_items) == 1 else item['role']
                    if role not in {'first_frame', 'last_frame'} or role in slots:
                        raise ProjectError('每个首尾帧槽位只能使用一张图片，尾帧必须搭配首帧。', 422, code='openrouter_frames')
                    slots[role] = item['uri']
                    manifest.append({'assetId': item['assetId'], 'fingerprint': item['fingerprint'], 'kind': item['kind'], 'role': role, 'transmission': 'content'})
                if 'first_frame' not in slots:
                    raise ProjectError('每个首尾帧槽位只能使用一张图片，尾帧必须搭配首帧。', 422, code='openrouter_frames')
                for role in ('first_frame', 'last_frame'):
                    if role in slots:
                        frames.append({'type': 'image_url', 'image_url': {'url': slots[role]}, 'frame_type': role})
        else:
            for item in media_items:
                if item['role'] in {'first_frame', 'last_frame'}:
                    raise ProjectError('首尾帧槽位仅用于首尾帧模式；参考模式请使用普通参考。', 422, code='openrouter_frames')
                ref_type = {'image': 'image_url', 'video': 'video_url', 'audio': 'audio_url'}[item['kind']]
                input_references.append({'type': ref_type, ref_type: {'url': item['uri']}})
                manifest.append({'assetId': item['assetId'], 'fingerprint': item['fingerprint'], 'kind': item['kind'], 'role': 'reference', 'transmission': 'content'})
        prompt = self._combine_prompt(task, texts)
        if len(prompt) > PROMPT_LIMIT or (complete and not prompt.strip()):
            raise ProjectError('OpenRouter 提示词不能为空，且最多 20,000 字符。', 422, code='openrouter_prompt')
        request_size({'prompt': prompt, 'frame_images': frames, 'input_references': input_references}, REQUEST_BYTES - 4096)
        return {
            'profile': VIDEO_PROFILE,
            'prompt': prompt,
            'frames': frames,
            'input_references': input_references,
            'references': manifest,
        }

    def image_payload(self, config, task, prepared):
        params = task['parameters']
        validate_image_output(params.get('aspect_ratio'), params.get('size', 'auto'))
        payload = {
            'model': config['modelId'],
            'prompt': prepared['prompt'],
            'n': 1,
            'output_format': params.get('output_format', 'png'),
            'response_format': params.get('response_format', 'url'),
        }
        if params.get('aspect_ratio'):
            payload['aspect_ratio'] = params['aspect_ratio']
        if prepared['images']:
            payload['input_references'] = [{'type': 'image_url', 'image_url': {'url': uri}} for uri in prepared['images']]
        request_size(payload, REQUEST_BYTES)
        return payload

    def video_payload(self, config, task, prepared):
        frozen = task['parameters']
        intent = {
            'videoMode': task.get('videoMode', 'first_frame'),
            'durationSeconds': frozen.get('duration'),
            'resolution': frozen.get('resolution', 'auto'),
            'aspectRatio': None if frozen.get('ratio') in (None, 'adaptive') else frozen.get('ratio'),
            'generateAudio': frozen.get('generate_audio', True),
        }
        normalized = video_parameters(config, intent)
        payload = {
            'model': config['modelId'],
            'prompt': prepared['prompt'],
            'duration': normalized['duration'],
            'resolution': wire_resolution(normalized['resolution']),
            'generate_audio': normalized['generate_audio'],
        }
        if normalized['ratio'] != 'adaptive':
            payload['aspect_ratio'] = normalized['ratio']
        if prepared['frames']:
            payload['frame_images'] = prepared['frames']
        if prepared['input_references']:
            payload['input_references'] = prepared['input_references']
        request_size(payload, REQUEST_BYTES)
        return payload

    async def _json(self, client, config, method, url, stage, *, limit=1024 * 1024, **kwargs):
        secrets = (config.get('apiKey', ''),)
        try:
            async with client.stream(method, url, headers=auth_headers(config), **kwargs) as response:
                await checked(response, stage=stage, secrets=secrets)
                value = json.loads(await bounded(response, stage=stage, secrets=secrets, limit=limit))
                if not isinstance(value, dict):
                    raise protocol_failure(stage)
                if value.get('error'):
                    raise provider_failure(value, stage=stage, http_status=response.status_code, secrets=secrets)
                return value
        except httpx.TimeoutException:
            raise transport_failure(stage, timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure(stage) from None
        except (ValueError, TypeError):
            raise protocol_failure(stage) from None

    async def _generate_image(self, config, task, *, result_ready=None, recovery_cache=None):
        stage = 'submit'
        try:
            prepared = await asyncio.to_thread(self.prepare_inputs, task['projectId'], task, config)
            payload = self.image_payload(config, task, prepared)
            response_limit = 4 * ((MAX_ASSET_BYTES + 2) // 3) + 64 * 1024
            async with httpx.AsyncClient(
                event_hooks=MODEL_HTTP_HOOKS,
                transport=self.transport,
                trust_env=trust_environment(config['url'], config=config),
                timeout=httpx.Timeout(240, connect=15),
                follow_redirects=False,
            ) as client:
                value = await self._json(
                    client,
                    config,
                    'POST',
                    endpoint(config['url'], '/images'),
                    stage,
                    limit=response_limit,
                    json=payload,
                )
            items = value.get('data')
            if not isinstance(items, list) or not items or not isinstance(items[0], dict):
                raise protocol_failure(stage)
            first = items[0]
            if first.get('b64_json'):
                raw = base64.b64decode(first['b64_json'], validate=True)
                return _image_suffix(raw, stage), raw
            url = first.get('url')
            if isinstance(url, str) and url.startswith('data:image/'):
                return _decode_data_uri(url, stage)
            stage = 'download'
            _safe_url(url, config, stage)
            suffix = _suffix_from_media_type(first.get('media_type'))
            if result_ready:
                await result_ready(suffix, url)
            return await self.resume_result(config, suffix, url, recovery_cache=recovery_cache)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise protocol_failure(stage) from None

    def _completed_video_url(self, value, external_id, config):
        signed = value.get('urls')
        if isinstance(signed, list):
            for candidate in signed:
                if isinstance(candidate, str) and candidate.strip():
                    return _safe_url(candidate.strip(), config, 'download')
        unsigned = value.get('unsigned_urls')
        if isinstance(unsigned, list):
            for candidate in unsigned:
                if isinstance(candidate, str) and candidate.strip():
                    return _safe_url(candidate.strip(), config, 'download', require_trusted=True)
        return endpoint(config['url'], '/videos') + '/' + quote(external_id, safe='') + '/content'

    async def _generate_video(self, config, task, submitted, *, result_ready=None, recovery_cache=None):
        stage = 'submit'
        secrets = (config.get('apiKey', ''),)
        try:
            record = await asyncio.to_thread(recovery_cache.submission) if recovery_cache is not None else None
            external_id = task.get('externalTaskId')
            polling_url = None
            if not external_id and isinstance(record, dict) and record.get('external_id'):
                external_id = _task_id(record['external_id'], config, 'poll')
                await submitted(external_id)
                if record.get('polling_url'):
                    polling_url = _safe_url(record['polling_url'], config, 'poll', require_trusted=True)
            async with httpx.AsyncClient(
                event_hooks=MODEL_HTTP_HOOKS,
                transport=self.transport,
                trust_env=trust_environment(config['url'], config=config),
                timeout=httpx.Timeout(240, connect=15),
                follow_redirects=False,
            ) as client:
                if not external_id:
                    prepared = await asyncio.to_thread(self.prepare_inputs, task['projectId'], task, config)
                    value = await self._json(
                        client,
                        config,
                        'POST',
                        endpoint(config['url'], '/videos'),
                        stage,
                        json=self.video_payload(config, task, prepared),
                    )
                    external_id = _task_id(value.get('id'), config, stage)
                    raw_poll = value.get('polling_url')
                    poll_error = None
                    if raw_poll is not None and raw_poll != '':
                        try:
                            polling_url = _safe_url(raw_poll, config, 'poll', require_trusted=True)
                        except GenerationError as error:
                            poll_error = error
                        except (ValueError, TypeError):
                            poll_error = protocol_failure('poll')
                    else:
                        polling_url = endpoint(config['url'], '/videos') + '/' + quote(external_id, safe='')
                    if recovery_cache is not None:
                        cached = {'external_id': external_id}
                        if polling_url:
                            cached['polling_url'] = polling_url
                        await asyncio.to_thread(recovery_cache.save_submission, cached)
                    await submitted(external_id)
                    if poll_error is not None:
                        raise poll_error
                stage = 'poll'
                _task_id(external_id, config, stage)
                if polling_url is None:
                    if isinstance(record, dict) and record.get('external_id') == external_id and record.get('polling_url'):
                        polling_url = _safe_url(record['polling_url'], config, stage, require_trusted=True)
                    else:
                        polling_url = endpoint(config['url'], '/videos') + '/' + quote(external_id, safe='')
                while True:
                    value = await self._retry_read(lambda: self._json(client, config, 'GET', polling_url, stage))
                    if value.get('id') is not None and value.get('id') != external_id:
                        raise protocol_failure(stage)
                    status = str(value.get('status') or '').lower()
                    if status == 'completed':
                        url = self._completed_video_url(value, external_id, config)
                        if result_ready:
                            pending = await result_ready('mp4', url)
                            if isinstance(pending, PendingDownload):
                                return 'mp4', pending
                        stage = 'download'
                        return await self.resume_result(config, 'mp4', url)
                    if status in {'failed', 'cancelled', 'canceled', 'expired'}:
                        normalized = 'cancelled' if status == 'canceled' else status
                        raise provider_failure(
                            {**value, 'status': normalized},
                            stage=stage,
                            http_status=200,
                            secrets=secrets,
                            expected_task_id=external_id,
                        )
                    if status not in {'pending', 'queued', 'in_progress', 'processing', 'running'}:
                        raise protocol_failure(stage)
                    report_generation_activity(stage='queued' if status in {'pending', 'queued'} else 'running')
                    await asyncio.sleep(self.poll_interval)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise protocol_failure(stage) from None

    async def generate(self, config, task, submitted, *, result_ready=None, recovery_cache=None):
        self.validate(task['kind'], config)
        if task['kind'] == 'image':
            return await self._generate_image(config, task, result_ready=result_ready, recovery_cache=recovery_cache)
        return await self._generate_video(config, task, submitted, result_ready=result_ready, recovery_cache=recovery_cache)

    async def resume_result(self, config, suffix, url, *, recovery_cache=None):
        try:
            _safe_url(url, config, 'download')
        except (ValueError, TypeError):
            raise protocol_failure('download') from None
        if not _is_trusted_origin(url, config):
            suffix, data = await super().resume_result(config, suffix, url, public_only=True)
        else:
            secrets = (config.get('apiKey', ''),)
            redirect_target = None
            try:
                async with download_client(
                    pinned=False,
                    event_hooks=MODEL_HTTP_HOOKS,
                    transport=self.transport,
                    trust_env=trust_environment(url, config=config),
                    timeout=httpx.Timeout(240, connect=15),
                ) as client:
                    async def fetch():
                        current = url
                        for _ in range(6):
                            async with client.stream('GET', current, headers=auth_headers(config), follow_redirects=False) as response:
                                if response.is_redirect:
                                    location = response.headers.get('location')
                                    if not location:
                                        raise protocol_failure('download')
                                    next_url = str(httpx.URL(current).join(location))
                                    _safe_url(next_url, config, 'download')
                                    if _is_trusted_origin(next_url, config):
                                        current = next_url
                                        continue
                                    return None, next_url
                                return await bounded(response, stage='download', secrets=secrets), None
                        raise protocol_failure('download')
                    data, redirect_target = await self._retry_read(fetch)
            except httpx.TimeoutException:
                raise transport_failure('download', timeout=True) from None
            except httpx.HTTPError:
                raise transport_failure('download') from None
            except (httpx.InvalidURL, ValueError, TypeError):
                raise protocol_failure('download') from None
            if redirect_target is not None:
                suffix, data = await super().resume_result(config, suffix, redirect_target, public_only=True)
        if suffix in {'png', 'jpg', 'jpeg', 'webp', 'gif'} and isinstance(data, bytes):
            detected = _image_suffix(data, 'download')
            if recovery_cache is not None and detected != suffix:
                metadata = await asyncio.to_thread(recovery_cache.metadata)
                if metadata and metadata.get('url') == url and not (recovery_cache.directory / 'output').exists():
                    await asyncio.to_thread(recovery_cache.locator, detected, url)
            return detected, data
        return suffix, data

    async def cancel(self, config, external_id):
        raise ProjectError('OpenRouter 暂不提供统一的视频远端取消接口；任务可能继续执行并计费。', 409, code='openrouter_video_cancel')
