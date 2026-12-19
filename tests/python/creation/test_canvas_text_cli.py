"""Business-service coverage via TestClient and an in-process agent bridge.

Real socket/HTTP coverage lives in test_canvas_text_cli_http.py.
"""
import asyncio
import json
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
from typer.testing import CliRunner

from opendirector import cli
from opendirector.agent.tools import AgentTools
from opendirector.domain.creation.base import digest
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.validation import BatchPreview
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector_api.main import create_app


pytestmark = pytest.mark.cpu


@pytest.fixture(params=['http', 'live'], ids=['http-testclient', 'live-bridge-only'])
def canvas_cli(request, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENDIRECTOR_API_URL", "http://testserver")
    local = LocalProjects(tmp_path)
    projects = CreationProjects(local)
    project, turn = uuid4(), uuid4()
    projects.execute(parse_command(dict(type='project.create', projectId=project,
        commandId=uuid4(), payload=dict(name='Markdown CLI'))))
    api = TestClient(create_app(local))
    original = httpx.Client
    def forward(req):
        response = api.request(req.method, req.url.path, headers=dict(req.headers), content=req.read())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)
    monkeypatch.setattr(cli.httpx, 'Client', lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(forward)))
    session = str(uuid4())
    if request.param == 'live':
        projects.open(project, session)
        business = AgentTools(projects, None, ModelConfigs(tmp_path))
        monkeypatch.setenv('OPENDIRECTOR_AGENT_SOCKET', 'in-process-test')
        def call(self, name, arguments, *, identity=None):
            assert name != 'read', 'CLI source reads must not use the agent context budget'
            return asyncio.run(business.execute(project, turn, session, str(identity or uuid4()),
                name, arguments, roots=[], config=None, native_runtime='codex'))
        monkeypatch.setattr(cli.Client, 'call', call)
    else:
        monkeypatch.delenv('OPENDIRECTOR_AGENT_SOCKET', raising=False)
        monkeypatch.delenv('OPENDIRECTOR_AGENT_HOST', raising=False)
    runner = CliRunner()
    def invoke(args, *, content=None, status=0):
        result = runner.invoke(cli.app, ['--project', str(project), *args], input=content)
        assert result.exit_code == status, (result.output, result.exception)
        return json.loads(result.output)
    yield invoke, projects, project


def test_markdown_create_show_update_resize_replay_and_conflicts(canvas_cli, tmp_path):
    invoke, projects, project = canvas_cli
    text = '\ufeff# 中文 and English\r\n\r\n> **Quote**\r\n\r\n- item\r\n\r\n| A | B |\r\n| - | - |\r\n| x | y |\r\n\r\n```js\r\nconst x = "quotes `ticks`";\r\n```\r\n' + ('完整 source\n' * 9000)
    path = tmp_path / 'notes.md'
    path.write_bytes(text.encode('utf-8'))
    item_id, operation = str(uuid4()), str(uuid4())
    create = ['--operation-id', operation, 'canvas', 'text', 'create', '--file', str(path),
        '--x', '15', '--y', '-20', '--width', '480', '--height', '240', '--title', 'Notes', '--item-id', item_id]
    created = invoke(create)
    assert created['status'] == 'applied' and created['itemId'] == item_id
    assert invoke(create) == created
    assert len(projects.snapshot(project).assets) == 1
    shown = invoke(['canvas', 'text', 'show', '--id', item_id])
    assert shown['text'] == text and shown['revision'] == 1
    assert (shown['width'], shown['height']) == (480, 240)
    assert created['canvasItems'][0]['revision'] == shown['revision']
    replacement = text + '\n[OpenDirector](https://example.com)\n'
    update = ['--operation-id', str(uuid4()), 'canvas', 'text', 'update', '--id', item_id,
        '--file', '-', '--expected-version', shown['expectedVersion']]
    updated = invoke(update, content=replacement)
    assert updated['status'] == 'applied'
    assert invoke(update, content=replacement) == updated
    after = invoke(['canvas', 'text', 'show', '--id', item_id])
    assert after['text'] == replacement
    assert after['revision'] == updated['canvasItems'][0]['revision'] == 2
    rejected = invoke(['canvas', 'text', 'update', '--id', item_id, '--file', '-',
        '--expected-version', shown['expectedVersion']], content='stale text', status=1)
    assert rejected['status'] == 'rejected'
    assert rejected['issues'][0]['code'] == 'revision_conflict'
    resize = ['--operation-id', str(uuid4()), 'canvas', 'text', 'resize', '--id', item_id,
        '--width', '700', '--height', '180', '--expected-version', after['expectedVersion']]
    resized = invoke(resize)
    assert invoke(resize) == resized
    reopened = CreationProjects(LocalProjects(projects.local.repository)).snapshot(project)
    item = next(value for value in reopened.canvasItems if str(value.id) == item_id)
    assert (item.width, item.height, item.revision) == (700, 180, 3)
    assert invoke(['canvas', 'text', 'show', '--id', item_id])['text'] == replacement
    assert len(reopened.assets) == 2
    assert len(projects.snapshot(project).assets[-1].provenance.sources) == 1
    invoke(['canvas', 'update', '--item-id', item_id, '--locked', 'true',
        '--expected-version', f'canvas_item:{item_id}:3'])
    for verb in ['resize', 'update']:
        args = ['canvas', 'text', verb, '--id', item_id, '--expected-version', f'canvas_item:{item_id}:4']
        args += ['--width', '400', '--height', '200'] if verb == 'resize' else ['--file', '-']
        rejected = invoke(args, content='locked edit', status=1)
        assert rejected['status'] == 'rejected'
    assert invoke(['canvas', 'text', 'show', '--id', item_id])['text'] == replacement


