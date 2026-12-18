import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

from scripts.release import mirror_to_atomgit as mirror


pytestmark = [pytest.mark.cpu, pytest.mark.ready]
ROOT = Path(__file__).resolve().parents[3]
TAG = "v1.2.3"
TAG_SHA = "a" * 40


def no_sleep(_):
    pass


def make_release(tmp_path):
    assets = []
    for order, name in enumerate(("app.dmg", "app.dmg.sha256")):
        path = tmp_path / name
        path.write_bytes((name * (order + 1)).encode())
        assets.append(mirror.Asset(name, path.stat().st_size, mirror.sha256_file(path), path))
    return mirror.Release(TAG, "OpenDirector v1.2.3", "Release notes", False, tuple(assets))


class FakeClient:
    def __init__(self, release=None, *, tag_sha=TAG_SHA, tag_delay=0):
        self.release_data = release
        self.tag_sha = tag_sha
        self.tag_delay = tag_delay
        self.tag_checks = 0
        self.repository_checked = False
        self.created = []
        self.updated = []
        self.upload_requests = []
        self.mirror_status_data = {"update_status": "failed"}

    def ensure_repository(self):
        self.repository_checked = True

    def tag_commit(self, tag):
        self.tag_checks += 1
        if self.tag_checks <= self.tag_delay:
            return None
        return self.tag_sha

    def mirror_status(self):
        return self.mirror_status_data

    def release(self, tag):
        return self.release_data

    def create_release(self, payload):
        self.created.append(payload)
        self.release_data = {
            "tag_name": payload["tag_name"],
            "name": payload["name"],
            "body": payload["body"],
            "assets": [],
        }
        return self.release_data

    def update_release(self, tag, payload):
        self.updated.append(payload)
        self.release_data = {
            **self.release_data,
            "name": payload["name"],
            "body": payload["body"],
        }
        return self.release_data

    def upload_url(self, tag, filename):
        self.upload_requests.append(filename)
        return {
            "url": f"https://upload.invalid/{filename}",
            "headers": {"Content-Type": "application/octet-stream"},
        }


def fake_put(client):
    def put(url, headers, path):
        name = url.rsplit("/", 1)[-1]
        client.release_data["assets"].append(
            {"name": name, "size": path.stat().st_size, "digest": mirror.sha256_file(path)}
        )

    return put


def test_creates_release_and_uploads_packages_before_checksums(tmp_path):
    release = make_release(tmp_path)
    client = FakeClient(tag_delay=1)

    mirror.mirror_release(
        release,
        tag_sha=TAG_SHA,
        latest_tag=TAG,
        client=client,
        put=fake_put(client),
        sleep=no_sleep,
        tag_attempts=2,
        verify_attempts=1,
    )

    assert client.repository_checked is True
    assert client.tag_checks == 2
    assert client.created == [
        {
            "tag_name": TAG,
            "name": "OpenDirector v1.2.3",
            "body": "Release notes",
            "target_commitish": TAG_SHA,
            "release_status": "latest",
        }
    ]
    assert client.updated == []
    assert client.upload_requests == ["app.dmg", "app.dmg.sha256"]
    assert {asset["name"] for asset in client.release_data["assets"]} == {
        "app.dmg",
        "app.dmg.sha256",
    }


def test_updates_existing_release_skips_matching_assets_and_omits_old_latest_status(tmp_path):
    release = make_release(tmp_path)
    existing_asset = release.assets[0]
    client = FakeClient(
        {
            "tag_name": TAG,
            "name": "Old name",
            "body": "Old notes",
            "assets": [
                {
                    "name": existing_asset.name,
                    "size": existing_asset.size,
                    "digest": existing_asset.digest,
                }
            ],
        }
    )

    mirror.mirror_release(
        release,
        tag_sha=TAG_SHA,
        latest_tag="v9.9.9",
        client=client,
        put=fake_put(client),
        sleep=no_sleep,
        verify_attempts=1,
    )

    assert client.created == []
    assert client.updated == [{"name": "OpenDirector v1.2.3", "body": "Release notes"}]
    assert client.upload_requests == ["app.dmg.sha256"]
    assert {asset["name"] for asset in client.release_data["assets"]} == {
        "app.dmg",
        "app.dmg.sha256",
    }


