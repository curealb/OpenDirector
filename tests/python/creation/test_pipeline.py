"""Tests for Pipeline DAG compilation, caching, concurrent execution, and control lifecycle."""

import asyncio
from uuid import UUID, uuid4, uuid5

import pytest

from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.application.creation.creation_pipeline import PipelineExecutor
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.pipeline import (
    FromNodePipelineScope,
    GroupPipelineScope,
    SelectionPipelineScope,
    compile_pipeline,
)
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.model_configs import ModelConfigs
from test_creation_canvas_service import media, project, send, ver


pytestmark = [pytest.mark.cpu, pytest.mark.ready]


@pytest.fixture
def anyio_backend():
    return 'asyncio'


class StubProvider:
    def __init__(self, *, barrier_prompts=None, fail_prompts=None, gate=None):
        self.calls = []
        self.barrier_prompts = set(barrier_prompts or ())
        self.arrived = set()
        self.barrier_ready = asyncio.Event()
        self.fail_prompts = set(fail_prompts or ())
        self.gate = gate

    def validate(self, kind, config):
        pass

    async def generate(self, config, task, submitted):
        prompt = task.inputSnapshot.spec.prompt if hasattr(task, 'inputSnapshot') else task['prompt']
        self.calls.append(prompt)
        if prompt in self.barrier_prompts:
            self.arrived.add(prompt)
            if self.barrier_prompts <= self.arrived:
                self.barrier_ready.set()
            await asyncio.wait_for(self.barrier_ready.wait(), timeout=5)
        if self.gate is not None:
            await self.gate.wait()
        if prompt in self.fail_prompts:
            raise RuntimeError(f'forced failure for {prompt}')
        return 'md', f'output:{prompt}:{len(self.calls)}'.encode()


def _make_runtime(project_fixture, provider):
    store, _, _ = project_fixture
    configs = ModelConfigs(store.local.repository)
    config = configs.save(
        'agent', 'http://127.0.0.1:12345/v1', 'test-agent', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none',
    )
    generation = CreationGeneration(store, configs, provider)
    pipelines = PipelineExecutor(store, generation, configs)
    generation.pipelines = pipelines
    return generation, pipelines, config


def _make_text_node(project_fixture, config, prompt, *, parent_id=None, title=None):
    store, pid, session = project_fixture
    item, spec = media(project_fixture, 'text', title=title or prompt, purpose='generation')
    if parent_id is not None:
        assert send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', item)],
                    itemId=item.id, parentId=parent_id).status == 'applied'
    updated_spec = spec.model_copy(update={'prompt': prompt, 'modelConfigId': UUID(config['id'])})
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)],
                spec=updated_spec).status == 'applied'
    snapshot = store.snapshot(pid)
    return (
        next(c for c in snapshot.canvasItems if c.id == item.id),
        next(s for s in snapshot.generationSpecs if s.id == spec.id),
    )


def _link(project_fixture, source_item, target_item, target_spec, order=0):
    store, pid, session = project_fixture
    snapshot = store.snapshot(pid)
    fresh_spec = next(s for s in snapshot.generationSpecs if s.id == target_spec.id)
    fresh_source = next(c for c in snapshot.canvasItems if c.id == source_item.id)
    fresh_target = next(c for c in snapshot.canvasItems if c.id == target_item.id)
    ref = {
        'id': str(uuid4()),
        'projectId': str(pid),
        'targetSpecId': str(fresh_spec.id),
        'role': 'reference',
        'order': order,
        'binding': 'follow_current',
        'source': {'objectType': 'canvas_item', 'id': str(fresh_source.id)},
    }
    receipt = send(
        store, pid, 'reference.add', session=session,
        versions=[ver('generation_spec', fresh_spec), ver('canvas_item', fresh_target)],
        reference=ref,
    )
    assert receipt.status == 'applied', receipt


async def _wait_pipeline(pipelines, project_id, execution_id, *, targets=('succeeded', 'failed', 'paused', 'cancelled')):
    for _ in range(200):
        status = await pipelines.status(project_id, execution_id)
        if status['status'] in targets:
            return status
        await asyncio.sleep(0.02)
    raise AssertionError(f'Pipeline {execution_id} did not reach {targets}: {status}')


