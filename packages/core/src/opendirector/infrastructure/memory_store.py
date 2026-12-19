from __future__ import annotations

import json
import os
from pathlib import Path
import stat
from uuid import UUID

from filelock import FileLock
from pydantic import ValidationError

from opendirector.domain.memory import MemoryJournalEntry, MemoryRecord, MemoryState
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_records import durable_json
from opendirector.infrastructure.directories import directory, sync_directory
from opendirector.infrastructure.local_projects import append_jsonl, child, write_jsonl


JOURNAL_MAX_ENTRIES = 200
JOURNAL_MAX_BYTES = 512 * 1024
EVENTS_MAX_BYTES = 1024 * 1024
EVENTS_KEEP_ENTRIES = 500


class MemoryCorrupt(Exception):
    pass


def _jsonl_lines(raw: str) -> list[str]:
    return raw.split('\n')


class MemoryStore:
    def __init__(self, root: Path):
        self.root = Path(os.path.abspath(root))
        self.directory = child(self.root, 'memory')
        self.journal_directory = child(self.directory, 'journal')
        self.records_path = child(self.directory, 'records.jsonl')
        self.state_path = child(self.directory, 'state.json')
        self.events_path = child(self.directory, 'events.jsonl')
        self.lock_path = child(self.directory, '.lock')
        self.lock = FileLock(self.lock_path, timeout=15)
        self._cache: tuple[tuple[int, int], list[MemoryRecord], bool] | None = None

    def exists(self) -> bool:
        return self.directory.is_dir() and not self.directory.is_symlink()

    def ensure(self) -> None:
        directory(self.directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        directory(self.directory)
        directory(self.journal_directory)
        self.journal_directory.mkdir(exist_ok=True)
        directory(self.journal_directory)

    def journal_path(self, conversation_id: UUID | str) -> Path:
        return child(self.journal_directory, f'{UUID(str(conversation_id))}.jsonl')

    @staticmethod
    def _parse_records(raw: str) -> tuple[list[MemoryRecord], bool]:
        lines = _jsonl_lines(raw)
        nonempty = [index for index, line in enumerate(lines) if line.strip()]
        last = nonempty[-1] if nonempty else None
        versions: list[MemoryRecord] = []
        corrupt_tail = False
        for index, line in enumerate(lines):
            if not line.strip():
                continue
            tail = index == last
            try:
                value = json.loads(line)
            except json.JSONDecodeError as error:
                if tail:
                    corrupt_tail = True
                    break
                raise MemoryCorrupt('records.jsonl contains an unreadable line') from error
            if not isinstance(value, dict) or value.get('v') != 1:
                raise MemoryCorrupt('records.jsonl uses an unknown schema')
            try:
                versions.append(MemoryRecord.model_validate(value))
            except ValidationError as error:
                if tail:
                    corrupt_tail = True
                    break
                raise MemoryCorrupt('records.jsonl contains an invalid record') from error
        return versions, corrupt_tail

    def read_versions(self) -> tuple[list[MemoryRecord], bool]:
        if not self.exists():
            return [], False
        if self.records_path.is_symlink():
            raise ProjectError('不能读取符号链接记忆文件。', 409)
        try:
            info = self.records_path.stat()
        except FileNotFoundError:
            return [], False
        if not stat.S_ISREG(info.st_mode):
            raise ProjectError('记忆文件必须是常规文件。', 409)
        signature = (info.st_size, info.st_mtime_ns)
        if self._cache is not None and self._cache[0] == signature:
            return list(self._cache[1]), self._cache[2]
        try:
            raw = self.records_path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return [], False
        versions, corrupt_tail = self._parse_records(raw)
        self._cache = (signature, versions, corrupt_tail)
        return list(versions), corrupt_tail

    def read_state(self) -> MemoryState | None:
        if not self.exists() or not self.state_path.exists():
            return None
        if self.state_path.is_symlink():
            return None
        try:
            raw = self.state_path.read_text(encoding='utf-8')
            value = json.loads(raw)
            if not isinstance(value, dict) or value.get('v') != 1:
                return None
            return MemoryState.model_validate(value)
        except (OSError, ValueError, ValidationError):
            return None

    def read_journal(self, conversation_id: UUID | str) -> tuple[list[MemoryJournalEntry], bool]:
        if not self.exists():
            return [], False
        path = self.journal_path(conversation_id)
        if not path.is_file():
            return [], False
        raw = path.read_text(encoding='utf-8')
        lines = _jsonl_lines(raw)
        nonempty = [index for index, line in enumerate(lines) if line.strip()]
        last = nonempty[-1] if nonempty else None
        entries: list[MemoryJournalEntry] = []
        corrupt_tail = False
        for index, line in enumerate(lines):
            if not line.strip():
                continue
            tail = index == last
            try:
                value = json.loads(line)
            except json.JSONDecodeError as error:
                if tail:
                    corrupt_tail = True
                    break
                raise MemoryCorrupt('journal contains an unreadable line') from error
            if not isinstance(value, dict) or value.get('v') != 1:
                raise MemoryCorrupt('journal uses an unknown schema')
            try:
                entries.append(MemoryJournalEntry.model_validate(value))
            except ValidationError as error:
                if tail:
                    corrupt_tail = True
                    break
                raise MemoryCorrupt('journal contains an invalid entry') from error
        return entries, corrupt_tail

    def append_record(self, record: MemoryRecord) -> None:
        self.ensure()
        append_jsonl(self.records_path, record.model_dump(mode='json'))
        if self._cache is not None:
            try:
                info = self.records_path.stat()
                self._cache = ((info.st_size, info.st_mtime_ns), [*self._cache[1], record], False)
            except OSError:
                self._cache = None

    def replace_records(self, versions: list[MemoryRecord]) -> None:
        self.ensure()
        write_jsonl(self.records_path, [item.model_dump(mode='json') for item in versions])
        sync_directory(self.records_path.parent)
        self._cache = None

    def records_bytes(self) -> int:
        try:
            return self.records_path.stat().st_size
        except OSError:
            return 0

    def compact_records(self, versions: list[MemoryRecord], latest: dict[str, MemoryRecord]) -> list[MemoryRecord]:
        latest_seq = {key: item.seq for key, item in latest.items()}
        selected = {
            (str(item.id), item.seq): item
            for item in versions
            if item.status in {'tombstone', 'suppressed'} or latest_seq.get(str(item.id)) == item.seq
        }
        kept = sorted(selected.values(), key=lambda item: (item.seq, str(item.id)))
        self.replace_records(kept)
        return kept

    def append_journal_entry(self, conversation_id: UUID | str, entry: MemoryJournalEntry) -> None:
        self.ensure()
        path = self.journal_path(conversation_id)
        if path.is_symlink():
            raise ProjectError('不能写入符号链接记忆文件。', 409)
        entries, corrupt_tail = self.read_journal(conversation_id)
        all_entries = [*entries, entry]
        sizes = [len((json.dumps(item.model_dump(mode='json'), ensure_ascii=False) + '\n').encode('utf-8')) for item in all_entries]
        if not corrupt_tail and len(all_entries) <= JOURNAL_MAX_ENTRIES and sum(sizes) <= JOURNAL_MAX_BYTES:
            append_jsonl(path, entry.model_dump(mode='json'))
            return
        keep: list[MemoryJournalEntry] = []
        used = 0
        for item, size in reversed(list(zip(all_entries, sizes))):
            if keep and (len(keep) >= JOURNAL_MAX_ENTRIES or used + size > JOURNAL_MAX_BYTES):
                break
            keep.append(item)
            used += size
        keep.reverse()
        write_jsonl(path, [item.model_dump(mode='json') for item in keep])
        sync_directory(path.parent)

    def delete_journal(self, conversation_id: UUID | str) -> bool:
        if not self.exists():
            return False
        path = self.journal_path(conversation_id)
        if path.is_symlink():
            raise ProjectError('不能删除符号链接记忆文件。', 409)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        sync_directory(path.parent)
        return True

    def write_state(self, state: MemoryState) -> None:
        self.ensure()
        durable_json(self.state_path, state.model_dump(mode='json'))

    def append_event(self, event: dict) -> None:
        self.ensure()
        append_jsonl(self.events_path, event, sync=False)
        try:
            size = self.events_path.stat().st_size
        except OSError:
            return
        if size <= EVENTS_MAX_BYTES:
            return
        raw = self.events_path.read_text(encoding='utf-8')
        parsed = []
        for line in _jsonl_lines(raw):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                parsed.append(value)
        keep: list[dict] = []
        used = 0
        for value in reversed(parsed):
            size = len((json.dumps(value, ensure_ascii=False) + '\n').encode('utf-8'))
            if keep and (len(keep) >= EVENTS_KEEP_ENTRIES or used + size > EVENTS_MAX_BYTES):
                break
            keep.append(value)
            used += size
        keep.reverse()
        write_jsonl(self.events_path, keep)
        sync_directory(self.events_path.parent)
