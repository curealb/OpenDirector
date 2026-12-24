"""Explicit generation protocols for managed APIs and self-hosted services."""
import asyncio
import base64
import json
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote, urlsplit

import httpx

from opendirector.integrations.downloads import PendingDownload, download_client
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, auth_headers, trust_environment

from opendirector.domain.library.assets import MAX_ASSET_BYTES
from opendirector.domain.input_rules import input_rules
from opendirector.domain.providers import bailian
from opendirector.domain.providers.video_capabilities import validate_video_duration
from opendirector.domain.providers.minimax_speech import is_minimax_speech
from opendirector.domain.projects import ProjectError
from opendirector.integrations.reference_inputs import generation_references, references
from opendirector.integrations.volcengine import VolcengineGeneration, bounded, endpoint
from opendirector.integrations.generation_errors import checked, protocol_failure, provider_failure, transport_failure
from opendirector.integrations.minimax_video import MinimaxVideoGeneration
from opendirector.integrations.runninghub import RunningHubGeneration
from opendirector.integrations.kling_video import KlingVideoGeneration
from opendirector.integrations.happywan_video import HappyWanVideoGeneration
from opendirector.integrations.higgsfield_open import HiggsfieldOpenGeneration
from opendirector.integrations.opendev_magi import OpenDevMagiGeneration, SandMagiGeneration
from opendirector.integrations.bigmodel_video import BigModelVideoGeneration
from opendirector.integrations.openrouter import OpenRouterGeneration
from opendirector.integrations.vllm_omni import VllmOmniGeneration, download_omni_video, _continuation_failure, _missing_latents, _upload, continuation_rejection, timeline_guide_parts, reference_upload
from opendirector.integrations.fasth3 import generation_fields as fasth3_generation_fields
from opendirector.integrations.comfyui import ComfyLocalGeneration, ComfyMossGeneration
from opendirector.integrations.vllm_omni_image import VllmOmniImageGeneration
from opendirector.integrations.model_adapters import (BailianImages, BailianSpeech, BigModelImages, MinimaxH3Images, MinimaxSpeech, MossImages, MossSpeech, OpenAISpeech,
                                                    VllmOmniMusic, VllmOmniScore, ZhipuSpeech, image_parts)
from opendirector.domain.providers.capabilities import ImageRequest, MusicRequest, ScoreRequest, SpeechRequest
from opendirector.media.probe import require_ffprobe
from opendirector.ports.execution import report_generation_activity


class GeneratedArtifact(NamedTuple):

    suffix: str
    data: bytes | Path | PendingDownload | None
    role: str = 'primary'
    variant: str | None = None
    track: str | None = None


ARTIFACT_KINDS = {'mp4': 'video', 'mov': 'video', 'webm': 'video',
                  'mp3': 'audio', 'wav': 'audio', 'm4a': 'audio', 'ogg': 'audio', 'flac': 'audio',
                  'srt': 'text', 'jsonl': 'text', 'jpg': 'image'}


def artifact_kind(suffix):
    return ARTIFACT_KINDS.get(suffix)


