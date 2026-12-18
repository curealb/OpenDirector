import asyncio
import os
from pathlib import Path
import shutil
import subprocess
from unittest.mock import patch
from uuid import UUID, uuid4, uuid5
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from docx_fixture import docx_bytes, picture
from xlsx_fixture import xlsx
from opendirector.application.creation.creation_artifacts import publish_artifact
from opendirector.application.creation.creation_canvas import asset_ref
from opendirector.media.docx import read_docx
from opendirector.domain.creation.assets import AssetProvenance
from opendirector.agent.context import RunContext
from opendirector.agent.gateway import ToolGateway
from opendirector.agent.tools import AgentTools
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.contract_messages import contract_message
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector_api.main import create_app


pytestmark = pytest.mark.cpu


@pytest.fixture
def publication(tmp_path):
    projects = CreationProjects(LocalProjects(tmp_path))
    pid, turn, session = uuid4(), uuid4(), str(uuid4())
    projects.execute(parse_command({'type': 'project.create', 'projectId': pid,
        'commandId': uuid4(), 'payload': {'name': 'Artifact tests'}}))
    directory = projects.open(pid, session)
    with projects.local.transaction() as db:
        directory, _, _ = projects._load(db, pid)
    work = directory / 'agent-runs' / str(turn) / 'work'
    work.mkdir(parents=True)
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    run = RunContext(runtime='codex', project_id=pid, turn_id=turn, session=session,
        directory=directory, config=None, messages=[], selected_skills=[])
    return business, run, work


def publish(publication, path, *, identity=None, name=None, sources=()):
    business, run, _ = publication
    command = parse_command({'type': 'artifact.publish', 'projectId': run.project_id,
        'commandId': uuid5(run.turn_id, str(identity)) if identity is not None else uuid4(),
        'payload': {'path': path, 'name': name or Path(path).name, 'sources': list(sources)}})
    receipt = publish_artifact(business.assets, command, execution_directory=run.directory / 'agent-runs' / str(run.turn_id) / 'work', session=run.session,
        provenance=AssetProvenance(source='agent_written', agentRunId=run.turn_id, agentRuntime='codex',
            sources=command.payload.sources))
    assert receipt.status == 'applied'
    asset = business.assets.get(run.project_id, receipt.changed[0].id)
    return {**receipt.model_dump(mode='json'), 'asset': asset.model_dump(mode='json'),
        'reference': asset_ref(asset).model_dump(mode='json')}



def test_text_image_publication_replay_and_content_conflict(publication):
    business, run, work = publication
    original = work / 'plan.md'
    original.write_text('A plan')
    identity = 'segment-01'
    result = publish(publication, 'plan.md', identity=identity)
    assert result['status'] == 'applied'
    assert result['asset']['provenance']['agentRunId'] == str(run.turn_id)
    assert result['asset']['metadata']['mimeType'] == 'text/markdown'
    assert publish(publication, 'plan.md', identity=identity)['asset']['id'] == result['asset']['id']
    with pytest.raises(ProjectError, match='不同输入'):
        publish(publication, 'plan.md', identity=identity, name='other.md')
    original.write_text('Changed')
    assert publish(publication, 'plan.md', identity=identity)['asset']['fingerprint'] == result['asset']['fingerprint']
    assert len(business.projects.snapshot(run.project_id).assets) == 1
    assert original.read_text() == 'Changed'
    Image.new('RGB', (13, 7), 'purple').save(work / 'frame.png')
    image = publish(publication, str(work / 'frame.png'), sources=[result['reference']])
    assert image['asset']['metadata']['width'] == 13
    assert image['asset']['provenance']['sources'] == [result['reference']]


@pytest.mark.anyio
async def test_artifact_publish_retries_local_input_before_staging(publication, monkeypatch):
    from unittest.mock import Mock

    business, run, work = publication
    gateway = ToolGateway(business, run)
    gateway.execution_directory = work
    (work / 'source.md').write_text('Original')
    (work / 'empty.md').touch()
    begin = Mock(wraps=business.assets.uploads.begin)
    monkeypatch.setattr(business.assets.uploads, 'begin', begin)

    def request(path, name='artifact.md'):
        return {'type': 'artifact.publish', 'payload': {'path': path, 'name': name}}

    correct = request('source.md')
    for bad in (request('missing/source.md'), request('empty.md'), request('source.md', 'sub/artifact.md')):
        denied = await gateway.call('publish', 'execute_command', bad)
        assert denied.error and denied.release_id
    outside = request('../outside.md')
    denied = await gateway.call('outside', 'execute_command', outside)
    assert denied.error and not denied.release_id
    assert (await gateway.call('outside', 'execute_command', outside)).value == denied.value
    assert (await gateway.call('outside', 'execute_command', correct)).value['code'] == 'command_conflict'
    gateway.execution_directory = work / 'missing-root'
    denied = await gateway.call('host-root', 'execute_command', correct)
    assert denied.error and not denied.release_id
    gateway.execution_directory = work
    assert (await gateway.call('host-root', 'execute_command', correct)).value == denied.value
    assert (await gateway.call('host-root', 'execute_command', request('source.md', 'other.md'))).value['code'] == 'command_conflict'
    begin.assert_not_called()
    assert not business.projects.snapshot(run.project_id).assets

    published = await gateway.call('publish', 'execute_command', correct)
    assert published.error is None and published.value['status'] == 'applied'
    assert (await gateway.call('publish', 'execute_command', correct)).value == published.value
    assert (await gateway.call('publish', 'execute_command', request('source.md', 'other.md'))).value['code'] == 'command_conflict'
    begin.assert_called_once()
    assert len(business.projects.snapshot(run.project_id).assets) == 1
    await gateway.close()


