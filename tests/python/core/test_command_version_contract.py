import json
import shlex
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from opendirector import cli
from opendirector.agent.tools import COMMANDS, command_help
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.contract_messages import CONTRACT_MESSAGES, contract_message, contract_text
from opendirector.domain.creation.validation import ContractError, validate_command
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api.localization import localized_error_for_language
from test_creation_canvas_service import media, send, ver


@pytest.fixture
def project(tmp_path):
    store = CreationProjects(LocalProjects(tmp_path))
    pid, session = uuid4(), str(uuid4())
    assert send(store, pid, 'project.create', name='version contract').status == 'applied'
    store.open(pid, session)
    return store, pid, session


@pytest.fixture(scope="module")
def capabilities_by_type():
    result = CliRunner().invoke(cli.app, ['capabilities', '--compact'])
    assert result.exit_code == 0, result.output
    return {entry['type']: entry for entry in json.loads(result.output)['commands'] if entry.get('type')}


@pytest.mark.parametrize('kind', sorted(COMMANDS))
def test_help_example_capabilities_and_parser_agree(kind, capabilities_by_type):
    project_id = uuid4()
    example = command_help(COMMANDS[kind].model_json_schema(), '', project_id)['example']
    command = parse_command({**example, 'commandId': str(uuid4()), 'projectId': str(project_id)})
    stated = [(version['objectType'], version['id']) for version in example.get('expectedVersions', [])]
    assert stated == [(kind_, str(identity)) for kind_, identity in dict.fromkeys(command.required_versions())]
    entry = capabilities_by_type[kind]
    assert entry.get('expectedVersions', []) == [object_type for object_type, _ in stated]
    if 'branches' not in entry:
        assert set(entry['required']) <= set(example['payload'])


def _submit(store, pid, item, spec, versions):
    return dict(commandId=uuid4(), projectId=pid, type='generation.submit', expectedVersions=versions,
                payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=item.id))


def test_submit_business_validation_matches_the_help_example(project):
    store, pid, _ = project
    item, spec = media(project, purpose='generation')
    example = command_help(COMMANDS['generation.submit'].model_json_schema(), '', pid)['example']
    objects = {'generation_spec': spec, 'canvas_item': item}
    versions = [ver(entry['objectType'], objects[entry['objectType']]) for entry in example['expectedVersions']]
    snapshot = store.snapshot(pid)
    validate_command(parse_command(_submit(store, pid, item, spec, versions)), snapshot)
    for dropped in versions:
        kept = [version for version in versions if version is not dropped]
        try:
            validate_command(parse_command(_submit(store, pid, item, spec, kept)), snapshot)
        except (ValidationError, ContractError) as error:
            codes = ({e['type'] for e in error.errors()} if isinstance(error, ValidationError) else {error.issue.code})
            assert codes == {'version_required'} and dropped['objectType'] in str(error)
        else:
            pytest.fail(f'submission without {dropped["objectType"]} was accepted')


def test_supplied_but_stale_version_is_a_conflict_with_current_revision(project):
    store, pid, session = project
    item, spec = media(project, purpose='generation')
    stale = ver('canvas_item', item)
    assert send(store, pid, 'canvas.update', session=session, versions=[stale], itemId=item.id, title='Moved on').status == 'applied'
    with pytest.raises(ContractError) as error:
        validate_command(parse_command(_submit(store, pid, item, spec, [ver('generation_spec', spec), stale])), store.snapshot(pid))
    assert error.value.issue.code == 'revision_conflict' and error.value.issue.objectId == item.id
    assert str(error.value) == (f'This item changed since it was loaded: it is at revision {item.revision + 1}, '
                                f'expected {item.revision}. Reload it and try again.')
    localized = localized_error_for_language('zh-CN', chinese=str(error.value), status=409, code='revision_conflict')
    assert localized == f'内容在读取后已被修改：当前版本为 {item.revision + 1}，提供的是 {item.revision}。请重新读取后再试。'
    assert localized_error_for_language('en-US', chinese=str(error.value), status=409, code='revision_conflict') == str(error.value)
    other = localized_error_for_language('en-US', chinese='参考关系已被后续操作修改。', status=409, code='revision_conflict')
    assert other == 'This item changed since it was loaded. Reload it and try again.'


