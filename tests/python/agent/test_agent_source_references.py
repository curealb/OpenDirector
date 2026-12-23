import json
import os
import subprocess
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace as NS
from uuid import UUID, uuid4, uuid5

import pytest
from fastapi.testclient import TestClient
from opendirector.agent import conversations as disk_store
from opendirector.agent.canvas_links import (
    canvas_link_guide,
    canvas_link_rule,
    canvas_links_for_text,
    format_canvas_link,
    link_targets,
    resolve_canvas_link,
    with_canvas_links,
)
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector_api import agent
from opendirector_api.main import create_app
from PIL import Image
from process_helpers import python_cli

# Agent source references

# Real assistant admission, CLI, tool dispatch and persistence with a scripted ACP peer.


ACP_PEER = r'''
import json, os, shlex, subprocess, sys
from pathlib import Path
from uuid import uuid4

def send(**record):
    print(json.dumps(dict(jsonrpc='2.0', **record)), flush=True)

def cli(*args, payload=None):
    result = subprocess.run(['opendirector', *args], text=True,
                            input=json.dumps(payload) if payload is not None else None,
                            capture_output=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)
    return json.loads(result.stdout)

for line in sys.stdin:
    request = json.loads(line)
    method = request['method']
    if method == 'initialize':
        result = {'protocolVersion': 1}
    elif method in {'session/new', 'session/resume'}:
        result = {'sessionId': 'source-reference-test', 'configOptions': []}
    elif method == 'session/close':
        send(id=request['id'], result={})
        break
    elif method == 'session/prompt':
        user = request['params']['prompt'][-1]['text']
        observed = next((line.removeprefix('Project references in chat order: ')
                         for line in user.splitlines() if line.startswith('Project references in chat order: ')), '[]')
        project = cli('project', 'show')
        refs = project['turnReferences']
        assert refs == json.loads(observed)
        pid = project['project']['id']
        if 'Generate an image' in user:
            model = os.environ['SOURCE_TEST_IMAGE_MODEL']
            spec_id, item_id = str(uuid4()), str(uuid4())
            spec = dict(id=spec_id, projectId=pid, kind='image', purpose='generation',
                        prompt='Draw the supplied color.', modelConfigId=model)
            item = dict(id=item_id, projectId=pid, kind='image',
                        binding=dict(role='generation', objectRef=dict(id=spec_id)))
            flags = [argument for ref in refs for argument in ('--turn-reference', ref['id'])]
            plan = cli('canvas', 'create-generation', '--file', '-', *flags,
                       payload={'payload': {'spec': spec, 'item': item}})
            assert plan['status'] == 'applied'
            asset = refs[0]['asset']
            cli('asset', 'update-metadata', '--asset-id', asset['assetId'], '--name', 'Renamed portrait.png',
                '--expected-version', f"asset:{asset['assetId']}:{asset['revision']}")
            versions = [row for row in plan['changed'] if row['id'] in {spec_id, item_id}]
            submit = cli('generation', 'submit', '--file', '-', payload={
                'payload': {'specId': spec_id, 'expectedSpecRevision': 1, 'originItemId': item_id},
                'expectedVersions': versions})
            assert submit['status'] == 'accepted'
            wait, = submit['next']['commands']
            cli(*shlex.split(wait)[1:])
            reply = 'Done.'
        elif 'Plan a video trim' in user:
            Path('trim-plan.json').write_text(json.dumps(refs[0]), encoding='utf-8')
            reply = 'Ready to trim the selected source.'
        else:
            assert 'Trim the selected video' in user
            planned = json.loads(Path('trim-plan.json').read_text(encoding='utf-8'))
            trim = cli('video', 'trim', '--turn-reference', planned['id'],
                       '--start', '1.2', '--end', '1.7', '--name', 'Trimmed clip.mp4')
            assert trim['status'] == 'applied'
            reply = 'Done.'
        send(method='session/update', params=dict(sessionId='source-reference-test',
             update=dict(sessionUpdate='agent_message_chunk', content=dict(type='text', text=reply))))
        result = {'stopReason': 'end_turn'}
    else:
        continue
    send(id=request['id'], result=result)
'''


def png(color):
    data = BytesIO()
    Image.new('RGB', (64, 48), color).save(data, 'PNG')
    return data.getvalue()


class ImageProvider:
    def __init__(self):
        self.calls = []

    def validate(self, kind, config):
        assert kind == 'image'

    async def generate(self, config, task, submitted):
        self.calls.append(task['referenceIds'])
        return 'png', png('green')


@pytest.fixture
def project(tmp_path, monkeypatch):
    python_cli(tmp_path / 'dsh', ACP_PEER)
    monkeypatch.setenv('PATH', str(tmp_path) + os.pathsep + os.environ['PATH'])
    root = Path(__file__).resolve().parents[3]
    monkeypatch.setenv('PYTHONPATH', os.pathsep.join(str(root / path) for path in ('packages/core/src', 'apps/api/src')))
    local = LocalProjects(tmp_path / 'app')
    monkeypatch.setenv('OPENDIRECTOR_ROOT', str(tmp_path / 'app'))
    monkeypatch.delenv('OPENDIRECTOR_API_URL', raising=False)
    model = ModelConfigs(local.repository).save('image', 'http://localhost:5567/v1',
        'gpt-image-1', '', connection_type='self_hosted', protocol='openai', auth_mode='none',
        capability_auto_check=False)
    monkeypatch.setenv('SOURCE_TEST_IMAGE_MODEL', model['id'])
    provider = ImageProvider()
    pid = str(uuid4())
    base = f'/api/creation/projects/{pid}'
    with TestClient(create_app(local, generation_provider=provider), headers={
        'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4()), 'Accept-Language': 'en-US',
    }) as client:
        command(client, base, 'project.create', {'name': 'Source reference acceptance'})
        assert client.post(base + '/open').is_success
        yield client, base, provider


def command(client, base, kind, payload, *, versions=()):
    response = client.post(base + '/commands', json=dict(type=kind, payload=payload,
        projectId=base.split('/')[-1], commandId=str(uuid4()), expectedVersions=list(versions)))
    assert response.is_success, response.text
    receipt = response.json()
    assert receipt['status'] == 'applied', receipt
    return receipt


