"""Only an owned, existing turn directory may host a resumed native session."""
import json
from uuid import uuid4

import pytest

from opendirector.agent.context import RunContext
from process_helpers import directory_link


pytestmark = pytest.mark.cpu


@pytest.mark.parametrize('location', ['valid', 'outside', 'invalid_turn', 'missing', 'alias', 'absent'])
def test_native_session_directory_requires_owned_turn_identity(tmp_path, location):
    run = RunContext(runtime='opencode', project_id=uuid4(), turn_id=uuid4(), session=str(uuid4()),
        conversation_id=uuid4(), directory=tmp_path / 'project', config=None,
        messages=[{'role': 'user', 'content': 'first'}], selected_skills=[])
    owned = run.directory / 'agent-runs' / str(uuid4()) / 'work'
    owned.mkdir(parents=True)
    candidate = owned
    if location == 'outside':
        candidate = tmp_path / 'outside' / 'agent-runs' / str(uuid4()) / 'work'
        candidate.mkdir(parents=True)
    elif location == 'invalid_turn':
        candidate = run.directory / 'agent-runs' / 'not-a-turn' / 'work'
        candidate.mkdir(parents=True)
    elif location == 'missing':
        candidate = run.directory / 'agent-runs' / str(uuid4()) / 'work'
    elif location == 'alias':
        candidate = run.directory / 'agent-runs' / str(uuid4()) / 'work'
        candidate.parent.mkdir()
        directory_link(candidate, owned)
    run.save_native_session('owned-session', {}, engine_directory=None if location == 'absent' else candidate)
    record = run.native_session_path() / 'session.json'
    before = record.read_bytes()
    assert run.native_session_directory() == (owned if location == 'valid' else None)
    assert record.read_bytes() == before
    assert json.loads(before)['sessionId'] == 'owned-session'


def test_a_trimmed_context_does_not_resume_the_saved_session(tmp_path):
    fields = dict(runtime='opencode', project_id=uuid4(), turn_id=uuid4(), session=str(uuid4()),
                  conversation_id=uuid4(), directory=tmp_path / 'project', config=None,
                  selected_skills=[])
    first = RunContext(messages=[{'role': 'user', 'content': 'first'}], **fields)
    first.save_native_session('saved-session', {})
    resumed = RunContext(messages=[{'role': 'user', 'content': 'first'},
                                   {'role': 'assistant', 'content': 'reply'},
                                   {'role': 'user', 'content': 'next'}], **fields)
    assert resumed.native_session({})['sessionId'] == 'saved-session'
    trimmed = RunContext(messages=[{'role': 'user', 'content':
                                    'Earlier 1 turn omitted to fit the context budget.\nnext'}], **fields)
    assert trimmed.native_session({}) is None


def test_native_session_directory_accepts_the_runtime_root(tmp_path):
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    run = RunContext(runtime='opencode', project_id=uuid4(), turn_id=uuid4(), session=str(uuid4()),
        conversation_id=uuid4(), directory=tmp_path / 'project', runtime_root=runtime_root, config=None,
        messages=[{'role': 'user', 'content': 'first'}], selected_skills=[])
    work = run.work_directory()
    work.mkdir(parents=True)
    run.save_native_session('owned-session', {}, work_turn_id=run.turn_id)

    assert work == runtime_root / str(run.project_id) / str(run.turn_id) / 'work'
    assert run.native_session_directory() == work


def test_native_session_directory_keeps_legacy_project_work(tmp_path):
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    run = RunContext(runtime='opencode', project_id=uuid4(), turn_id=uuid4(), session=str(uuid4()),
        conversation_id=uuid4(), directory=tmp_path / 'project', runtime_root=runtime_root, config=None,
        messages=[{'role': 'user', 'content': 'first'}], selected_skills=[])
    previous = uuid4()
    legacy = run.legacy_work_directory(previous)
    legacy.mkdir(parents=True)
    run.save_native_session('owned-session', {}, work_turn_id=previous)

    assert run.native_session_directory() == legacy


@pytest.mark.parametrize('location', ['legacy', 'runtime'])
def test_native_session_directory_rejects_linked_work_roots(tmp_path, location):
    runtime_root = tmp_path / '.opendirector' / 'agent-work'
    run = RunContext(runtime='opencode', project_id=uuid4(), turn_id=uuid4(), session=str(uuid4()),
        conversation_id=uuid4(), directory=tmp_path / 'project', runtime_root=runtime_root, config=None,
        messages=[{'role': 'user', 'content': 'first'}], selected_skills=[])
    run.directory.mkdir()
    previous = uuid4()
    if location == 'legacy':
        outside = tmp_path / 'outside' / 'agent-runs'
        (outside / str(previous) / 'work').mkdir(parents=True)
        directory_link(run.directory / 'agent-runs', outside)
    else:
        outside = tmp_path / 'outside'
        (outside / str(previous) / 'work').mkdir(parents=True)
        runtime_root.mkdir(parents=True)
        directory_link(runtime_root / str(run.project_id), outside)
    run.save_native_session('owned-session', {}, work_turn_id=previous)

    assert run.native_session_directory() is None