@pytest.mark.anyio
async def test_pipeline_compile_cycle_rejected_before_execution(project):
    store, pid, session = project
    provider = StubProvider()
    generation, pipelines, config = _make_runtime(project, provider)
    group_id = uuid4()
    assert send(store, pid, 'canvas.show', session=session, item={
        'id': str(group_id), 'projectId': str(pid), 'kind': 'group', 'title': 'Cyclic',
    }).status == 'applied'
    node_a, spec_a = _make_text_node(project, config, 'step-a', parent_id=group_id)
    node_b, spec_b = _make_text_node(project, config, 'step-b', parent_id=group_id)
    _link(project, node_a, node_b, spec_b)
    _link(project, node_b, node_a, spec_a)

    plan = await pipelines.plan(pid, GroupPipelineScope(kind='group', groupId=group_id))
    assert plan['issues']
    assert plan['issues'][0]['code'] == 'pipeline_cycle'

    start_cmd = parse_command({
        'type': 'pipeline.start',
        'projectId': str(pid),
        'commandId': str(uuid4()),
        'payload': {'scope': {'kind': 'group', 'groupId': str(group_id)}},
    })
    with pytest.raises(ProjectError) as exc:
        await generation.execute(start_cmd, session=session)
    assert exc.value.code == 'pipeline_cycle'
    assert store.snapshot(pid).jobs == ()


@pytest.mark.anyio
async def test_pipeline_concurrent_branches_and_default_cache_reuse(project):
    store, pid, session = project
    provider = StubProvider(barrier_prompts={'branch-left', 'branch-right'})
    generation, pipelines, config = _make_runtime(project, provider)
    await generation.start()
    await pipelines.start()
    try:
        group_id = uuid4()
        assert send(store, pid, 'canvas.show', session=session, item={
            'id': str(group_id), 'projectId': str(pid), 'kind': 'group', 'title': 'Diamond',
        }).status == 'applied'
        left, _ = _make_text_node(project, config, 'branch-left', parent_id=group_id)
        right, _ = _make_text_node(project, config, 'branch-right', parent_id=group_id)
        merge, spec_merge = _make_text_node(project, config, 'merge-v1', parent_id=group_id)
        _link(project, left, merge, spec_merge, order=0)
        _link(project, right, merge, spec_merge, order=1)

        cmd1 = parse_command({
            'type': 'pipeline.start',
            'projectId': str(pid),
            'commandId': str(uuid4()),
            'payload': {'scope': {'kind': 'group', 'groupId': str(group_id)}},
        })
        receipt1 = await generation.execute(cmd1, session=session)
        assert receipt1.pipelineExecutionId == cmd1.commandId
        done1 = await _wait_pipeline(pipelines, pid, cmd1.commandId)
        assert done1['status'] == 'succeeded'
        # Both branches hit the concurrency barrier simultaneously.
        assert provider.barrier_ready.is_set()
        assert provider.calls.count('branch-left') == 1
        assert provider.calls.count('branch-right') == 1
        assert provider.calls.count('merge-v1') == 1

        # Edit only the merge node prompt; left and right are untouched.
        fresh_merge_spec = next(s for s in store.snapshot(pid).generationSpecs if s.id == spec_merge.id)
        assert send(store, pid, 'generationSpec.update', session=session,
                    versions=[ver('generation_spec', fresh_merge_spec)],
                    spec=fresh_merge_spec.model_copy(update={'prompt': 'merge-v2'})).status == 'applied'

        plan2 = await pipelines.plan(pid, GroupPipelineScope(kind='group', groupId=group_id))
        assert plan2['plannedNewJobs'] == 1
        cached_ids = {step['itemId'] for step in plan2['steps'] if step['cached']}
        assert cached_ids == {str(left.id), str(right.id)}

        cmd2 = parse_command({
            'type': 'pipeline.start',
            'projectId': str(pid),
            'commandId': str(uuid4()),
            'payload': {'scope': {'kind': 'group', 'groupId': str(group_id)}, 'cachePolicy': 'reuse'},
        })
        await generation.execute(cmd2, session=session)
        done2 = await _wait_pipeline(pipelines, pid, cmd2.commandId)
        assert done2['status'] == 'succeeded'
        statuses2 = {step['itemId']: step['status'] for step in done2['steps']}
        assert statuses2[str(left.id)] == 'cached'
        assert statuses2[str(right.id)] == 'cached'
        assert statuses2[str(merge.id)] == 'succeeded'
        # Left and right were NOT re-run.
        assert provider.calls.count('branch-left') == 1
        assert provider.calls.count('branch-right') == 1
        assert provider.calls.count('merge-v2') == 1

        # Force all re-runs everything.
        provider.arrived.clear()
        provider.barrier_ready.clear()
        cmd3 = parse_command({
            'type': 'pipeline.start',
            'projectId': str(pid),
            'commandId': str(uuid4()),
            'payload': {'scope': {'kind': 'group', 'groupId': str(group_id)}, 'cachePolicy': 'force_all'},
        })
        await generation.execute(cmd3, session=session)
        done3 = await _wait_pipeline(pipelines, pid, cmd3.commandId)
        assert done3['status'] == 'succeeded'
        assert provider.calls.count('branch-left') == 2
        assert provider.calls.count('branch-right') == 2
        assert provider.calls.count('merge-v2') == 2
    finally:
        await pipelines.close()
        await generation.close()