def source_nodes(client, base, name, kind, data):
    handle = str(uuid4())
    upload = client.put(f'{base}/uploads/{handle}', content=data, headers={'X-Asset-Name': name})
    assert upload.is_success, upload.text
    imported = command(client, base, 'asset.import', dict(uploadHandle=handle, name=name, expectedKind=kind))
    asset = client.get(f"{base}/assets/{imported['changed'][0]['id']}").json()
    reference = dict(assetId=asset['id'], revision=asset['revision'], fingerprint=asset['fingerprint'], kind=kind)
    node_ids = [str(uuid4()), str(uuid4())]
    for node, title in zip(node_ids, ('Source One', 'Source Two'), strict=True):
        command(client, base, 'canvas.show', {'item': dict(id=node, projectId=base.split('/')[-1],
            kind=kind, title=title, binding=dict(role='material', objectRef=reference))})
    return node_ids, reference


def send_turn(client, base, text, nodes, source):
    turn = str(uuid4())
    content = [dict(type='reference', nodeId=node, assetId=source['assetId'], fingerprint=source['fingerprint'])
               for node in nodes]
    return turn, client.post(base + '/assistant/turns', json=dict(id=turn, runtime='deepseek', text=text,
        content=[*content, {'type': 'text', 'text': text}], assets=[source['assetId']]))


def finished(response, reply='Done.'):
    assert response.is_success, response.text
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    last = events[-1]
    assert last['type'] == 'end' and last['error'] is None, events
    assert last['conversation']['messages'][-1]['text'] == reply
    return last['conversation']['messages']


@pytest.mark.merge
def test_image_generation_preserves_two_nodes_using_the_same_asset(project):
    client, base, provider = project
    nodes, source = source_nodes(client, base, 'portrait.png', 'image', png('red'))
    turn, response = send_turn(client, base, 'Generate an image using both selected nodes.', nodes, source)
    original, reply = finished(response)
    assert [ref['sourceVersion']['id'] for ref in original['turnReferences']] == nodes
    assert [ref['asset'] for ref in original['turnReferences']] == [source, source]
    plan = next(tool for tool in reply['tools'] if tool['name'] == 'opendirector canvas create-generation'
                and tool['status'] == 'complete' and tool['arguments'].get('type') == 'canvas.createGeneration')
    assert [ref['sourceVersion']['id'] for ref in plan['arguments']['payload']['references']] == nodes
    snapshot = client.get(base).json()
    assert [ref['sourceVersion']['id'] for ref in snapshot['references']] == nodes
    assert [ref['source'] for ref in snapshot['references']] == [source, source]
    job, = snapshot['jobs']
    assert job['status'] == 'succeeded' and job['agentRunId'] == turn
    assert [ref['sourceVersion']['id'] for ref in job['inputSnapshot']['references']] == nodes
    assert [ref['asset'] for ref in job['inputSnapshot']['references']] == [source, source]
    assert next(asset for asset in snapshot['assets'] if asset['id'] == source['assetId'])['revision'] == source['revision'] + 1
    published = next(asset for asset in snapshot['assets'] if asset['id'] == job['asset']['assetId'])
    assert published['provenance']['jobId'] == job['id']
    assert published['provenance']['sources'] == [source]
    assert provider.calls == [[source['assetId']]]


@pytest.mark.merge
@pytest.mark.requires_ffmpeg
def test_video_trim_publishes_the_selected_source_node_and_exact_asset(project, tmp_path):
    client, base, _ = project
    clip = tmp_path / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=64x48:r=20:d=1',
        '-f', 'lavfi', '-i', 'color=blue:s=64x48:r=20:d=1', '-filter_complex', 'concat=n=2:v=1:a=0',
        '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(clip)], check=True, timeout=15)
    nodes, source = source_nodes(client, base, clip.name, 'video', clip.read_bytes())
    project_id = base.split('/')[-1]
    outer, inner = str(uuid4()), str(uuid4())
    command(client, base, 'canvas.show', {'item': dict(id=outer, projectId=project_id,
        kind='group', title='Outer', position={'x': 420, 'y': -90})})
    command(client, base, 'canvas.show', {'positionSpace': 'parent', 'item': dict(id=inner, projectId=project_id,
        kind='group', title='Inner', parentId=outer, position={'x': 80, 'y': 140})})
    selected = next(item for item in client.get(base).json()['canvasItems'] if item['id'] == nodes[1])
    command(client, base, 'canvas.update', dict(itemId=selected['id'], parentId=inner,
        position={'x': 30, 'y': 20}), versions=[dict(objectType='canvas_item', id=selected['id'],
        revision=selected['revision'])])
    _, response = send_turn(client, base, 'Plan a video trim from 1.2 to 1.7 seconds. Wait for confirmation.', nodes[1:], source)
    original, draft = finished(response, 'Ready to trim the selected source.')
    assert original['turnReferences'][0]['sourceVersion']['id'] == nodes[1]
    assert not any(tool['name'] == 'opendirector video trim' for tool in draft['tools'])
    assert len(client.get(base).json()['assets']) == 1
    response = client.post(base + '/assistant/turns', json=dict(id=str(uuid4()), runtime='deepseek',
        text='Trim the selected video using the confirmed plan.'))
    *_, confirmation, reply = finished(response)
    assert confirmation['turnReferences'] == []
    plan = next(tool for tool in reply['tools'] if tool['name'] == 'opendirector video trim'
                and tool['status'] == 'complete' and tool['arguments'].get('type') == 'video.trim')
    assert plan['arguments']['payload']['sourceItemId'] == nodes[1]
    assert plan['arguments']['payload']['source'] == source
    snapshot = client.get(base).json()
    published = next(asset for asset in snapshot['assets'] if asset['id'] != source['assetId'])
    assert published['provenance']['sourceItemId'] == nodes[1]
    assert published['provenance']['sources'] == [source]
    doc, = snapshot['editorDocuments']
    assert published['provenance']['editorDocumentId'] == doc['id']
    assert doc['data']['sourceItems'] == nodes[1:]
    assert doc['data']['sources'] == [source]
    assert doc['data']['parameters'] == {'startSeconds': 1.2, 'endSeconds': 1.7}
    output_node, = [item for item in snapshot['canvasItems'] if item['id'] not in (*nodes, outer, inner)]
    assert output_node['visible'] and output_node['binding']['objectRef']['assetId'] == published['id']
    assert output_node['parentId'] is None
    assert output_node['position'] == {'x': 530 + selected['width'] + 48, 'y': 70}
    assert client.post(base + '/open').is_success
    reopened = next(item for item in client.get(base).json()['canvasItems'] if item['id'] == output_node['id'])
    assert reopened['position'] == output_node['position']
    assert published['metadata']['durationSeconds'] == pytest.approx(.5, abs=.05)
    media = client.get(f"{base}/assets/{published['id']}/content")
    assert media.is_success, media.text
    output = tmp_path / 'output.mp4'
    output.write_bytes(media.content)
    frame = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(output), '-frames:v', '1',
        '-f', 'image2pipe', '-vcodec', 'png', 'pipe:1'], check=True, capture_output=True, timeout=15).stdout
    with Image.open(BytesIO(frame)) as image:
        red, green, blue = image.convert('RGB').getpixel((32, 24))
    assert blue > 200 and red < 30 and green < 30


