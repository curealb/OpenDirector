"""Capability adapters: the only place operations reach a model API.

Each adapter declares the capabilities it serves for a configuration and turns
capability requests (opendirector.domain.providers.capabilities) into that API's calls.
Adding a model means adding or extending an adapter; operations stay unchanged.
"""

import asyncio
import base64
import io
import json
import logging
import math
import re
import zipfile
from io import BytesIO
from urllib.parse import quote, urlsplit

import httpx
import numpy as np
from PIL import Image, UnidentifiedImageError

from opendirector.domain.generation import GenerationError, GenerationFailure
from opendirector.domain.library.assets import MAX_ASSET_BYTES
from opendirector.domain.providers.capability_messages import constraint_rejection
from opendirector.domain.providers.capabilities import (BodyCapture, BodyRequest, CameraRequest, CameraTrack, ChatRequest, CutoutRequest,
                                          DepthRequest, EditMask, ImageRequest, MediaResult, MusicRequest, ScoreRequest, Segment,
                                          SegmentRequest, SpeechRequest, TrackRequest, Tracks, VideoEditRequest, VideoRequest)
from opendirector.domain.input_rules import input_rules
from opendirector.domain.media.image_inputs import image_input_policy, validate_image_request
from opendirector.domain.providers import bailian
from opendirector.domain.providers.bigmodel_image import validate_bigmodel_image
from opendirector.domain.providers.minimax_image import validate_minimax_image_reference
from opendirector.domain.providers.minimax_speech import validate_minimax_speech_input
from opendirector.media import heif_type
from opendirector.domain.providers.moss_image import validate_moss_image_prompt, validate_moss_image_size
from opendirector.domain.providers.moss_speech import validate_moss_speech_input
from opendirector.domain.providers.omni_capabilities import RequestConstraints
from opendirector.domain.providers.zhipu_speech import validate_zhipu_speech_input
from opendirector.domain.projects import ProjectError
from opendirector.domain.providers.request_constraints import constraint_failure
from opendirector.integrations.generation_errors import checked, protocol_failure, provider_failure, transport_failure
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, auth_headers, trust_environment
from opendirector.integrations.reference_inputs import data_uri, image_type, request_size
from opendirector.integrations.volcengine import DEFAULT_POLL_RETRY_DELAYS, VolcengineGeneration, bounded, endpoint, retry_poll
from opendirector.media import processing as media
from opendirector.media.async_work import blocking
from opendirector.ports.execution import report_generation_activity


logger = logging.getLogger(__name__)

def _client(adapter, config, timeout=240):
    return httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=adapter.transport, trust_env=trust_environment(config['url'], config=config),
                             timeout=httpx.Timeout(timeout, connect=15), follow_redirects=False)


async def _call(stage, work):
    try:
        return await work()
    except httpx.TimeoutException as failure:
        raise transport_failure(stage, timeout=True, kind=type(failure).__name__) from None
    except httpx.HTTPError as failure:
        raise transport_failure(stage, kind=type(failure).__name__) from None
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise protocol_failure(stage) from None

def image_parts(images, field='image'):
    """Multipart parts for reference pictures.

    The type is detected from the bytes and drives both the declared Content-Type
    and the filename, because gpt-image validates what is declared: a JPEG sent
    as image/png is a request error, not a decode problem. One picture keeps the
    plain `image` part; several use the caller's field, `image[]` for OpenAI.
    """
    parts = []
    for index, data in enumerate(images, 1):
        mime = image_type(data) or 'image/png'
        extension = {'image/jpeg': 'jpg', 'image/webp': 'webp'}.get(mime, 'png')
        parts.append((field if len(images) > 1 else 'image', (f'image_{index}.{extension}', data, mime)))
    return parts


def _decoded(data):
    """Identify a returned picture by signature, never by the service's label."""
    if len(data) > MAX_ASSET_BYTES:
        raise ProjectError('生成图片超过 50 MB。', 413)
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return MediaResult(data, 'png')
    if data.startswith(b'\xff\xd8'):
        return MediaResult(data, 'jpg')
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return MediaResult(data, 'webp')
    raise protocol_failure('submit')


def _result_url(value, stage):
    if not isinstance(value, str) or len(value) > 16384:
        raise protocol_failure(stage)
    url = urlsplit(value)
    if url.scheme not in {'http', 'https'} or not url.hostname or url.username or url.password:
        raise protocol_failure(stage)
    url.port
    return value


async def _download_moss_result(adapter, config, url):
    async def read():
        _result_url(url, 'download')
        base, target = urlsplit(config['url']), urlsplit(url)
        headers = auth_headers(config) if (base.scheme, base.netloc) == (target.scheme, target.netloc) else {}
        async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=adapter.transport,
                trust_env=trust_environment(url, config=config), timeout=httpx.Timeout(240, connect=15),
                follow_redirects=False) as client:
            async with client.stream('GET', url, headers=headers) as response:
                return await bounded(response, stage='download', secrets=(config.get('apiKey', ''),))
    return await _call('download', read)


class ModelAdapter:
    capabilities: frozenset[str] = frozenset()
    supports_native_mask = False

    def __init__(self, transport=None, poll_interval=3, retry_delays=DEFAULT_POLL_RETRY_DELAYS):
        self.transport, self.poll_interval, self.retry_delays = transport, poll_interval, retry_delays

    def image_parameters(self, width, height, **options):
        """Only adapters with an exact image-route projection supply fields."""
        return {}

    async def image(self, config, request: ImageRequest) -> MediaResult:
        raise ProjectError('所选模型不支持图片生成。', 409)

    async def cutout(self, config, request: CutoutRequest) -> MediaResult:
        raise ProjectError('所选模型不支持主体抠图。', 409)

    async def video(self, config, request: VideoRequest, *, submitted=None) -> MediaResult:
        raise ProjectError('所选模型不支持视频生成。', 409)

    async def edit_video(self, config, request: VideoEditRequest, *, remote_job=None) -> MediaResult:
        raise ProjectError('所选模型不支持视频局部重绘。', 409)

    async def cancel_video(self, config, external_id):
        return 'unsupported'

    async def video_status(self, config, external_id):
        """Observe an existing call, without submitting or downloading a result."""
        return 'unsupported'

    async def speech(self, config, request: SpeechRequest) -> MediaResult:
        raise ProjectError('所选模型不支持语音合成。', 409)

    async def music(self, config, request: MusicRequest) -> MediaResult:
        raise ProjectError('所选模型不支持音乐生成。', 409)

    async def score(self, config, request: ScoreRequest) -> str:
        raise ProjectError('所选模型不支持音乐扒谱。', 409)

    async def chat(self, config, request: ChatRequest) -> str:
        raise ProjectError('所选模型不支持对话。', 409)

    async def segment(self, config, request: SegmentRequest) -> list[Segment]:
        raise ProjectError('所选模型不支持图像分割。', 409)

    async def track(self, config, request: TrackRequest) -> Tracks:
        raise ProjectError('所选模型不支持视频抠像。', 409)

    async def depth(self, config, request: DepthRequest) -> MediaResult:
        raise ProjectError('所选模型不支持深度动作捕捉。', 409)

    async def camera(self, config, request: CameraRequest) -> CameraTrack:
        raise ProjectError('所选模型不支持相机与场景估计。', 409)

    async def bodies(self, config, request: BodyRequest) -> BodyCapture:
        raise ProjectError('所选模型不支持三维人体重建。', 409)


class _BailianAdapter(ModelAdapter):
    stage = 'submit'

    def _native_url(self, config):
        return endpoint(bailian.native_api_base(config['url']), '/services/aigc/multimodal-generation/generation')

    async def _submit(self, config, payload):
        secrets = (config.get('apiKey', ''),)

        async def work():
            async with _client(self, config, timeout=600) as client:
                async with client.stream('POST', self._native_url(config), headers=auth_headers(config),
                                         json=payload) as response:
                    value = json.loads(await bounded(response, stage=self.stage, secrets=secrets))
            if value.get('code'):
                raise provider_failure(value, stage=self.stage, http_status=200, secrets=secrets)
            return value['output']

        return await _call(self.stage, work)


