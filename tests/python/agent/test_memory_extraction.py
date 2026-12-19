import json
import threading
import time
from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5

import pytest

from opendirector.agent import memory as agent_memory
from opendirector.agent.decisions import (
    AnswerItemInput, AskUserInput, DecisionAnswerSubmit, DecisionStore,
)
from opendirector.agent.memory import (
    MemoryDraft, MemoryIndex, MemoryTurnInput, config_mismatch, extract_turn, fold,
    memory_version, promote, reconcile_assets, record_validity, record_turn,
    transition_record,
)
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.memory import (
    MemoryEvidence, MemoryRecord, MemoryScope, config_fingerprint, content_hash,
    journal_id, record_id,
)
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.memory_store import MemoryStore


pytestmark = pytest.mark.cpu

PROJECT = UUID('11111111-1111-1111-1111-111111111111')
CONVERSATION = UUID('22222222-2222-2222-2222-222222222222')
TURN = UUID('33333333-3333-3333-3333-333333333333')
FINGERPRINT = 'sha256:' + 'a' * 64
OTHER_FINGERPRINT = 'sha256:' + 'b' * 64


def asset(asset_id, fingerprint='sha256:' + 'f' * 64, revision=1, kind='image', name='shot.png'):
    return SimpleNamespace(
        id=asset_id, revision=revision, fingerprint=fingerprint, kind=kind, name=name,
    )


def snapshot(*assets):
    return SimpleNamespace(assets=list(assets))


def inputs(**overrides):
    values = {
        'project_id': PROJECT,
        'conversation_id': CONVERSATION,
        'turn_id': TURN,
        'message': {'id': str(TURN), 'role': 'user', 'text': 'make it'},
        'reply': {'status': 'complete', 'text': 'done'},
        'preferences': {},
        'published_assets': (),
        'decisions': (),
        'snapshot': snapshot(),
        'config_fingerprint': FINGERPRINT,
    }
    values.update(overrides)
    return MemoryTurnInput(**values)


def test_identities_and_config_fingerprint_are_deterministic():
    assert content_hash('  Hello\tWorld ') == content_hash('hello world')
    assert record_id(PROJECT, 'fact', 'remember', ' keep ') == record_id(PROJECT, 'fact', 'remember', 'keep')
    assert journal_id(TURN, 'turn', 'turn', 1, 'x') == journal_id(TURN, 'turn', 'turn', 1, 'x')
    assert journal_id(TURN, 'turn', 'turn', 2, 'x') != journal_id(TURN, 'turn', 'turn', 1, 'x')
    first = config_fingerprint(
        runtime='default', model_config_id='cfg', model_id='m', provider_id='p', protocol='openai',
        input_modalities=('text', 'image'), skills_digest='sha256:' + '1' * 64,
    )
    second = config_fingerprint(
        runtime='default', model_config_id='cfg', model_id='m', provider_id='p', protocol='openai',
        input_modalities=('image', 'text'), skills_digest='sha256:' + '1' * 64,
    )
    changed = config_fingerprint(
        runtime='default', model_config_id='cfg', model_id='other', provider_id='p', protocol='openai',
        input_modalities=('text', 'image'), skills_digest='sha256:' + '1' * 64,
    )
    assert first == second
    assert first.startswith('sha256:') and len(first) == 71
    assert first != changed


def test_memory_mode_env_switch(monkeypatch):
    monkeypatch.delenv('OPENDIRECTOR_MEMORY', raising=False)
    assert agent_memory.memory_mode() == 'off'
    for value, expected in [('shadow', 'shadow'), (' AUTO ', 'auto'), ('off', 'off'), ('bad', 'off')]:
        monkeypatch.setenv('OPENDIRECTOR_MEMORY', value)
        assert agent_memory.memory_mode() == expected