def test_rejects_stale_chat_source_before_creating_a_turn_or_job(project):
    client, base, provider = project
    nodes, source = source_nodes(client, base, 'portrait.png', 'image', png('red'))
    _, response = send_turn(client, base, 'Generate an image.', nodes,
                            {**source, 'fingerprint': 'sha256:' + 'a' * 64})
    assert response.status_code == 409 and response.json()['code'] == 'reference_invalid', response.text
    assert nodes[0] in response.json()['detail']
    assert client.get(base + '/assistant').json()['messages'] == []
    assert client.get(base).json()['jobs'] == []
    assert provider.calls == []


def test_subject_slot_keeps_an_older_asset_revision_after_metadata_edit(project):
    client, base, _ = project
    _, source = source_nodes(client, base, 'portrait.png', 'image', png('red'))
    project_id = base.split('/')[-1]
    editor, item = str(uuid4()), str(uuid4())
    command(client, base, 'editor.create', dict(document=dict(
        id=editor, projectId=project_id, kind='subject', data=dict(main=source))))
    command(client, base, 'canvas.show', dict(item=dict(
        id=item, projectId=project_id, kind='subject',
        binding=dict(role='editor', objectRef=dict(id=editor, kind='subject')))))
    command(client, base, 'asset.updateMetadata', dict(assetId=source['assetId'], name='Renamed.png'),
            versions=[dict(objectType='asset', id=source['assetId'], revision=source['revision'])])
    from opendirector.agent.references import resolve_turn_references
    from opendirector.domain.creation.project import ProjectSnapshot

    snapshot = ProjectSnapshot.model_validate(client.get(base).json())
    current = next(asset for asset in snapshot.assets if str(asset.id) == source['assetId'])
    assert current.revision == source['revision'] + 1
    ref, = resolve_turn_references(snapshot, uuid4(), [dict(
        type='reference', nodeId=item, sourceRole='main', assetId=source['assetId'],
        fingerprint=source['fingerprint'])], [])
    assert ref.observation()['pinned']['source'] == source


# Canvas links

def asset(asset_id, name, *, kind='text', run=None):
    return NS(id=asset_id, name=name, kind=kind, path=f'assets/{asset_id}',
              provenance=NS(source='generated', agentRunId=run))


def node(node_id, *, kind='text', title='', visible=True, asset_id=None,
         parent_id=None):
    binding = NS(role='material', objectRef=NS(assetId=asset_id)) if asset_id else NS(role='empty')
    return NS(id=node_id, kind=kind, title=title, visible=visible,
              parentId=parent_id, position=NS(x=0, y=0), binding=binding)


def snapshot(*, project_id=None, assets=(), nodes=()):
    return NS(project=NS(id=project_id or uuid4()), assets=tuple(assets), canvasItems=tuple(nodes))


def test_relative_link_uses_the_turn_provenance_and_never_picks_an_unrelated_duplicate():
    check_relative_link_uses_the_turn_provenance_and_never_picks_an_unrelated_duplicate()
    check_directory_qualified_link_focuses_its_directory_and_never_a_basename_duplicate()
    check_unique_asset_resolves_by_name_regardless_of_turn_provenance()


def check_relative_link_uses_the_turn_provenance_and_never_picks_an_unrelated_duplicate():
    turn, other = uuid4(), uuid4()
    current = asset(uuid4(), 'notes.md', run=turn)
    unrelated = asset(uuid4(), 'notes.md', run=other)
    item = node(uuid4(), title='Finished note', asset_id=current.id)
    project = snapshot(assets=[current, unrelated], nodes=[item])

    resolved = resolve_canvas_link('notes.md', project, turn)
    assert resolved == {'target': 'notes.md', 'status': 'focused',
                        'nodeId': str(item.id), 'kind': 'text'}


    assert resolve_canvas_link('notes.md', project)['status'] == 'ambiguous'


def check_directory_qualified_link_focuses_its_directory_and_never_a_basename_duplicate():
    turn, other = uuid4(), uuid4()
    first_asset = asset(uuid4(), 'folder1/notes.md', run=other)
    second_asset = asset(uuid4(), 'folder2/notes.md', run=turn)
    first = node(uuid4(), title='Folder 1 note', asset_id=first_asset.id)
    second = node(uuid4(), title='Folder 2 note', asset_id=second_asset.id)
    project = snapshot(assets=[first_asset, second_asset], nodes=[first, second])


    resolved = resolve_canvas_link('folder1/notes.md', project, turn)
    assert resolved['nodeId'] == str(first.id)


    assert resolve_canvas_link('folder3/notes.md', project, turn)['status'] == 'missing'


def check_unique_asset_resolves_by_name_regardless_of_turn_provenance():
    turn = uuid4()

    imported = asset(uuid4(), 'notes.md')
    imported_item = node(uuid4(), title='Imported note', asset_id=imported.id)
    project = snapshot(assets=[imported], nodes=[imported_item])
    assert resolve_canvas_link('notes.md', project, turn)['nodeId'] == str(imported_item.id)


    earlier = asset(uuid4(), 'notes.md', run=uuid4())
    earlier_item = node(uuid4(), title='Earlier note', asset_id=earlier.id)
    project = snapshot(assets=[earlier], nodes=[earlier_item])
    assert resolve_canvas_link('notes.md', project, turn)['nodeId'] == str(earlier_item.id)


