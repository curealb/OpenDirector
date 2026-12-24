from contextlib import contextmanager
from test_agent_artifacts import make_publication_case
from test_creation_assets import make_storage_case
from test_tool_tasks import make_project_case
import asyncio
import hashlib
import json
import logging
import multiprocessing
import re
import shutil
import subprocess
import sys
import time
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5

import numpy as np
import pytest
from fastapi.testclient import TestClient
from opendirector.agent.context import RunContext
from opendirector.agent.decisions import (
    DecisionStore,
    PlanAdjustInput,
    PlanConfirmInput,
    UpdatePlanInput,
    step_operation_id,
)
from opendirector.agent.gateway import ToolGateway
from opendirector.agent.tools import AgentTools
from opendirector.application.creation.creation_canvas import CreationCanvas
from opendirector.application.creation.creation_history import CreationHistory
from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.application.media_tools.tool_tasks import ToolTasks
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure import recycle
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.media import heif_type
from opendirector.media import processing as media
from opendirector.media.processing import open_image
from opendirector.media.thumbnails import preview
from opendirector_api.main import create_app
from PIL import Image, ImageCms
from project_paths import project_dir
from test_agent_artifacts import publication
from test_creation_assets import import_asset, storage
from test_tool_tasks import mp4, project, upload

# Video compatibility

@pytest.fixture
def project_env(tmp_path):
    store = LocalProjects(tmp_path)
    projects = CreationProjects(store)
    project_id = uuid4()
    session = str(uuid4())
    receipt = projects.execute(parse_command({
        'commandId': uuid4(),
        'projectId': project_id,
        'type': 'project.create',
        'payload': {'name': 'MKV Compatibility Test'},
    }), session=session)
    assert receipt.status == 'applied'
    projects.heartbeat(session, project_id)
    return projects, project_id, session


def _import_video_node(projects, project_id, session, source_path):
    assets = CreationAssets(projects)
    handle = uuid4()
    writer = assets.uploads.begin(project_id, handle, session, source_path.name, expected_kind='video')
    try:
        writer.write(source_path.read_bytes())
        info = writer.finish()
    finally:
        writer.abort()
    receipt = assets.execute(parse_command({
        'commandId': uuid4(),
        'projectId': project_id,
        'type': 'asset.import',
        'payload': {'uploadHandle': handle, 'name': source_path.name, 'expectedKind': 'video'},
    }), session=session)
    assert receipt.status == 'applied'
    asset = next(item for item in assets.list(project_id) if item.fingerprint == info.fingerprint)

    item_id = uuid4()
    show = CreationCanvas(projects).execute(parse_command({
        'commandId': uuid4(),
        'projectId': project_id,
        'type': 'canvas.show',
        'payload': {
            'item': {
                'id': item_id,
                'projectId': project_id,
                'kind': 'video',
                'position': {'x': 120, 'y': 120},
                'binding': {
                    'role': 'material',
                    'objectRef': {
                        'assetId': asset.id,
                        'revision': asset.revision,
                        'fingerprint': asset.fingerprint,
                        'kind': 'video',
                    },
                },
            },
        },
    }), session=session)
    assert show.status == 'applied'
    return asset, item_id


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='requires local FFmpeg')
def test_mkv_import_probes_codecs_and_converts_to_new_node_version(project_env, tmp_path):
    projects, project_id, session = project_env
    source = tmp_path / 'sample.mkv'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x48:rate=24',
        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', '-shortest',
        '-c:v', 'libx264', '-c:a', 'ac3', str(source),
    ], check=True)
    original_bytes = source.read_bytes()

    original_asset, item_id = _import_video_node(projects, project_id, session, source)
    assert original_asset.metadata.mimeType == 'video/x-matroska'
    assert original_asset.metadata.videoCodec == 'h264'
    assert original_asset.metadata.audioCodecs == ('ac3',)

    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}
    with TestClient(create_app(projects.local)) as client:
        start = client.post(f'/api/creation/projects/{project_id}/items/{item_id}/video-compatibility', headers=headers)
        assert start.status_code == 200, start.text
        task = start.json()
        assert task['itemId'] == str(item_id)
        assert task['sourceAssetId'] == str(original_asset.id)

        deadline = time.monotonic() + 30
        while task['status'] in {'queued', 'running'}:
            assert time.monotonic() < deadline, f'conversion timed out: {task}'
            time.sleep(0.1)
            poll = client.get(f'/api/creation/projects/{project_id}/video-compatibility/{task["id"]}', headers=headers)
            assert poll.status_code == 200
            task = poll.json()

        assert task['status'] == 'succeeded', task
        assert task['adopted'] is True
        assert task['assetId'] is not None
        new_asset_id = task['assetId']
        assert new_asset_id != str(original_asset.id)

        # Original MKV bytes are preserved untouched.
        original_resp = client.get(f'/api/creation/projects/{project_id}/assets/{original_asset.id}/content', headers=headers)
        assert original_resp.status_code == 200
        assert original_resp.content == original_bytes

        # New compatible MP4 has h264 + audible stereo AAC.
        compat_resp = client.get(f'/api/creation/projects/{project_id}/assets/{new_asset_id}/content', headers=headers)
        assert compat_resp.status_code == 200
        compat_file = tmp_path / 'compat.mp4'
        compat_file.write_bytes(compat_resp.content)
        codecs = subprocess.check_output([
            'ffprobe', '-v', 'error', '-show_entries', 'stream=codec_name,channels', '-of', 'csv=p=0', str(compat_file),
        ], text=True).splitlines()
        assert codecs == ['h264', 'aac,2']
        pcm = subprocess.check_output([
            'ffmpeg', '-v', 'error', '-i', str(compat_file), '-map', '0:a:0', '-f', 's16le', '-',
        ])
        assert any(pcm)

        # Node now adopts the new MP4 and preserves original MKV in version history.
        versions = client.get(f'/api/creation/projects/{project_id}/items/{item_id}/versions', headers=headers)
        assert versions.status_code == 200
        version_items = versions.json()['versions']
        version_asset_ids = [entry['asset']['id'] for entry in version_items]
        assert new_asset_id in version_asset_ids
        assert str(original_asset.id) in version_asset_ids

    snapshot = projects.snapshot(project_id)
    new_asset = next(a for a in snapshot.assets if str(a.id) == new_asset_id)
    assert new_asset.metadata.mimeType == 'video/mp4'
    assert new_asset.metadata.videoCodec == 'h264'
    assert new_asset.metadata.audioCodecs == ('aac',)
    assert [ref.assetId for ref in new_asset.provenance.sources] == [original_asset.id]


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='requires local FFmpeg')
def test_transcode_and_probe_use_the_same_protocol_whitelist(project_env, tmp_path, monkeypatch):
    from opendirector.application.media_tools import creation_video_compatibility
    from opendirector.application.media_tools.creation_video_compatibility import CreationVideoCompatibility

    projects, project_id, session = project_env
    source = tmp_path / 'whitelist.mkv'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x48:rate=24',
        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', '-shortest',
        '-c:v', 'libx264', '-c:a', 'ac3', str(source),
    ], check=True)
    asset, item_id = _import_video_node(projects, project_id, session, source)
    commands = []
    run = subprocess.run
    def capture(command, *args, **kwargs):
        commands.append(list(command))
        return run(command, *args, **kwargs)
    monkeypatch.setattr(creation_video_compatibility.subprocess, 'run', capture)
    asset_id, adopted = CreationVideoCompatibility(projects)._convert_and_adopt(
        uuid4(), project_id, item_id, asset.id)
    assert adopted is True and asset_id != asset.id
    def source_command(program):
        return next(command for command in commands
                    if command[0] == program
                    and any(str(part).endswith('.mkv') for part in command))
    for program in ('ffprobe', 'ffmpeg'):
        command = source_command(program)
        index = command.index('-protocol_whitelist')
        assert command[index:index + 2] == ['-protocol_whitelist', 'file,pipe']
        source_input = command.index('-i') if program == 'ffmpeg' else next(
            position for position, part in enumerate(command) if str(part).endswith('.mkv'))
        assert index < source_input


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='requires local FFmpeg')
def test_locked_video_node_rejects_conversion_and_localizes_error(project_env, tmp_path):
    projects, project_id, session = project_env
    source = tmp_path / 'locked.mkv'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x48:rate=24',
        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', '-shortest',
        '-c:v', 'libx264', '-c:a', 'ac3', str(source),
    ], check=True)
    _, item_id = _import_video_node(projects, project_id, session, source)

    item = next(entry for entry in projects.snapshot(project_id).canvasItems if entry.id == item_id)
    lock_receipt = CreationCanvas(projects).execute(parse_command({
        'commandId': uuid4(),
        'projectId': project_id,
        'type': 'canvas.update',
        'expectedVersions': [{'objectType': 'canvas_item', 'id': item.id, 'revision': item.revision}],
        'payload': {'itemId': item_id, 'locked': True},
    }), session=session)
    assert lock_receipt.status == 'applied'

    headers = {
        'X-OpenDirector-Request': '1',
        'X-OpenDirector-Session': session,
        'Accept-Language': 'en-US',
    }
    with TestClient(create_app(projects.local)) as client:
        resp = client.post(f'/api/creation/projects/{project_id}/items/{item_id}/video-compatibility', headers=headers)
        assert resp.status_code == 409
        missing = client.get(f'/api/creation/projects/{project_id}/video-compatibility/{uuid4()}', headers=headers)
        assert missing.status_code == 404
        assert 'does not exist' in missing.json()['detail'].lower()