@pytest.mark.anyio
async def test_pipeline_partial_failure_skips_downstream_and_retry_reuses_succeeded(project):
    store, pid, session = project
    provider = StubProvider(fail_prompts={'step-a'})
    generation, pipelines, config = _make_runtime(project, provider)
    await generation.start()
    await pipelines.start()
    try:
        node_a, _ = _make_text_node(project, config, 'step-a')
        node_b, spec_b = _make_text_node(project, config, 'step-b')
        node_c, _ = _make_text_node(project, config, 'step-c')
        _link(project, node_a, node_b, spec_b)

        scope = {'kind': 'selection', 'itemIds': [str(node_a.id), str(node_b.id), str(node_c.id)]}
        start_cmd = parse_command({
            'type': 'pipeline.start',
            'projectId': str(pid),
            'commandId': str(uuid4()),
            'payload': {'scope': scope},
        })
        await generation.execute(start_cmd, session=session)
        failed = await _wait_pipeline(pipelines, pid, start_cmd.commandId)
        assert failed['status'] == 'failed'
        statuses = {step['itemId']: step['status'] for step in failed['steps']}
        assert statuses == {str(node_a.id): 'failed', str(node_b.id): 'skipped', str(node_c.id): 'succeeded'}

        # Clear failure and retry: step-c must be reused, only step-a and step-b execute.
        provider.fail_prompts.clear()
        retry_cmd = parse_command({
            'type': 'pipeline.retry',
            'projectId': str(pid),
            'commandId': str(uuid4()),
            'payload': {'executionId': str(start_cmd.commandId)},
        })
        await generation.execute(retry_cmd, session=session)
        recovered = await _wait_pipeline(pipelines, pid, start_cmd.commandId)
        assert recovered['status'] == 'succeeded'
        assert provider.calls.count('step-c') == 1
        assert provider.calls.count('step-a') == 2
        assert provider.calls.count('step-b') == 1
    finally:
        await pipelines.close()
        await generation.close()


@pytest.mark.anyio
async def test_pipeline_pause_resume_and_idempotent_replay(project):
    store, pid, session = project
    gate = asyncio.Event()
    provider = StubProvider(gate=gate)
    generation, pipelines, config = _make_runtime(project, provider)
    await generation.start()
    await pipelines.start()
    try:
        node_a, _ = _make_text_node(project, config, 'first-step')
        node_b, spec_b = _make_text_node(project, config, 'second-step')
        _link(project, node_a, node_b, spec_b)

        scope = {'kind': 'from_node', 'itemId': str(node_a.id)}
        cmd_id = uuid4()
        start_cmd = parse_command({
            'type': 'pipeline.start',
            'projectId': str(pid),
            'commandId': str(cmd_id),
            'payload': {'scope': scope},
        })
        receipt1 = await generation.execute(start_cmd, session=session)
        # Idempotent replay with same commandId and payload returns same execution.
        receipt2 = await generation.execute(start_cmd, session=session)
        assert receipt1.pipelineExecutionId == receipt2.pipelineExecutionId

        # Conflicting payload with same commandId is rejected.
        conflict_cmd = parse_command({
            'type': 'pipeline.start',
            'projectId': str(pid),
            'commandId': str(cmd_id),
            'payload': {'scope': scope, 'cachePolicy': 'force_all'},
        })
        with pytest.raises(ProjectError) as exc:
            await generation.execute(conflict_cmd, session=session)
        assert exc.value.code == 'command_conflict'

        # Request pause while step A is in-flight; release gate so step A finishes and pipeline pauses before B.
        pause_cmd = parse_command({
            'type': 'pipeline.pause',
            'projectId': str(pid),
            'commandId': str(uuid4()),
            'payload': {'executionId': str(cmd_id)},
        })
        await generation.execute(pause_cmd, session=session)
        gate.set()
        paused = await _wait_pipeline(pipelines, pid, cmd_id, targets=('paused',))
        assert paused['status'] == 'paused'
        assert provider.calls == ['first-step']

        resume_cmd = parse_command({
            'type': 'pipeline.resume',
            'projectId': str(pid),
            'commandId': str(uuid4()),
            'payload': {'executionId': str(cmd_id)},
        })
        await generation.execute(resume_cmd, session=session)
        done = await _wait_pipeline(pipelines, pid, cmd_id, targets=('succeeded',))
        assert done['status'] == 'succeeded'
        assert provider.calls == ['first-step', 'second-step']
    finally:
        await pipelines.close()
        await generation.close()