def test_missing_malformed_and_external_targets_are_typed_and_never_raise():
    project = snapshot()
    for target in ('', '   ', 'unknown.mp4', 'javascript:alert(1)',
                   'data:text/plain,hello', 'file:///etc/passwd',
                   '#section', '?query', '../../etc/passwd', 'canvas:not-a-uuid',
                   'project:not-a-uuid/canvas:also-bad', 'project:missing'):
        result = resolve_canvas_link(target, project)
        assert result['status'] in {'missing', 'external'}
        assert set(result) >= {'target', 'status'}
    assert resolve_canvas_link('https://example.test/a', project) == {
        'target': 'https://example.test/a', 'status': 'external'}
    assert link_targets('plain text without links') == []
    assert canvas_links_for_text('[section](#section) [invalid](#canvas:bad) [empty](#)', project) == []


def test_hidden_materialize_ambiguous_and_explicit_nodes():
    check_hidden_materialize_ambiguous_and_explicit_nodes()
    check_cross_project_targets_report_the_destination_project()


def check_hidden_materialize_ambiguous_and_explicit_nodes():
    hidden = node(uuid4(), title='Old wording', visible=False)
    unplaced = asset(uuid4(), 'draft.md')
    shared = asset(uuid4(), 'shared.mp4', kind='video')
    first = node(uuid4(), kind='video', title='Take 1', asset_id=shared.id)
    second = node(uuid4(), kind='video', title='Take 2', asset_id=shared.id)
    project = snapshot(assets=[unplaced, shared], nodes=[hidden, first, second])

    revealed = resolve_canvas_link(f'canvas:{hidden.id}', project)
    assert revealed['status'] == 'hidden' and revealed['action'] == 'reveal'

    for target in (f'#{hidden.id}', f'#node-{hidden.id}', f'#canvas:{hidden.id}'):
        assert resolve_canvas_link(target, project) == {**revealed, 'target': target}

    materialize = resolve_canvas_link('draft.md', project)
    assert materialize['status'] == 'materialize'
    assert materialize['assetId'] == str(unplaced.id)
    assert materialize['action'] == 'materialize'

    ambiguous = resolve_canvas_link('shared.mp4', project)
    assert ambiguous['status'] == 'ambiguous'
    assert {candidate['nodeId'] for candidate in ambiguous['candidates'] if 'nodeId' in candidate} == {
        str(first.id), str(second.id)}
    assert all('assetId' not in candidate for candidate in ambiguous['candidates'])

    explicit = resolve_canvas_link(f'node:{first.id}', project)
    assert explicit['status'] == 'focused' and explicit['nodeId'] == str(first.id)
    assert resolve_canvas_link(f'canvas:{uuid4()}', project)['status'] == 'missing'


def check_cross_project_targets_report_the_destination_project():
    foreign_project = uuid4()
    item = node(uuid4())
    project = snapshot(nodes=[item])
    target = format_canvas_link(str(item.id), str(foreign_project))
    resolved = resolve_canvas_link(target, project)
    assert resolved['status'] == 'cross-project'
    assert resolved['projectId'] == str(foreign_project)
    assert resolved['nodeId'] == str(item.id)

    own = format_canvas_link(str(item.id), str(project.project.id))
    assert resolve_canvas_link(own, project)['status'] == 'focused'


def test_explicit_identity_resolves_every_canvas_kind():
    for kind in ['text', 'image', 'video', 'audio', 'subject',
                                      'timeline', 'group', 'stack', 'tool', 'external']:
        item = node(uuid4(), kind=kind, title='Item')
        project = snapshot(nodes=[item])
        resolved = resolve_canvas_link(f'canvas:{item.id}', project)
        assert resolved == {'target': f'canvas:{item.id}', 'status': 'focused',
                            'nodeId': str(item.id), 'kind': kind}


def test_code_examples_are_not_navigable_links():
    fence = '```markdown\n[Example](fenced.md)\n```'
    inline = 'Use `[Example](inline.md)` literally.'
    text = f'{fence}\n{inline}\nReal [Finished note](notes.md)'
    stored = asset(uuid4(), 'notes.md')
    item = node(uuid4(), title='Finished note', asset_id=stored.id)
    project = snapshot(assets=[stored], nodes=[item])
    assert link_targets(text) == ['notes.md']
    links = canvas_links_for_text(text, project)
    assert [link['target'] for link in links] == ['notes.md']
    assert links[0]['nodeId'] == str(item.id)


def test_markdown_parser_ignores_nested_image_labels_and_malformed_destinations():
    text = ('````markdown\n```\n[example](notes.md)\n````\n'
            '![alt [nested](notes.md)](image.png)\n'
            '[bad](notes.md unquoted junk) [open](<notes.md>')
    assert link_targets(text) == []


def test_markdown_escaped_filename_resolves_to_real_asset():
    check_markdown_escaped_filename_resolves_to_real_asset()
    check_child_under_hidden_group_is_hidden()
    check_adopted_generation_asset_resolves_through_current_result()
    check_stable_identity_does_not_depend_on_position_or_title()


def check_markdown_escaped_filename_resolves_to_real_asset():
    stored = asset(uuid4(), 'notes.md')
    item = node(uuid4(), title='Finished note', asset_id=stored.id)
    resolved, = canvas_links_for_text(r'[note](notes\.md)', snapshot(assets=[stored], nodes=[item]))
    assert resolved['status'] == 'focused'
    assert resolved['nodeId'] == str(item.id)


def check_child_under_hidden_group_is_hidden():
    group = node(uuid4(), kind='group', visible=False)
    child = node(uuid4(), title='Child', parent_id=group.id)
    resolved = resolve_canvas_link(f'canvas:{child.id}', snapshot(nodes=[group, child]))
    assert resolved['status'] == 'hidden'
    assert resolved['action'] == 'reveal'


