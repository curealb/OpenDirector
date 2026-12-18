"""Publish and read the loopback API address for a specific local workspace."""

import os
from pathlib import Path
from urllib.parse import urlsplit

from filelock import FileLock, Timeout

from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.directories import directory
from opendirector.infrastructure.local_projects import child, read_json, write_json
from opendirector.infrastructure.process import pid_alive
from opendirector.installation import data_root


def _discovery_lock(state_dir: Path):
    return FileLock(child(directory(state_dir), 'server-discovery.lock'), timeout=5)


def write_server_discovery(state_dir: Path, *, url: str, port: int, workspace: Path, mode='desktop') -> Path:
    state_dir = directory(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    target = child(state_dir, 'server.json')
    with _discovery_lock(state_dir):
        write_json(target, dict(version=1, mode=mode, url=url, port=port, pid=os.getpid(), workspace=str(workspace)))
    return target


def remove_server_discovery(path: Path | None, *, pid: int) -> None:
    if path is None:
        return
    try:
        with _discovery_lock(path.parent):
            data = read_json(path)
            if isinstance(data, dict) and data.get('pid') == pid:
                path.unlink(missing_ok=True)
    except (OSError, ValueError, ProjectError, Timeout):
        return


def workspace_server_url() -> str | None:
    workspace = data_root()
    path = workspace / '.opendirector' / 'server.json'
    try:
        if path.is_symlink() or path.parent.resolve() != path.parent:
            return None
        data = read_json(path)
        if data.get('version') != 1 or data.get('mode') not in {'desktop', 'api'} or Path(data['workspace']) != workspace:
            return None
        url = urlsplit(data['url'])
        if (url.scheme == 'http' and url.hostname == '127.0.0.1' and url.port
                and url.path in {'', '/'} and not (url.username or url.password or url.query or url.fragment)
                and pid_alive(data['pid'])):
            return f'http://127.0.0.1:{url.port}'
    except (OSError, AttributeError, KeyError, TypeError, ValueError, ProjectError):
        pass
    return None