@pytest.mark.anyio
async def test_asset_download_retries_exclusive_open_collision_but_keeps_failed_copy_bound(publication, monkeypatch):
    business, run, work = publication
    (work / 'source.md').write_bytes(b'Original')
    asset = publish(publication, 'source.md')['asset']
    gateway = ToolGateway(business, run)
    gateway.execution_directory = work
    occupied = work / 'occupied.md'
    occupied.write_bytes(b'Existing file')
    correct = {'assetId': asset['id'], 'revision': asset['revision'], 'path': 'downloaded.md'}
    rejected = await gateway.call('download', 'asset_download', {**correct, 'path': occupied.name})
    assert rejected.value['code'] == 'asset_download_destination_exists' and rejected.release_id
    missing = await gateway.call('download', 'asset_download', {**correct, 'path': 'missing/output.md'})
    assert missing.error and missing.release_id
    copied = await gateway.call('download', 'asset_download', correct)
    assert copied.error is None and copied.value['fingerprint'] == asset['fingerprint']
    assert occupied.read_bytes() == b'Existing file'
    assert (work / correct['path']).read_bytes() == b'Original'
    assert (await gateway.call('download', 'asset_download', correct)).value == copied.value
    assert (await gateway.call('download', 'asset_download', {**correct, 'path': 'another.md'})).value['code'] == 'command_conflict'

    def broken_copy(chunks, output, **_):
        output.write(next(chunks)[:1])
        raise FileExistsError('copy failed after writing')

    monkeypatch.setattr('opendirector.application.library.creation_assets.copy_verified_asset', broken_copy)
    partial = {**correct, 'path': 'partial.md'}
    failed = await gateway.call('copy-failure', 'asset_download', partial)
    assert failed.value['code'] == 'asset_download_destination_exists' and not failed.release_id
    assert (await gateway.call('copy-failure', 'asset_download', partial)).value == failed.value
    assert (await gateway.call('copy-failure', 'asset_download', {**correct, 'path': 'retry.md'})).value['code'] == 'command_conflict'
    assert not (work / 'retry.md').exists()
    await gateway.close()


def test_agent_text_read_keeps_64_kib_budget_and_bom_decoding(publication):
    business, run, work = publication
    source = work / 'notes.md'
    source.write_bytes(b'\xef\xbb\xbf# Notes\r\n' + b'a' * (65536 - 12))
    small = publish(publication, 'notes.md')
    source.write_bytes(b'a' * 65537)
    large = publish(publication, 'notes.md')
    async def read(asset):
        return await business.execute(run.project_id, run.turn_id, run.session, str(uuid4()),
            'read', {'path': f"asset:{asset['asset']['id']}"}, roots=[], config=None)
    assert asyncio.run(read(small)) == '# Notes\r\n' + 'a' * (65536 - 12)
    with pytest.raises(ProjectError, match='64 KB'):
        asyncio.run(read(large))
    with pytest.raises(ProjectError, match='64 KB'):
        asyncio.run(business.execute(run.project_id, run.turn_id, run.session, str(uuid4()),
            'read', {'path': str(source)}, roots=[work], config=None))


def docx(path, body, **options):
    path.write_bytes(docx_bytes(body, **options))