class BailianImages(_BailianAdapter):
    capabilities = frozenset({'image.generate'})

    async def image(self, config, request: ImageRequest, *, result_ready=None) -> MediaResult:
        bailian.validate_image_input(request.prompt, has_images=request.image is not None or bool(request.references))
        payload = {'model': config['modelId'],
                   'input': {'messages': [{'role': 'user', 'content': [{'text': request.prompt}]}]},
                   'parameters': {'size': f'{request.width}*{request.height}'}}
        output = await self._submit(config, payload)
        try:
            choices = output['choices']
            if not isinstance(choices, list) or len(choices) != 1:
                raise protocol_failure('submit')
            content = choices[0]['message']['content']
            if not isinstance(content, list):
                raise protocol_failure('submit')
            urls = [item['image'] for item in content if isinstance(item, dict) and 'image' in item]
            if len(urls) != 1:
                raise protocol_failure('submit')
            url = _result_url(urls[0], 'submit')
        except (KeyError, TypeError, IndexError):
            raise protocol_failure('submit') from None
        if result_ready:
            await result_ready('png', url)
        return MediaResult(await self.download(config, url), 'png')

    async def download(self, config, url):
        _result_url(url, 'download')
        _, data = await VolcengineGeneration(None, transport=self.transport, retry_delays=self.retry_delays).resume_result(
            config, 'png', url, public_only=True)
        return await blocking(BigModelImages._png, data)


class BailianSpeech(_BailianAdapter):
    capabilities = frozenset({'audio.speech'})

    async def speech(self, config, request: SpeechRequest, *, result_ready=None) -> MediaResult:
        from opendirector.domain.voices import effective_speech_voice
        bailian.validate_speech_input(request.text, request.voice)
        payload = {'model': config['modelId'], 'input': {
            'text': request.text, 'voice': effective_speech_voice(config, request.voice)}}
        output = await self._submit(config, payload)
        try:
            url = _result_url(output['audio']['url'], 'submit')
        except (KeyError, TypeError, IndexError):
            raise protocol_failure('submit') from None
        if result_ready:
            await result_ready('wav', url)
        return MediaResult(await self.download(config, url), 'wav')

    async def download(self, config, url):
        _result_url(url, 'download')
        _, data = await VolcengineGeneration(None, transport=self.transport, retry_delays=self.retry_delays).resume_result(
            config, 'wav', url, public_only=True)
        if not (data[:4] == b'RIFF' and data[8:12] == b'WAVE'):
            raise protocol_failure('download')
        return data


class BigModelImages(ModelAdapter):
    """BigModel's synchronous GLM-Image API, with a recoverable result locator."""

    capabilities = frozenset({'image.generate'})

    async def image(self, config, request: ImageRequest, *, result_ready=None, watermark=True) -> MediaResult:
        validate_bigmodel_image(request.prompt, request.width, request.height,
                                has_images=request.image is not None or bool(request.references))
        payload = dict(model=config['modelId'], prompt=request.prompt, size=f'{request.width}x{request.height}',
                       watermark_enabled=watermark)

        async def submit():
            secrets = (config.get('apiKey', ''),)
            async with _client(self, config) as client:
                async with client.stream('POST', endpoint(config['url'], '/images/generations'),
                                         headers=auth_headers(config), json=payload) as response:
                    value = json.loads(await bounded(response, stage='submit', secrets=secrets))
            if value.get('error'):
                raise provider_failure(value, stage='submit', http_status=200, secrets=secrets)
            if not isinstance(value['data'], list) or len(value['data']) != 1:
                raise protocol_failure('submit')
            return _result_url(value['data'][0]['url'], 'submit')

        # A timed-out paid submission is never retried automatically.
        url = await _call('submit', submit)
        if result_ready:
            await result_ready('png', url)
        return MediaResult(await self.download(config, url), 'png')

    async def download(self, config, url):
        # Pin public destinations and recheck redirects; never send the API key to a CDN.
        _, data = await VolcengineGeneration(None, self.transport).resume_result(config, 'png', url, public_only=True)
        return await blocking(self._png, data)

    @staticmethod
    def _png(data):
        try:
            with Image.open(BytesIO(data)) as image:
                if image.format not in {'PNG', 'JPEG', 'WEBP'} or image.width * image.height > 2 ** 22:
                    raise protocol_failure('download')
                image.verify()
            with Image.open(BytesIO(data)) as image:
                output = BytesIO()
                image.convert('RGBA' if image.mode in {'RGBA', 'LA', 'P'} else 'RGB').save(output, format='PNG')
                data = output.getvalue()
            if len(data) > MAX_ASSET_BYTES:
                raise protocol_failure('download')
            return data
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
            raise protocol_failure('download') from None


class MossImages(ModelAdapter):
    capabilities = frozenset({'image.generate'})

    async def image(self, config, request: ImageRequest, *, result_ready=None, watermark=True) -> MediaResult:
        if request.image is not None or request.references:
            raise ProjectError('MOSS 图片生成不支持参考图片或图片编辑。', 422, code='moss_image_reference')
        validate_moss_image_prompt(request.prompt)
        validate_moss_image_size(request.width, request.height)
        payload = dict(model=config['modelId'], prompt=request.prompt, size=f'{request.width}x{request.height}',
                       n=1, response_format='url', prompt_enhance=False, output_watermark={'enabled': watermark})

        async def submit():
            async with _client(self, config, timeout=900) as client:
                async with client.stream('POST', endpoint(config['url'], '/images/generations'),
                                         headers=auth_headers(config), json=payload) as response:
                    value = json.loads(await bounded(response, stage='submit', secrets=(config.get('apiKey', ''),)))
            results = value['data']
            if not isinstance(results, list) or len(results) != 1:
                raise protocol_failure('submit')
            return _result_url(results[0]['url'], 'submit')

        url = await _call('submit', submit)
        if result_ready:
            await result_ready('png', url)
        return MediaResult(await self.download(config, url), 'png')

    async def download(self, config, url):
        data = await _download_moss_result(self, config, url)
        if not data.startswith(b'\x89PNG\r\n\x1a\n'):
            raise protocol_failure('download')
        return data


class MossSpeech(ModelAdapter):
    capabilities = frozenset({'audio.speech'})

    async def speech(self, config, request: SpeechRequest, *, result_ready=None) -> MediaResult:
        validate_moss_speech_input(request.text, request.voice)
        payload = dict(model=config['modelId'], input=request.text, voice_id=request.voice,
                       response_format='mp3', delivery_method='url', stream=False)

        async def submit():
            secrets = (config.get('apiKey', ''),)
            async with _client(self, config) as client:
                async with client.stream('POST', endpoint(config['url'], '/audio/speech'),
                                         headers=auth_headers(config), json=payload) as response:
                    value = json.loads(await bounded(response, stage='submit', secrets=secrets))
            if value.get('error') or value.get('status', 'SUCCESS') != 'SUCCESS':
                raise provider_failure(value, stage='submit', http_status=200, secrets=secrets)
            if value.get('object', 'audio.speech') != 'audio.speech' or value.get('response_format', 'mp3') != 'mp3':
                raise protocol_failure('submit')
            return _result_url(value['url'], 'submit')

        url = await _call('submit', submit)
        if result_ready:
            await result_ready('mp3', url)
        return MediaResult(await self.download(config, url), 'mp3')

    async def download(self, config, url):
        data = await _download_moss_result(self, config, url)
        if not _is_mp3(data):
            raise protocol_failure('download')
        return data


def _is_mp3(data):
    mpeg_frame = len(data) >= 4 and data[0] == 0xff and data[1] & 0xe0 == 0xe0 and data[1] & 0x06
    return data.startswith(b'ID3') or bool(mpeg_frame)


