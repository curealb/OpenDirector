"""Command line entry point for the managed local H3 runtime."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from opendirector.local_h3.manager import LocalH3Manager


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='opendirector.local_h3')
    parser.add_argument('command', choices=['status', 'install', 'start', 'stop', 'generate', 'connection'])
    parser.add_argument('--root', type=Path, default=None)
    parser.add_argument('--accept-license', action='store_true')
    parser.add_argument('--reference', action='store_true', help='also download the r2v diffusion model')
    parser.add_argument('--capabilities', default='', help='comma separated: t2v,i2v,flf2v,r2v')
    parser.add_argument('--prompt', default='A cinematic shot of a red fox walking through fresh snow at sunrise.')
    parser.add_argument('--out', type=Path, default=None)
    parser.add_argument('--seconds', type=float, default=5.0)
    parser.add_argument('--width', type=int, default=864)
    parser.add_argument('--height', type=int, default=480)
    parser.add_argument('--seed', type=int, default=None)
    parser.add_argument('--steps', type=int, default=None)
    parser.add_argument('--no-turbo', action='store_true')
    parser.add_argument('--first-frame', type=Path, default=None)
    parser.add_argument('--timeout', type=float, default=3600.0)
    args = parser.parse_args(argv)

    manager = LocalH3Manager(args.root)
    if args.command == 'status':
        print(json.dumps(manager.status(), ensure_ascii=False, indent=2))
        return 0
    if args.command == 'install':
        capabilities = [item for item in args.capabilities.split(',') if item] or None
        status = manager.installer.install(accept_license=args.accept_license, capabilities=capabilities,
                                           reference=args.reference,
                                           progress=lambda event: print(json.dumps(event, ensure_ascii=False),
                                                                        flush=True))
        print(json.dumps(status.as_dict(), ensure_ascii=False, indent=2))
        return 0
    if args.command == 'start':
        running = manager.start()
        print(json.dumps({'pid': running.pid, 'port': running.port}, ensure_ascii=False))
        return 0
    if args.command == 'stop':
        print(json.dumps({'stopped': manager.stop()}))
        return 0
    if args.command == 'connection':
        print(json.dumps(manager.connection(), ensure_ascii=False))
        return 0

    first = None
    if args.first_frame:
        first = (args.first_frame.name, args.first_frame.read_bytes())
    print('generating...', flush=True)
    import asyncio
    value = asyncio.run(manager.generate(args.prompt, width=args.width, height=args.height,
                                         seconds=args.seconds, seed=args.seed, turbo=not args.no_turbo,
                                         steps=args.steps, first_frame=first, timeout=args.timeout))
    destination = args.out or (manager.root / 'outputs' / value['filename'])
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(value['data'])
    print(json.dumps({**value, 'data': None, 'path': str(destination)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
