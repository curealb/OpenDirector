import hashlib
import io
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest

from scripts.ci import pypi_release


pytestmark = [pytest.mark.cpu, pytest.mark.ready]


@pytest.fixture
def wheels(tmp_path):
    checksums = {}
    for platform in pypi_release.PLATFORMS:
        filename = f"opendirector-0.1.8-py3-none-{platform}.whl"
        content = platform.encode()
        digest = hashlib.sha256(content).hexdigest()
        (tmp_path / filename).write_bytes(content)
        (tmp_path / f"{filename}.sha256").write_text(f"{digest} *{filename}\n")
        checksums[filename] = digest
    return tmp_path, checksums


def serve_index(monkeypatch, published):
    def open_request(request, timeout):
        assert timeout == 15
        assert request.full_url.endswith("/pypi/opendirector/0.1.8/json")
        if published:
            return io.BytesIO(json.dumps({"urls": list(published.values())}).encode())
        raise HTTPError(request.full_url, 404, "Not Found", {}, None)

    monkeypatch.setattr(pypi_release.urllib.request, "urlopen", open_request)


def entry(name, digest, **fields):
    return {"filename": name, "digests": {"sha256": digest}, **fields}


@pytest.mark.parametrize("index, endpoint", [
    ("testpypi", "https://test.pypi.org/legacy/"),
    ("pypi", "https://upload.pypi.org/legacy/"),
])
def test_first_upload_then_skip_identical_retry(wheels, monkeypatch, index, endpoint):
    directory, checksums = wheels
    published = {}
    uploads = []
    serve_index(monkeypatch, published)

    def upload(args, check):
        assert check
        assert args[args.index("--repository-url") + 1] == endpoint
        filenames = [Path(path).name for path in args[args.index("--repository-url") + 2:]]
        uploads.append(filenames)
        published.update({name: entry(name, checksums[name]) for name in filenames})

    monkeypatch.setattr(pypi_release.subprocess, "run", upload)
    pypi_release.publish(index, "0.1.8", directory)
    pypi_release.publish(index, "0.1.8", directory)
    assert uploads == [sorted(checksums)]


def test_partial_upload_only_retries_missing_wheels(wheels, monkeypatch):
    directory, checksums = wheels
    existing, digest = next(iter(checksums.items()))
    published = {existing: entry(existing, digest)}
    serve_index(monkeypatch, published)

    def upload(args, check):
        names = {Path(path).name for path in args[args.index("--repository-url") + 2:]}
        assert names == checksums.keys() - {existing}
        published.update({name: entry(name, checksums[name]) for name in names})

    monkeypatch.setattr(pypi_release.subprocess, "run", upload)
    pypi_release.publish("pypi", "0.1.8", directory)


@pytest.mark.parametrize("problem", ["damaged", "missing", "conflict", "yanked"])
def test_stop_before_any_upload_on_conflict(wheels, monkeypatch, problem):
    directory, checksums = wheels
    filename, digest = next(iter(checksums.items()))
    published = {}
    if problem == "damaged":
        (directory / filename).write_bytes(b"damaged wheel")
    elif problem == "missing":
        (directory / filename).unlink()
    elif problem == "conflict":
        published[filename] = entry(filename, "f" * 64)
    else:
        published[filename] = entry(filename, digest, yanked=True)
    serve_index(monkeypatch, published)

    def unexpected_upload(*args, **kwargs):
        pytest.fail("upload must wait until the entire wheel set passes preflight")

    monkeypatch.setattr(pypi_release.subprocess, "run", unexpected_upload)
    with pytest.raises(ValueError):
        pypi_release.publish("pypi", "0.1.8", directory)
