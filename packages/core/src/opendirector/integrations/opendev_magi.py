"""Sand AI and OpenDev MAGI-2 creation, polling and credential-free result download."""
import asyncio
import json
import math
from collections import Counter
from io import BytesIO
from PIL import Image, UnidentifiedImageError
from urllib.parse import quote

import httpx

from opendirector.integrations.downloads import PendingDownload
from opendirector.domain.providers import opendev_magi
from opendirector.domain.projects import ProjectError
from opendirector.integrations.generation_errors import protocol_failure, provider_failure, transport_failure
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, auth_headers, trust_environment
from opendirector.integrations.reference_inputs import generation_references, references, image_type, reference_text
from opendirector.integrations.nextlabs_upload import upload_reference
from opendirector.integrations.volcengine import VolcengineGeneration, bounded
from opendirector.domain.input_rules import input_rules
from opendirector.domain.references import project_content
from opendirector.media.image_normalize import normalize_reference_image
from opendirector.media.probe import probe, require_ffprobe
from opendirector.ports.execution import report_generation_activity


ENDPOINT = opendev_magi.BASE + '/miga/v2/generations'
PENDING = {'submitted', 'created', 'pending', 'queued', 'queueing', 'in_progress', 'processing', 'running', 'generating'}
FAILURES = {'failed': 'failed', 'canceled': 'cancelled', 'cancelled': 'cancelled', 'expired': 'expired'}