@pytest.mark.anyio
@pytest.mark.parametrize('body,expected', [
    ('<w:p><w:r><w:t>第二场</w:t></w:r></w:p><w:p><w:r><w:t>老林推门。</w:t></w:r></w:p>'
     '<w:p><w:r><w:t>爸，</w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>Wait!</w:t></w:r></w:p>',
     {'text': '第二场\n老林推门。\n爸，Wait!', 'skippedTables': 0}),
    ('<w:p><w:r><w:t>Intro</w:t><w:br/><w:t>At dawn</w:t></w:r></w:p>'
     '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Table text</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
     '<w:p><w:r><w:t>End</w:t></w:r></w:p>',
     {'text': 'Intro\nAt dawn\nEnd', 'skippedTables': 0,
      'tables': [{'afterParagraph': 1, 'rows': [['Table text']]}]}),
    ('<w:tbl><w:tr><w:tc><w:p/></w:tc><w:tc><w:p><w:r><w:t>0007</w:t></w:r></w:p>'
     '<w:p><w:r><w:t>蓝</w:t></w:r></w:p></w:tc></w:tr></w:tbl>',
     {'text': '', 'skippedTables': 0, 'tables': [{'afterParagraph': 0, 'rows': [['', '0007\n蓝']]}]}),
    ('<w:p/><w:tbl><w:tr><w:tc><w:tbl/></w:tc></w:tr></w:tbl>'
     '<w:tbl><w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr><w:p/></w:tc></w:tr></w:tbl>'
     '<w:p/><w:tbl><w:tr><w:tc><w:p><w:r><w:t>老林</w:t></w:r></w:p></w:tc></w:tr></w:tbl>',
     {'text': '\n', 'skippedTables': 2, 'tables': [
         {'afterParagraph': 1, 'rows': None}, {'afterParagraph': 1, 'rows': None},
         {'afterParagraph': 2, 'rows': [['老林']]}]}),
    ('<w:p/><w:p><w:r><w:t>Intro</w:t><w:br/></w:r></w:p>'
     f'<w:tbl><w:tr><w:tc><w:p><w:r>{picture()}<w:t>A</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
     f'<w:p><w:r>{picture()}<w:br/></w:r><w:hyperlink><w:r>{picture("anchor", "link")}</w:r></w:hyperlink></w:p>'
     '<w:p><w:r><w:t>图注 B03</w:t></w:r></w:p>',
     {'text': '\nIntro\n\n\n\n图注 B03', 'skippedTables': 0, 'tables': [{'afterParagraph': 2, 'rows': [['A']]}],
      'imageAnchors': [{'paragraph': 3, 'textLine': 4, 'contentRead': False},
                       {'paragraph': 3, 'textLine': 5, 'contentRead': False}]}),
    ('<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>巷口</w:t><w:br/></w:r></w:p><w:p/>'
     '<w:tbl><w:tr><w:tc><w:p><w:pPr><w:outlineLvl w:val="0"/></w:pPr>'
     '<w:r><w:t>A</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
     '<w:p><w:pPr><w:pStyle w:val="Heading1"/><w:outlineLvl w:val="1"/></w:pPr><w:r><w:t>巷口</w:t></w:r></w:p>'
     '<w:p><w:pPr><w:pStyle w:val="Heading2"/><w:outlineLvl w:val="9"/></w:pPr><w:r><w:t>夜</w:t></w:r></w:p>',
     {'text': '巷口\n\n\n巷口\n夜', 'skippedTables': 0, 'tables': [{'afterParagraph': 2, 'rows': [['A']]}],
      'headings': [{'level': 1, 'paragraph': 1, 'textLine': 1}, {'level': 2, 'paragraph': 3, 'textLine': 4}]}),
    ('<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>Title</w:t></w:r></w:p>'
     '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t> </w:t></w:r></w:p>'
     '<w:p><w:pPr><w:pStyle w:val="Heading10"/></w:pPr><w:r><w:t>End</w:t></w:r></w:p>',
     {'text': 'Title\n \nEnd', 'skippedTables': 0}),
    (f'<w:p><w:r><w:drawing/>{picture().replace("pic:pic", "pic:shape")}<w:t>Only text</w:t></w:r></w:p>',
     {'text': 'Only text', 'skippedTables': 0}),
])
async def test_read_docx_body(publication, body, expected):
    business, run, work = publication
    docx(work / 'script.DOCX', body)
    asset = publish(publication, 'script.DOCX')['asset']
    before = business.projects.snapshot(run.project_id)
    gateway = ToolGateway(business, run)
    result = await gateway.call('script', 'read', {'path': f"asset:{asset['id']}"})
    assert not result.error, result
    assert result.value == expected
    assert asset['kind'] == 'file'
    assert business.projects.snapshot(run.project_id) == before
    await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('options', [{'encoding': 'utf-16'}, {'cp437_extra_without_utf8_flag': True}])
async def test_read_docx_encodings(publication, options):
    business, run, work = publication
    docx(work / 'script.docx', '<w:p><w:r><w:t>第二场 老林：爸，回家吧。</w:t></w:r></w:p>', **options)
    asset = publish(publication, 'script.docx')['asset']
    gateway = ToolGateway(business, run)
    try:
        result = await gateway.call('script', 'read', {'path': f"asset:{asset['id']}"})
        assert not result.error, result
        assert result.value == {'text': '第二场 老林：爸，回家吧。', 'skippedTables': 0}
    finally:
        await gateway.close()


