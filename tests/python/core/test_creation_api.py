from contextlib import contextmanager
import asyncio
import json
import shutil
import subprocess
from itertools import combinations
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from filelock import Timeout
from legacy_fixtures import legacy_project
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure import creation_projects
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.rename import rename_path
from opendirector_api.creation import creation_routes
from opendirector_api.event_hub import ProjectEventHub, probe_db_data_version, probe_manifest_stat
from opendirector_api.main import create_app
from project_paths import project_dir

pytestmark = pytest.mark.cpu


# Creation API

@contextmanager
def make_api_case(tmp_path):
    local = LocalProjects(tmp_path)
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}
    with TestClient(create_app(local), headers=headers) as client:
        yield client, local


@pytest.fixture
def api(tmp_path):
    with make_api_case(tmp_path) as value:
        yield value


def create(client, name='New project'):
    project_id, command_id = str(uuid4()), str(uuid4())
    command = dict(type='project.create', commandId=command_id, projectId=project_id, payload=dict(name=name))
    path = f'/api/creation/projects/{project_id}'
    response = client.post(path + '/commands', json=command)
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'applied'
    return path, command, response.json()


def rename(command, name='Renamed', revision=1):
    return dict(type='project.rename', commandId=str(uuid4()), projectId=command['projectId'],
                payload=dict(name=name), expectedVersions=[dict(objectType='project', id=command['projectId'], revision=revision)])


def test_create_open_release_rename_and_reopen_via_typed_commands(api):
    client, local = api
    path, command, created = create(client)
    value = client.post(path + '/open').json()
    assert value['format'] == 'opendirector-project' and value['formatVersion'] == 2
    assert value['project']['name'] == 'New project'
    session = client.headers['x-opendirector-session']
    assert client.put('/api/creation/sessions/' + session, json={'projectId': command['projectId']}).status_code == 200
    change = rename(command)
    assert client.post(path + '/commands', json=change, headers={'X-OpenDirector-Session': str(uuid4())}).status_code == 409
    assert client.delete('/api/creation/sessions/' + session).status_code == 200
    response = client.post(path + '/commands', json=change)
    assert response.status_code == 200 and response.json()['status'] == 'applied'
    assert client.post(path + '/commands', json=change).json() == response.json()
    assert client.post(path + '/commands', json=command).json() == created
    assert client.get(path + '/receipts/' + command['commandId']).json() == created
    assert client.post(path + '/open').json()['project']['revision'] == 2
    events = client.get(path + '/changes', params={'after': 1}).json()
    assert [event['commandId'] for event in events['events']] == [change['commandId']]
    assert events['nextCursor'] == events['currentCursor'] == 2
    assert client.get('/api/creation/projects').json()['projects'][0]['name'] == 'Renamed'
    assert client.get('/api/projects').status_code == 404


def test_conflicting_command_id_and_stale_version_have_distinct_outcomes(api):
    client, _ = api
    path, command, created = create(client)
    forged = {**command, 'payload': dict(name='Changed input')}
    response = client.post(path + '/commands', json=forged)
    assert response.status_code == 409 and response.json()['code'] == 'command_conflict'
    assert client.post(path + '/commands', json=command).json() == created
    stale = rename(command, revision=9)
    receipt = client.post(path + '/commands', json=stale).json()
    assert receipt['status'] == 'rejected' and receipt['issues'][0]['code'] == 'revision_conflict'
    assert client.get(path + '/receipts/' + stale['commandId']).json() == receipt
    query_applied = client.post(path + '/queries', json=dict(
        queryId=str(uuid4()), projectId=command['projectId'], type='receipt.get', objectId=command['commandId']))
    assert query_applied.status_code == 200 and query_applied.json() == created
    query_rejected = client.post(path + '/queries', headers={'Accept-Language': 'en-US'}, json=dict(
        queryId=str(uuid4()), projectId=command['projectId'], type='receipt.get', objectId=stale['commandId']))
    assert query_rejected.status_code == 200
    assert query_rejected.json() == client.get(path + '/receipts/' + stale['commandId'], headers={'Accept-Language': 'en-US'}).json()
    query_missing = client.post(path + '/queries', json=dict(
        queryId=str(uuid4()), projectId=command['projectId'], type='receipt.get', objectId=str(uuid4())))
    assert query_missing.status_code == 404 and query_missing.json()['code'] == 'missing_receipt'
    assert len(client.get(path + '/changes').json()['events']) == 1
    assert client.get(path).json()['project']['revision'] == 1