class MagiGeneration(VolcengineGeneration):
    async def generate(self, config, task, submitted, *, result_ready=None, recovery_cache=None):
        self.validate(task['kind'], config)
        parameters = task['parameters']
        frames = parameters.get('arkFrames')
        sand = config['protocol'] == opendev_magi.SAND_PROTOCOL
        ark = sand and (not task.get('externalTaskId') or parameters.get('sandApi') == 'ark' or bool(frames))
        endpoint = opendev_magi.SAND_BASE + '/compatible/ark/api/v3/contents/generations/tasks' if ark else self.endpoint
        secrets = (config['apiKey'], config.get('nextLabsToken', ''))
        stage = 'poll' if task.get('externalTaskId') else 'prepare'
        try:
            async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport,
                    trust_env=trust_environment(endpoint, config=config), timeout=httpx.Timeout(240, connect=15),
                    follow_redirects=False) as client:
                async def request(method, url, **kwargs):
                    async with client.stream(method, url, headers=auth_headers(config),
                            extensions={'model_secrets': secrets}, **kwargs) as response:
                        result = json.loads(await bounded(response, stage=stage, secrets=secrets))
                        if not isinstance(result, dict):
                            raise protocol_failure(stage)
                        return result

                external_id = task.get('externalTaskId')
                if not external_id:
                    prepared = await asyncio.to_thread(self.prepare_inputs, task['projectId'], task, config)
                    record = await asyncio.to_thread(recovery_cache.submission) if recovery_cache else None
                    if record is None:
                        record = {'key': task['id'], 'uploads': {}, 'submissionStarted': False}
                    if record.get('key') != task['id'] or record.get('submissionStarted'):
                        raise protocol_failure('submit')
                    if prepared.get('frames') != frames:
                        raise protocol_failure('prepare')
                    local_parts = []
                    for item in prepared['media']:
                        data, meta, _ = await asyncio.to_thread(next, references(self.store, task['projectId'], [item['assetId']]))
                        if meta['fingerprint'] != item['fingerprint']:
                            raise ProjectError('参考素材已变化，请重新核对后提交。', 409, code='higgsfield_reference_changed')
                        local_parts.append(await self.local_part(request, config, data, item, recovery_cache, record))
                    if ark:
                        payload = _ark_payload(prepared, local_parts, parameters)
                    else:
                        parts = [{'type': 'text', 'text': prepared['prompt']}, *local_parts]
                        for link in parameters['referenceMediaUrls']:
                            kind = link['kind']
                            parts.append({'type': 'reference_' + kind, kind: {'url': link['url']}})
                        payload = {'model': opendev_magi.MODEL, 'parts': parts, 'duration': parameters['duration'],
                                   'resolution': parameters['resolution'].lower(), 'aspectRatio': parameters['ratio'],
                                   'generateAudio': parameters['generate_audio']}
                    if recovery_cache:
                        record.update(payload=payload, submissionStarted=True)
                        await asyncio.to_thread(recovery_cache.save_submission, record)
                    stage = 'submit'
                    result = await request('POST', endpoint, json=payload)
                    external_id = self.submission_id(result)
                    await submitted(external_id)
                stage = 'poll'
                task_url = endpoint + '/' + quote(external_id, safe='')
                while True:
                    value = await self._retry_read(lambda: request('GET', task_url))
                    if value.get('id', None if sand else external_id) != external_id:
                        raise protocol_failure(stage)
                    status = value.get('status')
                    if status == 'succeeded':
                        stage = 'download'
                        url = value['content']['video_url'] if ark else value['output']['videoUrl']
                        if not opendev_magi.public_https_url(url):
                            raise protocol_failure(stage)
                        if result_ready:
                            pending = await result_ready('mp4', url)
                            if isinstance(pending, PendingDownload):
                                return 'mp4', pending
                        return await self.resume_result(config, 'mp4', url)
                    if status in FAILURES:
                        raise provider_failure({**value, 'status': FAILURES[status]}, stage=stage,
                                               http_status=200, secrets=secrets)
                    if status not in PENDING:
                        raise protocol_failure(stage)
                    report_generation_activity(stage='queued' if status in {'submitted', 'created', 'pending', 'queued', 'queueing'} else 'running')
                    await asyncio.sleep(self.poll_interval)
        except httpx.TimeoutException:
            raise transport_failure(stage, timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure(stage) from None
        except (ValueError, TypeError, KeyError, AttributeError):
            raise protocol_failure(stage) from None

    async def resume_result(self, config, suffix, url):
        if not opendev_magi.public_https_url(url):
            raise protocol_failure('download')
        return await super().resume_result(config, suffix, url, public_only=True)

    async def cancel(self, config, external_id):
        raise protocol_failure('cancel')


class OpenDevMagiGeneration(MagiGeneration):
    endpoint = ENDPOINT

    def submission_id(self, result):
        external_id = result.get('id')
        if not isinstance(external_id, str) or not external_id.strip() or len(external_id) > 200:
            raise protocol_failure('submit')
        return external_id

    async def local_part(self, request, config, data, item, cache, record):
        url = await upload_reference(config, data, item['mimeType'], transport=self.transport,
            cache=cache, record=record, asset_id=item['assetId'])
        return {'type': 'reference_image', 'image': {'url': url}}

    def validate(self, kind, config):
        opendev_magi.validate_model({**config, 'kind': kind})
        if not config.get('apiKey'):
            raise ProjectError('请填写 OpenDev API Key。', 422, code='opendev_magi_key')
        require_ffprobe()

    def prepare_inputs(self, project_id, task, config, *, complete=True):
        prepared = generation_references(self.store, {**task, 'projectId': project_id}, config, complete=complete)
        prompt = prepared['prompt']
        if complete and (not prompt.strip() or len(prompt) > opendev_magi.PROMPT_LIMIT):
            raise ProjectError('请填写 MAGI-2 提示词，最多 15,000 字。', 422, code='opendev_magi_prompt')
        media = []
        for data, meta, kind in references(self.store, project_id, task['referenceIds']):
            if kind == 'text':
                continue
            if kind != 'image' or not config.get('nextLabsToken'):
                raise ProjectError('本地图片需在模型服务中配置 NextLabs 上传令牌；视频和音频参考请使用公网链接。', 422,
                                   code='opendev_magi_local_reference')
            mime = image_type(data)
            try:
                with Image.open(BytesIO(data)) as image:
                    image.verify()
            except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
                mime = None
            if mime is None or len(data) > 30_000_000:
                raise ProjectError('图片需为有效的 JPEG、PNG、WebP 或 GIF，单张小于 30 MB。', 422, code='higgsfield_image')
            media.append({'assetId': str(meta['id']), 'fingerprint': meta['fingerprint'], 'mimeType': mime})
        links = task.get('parameters', {}).get('referenceMediaUrls', [])
        if len(media) + sum(link['kind'] == 'image' for link in links) > 10:
            raise ProjectError('图片参考（本地图片与链接合计）最多 10 张。', 422, code='opendev_magi_reference_count')
        return {'profile': opendev_magi.PROFILE, 'references': prepared['manifest'], 'prompt': prompt, 'media': media}


_EXTENSIONS = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/gif': 'gif',
               'video/mp4': 'mp4', 'video/quicktime': 'mov', 'audio/mpeg': 'mp3',
               'audio/wav': 'wav', 'audio/x-wav': 'wav'}


