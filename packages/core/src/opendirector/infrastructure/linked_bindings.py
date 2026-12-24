"""Desktop-local original file access, binding storage and registration recovery."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, ExitStack
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sqlite3
import sys
from threading import RLock
from uuid import UUID

from filelock import Timeout

from opendirector.domain.creation.commands import command_fingerprint
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_uploads import CreationUploads, UploadRecord, inspect_file, upload_asset_id
from opendirector.infrastructure.execution_files import _posix_file
from opendirector.infrastructure.linked_assets import LinkedAssets
from opendirector.infrastructure.linked_operations import LinkedOperations
from opendirector.infrastructure.local_projects import child
from opendirector.ports.files import file_signature, stream_identity


def _absolute(path):
    path = Path(path)
    if (not path.is_absolute() or not path.name or '..' in path.parts
            or os.name == 'nt' and path.drive.startswith(('\\\\?', '\\\\.'))):
        raise ProjectError('请重新选择原始文件。', 403, code='source_unauthorized')
    return path


@contextmanager
def open_original(path):
    """Open only the authorized file, pinning its ancestors without following links."""
    path = _absolute(path)
    with ExitStack() as stack:
        try:
            if os.name == 'nt':
                from .windows_execution_files import open_file, validate_path
                validate_path(path)
                opener = open_file(Path(path.anchor), path.parts[1:], False)
            else:
                opener = _posix_file(path.parent, (path.name,), False)
            stream = stack.enter_context(opener)
        except FileNotFoundError:
            raise ProjectError('未找到原件，请连接存储设备或重新关联。', 409, code='source_offline') from None
        except (PermissionError, ProjectError, NotADirectoryError):
            raise ProjectError('无法访问原件，请重新授权。', 403, code='source_unauthorized') from None
        except OSError as error:
            if getattr(error, 'winerror', None) in (53, 64, 67, 1167):
                raise ProjectError('未找到原件，请连接存储设备或重新关联。', 409, code='source_offline') from None
            raise ProjectError('无法打开原件，请检查文件和访问权限。', 409, code='storage_unavailable') from None
        yield stream


@dataclass(frozen=True)
class Binding:
    command_id: UUID
    path: Path = field(repr=False)
    grant_ref: str | None = field(repr=False)
    binding_version: int
    verified_signature: str | None = None


def _changed():
    return ProjectError('原件内容已变化，请确认替换。', 409, code='content_changed')


class OriginalStream:
    """Keep the authorized handle and its directory guards alive for the reader."""
    def __init__(self, stream, close, check):
        self._stream = stream
        self.close = close
        self.check = check

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def fileno(self):
        return self._stream.fileno()

    def tell(self):
        return self._stream.tell()

    def seek(self, *args):
        return self._stream.seek(*args)

    def read(self, size=-1):
        self.check()
        data = self._stream.read(size)
        self.check()
        return data


class MediaBindings:
    original = staticmethod(open_original)
    verified_record = UploadRecord

    @staticmethod
    def probe(path, expected_kind=None):
        path = _absolute(path)
        with open_original(path) as stream:
            before = file_signature(stream)
            source = path
            if sys.platform.startswith('linux'):
                source = Path(f'/proc/{os.getpid()}/fd/{stream.fileno()}')
            if path.suffix.lower() not in {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.heic', '.heif',
                                          '.wav', '.mp3', '.ogg', '.m4a', '.flac', '.mkv', '.webm', '.mov', '.mp4'}:
                raise ProjectError('不支持该媒体格式。', 409, code='source_format')
            kind, metadata = inspect_file(source, path.name, expected_kind=expected_kind)
            if kind not in {'image', 'video', 'audio'} or expected_kind and expected_kind != kind:
                raise ProjectError('文件实际类型与目标不一致。', 409, code='source_format')
            if before != file_signature(stream) or metadata.size != before[2]:
                raise ProjectError('原件内容已变化，请重新选择。', 409, code='content_changed')
            return kind, metadata, before

    def __init__(self, projects, profile):
        self.projects = projects
        self.operations = LinkedOperations(self)
        self.verifiers = ThreadPoolExecutor(max_workers=2, thread_name_prefix='media-verify')
        self._verification_lock = RLock()
        self._inflight = {}
        self._progress = {}
        self._changed = {}
        self._verification_errors = {}
        repo = projects.local.repository
        self.repository = str(repo)
        if os.name == 'nt' and len(repo.drive) == 2:
            self.repository = repo.drive.upper() + self.repository[2:]
        profile = Path(profile)
        profile.mkdir(parents=True, exist_ok=True)
        self.database = child(profile, 'linked-media.sqlite3')
        with self._db(write=True) as db:
            db.execute('''CREATE TABLE IF NOT EXISTS linked_media_bindings (
                repository_key TEXT NOT NULL, project_id TEXT NOT NULL, asset_id TEXT NOT NULL,
                command_id TEXT NOT NULL, path TEXT NOT NULL, grant_ref TEXT,
                binding_version INTEGER NOT NULL, verified_signature TEXT,
                PRIMARY KEY(repository_key, project_id, asset_id))''')
            db.execute('''CREATE TABLE IF NOT EXISTS pending_registrations (
                repository_key TEXT NOT NULL, project_id TEXT NOT NULL, command_id TEXT NOT NULL,
                handle TEXT NOT NULL, input_hash TEXT NOT NULL, fingerprint TEXT NOT NULL,
                kind TEXT NOT NULL, path TEXT NOT NULL, grant_ref TEXT,
                PRIMARY KEY(repository_key, project_id, command_id),
                UNIQUE(repository_key, project_id, handle))''')
            db.execute('''CREATE TABLE IF NOT EXISTS linked_media_operations (
                repository_key TEXT NOT NULL, project_id TEXT NOT NULL, operation_id TEXT NOT NULL,
                input_hash TEXT NOT NULL, receipt TEXT,
                PRIMARY KEY(repository_key, project_id, operation_id))''')

    @contextmanager
    def _db(self, *, write=False, streaming=False):
        try:
            with closing(sqlite3.connect(self.database, check_same_thread=not streaming)) as db, db:
                db.row_factory = sqlite3.Row
                if write:
                    db.execute('BEGIN IMMEDIATE')
                yield db
        except sqlite3.Error as error:
            raise ProjectError('无法访问本机素材绑定。', 409, code='storage_unavailable') from error

    def binding(self, project_id, asset_id):
        with self._db() as db:
            row = db.execute('''SELECT * FROM linked_media_bindings
                WHERE repository_key=? AND project_id=? AND asset_id=?''',
                (self.repository, str(project_id), str(asset_id))).fetchone()
        if row:
            return Binding(UUID(row['command_id']), Path(row['path']), row['grant_ref'],
                           row['binding_version'], row['verified_signature'])
        return None

    def forget(self, project_id, asset_id, command_id, version, *, db=None):
        if db is None:
            with self._db(write=True) as connection:
                return self.forget(project_id, asset_id, command_id, version, db=connection)
        db.execute('''DELETE FROM linked_media_bindings WHERE repository_key=? AND project_id=?
            AND asset_id=? AND command_id=? AND binding_version=?''',
            (self.repository, str(project_id), str(asset_id), str(command_id), version))

    def forget_project(self, project_id):
        with self._db(write=True) as db:
            for table in ('linked_media_bindings', 'pending_registrations', 'linked_media_operations'):
                db.execute(f'DELETE FROM {table} WHERE repository_key=? AND project_id=?',
                           (self.repository, str(project_id)))

    @contextmanager
    def registration(self, command, record, path, grant_ref=None):
        """Retain only the evidence needed once the task owns registration."""
        pid, handle = command.projectId, command.payload.uploadHandle
        values = (self.repository, str(pid), str(command.commandId), str(handle), command_fingerprint(command),
                  record.fingerprint, record.kind, str(_absolute(path)), grant_ref)
        with CreationUploads(self.projects).lock(pid, handle):
            with self._db(write=True) as db:
                cursor = db.execute('INSERT OR IGNORE INTO pending_registrations VALUES (?,?,?,?,?,?,?,?,?)', values)
                if not cursor.rowcount:
                    prior = self._pending(db, values[:3])
                    if not prior or tuple(prior) != values:
                        raise ProjectError('原位导入身份已用于其他输入。', 409, code='command_conflict')
            yield

    @staticmethod
    def _pending(db, key):
        return db.execute('''SELECT * FROM pending_registrations
            WHERE repository_key=? AND project_id=? AND command_id=?''', key).fetchone()

    def _current(self, pid, row):
        aid = upload_asset_id(pid, row['handle'])
        path, manifest = self.projects._published_manifest(pid)
        records = self.projects._history(path, manifest)
        receipt = next((r.receipt for r in records if str(r.command.commandId) == row['command_id']), None)
        if not receipt or receipt.status != 'applied' or receipt.inputFingerprint != row['input_hash']:
            return None
        asset = next((a for a in records[0].snapshot.assets if a.id == aid), None)
        if not asset or (asset.fingerprint, asset.kind) != (row['fingerprint'], row['kind']):
            return None
        if os.path.lexists(child(child(path, 'assets'), str(aid))):
            return None
        links = LinkedAssets.load(path, asset.projectId).published(records)
        link = links.assets.get(aid)
        return asset if link and link.commandId == receipt.commandId else None

    def activate(self, project_id, command_id, *, verified_signature=None):
        """Reconcile under the original import handle lock. Never submit a project command."""
        key = self.repository, str(project_id), str(command_id)
        with self._db() as db:
            row = self._pending(db, key)
        if not row:
            return False
        current = self._current(project_id, row)
        existing = self.binding(project_id, current.id) if current else None
        if current and (existing is None or existing.command_id != command_id):
            with open_original(row['path']) as stream:
                if not verified_signature or not verified_signature[1] or verified_signature != file_signature(stream):
                    verified_signature = None
        with self.projects._publication_lock(project_id):
            asset = self._current(project_id, row)
            if asset is not None and current is None:
                return False
            with self._db(write=True) as db:
                if self._pending(db, key) != row:
                    return False
                if asset is not None:
                    db.execute('''INSERT INTO linked_media_bindings VALUES (?,?,?,?,?,?,1,?)
                        ON CONFLICT(repository_key,project_id,asset_id) DO UPDATE SET
                        command_id=excluded.command_id, path=excluded.path, grant_ref=excluded.grant_ref,
                        binding_version=1, verified_signature=excluded.verified_signature
                        WHERE linked_media_bindings.command_id != excluded.command_id''',
                        (self.repository, str(project_id), str(asset.id), str(command_id), row['path'], row['grant_ref'],
                         json.dumps(verified_signature) if verified_signature else None))
                db.execute('''DELETE FROM pending_registrations
                    WHERE repository_key=? AND project_id=? AND command_id=?''', key)
                return asset is not None

    def recover(self):
        with self._db() as db:
            rows = db.execute('SELECT project_id,command_id,handle FROM pending_registrations WHERE repository_key=?',
                              (self.repository,)).fetchall()
        for row in rows:
            try:
                pid = UUID(row['project_id'])
                with CreationUploads(self.projects).lock(pid, row['handle']):
                    self.activate(pid, UUID(row['command_id']))
            except (Timeout, ProjectError, OSError):
                continue


    def _authorized(self, asset, command_id):
        binding = self.binding(asset.projectId, asset.id)
        if not binding or binding.command_id != command_id:
            raise ProjectError('请在本机重新关联原件。', 409, code='source_unbound')
        return binding, (self.repository, str(asset.projectId), str(asset.id),
                         str(command_id), binding.binding_version)

    def _cache_signature(self, key, signature):
        with self._db(write=True) as db:
            changed = db.execute('''UPDATE linked_media_bindings SET verified_signature=?
                WHERE repository_key=? AND project_id=? AND asset_id=? AND command_id=? AND binding_version=?''',
                (json.dumps(signature) if signature else None, *key)).rowcount
            if not changed:
                raise ProjectError('原件绑定已变化，请重试。', 409, code='source_unbound')

    def matches(self, asset, command_id, version):
        binding = self.binding(asset.projectId, asset.id)
        return binding and (binding.command_id, binding.binding_version) == (command_id, version)

    def present(self, asset, command_id):
        return self._availability(asset, command_id) != 'content_changed'

    def _availability(self, asset, command_id):
        binding, key = self._authorized(asset, command_id)
        with open_original(binding.path) as stream:
            signature = file_signature(stream)
        with self._verification_lock:
            if signature[2] != asset.metadata.size or signature[1] and self._changed.get(key) == signature:
                return 'content_changed'
            if not signature[1] or binding.verified_signature != json.dumps(signature):
                error = self._verification_errors.get(key)
                if error and error[0] != signature:
                    self._verification_errors.pop(key)
                return 'unverified'
            return 'online'

    def status(self, project_id):
        path, manifest = self.projects._published_manifest(project_id)
        declarations = LinkedAssets.load(path, project_id)
        if not declarations.assets:
            return []
        valid = self.projects.published_links(path, manifest, declarations)
        snapshot = self.projects._current(None, project_id, path, manifest).snapshot
        result = []
        for asset in snapshot.assets:
            entry = valid.assets.get(asset.id)
            if not entry or os.path.lexists(child(child(path, 'assets'), str(asset.id))):
                continue
            binding = self.binding(project_id, asset.id)
            version = binding.binding_version if binding and entry.commandId == binding.command_id else None
            try:
                status = self._availability(asset, entry.commandId)
            except ProjectError as error:
                status = {'source_unbound': 'unbound', 'source_unauthorized': 'unauthorized',
                          'source_offline': 'offline'}.get(error.code, 'storage_unavailable')
            item = dict(assetId=asset.id, commandId=entry.commandId, bindingVersion=version, status=status)
            key = (self.repository, str(project_id), str(asset.id), str(entry.commandId), version)
            with self._verification_lock:
                pending = self._inflight.get(key)
                if status in {'online', 'unverified'} and pending and not pending[1].done():
                    item.update(status='verifying', bytesRead=self._progress.get(key, 0))
                elif status == 'unverified' and key in self._verification_errors:
                    item['errorCode'] = self._verification_errors[key][1]
            result.append(item)
        return result

    def _verify(self, asset, stream, key, signature):
        try:
            self._verify_stream(asset, stream, key, signature)
        except (OSError, ProjectError) as error:
            if signature[1]:
                with self._verification_lock:
                    self._verification_errors[key] = (signature, getattr(error, 'code', 'storage_unavailable'))
            if isinstance(error, OSError):
                raise ProjectError('无法核验原件，请重试。', 409, code='storage_unavailable') from error
            raise
        with self._verification_lock:
            self._verification_errors.pop(key, None)

    def _verify_stream(self, asset, stream, key, signature):
        stream.check()
        def progress():
            with self._verification_lock:
                self._progress[key] = stream.tell()

        try:
            identity = stream_identity(stream, check=progress)
        finally:
            with self._verification_lock:
                self._progress.pop(key, None)
        stream.check()
        if identity != (asset.fingerprint, asset.metadata.size):
            self._cache_signature(key, None)
            if signature[1]:
                with self._verification_lock:
                    self._changed[key] = signature
            raise _changed()
        if signature[1]:
            self._cache_signature(key, signature)
        with self._verification_lock:
            self._changed.pop(key, None)

    def _check_verification_failure(self, key, signature):
        failure = self._verification_errors.get(key)
        if signature[1] and failure and failure[0] == signature:
            raise ProjectError('无法核验原件，请重试。', 409, code=failure[1])

    def require_ready(self, asset, command_id):
        """New submissions never wait on, or get launched by, a preview recheck."""
        binding, key = self._authorized(asset, command_id)
        stream = self.open_media(asset, command_id, purpose='copy')
        try:
            signature = file_signature(stream)
            if stream.binding_version != binding.binding_version:
                raise ProjectError('原件绑定已变化，请重试。', 409, code='source_unbound')
            if not signature[1]:
                self._verify(asset, stream, key, signature)
                return
            with self._verification_lock:
                if self._changed.get(key) == signature:
                    raise _changed()
                if binding.verified_signature == json.dumps(signature):
                    return
                self._check_verification_failure(key, signature)
                pending = self._inflight.get(key)
                if pending and pending[1].done():
                    del self._inflight[key]
                    if pending[0] == signature:
                        pending[1].result()
                        return
                    pending = None
                if not pending:
                    future = self.verifiers.submit(self._verify, asset, stream, key, signature)
                    self._inflight[key] = (signature, future)

                    def finished(done, pinned=stream):
                        pinned.close()
                        with self._verification_lock:
                            if self._inflight.get(key) == (signature, done):
                                del self._inflight[key]

                    future.add_done_callback(finished)
                    stream = None
                else:
                    future = pending[1]
            raise ProjectError('正在核验原件，完成后请再次提交。', 409, code='media_verifying',
                               details={'assetId': str(asset.id), 'status': 'verifying' if future.running() else 'queued'})
        finally:
            if stream is not None:
                stream.close()

    def _verify_display(self, asset, stream, binding, key, signature, *, retry):
        while True:
            with self._verification_lock:
                if signature[1] and self._changed.get(key) == signature:
                    raise _changed()
                if not retry:
                    self._check_verification_failure(key, signature)
                if key in self._inflight and self._inflight[key][1].done():
                    previous, finished = self._inflight.pop(key)
                    if signature[1] and previous == signature:
                        finished.result()
                        return
                if signature[1] and binding.verified_signature == json.dumps(signature):
                    return
                owner = key not in self._inflight
                if owner:
                    self._inflight[key] = (signature, self.verifiers.submit(self._verify, asset, stream, key, signature))
                prior, future = self._inflight[key]
            try:
                future.result()
            finally:
                with self._verification_lock:
                    if self._inflight.get(key) == (prior, future):
                        del self._inflight[key]
            if prior == signature and (signature[1] or owner):
                return
            stream.check()

    def invalidate(self, asset, stream):
        key = (self.repository, str(asset.projectId), str(asset.id), str(stream.command_id), stream.binding_version)
        self._cache_signature(key, None)
        with self._verification_lock:
            self._changed[key] = file_signature(stream)

    @staticmethod
    def _is_pinned_drive(path):
        if os.name != 'nt':
            return False
        from .windows_execution_files import kernel
        return kernel.GetDriveTypeW(path.anchor) in (2, 3)

    def open_media(self, asset, command_id, *, purpose):
        binding, key = self._authorized(asset, command_id)
        with ExitStack() as stack:
            raw = stack.enter_context(open_original(binding.path))
            signature = file_signature(raw)
            if signature[2] != asset.metadata.size:
                self._cache_signature(key, None)
                raise _changed()
            db = stack.enter_context(self._db(streaming=True))

            def check():
                if not db.execute('''SELECT 1 FROM linked_media_bindings WHERE repository_key=?
                        AND project_id=? AND asset_id=? AND command_id=? AND binding_version=?''', key).fetchone():
                    raise ProjectError('原件绑定已变化，请重试。', 409, code='source_unbound')
                if file_signature(raw) != signature:
                    self._cache_signature(key, None)
                    raise _changed()

            stream = OriginalStream(raw, stack.close, check)
            stream.command_id = command_id
            stream.binding_version = binding.binding_version
            if purpose in {'display', 'retry'}:
                self._verify_display(asset, stream, binding, key, signature, retry=purpose == 'retry')
            elif purpose == 'render':
                if not self._is_pinned_drive(binding.path):
                    raise ProjectError('无法保证渲染期间原件不被改写，请先归并。', 409, code='render_unpinned')
                with self._verification_lock:
                    if signature[1] and self._changed.get(key) == signature:
                        raise _changed()
                self._verify(asset, stream, key, signature)
            elif purpose != 'copy':
                raise ValueError('The reader must specify how the original will be verified.')
            stream.check()
            stream.seek(0)
            stream.close = stack.pop_all().close
            return stream