class MinimaxSpeech(ModelAdapter):
    """MiniMax synchronous T2A v2, non-streaming, answering with a result URL."""
    capabilities = frozenset({'audio.speech'})

    async def speech(self, config, request: SpeechRequest, *, result_ready=None) -> MediaResult:
        validate_minimax_speech_input(request.text, request.voice)
        payload = {'model': config['modelId'], 'text': request.text, 'stream': False,
                   'voice_setting': {'voice_id': request.voice}, 'audio_setting': {'format': 'mp3'},
                   'output_format': 'url'}

        async def submit():
            secrets = (config.get('apiKey', ''),)
            async with _client(self, config) as client:
                async with client.stream('POST', endpoint(config['url'], '/t2a_v2'),
                                         headers=auth_headers(config), json=payload) as response:
                    value = json.loads(await bounded(response, stage='submit', secrets=secrets, limit=1024 * 1024))
            # Errors arrive as HTTP 200 with a nonzero base_resp.status_code.
            status = value['base_resp']['status_code']
            if type(status) is not int:
                raise protocol_failure('submit')
            if status != 0:
                raise provider_failure({'code': status, 'request_id': value.get('trace_id')}, stage='submit',
                                       http_status=200, secrets=secrets, provider='minimax')
            if type(value['data']['status']) is not int or value['data']['status'] != 2:
                raise protocol_failure('submit')
            return _result_url(value['data']['audio'], 'submit')

        url = await _call('submit', submit)
        if result_ready:
            await result_ready('mp3', url)
        return await self.download(config, url)

    async def download(self, config, url):
        # The signed result URL is public storage: it never receives the API key.
        _, data = await VolcengineGeneration(None, transport=self.transport, retry_delays=self.retry_delays).resume_result(
            config, 'mp3', url, public_only=True)
        if not _is_mp3(data):
            raise protocol_failure('download')
        return MediaResult(data, 'mp3')


class MinimaxH3Images(ModelAdapter):
    capabilities = frozenset({'image.generate', 'image.edit'})
    max_images = 16

    @staticmethod
    def generation_parameters(size):
        return dict(size=size, n=1, output_format='png', response_format='url')

    def image_parameters(self, width, height, *, has_images=True, native_mask=False, strength=None, seed=None, extra=None):
        if native_mask:
            raise ProjectError('当前图片服务不支持选区输入。', 422, code='image_input_mask')
        ratio = min(3, max(1 / 3, width / height))
        scale = 2048 / math.sqrt(ratio)
        width, height = round(scale * ratio), round(scale)
        width, height = min(width, 3 * height), min(height, 3 * width)
        return {**self.generation_parameters(f'{width}x{height}'), 'width': width, 'height': height}

    async def image(self, config, request: ImageRequest) -> MediaResult:
        if request.mask is not None or request.reference is not None:
            raise ProjectError('当前图片服务不支持选区输入。', 422, code='image_input_mask')
        images = [*([request.image] if request.image is not None else []), *request.references]
        if len(images) > self.max_images:
            raise ProjectError('MiniMax H3 图片编辑最多接受 16 张参考图。', 422, code='minimax_image_count')
        encoded = []
        for data in images:
            if len(data) > 64 * 1024 * 1024:
                raise ProjectError('MiniMax H3 图片参考请求超过 64 MiB。', 413, code='minimax_image_bytes')
            mime = image_type(data) or heif_type(data)
            try:
                with Image.open(io.BytesIO(data)) as image:
                    dimensions = image.size
                    validate_minimax_image_reference(mime, *dimensions)
                    image.load()
            except (OSError, ValueError, EOFError, Image.DecompressionBombError):
                dimensions = (None, None)
            validate_minimax_image_reference(mime, *dimensions)
            encoded.append(data_uri(data, mime))
        parameters = self.image_parameters(request.width, request.height, has_images=bool(images))
        return await self.generate(config, request.prompt, parameters['size'], encoded)

    async def generate(self, config, prompt, size, images, *, result_ready=None):
        payload = {'model': config['modelId'], 'prompt': prompt, **self.generation_parameters(size)}
        route = '/images/generations'
        if images:
            route = '/images/edits'
            payload['images'] = [{'image_url': image} for image in images]
        request_size(payload, 64 * 1024 * 1024)

        async def submit():
            async with _client(self, config, timeout=600) as client:
                secrets = (config.get('apiKey', ''),)
                async with client.stream('POST', endpoint(config['url'], route),
                                         headers=auth_headers(config), json=payload) as response:
                    value = json.loads(await bounded(response, stage='submit', secrets=secrets, limit=1024 * 1024))
                result = value['data'][0]
                if result.get('error'):
                    raise provider_failure(result, stage='submit', http_status=200, secrets=secrets)
                return _result_url(result['url'], 'submit')

        url = await _call('submit', submit)
        if result_ready:
            await result_ready('png', url)
        return await self.download(config, url)

    async def download(self, config, url):
        _, data = await VolcengineGeneration(None, transport=self.transport).resume_result(
            config, 'png', url, public_only=True)
        if not data.startswith(b'\x89PNG\r\n\x1a\n'):
            raise protocol_failure('download')
        return MediaResult(data, 'png')


class ZhipuSpeech(ModelAdapter):
    """Zhipu BigModel GLM-TTS on /audio/speech.

    The service only offers WAV or raw PCM, and its streaming mode returns PCM
    chunks over SSE, so a non-streaming WAV request is the only complete
    container. A 200 response is accepted only when the body is a RIFF/WAVE file:
    the service also reports some errors as JSON with HTTP 200.
    """

    capabilities = frozenset({'audio.speech'})

    async def speech(self, config, request: SpeechRequest, *, result_ready=None, watermark=True) -> MediaResult:
        validate_zhipu_speech_input(request.text, request.voice)
        payload = dict(model=config['modelId'], input=request.text, voice=request.voice,
                       response_format='wav', stream=False, watermark_enabled=watermark)
        secrets = (config.get('apiKey', ''),)

        async def submit():
            async with _client(self, config) as client:
                async with client.stream('POST', endpoint(config['url'], '/audio/speech'),
                                         headers=auth_headers(config), json=payload) as response:
                    return await bounded(response, stage='submit', secrets=secrets)

        data = await _call('submit', submit)
        if not (data[:4] == b'RIFF' and data[8:12] == b'WAVE'):
            try:
                value = json.loads(data)
            except (ValueError, UnicodeError):
                value = None
            if isinstance(value, dict) and value.get('error'):
                raise provider_failure(value, stage='submit', http_status=200, secrets=secrets)
            raise protocol_failure('submit')
        return MediaResult(bytes(data), 'wav')


