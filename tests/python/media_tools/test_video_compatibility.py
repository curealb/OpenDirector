import shutil
import subprocess
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.creation.creation_canvas import CreationCanvas
from opendirector.application.creation.creation_history import CreationHistory
from opendirector.domain.creation.commands import parse_command
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api.main import create_app


@pytest.fixture
def project_env(tmp_path):
    store = LocalProjects(tmp_path)
    projects = CreationProjects(store)
    project_id = uuid4()
    session = str(uuid4())
    receipt = projects.execute(parse_command({
        'commandId': uuid4(),
        'projectId': project_id,
        'type': 'project.create',
        'payload': {'name': 'MKV Compatibility Test'},
    }), session=session)
    assert receipt.status == 'applied'
    projects.heartbeat(session, project_id)
    return projects, project_id, session


def _import_video_node(projects, project_id, session, source_path):
    assets = CreationAssets(projects)
    handle = uuid4()
    writer = assets.uploads.begin(project_id, handle, session, source_path.name, expected_kind='video')
    try:
        writer.write(source_path.read_bytes())
        info = writer.finish()
    finally:
        writer.abort()
    receipt = assets.execute(parse_command({
        'commandId': uuid4(),
        'projectId': project_id,
        'type': 'asset.import',
        'payload': {'uploadHandle': handle, 'name': source_path.name, 'expectedKind': 'video'},
    }), session=session)
    assert receipt.status == 'applied'
    asset = next(item for item in assets.list(project_id) if item.fingerprint == info.fingerprint)

    item_id = uuid4()
    show = CreationCanvas(projects).execute(parse_command({
        'commandId': uuid4(),
        'projectId': project_id,
        'type': 'canvas.show',
        'payload': {
            'item': {
                'id': item_id,
                'projectId': project_id,
                'kind': 'video',
                'position': {'x': 120, 'y': 120},
                'binding': {
                    'role': 'material',
                    'objectRef': {
                        'assetId': asset.id,
                        'revision': asset.revision,
                        'fingerprint': asset.fingerprint,
                        'kind': 'video',
                    },
                },
            },
        },
    }), session=session)
    assert show.status == 'applied'
    return asset, item_id


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='requires local FFmpeg')
def test_mkv_import_probes_codecs_and_converts_to_new_node_version(project_env, tmp_path):
    projects, project_id, session = project_env
    source = tmp_path / 'sample.mkv'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x48:rate=24',
        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', '-shortest',
        '-c:v', 'libx264', '-c:a', 'ac3', str(source),
    ], check=True)
    original_bytes = source.read_bytes()

    original_asset, item_id = _import_video_node(projects, project_id, session, source)
    assert original_asset.metadata.mimeType == 'video/x-matroska'
    assert original_asset.metadata.videoCodec == 'h264'
    assert original_asset.metadata.audioCodecs == ('ac3',)

    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}
    with TestClient(create_app(projects.local)) as client:
        start = client.post(f'/api/creation/projects/{project_id}/items/{item_id}/video-compatibility', headers=headers)
        assert start.status_code == 200, start.text
        task = start.json()
        assert task['itemId'] == str(item_id)
        assert task['sourceAssetId'] == str(original_asset.id)

        deadline = time.monotonic() + 30
        while task['status'] in {'queued', 'running'}:
            assert time.monotonic() < deadline, f'conversion timed out: {task}'
            time.sleep(0.1)
            poll = client.get(f'/api/creation/projects/{project_id}/video-compatibility/{task["id"]}', headers=headers)
            assert poll.status_code == 200
            task = poll.json()

        assert task['status'] == 'succeeded', task
        assert task['adopted'] is True
        assert task['assetId'] is not None
        new_asset_id = task['assetId']
        assert new_asset_id != str(original_asset.id)

        # Original MKV bytes are preserved untouched.
        original_resp = client.get(f'/api/creation/projects/{project_id}/assets/{original_asset.id}/content', headers=headers)
        assert original_resp.status_code == 200
        assert original_resp.content == original_bytes

        # New compatible MP4 has h264 + audible stereo AAC.
        compat_resp = client.get(f'/api/creation/projects/{project_id}/assets/{new_asset_id}/content', headers=headers)
        assert compat_resp.status_code == 200
        compat_file = tmp_path / 'compat.mp4'
        compat_file.write_bytes(compat_resp.content)
        codecs = subprocess.check_output([
            'ffprobe', '-v', 'error', '-show_entries', 'stream=codec_name,channels', '-of', 'csv=p=0', str(compat_file),
        ], text=True).splitlines()
        assert codecs == ['h264', 'aac,2']
        pcm = subprocess.check_output([
            'ffmpeg', '-v', 'error', '-i', str(compat_file), '-map', '0:a:0', '-f', 's16le', '-',
        ])
        assert any(pcm)

        # Node now adopts the new MP4 and preserves original MKV in version history.
        versions = client.get(f'/api/creation/projects/{project_id}/items/{item_id}/versions', headers=headers)
        assert versions.status_code == 200
        version_items = versions.json()['versions']
        version_asset_ids = [entry['asset']['id'] for entry in version_items]
        assert new_asset_id in version_asset_ids
        assert str(original_asset.id) in version_asset_ids

    snapshot = projects.snapshot(project_id)
    new_asset = next(a for a in snapshot.assets if str(a.id) == new_asset_id)
    assert new_asset.metadata.mimeType == 'video/mp4'
    assert new_asset.metadata.videoCodec == 'h264'
    assert new_asset.metadata.audioCodecs == ('aac',)
    assert [ref.assetId for ref in new_asset.provenance.sources] == [original_asset.id]


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='requires local FFmpeg')
def test_locked_video_node_rejects_conversion_and_localizes_error(project_env, tmp_path):
    projects, project_id, session = project_env
    source = tmp_path / 'locked.mkv'
    subprocess.run([
        'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x48:rate=24',
        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', '-shortest',
        '-c:v', 'libx264', '-c:a', 'ac3', str(source),
    ], check=True)
    _, item_id = _import_video_node(projects, project_id, session, source)

    item = next(entry for entry in projects.snapshot(project_id).canvasItems if entry.id == item_id)
    lock_receipt = CreationCanvas(projects).execute(parse_command({
        'commandId': uuid4(),
        'projectId': project_id,
        'type': 'canvas.update',
        'expectedVersions': [{'objectType': 'canvas_item', 'id': item.id, 'revision': item.revision}],
        'payload': {'itemId': item_id, 'locked': True},
    }), session=session)
    assert lock_receipt.status == 'applied'

    headers = {
        'X-OpenDirector-Request': '1',
        'X-OpenDirector-Session': session,
        'Accept-Language': 'en-US',
    }
    with TestClient(create_app(projects.local)) as client:
        resp = client.post(f'/api/creation/projects/{project_id}/items/{item_id}/video-compatibility', headers=headers)
        assert resp.status_code == 409
        missing = client.get(f'/api/creation/projects/{project_id}/video-compatibility/{uuid4()}', headers=headers)
        assert missing.status_code == 404
        assert 'does not exist' in missing.json()['detail'].lower()
