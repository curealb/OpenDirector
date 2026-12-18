from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from contextlib import contextmanager
import json
import os
import threading
from uuid import uuid4, uuid5

from fastapi.testclient import TestClient
import pytest

from opendirector.agent.decisions import (
    AnswerItemInput, AskUserInput, DecisionAnswerSubmit, DecisionStore, PlanAdjustInput, UpdatePlanInput,
)
from opendirector.agent import conversations as disk_store
from opendirector.application.creation.creation_history import CreationHistory
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure import local_projects
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api.agent import Conversations, Draft
from opendirector_api.main import create_app

pytestmark = pytest.mark.cpu

SAMPLE_QUESTION = {
    'id': 'duration',
    'question': 'Target video duration?',
    'options': [
        {'id': '8s', 'label': '8s (recommended)', 'impact': 'standard'},
        {'id': '5s', 'label': '5s', 'impact': 'fast'},
    ],
}


@pytest.fixture
def project_env(tmp_path):
    projects = CreationProjects(LocalProjects(tmp_path))
    pid, session = uuid4(), str(uuid4())
    receipt = projects.execute(parse_command({
        'type': 'project.create',
        'commandId': uuid4(),
        'projectId': pid,
        'payload': {'name': 'ConvLock'},
    }))
    assert receipt.status == 'applied'
    projects.open(pid, session)
    return projects, pid, session


def _write_text_asset(projects: CreationProjects, pid, session: str, name: str):
    receipt = projects.execute(parse_command({
        'type': 'asset.writeText',
        'commandId': uuid4(),
        'projectId': pid,
        'payload': {'name': name, 'text': 'Original brief'},
    }), session=session)
    assert receipt.status == 'applied'
    return projects.snapshot(pid).assets[-1]


def _delete_asset(projects: CreationProjects, pid, session: str, asset):
    preview = CreationHistory(projects).delete_preview(pid, [asset.id], clear_history=False)
    receipt = projects.execute(parse_command({
        'type': 'asset.delete',
        'commandId': uuid4(),
        'projectId': pid,
        'payload': {'assetIds': [asset.id], 'clearHistory': False},
        'expectedVersions': [{'objectType': 'asset', 'id': asset.id, 'revision': asset.revision}],
        'expectedPreview': preview['fingerprint'],
    }), session=session)
    assert receipt.status == 'applied'


def test_conversations_and_decision_store_bypass_catalog_lock(project_env):
    projects, pid, session = project_env
    conversations = Conversations(projects)
    store = DecisionStore(projects)
    cid = uuid5(pid, 'assistant')
    turn_id = uuid4()

    l4_held = threading.Event()
    release_l4 = threading.Event()

    def hold_l4():
        with projects.local.lock:
            l4_held.set()
            assert release_l4.wait(10)

    with ThreadPoolExecutor(max_workers=1) as pool:
        holder = pool.submit(hold_l4)
        try:
            assert l4_held.wait(5)

            drafted = conversations.update(pid, session, draft=Draft(draft='No catalog lock'))
            assert drafted['draft'] == 'No catalog lock'

            listed = conversations.list(pid)
            assert listed['activeId'] == str(cid)

            renamed = conversations.rename(pid, cid, 'Renamed under L4', session)
            assert renamed['title'] == 'Renamed under L4'

            queued = conversations.queue(pid, session, {'id': str(turn_id), 'role': 'user', 'text': 'Queued msg'})
            assert queued['status'] == 'queued'

            dispatched = conversations.dispatch(pid, session)
            assert dispatched is not None and dispatched['message']['id'] == str(turn_id)

            assert conversations.conversation_of(pid, turn_id) == str(cid)
            assert len(conversations.trace(pid, cid)['turns']) == 1

            task = store.begin_task(pid, cid, turn_id, mode='ask', runtime='default', referenced_asset_ids=[])
            assert store.get_task(pid, turn_id)['taskId'] == task['taskId']
            assert store.task_for_turn(pid, turn_id)['taskId'] == task['taskId']

            updated = store.save_plan(pid, turn_id, UpdatePlanInput(summary='Plan under L4'))
            assert updated['plan']['summary'] == 'Plan under L4'
            assert store.public_state(pid, cid)['tasks'][0]['taskId'] == task['taskId']
        finally:
            release_l4.set()
        holder.result(timeout=5)


