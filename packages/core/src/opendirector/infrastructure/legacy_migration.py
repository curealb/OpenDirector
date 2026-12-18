"""Inventory and copy legacy Desktop projects without changing the source."""

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
from threading import Event
import time
from uuid import uuid4

from filelock import FileLock, Timeout

from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.validation import validate_command
from opendirector.domain.projects import ProjectError, identifier, project_name
from opendirector.infrastructure.app_settings import AppSettings
from opendirector.infrastructure.creation_catalog import ProjectCatalog
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.creation_records import Manifest, durable_json, object_changes
from opendirector.infrastructure.directories import directory, sync_directory
from opendirector.infrastructure.local_projects import LocalProjects, child, read_json
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.infrastructure.process import pid_alive
from opendirector.infrastructure.rename import rename_path
from opendirector.ports.files import CHUNK_BYTES

MARKER = '.opendirector-legacy-migration.json'
COMPLETE = frozenset({'copied', 'renamed', 'reused'})
DATA_ERRORS = (OSError, ValueError, ProjectError, sqlite3.Error, Timeout)
MIGRATION_PROBLEM_REASONS = (
    'asset_integrity', 'disabled', 'disk_space', 'diverged', 'duplicate_id',
    'invalid_project', 'pending_commit', 'permission', 'source_busy', 'source_changed',
    'source_session', 'target_busy', 'unsupported_file', 'unsupported_format',
)


class MigrationProblem(Exception):
    """A stable reason for the desktop and terminal clients."""


class Paused(Exception):
    pass


@dataclass
class ProjectEntry:
    path: Path
    manifest: Manifest | None
    id: str | None = None
    size: int = 0
    reason: str | None = None

    @property
    def name(self):
        return self.manifest.name if self.manifest else self.path.name


def _cancelled(stop):
    if stop.is_set():
        raise Paused()


def _regular(path):
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise MigrationProblem('unsupported_file')
    return info


def _signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, stat.S_IMODE(info.st_mode)


def _tree(root):
    """Walk project files without following links or junctions."""
    directory(root)
    files, links, folders = {}, {}, [root]
    for folder in folders:
        with os.scandir(folder) as entries:
            for entry in entries:
                path = Path(entry.path)
                info = entry.stat(follow_symlinks=False)
                relative = path.relative_to(root)
                if stat.S_ISDIR(info.st_mode) and not getattr(path, 'is_junction', lambda: False)():
                    folders.append(path)
                elif stat.S_ISREG(info.st_mode):
                    files[relative] = _signature(info)
                elif stat.S_ISLNK(info.st_mode) and _execution_work_path(relative):
                    attributes = getattr(info, 'st_file_attributes', 0)
                    links[relative] = (os.readlink(path), bool(attributes & stat.FILE_ATTRIBUTE_DIRECTORY))
                else:
                    raise MigrationProblem('unsupported_file')
    return files, [path.relative_to(root) for path in folders], links


def _execution_work_path(relative):
    parts = relative.parts
    return len(parts) > 3 and parts[0] == 'agent-runs' and parts[2] == 'work'


def _same_tree(first, second):
    return first[0] == second[0] and set(first[1]) == set(second[1]) and first[2] == second[2]


def _tree_size(tree):
    return sum(signature[2] for signature in tree[0].values()) + sum(
        len(os.fsencode(target)) for target, _ in tree[2].values())



def _digest(path, stop, *, output=None):
    digest, count = sha256(), 0
    _regular(path)
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)), 'rb') as stream:
        while chunk := stream.read(CHUNK_BYTES):
            _cancelled(stop)
            digest.update(chunk)
            count += len(chunk)
            if output is not None:
                output.write(chunk)
    return 'sha256:' + digest.hexdigest(), count


@contextmanager
def _source_lock(path):
    """Coordinate with existing FileLocks without creating or truncating them."""
    try:
        _regular(path)
        handle = path.open('r+b' if os.name == 'nt' else 'rb')
    except FileNotFoundError:
        yield
        return
    with handle:
        if os.name == 'nt':
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise MigrationProblem('source_busy') from error
        else:
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise MigrationProblem('source_busy') from error
        yield


def _optional_json(path):
    try:
        return read_json(path)
    except FileNotFoundError:
        return None


