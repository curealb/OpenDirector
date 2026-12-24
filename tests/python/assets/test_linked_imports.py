"""Host-only import authorization, progress, cancellation and temporary playback."""
import shutil
import subprocess
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from opendirector_api.main import create_app
from test_linked_registration import linked


pytestmark = pytest.mark.cpu


def wait_for(client, url, state):
    deadline = monotonic() + 12
    while monotonic() < deadline:
        result = client.get(url)
        assert result.status_code == 200, result.text
        task = result.json()
        if task['status'] == state:
            return task
        if task['status'] in ('failed', 'completed', 'cancelled'):
            pytest.fail(str(task))
        sleep(.02)
    pytest.fail('timed out waiting for ' + state)


def test_only_desktop_can_authorize_and_failures_are_per_file(linked, tmp_path):
    store, session, cmd, _, side = linked
    pid = cmd.projectId
    base = f'/api/creation/projects/{pid}/linked-imports'
    source = tmp_path / 'frame.png'
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}
    token = {'X-OpenDirector-Media': 'b' * 64}
    directory = tmp_path / 'dropped-folder'
    directory.mkdir()
    payload = {'files': [str(source), str(tmp_path / 'missing.mp4'), str(directory), '']}
    with TestClient(create_app(store.local), headers=headers) as web:
        assert web.post(base, json=payload, headers=token).status_code == 404
    profile = tmp_path / 'profile'
    with TestClient(create_app(store.local, desktop_media=(profile, 'b' * 64)), headers=headers) as client:
        assert client.post(base, json=payload).status_code == 404
        assert client.post(base, json=payload, headers={'X-OpenDirector-Media': 'c' * 64}).status_code == 404
        assert not side.exists()
        response = client.post(base, json=payload, headers=token)
        assert response.status_code == 200, response.text
        assert str(tmp_path.name) not in response.text
        good, missing, folder, empty = response.json()
        assert [good['name'], folder['name']] == ['frame.png', 'dropped-folder']
        status = wait_for(client, base + '/' + good['importId'], 'completed')
        assert status['assetId'] == good['assetId']
        assert status['bytesRead'] == source.stat().st_size
        for failed in (missing, folder, empty):
            assert wait_for(client, base + '/' + failed['importId'], 'failed')['errorCode']
        assert len(store.snapshot(pid).assets) == 1
        assert not (side.parent / 'assets' / good['assetId']).exists()
        assert client.get(base + '/' + good['importId'] + '/content').status_code == 409