def _hold_conversion(root, project_id, item_id, session, ready):
    from opendirector.application.media_tools.creation_video_compatibility import CreationVideoCompatibility
    from opendirector.wiring import configure_runtime

    configure_runtime()
    service = CreationVideoCompatibility(CreationProjects(LocalProjects(root)))

    def convert(*args):
        ready.set()
        time.sleep(60)
        raise RuntimeError

    service._convert_and_adopt = convert
    service.start(project_id, item_id, session=session)
    time.sleep(60)


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='requires local FFmpeg')
def test_only_live_conversion_blocks_trash_across_hosts(project_env, tmp_path, monkeypatch):
    projects, pid, session = project_env
    source = tmp_path / 'interrupted.mkv'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x48:rate=24',
                    '-t', '1', '-c:v', 'mpeg4', str(source)], check=True)
    _, item_id = _import_video_node(projects, pid, session, source)
    monkeypatch.setattr(recycle, 'recyclable', lambda path: False)
    monkeypatch.setattr(recycle, 'remove', lambda path, *, recoverable: shutil.rmtree(path))
    project = f'/api/creation/projects/{pid}'
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}
    revision = projects.snapshot(pid).project.revision
    trash = {'type': 'project.trash', 'commandId': str(uuid4()), 'projectId': str(pid), 'payload': {},
             'expectedVersions': [{'objectType': 'project', 'id': str(pid), 'revision': revision}]}
    context = multiprocessing.get_context('spawn')
    ready = context.Event()
    child = context.Process(target=_hold_conversion, args=(tmp_path, pid, item_id, session, ready))
    child.start()
    try:
        assert ready.wait(20)
        with TestClient(create_app(LocalProjects(tmp_path)), headers=headers) as client:
            task = client.get(project + '/video-compatibility').json()[0]
            assert task['status'] == 'running'
            retry = client.post(f'{project}/items/{item_id}/video-compatibility')
            assert retry.json()['id'] == task['id']
            assert client.delete('/api/creation/sessions/' + session).status_code == 200
            blocked = client.post(project + '/commands', json=trash)
            assert blocked.status_code == 409 and blocked.json()['code'] == 'storage_busy'
    finally:
        child.terminate()
        child.join(10)
    assert not child.is_alive()

    with TestClient(create_app(LocalProjects(tmp_path)), headers=headers) as client:
        for language, message in [('zh-CN', '已中断'), ('en-US', 'interrupted')]:
            result = client.get(project + '/video-compatibility/' + task['id'], headers={'Accept-Language': language})
            assert result.json()['status'] == 'failed'
            assert result.json()['errorCode'] == 'video_compat_interrupted'
            assert message in result.json()['error']
        assert client.post(project + '/commands', json=trash).status_code == 200
        assert client.get(project).status_code == 404


# Video compression

# Real FFmpeg and durable tool service acceptance for video compression.


@pytest.mark.cpu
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
            assert first['status'] in {'queued', 'running', 'succeeded'}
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


@pytest.mark.cpu
def test_compression_rejects_bad_preset_before_acceptance_and_does_not_upscale(tmp_path_factory):
    for tracked_auto in [False, True]:
        tmp_path = tmp_path_factory.mktemp('case')
        project = make_project_case(tmp_path)
        check_compression_rejects_bad_preset_before_acceptance_and_does_not_upscale(project, tracked_auto)


def check_compression_rejects_bad_preset_before_acceptance_and_does_not_upscale(project, tracked_auto):
    store, pid, session = project
    source = upload(store, pid, session, 'silent.mp4', mp4(size='64x36'))
    configs = ModelConfigs(store.local.repository)
    assets = CreationToolAssets(store)

    async def go():
        service = ToolTasks(store.local, configs, assets, projects=store)
        business = AgentTools(store, SimpleNamespace(tool_tasks=service), configs)
        project_id, turn = UUID(pid), uuid4()
        gateway = ToolGateway(business, RunContext(runtime='codex', project_id=project_id, turn_id=turn,
            session=session, directory=store.local.repository, config=None, messages=[], selected_skills=[]))
        try:
            if tracked_auto:
                business.decisions.begin_task(project_id, uuid5(project_id, 'assistant'), turn,
                                              mode='auto', runtime='codex', referenced_asset_ids=[])
                planned = await gateway.call('plan', 'update_plan', {'summary': 'Compress the source'})
                assert planned.error is None and planned.value['status'] == 'running'
            with pytest.raises(ProjectError) as error:
                await service.submit(pid, dict(id=str(uuid4()), tool='video-compress',
                    sourceAssetIds=[source], parameters={'preset': 'invalid'}), session)
            assert error.value.code == 'video_compression_preset'
            assert service.list(pid) == []
            args = {'taskId': str(uuid4()), 'sourceAssetId': source, 'preset': 'small'}
            rejected = await gateway.call('compress', 'video_compress', {**args, 'preset': 'invalid'})
            assert rejected.value['code'] == 'video_compression_preset' and rejected.release_id
            assert service.list(pid) == []
            accepted = await gateway.call('compress', 'video_compress', args)
            assert accepted.error is None and accepted.value['status'] in {'queued', 'running', 'succeeded'}
            assert (await gateway.call('compress', 'video_compress', args)).value == accepted.value
            assert (await gateway.call('compress', 'video_compress', {**args, 'preset': 'preview'})).value['code'] == 'command_conflict'
            assert [task['id'] for task in service.list(pid)] == [args['taskId']]
            await asyncio.gather(*service.jobs.values())
            done = service.get(pid, args['taskId'])
            assert done['status'] == 'succeeded', done
            with media.Workspace() as work:
                info = media.video_info(work.write('out.mp4', assets.read_bytes(pid, done['outputs'][0]['id'])))
            assert (info['width'], info['height']) == (64, 36) and not info['hasAudio']
            assert next(t for t in service.catalog()['tools'] if t['id'] == 'video-compress')['available']
        finally:
            await gateway.close()
            await service.close()
    asyncio.run(go())


@pytest.mark.cpu
def test_revoked_execution_cannot_mutate_a_tool_task(tmp_path_factory):
    for mutation in ['submit', 'cancel', 'publish']:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            project = make_project_case(tmp_path)
            check_revoked_execution_cannot_mutate_a_tool_task(project, monkeypatch, mutation)