@pytest.mark.anyio
async def test_pipeline_cancel_marks_pending_steps_cancelled(project):
    store, pid, session = project
    gate = asyncio.Event()
    provider = StubProvider(gate=gate)
    generation, pipelines, config = _make_runtime(project, provider)
    await generation.start()
    await pipelines.start()
    try:
        node_a, _ = _make_text_node(project, config, 'cancel-a')
        node_b, spec_b = _make_text_node(project, config, 'cancel-b')
        _link(project, node_a, node_b, spec_b)

        cmd_id = uuid4()
        start_cmd = parse_command({
            'type': 'pipeline.start',
            'projectId': str(pid),
            'commandId': str(cmd_id),
            'payload': {'scope': {'kind': 'from_node', 'itemId': str(node_a.id)}},
        })
        await generation.execute(start_cmd, session=session)
        cancel_cmd = parse_command({
            'type': 'pipeline.cancel',
            'projectId': str(pid),
            'commandId': str(uuid4()),
            'payload': {'executionId': str(cmd_id)},
        })
        await generation.execute(cancel_cmd, session=session)
        gate.set()
        cancelled = await _wait_pipeline(pipelines, pid, cmd_id, targets=('cancelled',))
        assert cancelled['status'] == 'cancelled'
        statuses = {step['itemId']: step['status'] for step in cancelled['steps']}
        assert statuses[str(node_b.id)] == 'cancelled'
        assert 'cancel-b' not in provider.calls
    finally:
        await pipelines.close()
        await generation.close()