def test_cancelled_hash_cannot_publish_or_reopen_a_preview(linked, tmp_path, monkeypatch):
    from opendirector.application.library.linked_imports import LinkedImports

    store, session, cmd, _, side = linked
    pid = cmd.projectId
    base = f'/api/creation/projects/{pid}/linked-imports'
    blocked, release = Event(), Event()
    original = LinkedImports._hash

    def hold(self, task):
        blocked.set()
        assert release.wait(10)
        return original(self, task)

    monkeypatch.setattr(LinkedImports, '_hash', hold)
    app = create_app(store.local, desktop_media=(tmp_path / 'profile', 'a' * 64))
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}
    with TestClient(app, headers=headers) as client:
        source = tmp_path / 'frame.png'
        try:
            task, = client.post(base, json={'files': [str(source)]}, headers={'X-OpenDirector-Media': 'a' * 64}).json()
            assert blocked.wait(5)
            url = base + '/' + task['importId']
            assert client.get(url, headers={'X-OpenDirector-Session': str(uuid4())}).status_code in (403, 404, 409)
            content = url + '/content?previewId=' + client.get(url).json()['previewId']
            response = client.get(content, headers={'Range': 'bytes=1-4'})
            assert response.status_code == 206 and response.content == source.read_bytes()[1:5]
            assert client.get(content, headers={'Range': 'bytes=9999-'}).status_code == 416
            assert client.delete(url).json()['status'] == 'cancelled'
            assert client.get(content).status_code == 409
            assert client.post(url + '/retry').status_code == 409
        finally:
            release.set()
    assert not store.snapshot(pid).assets and not side.exists()


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='requires FFmpeg')
def test_mixed_import_and_restart_seek_real_originals(linked, tmp_path, monkeypatch):
    store, session, cmd, _, side = linked
    pid = cmd.projectId
    base = f'/api/creation/projects/{pid}'
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}
    profile = tmp_path / 'profile'
    sources = [tmp_path / name for name in ('external.mkv', 'external.mp4', 'sound.wav', 'frame.png')]
    for source in sources[:3]:
        signal = 'sine=frequency=300' if source.suffix == '.wav' else 'color=c=blue:s=64x48:r=10'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', signal, '-t', '0.5', str(source)],
                       check=True, timeout=20)

    def desktop():
        return TestClient(create_app(store.local, desktop_media=(profile, 'd' * 64)), headers=headers)

    with desktop() as client:
        response = client.post(base + '/linked-imports', json={'files': list(map(str, sources))},
                               headers={'X-OpenDirector-Media': 'd' * 64})
        assert response.status_code == 200, response.text
        tasks = [wait_for(client, base + '/linked-imports/' + task['importId'], 'completed')
                 for task in response.json()]
        assert [task['kind'] for task in tasks] == ['video', 'video', 'audio', 'image']
        assert tasks[0]['metadata']['mimeType'] == 'video/x-matroska'
        assert not list((side.parent / 'assets').glob('*'))

    from opendirector.infrastructure import linked_bindings
    monkeypatch.setattr(linked_bindings, 'stream_identity', lambda stream: pytest.fail('unexpected full reread'))
    with desktop() as client:
        for task, source in zip(tasks, sources):
            url = base + '/assets/' + task['assetId'] + '/content?revision=1'
            data = source.read_bytes()
            for start in (0, len(data) // 2, len(data) - 9):
                response = client.get(url, headers={'Range': f'bytes={start}-{start+8}'})
                assert response.status_code == 206, response.text[:180]
                assert response.content == data[start:start+9]
            assert client.get(url, headers={'If-None-Match': response.headers['etag']}).status_code == 304
        sources[-1].unlink()
        assert client.get(url).status_code == 409
    with TestClient(create_app(store.local), headers=headers) as web:
        url = base + '/assets/' + tasks[0]['assetId'] + '/content'
        assert web.get(url).status_code == 409


@pytest.mark.parametrize('deleted', [False, True])
def test_explicit_activation_retry_never_resubmits(linked, tmp_path, monkeypatch, deleted):
    from opendirector.application.library.linked_imports import LinkedImports
    from opendirector.infrastructure.linked_bindings import MediaBindings

    store, session, cmd, _, _ = linked
    pid = cmd.projectId
    bindings = store.media_bindings = MediaBindings(store, tmp_path / 'profile')
    imports = LinkedImports(store, lambda pid: None)
    activate = bindings.activate
    calls = []

    def interrupted(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise OSError()
        return activate(*args, **kwargs)

    monkeypatch.setattr(bindings, 'activate', interrupted)
    try:
        task, = imports.start(pid, session, [tmp_path / 'frame.png'])
        args = (pid, session, task['importId'])
        deadline = monotonic() + 5
        while not imports.status(*args)['errorCode'] and monotonic() < deadline:
            sleep(.01)
        assert imports.status(*args)['status'] == 'registered'
        assert imports.status(*args)['retryable']
        assert len(calls) == 1
        before = store.snapshot(pid)
        if deleted:
            from test_linked_registration import delete_asset
            delete_asset(store, session, before.assets[0])
            imports.retry(*args)
            imports.probes.submit(lambda: None).result(timeout=5)
            assert imports.status(*args)['status'] == 'failed'
            assert not imports.status(*args)['retryable']
            return
        store.local.release(session)
        imports.retry(*args)
        deadline = monotonic() + 5
        while imports.status(*args)['status'] != 'completed' and monotonic() < deadline:
            sleep(.01)
        assert imports.status(*args)['status'] == 'completed'
        assert not imports.status(*args)['retryable']
        assert store.snapshot(pid) == before
        assert len(calls) == 2
        assert bindings.binding(pid, task['assetId']).command_id == task['commandId']
    finally:
        imports.close()


def test_takeover_stops_hash_before_registration(linked, tmp_path, monkeypatch):
    from opendirector.application.library import linked_imports
    from opendirector.infrastructure.linked_bindings import MediaBindings

    store, session, cmd, _, side = linked
    store.media_bindings = MediaBindings(store, tmp_path / 'profile')
    imports = linked_imports.LinkedImports(store, lambda pid: None)
    monkeypatch.setattr(imports.verifiers, 'submit', lambda fn: None)
    monkeypatch.setattr(linked_imports, 'CHUNK_BYTES', 10)
    original = linked_imports.sha256

    class Takeover:
        def __init__(self):
            self.digest = original()

        def update(self, chunk):
            self.digest.update(chunk)
            store.take_edit_ownership(cmd.projectId, str(uuid4()))

        def hexdigest(self):
            return self.digest.hexdigest()

    try:
        result, = imports.start(cmd.projectId, session, [tmp_path / 'frame.png'])
        imports.probes.submit(lambda: None).result(timeout=5)
        monkeypatch.setattr(linked_imports, 'sha256', Takeover)
        imports._next()
        task = imports.tasks[result['importId']]
        assert (task.status, task.error, task.progress) == ('failed', 'session_expired', 10)
        assert not side.exists() and not store.snapshot(cmd.projectId).assets
    finally:
        imports.close()


def test_preview_is_scoped_to_probe_and_session(linked, tmp_path, monkeypatch):
    from opendirector.application.library.linked_imports import LinkedImports
    from opendirector.infrastructure.linked_bindings import MediaBindings
    from opendirector.domain.projects import ProjectError
    from PIL import Image

    store, session, cmd, _, _ = linked
    store.media_bindings = MediaBindings(store, tmp_path / 'profile')
    imports = LinkedImports(store, lambda pid: None)
    monkeypatch.setattr(imports.verifiers, 'submit', lambda fn: None)
    source = tmp_path / 'frame.png'
    try:
        task, = imports.start(cmd.projectId, session, [source])
        args = (cmd.projectId, session, task['importId'])
        imports.probes.submit(lambda: None).result(timeout=5)
        old = imports.status(*args)['previewId']
        assert old
        imports._fail(imports.tasks[task['importId']], OSError())
        Image.new('RGB', (8, 6), 'red').save(source)
        imports.retry(*args)
        imports.probes.submit(lambda: None).result(timeout=5)
        with pytest.raises(ProjectError) as expired:
            imports.preview(*args, old)
        assert expired.value.code == 'import_closed'
        stream, _, check, close = imports.preview(*args, imports.status(*args)['previewId'])
        try:
            check()
            assert stream.read(1)
            store.local.release(session)
            store.open(cmd.projectId, str(uuid4()))
            with pytest.raises(ProjectError) as lost:
                check()
            assert lost.value.code == 'session_expired'
        finally:
            close()
    finally:
        imports.close()


def test_cli_linked_selection_uses_desktop_grant_and_rejects_raw_paths(linked, tmp_path, monkeypatch):
    import httpx
    import json
    from opendirector import cli
    from typer.testing import CliRunner
    store, session, cmd, _, _ = linked
    pid = cmd.projectId
    source = tmp_path / 'frame.png'
    calls = []

    async def pick(action):
        calls.append(action)
        return [str(source)]

    monkeypatch.setenv('OPENDIRECTOR_API_URL', 'http://testserver')
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}
    desktop = create_app(store.local, desktop_media=(tmp_path / 'profile', 'a' * 64), pick_media=pick)
    with TestClient(desktop, headers=headers) as api:
        base = f'/api/creation/projects/{pid}'
        assert api.post(base + '/linked-media/actions', json=dict(action='select', files=[str(source)])).status_code == 422
        assert not calls
        original_client = httpx.Client

        def forward(request):
            response = api.request(request.method, str(request.url), headers=dict(request.headers), content=request.read())
            return httpx.Response(response.status_code, headers=response.headers, content=response.content)

        monkeypatch.setattr(cli.httpx, 'Client', lambda **kwargs: original_client(**kwargs, transport=httpx.MockTransport(forward)))
        prefix = ['--project', str(pid), '--session', session, 'asset', 'linked']
        selected = CliRunner().invoke(cli.app, prefix + ['select'])
        assert selected.exit_code == 0, (selected.exception, selected.output)
        task, = json.loads(selected.output)['tasks']
        assert calls == ['select'] and str(tmp_path) not in selected.output
        wait_for(api, base + '/linked-imports/' + task['importId'], 'completed')
        status = CliRunner().invoke(cli.app, prefix + ['status'])
        assert status.exit_code == 0, status.exception
        assert json.loads(status.output)['links'][0]['assetId'] == task['assetId']
        own = CliRunner().invoke(cli.app, ['--project', str(pid), 'asset', 'linked', 'select'])
        assert own.exit_code == 0, (own.exception, own.output)
        assert json.loads(own.output)['tasks'][0]['status'] == 'completed'


def test_relink_needs_native_grant_and_consolidation_uses_existing_binding(linked, tmp_path):
    store, session, cmd, _, side = linked
    pid = cmd.projectId
    base = f'/api/creation/projects/{pid}'
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}
    native = {'X-OpenDirector-Media': 'e' * 64}
    source = tmp_path / 'frame.png'
    app = create_app(store.local, desktop_media=(tmp_path / 'profile', 'e' * 64))
    with TestClient(app, headers=headers) as client:
        task, = client.post(base + '/linked-imports', json={'files': [str(source)]}, headers=native).json()
        wait_for(client, base + '/linked-imports/' + task['importId'], 'completed')
        url = base + '/linked-media'
        moved = source.rename(source.with_name('moved.png'))
        state, = client.get(url).json()
        assert state.pop('status') == 'offline'
        payload = {**state, 'operationId': str(uuid4()), 'candidate': str(moved)}
        assert client.post(url + '/relink', json=payload).status_code == 404
        response = client.post(url + '/relink', json=payload, headers=native)
        assert response.status_code == 200 and str(moved.name) not in response.text
        result = wait_for(client, url + '/operations/' + payload['operationId'], 'succeeded')
        assert result['receipt']['bindingVersion'] == 2
        state, = client.get(url).json()
        assert state.pop('status') == 'online'
        payload = {**state, 'operationId': str(uuid4())}
        assert client.post(url + '/consolidate', json=payload).status_code == 200
        result = wait_for(client, url + '/operations/' + payload['operationId'], 'succeeded')
        assert result['receipt']['storage'] == 'managed'
        assert client.get(url).json() == []
        assert not side.exists()
        assert (side.parent / 'assets' / task['assetId']).read_bytes() == moved.read_bytes()