def _entries(root):
    directory(root)
    try:
        with os.scandir(root) as entries:
            paths = sorted(Path(entry.path) for entry in entries
                           if not entry.name.startswith('.opendirector-') and entry.is_dir(follow_symlinks=False))
    except FileNotFoundError:
        return []
    projects = []
    for path in paths:
        key = None
        try:
            directory(path)
            raw = read_json(child(path, 'project.json'))
            if isinstance(raw, dict) and isinstance(raw.get('id'), str):
                key = identifier(raw['id'])
            manifest = ProjectCatalog._parse_manifest(raw)
            project_name(path.name)
        except FileNotFoundError:
            continue
        except DATA_ERRORS as error:
            projects.append(ProjectEntry(path, None, key, reason=migration_reason(error)))
        else:
            projects.append(ProjectEntry(path, manifest, str(manifest.id)))
    projects.sort(key=lambda entry: (entry.name.casefold(), entry.name, entry.path.name))
    return projects


def migration_reason(error):
    if isinstance(error, MigrationProblem):
        return next((reason for reason in MIGRATION_PROBLEM_REASONS if error.args == (reason,)), 'unexpected')
    if isinstance(error, OSError) and error.errno in {errno.ENOSPC, getattr(errno, 'EDQUOT', -1)}:
        return 'disk_space'
    if isinstance(error, PermissionError):
        return 'permission'
    if isinstance(error, Timeout):
        return 'target_busy'
    if isinstance(error, ProjectError) and error.code == 'unsupported_format':
        return 'unsupported_format'
    return 'invalid_project'


