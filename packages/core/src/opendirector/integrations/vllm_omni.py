"""Self-hosted vLLM-Omni MiniMax-H3 video+audio through the async /v1/videos job API.

continuation continues an earlier H3 clip of the same server by its job ID: the
service guides the request with that clip's cached latent tail behind a hidden
overlap, so picture and sound carry across the cut. The request otherwise
describes only the clip it returns, whose length lands on 17-frame groups.
"""

import asyncio
import base64
import json
import re
from urllib.parse import quote, urlsplit

import httpx

from opendirector.integrations.downloads import PendingDownload, download_client
from opendirector.domain.generation import GenerationError, GenerationFailure
from opendirector.domain.projects import ProjectError
from opendirector.domain.providers.video_capabilities import mixed_h3_guide_error
from opendirector.integrations.fasth3 import generation_fields as fasth3_generation_fields
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, auth_headers, trust_environment
from opendirector.integrations.generation_errors import checked, protocol_failure, provider_failure, transport_failure
from opendirector.integrations.reference_inputs import generation_references, references
from opendirector.integrations.volcengine import DEFAULT_POLL_RETRY_DELAYS, bounded, endpoint, retry_poll
from opendirector.media.async_work import blocking
from opendirector.media.processing import extract_video_frames
from opendirector.media.probe import require_ffprobe
from opendirector.ports.execution import report_generation_activity

FPS = 24
RATIOS = {'21:9', '16:9', '9:16', '1:1', '4:3', '3:4'}


def video_frame_parameters(seconds: float, fps: int = FPS, num_frames: int | None = None) -> dict[str, int]:
    return {'fps': fps, 'num_frames': num_frames if num_frames is not None else round(seconds * fps)}


def generation_fields(parameters, mode, *, has_images=False, has_audio=False, continue_size=None):
    """Prepare the same non-media fields for admission and multipart execution."""
    fields = video_frame_parameters(parameters.get('duration', 5), parameters.get('fps', FPS), parameters.get('num_frames'))
    if parameters.get('resolution') and parameters.get('size'):
        fields['size'] = parameters['size']
    extra = {}
    if mode == 'continuation':
        extra['task'] = 'ref2va' if has_images or has_audio else 't2va'
        width, height = continue_size or (None, None)
        if width and height:
            fields['size'] = f'{width}x{height}'
    elif mode == 'reference':
        extra['task'] = 'ref2va'
    elif has_images:
        extra['task'] = 'fl2va'
    else:
        extra['task'] = 't2va'
        # H3 requires aspect_ratio for t2va without continue_from, even with an explicit size.
        ratio = parameters.get('ratio')
        extra['aspect_ratio'] = ratio if ratio in RATIOS else '16:9'
    return fields, extra


def capability_parameters(fields, extra):
    """Expose actual scalar request fields, including the serialized extra_params."""
    result = {**fields, **extra}
    size = result.get('size')
    if isinstance(size, str) and 'x' in size:
        width, height = size.split('x')
        result.update(width=int(width), height=int(height))
    return result


def timeline_guide_fields(frames):
    if not frames:
        return {}
    manifest = [{'frame_index': frame, 'image': {'upload_index': index}} for index, frame in enumerate(frames)]
    return {'timeline_guides': json.dumps(manifest), 'quality': 'lossless'}


def timeline_guide_parts(prepared):
    guides = prepared.get('guides') or []
    files = [('guide_files', (guide['name'], guide['data'], guide['mime'])) for guide in guides]
    return timeline_guide_fields([guide['frame'] for guide in guides]), files


def _upload(data_uri, name):
    header, payload = data_uri.split(',', 1)
    mime = header.removeprefix('data:').split(';', 1)[0]
    return reference_upload(base64.b64decode(payload), mime, name)


def reference_upload(data, mime, name):
    suffix = {'audio/mpeg': 'mp3', 'audio/x-wav': 'wav', 'video/quicktime': 'mov'}.get(mime, mime.split('/')[-1])
    return name + '.' + suffix, data, mime


def _missing_latents(value):
    error = value.get('error') if isinstance(value, dict) else None
    message = (error or {}).get('message') if isinstance(error, dict) else (value or {}).get('detail') if isinstance(value, dict) else None
    return isinstance(message, str) and ('continue_from' in message or 'cached latents' in message)


