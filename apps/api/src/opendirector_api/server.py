"""Local API process entrypoint and shared console logging configuration."""
import argparse
import os
import sys
import tempfile
import threading

import uvicorn

from opendirector.infrastructure.server_discovery import remove_server_discovery, write_server_discovery
from opendirector.installation import data_root


def logging_config(level: str = 'info') -> dict[str, object]:
    return {
        'version': 1,
        'disable_existing_loggers': False,
        'formatters': {'console': {
            'format': '%(asctime)s %(levelname)-7s %(name)s %(message)s',
            'datefmt': '%Y-%m-%d %H:%M:%S',
        }},
        'handlers': {'console': {
            'class': 'logging.StreamHandler', 'formatter': 'console', 'stream': 'ext://sys.stderr',
        }},
        'root': {'handlers': ['console'], 'level': 'INFO'},
        'loggers': {
            'opendirector': {'handlers': [], 'level': level.upper(), 'propagate': True},
            'uvicorn': {'handlers': [], 'level': level.upper(), 'propagate': True},
            'uvicorn.error': {'handlers': [], 'level': level.upper(), 'propagate': True},
            'uvicorn.access': {'handlers': [], 'level': level.upper(), 'propagate': True},
            'httpx': {'handlers': [], 'level': 'WARNING', 'propagate': True},
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description='Run the OpenDirector API')
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--log-level', choices=('debug', 'info', 'warning', 'error', 'critical'), default='info')
    parser.add_argument('--parent-control', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--container', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    workspace = data_root()
    if args.container:
        if not workspace.is_mount():
            parser.error('Missing workspace volume / 缺少工程数据卷')
        try:
            with tempfile.TemporaryFile(dir=workspace) as probe:
                probe.write(b'1')
                probe.flush()
                os.fsync(probe.fileno())
        except OSError as error:
            parser.error(f'Cannot write workspace / 无法写入工程数据卷 {workspace}: {error}')
    discovery = None

    class LocalServer(uvicorn.Server):
        async def startup(self, sockets=None):
            nonlocal discovery
            await super().startup(sockets)
            if self.started:
                port = self.servers[0].sockets[0].getsockname()[1]
                discovery = write_server_discovery(
                    workspace / '.opendirector', url=f'http://127.0.0.1:{port}', port=port, workspace=workspace, mode='api')

        async def shutdown(self, sockets=None):
            try:
                await super().shutdown(sockets)
            finally:
                remove_server_discovery(discovery, pid=os.getpid())

    from opendirector_api.main import create_app

    config = uvicorn.Config(create_app, factory=True, host='0.0.0.0' if args.container else '127.0.0.1',
                            port=args.port,
                            log_config=logging_config(args.log_level), timeout_graceful_shutdown=10)
    server = LocalServer(config)
    if args.parent_control:
        def watch_parent():
            try:
                while os.read(sys.stdin.fileno(), 1):
                    pass
            finally:
                server.should_exit = True
        threading.Thread(target=watch_parent, name='opendirector-parent-watch', daemon=True).start()
    try:
        server.run()
    finally:
        remove_server_discovery(discovery, pid=os.getpid())


if __name__ == '__main__':
    main()
