"""Legacy workspace upgrade evidence using actual project commits and media bytes."""

import json
import os
import shutil
import subprocess
import sys
import time
from threading import Event
from uuid import uuid4

from filelock import FileLock
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from typer.testing import CliRunner

from opendirector.cli import app as cli
from opendirector.domain.creation.commands import parse_command
from opendirector.infrastructure.app_settings import AppSettings
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.legacy_migration import LegacyMigration, MigrationProblem
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.infrastructure.server_discovery import workspace_server_url
from project_paths import project_dir
from opendirector.installation import data_root, legacy_workspace
from opendirector_api.legacy_migration import DesktopMigration
from opendirector_api.main import create_app

from test_creation_assembly import editor, upload_source
from test_creation_canvas_service import send

pytestmark = [pytest.mark.cpu, pytest.mark.merge]


def new_project(projects, name, key=None):
    key = key or uuid4()
    assert projects.execute(parse_command(dict(type='project.create', projectId=key, commandId=uuid4(),
                                               payload={'name': name}))).status == 'applied'
    return key


def rename(projects, key, name):
    before = projects.snapshot(key).project
    assert projects.execute(parse_command(dict(type='project.rename', projectId=key, commandId=uuid4(),
        expectedVersions=[dict(objectType='project', id=key, revision=before.revision)],
        payload={'name': name}))).status == 'applied'


@pytest.fixture
def workspaces(tmp_path, monkeypatch):
    for key in ('OPENDIRECTOR_ROOT', 'OPENDIRECTOR_DESKTOP_DATA', 'OPENDIRECTOR_API_URL',
                'OPENDIRECTOR_AGENT_SOCKET', 'OPENDIRECTOR_AGENT_HOST'):
        monkeypatch.delenv(key, raising=False)
    for key in ('HOME', 'USERPROFILE'):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'AppData'))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdg'))
    return legacy_workspace(), data_root()


def test_detection_does_not_create_destination_and_honors_overrides(workspaces, monkeypatch, tmp_path):
    source, target = workspaces
    migration = LegacyMigration(target, source)
    assert migration.detect()['total'] == 0
    assert not target.exists()
    old = CreationProjects(LocalProjects(source))
    new_project(old, 'Legacy')
    source_lock = old.state_dir / 'catalog.lock'
    lock_before = source_lock.stat()
    preview = migration.detect()
    assert preview['total'] == 1 and preview['bytes'] > 0 and preview['freeBytes'] > 0
    assert not target.exists()
    assert source_lock.stat().st_mtime_ns == lock_before.st_mtime_ns
    isolated = tmp_path / 'isolated'
    monkeypatch.setenv('OPENDIRECTOR_DESKTOP_DATA', str(isolated))
    assert data_root() == isolated / 'workspace'
    assert legacy_workspace() is None
    monkeypatch.setenv('OPENDIRECTOR_ROOT', '~/explicit')
    assert data_root() == tmp_path / 'explicit'
    assert legacy_workspace() is None


def test_legacy_config_loads_without_modifying_originals(workspaces):
    source, target = workspaces
    old = ModelConfigs(source)
    model = old.save('image', 'https://example.test/v1', 'old-model', 'fixture-key')
    settings = AppSettings(source)
    settings.update({'removeWatermark': True})
    before = old.path.read_bytes(), settings.path.read_bytes(), old.path.stat().st_ctime_ns
    new = ModelConfigs(target)
    assert new.resolve(model['id'], 'image')['apiKey'] == 'fixture-key'
    assert AppSettings(target).get()['removeWatermark'] is True
    assert not new.path.exists()
    new.delete(model['id'])
    assert new.list() == []
    assert (old.path.read_bytes(), settings.path.read_bytes(), old.path.stat().st_ctime_ns) == before