def test_conflicting_existing_asset_fails_before_any_write(tmp_path):
    release = make_release(tmp_path)
    existing_asset = release.assets[0]
    client = FakeClient(
        {
            "tag_name": TAG,
            "name": "Old name",
            "body": "Old notes",
            "assets": [
                {
                    "name": existing_asset.name,
                    "size": existing_asset.size + 1,
                    "digest": existing_asset.digest,
                }
            ],
        }
    )

    with pytest.raises(mirror.MirrorError, match="different size or digest"):
        mirror.mirror_release(
            release,
            tag_sha=TAG_SHA,
            latest_tag=TAG,
            client=client,
            put=fake_put(client),
            sleep=no_sleep,
            verify_attempts=1,
        )

    assert client.created == []
    assert client.updated == []
    assert client.upload_requests == []


def test_upload_asset_retries_a_transient_failure(tmp_path):
    release = make_release(tmp_path)
    client = FakeClient({"tag_name": TAG, "name": "", "body": "", "assets": []})
    calls = []

    def put(url, headers, path):
        calls.append(url)
        if len(calls) == 1:
            raise mirror.MirrorError("temporary upload timeout")
        fake_put(client)(url, headers, path)

    mirror.upload_asset(
        client,
        release,
        release.assets[0],
        attempts=2,
        interval=0,
        put=put,
        sleep=no_sleep,
    )

    assert len(calls) == 2
    assert client.upload_requests == ["app.dmg", "app.dmg"]
    assert client.release_data["assets"][0]["name"] == "app.dmg"


def test_wait_for_tag_retries_and_rejects_a_mismatched_commit():
    client = FakeClient(tag_delay=1)
    assert (
        mirror.wait_for_tag(client, TAG, TAG_SHA, attempts=2, interval=0, sleep=no_sleep)
        == TAG_SHA
    )
    assert client.tag_checks == 2

    with pytest.raises(mirror.MirrorError, match="points to"):
        mirror.wait_for_tag(
            FakeClient(tag_sha="b" * 40),
            TAG,
            TAG_SHA,
            attempts=1,
            interval=0,
            sleep=no_sleep,
        )


def test_wait_for_tag_reports_mirror_status_on_timeout():
    client = FakeClient(tag_delay=10)
    with pytest.raises(mirror.MirrorError, match="update_status"):
        mirror.wait_for_tag(client, TAG, TAG_SHA, attempts=2, interval=0, sleep=no_sleep)
    assert client.tag_checks == 2


