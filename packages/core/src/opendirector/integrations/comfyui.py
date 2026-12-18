"""Local generation through managed ComfyUI runtimes."""
from __future__ import annotations

import asyncio
import base64
from io import BytesIO

import httpx
from PIL import Image

from opendirector.domain.projects import ProjectError
from opendirector.domain.providers.local_models import local_error
from opendirector.integrations.reference_inputs import generation_references
from opendirector.local_h3 import moss
from opendirector.local_h3.moss_runtime import MossManager
from opendirector.local_h3.client import ComfyUIClient
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.manager import LocalH3Manager


def _decode_frame(data_uri: str, index: int) -> tuple[str, bytes]:
    header, payload = data_uri.split(',', 1)
    mime = header.removeprefix('data:').split(';', 1)[0]
    suffix = mime.split('/')[1].replace('jpeg', 'jpg')
    return f'frame_{index}.{suffix}', base64.b64decode(payload)


class _ComfyGeneration:
    store: object

    def prepare_inputs(self, project_id, node, config, *, complete=True):
        prepared = generation_references(self.store, {**node, 'projectId': project_id}, config, complete=complete)
        return {'profile': prepared['rules']['profile'], 'references': prepared['manifest']}

    async def resume_result(self, config, suffix, url):
        raise ProjectError('本地生成结果保存在本机，不能通过远端地址恢复。', 409, code='local_h3_resume')


class ComfyLocalGeneration(_ComfyGeneration):
    """Video adapter for the managed local H3 runtime."""

    def __init__(self, store, transport=None, poll_interval=3, manager: LocalH3Manager | None = None,
                 client_factory=None):
        self.store, self.transport, self.poll_interval = store, transport, poll_interval
        self.manager = manager or LocalH3Manager()
        self.client_factory = client_factory

    def _status(self) -> dict:
        try:
            return self.manager.status()
        except LocalH3Error as error:
            raise ProjectError(str(error), 409, code=error.code) from None

    def _client(self) -> ComfyUIClient:
        try:
            return self.client_factory(self.manager) if self.client_factory else self.manager.client()
        except LookupError:
            raise ProjectError('本地 H3 运行时尚未启动。', 409, code='local_h3_not_running') from None

    def validate(self, kind, config):
        if kind != 'video':
            raise ProjectError('本地 H3 只用于视频生成。', 409, code='local_h3_kind')
        if not self._status()['installed']:
            raise ProjectError('本地 H3 运行时尚未安装。', 409, code='local_h3_not_installed')

    def _frames(self, prepared: dict):
        images = prepared.get('images') or []
        roles = prepared.get('imageRoles') or []
        first = last = None
        for index, (uri, role) in enumerate(zip(images, roles or ['first_frame'] * len(images)), 1):
            frame = _decode_frame(uri, index)
            if role == 'last_frame':
                last = last or frame
            elif first is None:
                first = frame
        return first, last

    async def generate(self, config, task, submitted, *, result_ready=None):
        status = self._status()
        if not status['installed']:
            raise ProjectError('本地 H3 运行时尚未安装。', 409, code='local_h3_not_installed')
        prepared = await asyncio.to_thread(generation_references, self.store, task, config)
        parameters = task['parameters']
        size = str(parameters.get('size') or '').lower()
        width, height = (int(part) for part in size.split('x', 1)) if 'x' in size else (864, 480)
        mode = task.get('videoMode', 'first_frame')
        external_id = task.get('externalTaskId')
        try:
            await asyncio.to_thread(self.manager.start)
            if mode == 'reference':
                references = [self._decode(uri, index)
                              for index, uri in enumerate((prepared.get('images') or [])[:9], 1)]
                result = await self.manager.generate(
                    prepared['prompt'], width=width, height=height,
                    seconds=float(parameters.get('duration') or 5.0),
                    seed=parameters.get('seed'), turbo=bool(parameters.get('turbo', True)),
                    steps=parameters.get('steps'), mode='reference', reference_images=references,
                    on_submitted=None if external_id else submitted, poll=self.poll_interval,
                    client=self._client(), resume_prompt_id=external_id)
            else:
                first, last = self._frames(prepared)
                result = await self.manager.generate(
                    prepared['prompt'], width=width, height=height,
                    seconds=float(parameters.get('duration') or 5.0),
                    seed=parameters.get('seed'), turbo=bool(parameters.get('turbo', True)),
                    steps=parameters.get('steps'), first_frame=first, last_frame=last,
                    on_submitted=None if external_id else submitted, poll=self.poll_interval,
                    client=self._client(), resume_prompt_id=external_id)
        except LocalH3Error as error:
            raise ProjectError(str(error), 502, code=error.code) from None
        return 'mp4', result['data']

    @staticmethod
    def _decode(uri: str, index: int) -> tuple[str, bytes]:
        name, data = _decode_frame(uri, index)
        return name, data

    async def cancel(self, config, external_id):
        if not external_id:
            return 'not-ready'
        try:
            return 'accepted' if await self._client().cancel(external_id) else 'not-ready'
        except (LocalH3Error, LookupError, ProjectError):
            return 'not-ready'