def check_revoked_execution_cannot_mutate_a_tool_task(project, monkeypatch, mutation):
    store, pid, session = project
    source = upload(store, pid, session, 'source.mp4', mp4())
    config = ModelConfigs(store.local.repository)
    project_id = UUID(pid)
    logical_task = uuid4()

    async def go():
        service = ToolTasks(store.local, config, CreationToolAssets(store), projects=store)
        business = AgentTools(store, SimpleNamespace(tool_tasks=service), config)
        decisions = business.decisions
        decisions.begin_task(project_id, uuid5(project_id, 'assistant'), logical_task,
                             mode='ask', runtime='codex', referenced_asset_ids=[])
        decisions.save_plan(project_id, logical_task, UpdatePlanInput(summary='Compress a video'))

        def approve(revision):
            claim = decisions.claim_plan_execution(project_id, session, logical_task, PlanConfirmInput(planRevision=revision))
            turn = UUID(claim['continuationId'])
            decisions.mark_model_dispatched(project_id, logical_task, turn)
            return ToolGateway(business, RunContext(
                runtime='codex', project_id=project_id, turn_id=turn, session=session, directory=store.local.repository,
                config=None, messages=[], selected_skills=[], mode='ask', task_id=logical_task, task_stage='executing',
            ))

        old = approve(1)
        decisions.adjust_plan(project_id, session, logical_task, PlanAdjustInput(planRevision=1, prompt='Compress the source clip'))
        current = approve(2)
        task_id = str(uuid4())
        submission = {'taskId': task_id, 'sourceAssetId': source, 'preset': 'preview'}
        try:
            if mutation == 'submit':
                denied = await old.call('same-identity', 'video_compress', submission)
                assert denied.error and denied.value['code'] == 'plan_confirmation_required'
                assert not service.list(pid)
            admitted = await current.call('same-identity', 'video_compress', submission)
            assert admitted.error is None and admitted.value['id'] == task_id
            if mutation == 'cancel':
                denied = await old.call('cancel', 'compression_task', {'action': 'cancel', 'taskId': task_id})
                assert denied.error and denied.value['code'] == 'plan_confirmation_required'
                assert not service.get(pid, task_id).get('cancelRequested')
            await asyncio.gather(*service.jobs.values())
            visible = await old.call('get', 'compression_task', {'action': 'get', 'taskId': task_id})
            assert visible.error is None and visible.value['status'] == 'succeeded'
            if mutation == 'cancel':
                task = decisions.get_task(project_id, logical_task)
                operation = step_operation_id(task, task['plan']['steps'][0])
                with monkeypatch.context() as failure:
                    def lose_noop(*args):
                        raise OSError('Lost the no-op cancellation receipt')
                    failure.setattr(decisions, 'record_accepted_receipt', lose_noop)
                    missing = await current.call(f'cli:{operation}', 'compression_task', {'action': 'cancel', 'taskId': task_id})
                    assert missing.error and not missing.retryable
                assert decisions.get_task(project_id, logical_task)['pendingWrites']
                reopened = DecisionStore(CreationProjects(LocalProjects(store.local.repository)))
                recovered = reopened.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
                assert not recovered['pendingWrites']
                cancellation = next(entry for entry in recovered['acceptedReceipts'] if entry['callId'] == f'cli:{operation}')
                assert cancellation['status'] == 'noop' and service.get(pid, task_id)['status'] == 'succeeded'
            if mutation == 'publish':
                denied = await old.call('publish', 'compression_task', {'action': 'publish', 'taskId': task_id})
                assert denied.error and denied.value['code'] == 'plan_confirmation_required'
                assert service.get(pid, task_id)['placement'] == visible.value['placement']
                allowed = await current.call('publish', 'compression_task', {'action': 'publish', 'taskId': task_id})
                assert allowed.error is None and allowed.value['placement'] == 'placed'
        finally:
            await old.close()
            await current.close()
            await service.close()

    asyncio.run(go())


@pytest.mark.cpu
def test_explicit_compression_receipt_follows_durable_task_and_replays(tmp_path_factory):
    for mode, loss in [
        ('ask', 'none'), ('ask', 'after_task_admission'), ('auto', 'none'), ('auto', 'worker_failure'),
        ('auto', 'after_task_admission'),
    ]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            project = make_project_case(tmp_path)
            check_explicit_compression_receipt_follows_durable_task_and_replays(project, monkeypatch, mode, loss)


def check_explicit_compression_receipt_follows_durable_task_and_replays(project, monkeypatch, mode, loss):
    store, pid, session = project
    project_id, task_id = UUID(pid), uuid4()
    source = upload(store, pid, session, 'source.mp4', mp4())
    config = ModelConfigs(store.local.repository)

    async def go():
        service = ToolTasks(store.local, config, CreationToolAssets(store), projects=store)
        business = AgentTools(store, SimpleNamespace(tool_tasks=service), config)
        decisions = business.decisions
        decisions.begin_task(project_id, uuid5(project_id, 'assistant'), task_id,
                             mode=mode, runtime='codex', referenced_asset_ids=[])
        decisions.save_plan(project_id, task_id, UpdatePlanInput(summary='Compress', steps=['Compress source']))
        if mode == 'ask':
            claim = decisions.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=1))
            turn_id = UUID(claim['continuationId'])
            decisions.mark_model_dispatched(project_id, task_id, turn_id)
        else:
            turn_id = task_id
        task = decisions.get_task(project_id, task_id)
        operation = str(step_operation_id(task, task['plan']['steps'][0]))
        if loss == 'worker_failure':
            def fail_compression(*args):
                raise ProjectError('compression failed', 422)
            monkeypatch.setattr('opendirector.application.media_tools.tool_video_compression._compress', fail_compression)
        waiting_stage = 'waiting_jobs' if mode == 'ask' else 'completed'
        call_id = f'cli:{operation}'
        args = {'taskId': operation, 'sourceAssetId': source, 'preset': 'preview'}
        run, start = service._run, asyncio.Event()

        async def await_dispatch(*args):
            await start.wait()
            await run(*args)

        async def call(arguments):
            return await business.execute(project_id, turn_id, session, call_id, 'video_compress', arguments, [], None)

        monkeypatch.setattr(service, '_run', await_dispatch)
        try:
            if loss == 'after_task_admission':
                with monkeypatch.context() as failure:
                    def interrupted(*args, **kwargs):
                        raise OSError('Failed before saving the agent receipt')
                    failure.setattr(decisions, 'record_accepted_receipt', interrupted)
                    with pytest.raises(OSError):
                        await call(args)
                pending, = decisions.get_task(project_id, task_id)['pendingWrites']
                assert pending['dispatchState'] == 'dispatched'
                if mode == 'auto':
                    waiting_stage = 'running'
                    active = decisions.public_state(project_id, uuid5(project_id, 'assistant'), turn_id)['tasks'][0]
                    assert active['pendingWrites'] == [pending] and not active['acceptedReceipts']
                    with pytest.raises(ProjectError) as unknown:
                        await call(args)
                    assert unknown.value.code == 'continuation_status_unknown'
                    with pytest.raises(ProjectError) as conflict:
                        await call({**args, 'taskId': str(uuid4())})
                    assert conflict.value.code == 'command_conflict'
            else:
                first = await call(args)
                assert first['status'] == 'queued'
                restored = CreationProjects(LocalProjects(store.local.repository))
                business = AgentTools(restored, SimpleNamespace(tool_tasks=service), config)
                assert await call(args) == first
                with pytest.raises(ProjectError) as conflict:
                    await call({**args, 'taskId': str(uuid4())})
                assert conflict.value.code == 'command_conflict'
                waiting = decisions.finalize_segment(project_id, turn_id, reply_text='Accepted', segment_status='complete')
                assert waiting['stage'] == waiting_stage
            reopened = DecisionStore(CreationProjects(LocalProjects(store.local.repository)))
            waiting = reopened.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
            assert waiting['stage'] == waiting_stage
            assert waiting['plan']['steps'][0]['status'] == 'in_progress'
            assert not waiting['pendingWrites']
            assert [(entry['status'], entry['receipt']['toolTaskId']) for entry in waiting['acceptedReceipts']] == [('accepted', operation)]
            if waiting_stage == 'running':
                business = AgentTools(reopened.projects, SimpleNamespace(tool_tasks=service), config)
                assert await call(args) == waiting['acceptedReceipts'][0]['receipt']['result']
                with pytest.raises(ProjectError) as conflict:
                    await call({**args, 'taskId': str(uuid4())})
                assert conflict.value.code == 'command_conflict'
                reopened.finalize_segment(project_id, turn_id, reply_text='Recovered', segment_status='complete')
            start.set()
            await asyncio.gather(*service.jobs.values())
            failed = loss == 'worker_failure'
            assert service.get(pid, operation)['status'] == ('failed' if failed else 'succeeded')
            finished = reopened.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
            assert finished['stage'] == 'completed'
            assert finished['plan']['steps'][0]['status'] == ('failed' if failed else 'completed')
            assert decisions.get_task(project_id, task_id) == finished
            assert [item['id'] for item in service.list(pid)] == [operation]
        finally:
            start.set()
            await service.close()

    asyncio.run(go())


@pytest.mark.cpu
def test_known_compression_publish_refusal_can_retry_after_completion(tmp_path_factory):
    for mode, interruption in [
        ('ask', None), ('ask', 'after_task_ack'), ('ask', 'before_task_ack'), ('ask', 'before_publication_link'),
        ('auto', None),
    ]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            project = make_project_case(tmp_path)
            check_known_compression_publish_refusal_can_retry_after_completion(project, monkeypatch, mode, interruption)


