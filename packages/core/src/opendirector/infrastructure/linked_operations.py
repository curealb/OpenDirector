"""Atomic changes of a published link's local binding or physical storage."""
from contextlib import contextmanager, ExitStack
from hashlib import sha256
import json
import os
import stat
from pathlib import Path
import tempfile
from uuid import UUID, uuid4

from filelock import Timeout

from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_uploads import CreationUploads
from opendirector.infrastructure.directories import directory, sync_directory
from opendirector.infrastructure.linked_assets import LinkedAsset, LinkedAssets
from opendirector.infrastructure.local_projects import child
from opendirector.infrastructure.rename import rename_path
from opendirector.ports.files import CHUNK_BYTES, copy_verified_asset, file_signature, stream_identity


def _conflict():
    return ProjectError('素材登记或绑定已变化，请刷新后重试。', 409, code='command_conflict')


class LinkedOperations:
    def __init__(self, bindings):
        self.bindings = bindings
        self.projects = bindings.projects

    def _operation(self, pid, aid, command_id, version, operation_id, action, candidate=None):
        key = (self.bindings.repository, str(pid), str(operation_id))
        payload = [action, str(aid), str(command_id), version, str(candidate) if candidate else None]
        digest = sha256(json.dumps(payload).encode()).hexdigest()
        with self.bindings._db(write=True) as db:
            row = db.execute('''SELECT input_hash, receipt FROM linked_media_operations
                WHERE repository_key=? AND project_id=? AND operation_id=?''', key).fetchone()
            if row:
                if row['input_hash'] != digest:
                    raise _conflict()
                return key, json.loads(row['receipt']) if row['receipt'] else None
            db.execute('INSERT INTO linked_media_operations VALUES (?,?,?,?,NULL)', (*key, digest))
        return key, None

    @staticmethod
    def _finish(db, key, aid, status, version=None):
        receipt = dict(operationId=key[2], assetId=str(aid), storage=status, bindingVersion=version)
        db.execute('''UPDATE linked_media_operations SET receipt=?
            WHERE repository_key=? AND project_id=? AND operation_id=?''', (json.dumps(receipt), *key))
        return receipt

    def lookup(self, pid, operation_id):
        key = (self.bindings.repository, str(pid), str(operation_id))
        with self.bindings._db() as db:
            row = db.execute('''SELECT receipt FROM linked_media_operations
                WHERE repository_key=? AND project_id=? AND operation_id=?''', key).fetchone()
        if row is None:
            return None
        if row['receipt'] is None:
            return dict(operationId=operation_id, assetId=None, status='unknown', errorCode=None, receipt=None)
        receipt = json.loads(row['receipt'])
        return dict(
            operationId=operation_id,
            assetId=UUID(receipt['assetId']) if receipt.get('assetId') else None,
            status='succeeded',
            errorCode=None,
            receipt=receipt,
        )

    @contextmanager
    def _active(self, pid, operation_id):
        try:
            with CreationUploads(self.projects).lock(pid, operation_id):
                yield
        except Timeout:
            raise ProjectError('该素材操作正在进行。', 409, code='storage_busy') from None

    def _resolve(self, pid, aid, command_id, version, session, *, allow_installed=False):
        path, manifest = self.projects.verify_session(pid, session)
        records = self.projects._history(path, manifest)
        asset = next((a for a in records[0].snapshot.assets if a.id == aid), None)
        if not asset:
            raise _conflict()
        target = child(directory(child(path, 'assets')), str(aid))
        installed = os.path.lexists(target)
        if installed and not allow_installed:
            raise _conflict()
        links = LinkedAssets.load(path, pid)
        entry = LinkedAsset(commandId=command_id, fingerprint=asset.fingerprint)
        if not installed and links.assets.get(aid) != entry:
            raise _conflict()
        proof = LinkedAssets(schemaVersion=1, projectId=pid, assets={aid: entry})
        if aid not in proof.published(records).assets:
            raise _conflict()
        binding = self.bindings.binding(pid, aid)
        actual = binding.binding_version if binding and binding.command_id == command_id else None
        if version != actual and not (installed and actual is None):
            raise _conflict()
        return asset, target, links

    @staticmethod
    def _folder_candidates(root, name, preferred, check):
        def regular_directory(path):
            try:
                info = path.lstat()
            except OSError:
                return False
            return stat.S_ISDIR(info.st_mode) and not (
                getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)

        if (not root.is_absolute() or '..' in root.parts or
                not all(regular_directory(path) for path in (*reversed(root.parents), root))):
            raise ProjectError('无法访问该目录，请重新选择。', 403, code='source_unauthorized')
        if preferred and (preferred.anchor or '..' in preferred.parts):
            raise _conflict()
        if preferred:
            yield root / preferred
        for folder, dirs, files in os.walk(root, followlinks=False):
            check()
            parent = Path(folder)
            dirs[:] = [d for d in dirs if regular_directory(parent / d)]
            for filename in files:
                path = parent / filename
                if os.path.normcase(filename) == os.path.normcase(name) and (
                        not preferred or path != root / preferred):
                    yield path

    @contextmanager
    def _matched(self, asset, path, folder, preferred, check):
        candidates = self._folder_candidates(path, preferred.name if preferred else asset.name,
                                             preferred, check) if folder else (path,)
        match = matched_stream = matched_sig = verified = error = None
        with ExitStack() as retained:
            for candidate in candidates:
                check()
                with ExitStack() as attempt:
                    try:
                        stream = attempt.enter_context(self.bindings.original(candidate))
                    except ProjectError as failure:
                        if not folder:
                            raise
                        error = failure
                        continue
                    signature = file_signature(stream)
                    if (signature[2] != asset.metadata.size or
                            self.bindings.verifiers.submit(stream_identity, stream, check=check).result() !=
                            (asset.fingerprint, asset.metadata.size) or file_signature(stream) != signature):
                        error = ProjectError('文件内容与原件不一致。', 409, code='content_changed')
                        continue
                    if match:
                        raise ProjectError('找到多个匹配原件，请单独选择文件。', 409, code='source_ambiguous')
                    retained.enter_context(attempt.pop_all())
                    match, matched_stream, matched_sig = candidate, stream, signature
                    verified = json.dumps(signature) if signature[1] else None
                    if preferred and path / preferred == candidate:
                        break
            if not match:
                raise error or ProjectError('未找到原件。', 409, code='source_offline')
            if file_signature(matched_stream) != matched_sig:
                raise ProjectError('文件内容与原件不一致。', 409, code='content_changed')
            yield match, verified, matched_stream, matched_sig

    def relink(self, pid: UUID, aid: UUID, command_id: UUID, version, operation_id: UUID, session, candidate,
               *, check=lambda: None, folder=False, preferred=None):
        candidate = Path(candidate)
        with self._active(pid, operation_id):
            self.projects.verify_session(pid, session)
            key, receipt = self._operation(pid, aid, command_id, version, operation_id,
                                           'folder' if folder else 'relink', candidate)
            if receipt:
                return receipt
            with self.projects._publication_lock(pid):
                asset, _, _ = self._resolve(pid, aid, command_id, version, session)
            check()
            with self._matched(asset, candidate, folder, preferred, check) as (candidate, verified, stream, signature):
                with self.projects._publication_lock(pid):
                    check()
                    if file_signature(stream) != signature or not self._same_signature(candidate, signature):
                        raise ProjectError('文件内容与原件不一致。', 409, code='content_changed')
                    current, _, _ = self._resolve(pid, aid, command_id, version, session)
                    if current.fingerprint != asset.fingerprint:
                        raise _conflict()
                    identity = (key[0], key[1], str(aid))
                    with self.bindings._db(write=True) as db:
                        if version is None:
                            db.execute('''DELETE FROM linked_media_bindings WHERE repository_key=?
                                AND project_id=? AND asset_id=? AND command_id<>?''', (*identity, str(command_id)))
                            result = db.execute('''INSERT OR IGNORE INTO linked_media_bindings
                                VALUES (?,?,?,?,?,NULL,1,?)''', (*identity, str(command_id), str(candidate), verified))
                        else:
                            result = db.execute('''UPDATE linked_media_bindings SET path=?, grant_ref=NULL,
                                binding_version=binding_version+1,verified_signature=? WHERE repository_key=?
                                AND project_id=? AND asset_id=? AND command_id=? AND binding_version=?''',
                                (str(candidate), verified, *identity, str(command_id), version))
                        if not result.rowcount:
                            raise _conflict()
                        return self._finish(db, key, aid, 'linked', (version or 0) + 1)

    def consolidate(self, pid, aid, command_id, version, operation_id, session, *, check=lambda: None):
        with self._active(pid, operation_id):
            self.projects.verify_session(pid, session)
            key, receipt = self._operation(pid, aid, command_id, version, operation_id, 'consolidate')
            if receipt:
                return receipt
            with self.projects._publication_lock(pid):
                asset, target, _ = self._resolve(pid, aid, command_id, version, session, allow_installed=True)
            temporary = None
            staging_dir = None
            dir_fd = None
            output = None
            staging = ExitStack()
            try:
                if not os.path.lexists(target):
                    check()
                    with self.bindings.open_media(asset, command_id, purpose='copy') as stream:
                        if stream.binding_version != version:
                            raise _conflict()
                        if os.name == 'nt':
                            from .windows_execution_files import open_file
                            name = f'.linked-{uuid4()}'
                            output = staging.enter_context(open_file(self.projects.root, (name,), create=True))
                            temporary = self.projects.root / name
                        else:
                            staging_dir = Path(tempfile.mkdtemp(dir=self.projects.root, prefix='.linked-'))
                            dir_fd = os.open(staging_dir, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
                            staging.callback(os.close, dir_fd)
                            temporary = staging_dir / 'content'
                            output = staging.enter_context(os.fdopen(
                                os.open(
                                    'content',
                                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0),
                                    0o600,
                                    dir_fd=dir_fd,
                                ),
                                'wb',
                            ))

                        def chunks():
                            while True:
                                check()
                                chunk = stream.read(CHUNK_BYTES)
                                if not chunk:
                                    break
                                yield chunk

                        copy_verified_asset(chunks(), output,
                                            size=asset.metadata.size, fingerprint=asset.fingerprint)
                        output.flush()
                        os.fsync(output.fileno())
                        signature = os.fstat(output.fileno())
                        stream.check()
                while True:
                    installed_sig = None
                    with ExitStack() as installed_stack:
                        if os.path.lexists(target):
                            if os.name == 'nt':
                                from .windows_execution_files import open_file
                                stream = installed_stack.enter_context(
                                    open_file(target.parent, (target.name,), create=False)
                                )
                            else:
                                stream = installed_stack.enter_context(os.fdopen(
                                    os.open(target, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)),
                                    'rb',
                                ))
                            installed_sig = file_signature(stream)
                            if stream_identity(stream, check=check) != (asset.fingerprint, asset.metadata.size):
                                raise ProjectError('托管文件已损坏，原文件已保留。', 409, code='storage_unavailable')
                            if file_signature(stream) != installed_sig:
                                raise _conflict()
                        with self.projects._publication_lock(pid):
                            check()
                            current, target, links = self._resolve(pid, aid, command_id, version, session, allow_installed=True)
                            if current.fingerprint != asset.fingerprint:
                                raise _conflict()
                            if installed_sig is not None:
                                if file_signature(stream) != installed_sig or not self._same_signature(target, installed_sig):
                                    raise _conflict()
                            elif os.path.lexists(target):
                                continue
                            elif temporary is None:
                                raise _conflict()
                            else:
                                target.parent.mkdir(exist_ok=True)
                                self._install_verified(temporary, target, output, signature)
                                temporary = None
                                output = None
                                staging.close()
                                actual = target.lstat()
                                if not os.path.samestat(actual, signature) or actual.st_size != signature.st_size:
                                    raise _conflict()
                                sync_directory(target.parent)
                                self.projects._checkpoint('linked_installed')
                            entry = links.assets.get(aid)
                            if entry and entry.commandId == command_id and entry.fingerprint == asset.fingerprint:
                                del links.assets[aid]
                                links.save(target.parent.parent)
                            break
                with self.bindings._db(write=True) as db:
                    self.bindings.forget(pid, aid, command_id, version, db=db)
                    return self._finish(db, key, aid, 'managed')
            finally:
                if temporary is not None and os.name == 'nt' and output is not None and not output.closed:
                    import msvcrt
                    from .windows_execution_files import _delete_created
                    try:
                        _delete_created(msvcrt.get_osfhandle(output.fileno()))
                    except OSError:
                        pass
                elif temporary is not None and dir_fd is not None:
                    try:
                        os.unlink('content', dir_fd=dir_fd)
                    except OSError:
                        pass
                staging.close()
                if staging_dir is not None:
                    try:
                        staging_dir.rmdir()
                    except OSError:
                        pass

    @classmethod
    def _install_verified(cls, source, target, output, signature):
        if os.name == 'nt':
            import ctypes as c
            from ctypes import wintypes as w
            import msvcrt
            from .windows_execution_files import kernel

            raw = str(target.absolute())
            if not raw.startswith('\\\\?\\'):
                raw = ('\\\\?\\UNC\\' + raw[2:]) if raw.startswith('\\\\') else '\\\\?\\' + raw
            name = raw.encode('utf-16-le')
            terminated = name + b'\x00\x00'

            class RenameInfo(c.Structure):
                _fields_ = [('ReplaceIfExists', w.DWORD), ('RootDirectory', w.HANDLE),
                            ('FileNameLength', w.DWORD), ('FileName', c.c_ubyte * len(terminated))]

            info = RenameInfo(FileNameLength=len(name))
            info.FileName[:] = terminated
            handle = msvcrt.get_osfhandle(output.fileno())
            if not kernel.SetFileInformationByHandle(handle, 3, c.byref(info), c.sizeof(info)):
                raise _conflict()
        else:
            if os.fstat(output.fileno()).st_ctime_ns != signature.st_ctime_ns:
                raise _conflict()
            folder = Path(tempfile.mkdtemp(dir=source.parent, prefix='.linked-install-'))
            claimed = folder / 'content'
            try:
                rename_path(source, claimed)
                if not cls._same_file(claimed, signature):
                    raise _conflict()
                rename_path(claimed, target)
            finally:
                if os.path.lexists(claimed):
                    rename_path(claimed, source)
                folder.rmdir()

    @staticmethod
    def _same_signature(path, previous):
        current = path.lstat()
        if os.name == 'nt':
            return (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) == previous[:4]
        return (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns) == previous

    @staticmethod
    def _same_file(path, previous):
        current = path.lstat()
        return (os.path.samestat(current, previous) and current.st_size == previous.st_size
                and current.st_mtime_ns == previous.st_mtime_ns)