def check_adopted_generation_asset_resolves_through_current_result():
    asset_id, spec_id, result_id, item_id = (uuid4() for _ in range(4))
    stored = asset(asset_id, 'adopted.png', kind='image')
    item = node(item_id, kind='image', parent_id=None)
    item.binding = NS(role='generation', objectRef=NS(id=spec_id), materialOverride=None)
    result = NS(id=result_id, asset=NS(assetId=asset_id))
    spec = NS(id=spec_id, currentResultId=result_id)
    project = snapshot(assets=[stored], nodes=[item])
    project.results = (result,)
    project.generationSpecs = (spec,)
    resolved = resolve_canvas_link('adopted.png', project)
    assert resolved['status'] == 'focused'
    assert resolved['nodeId'] == str(item_id)


def check_stable_identity_does_not_depend_on_position_or_title():
    stored = asset(uuid4(), 'notes.md')
    item = node(uuid4(), title='Before', asset_id=stored.id)
    original = snapshot(assets=[stored], nodes=[item])
    first = resolve_canvas_link('notes.md', original)
    moved = node(item.id, title='After', asset_id=stored.id, parent_id=uuid4())
    moved.position = NS(x=1234, y=-500)
    after = snapshot(assets=[stored], nodes=[moved])
    second = resolve_canvas_link(f'canvas:{item.id}', after)
    assert first['nodeId'] == second['nodeId'] == str(item.id)
    assert resolve_canvas_link('Before', after)['status'] == 'missing'
    assert resolve_canvas_link('After', after)['status'] == 'missing'


def validated_example():
    from test_creation_contracts import project_example
    return project_example().model_dump(mode='json')


def test_unique_other_turn_filename_resolves_and_explicit_history_identity_works():
    check_unique_other_turn_filename_resolves_and_explicit_history_identity_works()
    check_material_override_links_only_to_the_displayed_asset()


def check_unique_other_turn_filename_resolves_and_explicit_history_identity_works():
    from opendirector.domain.creation import ProjectSnapshot
    data = validated_example()
    data['assets'][0]['name'] = 'notes.md'
    data['assets'][0]['provenance']['agentRunId'] = str(uuid4())
    data['canvasItems'][0]['title'] = 'notes.md'
    project = ProjectSnapshot.model_validate(data)


    assert resolve_canvas_link('notes.md', project, uuid4())['nodeId'] == str(project.canvasItems[0].id)
    assert resolve_canvas_link(f'canvas:{project.canvasItems[0].id}', project, uuid4())['nodeId'] == str(project.canvasItems[0].id)


def check_material_override_links_only_to_the_displayed_asset():
    from opendirector.application.creation.creation_canvas import current_asset
    from opendirector.domain.creation import ProjectSnapshot
    from test_creation_contracts import asset_ref
    data = validated_example()
    data['assets'][-1]['name'] = 'original.png'
    data['assets'][1]['name'] = 'replacement.png'
    data['assets'][1]['provenance'] = dict(source='imported', importedFrom='generated')
    initial = ProjectSnapshot.model_validate(data)
    data['canvasItems'][-3]['binding']['materialOverride'] = asset_ref(initial.assets[1]).model_dump(mode='json')

    data['canvasItems'][1]['binding'] = dict(role='empty')
    project = ProjectSnapshot.model_validate(data)
    item = project.canvasItems[-3]
    assert current_asset(project, item).name == 'replacement.png'
    assert resolve_canvas_link('original.png', project)['status'] == 'materialize'
    assert resolve_canvas_link('replacement.png', project)['nodeId'] == str(item.id)


def test_url_path_is_decoded_once_after_structure_parsing():
    for target, name in [
        ('report%2520final.md', 'report%20final.md'),
        ('folder%252Freport.md', 'folder%2Freport.md'),
        ('folder%2Freport.md', 'folder/report.md'),
        ('report%23final.md', 'report#final.md'),
        ('report%3Ffinal.md', 'report?final.md'),
        ('100%25.md', '100%.md'),
    ]:
        stored = asset(uuid4(), name)
        wrong = asset(uuid4(), 'report final.md')
        item = node(uuid4(), asset_id=stored.id)
        other = node(uuid4(), asset_id=wrong.id)
        links = canvas_links_for_text(f'[file]({target})', snapshot(assets=[stored, wrong], nodes=[item, other]))
        assert links[0]['nodeId'] == str(item.id)


def test_empty_link_destinations_are_not_persisted_as_missing_noise():
    check_empty_link_destinations_are_not_persisted_as_missing_noise()
    check_reference_style_markdown_links_are_supported()


def check_empty_link_destinations_are_not_persisted_as_missing_noise():
    item = node(uuid4(), title='Finished note')
    project = snapshot(nodes=[item])
    links = canvas_links_for_text('[x]() [y]( ) [z](notes.md)', project)
    assert [link['target'] for link in links] == ['notes.md']
    assert link_targets('[x]() [y]( )') == []


def check_reference_style_markdown_links_are_supported():
    item = node(uuid4(), title='Finished note')
    links = canvas_links_for_text(f'[Finished note][ref]\n\n[ref]: canvas:{item.id}', snapshot(nodes=[item]))
    assert links[0]['nodeId'] == str(item.id)


def test_message_enrichment_only_attaches_project_references():
    item = node(uuid4(), title='Finished note')
    project = snapshot(nodes=[item])
    message = {'id': 'm', 'role': 'assistant',
               'text': f'[local](notes.md) [site](https://example.test) [item](canvas:{item.id})'}
    enriched = with_canvas_links(message, project)
    assert [link['status'] for link in enriched['canvasLinks']] == ['missing', 'focused']
    assert 'canvasLinks' not in message
    user = with_canvas_links({'id': 'u', 'role': 'user', 'text': '[x](notes.md)'}, project)
    assert 'canvasLinks' not in user


