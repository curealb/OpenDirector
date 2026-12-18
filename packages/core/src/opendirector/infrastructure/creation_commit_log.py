"""Read and cache the immutable commit chain.

Opening a project serves the head commit. Ancestry is proved by history reads
and by a bounded background warm, never by trusting a bare timestamp.
"""
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_records import CommitRecord
from opendirector.infrastructure.directories import directory
from opendirector.infrastructure.local_projects import child, read_json


# Every history read validates the whole commit chain, and each record holds a
# full project snapshot. The cache must fit a long project's history: below
# that, each read reparses every record from disk and holds the catalog lock
# long enough to expire sessions and interrupt running jobs.
RECORD_CACHE_ENTRIES = 4096
RECORD_CACHE_BYTES = 1024 * 1024 * 1024
# Only the validated head of each open project is kept, so this stays small.
HISTORY_FACT_ENTRIES = 32768
CURRENT_CACHE_ENTRIES = 16
# A head served without replaying its ancestry is validated in the background
# so the first autosave after a cold open reuses the parsed chain. At most a
# couple of warms run at once; more projects simply keep the lazy path.
WARM_CONCURRENCY = 2
WARM_ATTEMPTS = 64


def _file_signature(file):
    stat = file.stat(follow_symlinks=False)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _head_signature(path, head, verify_bytes=False):
    """Cheap identity of a commit file, or None when it cannot be read."""
    file = child(directory(child(path, 'commits')), f'{head}.json')
    return _commit_signature(file, verify_bytes)


def _commit_signature(file, verify_bytes):
    try:
        signature = _file_signature(file)
        if verify_bytes:
            content = sha256(file.read_bytes()).digest()
            if _file_signature(file) != signature:
                return None
            return (*signature, content)
        return signature
    except OSError:
        return None


@dataclass(frozen=True, slots=True)
class HistoryFact:
    command_id: UUID
    previous_head: UUID | None
    project_id: UUID
    project_name: str
    cursor: int
    command_type: str
    event_source: str | None
    target_command_id: UUID | None
    visible_in_history: bool
    media_bindings: tuple[tuple[UUID, UUID | None, UUID | None], ...] = ()

    @classmethod
    def from_record(cls, record, *, index_media=False):
        return cls(record.command.commandId, record.previousHead,
                   record.snapshot.project.id, record.snapshot.project.name,
                   record.snapshot.eventCursor, record.command.type,
                   record.event.source if record.event else None,
                   getattr(record.command.payload, 'targetCommandId', None),
                   record.history_entry() is not None,
                   cls._media_bindings(record) if index_media else ())

    @staticmethod
    def _media_bindings(record):
        """Record node/spec ownership and adopted media when either can change."""
        if record.event is None:
            return ()
        items, specs, results = (set(), set(), set())
        changed = {'canvas_item': items, 'generation_spec': specs, 'result': results}
        for entry in record.event.changed:
            ids = changed.get(entry.version.objectType)
            if ids is not None:
                ids.add(entry.version.id)
        if not (items or specs or results):
            return ()
        snapshot = record.snapshot
        selections = {spec.id: spec.currentResultId for spec in snapshot.generationSpecs}
        outputs = {result.id: result.asset.assetId for result in snapshot.results}
        bindings = []
        for item in snapshot.canvasItems:
            if item.kind not in {'text', 'image', 'video', 'audio'}:
                continue
            binding = item.binding
            owner = binding.objectRef if binding.role == 'generation' else binding.draftSpec if binding.role == 'empty' else None
            spec_id = owner.id if owner else None
            result_id = selections.get(spec_id)
            if item.id not in items and spec_id not in specs and result_id not in results:
                continue
            material = binding.objectRef if binding.role == 'material' else binding.materialOverride if binding.role == 'generation' else None
            bindings.append((item.id, spec_id, material.assetId if material else outputs.get(result_id)))
        return tuple(bindings)