def check_known_compression_publish_refusal_can_retry_after_completion(project, monkeypatch, mode, interruption):
    store, pid, session = project
    project_id, task_id = UUID(pid), uuid4()
    config = ModelConfigs(store.local.repository)
    source = upload(store, pid, session, 'source.mp4', mp4())

    async def go():
        service = ToolTasks(store.local, config, CreationToolAssets(store), projects=store)
        business = AgentTools(store, SimpleNamespace(tool_tasks=service), config)
        decisions = business.decisions
        media_task = str(uuid4())
        run, start = service._run, asyncio.Event()

        async def wait_to_process(*args):
            await start.wait()
            await run(*args)

        monkeypatch.setattr(service, '_run', wait_to_process)
        await service.submit(pid, {'id': media_task, 'tool': 'video-compress', 'sourceAssetIds': [source],
                                   'parameters': {'preset': 'preview'}}, session)
        decisions.begin_task(project_id, uuid5(project_id, 'assistant'), task_id,
                             mode=mode, runtime='codex', referenced_asset_ids=[])
        saved = decisions.save_plan(project_id, task_id, UpdatePlanInput(
            summary='Publish the compressed video', steps=['Publish video'],
        ))
        turn = task_id
        if mode == 'ask':
            saved = decisions.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=1))
            turn = UUID(saved['continuationId'])
            decisions.mark_model_dispatched(project_id, task_id, turn)
        operation = step_operation_id(saved['task'], saved['task']['plan']['steps'][0])
        context = RunContext(runtime='codex', project_id=project_id, turn_id=turn, session=session,
            directory=store.local.repository, config=None, messages=[], selected_skills=[], mode=mode,
            task_stage=saved['task']['stage'])
        gateway = ToolGateway(business, context)
        call_id, arguments = f'cli:{operation}', {'taskId': media_task, 'action': 'publish'}
        try:
            refused = await gateway.call(call_id, 'compression_task', arguments)
            fresh = ToolGateway(business, context)
            try:
                conflict = await fresh.call(call_id, 'execute_command', {
                    'type': 'asset.writeText', 'payload': {'name': 'other.md', 'text': 'Unexpected'},
                })
                assert conflict.error and conflict.value['code'] == 'command_conflict'
                assert len(store.snapshot(project_id).assets) == 1
            finally:
                await fresh.close()
            assert refused.error and refused.retryable and not refused.release_id
            reopened = DecisionStore(CreationProjects(LocalProjects(store.local.repository)))
            current = reopened.public_state(project_id, uuid5(project_id, 'assistant'), active_turn_id=turn)['tasks'][0]
            assert not current['pendingWrites'] and not store.snapshot(project_id).canvasItems
            assert current['acceptedReceipts'][0]['retryable']
            assert (await gateway.call(call_id, 'compression_task', {**arguments, 'action': 'cancel'})).value['code'] == 'command_conflict'
            start.set()
            await asyncio.gather(*service.jobs.values())
            if interruption:
                with monkeypatch.context() as failure:
                    if interruption in {'before_task_ack', 'before_publication_link'}:
                        change = service._change

                        def fail_to_record(project_id, task_id, updates, session=None):
                            if (
                                interruption == 'before_task_ack' and updates.get('placement') == 'placed'
                                or interruption == 'before_publication_link' and 'publicationOperations' in updates
                            ):
                                raise OSError('Interrupted before saving publication evidence')
                            return change(project_id, task_id, updates, session=session)

                        failure.setattr(service, '_change', fail_to_record)
                    else:
                        place = service.placement

                        def committed_without_ack(*args, **kwargs):
                            place(*args, **kwargs)
                            raise OSError('Response lost after publishing')

                        failure.setattr(service, 'placement', committed_without_ack)
                    failure_result = await gateway.call(call_id, 'compression_task', arguments)
                    assert failure_result.error and failure_result.retryable == (interruption == 'before_publication_link')
                if interruption == 'before_publication_link':
                    assert not service.get(pid, media_task).get('publicationOperations')
                    assert not store.snapshot(project_id).canvasItems
                    current = reopened.public_state(project_id, uuid5(project_id, 'assistant'), active_turn_id=turn)['tasks'][0]
                    assert not current['pendingWrites'] and current['acceptedReceipts'][0]['retryable']
                else:
                    assert decisions.get_task(project_id, task_id)['pendingWrites']
                    assert len(store.snapshot(project_id).canvasItems) == 1
                if interruption == 'before_task_ack':
                    assert service.get(pid, media_task)['placement'] == 'pending'
                    node = store.snapshot(project_id).canvasItems[0]
                    hidden = store.execute(parse_command(dict(
                        commandId=uuid4(), projectId=project_id, type='canvas.hide', payload=dict(itemId=node.id),
                        expectedVersions=[dict(objectType='canvas_item', id=node.id, revision=node.revision)],
                    )), session=session)
                    assert hidden.status == 'applied'
            if interruption in {None, 'before_publication_link'}:
                placed = await gateway.call(call_id, 'compression_task', arguments)
                assert placed.error is None and placed.value['placement'] == 'placed'
            if mode == 'auto':
                decisions.finalize_segment(project_id, turn, reply_text='Published', segment_status='completed')
            restored = reopened.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
            assert restored['stage'] == 'completed' and restored['plan']['steps'][0]['status'] == 'completed'
            assert not restored['pendingWrites'] and len(store.snapshot(project_id).canvasItems) == 1
            assert [entry['status'] for entry in restored['acceptedReceipts']] == ['applied']
            if interruption == 'before_task_ack':
                accepted = restored['acceptedReceipts'][0]
                published = accepted['receipt']['result']
                assert published['outputs'][0]['canvasItemId'] == str(node.id)
                cursor = store.snapshot(project_id).eventCursor
                repeated = service.placement(
                    pid, media_task, 'placed', session, policy='explicit', operation_id=UUID(accepted['commandId']),
                )
                assert repeated['placement'] == 'placed'
                assert store.snapshot(project_id).eventCursor == cursor
                assert not store.snapshot(project_id).canvasItems[0].visible
        finally:
            start.set()
            await gateway.close()
            await service.close()

    asyncio.run(go())


@pytest.mark.cpu
def test_existing_media_task_with_different_identity_cannot_be_recovered_as_accepted(tmp_path_factory):
    for lose_refusal in [False, True]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            project = make_project_case(tmp_path)
            check_existing_media_task_with_different_identity_cannot_be_recovered_as_accepted(project, monkeypatch, lose_refusal)


def check_existing_media_task_with_different_identity_cannot_be_recovered_as_accepted(project, monkeypatch, lose_refusal):
    store, pid, session = project
    project_id, task_id = UUID(pid), uuid4()
    config = ModelConfigs(store.local.repository)
    source = upload(store, pid, session, 'source.mp4', mp4())

    async def go():
        service = ToolTasks(store.local, config, CreationToolAssets(store), projects=store)
        tools = AgentTools(store, SimpleNamespace(tool_tasks=service), config)
        decisions = tools.decisions
        decisions.begin_task(project_id, uuid5(project_id, 'assistant'), task_id,
                             mode='ask', runtime='codex', referenced_asset_ids=[])
        decisions.save_plan(project_id, task_id, UpdatePlanInput(summary='Compress video', steps=['Compress video']))
        approval = decisions.claim_plan_execution(project_id, session, task_id, PlanConfirmInput(planRevision=1))
        turn = UUID(approval['continuationId'])
        decisions.mark_model_dispatched(project_id, task_id, turn)
        operation = str(step_operation_id(approval['task'], approval['task']['plan']['steps'][0]))
        await service.submit(pid, {'id': operation, 'tool': 'video-compress', 'sourceAssetIds': [source],
                                   'parameters': {'preset': 'preview'}, 'modelConfigIds': {'video': str(uuid4())}}, session)
        try:
            with monkeypatch.context() as drop:
                if lose_refusal:
                    def lose_agent_acknowledgement(*args):
                        raise OSError('Failure before recording the business rejection')
                    drop.setattr(decisions, 'record_pre_write_failure', lose_agent_acknowledgement)
                with pytest.raises(OSError if lose_refusal else ProjectError):
                    await tools.execute(project_id, turn, session, f'cli:{operation}', 'video_compress', {
                        'taskId': operation, 'sourceAssetId': source, 'preset': 'preview',
                    }, [], None, 'codex')
            reopened = DecisionStore(CreationProjects(LocalProjects(store.local.repository)))
            restored = reopened.public_state(project_id, uuid5(project_id, 'assistant'))['tasks'][0]
            assert not restored['pendingWrites']
            assert [entry['status'] for entry in restored['acceptedReceipts']] == ['rejected']
            assert [task['id'] for task in service.list(pid)] == [operation]
        finally:
            await service.close()

    asyncio.run(go())


# Hardware decoding

def graph(pixel_format):
    return f'[graph 0 input from stream 0:0 @ 0x4] [verbose] w:64 h:48 pixfmt:{pixel_format} tb:1/30 fr:30/1 sar:1/1\n'


CONFIRMED = '[h264 @ 0x1] Reinit context to 64x48, pix_fmt: videotoolbox_vld\n' + graph('nv12')
FELL_BACK = ('[h264 @ 0x1] [error] VideoToolbox malfunction.\n'
             '[h264 @ 0x1] [error] Failed setup for format videotoolbox_vld: hwaccel initialisation returned error.\n' + graph('yuv420p'))


def stats(errors=0):
    return f'[in#0 @ 0x2]   Input stream #0:0 (video): 3 packets read (9 bytes); 3 frames decoded; {errors} decode errors;\n'