def test_api_exposes_only_implemented_commands_and_never_accepts_snapshot_replacement(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_api_exposes_only_implemented_commands_and_never_accepts_snapshot_replacement(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_asset_list_accepts_visibility_filter_and_rejects_usage_values_in_its_place(api)


def check_api_exposes_only_implemented_commands_and_never_accepts_snapshot_replacement(api):
    client, _ = api
    path, command, _ = create(client)
    unsupported = dict(type='project.restore', commandId=str(uuid4()), projectId=command['projectId'], payload={},
        expectedVersions=[dict(objectType='project', id=command['projectId'], revision=1)])
    response = client.post(path + '/commands', json=unsupported)
    assert response.status_code == 501 and response.json()['code'] == 'capability_unsupported'
    assert client.get(path + '/receipts/' + unsupported['commandId']).status_code == 404
    forged = {**rename(command), 'apiKey': 'private-test-key'}
    response = client.post(path + '/commands', json=forged)
    assert response.status_code == 422 and 'private-test-key' not in response.text
    assert client.put(path, json=client.get(path).json()).status_code == 405
    wrong_project = f'/api/creation/projects/{uuid4()}/commands'
    assert client.post(wrong_project, json=command).status_code == 400
    assert len(client.get(path + '/changes').json()['events']) == 1


def test_storage_reports_how_a_deleted_project_leaves_the_disk(api):
    client, _ = api
    response = client.get('/api/creation/storage')
    assert response.status_code == 200
    assert set(response.json()) == {'projectDelete'}
    assert response.json()['projectDelete'] in {'recycle_bin', 'permanent'}


def test_navigation_catalog_defers_commit_checks_to_open(api):
    client, local = api
    path, command, _ = create(client)
    head = project_dir(local, command['projectId']) / 'commits' / f"{command['commandId']}.json"
    head.unlink()
    navigation = client.get('/api/creation/projects', params={'navigation': 'true'})
    assert navigation.is_success
    assert [row['id'] for row in navigation.json()['projects']] == [command['projectId']]
    assert client.post(path + '/open-canvas').status_code == 409
    full = client.get('/api/creation/projects').json()
    assert full['projects'] == []
    assert full['unreadable'][0]['id'] == command['projectId']


def test_lock_timeout_has_a_retryable_code_without_hiding_other_conflicts(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_lock_timeout_has_a_retryable_code_without_hiding_other_conflicts(api, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_disk_failure_has_no_premature_event_and_retry_recovers_same_receipt(api, monkeypatch)


def check_lock_timeout_has_a_retryable_code_without_hiding_other_conflicts(api, monkeypatch):
    from filelock import FileLock
    client, local = api
    path = local.state_dir / 'catalog.lock'
    monkeypatch.setattr(local, 'lock', FileLock(path, timeout=.05))
    project_id = str(uuid4())
    project = f'/api/creation/projects/{project_id}'
    command = dict(type='project.create', commandId=str(uuid4()), projectId=project_id,
                   payload=dict(name='Read during publication'))
    assert client.post(project + '/commands', json=command).is_success
    other_id = str(uuid4())
    other_project = f'/api/creation/projects/{other_id}'
    blocked_create = dict(type='project.create', commandId=str(uuid4()), projectId=other_id,
                          payload=dict(name='Blocked during catalog lock'))
    with FileLock(path):
        assert client.get('/api/creation/projects').status_code == 200
        assert client.get(project).json()['project']['id'] == project_id
        assert client.get(project + f'/views/{uuid4()}').status_code == 204
        assert client.post(project + '/open-canvas').status_code == 200
        response = client.post(other_project + '/commands', json=blocked_create)
    assert response.status_code == 409
    assert response.json()['code'] == 'storage_busy'
    assert response.headers['retry-after'] == '1'
    assert client.post(other_project + '/commands', json=blocked_create).status_code == 200


def test_unknown_and_legacy_projects_are_not_reinitialized(api):
    client, local = api
    legacy = legacy_project(local)
    response = client.get('/api/creation/projects/' + legacy['id'])
    assert response.status_code == 409 and response.json()['code'] == 'unsupported_format'
    assert client.get(f'/api/creation/projects/{uuid4()}').status_code == 404
    assert client.get('/api/creation/projects').json()['projects'] == []
    assert client.get('/api/projects').status_code == 404


def test_cleanup_api_removes_unreadable_projects_only(api, monkeypatch):
    client, local = api
    monkeypatch.setattr(creation_projects.recycle, 'remove',
                        lambda path, *, recoverable: shutil.rmtree(path))
    path, _, _ = create(client, 'Readable')
    legacy_project(local)
    listing = client.get('/api/creation/projects').json()
    assert [item['name'] for item in listing['projects']] == ['Readable']
    assert [item['name'] for item in listing['unreadable']] == ['Legacy']

    response = client.post('/api/creation/projects/cleanup')
    assert response.status_code == 200, response.text
    assert response.json() == dict(removed=['Legacy'], failed=[])
    assert client.get(path).json()['project']['name'] == 'Readable'
    assert client.get('/api/creation/projects').json()['unreadable'] == []
    assert client.post('/api/creation/projects/cleanup').json() == dict(removed=[], failed=[])


def test_views_queries_and_revision_scoped_history_do_not_replace_business_state(api):
    client, _ = api
    path, created, _ = create(client)
    assert client.post(path + '/open').status_code == 200
    item_id = str(uuid4())
    add = dict(commandId=str(uuid4()), projectId=created['projectId'], type='canvas.show',
        payload=dict(item=dict(id=item_id, projectId=created['projectId'], kind='text', title='Original', binding=dict(role='empty'))))
    assert client.post(path + '/commands', json=add).json()['status'] == 'applied'
    update = dict(commandId=str(uuid4()), projectId=created['projectId'], type='canvas.update',
        expectedVersions=[dict(objectType='canvas_item', id=item_id, revision=1)], payload=dict(itemId=item_id, title='Changed'))
    assert client.post(path + '/commands', json=update).json()['status'] == 'applied'
    query = dict(queryId=str(uuid4()), projectId=created['projectId'], type='object.get', objectId=item_id, revision=1)
    assert client.post(path + '/queries', json=query).json()['title'] == 'Original'
    assert client.post(path + '/queries', json={**query, 'revision': 2}).json()['title'] == 'Changed'
    projection = client.get(path + '/canvas').json()
    assert projection['visibleItemIds'] == [item_id]
    assert projection['capabilities'][item_id]['canEdit']
    cursor = projection['snapshot']['eventCursor']
    view_id = str(uuid4())
    view = dict(projectId=created['projectId'], clientId=view_id, viewport=dict(x=50, y=75, zoom=1.5), selectedItemIds=[item_id])
    assert client.get(path + '/views/' + view_id).status_code == 204
    assert client.put(path + '/views/' + view_id, json=view).status_code == 200
    assert client.get(path + '/views/' + view_id).json()['viewport'] == view['viewport']
    assert client.get(path).json()['eventCursor'] == cursor
    assert client.get(path + '/subscribe', params={'after': cursor + 100}).status_code == 409
    # Background checkpoint payloads cannot be used as an arbitrary object write.
    from test_creation_contracts import project_example
    forged = dict(commandId=str(uuid4()), projectId=created['projectId'], type='job.checkpoint',
                  payload=dict(job=project_example().jobs[0].model_dump(mode='json')))
    assert client.post(path + '/commands', json=forged).status_code == 403


def check_disk_failure_has_no_premature_event_and_retry_recovers_same_receipt(api, monkeypatch):
    client, _ = api
    path, command, _ = create(client)
    change = rename(command)
    def checkpoint(self, stage):
        if stage == 'bundle_written':
            raise OSError('injected disk failure')
    monkeypatch.setattr(CreationProjects, '_checkpoint', checkpoint)
    assert client.post(path + '/commands', json=change).status_code == 503
    # Queries cannot fall back to the old snapshot while recovery fails.
    assert client.get(path).status_code == 409
    assert client.get(path + '/changes').status_code == 409
    monkeypatch.setattr(CreationProjects, '_checkpoint', lambda self, stage: None)
    receipt = client.post(path + '/commands', json=change).json()
    assert receipt['status'] == 'applied' and receipt['eventCursor'] == 2
    assert client.get(path + '/receipts/' + change['commandId']).json() == receipt
    events = client.get(path + '/changes').json()['events']
    assert [event['cursor'] for event in events] == [1, 2]


def test_new_routes_keep_existing_local_request_protection(api):
    client, _ = api
    assert client.get('/api/creation/projects', headers={'Origin': 'https://untrusted.example'}).status_code == 403
    assert client.get('/api/creation/projects', headers={'X-OpenDirector-Request': ''}).status_code == 403


def test_app_assembly_recovers_a_previously_interrupted_commit(tmp_path):
    from opendirector.domain.creation.commands import parse_command
    local = LocalProjects(tmp_path)
    storage = CreationProjects(local)
    project_id = str(uuid4())
    command = parse_command(dict(type='project.create', projectId=project_id, commandId=str(uuid4()), payload=dict(name='Recovered')))
    def crash(stage):
        if stage == 'directory_ready':
            raise OSError('simulated shutdown')
    storage._checkpoint = crash
    with pytest.raises(OSError):
        storage.execute(command)
    app = create_app(LocalProjects(tmp_path))
    assert (project_dir(tmp_path, project_id) / 'project.json').is_file()
    with TestClient(app, headers={'X-OpenDirector-Request': '1'}) as client:
        path = '/api/creation/projects/' + project_id
        assert client.get(path).json()['project']['name'] == 'Recovered'
        assert client.get(path + '/receipts/' + str(command.commandId)).json()['status'] == 'applied'


def check_asset_list_accepts_visibility_filter_and_rejects_usage_values_in_its_place(api):
    client, _ = api
    path, command, _ = create(client)
    assert client.post(path + '/open').status_code == 200
    write = dict(type='asset.writeText', commandId=str(uuid4()), projectId=command['projectId'],
                 payload=dict(name='Unplaced.md', text='Unplaced'))
    assert client.post(path + '/commands', json=write).json()['status'] == 'applied'
    assert client.get(path + '/asset-list', params={'visibility': 'all'}).json()['total'] == 1
    assert client.get(path + '/asset-list', params={'visibility': 'hidden'}).json()['total'] == 1
    assert client.get(path + '/asset-list', params={'visibility': 'visible'}).json()['total'] == 0
    assert client.get(path + '/asset-list', params={'visibility': 'used'}).status_code == 422
    assert client.get(path + '/asset-list', params={'category': 'text'}).json()['counts']['text'] == 1
    assert client.get(path + '/asset-list', params={'category': 'image'}).json()['total'] == 0
    assert client.get(path + '/asset-list', params={'category': 'other'}).status_code == 422


def test_open_canvas_returns_one_snapshot_with_authoritative_reference_edges(api, monkeypatch):
    client, _ = api
    path, created, _ = create(client)
    project_id = created['projectId']
    assert client.post(path + '/open').status_code == 200
    source_spec, source_item = str(uuid4()), str(uuid4())
    target_spec, target_item = str(uuid4()), str(uuid4())
    write = dict(commandId=str(uuid4()), projectId=project_id, type='asset.writeText',
                 payload=dict(name='Source.md', text='v1'))
    assert client.post(path + '/commands', json=write).json()['status'] == 'applied'
    batch = dict(commandId=str(uuid4()), projectId=project_id, type='creation.batch', payload=dict(operations=[
        dict(type='generationSpec.create', payload=dict(
            spec=dict(id=source_spec, projectId=project_id, kind='text', purpose='draft'))),
        dict(type='canvas.show', payload=dict(item=dict(
            id=source_item, projectId=project_id, kind='text', title='Source',
            binding=dict(role='empty', draftSpec=dict(id=source_spec))))),
        dict(type='generationSpec.create', payload=dict(
            spec=dict(id=target_spec, projectId=project_id, kind='text', purpose='draft'))),
        dict(type='canvas.show', payload=dict(item=dict(
            id=target_item, projectId=project_id, kind='text', title='Target',
            binding=dict(role='empty', draftSpec=dict(id=target_spec))))),
    ]))
    response = client.post(path + '/commands', json=batch)
    assert response.status_code == 200 and response.json()['status'] == 'applied', response.text
    asset = client.get(path).json()['assets'][0]
    materialize = dict(commandId=str(uuid4()), projectId=project_id, type='canvas.materialize',
                       payload=dict(itemId=source_item, asset=dict(
                           assetId=asset['id'], revision=asset['revision'],
                           fingerprint=asset['fingerprint'], kind=asset['kind'])),
                       expectedVersions=[dict(objectType='canvas_item', id=source_item, revision=1)])
    assert client.post(path + '/commands', json=materialize).json()['status'] == 'applied'
    reference = dict(id=str(uuid4()), projectId=project_id, targetSpecId=target_spec,
                     binding='follow_current', source=dict(id=source_item))
    add = dict(commandId=str(uuid4()), projectId=project_id, type='reference.add',
               payload=dict(reference=reference),
               expectedVersions=[dict(objectType='generation_spec', id=target_spec, revision=1),
                                 dict(objectType='canvas_item', id=target_item, revision=1)])
    assert client.post(path + '/commands', json=add).json()['status'] == 'applied'

    # The route must read the project exactly once: one projects.open() snapshot
    # serves the canvas and its edges, with no extra snapshot() call.
    opens, snapshots = [], []
    original_open, original_snapshot = CreationProjects.open, CreationProjects.snapshot
    def counting_open(self, project_id_value, session):
        opens.append(str(project_id_value))
        return original_open(self, project_id_value, session)
    def counting_snapshot(self, project_id_value):
        snapshots.append(str(project_id_value))
        return original_snapshot(self, project_id_value)
    monkeypatch.setattr(CreationProjects, 'open', counting_open)
    monkeypatch.setattr(CreationProjects, 'snapshot', counting_snapshot)
    opened = client.post(path + '/open-canvas')
    assert opened.status_code == 200, opened.text
    assert opens == [project_id] and snapshots == []
    body = opened.json()
    assert body['snapshot']['format'] == 'opendirector-project'
    # The one snapshot drives both the canvas and its edges; GET /canvas is the
    # authority the previous client round trip used to fetch separately.
    projection = client.get(path + '/canvas').json()
    assert body['snapshot'] == projection['snapshot']
    assert body['edges'] == projection['edges']
    assert body['edges'] == [dict(referenceId=reference['id'], sourceItemId=source_item,
                                  targetSpecId=target_spec, state='pending')]
    assert body['texts'] == {asset['id']: 'v1'}
    deferred = client.post(path + '/open-canvas',
                           headers={'x-opendirector-defer-reference-checks': 'true'}).json()
    assert deferred['snapshot'] == body['snapshot']
    assert deferred['texts'] == body['texts']
    assert deferred['referenceChecksDeferred']
    assert deferred['edges'] == [{'referenceId': reference['id'], 'state': 'unknown'}]
    cursor = body['snapshot']['eventCursor']
    lazy = client.post(path + '/open-canvas', headers={
        'x-opendirector-allow-preview': 'true',
        'x-opendirector-defer-texts': 'true',
        'x-opendirector-view-client': str(uuid4()),
    }).json()
    assert lazy['snapshot'] == body['snapshot']
    assert lazy['textsDeferred'] and lazy['texts'] == {} and lazy['view'] is None
    assert client.get(path + '/canvas-texts', params={'cursor': cursor}).json() == {
        'cursor': cursor, 'texts': body['texts'],
    }
    assert client.get(path + '/canvas-texts', params={'cursor': cursor + 1}).json() == {
        'cursor': cursor, 'texts': {},
    }
    assert client.get(path + '/reference-evidence', params={'cursor': cursor}).json() == {
        'cursor': cursor, 'edges': body['edges'],
    }
    assert client.get(path + '/reference-evidence', params={'cursor': cursor + 1}).json() == {
        'cursor': cursor, 'edges': [],
    }
    # The no-flag open keeps its established bare snapshot response.
    plain = client.post(path + '/open').json()
    assert plain == body['snapshot']
    assert 'edges' not in plain
    assert client.post(path + '/open-canvas',
                       headers={'x-opendirector-session': ''}).status_code == 422


def _show_layout_item(project_id, kind, **item):
    if kind in {'text', 'video'}:
        item.setdefault('binding', dict(role='empty'))
    defaults = dict(id=str(uuid4()), projectId=project_id, kind=kind,
                    position=dict(x=0, y=0), width=900, height=160)
    payload = dict(item=defaults | item)
    if item.get('parentId') is not None:
        payload['positionSpace'] = 'parent'
    return dict(type='canvas.show', payload=payload)


def _layout_item_id(operation):
    return operation['payload']['item']['id']


def _layout_command(client, path, project_id, kind, payload, *, expected_versions=(), status='applied'):
    response = client.post(path + '/commands', json=dict(
        type=kind, commandId=str(uuid4()), projectId=project_id, payload=payload,
        expectedVersions=expected_versions,
    ))
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt['status'] == status, response.text
    return receipt


def _canvas_items(snapshot):
    return {item['id']: item for item in snapshot['canvasItems']}


def _bounds(item):
    x, y = item['position']['x'], item['position']['y']
    return x, y, x + item['width'], y + item['height']


def _assert_disjoint(items):
    for first, second in combinations(items, 2):
        x1, y1, right1, bottom1 = _bounds(first)
        x2, y2, right2, bottom2 = _bounds(second)
        assert right1 <= x2 or right2 <= x1 or bottom1 <= y2 or bottom2 <= y1, (first, second)


def test_run_layout_reflows_subsequent_rows_after_children_grow(api):
    client, _ = api
    path, command, _ = create(client)
    project_id = command['projectId']
    assert client.post(path + '/open').status_code == 200

    operations = []
    group_ids, child_ids, timeline_ids = [], [], []
    for name in ('A', 'B', 'C'):
        group = _show_layout_item(project_id, 'group', title=f'Run {name}',
                                  width=1200, height=300, autoLayout='pipeline')
        group_id = _layout_item_id(group)
        plan = _show_layout_item(project_id, 'text', title=f'Plan {name}', parentId=group_id)
        timeline_id = str(uuid4())
        document = dict(type='editor.create', payload=dict(document=dict(
            id=timeline_id, projectId=project_id, kind='timeline',
            data=dict(fps=24, width=1920, height=1080,
                      tracks=[dict(id='visual', kind='visual', title='Visual')]),
        )))
        timeline = _show_layout_item(project_id, 'timeline', title=f'Timeline {name}', parentId=group_id,
                                     binding=dict(role='editor', objectRef=dict(id=timeline_id, kind='timeline')))
        operations.extend((group, plan, document, timeline))
        group_ids.append(group_id)
        child_ids.append((_layout_item_id(plan), _layout_item_id(timeline)))
        timeline_ids.append(timeline_id)

    _layout_command(client, path, project_id, 'creation.batch', dict(operations=operations))
    initial = client.get(path).json()
    before = _canvas_items(initial)
    a, b, c = group_ids
    assert before[a]['position']['y'] == before[b]['position']['y'] < before[c]['position']['y']
    _assert_disjoint([before[key] for key in group_ids])

    clips = [_show_layout_item(project_id, 'video', title=name, parentId=a) for name in ('Q2', 'W4')]
    _layout_command(client, path, project_id, 'creation.batch', dict(operations=clips))
    reopened = client.post(path + '/open-canvas')
    assert reopened.status_code == 200, reopened.text
    canvas = reopened.json()
    after = _canvas_items(canvas['snapshot'])
    assert after[a]['height'] > before[a]['height']
    assert after[b] == before[b]
    assert after[c]['position']['y'] > before[c]['position']['y']
    _assert_disjoint([after[key] for key in group_ids])

    for (plan_id, timeline_node_id), group_id, timeline_id in zip(child_ids, group_ids, timeline_ids):
        assert after[plan_id]['parentId'] == after[timeline_node_id]['parentId'] == group_id
        assert after[timeline_node_id]['binding']['objectRef']['id'] == timeline_id
        assert after[plan_id]['position'] == before[plan_id]['position']
        assert after[timeline_node_id]['position'] == before[timeline_node_id]['position']
    assert canvas['snapshot']['editorDocuments'] == initial['editorDocuments']
    clip_ids = [_layout_item_id(clip) for clip in clips]
    assert set(clip_ids) <= set(client.get(path + '/canvas').json()['visibleItemIds'])
    children = [after[key] for key in (*child_ids[0], *clip_ids)]
    _assert_disjoint(children)
    for child in children:
        assert child['parentId'] == a
        left, top, right, bottom = _bounds(child)
        assert 0 <= left < right <= after[a]['width']
        assert 0 <= top < bottom <= after[a]['height']

    _layout_command(client, path, project_id, 'canvas.layoutPipelines', {}, status='noop')
    assert _canvas_items(client.get(path).json()) == after


def test_run_layout_respects_locked_runs_and_ordinary_root_items(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_run_layout_respects_locked_runs_and_ordinary_root_items(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_run_layout_rejects_intersecting_locked_runs_atomically(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_run_layout_shares_material_but_rejects_shared_editable_objects(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_run_layout_rejects_unrepresentable_placement(api)


def check_run_layout_respects_locked_runs_and_ordinary_root_items(api):
    client, _ = api
    path, command, _ = create(client)
    project_id = command['projectId']
    assert client.post(path + '/open').status_code == 200

    fixed = _show_layout_item(project_id, 'group', title='Locked Run', width=650,
                              height=480, position=dict(x=1100, y=0), autoLayout='pipeline', locked=True)
    ordinary = _show_layout_item(project_id, 'text', title='Source', width=1000, height=480)
    managed = _show_layout_item(project_id, 'group', title='Run to arrange', width=1200, height=300)
    fixed_id, ordinary_id, managed_id = map(_layout_item_id, (fixed, ordinary, managed))
    _layout_command(client, path, project_id, 'creation.batch',
                    dict(operations=[fixed, ordinary, managed]))

    before = _canvas_items(client.get(path).json())
    assert before[managed_id]['position'] == before[ordinary_id]['position']
    _layout_command(client, path, project_id, 'canvas.update',
                    dict(itemId=managed_id, autoLayout='pipeline'),
                    expected_versions=[dict(objectType='canvas_item', id=managed_id,
                                            revision=before[managed_id]['revision'])])
    after = _canvas_items(client.get(path).json())
    assert after[fixed_id] == before[fixed_id]
    assert after[ordinary_id] == before[ordinary_id]
    assert after[managed_id]['autoLayout'] == 'pipeline'
    _assert_disjoint([after[key] for key in (fixed_id, ordinary_id, managed_id)])

    child = _show_layout_item(project_id, 'text', parentId=fixed_id)
    added = client.post(path + '/commands', json={
        **child, 'commandId': str(uuid4()), 'projectId': project_id,
    }).json()
    assert added['status'] == 'rejected', added
    assert added['issues'][0]['code'] == 'role_restricted'

    stale = client.post(path + '/commands', json=dict(
        type='canvas.update', commandId=str(uuid4()), projectId=project_id,
        expectedVersions=[dict(objectType='canvas_item', id=managed_id, revision=before[managed_id]['revision'])],
        payload=dict(itemId=managed_id, autoLayout='free'),
    ))
    assert stale.status_code == 200, stale.text
    assert stale.json()['status'] == 'rejected', stale.text
    assert stale.json()['issues'][0]['code'] == 'revision_conflict'
    assert _canvas_items(client.get(path).json()) == after


def check_run_layout_rejects_intersecting_locked_runs_atomically(api):
    client, _ = api
    path, command, _ = create(client)
    project_id = command['projectId']
    assert client.post(path + '/open').status_code == 200

    operations = [_show_layout_item(project_id, 'group', title=title, autoLayout='pipeline', locked=True)
                  for title in ('First', 'Second')]
    response = client.post(path + '/commands', json=dict(
        type='creation.batch', commandId=str(uuid4()), projectId=project_id,
        payload=dict(operations=operations),
    ))
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt['status'] == 'rejected', response.text
    issue, = receipt['issues']
    assert issue['code'] == 'canvas_run_layout_conflict'
    assert {issue['objectId'], issue['relatedObjectId']} == {_layout_item_id(item) for item in operations}
    assert _canvas_items(client.get(path).json()) == {}


def check_run_layout_shares_material_but_rejects_shared_editable_objects(api):
    client, _ = api
    path, command, _ = create(client)
    project_id = command['projectId']
    assert client.post(path + '/open').status_code == 200
    _layout_command(client, path, project_id, 'asset.writeText', dict(name='Source.md', text='Shared source'))
    asset, = client.get(path).json()['assets']
    material = dict(role='material', objectRef=dict(
        assetId=asset['id'], revision=asset['revision'], fingerprint=asset['fingerprint'], kind='text',
    ))
    runs = [_show_layout_item(project_id, 'group', autoLayout='pipeline') for _ in range(2)]
    run_ids = [_layout_item_id(run) for run in runs]
    sources = [_show_layout_item(project_id, 'text', parentId=run_id, binding=material) for run_id in run_ids]
    _layout_command(client, path, project_id, 'creation.batch', dict(operations=[*runs, *sources]))
    before = client.get(path).json()
    before_items = _canvas_items(before)
    assert {before_items[_layout_item_id(source)]['parentId'] for source in sources} == set(run_ids)
    assert all(before_items[_layout_item_id(source)]['binding']['objectRef']['assetId'] == asset['id']
               for source in sources)

    timeline_id, spec_id = str(uuid4()), str(uuid4())
    document = dict(type='editor.create', payload=dict(document=dict(
        id=timeline_id, projectId=project_id, kind='timeline',
        data=dict(fps=24, width=1920, height=1080,
                  tracks=[dict(id='visual', kind='visual', title='Visual')]),
    )))
    spec = dict(type='generationSpec.create', payload=dict(spec=dict(
        id=spec_id, projectId=project_id, kind='text', purpose='draft',
    )))
    for create_object, kind, binding in (
        (document, 'timeline', dict(role='editor', objectRef=dict(id=timeline_id, kind='timeline'))),
        (spec, 'text', dict(role='empty', draftSpec=dict(id=spec_id))),
    ):
        shared = [_show_layout_item(project_id, kind, parentId=run_id, binding=binding) for run_id in run_ids]
        response = client.post(path + '/commands', json=dict(
            type='creation.batch', commandId=str(uuid4()), projectId=project_id,
            payload=dict(operations=[create_object, *shared]),
        ))
        assert response.status_code == 200, response.text
        receipt = response.json()
        assert receipt['status'] == 'rejected', response.text
        issue, = receipt['issues']
        assert issue['code'] == 'canvas_run_layout_shared_object'
        assert {issue['objectId'], issue['relatedObjectId']} == set(run_ids)
        assert client.get(path).json() == before


def check_run_layout_rejects_unrepresentable_placement(api):
    client, _ = api
    path, command, _ = create(client)
    project_id = command['projectId']
    assert client.post(path + '/open').status_code == 200
    before = client.get(path).json()
    obstacle = _show_layout_item(project_id, 'group', width=3000, height=1e20)
    run = _show_layout_item(project_id, 'group', width=2000, autoLayout='pipeline')
    receipt = client.post(path + '/commands', json=dict(
        type='creation.batch', projectId=project_id, commandId=str(uuid4()),
        payload=dict(operations=[obstacle, run]),
    )).json()
    assert receipt['status'] == 'rejected', receipt
    assert receipt['issues'][0]['code'] == 'canvas_run_layout_extent'
    assert client.get(path).json() == before


def test_publish_segment_plan_persists_a_read_only_card(api, tmp_path):
    client, _ = api
    path, created, _ = create(client, 'Segment plan')
    project_id = created['projectId']
    assert client.post(path + '/open').is_success
    source_path = tmp_path / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=64x64:r=24',
         '-frames:v', '24', '-c:v', 'mpeg4', str(source_path)], check=True)
    handle = str(uuid4())
    assert client.put(f'{path}/uploads/{handle}', content=source_path.read_bytes(),
                      headers={'X-Asset-Name': 'source.mp4'}).is_success
    imported = _layout_command(client, path, project_id, 'asset.import',
                               dict(uploadHandle=handle, name='source.mp4', expectedKind='video'))
    asset = client.get(f'{path}/assets/{imported["changed"][0]["id"]}').json()
    source = dict(assetId=asset['id'], revision=asset['revision'], fingerprint=asset['fingerprint'], kind='video')

    group = _show_layout_item(project_id, 'group', title='Replacement')
    group_id = _layout_item_id(group)
    spec_id = str(uuid4())
    segment = _show_layout_item(project_id, 'video', title='First segment', parentId=group_id,
                                binding=dict(role='generation', objectRef=dict(id=spec_id)))
    segment_id = _layout_item_id(segment)
    timeline_id = str(uuid4())
    timeline = _show_layout_item(project_id, 'timeline', title='Timeline', parentId=group_id,
                                 binding=dict(role='editor', objectRef=dict(id=timeline_id, kind='timeline')))
    operations = [
        group,
        dict(type='generationSpec.create', payload=dict(spec=dict(
            id=spec_id, projectId=project_id, kind='video', purpose='generation'))),
        segment,
        dict(type='editor.create', payload=dict(document=dict(
            id=timeline_id, projectId=project_id, kind='timeline',
            data=dict(fps=24, width=64, height=64, tracks=[dict(id='visual', kind='visual', title='Visual')])))),
        timeline,
    ]
    _layout_command(client, path, project_id, 'creation.batch', dict(operations=operations))
    payload = dict(groupId=group_id, planLocale='en-US', planNotes='Keep the final half.',
                   plan=dict(source=source, fps=24, frameCount=24, entries=[
                       dict(kind='generated', sourceStart=0, sourceEnd=12, itemId=segment_id, shot='first',
                            step=dict(kind='anchor')),
                       dict(kind='source', sourceStart=12, sourceEnd=24),
                   ]),
                   assembly=dict(timelineItemId=_layout_item_id(timeline), outputItemId=str(uuid4()),
                                 clips=[dict(itemId=segment_id, inFrame=0, outFrame=12)]))
    version = dict(objectType='canvas_item', id=group_id, revision=1)
    _layout_command(client, path, project_id, 'group.saveRunPlan', payload, expected_versions=[version])
    saved = _canvas_items(client.get(path).json())
    assert saved[group_id]['draftRunPlan']['source'] == source
    assert 'runPlanItemId' not in saved[group_id]

    publication = dict(type='group.publishRun', commandId=str(uuid4()), projectId=project_id, payload=payload,
                       expectedVersions=[dict(version, revision=saved[group_id]['revision'])])
    wrong_count = {**payload['plan'], 'frameCount': 25, 'entries': [
        payload['plan']['entries'][0], {'kind': 'source', 'sourceStart': 12, 'sourceEnd': 25},
    ]}
    invalid = client.post(f'{path}/commands', json={**publication, 'commandId': str(uuid4()),
                          'payload': {**payload, 'plan': wrong_count}})
    assert invalid.status_code == 409 and invalid.json()['code'] == 'reference_invalid'
    assert 'runPlanItemId' not in _canvas_items(client.get(path).json())[group_id]

    response = client.post(f'{path}/commands', json=publication)
    assert response.is_success and response.json()['status'] == 'applied', response.text
    assert response.json()['jobIds'] == []
    assert client.post(f'{path}/commands', json=publication).json() == response.json()
    published = _canvas_items(client.post(f'{path}/open').json())
    card = published[published[group_id]['runPlanItemId']]
    assert card['locked'] and card['parentId'] == group_id
    markdown = client.get(f'{path}/assets/{card["binding"]["objectRef"]["assetId"]}/content')
    assert markdown.is_success and '| Source frames |' in markdown.text
    assert 'First segment' in markdown.text and 'Keep the final half.' in markdown.text
    _layout_command(client, path, project_id, 'canvas.update', dict(itemId=card['id'], locked=False),
                    expected_versions=[dict(objectType='canvas_item', id=card['id'], revision=card['revision'])],
                    status='rejected')


def test_canvas_owner_survives_expiry_and_server_restart_until_takeover(tmp_path, monkeypatch):
    from opendirector.infrastructure import local_projects

    owner, preview = str(uuid4()), str(uuid4())
    allow_preview = {'X-OpenDirector-Allow-Preview': 'true'}
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': owner}
    with TestClient(create_app(LocalProjects(tmp_path)), headers=headers) as client:
        path, command, _ = create(client)
        opened = client.post(path + '/open-canvas', headers=allow_preview)
        assert opened.json()['editing'] == {'mode': 'edit'}

    clock = local_projects.time.time
    future = clock() + LocalProjects.LEASE_SECONDS + 1
    monkeypatch.setattr(local_projects.time, 'time', lambda: future)
    restarted = LocalProjects(tmp_path)
    with TestClient(create_app(restarted), headers={'X-OpenDirector-Request': '1'}) as other:
        viewer = {'X-OpenDirector-Session': preview}
        editor = {'X-OpenDirector-Session': owner}
        assert other.post(path + '/open-canvas', headers={**allow_preview, **viewer}).json()['editing'] == {'mode': 'preview'}
        assert other.get(path + '/edit-session', headers=editor).json() == {'mode': 'edit'}
        assert other.post(path + '/edit-session', headers=viewer).json() == {'mode': 'edit'}
        assert other.get(path + '/edit-session', headers=editor).json() == {'mode': 'preview'}
        assert other.post(path + '/commands', json=rename(command), headers=editor).status_code == 409
        assert other.delete('/api/creation/sessions/' + preview).is_success
        assert other.post(path + '/open-canvas', headers={**allow_preview, **editor}).json()['editing'] == {'mode': 'edit'}


def test_uploads_can_be_staged_during_project_publication(api, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    client, _ = api
    path, command, _ = create(client)
    assert client.post(path + '/open').status_code == 200
    publishing, resume = Event(), Event()

    def pause(self, stage):
        if stage == 'bundle_written':
            publishing.set()
            assert resume.wait(10)

    monkeypatch.setattr(CreationProjects, '_checkpoint', pause)
    change = dict(type='asset.writeText', commandId=str(uuid4()), projectId=command['projectId'],
                  payload=dict(name='Published.txt', text='content'))
    upload = f'{path}/uploads/{uuid4()}'
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, path + '/commands', json=change)
        try:
            assert publishing.wait(5)
            response = client.put(upload, content=b'upload content', headers={'X-Asset-Name': 'upload.bin'})
            assert response.status_code == 200, response.text
            assert response.json()['status'] == 'ready'
            assert client.get(upload).json() == response.json()
            denied = client.get(upload, headers={'X-OpenDirector-Session': str(uuid4())})
            assert denied.status_code == 409 and denied.json()['code'] == 'session_expired'
            assert not pending.done()
        finally:
            resume.set()
        assert pending.result(timeout=5).json()['status'] == 'applied'


@pytest.mark.anyio
async def test_event_hub_coalesces_dirty_flags_and_preserves_terminal_phase():
    hub = ProjectEventHub()
    pid = uuid4()
    sub = hub.subscribe(pid, session_id='sess-1')
    hub.publish_commit(pid)
    hub.publish_commit(pid)
    hub.publish_edit_session(pid)
    hub.publish_job_phase(pid, 'job-1', 'running')
    hub.publish_job_phase(pid, 'job-1', None)
    hub.publish_job_phase(pid, 'job-2', 'finishing')
    hub.publish_job_activity(pid, 'job-2', {'stage': 'queued', 'confirmedAt': 10})
    hub.publish_job_activity(pid, 'job-2', {'stage': 'running', 'confirmedAt': 20})
    hub.publish_assistant_runs(pid, {'active': ['conv-2']}, 'conv-2')
    hub.publish_assistant_runs(pid, {'active': []}, 'conv-2')
    hub.publish_assistant_runs(pid, {'active': ['conv-1']}, 'conv-1')
    commit, edit, runs, phases, activity, deleted = hub.drain(sub)
    assert commit is True
    assert edit is True
    assert runs == {'active': ['conv-1'], 'changedConversationIds': ['conv-1', 'conv-2']}
    assert phases == {'job-1': None, 'job-2': 'finishing'}
    assert activity == {'job-2': {'stage': 'running', 'confirmedAt': 20}}
    assert deleted is False
    assert hub.snapshot_job_phases(pid) == {'job-2': 'finishing'}
    assert hub.snapshot_job_activity(pid) == {'job-2': {'stage': 'running', 'confirmedAt': 20}}
    assert hub.snapshot_assistant_runs(pid) == {'active': ['conv-1']}

    hub.publish_assistant_runs(pid, {'active': []}, 'conv-1')
    hub.publish_job_activity(pid, 'job-2', None)
    commit, edit, runs, phases, activity, deleted = hub.drain(sub)
    assert runs == {'active': [], 'changedConversationIds': ['conv-1']}
    assert activity == {'job-2': None}
    assert hub.snapshot_job_activity(pid) == {}
    hub.publish_project_deleted(pid)
    commit, edit, runs, phases, activity, deleted = hub.drain(sub)
    assert deleted is True
    assert hub.snapshot_job_phases(pid) == {}
    assert hub.snapshot_job_activity(pid) == {}
    assert hub.snapshot_assistant_runs(pid) == {'active': []}
    hub.unsubscribe(sub)


def test_probe_db_data_version_and_manifest_stat_detect_cross_process_mutations(tmp_path):
    store = LocalProjects(tmp_path)
    pid = str(uuid4())
    before_db = probe_db_data_version(store.database)
    with store.transaction() as db:
        store.acquire_edit_lease(db, {'id': pid, 'path': ''}, str(uuid4()), persistent=True)
    after_db = probe_db_data_version(store.database)
    assert after_db is not None
    assert after_db != before_db

    manifest = tmp_path / 'project.json'
    assert probe_manifest_stat(manifest) is None
    manifest.write_text('{"head": "a"}', encoding='utf-8')
    first_stat = probe_manifest_stat(manifest)
    assert first_stat is not None
    manifest.write_text('{"head": "b", "cursor": 2}', encoding='utf-8')
    second_stat = probe_manifest_stat(manifest)
    assert second_stat != first_stat


@pytest.mark.anyio
async def test_subscribe_protocol_2_emits_bootstrap_hub_frames_and_deletion(tmp_path_factory):
    for commit_during_subscribe in [False, True]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            await check_subscribe_protocol_2_emits_bootstrap_hub_frames_and_deletion(tmp_path, monkeypatch, commit_during_subscribe)


async def check_subscribe_protocol_2_emits_bootstrap_hub_frames_and_deletion(tmp_path, monkeypatch, commit_during_subscribe):
    local = LocalProjects(tmp_path)
    app = create_app(local)
    hub: ProjectEventHub = app.state.event_hub
    owner = str(uuid4())
    other = str(uuid4())
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': owner}
    with TestClient(app, headers=headers) as client:
        path, command, _ = create(client, name='Hub Project')
        project_id = command['projectId']
        change = rename(command)

        def rename_and_open():
            assert client.post(path + '/commands', json=change).json()['status'] == 'applied'
            opened = client.post(path + '/open-canvas', headers={'X-OpenDirector-Allow-Preview': 'true'})
            assert opened.status_code == 200

        if not commit_during_subscribe:
            rename_and_open()
        read_changes = CreationProjects.changes
        calls = []

        def paged(projects, pid, *, after):
            calls.append(after)
            if not commit_during_subscribe and calls == [0, 1]:
                raise Timeout('test contention')
            page = read_changes(projects, pid, after=after, limit=1)
            if commit_during_subscribe and calls == [0]:
                rename_and_open()
            return page

        monkeypatch.setattr(CreationProjects, 'changes', paged)
        hub.publish_job_phase(project_id, 'job-boot', 'running')
        hub.publish_job_activity(project_id, 'job-boot', {'stage': 'queued', 'confirmedAt': 10})
        hub.publish_assistant_runs(project_id, {'active': ['conv-boot']})

        chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
        disconnect = asyncio.Event()
        status_code: list[int] = []

        async def receive():
            await disconnect.wait()
            return {'type': 'http.disconnect'}

        async def send(message):
            if message['type'] == 'http.response.start':
                status_code.append(message['status'])
            elif message['type'] == 'http.response.body':
                body = message.get('body', b'')
                if body:
                    await chunks.put(body)
                if not message.get('more_body', False):
                    await chunks.put(None)

        scope = {
            'type': 'http',
            'asgi': {'version': '3.0'},
            'http_version': '1.1',
            'method': 'GET',
            'scheme': 'http',
            'server': ('127.0.0.1', 80),
            'client': ('127.0.0.1', 12345),
            'path': f'{path}/subscribe',
            'raw_path': f'{path}/subscribe'.encode('ascii'),
            'query_string': b'after=0&protocol=2',
            'headers': [
                (b'host', b'127.0.0.1'),
                (b'x-opendirector-request', b'1'),
                (b'x-opendirector-session', owner.encode('ascii')),
            ],
        }

        stream_task = asyncio.create_task(app(scope, receive, send))
        buf = ''

        async def next_frame() -> dict:
            nonlocal buf
            while True:
                while '\n' in buf:
                    line, buf = buf.split('\n', 1)
                    if line.strip():
                        return json.loads(line)
                part = await asyncio.wait_for(chunks.get(), timeout=5)
                assert part is not None, 'stream ended unexpectedly'
                buf += part.decode('utf-8')

        try:
            first = await next_frame()
            assert status_code == [200]
            assert first['type'] == 'bootstrap'
            assert first['projectId'] == project_id
            assert first['data']['eventCursor'] == (1 if commit_during_subscribe else 2)
            assert first['data']['editSession'] == {'mode': 'edit'}
            with local.transaction() as db:
                assert local.editor(db, project_id)['conn_count'] == 1
            assert first['data']['jobPhases'] == {'job-boot': 'running'}
            assert first['data']['jobActivity'] == {'job-boot': {'stage': 'queued', 'confirmedAt': 10}}
            assert first['data']['assistantRuns'] == {'active': ['conv-boot']}

            initial_event = await next_frame()
            assert initial_event['type'] == 'project_event'
            assert initial_event['data']['cursor'] == 1

            replay = await asyncio.wait_for(next_frame(), timeout=4)
            assert replay['type'] == 'project_event'
            assert replay['data']['cursor'] == 2
            assert replay['data']['commandId'] == change['commandId']
            assert calls == ([0, 1] if commit_during_subscribe else [0, 1, 1])

            hub.publish_job_phase(project_id, 'job-boot', None)
            hub.publish_job_activity(project_id, 'job-boot', None)
            hub.publish_assistant_runs(project_id, {'active': []})
            takeover = await asyncio.to_thread(
                client.post,
                path + '/edit-session',
                headers={'X-OpenDirector-Session': other},
            )
            assert takeover.status_code == 200
            with local.transaction() as db:
                assert not db.execute('SELECT 1 FROM session_streams').fetchone()

            frames: list[dict] = []
            seen_types: set[str] = set()
            for _ in range(12):
                msg = await next_frame()
                frames.append(msg)
                seen_types.add(msg['type'])
                if {'edit_session', 'assistant_runs', 'job_phase', 'job_activity'} <= seen_types:
                    break
            assert {'edit_session', 'assistant_runs', 'job_phase', 'job_activity'} <= seen_types
            assert [f for f in frames if f['type'] == 'edit_session'][-1]['data'] == {'mode': 'preview'}
            assert [f for f in frames if f['type'] == 'job_phase'][-1]['data'] == {'jobId': 'job-boot', 'phase': None}
            assert [f for f in frames if f['type'] == 'job_activity'][-1]['data'] == {'jobId': 'job-boot', 'activity': None}

            hub.publish_project_deleted(project_id)
            deleted_frame = await next_frame()
            assert deleted_frame == {'type': 'project_deleted', 'projectId': project_id, 'data': {}}
            end_marker = await asyncio.wait_for(chunks.get(), timeout=5)
            assert end_marker is None
        finally:
            disconnect.set()
            await asyncio.wait_for(stream_task, timeout=5)


@pytest.mark.anyio
async def test_notification_burst_queues_one_wakeup_until_drain(monkeypatch):
    hub = ProjectEventHub()
    pid = uuid4()
    sub = hub.subscribe(pid)
    callbacks = []
    with monkeypatch.context() as patch:
        patch.setattr(sub.loop, 'call_soon_threadsafe', callbacks.append)
        for _ in range(1000):
            hub.publish_job_phase(pid, 'job', 'running')
        hub.publish_job_phase(pid, 'job', None)
        assert len(callbacks) == 1
        callbacks.pop()()
        assert hub.drain(sub)[3] == {'job': None}
        hub.publish_commit(pid)
        assert len(callbacks) == 1
    hub.unsubscribe(sub)


@pytest.mark.anyio
async def test_subscription_follows_project_when_another_project_reuses_its_old_name(tmp_path):
    reader = CreationProjects(LocalProjects(tmp_path))
    writer = CreationProjects(LocalProjects(tmp_path))

    def create_project():
        command = dict(type='project.create', commandId=str(uuid4()), projectId=str(uuid4()), payload={'name': 'A'})
        assert writer.execute(parse_command(command)).status == 'applied'
        return command

    async def receive():
        await asyncio.Event().wait()

    project = create_project()
    project_id = UUID(project['projectId'])
    subscribe = next(route.endpoint for route in creation_routes(reader).routes if route.path.endswith('/subscribe'))
    response = await subscribe(project_id, Request({'type': 'http'}, receive), after=1, protocol=2, x_opendirector_session=None)
    stream = response.body_iterator
    try:
        assert json.loads(await anext(stream))['data']['eventCursor'] == 1
        for revision, name in enumerate(('B', 'C'), start=1):
            change = rename(project, name, revision)
            assert writer.execute(parse_command(change)).status == 'applied'
            if revision == 1:
                create_project()
            frame = await asyncio.wait_for(anext(stream), timeout=5)
            assert frame.strip(), f'Missing rename to {name}'
            event = json.loads(frame)
            assert event['type'] == 'project_event'
            assert event['projectId'] == project['projectId']
            assert event['data']['cursor'] == revision + 1
            assert event['data']['commandId'] == change['commandId']
    finally:
        await stream.aclose()


def test_reloaded_editor_survives_inflight_open_from_previous_page(tmp_path_factory):
    for endpoint in ['open', 'open-canvas']:
        tmp_path = tmp_path_factory.mktemp('case')
        with make_api_case(tmp_path) as api:
            with pytest.MonkeyPatch.context() as monkeypatch:
                check_reloaded_editor_survives_inflight_open_from_previous_page(api, monkeypatch, endpoint)


def check_reloaded_editor_survives_inflight_open_from_previous_page(api, monkeypatch, endpoint):
    client, local = api
    path, command, _ = create(client)
    session = client.headers['X-OpenDirector-Session']
    pid = command['projectId']
    headers = {'X-OpenDirector-Allow-Preview': 'true', 'X-OpenDirector-Client-Partition': 'profile'}
    old = {**headers, 'X-OpenDirector-Page': 'old'}
    new = {**headers, 'X-OpenDirector-Page': 'new'}
    assert client.post(path + '/open-canvas', headers=old).is_success
    reap = local.reap_streams

    def reload_before_publish(*args):
        monkeypatch.setattr(local, 'reap_streams', reap)
        assert client.post(path + '/open-canvas', headers=new).json()['editing'] == {'mode': 'edit'}
        assert local.attach_stream(session, pid, 'new')
        reap(*args)

    monkeypatch.setattr(local, 'reap_streams', reload_before_publish)
    stale = client.post(path + '/' + endpoint, headers=old)
    assert stale.status_code == 409 and stale.json()['code'] == 'session_expired'
    assert client.delete('/api/creation/sessions/' + session, headers=old).is_success
    with local.lease_db_read() as db:
        assert local.editor(db, pid)['conn_count'] == 1
    assert client.get(path + '/edit-session', headers=new).json() == {'mode': 'edit'}


def test_old_pagehide_and_disconnect_cannot_release_reloaded_editor(api):
    client, local = api
    path, command, _ = create(client)
    session = client.headers['X-OpenDirector-Session']
    pid = command['projectId']
    headers = {'X-OpenDirector-Allow-Preview': 'true', 'X-OpenDirector-Client-Partition': 'profile'}
    old = {**headers, 'X-OpenDirector-Page': 'old'}
    new = {**headers, 'X-OpenDirector-Page': 'new'}
    for page in (old, new):
        assert client.post(path + '/open-canvas', headers=page).json()['editing'] == {'mode': 'edit'}
        if page is old:
            old_stream = local.attach_stream(session, pid, 'old')
            assert old_stream
    assert not local.attach_stream(session, pid, 'old')
    assert local.attach_stream(session, pid, 'new')
    local.detach_stream(old_stream)
    assert client.delete('/api/creation/sessions/' + session, headers=old).is_success
    with local.transaction() as db:
        assert local.editor(db, pid)['conn_count'] == 1
    assert client.get(path + '/edit-session').json() == {'mode': 'edit'}
    assert client.delete('/api/creation/sessions/' + session, headers=new).is_success
    assert client.get(path + '/edit-session').json() == {'mode': 'preview'}
    with local.transaction() as db:
        assert not db.execute('SELECT 1 FROM session_streams').fetchone()


# Rename

def test_native_rename_never_replaces_even_an_empty_destination(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    (source / "keep").write_text("original")
    with pytest.raises((ProjectError, OSError)):
        rename_path(source, target)
    assert (source / "keep").read_text() == "original"
    assert target.is_dir()


def test_rename_without_noreplace_support_still_never_replaces(tmp_path_factory):
    for directory in [False, True]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            tmp_path = tmp_path_factory.mktemp('case')
            check_rename_without_noreplace_support_still_never_replaces(tmp_path, monkeypatch, directory)


def check_rename_without_noreplace_support_still_never_replaces(tmp_path, monkeypatch, directory):
    """NFS rejects RENAME_NOREPLACE with EINVAL; files fall back to link+unlink, directories to a checked rename."""
    import ctypes
    import errno

    from opendirector.infrastructure import rename

    class Library:
        def __init__(self, *args, **kwargs):
            def unsupported(*arguments):
                ctypes.set_errno(errno.EINVAL)
                return -1
            self.renameat2 = self.renamex_np = unsupported

    monkeypatch.setattr(rename.ctypes, "CDLL", Library)
    source, target = tmp_path / "source", tmp_path / "target"
    if directory:
        source.mkdir()
        (source / "keep").write_text("original")
    else:
        source.write_text("original")
    rename_path(source, target)
    assert not source.exists() and ((target / "keep") if directory else target).read_text() == "original"
    if directory:
        source.mkdir()
    else:
        source.write_text("new")
    with pytest.raises(ProjectError, match="已存在"):
        rename_path(source, target)
    assert source.exists() and ((target / "keep") if directory else target).read_text() == "original"
