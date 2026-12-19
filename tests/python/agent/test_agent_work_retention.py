from fastapi.testclient import TestClient
import json
import logging
import os
import shutil
import stat
from pathlib import Path
from uuid import uuid4

import pytest

from opendirector.agent.context import RunContext
from opendirector.infrastructure import agent_work
from opendirector.infrastructure.agent_work import prune_all, prune_work, remove_project_work
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api.main import create_app


pytestmark = pytest.mark.cpu


def touch(path, stamp):
    os.utime(path, (stamp, stamp))


def make_project(root, name, project_id):
    project = root / name
    project.mkdir(parents=True)
    (project / 'project.json').write_text(json.dumps({'id': str(project_id), 'name': name}), encoding='utf-8')
    return project


def make_turn(project, scope, index, *, old_layout=False):
    turn = uuid4()
    root = (project / 'agent-runs' if old_layout else scope) / str(turn)
    work = root / 'work'
    work.mkdir(parents=True)
    (work / 'artifact.bin').write_bytes(b'x' * 100)
    runs = project / 'agent-runs'
    runs.mkdir(parents=True, exist_ok=True)
    trace = runs / f'{turn}.pi.jsonl'
    trace.write_text('{}', encoding='utf-8')
    timing = runs / 'timing' / f'{turn}.json'
    timing.parent.mkdir(exist_ok=True)
    timing.write_text('{}', encoding='utf-8')
    stamp = 1_700_000_000 + index
    for path in (root, work, trace, timing):
        touch(path, stamp)
    return turn


def reference(project, turn):
    folder = project / 'agent-runs' / 'pi-sessions' / str(uuid4())
    folder.mkdir(parents=True)
    (folder / 'session.json').write_text(json.dumps({
        'sessionId': 'owned', 'selection': {}, 'messages': 2, 'workTurnId': str(turn)}), encoding='utf-8')


def test_prune_keeps_the_newest_turns_and_session_references(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', '工程', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index) for index in range(25)]
    reference(project, turns[0])
    runs = project / 'agent-runs'
    facts = {runs / 'conversation.json': '{"messages": []}',
             runs / 'decisions.json': '{"decisions": []}',
             project / 'assets' / 'clip.mp4': 'registered'}
    for path, value in facts.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding='utf-8')

    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 4
    assert stats['freedBytes'] >= 400
    assert (scope / str(turns[0]) / 'work').is_dir()
    for turn in turns[1:5]:
        assert not (scope / str(turn)).exists()
        assert not (runs / f'{turn}.pi.jsonl').exists()
        assert not (runs / 'timing' / f'{turn}.json').exists()
    for turn in turns[5:]:
        assert (scope / str(turn) / 'work').is_dir()
        assert (runs / f'{turn}.pi.jsonl').is_file()
        assert (runs / 'timing' / f'{turn}.json').is_file()
    for path, value in facts.items():
        assert path.read_text(encoding='utf-8') == value
    state = json.loads((scope / 'prune-state.json').read_text(encoding='utf-8'))
    assert (state['removedTurns'], state['project']) == (4, project.name)


def test_prune_reclaims_the_legacy_project_layout(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'legacy', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index, old_layout=True) for index in range(25)]
    reference(project, turns[0])

    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 4
    assert (project / 'agent-runs' / str(turns[0]) / 'work').is_dir()
    assert not (project / 'agent-runs' / str(turns[1])).exists()
    assert (project / 'agent-runs' / str(turns[24]) / 'work').is_dir()
    assert not (scope / str(turns[24])).exists()


