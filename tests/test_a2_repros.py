from uuid import uuid4

import pytest
from pydantic import ValidationError

from opendirector.agent.tools import command_help
from opendirector.domain.creation.commands import COMMAND_MODELS, parse_command
from opendirector.domain.creation.validation import ContractError, validate_command
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from test_creation_canvas_service import media, send, ver


@pytest.fixture
def project(tmp_path):
    store = CreationProjects(LocalProjects(tmp_path))
    pid, session = uuid4(), str(uuid4())
    assert send(store, pid, 'project.create', name='week1 repro').status == 'applied'
    store.open(pid, session)
    return store, pid, session


def _submit(project, versions):
    store, pid, _ = project
    item, spec = media(project, purpose='generation')
    return store, item, spec, dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver(kind, obj) for kind, obj in versions(item, spec)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=item.id))


def test_a2_submit_reports_all_missing_versions_at_once(project):
    store, item, spec, raw = _submit(project, lambda item, spec: [])
    with pytest.raises(ValidationError) as first:
        parse_command(raw)
    stage1 = '; '.join(e['msg'] for e in first.value.errors())
    assert {e['type'] for e in first.value.errors()} == {'version_required'}
    store, item, spec, raw = _submit(project, lambda item, spec: [
        (kind, obj) for kind, obj in [('generation_spec', spec), ('canvas_item', item)] if f'"{kind}"' in stage1])
    stage2 = None
    try:
        validate_command(parse_command(raw), store.snapshot(project[1]))
    except ContractError as error:
        stage2 = (error.issue.code, str(error))
    assert 'canvas_item' in stage1 and stage2 is None, (
        f'stage 1 says: {stage1!r}; '
        f'after fixing it, stage 2 rejects with {stage2!r}')


def test_a2_missing_precondition_is_not_reported_as_conflict(project):
    store, item, spec, raw = _submit(project, lambda item, spec: [('generation_spec', spec)])
    with pytest.raises(ContractError) as error:
        validate_command(parse_command(raw), store.snapshot(project[1]))
    assert error.value.issue.code == 'version_required' and 'canvas_item' in str(error.value), (
        f'a version that was never supplied is reported as {error.value.issue.code!r}: {error.value}')


def test_a2_submit_help_example_lists_every_required_version():
    help_text = command_help(COMMAND_MODELS['generation.submit'].model_json_schema(), '', uuid4())
    kinds = {v['objectType'] for v in help_text['example'].get('expectedVersions', [])}
    assert {'generation_spec', 'canvas_item'} <= kinds, f'help example expectedVersions covers only {sorted(kinds)}'


def test_a2_invalid_help_field_points_to_nearest_valid_path():
    schema = COMMAND_MODELS['canvas.createGeneration'].model_json_schema()
    try:
        result = command_help(schema, 'spec', uuid4())
    except Exception as error:
        result = {'error': str(error)}
    assert 'payload.spec' in str(result), f'guessing "spec" returns {str(result)[:200]!r}'


def test_a2_move_only_update_points_to_canvas_move(project):
    store, pid, session = project
    item, _ = media(project)
    receipt = None
    try:
        receipt = send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', item)],
                       itemId=item.id, position=dict(x=10, y=20))
        message = ' '.join(i.message for i in receipt.issues)
    except ValidationError as error:
        message = '; '.join(e['msg'] for e in error.errors())
    assert 'canvas.move' in message or 'canvas move' in message, f'moving with canvas.update says: {message[-160:]!r}'


def test_a2_rate_limit_suggestion_does_not_imply_quota():
    from opendirector.integrations import generation_errors
    text = ' '.join(generation_errors._REASONS['rate_limit'])
    assert '额度' not in text, f'429 suggestion reads: {text!r}'
