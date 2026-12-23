"""Publish one already-decided commit and finish a pending journal on read.

The journal is written before any project file changes. ``project.json`` is the
commit point. Ordinary commits publish under a project lock. Recovery finishes
abandoned intents, and directory-changing commands keep catalog coordination.
"""
from collections.abc import Callable
import os
import sqlite3
import time
from uuid import UUID

from filelock import FileLock, Timeout
from pydantic import ValidationError

from opendirector.domain.creation.base import Point, digest
from opendirector.domain.creation.canvas import canvas_origin
from opendirector.domain.creation.commands import (
    CanvasPlacementReceipt, Command, CommandReceipt, ProjectEvent, command_fingerprint,
    has_ambiguous_reference_orders, materialize_reference_orders,
)
from opendirector.domain.creation.project import ProjectSnapshot
from opendirector.domain.creation.run_layout import reflow_runs
from opendirector.domain.creation.validation import ContractError, validate_command, validate_published_plans
from opendirector.domain.projects import ProjectError, identifier
from opendirector.infrastructure.creation_files import cleanup_staging, delete_files, install_files
from opendirector.infrastructure.creation_commit_log import HistoryFact
from opendirector.infrastructure.creation_records import (
    CommitIntent, CommitRecord, Manifest, durable_json, object_changes,
)
from opendirector.infrastructure.directories import directory, sync_directory
from opendirector.infrastructure.linked_assets import LinkedAsset, LinkedAssets
from opendirector.infrastructure.local_projects import child, read_json
from opendirector.infrastructure.rename import rename_path


def _canvas_placements(command, snapshot):
    target_ids = {}
    operations = command.payload.operations if command.type == 'creation.batch' else (command,)
    for operation in operations:
        payload = operation.payload
        if operation.type in {'canvas.show', 'canvas.createGeneration'} and payload.positionSpace is not None:
            target_ids[payload.item.id] = None
        elif operation.type == 'timeline.create':
            target_ids[payload.itemId] = None
        elif operation.type == 'canvas.move':
            target_ids.update(dict.fromkeys(move.itemId for move in payload.items if move.positionSpace is not None))
        elif operation.type == 'canvas.update' and (payload.position is not None or payload.preserveCanvasPosition):
            target_ids[payload.itemId] = None
    if not target_ids:
        return ()
    items = {item.id: item for item in snapshot.canvasItems}

    def lookup(item_id):
        item = items[item_id]
        return item.position, item.parentId

    placements = []
    for item_id in target_ids:
        item = items[item_id]
        origin = canvas_origin(item.parentId, lookup)
        placements.append(CanvasPlacementReceipt(itemId=item.id, parentId=item.parentId, position=item.position,
            canvasPosition=Point(x=item.position.x + origin.x, y=item.position.y + origin.y)))
    return tuple(placements)