def test_prune_reclaims_orphan_runtime_turns(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'orphan', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = []
    for index in range(22):
        turn = uuid4()
        work = scope / str(turn) / 'work'
        work.mkdir(parents=True)
        (work / 'artifact.bin').write_bytes(b'x' * 100)
        stamp = 1_700_000_000 + index
        for path in (scope / str(turn), work):
            touch(path, stamp)
        turns.append(turn)

    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 2
    assert stats['retainedTurns'] == 20
    assert sorted(path.name for path in scope.iterdir() if path.is_dir()) == sorted(str(turn) for turn in turns[2:])


def test_prune_ignores_linked_runs_directory(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'linked-runs', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    outside = tmp_path / 'outside'
    outside.mkdir()
    turns = []
    for index in range(21):
        turn = uuid4()
        work = scope / str(turn) / 'work'
        work.mkdir(parents=True)
        (work / 'artifact.bin').write_bytes(b'x' * 10)
        trace = outside / f'{turn}.pi.jsonl'
        trace.write_text('{}', encoding='utf-8')
        stamp = 1_700_000_000 + index
        for path in (scope / str(turn), work, trace):
            touch(path, stamp)
        turns.append(turn)
    try:
        (project / 'agent-runs').symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('directory symlinks are unavailable')

    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 1
    assert not (scope / str(turns[0])).exists()
    assert all((outside / f'{turn}.pi.jsonl').is_file() for turn in turns)


def test_prune_ignores_linked_timing_directory(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'linked-timing', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    (project / 'agent-runs').mkdir()
    outside = tmp_path / 'outside-timing'
    outside.mkdir()
    turns = []
    for index in range(21):
        turn = uuid4()
        work = scope / str(turn) / 'work'
        work.mkdir(parents=True)
        (work / 'artifact.bin').write_bytes(b'x' * 10)
        timing = outside / f'{turn}.json'
        timing.write_text('{}', encoding='utf-8')
        stamp = 1_700_000_000 + index
        for path in (scope / str(turn), work, timing):
            touch(path, stamp)
        turns.append(turn)
    try:
        (project / 'agent-runs' / 'timing').symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('directory symlinks are unavailable')

    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 1
    assert not (scope / str(turns[0])).exists()
    assert all((outside / f'{turn}.json').is_file() for turn in turns)


def test_prune_does_not_trust_linked_session_directory(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'linked-sessions', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index) for index in range(21)]
    outside = tmp_path / 'outside-sessions' / 'pi-sessions' / str(uuid4())
    outside.mkdir(parents=True)
    (outside / 'session.json').write_text(json.dumps({
        'sessionId': 'owned', 'selection': {}, 'messages': 2, 'workTurnId': str(turns[0])}), encoding='utf-8')
    try:
        (project / 'agent-runs' / 'pi-sessions').symlink_to(outside.parent, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('directory symlinks are unavailable')

    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 1
    assert not (scope / str(turns[0])).exists()


@pytest.mark.parametrize('failure', ['parse', 'io'])
def test_prune_skips_when_a_session_reference_cannot_be_read(tmp_path, monkeypatch, failure):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'unreadable', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index) for index in range(21)]
    folder = project / 'agent-runs' / 'pi-sessions' / str(uuid4())
    folder.mkdir(parents=True)
    file = folder / 'session.json'
    if failure == 'parse':
        file.write_text('{broken', encoding='utf-8')
    else:
        file.write_text(json.dumps({'workTurnId': str(turns[0])}), encoding='utf-8')
        real_read_text = Path.read_text

        def read_text(path, *args, **kwargs):
            if path == file:
                raise PermissionError(str(path))
            return real_read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, 'read_text', read_text)

    stats = prune_work(project, scope, keep=20)

    assert stats['skipped'] is True
    assert stats['removedTurns'] == 0
    assert (scope / str(turns[0]) / 'work').is_dir()
    assert not (scope / 'prune-state.json').exists()


def test_prune_all_skips_linked_project_directories(tmp_path):
    projects = tmp_path / 'projects'
    projects.mkdir()
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    project_id = uuid4()
    real = make_project(tmp_path / 'elsewhere', 'real', project_id)
    for index in range(22):
        make_turn(real, runtime_root / str(project_id), index)
    try:
        (projects / 'linked').symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('directory symlinks are unavailable')

    summary = prune_all(projects, runtime_root, keep=20)

    assert summary['projects'] == 0
    assert summary['removedTurns'] == 0
    assert len([path for path in (runtime_root / str(project_id)).iterdir() if path.is_dir()]) == 22


def test_prune_all_reclaims_runtime_only_projects(tmp_path):
    projects = tmp_path / 'projects'
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    project_id = uuid4()
    make_project(projects, 'runtime-only', project_id)
    scope = runtime_root / str(project_id)
    for index in range(22):
        turn = uuid4()
        work = scope / str(turn) / 'work'
        work.mkdir(parents=True)
        (work / 'artifact.bin').write_bytes(b'x' * 10)
        stamp = 1_700_000_000 + index
        for path in (scope / str(turn), work):
            touch(path, stamp)

    summary = prune_all(projects, runtime_root, keep=20)

    assert summary['projects'] == 1
    assert summary['removedTurns'] == 2
    assert len([path for path in scope.iterdir() if path.is_dir()]) == 20