def _sand_id(value, stage):
    if not (isinstance(value, str) and value.isascii() and value.isdecimal() and not value.startswith('0')
            and len(value) <= 19 and int(value) < 2**63):
        raise protocol_failure(stage)
    return value


def _media_error():
    return ProjectError('请检查 Sand AI 参考素材的格式和尺寸，支持 JPEG、PNG、WebP、GIF、MP4、MOV、WAV 和 MP3。',
                        422, code='sandai_media')


def _sand_image(data, mime):
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            short, long = sorted(image.size)
            if short < 16 or long > 100 * short:
                raise _media_error()
            image.verify()
        if long <= 10000 and short * long <= 16_000_000:
            return data, mime
        edge = min(10000, math.floor(math.sqrt((16_000_000 - 10000) * long / short)))
        normalized = normalize_reference_image(data, mime, width, height, {'min': 16, 'max': edge},
                                               max_bytes=29_999_999)
        if not normalized or normalized.width * normalized.height > 16_000_000:
            raise _media_error()
        return normalized.data, normalized.mime
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise _media_error() from None


def _sand_media(data, meta, kind, rules, totals):
    mime = image_type(data) if kind == 'image' else meta['type']
    if mime not in _EXTENSIONS or not mime.startswith(kind + '/'):
        raise _media_error()
    if kind == 'image':
        if len(data) > rules['imageBytes']:
            raise _media_error()
        _sand_image(data, mime)
    else:
        if len(data) > rules[kind + 'Bytes']:
            raise ProjectError('参考视频单个不能超过 200 MB，音频单个不能超过 15 MB。', 422, code='higgsfield_media_size')
        suffix = _EXTENSIONS[mime]
        facts = probe(data, '.' + suffix, kind, include_codecs=True, include_container=True)
        if kind == 'video':
            if (facts['codec'] not in {'h264', 'hevc'} or suffix not in facts['container'].split(',')
                    or any(c not in {'aac', 'mp3'} and not (suffix == 'mov' and c.startswith('pcm_'))
                           for c in facts['audioCodecs'])):
                raise _media_error()
        elif facts['container'] != suffix:
            raise _media_error()
        totals[kind] += facts['durationMs']
        if facts['durationMs'] < 2000 or totals[kind] > 30000:
            raise ProjectError('参考视频和音频每段须为 2–30 秒，同类素材总时长不能超过 30 秒。', 422, code='higgsfield_duration')
    return mime


def _ark_payload(prepared, parts, parameters):
    content = [{'type': 'text', 'text': prepared['prompt']}] if prepared['prompt'].strip() else []
    if prepared['frames']:
        uploaded = {item['assetId']: part['image']['assetId']
                    for item, part in zip(prepared['media'], parts, strict=True)}
        for role in ('first_frame', 'last_frame'):
            if asset := prepared['frames'].get(role):
                content.append({'type': 'image_url', 'role': role, 'image_url': {'url': 'asset://' + uploaded[asset]}})
    else:
        media = [(item['kind'], 'asset://' + part[item['kind']]['assetId'])
                 for item, part in zip(prepared['media'], parts, strict=True)]
        media.extend((link['kind'], link['url']) for link in parameters['referenceMediaUrls'])
        for kind, url in media:
            field = kind + '_url'
            content.append({'type': field, 'role': 'reference_' + kind, field: {'url': url}})
    return {'model': opendev_magi.MODEL, 'content': content, 'duration': parameters['duration'],
            'resolution': parameters['resolution'].lower(), 'ratio': parameters['ratio'],
            'generate_audio': parameters['generate_audio']}