class CommitLog:
    """Validated commit records, the head cache, and history queries."""

    def _remember_history_fact(self, file, signature, record):
        fact = HistoryFact.from_record(record, index_media=True)
        with self._cache_lock:
            self._history_facts_cache[file] = (signature, fact)
            self._history_facts_cache.move_to_end(file)
            while len(self._history_facts_cache) > HISTORY_FACT_ENTRIES:
                self._history_facts_cache.popitem(last=False)
        return fact

    def _record(self, path, head, *, commits=None, history_scan=False, facts_only=False):
        file = child(commits if commits is not None else directory(child(path, 'commits')), f'{head}.json')
        try:
            if facts_only:
                with self._cache_lock:
                    known = self._history_facts_cache.get(file)
                if known is not None:
                    signature = _commit_signature(file, self._verify_record_bytes)
                    if known[0] == signature:
                        return known[1]
                    if self._verify_record_bytes and signature is not None and known[0][:-1] == signature[:-1]:
                        raise ValueError('Commit content changed')
            before = _file_signature(file)
            with self._cache_lock:
                cached = self._records_cache.get(file)
                if cached is not None:
                    self._records_cache.move_to_end(file)
            # On platforms with reliable change times, a rewrite changes the
            # signature (ctime/mtime/size/inode). Re-reading and re-hashing every
            # historical commit on each read cost ~13 s per history query for a
            # project with hundreds of commits, holding the catalog lock past the
            # 15 s contention budget of unrelated saves. On Windows, verify bytes
            # because the file signature can remain unchanged after a rewrite.
            if cached and cached[0] == before and not self._verify_record_bytes:
                # Private repository records are read-only. Public query
                # boundaries copy returned values, not every historical snapshot.
                return self._remember_history_fact(file, before, cached[1]) if facts_only else cached[1]
            raw = file.read_bytes()
            content = sha256(raw).digest() if self._verify_record_bytes else None
            if self._verify_record_bytes and _file_signature(file) != before:
                raise ValueError('Commit changed during read')
            if cached and cached[0] == before and cached[2] is not None:
                if content != cached[2]:
                    raise ValueError('Commit content changed')
                return self._remember_history_fact(file, (*before, content), cached[1]) if facts_only else cached[1]
            if cached:
                with self._cache_lock:
                    removed = self._records_cache.pop(file, None)
                    if removed is not None:
                        self._records_cache_bytes -= removed[0][2]
            record = CommitRecord.model_validate_json(raw)
            if _file_signature(file) != before:
                raise ValueError('Commit changed during read')
            signature = (*before, content) if self._verify_record_bytes else before
            fact = self._remember_history_fact(file, signature, record)
            if facts_only:
                return fact
            if before[2] <= 8 * 1024 * 1024:
                with self._cache_lock:
                    # Another reader (a warm or a caught-up changes() poll) may
                    # have installed this record while we parsed it; replacing
                    # it must subtract the replaced size or the budget drifts.
                    replaced = self._records_cache.pop(file, None)
                    if replaced is not None:
                        self._records_cache_bytes -= replaced[0][2]
                    has_room = (len(self._records_cache) < RECORD_CACHE_ENTRIES
                                and self._records_cache_bytes + before[2] <= RECORD_CACHE_BYTES)
                    if has_room or not history_scan:
                        self._records_cache[file] = (before, record, content)
                        self._records_cache_bytes += before[2]
                        while len(self._records_cache) > RECORD_CACHE_ENTRIES or self._records_cache_bytes > RECORD_CACHE_BYTES:
                            _, removed = self._records_cache.popitem(last=False)
                            self._records_cache_bytes -= removed[0][2]
            return record
        except (ValueError, TypeError, KeyError, FileNotFoundError):
            raise ProjectError('工程提交记录缺失或损坏，已阻止自动覆盖。', 409, code='storage_unavailable') from None

    def _history(self, path, manifest):
        return self._walk_history(path, manifest, facts_only=False)

    def _history_facts(self, path, manifest):
        return self._walk_history(path, manifest, facts_only=True)

    def _walk_history(self, path, manifest, *, facts_only):
        records, seen, head = [], set(), manifest.head
        commits = directory(child(path, 'commits'))
        newer = None
        first = None
        last_yield = time.perf_counter()
        while head is not None:
            if head in seen:
                raise ProjectError('工程提交历史存在循环，原文件已保留。', 409, code='storage_unavailable')
            seen.add(head)
            record = (self._record(path, head, commits=commits, facts_only=True) if facts_only
                      else self._record(path, head, commits=commits, history_scan=True))
            fact = record if facts_only else HistoryFact.from_record(record)
            if fact.command_id != head or fact.project_id != manifest.id:
                raise ProjectError('工程提交身份不一致，原文件已保留。', 409, code='storage_unavailable')
            if newer and newer.cursor != fact.cursor + bool(newer.event_source):
                raise ProjectError('工程变更游标不连续，原文件已保留。', 409, code='storage_unavailable')
            if first is None:
                first = fact
            records.append(record)
            newer, head = fact, fact.previous_head
            now = time.perf_counter()
            if now - last_yield >= 0.025:
                # Periodically release the GIL during long cold-history parses so
                # the ASGI event loop can keep serving static assets and opens.
                time.sleep(0.001)
                last_yield = time.perf_counter()
        if (first is None or newer.command_type != 'project.create' or newer.cursor != 1
                or first.project_name != manifest.name):
            raise ProjectError('工程提交历史与清单不一致，原文件已保留。', 409, code='storage_unavailable')
        # The chain behind this head is now proven; a head served earlier by
        # the head-only fast path may be reused by caught-up change polling.
        self._mark_validated(path, first.command_id)
        return records

    def _load(self, db, project_id):
        path, manifest = self._find(db, project_id)
        records = self._history(path, manifest)
        return path, manifest, records

    def _remember_current(self, path, record):
        signature = _head_signature(path, record.command.commandId, self._verify_record_bytes)
        if signature is None:
            return
        key = (str(path), str(record.command.commandId), signature)
        with self._cache_lock:
            self._current_cache[key] = (record, True)
            self._current_cache.move_to_end(key)
            while len(self._current_cache) > CURRENT_CACHE_ENTRIES:
                self._current_cache.popitem(last=False)

    def _mark_validated(self, path, head):
        """A full replay proved this head; caught-up polling may now trust it."""
        prefix = (str(path), str(head))
        with self._cache_lock:
            for key, value in list(self._current_cache.items()):
                if key[0] == prefix[0] and key[1] == prefix[1] and not value[1]:
                    self._current_cache[key] = (value[0], True)

    def _schedule_warm(self, path, manifest):
        """Validate the ancestry behind a head that was served without replay.

        The first autosave after a cold open replays the chain; warming it in
        the background right after the open read keeps that save cheap. The
        work is coalesced per (project, head) and bounded, never holds the
        catalog lock and never changes a read result: a failed warm just
        leaves the lazy path, and is not remembered as a successful proof.
        """
        key = (str(manifest.id), str(manifest.head))
        with self._warm_lock:
            if key in self._warming or key in self._warmed or len(self._warming) >= WARM_CONCURRENCY:
                return
            event = threading.Event()
            self._warming[key] = event
        thread = threading.Thread(target=self._warm, args=(path, manifest, key, event),
                                  name='creation-history-warm', daemon=True)
        try:
            thread.start()
        except BaseException:
            # A start failure must not leave a key that every later await waits
            # out. Anyone who already observed this event is released too.
            with self._warm_lock:
                if self._warming.get(key) is event:
                    self._warming.pop(key, None)
            event.set()
            raise

    def _await_warm(self, project_id, head, timeout=30):
        """Join validation of this head instead of replaying its chain twice.

        A warm of a different head is ignored. The wait stays outside the
        catalog lock, so a first autosave races one validation rather than
        parsing every snapshot twice at once.
        """
        if head is None:
            return
        with self._warm_lock:
            event = self._warming.get((str(project_id), str(head)))
        if event is not None:
            event.wait(timeout)

    def _await_current_warm(self, project_id, timeout=30):
        """Wait for a warm of the head this caller is about to read.

        When nothing is in flight this returns without taking the catalog
        lock. A missing project is left for the caller's own transaction.
        """
        project = str(project_id)
        with self._warm_lock:
            inflight = any(key[0] == project for key in self._warming)
        if not inflight:
            return
        try:
            head = self._published_manifest(project_id)[1].head
        except ProjectError:
            return
        self._await_warm(project_id, head, timeout)

    def _warm(self, path, manifest, key, event):
        validated = False
        try:
            self._history(path, manifest)
            validated = True
        except BaseException:
            # Reads stay correct: every path that needs the chain replays it
            # itself and reports the integrity failure there. Leaving the key
            # out of _warmed lets the next open retry a transient failure.
            pass
        finally:
            with self._warm_lock:
                if self._warming.get(key) is event:
                    self._warming.pop(key, None)
                if validated:
                    self._warmed[key] = True
                    self._warmed.move_to_end(key)
                    while len(self._warmed) > WARM_ATTEMPTS:
                        self._warmed.popitem(last=False)
            event.set()

    def _current_record(self, db, project_id, path, manifest):
        """The head commit and whether its ancestry has been replayed.

        Opening a canvas must not parse every historical snapshot: a commit
        leaves the old files alone (a commit file is immutable) and rewrites the
        manifest, so the head file signature plus the manifest decides whether
        the cached head is still current. Missing, corrupt or rewritten heads
        still fail here; ancestors are proven by commit/history/receipt/changes
        reads and by the background warm an open read schedules.
        """
        signature = _head_signature(path, manifest.head, self._verify_record_bytes)
        key = (str(path), str(manifest.head), signature)
        if signature is not None:
            with self._cache_lock:
                cached = self._current_cache.get(key)
                if cached is not None:
                    self._current_cache.move_to_end(key)
                    return cached
        record = self._record(path, manifest.head)
        if (record.command.commandId != manifest.head or record.snapshot.project.id != manifest.id
                or record.snapshot.project.name != manifest.name):
            raise ProjectError('工程提交身份不一致，原文件已保留。', 409, code='storage_unavailable')
        if record.previousHead is None:
            # A single-commit project's whole history is this record; validate
            # the creation invariants that a full replay would check.
            if record.command.type != 'project.create' or record.snapshot.eventCursor != 1:
                raise ProjectError('工程提交历史与清单不一致，原文件已保留。', 409, code='storage_unavailable')
            validated = True
        else:
            validated = False
        if signature is not None:
            with self._cache_lock:
                self._current_cache[key] = (record, validated)
                self._current_cache.move_to_end(key)
                while len(self._current_cache) > CURRENT_CACHE_ENTRIES:
                    self._current_cache.popitem(last=False)
        return record, validated

    def _current(self, db, project_id, path, manifest):
        """The head commit, reused while its file is untouched.

        Replaying and re-validating the whole chain for every read made opening
        a canvas take about a second. A commit leaves the old files alone and
        moves the head, and an outside rewrite changes the head file's
        signature, so both are noticed without trusting a bare timestamp.
        """
        return self._current_record(db, project_id, path, manifest)[0]

    def _read_snapshot(self, project_id, known_head=None):
        path, manifest = self._published_manifest(project_id)
        while True:
            try:
                record, _ = self._current_record(None, project_id, path, manifest)
                head = record.command.commandId
                if known_head is not None and head == known_head:
                    return head, None
                return head, record.snapshot.model_copy(deep=True)
            except (OSError, ProjectError):
                current = self._published_manifest(project_id)
                if current == (path, manifest):
                    raise
                path, manifest = current

    def snapshot(self, project_id):
        return self._read_snapshot(project_id)[1]

    def snapshot_if_changed(self, project_id, known_head):
        return self._read_snapshot(project_id, known_head)

    def head(self, project_id):
        """The current head commit, cheap enough to gate content-addressed caches.

        It skips the journal recovery that snapshot() runs: a caller only uses
        this to notice that a cached read is stale.
        """
        return self._find(None, project_id)[1].head

    def _read_manifest(self, project_id):
        """Resolve the current head under the catalog lock.

        Commit files are immutable once published, so the chain behind this head
        can be walked without holding the lock: a slow read only delays itself,
        not the saves and status polls that share the catalog.
        """
        with self.local.transaction() as db:
            self._recover()
            return self._find(db, project_id)

    def _load_write_basis(self, path, manifest, command_id, *, with_history):
        signature = _head_signature(path, manifest.head, self._verify_record_bytes)
        if with_history != 'facts':
            records = self._history(path, manifest)
            head = records[0]
            duplicate = next((r for r in records if r.command.commandId == command_id), None)
        else:
            head = self._record(path, manifest.head)
            facts = self._history_facts(path, manifest)
            records = facts
            duplicate = self._record(path, command_id) if any(f.command_id == command_id for f in facts) else None
        return signature, head, records, duplicate

    def _assert_head_signature(self, path, manifest, signature):
        if signature is None or signature != _head_signature(path, manifest.head, self._verify_record_bytes):
            raise ProjectError('工程提交身份不一致，原文件已保留。', 409, code='storage_unavailable')

    @contextmanager
    def _write_basis(self, project_id, command_id, *, with_history, catalog_lock=False):
        if not catalog_lock:
            self._recover_project(project_id)
            path, manifest = self._find(None, project_id)
            self._await_warm(project_id, manifest.head)
            signature, head, records, duplicate = self._load_write_basis(path, manifest, command_id, with_history=with_history)
            self._assert_head_signature(path, manifest, signature)
            yield None, path, manifest, head, records, duplicate
            return
        while True:
            path, manifest = self._read_manifest(project_id)
            self._await_warm(project_id, manifest.head)
            try:
                signature, head, records, duplicate = self._load_write_basis(path, manifest, command_id, with_history=with_history)
            except (OSError, ProjectError):
                if (path, manifest) != self._read_manifest(project_id):
                    continue
                raise
            with self.local.transaction() as db:
                self._recover()
                if (path, manifest) != self._find(db, project_id):
                    continue
                self._assert_head_signature(path, manifest, signature)
                yield db, path, manifest, head, records, duplicate
                return

    def records_with_path(self, project_id):
        """Private commit records plus the resolved project directory for read-only scans."""
        path, manifest = self._published_manifest(project_id)
        return self._read_history_with_path(project_id, path, manifest)

    def records(self, project_id):
        """Private commit records for read-only scans; callers must not mutate them.

        history() deep-copies every snapshot for callers that keep the records
        around. Scans that only count versions or owners would copy hundreds of
        megabytes for long histories, so they read the shared records directly.
        """
        return self.records_with_path(project_id)[0]

    def _read_history_with_path(self, project_id, path, manifest):
        while True:
            self._await_warm(project_id, manifest.head)
            key = (str(path), str(manifest.head))
            leader = False
            with self._warm_lock:
                inflight = self._history_inflight.get(key)
                if inflight is None:
                    inflight = threading.Event()
                    self._history_inflight[key] = inflight
                    leader = True
            if not leader:
                inflight.wait(30)
            try:
                return tuple(self._history(path, manifest)), path
            except (OSError, ProjectError):
                # The immutable files can move together when a project is renamed.
                current = self._published_manifest(project_id)
                if current == (path, manifest):
                    raise
                path, manifest = current
            finally:
                if leader:
                    with self._warm_lock:
                        if self._history_inflight.get(key) is inflight:
                            self._history_inflight.pop(key, None)
                    inflight.set()

    def _read_history(self, project_id, path, manifest):
        return list(self._read_history_with_path(project_id, path, manifest)[0])

    def history(self, project_id):
        records = self.records(project_id)
        # Private records are never mutated. Copy for the public caller after
        # releasing the global lock so large history reads do not block saves.
        return tuple(record.model_copy(deep=True) for record in records)

    def snapshot_with_history_facts(self, project_id):
        """Read the shared head and its compact history from one validated chain."""
        path, manifest = self._published_manifest(project_id)
        while True:
            try:
                self._await_warm(project_id, manifest.head)
                head = self._record(path, manifest.head)
                records = self._history_facts(path, manifest)
                break
            except (OSError, ProjectError):
                current = self._published_manifest(project_id)
                if current == (path, manifest):
                    raise
                path, manifest = current
        return head.snapshot, records, path

    def history_index(self, project_id):
        """Small detached event metadata; toolbar queries need no snapshots."""
        snapshot, records, _ = self.snapshot_with_history_facts(project_id)
        return snapshot.undoClearedThrough, tuple(dict(
            commandId=r.command_id, type=r.command_type, cursor=r.cursor,
            source=r.event_source, targetCommandId=r.target_command_id,
        ) for r in records if r.visible_in_history)

    def receipt(self, project_id, command_id):
        return self.receipt_any(project_id, (command_id,))

    def receipt_any(self, project_id, command_ids):
        by_id = {str(record.command.commandId): record.receipt for record in self.records(project_id)}
        for command_id in command_ids:
            found = by_id.get(str(command_id))
            if found is not None:
                return found.model_copy(deep=True)
        raise ProjectError('没有该命令的已提交回执。', 404, code='missing_receipt')

    def changes(self, project_id, *, after=0, limit=100):
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 200:
            raise ProjectError('变更游标或分页大小无效。')
        # open() may already be proving this head. Joining that warm before the
        # catalog lock keeps a caught-up subscriber from replaying the same
        # chain while the lock is held.
        self._await_current_warm(project_id)
        path, manifest = self._published_manifest(project_id)
        head, validated = self._current_record(None, project_id, path, manifest)
        cursor = head.snapshot.eventCursor
        if after > cursor:
            raise ProjectError('变更游标超出当前工程，请重新读取快照。', 409)
        if after == cursor and validated:
            return dict(events=[], nextCursor=after, currentCursor=cursor, hasMore=False)
        records = self._read_history(project_id, path, manifest)
        cursor = records[0].snapshot.eventCursor
        if after > cursor:
            raise ProjectError('变更游标超出当前工程，请重新读取快照。', 409)
        events = [record.event for record in reversed(records) if record.event and record.event.cursor > after][:limit]
        events = [event.model_copy(deep=True) for event in events]
        return dict(events=events, nextCursor=events[-1].cursor if events else after,
                    currentCursor=cursor, hasMore=bool(events and events[-1].cursor < cursor))