@pytest.mark.anyio
@pytest.mark.requires_ffmpeg
@pytest.mark.parametrize('hybrid', [False, True])
async def test_pipeline_assembles_and_reuses_other_video_segments(project, tmp_path, hybrid):
    from pathlib import Path
    import subprocess

    from opendirector.application.creation.creation_canvas import asset_ref, current_asset

    store, pid, session = project
    raw = tmp_path / 'generation-fixture.mp4'
    soundtrack = tmp_path / 'original.m4a'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=32x32:r=24',
                    '-frames:v', '120', '-pix_fmt', 'yuv420p', str(raw)], check=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=523:sample_rate=48000',
                    '-t', '2', '-c:a', 'aac', str(soundtrack)], check=True)

    revise_started = asyncio.Event()
    finish_revision = asyncio.Event()

    class VideoProvider(StubProvider):
        async def generate(self, config, task, submitted):
            self.calls.append(task['prompt'])
            if task['prompt'] == 'S1 held for recipe change':
                revise_started.set()
                await finish_revision.wait()
            return 'mp4', raw.read_bytes()

    provider = VideoProvider()
    generation, pipelines, _ = _make_runtime(project, provider)
    config = generation.configs.save('video', 'http://127.0.0.1:8000/v1', 'MiniMaxAI/MiniMax-H3', '',
                                     connection_type='self_hosted', protocol='vllm_omni', auth_mode='none')
    handle = uuid4()
    upload = generation.assets.uploads.begin(pid, handle, session, soundtrack.name, expected_kind='audio')
    upload.write(soundtrack.read_bytes())
    upload.finish()
    assert send(store, pid, 'asset.import', session=session, uploadHandle=handle,
                name=soundtrack.name, expectedKind='audio').status == 'applied'
    audio = store.snapshot(pid).assets[-1]

    group, timeline, document, output = uuid4(), uuid4(), uuid4(), uuid4()
    assert send(store, pid, 'canvas.show', session=session,
                item=dict(id=group, projectId=pid, kind='group', title='Two segments')).status == 'applied'
    segments = []
    for title in ('S1', 'S2'):
        item, spec = media(project, 'video', title=title, purpose='generation')
        assert send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', item)],
                    itemId=item.id, parentId=group).status == 'applied'
        configured = spec.model_copy(update={'prompt': title, 'modelConfigId': UUID(config['id'])})
        assert send(store, pid, 'generationSpec.update', session=session,
                    versions=[ver('generation_spec', spec)], spec=configured).status == 'applied'
        segments.append((item.id, spec.id))
    assert send(store, pid, 'creation.batch', session=session, operations=[
        dict(type='editor.create', payload=dict(document=dict(id=document, projectId=pid, kind='timeline',
            data=dict(fps=24, width=32, height=32, tracks=[
                dict(id='visual', kind='visual', title='Visual'),
                dict(id='audio', kind='audio', title='Audio', clips=[
                    dict(id='soundtrack', resource=dict(asset=asset_ref(audio), title=audio.name, durationSeconds=2),
                         start=0, inPoint=0, outPoint=2),
                ]),
            ])))),
        dict(type='canvas.show', payload=dict(item=dict(id=timeline, projectId=pid, kind='timeline', title='Delivery', parentId=group,
            binding=dict(role='editor', objectRef=dict(id=document, kind='timeline'))), positionSpace='parent')),
    ]).status == 'applied'
    group_item = next(i for i in store.snapshot(pid).canvasItems if i.id == group)
    length = 12 if hybrid else 24
    assembly = dict(timelineItemId=timeline, outputItemId=output, clips=[
        dict(itemId=item, inFrame=0, outFrame=length) for item, _ in segments])
    if hybrid:
        master = tmp_path / 'source.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=64x64:r=24',
                        '-vf', "drawbox=color=lime:t=fill:enable='between(n,12,35)'",
                        '-frames:v', '48', '-pix_fmt', 'yuv420p', str(master)], check=True)
        handle = uuid4()
        upload = generation.assets.uploads.begin(pid, handle, session, master.name, expected_kind='video')
        upload.write(master.read_bytes())
        upload.finish()
        assert send(store, pid, 'asset.import', session=session, uploadHandle=handle,
                    name=master.name, expectedKind='video').status == 'applied'
        original = store.snapshot(pid).assets[-1]
        plan = dict(source=asset_ref(original), frameCount=48, fps=24, entries=[
            dict(kind='generated', itemId=segments[0][0], shot='opening', step=dict(kind='anchor'), sourceStart=0, sourceEnd=12),
            dict(kind='source', sourceStart=12, sourceEnd=36),
            dict(kind='generated', itemId=segments[1][0], shot='closing', step=dict(kind='anchor'), sourceStart=36, sourceEnd=48)])
        assert send(store, pid, 'group.saveRunPlan', session=session, versions=[ver('canvas_item', group_item)],
                    groupId=group, plan=plan, assembly=assembly).status == 'applied'
        draft = await pipelines.plan(pid, GroupPipelineScope(kind='group', groupId=group))
        assert any(issue['code'] == 'pipeline_assembly_invalid' for issue in draft['issues'])
        group_item = next(i for i in store.snapshot(pid).canvasItems if i.id == group)
        assert send(store, pid, 'group.publishRun', session=session, versions=[ver('canvas_item', group_item)],
                    groupId=group, plan=plan, assembly=assembly).status == 'applied'
    else:
        assert send(store, pid, 'group.configureAssembly', session=session, versions=[ver('canvas_item', group_item)],
                    groupId=group, assembly=assembly).status == 'applied'

    async def run():
        command = parse_command(dict(type='pipeline.start', projectId=pid, commandId=uuid4(),
                                     payload=dict(scope=dict(kind='group', groupId=group))))
        receipt = await generation.execute(command, session=session)
        assert receipt.pipelineExecutionId == command.commandId
        state = await _wait_pipeline(pipelines, pid, command.commandId)
        assert state['status'] == 'succeeded', state
        assert state['steps'][-1]['kind'] == 'assembly'
        return command.commandId, state

    await generation.start()
    await pipelines.start()
    try:
        baseline = store.snapshot(pid)
        first_id, first = await run()
        assert sorted(provider.calls) == ['S1', 'S2']
        reopened = PipelineExecutor(store, generation, generation.configs)
        assert await reopened.status(pid, first_id) == first
        for flag, has_receipt, expected_status in [
            ('pauseRequested', True, 'succeeded'),
            ('cancelRequested', True, 'cancelled'),
            ('cancelRequested', False, 'cancelled'),
        ]:
            reopened = PipelineExecutor(store, generation, generation.configs)
            disk = reopened._read(reopened._path(pid, first_id))
            execution_id = first_id
            assembly = disk['steps'][-1]
            if not has_receipt:
                execution_id = uuid4()
                disk['executionId'] = str(execution_id)
                assembly['command']['commandId'] = str(uuid5(execution_id, f"pipeline-assemble:{assembly['attempt']}"))
            disk['status'] = 'running'
            disk['pauseRequested'] = disk['cancelRequested'] = False
            disk[flag] = True
            assembly['status'] = 'running'
            render_attempts = []
            render = reopened.assembly.execute

            def record_render(*args, **kwargs):
                render_attempts.append(True)
                return render(*args, **kwargs)

            reopened.assembly.execute = record_render
            saved_before_recovery = store.snapshot(pid)
            await reopened._persist(disk)
            await reopened.start()
            try:
                restored = await _wait_pipeline(reopened, pid, execution_id)
                assert restored['status'] == expected_status
                assert restored['steps'][-1]['status'] == ('succeeded' if has_receipt else 'cancelled')
                assert render_attempts == []
                assert store.snapshot(pid) == saved_before_recovery
            finally:
                await reopened.close()
        spec = next(s for s in store.snapshot(pid).generationSpecs if s.id == segments[0][1])
        assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)],
                    spec=spec.model_copy(update={'prompt': 'S1 revised'})).status == 'applied'
        _, second = await run()
        assert provider.calls.count('S2') == 1 and provider.calls.count('S1 revised') == 1
        first_peer = next(step for step in first['steps'] if step['itemId'] == str(segments[1][0]))
        second_peer = next(step for step in second['steps'] if step['itemId'] == str(segments[1][0]))
        assert second_peer['status'] == 'cached' and second_peer['jobId'] == first_peer['jobId']
        snapshot = store.snapshot(pid)
        published = next(i for i in snapshot.canvasItems if i.id == output)
        result = current_asset(snapshot, published)
        stream, _ = generation.assets.open_media(pid, result.id)
        evidence = tmp_path / 'assembled.mp4'
        with stream:
            evidence.write_bytes(stream.read())
        probe = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                                         '-show_entries', 'stream=nb_frames', '-of', 'csv=p=0', str(evidence)])
        assert probe.strip() == b'48'
        def decoded_audio(path: Path):
            return subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(path), '-map', '0:a:0',
                                            '-f', 's16le', 'pipe:1'])
        assert decoded_audio(evidence) == decoded_audio(soundtrack)
        if hybrid:
            visual = next(doc for doc in snapshot.editorDocuments if doc.id == document).data.tracks[0]
            assert [clip.outPoint for clip in visual.clips] == [.5, 1, .5]
            middle = next(a for a in snapshot.assets if a.id == visual.clips[1].resource.asset.assetId)
            assert middle.provenance.sources == (asset_ref(original),)
            pixels = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', str(evidence), '-vf', 'scale=1:1',
                                              '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1'])
            assert [i for i, green in enumerate(pixels[1::3]) if green > 220] == list(range(12, 36))
            check_delivery_files(tmp_path, baseline, snapshot, group, soundtrack, evidence, raw)
            return
        spec = next(s for s in snapshot.generationSpecs if s.id == segments[0][1])
        assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)],
                    spec=spec.model_copy(update={'prompt': 'S1 held for recipe change'})).status == 'applied'
        command = parse_command(dict(type='pipeline.start', projectId=pid, commandId=uuid4(),
                                     payload=dict(scope=dict(kind='group', groupId=group))))
        await generation.execute(command, session=session)
        try:
            await asyncio.wait_for(revise_started.wait(), timeout=5)
            group_item = next(i for i in store.snapshot(pid).canvasItems if i.id == group)
            assert send(store, pid, 'group.configureAssembly', session=session, versions=[ver('canvas_item', group_item)],
                        groupId=group, assembly=dict(timelineItemId=timeline, outputItemId=output, clips=[
                            dict(itemId=item, inFrame=1, outFrame=25) for item, _ in segments
                        ])).status == 'applied'
        finally:
            finish_revision.set()
        rejected = await _wait_pipeline(pipelines, pid, command.commandId)
        assert rejected['status'] == 'failed'
        assert rejected['steps'][-1]['issue']['code'] == 'pipeline_assembly_changed'
        assert next(i for i in store.snapshot(pid).canvasItems if i.id == output) == published
    finally:
        await pipelines.close()
        await generation.close()