def test_agent_generation_submit_stamps_provenance_and_relative_link_hits_it(tmp_path):
    import asyncio

    from opendirector.agent.tools import AgentTools
    from opendirector.application.creation.creation_generation import CreationGeneration
    from opendirector.domain.creation.commands import parse_command
    from opendirector.infrastructure.creation_projects import CreationProjects
    from opendirector.infrastructure.model_configs import ModelConfigs

    store = CreationProjects(LocalProjects(tmp_path))
    pid, session = uuid4(), str(uuid4())

    def send(kind, *, versions=(), **payload):
        return store.execute(parse_command({
            'type': kind, 'projectId': pid, 'commandId': uuid4(),
            'expectedVersions': list(versions), 'payload': payload}), session=session)

    def version(kind, obj):
        return {'objectType': kind, 'id': str(obj.id), 'revision': obj.revision}

    assert send('project.create', name='Links').status == 'applied'
    store.open(pid, session)

    spec_id, item_id = uuid4(), uuid4()
    assert send('creation.batch', operations=[
        {'type': 'generationSpec.create', 'payload': {'spec': {
            'id': str(spec_id), 'projectId': str(pid), 'kind': 'text', 'purpose': 'generation'}}},
        {'type': 'canvas.show', 'payload': {'item': {
            'id': str(item_id), 'projectId': str(pid), 'kind': 'text', 'title': 'Result',
            'binding': {'role': 'generation', 'objectRef': {'id': str(spec_id)}}}}}]).status == 'applied'

    configs = ModelConfigs(store.local.repository)
    config = configs.save('agent', 'http://127.0.0.1:12345/v1', 'test-agent', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none')
    spec = next(s for s in store.snapshot(pid).generationSpecs if s.id == spec_id)
    assert send('generationSpec.update', versions=[version('generation_spec', spec)],
        spec=spec.model_copy(update={'prompt': 'result.md',
            'modelConfigId': UUID(config['id'])}).model_dump(mode='json')).status == 'applied'
    spec = store.snapshot(pid).generationSpecs[-1]
    target = next(item for item in store.snapshot(pid).canvasItems if item.id == item_id)


    assert send('asset.writeText', name='result.md', text='v1').status == 'applied'

    class Provider:
        def __init__(self):
            self.finish = asyncio.Event()

        def validate(self, kind, config):
            pass

        async def generate(self, config, task, submitted):
            await self.finish.wait()
            return 'md', b'Actual generated text'

    provider = Provider()
    generation = CreationGeneration(store, configs, provider)
    business = AgentTools(store, generation, configs)
    turn_id = uuid4()
    provider.finish.set()

    async def submit_and_wait():
        receipt = await business.execute(pid, turn_id, session, 'submit-call', 'execute_command', {
            'type': 'generation.submit',
            'expectedVersions': [version('canvas_item', target), version('generation_spec', spec)],
            'payload': {'specId': str(spec.id), 'expectedSpecRevision': spec.revision,
                        'originItemId': str(target.id)}}, [], None)
        assert receipt['status'] == 'accepted', receipt
        await asyncio.gather(*(job.future for job in list(generation.jobs.values())))

    try:
        asyncio.run(submit_and_wait())
    finally:
        asyncio.run(generation.close())

    snapshot = store.snapshot(pid)
    generated = next(asset for asset in snapshot.assets if asset.provenance.source == 'generated')
    submitted = next(job for job in snapshot.jobs if job.id == generated.provenance.jobId)
    assert str(submitted.agentRunId) == str(turn_id)
    resolved = resolve_canvas_link('result.md', snapshot, turn_id)
    assert resolved['status'] == 'focused'
    assert resolved['nodeId'] == str(target.id)


def frames(response):
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]


def persisted_messages(tmp_path):
    for path in tmp_path.glob('**/agent-runs/conversations/streams/*.jsonl'):
        blocks = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line]
        messages, _ = disk_store._fold_blocks(blocks)
        yield from messages


async def empty_skills(*args):
    return []