def test_prune_all_survives_non_object_session_json(tmp_path):
    projects = tmp_path / 'projects'
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    project_id = uuid4()
    project = make_project(projects, 'broken', project_id)
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index) for index in range(22)]
    for value in ('[]', 'null', '"text"'):
        folder = project / 'agent-runs' / 'pi-sessions' / str(uuid4())
        folder.mkdir(parents=True)
        (folder / 'session.json').write_text(value, encoding='utf-8')
    healthy_id = uuid4()
    healthy = make_project(projects, 'healthy', healthy_id)
    healthy_scope = runtime_root / str(healthy_id)
    for index in range(22):
        make_turn(healthy, healthy_scope, index)

    summary = prune_all(projects, runtime_root, keep=20)

    assert summary['projects'] == 1
    assert summary['removedTurns'] == 2
    assert not (scope / 'prune-state.json').exists()
    for turn in turns:
        assert (scope / str(turn) / 'work').is_dir()
    assert len([path for path in healthy_scope.iterdir() if path.is_dir()]) == 20
    assert (healthy_scope / 'prune-state.json').is_file()


def test_prune_skips_project_with_non_object_session_record(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', '工程', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index) for index in range(22)]
    folder = project / 'agent-runs' / 'pi-sessions' / str(uuid4())
    folder.mkdir(parents=True)
    (folder / 'session.json').write_text('[]', encoding='utf-8')

    stats = prune_work(project, scope, keep=20)

    assert stats['skipped'] is True
    assert stats['removedTurns'] == 0
    assert not (scope / 'prune-state.json').exists()
    for turn in turns:
        assert (scope / str(turn) / 'work').is_dir()
        assert (project / 'agent-runs' / f'{turn}.pi.jsonl').is_file()
        assert (project / 'agent-runs' / 'timing' / f'{turn}.json').is_file()


def test_prune_all_covers_every_project(tmp_path):
    projects = tmp_path / 'projects'
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    for name in ('one', 'two'):
        project_id = uuid4()
        project = make_project(projects, name, project_id)
        scope = runtime_root / str(project_id)
        for index in range(22):
            make_turn(project, scope, index)

    summary = prune_all(projects, runtime_root, keep=20)

    assert summary['projects'] == 2
    assert summary['removedTurns'] == 4
    assert summary['freedBytes'] >= 400


def test_prune_all_skips_duplicate_project_ids(tmp_path):
    projects = tmp_path / 'projects'
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    project_id = uuid4()
    for name in ('one', 'two'):
        project = make_project(projects, name, project_id)
        for index in range(22):
            make_turn(project, runtime_root / str(project_id), index)

    summary = prune_all(projects, runtime_root, keep=20)

    assert summary['projects'] == 0
    assert summary['removedTurns'] == 0
    assert len([path for path in (runtime_root / str(project_id)).iterdir() if path.is_dir()]) == 44


def test_prune_all_skips_duplicates_with_partial_project_traces(tmp_path):
    projects = tmp_path / 'projects'
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    project_id = uuid4()
    traced = make_project(projects, 'one', project_id)
    make_project(projects, 'two', project_id)
    scope = runtime_root / str(project_id)
    for index in range(22):
        make_turn(traced, scope, index)

    summary = prune_all(projects, runtime_root, keep=20)

    assert summary['projects'] == 0
    assert summary['removedTurns'] == 0
    assert len([path for path in scope.iterdir() if path.is_dir()]) == 22


def test_startup_prunes_every_project(tmp_path):
    store = LocalProjects(tmp_path)
    project_id = uuid4()
    project = make_project(store.root, '工程', project_id)
    runtime_root = store.state_dir / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index) for index in range(22)]

    with TestClient(create_app(store)):
        pass

    kept = sorted(path.name for path in scope.iterdir() if path.is_dir())
    assert kept == sorted(str(turn) for turn in turns[2:])
    state = json.loads((runtime_root / 'prune-state.json').read_text(encoding='utf-8'))
    assert (state['projects'], state['removedTurns']) == (1, 2)


def test_removing_a_project_drops_only_its_runtime_scope(tmp_path):
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    removed_id, kept_id = uuid4(), uuid4()
    make_turn(tmp_path / 'projects' / 'gone', runtime_root / str(removed_id), 0)
    kept = make_turn(tmp_path / 'projects' / 'kept', runtime_root / str(kept_id), 1)

    remove_project_work(runtime_root, removed_id)

    assert not (runtime_root / str(removed_id)).exists()
    assert (runtime_root / str(kept_id) / str(kept) / 'work').is_dir()


