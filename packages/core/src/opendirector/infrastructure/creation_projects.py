"""File-authoritative creation projects, using LocalProjects coordination.

An immutable commit contains the snapshot, command receipt and outbox event.
A durable intent precedes every filesystem mutation. Project publication
atomically replaces project.json. Reads can use that complete version while
a live writer holds a project lock. Recovery completes abandoned intents.
SQLite coordinates leases and is never used to roll back file writes.

Catalog scans, commit history, and publication live in sibling modules.
Command dispatch lives in ``application.creation_commands``. ``execute`` delegates
there so this module does not import application services.
"""
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from functools import partial
from pathlib import Path
from uuid import UUID

from filelock import FileLock, Timeout

from opendirector.domain.creation.base import digest
from opendirector.domain.creation.commands import Command
from opendirector.domain.creation.contract_messages import contract_text
from opendirector.domain.creation.index import object_index
from opendirector.domain.creation.project import Project, ProjectSnapshot, ViewState
from opendirector.domain.creation.validation import ContractError, validate_command
from opendirector.domain.projects import ProjectError, identifier, project_name
from opendirector.infrastructure import recycle
from opendirector.infrastructure.agent_work import remove_project_work
from opendirector.infrastructure.execution_scheduler import ExecutionScheduler
from opendirector.infrastructure.creation_catalog import ProjectCatalog
from opendirector.infrastructure.creation_commit_log import CommitLog
from opendirector.infrastructure.creation_publication import CommitPublication
from opendirector.infrastructure.creation_records import CommitIntent, CommitRecord, durable_json, object_changes
from opendirector.infrastructure.directories import directory, sync_directory
from opendirector.infrastructure.local_projects import LocalProjects, child, read_json
from opendirector.infrastructure.rename import rename_path
from opendirector.ports.dispatch import command_dispatcher


__all__ = [
    'CommitRecord',
    'CreationProjects',
    'directory',
    'durable_json',
    'object_index',
    'sync_directory',
]