def test_markdown_input_limits_and_empty_source(canvas_cli, tmp_path):
    invoke, projects, project = canvas_cli
    created = invoke(['canvas', 'text', 'create', '--file', '-', '--x', '0', '--y', '0'], content='')
    assert invoke(['canvas', 'text', 'show', '--id', created['itemId']])['text'] == ''
    # Byte limit matters for Chinese as well as the schema's character limit.
    for content in ['字' * 349526, 'a' * (1024 * 1024 + 1)]:
        with pytest.raises(ValueError, match='1 MiB'):
            path = tmp_path / 'large.md'
            path.write_text(content, encoding='utf-8')
            cli.markdown_file(path)
    path = tmp_path / 'bad.md'
    path.write_bytes(b'\xff\xfe')
    with pytest.raises(UnicodeDecodeError):
        cli.markdown_file(path)
    assert len(projects.snapshot(project).canvasItems) == 1


def test_text_help_explains_format_versions_units_and_examples():
    runner = CliRunner()
    for verb in ['', 'create', 'show', 'update', 'resize']:
        result = runner.invoke(cli.app, ['canvas', 'text', *([verb] if verb else []), '--help'])
        assert result.exit_code == 0, result.output
        if verb:
            assert 'Example:' in result.output
        else:
            assert all(word in result.output for word in ['UTF-8', 'Markdown', 'MiB', 'zoom', 'conflicts'])


def test_complete_source_read_is_bounded_and_preserves_http_errors():
    from opendirector.domain.projects import ProjectError
    from opendirector.ports.files import MAX_CREATION_TEXT_BYTES

    client = cli.Client(uuid4(), 'http://test', None, None)
    client.http.close()
    source = b'\xef\xbb\xbf# Heading\r\n' + b'a' * (MAX_CREATION_TEXT_BYTES - 14)
    assert len(source) == MAX_CREATION_TEXT_BYTES
    requested = []
    def respond(request):
        requested.append(request.url.path)
        return httpx.Response(200, content=source)
    with httpx.Client(base_url='http://test', transport=httpx.MockTransport(respond)) as client.http:
        asset = uuid4()
        assert cli.text_content(client, asset) == source.decode('utf-8')
        assert requested == [f'/api/creation/projects/{client.project}/assets/{asset}/content']
        source += b'!'
        with pytest.raises(ValueError, match='1 MiB'):
            cli.text_content(client, asset)
    with httpx.Client(base_url='http://test', transport=httpx.MockTransport(lambda request:
            httpx.Response(404, json={'detail': 'Missing text asset', 'code': 'asset_missing'}))) as client.http:
        with pytest.raises(ProjectError, match='Missing text asset') as error:
            cli.text_content(client, asset)
        assert error.value.status == 404 and error.value.code == 'asset_missing'