class GenerationProviders(VolcengineGeneration):
    """Protocol adapters, plus dedicated adapters for vLLM-Omni MiniMax-H3 and Z-Image-Turbo profiles."""

    def __init__(self, store, transport=None, poll_interval=3, retry_delays=(0.5, 1.0)):
        super().__init__(store, transport, poll_interval, retry_delays)
        self.minimax_video = MinimaxVideoGeneration(store, transport, poll_interval, retry_delays)
        self.bigmodel_video = BigModelVideoGeneration(store, transport, poll_interval, retry_delays)
        self.openrouter = OpenRouterGeneration(store, transport, poll_interval, retry_delays)
        self.happywan_video = HappyWanVideoGeneration(store, transport, retry_delays=retry_delays)
        self.runninghub = RunningHubGeneration(store, transport, poll_interval, retry_delays)
        self.kling_video = KlingVideoGeneration(store, transport, poll_interval, retry_delays)
        self.higgsfield_open = HiggsfieldOpenGeneration(store, transport, poll_interval, retry_delays)
        self.sandai_magi = SandMagiGeneration(store, transport, 10, (10, 10))
        self.opendev_magi = OpenDevMagiGeneration(store, transport, 5, (5, 5))
        self.vllm_omni = VllmOmniGeneration(store, transport, poll_interval, retry_delays)
        self.comfyui = ComfyLocalGeneration(store, transport, poll_interval)
        self.comfy_moss = ComfyMossGeneration(store, poll_interval)
        self.vllm_omni_image = VllmOmniImageGeneration(store, transport, poll_interval)
        self.minimax_image = MinimaxH3Images(transport, poll_interval)
        self.moss_image = MossImages(transport, poll_interval)
        self.bigmodel_image = BigModelImages(transport, poll_interval)
        self.moss_speech = MossSpeech(transport, poll_interval)
        self.minimax_speech = MinimaxSpeech(transport, poll_interval, retry_delays)
        self.zhipu_speech = ZhipuSpeech(transport, poll_interval)
        self.bailian_image = BailianImages(transport, poll_interval)
        self.bailian_speech = BailianSpeech(transport, poll_interval)

    def _profile_adapter(self, config):
        if config and config.get('protocol') == 'openrouter':
            return self.openrouter
        if config and config.get('protocol') == 'sandai_magi':
            return self.sandai_magi
        if config and config.get('protocol') == 'opendev_magi':
            return self.opendev_magi
        if config and config.get('protocol') == 'comfyui':
            return self.comfy_moss if config['kind'] == 'image' else self.comfyui
        if config and config.get('protocol') == 'happywan_video':
            return self.happywan_video
        if config and config.get('protocol') == 'higgsfield_open':
            return self.higgsfield_open
        if config and config.get('protocol') == 'bigmodel_video':
            return self.bigmodel_video
        if config and config.get('protocol') == 'runninghub':
            return self.runninghub
        if config and config.get('protocol') == 'kling_video':
            return self.kling_video
        if config and config.get('protocol') == 'minimax_video_v2':
            return self.minimax_video
        profile = input_rules(config)['profile'] if config else None
        return {'vllm-omni-h3': self.vllm_omni, 'vllm-omni-image': self.vllm_omni_image,
                'vllm-omni-qwen-image': self.vllm_omni_image, 'vllm-omni-moss-image': self.vllm_omni_image}.get(profile)

    def prepare_inputs(self, project_id, node, config, *, complete=True):
        adapter = self._profile_adapter(config)
        if adapter:
            return adapter.prepare_inputs(project_id, node, config, complete=complete)
        return super().prepare_inputs(project_id, node, config, complete=complete)

    def validate(self, kind, config):
        if config.get('protocol') == 'vllm_omni_asr':
            raise ProjectError('语音识别模型仅用于转录，请选择语音合成模型。', code='transcription_generation')
        if input_rules(config)['profile'] == 'vllm-omni-segmentation':
            raise ProjectError('视觉分割模型仅用于选区、分割和抠像，请选择生成模型。')
        if input_rules(config)['profile'] == 'vllm-omni-depth':
            raise ProjectError('视频深度模型仅用于深度动作捕捉，请选择生成模型。')
        if input_rules(config)['profile'] == 'vllm-omni-bodies':
            raise ProjectError('三维人体模型仅用于视频脱模，请选择生成模型。')
        if input_rules(config)['profile'] == 'vllm-omni-score':
            raise ProjectError('扒谱模型仅用于参照音乐生成，请选择音乐生成模型。')
        if config.get('protocol') in {'bailian_image', 'bailian_audio'}:
            bailian.validate_connection(kind, config)
            if kind == 'audio':
                require_ffprobe()
            return
        adapter = self._profile_adapter(config)
        if adapter:
            return adapter.validate(kind, config)
        if config.get('protocol') in {None, 'volcengine'}:
            return super().validate(kind, config)
        if kind in {'video', 'audio'}:
            require_ffprobe()
        if kind == 'video' and config.get('protocol') != 'vllm_omni':
            raise ProjectError('视频模型请选择 vLLM-Omni 视频接口。')

    async def _json(self, client, method, url, config, *, continuation=False, **kwargs):
        if kwargs.get('files'):
            kwargs['extensions'] = {'model_parameters': {'fields': kwargs.get('data'), 'file_count': len(kwargs['files'])}}
        async with client.stream(method, url, headers=auth_headers(config), **kwargs) as response:
            if continuation and response.status_code == 400:
                await continuation_rejection(response, 'submit', (config.get('apiKey', ''),))
            await checked(response, stage='poll' if method == 'GET' else 'submit', secrets=(config.get('apiKey', ''),))
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > 1024 * 1024:
                    raise protocol_failure('poll' if method == 'GET' else 'submit')
            return json.loads(data)

    async def resume_cached_result(self, config, suffix, url, cache):
        return await self.resume_result(config, suffix, url, recovery_cache=cache)

    async def resume_result(self, config, suffix, url, *, recovery_cache=None):
        if (recovery_cache and config and config.get('kind') == 'video' and suffix in {'mp4', 'mov'}
                and input_rules(config)['profile'] == 'seedance-2.6'):
            async with download_client(pinned=True, transport=self.transport, trust_env=False,
                                       timeout=httpx.Timeout(240, connect=15)) as client:
                return suffix, await self._download(client, url, public_only=True,
                    video_cache=recovery_cache, suffix=suffix)
        video_cache = (recovery_cache if suffix == 'mp4' and config
                       and config.get('protocol') == 'vllm_omni' and config.get('kind') == 'video' else None)
        # Accepted results remain downloadable after a model leaves the catalog.
        if config and config.get('protocol') == 'bailian_image':
            return 'png', await self.bailian_image.download(config, url)
        if config and config.get('protocol') == 'bailian_audio':
            return 'wav', await self.bailian_speech.download(config, url)
        if config and is_minimax_speech(config):
            result = await self.minimax_speech.download(config, url)
            return result.suffix, result.data
        if config and input_rules(config)['profile'] == 'bigmodel-glm-image':
            return 'png', await self.bigmodel_image.download(config, url)
        adapter = self._profile_adapter(config)
        if adapter is self.vllm_omni:
            return await adapter.resume_result(config, suffix, url, recovery_cache=video_cache)
        if adapter is self.openrouter:
            return await adapter.resume_result(config, suffix, url, recovery_cache=recovery_cache)
        if adapter:
            return await adapter.resume_result(config, suffix, url)
        if config and input_rules(config)['profile'] == 'minimax-h3-image':
            result = await self.minimax_image.download(config, url)
            return result.suffix, result.data
        if config and input_rules(config)['profile'] == 'moss-image':
            return suffix, await self.moss_image.download(config, url)
        if config and input_rules(config)['profile'] == 'moss-speech':
            return suffix, await self.moss_speech.download(config, url)
        if not config or config.get('protocol') in {None, 'volcengine'}:
            return await super().resume_result(config, suffix, url)
        # Only send a service token back to that exact configured origin.
        try:
            base, target = urlsplit(config['url']), urlsplit(url)
            same_origin = (base.scheme, base.netloc) == (target.scheme, target.netloc)
            async with download_client(pinned=not same_origin, event_hooks=MODEL_HTTP_HOOKS, transport=self.transport, trust_env=trust_environment(url, config=config), timeout=httpx.Timeout(240, connect=15)) as client:
                if not same_origin:
                    return suffix, await self._download(client, url, secrets=(config.get('apiKey', ''),), public_only=True)
                headers = auth_headers(config)
                if video_cache is not None:
                    headers['Accept-Encoding'] = 'identity'
                for attempt in range(len(self.retry_delays) + 1):
                    try:
                        async with client.stream('GET', url, headers=headers, follow_redirects=False) as response:
                            if video_cache is not None:
                                return suffix, await download_omni_video(response, video_cache, secrets=(config.get('apiKey', ''),))
                            return suffix, await bounded(response, stage='download', secrets=(config.get('apiKey', ''),))
                    except httpx.TransportError:
                        if attempt == len(self.retry_delays):
                            raise
                        await asyncio.sleep(self.retry_delays[attempt])
        except httpx.TimeoutException as failure:
            raise transport_failure('download', timeout=True, kind=type(failure).__name__) from None
        except httpx.HTTPError as failure:
            raise transport_failure('download', kind=type(failure).__name__) from None
        except (httpx.InvalidURL, ValueError, TypeError, KeyError, AttributeError):
            raise protocol_failure('download') from None

    async def generate_all(self, config, task, submitted, *, result_ready=None, recovery_cache=None):
        if not config or config.get('protocol') in {None, 'volcengine', 'happywan_video'}:
            return await super().generate_all(config, task, submitted, result_ready=result_ready,
                                              recovery_cache=recovery_cache)
        suffix, data = await self.generate(config, task, submitted, result_ready=result_ready, recovery_cache=recovery_cache)
        return (GeneratedArtifact(suffix, data),)

    async def generate(self, config, task, submitted, *, result_ready=None, recovery_cache=None,
                       extra_ready=None):
        if config.get('protocol') == 'openrouter':
            return await self.openrouter.generate(config, task, submitted, result_ready=result_ready, recovery_cache=recovery_cache)
        if config.get('protocol') == 'happywan_video':
            return await self.happywan_video.generate(config, task, submitted, result_ready=result_ready, extra_ready=extra_ready)
        if config.get('protocol') == 'bailian_image':
            prepared = await asyncio.to_thread(generation_references, self.store, task, config)
            width, height = map(int, task['parameters']['size'].split('x'))
            result = await self.bailian_image.image(config, ImageRequest(prepared['prompt'], width, height),
                                                    result_ready=result_ready)
            return result.suffix, result.data
        if config.get('protocol') == 'bailian_audio':
            prepared = await asyncio.to_thread(generation_references, self.store, task, config)
            result = await self.bailian_speech.speech(config, SpeechRequest(
                prepared['prompt'], task['parameters'].get('voice')), result_ready=result_ready)
            return result.suffix, result.data
        if config.get('protocol') == 'higgsfield_open':
            return await self.higgsfield_open.generate(config, task, submitted, result_ready=result_ready, recovery_cache=recovery_cache)
        if config.get('protocol') in {'opendev_magi', 'sandai_magi'}:
            return await self._profile_adapter(config).generate(config, task, submitted, result_ready=result_ready, recovery_cache=recovery_cache)
        if input_rules(config)['profile'] == 'bigmodel-glm-image':
            prepared = await asyncio.to_thread(generation_references, self.store, task, config)
            width, height = map(int, task['parameters']['size'].split('x'))
            result = await self.bigmodel_image.image(config, ImageRequest(prepared['prompt'], width, height),
                result_ready=result_ready, watermark=task['parameters'].get('watermark_enabled', True))
            return result.suffix, result.data
        adapter = self._profile_adapter(config)
        if task['kind'] == 'video' and (task.get('h3Segment') or task.get('h3Guide')) and input_rules(config)['profile'] == 'fasth3-omni':
            adapter = self.vllm_omni
        if adapter is self.vllm_omni and task['kind'] == 'video':
            return await adapter.generate(config, task, submitted, result_ready=result_ready, recovery_cache=recovery_cache)
        if adapter and task['kind'] != 'text':
            return await adapter.generate(config, task, submitted, result_ready=result_ready)
        if input_rules(config)['profile'] == 'minimax-h3-image':
            prepared = await asyncio.to_thread(generation_references, self.store, task, config)
            result = await self.minimax_image.generate(config, prepared['prompt'], task['parameters']['size'],
                prepared['images'], result_ready=result_ready)
            return result.suffix, result.data
        if input_rules(config)['profile'] == 'moss-image':
            prepared = await asyncio.to_thread(generation_references, self.store, task, config)
            width, height = map(int, task['parameters']['size'].split('x'))
            result = await self.moss_image.image(config, ImageRequest(prepared['prompt'], width, height),
                result_ready=result_ready, watermark=task['parameters'].get('watermark', True))
            return result.suffix, result.data
        if input_rules(config)['profile'] == 'moss-speech':
            prepared = await asyncio.to_thread(generation_references, self.store, task, config)
            result = await self.moss_speech.speech(config, SpeechRequest(prepared['prompt'], task['parameters'].get('voice')),
                result_ready=result_ready)
            return result.suffix, result.data
        if input_rules(config)['profile'] == 'minimax-speech':
            prepared = await asyncio.to_thread(generation_references, self.store, task, config)
            result = await self.minimax_speech.speech(config, SpeechRequest(prepared['prompt'], task['parameters'].get('voice')),
                result_ready=result_ready)
            return result.suffix, result.data
        if input_rules(config)['profile'] == 'zhipu-speech':
            prepared = await asyncio.to_thread(generation_references, self.store, task, config)
            result = await self.zhipu_speech.speech(config, SpeechRequest(prepared['prompt'], task['parameters'].get('voice')),
                watermark=task['parameters'].get('watermark_enabled', True))
            return result.suffix, result.data
        if config.get('protocol') in {None, 'volcengine'} or task['kind'] == 'text':
            return await super().generate(config, task, submitted, result_ready=result_ready,
                                          extra_ready=extra_ready)
        kind, stage = task['kind'], 'submit'
        secrets = (config.get('apiKey', ''),)
        try:
            async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport, trust_env=trust_environment(config['url'], config=config), timeout=httpx.Timeout(240, connect=15), follow_redirects=False) as client:
                if kind == 'video':
                    url = endpoint(config['url'], '/videos')
                    external_id = task.get('externalTaskId')
                    if not external_id:
                        prepared = await asyncio.to_thread(generation_references, self.store, task, config)
                        files = []
                        fast = input_rules(config)['profile'] == 'fasth3-omni'
                        frame_indices = prepared.get('frameIndices')
                        if frame_indices is not None:
                            files = [('input_references', _upload(image, 'first_frame' if index == 0 else 'last_frame'))
                                     for index, image in zip(frame_indices, prepared['images'], strict=True)]
                        else:
                            for index, upload in enumerate(prepared['uploads'], 1):
                                field = 'control_reference' if fast and str(upload['assetId']) == str(prepared.get('control')) else ('input_references' if fast else 'input_reference')
                                part = (upload['name'], upload['data'], upload['mime'])
                                if field == 'input_references' and upload['kind'] == 'video':
                                    part = reference_upload(upload['data'], upload['mime'], f'video_{index}')
                                files.append((field, part))
                        parameters = task['parameters']
                        form = {'model': config['modelId'], 'prompt': prepared['prompt']}
                        if not fast and 'duration' in parameters:
                            seconds = parameters['duration']
                            if config['protocol'] == 'vllm_omni':
                                validate_video_duration(config, seconds)
                            form['seconds'] = str(int(seconds)) if float(seconds).is_integer() else str(seconds)
                        if 'size' in parameters: form['size'] = parameters['size']
                        if fast:
                            values, extra = fasth3_generation_fields(parameters, frame_indices=frame_indices,
                                continue_from=prepared.get('continueFrom'), continue_size=prepared.get('continueSize'))
                            form.update({key: str(value) for key, value in values.items()})
                            form['extra_params'] = json.dumps(extra)
                        guide_fields, guide_files = timeline_guide_parts(prepared)
                        form.update(guide_fields)
                        files.extend(guide_files)
                        # Force multipart even for an empty reference list.
                        for attempt in range(2 if fast else 1):
                            try:
                                value = await self._json(client, 'POST', url, config, data=form,
                                    files=files or {'_multipart': (None, '1')}, continuation=bool(prepared.get('continueFrom')))
                                break
                            except (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout):
                                if not fast or attempt:
                                    raise
                                await asyncio.sleep(0.5)
                        external_id = value['id']
                        if not isinstance(external_id, str) or not external_id or len(external_id) > 200:
                            raise protocol_failure(stage)
                        await submitted(external_id)
                    stage = 'poll'
                    task_url = url + '/' + quote(external_id, safe='')
                    while True:
                        value = await self._retry_read(lambda: self._json(client, 'GET', task_url, config))
                        if value.get('status') == 'completed':
                            stage = 'download'
                            content_url = task_url + '/content'
                            if result_ready:
                                pending = await result_ready('mp4', content_url)
                                if isinstance(pending, PendingDownload):
                                    return 'mp4', pending
                            return await self.resume_result(config, 'mp4', content_url, recovery_cache=recovery_cache)
                        if value.get('status') in {'failed', 'cancelled', 'expired'}:
                            if value.get('status') == 'failed' and task.get('videoMode') == 'continuation' and _missing_latents(value):
                                raise _continuation_failure('poll')
                            raise provider_failure(value, stage='poll', http_status=200, secrets=secrets)
                        if value.get('status') not in {'queued', 'in_progress', 'running'}:
                            raise protocol_failure('poll')
                        report_generation_activity(stage='queued' if value['status'] == 'queued' else 'running')
                        await asyncio.sleep(self.poll_interval)
                if kind == 'audio' and task['parameters'].get('creation_type') == 'music':
                    params = task['parameters']
                    score = task.get('preparedScore', '')
                    if params.get('score_model') and 'preparedScore' not in task:
                        score = await self.prepare_score(task, params)
                    result = await VllmOmniMusic(self.transport).music(config, MusicRequest(
                        task['prompt'], params.get('lyrics', ''), params['duration'], score=score,
                        score_mode=params.get('score_mode', 'melody'), seed=params.get('seed')))
                    return result.suffix, result.data
                if kind == 'audio':
                    result = await OpenAISpeech(self.transport).speech(config, SpeechRequest(task['prompt'], task['parameters'].get('voice')))
                    return result.suffix, result.data
                if kind == 'image':
                    prepared = await asyncio.to_thread(generation_references, self.store, task, config)
                    size = task['parameters'].get('size', '')
                    # Older canvas tasks use a provider label; unified tasks
                    # already freeze the dimensions resolved by this adapter.
                    size = size if 'x' in size else '1024x1024'
                    fields = {'model': config['modelId'], 'prompt': prepared['prompt'], 'size': size}
                    profile = input_rules(config)['profile']
                    quality = task['parameters'].get('quality', 'auto')
                    if profile == 'openai-gpt-image' and quality != 'auto':
                        fields['quality'] = quality
                    response_limit = MAX_ASSET_BYTES
                    if profile == 'vllm-omni-minimax-h3-image':
                        response_limit = 4 * ((MAX_ASSET_BYTES + 2) // 3) + 64 * 1024
                    if prepared['images']:
                        # Same construction as the capability adapter: leave both the
                        # field name and the declared type to one helper, so a JPEG is
                        # never labelled image/png. gpt-image reads several references
                        # as repeated `image[]` parts; one keeps the plain field.
                        field = 'image[]' if profile == 'openai-gpt-image' else 'image'
                        images = [data for data, meta, source_kind in references(self.store, task['projectId'], task['referenceIds'])
                                  if source_kind == 'image']
                        files = image_parts(images, field)
                        async with client.stream('POST', endpoint(config['url'], '/images/edits'), headers=auth_headers(config),
                            data=fields, files=files,
                            extensions={'model_parameters': {'fields': fields, 'file_count': len(files)}}) as response:
                            value = json.loads(await bounded(response, stage=stage, secrets=secrets, limit=response_limit))
                    else:
                        async with client.stream('POST', endpoint(config['url'], '/images/generations'), headers=auth_headers(config),
                            json={**fields, 'n': 1}) as response:
                            value = json.loads(await bounded(response, stage=stage, secrets=secrets, limit=response_limit))
                    result = value['data'][0]
                    if result.get('b64_json'):
                        data = base64.b64decode(result['b64_json'], validate=True)
                        if len(data) > MAX_ASSET_BYTES:
                            raise ProjectError('生成图片超过 50 MB。', 413)
                        return 'png', data
                    if result_ready:
                        await result_ready('png', result['url'])
                    return await self.resume_result(config, 'png', result['url'])
        except httpx.TimeoutException as failure:
            raise transport_failure(stage, timeout=True, kind=type(failure).__name__) from None
        except httpx.HTTPError as failure:
            raise transport_failure(stage, kind=type(failure).__name__) from None
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            raise protocol_failure(stage) from None

    async def prepare_score(self, task, params):
        """Transcribe the job's one reference recording with the transcription model it froze."""
        config = await asyncio.to_thread(self.store.frozen_model, params['score_model'])
        loaded = await asyncio.to_thread(lambda: list(references(self.store, task['projectId'], task['referenceIds'])))
        data, meta = next((data, meta) for data, meta, source_kind in loaded if source_kind == 'audio')
        return await VllmOmniScore(self.transport).score(config, ScoreRequest(
            data, meta['name'], melody_only=params['score_mode'] == 'melody'))

    async def cancel(self, config, external_id, *, recovery_cache=None):
        if config.get('protocol') in {'opendev_magi', 'sandai_magi'}:
            return await self._profile_adapter(config).cancel(config, external_id)
        if config.get('protocol') == 'higgsfield_open':
            return await self.higgsfield_open.cancel(config, external_id, recovery_cache=recovery_cache)
        adapter = self._profile_adapter(config)
        if adapter:
            return await adapter.cancel(config, external_id)
        if config.get('protocol') != 'vllm_omni':
            return await super().cancel(config, external_id)
        try:
            async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport, trust_env=trust_environment(config['url'], config=config), timeout=15) as client:
                async with client.stream('DELETE', endpoint(config['url'], '/videos') + '/' + quote(external_id, safe=''), headers=auth_headers(config)) as response:
                    await checked(response, stage='cancel', secrets=(config.get('apiKey', ''),))
        except httpx.TimeoutException:
            raise transport_failure('cancel', timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure('cancel') from None
