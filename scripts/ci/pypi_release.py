import argparse
import hashlib
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


INDEXES = {
    "testpypi": ("https://test.pypi.org", "https://test.pypi.org/legacy/"),
    "pypi": ("https://pypi.org", "https://upload.pypi.org/legacy/"),
}
PLATFORMS = ("macosx_15_0_arm64", "manylinux_2_35_x86_64", "win_amd64")


def checked_wheels(directory, version):
    expected = {f"opendirector-{version}-py3-none-{platform}.whl" for platform in PLATFORMS}
    wheels = {path.name: path for path in directory.glob("*.whl")}
    if wheels.keys() != expected:
        raise ValueError(f"Expected the three release wheels. Found: {', '.join(sorted(wheels))}")
    checksums = {}
    for filename, path in sorted(wheels.items()):
        with path.open("rb") as wheel:
            digest = hashlib.file_digest(wheel, "sha256").hexdigest()
        if path.with_suffix(".whl.sha256").read_text().split() != [digest, f"*{filename}"]:
            raise ValueError(f"Wheel checksum mismatch: {filename}")
        checksums[filename] = digest
    return checksums


def missing_wheels(index, version, checksums):
    url = f"{index}/pypi/opendirector/{version}/json"
    request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            published = {entry["filename"]: entry for entry in json.load(response)["urls"]}
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return list(checksums)
        raise

    for filename, digest in checksums.items():
        entry = published.get(filename)
        if entry and (entry["digests"]["sha256"] != digest or entry.get("yanked")):
            raise ValueError(f"{filename} already exists on {index} with different bytes or was yanked")
    return [name for name in checksums if name not in published]


def publish(index_name, version, directory):
    checksums = checked_wheels(directory, version)
    index, upload_url = INDEXES[index_name]
    missing = missing_wheels(index, version, checksums)
    if missing:
        subprocess.run(
            [sys.executable, "-m", "twine", "upload", "--non-interactive",
             "--repository-url", upload_url, *(str(directory / name) for name in missing)],
            check=True,
        )
    for _ in range(12):
        if not missing_wheels(index, version, checksums):
            print(f"Verified all {len(checksums)} wheel hashes at {index}/project/opendirector/{version}/")
            return
        time.sleep(5)
    raise ValueError(f"Timed out verifying the release wheels on {index}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("index", choices=INDEXES)
    parser.add_argument("version")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    publish(args.index, args.version, args.directory)
