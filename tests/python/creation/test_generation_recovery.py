import asyncio
import base64
import hashlib
import io
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tracemalloc
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.execution_scheduler import ExecutionScheduler
from opendirector.integrations.downloads import DownloadPool, download_client, download_target
from opendirector.integrations.generation_errors import provider_failure
from opendirector.integrations.volcengine import bounded
from opendirector.ports.execution import live_snapshot, provider_slot
from uuid import UUID, uuid4, uuid5

import httpx
from PIL import Image
import pytest
from fastapi.testclient import TestClient

from opendirector.application.creation.creation_generation import CreationGeneration
from generation_helpers import new_project, prepared as prepare_command, settled, tasks
from opendirector.infrastructure.generation_results import GenerationResults
from opendirector.infrastructure.local_projects import LocalProjects, write_json
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.volcengine import VolcengineGeneration
from opendirector.integrations.generation_errors import transport_failure
from opendirector.integrations.providers import GeneratedArtifact, GenerationProviders
from opendirector_api.main import create_app


pytestmark = pytest.mark.cpu


def png():
    stream = io.BytesIO()
    Image.new('RGB', (16, 12)).save(stream, 'PNG')
    return stream.getvalue()


def make_context_case(tmp_path):
    store, pid, session = new_project(tmp_path, '恢复核对')
    return store, session, {'id': str(pid)}, ModelConfigs(tmp_path)


@pytest.fixture
def context(tmp_path):
    return make_context_case(tmp_path)


@pytest.fixture
def video(tmp_path):
    if not shutil.which('ffmpeg'):
        pytest.skip('media fixture requires ffmpeg')
    path = tmp_path / 'fixture.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=32x24:d=0.2',
                    '-pix_fmt', 'yuv420p', str(path)], check=True)
    return path.read_bytes()


def prepared(generation, project, session, config, kind='image'):
    return prepare_command(generation, (generation.projects, project['id'], session), config, kind=kind, prompt='制作测试素材')


def test_unknown_submission_is_never_reposted_on_restart_or_manual_recovery(tmp_path_factory):
    for kind in ['image', 'video', 'audio', 'text']:
        tmp_path = tmp_path_factory.mktemp('case')
        context = make_context_case(tmp_path)
        check_unknown_submission_is_never_reposted_on_restart_or_manual_recovery(context, kind)


def check_unknown_submission_is_never_reposted_on_restart_or_manual_recovery(context, kind):
    store, session, project, configs = context
    config = configs.save('agent' if kind == 'text' else kind, 'https://ark.test', 'seed-tts-2.0' if kind == 'audio' else kind, 'private')
    requests = []
    def handle(request):
        requests.append(request)
        raise httpx.ReadTimeout('connection lost after submission', request=request)
    provider = VolcengineGeneration(store, httpx.MockTransport(handle), retry_delays=(0, 0))
    async def run():
        first = CreationGeneration(store, configs, provider)
        task, pinned, private = prepared(first, project, session, config, kind)
        first._launch(task, pinned, private)
        await settled(first)
        task_id = task['id']
        assert tasks(first, project['id'])[0]['recovery'] == 'review'
        await first.close()
        restarted = CreationGeneration(store, configs, provider)
        await restarted.start()
        for _ in range(2):
            await restarted.recover(project['id'], task_id)
            receipt = tasks(restarted, project['id'])[0]
            assert receipt['id'] == task_id and receipt['recovery'] == 'review'
            assert receipt['status'] == 'interrupted' and not receipt['resumeAllowed']
        assert len(requests) == 1 and requests[0].method == 'POST'
        assert store.snapshot(project['id']).assets == ()
        await restarted.close()
    asyncio.run(run())


def test_known_video_requeries_same_id_after_exhausted_poll_retries(context, video):
    store, session, project, configs = context
    config = configs.save('video', 'https://ark.test', 'video', 'private')
    calls, healthy = [], False
    def handle(request):
        calls.append(request)
        if request.method == 'POST': return httpx.Response(200, json={'id': 'known-task'})
        if request.url.host == 'cdn.test': return httpx.Response(200, content=video)
        if not healthy: return httpx.Response(503, json={'error': {'code': 'InternalError'}})
        assert request.url.path.endswith('/known-task')
        return httpx.Response(200, json={'status': 'succeeded', 'content': {'video_url': 'https://cdn.test/result'}})
    provider = VolcengineGeneration(store, httpx.MockTransport(handle), poll_interval=0, retry_delays=(0, 0))
    async def run():
        nonlocal healthy
        generation = CreationGeneration(store, configs, provider)
        task, pinned, private = prepared(generation, project, session, config, 'video')
        generation._launch(task, pinned, private)
        await settled(generation)
        receipt = tasks(generation, project['id'])[0]
        assert receipt['externalTaskId'] == 'known-task' and receipt['recovery'] == 'remote'
        assert sum(call.method == 'POST' for call in calls) == 1
        assert sum(call.method == 'GET' for call in calls) == 3
        await generation.close()
        healthy = True
        restarted = CreationGeneration(store, configs, provider)
        await restarted.start()
        await asyncio.gather(*(restarted.recover(project['id'], task['id']) for _ in range(2)))
        await settled(restarted)
        snapshot = store.snapshot(project['id'])
        assert snapshot.jobs[0].status == 'succeeded' and snapshot.jobs[0].adopted
        assert len(snapshot.assets) == 1
        assert snapshot.assets[0].provenance.jobId == UUID(task['id'])
        assert sum(call.method == 'POST' for call in calls) == 1
        assert len(calls) == 6  # POST, 3 failed GETs, one query, one download.
        await restarted.close()
    asyncio.run(run())