def test_nested_docx_override_is_rejected_at_publish(publication):
    business, run, work = publication
    docx(work / 'nested.docx', '<w:p><w:r><w:t>Nested</w:t></w:r></w:p>', nested=True)
    with pytest.raises(ProjectError) as error:
        publish(publication, 'nested.docx')
    assert error.value.code == 'docx_invalid'
    assert business.projects.snapshot(run.project_id).assets == ()


@pytest.mark.anyio
async def test_same_name_docx_chat_references_keep_versions_and_bodies_distinct(publication):
    from opendirector.agent.references import resolve_turn_references
    business, run, work = publication
    (work / 'first').mkdir()
    (work / 'second').mkdir()
    docx(work / 'first' / 'script.docx', '<w:p><w:r><w:t>第二场 老林：爸，回家吧。</w:t></w:r></w:p>')
    docx(work / 'second' / 'script.docx', '<w:p><w:r><w:t>第二场 老林：灯还亮着。</w:t></w:r></w:p>')
    first = publish(publication, 'first/script.docx', identity='first', name='留灯.docx')['asset']
    second = publish(publication, 'second/script.docx', identity='second', name='留灯.docx')['asset']
    assert first['name'] == second['name'] == '留灯.docx'
    assert first['kind'] == second['kind'] == 'file'
    assert first['id'] != second['id']
    assert first['fingerprint'] != second['fingerprint']

    snapshot = business.projects.snapshot(run.project_id)
    references = resolve_turn_references(snapshot, run.turn_id, [
        {'type': 'reference', 'assetId': first['id'], 'name': first['name'], 'fingerprint': first['fingerprint']},
    ], [second['id']])
    assert [str(ref.asset.assetId) for ref in references] == [first['id'], second['id']]
    assert [ref.asset.fingerprint for ref in references] == [first['fingerprint'], second['fingerprint']]

    gateway = ToolGateway(business, run)
    try:
        read_first = await gateway.call('first', 'read', {'path': f"asset:{first['id']}"})
        read_second = await gateway.call('second', 'read', {'path': f"asset:{second['id']}"})
        assert read_first.value == {'text': '第二场 老林：爸，回家吧。', 'skippedTables': 0}
        assert read_second.value == {'text': '第二场 老林：灯还亮着。', 'skippedTables': 0}
    finally:
        await gateway.close()
    after = business.projects.snapshot(run.project_id)
    assert after.canvasItems == snapshot.canvasItems
    assert after.editorDocuments == snapshot.editorDocuments
    assert after.jobs == snapshot.jobs
    assert {str(asset.id) for asset in after.assets} == {first['id'], second['id']}


def test_docx_outline_integer_spellings(tmp_path):
    values = ['01', '+1', '-0', ' 1 ', '008', '+09', '-1', '1_0', '1.0', '8' * 5000]
    script = tmp_path / 'outline.docx'
    docx(script, ''.join(
        f'<w:p><w:pPr><w:pStyle w:val="Heading4"/><w:outlineLvl w:val="{value}"/></w:pPr>'
        '<w:r><w:t>Scene</w:t></w:r></w:p>' for value in values))
    with script.open('rb') as stream:
        result = read_docx(stream, script.stat().st_size)
    assert result['headings'] == [
        {'level': level, 'paragraph': index, 'textLine': index}
        for index, level in enumerate([2, 2, 1, 2, 9], 1)]


def test_read_docx_failures(tmp_path):
    script = tmp_path / 'script.docx'

    def rejected(code):
        with script.open('rb') as stream, pytest.raises(ProjectError) as error:
            read_docx(stream, script.stat().st_size)
        assert error.value.code == code

    script.write_bytes(b'not a document')
    rejected('docx_invalid')
    with ZipFile(script, 'w') as package:
        package.writestr('word/document.xml', '<document/>')
    rejected('docx_invalid')
    docx(script, '<w:p>')
    rejected('docx_invalid')
    docx(script, '<w:p><w:r><w:t>Nested</w:t></w:r></w:p>', nested=True)
    rejected('docx_invalid')
    docx(script, '<w:p><w:r><w:drawing/></w:r></w:p>')
    rejected('docx_empty')
    docx(script, '<w:p><w:r><w:t>&test;</w:t></w:r></w:p>', prefix='<!DOCTYPE foo [<!ENTITY test "hi">]>')
    rejected('docx_invalid')
    docx(script, '<w:p><w:r><w:t>' + '汉' * 21846 + '</w:t></w:r></w:p>')
    rejected('docx_text_limit')
    docx(script, '<w:tbl><w:tr><w:tc><w:p/></w:tc></w:tr></w:tbl>')
    rejected('docx_empty')
    docx(script, '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>' + 'a' * 65536 + '</w:t></w:r></w:p></w:tc></w:tr></w:tbl>')
    rejected('docx_text_limit')
    docx(script, f'<w:p><w:r>{picture()}</w:r></w:p>')
    rejected('docx_empty')
    docx(script, '<w:p><w:r><w:t>' + 'a' * 65500 + '</w:t>' + picture() + '</w:r></w:p>')
    rejected('docx_text_limit')
    docx(script, '<w:p><w:pPr><w:outlineLvl w:val="0"/></w:pPr><w:r><w:t>' + 'a' * 65500 + '</w:t></w:r></w:p>')
    rejected('docx_text_limit')
    docx(script, ' ' * (4 * 1024 * 1024))
    rejected('docx_size_limit')


