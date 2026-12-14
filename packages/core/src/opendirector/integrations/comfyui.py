"""Local MiniMax H3 generation through the managed ComfyUI runtime."""
from __future__ import annotations

import asyncio
import base64

from opendirector.domain.projects import ProjectError
from opendirector.integrations.reference_inputs import generation_references
from opendirector.local_h3.client import ComfyUIClient
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.manager import LocalH3Manager


def _decode_frame(data_uri: str, index: int) -> tuple[str, bytes]:
    header, payload = data_uri.split(',', 1)
    mime = header.removeprefix('data:').split(';', 1)[0]
    suffix = mime.split('/')[1].replace('jpeg', 'jpg')
    return f'frame_{index}.{suffix}', base64.b64decode(payload)


class ComfyLocalGeneration:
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

    def prepare_inputs(self, project_id, node, config, *, complete=True):
        prepared = generation_references(self.store, {**node, 'projectId': project_id}, config, complete=complete)
        return {'profile': prepared['rules']['profile'], 'references': prepared['manifest']}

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

    async def resume_result(self, config, suffix, url):
        raise ProjectError('本地生成结果保存在本机，不能通过远端地址恢复。', 409, code='local_h3_resume')

    async def cancel(self, config, external_id):
        if not external_id:
            return 'not-ready'
        try:
            return 'accepted' if await self._client().cancel(external_id) else 'not-ready'
        except (LocalH3Error, LookupError, ProjectError):
            return 'not-ready'