def test_storyboard_preview_keeps_order_sources_and_project_state(canvas_cli, tmp_path, monkeypatch, capsys):
    invoke, projects, project = canvas_cli
    invoke(['canvas', 'text', 'create', '--file', '-', '--x', '80', '--y', '0'], content='《留灯》')
    before = projects.snapshot(project)
    source = str(before.assets[0].id)
    monkeypatch.setattr(cli.Client, 'open', lambda *_: pytest.fail('preview requested an edit session'))
    path = tmp_path / 'plan.json'
    args = ['canvas', 'storyboard-preview', '--file', str(path)]

    def shot(i, seconds):
        return dict(number=f'{i:02}', durationMs=seconds * 1000, text=f'镜头 {i}',
                    sources=[dict(assetId=source, locator=f'R{i + 5}')])

    shots = [shot(i, seconds) for i, seconds in enumerate((4, 3, 5, 4, 6, 5, 8, 5, 6, 4, 5, 5), 1)]
    scenes = [dict(title=f'场 {i + 1}', shots=shots[4 * i:4 * i + 4]) for i in range(3)]
    plan = dict(title='留灯', overview='夜景', scenes=scenes)
    path.write_text(json.dumps(plan), encoding='utf-8')
    preview = invoke(args)
    assert preview == invoke([*args[:-1], '-'], content=json.dumps(plan))
    assert (preview['shotCount'], preview['durationMs']) == (12, 60000)
    assert [s['durationMs'] for s in preview['scenes']] == [16000, 24000, 20000]
    assert [s['firstShot']['number'] for s in preview['scenes']] == ['01', '05', '09']
    assert preview['sources'][0]['assetId'] == source
    assert preview['sources'][0]['fingerprint'] == before.assets[0].fingerprint
    detail = invoke([*args, '--shot', '7'])
    assert detail['version'] == preview['version']
    assert detail['shot'] == shots[6]
    assert detail['position'] == dict(x=792, y=40)
    assert detail['parentId'] == preview['scenes'][1]['id']
    shots[6]['text'] = '老林捋平红线'
    path.write_text(json.dumps(plan), encoding='utf-8')
    assert invoke(args)['version'] != preview['version']

    rows = [shot(i, 3) for i in range(1, 61)]
    rows[36]['number'] = rows[37]['number'] = '037'
    plan['scenes'] = [dict(title='粗剪', shots=rows)]
    path.write_text(json.dumps(plan), encoding='utf-8')
    a, b = [invoke([*args, '--shot', str(i)]) for i in (37, 38)]
    assert a['shot']['number'] == b['shot']['number'] == '037'
    assert a['id'] != b['id'] and a['position'] != b['position']
    assert a['shot']['sources'] != b['shot']['sources']

    extreme = before.model_dump(mode='json')
    extreme['canvasItems'][0]['position']['x'] = 1e20
    monkeypatch.setattr(cli.Client, 'snapshot', lambda self: extreme)
    monkeypatch.setattr(cli.sys, 'argv', ['opendirector', '--project', str(project), *args])
    for language, phrase in [('en-US', 'too large'), ('zh-CN', '超出可排列范围')]:
        monkeypatch.setenv('OPENDIRECTOR_LANGUAGE', language)
        with pytest.raises(SystemExit) as exit_info:
            cli.main()
        error = json.loads(capsys.readouterr().out)
        assert exit_info.value.code == 1 and error['code'] == 'canvas_run_layout_extent'
        assert phrase in error['error']
    assert projects.snapshot(project) == before


def test_storyboard_rejects_invalid_input_without_writing(canvas_cli):
    _, projects, project = canvas_cli
    before = projects.snapshot(project)
    shot = dict(number='01', durationMs=4000, text='Door', sources=[dict(assetId=str(uuid4()), locator='P4')])
    plan = dict(title='Scene', overview='Night', scenes=[dict(title='Shop', shots=[shot])])
    args = ['--project', str(project), 'canvas', 'storyboard-preview', '--file', '-']

    def rejected(code, *extra):
        result = CliRunner().invoke(cli.app, [*args, *extra], input=json.dumps(plan))
        assert result.exit_code == 1 and result.exception.code == code

    rejected('storyboard_range', '--shot', '2')
    rejected('storyboard_source')
    shot['durationMs'] = 0
    rejected('storyboard_input')
    shot['durationMs'] = 4000
    plan['scenes'][0]['shots'] = [shot] * 498
    rejected('storyboard_limit')
    assert projects.snapshot(project) == before


