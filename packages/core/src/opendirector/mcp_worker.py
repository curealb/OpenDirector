"""Consume one JSON argument line and leave the remaining stdin for the CLI."""
import json
import sys

from opendirector.cli import main


if __name__ == "__main__":
    sys.argv[1:] = json.loads(sys.stdin.buffer.readline())
    main()