def test_narrowed_decision_1_allows_draft_under_l2_and_serializes_snapshot_reads(project_env):
    projects, pid, session = project_env
    conversations = Conversations(projects)

    first_turn = uuid4()
    conversations.update(pid, session, begin={'id': str(first_turn), 'role': 'user', 'text': 'First'})
    first_reply = str(uuid5(first_turn, 'assistant'))

    l2_held = threading.Event()
    release_l2 = threading.Event()

    def hold_l2():
        with projects._publication_lock(pid):
            l2_held.set()
            assert release_l2.wait(10)

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(hold_l2)
        try:
            assert l2_held.wait(5)

            saved = conversations.update(pid, session, draft=Draft(draft='Concurrent L3 draft'))
            assert saved['draft'] == 'Concurrent L3 draft'
            assert conversations.list(pid)['activeId'] == saved['conversationId']

            finish_future = pool.submit(
                conversations.update,
                pid,
                session,
                finish={'id': first_reply, 'role': 'assistant', 'text': 'Stopped', 'status': 'stopped'},
                finish_turn_id=first_turn,
            )
            with pytest.raises(FuturesTimeoutError):
                finish_future.result(timeout=0.15)
        finally:
            release_l2.set()

        holder.result(timeout=5)
        finish_result = finish_future.result(timeout=5)
        assert any(m['id'] == first_reply and m['status'] == 'stopped' for m in finish_result['messages'])

    l2_held.clear()
    release_l2.clear()
    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(hold_l2)
        try:
            assert l2_held.wait(5)
            rev_turn = uuid4()
            rev_future = pool.submit(
                conversations.update,
                pid,
                session,
                begin={'id': str(rev_turn), 'role': 'user', 'text': 'Revise', 'revisionOf': str(first_turn)},
            )
            with pytest.raises(FuturesTimeoutError):
                rev_future.result(timeout=0.15)
        finally:
            release_l2.set()

        holder.result(timeout=5)
        rev_result = rev_future.result(timeout=5)
        assert any(m['id'] == str(rev_turn) for m in rev_result['messages'])


def test_editor_close_before_draft_write_rejects_stale_draft(project_env, monkeypatch):
    projects, pid, session = project_env
    conversations = Conversations(projects)
    conversations.update(pid, session, draft=Draft(draft='Before close'))

    orig_read_json = disk_store.read_json
    released = False

    def release_on_read(path):
        nonlocal released
        data = orig_read_json(path)
        if not released and path.parent.name == 'conversations':
            released = True
            projects.local.release(session)
        return data

    monkeypatch.setattr(disk_store, 'read_json', release_on_read)

    with pytest.raises(ProjectError) as exc:
        conversations.update(pid, session, draft=Draft(draft='Stale after close'))
    assert exc.value.status == 409
    assert released is True
    assert conversations.update(pid)['draft'] == 'Before close'


def test_editor_close_waits_for_inflight_draft_write_to_finish(project_env, monkeypatch):
    projects, pid, session = project_env
    conversations = Conversations(projects)

    writing = threading.Event()
    finish_write = threading.Event()
    replace = local_projects._replace_json

    def pause_replace(temporary, path):
        if path.parent.name == 'conversations' and path.name != 'index.json':
            writing.set()
            assert finish_write.wait(10)
        replace(temporary, path)

    monkeypatch.setattr(local_projects, '_replace_json', pause_replace)

    with ThreadPoolExecutor(max_workers=2) as pool:
        draft_future = pool.submit(conversations.update, pid, session, draft=Draft(draft='Committed before close'))
        try:
            assert writing.wait(5)
            close_future = pool.submit(projects.local.release, session)
            with pytest.raises(FuturesTimeoutError):
                close_future.result(timeout=0.15)
        finally:
            finish_write.set()

        saved = draft_future.result(timeout=5)
        close_future.result(timeout=5)

    assert saved['draft'] == 'Committed before close'
    assert conversations.update(pid)['draft'] == 'Committed before close'


@pytest.fixture
def pending_answer(project_env):
    projects, pid, session = project_env
    store = DecisionStore(projects)
    tid = uuid4()
    store.begin_task(pid, uuid5(pid, 'assistant'), tid, mode='ask', runtime='default', referenced_asset_ids=[])
    question = store.record_question(pid, tid, 'question', AskUserInput(questions=[SAMPLE_QUESTION]))
    submission = DecisionAnswerSubmit(answers=[
        AnswerItemInput(questionId='duration', source='options', selectedOptionIds=['8s']),
    ])
    return store, tid, (pid, session, question['decision']['requestId'], submission)


@pytest.mark.parametrize('pause_at', ['_current', '_read_raw', '_decision_is_current'])
def test_decision_preparation_allows_other_project_draft(project_env, pending_answer, monkeypatch, pause_at):
    projects, pid, _ = project_env
    store, tid, args = pending_answer
    other_pid, other_session = uuid4(), str(uuid4())
    assert projects.execute(parse_command({
        'type': 'project.create', 'commandId': uuid4(), 'projectId': other_pid, 'payload': {'name': 'Other'},
    })).status == 'applied'
    projects.open(other_pid, other_session)
    conversations = Conversations(projects)
    paused, resume = threading.Event(), threading.Event()
    owner = projects if pause_at == '_current' else store
    original = getattr(owner, pause_at)

    def pause(*args, **kwargs):
        paused.set()
        assert resume.wait(15)
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, pause_at, pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        answer = pool.submit(store.submit_answer, *args)
        try:
            assert paused.wait(5)
            draft = pool.submit(conversations.update, other_pid, other_session, draft=Draft(draft='Independent'))
            assert draft.result(timeout=5)['draft'] == 'Independent'
            assert conversations.update(other_pid)['draft'] == 'Independent'
        finally:
            resume.set()
        assert answer.result(timeout=5)['status'] == 'answer_saved'
    assert store.get_task(pid, tid)['stage'] == 'answer_saved'