class LegacyMigration:
    def __init__(self, target: Path, source: Path | None):
        self.target = target
        self.source = source
        self.root = target / 'projects'
        self.state = target / '.opendirector' / 'legacy-migration'
        self.staging = self.root / '.opendirector-legacy-staging'

    @property
    def enabled(self):
        return self.source is not None and self.source.resolve() != self.target.resolve()

    def _source_state(self):
        return directory(self.source / '.opendirector')

    def _check_host(self):
        discovery = _optional_json(self._source_state() / 'server.json')
        if not isinstance(discovery, dict):
            return False
        pid = discovery.get('pid')
        if pid_alive(pid):
            raise MigrationProblem('source_busy')
        return (type(pid) is int and 0 < pid <= 2**31 - 1 and discovery.get('version') == 1
                and discovery.get('mode') == 'desktop' and discovery.get('workspace') == str(self.source))

    def _source_issues(self, *, stopped_desktop):
        state = self._source_state()
        intents = directory(state / 'creation-commits')
        pending = {file.stem: 'pending_commit' for file in intents.glob('*.json')}
        database = state / 'catalog.sqlite3'
        try:
            _regular(database)
        except FileNotFoundError:
            return pending
        if (state / 'catalog.sqlite3-wal').exists() or (state / 'catalog.sqlite3-journal').exists():
            raise MigrationProblem('source_busy')
        connection = sqlite3.connect(database.as_uri() + '?mode=ro', uri=True, timeout=5)
        try:
            connection.execute('PRAGMA busy_timeout = 5000')
            connection.execute('PRAGMA query_only = ON')
            sessions = connection.execute('SELECT project_id, expires FROM sessions WHERE expires>?', (time.time(),)).fetchall()
        finally:
            connection.close()
        leases = {project: 'source_busy' for project, expiry in sessions if expiry != float('inf')}
        if not stopped_desktop:
            for project, expiry in sessions:
                if expiry == float('inf'):
                    leases.setdefault(project, 'source_session')
        return {**leases, **pending}

    def _receipt(self, project_id, targets):
        receipt = _optional_json(self.state / f'{project_id}.json')
        if isinstance(receipt, dict) and receipt.get('source') == str(self.source) and receipt.get('status') in COMPLETE:
            return receipt
        for target in targets:
            if target.id == project_id:
                marker = _optional_json(target.path / MARKER)
                if (isinstance(marker, dict) and marker.get('source') == str(self.source)
                        and marker.get('id') == project_id and marker.get('status') in {'copied', 'renamed'}):
                    return marker
        return None

    def _available(self):
        parent = self.root
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        return shutil.disk_usage(parent).free

    def _inventory(self, *, sizes):
        if not self.enabled:
            return [], None
        directory(self.state)
        sources = _entries(self.source / 'projects')
        if not sources:
            return [], None
        targets = _entries(self.root)
        source_ids = Counter(entry.id for entry in sources if entry.id)
        target_ids = Counter(entry.id for entry in targets if entry.id)
        global_issue = None
        source_issues = {}
        try:
            with _source_lock(self._source_state() / 'catalog.lock'):
                source_issues = self._source_issues(stopped_desktop=self._check_host())
        except (*DATA_ERRORS, MigrationProblem) as error:
            global_issue = migration_reason(error) if isinstance(error, (MigrationProblem, PermissionError)) else 'source_busy'
        pending = []
        for entry in sources:
            if entry.id and source_ids[entry.id] == 1 and self._receipt(entry.id, targets):
                continue
            if entry.id and (source_ids[entry.id] > 1 or target_ids[entry.id] > 1):
                entry.reason = 'duplicate_id'
            elif entry.id in source_issues:
                entry.reason = source_issues[entry.id]
            elif target_ids[entry.id] and entry.reason is None:
                peers = [target for target in targets if target.id == entry.id]
                target = peers[0].manifest
                entry.reason = 'same_id' if target and target.head == entry.manifest.head else 'diverged'
            if sizes and entry.manifest:
                try:
                    entry.size = _tree_size(_tree(entry.path))
                except (*DATA_ERRORS, MigrationProblem) as error:
                    entry.reason = migration_reason(error)
            pending.append(entry)
        return pending, global_issue

    def detect(self):
        pending, blocker = self._inventory(sizes=True)
        if not self.enabled:
            return dict(enabled=False)
        free = self._available() if pending else 0
        copyable = [entry for entry in pending if entry.reason is None]
        if not blocker and copyable and all(entry.size > free + self._staged_bytes(entry.id) for entry in copyable) and all(
                entry.reason != 'same_id' for entry in pending):
            blocker = 'disk_space'
        partial = not blocker and sum(entry.size for entry in copyable) > free
        settings_pending = self._settings_pending()
        last = _optional_json(self.state / 'run.json') if pending or settings_pending else None
        return dict(enabled=True, source=str(self.source / 'projects'), target=str(self.root),
                    total=len(pending), bytes=sum(entry.size for entry in pending), freeBytes=free,
                    settingsPending=settings_pending,
                    blocker=blocker, partialSpace=partial, interrupted=isinstance(last, dict) and last.get('phase') in {'running', 'paused'},
                    issues=[dict(name=entry.name, reason=entry.reason) for entry in pending if entry.reason])

    def _staged_bytes(self, key):
        try:
            return _tree_size(_tree(self.staging / key))
        except (*DATA_ERRORS, MigrationProblem):
            return 0

    def run(self, *, stop: Event, report, preferred=None, only=None):
        if not self.enabled:
            raise MigrationProblem('disabled')
        pending, blocker = self._inventory(sizes=False)
        if blocker:
            raise MigrationProblem(blocker)
        if not pending and not self._settings_pending():
            return dict(phase='finished', results=[], total=0, current=None)
        directory(self.state)
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            with FileLock(self.state / 'migration.lock', timeout=0):
                return self._run(stop, report, preferred, only)
        except Timeout as error:
            raise MigrationProblem('target_busy') from error

    def _run(self, stop, report, preferred, only):
        pending, blocker = self._inventory(sizes=False)
        if blocker:
            raise MigrationProblem(blocker)
        if only is not None:
            pending = [entry for entry in pending if entry.path.name in only]
        if preferred is not None:
            pending.sort(key=lambda entry: entry.id != preferred)
        settings_reason = None
        if not stop.is_set():
            try:
                self._adopt_config()
            except (*DATA_ERRORS, MigrationProblem) as error:
                settings_reason = migration_reason(error)
        if not pending:
            phase = 'paused' if stop.is_set() and self._settings_pending() else 'finished'
            return dict(phase=phase, results=[], total=0, current=None, settingsReason=settings_reason)
        local = LocalProjects(self.target)
        projects = CreationProjects(local)
        results = []
        state = self.state / 'run.json'

        def progress(phase, current=None):
            return dict(phase=phase, current=current, total=len(pending), results=list(results),
                        settingsReason=settings_reason)

        durable_json(state, dict(phase='running'))
        phase = 'finished'
        try:
            for entry in pending:
                _cancelled(stop)
                report(progress('running', entry.name))
                try:
                    if entry.reason and entry.reason != 'same_id':
                        raise MigrationProblem(entry.reason)
                    result = self._migrate(entry, local, projects, stop)
                except (*DATA_ERRORS, MigrationProblem) as error:
                    reason = migration_reason(error)
                    status = ('conflict' if reason in {'diverged', 'duplicate_id'} else
                              'skipped' if reason in {'source_busy', 'source_session', 'pending_commit', 'disk_space'} else 'failed')
                    result = dict(status=status, reason=reason)
                results.append(dict(id=entry.id, name=entry.name, folder=entry.path.name, **result))
        except Paused:
            phase = 'paused'
        durable_json(state, dict(phase=phase))
        return progress(phase)

    def _settings_pending(self):
        state = self._source_state()
        return (any((state / name).exists() for name in ('models.json', 'settings.json'))
                and _optional_json(self.state / 'settings.json') != {'source': str(self.source)})

    def _adopt_config(self):
        if not self._settings_pending():
            return
        self._check_host()
        state = self._source_state()
        for name, store in (('models', ModelConfigs), ('settings', AppSettings)):
            path = child(state, f'{name}.json')
            try:
                _regular(path)
            except FileNotFoundError:
                continue
            store(self.target).adopt_legacy(path)
        durable_json(self.state / 'settings.json', {'source': str(self.source)})

    def _migrate(self, entry, local, projects, stop):
        source_state = self._source_state()
        key = entry.id
        with _source_lock(source_state / 'creation-publication-locks' / f'{key}.lock'), \
                _source_lock(source_state / 'catalog.lock'):
            issue = self._source_issues(stopped_desktop=self._check_host()).get(key)
            if issue:
                raise MigrationProblem(issue)
            if ProjectCatalog._manifest(entry.path) != entry.manifest:
                raise MigrationProblem('source_changed')
            original_tree = _tree(entry.path)
            with local.transaction():
                targets = _entries(self.root)
            peers = [target for target in targets if target.id == key]
            if peers:
                return self._reuse(entry, peers, original_tree, local, projects, stop)

            directory(self.staging)
            stage = child(self.staging, key)
            if stage.exists():
                shutil.rmtree(directory(stage))
            if _tree_size(original_tree) > self._available():
                raise MigrationProblem('disk_space')
            self.staging.mkdir(mode=0o700, parents=True, exist_ok=True)
            sync_directory(self.root.parent)
            sync_directory(self.root)
            stage.mkdir(mode=0o700)
            try:
                fingerprints = self._copy(entry.path, stage, original_tree, stop)
                head = self._verify(stage, entry.manifest, projects, fingerprints.get)
                if not _same_tree(_tree(entry.path), original_tree):
                    raise MigrationProblem('source_changed')
                self._check_host()
                _cancelled(stop)
                with projects._publication_lock(key), local.transaction():
                    _cancelled(stop)
                    result = self._publish(entry, stage, head, projects)
            finally:
                if stage.exists():
                    shutil.rmtree(stage)
            return result

    @staticmethod
    def _verify(path, manifest, projects, fingerprint):
        projects._history_facts(path, manifest)
        head = projects._record(path, manifest.head)
        for asset in head.snapshot.assets:
            if fingerprint(Path(asset.path)) != (asset.fingerprint, asset.metadata.size):
                raise MigrationProblem('asset_integrity')
        return head

    def _reuse(self, entry, peers, original_tree, local, projects, stop):
        if len(peers) != 1 or peers[0].manifest is None or peers[0].manifest.head != entry.manifest.head:
            raise MigrationProblem('diverged')
        peer = peers[0]
        compared = _tree(peer.path)
        ignored = {Path(MARKER), Path('.DS_Store')}
        relevant = original_tree[0].keys() - ignored
        if (relevant != compared[0].keys() - ignored or set(original_tree[1]) != set(compared[1])
                or original_tree[2] != compared[2]):
            raise MigrationProblem('diverged')
        fingerprints = {}
        for file in sorted(relevant):
            identity = _digest(entry.path / file, stop)
            if identity != _digest(peer.path / file, stop):
                raise MigrationProblem('diverged')
            fingerprints[file] = identity
        self._verify(entry.path, entry.manifest, projects, fingerprints.get)
        if not _same_tree(_tree(entry.path), original_tree):
            raise MigrationProblem('source_changed')
        self._check_host()
        with projects._publication_lock(entry.id), local.transaction():
            current = [target for target in _entries(self.root) if target.id == entry.id]
            if (len(current) != 1 or current[0].path != peer.path or current[0].manifest != peer.manifest
                    or not _same_tree(_tree(peer.path), compared)):
                raise MigrationProblem('diverged')
            _cancelled(stop)
            return self._save_receipt(entry, 'reused', peer.manifest.name)

    @staticmethod
    def _copy(source, stage, tree, stop):
        files, folders, links = tree
        for folder in folders[1:]:
            (stage / folder).mkdir()
        fingerprints = {}
        for file, info in files.items():
            _cancelled(stop)
            original, copy = source / file, stage / file
            with copy.open('xb') as output:
                fingerprints[file] = _digest(original, stop, output=output)
                output.flush()
                if os.name == 'posix':
                    os.fchmod(output.fileno(), info[-1] & 0o777)
                os.fsync(output.fileno())
            if _digest(copy, stop) != fingerprints[file] or _signature(_regular(original)) != info:
                raise MigrationProblem('source_changed')
        for path, (target, is_directory) in links.items():
            _cancelled(stop)
            os.symlink(target, stage / path, target_is_directory=is_directory)
            if os.readlink(stage / path) != target:
                raise MigrationProblem('source_changed')
        for folder in reversed(folders):
            sync_directory(stage / folder)
        return fingerprints

    def _publish(self, entry, stage, head, projects):
        targets = _entries(self.root)
        if any(target.id == entry.id for target in targets):
            raise MigrationProblem('diverged')
        taken = {target.name.casefold() for target in targets} | projects._pending_project_names()
        name = entry.name
        if name.casefold() in taken:
            index = 1
            while True:
                suffix = f' (Legacy {entry.id[:8]})' if index == 1 else f' (Legacy {entry.id[:8]}-{index})'
                prefix = entry.name[:100 - len(suffix)].encode('utf-8')[:240 - len(suffix)].decode('utf-8', 'ignore')
                name = prefix + suffix
                if name.casefold() not in taken:
                    break
                index += 1
            self._rename_stage(stage, head, name, projects)
        status = 'renamed' if name != entry.name else 'copied'
        receipt = self._receipt_value(entry, status, name)
        durable_json(child(stage, MARKER), receipt)
        rename_path(stage, child(self.root, str(entry.id)))
        sync_directory(self.root)
        sync_directory(self.staging)
        try:
            return self._save_receipt(entry, status, name)
        except OSError:
            return dict(status=status, targetName=name)

    @staticmethod
    def _rename_stage(stage, head, name, projects):
        before = head.snapshot
        project = before.project
        command = parse_command(dict(type='project.rename', commandId=str(uuid4()), projectId=str(project.id),
                                     expectedVersions=[dict(objectType='project', id=str(project.id), revision=project.revision)],
                                     payload=dict(name=name)))
        validate_command(command, before)
        after = before.renamed(name).model_copy(update={'eventCursor': before.eventCursor + 1})
        changed = object_changes(before, after, command)
        record = projects._make_record(command, head.command.commandId, after, changed, 'external')
        durable_json(child(stage / 'commits', f'{command.commandId}.json'), record.model_dump(mode='json'))
        manifest = Manifest(id=project.id, name=name, head=command.commandId)
        durable_json(child(stage, 'project.json'), manifest.model_dump(mode='json'))

    def _receipt_value(self, entry, status, name):
        return dict(source=str(self.source), id=entry.id, status=status, targetName=name)

    def _save_receipt(self, entry, status, name):
        durable_json(self.state / f'{entry.id}.json', self._receipt_value(entry, status, name))
        return dict(status=status, targetName=name)