def test_extract_turn_consumes_complete_turn_signals_only():
    asset_id = uuid4()
    published = {'id': str(asset_id), 'name': 'shot.png', 'fingerprint': 'sha256:' + 'f' * 64}
    decision = {
        'requestId': 'req-1',
        'questions': [{'id': 'duration', 'question': 'Duration?'}],
        'answers': [{'questionId': 'duration', 'selectedLabels': ['8s']}],
    }
    drafts = extract_turn(inputs(
        message={'id': str(TURN), 'role': 'user', 'text': 'Remember: keep 16:9', 'revisionOf': str(uuid4())},
        preferences={'image': {'modelConfigId': 'model-config-1', 'modelName': 'Model X'}},
        published_assets=(published,),
        decisions=(decision,),
        snapshot=snapshot(asset(asset_id)),
    ))
    kinds = [(draft.kind, draft.subject, draft.status) for draft in drafts]
    assert ('preference', 'model.image', 'active') in kinds
    assert ('fact', f'asset.{asset_id}', 'active') in kinds
    assert ('decision', 'decision.req-1', 'active') in kinds
    assert ('correction', 'revision', 'candidate') in kinds
    assert ('fact', 'remember', 'candidate') in kinds
    assert len(kinds) == 5
    published_draft = next(draft for draft in drafts if draft.subject == f'asset.{asset_id}')
    ref = published_draft.evidence.assetRef
    assert (ref.assetId, ref.revision, ref.kind) == (asset_id, 1, 'image')
    assert 'base64' not in published_draft.text and published_draft.evidence.assetName == 'shot.png'
    remember = next(draft for draft in drafts if draft.subject == 'remember')
    assert remember.text == 'keep 16:9'
    assert remember.source == 'deterministic:v1:remember'
    correction = next(draft for draft in drafts if draft.subject == 'revision')
    assert correction.source == 'deterministic:v1:revision'


def test_extract_turn_reads_text_parts_from_structured_content():
    message = {
        'id': str(TURN), 'role': 'user', 'text': '记住：wide shots',
        'content': [
            {'type': 'reference', 'sourceRole': 'subject'},
            {'type': 'text', 'text': '记住：wide shots'},
        ],
    }
    drafts = extract_turn(inputs(message=message))
    assert [(draft.kind, draft.subject, draft.text) for draft in drafts] == [
        ('fact', 'remember', 'wide shots'),
    ]
    revision = {
        'id': str(uuid4()), 'role': 'user', 'text': 'use 24 fps',
        'content': [{'type': 'text', 'text': 'use 24 fps'}],
        'revisionOf': str(TURN),
    }
    corrections = extract_turn(inputs(turn_id=uuid4(), message=revision))
    assert [(draft.kind, draft.subject, draft.text) for draft in corrections] == [
        ('correction', 'revision', 'use 24 fps'),
    ]


def test_extract_turn_skips_non_complete_and_non_trigger_text():
    interrupted = extract_turn(inputs(
        reply={'status': 'interrupted'},
        message={'id': str(TURN), 'role': 'user', 'text': '记住：这一个不抽取'},
        preferences={'image': {'modelId': 'm'}},
    ))
    assert interrupted == []
    plain = extract_turn(inputs(message={'id': str(TURN), 'role': 'user', 'text': 'please remember this later'}))
    assert plain == []
    english = extract_turn(inputs(message={'id': str(TURN), 'role': 'user', 'text': 'remember: use warm light'}))
    assert [draft.subject for draft in english] == ['remember']
    english_negative = extract_turn(inputs(message={'id': str(TURN), 'role': 'user', 'text': 'remembering things'}))
    assert english_negative == []


def test_extract_turn_requires_published_asset_in_snapshot():
    asset_id = uuid4()
    drafts = extract_turn(inputs(
        published_assets=({'id': str(asset_id), 'name': 'shot.png'},),
        snapshot=snapshot(),
    ))
    assert drafts == []


