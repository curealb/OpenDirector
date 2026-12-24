"""O(1) coalescing per-project event hub for multiplexed /subscribe?protocol=2 streams."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import os
from pathlib import Path
import threading
from typing import Any
from uuid import UUID

_UNSET = object()


@dataclass(eq=False)
class ProjectSubscription:
    project_id: str
    loop: asyncio.AbstractEventLoop
    session_id: str | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    wake_pending: bool = False
    commit_dirty: bool = False
    edit_session_dirty: bool = False
    assistant_runs: Any = _UNSET
    changed_conversations: set[str] = field(default_factory=set)
    job_phases: dict[str, str | None] = field(default_factory=dict)
    job_activity: dict[str, dict | None] = field(default_factory=dict)
    project_deleted: bool = False

    def notify(self) -> None:
        if not self.wake_pending and not self.loop.is_closed():
            self.wake_pending = True
            try:
                self.loop.call_soon_threadsafe(self.wake.set)
            except RuntimeError:
                pass


class ProjectEventHub:
    """Thread-safe O(1) latest-state coalescing hub keyed by project_id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[str, set[ProjectSubscription]] = {}
        self._job_phases: dict[str, dict[str, str | None]] = {}
        self._job_activity: dict[str, dict[str, dict]] = {}
        self._assistant_runs: dict[str, dict[str, Any]] = {}

    @staticmethod
    def _key(project_id: UUID | str) -> str:
        return str(project_id)

    def subscribe(self, project_id: UUID | str, *, session_id: str | None = None) -> ProjectSubscription:
        key = self._key(project_id)
        sub = ProjectSubscription(project_id=key, loop=asyncio.get_running_loop(), session_id=session_id)
        with self._lock:
            self._subscribers.setdefault(key, set()).add(sub)
        return sub

    def unsubscribe(self, sub: ProjectSubscription) -> None:
        with self._lock:
            bucket = self._subscribers.get(sub.project_id)
            if bucket is not None:
                bucket.discard(sub)
                if not bucket:
                    self._subscribers.pop(sub.project_id, None)

    def snapshot_job_phases(self, project_id: UUID | str) -> dict[str, str | None]:
        with self._lock:
            return dict(self._job_phases.get(self._key(project_id), {}))

    def snapshot_job_activity(self, project_id: UUID | str) -> dict[str, dict]:
        with self._lock:
            return {jid: dict(value) for jid, value in self._job_activity.get(self._key(project_id), {}).items()}

    def snapshot_assistant_runs(self, project_id: UUID | str) -> dict[str, Any]:
        with self._lock:
            return dict(self._assistant_runs.get(self._key(project_id), {'active': []}))

    def publish_commit(self, project_id: UUID | str) -> None:
        key = self._key(project_id)
        with self._lock:
            for sub in self._subscribers.get(key, ()):
                sub.commit_dirty = True
                sub.notify()

    def publish_edit_session(self, project_id: UUID | str) -> None:
        key = self._key(project_id)
        with self._lock:
            for sub in self._subscribers.get(key, ()):
                sub.edit_session_dirty = True
                sub.notify()

    def publish_assistant_runs(
        self, project_id: UUID | str, payload: dict[str, Any], conversation_id: UUID | str | None = None,
    ) -> None:
        key = self._key(project_id)
        with self._lock:
            self._assistant_runs[key] = dict(payload)
            for sub in self._subscribers.get(key, ()):
                sub.assistant_runs = dict(payload)
                if conversation_id is not None:
                    sub.changed_conversations.add(str(conversation_id))
                sub.notify()

    def publish_job_phase(self, project_id: UUID | str, job_id: UUID | str, phase: str | None) -> None:
        key = self._key(project_id)
        jid = str(job_id)
        with self._lock:
            phases = self._job_phases.setdefault(key, {})
            if phase is None:
                phases.pop(jid, None)
            else:
                phases[jid] = phase
            for sub in self._subscribers.get(key, ()):
                sub.job_phases[jid] = phase
                sub.notify()

    def publish_job_activity(self, project_id: UUID | str, job_id: UUID | str, activity: dict | None) -> None:
        key = self._key(project_id)
        jid = str(job_id)
        with self._lock:
            activities = self._job_activity.setdefault(key, {})
            if activity is None:
                activities.pop(jid, None)
            else:
                activities[jid] = dict(activity)
            for sub in self._subscribers.get(key, ()):
                sub.job_activity[jid] = dict(activity) if activity is not None else None
                sub.notify()

    def publish_project_deleted(self, project_id: UUID | str) -> None:
        key = self._key(project_id)
        with self._lock:
            self._job_phases.pop(key, None)
            self._job_activity.pop(key, None)
            self._assistant_runs.pop(key, None)
            for sub in self._subscribers.get(key, ()):
                sub.project_deleted = True
                sub.notify()

    def drain(self, sub: ProjectSubscription) -> tuple[bool, bool, Any, dict[str, str | None], dict[str, dict | None], bool]:
        with self._lock:
            commit_dirty = sub.commit_dirty
            edit_session_dirty = sub.edit_session_dirty
            assistant_runs = sub.assistant_runs
            if sub.changed_conversations:
                assistant_runs['changedConversationIds'] = sorted(sub.changed_conversations)
                sub.changed_conversations.clear()
            job_phases = dict(sub.job_phases)
            job_activity = {jid: dict(value) if value is not None else None for jid, value in sub.job_activity.items()}
            project_deleted = sub.project_deleted
            sub.commit_dirty = False
            sub.edit_session_dirty = False
            sub.assistant_runs = _UNSET
            sub.job_phases.clear()
            sub.job_activity.clear()
            sub.project_deleted = False
            sub.wake_pending = False
            sub.wake.clear()
        return commit_dirty, edit_session_dirty, assistant_runs, job_phases, job_activity, project_deleted


def probe_manifest_stat(manifest_path: Path) -> tuple[int, int, int] | None:
    try:
        info = os.stat(manifest_path)
        return (info.st_ino, info.st_mtime_ns, info.st_size)
    except OSError:
        return None


def probe_db_data_version(database: Path):
    return probe_manifest_stat(database), probe_manifest_stat(Path(f"{database}-wal"))