class OpenAIImages(ModelAdapter):
    """OpenAI Images API: /images/generations and multipart /images/edits.

    vLLM-Omni serves the same routes and also honours `strength` and free sizes.
    `gpt-image` models always answer with base64 and reject `response_format`, so
    those configurations turn the flag off and send multiple references as
    repeated `image[]` parts.
    """

    capabilities = frozenset({'image.generate', 'image.edit'})
    supports_native_mask = True
    OPENAI_SIZES = ((1024, 1024), (1536, 1024), (1024, 1536))

    def __init__(self, transport=None, poll_interval=3, *, free_size=False, max_edge=1536, grid=16, strength=False, max_images=1,
                 transparent=False, response_format=True, reference_field='image', image_policy=None, legacy_image_policy=False,
                 request_timeout=240):
        super().__init__(transport, poll_interval)
        self.free_size, self.max_edge, self.grid = free_size, max_edge, grid
        self.request_timeout = request_timeout
        # img2img services honour strength; instruction editors ignore it.
        self.strength, self.max_images = strength, max_images
        # gpt-image omits `response_format`: it is documented base64 output only.
        self.response_format, self.reference_field = response_format, reference_field
        self.image_policy = image_policy
        self.legacy_image_policy = legacy_image_policy
        # Models with an RGBA decoder can lift a subject onto transparency.
        self.capabilities = type(self).capabilities | ({'image.cutout'} if transparent else set())

    def size(self, width, height):
        """The nearest size this service renders; operations resample the result themselves."""
        if not self.free_size:
            ratio = width / height
            return min(self.OPENAI_SIZES, key=lambda item: abs(item[0] / item[1] - ratio))
        scale = min(1.0, self.max_edge / max(width, height))
        # Diffusion latents need both axes on the service's pixel grid.
        return tuple(max(256, int(round(value * scale / self.grid)) * self.grid) for value in (width, height))

    def image_parameters(self, width, height, *, has_images=True, native_mask=False, strength=None, seed=None, extra=None):
        """The same scalar values drive capability checks and HTTP serialization."""
        width, height = (width, height) if native_mask else self.size(width, height)
        parameters = {'width': width, 'height': height, 'size': f'{width}x{height}', **(extra or {})}
        if not has_images:
            parameters['n'] = 1
        if self.response_format:
            parameters['response_format'] = 'b64_json'
        if self.free_size:
            parameters['output_format'] = 'png'
            if seed is not None:
                parameters['seed'] = seed
        if has_images and strength is not None and (self.strength or native_mask):
            parameters['strength'] = round(min(max(strength, 0.0), 1.0), 3)
        return parameters

    async def cutout(self, config, request: CutoutRequest) -> MediaResult:
        if 'image.cutout' not in self.capabilities:
            return await super().cutout(config, request)
        subject = request.subject or 'the main subject'
        # The model's documented RGBA prompt form; transparency comes from its alpha decoder.
        prompt = (f'This is an RGBA image with transparency. Extract {subject} from the photo, keeping its exact '
                  'appearance and edges. The image has alpha channel and the background is transparent.')
        return await self.image(config, ImageRequest(prompt=prompt, width=request.width, height=request.height, image=request.image),
                                extra={'background': 'transparent'})

    async def image(self, config, request: ImageRequest, *, extra=None) -> MediaResult:
        policy = self.image_policy or {**image_input_policy(config), 'maxImages': self.max_images}
        if not self.legacy_image_policy:
            validate_image_request(request, policy)
        secrets = (config.get('apiKey', ''),)
        images = [*([request.image] if request.image is not None else []), *request.references]
        if self.legacy_image_policy:
            # Only persisted tasks accepted before image policies existed use
            # the original request shape, including its original image count.
            images = images[:self.max_images]
        parameters = self.image_parameters(request.width, request.height, has_images=bool(images),
            native_mask=request.mask is not None, strength=request.strength, seed=request.seed, extra=extra)
        frozen = policy.get('requestConstraints')
        if frozen is not None and not self.legacy_image_policy:
            counts = {'text': 1, 'image': len(images), 'mask_image': int(request.mask is not None),
                      'reference_image': int(request.reference is not None)}
            failure = constraint_failure(RequestConstraints.model_validate(frozen), counts, parameters)
            if failure:
                code, message = constraint_rejection(*failure)
                raise ProjectError(message, 422, code=code)
        # Width/height describe the parsed size; the image API accepts one size field.
        fields = {key: value for key, value in parameters.items() if key not in {'width', 'height'}}

        async def work():
            async with _client(self, config, timeout=self.request_timeout) as client:
                if not images:
                    payload = {'model': config['modelId'], 'prompt': request.prompt, **fields}
                    async with client.stream('POST', endpoint(config['url'], '/images/generations'),
                                             headers=auth_headers(config), json=payload) as response:
                        value = json.loads(await bounded(response, stage='submit', secrets=secrets))
                else:
                    form = {'model': config['modelId'], 'prompt': request.prompt,
                            **{key: f'{item:.3f}' if key == 'strength' else str(item) for key, item in fields.items()}}
                    files = image_parts(images, self.reference_field)
                    if request.mask is not None:
                        native = policy['nativeMask']
                        files.append((native['field'], ('mask.png', request.mask, 'image/png')))
                        if request.reference is not None:
                            files.append((native['referenceField'], ('reference.png', request.reference, 'image/png')))
                    async with client.stream('POST', endpoint(config['url'], '/images/edits'), headers=auth_headers(config),
                                             data=form, files=files, extensions={'model_parameters': {'fields': form, 'file_count': len(files)}}) as response:
                        value = json.loads(await bounded(response, stage='submit', secrets=secrets))
                result = value['data'][0]
                if result.get('b64_json'):
                    return base64.b64decode(result['b64_json'], validate=True)
                # Compatible APIs can return a CDN URL even when base64 was requested.
                # Reuse the generation downloader, which sends no API key to the CDN.
                async def download():
                    target, base = urlsplit(result['url']), urlsplit(config['url'])
                    if (target.scheme, target.netloc) != (base.scheme, base.netloc):
                        _, data = await VolcengineGeneration(None, transport=self.transport).resume_result(
                            config, 'png', result['url'], public_only=True)
                        return data
                    async with client.stream('GET', result['url'], headers=auth_headers(config)) as response:
                        return await bounded(response, stage='download', secrets=secrets)
                return await _call('download', download)

        return _decoded(await _call('submit', work))


class ArkImageEdits(ModelAdapter):
    """Instruction edits through Ark's JSON generation endpoint with reference images."""

    capabilities = frozenset({'image.edit'})
    # Use the shared reference count limit across Ark's Seedream variants.
    max_images = 10

    def __init__(self, transport=None, poll_interval=3, *, image_policy=None, legacy_image_policy=False):
        super().__init__(transport, poll_interval)
        self.image_policy = image_policy
        self.legacy_image_policy = legacy_image_policy
        if image_policy is not None:
            self.max_images = min(type(self).max_images, image_policy['maxImages'])

    async def image(self, config, request: ImageRequest) -> MediaResult:
        policy = self.image_policy or image_input_policy(config)
        if not self.legacy_image_policy:
            validate_image_request(request, {**policy, 'maxImages': self.max_images, 'nativeMask': None})
        width, height = request.width, request.height
        if not 1 / 16 <= width / height <= 16:
            raise ProjectError('火山方舟图片编辑的输出宽高比须在 1:16 至 16:1 之间。', 422)
        # A 2K square's pixel count fits the explicit-size ranges of Seedream
        # 4.x and 5.x. Preserve the requested aspect ratio without naming a model.
        scale = 2048 / math.sqrt(width * height)
        width, height = round(width * scale), round(height * scale)
        width, height = min(width, 16 * height), min(height, 16 * width)
        images = [request.image, *request.references] if request.image is not None else list(request.references)
        if self.legacy_image_policy and len(images) > self.max_images:
            raise ProjectError('火山方舟图片编辑最多支持 10 张参考图片。', 422)
        refs = []
        for image in images:
            mime = image_type(image)
            if not mime:
                raise ProjectError('参考图片格式无效。', 422)
            if len(image) > 30 * 1024 * 1024:
                raise ProjectError('火山方舟图片编辑的单张参考图片不能超过 30 MB。', 413)
            refs.append(data_uri(image, mime))
        ark = VolcengineGeneration(None, transport=self.transport)
        data = await ark.generate_image(
            config, request.prompt, {'size': f'{width}x{height}', 'response_format': 'b64_json'},
            refs, request_bytes=64 * 1024 * 1024,
        )
        suffix = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}.get(image_type(data))
        if not suffix:
            raise protocol_failure('submit')
        return MediaResult(data, suffix)


