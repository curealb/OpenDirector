import hashlib
import io
import json
import runpy
import subprocess
import sys
from pathlib import Path
from urllib.error import HTTPError

import pytest
import yaml

from scripts.ci import pypi_release, release_ref, release_wheel_hashes


pytestmark = [pytest.mark.cpu, pytest.mark.ready]
ROOT = Path(__file__).resolve().parents[3]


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
    pypi_release.publish(index, "0.1.8", directory, verified_hashes=checksums)
    pypi_release.publish(index, "0.1.8", directory, verified_hashes=checksums)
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
    pypi_release.publish("pypi", "0.1.8", directory, verified_hashes=checksums)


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
        pypi_release.publish("pypi", "0.1.8", directory, verified_hashes=checksums)


@pytest.mark.parametrize("missing_wheel", [False, True])
def test_staged_wheel_verification_never_uploads(wheels, monkeypatch, tmp_path, missing_wheel):
    directory, checksums = wheels
    published = {name: entry(name, digest) for name, digest in checksums.items()}
    if missing_wheel:
        published.pop(next(iter(published)))
    serve_index(monkeypatch, published)
    monkeypatch.setattr(
        pypi_release.subprocess, "run", lambda *args, **kwargs: pytest.fail("verification attempted to upload"),
    )
    script = ROOT / "scripts/ci/pypi_release.py"
    output = tmp_path / "github-output"
    monkeypatch.setattr(sys, "argv", [
        str(script), "testpypi", "0.1.8", str(directory), "--verify-only", "--github-output", str(output),
    ])
    if missing_wheel:
        with pytest.raises(SystemExit, match="2"):
            runpy.run_path(str(script), run_name="__main__")
        assert not output.exists()
    else:
        runpy.run_path(str(script), run_name="__main__")
        name, manifest = output.read_text().strip().split("=", 1)
        assert name == "wheel-hashes"
        assert json.loads(manifest) == checksums


def test_production_rejects_replaced_wheel_and_its_new_local_checksum(wheels, monkeypatch):
    directory, verified_hashes = wheels
    filename = next(iter(verified_hashes))
    replacement = b"replacement with a valid local checksum"
    (directory / filename).write_bytes(replacement)
    (directory / f"{filename}.sha256").write_text(f"{hashlib.sha256(replacement).hexdigest()} *{filename}\n")
    monkeypatch.setattr(
        pypi_release, "missing_wheels", lambda *args: pytest.fail("publication checked the index before the manifest"),
    )
    with pytest.raises(ValueError, match="verified TestPyPI hashes"):
        pypi_release.publish("pypi", "0.1.8", directory, verified_hashes=verified_hashes)


def test_production_requires_verified_hashes(wheels, monkeypatch):
    directory, _ = wheels
    monkeypatch.setattr(
        pypi_release, "missing_wheels", lambda *args: pytest.fail("publication checked the index before the manifest"),
    )
    with pytest.raises(ValueError, match="verified TestPyPI hashes"):
        pypi_release.publish("pypi", "0.1.8", directory)


@pytest.mark.parametrize("change", [None, "missing", "extra", "replaced"])
def test_attachment_requires_the_exact_verified_wheel_set(wheels, change):
    directory, verified_hashes = wheels
    filename = next(iter(verified_hashes))
    if change == "missing":
        (directory / filename).unlink()
    elif change == "extra":
        (directory / "extra.whl").write_bytes(b"extra")
    elif change == "replaced":
        (directory / filename).write_bytes(b"replaced")
    if change:
        with pytest.raises(ValueError, match="verified TestPyPI hashes"):
            release_wheel_hashes.verify_wheels(directory, verified_hashes)
    else:
        release_wheel_hashes.verify_wheels(directory, verified_hashes)