def test_recorded_submission_without_origin_version_still_parses():
    pid, spec_id, item_id = uuid4(), uuid4(), uuid4()
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[dict(objectType='generation_spec', id=spec_id, revision=2)],
        payload=dict(specId=spec_id, expectedSpecRevision=2, originItemId=item_id)))
    assert command.parse_required_versions() == [('generation_spec', spec_id)]
    assert command.required_versions() == [('generation_spec', spec_id), ('canvas_item', item_id)]


def test_rejection_is_stored_with_version_required(project):
    store, pid, session = project
    item, spec = media(project, purpose='generation')
    receipt = store.execute(parse_command(_submit(store, pid, item, spec, [ver('generation_spec', spec)])), session=session)
    assert receipt.status == 'rejected' and [issue.code for issue in receipt.issues] == ['version_required']
    assert f'--expected-version canvas_item:{item.id}:REVISION' in receipt.issues[0].message


@pytest.mark.parametrize('language, expected', [('zh-CN', '缺少本命令修改对象的当前版本'), ('en-US', 'missing current versions')])
def test_version_required_is_localized_with_its_detail(project, language, expected):
    store, pid, session = project
    item, spec = media(project, purpose='generation')
    receipt = store.execute(parse_command(_submit(store, pid, item, spec, [ver('generation_spec', spec)])), session=session)
    message = localized_error_for_language(language, chinese=receipt.issues[0].message, status=422, code='version_required')
    assert expected in message and f'canvas_item:{item.id}:REVISION' in message


def test_contract_messages_keep_fields_in_both_languages():
    raised = contract_text('use_canvas_move', command='{"type":"canvas.move"}', cli='opendirector canvas move')
    assert contract_message('use_canvas_move', 'zh-CN', raised) == ('canvas.update 只带 position、不带 parentId 时是移动节点，'
        '请改用 canvas.move（如需换分组，再加 parentId）：{"type":"canvas.move"}；CLI：opendirector canvas move')
    assert contract_message('use_canvas_move', None, raised).startswith('canvas.update 只带')
    assert contract_message('use_canvas_move', 'en-US', raised) == raised
    assert contract_message('revision_conflict', 'zh-CN', '参考关系已被后续操作修改。') is None
    assert contract_message('invalid_input', 'en-US', raised) is None


def test_cli_reports_move_only_update_with_code_and_example(monkeypatch, capsys):
    item_id = uuid4()
    monkeypatch.setenv('OPENDIRECTOR_LANGUAGE', 'zh-CN')
    monkeypatch.setattr('sys.argv', ['opendirector', '--project', str(uuid4()), 'canvas', 'update',
                                     '--item-id', str(item_id), '--position', '{"x":1,"y":2}',
                                     '--expected-version', f'canvas_item:{item_id}:1'])
    with pytest.raises(SystemExit):
        cli.main()
    [error] = json.loads(capsys.readouterr().out)['error']
    assert error['code'] == 'use_canvas_move' and '请改用 canvas.move' in error['reason']
    assert f"opendirector canvas move --items '[{{\"itemId\":\"{item_id}\",\"position\":{{\"x\":1.0,\"y\":2.0}}}}]'" in error['reason']


def test_invalid_help_field_returns_code_fields_and_runnable_example():
    schema = COMMANDS['canvas.createGeneration'].model_json_schema()
    with pytest.raises(Exception) as error:
        command_help(schema, 'payload.sepc', UUID(int=0))
    assert error.value.code == 'help_field_invalid'
    text = str(error.value)
    assert 'Nearest valid path: payload.spec;' in text and 'fields at payload: positionSpace, spec, item, references;' in text
    assert 'opendirector canvas create-generation --help-field payload.spec' in text
    chinese = contract_message('help_field_invalid', 'zh-CN', text)
    assert chinese.startswith('字段路径 payload.sepc 无效。最近的合法路径：payload.spec；payload 层可用字段：positionSpace, spec, item, references；示例：')
    command_help(schema, 'payload.spec', UUID(int=0))


