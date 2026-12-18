"""OpenDev MAGI-2 creation, polling and credential-free result download."""
import asyncio
import json
from io import BytesIO
from PIL import Image, UnidentifiedImageError
from urllib.parse import quote

import httpx

from opendirector.integrations.downloads import PendingDownload
from opendirector.domain.providers import opendev_magi
from opendirector.domain.projects import ProjectError
from opendirector.integrations.generation_errors import protocol_failure, provider_failure, transport_failure
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, auth_headers, trust_environment
from opendirector.integrations.reference_inputs import generation_references, references, image_type
from opendirector.integrations.nextlabs_upload import upload_reference
from opendirector.integrations.volcengine import VolcengineGeneration, bounded
from opendirector.media.probe import require_ffprobe


ENDPOINT = opendev_magi.BASE + '/miga/v2/generations'
PENDING = {'submitted', 'created', 'pending', 'queued', 'queueing', 'in_progress', 'processing', 'running', 'generating'}
FAILURES = {'failed': 'failed', 'canceled': 'cancelled', 'cancelled': 'cancelled', 'expired': 'expired'}


class OpenDevMagiGeneration(VolcengineGeneration):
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

    async def generate(self, config, task, submitted, *, result_ready=None, recovery_cache=None):
        self.validate(task['kind'], config)
        secrets = (config['apiKey'], config.get('nextLabsToken', ''))
        stage = 'poll' if task.get('externalTaskId') else 'prepare'
        try:
            async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport,
                    trust_env=trust_environment(ENDPOINT, config=config), timeout=httpx.Timeout(240, connect=15),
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
                    local_links = []
                    for item in prepared['media']:
                        data, meta, _ = await asyncio.to_thread(next, references(self.store, task['projectId'], [item['assetId']]))
                        if meta['fingerprint'] != item['fingerprint']:
                            raise ProjectError('参考素材已变化，请重新核对后提交。', 409, code='higgsfield_reference_changed')
                        url = await upload_reference(config, data, item['mimeType'], transport=self.transport,
                            cache=recovery_cache, record=record, asset_id=item['assetId'])
                        local_links.append({'kind': 'image', 'url': url})
                    parameters = task['parameters']
                    parts = [{'type': 'text', 'text': prepared['prompt']}]
                    for link in [*local_links, *parameters['referenceMediaUrls']]:
                        kind = link['kind']
                        parts.append({'type': 'reference_' + kind, kind: {'url': link['url']}})
                    payload = {'model': opendev_magi.MODEL, 'parts': parts, 'duration': parameters['duration'],
                               'resolution': parameters['resolution'].lower(), 'aspectRatio': parameters['ratio'],
                               'generateAudio': parameters['generate_audio']}
                    if recovery_cache:
                        record.update(payload=payload, submissionStarted=True)
                        await asyncio.to_thread(recovery_cache.save_submission, record)
                    stage = 'submit'
                    result = await request('POST', ENDPOINT, json=payload)
                    external_id = result.get('id')
                    if not isinstance(external_id, str) or not external_id.strip() or len(external_id) > 200:
                        raise protocol_failure(stage)
                    await submitted(external_id)
                stage = 'poll'
                task_url = ENDPOINT + '/' + quote(external_id, safe='')
                while True:
                    value = await self._retry_read(lambda: request('GET', task_url))
                    if value.get('id', external_id) != external_id:
                        raise protocol_failure(stage)
                    status = value.get('status')
                    if status == 'succeeded':
                        stage = 'download'
                        url = value['output']['videoUrl']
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
