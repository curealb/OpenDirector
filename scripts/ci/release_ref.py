import json
import os
import re
import subprocess
import tomllib
from pathlib import Path


REPOSITORY = "ThinkFlowLab/OpenDirector"
WORKFLOW = ".github/workflows/desktop-release.yml"
STAGED_JOBS = {
    "installers / macos",
    "installers / windows",
    "wheels / release-ref",
    "wheels / testpypi",
}


def verify_source_run(run_id, tag, commit):
    if not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError("Expected a numeric source release run ID")

    endpoint = f"repos/{REPOSITORY}/actions/runs/{run_id}"
    run = json.loads(subprocess.check_output(["gh", "api", endpoint], text=True))
    expected = {
        "path": WORKFLOW,
        "event": "push",
        "status": "completed",
        "head_branch": tag,
        "head_sha": commit,
    }
    if any(run[field] != value for field, value in expected.items()):
        raise ValueError("Source run must be a completed release push for the exact tag and commit")

    attempt = run["run_attempt"]
    pages = json.loads(subprocess.check_output(
        ["gh", "api", "--paginate", "--slurp", f"{endpoint}/attempts/{attempt}/jobs"], text=True,
    ))
    passed = {job["name"] for page in pages for job in page["jobs"] if job["conclusion"] == "success"}
    missing = STAGED_JOBS - passed
    if missing:
        raise ValueError(f"Source run is missing successful jobs: {', '.join(sorted(missing))}")


def release_version(tag, source_run_id, env):
    tag_version = re.fullmatch(r"v((?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2})", tag)
    if env["GITHUB_REPOSITORY"] != REPOSITORY or not tag_version:
        raise ValueError("PyPI release requires a SemVer tag in the official repository")
    if source_run_id:
        if env["GITHUB_EVENT_NAME"] != "workflow_dispatch" or env["GITHUB_REF"] != "refs/heads/main":
            raise ValueError("Release recovery must be dispatched from main")
    elif env["GITHUB_REF"] != f"refs/tags/{tag}" or env["GITHUB_REF_PROTECTED"] != "true":
        raise ValueError("PyPI release requires a protected tag push in the official repository")

    commit = subprocess.check_output(["git", "rev-parse", f"refs/tags/{tag}^{{commit}}"], text=True).strip()
    subprocess.run(["git", "merge-base", "--is-ancestor", commit, "origin/main"], check=True)
    metadata = subprocess.check_output(["git", "show", f"{commit}:pyproject.toml"], text=True)
    version = tomllib.loads(metadata)["project"]["version"]
    if version != tag_version[1]:
        raise ValueError("Release tag and Python package version differ")
    if source_run_id:
        verify_source_run(source_run_id, tag, commit)
    return version


if __name__ == "__main__":
    version = release_version(os.environ["RELEASE_TAG"], os.environ["SOURCE_RUN_ID"], os.environ)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"version={version}\n")