class FakeFFmpeg:
    def __init__(self, *outcomes, codec=('h264', 'yuv420p'), methods='videotoolbox', streams=None, probe_fails=0):
        self.outcomes, self.methods, self.probe_fails = list(outcomes), methods, probe_fails
        self.streams = streams if streams is not None else [{'codec_name': codec[0], 'pix_fmt': codec[1], 'disposition': {'attached_pic': 0}}]
        self.decodes, self.timeouts = [], []

    def __call__(self, arguments, *, capture_output, timeout):
        if arguments[0] == 'ffprobe':
            return self.done(json.dumps({'streams': self.streams}))
        if '-version' in arguments and self.probe_fails:
            self.probe_fails -= 1
            raise subprocess.TimeoutExpired(arguments, timeout)
        if '-version' in arguments:
            return self.done('ffmpeg version test-build\n')
        if '-hwaccels' in arguments:
            return self.done(f'Hardware acceleration methods:\n{self.methods}\n')
        if '-h' in arguments:
            return self.done('-fps_mode  set framerate mode\n')
        self.decodes.append(arguments)
        self.timeouts.append(timeout)
        returncode, written, log = self.outcomes.pop(0) if '-hwaccel' in arguments else (0, 3, '')
        out = Path(arguments[-1]).parent
        for index in range(1, written + 1):
            (out / f'{index:05d}.png').write_bytes(b'hardware' if '-hwaccel' in arguments else b'software')
        if returncode == 'timeout':
            raise subprocess.TimeoutExpired(arguments, timeout)
        return subprocess.CompletedProcess(arguments, returncode, b'', log.encode())

    @staticmethod
    def done(stdout):
        return subprocess.CompletedProcess([], 0, stdout.encode(), b'')


@contextmanager
def make_fake_case(monkeypatch):
    def install(*outcomes, host=True, **options):
        ffmpeg = FakeFFmpeg(*outcomes, **options)
        monkeypatch.setenv(media.HWACCEL_SETTING, 'auto')
        monkeypatch.setattr(media.subprocess, 'run', ffmpeg)
        monkeypatch.setattr(media.shutil, 'which', lambda name: f'/fake/{name}')
        monkeypatch.setattr(media, '_apple_silicon', lambda: host)
        return ffmpeg
    media._FFMPEG_BUILDS.clear()
    media._FRAME_SYNC.clear()
    yield install
    media._FFMPEG_BUILDS.clear()
    media._FRAME_SYNC.clear()


@pytest.fixture
def fake(monkeypatch):
    with make_fake_case(monkeypatch) as value:
        yield value


def hardware(ffmpeg):
    return ['-hwaccel' in arguments for arguments in ffmpeg.decodes]


def contents(folder):
    return sorted((path.name, path.read_bytes()) for path in folder.iterdir())


@pytest.mark.cpu
def test_confirmed_hardware_frames_move_into_place_and_are_logged(fake, tmp_path, caplog):
    ffmpeg = fake((0, 3, CONFIRMED + stats()))
    with caplog.at_level(logging.INFO, logger=media.__name__):
        frames = media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert hardware(ffmpeg) == [True]
    assert [path.name for path in frames] == ['00001.png', '00002.png', '00003.png']
    assert contents(tmp_path / 'frames') == [(f'{index:05d}.png', b'hardware') for index in (1, 2, 3)]
    command = ffmpeg.decodes[0]
    assert command[command.index('-hwaccel') + 1] == 'videotoolbox' and command.index('-hwaccel') < command.index('-i')
    assert command[command.index('-vf') + 1] == 'format=yuv420p,format=rgb24'
    assert 'ffmpeg=/fake/ffmpeg (ffmpeg version test-build) requested=videotoolbox confirmed=videotoolbox' in caplog.text


@pytest.mark.cpu
def test_ffmpeg_internal_fallback_with_a_clean_exit_is_used_once(fake, tmp_path, caplog):
    ffmpeg = fake((0, 3, FELL_BACK + stats()))
    with caplog.at_level(logging.INFO, logger=media.__name__):
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames', gray=True)
    assert hardware(ffmpeg) == [True]
    assert ffmpeg.decodes[0][ffmpeg.decodes[0].index('-vf') + 1] == 'format=yuv420p,format=gray'
    assert 'confirmed=software reason=ffmpeg-fallback' in caplog.text


@pytest.mark.cpu
def test_unconfirmed_backend_is_logged_as_unknown(fake, tmp_path, caplog):
    fake((0, 3, graph('nv12') + stats()))
    with caplog.at_level(logging.INFO, logger=media.__name__):
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert 'requested=videotoolbox confirmed=unknown' in caplog.text


@pytest.mark.cpu
@pytest.mark.parametrize('outcome, reason', [
    ((1, 5, '[h264 @ 0x1] [error] hardware accelerator failed to decode picture\n[fatal] Conversion failed!\n'), 'hardware-failure'),
    ((1, 5, '[fatal] Device creation failed: -12.\n'), 'hardware-failure'),
    ((0, 5, CONFIRMED + stats(errors=4)), 'decode-errors'),
    ((0, 2, CONFIRMED + '[h264 @ 0x1] [error] corrupted macroblock 3 4 (total_coeff=-1)\n'), 'decode-errors'),
    ((0, 3, FELL_BACK), 'decode-errors'),
    ((0, 5, CONFIRMED + graph('nv24') + stats()), 'input-format'),
    ((0, 5, '[h264 @ 0x1] Reinit context to 64x48, pix_fmt: videotoolbox_vld\n' + stats()), 'input-format'),
    ((0, 5, '[in#0 @ 0x2] [info]     comment         : Input stream #0:0 (video): 3 packets read (9 bytes); '
          '3 frames decoded; 0 decode errors;\n' + CONFIRMED + stats(errors=4)), 'decode-errors'),
])
def test_a_recognised_hardware_failure_retries_software_once_without_partial_output(fake, tmp_path, caplog, outcome, reason):
    ffmpeg = fake(outcome)
    with caplog.at_level(logging.INFO, logger=media.__name__):
        frames = media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert hardware(ffmpeg) == [True, False]
    assert len(frames) == 3 and contents(tmp_path / 'frames') == [(f'{index:05d}.png', b'software') for index in (1, 2, 3)]
    assert ffmpeg.timeouts[1] <= ffmpeg.timeouts[0] <= 900
    assert f'confirmed=software reason={reason}' in caplog.text


@pytest.mark.cpu
def test_other_failures_keep_the_software_error_without_a_retry(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_fake_case(monkeypatch) as fake:
            tmp_path = tmp_path_factory.mktemp('case')
            check_other_failures_keep_the_software_error_without_a_retry(fake, tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_fake_case(monkeypatch) as fake:
            tmp_path = tmp_path_factory.mktemp('case')
            check_an_output_error_naming_the_attempt_directory_is_not_a_hardware_failure(fake, tmp_path, monkeypatch)


def check_other_failures_keep_the_software_error_without_a_retry(fake, tmp_path):
    ffmpeg = fake((1, 1, '[in#0 @ 0x2] [error] Error opening input: Invalid data found when processing input\n'
                         '[fatal] Error opening input files: Invalid data found when processing input\n'))
    with pytest.raises(ProjectError) as error:
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert error.value.status == 422
    assert str(error.value) == '本地媒体处理失败：Error opening input files: Invalid data found when processing input'
    assert hardware(ffmpeg) == [True] and list((tmp_path / 'frames').iterdir()) == []


def check_an_output_error_naming_the_attempt_directory_is_not_a_hardware_failure(fake, tmp_path, monkeypatch):
    source = tmp_path / 'videotoolbox-hwaccel.mp4'
    ffmpeg = fake()
    def failing(arguments, **options):
        if '-hwaccel' in arguments:
            ffmpeg.decodes.append(arguments)
            out = Path(arguments[-1]).parent
            log = f'[fatal] Error opening input {source}\n[image2 @ 0x3] [error] Could not open file : {out}/00001.png\n'
            return subprocess.CompletedProcess(arguments, 1, b'', log.encode())
        return FakeFFmpeg.__call__(ffmpeg, arguments, **options)
    monkeypatch.setattr(media.subprocess, 'run', failing)
    with pytest.raises(ProjectError) as error:
        media.frames_of(source, tmp_path / 'frames')
    assert error.value.status == 422 and hardware(ffmpeg) == [True]
    assert str(error.value) == f"本地媒体处理失败：{f'Could not open file : {tmp_path / 'frames'}/00001.png'[:200]}"
    assert list((tmp_path / 'frames').iterdir()) == []


@pytest.mark.cpu
def test_a_failed_capability_probe_is_not_remembered(fake, tmp_path, caplog):
    ffmpeg = fake((0, 3, CONFIRMED + stats()), probe_fails=1)
    with caplog.at_level(logging.INFO, logger=media.__name__):
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'first')
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'second')
    assert 'confirmed=software reason=ffmpeg-probe' in caplog.text
    assert hardware(ffmpeg) == [False, True]


