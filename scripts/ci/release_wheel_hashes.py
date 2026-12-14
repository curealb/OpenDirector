import argparse
import hashlib
import json
import os
from pathlib import Path


def wheel_hashes(directory):
    hashes = {}
    for path in sorted(directory.glob("*.whl")):
        with path.open("rb") as wheel:
            hashes[path.name] = hashlib.file_digest(wheel, "sha256").hexdigest()
    return hashes


def verify_wheels(directory, verified_hashes, *, single=False):
    actual = wheel_hashes(directory)
    if single and len(actual) == 1:
        name, digest = next(iter(actual.items()))
        if verified_hashes.get(name) == digest:
            return
    if not single and actual and actual == verified_hashes:
        return
    raise ValueError("Wheel files do not match the verified TestPyPI hashes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--single", action="store_true")
    args = parser.parse_args()
    verify_wheels(args.directory, json.loads(os.environ["VERIFIED_WHEEL_HASHES"]), single=args.single)
