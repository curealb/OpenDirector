#!/usr/bin/env python3
"""Mirror a published GitHub Release to the project's AtomGit repository."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

DEFAULT_API_URL = "https://api.gitcode.com/api/v5"
TAG_WAIT_ATTEMPTS = 20
TAG_WAIT_INTERVAL = 30
UPLOAD_ATTEMPTS = 3
UPLOAD_RETRY_INTERVAL = 3
UPLOAD_TIMEOUT = 3600
VERIFY_ATTEMPTS = 6
VERIFY_INTERVAL = 5


class MirrorError(RuntimeError):
    pass


@dataclass(frozen=True)
class Asset:
    name: str
    size: int
    digest: str | None
    path: Path | None = None


@dataclass(frozen=True)
class Release:
    tag: str
    name: str
    body: str
    prerelease: bool
    assets: tuple[Asset, ...]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_digest(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    return text.removeprefix("sha256:")


def valid_asset_name(name: str) -> bool:
    return bool(name) and name not in {".", ".."} and "/" not in name and "\\" not in name and "\0" not in name


def load_release(path: Path, tag: str, assets_dir: Path | None = None) -> Release:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise MirrorError(f"Cannot read the GitHub release metadata: {path}") from error
    if not isinstance(data, dict) or data.get("tag_name") != tag:
        raise MirrorError(f"Release metadata is not for tag {tag}")
    if data.get("draft") is not False:
        raise MirrorError(f"Release {tag} is not published")
    name = data.get("name")
    body = data.get("body")
    release_name = name if isinstance(name, str) and name else tag
    release_body = body if isinstance(body, str) else ""
    assets = []
    seen = set()
    for entry in data.get("assets") or []:
        if not isinstance(entry, dict):
            raise MirrorError("GitHub release asset metadata is invalid")
        asset_name = entry.get("name")
        size = entry.get("size")
        if not isinstance(asset_name, str) or not valid_asset_name(asset_name):
            raise MirrorError(f"Invalid GitHub release asset name: {asset_name!r}")
        if asset_name in seen:
            raise MirrorError(f"Duplicate GitHub release asset: {asset_name}")
        if entry.get("state", "uploaded") != "uploaded":
            raise MirrorError(f"GitHub release asset {asset_name} is not uploaded")
        if not isinstance(size, int) or size < 0:
            raise MirrorError(f"Invalid size for GitHub release asset {asset_name}")
        digest = normalize_digest(entry.get("digest"))
        local_path = None
        if assets_dir is not None:
            local_path = assets_dir / asset_name
            if not local_path.is_file():
                raise MirrorError(f"Downloaded release asset is missing: {local_path}")
            if local_path.stat().st_size != size:
                raise MirrorError(f"Downloaded release asset has the wrong size: {local_path}")
            local_digest = sha256_file(local_path)
            if digest is not None and digest != local_digest:
                raise MirrorError(f"Downloaded release asset checksum does not match GitHub: {asset_name}")
            digest = local_digest
        seen.add(asset_name)
        assets.append(Asset(asset_name, size, digest, local_path))
    return Release(tag, release_name, release_body, data.get("prerelease") is True, tuple(assets))


def release_status(release: Release, latest_tag: str) -> str | None:
    if release.prerelease:
        return "pre"
    if latest_tag and latest_tag == release.tag:
        return "latest"
    return None


def upload_priority(asset: Asset) -> tuple[bool, int, str]:
    return (asset.name.endswith(".sha256"), -asset.size, asset.name)


class AtomGitClient:
    def __init__(self, api_url: str, owner: str, repo: str, token: str) -> None:
        self.api_url = api_url.rstrip("/")
        self.base_url = (
            f"{self.api_url}/repos/{urllib.parse.quote(owner, safe='')}/{urllib.parse.quote(repo, safe='')}"
        )
        self.token = token

    def _request(self, method: str, url: str, payload: dict | None = None, timeout: int = 60) -> tuple[int, bytes]:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {"Accept": "application/json", "User-Agent": "OpenDirector-AtomGit-mirror"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if payload is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()
        except OSError as error:
            raise MirrorError(f"AtomGit request failed: {method} {url}: {error}") from error

    def _call(self, method: str, url: str, payload: dict | None = None) -> tuple[int, object]:
        status, content = self._request(method, url, payload)
        if not content:
            return status, None
        try:
            return status, json.loads(content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            excerpt = content[:300].decode("utf-8", "replace")
            return status, excerpt

    @staticmethod
    def _failure(method: str, url: str, status: int, data: object) -> MirrorError:
        if isinstance(data, dict):
            detail = {key: data[key] for key in ("error_code", "error_code_name", "error_message", "message") if key in data}
        else:
            detail = data
        return MirrorError(f"AtomGit API {method} failed (HTTP {status}) for {url}: {detail}")

    def ensure_repository(self) -> None:
        status, data = self._call("GET", self.base_url)
        if status in (401, 403):
            raise MirrorError("AtomGit rejected the token or it lacks access to the target repository")
        if status == 404:
            raise MirrorError(
                f"AtomGit repository was not found at {self.base_url}. Create or import the repository first."
            )
        if status != 200:
            raise self._failure("GET", self.base_url, status, data)

    def tag_commit(self, tag: str) -> str | None:
        ref = urllib.parse.quote(f"refs/tags/{tag}", safe="")
        url = f"{self.base_url}/commits/{ref}"
        status, data = self._call("GET", url)
        if status == 404:
            return None
        if status != 200:
            raise self._failure("GET", url, status, data)
        sha = data.get("sha") if isinstance(data, dict) else None
        if not isinstance(sha, str) or not sha:
            raise MirrorError(f"AtomGit tag lookup returned no commit SHA for {tag}")
        return sha

    def mirror_status(self) -> object | None:
        url = f"{self.base_url}/repo_remote_mirror"
        try:
            status, data = self._call("GET", url)
        except MirrorError:
            return None
        return data if status == 200 else None

    def release(self, tag: str) -> dict | None:
        url = f"{self.base_url}/releases/tags/{urllib.parse.quote(tag, safe='')}"
        status, data = self._call("GET", url)
        if status == 404:
            return None
        if status != 200:
            raise self._failure("GET", url, status, data)
        if not isinstance(data, dict):
            raise MirrorError(f"AtomGit release lookup returned invalid data for {tag}")
        return data

    def create_release(self, payload: dict) -> dict:
        url = f"{self.base_url}/releases"
        status, data = self._call("POST", url, payload)
        if status not in (200, 201) or not isinstance(data, dict):
            raise self._failure("POST", url, status, data)
        return data

    def update_release(self, tag: str, payload: dict) -> dict:
        url = f"{self.base_url}/releases/{urllib.parse.quote(tag, safe='')}"
        status, data = self._call("PATCH", url, payload)
        if status != 200 or not isinstance(data, dict):
            raise self._failure("PATCH", url, status, data)
        return data

    def upload_url(self, tag: str, filename: str) -> dict:
        query = urllib.parse.urlencode({"file_name": filename})
        url = f"{self.base_url}/releases/{urllib.parse.quote(tag, safe='')}/upload_url?{query}"
        status, data = self._call("GET", url)
        if status != 200 or not isinstance(data, dict):
            raise self._failure("GET", url, status, data)
        upload_url = data.get("url")
        headers = data.get("headers") or {}
        if not isinstance(upload_url, str) or not upload_url or not isinstance(headers, dict):
            raise MirrorError(f"AtomGit returned an invalid upload target for {filename}")
        return {"url": upload_url, "headers": {str(key): str(value) for key, value in headers.items()}}


def wait_for_tag(
    client: AtomGitClient,
    tag: str,
    expected_sha: str,
    *,
    attempts: int = TAG_WAIT_ATTEMPTS,
    interval: int = TAG_WAIT_INTERVAL,
    sleep=time.sleep,
) -> str:
    for attempt in range(1, attempts + 1):
        sha = client.tag_commit(tag)
        if sha is not None:
            if sha.lower() != expected_sha.lower():
                raise MirrorError(f"AtomGit tag {tag} points to {sha}, expected {expected_sha}")
            print(f"Verified AtomGit tag {tag} at {sha}", flush=True)
            return sha
        if attempt < attempts:
            print(f"Waiting for AtomGit to mirror tag {tag} ({attempt}/{attempts})", flush=True)
            sleep(interval)
    status = client.mirror_status()
    detail = json.dumps(status, ensure_ascii=False) if status is not None else "no mirror status available"
    raise MirrorError(
        f"AtomGit has not mirrored tag {tag} at {expected_sha}. "
        "The release workflow pushes the GitHub tag to AtomGit first; check the repository, "
        f"token permissions and tag push step, then rerun. Mirror status: {detail}"
    )


def index_assets(assets: list) -> dict[str, dict]:
    indexed = {}
    for entry in assets or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            continue
        if name in indexed:
            raise MirrorError(f"AtomGit release lists duplicate attachment: {name}")
        indexed[name] = entry
    return indexed


def asset_matches(expected: Asset, existing: dict) -> bool:
    if existing.get("size") != expected.size:
        return False
    existing_digest = normalize_digest(existing.get("digest"))
    if expected.digest and existing_digest:
        return existing_digest == expected.digest
    return True


def put_file(url: str, headers: dict[str, str], path: Path, *, timeout: int = UPLOAD_TIMEOUT) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise MirrorError(f"AtomGit returned an invalid attachment upload URL: {url}")
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"
    connection_class = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    connection = connection_class(parsed.hostname, parsed.port, timeout=timeout)
    try:
        connection.putrequest("PUT", target)
        for name, value in headers.items():
            if name.lower() in {"content-length", "host", "connection", "transfer-encoding", "expect"}:
                continue
            connection.putheader(name, value)
        connection.putheader("Content-Length", str(path.stat().st_size))
        connection.endheaders()
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                connection.send(chunk)
        response = connection.getresponse()
        detail = response.read(1024).decode("utf-8", "replace")
        if not 200 <= response.status < 300:
            raise MirrorError(f"AtomGit attachment upload failed (HTTP {response.status}): {detail}")
    except (OSError, http.client.HTTPException) as error:
        raise MirrorError(f"AtomGit attachment upload failed for {path.name}: {error}") from error
    finally:
        connection.close()


def upload_asset(
    client: AtomGitClient,
    release: Release,
    asset: Asset,
    *,
    attempts: int = UPLOAD_ATTEMPTS,
    interval: int = UPLOAD_RETRY_INTERVAL,
    put=put_file,
    sleep=time.sleep,
) -> None:
    if asset.path is None:
        raise MirrorError(f"No downloaded file is available for {asset.name}")
    for attempt in range(1, attempts + 1):
        print(f"Uploading {asset.name} (attempt {attempt}/{attempts})", flush=True)
        try:
            upload = client.upload_url(release.tag, asset.name)
            put(upload["url"], upload.get("headers") or {}, asset.path)
            print(f"Uploaded {asset.name}", flush=True)
            return
        except MirrorError as error:
            print(f"Upload failed for {asset.name}: {error}", flush=True)
            try:
                current = client.release(release.tag)
                existing = index_assets((current or {}).get("assets", []))
                if asset.name in existing and asset_matches(asset, existing[asset.name]):
                    print(f"AtomGit already lists {asset.name} with the expected size and digest", flush=True)
                    return
            except MirrorError as inspect_error:
                print(f"Could not check AtomGit after the failed upload: {inspect_error}", flush=True)
            if attempt < attempts:
                sleep(interval)
    raise MirrorError(f"Failed to upload {asset.name} after {attempts} attempts")


def verify_assets(
    client: AtomGitClient,
    release: Release,
    *,
    attempts: int = VERIFY_ATTEMPTS,
    interval: int = VERIFY_INTERVAL,
    sleep=time.sleep,
) -> None:
    problems = []
    for attempt in range(1, attempts + 1):
        current = client.release(release.tag)
        existing = index_assets((current or {}).get("assets", []))
        problems = []
        for expected in release.assets:
            found = existing.get(expected.name)
            if found is None:
                problems.append(f"missing {expected.name}")
            elif not asset_matches(expected, found):
                problems.append(f"mismatched {expected.name}")
        if not problems:
            print(f"Verified {len(release.assets)} AtomGit attachments for {release.tag}", flush=True)
            return
        if attempt < attempts:
            sleep(interval)
    raise MirrorError(f"AtomGit release {release.tag} failed attachment verification: " + "; ".join(problems))


def mirror_release(
    release: Release,
    *,
    tag_sha: str,
    latest_tag: str,
    client: AtomGitClient,
    put=put_file,
    sleep=time.sleep,
    tag_attempts: int = TAG_WAIT_ATTEMPTS,
    tag_interval: int = TAG_WAIT_INTERVAL,
    upload_attempts: int = UPLOAD_ATTEMPTS,
    verify_attempts: int = VERIFY_ATTEMPTS,
    verify_interval: int = VERIFY_INTERVAL,
) -> None:
    client.ensure_repository()
    wait_for_tag(
        client, release.tag, tag_sha, attempts=tag_attempts, interval=tag_interval, sleep=sleep
    )
    existing_release = client.release(release.tag)
    existing_assets = index_assets((existing_release or {}).get("assets", []))
    uploads = []
    for expected in sorted(release.assets, key=upload_priority):
        found = existing_assets.get(expected.name)
        if found is not None:
            if not asset_matches(expected, found):
                raise MirrorError(
                    f"AtomGit release {release.tag} already has {expected.name} with a different size or digest"
                )
            print(f"Skipping {expected.name}: already present on AtomGit", flush=True)
            continue
        uploads.append(expected)

    status = release_status(release, latest_tag)
    if existing_release is None:
        payload = {
            "tag_name": release.tag,
            "name": release.name,
            "body": release.body,
            "target_commitish": tag_sha,
        }
        if status is not None:
            payload["release_status"] = status
        client.create_release(payload)
        print(f"Created AtomGit release {release.tag}", flush=True)
    else:
        payload = {"name": release.name, "body": release.body}
        if status is not None:
            payload["release_status"] = status
        client.update_release(release.tag, payload)
        print(f"Updated AtomGit release {release.tag}", flush=True)

    for asset in uploads:
        upload_asset(
            client, release, asset, attempts=upload_attempts, put=put, sleep=sleep
        )
    verify_assets(
        client, release, attempts=verify_attempts, interval=verify_interval, sleep=sleep
    )
    print(f"Mirrored {len(release.assets)} attachments for {release.tag}", flush=True)


def print_plan(release: Release, *, tag_sha: str, latest_tag: str) -> None:
    status = release_status(release, latest_tag)
    payload = {
        "tag_name": release.tag,
        "name": release.name,
        "body": release.body,
        "target_commitish": tag_sha,
    }
    if status is not None:
        payload["release_status"] = status
    print("Dry run: no AtomGit release writes or uploads.")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    for asset in sorted(release.assets, key=upload_priority):
        print(f"{asset.name}\t{asset.size}\t{asset.digest or ''}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--tag-sha", required=True)
    parser.add_argument("--release-file", required=True, type=Path)
    parser.add_argument("--assets-dir", type=Path)
    parser.add_argument("--latest-tag", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?", args.tag):
            raise MirrorError(f"Unsupported release tag: {args.tag}")
        if not re.fullmatch(r"[0-9a-f]{40}", args.tag_sha):
            raise MirrorError(f"Invalid GitHub tag commit SHA: {args.tag_sha}")
        if not args.dry_run and args.assets_dir is None:
            raise MirrorError("--assets-dir is required unless --dry-run is used")
        release = load_release(
            args.release_file, args.tag, None if args.dry_run else args.assets_dir
        )
        if args.dry_run:
            print_plan(release, tag_sha=args.tag_sha, latest_tag=args.latest_tag)
            return 0
        owner = os.environ.get("GITCODE_OWNER", "").strip()
        repo = os.environ.get("GITCODE_REPO", "").strip()
        token = os.environ.get("GITCODE_TOKEN", "").strip()
        if not owner or not repo:
            raise MirrorError("GITCODE_OWNER and GITCODE_REPO are required")
        if not token:
            raise MirrorError("GITCODE_TOKEN is required")
        api_url = os.environ.get("GITCODE_API_URL", "").strip() or DEFAULT_API_URL
        client = AtomGitClient(api_url, owner, repo, token)
        mirror_release(
            release, tag_sha=args.tag_sha, latest_tag=args.latest_tag, client=client
        )
        return 0
    except MirrorError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