def test_install_smoke_accepts_one_verified_wheel(wheels):
    directory, verified_hashes = wheels
    filename = next(iter(verified_hashes))
    wheel = directory / filename
    with pytest.raises(ValueError, match="verified TestPyPI hashes"):
        release_wheel_hashes.verify_wheels(directory, verified_hashes, single=True)
    for other in verified_hashes.keys() - {filename}:
        (directory / other).unlink()
    release_wheel_hashes.verify_wheels(directory, verified_hashes, single=True)
    wheel.write_bytes(b"replaced")
    with pytest.raises(ValueError, match="verified TestPyPI hashes"):
        release_wheel_hashes.verify_wheels(directory, verified_hashes, single=True)


@pytest.fixture
def source_run(monkeypatch):
    run = {
        "path": ".github/workflows/desktop-release.yml",
        "event": "push",
        "status": "completed",
        "head_branch": "v0.1.8",
        "head_sha": "1" * 40,
        "run_attempt": 2,
    }
    endpoint = "repos/ThinkFlowLab/OpenDirector/actions/runs/42"
    jobs = [
        {"name": name, "conclusion": "success"}
        for name in ("installers / macos", "installers / windows", "wheels / release-ref", "wheels / testpypi")
    ]

    def github(command, *, text):
        if command == ["gh", "api", endpoint]:
            return json.dumps(run)
        assert command == ["gh", "api", "--paginate", "--slurp", f"{endpoint}/attempts/2/jobs"]
        return json.dumps([{"jobs": jobs[:2]}, {"jobs": jobs[2:]}])

    monkeypatch.setattr(release_ref.subprocess, "check_output", github)
    return run, jobs


def test_recovery_accepts_the_original_staged_tag_run(source_run):
    release_ref.verify_source_run("42", "v0.1.8", "1" * 40)


@pytest.mark.parametrize(("field", "value"), [
    ("path", ".github/workflows/ci.yml"),
    ("event", "workflow_dispatch"),
    ("status", "in_progress"),
    ("head_branch", "v0.1.9"),
    ("head_sha", "2" * 40),
])
def test_recovery_rejects_a_different_source_run(source_run, field, value):
    run, _ = source_run
    run[field] = value
    with pytest.raises(ValueError, match="exact tag and commit"):
        release_ref.verify_source_run("42", "v0.1.8", "1" * 40)


@pytest.mark.parametrize("job_index", range(4))
def test_recovery_requires_successful_staging_and_installers(source_run, job_index):
    _, jobs = source_run
    jobs[job_index]["conclusion"] = "failure"
    with pytest.raises(ValueError, match="missing successful jobs"):
        release_ref.verify_source_run("42", "v0.1.8", "1" * 40)


def test_release_recovery_requires_official_main():
    env = {
        "GITHUB_REPOSITORY": "ThinkFlowLab/OpenDirector",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/contributor-branch",
    }
    with pytest.raises(ValueError, match="dispatched from main"):
        release_ref.release_version("v0.1.8", "42", env)


@pytest.mark.parametrize(("runner_os", "runner_temp", "expected"), [
    ("Windows", r"D:\a\runner temp", "D:/a/runner temp/wheel-venv"),
    ("Linux", "/tmp/runner temp", "/tmp/runner temp/wheel-venv"),
])
def test_release_smoke_creates_venv_in_runner_temp(runner_os, runner_temp, expected):
    workflow = yaml.safe_load((ROOT / ".github/workflows/pypi-wheels.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["verify"]["steps"]
    step = next(step for step in steps if step.get("name") ==
                "Install the verified TestPyPI wheel and run the isolated smoke test")
    capture = "python() { printf '%s\\n' \"$@\"; exit; }\n"
    result = subprocess.run(
        ["bash", "-e", "-c", capture + step["run"]],
        env={"RUNNER_OS": runner_os, "RUNNER_TEMP": runner_temp},
        check=True, capture_output=True, text=True,
    )
    assert result.stdout.splitlines() == ["-m", "venv", expected]