class SandMagiGeneration(MagiGeneration):
    endpoint = opendev_magi.SAND_BASE + '/v2/generations'

    def validate(self, kind, config):
        opendev_magi.validate_model({**config, 'kind': kind})
        if not config.get('apiKey'):
            raise ProjectError('请填写 Sand AI API Key。', 422, code='sandai_key')
        require_ffprobe()

    def submission_id(self, result):
        return _sand_id(result.get('id'), 'submit')

    def prepare_inputs(self, project_id, task, config, *, complete=True):
        rules = input_rules(config)
        media, manifest, texts = [], [], {}
        totals = {'video': 0, 'audio': 0}
        for data, meta, kind in references(self.store, project_id, task['referenceIds']):
            item = dict(assetId=str(meta['id']), fingerprint=meta['fingerprint'], kind=kind)
            frozen = (task.get('inputSnapshot') or {}).get('references', {}).get(item['assetId'])
            if frozen and frozen != item['fingerprint']:
                raise ProjectError('参考素材已变化，请重新核对后提交。', 409, code='higgsfield_reference_changed')
            manifest.append(dict(item, transmission='content'))
            if kind == 'text':
                texts[item['assetId']] = reference_text(data)
            else:
                media.append(dict(item, mimeType=_sand_media(data, meta, kind, rules, totals)))
        links = task.get('parameters', {}).get('referenceMediaUrls', [])
        opendev_magi.validate_sand_counts([item['kind'] for item in media], links)
        opendev_magi.validate_reference_urls(links)
        bindings = task.get('referenceRoles') or []
        frames = opendev_magi.sand_frames(task.get('videoMode', 'first_frame'), [
            (item['assetId'], item['kind'], role) for item in media
            for role in ([r['role'] for r in bindings if r['assetId'] == item['assetId']] or ['reference'])
        ], links)
        labels = {}
        if frames:
            for role, asset in frames.items():
                labels[asset] = labels.get(asset, '') + f'[{role}]'
        else:
            counts = Counter()
            for item in media:
                kind = item['kind']
                counts[kind] += 1
                labels[item['assetId']] = f'[{kind} {counts[kind]}]'
        labels.update({asset: f'[text {index}]' for index, asset in enumerate(texts, 1)})
        prompt, mentioned = task['prompt'], []
        if task.get('promptContent') is not None:
            prompt, mentioned = project_content(task['promptContent'], reference_labels=labels)
        context = [f'{labels[asset]} {text}' if asset in mentioned else text for asset, text in texts.items()]
        prompt = '\n'.join([prompt, *context] if prompt.strip() else context)
        if complete and ((not media and not links and not prompt.strip()) or len(prompt) > rules['maxPromptCharacters']):
            raise ProjectError('请填写 MAGI-2 提示词，最多 15,000 字。', 422, code='opendev_magi_prompt')
        return dict(profile=rules['profile'], references=manifest, prompt=prompt, media=media, frames=frames or None)

    async def local_part(self, request, config, data, item, cache, record):
        mime = item['mimeType']
        if item['kind'] == 'image':
            data, mime = await asyncio.to_thread(_sand_image, data, mime)
        result = await request('POST', opendev_magi.SAND_BASE + '/v1/assets',
                               files={'file': ('reference.' + _EXTENSIONS[mime], data, mime)})
        if type(result.get('id')) is not int:
            raise protocol_failure('prepare')
        asset = _sand_id(str(result['id']), 'prepare')
        kind = item['kind']
        return {'type': 'reference_' + kind, kind: {'assetId': asset}}
