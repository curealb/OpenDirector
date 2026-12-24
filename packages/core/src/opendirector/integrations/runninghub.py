"""RunningHub standard video operations, task polling and public result downloads."""
import asyncio
from datetime import datetime, timezone
from io import BytesIO
import json
import re

import httpx
from PIL import Image

from opendirector.domain.input_rules import input_rules
from opendirector.domain.projects import ProjectError
from opendirector.domain.providers import runninghub_models as rh
from opendirector.integrations.downloads import PendingDownload
from opendirector.integrations.generation_errors import checked, protocol_failure, provider_failure, transport_failure
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, auth_headers, trust_environment
from opendirector.integrations.reference_inputs import data_uri, image_type, references, reference_text, request_size
from opendirector.integrations.volcengine import VolcengineGeneration
from opendirector.media.probe import require_ffprobe
from opendirector.ports.execution import report_generation_activity


FRAME_FIELDS = {'first_frame': 'firstImageUrl', 'last_frame': 'lastImageUrl'}


def _frame(data, limit):
    mime = image_type(data)
    try:
        if mime not in {'image/png', 'image/jpeg'} or len(data) > limit:
            raise ValueError
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if min(width, height) < 300 or not .4 <= width / height <= 2.5:
                raise ValueError
            if mime == 'image/jpeg':
                image.load()
            else:
                image.verify()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ProjectError('可灵图片需为有效的 PNG 或 JPEG，单张不超过 30 MB，边长至少 300 像素，宽高比为 0.4—2.5。',
                           422, code='kling_image') from None
    return data_uri(data, mime)


class RunningHubGeneration(VolcengineGeneration):
    def validate(self, kind, config):
        rh.validate_model({**config, 'kind': kind})
        if not config.get('apiKey'):
            raise ProjectError('请填写该服务的 API Key；新地址不能复用原地址的密钥。', code='model_key_required')
        require_ffprobe()

    def prepare_inputs(self, project_id, task, config, *, complete=True):
        self.validate(task['kind'], config)
        rules = input_rules(config)
        sources = {str(meta['id']): (data, meta, kind)
                   for data, meta, kind in references(self.store, project_id, task['referenceIds'])}
        bindings = task.get('referenceRoles') or [dict(assetId=key, role='reference') for key in sources]
        image_count = sum(sources[b['assetId']][2] == 'image' for b in bindings)
        if image_count > rules['maxImages'] or task.get('videoMode', 'first_frame') != 'first_frame':
            raise rh.frame_error()
        frames, manifest, texts = {}, [], []
        for binding in bindings:
            asset_id = binding['assetId']
            data, meta, kind = sources[asset_id]
            role = binding['role']
            if kind == 'text' and role == 'reference':
                texts.append(reference_text(data))
            else:
                if role == 'reference' and image_count == 1:
                    role = 'first_frame'
                field = FRAME_FIELDS.get(role)
                if kind != 'image' or not field or field in frames:
                    raise rh.frame_error()
                frames[field] = _frame(data, rules['imageBytes'])
            manifest.append(dict(assetId=asset_id, fingerprint=meta['fingerprint'], kind=kind,
                                 role=role, transmission='content'))
        prompt = '\n'.join(part for part in [task['prompt'], *texts] if part.strip())
        if complete:
            rh.validate_runninghub_prompt(prompt, bool(frames))
        request_size({'prompt': prompt, **frames}, rules['requestBytes'] - 4096)
        return dict(profile=rules['profile'], references=manifest, prompt=prompt, frames=frames)

    def _submission(self, config, task):
        params = task['parameters']
        operation = params['operation']
        payload = {'watermark': params['watermark']}
        if operation == 'draft':
            payload['taskId'] = params['sourceTaskId']
        else:
            prepared = self.prepare_inputs(task['projectId'], task, config)
            if operation != ('frames' if prepared['frames'] else 'text'):
                raise protocol_failure('prepare')
            payload.update(resolution=params['resolution'].lower(), duration=str(params['duration']),
                           **prepared['frames'])
            if prepared['prompt']:
                payload['prompt'] = prepared['prompt']
            if operation == 'text':
                payload['aspectRatio'] = params['ratio']
        return f'/{rh.MODEL}/{rh.ROUTES[operation]}', payload

    async def _request(self, client, config, path, body, stage):
        secrets = (config['apiKey'],)
        async with client.stream('POST', rh.BASE + path, json=body, headers=auth_headers(config)) as response:
            if stage == 'submit' and response.status_code >= 500:
                raise transport_failure(stage)
            await checked(response, stage=stage, secrets=secrets)
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > 1024 * 1024:
                    raise protocol_failure(stage)
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise protocol_failure(stage)
            if stage == 'poll' and value.get('taskId') != body['taskId']:
                raise protocol_failure(stage)
            if value.get('status') == 'FAILED':
                raise provider_failure({'code': value.get('errorCode'), 'status': 'failed'}, stage=stage,
                                       headers=response.headers, http_status=200, secrets=secrets)
            if value.get('status') not in {'QUEUED', 'RUNNING', 'SUCCESS'}:
                raise protocol_failure(stage)
            return value

    async def generate(self, config, task, submitted, *, result_ready=None):
        self.validate(task['kind'], config)
        stage = 'prepare'
        try:
            async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport,
                    trust_env=trust_environment(rh.BASE, config=config), timeout=httpx.Timeout(240, connect=15),
                    follow_redirects=False) as client:
                remote_id = task.get('externalTaskId')
                if not remote_id:
                    path, payload = await asyncio.to_thread(self._submission, config, task)
                    stage = 'submit'
                    response = await self._request(client, config, path, payload, stage)
                    remote_id = response.get('taskId')
                    if (not isinstance(remote_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}', remote_id)
                            or config['apiKey'] in remote_id or remote_id == payload.get('taskId')):
                        raise protocol_failure(stage)
                    await submitted(remote_id)
                stage = 'poll'
                while True:
                    result = await self._retry_read(lambda: self._request(client, config, '/query',
                                                                         {'taskId': remote_id}, stage))
                    if result['status'] == 'SUCCESS':
                        task.setdefault('runningHubSucceededAt', datetime.now(timezone.utc).isoformat())
                        break
                    report_generation_activity(stage='queued' if result['status'] == 'QUEUED' else 'running')
                    await asyncio.sleep(self.poll_interval)
                url = next((item['url'] for item in result['results']
                            if item.get('outputType', '').lower() == 'mp4'), None)
                if not isinstance(url, str) or not url.startswith('https://') or config['apiKey'] in url:
                    raise protocol_failure(stage)
                stage = 'download'
                if result_ready:
                    pending = await result_ready('mp4', url)
                    if isinstance(pending, PendingDownload):
                        return 'mp4', pending
                return await self.resume_result(config, 'mp4', url)
        except httpx.TimeoutException:
            raise transport_failure(stage, timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure(stage) from None
        except (ValueError, TypeError, KeyError, AttributeError):
            raise protocol_failure(stage) from None

    async def resume_result(self, config, suffix, url):
        if not isinstance(url, str) or not url.startswith('https://'):
            raise protocol_failure('download')
        return await super().resume_result(config, suffix, url, public_only=True)

    async def cancel(self, config, external_id):
        raise ProjectError('RunningHub 远端取消尚未接通，任务可能继续执行并计费。', 409, code='runninghub_cancel')