def test_invalid_video_stream_recovers_original_job_without_resubmission(tmp_path_factory, video):
    for failure in ['empty', 'truncated', 'faststart', 'short', 'partial', 'image']:
        tmp_path = tmp_path_factory.mktemp('case')
        context = make_context_case(tmp_path)
        check_invalid_video_stream_recovers_original_job_without_resubmission(context, video, failure, tmp_path)


def check_invalid_video_stream_recovers_original_job_without_resubmission(context, video, failure, tmp_path):
    store, session, project, configs = context
    config = configs.save('video', 'https://ark.test', 'video', 'private')
    if failure == 'faststart':
        path = tmp_path / 'faststart.mp4'
        source = tmp_path / 'source.mp4'
        source.write_bytes(video)
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(source),
                        '-c', 'copy', '-movflags', '+faststart', str(path)], check=True)
        video = path.read_bytes()
    url = 'https://cdn.test/result?signature=private'
    calls = []

    def handle(request):
        if request.method == 'POST':
            calls.append('submit')
            return httpx.Response(200, json={'id': 'known-task'})
        if request.url.host != 'cdn.test':
            assert request.url.path.endswith('/known-task')
            calls.append('poll')
            return httpx.Response(200, json={'status': 'succeeded', 'content': {'video_url': url}})
        calls.append('download')
        if calls.count('download') == 1:
            if failure == 'short':
                return httpx.Response(200, content=video, headers={'Content-Length': str(len(video) + 1)})
            if failure == 'partial':
                return httpx.Response(206, content=video)
            if failure == 'faststart':
                assert video.index(b'moov') < video.index(b'mdat')
                return httpx.Response(200, content=video[:-64])
            return httpx.Response(200, content={'empty': b'', 'truncated': video[:len(video) // 2], 'image': png()}[failure])
        return httpx.Response(200, content=video)

    async def run():
        provider = VolcengineGeneration(store, httpx.MockTransport(handle), poll_interval=0)
        generation = CreationGeneration(store, configs, provider)
        task, pinned, private = prepared(generation, project, session, config, 'video')
        generation._launch(task, pinned, private)
        await settled(generation)
        await generation.close()
        cache = GenerationResults(pinned, task['id'])
        assert cache.metadata() == {'suffix': 'mp4', 'url': url}
        assert cache.data(load=False) is None and not list(cache.directory.glob('*.staging-*'))
        snapshot = store.snapshot(project['id'])
        job, = snapshot.jobs
        assert job.recovery == 'remote' and job.resumeAllowed and job.errorDetails.stage == 'download'
        assert not snapshot.assets and not snapshot.results and url not in job.model_dump_json()
        restarted = CreationGeneration(store, configs, provider)
        await restarted.start()
        await settled(restarted)
        await restarted.close()
        snapshot = store.snapshot(project['id'])
        recovered, = snapshot.jobs
        assert recovered.id == job.id and recovered.externalTaskId == 'known-task'
        assert recovered.status == 'succeeded' and recovered.adopted
        assert len(snapshot.results) == len(snapshot.assets) == 1
        assert snapshot.assets[0].fingerprint == 'sha256:' + hashlib.sha256(video).hexdigest()
        assert calls == ['submit', 'poll', 'download', 'poll', 'download']

    asyncio.run(run())


def test_compressed_video_stream_uses_decoded_size_for_asset_limit(tmp_path, video):
    import gzip
    cache = GenerationResults(tmp_path, str(uuid4()))
    response = httpx.Response(200, content=gzip.compress(video), headers={'Content-Encoding': 'gzip'})

    async def sink(chunks, limit):
        await cache.stream('mp4', chunks, limit)

    with download_target(None, sink):
        asyncio.run(bounded(response, stage='download'))
    assert cache.data() == ('mp4', video)


def test_invalid_sibling_stream_preserves_existing_frame(tmp_path):
    cache = GenerationResults(tmp_path, str(uuid4()))
    sibling = dict(role='last_frame', suffix='jpg')
    cache.save_artifacts([{**sibling, 'data': b'original'}])

    async def broken():
        yield b'not an image'

    with pytest.raises(ProjectError):
        asyncio.run(cache.stream('jpg', broken(), artifact=sibling))
    assert cache.artifact_file(sibling).read_bytes() == b'original'
    assert not list(cache.directory.glob('*.staging-*'))


def test_a_download_retry_resumes_recorded_sibling_artifacts(context):
    store, session, project, configs = context
    config = configs.save('audio', 'https://ark.test', 'seed-tts-2.0', 'private')
    mp3 = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                          'sine=frequency=440:sample_rate=44100', '-t', '0.2',
                          '-threads', '1', '-f', 'mp3', 'pipe:1'],
                         capture_output=True, check=True).stdout

    class Interrupted:
        def __init__(self):
            self.calls = []

        def validate(self, kind, config):
            pass

        async def generate_all(self, config, task, submitted, *, result_ready=None, recovery_cache=None):
            self.calls.append('generate_all')
            await result_ready('mp3', 'https://cdn.test/primary.mp3')
            await asyncio.to_thread(recovery_cache.save_artifact_locators, [
                {'role': 'subtitle', 'variant': 'target_srt', 'suffix': 'srt',
                 'url': 'https://cdn.test/line.srt'}])
            raise transport_failure('download')

        async def resume_result(self, config, suffix, url):
            self.calls.append('resume_result')
            return suffix, mp3

        async def resume_artifacts(self, config, task, records, *, primary=None):
            self.calls.append('resume_artifacts')
            return tuple(GeneratedArtifact(
                record['suffix'], b'1\n00:00:00,000 --> 00:00:01,000\nHi\n',
                role=record['role'], variant=record.get('variant'), track=record.get('track'))
                for record in records)

    interrupted = Interrupted()

    async def run():
        generation = CreationGeneration(store, configs, interrupted)
        task, pinned, private = prepared(generation, project, session, config, kind='audio')
        generation._launch(task, pinned, private)
        await settled(generation)
        receipt = tasks(generation, project['id'])[0]
        assert receipt['status'] == 'interrupted' and receipt['recovery'] == 'download'
        assert store.snapshot(project['id']).assets == ()
        await generation.close()

        healthy = Interrupted()
        restarted = CreationGeneration(store, configs, healthy)
        await restarted.start()
        await restarted.recover(project['id'], task['id'])
        await settled(restarted)
        snapshot = store.snapshot(project['id'])
        assert snapshot.jobs[0].status == 'succeeded', snapshot.jobs[0].errorDetails
        assert sorted(result.role for result in snapshot.results) == ['primary', 'subtitle']
        assert sorted(asset.kind for asset in snapshot.assets) == ['audio', 'text']
        assert healthy.calls == ['resume_result', 'resume_artifacts']
        await restarted.close()

    asyncio.run(run())


def test_image_download_recovers_from_private_locator_without_resubmitting(tmp_path_factory):
    for configuration_change in ['changed', 'deleted']:
        tmp_path = tmp_path_factory.mktemp('case')
        context = make_context_case(tmp_path)
        check_image_download_recovers_from_private_locator_without_resubmitting(context, configuration_change)


def check_image_download_recovers_from_private_locator_without_resubmitting(context, configuration_change):
    store, session, project, configs = context
    config = configs.save('image', 'https://ark.test', 'image', 'private')
    calls, healthy = [], False
    locator = 'https://cdn.test/result?signature=private-download-token'
    def handle(request):
        calls.append(request)
        if request.method == 'POST': return httpx.Response(200, json={'data': [{'url': locator}]})
        assert 'authorization' not in request.headers
        if not healthy: raise httpx.ReadTimeout('download failed', request=request)
        return httpx.Response(200, content=png())
    provider = VolcengineGeneration(store, httpx.MockTransport(handle), retry_delays=(0, 0))
    async def run():
        nonlocal healthy
        generation = CreationGeneration(store, configs, provider)
        task, pinned, private = prepared(generation, project, session, config)
        generation._launch(task, pinned, private)
        await settled(generation)
        snapshot = store.snapshot(project['id'])
        assert snapshot.jobs[0].recovery == 'download'
        assert snapshot.jobs[0].phase == 'submit' and snapshot.jobs[0].errorDetails.stage == 'download'
        assert 'private-download-token' not in snapshot.model_dump_json()
        cache = GenerationResults(pinned, task['id'])
        if os.name == 'posix': assert (cache.directory / 'result.json').stat().st_mode & 0o777 == 0o600
        await generation.close()
        # Local download recovery does not depend on the selected model remaining configured.
        if configuration_change == 'changed':
            configs.save('image', 'https://changed.test', 'different-image', 'changed', config['id'])
        else:
            configs.delete(config['id'])
        healthy = True
        restarted = CreationGeneration(store, configs, provider)
        await restarted.start()
        await settled(restarted)
        snapshot = store.snapshot(project['id'])
        assert len(snapshot.assets) == 1 and snapshot.jobs[0].status == 'succeeded'
        assert sum(call.method == 'POST' for call in calls) == 1 and len(calls) == 5
        assert not cache.directory.exists()
        await restarted.close()
    asyncio.run(run())


def test_self_hosted_download_recovery_keeps_origin_without_credentials_or_redirects(tmp_path_factory):
    for redirect in [False, True]:
        for configuration_change in ['changed', 'deleted']:
            tmp_path = tmp_path_factory.mktemp('case')
            context = make_context_case(tmp_path)
            check_self_hosted_download_recovery_keeps_origin_without_credentials_or_redirects(context, configuration_change, redirect)


def check_self_hosted_download_recovery_keeps_origin_without_credentials_or_redirects(context, configuration_change, redirect):
    store, session, project, configs = context
    config = configs.save('image', 'http://127.0.0.1:9000/v1', 'custom-image', 'original-key',
                          connection_type='self_hosted', protocol='openai')
    calls, healthy = [], False
    def handle(request):
        calls.append(request)
        if request.method == 'POST':
            return httpx.Response(200, json={'data': [{'url': 'http://127.0.0.1:9000/content'}]})
        if not healthy: raise httpx.ReadTimeout('download outage', request=request)
        if redirect and request.url.path.endswith('/content'):
            return httpx.Response(302, headers={'Location': '/result.png'})
        return httpx.Response(200, content=png())
    provider = GenerationProviders(store, httpx.MockTransport(handle), poll_interval=0, retry_delays=(0, 0))
    async def run():
        nonlocal healthy
        first = CreationGeneration(store, configs, provider)
        try:
            first._launch(*prepared(first, project, session, config))
            await settled(first)
            assert store.snapshot(project['id']).jobs[0].recovery == 'download'
        finally:
            await first.close()
        if configuration_change == 'deleted':
            configs.delete(config['id'])
        else:
            configs.save('image', 'http://127.0.0.1:9001/v1', 'replacement', 'replacement-key', config['id'],
                         connection_type='self_hosted', protocol='openai')
        healthy = True
        before = len(calls)
        restarted = CreationGeneration(store, configs, provider)
        try:
            await restarted.start()
            await settled(restarted)
            snapshot = store.snapshot(project['id'])
            assert snapshot.jobs[0].status == ('failed' if redirect else 'succeeded')
            assert len(snapshot.assets) == (0 if redirect else 1)
            assert len(calls) == before + 1
            assert str(calls[-1].url) == 'http://127.0.0.1:9000/content'
            assert 'authorization' not in calls[-1].headers
            assert sum(call.method == 'POST' for call in calls) == 1
        finally:
            await restarted.close()
    asyncio.run(run())


def test_saved_results_recover_locally_without_duplicate_assets_or_adoption(tmp_path_factory):
    for failure in ['before_publish', 'after_publish', 'receipt']:
        tmp_path = tmp_path_factory.mktemp('case')
        context = make_context_case(tmp_path)
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_saved_results_recover_locally_without_duplicate_assets_or_adoption(context, monkeypatch, failure)


def check_saved_results_recover_locally_without_duplicate_assets_or_adoption(context, monkeypatch, failure):
    store, session, project, configs = context
    config = configs.save('image', 'https://unused.test', 'image', 'private')
    class Provider:
        calls = 0
        def validate(self, kind, config): pass
        async def generate(self, config, task, submitted):
            self.calls += 1
            return 'png', png()
    provider = Provider()
    async def run():
        generation = CreationGeneration(store, configs, provider)
        task, pinned, private = prepared(generation, project, session, config)
        with monkeypatch.context() as patch:
            if failure in {'before_publish', 'after_publish'}:
                commit = generation._commit_output
                def broken(*args, **kwargs):
                    if failure == 'after_publish': commit(*args, **kwargs)
                    raise OSError('publication interrupted')
                patch.setattr(generation, '_commit_output', broken)
            else:
                save = generation.checkpoint
                def broken(owner, value, directory):
                    if value['status'] == 'succeeded': raise OSError('receipt interrupted')
                    return save(owner, value, directory)
                patch.setattr(generation, 'checkpoint', broken)
            generation._launch(task, pinned, private)
            await settled(generation)
        before = store.snapshot(project['id'])
        await generation.close()
        restarted = CreationGeneration(store, configs, provider)
        await restarted.start()
        await settled(restarted)
        snapshot = store.snapshot(project['id'])
        assert snapshot.jobs[0].status == 'succeeded' and snapshot.jobs[0].adopted
        assert len(snapshot.assets) == len(snapshot.results) == 1 and provider.calls == 1
        if failure != 'before_publish': assert snapshot == before
        await restarted.recover(project['id'], task['id'])
        assert store.snapshot(project['id']) == snapshot
        await restarted.close()
    asyncio.run(run())


def test_proven_unsubmitted_queue_runs_once_on_restart(context):
    store, session, project, configs = context
    config = configs.save('image', 'https://ark.test', 'image', 'private')
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(png()).decode()}]})
    provider = VolcengineGeneration(store, httpx.MockTransport(handle))
    async def run():
        generation = CreationGeneration(store, configs, provider)
        prepared(generation, project, session, config)
        await generation.start()
        await settled(generation)
        assert tasks(generation, project['id'])[0]['status'] == 'succeeded'
        await generation.start()
        assert len(calls) == 1
        await generation.close()
    asyncio.run(run())