@pytest.mark.anyio
async def test_read_csv_records_with_source_lines(publication):
    business, run, work = publication
    data = ('声音编号,起始镜号,结束镜号,备注\r\nS01,01,03,\r\nS02,04,04,敲门\r\nS03,07,07,按拍摄本原句，不能加速\r\n'
            'S04,07,07,"保留 ""原声"",\r\n不变速"\r\nS04,07,07,=1+1\r\nS04,07,07,=1+1')
    (work / 'sound.CSV').write_bytes(data.encode('utf-8-sig'))
    asset = publish(publication, 'sound.CSV')['asset']
    before = business.projects.snapshot(run.project_id)
    gateway = ToolGateway(business, run)
    try:
        result = await gateway.call('sound', 'read', {'path': f"asset:{asset['id']}"})
        assert not result.error, result
        records = result.value['records']
        assert [(r['startLine'], r['endLine']) for r in records] == [
            (1, 1), (2, 2), (3, 3), (4, 4), (5, 6), (7, 7), (8, 8)]
        assert [r['fields'] for r in records] == [
            ['声音编号', '起始镜号', '结束镜号', '备注'], ['S01', '01', '03', ''], ['S02', '04', '04', '敲门'],
            ['S03', '07', '07', '按拍摄本原句，不能加速'], ['S04', '07', '07', '保留 "原声",\r\n不变速'],
            ['S04', '07', '07', '=1+1'], ['S04', '07', '07', '=1+1']]
        assert business.projects.snapshot(run.project_id) == before
    finally:
        await gateway.close()


@pytest.mark.anyio
async def test_csv_read_failures_preserve_project(publication):
    business, run, work = publication
    gateway = ToolGateway(business, run)
    try:
        for data, code in [
            (b'\xff,07', 'csv_encoding'), (b'a,b\n07,"unfinished', 'csv_invalid'),
            (b'a,\x00b', 'csv_invalid'), (b'\xef\xbb\xbf', 'csv_empty'), (b',,\n', 'csv_empty'),
            (b'x' * 65537, 'csv_limit'), (b'07\n' * 2000, 'csv_limit'),
        ]:
            (work / 'sound.csv').write_bytes(data)
            asset = publish(publication, 'sound.csv')['asset']
            before = business.projects.snapshot(run.project_id)
            result = await gateway.call(str(uuid4()), 'read', {'path': f"asset:{asset['id']}"})
            assert result.error and result.value['code'] == code, result
            assert '请' in contract_message(code, 'zh-CN', result.error)
            assert contract_message(code, 'en-US', result.error) == result.error
            assert business.projects.snapshot(run.project_id) == before
    finally:
        await gateway.close()


@pytest.mark.anyio
@pytest.mark.parametrize('chart', [False, True])
async def test_read_xlsx_by_sheet_and_original_coordinate(publication, chart):
    business, run, work = publication
    xlsx(work / 'shots.XLSX',
         '<row r="12"><c r="B12" t="s"><v>0</v></c><c r="D12" t="inlineStr"><is><t>日</t></is></c>'
         '<c r="H12"><v>4</v></c></row><row r="16"><c r="B16" t="str"><v>07</v></c></row>'
         '<row r="17"><c r="B17" t="str"><v>12</v></c><c r="C17"><f>1+1</f><v>2</v></c></row>'
         '<row r="1048576"><c r="XFD1048576"><f>1/0</f></c></row>',
         merges='<mergeCells><mergeCell ref="D12:E12"/></mergeCells>', chart=chart)
    asset = publish(publication, 'shots.XLSX')['asset']
    before = business.projects.snapshot(run.project_id)
    gateway = ToolGateway(business, run)
    try:
        result = await gateway.call('shots', 'read', {'path': f"asset:{asset['id']}"})
        assert not result.error, result
        assert result.value == {'sheets': [
            {'name': '分镜', 'cells': {'B12': '07', 'D12': '日', 'H12': 4, 'B16': '07', 'B17': '12',
                                      'C17': {'cached': 2}, 'XFD1048576': {'cached': None}}, 'merges': ['D12:E12']},
            {'name': '道具', 'cells': {'B12': '钥匙'}, 'merges': []},
            {'name': '内部', 'hidden': True},
        ]}
        assert business.projects.snapshot(run.project_id) == before
    finally:
        await gateway.close()