@pytest.mark.parametrize('language, expected', [('en-US', 'missing current versions'), ('zh-CN', '缺少本命令修改对象的当前版本')])
def test_http_parse_rejection_keeps_code_and_detail(project, language, expected):
    from fastapi.testclient import TestClient
    from opendirector_api.main import create_app
    store, pid, session = project
    item, spec = media(project, purpose='generation')
    raw = _submit(store, pid, item, spec, [])
    with TestClient(create_app(store.local), headers={'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session,
                                                      'Accept-Language': language}) as client:
        response = client.post(f'/api/creation/projects/{pid}/commands', json=json.loads(json.dumps(raw, default=str)))
    body = response.json()
    assert response.status_code == 422 and body['code'] == 'version_required'
    assert expected in body['detail'] and f'canvas_item:{item.id}:REVISION' in body['detail']
    assert f'generation_spec:{spec.id}:{spec.revision}' in body['detail']


def test_cli_turns_the_stated_spec_revision_into_its_expected_version(monkeypatch):
    sent = {}
    monkeypatch.setattr(cli.Client, 'execute', lambda self, kind, payload, versions=(), preview=None, **_: sent.update(
        kind=kind, versions=list(versions)) or {'status': 'accepted'})
    spec_id, item_id = uuid4(), uuid4()
    result = CliRunner().invoke(cli.app, ['--project', str(uuid4()), 'generation', 'submit', '--spec-id', str(spec_id),
                                          '--expected-spec-revision', '3', '--origin-item-id', str(item_id)])
    assert result.exit_code == 0, result.output
    assert sent['versions'] == [{'objectType': 'generation_spec', 'id': str(spec_id), 'revision': 3}]
    result = CliRunner().invoke(cli.app, ['--project', str(uuid4()), 'generation', 'submit', '--spec-id', str(spec_id),
                                          '--expected-spec-revision', '3', '--expected-version', f'generation_spec:{spec_id}:2'])
    assert sent['versions'] == [{'objectType': 'generation_spec', 'id': str(spec_id), 'revision': 2}]


def test_nearest_help_path_prefers_the_valid_prefix():
    schema = COMMANDS['canvas.createGeneration'].model_json_schema()
    with pytest.raises(Exception) as error:
        command_help(schema, 'payload.spec.prompt.x', UUID(int=0))
    assert 'Nearest valid path: payload.spec@' in str(error.value)


@pytest.mark.parametrize('code', sorted(CONTRACT_MESSAGES))
def test_chinese_templates_contain_no_english_prose(code):
    import re
    words = set(re.findall(r'[A-Za-z][\w.-]*', re.sub(r'\{\w+\}', '', CONTRACT_MESSAGES[code][0])))
    assert words <= {'expectedVersions', 'query', 'object.get', 'object-id', 'ID', 'CLI', 'canvas.update', 'position',
                     'parentId', 'canvas.move', 'NEXT_REVISION', 'UTF-8'}


def _update_error(item_id, **payload):
    with pytest.raises(ValidationError) as error:
        parse_command(dict(commandId=uuid4(), projectId=uuid4(), type='canvas.update',
                           expectedVersions=[dict(objectType='canvas_item', id=item_id, revision=1)],
                           payload=dict(itemId=item_id, position=dict(x=40, y=60), **payload)))
    [issue] = [issue for issue in error.value.errors() if issue['type'] in CONTRACT_MESSAGES]
    return issue


def test_position_only_update_still_points_to_a_single_move():
    issue = _update_error(uuid4())
    assert issue['type'] == 'use_canvas_move' and 'canvas.update' not in issue['msg'].split('Use canvas.move instead')[1]