def test_temporary_query_and_download_failures_retry_reads_only(context, video):
    store, session, project, configs = context
    config = configs.save('video', 'https://ark.test', 'video', 'private')
    counts = {'submit': 0, 'poll': 0, 'download': 0}
    def handle(request):
        stage = 'submit' if request.method == 'POST' else 'download' if request.url.host == 'cdn.test' else 'poll'
        counts[stage] += 1
        if stage == 'submit': return httpx.Response(200, json={'id': 'same-task'})
        if counts[stage] == 1: return httpx.Response(503)
        if stage == 'poll': return httpx.Response(200, json={'status': 'succeeded', 'content': {'video_url': 'https://cdn.test/result'}})
        return httpx.Response(200, content=video)
    provider = VolcengineGeneration(store, httpx.MockTransport(handle), retry_delays=(0, 0))
    async def run():
        generation = CreationGeneration(store, configs, provider)
        task, pinned, private = prepared(generation, project, session, config, 'video')
        generation._launch(task, pinned, private)
        await settled(generation)
        assert tasks(generation, project['id'])[0]['status'] == 'succeeded'
        assert counts == {'submit': 1, 'poll': 2, 'download': 2}
        await generation.close()
    asyncio.run(run())


def test_recovery_api_checks_session_and_keeps_unknown_request_read_only(context):
    from opendirector.domain.creation.commands import parse_command
    from test_creation_canvas_service import ver
    store, session, project, configs = context
    config = configs.save('image', 'https://unused.test', 'image', 'private')
    class Provider:
        def validate(self, kind, config): pass
        async def generate(self, config, task, submitted):
            raise AssertionError('Unknown submission must not be repeated')
    provider = Provider()
    generation = CreationGeneration(store, configs, provider)
    task, pinned, _ = prepared(generation, project, session, config)
    task.update(status='interrupted', phase='submit', recovery='review', resumeAllowed=False)
    generation.checkpoint(project['id'], task, pinned)
    job = store.snapshot(project['id']).jobs[0]
    request = parse_command(dict(commandId=uuid4(), projectId=project['id'], type='job.recover',
        expectedVersions=[ver('job', job)], payload=dict(jobId=job.id))).model_dump(mode='json')
    url = f'/api/creation/projects/{project["id"]}/commands'
    with TestClient(create_app(store.local, generation_provider=provider), headers={
            'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}) as client:
        assert client.post(url, json=request, headers={'X-OpenDirector-Session': str(uuid4())}).status_code == 409
        for _ in range(2):
            response = client.post(url, json=request)
            assert response.status_code == 200, response.text
        snapshot = store.snapshot(project['id'])
        assert snapshot.assets == () and len(snapshot.jobs) == 1
        assert snapshot.jobs[0].recovery == 'review' and not snapshot.jobs[0].resumeAllowed


def test_download_pool_reuses_connections_without_carrying_cookies():
    async def run():
        pool = DownloadPool()
        with download_target(pool, None):
            async with download_client(trust_env=False) as first:
                first.cookies.set('test', 'sensitive')
            async with download_client(trust_env=False) as second:
                assert first is second
                assert not second.cookies
            async with download_client(pinned=True, trust_env=False) as pinned:
                assert pinned is not first
            assert pinned.is_closed
        await pool.close()
        assert first.is_closed
    asyncio.run(run())


def test_staging_failure_preserves_primary_and_sibling(tmp_path):
    cache = GenerationResults(tmp_path, str(uuid4()))
    cache.save('mp4', b'original')
    sibling = dict(role='last_frame', suffix='jpg')
    cache.save_artifacts([{**sibling, 'data': b'frame'}])

    async def broken():
        yield b'partial'
        raise OSError('interrupted download')

    async def run():
        with pytest.raises(OSError):
            await cache.stream('mp4', broken())
        with pytest.raises(ProjectError) as error:
            await cache.stream('jpg', broken(), 4, artifact=sibling)
        assert error.value.status == 413
        assert cache.data() == ('mp4', b'original')
        assert cache.artifact_file(sibling).read_bytes() == b'frame'
        assert not list(cache.directory.glob('*.staging-*'))
    asyncio.run(run())


def test_eight_streams_bound_memory_and_publish_complete_files(tmp_path, video):
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield video
            yield (8 * 1024 * 1024 - len(video)).to_bytes(4, 'big') + b'free'
            yield bytes(128 * 1024 - len(video) - 8)
            for _ in range(63):
                yield bytes(128 * 1024)

    async def stream_one():
        cache = GenerationResults(tmp_path, str(uuid4()))
        async def sink(chunks, limit):
            await cache.stream('mp4', chunks, limit)

        response = httpx.Response(200, stream=Stream())
        with download_target(None, sink):
            assert await bounded(response, stage='download') is None
        assert (cache.directory / 'output').stat().st_size == 8 * 1024 * 1024

    async def run():
        tracing = tracemalloc.is_tracing()
        if not tracing:
            tracemalloc.start()
        try:
            before, _ = tracemalloc.get_traced_memory()
            tracemalloc.reset_peak()
            await asyncio.gather(*(stream_one() for _ in range(8)))
            peak = tracemalloc.get_traced_memory()[1] - before
            print('Eight synthetic streams, peak Python allocation delta:', peak)
            assert peak < 32 * 1024 * 1024
        finally:
            if not tracing:
                tracemalloc.stop()
    asyncio.run(run())


def test_capacity_recovers_after_throttling_and_local_locks_are_service_scoped(tmp_path):
    async def run():
        one, two = ExecutionScheduler(tmp_path, cloud=4), ExecutionScheduler(tmp_path)
        for status, code in ((429, 'TooManyRequests'), (400, '1302')):
            error = provider_failure({'error': {'code': code}}, stage='submit', http_status=status)
            assert error.details.category == 'rate_limit'
            with pytest.raises(type(error)):
                async with one.cloud_slot(code):
                    raise error
            bucket = one.buckets[code]
            assert bucket.limit == 2 and bucket.resume_at > 0 and bucket.active == 0
            bucket.resume_at = 0
            for _ in range(3):
                async with one.cloud_slot(code):
                    pass
            assert bucket.limit == 3
        for protocol in ('vllm_omni', 'vllm_omni_score', 'vllm_omni_segmentation', 'vllm_omni_music',
                         'vllm_omni_asr', 'vllm_omni_depth', 'vllm_omni_bodies', 'comfyui', 'openai'):
            async with provider_slot(one, dict(kind='audio', url='service-a/', protocol=protocol, connectionType='self_hosted')):
                assert one.local['service-a'].locked()
        async with one.gpu_slot('service-a/'):
            async with asyncio.timeout(1), two.gpu_slot('service-b'):
                pass
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(.15), two.gpu_slot('service-a'):
                    pytest.fail('second scheduler entered the same GPU service')
        async with asyncio.timeout(1), two.gpu_slot('service-a'):
            pass
    asyncio.run(run())


def test_video_releases_provider_during_stream_and_never_persists_transient_phases(context, video):
    store, session, project, configs = context
    config = configs.save('video', 'https://ark.test', 'video', 'private')
    phases = []
    checked_download = []

    async def handle(request):
        if request.method == 'POST':
            return httpx.Response(200, json={'id': 'known-task'})
        if request.url.host == 'cdn.test':
            snapshot = store.snapshot(project['id'])
            checked_download.append((store.execution.buckets['https://ark.test'].active,
                                     live_snapshot(store, snapshot).jobs[0].phase, snapshot.jobs[0].phase))
            return httpx.Response(200, content=video)
        return httpx.Response(200, json={'status': 'succeeded', 'content': {'video_url': 'https://cdn.test/result'}})

    async def run():
        provider = VolcengineGeneration(store, httpx.MockTransport(handle), poll_interval=0)
        generation = CreationGeneration(store, configs, provider)
        generation.publish_phase = lambda pid, jid, phase: phases.append(phase)
        task, pinned, private = prepared(generation, project, session, config, 'video')
        generation._launch(task, pinned, private)
        await settled(generation)
        await generation.close()
        assert store.snapshot(project['id']).jobs[0].status == 'succeeded'
        assert checked_download == [(0, 'download', 'poll')]
        assert 'save' in phases and phases[-1] is None and not store.execution.phases

def test_blocked_submission_never_confirms_live_activity_before_provider_response(context):
    store, session, project, configs = context
    config = configs.save('image', 'https://ark.test', 'image', 'private')
    published = []

    async def run():
        started, release = asyncio.Event(), asyncio.Event()

        async def handle(request):
            started.set()
            await release.wait()
            return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(png()).decode()}]})

        provider = VolcengineGeneration(store, httpx.MockTransport(handle))
        generation = CreationGeneration(store, configs, provider)
        generation.publish_activity = lambda pid, jid, activity: published.append(activity)
        task, pinned, private = prepared(generation, project, session, config)
        try:
            generation._launch(task, pinned, private)
            await asyncio.wait_for(started.wait(), 5)
            await asyncio.sleep(0.05)
            live_job = live_snapshot(store, store.snapshot(project['id'])).jobs[0]
            assert live_job.status == 'running' and live_job.phase == 'submit'
            assert live_job.liveStage is None and live_job.liveConfirmedAt is None
            assert all(activity is None or 'confirmedAt' not in activity for activity in published)
        finally:
            release.set()
            await asyncio.gather(*(job.future for job in list(generation.jobs.values())), return_exceptions=True)
            await generation.close()

    asyncio.run(run())
    assert any(activity and isinstance(activity.get('confirmedAt'), int) for activity in published)
    snapshot = store.snapshot(project['id'])
    job, = snapshot.jobs
    assert job.status == 'succeeded' and job.liveConfirmedAt is None