@pytest.mark.anyio
async def test_xlsx_read_failures_preserve_project(publication):
    business, run, work = publication
    file = work / 'shots.xlsx'
    gateway = ToolGateway(business, run)

    async def rejected(code):
        before = business.projects.snapshot(run.project_id)
        with pytest.raises(ProjectError) as admission:
            publish(publication, file.name)
        assert admission.value.code == code
        assert business.projects.snapshot(run.project_id) == before

        with patch('opendirector.infrastructure.creation_uploads.read_xlsx'):
            previously_registered = publish(publication, file.name)['asset']
        before = business.projects.snapshot(run.project_id)
        result = await gateway.call(str(uuid4()), 'read', {'path': f"asset:{previously_registered['id']}"})
        assert result.error and result.value['code'] == code, result
        assert '请' in contract_message(code, 'zh-CN', result.error)
        assert contract_message(code, 'en-US', result.error) == result.error
        assert business.projects.snapshot(run.project_id) == before

    try:
        file.write_bytes(b'not a workbook')
        await rejected('xlsx_invalid')
        file.write_bytes(docx_bytes('<w:p/>'))
        await rejected('xlsx_invalid')
        xlsx(file, '')
        await rejected('xlsx_empty')
        row = '<row r="1"><c r="A1" t="str"><v>data</v></c></row>'
        xlsx(file, row)
        encrypted = bytearray(file.read_bytes())
        encrypted[encrypted.index(b'PK\x01\x02') + 8] |= 1
        file.write_bytes(encrypted)
        await rejected('xlsx_invalid')
        xlsx(file, row, chart=True, target='worksheets/missing.xml')
        await rejected('xlsx_invalid')
        xlsx(file, row, chart=True, target='sharedStrings.xml')
        await rejected('xlsx_invalid')
        xlsx(file, row, chart=True, prefix='<broken>')
        await rejected('xlsx_invalid')
        xlsx(file, row, prefix='<!DOCTYPE worksheet>')
        await rejected('xlsx_invalid')
        xlsx(file, row, target='https://example.org/worksheet')
        await rejected('xlsx_invalid')
        xlsx(file, row.replace('data', '字' * 22000))
        await rejected('xlsx_limit')
        xlsx(file, row)
        with ZipFile(file, 'a') as package:
            package.writestr('oversize.xml', b' ' * (8 * 1024 * 1024), compress_type=ZIP_DEFLATED)
        await rejected('xlsx_limit')
    finally:
        await gateway.close()


@pytest.mark.anyio
async def test_read_text_rejects_non_docx_file(publication):
    business, run, work = publication
    gateway = ToolGateway(business, run)
    (work / 'other.bin').write_bytes(b'\x00\xff')
    asset = publish(publication, 'other.bin')['asset']
    before = business.projects.snapshot(run.project_id)
    result = await gateway.call(str(uuid4()), 'read', {'path': f"asset:{asset['id']}"})
    assert result.error and result.value['code'] == 'asset_not_readable', result
    assert 'DOCX, XLSX, CSV' in result.error
    assert business.projects.snapshot(run.project_id) == before
    await gateway.close()


def test_file_scope_links_empty_and_other_turn_are_rejected(publication, tmp_path):
    _, _, work = publication
    outside = tmp_path / 'outside.md'
    outside.write_text('outside')
    for path in [str(outside), '../outside.md']:
        with pytest.raises(ProjectError, match='本轮执行目录'):
            publish(publication, path)
    if os.name == 'nt':
        import _winapi
        alias = work / 'directory'
        _winapi.CreateJunction(str(tmp_path), str(alias))
        paths = ['directory/outside.md']
    else:
        (work / 'link.md').symlink_to(outside)
        (work / 'directory').symlink_to(tmp_path, target_is_directory=True)
        paths = ['link.md', 'directory/outside.md']
    try:
        for path in paths:
            with pytest.raises(OSError):
                publish(publication, path)
    finally:
        if os.name == 'nt': alias.rmdir()
    (work / 'empty.md').touch()
    with pytest.raises(ProjectError, match='非空普通文件'):
        publish(publication, 'empty.md')
    (work / 'folder').mkdir()
    with pytest.raises(ProjectError, match='非空普通文件'):
        publish(publication, 'folder', name='directory.md')