class CommitPublication:
    """Idempotent commit publication and journal recovery."""

    @staticmethod
    def _replay(records, command):
        record = next((item for item in records if item.command.commandId == command.commandId), None)
        if record is None:
            return None
        if not record.matches_command(command):
            raise ProjectError('该 commandId 已用于不同输入，请使用新的命令标识。', 409, code='command_conflict')
        return record.receipt.model_copy(deep=True)

    def discard_uncommitted_files(self, project_id, writes):
        """Release trusted staging after a definite failure before publication."""
        try:
            cleanup_staging(project_id, writes, self.state_dir)
        except (OSError, ProjectError):
            pass

    def replay(self, command):
        """Resolve an already committed command before reading upload handles."""
        self._await_current_warm(command.projectId)
        return self._replay(self.records(command.projectId), command)

    def commit(self, command: Command,
               apply: Callable[[ProjectSnapshot], ProjectSnapshot] | Callable[[ProjectSnapshot, tuple[CommitRecord | HistoryFact, ...]], ProjectSnapshot], *,
               session=None, source='ui', files=(), deletes=(), with_history=False):
        if source not in {'ui', 'agent', 'background', 'external'}:
            raise ProjectError('无效的命令来源。')
        if command.type == 'project.rename':
            with self._publication_lock(command.projectId):
                return self._commit(command, apply, session, source, files, deletes, with_history, catalog_lock=True)
        if command.type == 'project.trash':
            with self._tool_lock(command.projectId), self._publication_lock(command.projectId), self._conv_lock(command.projectId):
                return self._commit(command, apply, session, source, files, deletes, with_history, catalog_lock=True)
        with self._publication_lock(command.projectId):
            return self._commit(command, apply, session, source, files, deletes, with_history, catalog_lock=False)

    def linked_command_id(self, asset):
        path, manifest = self._published_manifest(asset.projectId)
        links = LinkedAssets.load(path, asset.projectId)
        entry = links.assets.get(asset.id)
        if entry is None or entry.fingerprint != asset.fingerprint:
            return None
        valid = self.published_links(path, manifest, links)
        return entry.commandId if valid.assets.get(asset.id) == entry else None

    def published_links(self, path, manifest, links):
        """Status polling and playback share one chain check per published basis."""
        cached = getattr(self, '_published_links', None)
        basis = (path, manifest.head, links)
        if cached is None or cached[0] != basis:
            valid = links.published(self._history(path, manifest))
            self._published_links = (basis, valid)
        else:
            valid = cached[1]
        return valid

    def commit_linked(self, command, asset, apply, *, session, source):
        if command.type != 'asset.import' or source not in {'ui', 'agent'}:
            raise ProjectError('原位登记需要有效的编辑会话。', 409, code='session_expired')
        with self._publication_lock(command.projectId):
            return self._commit(command, apply, session, source, (), (), False, linked=asset)

    def _commit(self, command, apply, session, source, files, deletes, with_history, *, catalog_lock=False, linked=None):
        with self._write_basis(command.projectId, command.commandId, with_history=with_history, catalog_lock=catalog_lock) as (db, path, manifest, head, records, duplicate):
            if duplicate is not None:
                return self._replay((duplicate,), command)
            lease_kind = None
            before = head.snapshot
            if command.type == 'project.rename':
                if source not in {'background', 'external'}:
                    has_active = db.execute('SELECT 1 FROM sessions WHERE project_id=? AND expires>?',
                                            (str(command.projectId), time.time())).fetchone()
                    if has_active:
                        if session is not None:
                            lease_kind = self._lease(db, command.projectId, path, session)
                        else:
                            raise ProjectError('请先保存并关闭工程后再重命名。', 409)
            elif command.type == 'project.trash':
                self._closed(db, command.projectId, before, '删除')
            elif source not in {'background', 'external'}:
                # Only trusted server entrypoints select these sources. A
                # completed job must be able to save after its window closes.
                if db is not None:
                    lease_kind = self._lease(db, command.projectId, path, session)
                else:
                    with self.local.lease_db_read() as lease_db:
                        lease_kind = self._lease(lease_db, command.projectId, path, session)
            if linked is not None:
                links = LinkedAssets.load(path, command.projectId).published(records)
            issue, changed, snapshot, placements = None, [], before, ()
            try:
                validate_command(command, before)
                # Revalidate the whole graph, even if an internal caller used model_copy.
                draft = ProjectSnapshot.model_validate(before.model_dump(mode='json'))
                edited = apply(draft, tuple(records)) if with_history else apply(draft)
                snapshot = ProjectSnapshot.model_validate(edited.model_dump(mode='json'))
                if snapshot.project.id != before.project.id or snapshot.eventCursor != before.eventCursor:
                    raise ContractError('invalid_input', 'Services cannot replace project identity or event cursors')
                if snapshot.project.name != before.project.name and command.type != 'project.rename':
                    raise ContractError('invalid_input', 'Only the rename command can rename a project')
                validate_published_plans(command, before, snapshot)
                changed = object_changes(before, snapshot, command)
                operations = command.payload.operations if command.type == 'creation.batch' else (command,)
                organize_runs = any(operation.type in {'canvas.layoutRuns', 'canvas.layoutPipelines'} for operation in operations)
                if organize_runs or any(item['version'].objectType == 'canvas_item' for item in changed):
                    # All service writes passed their original CAS above. Only the
                    # geometry derived from the locked current snapshot is exempt.
                    snapshot, derived = reflow_runs(before, snapshot, force=organize_runs)
                    if derived:
                        changed = object_changes(before, snapshot, command, derived_canvas=derived)
                placements = _canvas_placements(command, snapshot)
                if command.type == 'project.rename':
                    self._check_name_conflict(snapshot.project.name, self._scan(), exclude_project_id=command.projectId)
            except ContractError as error:
                issue = error.issue
            except ValidationError as error:
                failures = error.errors(include_input=False, include_url=False, include_context=False)
                paths = ['.'.join(str(part) for part in failure['loc']) for failure in failures]
                issue = dict(code='invalid_input', field=paths[0][:200] or None,
                             message='; '.join(f"{path}: {failure['msg']}" if path else failure['msg']
                                               for path, failure in zip(paths, failures))[:500])
            except (ValueError, ProjectError) as error:
                issue = ContractError.from_error(error).issue.model_copy(update={'message': str(error)[:500]})
            if issue is not None:
                snapshot, changed, placements = before, [], ()
            elif changed:
                snapshot = ProjectSnapshot.model_validate({**snapshot.model_dump(), 'eventCursor': before.eventCursor + 1})
            event_source = 'external' if source == 'ui' and lease_kind == 'cli' else source
            record = self._make_record(command, manifest.head, snapshot, changed, event_source, issue, placements=placements)
            intent = CommitIntent(
                schemaVersion=2 if record.legacy_compatible_rejection else 1,
                fromName=path.name, toName=path.name, beforeFingerprint=digest(before),
                record=record, files=files if changed and issue is None else (),
                deletes=deletes if changed and issue is None else ())
            if command.type in {'project.rename', 'project.trash'}:
                receipt = self._publish(intent, validated_history=True)
                if command.type == 'project.rename' and changed:
                    self.local.bump_project_fence(db, command.projectId, path)
                return receipt
            # The current version and editor were checked while coordination
            # was held. The durable intent fences further work on this project.
            if db is None and source not in {'background', 'external'}:
                with self.local.lease_db_write() as lease_db:
                    self._lease(lease_db, command.projectId, path, session)
                    if linked is not None and record.receipt.status == 'applied':
                        if linked.id in links.assets or not any(
                                item.version.objectType == 'asset' and item.version.id == linked.id
                                and item.change == 'created' for item in record.event.changed):
                            raise ProjectError('素材登记身份已变化。', 409, code='command_conflict')
                        links.assets[linked.id] = LinkedAsset(fingerprint=linked.fingerprint, commandId=command.commandId)
                        links.save(path)
                    self._write_intent(intent)
            else:
                self._write_intent(intent)
        receipt = self._publish_intent(intent, validated_history=True)
        if command.type == 'asset.delete' and intent.deletes and session is not None:
            try:
                links = LinkedAssets.load(path, command.projectId)
                removed = links.assets.keys() & {d.assetId for d in intent.deletes}
                if removed:
                    with self.local.lease_db_write() as lease_db:
                        self._lease(lease_db, command.projectId, path, session)
                        links.published((record, *records)).save(path)
                    if self.media_bindings:
                        for aid in removed:
                            binding = self.media_bindings.binding(command.projectId, aid)
                            if binding and binding.command_id == links.assets[aid].commandId:
                                self.media_bindings.forget(command.projectId, aid, binding.command_id,
                                                           binding.binding_version)
            except (ProjectError, OSError, sqlite3.Error):
                pass
        return receipt

    @staticmethod
    def _make_record(command, head, snapshot, changed, source, issue=None, *, placements=()):
        legacy_compatible_rejection = issue is not None and has_ambiguous_reference_orders(command)
        if legacy_compatible_rejection:
            command = materialize_reference_orders(command)
        job_ids = tuple(item['version'].id for item in changed if item['version'].objectType == 'job' and item['change'] == 'created'
                        and next(job for job in snapshot.jobs if job.id == item['version'].id).status == 'queued')
        event = ProjectEvent(projectId=command.projectId, cursor=snapshot.eventCursor, commandId=command.commandId,
                             source=source, changed=changed, jobIds=job_ids) if changed else None
        receipt = CommandReceipt(commandId=command.commandId, projectId=command.projectId,
            inputFingerprint=command_fingerprint(command, order_rule='legacy' if legacy_compatible_rejection else None),
            status='rejected' if issue else 'accepted' if job_ids else 'applied' if changed else 'noop',
            changed=[item['version'] for item in changed], jobIds=job_ids, issues=[issue] if issue else [], eventCursor=snapshot.eventCursor,
            canvasPlacements=placements)
        version = {} if legacy_compatible_rejection else {'schemaVersion': 1}
        return CommitRecord(command=command, previousHead=head, snapshot=snapshot, receipt=receipt, event=event, **version)

    def _journal(self, project_id):
        base = directory(self.intents).resolve()
        filename = f'{UUID(str(project_id))}.json'
        path = child(base, filename)
        normalized = os.path.normpath(str(path))
        if not normalized.startswith(os.path.normpath(str(base)) + os.sep):
            raise ProjectError('工程标识无效。', 400)
        return path

    def _publication_lock(self, project_id):
        key = identifier(str(project_id))
        with self._publication_locks_guard:
            lock = self._publication_locks.get(key)
            if lock is None:
                folder = directory(child(self.state_dir, 'creation-publication-locks'))
                folder.mkdir(exist_ok=True)
                lock = FileLock(child(folder, f'{key}.lock'), timeout=15)
                self._publication_locks[key] = lock
            return lock

    def _tool_lock(self, project_id):
        key = identifier(str(project_id))
        with self._tool_locks_guard:
            lock = self._tool_locks.get(key)
            if lock is None:
                folder = directory(child(self.state_dir, 'locks'))
                folder.mkdir(exist_ok=True)
                lock = FileLock(child(folder, f'tool-{key}.lock'), timeout=15)
                self._tool_locks[key] = lock
            return lock

    def _assistant_execution_lock(self, project_id: UUID, conversation_id: UUID):
        folder = directory(child(self.state_dir, 'locks'))
        folder.mkdir(exist_ok=True)
        return FileLock(child(folder, f'run-{project_id.hex}-{conversation_id.hex}.lock'),
                        timeout=0, thread_local=False)

    def _assistant_execution_busy(self, project_id: UUID, conversation_id: UUID) -> bool:
        try:
            with self._assistant_execution_lock(project_id, conversation_id):
                return False
        except Timeout:
            return True

    def _conv_lock(self, project_id):
        key = identifier(str(project_id))
        with self._conv_locks_guard:
            lock = self._conv_locks.get(key)
            if lock is None:
                folder = directory(child(self.state_dir, 'locks'))
                folder.mkdir(exist_ok=True)
                lock = FileLock(child(folder, f'conv-{key}.lock'), timeout=15)
                self._conv_locks[key] = lock
            return lock

    def _temporary(self, intent):
        # Compact UUIDs retain both identities while keeping Windows staging
        # paths short enough for the longer application name.
        return child(self.root, f'.opendirector-creation-{intent.record.command.projectId.hex}-{intent.record.command.commandId.hex}')

    def _publish(self, intent, *, validated_history=False):
        self._write_intent(intent)
        return self._publish_intent(intent, validated_history=validated_history)

    def _write_intent(self, intent):
        self.intents.mkdir(exist_ok=True)
        sync_directory(self.state_dir)
        temporary = self._temporary(intent)
        if temporary.exists():
            raise ProjectError('提交临时目录已被占用，原目录未修改。', 409, code='storage_unavailable')
        journal = self._journal(intent.record.command.projectId)
        if journal.exists():
            raise ProjectError('工程已有待恢复的提交。', 409, code='storage_unavailable')
        durable_json(journal, intent.model_dump(mode='json'))

    def _publish_intent(self, intent, *, validated_history):
        self._checkpoint('journaled')
        self._finish(intent, validated_history=validated_history)
        return intent.record.receipt

    def _location(self, intent):
        target = child(self.root, intent.toName)
        temporary = self._temporary(intent)
        candidates = [temporary, target]
        if intent.fromName:
            candidates.append(child(self.root, intent.fromName))
        # Path.exists also accepts aliases on case-insensitive filesystems.
        existing_names = {entry.name for entry in self.root.iterdir()}
        locations = []
        for path in candidates:
            if path.name not in existing_names or not path.exists():
                continue
            directory(path)
            if any(path.samefile(other) for other in locations):
                continue
            manifest_path = child(path, 'project.json')
            if manifest_path.exists():
                manifest = self._manifest(path)
                if manifest.id == intent.record.command.projectId and manifest.head in {intent.record.previousHead, intent.record.command.commandId}:
                    locations.append(path)
            elif path == temporary and intent.fromName is None:
                # A new directory can be interrupted before its first file is
                # installed. The durable intent owns only this reserved name.
                if any(item.name not in {'commits'} and not item.name.startswith('.opendirector-') for item in path.iterdir()):
                    raise ProjectError('工程临时目录包含未知文件，已保留待检查。', 409)
                locations.append(path)
        if not locations and intent.fromName is None and not target.exists():
            temporary.mkdir()
            sync_directory(self.root)
            return temporary
        if len(locations) != 1:
            raise ProjectError('无法唯一定位待提交工程，原文件已保留。', 409, code='storage_unavailable')
        return locations[0]

    def _finish(self, intent, *, validated_history=False):
        self.local._check_root()
        record = intent.record
        if (not validated_history and record.command.type in {'project.create', 'project.rename'}
                and record.receipt.status == 'applied'):
            self._check_name_conflict(record.snapshot.project.name, self._scan(), exclude_project_id=record.command.projectId)
        path = self._location(intent)
        manifest_path = child(path, 'project.json')
        if manifest_path.exists():
            manifest = self._manifest(path)
            if manifest.head == record.previousHead:
                # Normal commits already verified ancestry under this lock.
                # Recovery still checks the full chain before publishing.
                previous = (self._record(path, manifest.head) if validated_history
                            else self._history(path, manifest)[0])
                current = previous.snapshot
                if (previous.command.commandId != manifest.head or current.project.id != manifest.id
                        or current.project.name != manifest.name or digest(current) != intent.beforeFingerprint):
                    raise ProjectError('工程在提交期间被外部修改，已阻止覆盖。', 409, code='storage_unavailable')
            elif manifest.name != record.snapshot.project.name:
                raise ProjectError('已发布清单被外部修改，已阻止覆盖。', 409, code='storage_unavailable')
        self._checkpoint('directory_ready')
        install_files(path, record.command.projectId, intent.files, self.state_dir, self._checkpoint)
        if intent.files:
            self._checkpoint('files_installed')
        commits = directory(child(path, 'commits'))
        commits.mkdir(exist_ok=True)
        sync_directory(path)
        file = child(commits, f'{record.command.commandId}.json')
        if file.exists():
            stored = self._record(path, record.command.commandId)
            if stored != record or stored.legacy_compatible_rejection != record.legacy_compatible_rejection:
                raise ProjectError('已存在不同内容的提交记录，未覆盖。', 409, code='storage_unavailable')
        else:
            durable_json(file, record.model_dump(mode='json'))
        self._checkpoint('bundle_written')
        if intent.fromName is None:
            # Install identity before exposing a newly built directory. A crash
            # immediately after the move can then locate it unambiguously.
            manifest = Manifest(id=record.command.projectId, name=record.snapshot.project.name, head=record.command.commandId)
            durable_json(child(path, 'project.json'), manifest.model_dump(mode='json'))
        target, temporary = child(self.root, intent.toName), self._temporary(intent)
        if path.name != target.name:
            self.local._conflict(self.root, target.name, path)
            if path != temporary:
                rename_path(path, temporary)
                sync_directory(self.root)
                self._checkpoint('directory_staged')
                path = temporary
            self.local._conflict(self.root, target.name, path)
            rename_path(path, target)
            sync_directory(self.root)
            path = target
        self._checkpoint('directory_moved')
        manifest = Manifest(id=record.command.projectId, name=record.snapshot.project.name, head=record.command.commandId)
        durable_json(child(path, 'project.json'), manifest.model_dump(mode='json'))
        self._checkpoint('published')
        delete_files(path, intent.deletes)
        if intent.deletes:
            self._checkpoint('files_deleted')
        self._journal(record.command.projectId).unlink()
        sync_directory(self.intents)
        self._checkpoint('finished')
        # The record just published is the new head, so the read that follows a
        # save does not need to replay and re-parse the whole chain.
        self._remember_current(path, record)
        try:
            cleanup_staging(record.command.projectId, intent.files, self.state_dir)
        except (OSError, ProjectError):
            # Publication is already durable. Retained staging can be cleaned
            # by explicit upload cancellation without resubmitting the command.
            pass

    def _recover_project(self, project_id):
        key = identifier(str(project_id))
        journal = self._journal(key)
        warning = f'工程 {key} 的提交需要恢复，相关文件已保留。'
        if not journal.exists():
            with self._state_lock:
                self._blocked.pop(key, None)
                if warning in self._warnings:
                    self._warnings.remove(warning)
            return
        try:
            intent = CommitIntent.model_validate(read_json(child(self.intents, journal.name)))
            if str(intent.record.command.projectId) != key:
                raise ValueError('Journal filename differs from its project')
            if intent.fromName != intent.toName or intent.record.command.type == 'project.rename':
                with self.local.transaction():
                    self._finish(intent)
            else:
                self._finish(intent)
        except (OSError, ValueError, TypeError, KeyError, ProjectError):
            with self._state_lock:
                self._blocked[key] = True
                if warning not in self._warnings:
                    self._warnings.append(warning)
            raise ProjectError('工程提交需要恢复；请检查磁盘及工程文件后重试。', 409, code='storage_unavailable') from None
        with self._state_lock:
            self._blocked.pop(key, None)
            if warning in self._warnings:
                self._warnings.remove(warning)

    def _recover(self):
        blocked, warnings = {}, []
        directory(self.intents)
        if not self.intents.exists():
            with self._state_lock:
                self._blocked, self._warnings = blocked, warnings
            with self.local.lease_db_read() as db:
                trashing_ids = self.local.trashing_project_fences(db)
            for project_id in trashing_ids:
                self._settle_stale_trashing_fence(project_id)
            return
        for file in sorted(self.intents.glob('*.json')):
            try:
                project_id = identifier(file.stem)
            except ProjectError:
                warnings.append('发现无法识别的提交日志，文件已保留。')
                continue
            try:
                # An active writer owns only its project. Never wait for it
                # while holding the catalog lock, including across processes.
                with self._publication_lock(project_id).acquire(timeout=0):
                    if not file.exists():
                        continue
                    intent = CommitIntent.model_validate(read_json(child(self.intents, file.name)))
                    if str(intent.record.command.projectId) != project_id:
                        raise ValueError('Journal filename differs from its project')
                    self._finish(intent)
            except Timeout:
                continue
            except (OSError, ValueError, TypeError, KeyError, ProjectError):
                blocked[project_id] = True
                warnings.append(f'工程 {project_id} 的提交需要恢复，相关文件已保留。')
        with self._state_lock:
            self._blocked, self._warnings = blocked, warnings
        with self.local.lease_db_read() as db:
            trashing_ids = self.local.trashing_project_fences(db)
        for project_id in trashing_ids:
            self._settle_stale_trashing_fence(project_id)