@pytest.mark.cpu
def test_a_hardware_timeout_keeps_the_timeout_and_removes_partial_output(fake, tmp_path):
    ffmpeg = fake(('timeout', 2, ''))
    with pytest.raises(ProjectError) as error:
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert error.value.status == 504
    assert hardware(ffmpeg) == [True] and list((tmp_path / 'frames').iterdir()) == []


@pytest.mark.cpu
def test_the_software_retry_shares_the_original_deadline(fake, tmp_path, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(media.time, 'monotonic', lambda: now[0])
    ffmpeg = fake((1, 0, '[fatal] Device creation failed: -12.\n'))
    def slow(arguments, **options):
        if '-hwaccel' in arguments:
            now[0] += 900.5
        return ffmpeg(arguments, **options)
    monkeypatch.setattr(media.subprocess, 'run', slow)
    with pytest.raises(ProjectError) as error:
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert error.value.status == 504 and hardware(ffmpeg) == [True]


@pytest.mark.cpu
def test_capability_and_stream_probes_spend_the_same_deadline(tmp_path_factory):
    for spent, outcomes, limits in [
        ({'-version': 10.0}, [], [10, 890]),
        ({'-version': 9.0, '-hwaccels': 9.0, 'ffprobe': 60.0}, [], [10, 10, 60, 822]),
        ({'-version': 9.0, '-hwaccels': 9.0, 'ffprobe': 1.0}, [(0, 3, CONFIRMED + stats())], [10, 10, 60, 881]),
    ]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            with make_fake_case(monkeypatch) as fake:
                tmp_path = tmp_path_factory.mktemp('case')
                check_capability_and_stream_probes_spend_the_same_deadline(fake, tmp_path, monkeypatch, spent, outcomes, limits)


def check_capability_and_stream_probes_spend_the_same_deadline(fake, tmp_path, monkeypatch, spent, outcomes, limits):
    now = [0.0]
    monkeypatch.setattr(media.time, 'monotonic', lambda: now[0])
    ffmpeg = fake(*outcomes)
    probes = []
    def slow(arguments, **options):
        step = next((key for key in spent if key in arguments), None)
        if step is not None:
            probes.append(options['timeout'])
            now[0] += spent[step]
            if spent[step] >= options['timeout']:
                raise subprocess.TimeoutExpired(arguments, options['timeout'])
        return ffmpeg(arguments, **options)
    monkeypatch.setattr(media.subprocess, 'run', slow)
    media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert probes + ffmpeg.timeouts == limits
    assert hardware(ffmpeg) == [bool(outcomes)]


@pytest.mark.cpu
def test_probes_that_exhaust_the_deadline_time_out_without_decoding(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_fake_case(monkeypatch) as fake:
            tmp_path = tmp_path_factory.mktemp('case')
            check_probes_that_exhaust_the_deadline_time_out_without_decoding(fake, tmp_path, monkeypatch)
    with pytest.MonkeyPatch.context() as monkeypatch:
        with make_fake_case(monkeypatch) as fake:
            tmp_path = tmp_path_factory.mktemp('case')
            check_a_cold_frame_sync_probe_spends_the_same_deadline(fake, tmp_path, monkeypatch)


def check_probes_that_exhaust_the_deadline_time_out_without_decoding(fake, tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(media.time, 'monotonic', lambda: now[0])
    ffmpeg = fake()
    def stalled(arguments, **options):
        if arguments[0] == 'ffprobe':
            now[0] += 900
            raise subprocess.TimeoutExpired(arguments, options['timeout'])
        return ffmpeg(arguments, **options)
    monkeypatch.setattr(media.subprocess, 'run', stalled)
    with pytest.raises(ProjectError) as error:
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert error.value.status == 504 and ffmpeg.decodes == []


def check_a_cold_frame_sync_probe_spends_the_same_deadline(fake, tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(media.time, 'monotonic', lambda: now[0])
    ffmpeg = fake()
    spent, limits = {'-version': 9.0, '-hwaccels': 9.0, 'ffprobe': 1.0, '-h': 5.0}, []
    def slow(arguments, **options):
        step = next(key for key in (*spent, None) if key is None or key in arguments)
        if step is not None:
            limits.append(options['timeout'])
            now[0] += spent[step]
            if spent[step] >= options['timeout']:
                raise subprocess.TimeoutExpired(arguments, options['timeout'])
        return ffmpeg(arguments, **options)
    monkeypatch.setattr(media.subprocess, 'run', slow)
    folder = tmp_path / 'frames'
    folder.mkdir()
    with pytest.raises(ProjectError) as error:
        media._decoded(tmp_path / 'in.mp4', folder, lambda decoder, out: ['ffmpeg', media._frame_sync_option(), str(out / '%05d.png')],
                       timeout=20)
    assert error.value.status == 504
    assert limits == [10, 10, 2, 1] and ffmpeg.decodes == [] and list(folder.iterdir()) == []

@pytest.mark.cpu
def test_unverified_combinations_keep_the_original_software_command(tmp_path_factory):
    for setting, options, host in [
        (None, {}, True),
        ('off', {}, True),
        ('auto', {}, False),
        ('auto', {'methods': ''}, True),
        ('auto', {'codec': ('hevc', 'yuv420p')}, True),
        ('auto', {'codec': ('h264', 'yuv420p10le')}, True),
        ('auto', {'codec': ('h264', 'yuv422p')}, True),
        ('auto', {'codec': ('h264', 'yuvj420p')}, True),
        ('auto', {'streams': []}, True),
        ('auto', {'streams': [{'codec_name': 'h264', 'pix_fmt': 'yuv420p', 'side_data_list': [{'side_data_type': 'Display Matrix'}]}]}, True),
        ('auto', {'streams': [{'codec_name': 'h264', 'pix_fmt': 'yuv420p'}, {'codec_name': 'h264', 'pix_fmt': 'yuv444p'}]}, True),
    ]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            with make_fake_case(monkeypatch) as fake:
                tmp_path = tmp_path_factory.mktemp('case')
                ffmpeg = fake(host=host, **options)
                if setting is None:
                    monkeypatch.delenv(media.HWACCEL_SETTING)
                else:
                    monkeypatch.setenv(media.HWACCEL_SETTING, setting)
                media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
                assert hardware(ffmpeg) == [False]
                assert ffmpeg.decodes[0][:4] == ['ffmpeg', '-v', 'error', '-y']
                assert ffmpeg.decodes[0][ffmpeg.decodes[0].index('-vf') + 1] == 'format=rgb24'


def _videotoolbox_build():
    executable = shutil.which('ffmpeg')
    if not (executable and media._apple_silicon()):
        return False
    try:
        return 'videotoolbox' in media._ffmpeg_build(executable, time.monotonic() + 30)[1]
    except ProjectError:
        return False


real_videotoolbox = pytest.mark.skipif(not _videotoolbox_build(), reason='needs Apple Silicon and an FFmpeg with VideoToolbox')


def _encode(path, *arguments):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *arguments, str(path)], check=True, capture_output=True)
    return path


def samples(folder):
    plain = _encode(folder / 'bframes.mp4', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=30:duration=1',
                    '-c:v', 'libx264', '-bf', '2', '-pix_fmt', 'yuv420p')
    variable = _encode(folder / 'variable.mp4', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=12:duration=2',
                       '-vf', "select='lt(n,3)+eq(n,9)+eq(n,14)+eq(n,23)'", media._frame_sync_option(), 'passthrough',
                       '-c:v', 'libx264', '-pix_fmt', 'yuv420p')
    rotated = _encode(folder / 'rotated.mp4', '-display_rotation', '90', '-i', str(plain), '-c', 'copy')
    return {'bframes': plain, 'variable': variable, 'rotated': rotated}


EXPECTED = {'bframes': (30, (360, 640)), 'variable': (6, (360, 640)), 'rotated': (30, (640, 360))}


def pixels(frames):
    return [np.asarray(Image.open(path)) for path in frames]


@pytest.mark.cpu
@real_videotoolbox
@pytest.mark.parametrize('gray', [False, True])
def test_videotoolbox_frames_match_software_order_count_orientation_and_colour(tmp_path, monkeypatch, caplog, gray):
    media._FFMPEG_BUILDS.clear()
    for name, source in samples(tmp_path).items():
        monkeypatch.setenv(media.HWACCEL_SETTING, 'off')
        software = media.frames_of(source, tmp_path / f'{name}-software', gray=gray)
        monkeypatch.setenv(media.HWACCEL_SETTING, 'auto')
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=media.__name__):
            hardware_frames = media.frames_of(source, tmp_path / f'{name}-hardware', gray=gray)
        if name == 'rotated':
            assert 'requested=auto confirmed=software reason=input-format' in caplog.text
        elif 'confirmed=videotoolbox' not in caplog.text:
            pytest.skip(f'VideoToolbox did not decode {name} on this host: {caplog.text.strip()}')
        assert [path.name for path in hardware_frames] == [path.name for path in software], name
        decoded = pixels(hardware_frames)
        assert all(np.array_equal(a, b) for a, b in zip(decoded, pixels(software), strict=True)), name
        assert (len(decoded), decoded[0].shape[:2]) == EXPECTED[name], name


@pytest.mark.cpu
@real_videotoolbox
def test_a_mid_stream_format_change_is_redecoded_in_software(tmp_path, monkeypatch, caplog):
    parts = [_encode(tmp_path / f'{layout}.ts', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=30:duration=1',
                     '-c:v', 'libx264', '-pix_fmt', layout, '-f', 'mpegts') for layout in ('yuv420p', 'yuv444p')]
    source = tmp_path / 'joined.ts'
    source.write_bytes(b''.join(part.read_bytes() for part in parts))
    monkeypatch.setenv(media.HWACCEL_SETTING, 'off')
    software = media.frames_of(source, tmp_path / 'software')
    monkeypatch.setenv(media.HWACCEL_SETTING, 'auto')
    media._FFMPEG_BUILDS.clear()
    with caplog.at_level(logging.INFO, logger=media.__name__):
        mixed = media.frames_of(source, tmp_path / 'mixed')
    assert 'requested=videotoolbox confirmed=software reason=input-format' in caplog.text
    assert all(np.array_equal(a, b) for a, b in zip(pixels(mixed), pixels(software), strict=True))

@pytest.mark.cpu
@real_videotoolbox
def test_videotoolbox_unavailable_inside_a_sandbox_falls_back_inside_ffmpeg(tmp_path, monkeypatch, caplog):
    real = shutil.which('ffmpeg')
    wrapper = tmp_path / 'bin' / 'ffmpeg'
    wrapper.parent.mkdir()
    profile = ('(version 1)(allow default)(deny iokit-open)'
               '(deny mach-lookup (global-name-regex #"^com\\.apple\\.(coremedia|videotoolbox|VTDecoder)"))')
    wrapper.write_text(f"#!/bin/sh\nexec /usr/bin/sandbox-exec -p '{profile}' '{real}' \"$@\"\n")
    wrapper.chmod(0o755)
    if subprocess.run(['/usr/bin/sandbox-exec', '-p', profile, '/usr/bin/true'], capture_output=True).returncode:
        pytest.skip('sandbox-exec cannot apply a profile inside the current sandbox')
    source = samples(tmp_path)['bframes']
    monkeypatch.setenv(media.HWACCEL_SETTING, 'off')
    software = media.frames_of(source, tmp_path / 'software')
    monkeypatch.setenv('PATH', f"{wrapper.parent}:{Path(real).parent}:/usr/bin:/bin")
    monkeypatch.setenv(media.HWACCEL_SETTING, 'auto')
    media._FFMPEG_BUILDS.clear()
    with caplog.at_level(logging.INFO, logger=media.__name__):
        fallback = media.frames_of(source, tmp_path / 'fallback')
    media._FFMPEG_BUILDS.clear()
    assert re.search(r'requested=videotoolbox confirmed=software reason=(ffmpeg-fallback|hardware-failure)', caplog.text)
    assert all(np.array_equal(a, b) for a, b in zip(pixels(fallback), pixels(software), strict=True))


# Heif

FIXTURES = Path(__file__).resolve().parents[2] / 'fixtures' / 'heif'


def assert_portrait(data):
    with Image.open(BytesIO(data)) as image:
        assert image.size == (192, 320)
        assert image.getpixel((96, 40))[0] > 200
        assert image.getpixel((96, 280))[2] > 200


@pytest.mark.cpu
def test_heif_original_preview_orientation_and_reopen(tmp_path_factory):
    for name in ['photo', 'misnamed.bin']:
        for suffix in ['heic', 'heif']:
            tmp_path = tmp_path_factory.mktemp('case')
            storage = make_storage_case(tmp_path)
            check_heif_original_preview_orientation_and_reopen(storage, suffix, name)


def check_heif_original_preview_orientation_and_reopen(storage, suffix, name):
    projects, pid, session = storage
    data = (FIXTURES / f'oriented.{suffix}').read_bytes()
    asset, _, _ = import_asset(storage, f'{name}.{suffix}' if name == 'photo' else name, data)
    assert asset.kind == 'image' and asset.metadata.mimeType == f'image/{suffix}'
    assert (asset.metadata.width, asset.metadata.height) == (192, 320)
    service = CreationAssets(projects)
    assert_portrait(service.thumbnail(pid, asset.id)[0])
    assert_portrait(service.browser_image(pid, asset.id)[0])
    assert_portrait(preview(asset.fingerprint, data, 'image'))
    before = projects.snapshot(pid)
    projects.local.release(session)
    reopened = CreationProjects(LocalProjects(projects.local.repository))
    service = CreationAssets(reopened)
    with service.open_media(pid, asset.id)[0] as original:
        assert original.read() == data
    assert_portrait(service.browser_image(pid, asset.id)[0])
    assert reopened.snapshot(pid) == before
    with TestClient(create_app(projects.local)) as client:
        path = f'/api/creation/projects/{pid}/assets/{asset.id}'
        headers = {'X-OpenDirector-Request': '1'}
        original = client.get(path + '/content', headers=headers)
        assert original.content == data and original.headers['content-type'] == f'image/{suffix}'
        display = client.get(path + '/browser-image', headers=headers)
        assert display.status_code == 200 and display.headers['content-type'] == 'image/png'
        assert_portrait(display.content)


@pytest.mark.cpu
def test_heif_preview_profiles_match_original(tmp_path_factory):
    for mode in ['RGB', 'L']:
        for suffix in ['heic', 'heif']:
            for profiled in [False, True]:
                tmp_path = tmp_path_factory.mktemp('case')
                storage = make_storage_case(tmp_path)
                check_heif_preview_profiles_match_original(storage, tmp_path, profiled, suffix, mode)


def check_heif_preview_profiles_match_original(storage, tmp_path, profiled, suffix, mode):
    projects, pid, _ = storage
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes() if profiled else None
    output = BytesIO()
    Image.new(mode, (640, 400), 'red').save(output, 'HEIF', icc_profile=profile)
    data = output.getvalue()
    if suffix == 'heif':
        data = data[:8] + b'mif1' + data[12:]
    asset, _, _ = import_asset(storage, f'profile.{suffix}', data)
    service = CreationAssets(projects)
    with Image.open(BytesIO(data)) as original:
        assert original.info.get('icc_profile') == profile
    # Deliberately mismatched RGB metadata on grayscale pixels must not propagate.
    expected_profile = profile if mode == 'RGB' else None
    with TestClient(create_app(projects.local)) as client:
        for route, size in [('browser-image', (640, 400)), ('thumbnail', (480, 300))]:
            response = client.get(f'/api/creation/projects/{pid}/assets/{asset.id}/{route}',
                headers={'X-OpenDirector-Request': '1'})
            assert response.status_code == 200
            with Image.open(BytesIO(response.content)) as image:
                assert image.size == size
                assert image.info.get('icc_profile') == expected_profile, route
    agent_preview = service.preview(pid, asset.id, tmp_path / 'agent-preview')
    for rendered in [Path(agent_preview['preview']['path']).read_bytes(),
                     preview(asset.fingerprint, data, 'image')]:
        with Image.open(BytesIO(rendered)) as image:
            assert image.size == (480, 300)
            assert image.info.get('icc_profile') == expected_profile
    with service.open_media(pid, asset.id)[0] as original:
        assert original.read() == data


@pytest.mark.cpu
def test_invalid_image_upload_is_localized_and_does_not_publish(tmp_path_factory):
    for invalid in ['corrupt', 'pixels', 'sequence', 'multiple_images']:
        for locale in ['zh-CN', 'en-US']:
            tmp_path = tmp_path_factory.mktemp('case')
            storage = make_storage_case(tmp_path)
            check_invalid_image_upload_is_localized_and_does_not_publish(storage, locale, invalid)


def check_invalid_image_upload_is_localized_and_does_not_publish(storage, locale, invalid):
    projects, pid, session = storage
    if invalid == 'corrupt':
        data = (FIXTURES / 'oriented.heic').read_bytes()[:100]
    elif invalid == 'sequence':
        data = (FIXTURES / 'oriented.heic').read_bytes()
        data = data[:8] + b'hevc' + data[12:]
    elif invalid == 'multiple_images':
        output = BytesIO()
        Image.new('RGB', (64, 64), 'red').save(output, 'HEIF', save_all=True,
            append_images=[Image.new('RGB', (64, 64), 'blue')])
        data = output.getvalue()
        assert heif_type(data) == 'image/heic'
        with Image.open(BytesIO(data)) as image:
            assert image.n_frames == 2
    else:
        output = BytesIO()
        Image.new('RGB', (5001, 5000)).save(output, 'PNG')
        data = output.getvalue()
    with TestClient(create_app(projects.local)) as client:
        response = client.put(f'/api/creation/projects/{pid}/uploads/{uuid4()}', content=data,
            headers={'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session,
                     'X-Asset-Name': 'photo.heic', 'X-Asset-Kind': 'image', 'Accept-Language': locale})
    assert response.status_code == (413 if invalid == 'pixels' else 400)
    message = response.json()['detail']
    expected = ('25 million' if invalid == 'pixels' else 'decoded') if locale == 'en-US' else (
        '2500 万' if invalid == 'pixels' else '无法读取图片')
    assert expected in message
    assert projects.snapshot(pid).assets == ()


@pytest.mark.cpu
def test_heif_detection_does_not_admit_avif_video_or_sequences():
    for data in (b'', b'not an image', b'\x00\x00\x00\x18ftypavif\x00\x00\x00\x00',
                 b'\x00\x00\x00\x18ftyphevc\x00\x00\x00\x00',
                 b'\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00'):
        assert heif_type(data) is None


@pytest.mark.cpu
def test_browser_image_revalidation_skips_decode_but_checks_original(storage, monkeypatch):
    projects, pid, _ = storage
    asset, _, _ = import_asset(storage, 'photo.heic', (FIXTURES / 'oriented.heic').read_bytes())
    with TestClient(create_app(projects.local)) as client:
        path = f'/api/creation/projects/{pid}/assets/{asset.id}/browser-image'
        headers = {'X-OpenDirector-Request': '1'}
        display = client.get(path, headers=headers)
        assert display.status_code == 200
        old_etag = f'"browser-image-{asset.fingerprint}"'
        changed = client.get(path, headers={**headers, 'If-None-Match': old_etag})
        assert changed.status_code == 200 and changed.content == display.content
        assert changed.headers['etag'] != old_etag
        def forbidden_decode(*args):
            raise AssertionError('An unchanged image must not be decoded again')
        monkeypatch.setattr('opendirector.application.library.creation_assets.open_image', forbidden_decode, raising=False)
        headers['If-None-Match'] = display.headers['etag']
        unchanged = client.get(path, headers=headers)
        assert unchanged.status_code == 304 and unchanged.content == b''
        assert unchanged.headers['etag'] == display.headers['etag']
        assert unchanged.headers['cache-control'] == 'private, no-cache'
        (project_dir(projects, pid) / asset.path).write_bytes(b'tampered')
        assert client.get(path, headers=headers).status_code == 409


@pytest.mark.cpu
def test_non_heif_browser_image_is_rejected_even_with_matching_validator(tmp_path_factory):
    for locale in ['zh-CN', 'en-US']:
        tmp_path = tmp_path_factory.mktemp('case')
        storage = make_storage_case(tmp_path)
        projects, pid, _ = storage
        asset, _, _ = import_asset(storage)
        with TestClient(create_app(projects.local)) as client:
            response = client.get(f'/api/creation/projects/{pid}/assets/{asset.id}/browser-image', headers={
                'X-OpenDirector-Request': '1', 'Accept-Language': locale,
                'If-None-Match': f'"browser-image-v2-{asset.fingerprint}"'})
        assert response.status_code == 422
        assert ('does not support' if locale == 'en-US' else '不支持预览') in response.json()['detail']


@pytest.mark.cpu
def test_decode_failure_has_localizable_code():
    with pytest.raises(ProjectError) as error:
        open_image(b'broken image')
    assert error.value.status == 422 and error.value.code == 'image_decode'


@pytest.mark.cpu
def test_standalone_asset_thumbnail_registers_heif_decoder():
    check_standalone_asset_thumbnail_registers_heif_decoder()
    check_heif_library_thumbnail_composites_transparency()


def check_standalone_asset_thumbnail_registers_heif_decoder():
    subprocess.run([sys.executable, '-c', '''
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from opendirector.application.library.creation_assets import CreationAssets
from opendirector.ports.gateway import register_gateway
from PIL import Image
register_gateway(SimpleNamespace(uploads=lambda projects: None))
service = CreationAssets(None)
asset = SimpleNamespace(kind='image', fingerprint='standalone')
data = Path('tests/fixtures/heif/oriented.heic').read_bytes()
service.open_media = lambda *args, **kwargs: (BytesIO(data), asset)
with Image.open(BytesIO(service.thumbnail(None, None)[0])) as image:
    assert image.size == (192, 320)
'''], check=True)


def check_heif_library_thumbnail_composites_transparency():
    output = BytesIO()
    Image.new('RGBA', (64, 64), (255, 0, 0, 0)).save(output, 'HEIF')
    data = output.getvalue()
    with Image.open(BytesIO(data)) as source:
        assert source.convert('RGBA').getpixel((32, 32))[3] == 0
    with Image.open(BytesIO(preview('transparent-heif', data, 'image'))) as image:
        assert min(image.getpixel((32, 32))) > 245


@pytest.mark.cpu
def test_preview_decode_failure_is_localized(tmp_path_factory):
    for route in ['browser-image', 'thumbnail']:
        for locale in ['zh-CN', 'en-US']:
            with pytest.MonkeyPatch.context() as monkeypatch:
                tmp_path = tmp_path_factory.mktemp('case')
                storage = make_storage_case(tmp_path)
                check_preview_decode_failure_is_localized(storage, monkeypatch, locale, route)


def check_preview_decode_failure_is_localized(storage, monkeypatch, locale, route):
    projects, pid, _ = storage
    asset, _, _ = import_asset(storage, 'photo.heic', (FIXTURES / 'oriented.heic').read_bytes())
    def failed_decoder(*args, **kwargs):
        raise OSError('decoder failure')
    monkeypatch.setattr(Image, 'open', failed_decoder)
    with TestClient(create_app(projects.local)) as client:
        response = client.get(f'/api/creation/projects/{pid}/assets/{asset.id}/{route}', headers={
            'X-OpenDirector-Request': '1', 'Accept-Language': locale})
    assert response.status_code == 422
    assert ('decoded' if locale == 'en-US' else '无法读取图片') in response.json()['detail']


@pytest.mark.cpu
def test_heif_at_pixel_limit_has_full_resolution_browser_display(storage):
    projects, pid, _ = storage
    output = BytesIO()
    Image.new('RGB', (5000, 5000), 'red').save(output, 'HEIF', quality=10, enc_params={'preset': 'ultrafast'})
    asset, _, _ = import_asset(storage, 'large.heic', output.getvalue())
    assert (asset.metadata.width, asset.metadata.height) == (5000, 5000)
    display, _ = CreationAssets(projects).browser_image(pid, asset.id)
    with Image.open(BytesIO(display)) as image:
        assert image.size == (5000, 5000)
        assert image.getpixel((4999, 4999))[0] > 200


@pytest.mark.cpu
def test_agent_import_and_preview_use_the_same_validated_original(tmp_path_factory):
    for suffix in ['heic', 'heif']:
        tmp_path = tmp_path_factory.mktemp('case')
        publication = make_publication_case(tmp_path)
        check_agent_import_and_preview_use_the_same_validated_original(publication, suffix)


def check_agent_import_and_preview_use_the_same_validated_original(publication, suffix):
    business, run, work = publication
    data = (FIXTURES / f'oriented.{suffix}').read_bytes()
    name = f'photo.{suffix}'
    (work / name).write_bytes(data)
    (work / f'corrupt.{suffix}').write_bytes(data[:100])

    async def execute():
        gateway = ToolGateway(business, run)
        try:
            result = await gateway.call('import', 'execute_command', {'type': 'artifact.publish',
                'payload': {'path': name, 'name': name, 'expectedKind': 'image'}})
            assert result.error is None, result
            asset = business.assets.get(run.project_id, result.value['changed'][0]['id'])
            assert asset.metadata.mimeType == f'image/{suffix}'
            with business.assets.open_media(run.project_id, asset.id)[0] as original:
                assert original.read() == data
            preview = await gateway.call('preview', 'query', {'type': 'asset.preview', 'objectId': str(asset.id)})
            assert preview.error is None, preview
            assert_portrait(Path(preview.value['preview']['path']).read_bytes())
            corrupt = await gateway.call('corrupt', 'execute_command', {'type': 'artifact.publish',
                'payload': {'path': f'corrupt.{suffix}', 'name': f'corrupt.{suffix}', 'expectedKind': 'image'}})
            assert corrupt.error is not None
            assert len(business.projects.snapshot(run.project_id).assets) == 1
        finally:
            await gateway.close()

    asyncio.run(execute())