def test_promote_deduplicates_and_supersedes_preferences():
    initial = extract_turn(inputs(
        preferences={'image': {'modelConfigId': 'cfg-a', 'modelName': 'A'}},
    ))
    index = fold([])
    first_versions = promote(initial, index, config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:00Z')
    assert len(first_versions) == 1
    index = fold(first_versions)
    assert len(index.records) == 1
    repeated_same_turn = promote(initial, index, config_fingerprint=FINGERPRINT, now='2026-01-01T00:01:00Z')
    assert repeated_same_turn == []
    changed = extract_turn(inputs(
        turn_id=uuid4(), preferences={'image': {'modelConfigId': 'cfg-b', 'modelName': 'B'}},
    ))
    second_versions = promote(changed, index, config_fingerprint=FINGERPRINT, now='2026-01-01T00:02:00Z')
    assert sorted((item.status for item in second_versions)) == ['active', 'superseded']
    index = fold([*first_versions, *second_versions])
    preferences = [item for item in index.records.values() if item.kind == 'preference']
    assert sorted(item.status for item in preferences) == ['active', 'superseded']
    assert [item.status for item in preferences if item.status == 'active'] == ['active']
    active = next(item for item in preferences if item.status == 'active')
    assert active.text.endswith('B') and active.seq == 3
    superseded = next(item for item in index.records.values() if item.kind == 'preference' and item.id != active.id)
    assert superseded.supersedes is None
    assert active.supersedes is None


def test_repeated_inputs_append_evidence_without_duplicate_active_records():
    draft = extract_turn(inputs(message={'id': str(TURN), 'role': 'user', 'text': '记住：wide shots'}))[0]
    first = promote([draft], fold([]), config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:00Z')
    index = fold(first)
    second_turn = inputs(turn_id=uuid4(), message={
        'id': str(uuid4()), 'role': 'user', 'text': 'Remember: wide shots',
    })
    second_draft = extract_turn(second_turn)[0]
    assert second_draft.evidence.turnId != draft.evidence.turnId
    updated = promote([second_draft], index, config_fingerprint=FINGERPRINT, now='2026-01-01T00:02:00Z')
    assert len(updated) == 1
    index = fold([*first, *updated])
    assert len(index.records) == 1
    record = next(iter(index.records.values()))
    assert record.status == 'candidate'
    assert len(record.evidence) == 2
    assert record.confidence > 0.5


def test_revision_candidate_promotes_after_two_distinct_turns():
    message = {'id': str(TURN), 'role': 'user', 'text': 'use 24 fps', 'revisionOf': str(uuid4())}
    first_draft = extract_turn(inputs(message=message))[0]
    first = promote([first_draft], fold([]), config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:00Z')
    assert first[0].status == 'candidate'
    same_turn = promote([first_draft], fold(first), config_fingerprint=FINGERPRINT, now='2026-01-01T00:01:00Z')
    assert same_turn == []
    second_inputs = inputs(
        turn_id=uuid4(),
        message={'id': str(uuid4()), 'role': 'user', 'text': 'use 24 fps', 'revisionOf': str(uuid4())},
    )
    second_draft = extract_turn(second_inputs)[0]
    promoted = promote([second_draft], fold(first), config_fingerprint=FINGERPRINT, now='2026-01-01T00:02:00Z')
    assert promoted[-1].status == 'active'
    assert len(promoted[-1].evidence) == 2


def test_config_change_downgrades_active_records_and_stays_read_only_on_read():
    draft = extract_turn(inputs(message={'id': str(TURN), 'role': 'user', 'text': '记住：16:9'}))[0]
    first = promote([draft], fold([]), config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:00Z')
    record = first[0].model_copy(update={'status': 'active'})
    versions = [record]
    index = fold(versions)
    assert record.evidence[-1].configFingerprint == FINGERPRINT
    assert config_mismatch(record, OTHER_FINGERPRINT) is True
    assert config_mismatch(record, FINGERPRINT) is False
    assert config_mismatch(record, None) is False
    downgraded = promote([], index, config_fingerprint=OTHER_FINGERPRINT, now='2026-01-01T00:03:00Z')
    assert len(downgraded) == 1
    assert downgraded[0].status == 'candidate'
    assert downgraded[0].evidence == record.evidence
    assert downgraded[0].id == record.id and downgraded[0].seq == record.seq + 1
    folded = fold([*versions, *downgraded])
    assert folded.records[str(record.id)].status == 'candidate'
    assert memory_version(folded) != memory_version(index)


def test_tombstone_and_suppressed_records_do_not_resurrect():
    draft = extract_turn(inputs(message={'id': str(TURN), 'role': 'user', 'text': '记住：keep'}))[0]
    first = promote([draft], fold([]), config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:00Z')
    for status in ('tombstone', 'suppressed'):
        dead = first[0].model_copy(update={'seq': 2, 'status': status})
        index = fold([*first, dead])
        assert promote([draft], index, config_fingerprint=FINGERPRINT, now='2026-01-01T00:02:00Z') == []


def test_asset_reconciliation_and_read_time_validity():
    asset_id = uuid4()
    published = {'id': str(asset_id), 'name': 'shot.png'}
    first_input = inputs(
        message={'id': str(TURN), 'role': 'user', 'text': 'publish'},
        published_assets=(published,),
        snapshot=snapshot(asset(asset_id, revision=1)),
    )
    drafts = extract_turn(first_input)
    versions = promote(drafts, fold([]), config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:00Z')
    index = fold(versions)
    record = versions[0]
    assert record_validity(record, agent_memory.asset_entries(snapshot(asset(asset_id, revision=1)))) == 'current'
    assert record_validity(record, agent_memory.asset_entries(
        snapshot(asset(asset_id, revision=2, fingerprint='sha256:' + 'e' * 64)))) == 'stale'
    assert record_validity(record, agent_memory.asset_entries(snapshot())) == 'missing'
    reconciled = reconcile_assets(index, agent_memory.asset_entries(snapshot(asset(asset_id))), now='2026-01-01T00:02:00Z')
    assert reconciled == []
    missing = reconcile_assets(index, agent_memory.asset_entries(snapshot()), now='2026-01-01T00:02:00Z')
    assert len(missing) == 1
    assert missing[0].status == 'tombstone' and missing[0].tombstonedAt == '2026-01-01T00:02:00Z'
    assert reconcile_assets(fold([*versions, *missing]), {}, now='2026-01-01T00:03:00Z') == []


def test_record_turn_writes_journal_state_and_events_without_creating_duplicates(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    common = {
        'project_id': PROJECT,
        'conversation_id': CONVERSATION,
        'message': {'id': str(TURN), 'role': 'user', 'text': '记住：keep'},
        'reply': {'status': 'complete', 'text': 'done'},
        'preferences': {'image': {'modelConfigId': 'cfg', 'modelName': 'M'}},
        'published_assets': (),
        'decisions': (),
        'snapshot': snapshot(),
        'config_fingerprint': FINGERPRINT,
    }
    result = record_turn(store, turn_id=TURN, now='2026-01-01T00:00:00Z', **common)
    assert result['records'] == 2
    assert result['journalSeq'] == 1
    state = store.read_state()
    assert state.seq == 2 and state.counts.active == 1 and state.counts.candidate == 1
    assert state.conversations[str(CONVERSATION)].journalEvents == 1
    assert state.configFingerprint == FINGERPRINT
    assert state.version == result['version']
    journal, corrupt = store.read_journal(CONVERSATION)
    assert not corrupt and len(journal) == 1 and journal[0].seq == 1
    assert len(store.read_versions()[0]) == 2
    repeat = record_turn(store, turn_id=TURN, now='2026-01-01T00:01:00Z', **common)
    assert repeat['records'] == 0
    assert len(store.read_versions()[0]) == 2
    interrupted = record_turn(
        store, turn_id=uuid4(), now='2026-01-01T00:02:00Z',
        **{**common, 'message': {'id': str(uuid4()), 'role': 'user', 'text': '记住：not complete'},
           'reply': {'status': 'interrupted', 'text': 'partial'}},
    )
    assert interrupted['records'] == 0
    journal, _ = store.read_journal(CONVERSATION)
    assert [entry.status for entry in journal] == ['complete', 'complete', 'interrupted']
    events = [json.loads(line) for line in store.events_path.read_text(encoding='utf-8').splitlines()]
    assert [event['type'] for event in events] == ['extract', 'extract', 'extract']


def test_record_turn_stops_before_writing_when_deadline_expires_inside_the_worker(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    original = agent_memory.extract_turn

    def slow_extract(turn_inputs):
        time.sleep(0.1)
        return original(turn_inputs)

    monkeypatch.setattr(agent_memory, 'extract_turn', slow_extract)
    deadline = time.monotonic() + 0.04
    with pytest.raises(TimeoutError):
        record_turn(
            store,
            project_id=PROJECT,
            conversation_id=CONVERSATION,
            turn_id=TURN,
            message={'id': str(TURN), 'role': 'user', 'text': '记住：late'},
            reply={'status': 'complete', 'text': 'done'},
            snapshot=snapshot(),
            config_fingerprint=FINGERPRINT,
            deadline=deadline,
        )
    assert not store.records_path.exists()
    assert not store.state_path.exists()
    assert store.read_journal(CONVERSATION) == ([], False)
    assert not store.events_path.exists()


def test_record_turn_checks_deadline_before_each_record_append(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.replace_records([])
    cancel = threading.Event()
    original_append = store.append_record
    appended = []

    def append_then_cancel(record):
        original_append(record)
        appended.append(record)
        cancel.set()

    monkeypatch.setattr(store, 'append_record', append_then_cancel)
    with pytest.raises(TimeoutError):
        record_turn(
            store,
            project_id=PROJECT,
            conversation_id=CONVERSATION,
            turn_id=TURN,
            message={'id': str(TURN), 'role': 'user', 'text': 'Remember: keep 16:9'},
            reply={'status': 'complete', 'text': 'done'},
            preferences={'image': {'modelConfigId': 'model-config-1', 'modelName': 'Model X'}},
            snapshot=snapshot(),
            config_fingerprint=FINGERPRINT,
            cancel=cancel,
            deadline=time.monotonic() + 5,
            now='2026-01-01T00:00:00Z',
        )
    assert len(appended) == 1
    assert len(store.read_versions()[0]) == 1
    assert not store.state_path.exists()
    assert store.read_journal(CONVERSATION) == ([], False)


def test_record_turn_recovers_journal_sequence_after_timeout_following_journal_append(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    common = {
        'project_id': PROJECT,
        'conversation_id': CONVERSATION,
        'message': {'id': str(TURN), 'role': 'user', 'text': 'first'},
        'reply': {'status': 'complete', 'text': 'done'},
        'snapshot': snapshot(),
        'config_fingerprint': FINGERPRINT,
    }
    record_turn(store, turn_id=TURN, now='2026-01-01T00:00:00Z', **common)
    cancel = threading.Event()
    original_append = store.append_journal_entry

    def append_then_cancel(conversation_id, entry):
        original_append(conversation_id, entry)
        cancel.set()

    monkeypatch.setattr(store, 'append_journal_entry', append_then_cancel)
    second_turn = uuid4()
    with pytest.raises(TimeoutError):
        record_turn(
            store,
            turn_id=second_turn,
            message={'id': str(second_turn), 'role': 'user', 'text': 'second'},
            cancel=cancel,
            deadline=time.monotonic() + 5,
            now='2026-01-01T00:01:00Z',
            **{key: value for key, value in common.items() if key != 'message'},
        )
    entries, corrupt = store.read_journal(CONVERSATION)
    assert not corrupt and [item.seq for item in entries] == [1, 2]
    assert store.read_state().conversations[str(CONVERSATION)].journalEvents == 1

    recovered = MemoryStore(root)
    third_turn = uuid4()
    result = record_turn(
        recovered,
        turn_id=third_turn,
        message={'id': str(third_turn), 'role': 'user', 'text': 'third'},
        now='2026-01-01T00:02:00Z',
        **{key: value for key, value in common.items() if key != 'message'},
    )
    assert result['journalSeq'] == 3
    entries, corrupt = recovered.read_journal(CONVERSATION)
    assert not corrupt and [item.seq for item in entries] == [1, 2, 3]
    assert len({str(item.id) for item in entries}) == 3
    assert recovered.read_state().conversations[str(CONVERSATION)].journalEvents == 3


def test_record_turn_tombstones_deleted_asset_on_next_complete_turn(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    asset_id = uuid4()
    record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=TURN,
        message={'id': str(TURN), 'role': 'user', 'text': 'publish'},
        reply={'status': 'complete'},
        published_assets=({'id': str(asset_id), 'name': 'shot.png'},),
        snapshot=snapshot(asset(asset_id)), config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:00:00Z',
    )
    active = next(iter(store.read_versions()[0]))
    assert record_validity(active, {}) == 'missing'
    result = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=uuid4(),
        message={'id': str(uuid4()), 'role': 'user', 'text': 'next'},
        reply={'status': 'complete'}, snapshot=snapshot(), config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:01:00Z',
    )
    assert result['tombstoned'] == 1
    latest = fold(store.read_versions()[0]).records[str(active.id)]
    assert latest.status == 'tombstone'


def test_transition_record_is_idempotent_and_project_scoped(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=TURN,
        message={'id': str(TURN), 'role': 'user', 'text': '记住：x'},
        reply={'status': 'complete'}, snapshot=snapshot(), config_fingerprint=FINGERPRINT,
    )
    entry = next(iter(store.read_versions()[0]))
    updated, idempotent, version = transition_record(
        store, PROJECT, entry.id, 'tombstone', now='2026-01-01T00:05:00Z',
    )
    assert idempotent is False and updated.status == 'tombstone'
    before = store.read_versions()[0]
    again, idempotent_again, version_again = transition_record(
        store, PROJECT, entry.id, 'tombstone', now='2026-01-01T00:06:00Z',
    )
    assert idempotent_again is True
    assert version_again == version
    assert again.status == 'tombstone'
    assert store.read_versions()[0] == before
    suppressed, still_idempotent, _ = transition_record(
        store, PROJECT, entry.id, 'suppressed', now='2026-01-01T00:07:00Z',
    )
    assert still_idempotent is True and suppressed.status == 'tombstone'
    with pytest.raises(ProjectError) as missing:
        transition_record(store, uuid4(), entry.id, 'suppressed')
    assert missing.value.status == 404
    with pytest.raises(ProjectError):
        transition_record(MemoryStore(tmp_path / 'missing'), PROJECT, entry.id, 'tombstone')


def test_suppress_then_tombstone_and_project_mismatch(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=TURN,
        message={'id': str(TURN), 'role': 'user', 'text': '记住：y'},
        reply={'status': 'complete'}, snapshot=snapshot(), config_fingerprint=FINGERPRINT,
    )
    entry = next(iter(store.read_versions()[0]))
    first, idempotent, _ = transition_record(store, PROJECT, entry.id, 'suppressed')
    assert idempotent is False and first.status == 'suppressed'
    second, idempotent, _ = transition_record(store, PROJECT, entry.id, 'suppressed')
    assert idempotent is True and second.status == 'suppressed'
    with pytest.raises(ProjectError):
        transition_record(store, uuid4(), entry.id, 'tombstone')
    third, idempotent, _ = transition_record(store, PROJECT, entry.id, 'tombstone')
    assert idempotent is False and third.status == 'tombstone'


def test_decisions_for_turn_is_read_only_and_skips_invalidated(tmp_path):
    projects = CreationProjects(LocalProjects(tmp_path))
    pid, session = uuid4(), str(uuid4())
    receipt = projects.execute(parse_command({
        'type': 'project.create', 'commandId': uuid4(), 'projectId': pid,
        'payload': {'name': 'Memory decisions'},
    }))
    assert receipt.status == 'applied'
    projects.open(pid, session)
    store = DecisionStore(projects)
    conversation = uuid5(pid, 'assistant')
    turn = uuid4()
    store.begin_task(pid, conversation, turn, mode='ask', runtime='default', referenced_asset_ids=[])
    question = store.record_question(pid, turn, 'ask-1', AskUserInput(questions=[{
        'id': 'length', 'question': 'Length?',
        'options': [{'id': '8s', 'label': '8 seconds', 'impact': 'standard'}],
    }]))['decision']
    request_id = question['requestId']
    assert store.decisions_for_turn(pid, turn) == []
    submitted = store.submit_answer(pid, session, request_id, DecisionAnswerSubmit(
        answers=[AnswerItemInput(questionId='length', source='custom', customText='12 seconds')],
    ))
    decisions_file = next(tmp_path.glob('**/agent-runs/decisions.json'))
    before = decisions_file.read_bytes()
    found = store.decisions_for_turn(pid, turn)
    assert store.decisions_for_turn(pid, submitted['continuationId']) == found
    assert decisions_file.read_bytes() == before
    assert len(found) == 1 and found[0]['requestId'] == request_id
    assert found[0]['answers'] is not None
    assert store.decisions_for_turn(pid, uuid4()) == []
    assert store.decisions_for_turn(uuid4(), turn) == []


def test_extract_turn_includes_answered_decision_from_read_only_store():
    decision = {
        'requestId': 'req-9',
        'questions': [{'id': 'q', 'question': 'Pick one'}],
        'answers': [{'questionId': 'q', 'selectedOptionIds': ['a'], 'selectedLabels': ['Alpha']}],
    }
    drafts = extract_turn(inputs(decisions=(decision,)))
    assert len(drafts) == 1
    assert drafts[0].kind == 'decision'
    assert drafts[0].subject == 'decision.req-9'
    assert 'Pick one: Alpha' in drafts[0].text
    assert drafts[0].evidence.source == 'decision'


def test_memory_lock_releases_lock_when_guard_exit_fails(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)

    class FailingGuard:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            raise RuntimeError('guard exit failed')

    with pytest.raises(RuntimeError, match='guard exit failed'):
        with agent_memory.memory_lock(store, guard=FailingGuard):
            pass
    assert store.lock.is_locked is False
    other = MemoryStore(root)
    other.lock.acquire(timeout=0)
    other.lock.release()