class VllmOmniVideo(ModelAdapter):
    """vLLM-Omni MiniMax-H3 async /videos jobs: text- and first-frame-to-video, and latent-mask
    editing that redraws masked picture/sound of a source clip, all with audio."""

    capabilities = frozenset({'video.generate', 'video.first_frame', 'video.edit'})
    FPS = 24
    RATIOS = {'21:9': 21 / 9, '16:9': 16 / 9, '4:3': 4 / 3, '1:1': 1.0, '3:4': 3 / 4, '9:16': 9 / 16}
    MAX_PIXELS = 768 * 1344
    MAX_SECONDS = 15

    @classmethod
    def frames(cls, seconds):
        """Nearest H3 length on the 17n+5 frame grid, within 4-15 seconds."""
        steps = round((seconds * cls.FPS - 5) / 17)
        return 17 * min(max(steps, 6), 20) + 5

    @classmethod
    def canvas(cls, width, height):
        """The largest 32-pixel-grid canvas of this aspect within H3's pixel budget."""
        scale = min(1.0, (cls.MAX_PIXELS / (width * height)) ** 0.5)
        return max(256, int(width * scale) // 32 * 32), max(256, int(height * scale) // 32 * 32)

    @classmethod
    def ratio(cls, width, height):
        return min(cls.RATIOS, key=lambda name: abs(cls.RATIOS[name] - width / height))

    @classmethod
    def picture_mask(cls, mask: EditMask | None, frames: int):
        if mask is None:
            return 0.0
        region = [[min(max(value, 0.0), 1.0) * mask.level for value in row] for row in (mask.region or ((1.0,),))]
        if mask.start is None and mask.end is None:
            return region if mask.region else mask.level
        start, end = (mask.start or 0) * cls.FPS, (mask.end if mask.end is not None else frames) * cls.FPS
        idle = [[0.0] * len(region[0]) for _ in region]
        # Frame-space [T, h, w]: the service area-resizes h, w and pools frames onto latents.
        return [region if start <= index < end else idle for index in range(frames)]

    @classmethod
    def sound_mask(cls, mask: EditMask | None, frames: int):
        if mask is None:
            return 0.0
        if mask.start is None and mask.end is None:
            return mask.level
        steps = round(frames * 5 / 3)  # 40 audio latents per second at 24 fps.
        seconds = frames / cls.FPS
        start, end = mask.start or 0, mask.end if mask.end is not None else seconds
        return [mask.level if start <= index * seconds / steps < end else 0.0 for index in range(steps)]

    async def _remote_job(self, remote_job, config, fields, files):
        async def run(submitted=None):
            return await self._job(config, fields, files, submitted)
        return await (remote_job(run) if remote_job else run())

    async def _job(self, config, fields, files, submitted):
        headers, secrets = auth_headers(config), (config.get('apiKey', ''),)
        base = endpoint(config['url'], '/videos')
        stage = 'submit'
        try:
            async with _client(self, config) as client:
                parts = [(name, (None, value)) for name, value in fields.items()] + files
                async with client.stream('POST', base, headers=headers, files=parts, extensions={'model_parameters': {'fields': fields, 'file_count': len(files)}}) as response:
                    external_id = json.loads(await bounded(response, stage=stage, secrets=secrets))['id']
                if not isinstance(external_id, str) or not external_id or len(external_id) > 200:
                    raise protocol_failure(stage)
                if submitted:
                    await submitted(external_id)
                stage = 'poll'
                url = base + '/' + quote(external_id, safe='')
                async def read_status():
                    async with client.stream('GET', url, headers=headers) as response:
                        return json.loads(await bounded(response, stage=stage, secrets=secrets))
                while True:
                    value = await retry_poll(read_status, self.retry_delays)
                    status = value.get('status')
                    if status == 'completed':
                        stage = 'download'
                        async with client.stream('GET', url + '/content', headers=headers) as response:
                            return MediaResult(await bounded(response, stage=stage, secrets=secrets), 'mp4')
                    if status in {'failed', 'cancelled', 'expired'}:
                        raise provider_failure(value, stage=stage, secrets=secrets)
                    if status not in {'queued', 'in_progress', 'running'}:
                        raise protocol_failure(stage)
                    report_generation_activity(stage='queued' if status == 'queued' else 'running')
                    await asyncio.sleep(self.poll_interval)
        except httpx.TimeoutException:
            raise transport_failure(stage, timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure(stage) from None
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise protocol_failure(stage) from None

    @classmethod
    def video_parameters(cls, seconds, *, first_frame=False, aspect_ratio='16:9', seed=None):
        fields = {'fps': cls.FPS, 'num_frames': cls.frames(seconds)}
        if seed is not None:
            fields['seed'] = seed
        extra = {'task': 'fl2va'} if first_frame else {
            'task': 't2va', 'aspect_ratio': aspect_ratio if aspect_ratio in cls.RATIOS else '16:9'}
        return fields, extra

    @classmethod
    def edit_parameters(cls, seconds, width, height):
        if not 4 <= seconds <= cls.MAX_SECONDS + 0.05:
            raise ProjectError(f'单次视频局部重绘需要 4–{cls.MAX_SECONDS} 秒的片段。', 422)
        frames = cls.frames(seconds)
        width, height = cls.canvas(width, height)
        return ({'fps': cls.FPS, 'num_frames': frames, 'size': f'{width}x{height}'},
                {'task': 't2va', 'aspect_ratio': cls.ratio(width, height), 'duration': frames / cls.FPS})

    @staticmethod
    def _fields(config, prompt, values, extra, avoid=''):
        fields = {'model': config['modelId'], 'prompt': prompt,
                  **{key: str(value) for key, value in values.items()}, 'extra_params': json.dumps(extra)}
        if avoid:
            fields['negative_prompt'] = avoid
        return fields

    async def video(self, config, request: VideoRequest, *, submitted=None) -> MediaResult:
        fields = self._fields(config, request.prompt, *self.video_parameters(request.seconds,
            first_frame=request.first_frame is not None, aspect_ratio=request.aspect_ratio, seed=request.seed), request.avoid)
        files = []
        if request.first_frame is not None:
            files.append(('input_reference', ('first_frame.png', request.first_frame, 'image/png')))
        return await self._job(config, fields, files, submitted)

    @classmethod
    def _conformed(cls, data, width, height):
        with media.Workspace() as work:
            return media.conform(work.write('in.mp4', data), work.path / 'out.mp4', width=width, height=height, fps=cls.FPS).read_bytes()

    async def edit_video(self, config, request: VideoEditRequest, *, remote_job=None) -> MediaResult:
        values, extra = self.edit_parameters(request.seconds, request.width, request.height)
        frames = values['num_frames']
        width, height = map(int, values['size'].split('x'))
        source = await blocking(self._conformed, request.source, width, height)
        fields = self._fields(config, request.prompt, values, extra, request.avoid)
        files = [('source_video', ('source.mp4', source, 'video/mp4')),
                 ('video_noise_mask', ('video-mask.json', json.dumps(self.picture_mask(request.picture, frames)).encode(), 'application/json')),
                 ('audio_noise_mask', ('audio-mask.json', json.dumps(self.sound_mask(request.sound, frames)).encode(), 'application/json'))]
        return await self._remote_job(remote_job, config, fields, files)

    async def cancel_video(self, config, external_id):
        async def work():
            async with _client(self, config, timeout=15) as client:
                async with client.stream('DELETE', endpoint(config['url'], '/videos') + '/' + quote(external_id, safe=''),
                                         headers=auth_headers(config)) as response:
                    body = await bounded(response, stage='cancel', secrets=(config.get('apiKey', ''),))
                    # A successful DELETE may only acknowledge the request.
                    value = json.loads(body) if body else {}
                    if not isinstance(value, dict) or value.get('id') != external_id:
                        return 'requested'
                    return {'cancelled': 'confirmed', 'completed': 'completed', 'failed': 'failed',
                            'expired': 'failed'}.get(value.get('status'), 'requested')
        return await _call('cancel', work)

    async def video_status(self, config, external_id):
        async def work():
            async with _client(self, config, timeout=15) as client:
                async with client.stream('GET', endpoint(config['url'], '/videos') + '/' + quote(external_id, safe=''),
                                         headers=auth_headers(config)) as response:
                    value = json.loads(await bounded(response, stage='poll', secrets=(config.get('apiKey', ''),)))
                    if not isinstance(value, dict) or value.get('id') != external_id:
                        return 'unknown'
                    return {'cancelled': 'cancelled', 'completed': 'succeeded', 'failed': 'failed',
                            'expired': 'failed', 'queued': 'running', 'running': 'running',
                            'in_progress': 'running'}.get(value.get('status'), 'unknown')
        return await _call('poll', work)


class FastH3VideoEdit(VllmOmniVideo):

    capabilities = frozenset({'video.edit'})

    @classmethod
    def edit_parameters(cls, seconds, width, height):
        values, _ = super().edit_parameters(seconds, width, height)
        return {**values, 'num_inference_steps': 8, 'guidance_scale': 1}, {'task': 'ref2va', 'audio_flow_shift': 3}

    @classmethod
    def _last_edited_frame(cls, data, end: float | None):
        with media.Workspace() as work:
            path = work.write('in.mp4', data)
            moment = media.last_frame_time(path)
            if end is not None:
                moment = min(end - 1 / cls.FPS, moment)
            return media.frame_at(path, max(moment - 0.5 / cls.FPS, 0.0), work.path / 'frame.png')

    @classmethod
    def _source_still(cls, data, mask: EditMask | None):
        with media.Workspace() as work:
            path = work.write('in.mp4', data)
            moment = 0.0
            if mask is not None and mask.region is None and not mask.start and mask.end is not None:
                kept = math.ceil(mask.end * cls.FPS - 1e-6)
                if kept <= round(media.last_frame_time(path) * cls.FPS):
                    moment = max(kept - 0.5, 0.0) / cls.FPS
            return media.frame_at(path, moment, work.path / 'frame.png')

    async def edit_video(self, config, request: VideoEditRequest, *, remote_job=None) -> MediaResult:
        values, extra = self.edit_parameters(request.seconds, request.width, request.height)
        frames = values['num_frames']
        width, height = map(int, values['size'].split('x'))
        source = await blocking(self._conformed, request.source, width, height)
        fields = self._fields(config, '<Picture 1> ' + request.prompt, values, extra)
        masks = [('video_noise_mask', ('video-mask.json', json.dumps(self.picture_mask(request.picture, frames)).encode(), 'application/json')),
                 ('audio_noise_mask', ('audio-mask.json', json.dumps(self.sound_mask(request.sound, frames)).encode(), 'application/json'))]

        async def redraw(still):
            files = [('input_references', ('reference.png', still, 'image/png')), ('source_video', ('source.mp4', source, 'video/mp4')), *masks]
            return await self._remote_job(remote_job, config, fields, files)

        still = await blocking(self._source_still, source, request.picture)
        mask = request.picture
        if mask is not None and mask.region is not None:
            draft = await redraw(still)
            still = await blocking(self._last_edited_frame, draft.data, mask.end)
        return await redraw(still)


class OpenAISpeech(ModelAdapter):
    """OpenAI-compatible /audio/speech (also served by vLLM-Omni TTS)."""

    capabilities = frozenset({'audio.speech'})

    async def speech(self, config, request: SpeechRequest) -> MediaResult:
        # Self-hosted speech servers name their own speakers; "default" selects the model's.
        from opendirector.domain.voices import effective_speech_voice
        voice = effective_speech_voice(config, request.voice)
        payload = {'model': config['modelId'], 'input': request.text, 'voice': voice, 'response_format': 'mp3'}

        async def work():
            async with _client(self, config) as client:
                async with client.stream('POST', endpoint(config['url'], '/audio/speech'), headers=auth_headers(config),
                                         json=payload) as response:
                    return await bounded(response, stage='submit', secrets=(config.get('apiKey', ''),))
        return MediaResult(await _call('submit', work), 'mp3')


class VllmOmniMusic(ModelAdapter):
    """vLLM-Omni music models (MiniMax Music 3, YuE2) on /audio/speech.

    ``input`` carries the lyrics and ``instructions`` the style caption; both are
    required. ``max_new_tokens`` caps the length in audio frames at 25 per second.
    """

    capabilities = frozenset({'audio.music'})
    FRAMES_PER_SECOND = 25
    # Section tags without words: the models need non-empty lyrics, and an
    # arrangement with no sung text yields an instrumental piece.
    INSTRUMENTAL = '[intro]\n[verse]\n[chorus]\n[outro]'

    async def music(self, config, request: MusicRequest) -> MediaResult:
        payload = {'model': config['modelId'], 'input': request.lyrics.strip() or self.INSTRUMENTAL,
                   'instructions': request.style, 'response_format': 'mp3',
                   'max_new_tokens': round(request.max_seconds * self.FRAMES_PER_SECOND)}
        if request.seed is not None:
            payload['seed'] = request.seed
        if request.score:
            # YuE2 renders the supplied score: cot=melody follows its melody, cot=full also its chords.
            payload['extra_params'] = {'cot': request.score_mode, 'abc': request.score}

        async def work():
            # A full song is delivered only once the whole piece is rendered.
            async with _client(self, config, timeout=1800) as client:
                async with client.stream('POST', endpoint(config['url'], '/audio/speech'), headers=auth_headers(config),
                                         json=payload) as response:
                    return await bounded(response, stage='submit', secrets=(config.get('apiKey', ''),))
        return MediaResult(await _call('submit', work), 'mp3')


class VllmOmniScore(ModelAdapter):
    """SheetSage2 transcription (vLLM-Omni tools/sheetsage2_serve.py) on /audio/transcriptions.

    The recording goes up as a multipart file and ``text`` comes back as an ABC
    score; ``melody_only`` drops the chords.
    """

    capabilities = frozenset({'audio.score'})

    async def score(self, config, request: ScoreRequest) -> str:
        fields = {'model': config['modelId'], 'response_format': 'json', 'melody_only': 'true' if request.melody_only else 'false'}

        async def work():
            # A four-minute song takes about 10 s on one H200, but the service runs one request at a time.
            async with _client(self, config, timeout=1800) as client:
                async with client.stream('POST', endpoint(config['url'], '/audio/transcriptions'), headers=auth_headers(config),
                                         data=fields, files={'file': (request.filename, request.audio)},
                                         extensions={'model_parameters': {'fields': fields, 'file_count': 1}}) as response:
                    value = json.loads(await bounded(response, stage='submit', secrets=(config.get('apiKey', ''),)))
            score = value['text']
            if not isinstance(score, str) or not score.strip():
                raise ValueError('empty score')
            return score
        return await _call('submit', work)


def official_minimax_flash_chat(config):
    if config.get('modelId', '').lower() != 'minimax-m3.1-flash':
        return False
    url = urlsplit(config.get('url', ''))
    return (url.scheme == 'https'
            and url.hostname in {'api.minimax.cn', 'api.minimax.io'} and url.port in {None, 443})


def deepseek_flash_chat(config):
    model = (config or {}).get('modelId', '').lower().rsplit('/', 1)[-1]
    return model == 'deepseek-flash' or model.startswith('deepseek-v4.1-flash')


def self_hosted_qwen_json(config):
    return config.get('connectionType') == 'self_hosted' and config['modelId'] in {'Qwen3.8-27B', 'Qwen4-Max'}


class OpenAIChat(ModelAdapter):
    """Non-streaming Chat Completions for short operation-internal requests."""

    capabilities = frozenset({'text.chat'})
    THINKING = re.compile(r'<think>.*?</think>', re.S)

    async def chat(self, config, request: ChatRequest) -> str:
        from opendirector.integrations.chat_completions import token_limit_field

        payload = {'model': config['modelId'], 'messages': list(request.messages), token_limit_field(config): request.max_tokens, 'stream': False}
        if request.json_object and official_minimax_flash_chat(config):
            payload.pop('max_tokens', None)
            payload['max_completion_tokens'] = request.max_tokens
            payload['reasoning_effort'] = 'high' if request.thinking else 'low'
            payload['reasoning_split'] = True
        if request.json_object and config.get('connectionType') == 'self_hosted':
            model = config['modelId']
            think = request.thinking if request.thinking is not None else not model.startswith('Qwen')
            if model.startswith('Qwen'):
                payload['chat_template_kwargs'] = {'enable_thinking': bool(think)}
            if not think and self_hosted_qwen_json(config):
                payload['response_format'] = {'type': 'json_object'}

        async def work():
            async with _client(self, config, timeout=120) as client:
                async with client.stream('POST', endpoint(bailian.compatible_api_base(config['url']), '/chat/completions'), headers=auth_headers(config),
                                         json=payload) as response:
                    value = json.loads(await bounded(response, stage='check', secrets=(config.get('apiKey', ''),)))
            choice = value['choices'][0]
            if request.json_object and choice.get('finish_reason') == 'length':
                usage = value.get('usage')
                usage = usage if isinstance(usage, dict) else {}
                details = usage.get('completion_tokens_details')
                completion = usage.get('completion_tokens')
                reasoning = details.get('reasoning_tokens') if isinstance(details, dict) else None
                logger.info('model.chat_output_length model=%s budget=%s completion_tokens=%s reasoning_tokens=%s',
                            config['modelId'], request.max_tokens, completion if type(completion) is int else None,
                            reasoning if type(reasoning) is int else None)
                raise GenerationError(GenerationFailure(category='protocol', stage='check', providerCode='chat_output_length',
                    message='模型达到输出长度上限，未能完成结构化回答。', suggestion='请提高输出预算后重试。'))
            content = choice['message']['content']
            if content is not None and not isinstance(content, str):
                raise protocol_failure('check')
            return content or ''
        return self.THINKING.sub('', await _call('check', work)).strip()


class VllmOmniSegmentation(ModelAdapter):
    """vLLM-Omni SAM 3: /images/segmentations for one image, /videos/segmentations to track through a clip.

    Concepts are short English noun phrases; masks come back at the source resolution.
    """

    capabilities = frozenset({'image.segment', 'video.matting'})
    MAX_FRAMES = 2048  # The service's per-request limit.

    async def segment(self, config, request: SegmentRequest) -> list[Segment]:
        form = {'model': config['modelId'], 'prompt': request.concept, 'mask_format': 'png'}
        if request.boxes:
            form['boxes'] = json.dumps([[round(float(value), 1) for value in box] for box in request.boxes])

        async def work():
            async with _client(self, config) as client:
                async with client.stream('POST', endpoint(config['url'], '/images/segmentations'), headers=auth_headers(config),
                                         data=form, files=[('image', ('image.png', request.image, 'image/png'))],
                                         extensions={'model_parameters': {'fields': form, 'file_count': 1}}) as response:
                    value = json.loads(await bounded(response, stage='submit', secrets=(config.get('apiKey', ''),)))
            return [Segment(base64.b64decode(item['mask'], validate=True), tuple(float(v) for v in item['box']), float(item['score']))
                    for item in value['data']]
        return await _call('submit', work)

    async def track(self, config, request: TrackRequest) -> Tracks:
        concepts = list(dict.fromkeys(item for item in request.concepts if item))
        form = {'model': config['modelId'], 'prompt': concepts[0], 'prompts': json.dumps(concepts[1:])}

        async def work():
            # Tracking costs grow with the number of objects; long clips take minutes.
            async with _client(self, config, timeout=3600) as client:
                async with client.stream('POST', endpoint(config['url'], '/videos/segmentations'), headers=auth_headers(config),
                                         data=form, files=[('video', ('clip.mp4', request.video, 'video/mp4'))],
                                         extensions={'model_parameters': {'fields': form, 'file_count': 1}}) as response:
                    value = json.loads(await bounded(response, stage='submit', secrets=(config.get('apiKey', ''),),
                                                     limit=512 * 1024 * 1024))
            frames = tuple(tuple(tuple(int(count) for count in item['mask']['counts']) for item in frame['instances'])
                           for frame in value['frames'])
            identities = tuple(tuple(item.get('id') for item in frame['instances']) for frame in value['frames'])
            if any(isinstance(identity, bool) or not isinstance(identity, int) for frame in identities for identity in frame):
                identities = ()
            return Tracks(int(value['width']), int(value['height']), float(value['fps'] or 24), frames, identities)
        return await _call('submit', work)


class VllmOmniDepth(ModelAdapter):
    """vLLM-Omni Video Depth Anything: /videos/depth estimates temporally consistent per-frame depth.

    The clip is sent at the size it should come back at. Relative checkpoints
    render inverse depth (near is bright); metric ones render meters (far is
    bright) and are re-mapped to inverse depth, so every result reads the same way.
    """

    capabilities = frozenset({'video.motion_capture'})

    async def depth(self, config, request: DepthRequest) -> MediaResult:
        form = {'model': config['modelId'], 'max_res': '-1', 'colormap': 'grayscale'}

        async def work():
            # Depth runs in 32-frame windows; a 26-second 720P clip took about 30 s on one H200 (Small).
            try:
                async with _client(self, config, timeout=1800) as client:
                    async with client.stream('POST', endpoint(config['url'], '/videos/depth'), headers=auth_headers(config),
                                             data=form, files=[('video', ('clip.mp4', request.video, 'video/mp4'))],
                                             extensions={'model_parameters': {'fields': form, 'file_count': 1}}) as response:
                        value = json.loads(await bounded(response, stage='submit', secrets=(config.get('apiKey', ''),),
                                                         limit=MAX_ASSET_BYTES * 4 // 3 + 64 * 1024))
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                failure = GenerationError(GenerationFailure(
                    stage='prepare', category='local', message='无法连接深度模型服务，深度请求未发送。',
                    suggestion='请检查模型服务和端口转发，连接恢复后再试。'), status=503)
                failure.code = 'tool_depth_unreachable'
                raise failure from None
            meters = (float(value['depth_min']), float(value['depth_max'])) if value['metric'] is True else None
            return base64.b64decode(value['video'], validate=True), meters
        data, meters = await _call('submit', work)
        if meters:
            data = await blocking(self._inverse, data, *meters)
        return MediaResult(data, 'mp4')

    @staticmethod
    def _inverse(data, near, far):
        with media.Workspace() as work:
            return media.disparity(work.write('meters.mp4', data), work.path / 'inverse.mp4', near=near, far=far)


def npz_shapes(data: bytes) -> dict[str, tuple[int, ...]]:
    shapes = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name in archive.namelist():
                with archive.open(name) as member:
                    version = np.lib.format.read_magic(member)
                    reader = np.lib.format.read_array_header_1_0 if version == (1, 0) else np.lib.format.read_array_header_2_0
                    shapes[name.removesuffix('.npy')] = tuple(reader(member)[0])
    except zipfile.BadZipFile:
        raise ValueError('not an NPZ archive') from None
    return shapes


BODY_VECTORS = {'box': 4, 'camera_translation': 3, 'global_rotation': 3}
BODY_PARAMETERS = ('body_pose', 'hand_pose', 'shape', 'scale')


def _numbers(values, length=None) -> bool:
    return (isinstance(values, list) and (length is None or len(values) == length)
            and all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) for value in values))


def checked_bodies(value, requested: set[tuple[int, int]]) -> tuple[list[dict], bytes]:
    found = [dict(body, frame_index=int(frame['frame_index'])) for frame in value['frames'] for body in frame['bodies']]
    keys = [(body['frame_index'], int(body['id'])) for body in found]
    if len(keys) != len(set(keys)) or set(keys) != requested:
        raise ValueError('bodies answer covers other people')
    for body in found:
        if (any(not _numbers(body.get(name), length) for name, length in BODY_VECTORS.items())
                or any(not _numbers(body.get(name)) for name in BODY_PARAMETERS)
                or not isinstance(body.get('keypoints_3d'), list) or not all(_numbers(point, 3) for point in body['keypoints_3d'])):
            raise ValueError('bodies answer record')
    archive = base64.b64decode(value['vertices'], validate=True)
    shapes, rows = npz_shapes(archive), len(found)
    vertices, faces = shapes.get('vertices', ()), shapes.get('faces', ())
    if (len(vertices) != 3 or vertices[0] != rows or vertices[2] != 3 or len(faces) != 2 or faces[1] != 3
            or shapes.get('frame_index') != (rows,) or shapes.get('id') != (rows,)):
        raise ValueError('bodies answer meshes')
    with np.load(io.BytesIO(archive), allow_pickle=False) as arrays:
        meshes = list(zip(arrays['frame_index'].tolist(), arrays['id'].tolist()))
    if len(set(meshes)) != rows or set(meshes) != requested:
        raise ValueError('bodies answer meshes cover other people')
    return found, archive


def is_camera_model(config) -> bool:
    name = config['modelId'].rstrip('/').rsplit('/', 1)[-1].lower()
    return name.startswith('da3') or 'depth-anything-3' in name


class VllmOmniCamera(ModelAdapter):

    capabilities = frozenset({'video.camera'})
    MAP_EDGE = 504
    RESPONSE_BYTES = 384 * 1024 * 1024

    async def camera(self, config, request: CameraRequest) -> CameraTrack:
        form = {'model': config['modelId'], 'max_res': str(self.MAP_EDGE), 'return_depth': 'true', 'colormap': 'grayscale'}

        async def work():
            async with _client(self, config, timeout=1800) as client:
                async with client.stream('POST', endpoint(config['url'], '/videos/depth'), headers=auth_headers(config),
                                         data=form, files=[('video', ('clip.mp4', request.video, 'video/mp4'))],
                                         extensions={'model_parameters': {'fields': form, 'file_count': 1}}) as response:
                    value = json.loads(await bounded(response, stage='submit', secrets=(config.get('apiKey', ''),),
                                                     limit=self.RESPONSE_BYTES))
            cameras = value['cameras']
            indices = tuple(int(item) for item in value['frame_indices'])
            intrinsics = tuple(tuple(tuple(float(number) for number in row) for row in matrix) for matrix in cameras['intrinsics'])
            extrinsics = tuple(tuple(tuple(float(number) for number in row) for row in matrix) for matrix in cameras['extrinsics'])
            shapes = {len(indices), len(intrinsics), len(extrinsics), int(value['num_frames'])}
            if (value['inverse'] is not False or cameras.get('convention') != 'opencv_world_to_camera' or len(shapes) != 1
                    or not indices or list(indices) != sorted(set(indices)) or indices[0] < 0 or indices[-1] >= request.frames
                    or any(len(matrix) != 3 or any(len(row) != 3 for row in matrix) for matrix in intrinsics)
                    or any(not math.isfinite(number) for matrix in (*intrinsics, *extrinsics) for row in matrix for number in row)
                    or any(matrix[axis][axis] <= 0 for matrix in intrinsics for axis in (0, 1))
                    or any(len(matrix) != 3 or any(len(row) != 4 for row in matrix) for matrix in extrinsics)):
                raise ValueError('camera response')
            maps = base64.b64decode(value['depth'], validate=True)
            expected = (len(indices), int(value['height']), int(value['width']))
            arrays = npz_shapes(maps)
            if (not 0 < min(expected[1:]) <= max(expected[1:]) <= self.MAP_EDGE
                    or arrays.get('depth') != expected or arrays.get('conf') != expected):
                raise ValueError('camera maps')
            return CameraTrack(str(value['model']), expected[2], expected[1], indices, intrinsics, extrinsics, maps)
        return await _call('submit', work)


class VllmOmniBodies(ModelAdapter):

    capabilities = frozenset({'video.body_capture'})
    RESPONSE_BYTES = 192 * 1024 * 1024

    async def bodies(self, config, request: BodyRequest) -> BodyCapture:
        tracks = request.tracks
        frames = []
        for index, counts in enumerate(tracks.frames):
            if counts:
                frames.append({'frame_index': index, 'instances': [
                    {'id': int(tracks.identities[index][slot]), 'box': [round(value, 2) for value in tracks.boxes[index][slot]],
                     'mask': {'size': [tracks.height, tracks.width], 'counts': list(counts[slot])}}
                    for slot in range(len(counts))]})
        listed = json.dumps(frames)
        matrices = json.dumps({str(frame['frame_index']): request.intrinsics[frame['frame_index']] for frame in frames})
        form = {'model': config['modelId'], 'use_masks': 'true', 'return_vertices': 'true'}

        async def work():
            async with _client(self, config, timeout=1800) as client:
                async with client.stream('POST', endpoint(config['url'], '/videos/bodies'), headers=auth_headers(config), data=form,
                                         files=[('video', ('clip.mp4', request.video, 'video/mp4')),
                                                ('frames', ('frames.json', listed.encode(), 'application/json')),
                                                ('intrinsics', ('intrinsics.json', matrices.encode(), 'application/json'))],
                                         extensions={'model_parameters': {'fields': form, 'file_count': 3}}) as response:
                    value = json.loads(await bounded(response, stage='submit', secrets=(config.get('apiKey', ''),),
                                                     limit=self.RESPONSE_BYTES))
            requested = {(int(frame['frame_index']), int(item['id'])) for frame in frames for item in frame['instances']}
            found, archive = checked_bodies(value, requested)
            return str(value['model']), tuple(str(name) for name in value['keypoint_names']), found, archive
        model, names, found, archive = await _call('submit', work)
        return BodyCapture(model, names, tuple(found), (archive,))


def adapter_for(config, transport=None, poll_interval=3, *, image_policy=None, legacy_image_policy=False) -> ModelAdapter | None:
    """The adapter serving a configuration, chosen from its explicit profile and protocol."""
    kind, protocol = config['kind'], config.get('protocol')
    profile = input_rules(config)['profile']
    policy = image_policy if image_policy is not None else image_input_policy(config) if kind == 'image' else None
    if legacy_image_policy and kind == 'image':
        # These are the historical transport limits, used exclusively by tasks
        # already accepted without a frozen image policy.
        old_max = 10 if protocol == 'volcengine' else {'vllm-omni-qwen-image': 4, 'openai-gpt-image': 16}.get(profile, 1)
        policy = {**policy, 'maxImages': old_max, 'nativeMask': None}
    image_options = {'max_images': policy['maxImages'], 'image_policy': policy,
                     'legacy_image_policy': legacy_image_policy} if policy is not None else {}
    if profile == 'vllm-omni-segmentation':
        return VllmOmniSegmentation(transport, poll_interval)
    if profile == 'vllm-omni-depth':
        return (VllmOmniCamera if is_camera_model(config) else VllmOmniDepth)(transport, poll_interval)
    if profile == 'vllm-omni-bodies':
        return VllmOmniBodies(transport, poll_interval)
    if profile == 'vllm-omni-score':
        return VllmOmniScore(transport, poll_interval)
    if profile == 'vllm-omni-asr':
        from .speech_transcription import SpeechTranscription
        return SpeechTranscription(transport, poll_interval)
    if kind == 'agent':
        return OpenAIChat(transport, poll_interval)
    if profile == 'bigmodel-glm-image':
        return BigModelImages(transport, poll_interval)
    if profile == 'bailian-image':
        return BailianImages(transport, poll_interval)
    if profile == 'bailian-speech':
        return BailianSpeech(transport, poll_interval)
    if profile == 'minimax-h3-image':
        return MinimaxH3Images(transport, poll_interval)
    if profile == 'moss-image':
        return MossImages(transport, poll_interval)
    if profile == 'moss-speech':
        return MossSpeech(transport, poll_interval)
    if profile == 'minimax-speech':
        return MinimaxSpeech(transport, poll_interval)
    if profile == 'zhipu-speech':
        return ZhipuSpeech(transport, poll_interval)
    if kind == 'image' and profile == 'vllm-omni-moss-image':
        adapter = OpenAIImages(transport, poll_interval, free_size=True, max_edge=1024,
                               request_timeout=1800, **image_options)
        adapter.capabilities = frozenset({'image.generate'})
        return adapter
    if kind == 'image' and profile == 'vllm-omni-image':
        return OpenAIImages(transport, poll_interval, free_size=True, strength=True, **image_options)
    if kind == 'image' and profile == 'vllm-omni-qwen-image':
        return OpenAIImages(transport, poll_interval, free_size=True, max_edge=2048, grid=32, transparent=True, **image_options)
    if kind == 'image' and protocol == 'volcengine':
        return ArkImageEdits(transport, poll_interval, image_policy=policy, legacy_image_policy=legacy_image_policy)
    if kind == 'image' and profile == 'openai-gpt-image':
        # gpt-image: base64 answers only, 16 reference images, documented sizes.
        # No subject cutout: its edits redraw and move the subject, so a returned
        # alpha does not line up with the source pixels, and gpt-image-2 rejects
        # transparent backgrounds outright.
        return OpenAIImages(transport, poll_interval, **image_options,
                            response_format=False, reference_field='image[]')
    if kind == 'image' and protocol == 'openai':
        return OpenAIImages(transport, poll_interval, **image_options)
    if kind == 'video' and profile == 'vllm-omni-h3':
        return VllmOmniVideo(transport, poll_interval)
    if kind == 'video' and profile == 'fasth3-omni':
        return FastH3VideoEdit(transport, poll_interval)
    if kind == 'audio' and profile == 'vllm-omni-music':
        return VllmOmniMusic(transport, poll_interval)
    if kind == 'audio' and protocol in {'openai', 'vllm_omni'}:
        return OpenAISpeech(transport, poll_interval)
    return None


def capabilities_of(config) -> frozenset[str]:
    adapter = adapter_for(config)
    return adapter.capabilities if adapter else frozenset()