def test_closing_temporary_range_stops_cleanly_without_truncating_fixed_length():
    import asyncio
    from io import BytesIO
    from types import SimpleNamespace
    from opendirector_api.creation import media_response
    from opendirector.domain.projects import ProjectError

    stream = BytesIO(b'x' * (2 * 1024 * 1024))
    metadata = SimpleNamespace(size=2 * 1024 * 1024, mimeType='video/mp4')
    closed = False

    def check():
        if closed:
            raise ProjectError('closed', 409, code='import_closed')

    async def consume():
        nonlocal closed
        response = media_response(stream, metadata, {}, 'bytes=0-', close=stream.close, check=check)
        assert response.status_code == 206 and 'content-length' not in response.headers
        assert response.headers['x-opendirector-preview-length'] == str(metadata.size)
        assert response.headers['content-range'] == 'bytes 0-2097151/2097152'
        assert len(await anext(response.body_iterator)) == 1024 * 1024
        closed = True
        with pytest.raises(StopAsyncIteration):
            await anext(response.body_iterator)
        assert stream.closed
        normal = media_response(BytesIO(), metadata, {}, 'bytes=3-7', close=lambda: None)
        assert normal.headers['content-length'] == '5'

    asyncio.run(consume())


def test_shutdown_drains_registration_paused_before_commit(linked, tmp_path, monkeypatch):
    from threading import Thread
    from opendirector.application.library.creation_assets import CreationAssets
    from opendirector.application.library.linked_imports import LinkedImports
    from opendirector.infrastructure.creation_projects import CreationProjects
    from opendirector.infrastructure.linked_bindings import MediaBindings

    store, session, cmd, _, _ = linked
    pid = cmd.projectId
    profile = tmp_path / 'profile'
    bindings = store.media_bindings = MediaBindings(store, profile)
    imports = LinkedImports(store, lambda project_id: None)
    paused, release = Event(), Event()
    original_register = CreationAssets.register_linked

    def held_register(self, command_value, record, *, session=None):
        paused.set()
        assert release.wait(5)
        return original_register(self, command_value, record, session=session)

    monkeypatch.setattr(CreationAssets, 'register_linked', held_register)
    task, = imports.start(pid, session, [tmp_path / 'frame.png'])
    assert paused.wait(5)
    assert imports.preparing_count() == 1
    closer = Thread(target=imports.close)
    closer.start()
    closer.join(timeout=0.1)
    assert closer.is_alive()
    release.set()
    closer.join(timeout=5)
    assert not closer.is_alive()
    assert imports.preparing_count() == 0

    reopened = CreationProjects(store.local)
    reopened_bindings = reopened.media_bindings = MediaBindings(reopened, profile)
    assets = reopened.snapshot(pid).assets
    assert len(assets) == 1
    active = reopened_bindings.binding(pid, assets[0].id)
    assert active is not None and active.command_id == task['commandId']