def test_local_only_save_and_recovery_never_fabricate_confirmation(context, tmp_path_factory):
    store, session, project, configs = context
    config = configs.save('image', 'https://unused.test', 'image', 'private')
    published = []

    class Provider:
        def validate(self, kind, config): pass
        async def generate(self, config, task, submitted):
            return 'png', png()

    async def run():
        generation = CreationGeneration(store, configs, Provider())
        generation.publish_activity = lambda pid, jid, activity: published.append(activity)
        task, pinned, private = prepared(generation, project, session, config)
        store.execution.activity[(str(project['id']), str(task['id']))] = {'confirmedAt': 1234}
        generation._launch(task, pinned, private)
        await settled(generation)
        await generation.close()

    asyncio.run(run())
    assert {'confirmedAt': 1234} in published
    assert all(activity is None or activity.get('confirmedAt') == 1234 for activity in published)
    assert not store.execution.activity
    assert store.snapshot(project['id']).jobs[0].status == 'succeeded'

    published.clear()
    stores = make_context_case(tmp_path_factory.mktemp('local-recovery'))
    local_store, local_session, local_project, local_configs = stores
    local_config = local_configs.save('image', 'https://unused.test', 'image', 'private')

    class BlockedProvider:
        def validate(self, kind, config): pass
        async def generate(self, config, task, submitted):
            raise AssertionError('local recovery must not call the provider')

    async def recover():
        generation = CreationGeneration(local_store, local_configs, BlockedProvider())
        generation.publish_activity = lambda pid, jid, activity: published.append(activity)
        task, pinned, private = prepared(generation, local_project, local_session, local_config)
        GenerationResults(pinned, task['id']).save('png', png())
        generation._launch(task, pinned, private, mode='local')
        await settled(generation)
        await generation.close()

    asyncio.run(recover())
    assert all(activity is None or 'confirmedAt' not in activity for activity in published)
    assert not local_store.execution.activity
    assert local_store.snapshot(local_project['id']).jobs[0].status == 'succeeded'