@pytest.mark.parametrize('operation', ['draft', 'answer'])
@pytest.mark.parametrize('pause_at', ['dump', 'fsync'])
def test_other_project_saves_during_staging(project_env, pending_answer, monkeypatch, operation, pause_at):
    projects, pid, session = project_env
    store, tid, args = pending_answer
    conversations = Conversations(projects)
    other_pid, other_session = uuid4(), str(uuid4())
    assert projects.execute(parse_command({
        'type': 'project.create', 'commandId': uuid4(), 'projectId': other_pid, 'payload': {'name': 'Other'},
    })).status == 'applied'
    projects.open(other_pid, other_session)
    paused, resume = threading.Event(), threading.Event()
    owner = json if pause_at == 'dump' else os
    original = getattr(owner, pause_at)

    def pause(*values, **kwargs):
        if threading.current_thread().name.startswith("staging-a_") and not paused.is_set():
            paused.set()
            assert resume.wait(10)
        return original(*values, **kwargs)

    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': other_session}
    path = f'/api/creation/projects/{other_pid}/assistant'
    with TestClient(create_app(projects.local), headers=headers) as client, ThreadPoolExecutor(1, thread_name_prefix='staging-a') as pool:
        monkeypatch.setattr(owner, pause_at, pause)
        if operation == 'draft':
            first = pool.submit(conversations.update, pid, session, draft=Draft(draft='First'))
        else:
            first = pool.submit(store.submit_answer, *args)
        try:
            assert paused.wait(5)
            response = client.put(path + '/draft', json={'draft': 'Independent'})
            assert response.status_code == 200, response.text
            assert client.get(path).json()['draft'] == 'Independent'
        finally:
            resume.set()
        first.result(timeout=5)
    if operation == 'draft':
        assert conversations.update(pid)['draft'] == 'First'
    else:
        assert store.get_task(pid, tid)['stage'] == 'answer_saved'


@pytest.mark.parametrize('operation', ['draft', 'answer'])
def test_close_during_staging_discards_temporary_file(project_env, pending_answer, monkeypatch, operation):
    projects, pid, session = project_env
    store, _, args = pending_answer
    conversations = Conversations(projects)
    conversations.update(pid, session, draft=Draft(draft='Before close'))
    folder = conversations.path(pid) / 'agent-runs'
    before = {p.relative_to(folder): p.read_bytes() for p in folder.rglob('*') if p.is_file()}
    sync = os.fsync
    staged, resume = threading.Event(), threading.Event()

    def pause(fd):
        sync(fd)
        if not staged.is_set():
            staged.set()
            assert resume.wait(10)

    monkeypatch.setattr(os, 'fsync', pause)
    with ThreadPoolExecutor(2) as pool:
        if operation == 'draft':
            save = pool.submit(conversations.update, pid, session, draft=Draft(draft='Stale'))
        else:
            save = pool.submit(store.submit_answer, *args)
        try:
            assert staged.wait(5)
            pool.submit(projects.local.release, session).result(timeout=5)
        finally:
            resume.set()
        with pytest.raises(ProjectError) as exc:
            save.result(timeout=5)
        assert exc.value.code == 'session_expired'
    assert {p.relative_to(folder): p.read_bytes() for p in folder.rglob('*') if p.is_file()} == before


def test_plan_adjustment_rechecks_lease_after_evaluation(project_env, monkeypatch):
    projects, pid, session = project_env
    store = DecisionStore(projects)
    tid = uuid4()
    store.begin_task(pid, uuid5(pid, 'assistant'), tid, mode='ask', runtime='default', referenced_asset_ids=[])
    original = store.save_plan(pid, tid, UpdatePlanInput(summary='Original'))['task']
    apply_update = store._apply_plan_update_locked

    def close_after_update(*args, **kwargs):
        adjusted = apply_update(*args, **kwargs)
        projects.local.release(session)
        return adjusted

    monkeypatch.setattr(store, '_apply_plan_update_locked', close_after_update)
    with pytest.raises(ProjectError) as exc:
        store.adjust_plan(pid, session, tid, PlanAdjustInput(planRevision=1, prompt='Closed'))
    assert exc.value.code == 'session_expired'
    assert store.get_task(pid, tid) == original