@pytest.mark.parametrize(('runtime', 'prefix'), [('default', 'canvas:'), ('codex', '#canvas:')])
def test_finished_turn_persists_canvas_links_across_move_rename_and_reopen(tmp_path, monkeypatch, runtime, prefix):
    async def stream(self, run):
        yield {'type': 'delta', 'text': f'Done [Finished note]({prefix}{item_id})'}

    monkeypatch.setattr(agent.AgentRuntimes, 'stream', stream)
    monkeypatch.setattr(agent, 'runtime_available', lambda _: True)
    monkeypatch.setattr(agent, 'skills', empty_skills)
    from opendirector.infrastructure.model_configs import ModelConfigs
    monkeypatch.setattr(ModelConfigs, 'resolve', lambda *args, include_harness=True: {
        'id': '00000000-0000-4000-8000-000000000001', 'modelId': 'test-model',
        'kind': 'agent', 'protocol': 'openai',
        'url': 'http://127.0.0.1:12345/v1', 'connectionType': 'self_hosted'})

    project_id = str(uuid4())
    assistant_path = f'/api/creation/projects/{project_id}/assistant'
    root = f'/api/creation/projects/{project_id}'
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}

    with TestClient(create_app(LocalProjects(tmp_path)), headers=headers) as client:
        created = client.post(root + '/commands', json={
            'type': 'project.create', 'projectId': project_id,
            'commandId': str(uuid4()), 'payload': {'name': 'Links'}})
        assert created.status_code == 200, created.text
        assert client.post(root + '/open').status_code == 200

        item_id, spec_id = str(uuid4()), str(uuid4())
        batch = client.post(root + '/commands', json={
            'type': 'creation.batch', 'commandId': str(uuid4()), 'projectId': project_id,
            'payload': {'operations': [
                {'type': 'generationSpec.create', 'payload': {'spec': {
                    'id': spec_id, 'projectId': project_id, 'kind': 'text', 'purpose': 'draft'}}},
                {'type': 'canvas.show', 'payload': {'item': {
                    'id': item_id, 'projectId': project_id, 'kind': 'text',
                    'title': 'Finished note',
                    'binding': {'role': 'empty', 'draftSpec': {'id': spec_id}}}}},
            ]}})
        assert batch.status_code == 200 and batch.json()['status'] == 'applied', batch.text
        written = client.post(root + '/commands', json={
            'type': 'asset.writeText', 'commandId': str(uuid4()), 'projectId': project_id,
            'payload': {'name': 'notes.md', 'text': 'v1'}})
        assert written.status_code == 200 and written.json()['status'] == 'applied', written.text
        saved_asset = client.get(root).json()['assets'][0]
        materialized = client.post(root + '/commands', json={
            'type': 'canvas.materialize', 'commandId': str(uuid4()), 'projectId': project_id,
            'payload': {'itemId': item_id, 'asset': {
                'assetId': saved_asset['id'], 'revision': saved_asset['revision'],
                'fingerprint': saved_asset['fingerprint'], 'kind': saved_asset['kind']}},
            'expectedVersions': [{'objectType': 'canvas_item', 'id': item_id, 'revision': 1}]})
        assert materialized.status_code == 200, materialized.text
        assert materialized.json()['status'] == 'applied', materialized.text

        turn_id = uuid4()
        response = client.post(assistant_path + '/turns', json={
            'id': str(turn_id), 'runtime': runtime, 'text': 'Create the note'})
        assert response.status_code == 200, response.text
        events = frames(response)
        assert events[-1]['type'] == 'end' and events[-1]['error'] is None
        saved = events[-1]['conversation']['messages'][-1]
        assert saved['id'] == str(uuid5(turn_id, 'assistant'))
        schema = json.loads((Path(__file__).resolve().parents[3] / 'apps/web/src/contracts/creation.schema.json').read_text(encoding='utf-8'))
        assert set(saved['canvasLinks'][0]) >= set(schema['output']['$defs']['ChatCanvasLink']['required'])
        from opendirector.domain.creation.chat import ChatCanvasLink
        assert saved['canvasLinks'] == [ChatCanvasLink(target=f'{prefix}{item_id}', status='focused',
                                                     nodeId=item_id, kind='text',
                                                     turnId=turn_id).model_dump(mode='json')]

        persisted = next(message for message in persisted_messages(tmp_path)
                         if message['id'] == saved['id'])
        assert persisted['canvasLinks'] == saved['canvasLinks']

        moved = client.post(root + '/commands', json={
            'type': 'canvas.move', 'commandId': str(uuid4()), 'projectId': project_id,
            'payload': {'items': [{'itemId': item_id, 'position': {'x': 640, 'y': 480}}]},
            'expectedVersions': [{'objectType': 'canvas_item', 'id': item_id, 'revision': 2}]})
        assert moved.json()['status'] == 'applied', moved.text
        renamed = client.post(root + '/commands', json={
            'type': 'canvas.update', 'commandId': str(uuid4()), 'projectId': project_id,
            'payload': {'itemId': item_id, 'title': 'Renamed note'},
            'expectedVersions': [{'objectType': 'canvas_item', 'id': item_id, 'revision': 3}]})
        assert renamed.json()['status'] == 'applied', renamed.text
        group_id = str(uuid4())
        grouped = client.post(root + '/commands', json={
            'type': 'creation.batch', 'commandId': str(uuid4()), 'projectId': project_id,
            'expectedVersions': [{'objectType': 'canvas_item', 'id': item_id, 'revision': 4}],
            'payload': {'operations': [
                {'type': 'canvas.show', 'payload': {'item': {
                    'id': group_id, 'projectId': project_id, 'kind': 'group'}}},
                {'type': 'canvas.update', 'payload': {'itemId': item_id, 'parentId': group_id}},
            ]}})
        assert grouped.status_code == 200 and grouped.json()['status'] == 'applied', grouped.text
        reread = client.get(assistant_path).json()
        assert reread['messages'][-1]['canvasLinks'] == saved['canvasLinks']


    with TestClient(create_app(LocalProjects(tmp_path)), headers=headers) as reopened:
        restored = reopened.get(assistant_path).json()
        assert restored['messages'][-1]['canvasLinks'] == saved['canvasLinks']
        opened = reopened.post(root + '/open-canvas')
        assert opened.status_code == 200, opened.text
        restored_item = next(item for item in opened.json()['snapshot']['canvasItems']
                             if item['id'] == item_id)
        assert restored_item['title'] == 'Renamed note'
        assert restored_item['position'] == {'x': 640, 'y': 480}
        assert restored_item['parentId'] == group_id

def test_ambiguous_candidate_inside_a_hidden_group_asks_for_the_reveal():
    check_ambiguous_candidate_inside_a_hidden_group_asks_for_the_reveal()
    check_duplicate_names_outside_the_turn_resolve_as_a_choice_not_missing()
    check_ambiguous_name_offers_only_unrepresented_assets_and_canvas_items()
    check_persisted_reference_identity_is_not_rebound_to_a_new_same_name_asset()


def check_ambiguous_candidate_inside_a_hidden_group_asks_for_the_reveal():
    group = node(uuid4(), kind='group', title='Group', visible=False)
    shared = asset(uuid4(), 'shared.mp4', kind='video')
    first = node(uuid4(), kind='video', title='Same', asset_id=shared.id, parent_id=group.id)
    second = node(uuid4(), kind='video', title='Same', asset_id=shared.id, parent_id=group.id)
    project = snapshot(assets=[shared], nodes=[group, first, second])

    resolved = resolve_canvas_link('shared.mp4', project)
    assert resolved['status'] == 'ambiguous'
    hidden = [candidate['hidden'] for candidate in resolved['candidates'] if candidate.get('nodeId')]
    assert hidden == [True, True]

def check_duplicate_names_outside_the_turn_resolve_as_a_choice_not_missing():
    turn, other_a, other_b = uuid4(), uuid4(), uuid4()
    first = asset(uuid4(), 'clip.mp4', run=other_a)
    second = asset(uuid4(), 'clip.mp4', run=other_b)
    project = snapshot(assets=[first, second])

    resolved = resolve_canvas_link('clip.mp4', project, turn)
    assert resolved['status'] == 'ambiguous'
    assert {candidate['assetId'] for candidate in resolved['candidates']} == {str(first.id), str(second.id)}


def check_ambiguous_name_offers_only_unrepresented_assets_and_canvas_items():
    shared = asset(uuid4(), 'clip.mp4', kind='video')
    unplaced = asset(uuid4(), 'clip.mp4', kind='video')
    represented = node(uuid4(), kind='video', title='Take 1', asset_id=shared.id)
    project = snapshot(assets=[shared, unplaced], nodes=[represented])
    resolved = resolve_canvas_link('clip.mp4', project)
    assert resolved['status'] == 'ambiguous'
    assert {candidate['nodeId'] for candidate in resolved['candidates'] if candidate.get('nodeId')} == {
        str(represented.id)}
    assert {candidate['assetId'] for candidate in resolved['candidates'] if candidate.get('assetId')} == {
        str(unplaced.id)}