@pytest.mark.parametrize('locked_before, locked_after, first, title', [
    (False, True, 'canvas.move', 'Hero shot'), (True, False, 'canvas.update', 'Hero shot'),
    (False, True, 'canvas.move', 'NEXT_REVISION'), (True, False, 'canvas.update', 'REVISION'),
])
def test_mixed_update_is_split_and_both_steps_apply(project, locked_before, locked_after, first, title):
    import re
    store, pid, session = project
    item, _ = media(project)
    if locked_before:
        assert send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', item)],
                    itemId=item.id, locked=True).status == 'applied'
        item = next(i for i in store.snapshot(pid).canvasItems if i.id == item.id)
    issue = _update_error(item.id, title=title, locked=locked_after)
    assert issue['type'] == 'split_canvas_update' and 'position and title, locked' in issue['msg']
    steps = re.search(r'Step 1: (\{.*?\}); CLI: .*?\(NEXT_REVISION\): (\{.*?\}); CLI: ', issue['msg']).groups()
    def fill(step, placeholder, revision):
        filled, count = re.subn(f'"revision":{placeholder}}}', f'"revision":{revision}}}', step)
        assert count == 1, step
        return json.loads(filled)
    assert fill(steps[0], 'REVISION', 0)['type'] == first
    revision = item.revision
    for step, placeholder in zip(steps, ('REVISION', 'NEXT_REVISION')):
        document = fill(step, placeholder, revision)
        assert document['type'] != 'canvas.update' or document['payload']['title'] == title
        receipt = store.execute(parse_command({**document, 'commandId': str(uuid4()), 'projectId': str(pid)}), session=session)
        assert receipt.status == 'applied', receipt
        revision = next(change.revision for change in receipt.changed if change.id == item.id)
    final = next(i for i in store.snapshot(pid).canvasItems if i.id == item.id)
    assert (final.position.x, final.position.y, final.title, final.locked) == (40, 60, title, locked_after)
    chinese = contract_message('split_canvas_update', 'zh-CN', issue['msg'])
    assert chinese.startswith('canvas.update 同时修改了 position 和 title, locked，但没有 parentId')
    assert f"--title {shlex.quote(title)} --locked {json.dumps(locked_after)} --expected-version" in chinese


def test_cli_reports_mixed_update_with_split_code(monkeypatch, capsys):
    item_id = uuid4()
    monkeypatch.setenv('OPENDIRECTOR_LANGUAGE', 'en-US')
    monkeypatch.setattr('sys.argv', ['opendirector', '--project', str(uuid4()), 'canvas', 'update', '--item-id', str(item_id),
                                     '--position', '{"x":1,"y":2}', '--title', 'Renamed',
                                     '--expected-version', f'canvas_item:{item_id}:1'])
    with pytest.raises(SystemExit):
        cli.main()
    [error] = json.loads(capsys.readouterr().out)['error']
    assert error['code'] == 'split_canvas_update'
    assert f'opendirector canvas update --item-id {item_id} --title Renamed --expected-version' in error['reason']


@pytest.mark.parametrize('title', ['a; CLI: b', 'a；CLI：b; step 2, with x'])
def test_localized_split_hint_keeps_user_fields_exactly(project, monkeypatch, capsys, title):
    from fastapi.testclient import TestClient
    from opendirector_api.main import create_app
    store, pid, session = project
    item, _ = media(project)
    expected = json.dumps({'itemId': str(item.id), 'title': title, 'locked': True}, separators=(',', ':'), ensure_ascii=False)
    monkeypatch.setenv('OPENDIRECTOR_LANGUAGE', 'zh-CN')
    monkeypatch.setattr('sys.argv', ['opendirector', '--project', str(pid), 'canvas', 'update', '--item-id', str(item.id),
                                     '--position', '{"x":40,"y":60}', '--title', title, '--locked', 'true',
                                     '--expected-version', f'canvas_item:{item.id}:{item.revision}'])
    with pytest.raises(SystemExit):
        cli.main()
    [error] = json.loads(capsys.readouterr().out)['error']
    assert error['reason'].startswith('canvas.update 同时修改了') and f'"payload":{expected}' in error['reason']
    raw = dict(commandId=str(uuid4()), projectId=str(pid), type='canvas.update',
               expectedVersions=[dict(objectType='canvas_item', id=str(item.id), revision=item.revision)],
               payload=dict(itemId=str(item.id), position=dict(x=40, y=60), title=title, locked=True))
    with TestClient(create_app(store.local), headers={'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session,
                                                      'Accept-Language': 'zh-CN'}) as client:
        body = client.post(f'/api/creation/projects/{pid}/commands', json=raw).json()
    assert body['code'] == 'split_canvas_update' and body['detail'] == error['reason']
