import json
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.ci import docker_release as release


TAG = "v0.2.0"
SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64


def test_template_and_permissions():
    config = yaml.safe_load(release.template(TAG))
    service = config["services"]["opendirector"]
    assert release.IMAGE + ":" + TAG in service["image"]
    assert "build" not in service and "pull_policy" not in service
    assert service["read_only"] and service["ports"][0].startswith("127.0.0.1:")
    workflows = Path(".github/workflows")
    smoke = yaml.safe_load((workflows / "docker-smoke.yml").read_text())
    assert smoke["permissions"] == {"contents": "read"}
    assert "docker-compose.yml" in smoke[True]["pull_request"]["paths"]
    publish = yaml.safe_load((workflows / "docker-release.yml").read_text())
    assert set(publish[True]) == {"release", "workflow_dispatch"}
    assert publish[True]["release"]["types"] == ["published"]
    assert publish["jobs"]["publish"]["permissions"]["packages"] == "write"
    assert "ThinkFlowLab/OpenDirector" in publish["jobs"]["publish"]["if"]
    with pytest.raises(ValueError):
        release.template("v0.2.0/other")


def test_registry_errors_are_not_missing_tags(monkeypatch):
    def fail(*args, **kwargs):
        return subprocess.CompletedProcess(args, 1, stderr=b"access denied")
    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(RuntimeError, match="access denied"):
        release.digest("example.invalid/app:v1")


@pytest.mark.parametrize("case", [
    "stable", "draft", "prerelease", "older", "interrupted", "mismatch", "smoke-failure", "wrong-source",
])
def test_publication(monkeypatch, tmp_path, case):
    calls = []
    current = {"id": 12, "tag_name": TAG, "draft": case == "draft", "prerelease": case == "prerelease", "body": ""}
    if case == "mismatch":
        current["body"] = "<!-- docker-digest: different -->"
    versions = [current, dict(current, tag_name="v0.10.0" if case == "older" else "v0.1.9")]
    asset = {"download_count": 0}
    registry = {}
    ref = release.IMAGE + ":" + TAG
    if case in {"interrupted", "mismatch", "wrong-source"}:
        registry[ref] = DIGEST

    def output(*args):
        if args[0] == "gh":
            if "--paginate" in args:
                return json.dumps([versions])
            asset["download_count"] += 1
            return json.dumps(dict(current, assets=[asset]))
        if args[0] == "git":
            return SHA
        if "--format" in args:
            return "tested"
        labels = {"org.opencontainers.image.revision": "different" if case == "wrong-source" else SHA}
        return json.dumps([{"Config": {"Labels": labels}, "Os": "linux", "Architecture": "amd64", "Id": "tested"}])

    def run(*args):
        calls.append(args)
        if args[:3] == ("gh", "release", "download"):
            (tmp_path / "docker-compose.yml").write_text(release.template(TAG))
        if args[0] == "env" and case == "smoke-failure":
            raise ValueError("smoke failed")
        if args[0] == "env":
            current["body"] = "Maintainer edit during smoke"
        if "PATCH" in args:
            assert args[5].endswith("/releases/12")
            current.update(json.loads(Path(args[-1]).read_text()))
        if args[:2] == ("docker", "push"):
            registry[ref] = DIGEST
        if args[0] == "skopeo":
            assert args[-2] == "docker://" + release.IMAGE + "@" + DIGEST
            registry[release.IMAGE + ":latest"] = DIGEST

    monkeypatch.setattr(release, "digest", registry.get)
    monkeypatch.setattr(release, "output", output)
    monkeypatch.setattr(release, "run", run)
    if case in {"draft", "mismatch", "smoke-failure", "wrong-source"}:
        with pytest.raises(ValueError):
            release.publish(TAG, tmp_path)
        assert not any(c[:2] in {("docker", "push"), ("skopeo", "copy")} for c in calls)
        return
    release.publish(TAG, tmp_path)
    assert (("docker", "push", ref) in calls) == (case != "interrupted")
    assert (release.IMAGE + ":latest" in registry) == (case in {"stable", "interrupted"})
    assert current["body"].startswith("Maintainer edit during smoke\n\n### Docker")
    assert DIGEST in current["body"]
    assert any(c[:2] == ("docker", "--config") for c in calls)


@pytest.mark.parametrize("case", ["before", "after", "replaced", "removed", "mismatch", "retry"])
def test_notes_conflict_and_recovery(tmp_path, monkeypatch, case):
    marker = f"<!-- docker-digest: {DIGEST} -->"
    initial = {"id": 12, "body": marker if case in {"retry", "removed"} else ""}
    latest = dict(initial, body="Edited notes")
    if case == "replaced":
        latest["id"] += 1
    if case in {"retry", "mismatch"}:
        latest["body"] += marker if case == "retry" else "<!-- docker-digest: other -->"
    changed = dict(latest, body="Another edit")
    reads = iter([latest, changed if case == "before" else latest, changed])
    writes = []
    monkeypatch.setattr(release, "read_release", lambda tag: next(reads))
    monkeypatch.setattr(release, "run", lambda *args: writes.append(args))
    if case == "retry":
        assert release.record_digest(TAG, initial, DIGEST, tmp_path) == latest
    else:
        with pytest.raises(ValueError):
            release.record_digest(TAG, initial, DIGEST, tmp_path)
    assert len(writes) == int(case == "after")


def test_workspace_identity_and_upgrade(tmp_path, monkeypatch):
    from opendirector_api.server import check_workspace, register_workspace

    workspace = tmp_path / "workspace"
    guard = tmp_path / "guard"
    workspace.mkdir()
    guard.mkdir()
    monkeypatch.setattr(Path, "is_mount", lambda path: path in {workspace, guard})
    with pytest.raises(ValueError, match="Missing catalog"):
        check_workspace(workspace, guard, True)
    check_workspace(workspace, guard, False)
    assert not any(workspace.iterdir()) and not any(guard.iterdir())
    check_workspace(workspace, guard, False)
    catalog = workspace / ".opendirector/catalog.sqlite3"
    catalog.parent.mkdir()
    catalog.touch()
    register_workspace(workspace, guard)
    check_workspace(workspace, guard, True)
    (workspace / ".opendirector-volume").unlink()
    with pytest.raises(ValueError, match="Workspace changed"):
        check_workspace(workspace, guard, False)
    assert not (workspace / ".opendirector-volume").exists()