def moss_sampling(config):
    capabilities = config['localCapabilities']
    profile = next((name for name in moss.PROFILES if name in capabilities), 'bf16')
    return moss.sampling('accelerated' in capabilities, profile)


def moss_sampling_matches(config, parameters):
    frozen = {key: value for key, value in parameters.items() if key not in {'size', 'seed'}}
    return frozen == moss_sampling(config)


def _moss_error(code, status=409):
    return ProjectError(str(LocalH3Error(code)), status, code=code)


def _verify_png(data, size):
    try:
        with Image.open(BytesIO(data), formats=['PNG']) as image:
            if image.size != size:
                raise _moss_error('local_moss_output', 502)
            image.verify()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise _moss_error('local_moss_output', 502) from None


class ComfyMossGeneration(_ComfyGeneration):
    def __init__(self, store, poll_interval=3):
        self.store = store
        self.poll_interval = poll_interval
        self.manager = MossManager()

    def _client(self, config):
        try:
            client = self.manager.client()
        except LookupError:
            raise local_error('local_model_stopped') from None
        capabilities = moss.capabilities(self.manager.accelerated, self.manager.memory_profile)
        if client.base_url != config['url'] or capabilities != config['localCapabilities']:
            raise _moss_error('local_moss_mode')
        return client

    def validate(self, kind, config):
        if kind != 'image' or config['modelId'] != moss.MODEL_ID or 't2i' not in config.get('localCapabilities', []):
            raise local_error('local_model_recipe')
        self._client(config)

    async def generate(self, config, task, submitted, *, result_ready=None):
        params = task['parameters']
        if not moss_sampling_matches(config, params):
            raise _moss_error('local_moss_mode')
        width, height = map(int, params['size'].split('x'))
        prompt_id = task.get('externalTaskId')
        client = await asyncio.to_thread(self._client, config)
        try:
            if not prompt_id:
                prepared = await asyncio.to_thread(generation_references, self.store, task, config)
                graph = moss.workflow(prepared['prompt'], width, height, params['seed'],
                                      'imageAdapterId' in params, params['memoryProfile'])
                prompt_id = await client.queue_prompt(graph, task['id'])
                await submitted(prompt_id)
            entry = await client.wait(prompt_id, poll=self.poll_interval)
            images = [image for output in entry['outputs'].values() for image in output.get('images', [])
                      if image.get('type') == 'output']
            if len(images) != 1:
                raise _moss_error('local_moss_output', 502)
            data = await client.view(images[0]['filename'], images[0].get('subfolder', ''))
        except LocalH3Error as error:
            if error.code == 'local_h3_prompt':
                raise ProjectError(str(error), 502, code=error.code) from None
            raise _moss_error('local_moss_generation', 502) from error
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise _moss_error('local_moss_generation', 502) from error
        await asyncio.to_thread(_verify_png, data, (width, height))
        return 'png', data

    async def cancel(self, config, external_id):
        if not external_id:
            return 'not-ready'
        try:
            client = await asyncio.to_thread(self._client, config)
            return 'accepted' if await client.cancel(external_id) else 'not-ready'
        except (LocalH3Error, ProjectError, httpx.HTTPError):
            return 'not-ready'