def test_failed_runtime_scope_removal_is_retried_at_startup(tmp_path, monkeypatch):
    projects = tmp_path / 'projects'
    projects.mkdir()
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    project_id = uuid4()
    work = runtime_root / str(project_id) / str(uuid4()) / 'work'
    work.mkdir(parents=True)
    (work / 'keep.txt').write_text('keep', encoding='utf-8')
    scope = runtime_root / str(project_id)
    original_delete = agent_work._delete

    def refuse_scope(path):
        if path == scope:
            raise PermissionError(str(path))
        return original_delete(path)

    monkeypatch.setattr(agent_work, '_delete', refuse_scope)
    remove_project_work(runtime_root, project_id)

    assert scope.is_dir()
    pending_file = runtime_root / 'pending-removals.json'
    assert json.loads(pending_file.read_text(encoding='utf-8')) == {'projects': [str(project_id)]}
    summary = prune_all(projects, runtime_root)
    assert (summary['removedProjects'], summary['pendingProjects']) == (0, 1)
    assert scope.is_dir() and pending_file.is_file()

    monkeypatch.setattr(agent_work, '_delete', original_delete)
    summary = prune_all(projects, runtime_root)
    assert (summary['removedProjects'], summary['pendingProjects']) == (1, 0)
    assert not scope.exists()
    assert not pending_file.exists()


