import json
from uuid import UUID, uuid4

import pytest

from opendirector.domain.memory import (
    MemoryEvidence, MemoryJournalEntry, MemoryRecord, MemoryScope, MemoryState, MemoryCounts,
)
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure import memory_store as memory_store_module
from opendirector.infrastructure.memory_store import MemoryCorrupt, MemoryStore, _jsonl_lines
from opendirector.agent.memory import fold, record_counts


pytestmark = pytest.mark.cpu


def record(seq, record_uuid, status='active', kind='fact', text='note'):
    return MemoryRecord(
        seq=seq,
        id=record_uuid,
        projectId=UUID('11111111-1111-1111-1111-111111111111'),
        kind=kind,
        status=status,
        scope=MemoryScope(),
        subject=f'subject-{record_uuid}',
        text=text,
        summary=text,
        evidence=(MemoryEvidence(
            turnId=UUID('22222222-2222-2222-2222-222222222222'),
            conversationId=UUID('33333333-3333-3333-3333-333333333333'),
            configFingerprint='sha256:' + 'a' * 64,
            source='remember',
        ),),
        confidence=0.5,
        source='test',
        createdAt='2026-01-01T00:00:00Z',
        updatedAt='2026-01-01T00:00:00Z',
    )


def journal_entry(seq, conversation_id):
    return MemoryJournalEntry(
        id=uuid4(),
        seq=seq,
        at='2026-01-01T00:00:00Z',
        conversationId=conversation_id,
        turnId=uuid4(),
        status='complete',
    )