def test_retry_after_lost_commit_response_does_not_duplicate(publication, monkeypatch):
    business, run, work = publication
    (work / 'plan.md').write_text('plan')
    execute = business.assets.register
    def lost(*args, **kwargs):
        execute(*args, **kwargs)
        raise OSError('lost response')
    identity = uuid4()
    monkeypatch.setattr(business.assets, 'register', lost)
    with pytest.raises(OSError, match='lost response'):
        publish(publication, 'plan.md', identity=identity)
    monkeypatch.setattr(business.assets, 'register', execute)
    assert publish(publication, 'plan.md', identity=identity)['status'] == 'applied'
    assert len(business.projects.snapshot(run.project_id).assets) == 1


def test_five_video_artifacts_become_independent_assets(publication):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('requires ffmpeg and ffprobe')
    business, run, work = publication
    source = work / 'source.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=32x32:r=24',
        '-frames:v', '12', '-pix_fmt', 'yuv420p', str(source)], check=True)
    original = publish(publication, 'source.mp4')
    gateway = ToolGateway(business, run)
    async def publish_segments():
        for index in range(5):
            name = f'segment-{index}.mp4'
            shutil.copyfile(source, work / name)
            response = await gateway.call(str(index), 'execute_command', {'type': 'artifact.publish',
                'payload': {'path': name, 'name': name, 'sources': [original['reference']]}})
            assert response.error is None, response
            asset = business.assets.get(run.project_id, response.value['changed'][0]['id'])
            assert asset.metadata.frameRate == 24
            shown = await gateway.call(f'canvas-{index}', 'execute_command', {
                'type': 'canvas.show', 'payload': {'item': {'id': str(uuid4()),
                    'projectId': str(run.project_id), 'kind': 'video', 'title': name,
                    'position': {'x': index * 360, 'y': 0},
                    'binding': {'role': 'material', 'objectRef': asset_ref(asset).model_dump(mode='json')}}}})
            assert shown.error is None, shown
        await gateway.close()
    asyncio.run(publish_segments())
    assets = business.projects.snapshot(run.project_id).assets
    assert len(assets) == 6
    assert len({asset.id for asset in assets}) == 6
    assert all(asset.kind == 'video' for asset in assets)
    assert len(business.projects.snapshot(run.project_id).canvasItems) == 5


def test_generic_file_and_audio_follow_shared_import_rules(publication):
    import wave
    _, _, work = publication
    (work / 'report.html').write_text('<html>Report</html>')
    report = publish(publication, 'report.html')
    assert report['asset']['kind'] == 'file'
    with wave.open(str(work / 'sound.wav'), 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b'\0\0' * 800)
    assert publish(publication, 'sound.wav')['asset']['kind'] == 'audio'


def test_publication_is_a_command_not_a_separate_tool():
    from opendirector.agent.tools import tools, COMMANDS
    assert 'publish_artifact' not in {tool['function']['name'] for tool in tools()}
    schema = COMMANDS['artifact.publish'].model_json_schema()
    assert 'commandId' in schema['properties']
    payload = schema['$defs']['ArtifactPublish']['properties']
    assert set(payload) == {'path', 'name', 'expectedKind', 'sourceAssetId', 'sourceItemId', 'sources'}


def test_publication_replay_does_not_require_original_output_file(publication):
    business, run, work = publication
    (work / 'plan.md').write_text('plan')
    first = publish(publication, 'plan.md', identity='same-command')
    (work / 'plan.md').unlink()
    replay = publish(publication, 'plan.md', identity='same-command')
    assert first == replay
    with business.projects.local.transaction() as db:
        _, _, records = business.projects._load(db, run.project_id)
    record = next(record for record in records if str(record.command.commandId) == first['commandId'])
    assert record.command.type == 'artifact.publish'
    assert not list(business.projects.state_dir.glob('agent-publication-*.json'))


def test_http_cannot_supply_its_own_execution_context(publication):
    from fastapi.testclient import TestClient
    from opendirector_api.main import create_app
    business, run, _ = publication
    with TestClient(create_app(business.projects.local), headers={
        'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': run.session}) as client:
        response = client.post(f'/api/creation/projects/{run.project_id}/commands', json={
            'type': 'artifact.publish', 'projectId': str(run.project_id), 'commandId': str(uuid4()),
            'payload': {'path': '/etc/passwd', 'name': 'outside.txt'}})
        assert response.status_code == 403
        assert business.projects.snapshot(run.project_id).assets == ()