@pytest.mark.anyio
async def test_cancelled_pipeline_does_not_submit_saved_generation_without_receipt(project):
    from unittest.mock import patch

    store, pid, session = project
    provider = StubProvider()
    generation, pipelines, config = _make_runtime(project, provider)
    node, _ = _make_text_node(project, config, 'cancel before admission')
    start = parse_command({
        'type': 'pipeline.start', 'projectId': str(pid), 'commandId': str(uuid4()),
        'payload': {'scope': {'kind': 'selection', 'itemIds': [str(node.id)]}},
    })
    record = pipelines._accept_start(pid, start.payload, start.commandId, session, 'start')
    record['status'] = 'running'
    with patch.object(generation, 'execute', side_effect=asyncio.CancelledError), pytest.raises(asyncio.CancelledError):
        await pipelines._execute_step(record, record['steps'][0], asyncio.Semaphore(1))
    saved = pipelines._mutate_control(pid, start.commandId, session, uuid4(), 'cancel', 'cancel')
    step, = saved['steps']
    assert step['jobId'] is None and store.replay(parse_command(step['command'])) is None
    reopened = PipelineExecutor(store, generation, generation.configs)
    try:
        await generation.start()
        await reopened.start()
        restored = await _wait_pipeline(reopened, pid, start.commandId)
        assert restored['status'] == 'cancelled'
        assert not store.snapshot(pid).jobs and not provider.calls
        assert restored['steps'][0]['status'] == 'cancelled'
    finally:
        await reopened.close()
        await generation.close()