def test_copies_an_editable_media_project_and_keeps_old_history_and_conversation(workspaces, tmp_path):
    source, target = workspaces
    old = CreationProjects(LocalProjects(source))
    key, session = new_project(old, 'Video project'), str(uuid4())
    old.open(key, session)
    context = (old, key, session)
    item, asset = upload_source(context, tmp_path, 'video')
    document = editor(context, 'timeline', asset, item)
    assert send(old, key, 'timeline.create', session=session, document=document, itemId=uuid4(),
                title='Editable timeline', position={'x': 10, 'y': 10}).status == 'applied'
    path = project_dir(old, key)
    (path / 'agent-runs').mkdir()
    (path / 'agent-runs' / 'conversation.json').write_text('{"messages":[]}', encoding='utf-8')
    old.local.release(session)
    previous = old.snapshot(key)
    migration = LegacyMigration(target, source)
    result = migration.run(stop=Event(), report=lambda _: None)
    assert result['results'][0]['status'] == 'copied', result
    current = CreationProjects(LocalProjects(target))
    assert project_dir(current, key) == current.root / str(key)
    assert current.snapshot(key) == previous
    assert current.records(key) == old.records(key)
    assert (project_dir(current, key) / 'agent-runs' / 'conversation.json').read_bytes() == (path / 'agent-runs' / 'conversation.json').read_bytes()
    with TestClient(create_app(current.local)) as client:
        response = client.get(f'/api/creation/projects/{key}/assets/{asset.id}/content',
                              headers={'X-OpenDirector-Request': '1', 'Range': 'bytes=0-127'})
    assert response.status_code == 206
    assert response.content == (path / asset.path).read_bytes()[:128]
    rename(current, key, 'Edited after migration')
    assert migration.detect()['total'] == 0
    assert current.snapshot(key).project.name == 'Edited after migration'
    assert old.snapshot(key).project.name == 'Video project'


def test_reuses_identical_projects_renames_distinct_ids_and_preserves_diverged_ids(workspaces):
    source, target = workspaces
    old = CreationProjects(LocalProjects(source))
    new = CreationProjects(LocalProjects(target))
    same, diverged, duplicate_name = [new_project(old, name) for name in ('Same', 'Forked', 'Shared name')]
    for pid in (same, diverged):
        src = project_dir(old, pid)
        shutil.copytree(src, new.root / src.name)
    rename(new, diverged, 'Newer edit')
    existing = new_project(new, 'Shared name')

    result = LegacyMigration(target, source).run(stop=Event(), report=lambda _: None)
    outcomes = {row['id']: row for row in result['results']}
    assert outcomes[str(same)]['status'] == 'reused'
    assert outcomes[str(diverged)]['reason'] == 'diverged'
    renamed = outcomes[str(duplicate_name)]
    assert renamed['status'] == 'renamed'
    assert new.snapshot(duplicate_name).project.name == renamed['targetName']
    assert new.records(duplicate_name)[0].command.type == 'project.rename'
    assert new.snapshot(diverged).project.name == 'Newer edit'
    assert new.snapshot(existing).project.name == 'Shared name'
    assert old.snapshot(duplicate_name).project.name == 'Shared name'


def test_source_activity_blocks_start_and_bad_project_does_not_stop_others(workspaces):
    source, target = workspaces
    old = CreationProjects(LocalProjects(source))
    bad = new_project(old, 'Broken')
    good = new_project(old, 'Good')
    journal = old.intents
    journal.mkdir(exist_ok=True)
    (journal / f'{bad}.json').write_text('{}', encoding='utf-8')
    migration = LegacyMigration(target, source)
    with FileLock(old.state_dir / 'catalog.lock'):
        assert migration.detect()['blocker'] == 'source_busy'
        with pytest.raises(MigrationProblem, match='source_busy'):
            migration.run(stop=Event(), report=lambda _: None)
    assert not target.exists()
    result = migration.run(stop=Event(), report=lambda _: None)
    assert {row['id']: row['status'] for row in result['results']} == {str(bad): 'skipped', str(good): 'copied'}


def test_pause_and_publish_receipt_recovery_keep_newer_target_edits(workspaces):
    source, target = workspaces
    old = CreationProjects(LocalProjects(source))
    second = new_project(old, 'A second')
    first = new_project(old, 'Z preferred')
    migration = LegacyMigration(target, source)
    stop = Event()

    def pause(value):
        if value['current'] == 'A second':
            stop.set()

    result = migration.run(stop=stop, report=pause, preferred=str(first))
    assert result['phase'] == 'paused'
    assert result['results'][0]['id'] == str(first)
    assert not (target / 'projects' / 'A second').exists()
    assert migration.detect()['interrupted']
    (migration.state / f'{first}.json').unlink()
    new = CreationProjects(LocalProjects(target))
    rename(new, first, 'Z newer edit')
    stale = migration.staging / str(second)
    stale.mkdir()
    (stale / 'partial').write_bytes(b'partial copy')
    result = migration.run(stop=Event(), report=lambda _: None)
    assert [(row['id'], row['status']) for row in result['results']] == [(str(second), 'copied')]
    assert not stale.exists()
    assert new.snapshot(first).project.name == 'Z newer edit'
    assert migration.detect()['total'] == 0


