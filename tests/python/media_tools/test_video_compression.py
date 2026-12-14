"""Real FFmpeg and durable tool service acceptance for video compression."""
import asyncio
import hashlib
import subprocess
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from opendirector.agent.tools import AgentTools
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.application.media_tools.tool_tasks import ToolTasks
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.media import processing as media
from test_tool_tasks import project, upload, mp4

pytestmark = pytest.mark.cpu


def test_compression_via_agent_keeps_source_and_publishes_new_asset(project):
    store, pid, session = project
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=size=1280x720:rate=24',
        '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '1.25', '-c:v', 'libx264',
        '-crf', '0', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-f', 'mp4', '-movflags',
        'frag_keyframe+empty_moov', 'pipe:1'], capture_output=True, check=True).stdout
    source = upload(store, pid, session, 'source.mp4', raw)
    configs = ModelConfigs(store.local.repository)
    assets = CreationToolAssets(store)

    async def go():
        service = ToolTasks(store.local, configs, assets, projects=store)
        business = AgentTools(store, SimpleNamespace(tool_tasks=service), configs)
        task_id = str(uuid4())
        args = dict(taskId=task_id, sourceAssetId=source, preset='preview')
        async def call(name, arguments):
            return await business.execute(UUID(pid), uuid4(), session, str(uuid4()), name, arguments, [], None)
        try:
            first = await call('video_compress', args)
            assert first['status'] in {'queued', 'running'}
            await asyncio.gather(*service.jobs.values())
            done = await call('compression_task', dict(taskId=task_id, action='get'))
            assert done['status'] == 'succeeded', done
            replay = await call('video_compress', args)
            assert replay['outputs'] == done['outputs']
            assert len(service.list(pid)) == 1
            result = assets.read_bytes(pid, done['outputs'][0]['id'])
            assert len(result) < len(raw)
            with media.Workspace() as work:
                info = media.video_info(work.write('out.mp4', result))
            assert info['height'] == 480 and info['width'] in {852, 854}
            assert info['fps'] == 24 and info['hasAudio']
            assert abs(info['duration'] - 1.25) < 0.1
            placed = await call('compression_task', dict(taskId=task_id, action='publish'))
            assert placed['placement'] == 'placed'
            assert hashlib.sha256(assets.read_bytes(pid, source)).digest() == hashlib.sha256(raw).digest()
            assert done['outputs'][0]['id'] != source
        finally:
            await service.close()
    asyncio.run(go())


def test_compression_rejects_bad_preset_before_acceptance_and_does_not_upscale(project):
    store, pid, session = project
    source = upload(store, pid, session, 'silent.mp4', mp4(size='64x36'))
    configs = ModelConfigs(store.local.repository)
    assets = CreationToolAssets(store)

    async def go():
        service = ToolTasks(store.local, configs, assets, projects=store)
        try:
            with pytest.raises(ProjectError) as error:
                await service.submit(pid, dict(id=str(uuid4()), tool='video-compress',
                    sourceAssetIds=[source], parameters={'preset': 'invalid'}), session)
            assert error.value.code == 'video_compression_preset'
            assert service.list(pid) == []
            task = await service.submit(pid, dict(id=str(uuid4()), tool='video-compress',
                sourceAssetIds=[source], parameters={'preset': 'small'}), session)
            await asyncio.gather(*service.jobs.values())
            done = service.get(pid, task['id'])
            assert done['status'] == 'succeeded', done
            with media.Workspace() as work:
                info = media.video_info(work.write('out.mp4', assets.read_bytes(pid, done['outputs'][0]['id'])))
            assert (info['width'], info['height']) == (64, 36) and not info['hasAudio']
            assert next(t for t in service.catalog()['tools'] if t['id'] == 'video-compress')['available']
        finally:
            await service.close()
    asyncio.run(go())