def test_place_confirmed_storyboard_replays_after_edit(canvas_cli, tmp_path):
    invoke, projects, project = canvas_cli
    invoke(['canvas', 'text', 'create', '--file', '-', '--x', '80', '--y', '0'], content='《留灯》')
    before = projects.snapshot(project)
    source = str(before.assets[0].id)
    shots = [dict(number=f'{i:02}', durationMs=seconds * 1000, text=f'镜头 {i}',
                  sources=[dict(assetId=source, locator=f'R{i + 5}')])
             for i, seconds in enumerate((4, 3, 5, 4, 6, 5, 8, 5, 6, 4, 5, 5), 1)]
    plan = json.dumps(dict(title='留灯', overview='夜景', scenes=[
        dict(title=f'场 {i + 1}', shots=shots[4 * i:4 * i + 4]) for i in range(3)]))
    draft = tmp_path / 'draft.json'
    preview = ['canvas', 'storyboard-preview', '--file', '-']
    summary = invoke([*preview, '--save', str(draft)], content=plan)
    seventh = invoke([*preview, '--shot', '7'], content=plan)
    assert summary['version'] == seventh['version']
    assert projects.snapshot(project) == before
    submit = ['--operation-id', str(uuid4()), 'canvas', 'storyboard-place', '--file', str(draft),
              '--confirmed-version', summary['version']]
    receipt = invoke(submit)
    assert receipt['status'] == 'applied'
    placements = receipt['canvasPlacements']
    assert len(placements) == 17
    assert placements[0]['canvasPosition']['x'] > 80 + before.canvasItems[0].width
    assert [placements[i]['itemId'] for i in (2, 7, 12)] == [s['id'] for s in summary['scenes']]
    assert placements[10]['position'] == seventh['position']
    assert placements[10]['itemId'] == seventh['id']
    saved = CreationProjects(LocalProjects(tmp_path)).snapshot(project)
    assert saved.canvasItems[:1] == before.canvasItems
    assert saved.assets == before.assets and saved.jobs == before.jobs
    assert saved.editorDocuments == before.editorDocuments
    assert saved.canvasItems[11].title == '07 · 8 s'
    text = ['canvas', 'text', 'show', '--id', seventh['id']]
    shown = invoke(text)
    assert shown['text'] == '镜头 7\n\n[1] R12'
    invoke(['canvas', 'text', 'update', '--id', seventh['id'], '--file', '-',
            '--expected-version', shown['expectedVersion']], content='手改')
    edited = projects.snapshot(project)
    assert invoke(submit) == receipt
    assert invoke(text)['text'] == '手改'
    rejected = invoke(['--operation-id', str(uuid4()), *submit[2:]], status=1)
    assert rejected['issues'][0]['code'] == 'preview_expired'
    assert projects.snapshot(project) == edited