def test_cli_uses_discovery_and_requires_explicit_confirmation(workspaces):
    source, target = workspaces
    old = CreationProjects(LocalProjects(source))
    new_project(old, 'CLI project')
    runner = CliRunner()
    result = runner.invoke(cli, ['migration', 'detect'])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)['total'] == 1
    assert runner.invoke(cli, ['migration', 'run']).exit_code != 0
    assert not target.exists()
    result = runner.invoke(cli, ['migration', 'run', '--yes'])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)['results'][0]['status'] == 'copied'
    discovery = target / '.opendirector' / 'server.json'
    discovery.write_text(json.dumps(dict(version=1, mode='desktop', url='http://127.0.0.1:18123',
                                         workspace=str(target), pid=os.getpid())), encoding='utf-8')
    assert workspace_server_url() == 'http://127.0.0.1:18123'


def test_host_detection_requires_the_desktop_confirmation_channel(workspaces):
    source, target = workspaces
    old = CreationProjects(LocalProjects(source))
    new_project(old, 'Private project')
    wrapper = FastAPI()
    router = DesktopMigration(target, source, 'fixture-token')
    wrapper.include_router(router.routes())
    with TestClient(wrapper) as client:
        assert client.get('/api/desktop/legacy-migration').status_code == 404
        assert client.post('/api/desktop/legacy-migration/start', json={}).status_code == 404
        authorized = client.get('/api/desktop/legacy-migration', headers={'X-OpenDirector-Migration': 'fixture-token'})
        assert authorized.json()['total'] == 1
        assert not target.exists()

@pytest.mark.parametrize('scope', ['workspace', 'project'])
@pytest.mark.parametrize(('detail', 'code'), [
    ('unsupported_file', 'unsupported_file'),
    ('Could not access /private/legacy/fixture-project.json', 'unexpected'),
])
def test_desktop_detection_returns_only_public_error_codes(workspaces, monkeypatch, scope, detail, code):
    source, target = workspaces
    new_project(CreationProjects(LocalProjects(source)), 'Legacy fixture')
    desktop = DesktopMigration(target, source, 'fixture-token')

    def fail(*args, **kwargs):
        raise MigrationProblem(detail)

    if scope == 'workspace':
        monkeypatch.setattr(desktop.service, '_inventory', fail)
    else:
        monkeypatch.setattr('opendirector.infrastructure.legacy_migration._tree', fail)
    wrapper = FastAPI()
    wrapper.include_router(desktop.routes())
    with TestClient(wrapper) as client:
        response = client.get('/api/desktop/legacy-migration', headers={'X-OpenDirector-Migration': 'fixture-token'})
    assert response.is_success
    detection = response.json()
    if scope == 'workspace':
        assert detection == {'enabled': True, 'error': code}
    else:
        assert detection['issues'] == [{'name': 'Legacy fixture', 'reason': code}]
    assert not target.exists()


def test_cli_migration_reports_public_error_code(workspaces, monkeypatch):
    def fail(self, **kwargs):
        raise MigrationProblem('Could not access /private/legacy/fixture-project.json')

    monkeypatch.setattr(LegacyMigration, 'run', fail)
    result = CliRunner().invoke(cli, ['migration', 'run', '--yes'])
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {'code': 'unexpected'}


@pytest.mark.parametrize('checkpoint', ['copy', 'publish'])
def test_real_process_kill_recovers_per_project_checkpoint(workspaces, tmp_path, checkpoint):
    source, target = workspaces
    old = CreationProjects(LocalProjects(source))
    key = new_project(old, 'Original')
    code = """
import sys
from pathlib import Path
from threading import Event
from opendirector.infrastructure.legacy_migration import LegacyMigration
from opendirector.wiring import configure_runtime

configure_runtime()
path = Path(sys.argv[3])
checkpoint = sys.argv[4]

def wait_for_kill():
    path.touch()
    Event().wait(20)
    raise RuntimeError('Test did not kill the migration')

class InterruptedMigration(LegacyMigration):
    def _copy(self, source, stage, tree, stop):
        files = super()._copy(source, stage, tree, stop)
        if checkpoint == 'copy':
            wait_for_kill()
        return files

    def _save_receipt(self, entry, status, name):
        if checkpoint == 'publish':
            wait_for_kill()
        return super()._save_receipt(entry, status, name)

InterruptedMigration(Path(sys.argv[2]), Path(sys.argv[1])).run(stop=Event(), report=lambda value: None)
"""
    signal = tmp_path / 'checkpoint'
    child = subprocess.Popen([sys.executable, '-c', code, str(source), str(target), str(signal), checkpoint],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 10
        while not signal.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.025)
        if not signal.exists():
            child.kill()
            _, error = child.communicate(timeout=3)
            pytest.fail(f'Child did not reach {checkpoint}: {error}')
        child.kill()
        child.communicate(timeout=3)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=3)

    migration = LegacyMigration(target, source)
    current = CreationProjects(LocalProjects(target))
    if checkpoint == 'publish':
        rename(current, key, 'New edit')
        assert migration.detect()['total'] == 0
        assert current.snapshot(key).project.name == 'New edit'
    else:
        detection = migration.detect()
        assert detection['total'] == 1 and detection['interrupted']
        assert not (target / 'projects' / 'Original').exists()
        result = migration.run(stop=Event(), report=lambda _: None)
        assert result['results'][0]['status'] == 'copied'
        assert current.snapshot(key) == old.snapshot(key)


