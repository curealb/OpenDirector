"""Project directory scan, catalog listing, and unreadable-folder cleanup."""
from contextlib import ExitStack
import logging
import os
import stat
import time
from pathlib import Path

from filelock import Timeout

from opendirector.domain.projects import ProjectError, identifier, project_name
from opendirector.infrastructure import recycle
from opendirector.infrastructure.creation_records import Manifest
from opendirector.infrastructure.directories import directory, sync_directory
from opendirector.infrastructure.local_projects import child, read_json


class ProjectCatalog:
    """Find project directories and list the ones a catalog read can open."""

    @staticmethod
    def _parse_manifest(raw):
        if not isinstance(raw, dict) or raw.get('format') != 'opendirector-project' or raw.get('formatVersion') != 2:
            raise ProjectError('不支持该工程格式；请创建新工程，旧文件不会自动转换。', 409, code='unsupported_format')
        try:
            value = Manifest.model_validate(raw)
            project_name(value.name)
            return value
        except (ValueError, TypeError):
            raise ProjectError('工程清单无效，原文件已保留。', 409, code='storage_unavailable') from None

    @classmethod
    def _manifest(cls, path):
        directory(path)
        return cls._parse_manifest(read_json(child(path, 'project.json')))

    @staticmethod
    def _scan_manifest(file, cached):
        for attempt in range(3):
            try:
                metadata = file.stat(follow_symlinks=False)
                if not stat.S_ISREG(metadata.st_mode):
                    raise ValueError('Invalid project manifest file')
                signature = (metadata.st_dev, metadata.st_ino, metadata.st_size,
                             metadata.st_mtime_ns, metadata.st_ctime_ns)
                raw = (cached[1] if os.name != 'nt' and cached and cached[0] == signature
                       else read_json(file))
                return signature, raw
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(.01 * (attempt + 1))

    def _is_blocked(self, project_id) -> bool:
        with self._state_lock:
            return str(project_id) in self._blocked

    def _has_warnings(self) -> bool:
        with self._state_lock:
            return bool(self._warnings)

    def _scan(self):
        self.local._check_root()
        with self._state_lock:
            warnings = list(self._warnings)
            previous = dict(self._manifest_cache)
        grouped, manifests, unsupported = {}, {}, set()
        invalid = []
        read_errors = []
        scanned = {}
        try:
            with os.scandir(self.root) as entries:
                folders = sorted(
                    (entry for entry in entries if not entry.name.startswith('.opendirector-')
                     and entry.is_dir(follow_symlinks=False)),
                    key=lambda entry: entry.name,
                )
        except FileNotFoundError:
            folders = []
        for folder in folders:
            path = Path(folder.path)
            file = path / 'project.json'
            try:
                project_name(folder.name)
                signature, raw = self._scan_manifest(file, previous.get(file))
                scanned[file] = (signature, raw)
                project_id = identifier(raw['id'])
                grouped.setdefault(project_id, []).append(path)
                if raw.get('format') != 'opendirector-project' or raw.get('formatVersion') != 2:
                    unsupported.add(project_id)
                else:
                    # Parsed once per scan; callers never reread project.json.
                    manifests[project_id] = raw
            except FileNotFoundError:
                continue
            except (OSError, ValueError, TypeError, KeyError, ProjectError) as error:
                if isinstance(error, OSError):
                    read_errors.append(error)
                warning = f'工程“{path.name}”的清单无法读取，原文件已保留。'
                warnings.append(warning)
                invalid.append((path, warning))
        conflicts = {key for key, paths in grouped.items() if len(paths) > 1}
        for key in sorted(conflicts):
            warnings.append(f'工程标识重复：{key}；请移走重复目录后重试。')
        with self._state_lock:
            self._manifest_cache = scanned
        return grouped, manifests, unsupported, conflicts, warnings, invalid, read_errors

    def _directory_version(self):
        try:
            info = self.root.stat()
            return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns
        except FileNotFoundError:
            return None

    def _navigation_basis(self, project_id):
        key = identifier(str(project_id))
        while True:
            version = self._directory_version()
            with self._state_lock:
                index = self._navigation_index
            if index is None or index[0] != version or time.monotonic() - index[1] > 10:
                grouped, _, _, _, _, _, _ = self._scan()
                if self._directory_version() != version:
                    continue
                index = (version, time.monotonic(), grouped)
                with self._state_lock:
                    self._navigation_index = index
            paths = index[2].get(key, ())
            if len(paths) != 1:
                return self._find(None, key), version
            try:
                manifest = self._manifest(paths[0])
            except (OSError, ProjectError):
                with self._state_lock:
                    self._navigation_index = None
                return self._find(None, key), version
            if str(manifest.id) == key:
                return (paths[0], manifest), version
            with self._state_lock:
                self._navigation_index = None

    def _find(self, db, project_id):
        project_id = identifier(str(project_id))
        if self._is_blocked(project_id):
            raise ProjectError('工程提交需要恢复；请检查磁盘及工程文件后重试。', 409, code='storage_unavailable')
        if db is not None and self._journal(project_id).exists():
            # An incomplete intent cannot be used as a writable basis.
            # The publication lock must never be awaited under catalog.lock.
            with self._publication_lock(project_id).acquire(timeout=0):
                pass
        grouped, manifests, unsupported, conflicts, _, _, read_errors = self._scan()
        if project_id in conflicts:
            raise ProjectError('projects 中存在同标识工程，请移走重复目录后重试。', 409)
        if project_id in unsupported:
            raise ProjectError('不支持该工程格式；请创建新工程，旧文件不会自动转换。', 409, code='unsupported_format')
        if project_id not in grouped:
            if read_errors:
                raise read_errors[0]
            raise ProjectError('工程不在 projects 中或清单无法读取，请刷新工程列表。', 404)
        path = grouped[project_id][0]
        raw = manifests.get(project_id)
        if raw is None:
            # The manifest is present but invalid; report the precise reason.
            return path, self._manifest(path)
        return path, self._parse_manifest(raw)

    @staticmethod
    def _unreadable_item(path, reason, project_id=None, name=None):
        return dict(id=project_id, name=name or path.name, path=str(path), reason=reason)

    def _catalog(self, *, navigation=False):
        # One directory scan for the whole listing: resolving each project with
        # _find() reread every project.json once per project (O(N^2)).
        version = self._directory_version()
        grouped, manifests, unsupported, conflicts, warnings, invalid, _ = self._scan()
        if version == self._directory_version():
            with self._state_lock:
                self._navigation_index = (version, time.monotonic(), grouped)
        projects = []
        unreadable = [self._unreadable_item(path, reason) for path, reason in invalid]
        for project_id in sorted(grouped):
            paths = grouped[project_id]
            if project_id in unsupported:
                reason = f'工程 {project_id} 使用旧格式，统一工程接口不支持读取或转换。'
                warnings.append(reason)
                unreadable.extend(self._unreadable_item(path, reason, project_id) for path in paths)
                continue
            if project_id in conflicts:
                reason = f'工程标识重复：{project_id}；请移走重复目录后重试。'
                unreadable.extend(self._unreadable_item(path, reason, project_id) for path in paths)
                continue
            try:
                if self._is_blocked(project_id):
                    raise ProjectError('工程提交需要恢复；请检查磁盘及工程文件后重试。',
                                       409, code='storage_unavailable')
                path = paths[0]
                raw = manifests.get(project_id)
                manifest = self._manifest(path) if raw is None else self._parse_manifest(raw)
                if navigation:
                    # Opening a row validates the authoritative head before granting a lease.
                    projects.append(dict(id=project_id, name=manifest.name, path=str(path)))
                    continue
                # Parsing the head alone proves the project still opens, and the
                # manifest already carries the name it must agree with; a full
                # chain replay just to list a name cost about a second.
                record = self._record(path, manifest.head)
                if record.snapshot.project.name != manifest.name:
                    raise ProjectError('工程提交历史与清单不一致，原文件已保留。', 409, code='storage_unavailable')
                item = dict(id=project_id, name=manifest.name, path=str(path))
                if record.snapshot.project.defaultNameIndex is not None:
                    item['defaultNameIndex'] = record.snapshot.project.defaultNameIndex
                projects.append(item)
            except (ProjectError, OSError):
                reason = f'工程 {project_id} 需要恢复，原文件已保留。'
                warnings.append(reason)
                raw = manifests.get(project_id)
                display_name = raw.get('name') if isinstance(raw, dict) and isinstance(raw.get('name'), str) else None
                unreadable.append(self._unreadable_item(paths[0], reason, project_id, name=display_name))
        projects.sort(key=lambda item: (item['name'].casefold(), item['name']))
        unreadable.sort(key=lambda item: (item['name'].casefold(), item['name']))
        return dict(projects=projects, unreadable=unreadable, warnings=warnings)

    def list_projects(self, *, navigation=False):
        # Head records are immutable. Catalogue validation must not hold storage
        # coordination for the time it takes to decode every project's head.
        directory(self.intents)
        if not navigation and (self._has_warnings() or next(self.intents.glob('*.json'), None) is not None):
            with self.local.transaction():
                self._recover()
        return self._catalog(navigation=navigation)

    def _published_manifest(self, project_id):
        project_id = identifier(str(project_id))
        journal = self._journal(project_id)
        if not journal.exists() and not self._is_blocked(project_id):
            try:
                current = self._find(None, project_id)
            except ProjectError as error:
                # A rename can briefly hide a directory during publication.
                if not journal.exists() and error.status != 404:
                    raise
            else:
                if not journal.exists():
                    return current
        if journal.exists() and not self._is_blocked(project_id):
            try:
                with self._publication_lock(project_id).acquire(timeout=0):
                    self._recover_project(project_id)
                    return self._find(None, project_id)
            except Timeout:
                # Ordinary publication leaves the directory in place. Its
                # atomic manifest still names a complete immutable commit.
                return self._find(None, project_id)
        with self._publication_lock(project_id):
            self._recover_project(project_id)
            return self._find(None, project_id)

    @staticmethod
    def _cleanup_blocker(db, project_id, path):
        active = db.execute('SELECT 1 FROM sessions WHERE expires>? AND (path=? OR project_id=?)',
                            (time.time(), str(path), project_id or '')).fetchone()
        if active:
            return '工程仍在其他窗口中打开，请关闭后再清理。'
        tools = path / 'tool-tasks'
        if tools.exists() or tools.is_symlink():
            try:
                directory(tools)
                tasks = [read_json(child(tools, item.name)) for item in tools.glob('*.json')]
                if any(not isinstance(task, dict) for task in tasks):
                    raise ValueError('Invalid tool task')
            except (OSError, ValueError, TypeError, KeyError, ProjectError):
                return '无法确认工具任务状态，请检查工程文件后再清理。'
            if any(task.get('status') in {'queued', 'running'} for task in tasks):
                return '工程仍有工具任务，请等待或取消任务后再清理。'
        return None

    def _forget_removed_project(self, project_id, *, check_remaining=False):
        if self.media_bindings:
            try:
                if check_remaining:
                    grouped, *_, read_errors = self._scan()
                    if read_errors or str(project_id) in grouped:
                        return
                self.media_bindings.forget_project(project_id)
            except (OSError, ProjectError):
                logging.getLogger(__name__).warning('Binding cleanup failed for removed project %s', project_id,
                                                    exc_info=True)

    def cleanup_unreadable(self):
        """Remove only directories that a fresh catalog read still cannot open."""
        with self.local.transaction() as db:
            self._recover()
            candidates = self._catalog()['unreadable']
        removed, failed = [], []
        for candidate in candidates:
            with ExitStack() as stack:
                candidate_id = candidate.get('id')
                if candidate_id:
                    try:
                        pid = identifier(str(candidate_id))
                    except ProjectError:
                        pid = None
                    if pid is not None:
                        stack.enter_context(self._tool_lock(pid))
                        stack.enter_context(self._publication_lock(pid))
                        stack.enter_context(self._conv_lock(pid))
                with self.local.transaction() as db:
                    self._recover()
                    current = next((item for item in self._catalog()['unreadable']
                                    if item['path'] == candidate['path']), None)
                    if current is None:
                        continue
                    path = Path(current['path'])
                    blocker = self._cleanup_blocker(db, current['id'], path)
                if blocker:
                    failed.append(dict(name=current['name'], message=blocker))
                    continue
                if not path.exists() and not path.is_symlink():
                    continue
                try:
                    directory(path)
                    recycle.remove(path, recoverable=self.delete_mode == 'recycle_bin')
                except (OSError, ProjectError) as error:
                    failed.append(dict(name=current['name'], message=str(error)))
                    continue
                removed.append(current['name'])
                if current['id']:
                    journal = self._journal(current['id'])
                    if journal.exists():
                        journal.unlink()
                        sync_directory(self.intents)
                with self.local.lease_db_write() as db:
                    db.execute('DELETE FROM sessions WHERE path=?', (str(path),))
                    if current['id']:
                        db.execute('DELETE FROM sessions WHERE project_id=?', (current['id'],))
                        self.local.bump_project_fence(db, current['id'], '')
                if self.media_bindings and current['id'] and candidate_id == current['id']:
                    self._forget_removed_project(current['id'], check_remaining=True)
        if removed:
            sync_directory(self.root)
            with self.local.transaction():
                self._recover()
        return dict(removed=removed, failed=failed)