def test_storyboard_requires_matching_approval_and_current_project(canvas_cli, tmp_path, monkeypatch):
    invoke, projects, project = canvas_cli
    created = invoke(['canvas', 'text', 'create', '--file', '-', '--x', '90', '--y', '40'], content='夜景')
    item = created['itemId']
    shot = dict(number='01', durationMs=2000, text='夜景',
                sources=[dict(assetId=str(projects.snapshot(project).assets[0].id), locator='P1')])
    plan = json.dumps(dict(title='灯', overview='小巷', scenes=[dict(title='开场', shots=[shot])]))
    draft = tmp_path / 'draft.json'
    args = ['canvas', 'storyboard-preview', '--file', '-', '--save', str(draft)]
    summary = invoke(args, content=plan)
    original = draft.read_bytes()
    place = ['canvas', 'storyboard-place', '--file', str(draft)]
    approved = [*place, '--confirmed-version', summary['version']]
    before = projects.snapshot(project)

    def reject(command, code, content=None):
        result = CliRunner().invoke(cli.app, ['--project', str(project), *command], input=content)
        assert result.exit_code == 1 and result.exception.code == code

    reject(args, 'storyboard_save', plan)
    reject([*args[:-1], str(tmp_path / 'single.json'), '--shot', '1'], 'storyboard_save', plan)
    assert draft.read_bytes() == original
    assert CliRunner().invoke(cli.app, ['--project', str(project), *place]).exit_code == 2
    reject([*place, '--confirmed-version', str(uuid4())], 'storyboard_draft')
    fingerprint = digest(BatchPreview.model_validate_json(original))
    altered = json.loads(original)
    altered['payload']['operations'][-1]['payload']['item']['binding']['manualText'] = '日景'
    draft.write_text(json.dumps(altered), encoding='utf-8')
    reject(approved, 'storyboard_draft')
    forged = parse_command(dict(type='creation.batch', commandId=uuid4(), projectId=project,
                                expectedPreview=fingerprint, payload=altered['payload']))
    rejected = projects.execute(forged, source='external')
    assert rejected.status == 'rejected' and rejected.issues[0].code == 'preview_expired'
    assert projects.snapshot(project) == before

    draft.write_bytes(original)
    invoke(['canvas', 'update', '--item-id', item, '--locked', 'true',
            '--expected-version', f'canvas_item:{item}:1'])
    locked = projects.snapshot(project)
    for language, part in [('en-US', 'Preview again'), ('zh-CN', '重新预览')]:
        monkeypatch.setenv('OPENDIRECTOR_LANGUAGE', language)
        result = invoke(['--operation-id', str(uuid4()), *approved], status=1)
        assert result['issues'][0]['code'] == 'preview_expired'
        assert part in result['issues'][0]['message']
        assert projects.snapshot(project) == locked
    fresh = tmp_path / 'fresh.json'
    preview = invoke([*args[:-1], str(fresh)], content=plan)
    assert preview['version'] != summary['version']
    receipt = invoke([*place[:-1], str(fresh), '--confirmed-version', preview['version']])
    assert receipt['status'] == 'applied'
    assert projects.snapshot(project).canvasItems[0] == locked.canvasItems[0]


def placed_storyboard(canvas_cli, tmp_path):
    invoke, projects, project = canvas_cli
    invoke(['canvas', 'text', 'create', '--file', '-', '--x', '0', '--y', '0'], content='拍摄本')
    source = str(projects.snapshot(project).assets[0].id)
    shots = [dict(number=label, durationMs=4000, text=f'原稿 {i}',
                  sources=[dict(assetId=source, locator=f'R{i}')])
             for i, label in enumerate(['05', '05', '06', '07', '08', '09'])]
    plan = dict(title='留灯', overview='夜景', scenes=[dict(title='第二场', shots=shots)])
    draft = tmp_path / 'base.json'
    preview = invoke(['canvas', 'storyboard-preview', '--file', '-', '--save', str(draft)], content=json.dumps(plan))
    version = preview['version']
    placed = invoke(['canvas', 'storyboard-place', '--file', str(draft), '--confirmed-version', version])
    scene, *ids = [item['itemId'] for item in placed['canvasPlacements'][2:]]
    command = ['canvas', 'storyboard-diff', '--draft', str(draft), '--version', version, '--file', '-']
    return command, scene, ids