def test_pending_runtime_removal_preserves_a_live_project_scope(tmp_path):
    projects = tmp_path / 'projects'
    project_id = uuid4()
    project = make_project(projects, 'live', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turn = make_turn(project, scope, 0)
    runtime_root.mkdir(parents=True, exist_ok=True)
    pending_file = runtime_root / 'pending-removals.json'
    pending_file.write_text(json.dumps({'projects': [str(project_id)]}), encoding='utf-8')

    summary = prune_all(projects, runtime_root)

    assert (summary['removedProjects'], summary['pendingProjects']) == (0, 0)
    assert (scope / str(turn) / 'work').is_dir()
    assert not pending_file.exists()


def test_prune_all_logs_project_failure_and_continues(tmp_path, monkeypatch, caplog):
    projects = tmp_path / 'projects'
    make_project(projects, 'broken', uuid4())
    runtime_root = tmp_path / '.opendirector' / 'agent-work'

    def fail(project, scope, *, keep=20, protected=None):
        raise PermissionError(str(project))

    monkeypatch.setattr(agent_work, 'prune_work', fail)
    with caplog.at_level(logging.ERROR, logger='opendirector.infrastructure.agent_work'):
        summary = prune_all(projects, runtime_root)

    assert summary['projects'] == 0
    assert any('agent.work.prune.failed' in record.getMessage() and 'broken' in record.getMessage()
               for record in caplog.records)


def test_failed_pending_removal_write_is_logged(tmp_path, monkeypatch, caplog):
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    project_id = uuid4()
    work = runtime_root / str(project_id) / str(uuid4()) / 'work'
    work.mkdir(parents=True)
    scope = runtime_root / str(project_id)
    original_delete = agent_work._delete

    def refuse_scope(path):
        if path == scope:
            raise PermissionError(str(path))
        return original_delete(path)

    def refuse_pending(root, projects):
        raise OSError('disk full')

    monkeypatch.setattr(agent_work, '_delete', refuse_scope)
    monkeypatch.setattr(agent_work, '_write_pending', refuse_pending)
    with caplog.at_level(logging.ERROR, logger='opendirector.infrastructure.agent_work'):
        remove_project_work(runtime_root, project_id)

    assert scope.is_dir()
    assert any('agent.work.pending.write.failed' in record.getMessage() for record in caplog.records)


def test_failed_scope_link_check_persists_pending_removal(tmp_path, monkeypatch, caplog):
    projects = tmp_path / 'projects'
    projects.mkdir()
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    project_id = uuid4()
    scope = runtime_root / str(project_id)
    work = scope / str(uuid4()) / 'work'
    work.mkdir(parents=True)
    pending_file = runtime_root / 'pending-removals.json'
    original = agent_work.is_reparse_or_link

    def refuse_scope(path):
        if path == scope:
            raise PermissionError(str(path))
        return original(path)

    monkeypatch.setattr(agent_work, 'is_reparse_or_link', refuse_scope)
    with caplog.at_level(logging.ERROR, logger='opendirector.infrastructure.agent_work'):
        remove_project_work(runtime_root, project_id)

    assert json.loads(pending_file.read_text(encoding='utf-8')) == {'projects': [str(project_id)]}
    assert any('agent.work.scope.remove.failed' in record.getMessage() for record in caplog.records)
    with caplog.at_level(logging.ERROR, logger='opendirector.infrastructure.agent_work'):
        summary = prune_all(projects, runtime_root)
    assert (summary['removedProjects'], summary['pendingProjects']) == (0, 1)
    assert scope.is_dir() and pending_file.is_file()

    monkeypatch.setattr(agent_work, 'is_reparse_or_link', original)
    summary = prune_all(projects, runtime_root)
    assert (summary['removedProjects'], summary['pendingProjects']) == (1, 0)
    assert not scope.exists() and not pending_file.exists()


def test_a_copied_project_cannot_resume_another_projects_work(tmp_path):
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    source_id, copy_id = uuid4(), uuid4()
    source = make_project(tmp_path / 'projects', 'source', source_id)
    turn = uuid4()
    work = runtime_root / str(source_id) / str(turn) / 'work'
    work.mkdir(parents=True)
    (work / 'keep.txt').write_text('keep', encoding='utf-8')
    conversation = uuid4()

    def run(project_id, directory):
        return RunContext(runtime='pi', project_id=project_id, turn_id=uuid4(), session='s',
                          directory=directory, config=None, messages=[], selected_skills=[],
                          conversation_id=conversation, runtime_root=runtime_root)

    original = run(source_id, source)
    original.save_native_session('native', {'model': None, 'thinking': 'auto'},
                                 work_turn_id=turn, engine_directory=work)
    copy = tmp_path / 'projects' / 'copy'
    shutil.copytree(source, copy)
    copied = run(copy_id, copy)

    assert original.native_session_directory() == work
    assert copied.native_session_directory() is None
    assert copied.work_directory(turn) == (runtime_root / str(copy_id) / str(turn) / 'work').resolve()


def test_prune_reclaims_external_pi_sessions_with_removed_turns(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'external-pi', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index) for index in range(21)]
    sessions = scope / 'pi-sessions' / 'native'
    sessions.mkdir(parents=True)
    files = {}
    for index, turn in enumerate(turns):
        file = sessions / f'{index}_{uuid4()}.jsonl'
        file.write_text(json.dumps({'type': 'session', 'id': str(uuid4()),
                                    'cwd': str(scope / str(turn) / 'work')}) + '\n' + 'x' * 40,
                        encoding='utf-8')
        touch(file, 1_700_000_000 + index)
        files[turn] = file
    old_size = files[turns[0]].stat().st_size

    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 1
    assert stats['freedBytes'] == 104 + old_size
    assert not files[turns[0]].exists()
    assert all(files[turn].is_file() for turn in turns[1:])


def test_prune_keeps_pi_sessions_when_workspace_removal_fails(tmp_path, monkeypatch):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'external-pi-failure', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index) for index in range(22)]
    sessions = scope / 'pi-sessions' / 'native'
    sessions.mkdir(parents=True)
    files = {}
    for index, turn in enumerate(turns[:2]):
        file = sessions / f'{index}_{uuid4()}.jsonl'
        file.write_text(json.dumps({'type': 'session', 'id': str(uuid4()),
                                    'cwd': str(scope / str(turn) / 'work')}) + '\n',
                        encoding='utf-8')
        touch(file, 1_700_000_000 + index)
        files[turn] = file
    failing = scope / str(turns[0])
    original_delete = agent_work._delete

    def refuse_workspace(path):
        if path == failing:
            raise PermissionError(str(path))
        return original_delete(path)

    monkeypatch.setattr(agent_work, '_delete', refuse_workspace)
    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 1
    assert failing.is_dir() and files[turns[0]].is_file()
    assert not (scope / str(turns[1])).exists()
    assert not files[turns[1]].exists()