@pytest.mark.parametrize('with_project', [True, False], ids=['published-project', 'settings-only'])
def test_incomplete_settings_are_discoverable_and_retryable_after_restart(workspaces, with_project):
    source, target = workspaces
    settings = AppSettings(source)
    settings.path.write_text('invalid fixture settings', encoding='utf-8')
    original = CreationProjects(LocalProjects(source))
    key = new_project(original, 'Legacy project') if with_project else None

    initial = LegacyMigration(target, source)
    detection = initial.detect()
    assert not target.exists()
    first = initial.run(stop=Event(), report=lambda _: None)
    assert first['settingsReason'] == 'invalid_project'
    assert [item['status'] for item in first['results']] == (['copied'] if with_project else [])

    current = CreationProjects(LocalProjects(target))
    if with_project:
        rename(current, key, 'Edited after migration')

    restarted = LegacyMigration(target, source)
    pending = restarted.detect()
    assert pending['total'] == 0
    assert pending['settingsPending'] is True
    assert detection['settingsPending'] is True

    settings.path.write_text('{"version":1,"removeWatermark":true}', encoding='utf-8')
    paused = Event()
    paused.set()
    assert restarted.run(stop=paused, report=lambda _: None)['phase'] == 'paused'
    assert restarted.detect()['settingsPending'] is True
    retry = restarted.run(stop=Event(), report=lambda _: None)
    assert retry['results'] == []
    assert retry['settingsReason'] is None
    assert AppSettings(target).get()['removeWatermark'] is True
    assert LegacyMigration(target, source).detect()['settingsPending'] is False
    if with_project:
        assert current.snapshot(key).project.name == 'Edited after migration'
    assert not (target / 'projects' / 'Legacy project').exists()


def test_adopts_missing_models_without_overwriting_unified_credentials(workspaces):
    source, target = workspaces
    old = ModelConfigs(source)
    legacy = old.save('image', 'https://example.test/v1', 'legacy-model', 'legacy-fixture-key')
    AppSettings(source).update({'removeWatermark': True})
    new = ModelConfigs(target)
    present = new.save('image', 'https://example.test/v1', 'unified-model', 'unified-fixture-key')
    projects = CreationProjects(LocalProjects(source))
    new_project(projects, 'Configured')
    result = LegacyMigration(target, source).run(stop=Event(), report=lambda _: None)
    assert not result['settingsReason']
    assert {row['id'] for row in new.list()} == {legacy['id'], present['id']}
    assert new.resolve(legacy['id'], 'image')['apiKey'] == 'legacy-fixture-key'
    assert new.resolve(present['id'], 'image')['apiKey'] == 'unified-fixture-key'
    assert AppSettings(target).path.exists()
    assert AppSettings(target).get()['removeWatermark'] is True


@pytest.mark.requires_posix
def test_preserves_agent_workspace_links_without_following_them(workspaces, tmp_path):
    source, target = workspaces
    old = CreationProjects(LocalProjects(source))
    work_pid = new_project(old, 'Agent work')
    unsafe_pid = new_project(old, 'Unsafe asset link')
    work_dir = project_dir(old, work_pid)
    run = work_dir / 'agent-runs' / str(uuid4()) / 'work'
    run.mkdir(parents=True)
    external = tmp_path / 'external-data'
    external.mkdir()
    (external / 'large.bin').write_bytes(b'*' * 500_000)
    (run / 'interpreter').symlink_to(external, target_is_directory=True)
    script = run / 'script'
    script.write_text('#!/bin/sh\n', encoding='utf-8')
    script.chmod(0o700)
    (project_dir(old, unsafe_pid) / 'assets').symlink_to(external, target_is_directory=True)

    migration = LegacyMigration(target, source)
    preview = migration.detect()
    assert preview['bytes'] < 500_000
    assert preview['issues'] == [{'name': 'Unsafe asset link', 'reason': 'unsupported_file'}]
    result = migration.run(stop=Event(), report=lambda _: None)
    assert [row['status'] for row in result['results']] == ['copied', 'failed']
    copied = project_dir(target, work_pid) / run.relative_to(work_dir) / 'interpreter'
    assert copied.is_symlink() and os.readlink(copied) == str(external)
    assert (copied.parent / 'script').stat().st_mode & 0o777 == 0o700