def test_session_close_waits_for_answer_publication(project_env, pending_answer, monkeypatch):
    projects, pid, session = project_env
    store, tid, args = pending_answer
    writing, resume = threading.Event(), threading.Event()
    replace = local_projects._replace_json

    def pause_replace(temporary, path):
        if path.name == 'decisions.json':
            writing.set()
            assert resume.wait(10)
        replace(temporary, path)

    monkeypatch.setattr(local_projects, '_replace_json', pause_replace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        answer = pool.submit(store.submit_answer, *args)
        try:
            assert writing.wait(5)
            close = pool.submit(projects.local.release, session)
            with pytest.raises(FuturesTimeoutError):
                close.result(timeout=0.15)
        finally:
            resume.set()
        assert answer.result(timeout=5)['status'] == 'answer_saved'
        close.result(timeout=5)
    assert store.get_task(pid, tid)['stage'] == 'answer_saved'
    with pytest.raises(ProjectError) as exc:
        store.submit_answer(*args)
    assert exc.value.code == 'session_expired'


def test_l3_never_inverts_into_l2_even_on_missing_project(project_env, monkeypatch):
    projects, pid, _ = project_env
    conversations = Conversations(projects)
    store = DecisionStore(projects)

    holding_l3 = threading.local()
    orig_conv_lock = projects._conv_lock
    orig_pub_lock = projects._publication_lock

    @contextmanager
    def tracked_conv_lock(project_id):
        with orig_conv_lock(project_id):
            holding_l3.active = True
            try:
                yield
            finally:
                holding_l3.active = False

    class TrackedPubLock:
        def __init__(self, inner):
            self._inner = inner
            self.timeout = inner.timeout

        def _assert_not_under_l3(self):
            assert not getattr(holding_l3, 'active', False), 'AB-BA lock inversion: L2 acquired while holding L3!'

        def __enter__(self):
            self._assert_not_under_l3()
            return self._inner.__enter__()

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

        @contextmanager
        def acquire(self, *args, **kwargs):
            self._assert_not_under_l3()
            with self._inner.acquire(*args, **kwargs):
                yield

    monkeypatch.setattr(projects, '_conv_lock', tracked_conv_lock)
    monkeypatch.setattr(projects, '_publication_lock', lambda project_id: TrackedPubLock(orig_pub_lock(project_id)))

    missing = uuid4()
    with pytest.raises(ProjectError) as exc:
        conversations.list(missing)
    assert exc.value.status == 404

    with pytest.raises(ProjectError) as exc:
        store.get_task(missing, uuid4())
    assert exc.value.status == 404

    assert store.task_for_turn(missing, uuid4()) is None

    with pytest.raises(ProjectError) as exc:
        store.public_state(missing, uuid4())
    assert exc.value.status == 404

    assert conversations.list(pid)['activeId'] == str(uuid5(pid, 'assistant'))
    assert store.public_state(pid, uuid5(pid, 'assistant')) == {'tasks': [], 'decisions': []}


def test_public_state_reevaluates_under_l2_l3_without_clobbering_concurrent_write(project_env, monkeypatch):
    projects, pid, session = project_env
    store = DecisionStore(projects)
    cid = uuid5(pid, 'assistant')
    tid = uuid4()

    asset = _write_text_asset(projects, pid, session, 'brief.txt')
    store.begin_task(pid, cid, tid, mode='ask', runtime='default', referenced_asset_ids=[str(asset.id)])
    recorded = store.record_question(pid, tid, 'call-1', AskUserInput(questions=[SAMPLE_QUESTION]))
    assert recorded['decision']['status'] == 'waiting_input'

    _delete_asset(projects, pid, session, asset)

    concurrent_tid = uuid4()
    injected = False
    orig_pub_lock = projects._publication_lock

    def inject_concurrent_write(project_id):
        nonlocal injected
        if not injected:
            injected = True
            store.begin_task(pid, cid, concurrent_tid, mode='auto', runtime='default', referenced_asset_ids=[])
        return orig_pub_lock(project_id)

    monkeypatch.setattr(projects, '_publication_lock', inject_concurrent_write)

    state = store.public_state(pid, cid)
    assert injected is True

    returned_task_ids = {t['taskId'] for t in state['tasks']}
    assert str(tid) in returned_task_ids
    assert str(concurrent_tid) in returned_task_ids
    assert state['decisions'][0]['status'] == 'invalidated'

    with store._open_store(pid) as (_, directory, _, _):
        persisted = json.loads(store._file(directory).read_text())
    assert str(tid) in persisted['tasks']
    assert str(concurrent_tid) in persisted['tasks']
    assert persisted['decisions'][recorded['decision']['requestId']]['status'] == 'invalidated'
