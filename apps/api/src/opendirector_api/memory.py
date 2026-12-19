from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Header, Query
from pydantic import ValidationError

from opendirector.agent import memory as agent_memory
from opendirector.domain.memory import MemoryKind, MemoryStatus
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.local_projects import child, read_json
from opendirector.infrastructure.memory_store import MemoryCorrupt, MemoryStore

TRANSIENT_CODES = frozenset({'storage_busy', 'storage_unavailable'})


def _empty(mode: str = 'off') -> dict:
    return {'version': None, 'mode': mode, 'records': [], 'stats': {}}


def _clear_navigation(projects) -> None:
    with projects._state_lock:
        projects._navigation_index = None


def _readonly_journal_basis(projects, project_id: UUID) -> tuple[Path, object]:
    journal = projects._journal(project_id)
    try:
        intent = read_json(journal)
    except (OSError, ValueError):
        raise ProjectError('工程正在提交，请稍后重试。', 409, code='storage_busy') from None
    record = intent.get('record') if isinstance(intent, dict) else None
    command = record.get('command') if isinstance(record, dict) else None
    if not isinstance(command, dict):
        raise ProjectError('工程提交记录无效，原文件已保留。', 409, code='storage_unavailable')
    try:
        project_token = UUID(str(command.get('projectId')))
        command_token = UUID(str(command.get('commandId')))
    except (ValueError, TypeError):
        raise ProjectError('工程提交记录无效，原文件已保留。', 409, code='storage_unavailable') from None
    candidates = [f'.opendirector-creation-{project_token.hex}-{command_token.hex}']
    for key in ('toName', 'fromName'):
        name = intent.get(key)
        if isinstance(name, str) and name:
            candidates.append(name)
    heads = {str(command.get('commandId'))}
    previous_head = record.get('previousHead')
    if previous_head is not None:
        heads.add(str(previous_head))
    matches: list[tuple[Path, object]] = []
    for name in dict.fromkeys(candidates):
        try:
            path = child(projects.root, name)
            if not path.exists():
                continue
            manifest = projects._manifest(path)
            if str(manifest.id) != str(project_id) or str(manifest.head) not in heads:
                continue
            if any(path.samefile(other) for other, _ in matches):
                continue
        except (ProjectError, OSError, ValueError, TypeError, KeyError):
            continue
        matches.append((path, manifest))
    if len(matches) > 1:
        raise ProjectError('无法唯一定位待提交工程，原文件已保留。', 409, code='storage_unavailable')
    if matches:
        return matches[0]
    raise ProjectError('工程不在 projects 中或清单无法读取，请刷新工程列表。', 404)


def _readonly_basis(projects, project_id: UUID, *, snapshot: bool) -> tuple[Path, object | None]:
    for attempt in range(2):
        try:
            if projects._is_blocked(project_id):
                raise ProjectError('工程提交需要恢复；请检查磁盘及工程文件后重试。', 409, code='storage_unavailable')
            if projects._journal(project_id).exists():
                path, manifest = _readonly_journal_basis(projects, project_id)
            else:
                (path, manifest), _ = projects._navigation_basis(project_id)
            if not snapshot:
                return path, None
            record, _ = projects._current_record(None, project_id, path, manifest)
            return path, record.snapshot
        except (ProjectError, OSError) as error:
            transient = isinstance(error, OSError) or error.status == 404 or error.code in TRANSIENT_CODES
            if attempt == 0 and transient:
                _clear_navigation(projects)
                continue
            raise
    raise ProjectError('工程不在 projects 中或清单无法读取，请刷新工程列表。', 404)


