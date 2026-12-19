import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

IMAGE = "ghcr.io/thinkflowlab/opendirector"
REPO = "ThinkFlowLab/OpenDirector"
VERSION = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def run(*args):
    subprocess.run(args, check=True)


def template(tag):
    if not VERSION.fullmatch(tag):
        raise ValueError("Expected an application release tag")
    source = Path("docker-compose.yml").read_text()
    if source.count(IMAGE + ":latest") != 1:
        raise ValueError("Unexpected Compose image")
    return source.replace(IMAGE + ":latest", IMAGE + ":" + tag)


def digest(ref):
    result = subprocess.run(["skopeo", "inspect", "--raw", "docker://" + ref], capture_output=True)
    if result.returncode == 0:
        return "sha256:" + hashlib.sha256(result.stdout).hexdigest()
    error = result.stderr.decode()
    if "manifest unknown" in error.lower() or "name unknown" in error.lower():
        return None
    raise RuntimeError(error)


def newest_stable(tag, releases):
    versions = [r["tag_name"] for r in releases if not r["draft"] and not r["prerelease"]
                and VERSION.fullmatch(r["tag_name"])]
    return tag == max(versions, key=lambda t: tuple(map(int, t[1:].split("."))), default=None)


def read_release(tag):
    release = json.loads(output("gh", "api", f"repos/{REPO}/releases/tags/{tag}"))
    if release["draft"] or release["tag_name"] != tag:
        raise ValueError("Expected a published release")
    return {key: release[key] for key in ("id", "prerelease", "body")}


def recorded_digest(release):
    markers = re.findall(r"<!-- docker-digest: (.*?) -->", release["body"] or "")
    if len(markers) > 1:
        raise ValueError("Multiple Docker digests in release notes")
    return markers[0] if markers else None


def record_digest(tag, initial, current, directory):
    latest = read_release(tag)
    if latest["id"] != initial["id"]:
        raise ValueError("Release replaced during publication")
    recorded = recorded_digest(latest)
    if recorded is not None:
        if recorded != current:
            raise ValueError("Published digest mismatch")
        return latest
    if recorded_digest(initial) is not None:
        raise ValueError("Docker digest removed during publication, review notes and retry")
    body = (latest["body"] or "") + (
        f"\n\n### Docker (linux/amd64)\n\n`{IMAGE}:{tag}` · `{current}`\n\n"
        "Download `docker-compose.yml` and run `docker compose up -d`.\n"
        f"<!-- docker-digest: {current} -->\n"
    )
    payload = directory / "notes.json"
    payload.write_text(json.dumps({"body": body}))
    if read_release(tag) != latest:
        raise ValueError("Release changed before update, review notes and retry")
    run("gh", "api", "--silent", "--method", "PATCH", f"repos/{REPO}/releases/{latest['id']}",
        "--input", str(payload))
    saved = read_release(tag)
    if saved["id"] != initial["id"] or saved["body"] != body:
        raise ValueError("Release changed after update, review notes and retry")
    return saved


def publish(tag, directory):
    expected = template(tag)
    release = read_release(tag)
    run("gh", "release", "download", tag, "-p", "docker-compose.yml", "-D", str(directory))
    if (directory / "docker-compose.yml").read_text() != expected:
        raise ValueError("Release template differs from the tagged source")
    revision = output("git", "rev-parse", "HEAD")
    ref = IMAGE + ":" + tag
    before = digest(ref)
    recorded = recorded_digest(release)
    if recorded is not None and recorded != before:
        raise ValueError("Published digest mismatch")
    local = "opendirector:release-test"
    if before:
        run("docker", "pull", IMAGE + "@" + before)
        run("docker", "tag", IMAGE + "@" + before, local)
    else:
        run("docker", "build", "--platform", "linux/amd64", "--label",
            "org.opencontainers.image.revision=" + revision, "--label",
            "org.opencontainers.image.source=https://github.com/" + REPO, "-t", local, ".")
    info = json.loads(output("docker", "image", "inspect", local))[0]
    if (info["Os"], info["Architecture"]) != ("linux", "amd64") or (
        info["Config"]["Labels"].get("org.opencontainers.image.revision") != revision
    ):
        raise ValueError("Image platform or revision mismatch")
    run("env", "-u", "GH_TOKEN", "OPENDIRECTOR_IMAGE=" + local, "bash", "scripts/ci/docker_smoke.sh")
    if digest(ref) != before:
        raise ValueError("Tag changed during verification")
    if not before:
        run("docker", "tag", local, ref)
        run("docker", "push", ref)
    current = digest(ref)
    if not current or (before and current != before):
        raise ValueError("Missing or changed image")
    pinned = IMAGE + "@" + current
    run("docker", "--config", str(directory / "anonymous"), "pull", pinned)
    if output("docker", "image", "inspect", "--format", "{{.Id}}", pinned) != info["Id"]:
        raise ValueError("Public image differs from tested image")
    release = record_digest(tag, release, current, directory)
    if release["prerelease"]:
        return
    pages = json.loads(output("gh", "api", "--paginate", "--slurp", f"repos/{REPO}/releases?per_page=100"))
    if newest_stable(tag, [r for page in pages for r in page]):
        run("skopeo", "copy", "--all", "--preserve-digests", "docker://" + pinned, "docker://" + IMAGE + ":latest")
        if digest(IMAGE + ":latest") != current:
            raise ValueError("Stable image digest mismatch")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "template":
        sys.stdout.write(template(sys.argv[2]))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            publish(sys.argv[1], Path(tmp))
