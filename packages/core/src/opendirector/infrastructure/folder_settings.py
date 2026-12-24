import json
import os
import shutil
from pathlib import Path
import sys

from filelock import FileLock

from opendirector.domain.projects import ProjectError
from opendirector.domain.settings import FolderBrowse, FolderSelection
from opendirector.workspace_directories import WorkspaceDirectories
from opendirector.infrastructure.local_projects import write_json
from opendirector.installation import FolderSnapshot, Location, checked_folder, preference_bytes, preference_token


def drive_roots() -> list[str]:
    if sys.platform == 'win32':
        if hasattr(os, 'listdrives'):
            return os.listdrives()
        import ctypes
        import string
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        return [letter + ':\\' for i, letter in enumerate(string.ascii_uppercase) if mask & (1 << i)]
    return ['/', '/Volumes'] if sys.platform == 'darwin' else ['/']


def folder_navigation(folder: Path, home: Path) -> dict:
    places = {home: {'kind': 'home', 'path': str(home)}}
    for drive in drive_roots():
        root = Path(drive)
        kind = 'volumes' if root.name else 'drive' if root.drive else 'system'
        places.setdefault(root, {'kind': kind, 'path': str(root), 'name': root.drive})
    trail = []
    for item in (folder, *folder.parents):
        if item in places:
            trail.append(places[item])
            break
        trail.append({'kind': 'folder', 'name': item.name or item.anchor, 'path': str(item)})
    return {'places': list(places.values()), 'trail': trail[::-1]}


def disk_space(location: Location) -> dict | None:
    path = location.path
    try:
        if location.source == 'default':
            while path != path.parent:
                try:
                    path.stat()
                    break
                except FileNotFoundError:
                    path = path.parent
        usage = shutil.disk_usage(path)
        if usage.total > 0:
            return dict(freeBytes=usage.free, totalBytes=usage.total)
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def describe(current: Location, desired: Location, cache: Location | None = None,
             next_cache: Location | None = None) -> dict:
    result = dict(current=str(current.path), source=current.source, custom=desired.source == 'user',
                  next=str(desired.path), nextSource=desired.source,
                  restartRequired=current != desired or cache != next_cache,
                  change='folder' if current != desired else 'cache' if cache != next_cache else None)
    result['disk'] = disk_space(desired)
    if cache and next_cache:
        result.update(cache=str(cache.path), cacheSource=cache.source,
                      nextCache=str(next_cache.path), nextCacheSource=next_cache.source)
    return result


class FolderSettings:
    def __init__(self, startup: FolderSnapshot):
        self.startup = startup

    def opened(self) -> None:
        project = self.startup.active.workspace
        if project.source != 'user':
            return
        target = self.startup.file('OPENDIRECTOR_ROOT')
        with FileLock(str(target) + '.lock', timeout=5):
            raw = preference_bytes(target)
            if raw and json.loads(raw) == {'initialize': str(project.path)}:
                write_json(target, str(project.path))

    def snapshot(self) -> dict:
        active, pending = self.startup.active, self.startup.pending()
        return {'OPENDIRECTOR_ROOT': describe(active.workspace, pending.workspace),
                'HF_HOME': describe(active.home, pending.home, active.hub, pending.hub)}

    def browse(self, query: FolderBrowse) -> dict:
        home = Path.home()
        try:
            if query.path is None:
                start = home if self.startup.unavailable else Path(self.snapshot()[query.key]['next'])
                folder = next((item for item in (start, *start.parents) if item.is_dir()), home)
            else:
                folder = Path(query.path)
            if not folder.is_absolute():
                raise ValueError
            folder = folder.resolve(strict=True)
            children = []
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir():
                            entry.name.encode('utf-8')
                            children.append({'name': entry.name, 'path': entry.path})
                    except (OSError, UnicodeError):
                        continue
            children.sort(key=lambda item: item['name'].casefold())
            return dict(path=str(folder), children=children, **folder_navigation(folder, home))
        except (ValueError, RuntimeError, OSError) as exc:
            raise ProjectError('无法打开此文件夹，请检查读取权限或选择其他文件夹。', 422,
                               code='folder_browse_failed') from exc

    def save(self, selection: FolderSelection, token: str | None = None) -> dict:
        target = self.startup.file(selection.key)
        try:
            root = None if selection.path is None else checked_folder(selection.key, selection.path)
            target.parent.mkdir(parents=True, exist_ok=True)
            with FileLock(str(target) + '.lock', timeout=5):
                if self.startup.unavailable:
                    raw = preference_bytes(target)
                    if (not token or self.startup.unavailable.get(selection.key) != token
                            or preference_token(raw) != token):
                        raise ProjectError('目录选择已更改，请重启后重试。', 409, code='folder_changed')
                if root is None:
                    if selection.key == 'OPENDIRECTOR_ROOT':
                        WorkspaceDirectories(self.startup.defaults.workspace.path).check_inference()
                    target.unlink(missing_ok=True)
                elif selection.key == 'OPENDIRECTOR_ROOT':
                    initialized = (root / '.opendirector/catalog.sqlite3').is_file()
                    write_json(target, str(root) if initialized else {'initialize': str(root)})
                else:
                    write_json(target, {'root': str(root)})
                return {'saved': True} if self.startup.unavailable else self.snapshot()
        except (ValueError, RuntimeError, OSError) as exc:
            raise ProjectError('请选择存在且可写的文件夹。', 422,
                               code='folder_unavailable') from exc