def test_generic_video_reports_confirmed_stages_and_liveness(context, video):
    store, session, project, configs = context
    config = configs.save('video', 'https://ark.test', 'video', 'private')
    polls, published, checked = 0, [], []

    def handle(request):
        nonlocal polls
        if request.method == 'POST':
            return httpx.Response(200, json={'id': 'known-task'})
        if request.url.host == 'cdn.test':
            snapshot = store.snapshot(project['id'])
            live = live_snapshot(store, snapshot).jobs[0]
            checked.append((live.liveStage, live.liveConfirmedAt, snapshot.jobs[0].liveStage, snapshot.jobs[0].liveConfirmedAt))
            return httpx.Response(200, content=video)
        polls += 1
        status = {1: 'queued', 2: 'running'}.get(polls, 'succeeded')
        return httpx.Response(200, json={'status': status, 'content': {'video_url': 'https://cdn.test/result'}})

    async def run():
        provider = VolcengineGeneration(store, httpx.MockTransport(handle), poll_interval=0)
        generation = CreationGeneration(store, configs, provider)
        generation.publish_activity = lambda pid, jid, activity: published.append(activity)
        task, pinned, private = prepared(generation, project, session, config, 'video')
        generation._launch(task, pinned, private)
        await settled(generation)
        await generation.close()

    asyncio.run(run())
    snapshot = store.snapshot(project['id'])
    job = snapshot.jobs[0]
    assert job.status == 'succeeded' and polls == 3, (job.status, polls, job.errorDetails)
    stages = []
    for activity in published:
        stage = activity.get('stage') if activity else None
        if stage and (not stages or stages[-1] != stage):
            stages.append(stage)
    assert stages == ['queued', 'running']
    assert all(isinstance(activity['confirmedAt'], int) for activity in published if activity)
    assert published[-1] is None
    assert len(checked) == 1 and checked[0][0] is None and isinstance(checked[0][1], int)
    assert checked[0][2] is None and checked[0][3] is None
    persisted = job.model_dump(mode='json')
    assert job.liveStage is None and job.liveConfirmedAt is None
    assert 'liveStage' not in persisted and 'liveConfirmedAt' not in persisted
    assert not store.execution.activity and not store.execution.phases