def test_reads_never_create_memory_directory(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    assert not store.exists()
    assert store.read_versions() == ([], False)
    assert store.read_state() is None
    assert store.read_journal(uuid4()) == ([], False)
    assert not (root / 'memory').exists()


def test_append_record_versions_fold_and_reject_corrupt_lines(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    identity = UUID('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa')
    first = record(1, identity, text='first')
    second = record(2, identity, status='superseded', text='first')
    store.append_record(first)
    store.append_record(second)
    versions = store.read_versions()[0]
    assert [item.seq for item in versions] == [1, 2]
    folded = fold(versions)
    assert folded.seq == 2
    assert folded.records[str(identity)].status == 'superseded'
    with store.records_path.open('a', encoding='utf-8') as stream:
        stream.write('{"v":1,"seq":3')
    versions, corrupt_tail = store.read_versions()
    assert corrupt_tail is True
    assert [item.seq for item in versions] == [1, 2]
    store.replace_records([first])
    assert store.read_versions() == ([first], False)
    with store.records_path.open('a', encoding='utf-8') as stream:
        stream.write('\n{"v":2,"seq":9}\n{}\n')
    with pytest.raises(MemoryCorrupt):
        store.read_versions()


def test_unknown_record_schema_and_mid_file_corruption_raise(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.ensure()
    store.records_path.write_text('{"v":2,"seq":1}\n', encoding='utf-8')
    with pytest.raises(MemoryCorrupt):
        store.read_versions()
    store.records_path.write_text('not-json\n{"v":1}\n', encoding='utf-8')
    with pytest.raises(MemoryCorrupt):
        store.read_versions()


def test_compaction_keeps_latest_versions_and_tombstones(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    first_id, second_id = uuid4(), uuid4()
    versions = [
        record(1, first_id, text='one'),
        record(2, first_id, status='superseded', text='one'),
        record(3, first_id, status='tombstone', text='one'),
        record(4, second_id, status='candidate', text='two'),
        record(5, second_id, status='active', text='two'),
        record(6, second_id, status='suppressed', text='two'),
        record(7, second_id, status='suppressed', text='two'),
    ]
    store.replace_records(versions)
    kept = store.compact_records(versions, fold(versions).records)
    assert [(item.id, item.seq, item.status) for item in kept] == [
        (first_id, 3, 'tombstone'),
        (second_id, 6, 'suppressed'),
        (second_id, 7, 'suppressed'),
    ]
    assert store.read_versions()[0] == kept


def test_append_jsonl_atomic_write_and_link_rejection(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    path = root / 'items.jsonl'
    store = MemoryStore(root)
    store.ensure()
    store.records_path.write_text('', encoding='utf-8')
    from opendirector.infrastructure.local_projects import append_jsonl, write_jsonl
    append_jsonl(path, {'text': '中文', 'n': 1})
    append_jsonl(path, {'text': 'two', 'n': 2})
    assert [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] == [
        {'text': '中文', 'n': 1}, {'text': 'two', 'n': 2},
    ]
    write_jsonl(path, [{'n': 3}])
    assert path.read_text(encoding='utf-8') == '{"n": 3}\n'
    assert list(root.glob('.opendirector-*.tmp')) == []
    target = root / 'target.jsonl'
    target.write_text('{}\n', encoding='utf-8')
    link = root / 'link.jsonl'
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip('the platform does not create symbolic links for this user')
    with pytest.raises(ProjectError):
        append_jsonl(link, {'n': 1})
    with pytest.raises(ProjectError):
        write_jsonl(link, [{'n': 1}])
    assert target.read_text(encoding='utf-8') == '{}\n'


def test_store_rejects_symlinked_memory_files_and_directory(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    outside = tmp_path / 'outside.jsonl'
    outside.write_text('', encoding='utf-8')
    memory = root / 'memory'
    memory.mkdir()
    store = MemoryStore(root)
    store.ensure()
    link = memory / 'records.jsonl'
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip('the platform does not create symbolic links for this user')
    with pytest.raises(ProjectError):
        store.read_versions()
    with pytest.raises(ProjectError):
        store.append_record(record(1, uuid4()))
    linked_root = tmp_path / 'linked-project'
    linked_root.mkdir()
    try:
        (linked_root / 'memory').symlink_to(tmp_path / 'outside-memory', target_is_directory=True)
    except OSError:
        pytest.skip('the platform does not create symbolic links for this user')
    with pytest.raises(ProjectError):
        MemoryStore(linked_root)


def test_append_journal_entry_compacts_by_count_and_bytes(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    conversation_id = uuid4()
    monkeypatch.setattr(memory_store_module, 'JOURNAL_MAX_ENTRIES', 3)
    monkeypatch.setattr(memory_store_module, 'JOURNAL_MAX_BYTES', 100000)
    for seq in range(1, 6):
        store.append_journal_entry(conversation_id, journal_entry(seq, conversation_id))
    entries, corrupt = store.read_journal(conversation_id)
    assert not corrupt
    assert [item.seq for item in entries] == [3, 4, 5]
    monkeypatch.setattr(memory_store_module, 'JOURNAL_MAX_ENTRIES', 100)
    monkeypatch.setattr(memory_store_module, 'JOURNAL_MAX_BYTES', 1)
    store.append_journal_entry(conversation_id, journal_entry(6, conversation_id))
    entries, corrupt = store.read_journal(conversation_id)
    assert not corrupt
    assert [item.seq for item in entries] == [6]
    assert list(store.journal_directory.glob('.opendirector-*.tmp')) == []
    assert store.delete_journal(conversation_id) is True
    assert store.delete_journal(conversation_id) is False


def test_read_state_rejects_unknown_or_damaged_state(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.ensure()
    store.state_path.write_text('{"v":2,"seq":1}', encoding='utf-8')
    assert store.read_state() is None
    store.state_path.write_text('{broken', encoding='utf-8')
    assert store.read_state() is None
    state = MemoryState(seq=2, version='sha256:' + 'b' * 64, counts=MemoryCounts(active=1))
    store.write_state(state)
    assert store.read_state() == state
    assert list(store.directory.glob('.opendirector-*.tmp')) == []


def test_events_trim_to_bounded_tail(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.ensure()
    monkeypatch.setattr(memory_store_module, 'EVENTS_MAX_BYTES', 200)
    monkeypatch.setattr(memory_store_module, 'EVENTS_KEEP_ENTRIES', 3)
    for index in range(6):
        store.append_event({'type': 'event', 'n': index, 'payload': 'x' * 40})
    lines = [json.loads(line) for line in store.events_path.read_text(encoding='utf-8').splitlines()]
    assert 1 <= len(lines) <= 3
    assert lines[-1]['n'] == 5
    assert store.events_path.stat().st_size <= 200


def test_jsonl_records_preserve_unicode_line_separators_across_reopen(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    text = 'first second third第四'
    identity = UUID('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa')
    store.append_record(record(1, identity, text=text))
    conversation_id = uuid4()
    monkeypatch.setattr(memory_store_module, 'JOURNAL_MAX_ENTRIES', 1)
    store.append_journal_entry(conversation_id, journal_entry(1, conversation_id))
    entry = journal_entry(2, conversation_id).model_copy(update={'preferences': {'note': text}})
    store.append_journal_entry(conversation_id, entry)
    monkeypatch.setattr(memory_store_module, 'EVENTS_MAX_BYTES', 180)
    monkeypatch.setattr(memory_store_module, 'EVENTS_KEEP_ENTRIES', 2)
    for index in range(4):
        store.append_event({'type': 'event', 'n': index, 'text': text})
    reopened = MemoryStore(root)
    versions, corrupt = reopened.read_versions()
    assert not corrupt and len(versions) == 1 and versions[0].text == text
    entries, journal_corrupt = reopened.read_journal(conversation_id)
    assert not journal_corrupt and [item.seq for item in entries] == [2]
    assert entries[0].preferences == {'note': text}
    events = [json.loads(line) for line in _jsonl_lines(reopened.events_path.read_text(encoding='utf-8')) if line]
    assert events[-1]['text'] == text
    assert len(events) <= 2


def test_append_journal_entry_rewrites_a_corrupt_tail(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    conversation_id = uuid4()
    store.append_journal_entry(conversation_id, journal_entry(1, conversation_id))
    path = store.journal_path(conversation_id)
    with path.open('a', encoding='utf-8') as stream:
        stream.write('{"v":1,"seq":')
    entries, corrupt = store.read_journal(conversation_id)
    assert corrupt and [item.seq for item in entries] == [1]
    store.append_journal_entry(conversation_id, journal_entry(2, conversation_id))
    reopened = MemoryStore(root)
    entries, corrupt = reopened.read_journal(conversation_id)
    assert not corrupt and [item.seq for item in entries] == [1, 2]
    raw_lines = _jsonl_lines(path.read_text(encoding='utf-8'))
    assert all(json.loads(line) for line in raw_lines if line.strip())


def test_append_jsonl_family_preserves_a_line_without_trailing_newline(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    conversation_id = uuid4()
    store.append_journal_entry(conversation_id, journal_entry(1, conversation_id))
    journal_path = store.journal_path(conversation_id)
    journal_path.write_text(journal_path.read_text(encoding='utf-8').rstrip('\n'), encoding='utf-8')
    entries, corrupt = store.read_journal(conversation_id)
    assert not corrupt and [item.seq for item in entries] == [1]
    store.append_journal_entry(conversation_id, journal_entry(2, conversation_id))
    reopened = MemoryStore(root)
    entries, corrupt = reopened.read_journal(conversation_id)
    assert not corrupt and [item.seq for item in entries] == [1, 2]

    first_id, second_id = uuid4(), uuid4()
    store.append_record(record(1, first_id))
    store.records_path.write_text(store.records_path.read_text(encoding='utf-8').rstrip('\n'),
                                  encoding='utf-8')
    store.append_record(record(2, second_id))
    versions, corrupt = reopened.read_versions()
    assert not corrupt and [(item.seq, item.id) for item in versions] == [
        (1, first_id), (2, second_id),
    ]


def test_journal_path_requires_valid_conversation_id(tmp_path):
    store = MemoryStore(tmp_path)
    with pytest.raises(ValueError):
        store.journal_path('../escape')


def test_record_counts_tracks_statuses():
    first, second = uuid4(), uuid4()
    index = fold([
        record(1, first, status='active'),
        record(2, first, status='tombstone'),
        record(3, second, status='candidate'),
    ])
    counts = record_counts(index)
    assert counts.model_dump() == {
        'active': 0, 'candidate': 1, 'superseded': 0, 'suppressed': 0, 'tombstone': 1,
    }