def _filtered_records(index, assets: dict, current_fingerprint: str | None,
                      status: str | None, kind: str | None, conversation_id: UUID | None) -> list[dict]:
    rows = []
    for record in index.records.values():
        if status is not None and record.status != status:
            continue
        if kind is not None and record.kind != kind:
            continue
        if conversation_id is not None and not any(
            str(item.conversationId) == str(conversation_id) for item in record.evidence
        ):
            continue
        payload = record.model_dump(mode='json')
        payload['validity'] = agent_memory.record_validity(record, assets)
        payload['configMismatch'] = agent_memory.config_mismatch(record, current_fingerprint)
        rows.append(payload)
    rows.sort(key=lambda item: (item['seq'], item['id']), reverse=True)
    return rows


def memory_routes(projects):
    router = APIRouter(prefix='/api/creation/projects/{project_id}/memory', tags=['Project memory'])

    @router.get('')
    def list_memory(
        project_id: UUID,
        status: MemoryStatus | None = Query(default=None),
        kind: MemoryKind | None = Query(default=None),
        conversation_id: UUID | None = Query(default=None, alias='conversationId'),
        limit: int = Query(default=100, ge=1, le=1000),
    ):
        mode = agent_memory.memory_mode()
        if mode == 'off':
            _readonly_basis(projects, project_id, snapshot=False)
            return _empty()
        path, snapshot = _readonly_basis(projects, project_id, snapshot=True)
        try:
            store = MemoryStore(path)
            if not store.exists():
                return _empty(mode)
            versions, _ = store.read_versions()
            index = agent_memory.fold(versions)
            state = store.read_state()
        except (MemoryCorrupt, ProjectError, OSError, ValueError, ValidationError):
            return _empty(mode)
        counts = agent_memory.record_counts(index)
        current_fingerprint = state.configFingerprint if state is not None else None
        rows = _filtered_records(
            index,
            agent_memory.asset_entries(snapshot),
            current_fingerprint,
            status,
            kind,
            conversation_id,
        )
        return {
            'version': agent_memory.memory_version(index),
            'mode': mode,
            'records': rows[:limit],
            'stats': {
                'counts': counts.model_dump(mode='json'),
                'seq': index.seq,
                'configFingerprint': current_fingerprint,
            },
        }

    def transition(project_id: UUID, record_id: UUID, session: str, status: str) -> dict:
        with projects.local.transaction() as db:
            projects._recover()
            path, _ = projects._find(db, project_id)
            projects._lease(db, project_id, path, session, browser_only=True)
        if agent_memory.memory_mode() == 'off':
            return {
                'id': str(record_id),
                'status': status,
                'idempotent': True,
                'version': None,
                'record': None,
            }
        store = MemoryStore(path)
        if not store.exists():
            raise ProjectError('记忆记录不存在。', 404, code='missing_object')

        @contextmanager
        def guard():
            with projects.local.transaction() as db:
                projects._recover()
                current, _ = projects._find(db, project_id)
                if current != path:
                    raise ProjectError('工程目录已变更，请刷新后重试。', 409, code='storage_busy')
                yield

        with agent_memory.memory_lock(store, guard=guard):
            with projects.local.transaction() as db:
                projects._recover()
                current, _ = projects._find(db, project_id)
                if current != path:
                    raise ProjectError('工程目录已变更，请刷新后重试。', 409, code='storage_busy')
                projects._lease(db, project_id, path, session, browser_only=True)
                updated, idempotent, version = agent_memory.transition_record(
                    store, project_id, record_id, status
                )
        return {
            'id': str(updated.id),
            'status': updated.status,
            'idempotent': idempotent,
            'version': version,
            'record': updated.model_dump(mode='json'),
        }

    @router.delete('/{record_id}')
    def delete_memory(project_id: UUID, record_id: UUID, x_opendirector_session: UUID = Header()):
        return transition(project_id, record_id, str(x_opendirector_session), 'tombstone')

    @router.post('/{record_id}/suppress')
    def suppress_memory(project_id: UUID, record_id: UUID, x_opendirector_session: UUID = Header()):
        return transition(project_id, record_id, str(x_opendirector_session), 'suppressed')

    return router