def test_disk_preflight_only_blocks_when_no_project_can_fit(workspaces, monkeypatch):
    source, target = workspaces
    old = CreationProjects(LocalProjects(source))
    large = new_project(old, 'Large')
    small = new_project(old, 'Small')
    (project_dir(old, large) / 'extra-data').write_bytes(b'x' * 50_000)
    migration = LegacyMigration(target, source)
    monkeypatch.setattr(migration, '_available', lambda: 4_000)
    preview = migration.detect()
    assert preview['blocker'] is None and preview['partialSpace']
    result = migration.run(stop=Event(), report=lambda _: None)
    assert [(row['id'], row['status']) for row in result['results']] == [
        (str(large), 'skipped'), (str(small), 'copied')]
    assert migration.detect()['blocker'] == 'disk_space'


@pytest.mark.parametrize('custom', [False, True])
def test_cli_workspace_does_not_fall_back_to_another_host(workspaces, monkeypatch, tmp_path, custom):
    if custom:
        monkeypatch.setenv('OPENDIRECTOR_ROOT', str(tmp_path / 'custom'))
    runner = CliRunner()
    result = runner.invoke(cli, ['project', 'list'])
    assert result.exit_code != 0
    assert getattr(result.exception, 'code', None) == 'workspace_server_unavailable'


def test_dead_desktop_discovery_releases_only_orphaned_persistent_leases(workspaces, monkeypatch):
    source, target = workspaces
    old = CreationProjects(LocalProjects(source))
    obsolete = new_project(old, 'Orphan desktop lease')
    active = new_project(old, 'Finite edit lease')
    old.open(obsolete, str(uuid4()), persistent=True)
    old.open(active, str(uuid4()))
    migration = LegacyMigration(target, source)
    assert {item['reason'] for item in migration.detect()['issues']} == {'source_session', 'source_busy'}
    discovery = old.state_dir / 'server.json'
    discovery.write_text(json.dumps(dict(version=1, mode='desktop', workspace=str(source), pid=12345)),
                         encoding='utf-8')
    monkeypatch.setattr('opendirector.infrastructure.legacy_migration.pid_alive', lambda _: False)
    result = migration.run(stop=Event(), report=lambda _: None)
    by_id = {entry['id']: entry for entry in result['results']}
    assert by_id[str(obsolete)]['status'] == 'copied'
    assert by_id[str(active)]['reason'] == 'source_busy'
    assert discovery.is_file()


def test_cli_discovers_a_standalone_api_only_in_its_workspace(workspaces, monkeypatch, tmp_path):
    default = workspaces[1]
    custom = tmp_path / 'Standalone profile'
    env = {**os.environ, 'OPENDIRECTOR_ROOT': str(custom)}
    process = subprocess.Popen([sys.executable, '-m', 'opendirector_api.server', '--port', '0'],
                               env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        path = custom / '.opendirector' / 'server.json'
        deadline = time.monotonic() + 12
        while not path.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert path.is_file(), 'Standalone API did not publish a discovery record'
        discovery = json.loads(path.read_text(encoding='utf-8'))
        assert discovery['mode'] == 'api' and discovery['pid'] == process.pid
        assert discovery['workspace'] == str(custom)
        assert data_root() == default and workspace_server_url() is None
        monkeypatch.setenv('OPENDIRECTOR_ROOT', str(custom))
        assert workspace_server_url() == discovery['url']
        result = CliRunner().invoke(cli, ['project', 'list'])
        assert result.exit_code == 0, result.exception
        assert json.loads(result.stdout)['projects'] == []
    finally:
        process.terminate()
        _, stderr = process.communicate(timeout=10)
    assert workspace_server_url() is None, stderr
    if os.name == 'posix':
        assert not path.exists(), stderr