def test_prune_reclaims_legacy_external_pi_sessions_with_removed_turns(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'legacy-pi', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index, old_layout=True) for index in range(21)]
    sessions = project / 'agent-runs' / 'pi-sessions' / 'native'
    sessions.mkdir(parents=True)
    files = {}
    for index, turn in enumerate(turns):
        file = sessions / f'{index}_{uuid4()}.jsonl'
        file.write_text(json.dumps({'type': 'session', 'id': str(uuid4()),
                                    'cwd': str(project / 'agent-runs' / str(turn) / 'work')}) + '\n' + 'x' * 40,
                        encoding='utf-8')
        touch(file, 1_700_000_000 + index)
        files[turn] = file
    old_size = files[turns[0]].stat().st_size

    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 1
    assert stats['freedBytes'] == 104 + old_size
    assert not files[turns[0]].exists()
    assert all(files[turn].is_file() for turn in turns[1:])


def test_prune_ignores_linked_legacy_session_directory(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'linked-legacy-pi', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index, old_layout=True) for index in range(21)]
    native = tmp_path / 'outside-sessions' / 'native'
    native.mkdir(parents=True)
    outside = native / 'session.jsonl'
    outside.write_text(json.dumps({'type': 'session', 'id': str(uuid4()),
                                   'cwd': str(project / 'agent-runs' / str(turns[0]) / 'work')}) + '\n',
                       encoding='utf-8')
    try:
        (project / 'agent-runs' / 'pi-sessions').symlink_to(native.parent, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('directory symlinks are unavailable')

    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 1
    assert outside.is_file()


def test_prune_clears_read_only_files_before_retrying(tmp_path, monkeypatch):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'read-only', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turn = make_turn(project, scope, 0)
    locked = scope / str(turn) / 'work' / 'locked.bin'
    locked.write_bytes(b'z' * 10)
    locked.chmod(0o444)
    modes = []
    real_unlink = Path.unlink

    def unlink(path, *args, **kwargs):
        if path == locked:
            modes.append(stat.S_IMODE(path.stat().st_mode))
            if not path.stat().st_mode & stat.S_IWRITE:
                raise PermissionError(str(path))
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', unlink)

    stats = prune_work(project, scope, keep=0)

    assert stats['removedTurns'] == 1
    assert len(modes) == 2
    assert not modes[0] & stat.S_IWRITE
    assert modes[1] & stat.S_IWRITE
    assert not (scope / str(turn)).exists()


def test_prune_clears_read_only_directories(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'read-only-dir', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turn = make_turn(project, scope, 0)
    locked = scope / str(turn) / 'work' / 'locked'
    locked.mkdir()
    file = locked / 'file.bin'
    file.write_bytes(b'z' * 10)
    file.chmod(0o444)
    locked.chmod(0o555)
    try:
        stats = prune_work(project, scope, keep=0)
        assert stats['removedTurns'] == 1
        assert not (scope / str(turn)).exists()
    finally:
        if locked.exists():
            locked.chmod(0o755)


def test_prune_removes_links_without_following_them(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'linked', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index) for index in range(21)]
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'keep.bin').write_bytes(b'y' * 10_000)
    link = scope / str(turns[0]) / 'work' / 'linked'
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('directory symlinks are unavailable')

    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 1
    assert stats['freedBytes'] == 104
    assert not (scope / str(turns[0])).exists()
    assert (outside / 'keep.bin').read_bytes() == b'y' * 10_000


@pytest.mark.skipif(os.name != 'nt', reason='Windows directory symlinks are tested on Windows')
def test_prune_removes_a_windows_directory_symlink_without_following_it(tmp_path):
    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'symlink-dir', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index) for index in range(21)]
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'keep.bin').write_bytes(b'y' * 10_000)
    link = scope / str(turns[0]) / 'work' / 'linked'
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip('directory symlinks require privileges')

    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 1
    assert stats['freedBytes'] == 104
    assert not (scope / str(turns[0])).exists()
    assert (outside / 'keep.bin').read_bytes() == b'y' * 10_000


@pytest.mark.skipif(os.name != 'nt', reason='NTFS junctions exist only on Windows')
def test_prune_removes_a_junction_without_following_it(tmp_path):
    import _winapi

    project_id = uuid4()
    project = make_project(tmp_path / 'projects', 'junction', project_id)
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    scope = runtime_root / str(project_id)
    turns = [make_turn(project, scope, index) for index in range(21)]
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'keep.bin').write_bytes(b'y' * 10_000)
    _winapi.CreateJunction(str(outside), str(scope / str(turns[0]) / 'work' / 'linked'))

    stats = prune_work(project, scope, keep=20)

    assert stats['removedTurns'] == 1
    assert stats['freedBytes'] == 104
    assert (outside / 'keep.bin').read_bytes() == b'y' * 10_000