class CreationProjects(ProjectCatalog, CommitLog, CommitPublication):
    """Authoritative repository for project commits and lifecycle storage.

    commit() is an internal application-service boundary;
    untrusted clients cannot supply a callback or replace an entire snapshot.
    Command routing lives in application.creation_commands. execute() delegates
    there so this module does not import application services.
    """

    def __init__(self, local: LocalProjects):
        self.local = local
        self.media_bindings = None
        self.root = local.root
        self.state_dir = directory(local.state_dir)
        self.library_state_dir = directory(local.repository / ".opendirector")
        self.execution = ExecutionScheduler(self.state_dir)
        self.intents = directory(child(self.state_dir, 'creation-commits'))
        self._state_lock = threading.RLock()
        self._blocked = {}
        self._warnings = []
        self._manifest_cache = {}
        self._navigation_index = None
        self._publication_locks = {}
        self._publication_locks_guard = threading.Lock()
        self._tool_locks = {}
        self._tool_locks_guard = threading.Lock()
        self._conv_locks = {}
        self._conv_locks_guard = threading.Lock()
        self._activity_checkers: list[Callable[[UUID], bool]] = []
        self._records_cache = OrderedDict()
        self._history_facts_cache = OrderedDict()
        self._records_cache_bytes = 0
        # Windows ctime is creation time. Verify bytes there before reusing a
        # parsed record, including when an external writer restores its mtime.
        self._verify_record_bytes = os.name == 'nt'
        # (path, head, file signature) -> (record, chain validated). A head
        # served by the fast path is validated when history is next replayed.
        self._current_cache: "OrderedDict[tuple, tuple[CommitRecord, bool]]" = OrderedDict()
        # Reads arrive on several threads; both caches are only touched here.
        self._cache_lock = threading.Lock()
        self._warm_lock = threading.Lock()
        # (project id, head) -> Event. A save waits only for the head it will read.
        self._warming = {}
        # (path, head) -> Event. Concurrent cold history reads coalesce instead of
        # parsing the same commit chain in parallel and starving the GIL.
        self._history_inflight = {}
        # (project id, head) -> True after that head's ancestry was proved.
        # A failed attempt is absent so the next open can try again.
        self._warmed = OrderedDict()
        with local.transaction():
            self._recover()

    def _checkpoint(self, stage):
        """Fault-injection boundary. Never participates in production decisions."""

    def editor_document(self, project_id, editor_id):
        editor_id = UUID(str(editor_id))
        snapshot, _ = self.canvas_read_basis(project_id)
        document = next((item for item in snapshot.editorDocuments if item.id == editor_id), None)
        return document.model_copy(deep=True) if document is not None else None

    def generation_job(self, project_id, job_id):
        job_id = UUID(str(job_id))
        snapshot, _ = self.canvas_read_basis(project_id)
        job = next((item for item in snapshot.jobs if item.id == job_id), None)
        return job.model_copy(deep=True) if job is not None else None

    def _lease(self, db, project_id, path, session, *, browser_only=False):
        if session is None:
            raise ProjectError('修改工程需要已打开的会话。', 409)
        identifier(session)
        agent_key = session if browser_only else self.local.agent_session_key(session)
        lease = db.execute('SELECT path, kind FROM sessions WHERE id IN (?,?) AND project_id=? AND expires>?',
                           (session, agent_key, str(project_id), time.time())).fetchone()
        if lease is None:
            # A stable code lets the page renew its lease and resend instead of failing every save.
            raise ProjectError('工程已关闭或会话已过期，请重新打开后保存。', 409, code='session_expired')
        if browser_only and lease['kind'] != 'browser':
            raise ProjectError('该操作需要浏览器编辑会话。', 409, code='session_expired')
        if lease['path'] != str(path):
            raise ProjectError('工程目录已在应用外改名或移动，请复制未保存内容并重新打开。', 409)
        return lease['kind']

    def _settle_stale_trashing_fence(self, project_id) -> bool:
        key = identifier(str(project_id))
        try:
            with self._publication_lock(key).acquire(timeout=0):
                try:
                    path, _ = self._find(None, key)
                except ProjectError as error:
                    if error.status != 404:
                        return False
                    path = ''
                with self.local.lease_db_write() as db:
                    _, state = self.local.project_fence_state(db, key)
                    if state != 'trashing':
                        return True
                    self.local.bump_project_fence(db, key, path, state='active')
                    return True
        except Timeout:
            return False

    def _with_project_fence(self, project_id, resolve, apply_db, *, write=False):
        db_context = self.local.lease_db_write if write else self.local.lease_db_read
        while True:
            with self.local.lease_db_read() as db:
                fence_before, fence_state = self.local.project_fence_state(db, project_id)
            if fence_state == 'trashing':
                if self._settle_stale_trashing_fence(project_id):
                    continue
                raise ProjectError('工程正在删除中，请稍后刷新工程列表。', 409, code='storage_busy')
            resolved = resolve()
            if resolved is None:
                continue
            with db_context() as db:
                fence_after, fence_state = self.local.project_fence_state(db, project_id)
                if fence_state == 'trashing':
                    raise ProjectError('工程正在删除中，请稍后刷新工程列表。', 409, code='storage_busy')
                if fence_after != fence_before:
                    with self._state_lock:
                        self._navigation_index = None
                    continue
                return apply_db(db, resolved)

    def verify_session(self, project_id, session, *, browser_only=False):
        def check(db, resolved):
            path, manifest = resolved
            self._lease(db, project_id, path, session, browser_only=browser_only)
            return path, manifest

        return self._with_project_fence(project_id, lambda: self._published_manifest(project_id), check)

    def register_activity_checker(self, checker: Callable[[UUID], bool]) -> None:
        self._activity_checkers.append(checker)

    @staticmethod
    def conversion_owner(path):
        return FileLock(child(path.parent, f'{path.stem}.lock'), timeout=0, thread_local=False)

    def conversion_is_live(self, path):
        try:
            with self.conversion_owner(path):
                return False
        except Timeout:
            return True

    def _closed(self, db, project_id, snapshot, verb):
        pid = UUID(str(project_id))
        if db.execute('SELECT 1 FROM sessions WHERE project_id=? AND expires>?', (str(project_id), time.time())).fetchone():
            raise ProjectError(f'请先保存并关闭工程后再{verb}。', 409)
        if any(job.status in {'queued', 'running'} for job in snapshot.jobs):
            raise ProjectError(f'工程仍在生成素材，请等待或取消任务后再{verb}。', 409)
        path, _ = self._find(db, project_id)
        tools = child(path, 'tool-tasks')
        if tools.exists() and any(read_json(child(tools, item.name)).get('status') in {'queued', 'running'} for item in tools.glob('*.json')):
            raise ProjectError(f'工程仍有工具任务，请等待或取消任务后再{verb}。', 409)
        pipelines = directory(child(self.state_dir, 'pipeline-executions'))
        conversions = directory(child(directory(child(self.state_dir, 'video-conversions')), str(pid)))
        for entry in pipelines.glob(f'{pid}-*.json'):
            if read_json(child(pipelines, entry.name)).get('status') in {'queued', 'running', 'pausing'}:
                raise ProjectError(f'工程仍有工具任务，请等待或取消任务后再{verb}。', 409, code='storage_busy')
        for entry in conversions.glob('*.json'):
            if read_json(child(conversions, entry.name)).get('status') in {'queued', 'running'} and self.conversion_is_live(entry):
                raise ProjectError(f'工程仍有工具任务，请等待或取消任务后再{verb}。', 409, code='storage_busy')
        if any(check(pid) for check in self._activity_checkers):
            raise ProjectError(f'请先保存并关闭工程后再{verb}。', 409, code='storage_busy')
        for entry in self.state_dir.glob(f'creation-upload-{pid}-*.lock'):
            try:
                with FileLock(entry, timeout=0, thread_local=False):
                    pass
            except Timeout:
                raise ProjectError(f'工程仍有工具任务，请等待或取消任务后再{verb}。', 409, code='storage_busy') from None

    def view(self, project_id, client_id, value=None, *, session=None, missing_ok=False, resolved_path=None):
        filename = f'{UUID(str(client_id))}.json'
        if value is None:
            path = resolved_path
            if path is None:
                path, _ = self._published_manifest(project_id)
            file = child(directory(child(path, 'views')), filename)
            try:
                stored = read_json(file)
            except FileNotFoundError:
                return None if missing_ok else ViewState(projectId=project_id, clientId=client_id)
            view = ViewState.model_validate(stored)
            if view.projectId != UUID(str(project_id)) or view.clientId != UUID(str(client_id)):
                raise ProjectError('视图不属于当前工程或客户端。')
            return view
        value = ViewState.model_validate(value)
        if str(value.projectId) != str(project_id) or str(value.clientId) != str(client_id):
            raise ProjectError('视图不属于当前工程或客户端。')
        with self._publication_lock(project_id):
            if self._journal(project_id).exists() or self._is_blocked(project_id):
                self._recover_project(project_id)
            def resolve():
                (path, manifest), version = self._navigation_basis(project_id)
                if self._is_blocked(project_id):
                    raise ProjectError('工程提交需要恢复；请检查磁盘及工程文件后重试。', 409, code='storage_unavailable')
                if version != self._directory_version() or self._manifest(path) != manifest:
                    with self._state_lock:
                        self._navigation_index = None
                    return None
                return path

            def check_lease(db, path):
                self._lease(db, project_id, path, session)
                return path

            while True:
                path = self._with_project_fence(project_id, resolve, check_lease)
                try:
                    if self._manifest(path).id != UUID(str(project_id)):
                        with self._state_lock:
                            self._navigation_index = None
                        continue
                    folder = directory(child(path, 'views'))
                    folder.mkdir(exist_ok=True)
                    durable_json(child(folder, filename), value.model_dump(mode='json'))
                except FileNotFoundError:
                    raise ProjectError('工程不在 projects 中或清单无法读取，请刷新工程列表。', 404) from None
                return value

    def canvas_read_basis(self, project_id):
        # A background canvas read uses the same published project identity
        # as navigation. Pending recovery still follows the normal read path.
        if self._journal(project_id).exists() or self._is_blocked(project_id):
            path, manifest = self._published_manifest(project_id)
        else:
            (path, manifest), _ = self._navigation_basis(project_id)
        record, _ = self._current_record(None, project_id, path, manifest)
        return record.snapshot, path

    def open_canvas(
        self, project_id: UUID | str, session: str, *, allow_preview: bool, persistent: bool = False,
        after_response: Callable[[Callable[[], None]], None] | None = None,
        on_resolved: Callable[[Path], None] | None = None,
        copy_snapshot: bool = True,
        client_partition: str = '', page_id: str = '', kind: str = 'browser',
    ) -> tuple[ProjectSnapshot, dict[str, str | None]]:
        if page_id:
            with self.local.lease_db_read() as db:
                observed_page = self.local.session_page(db, session)
        if self._journal(project_id).exists() or self._is_blocked(project_id):
            with self._publication_lock(project_id).acquire(timeout=0):
                self._recover_project(project_id)

        def resolve():
            (path, manifest), version = self._navigation_basis(project_id)
            if self._is_blocked(project_id) or self._journal(project_id).exists():
                with self._publication_lock(project_id).acquire(timeout=0):
                    if self._is_blocked(project_id):
                        raise ProjectError('工程提交需要恢复；请检查磁盘及工程文件后重试。', 409, code='storage_unavailable')
            if version != self._directory_version() or self._manifest(path) != manifest:
                with self._state_lock:
                    self._navigation_index = None
                return None
            record, validated = self._current_record(None, project_id, path, manifest)
            return path, manifest, record, validated

        def acquire(db, resolved):
            if page_id:
                current_page = self.local.session_page(db, session)
                if current_page not in (observed_page, page_id) and (current_page or observed_page == page_id):
                    raise ProjectError(contract_text('session_expired'), 409, code='session_expired')
            path, manifest, record, validated = resolved
            project = dict(id=str(project_id), path=str(path))
            editing = self.local.acquire_edit_lease(
                db, project, session, persistent=allow_preview or persistent,
                allow_preview=allow_preview, client_partition=client_partition, page_id=page_id, kind=kind,
            )
            return path, manifest, record, validated, {"mode": "edit" if editing else "preview"}

        if client_partition:
            self.local.reap_streams(project_id, client_partition)
        path, manifest, record, validated, state = self._with_project_fence(project_id, resolve, acquire, write=True)
        if on_resolved is not None:
            on_resolved(path)
        if not validated:
            warm = partial(self._schedule_warm, path, manifest)
            if after_response is None:
                warm()
            else:
                after_response(warm)
        snapshot = record.snapshot.model_copy(deep=True) if copy_snapshot else record.snapshot
        return snapshot, state

    def open(self, project_id: UUID | str, session: str, *, persistent=False, client_partition='', page_id='', kind='browser') -> ProjectSnapshot:
        snapshot, _ = self.open_canvas(project_id, session, allow_preview=False, persistent=persistent,
                                       client_partition=client_partition, page_id=page_id, kind=kind)
        return snapshot

    def editing_state(self, project_id, session):
        with self.local.lease_db_read() as db:
            return self.local.editing_state(db, str(project_id), session)

    def take_edit_ownership(self, project_id, session, *, persistent=True, client_partition='', page_id=''):
        with self._publication_lock(project_id):
            def take(db, resolved):
                path, _ = resolved
                return self.local.take_edit_ownership(db, dict(id=str(project_id), path=str(path)), session,
                                                      persistent=persistent, client_partition=client_partition, page_id=page_id)

            return self._with_project_fence(project_id, lambda: self._published_manifest(project_id), take, write=True)

    def heartbeat(self, session, project_id):
        self.open(project_id, session)

    def renew_agent_turn_lease(
        self,
        project_id: UUID | str,
        session: str,
        expected_path: Path,
        *,
        still_active: Callable[[], bool] | None = None,
    ) -> bool:
        key = self.local.agent_session_key(session)
        with self.local.lease_db_write() as db:
            if still_active is not None and not still_active():
                return False
            fence_before, fence_state = self.local.project_fence_state(db, project_id)
            if fence_state == 'trashing':
                return False
            now = time.time()
            if db.execute(
                "UPDATE sessions SET expires=? WHERE id=? AND project_id=? AND path=? AND expires>?",
                (now + self.local.LEASE_SECONDS, key, str(project_id), str(expected_path), now),
            ).rowcount:
                return True
        try:
            current_path, _ = self._published_manifest(project_id)
        except ProjectError:
            return False
        if current_path != expected_path:
            return False
        with self.local.lease_db_write() as db:
            if still_active is not None and not still_active():
                return False
            fence_after, fence_state = self.local.project_fence_state(db, project_id)
            if fence_state == 'trashing' or fence_after != fence_before:
                return False
            now = time.time()
            db.execute(
                "INSERT INTO sessions(id,project_id,expires,path) VALUES (?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET project_id=excluded.project_id,expires=excluded.expires,path=excluded.path",
                (key, str(project_id), now + self.local.LEASE_SECONDS, str(expected_path)),
            )
            return True

    def execute(self, command: Command, *, session=None, source='ui', imported_from=None):
        return command_dispatcher().execute(
            self, command, session=session, source=source, imported_from=imported_from)

    def _pending_project_names(self, exclude_project_id=None):
        names = set()
        for journal in directory(self.intents).glob('*.json'):
            if journal.stem == str(exclude_project_id):
                continue
            try:
                raw = read_json(child(self.intents, journal.name))
                if raw['record']['command']['type'] not in {'project.create', 'project.rename'}:
                    continue
                record = CommitIntent.model_validate(raw).record
                if str(record.command.projectId) == journal.stem and record.receipt.status == 'applied':
                    names.add(record.snapshot.project.name.casefold())
            except (FileNotFoundError, KeyError, ValueError, TypeError, ProjectError):
                continue
        return names

    def _check_name_conflict(self, name, scan, *, exclude_project_id=None):
        grouped, manifests, _, _, _, _, read_errors = scan
        if read_errors:
            raise read_errors[0]
        taken = self._pending_project_names(exclude_project_id)
        for pid, paths in grouped.items():
            if pid == str(exclude_project_id):
                continue
            existing = manifests.get(pid, {}).get('name')
            if not isinstance(existing, str):
                existing = paths[0].name
            taken.add(existing.casefold())
        if name.casefold() in taken:
            raise ProjectError('该位置已有同名文件或文件夹，请使用其他名称。', 409)

    def _create(self, command, source):
        name = project_name(command.payload.name)
        with self._publication_lock(command.projectId), self.local.transaction() as db:
            self._recover()
            scan = self._scan()
            grouped = scan[0]
            if self._is_blocked(command.projectId):
                self._find(db, command.projectId)
            if str(command.projectId) in grouped:
                records = self._load(db, command.projectId)[2]
                replay = self._replay(records, command)
                if replay:
                    return replay
                raise ProjectError('该工程标识已经使用。', 409, code='command_conflict')
            self._check_name_conflict(name, scan)
            if command.expectedVersions:
                raise ProjectError('新工程不能声明已有对象版本。')
            self.root.mkdir(exist_ok=True)
            sync_directory(self.root.parent)
            folder = str(command.projectId)
            self.local._conflict(self.root, folder)
            snapshot = ProjectSnapshot(project=Project(id=command.projectId, name=name, defaultNameIndex=command.payload.defaultNameIndex), eventCursor=1)
            changed = object_changes(None, snapshot, command)
            record = self._make_record(command, None, snapshot, changed, source)
            intent = CommitIntent(fromName=None, toName=folder, beforeFingerprint=None, record=record)
            receipt = self._publish(intent, validated_history=True)
            self.local.bump_project_fence(db, command.projectId, child(self.root, folder))
            return receipt

    @property
    def delete_mode(self) -> str:
        """How a removed project leaves the disk, for the confirmation prompt."""
        return 'recycle_bin' if recycle.recyclable(self.root) else 'permanent'

    def _trash(self, command, source):
        """Remove the project directory without rewriting its history.

        Deleting a canvas used to publish a throwaway no-op commit first, which
        replayed the whole chain and then wrote into the directory it was about
        to remove.

        Accepted delete: the receipt is returned to the caller and is not
        committed. The directory is removed after the catalog lock is released,
        so a later ``project.trash`` with the same commandId cannot replay that
        receipt and resolves as 404. The workspace treats that 404 as success
        because the project it listed is already gone. The CLI reports the 404:
        a missing project id must not look like a completed delete, and there
        is no stored receipt to return.

        Rejected delete (stale revision or another validation failure): the
        directory is kept, so the receipt is published. Publishing replays the
        chain first. A head-only read is not marked validated, and a corrupt
        ancestor fails before any journal is written.

        The directory is recycled when the platform supports it and removed
        permanently otherwise; `delete_mode` tells the client which one the user
        is agreeing to.
        """
        if source not in {'ui', 'agent', 'background', 'external'}:
            raise ProjectError('无效的命令来源。')
        with self._tool_lock(command.projectId), self._publication_lock(command.projectId), self._conv_lock(command.projectId):
            with self.local.transaction() as db:
                self._recover()
                path, manifest = self._find(db, command.projectId)
                commits = directory(child(path, 'commits'))
                # Command IDs are unique per project; an existing commit file is the
                # idempotent replay, so this needs no chain replay.
                existing = child(commits, f'{command.commandId}.json')
                if existing.exists():
                    replay = self._replay((self._record(path, command.commandId),), command)
                    if replay:
                        return replay
                    raise ProjectError('该 commandId 已用于不同输入，请使用新的命令标识。', 409, code='command_conflict')
                record, _ = self._current_record(db, command.projectId, path, manifest)
                before = record.snapshot
                self._closed(db, command.projectId, before, '删除')
                issue = None
                try:
                    validate_command(command, before)
                except ContractError as error:
                    issue = error.issue
                except (ValueError, ProjectError) as error:
                    issue = ContractError.from_error(error).issue.model_copy(update={'message': str(error)[:500]})
                if issue is not None:
                    # Publishing a rejected receipt moves the head and marks it
                    # validated, and a journal left by a failed publication would
                    # block later deletions. Prove the ancestry this head-only read
                    # did not inspect before writing anything.
                    self._history(path, manifest)
                    rejected = self._make_record(command, manifest.head, before, [], source, issue)
                    return self._publish(CommitIntent(
                        fromName=path.name, toName=path.name, beforeFingerprint=digest(before), record=rejected),
                        validated_history=True)
                receipt = self._make_record(command, manifest.head, before, [], source).receipt
                db.execute('DELETE FROM sessions WHERE project_id=?', (str(command.projectId),))
                self.local.bump_project_fence(db, command.projectId, '', state='trashing')
            recoverable = self.delete_mode == 'recycle_bin'
            try:
                if self.delete_mode == 'recycle_bin':
                    recycle.remove(path, recoverable=True)
                else:
                    tombstone = child(self.root, f'.opendirector-trash-{command.projectId.hex}-{command.commandId.hex}')
                    rename_path(path, tombstone)
                    sync_directory(self.root)
                    recycle.remove(tombstone, recoverable=False)
                sync_directory(self.root)
            except (OSError, ProjectError) as error:
                with self.local.lease_db_write() as db:
                    self.local.bump_project_fence(db, command.projectId, path if path.exists() else '')
                raise ProjectError(str(error), 409, code='storage_unavailable') from error
            with self.local.lease_db_write() as db:
                self.local.bump_project_fence(db, command.projectId, '', state='active')
            self._forget_removed_project(command.projectId)
            if not recoverable:
                remove_project_work(self.local.state_dir / 'agent-work', command.projectId)
            return receipt