def check_delivery_files(tmp_path, baseline, snapshot, group, soundtrack, evidence, raw):
    import json
    import runpy
    import subprocess
    import sys

    from opendirector.installation import builtin_skills

    script = builtin_skills() / 'character-replacement/scripts/verify_delivery.py'
    before, after, inspection = [tmp_path / name for name in ('published.json', 'delivered.json', 'inspection.json')]
    before.write_text(baseline.model_dump_json(), encoding='utf-8')
    after.write_text(json.dumps({**snapshot.model_dump(mode='json'), 'turnReferences': []}), encoding='utf-8')
    shots = dict(shots=[dict(source=[0, 12], selectedTracks=['a']), dict(source=[12, 36], selectedTracks=[]),
                        dict(source=[36, 48], selectedTracks=['a'])])
    inspection.write_text(json.dumps(shots), encoding='utf-8')
    result = subprocess.run([sys.executable, script, before, after, '--group-id', str(group), '--output', evidence,
                             '--soundtrack', soundtrack, '--inspection', inspection], check=True,
                            capture_output=True, text=True)
    receipt = json.loads(result.stdout)
    assert receipt['frames'] == 48 and receipt['cuts'] == [12, 36] and receipt['fps'] == 24
    verify = runpy.run_path(str(script))['verify']
    with pytest.raises(ValueError, match='soundtrack'):
        verify(baseline, snapshot, group, evidence, raw, shots)
    with pytest.raises(ValueError, match='output'):
        verify(baseline, snapshot, group, raw, soundtrack, shots)
    shots['shots'][0]['source'][1] = shots['shots'][1]['source'][0] = 13
    with pytest.raises(ValueError, match='13'):
        verify(baseline, snapshot, group, evidence, soundtrack, shots)
    edited = snapshot.model_dump(mode='json')
    timeline = next(doc for doc in edited['editorDocuments'] if doc['kind'] == 'timeline')
    first = timeline['data']['tracks'][0]['clips'][0]
    first['outPoint'] = .25
    with pytest.raises(ValueError, match='clip 1'):
        verify(baseline, type(snapshot).model_validate(edited), group, evidence, soundtrack)
    first['outPoint'] = .5
    timeline['revision'] += 1
    with pytest.raises(ValueError, match='clip 1'):
        verify(baseline, type(snapshot).model_validate(edited), group, evidence, soundtrack)
    with pytest.raises(ValueError, match='published'):
        verify(baseline, snapshot, uuid4(), evidence, soundtrack)