def test_shutdown_drains_activation_and_retry_reconciliation(linked, tmp_path, monkeypatch):
    from threading import Thread
    from opendirector.application.library.linked_imports import LinkedImports
    from opendirector.infrastructure.creation_projects import CreationProjects
    from opendirector.infrastructure.linked_bindings import MediaBindings

    store, session, cmd, _, _ = linked
    pid = cmd.projectId
    profile = tmp_path / 'profile'
    bindings = store.media_bindings = MediaBindings(store, profile)
    imports = LinkedImports(store, lambda project_id: None)
    paused, release = Event(), Event()
    original_activate = bindings.activate

    def held_activate(*args, **kwargs):
        paused.set()
        assert release.wait(5)
        return original_activate(*args, **kwargs)

    monkeypatch.setattr(bindings, 'activate', held_activate)
    task, = imports.start(pid, session, [tmp_path / 'frame.png'])
    assert paused.wait(5)
    assert imports.preparing_count() == 1
    closer = Thread(target=imports.close)
    closer.start()
    closer.join(timeout=0.1)
    assert closer.is_alive()
    release.set()
    closer.join(timeout=5)
    assert not closer.is_alive()
    assert imports.preparing_count() == 0

    reopened = CreationProjects(store.local)
    reopened_bindings = reopened.media_bindings = MediaBindings(reopened, profile)
    assets = reopened.snapshot(pid).assets
    assert len(assets) == 1
    assert reopened_bindings.binding(pid, assets[0].id).command_id == task['commandId']

    bindings2 = store.media_bindings = MediaBindings(store, profile)
    imports2 = LinkedImports(store, lambda project_id: None)
    attempts = []
    reconcile_paused, reconcile_release = Event(), Event()
    orig_activate2 = bindings2.activate
    orig_reconcile = imports2._reconcile

    def fail_first_activate(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError('transient')
        return orig_activate2(*args, **kwargs)

    def held_reconcile(item):
        reconcile_paused.set()
        assert reconcile_release.wait(5)
        return orig_reconcile(item)

    monkeypatch.setattr(bindings2, 'activate', fail_first_activate)
    monkeypatch.setattr(imports2, '_reconcile', held_reconcile)
    second_source = tmp_path / 'frame-second.png'
    second_source.write_bytes((tmp_path / 'frame.png').read_bytes() + b'2')
    task2, = imports2.start(pid, session, [second_source])
    args = (pid, session, task2['importId'])
    deadline = monotonic() + 5
    while not imports2.status(*args)['errorCode'] and monotonic() < deadline:
        sleep(.01)
    assert imports2.status(*args)['status'] == 'registered'
    imports2.retry(*args)
    assert reconcile_paused.wait(5)
    assert imports2.preparing_count() == 1
    closer2 = Thread(target=imports2.close)
    closer2.start()
    closer2.join(timeout=0.1)
    assert closer2.is_alive()
    reconcile_release.set()
    closer2.join(timeout=5)
    assert not closer2.is_alive()
    assert imports2.preparing_count() == 0

    final_store = CreationProjects(store.local)
    final_bindings = final_store.media_bindings = MediaBindings(final_store, profile)
    final_assets = final_store.snapshot(pid).assets
    assert len(final_assets) == 2
    asset2 = next(item for item in final_assets if item.id == task2['assetId'])
    assert final_bindings.binding(pid, asset2.id).command_id == task2['commandId']


def test_agent_requests_native_picker_and_reuses_storage_operations(linked, tmp_path):
    import asyncio
    import json
    from types import SimpleNamespace
    from opendirector.agent.tools import AgentTools
    from opendirector.application.library.linked_imports import LinkedImports
    from opendirector.infrastructure.model_configs import ModelConfigs
    from opendirector.infrastructure.linked_bindings import MediaBindings
    from pydantic import ValidationError

    store, session, cmd, _, side = linked
    pid = cmd.projectId
    store.media_bindings = MediaBindings(store, tmp_path / 'profile')
    source = tmp_path / 'frame.png'
    selections = []

    async def pick(action):
        selections.append(action)
        return [str(source)]

    imports = LinkedImports(store, lambda _: None, pick=pick)
    tools = AgentTools(store, SimpleNamespace(linked_imports=imports), ModelConfigs(tmp_path))
    turn = uuid4()

    async def call(action, **kwargs):
        return await tools.execute(pid, turn, session, str(uuid4()), 'linked_media', dict(action=action, **kwargs), [], None)

    async def exercise():
        with pytest.raises(ValidationError):
            await call('select', path=str(source))
        assert not selections
        selected = await call('select')
        assert str(tmp_path) not in json.dumps(selected)
        task, = selected['tasks']
        for _ in range(100):
            state = await call('status')
            if state['tasks'][0]['status'] == 'completed':
                break
            await asyncio.sleep(.05)
        item, = state['links']
        assert item.pop('status') == 'online' and item['assetId'] == task['assetId']
        for action in ('relink', 'consolidate'):
            operation = str(uuid4())
            await call(action, targets=[dict(item, operationId=operation)])
            for _ in range(100):
                result = await call('operation', operationId=operation)
                if result['status'] == 'succeeded':
                    break
                await asyncio.sleep(.05)
            assert result['status'] == 'succeeded'
            item['bindingVersion'] = 2
        assert not (await call('status'))['links']
        assert selections == ['select', 'relink']
        assert (side.parent / 'assets' / task['assetId']).read_bytes() == source.read_bytes()

    try:
        asyncio.run(exercise())
    finally:
        imports.close()


def test_shutdown_drains_running_storage_change(linked, tmp_path, monkeypatch):
    from threading import Thread
    from opendirector.application.library.linked_changes import StorageChange
    from opendirector.application.library.linked_imports import LinkedImports
    from opendirector.infrastructure.linked_bindings import MediaBindings

    store, session, cmd, record, _ = linked
    pid = cmd.projectId
    bindings = store.media_bindings = MediaBindings(store, tmp_path / 'profile')
    source = tmp_path / 'frame.png'
    with bindings.registration(cmd, record, source):
        from opendirector.application.library.creation_assets import CreationAssets
        assert CreationAssets(store).register_linked(cmd, record, session=session).status == 'applied'
        assert bindings.activate(pid, cmd.commandId)
    asset, = store.snapshot(pid).assets
    imports = LinkedImports(store, lambda _: None)
    paused, release = Event(), Event()
    original_consolidate = imports.changes.operations.consolidate

    def held_consolidate(*args, **kwargs):
        paused.set()
        assert release.wait(5)
        return original_consolidate(*args, **kwargs)

    monkeypatch.setattr(imports.changes.operations, 'consolidate', held_consolidate)
    imports.changes.submit(pid, session, StorageChange(asset.id, cmd.commandId, 1, uuid4()))
    assert paused.wait(5)
    assert imports.preparing_count() == 1
    closer = Thread(target=imports.close)
    closer.start()
    closer.join(timeout=0.1)
    assert closer.is_alive()
    release.set()
    closer.join(timeout=5)
    assert not closer.is_alive()
    assert imports.preparing_count() == 0