def test_storyboard_revision_compares_only_changed_shots(canvas_cli, tmp_path):
    invoke, projects, project = canvas_cli
    command, scene, ids = placed_storyboard(canvas_cli, tmp_path)
    proposed = [dict(itemId=key, text=f'新版 {i}\n\n[1] R{i}') for i, key in enumerate(ids)]
    proposed[0]['text'] = '原稿 0\n\n[1] R0'
    data = json.dumps(dict(changes=proposed[::-1]))

    def lock(key):
        invoke(['canvas', 'update', '--item-id', key, '--locked', 'true',
                '--expected-version', f'canvas_item:{key}:1'])

    invoke(['canvas', 'text', 'update', '--id', ids[3], '--file', '-',
            '--expected-version', f'canvas_item:{ids[3]}:1'], content='手改对白')
    move = dict(itemId=ids[3], positionSpace='parent', position=dict(x=811, y=54))
    invoke(['canvas', 'move', '--items', json.dumps([move]), '--expected-version', f'canvas_item:{ids[3]}:2'])
    lock(ids[4])
    invoke(['canvas', 'hide', '--item-id', ids[5], '--expected-version', f'canvas_item:{ids[5]}:1'])
    before = projects.snapshot(project)
    diff = invoke(command, content=data)
    assert projects.snapshot(project) == before
    assert diff['eventCursor'] == before.eventCursor
    rows = diff['changes']
    assert [row['itemId'] for row in rows] == ids[1:]
    assert [row['status'] for row in rows] == ['review', 'review', 'conflict', 'locked', 'unavailable']
    assert rows[2]['position'] == move['position'] and rows[2]['parentId'] == scene
    assert rows[3]['parentId'] == scene
    assert rows[2]['base'] == '原稿 3\n\n[1] R3'
    assert rows[2]['current'] == '手改对白' and rows[2]['proposed'] == proposed[3]['text']
    assert all('expectedVersion' not in row for row in rows[2:])
    assert rows[0]['expectedVersion'] == f'canvas_item:{ids[1]}:1'
    result = invoke(['canvas', 'text', 'update', '--id', ids[1], '--file', '-',
                     '--expected-version', rows[0]['expectedVersion']], content=rows[0]['proposed'])
    assert result['status'] == 'applied'
    saved = CreationProjects(LocalProjects(tmp_path)).snapshot(project)
    assert [n for n in saved.canvasItems if str(n.id) != ids[1]] == [
        n for n in before.canvasItems if str(n.id) != ids[1]]
    assert saved.editorDocuments == before.editorDocuments and saved.jobs == before.jobs
    assert [row['itemId'] for row in invoke(command, content=data)['changes']] == ids[2:]
    assert projects.snapshot(project) == saved

    move['itemId'] = ids[2]
    invoke(['canvas', 'move', '--items', json.dumps([move]), '--expected-version', rows[1]['expectedVersion']])
    moved = projects.snapshot(project)
    stale = invoke(['canvas', 'text', 'update', '--id', ids[2], '--file', '-',
                    '--expected-version', rows[1]['expectedVersion']], content='过期', status=1)
    assert stale['status'] == 'rejected' and projects.snapshot(project) == moved
    assert invoke(command, content=data)['changes'][0]['expectedVersion'] == f'canvas_item:{ids[2]}:2'
    lock(scene)
    assert invoke(command, content=data)['changes'][0]['status'] == 'locked'
    final = projects.snapshot(project)
    for args, content in [
        (command, dict(changes=[proposed[0], proposed[0]])),
        (command, dict(changes=[dict(itemId=scene, text='组')])),
        (command, dict(changes=[dict(itemId=str(uuid4()), text='未知')])),
        (command, dict(changes=[])),
        ([*command[:5], str(uuid4()), *command[6:]], dict(changes=proposed)),
    ]:
        result = CliRunner().invoke(cli.app, ['--project', str(project), *args], input=json.dumps(content))
        assert result.exit_code == 1 and result.exception.code in ('storyboard_revision', 'storyboard_draft')
    assert projects.snapshot(project) == final


def test_storyboard_revision_requires_fresh_clarification_and_respects_batch_lock(canvas_cli, tmp_path):
    invoke, projects, project = canvas_cli
    command, scene, ids = placed_storyboard(canvas_cli, tmp_path)
    shot = ids[1]
    invoke(['canvas', 'text', 'update', '--id', shot, '--file', '-',
            '--expected-version', f'canvas_item:{shot}:1'], content='第一次换稿')
    saved = projects.snapshot(project)
    next_change = dict(itemId=shot, text='第二次换稿')

    def compare_next():
        return invoke(command, content=json.dumps(dict(changes=[next_change])))['changes'][0]

    conflict = compare_next()
    assert conflict['status'] == 'conflict' and conflict['current'] == '第一次换稿'
    assert 'expectedVersion' not in conflict
    next_change['resolvedRevision'] = conflict['currentRevision']
    review = compare_next()
    assert review['status'] == 'review' and review['expectedVersion'] == f'canvas_item:{shot}:2'
    assert projects.snapshot(project) == saved
    invoke(['canvas', 'text', 'update', '--id', shot, '--file', '-',
            '--expected-version', review['expectedVersion']], content=review['proposed'])
    next_change['text'] = '第三次换稿'
    stale_resolution = compare_next()
    assert stale_resolution['status'] == 'conflict' and 'expectedVersion' not in stale_resolution
    assert stale_resolution['current'] == '第二次换稿'
    next_change['resolvedRevision'] = stale_resolution['currentRevision']
    batch = [dict(type='canvas.update', payload=dict(itemId=shot, locked=True))]
    invoke(['creation', 'batch', '--operations', json.dumps(batch), '--expected-version', f'canvas_item:{shot}:3'])
    locked = compare_next()
    assert locked['status'] == 'locked' and locked['parentId'] == scene and 'expectedVersion' not in locked