@pytest.mark.parametrize("model,size_mib", [
    ("MiniMaxAI/MiniMax-H3", 1), ("FastH3-Omni", 1),
    pytest.param("MiniMaxAI/MiniMax-H3", 80, marks=pytest.mark.skipif(
        not os.environ.get("OPENDIRECTOR_TEST_LARGE_GENERATED_VIDEO"), reason="opt-in large disk fixture")),
    pytest.param("FastH3-Omni", 1024, marks=pytest.mark.skipif(
        not os.environ.get("OPENDIRECTOR_TEST_LARGE_GENERATED_VIDEO"), reason="opt-in large disk fixture")),
])
def test_saved_omni_video_recovers_without_resubmitting(context, video, model, size_mib, tmp_path):
    from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets

    store, session, project, configs = context
    config = configs.save('video', 'http://gpu-box:8000/v1', model, 'private',
                          connection_type='self_hosted', protocol='vllm_omni', auth_mode='bearer')
    mib = 1024 * 1024
    size = size_mib * mib + (1 if size_mib == 1 else 0)
    if size_mib > 1:
        clip = tmp_path / '4k-fixture.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=3840x2160',
                        '-frames:v', '3', '-preset', 'ultrafast', '-threads', '2',
                        '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(clip)], check=True)
        video = clip.read_bytes()
    partial_clip = tmp_path / 'partial-mdat-source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=15',
                    '-t', '2', '-pix_fmt', 'yuv420p', '-threads', '1', '-movflags', '+faststart',
                    str(partial_clip)], check=True)
    complete_clip = partial_clip.read_bytes()
    partial = complete_clip[:len(complete_clip) // 2]
    assert b'moov' in partial and b'mdat' in partial
    padding = size - len(video)

    def chunks():
        yield video + padding.to_bytes(4, 'big') + b'free'
        page = bytes(65536)
        full, tail = divmod(padding - 8, len(page))
        for _ in range(full):
            yield page
        if tail:
            yield page[:tail]

    class NoLength(httpx.AsyncByteStream):
        async def __aiter__(self):
            for part in chunks():
                yield part

    calls = []
    downloads = 0

    def respond(request):
        nonlocal downloads
        calls.append(request.method)
        if request.method == 'POST':
            return httpx.Response(200, json={'id': 'same-video'})
        if request.url.path.endswith('/content'):
            assert request.headers['Authorization'] == 'Bearer private'
            downloads += 1
            if downloads == 2:
                class InvalidNoLength(httpx.AsyncByteStream):
                    async def __aiter__(self):
                        yield partial

                return httpx.Response(200, stream=InvalidNoLength())
            return httpx.Response(200, stream=NoLength())
        assert request.url.path.endswith('/same-video')
        return httpx.Response(200, json={'status': 'completed'})

    async def run():
        service = CreationGeneration(store, configs)
        service.provider = GenerationProviders(service.store, httpx.MockTransport(respond), poll_interval=0)
        service.settings.update({'generatedVideoMaxMiB': 1})
        options = {}
        if model == 'FastH3-Omni':
            image = io.BytesIO()
            Image.new('RGB', (320, 320)).save(image, format='PNG')
            ref = CreationToolAssets(store).import_file(project['id'], str(uuid4()), 'reference.png', image.getvalue(), session)
            options = {'parameters': {'videoMode': 'reference'}, 'references': [ref['id']]}
        job, pinned, private = prepare_command(service, (store, project['id'], session), config, **options)
        service._launch(job, pinned, private)
        await settled(service)
        cache = GenerationResults(pinned, job['id'])
        receipt = tasks(service, project['id'])[0]
        assert receipt['status'] == 'failed' and receipt['errorDetails']['httpStatus'] == 413
        assert receipt['errorDetails']['videoSaveLimit'] == {
            'limitBytes': mib, 'bytes': min(size, 2 * mib), 'sizeKind': 'received'}
        assert receipt['externalTaskId'] == 'same-video' and cache.metadata()['url'].endswith('/same-video/content')
        assert not (cache.directory / 'output').exists() and not list(cache.directory.glob('.output-*'))
        assert not [asset for asset in store.snapshot(project['id']).assets if asset.kind == 'video']

        service.settings.update({'generatedVideoMaxMiB': max(2, size_mib)})
        await service.recover(project['id'], job['id'])
        await settled(service)
        assert not (cache.directory / 'output').exists()
        assert not list(cache.directory.glob('.output-*'))
        assert cache.metadata().get('url', '').endswith('/same-video/content')
        assert tasks(service, project['id'])[0]['status'] == 'failed'

        await service.recover(project['id'], job['id'])
        await settled(service)
        snapshot = store.snapshot(project['id'])
        assert snapshot.jobs[0].status == 'succeeded', tasks(service, project['id'])
        assert calls.count('POST') == 1 and downloads == 3
        [saved] = [asset for asset in snapshot.assets if asset.kind == 'video']
        await service.close()
        reopened = CreationGeneration(store, configs)
        stream, asset = reopened.assets.open_media(project['id'], saved.id)
        expected, actual = hashlib.sha256(), hashlib.sha256()
        for chunk in chunks():
            expected.update(chunk)
        with stream:
            while chunk := stream.read(mib):
                actual.update(chunk)
            if size_mib > 1:
                stream.seek(0)
                subprocess.run(['ffmpeg', '-v', 'error', '-i', 'pipe:0', '-frames:v', '1',
                                '-f', 'null', '-'], input=stream.read(len(video)), check=True)
        assert asset.metadata.size == size and actual.digest() == expected.digest()
        await reopened.close()

    asyncio.run(run())


def test_generated_video_stream_checkpoint(tmp_path_factory, video):
    for result in ["equal", "early_over", "interrupted", "cancelled"]:
        tmp_path = tmp_path_factory.mktemp('case')
        check_generated_video_stream_checkpoint(tmp_path, video, result)


def check_generated_video_stream_checkpoint(tmp_path, video, result):
    from opendirector.domain.projects import ProjectError

    cache = GenerationResults(tmp_path, str(uuid4()), video_limit_mib=lambda: 1)
    mib = 1024 * 1024

    async def run():
        yielded = asyncio.Event()

        async def chunks():
            padding = mib - len(video)
            yield video + padding.to_bytes(4, 'big') + b'free' + bytes(mib // 2 - len(video) - 8)
            yielded.set()
            if result == 'interrupted':
                raise OSError('stream broke')
            if result == 'cancelled':
                await asyncio.Event().wait()
            yield bytes(mib // 2)

        cache.locator('mp4', 'https://gpu.test/result')
        if result == 'equal':
            output = await cache.stream_video(chunks(), mib)
            assert cache.data() == ('mp4', output) and output.stat().st_size == mib
        elif result == 'early_over':
            with pytest.raises(ProjectError) as rejected:
                await cache.stream_video(chunks(), mib + 1)
            assert rejected.value.status == 413 and not yielded.is_set()
            assert rejected.value.video_save_limit.model_dump() == {
                'limitBytes': mib, 'bytes': mib + 1, 'sizeKind': 'total'}
        elif result == 'interrupted':
            with pytest.raises(OSError, match='stream broke'):
                await cache.stream_video(chunks())
        else:
            task = asyncio.create_task(cache.stream_video(chunks()))
            await yielded.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not list(cache.directory.glob('.output-*'))
        assert (cache.directory / 'output').exists() == (result == 'equal')
        assert cache.metadata()['url'] == 'https://gpu.test/result'

    asyncio.run(run())