def test_load_release_verifies_files_and_uses_their_digests(tmp_path):
    contents = b"downloaded release asset"
    (tmp_path / "app.dmg").write_bytes(contents)
    metadata = tmp_path / "release.json"
    metadata.write_text(
        json.dumps(
            {
                "tag_name": TAG,
                "draft": False,
                "prerelease": False,
                "name": "OpenDirector v1.2.3",
                "body": "Release notes",
                "assets": [
                    {
                        "name": "app.dmg",
                        "size": len(contents),
                        "state": "uploaded",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    release = mirror.load_release(metadata, TAG, tmp_path)

    assert release.assets[0].digest == hashlib.sha256(contents).hexdigest()
    assert release.assets[0].path == tmp_path / "app.dmg"


def test_load_release_rejects_a_downloaded_asset_checksum_mismatch(tmp_path):
    contents = b"downloaded release asset"
    (tmp_path / "app.dmg").write_bytes(contents)
    metadata = tmp_path / "release.json"
    metadata.write_text(
        json.dumps(
            {
                "tag_name": TAG,
                "draft": False,
                "assets": [
                    {
                        "name": "app.dmg",
                        "size": len(contents),
                        "state": "uploaded",
                        "digest": "sha256:" + "0" * 64,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(mirror.MirrorError, match="checksum does not match"):
        mirror.load_release(metadata, TAG, tmp_path)


def test_dry_run_prints_the_payload_without_credentials(tmp_path, monkeypatch, capsys):
    metadata = tmp_path / "release.json"
    metadata.write_text(
        json.dumps(
            {
                "tag_name": TAG,
                "draft": False,
                "prerelease": False,
                "name": "OpenDirector v1.2.3",
                "body": "Release notes",
                "assets": [
                    {
                        "name": "app.dmg",
                        "size": 12,
                        "state": "uploaded",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("GITCODE_TOKEN", raising=False)

    result = mirror.main(
        [
            "--tag",
            TAG,
            "--tag-sha",
            TAG_SHA,
            "--release-file",
            str(metadata),
            "--latest-tag",
            TAG,
            "--dry-run",
        ]
    )

    assert result == 0
    output = capsys.readouterr().out
    assert "Dry run: no AtomGit release writes or uploads." in output
    assert '"release_status": "latest"' in output
    assert "app.dmg" in output


def test_put_file_streams_the_body_and_upload_headers(tmp_path):
    path = tmp_path / "asset.bin"
    body = b"x" * (1024 * 1024 + 5)
    path.write_bytes(body)
    received = {}

    class Handler(BaseHTTPRequestHandler):
        def do_PUT(self):
            length = int(self.headers["Content-Length"])
            received["path"] = self.path
            received["headers"] = {key.lower(): value for key, value in self.headers.items()}
            received["body"] = self.rfile.read(length)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        mirror.put_file(
            f"http://127.0.0.1:{server.server_port}/upload?id=7",
            {"Content-Type": "application/octet-stream", "X-Obs-Test": "yes"},
            path,
            timeout=10,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

    assert received["path"] == "/upload?id=7"
    assert received["body"] == body
    assert received["headers"]["x-obs-test"] == "yes"
    assert received["headers"]["content-length"] == str(len(body))


def test_mirror_workflow_uses_the_atomgit_token_and_release_trigger():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/mirror-release.yml").read_text(encoding="utf-8")
    )
    assert workflow["name"] == "Mirror release to AtomGit"
    events = workflow[True]
    assert events["release"] == {"types": ["published"]}
    inputs = events["workflow_dispatch"]["inputs"]
    assert inputs["tag"]["required"] is True
    assert inputs["dry_run"]["type"] == "boolean"
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["mirror"]
    assert "github.repository == 'ThinkFlowLab/OpenDirector'" in job["if"]
    assert "vars.GITCODE_RELEASE_ENABLED == 'true'" in job["if"]
    assert job["permissions"] == {"contents": "read", "actions": "write"}
    assert job["env"]["GITCODE_OWNER"] == "${{ vars.GITCODE_OWNER || 'Allen23333' }}"
    assert job["env"]["GITCODE_REPO"] == "${{ vars.GITCODE_REPO || 'OpenDirector' }}"
    assert job["env"]["TAG"] == "${{ github.event.inputs.tag || github.event.release.tag_name }}"
    assert job["env"]["DRY_RUN"] == "${{ github.event.inputs.dry_run == 'true' }}"
    checkout = job["steps"][0]
    assert checkout["with"]["fetch-depth"] == 0
    tag_step = next(step for step in job["steps"] if step.get("name") == "Ensure the AtomGit tag exists")
    assert tag_step["env"]["GITCODE_TOKEN"] == "${{ secrets.GITCODE_TOKEN }}"
    assert "git push" in tag_step["run"]
    mirror_step = next(
        step for step in job["steps"] if step.get("name") == "Mirror release assets to AtomGit"
    )
    assert mirror_step["env"]["GITCODE_TOKEN"] == "${{ secrets.GITCODE_TOKEN }}"
    assert "mirror_to_atomgit.py" in mirror_step["run"]


def test_website_workflow_defers_release_refresh_to_the_mirror_when_enabled():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/website.yml").read_text(encoding="utf-8")
    )
    refresh = workflow["jobs"]["refresh-downloads"]
    assert "vars.GITCODE_RELEASE_ENABLED != 'true'" in refresh["if"]
    build_env = workflow["jobs"]["build"]["env"]
    assert build_env["GITCODE_RELEASE_ENABLED"] == "${{ vars.GITCODE_RELEASE_ENABLED == 'true' }}"
    assert build_env["GITCODE_OWNER"] == "${{ vars.GITCODE_OWNER || 'Allen23333' }}"
    assert build_env["GITCODE_REPO"] == "${{ vars.GITCODE_REPO || 'OpenDirector' }}"
