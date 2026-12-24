"""Session-owned progress for changes to media storage. Durable receipts belong to the Host."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from hashlib import sha256
from os.path import commonpath
from pathlib import Path
from threading import Condition, Event, Lock
from uuid import UUID
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from opendirector.domain.projects import ProjectError


@dataclass
class StorageChange:
    asset_id: UUID
    command_id: UUID
    version: int | None
    operation_id: UUID
    candidate: str | None = field(default=None, repr=False, compare=False)
    folder: bool = False
    preferred: Path | None = field(default=None, repr=False, compare=False)
    selection: bytes | None = field(init=False, repr=False)
    stop: Event = field(default_factory=Event, compare=False)
    status: str = field(default='queued', compare=False)
    error: str | None = field(default=None, compare=False)
    receipt: dict | None = field(default=None, compare=False)

    def __post_init__(self):
        self.selection = sha256(self.candidate.encode()).digest() if self.candidate else None

    def result(self):
        return dict(operationId=self.operation_id, assetId=self.asset_id, status=self.status,
                    errorCode=self.error, receipt=self.receipt)

    def check(self):
        if self.stop.is_set():
            raise ProjectError('已停止素材操作。', 409, code='import_closed')


class ChangeMedia(BaseModel):
    model_config = ConfigDict(extra='forbid')
    assetId: UUID
    commandId: UUID
    bindingVersion: int | None = Field(ge=1, strict=True)
    operationId: UUID

    def change(self, candidate=None):
        return StorageChange(self.assetId, self.commandId, self.bindingVersion, self.operationId, candidate)


class LinkedRequest(BaseModel):
    """Public callers can request the native picker, never provide a path."""
    model_config = ConfigDict(extra='forbid')
    action: Literal['status', 'select', 'cancel', 'retry', 'relink', 'folder', 'consolidate', 'operation']
    importId: UUID | None = None
    operationId: UUID | None = None
    targets: list[ChangeMedia] = Field(default_factory=list)

    @model_validator(mode='after')
    def check_action(self):
        if (self.action in {'cancel', 'retry'}) != (self.importId is not None):
            raise ValueError('importId')
        if (self.action == 'operation') != (self.operationId is not None):
            raise ValueError('operationId')
        if (self.action in {'relink', 'folder', 'consolidate'}) != bool(self.targets):
            raise ValueError('targets')
        if self.action != 'folder' and len(self.targets) > 1:
            raise ValueError('targets')
        return self


class LinkedChanges:
    def __init__(self, projects):
        self.projects = projects
        self.operations = projects.media_bindings.operations
        self.lock = Lock()
        self.pending = {}
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='media-change')
        self.closed = False
        self._running = 0
        self._settled = Condition(self.lock)

    def submit_folder(self, pid, session, requests):
        self.projects.verify_session(pid, session)
        originals = {}
        for request in requests:
            binding = self.projects.media_bindings.binding(pid, request.asset_id)
            if binding and binding.command_id == request.command_id:
                originals[request.asset_id] = binding.path
        try:
            root = Path(commonpath([p.parent for p in originals.values()]))
        except ValueError:
            root = None
        results = []
        for request in requests:
            request.folder = True
            if root and request.asset_id in originals:
                request.preferred = originals[request.asset_id].relative_to(root)
            try:
                results.append(self.submit(pid, session, request))
            except ProjectError as error:
                results.append(dict(request.result(), status='failed', errorCode=error.code))
        return results

    def submit(self, pid, session, request):
        self.projects.verify_session(pid, session)
        key = pid, session, request.operation_id
        with self.lock:
            if self.closed:
                raise ProjectError('导入服务已关闭。', 409, code='session_expired')
            prior = self.pending.get(key)
            if prior and prior != request:
                raise ProjectError('操作标识已用于其他输入。', 409, code='command_conflict')
            if prior and prior.status != 'failed':
                return prior.result()
            self.pending[key] = request
            self.worker.submit(self._run, pid, session, request)
            return request.result()

    def _run(self, pid, session, request):
        with self.lock:
            request.status = 'running'
            self._running += 1
        args = pid, request.asset_id, request.command_id, request.version, request.operation_id, session
        try:
            request.check()
            if request.candidate is None:
                receipt = self.operations.consolidate(*args, check=request.check)
            else:
                receipt = self.operations.relink(*args, request.candidate, check=request.check,
                                                 folder=request.folder, preferred=request.preferred)
        except Exception as error:
            with self.lock:
                request.status = 'failed'
                request.error = getattr(error, 'code', None) or 'storage_unavailable'
        else:
            with self.lock:
                request.status = 'succeeded'
                request.receipt = receipt
        finally:
            request.candidate = request.preferred = None
            with self.lock:
                self._running -= 1
                self._settled.notify_all()

    def active_count(self):
        with self.lock:
            return sum(item.status == 'queued' for item in self.pending.values()) + self._running

    def status(self, pid, session, operation_id):
        with self.lock:
            request = self.pending.get((pid, session, operation_id))
            if request is not None:
                return request.result()
            for (item_pid, _, item_op), item in self.pending.items():
                if item_pid == pid and item_op == operation_id:
                    return item.result()
        durable = self.operations.lookup(pid, operation_id)
        if durable is None:
            raise ProjectError('找不到该操作。', 404, code='missing_object')
        return durable

    def close(self):
        with self.lock:
            self.closed = True
            for key in tuple(self.pending):
                self.pending.pop(key).stop.set()
            while self._running:
                self._settled.wait()
        self.worker.shutdown(wait=True, cancel_futures=True)

    def release(self, session=None):
        if session is None:
            self.close()
            return
        with self.lock:
            for key in tuple(self.pending):
                if key[1] == session:
                    self.pending.pop(key).stop.set()
