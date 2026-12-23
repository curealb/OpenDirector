"""Parent-controlled local API and web host for the desktop application."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
import uvicorn

from opendirector.infrastructure.server_discovery import remove_server_discovery, write_server_discovery
from opendirector.installation import initialize_folders, legacy_workspace
from opendirector_api.legacy_migration import DesktopMigration
from opendirector_api.main import create_app
from opendirector_api.server import logging_config

DEFAULT_PORT = 18000
PORT_SCAN_LIMIT = 20


class Initialize(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['initialize']
    version: Literal[1]
    port: int | None = Field(default=None, ge=0, le=65535)
    migrationToken: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')


class Control(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['inspect', 'shutdown']
    requestId: int = Field(ge=1)


class SessionRegistration(BaseModel):
    model_config = ConfigDict(extra='forbid')
    type: Literal['session']
    sessionId: UUID


class UpdateResult(BaseModel):
    type: Literal['update-result']
    requestId: int
    snapshot: dict


CONTROL = TypeAdapter(Annotated[Control | SessionRegistration | UpdateResult, Field(discriminator='type')])


def resolve_preferred_port(preferred_port: int | None = None) -> int:
    if preferred_port is not None:
        return preferred_port
    raw = os.environ.get('OPENDIRECTOR_DESKTOP_PORT')
    if raw is not None and raw.strip():
        try:
            parsed = int(raw.strip())
        except ValueError:
            logging.getLogger(__name__).warning('Ignoring invalid OPENDIRECTOR_DESKTOP_PORT=%r', raw)
        else:
            if 0 <= parsed <= 65535:
                return parsed
            logging.getLogger(__name__).warning('Ignoring out-of-range OPENDIRECTOR_DESKTOP_PORT=%r', raw)
    return DEFAULT_PORT


def bind_local_listener(preferred_port: int | None = None, *, max_attempts: int = PORT_SCAN_LIMIT) -> socket.socket:
    """Bind 127.0.0.1 starting at preferred_port, stepping upward on conflict, then falling back to an ephemeral port."""
    start = resolve_preferred_port(preferred_port)
    candidates: list[int] = []
    if start > 0:
        for offset in range(max(1, max_attempts)):
            candidate = start + offset
            if candidate > 65535:
                break
            candidates.append(candidate)
    candidates.append(0)

    last_error: OSError | None = None
    for port in candidates:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.bind(('127.0.0.1', port))
            listener.listen(128)
            return listener
        except OSError as error:
            listener.close()
            last_error = error
    assert last_error is not None
    raise last_error


def runtime_check() -> dict[str, str]:
    from opendirector.agent.native import executable, version_command
    from opendirector.installation import web_root
    if not (web_root() / 'index.html').is_file():
        raise RuntimeError('Web resources are missing.')
    commands = {'agent': executable('default'), 'ffmpeg': shutil.which('ffmpeg'), 'ffprobe': shutil.which('ffprobe')}
    resolved: dict[str, str] = {}
    for name, path in commands.items():
        if not path:
            raise RuntimeError(f'{name} is missing from the bundled runtime.')
        resolved[name] = path

    def check(name: str, path: str) -> str:
        args, env = version_command(path) if name == 'agent' else ([path, '-version'], None)
        result = subprocess.run(args, env=env,
                                capture_output=True, text=True, timeout=20, check=True)
        return result.stdout.splitlines()[0]

    versions = {'python': sys.version.split()[0]}
    with ThreadPoolExecutor(max_workers=len(resolved)) as pool:
        futures = {name: pool.submit(check, name, path) for name, path in resolved.items()}
        for name, future in futures.items():
            versions[name] = future.result()
    return versions


async def serve(preferred_port: int | None = None, migration_token: str | None = None) -> None:
    output = sys.stdout

    def emit(event: dict[str, object]) -> None:
        output.write(json.dumps(event) + '\n')
        output.flush()

    pending: dict[int, asyncio.Future] = {}
    next_id = 0

    async def desktop_updates(action, value):
        nonlocal next_id
        next_id += 1
        key = next_id
        future = pending[key] = asyncio.get_running_loop().create_future()
        try:
            emit(dict(type='updates', requestId=key, action=action, value=value))
            return await asyncio.wait_for(future, 12)
        finally:
            pending.pop(key, None)

    emit({'type': 'starting', 'version': 1})
    with redirect_stdout(sys.stderr):
        versions = await asyncio.to_thread(runtime_check)
        initialize_folders()
        app = create_app(desktop_updates=desktop_updates)
        store = app.state.project_store
    legacy = legacy_workspace() if store else None
    migration = DesktopMigration(store.repository, legacy, migration_token) if store else None
    if migration:
        app.include_router(migration.routes())
    listener = bind_local_listener(preferred_port)
    port = listener.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    os.environ['OPENDIRECTOR_API_URL'] = url
    discovery_path: Path | None = None
    sessions: set[str] = set()
    commands: asyncio.Queue[str] = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def read_controls() -> None:
        while line := sys.stdin.readline(65537):
            if len(line) > 65536:
                loop.call_soon_threadsafe(commands.put_nowait, 'invalid\n')
                return
            loop.call_soon_threadsafe(commands.put_nowait, line)
        loop.call_soon_threadsafe(commands.put_nowait, '')

    class DesktopServer(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            nonlocal discovery_path
            await super().startup(sockets)
            if not self.should_exit:
                if store:
                    discovery_path = write_server_discovery(store.repository / '.opendirector', url=url, port=port, workspace=store.repository)
                emit({'type': 'ready', 'version': 1, 'url': url, 'runtime': versions, 'workspace': str(store.repository) if store else None,
                      'migrationAvailable': legacy is not None})

    server = DesktopServer(uvicorn.Config(app, log_config=logging_config(), access_log=False,
                                         timeout_graceful_shutdown=15))

    async def control() -> None:
        while True:
            line = await commands.get()
            if not line:
                server.should_exit = True
                return
            message = CONTROL.validate_json(line)
            if message.type == 'update-result':
                future = pending.get(message.requestId)
                if future and not future.done():
                    future.set_result(message.snapshot)
                continue
            if message.type == 'session':
                sessions.add(str(message.sessionId))
                continue
            if message.type == 'shutdown':
                server.should_exit = True
                return
            emit({'type': 'inspection', 'requestId': message.requestId, **app.state.desktop_activity()})

    threading.Thread(target=read_controls, name='desktop-parent', daemon=True).start()
    reader = asyncio.create_task(control())
    try:
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        done, _ = await asyncio.wait([reader, serving], return_when=asyncio.FIRST_COMPLETED)
        if reader in done and not reader.cancelled() and reader.exception():
            server.should_exit = True
            await serving
            raise reader.exception()
        await serving
    finally:
        if migration:
            await migration.close()
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        listener.close()
        remove_server_discovery(discovery_path, pid=os.getpid())
        if store:
            for session_id in sessions:
                await asyncio.to_thread(app.state.project_store.release, session_id)
    emit({'type': 'shutdown-complete'})


def main() -> None:
    try:
        message = Initialize.model_validate_json(sys.stdin.readline(65537))
        asyncio.run(serve(message.port, message.migrationToken))
    except ValueError:
        print(json.dumps({'type': 'fatal', 'version': 1, 'message': 'Invalid desktop control message.'}), flush=True)
        raise SystemExit(1) from None
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        logging.getLogger(__name__).exception('Desktop Host failed')
        print(json.dumps({'type': 'fatal', 'version': 1, 'message': str(error)}), flush=True)
        raise SystemExit(1) from error


if __name__ == '__main__':
    main()