def _continuation_failure(stage):
    return GenerationError(GenerationFailure(category='reference', stage=stage,
        message='服务端已没有上一段视频的接续缓存（服务重启、缓存淘汰或任务不属于当前服务）。',
        suggestion='请重新生成上一段视频后再接续，或改用首帧/素材参考模式；当前输入已保留。'), 409)


async def continuation_rejection(response, stage, secrets):
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk[:max(0, 65536 - len(body))])
        if len(body) >= 65536:
            break
    try:
        value = json.loads(body)
    except (ValueError, UnicodeError):
        value = None
    raise _continuation_failure(stage) if _missing_latents(value) else provider_failure(
        value, stage=stage, headers=response.headers, http_status=400, secrets=secrets)


async def download_omni_video(response, cache, *, secrets=()):
    if cache is None:
        return await bounded(response, stage='download', secrets=secrets)
    await checked(response, stage='download', secrets=secrets)
    if response.status_code != 200 or response.headers.get('content-encoding', 'identity').lower() != 'identity':
        raise protocol_failure('download')
    text = response.headers.get('content-length', '')
    size = int(text) if re.fullmatch(r'[0-9]{1,18}', text) else None
    return await cache.stream_video(response.aiter_bytes(chunk_size=1024 * 1024), size)


class VllmOmniGeneration:
    def __init__(self, store, transport=None, poll_interval=3, retry_delays=DEFAULT_POLL_RETRY_DELAYS):
        self.store, self.transport, self.poll_interval = store, transport, poll_interval
        self.retry_delays = retry_delays

    def validate(self, kind, config):
        if kind != 'video':
            raise ProjectError('vLLM-Omni MiniMax-H3 只用于视频生成。', 409)
        require_ffprobe()

    def prepare_inputs(self, project_id, node, config, *, complete=True):
        prepared = generation_references(self.store, {**node, 'projectId': project_id}, config, complete=complete)
        return {'profile': prepared['rules']['profile'], 'references': prepared['manifest']}

    def form(self, config, task, prepared):
        mode = task.get('videoMode', 'first_frame')
        if (prepared.get('rules') or {}).get('profile') == 'fasth3-omni':
            values, extra = fasth3_generation_fields(task['parameters'])
        else:
            values, extra = generation_fields(task['parameters'], mode, has_images=bool(prepared['images']),
                                             has_audio=bool(prepared['audios']), continue_size=prepared['continueSize'])
        fields = {'model': config['modelId'], 'prompt': prepared['prompt'],
                  **{key: str(value) for key, value in values.items()}}
        files = []
        if mode == 'continuation':
            extra['continue_from'] = prepared['continueFrom']
        elif mode != 'reference' and prepared['images']:
            files.append(('input_reference', _upload(prepared['images'][0], 'first_frame')))
            prepared = {**prepared, 'images': []}
        files.extend(('input_references', _upload(image, f'image_{index}')) for index, image in enumerate(prepared['images'], 1))
        files.extend(('input_references', _upload(audio, f'audio_{index}')) for index, audio in enumerate(prepared['audios'], 1))
        files.extend(('input_references', _upload(video, f'video_{index}')) for index, video in enumerate(prepared.get('videos', ()), 1))
        if guide := task.get('h3Guide'):
            if prepared.get('guides'):
                raise mixed_h3_guide_error()
            try:
                (data, _, _), = references(self.store, task['projectId'], [guide['assetId']])
                images = extract_video_frames(data, guide['frames'])
            except ProjectError as error:
                raise GenerationError(GenerationFailure(category='reference', stage='prepare',
                    message=str(error)[:500], suggestion='请检查上游视频和帧号后重试。'), error.status) from error
            fields['quality'] = 'lossless'
            fields['timeline_guides'] = json.dumps([
                {'frame_index': position, 'image': {'upload_index': index}}
                for index, position in enumerate((0, 21))
            ])
            files.extend(('guide_files', (f'guide_{index}.png', data, 'image/png')) for index, data in enumerate(images))
        else:
            guide_fields, guide_files = timeline_guide_parts(prepared)
            fields.update(guide_fields)
            files.extend(guide_files)
        fields['extra_params'] = json.dumps(extra)
        return fields, files

    async def generate(self, config, task, submitted, *, result_ready=None, recovery_cache=None):
        headers = auth_headers(config)
        secrets = (config.get('apiKey', ''),)
        base = endpoint(config['url'], '/videos')
        stage = 'submit'
        try:
            async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport, trust_env=trust_environment(config['url'], config=config), timeout=httpx.Timeout(240, connect=15),
                                         follow_redirects=False) as client:
                external_id = task.get('externalTaskId')
                if not external_id:
                    prepared = await asyncio.to_thread(generation_references, self.store, task, config)
                    fields, files = await blocking(self.form, config, task, prepared)
                    # Always multipart, as the API documents, even without uploads.
                    parts = [(name, (None, value)) for name, value in fields.items()] + files
                    async with client.stream('POST', base, headers=headers, files=parts, extensions={'model_parameters': {'fields': fields, 'file_count': len(files)}}) as response:
                        if response.status_code == 400 and task.get('videoMode') == 'continuation':
                            await continuation_rejection(response, stage, secrets)
                        external_id = json.loads(await bounded(response, stage=stage, secrets=secrets))['id']
                    if not isinstance(external_id, str) or not external_id or len(external_id) > 200:
                        raise protocol_failure(stage)
                    await submitted(external_id)
                stage = 'poll'
                url = base + '/' + quote(external_id, safe='')
                async def read_status():
                    async with client.stream('GET', url, headers=headers) as response:
                        return json.loads(await bounded(response, stage=stage, secrets=secrets)), response.status_code
                while True:
                    value, status_code = await retry_poll(read_status, self.retry_delays)
                    status = value.get('status')
                    if status == 'completed':
                        stage = 'download'
                        if result_ready:
                            pending = await result_ready('mp4', url + '/content')
                            if isinstance(pending, PendingDownload):
                                return 'mp4', pending
                        return 'mp4', await self._download(client, config, url + '/content', recovery_cache)
                    if status in {'failed', 'cancelled', 'expired'}:
                        if status == 'failed' and _missing_latents(value):
                            raise _continuation_failure(stage)
                        raise provider_failure(value, stage=stage, http_status=status_code, secrets=secrets)
                    if status not in {'queued', 'in_progress'}:
                        raise protocol_failure(stage)
                    report_generation_activity(stage='queued' if status == 'queued' else 'running')
                    await asyncio.sleep(self.poll_interval)
        except httpx.TimeoutException:
            raise transport_failure(stage, timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure(stage) from None
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise protocol_failure(stage) from None

    async def _download(self, client, config, url, recovery_cache=None):
        # Results come from the configured service itself, never a third-party host.
        target, origin = urlsplit(url), urlsplit(config['url'])
        if (target.scheme, target.netloc) != (origin.scheme, origin.netloc):
            raise protocol_failure('download')
        headers = auth_headers(config)
        if recovery_cache is not None:
            headers['Accept-Encoding'] = 'identity'
        async with client.stream('GET', url, headers=headers, follow_redirects=False) as response:
            return await download_omni_video(response, recovery_cache, secrets=(config.get('apiKey', ''),))

    async def resume_result(self, config, suffix, url, *, recovery_cache=None):
        try:
            async with download_client(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport, trust_env=trust_environment(config['url'], config=config), timeout=httpx.Timeout(240, connect=15)) as client:
                return suffix, await self._download(client, config, url, recovery_cache if suffix == 'mp4' else None)
        except httpx.TimeoutException:
            raise transport_failure('download', timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure('download') from None

    async def cancel(self, config, external_id):
        try:
            async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport, trust_env=trust_environment(config['url'], config=config), timeout=15) as client:
                async with client.stream('DELETE', endpoint(config['url'], '/videos') + '/' + quote(external_id, safe=''),
                                         headers=auth_headers(config)) as response:
                    await checked(response, stage='cancel', secrets=(config.get('apiKey', ''),))
        except httpx.TimeoutException:
            raise transport_failure('cancel', timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure('cancel') from None