@pytest.mark.parametrize('kind', ['image', 'video', 'audio'])
def test_asset_id_preview_is_bounded_and_preserves_project(publication, kind):
    business, run, work = publication
    if kind == 'image':
        source = work / 'image.png'
        Image.new('RGB', (1000, 600), 'red').save(source)
    else:
        if not shutil.which('ffmpeg'):
            pytest.skip('requires FFmpeg')
        source = work / ('video.mp4' if kind == 'video' else 'audio.wav')
        command = ['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'lavfi', '-i',
            'color=red:s=160x120:r=5' if kind == 'video' else 'sine=frequency=440', '-t', '1']
        subprocess.run([*command, str(source)], check=True)
    published = publish(publication, source.name)
    asset_id = UUID(published['asset']['id'])
    before = business.projects.snapshot(run.project_id)
    gateway = ToolGateway(business, run)
    result = asyncio.run(gateway.call('preview', 'query', {'type': 'asset.preview', 'objectId': str(asset_id)}))
    assert not result.error, result
    preview = Path(result.value['preview']['path'])
    assert preview.is_relative_to(work / 'previews') and preview.stat().st_size > 0
    assert preview.stem == asset_id.hex  # Keep Windows execution paths bounded.
    if kind != 'audio':
        with Image.open(preview) as image:
            assert max(image.size) <= (480 if kind == 'image' else 960)
    else:
        import wave
        with wave.open(str(preview)) as audio:
            assert audio.getnframes() / audio.getframerate() <= 30
    assert business.projects.snapshot(run.project_id) == before
    missing = asyncio.run(gateway.call('missing', 'query', {'type': 'asset.preview', 'objectId': str(uuid4())}))
    assert missing.error


@pytest.mark.anyio
async def test_public_queries_share_http_and_agent_results(publication, tmp_path):
    business, run, work = publication
    source = work / 'query-source.png'
    Image.new('RGB', (24, 32), 'blue').save(source)
    asset = publish(publication, source.name)['asset']
    item_id = uuid4()
    business.projects.execute(parse_command({'type': 'canvas.show', 'projectId': run.project_id,
        'commandId': uuid4(), 'payload': {'item': {'id': item_id, 'projectId': run.project_id,
            'kind': 'image', 'binding': {'role': 'material', 'objectRef': asset_ref(business.assets.get(run.project_id, UUID(asset['id'])))}}}}), session=run.session)
    before = business.projects.snapshot(run.project_id)
    gateway = ToolGateway(business, run)
    path = f'/api/creation/projects/{run.project_id}'
    with TestClient(create_app(business.projects.local), headers={'X-OpenDirector-Request': '1'}) as client:
        for kind, extra in [('project.get', {}), ('object.get', {'objectId': str(item_id)}),
                            ('canvas.status', {'objectId': str(item_id), 'waitSeconds': 0}),
                            ('asset.search', {'text': 'query-source', 'limit': 1}),
                            ('asset.usage', {'objectId': asset['id']})]:
            args = {'type': kind, **extra}
            result = await gateway.call(kind, 'query', args)
            response = client.post(path + '/queries', json={**args, 'projectId': str(run.project_id), 'queryId': str(uuid4())})
            assert response.status_code == 200, response.text
            assert not result.error, result
            assert result.value == response.json()
        args = {'type': 'asset.preview', 'objectId': asset['id']}
        preview = await gateway.call('preview-shared', 'query', args)
        assert not preview.error
        assert Path(preview.value['preview']['path']).is_relative_to(work / 'previews')
        response = client.post(path + '/queries', json={**args, 'projectId': str(run.project_id), 'queryId': str(uuid4())})
        assert response.status_code == 200, response.text
        value = response.json()
        assert 'path' not in value['preview']
        media = client.get(value['preview']['url'])
        assert media.status_code == 200 and media.headers['content-type'] == 'image/webp'
        assert media.content == Path(preview.value['preview']['path']).read_bytes()
        assert value['metadata'] == preview.value['metadata']
    wrong = await gateway.call('wrong-fields', 'query', {'type': 'object.get', 'objectId': str(item_id), 'waitSeconds': 1})
    assert wrong.error and 'waitSeconds' in wrong.error
    missing = await gateway.call('missing-id', 'query', {'type': 'canvas.status'})
    assert missing.error and 'objectId' in missing.error
    destination = Path(preview.value['preview']['path'])
    destination.unlink()
    if os.name == 'nt':
        import _winapi
        outside = tmp_path / 'outside-previews'; outside.mkdir()
        protected_file = outside / destination.name
        protected_file.write_bytes(b'outside preview must not be overwritten')
        destination.parent.rmdir()
        _winapi.CreateJunction(str(outside), str(destination.parent))
    else:
        destination.symlink_to(source)
    original = source.read_bytes()
    protected = await gateway.call('preview-symlink', 'query', {'type': 'asset.preview', 'objectId': asset['id']})
    assert protected.error and source.read_bytes() == original
    if os.name == 'nt':
        assert protected_file.read_bytes() == b'outside preview must not be overwritten'
        destination.parent.rmdir()
    scoped = await gateway.call('wrong-scope', 'query', {'type': 'project.get', 'projectId': str(uuid4())})
    assert scoped.error
    assert business.projects.snapshot(run.project_id) == before
    await gateway.close()
