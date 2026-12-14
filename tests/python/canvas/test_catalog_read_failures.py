import os
from pathlib import Path
import re
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from opendirector.infrastructure import creation_catalog
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api.main import create_app
from project_paths import project_dir


pytestmark = pytest.mark.cpu


@pytest.fixture
def catalog_client(tmp_path):
    pid = str(uuid4())
    prefix = f'/api/creation/projects/{pid}'
    with TestClient(create_app(LocalProjects(tmp_path)), headers={
        'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': str(uuid4()),
    }) as client:
        response = client.post(prefix + '/commands', json=dict(commandId=str(uuid4()),
            projectId=pid, type='project.create', payload={'name': 'Readable project'}))
        assert response.status_code == 200 and response.json()['status'] == 'applied'
        assert client.post(prefix + '/open').status_code == 200
        manifest = project_dir(tmp_path, pid) / 'project.json'
        yield client, prefix, manifest


def deny_reads(monkeypatch, manifest, failures):
    before = manifest.read_bytes()
    metadata = manifest.stat()
    os.utime(manifest, ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 1000000))
    original = creation_catalog.read_json
    reads = []

    def read(path):
        if Path(path) == manifest:
            reads.append(path)
            if failures is None or len(reads) <= failures:
                raise PermissionError(13, 'Permission denied', str(path))
        return original(path)

    monkeypatch.setattr(creation_catalog, 'read_json', read)
    return before, reads


@pytest.mark.parametrize('locale', ['zh-CN', 'en-US'])
@pytest.mark.parametrize('suffix', ['', '/assistant'])
@pytest.mark.parametrize('failures', [1, 2, None])
def test_manifest_permission_failure_is_not_reported_as_a_missing_project(
        catalog_client, monkeypatch, locale, suffix, failures):
    client, prefix, manifest = catalog_client
    before, reads = deny_reads(monkeypatch, manifest, failures)
    response = client.get(prefix + suffix, headers={'Accept-Language': locale})
    assert response.status_code == (503 if failures is None else 200), response.text
    if failures is None:
        assert len(reads) == 3
        chinese = re.search(r'[\u4e00-\u9fff]', response.json()['detail'])
        assert bool(chinese) == (locale == 'zh-CN')
    else:
        assert len(reads) == failures + 1
    assert manifest.read_bytes() == before
    assert manifest.parent.is_dir()


@pytest.mark.parametrize('suffix', ['', '/assistant'])
def test_a_genuinely_missing_project_still_returns_404(catalog_client, suffix):
    client, _, _ = catalog_client
    response = client.get(f'/api/creation/projects/{uuid4()}' + suffix)
    assert response.status_code == 404


@pytest.mark.parametrize('reuse_id', [False, True])
def test_incomplete_catalog_cannot_create_a_duplicate_project(catalog_client, monkeypatch, reuse_id):
    client, prefix, manifest = catalog_client
    before, _ = deny_reads(monkeypatch, manifest, None)
    pid = prefix.rsplit('/', 1)[1] if reuse_id else str(uuid4())
    response = client.post(f'/api/creation/projects/{pid}/commands', json=dict(
        commandId=str(uuid4()), projectId=pid, type='project.create', payload={'name': 'Another project'}))
    assert response.status_code == 503, response.text
    assert manifest.read_bytes() == before
    assert not (manifest.parent.parent / 'Another project').exists()


def test_an_unreadable_manifest_does_not_hide_another_valid_project(catalog_client, monkeypatch):
    client, _, manifest = catalog_client
    pid = str(uuid4())
    prefix = f'/api/creation/projects/{pid}'
    response = client.post(prefix + '/commands', json=dict(commandId=str(uuid4()),
        projectId=pid, type='project.create', payload={'name': 'Other readable project'}))
    assert response.status_code == 200 and response.json()['status'] == 'applied'
    before, _ = deny_reads(monkeypatch, manifest, None)
    assert client.get(prefix).status_code == 200
    assert client.get(prefix + '/assistant').status_code == 200
    assert manifest.read_bytes() == before


@pytest.mark.parametrize('failures', [1, 2, None])
def test_manifest_metadata_permission_failure_has_bounded_recovery(catalog_client, monkeypatch, failures):
    client, prefix, manifest = catalog_client
    before = manifest.read_bytes()
    original = Path.stat
    attempts = []

    def metadata(path, *args, **kwargs):
        if path == manifest:
            attempts.append(path)
            if failures is None or len(attempts) <= failures:
                raise PermissionError(13, 'Permission denied', str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'stat', metadata)
    response = client.get(prefix + '/assistant')
    assert response.status_code == (503 if failures is None else 200), response.text
    if failures is None:
        assert len(attempts) == 3
    else:
        assert len(attempts) >= failures + 1
    assert manifest.read_bytes() == before


def test_other_manifest_io_errors_remain_storage_errors(catalog_client, monkeypatch):
    client, prefix, manifest = catalog_client
    before = manifest.read_bytes()
    original = creation_catalog.read_json
    metadata = manifest.stat()
    os.utime(manifest, ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 1000000))
    attempts = []

    def read(path):
        if Path(path) == manifest:
            attempts.append(path)
            raise OSError(5, 'Input/output error', str(path))
        return original(path)

    monkeypatch.setattr(creation_catalog, 'read_json', read)
    response = client.get(prefix + '/assistant')
    assert response.status_code == 503, response.text
    assert len(attempts) == 1
    assert manifest.read_bytes() == before