def check_persisted_reference_identity_is_not_rebound_to_a_new_same_name_asset():
    old_asset = asset(uuid4(), 'notes.md')
    old_node = node(uuid4(), title='Old note', asset_id=old_asset.id)
    replacement_asset = asset(uuid4(), 'notes.md')
    replacement_node = node(uuid4(), title='New note', asset_id=replacement_asset.id)
    replacement = snapshot(assets=[replacement_asset], nodes=[replacement_node])
    assert resolve_canvas_link(
        'notes.md', replacement, node_id=old_node.id,
    )['status'] == 'missing'
    assert resolve_canvas_link(
        'notes.md', replacement, asset_id=old_asset.id,
    )['status'] == 'missing'
    assert resolve_canvas_link(
        'notes.md', replacement, asset_id=replacement_asset.id,
    )['nodeId'] == str(replacement_node.id)


def test_plain_at_mentions_are_not_links_and_never_resolve_by_title():
    item = node(uuid4(), kind='group', title='Scene 1')
    project = snapshot(nodes=[item])
    assert resolve_canvas_link('@Scene 1', project, uuid4())['status'] == 'missing'
    assert canvas_links_for_text('See @Scene 1 for details', project) == []


def test_canvas_link_guide_and_every_runtime_instruction_share_the_format():
    check_canvas_link_guide_and_every_runtime_instruction_share_the_format()
    check_cli_discovery_and_project_summary_expose_the_canvas_link_guide()


def check_canvas_link_guide_and_every_runtime_instruction_share_the_format():
    guide = canvas_link_guide()
    assert guide['rule'] == canvas_link_rule()
    assert guide['examples'] == {
        'canvasItem': format_canvas_link('00000000-0000-4000-8000-000000000000'),
        'crossProject': format_canvas_link(
            '00000000-0000-4000-8000-000000000000',
            '00000000-0000-4000-8000-000000000000',
        ),
    }
    from opendirector.agent.runtime import RUNTIMES
    from opendirector.agent.tools import runtime_instructions
    for runtime in RUNTIMES:
        assert canvas_link_rule() in runtime_instructions(runtime)


def check_cli_discovery_and_project_summary_expose_the_canvas_link_guide():
    from opendirector.cli import app, summarize
    from typer.testing import CliRunner
    result = CliRunner().invoke(app, ["capabilities", "--compact"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["canvasLinks"] == canvas_link_guide()
    snapshot = {"project": {"id": str(uuid4()), "name": "Guide", "revision": 1}}
    assert summarize(snapshot)["canvasLinks"] == canvas_link_guide()


def test_live_resolve_endpoint_re_resolves_materialize_and_missing_targets(tmp_path):
    project_id = str(uuid4())
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4())}
    root = f'/api/creation/projects/{project_id}'
    with TestClient(create_app(LocalProjects(tmp_path)), headers=headers) as client:
        assert client.post(root + '/commands', json={
            'type': 'project.create', 'projectId': project_id,
            'commandId': str(uuid4()), 'payload': {'name': 'Live links'}}).status_code == 200
        assert client.post(root + '/open').status_code == 200
        wrote = client.post(root + '/commands', json={
            'type': 'asset.writeText', 'commandId': str(uuid4()), 'projectId': project_id,
            'payload': {'name': 'future.md', 'text': 'ready'}})
        assert wrote.status_code == 200 and wrote.json()['status'] == 'applied', wrote.text
        saved_asset = client.get(root).json()['assets'][0]
        def resolve(target, turn_id=None, node_id=None, asset_id=None):
            return client.post(
                f'/api/creation/projects/{project_id}/assistant/canvas-links/resolve',
                json={'target': target, 'turnId': turn_id,
                      'nodeId': node_id, 'assetId': asset_id})
        first = resolve('future.md')
        assert first.status_code == 200, first.text
        assert first.json()['status'] == 'materialize'
        item_id = str(uuid4())
        shown = client.post(root + '/commands', json={
            'type': 'creation.batch', 'commandId': str(uuid4()), 'projectId': project_id,
            'payload': {'operations': [
                {'type': 'canvas.show', 'payload': {'item': {
                    'id': item_id, 'projectId': project_id, 'kind': 'text',
                    'title': 'Future', 'binding': {'role': 'empty'}}}},
                {'type': 'canvas.materialize', 'payload': {
                    'itemId': item_id,
                    'asset': {'assetId': saved_asset['id'], 'revision': saved_asset['revision'],
                              'fingerprint': saved_asset['fingerprint'], 'kind': saved_asset['kind']}}},
            ]}})
        assert shown.status_code == 200 and shown.json()['status'] == 'applied', shown.text
        live = resolve('future.md')
        assert live.status_code == 200, live.text
        assert live.json()['status'] == 'focused' and live.json()['nodeId'] == item_id
        assert resolve('future.md', node_id=item_id).json()['status'] == 'focused'
        assert resolve('future.md', node_id=str(uuid4())).json()['status'] == 'missing'
        assert resolve('future.md', asset_id=saved_asset['id']).json()['status'] == 'focused'
        assert resolve('future.md', asset_id=str(uuid4())).json()['status'] == 'missing'
        unknown = str(uuid4())
        missing = resolve(f'canvas:{unknown}')
        assert missing.json()['status'] == 'missing'
        late = client.post(root + '/commands', json={
            'type': 'canvas.show', 'commandId': str(uuid4()), 'projectId': project_id,
            'payload': {'item': {
                'id': unknown, 'projectId': project_id, 'kind': 'text',
                'title': 'Late', 'binding': {'role': 'empty'}}}})
        assert late.status_code == 200 and late.json()['status'] == 'applied', late.text
        appeared = resolve(f'canvas:{unknown}')
        assert appeared.json()['status'] == 'focused' and appeared.json()['nodeId'] == unknown
