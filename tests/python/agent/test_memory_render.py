import json
from uuid import UUID, uuid4

import pytest

from opendirector.agent import memory as agent_memory
from opendirector.agent.budget import estimate_context, fit_context
from opendirector.agent.memory import (
    ENVELOPE_HARD_BYTES, ENVELOPE_SOFT_BYTES, MEMORY_SEPARATOR, fold, memory_version,
    prepare_memory_context, render_envelope,
)
from opendirector.domain.memory import MemoryEvidence, MemoryRecord, MemoryScope
from opendirector.infrastructure.memory_store import MemoryStore


pytestmark = pytest.mark.cpu

PROJECT = UUID('11111111-1111-1111-1111-111111111111')
FINGERPRINT = 'sha256:' + 'a' * 64


def record(seq, kind='fact', status='active', text='note', subject=None, updated='2026-01-01T00:00:00Z'):
    return MemoryRecord(
        seq=seq,
        id=uuid4(),
        projectId=PROJECT,
        kind=kind,
        status=status,
        scope=MemoryScope(),
        subject=subject or f'subject-{seq}',
        text=text,
        summary=text if len(text) <= 1000 else text[:1000],
        evidence=(MemoryEvidence(
            turnId=uuid4(),
            conversationId=uuid4(),
            configFingerprint=FINGERPRINT,
            source='remember',
        ),),
        confidence=0.5,
        source='test',
        createdAt='2026-01-01T00:00:00Z',
        updatedAt=updated,
    )


def test_render_envelope_orders_sections_and_excludes_inactive_records():
    records = [
        record(1, kind='fact', text='observation', updated='2026-01-01T00:03:00Z'),
        record(2, kind='decision', text='decision text'),
        record(3, kind='preference', text='prefer image model'),
        record(4, kind='constraint', text='must be 16:9'),
        record(5, kind='correction', text='correction note'),
        record(6, kind='fact', status='candidate', text='candidate should not render'),
        record(7, kind='fact', status='tombstone', text='tombstone should not render'),
        record(8, kind='fact', status='suppressed', text='suppressed should not render'),
        record(9, kind='fact', status='superseded', text='superseded should not render'),
    ]
    references = [{'asset': {'id': 'a1', 'name': 'shot.png'}, 'role': 'output', 'note': None}]
    rendered = render_envelope(records, references)
    assert rendered.text.startswith(f'<memory version="{memory_version(fold(records))}">')
    assert rendered.text.endswith('</memory>')
    assert rendered.sections == ('rules', 'references', 'observations', 'decisions')
    body = rendered.text.splitlines()
    assert body[1] == '[rules]'
    rule_lines = [line for line in body if line.startswith('- [')]
    assert rule_lines[0].startswith('- [preference]') or rule_lines[0].startswith('- [constraint]')
    assert all('candidate' not in part for part in rule_lines)
    assert any('"id":"a1"' in line and '"name":"shot.png"' in line for line in body)
    assert any('observation' in line for line in body)
    assert any('decision text' in line for line in body)
    assert render_envelope(records, references) == rendered


def test_render_envelope_places_correction_in_observations_section():
    records = [
        record(1, kind='preference', text='prefer image model'),
        record(2, kind='correction', text='correction note'),
        record(3, kind='fact', text='observation'),
        record(4, kind='decision', text='decision text'),
    ]
    rendered = render_envelope(records)
    assert rendered.sections == ('rules', 'observations', 'decisions')
    lines = rendered.text.splitlines()
    correction = lines.index('- [correction] correction note')
    observations = lines.index('[observations]')
    decisions = lines.index('[decisions]')
    assert observations < correction < decisions
    assert lines.index('[rules]') < correction


def test_render_envelope_soft_and_hard_byte_bounds():
    many = [
        record(index, kind='constraint', text=f'rule {index} ' + 'x' * 80,
               updated=f'2026-01-01T00:00:{index:02d}Z')
        for index in range(1, 60)
    ]
    rendered = render_envelope(many)
    assert rendered.bytes == len(rendered.text.encode('utf-8'))
    assert rendered.bytes <= ENVELOPE_SOFT_BYTES
    assert rendered.dropped > 0
    assert '- [constraint] rule 1 ' in rendered.text
    assert 'rule 59 ' not in rendered.text
    single_large = [record(1, kind='decision', text='y' * 3000)]
    large_rendered = render_envelope(single_large)
    assert ENVELOPE_SOFT_BYTES < large_rendered.bytes <= ENVELOPE_HARD_BYTES
    assert large_rendered.dropped == 0
    too_large = [record(1, kind='decision', text='z' * 4000)]
    empty = render_envelope(too_large)
    assert empty.text == '' and empty.sections == () and empty.dropped == 1
    assert empty.bytes == 0


def test_memory_version_is_stable_and_ignores_inactive_records():
    active = record(1, kind='fact', text='stable')
    candidate = record(2, kind='fact', status='candidate', text='candidate')
    first = memory_version(fold([active, candidate]))
    second = memory_version(fold([candidate, active]))
    assert first == second and first.startswith('sha256:')
    changed = memory_version(fold([record(1, kind='fact', text='changed')]))
    assert changed != memory_version(fold([active]))
    assert memory_version(fold([candidate])) == memory_version(fold([]))


def test_prepare_memory_context_shadow_records_metrics_without_prefix(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.append_record(record(1, kind='preference', text='image → Model X', subject='model.image'))
    context = prepare_memory_context(
        store, 'shadow', references=[{'id': 'a1', 'name': 'shot.png'}],
        conversation_id='22222222-2222-2222-2222-222222222222',
        turn_id='33333333-3333-3333-3333-333333333333',
    )
    assert context.prefix == ''
    assert context.reserve == 0
    assert context.version is None
    assert context.stats['records'] == 1
    assert context.stats['bytes'] > 0
    assert 'rules' in context.stats['sections']
    assert context.event is not None
    assert not store.events_path.exists()
    agent_memory.record_event(store, context.event)
    events = [json.loads(line) for line in store.events_path.read_text(encoding='utf-8').splitlines()]
    assert len(events) == 1
    event = events[0]
    assert event['type'] == 'shadow_envelope'
    assert event['injected'] is False
    assert event['bytes'] == context.stats['bytes']
    assert event['records'] == 1
    assert event['version'] == context.stats['version']


def test_prepare_memory_context_auto_returns_bounded_prefix_and_reserve(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.append_record(record(1, kind='preference', text='image → Model X', subject='model.image'))
    store.append_record(record(2, kind='fact', status='candidate', text='candidate'))
    context = prepare_memory_context(
        store, 'auto', references=[],
        conversation_id='22222222-2222-2222-2222-222222222222', turn_id=uuid4(),
    )
    assert context.prefix.startswith('<memory version="sha256:')
    assert context.prefix.endswith('</memory>')
    assert 'candidate' not in context.prefix
    assert 'image → Model X' in context.prefix
    assert context.reserve == len(json.dumps(
        context.prefix + MEMORY_SEPARATOR, ensure_ascii=False,
    ).encode('utf-8')) - 2
    assert context.reserve > len(context.prefix.encode('utf-8')) + len(MEMORY_SEPARATOR.encode('utf-8'))
    assert context.reserve <= ENVELOPE_SOFT_BYTES
    assert context.version == context.stats['version']
    assert context.event is not None and context.event['injected'] is True
    agent_memory.record_event(store, context.event)
    events = [json.loads(line) for line in store.events_path.read_text(encoding='utf-8').splitlines()]
    assert events[-1]['type'] == 'auto_envelope' and events[-1]['injected'] is True


def test_prepare_memory_context_does_not_wait_for_the_store_lock(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.append_record(record(1, kind='preference', text='image → Model X', subject='model.image'))
    store.lock.acquire(timeout=0)
    try:
        context = prepare_memory_context(
            store, 'auto', references=[],
            conversation_id='22222222-2222-2222-2222-222222222222', turn_id=uuid4(),
        )
    finally:
        store.lock.release()
    assert context.prefix.startswith('<memory version="sha256:')
    assert context.event is not None and context.event['type'] == 'auto_envelope'
    assert not store.events_path.exists()


def test_prepare_memory_context_is_read_only_for_missing_off_or_corrupt_store(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    empty_store = MemoryStore(root)
    assert prepare_memory_context(empty_store, 'auto').prefix == ''
    assert not (root / 'memory').exists()
    store = MemoryStore(root)
    store.append_record(record(1, kind='preference', text='image → Model X'))
    original = store.records_path.read_bytes()
    assert prepare_memory_context(store, 'off').prefix == ''
    store.records_path.write_text('{"v":2,"seq":1}\n', encoding='utf-8')
    corrupt = prepare_memory_context(store, 'auto')
    assert corrupt.prefix == '' and corrupt.reserve == 0 and corrupt.stats == {}
    store.records_path.write_bytes(original)
    restored = prepare_memory_context(store, 'auto')
    assert restored.prefix.startswith('<memory version=')
    assert store.records_path.read_bytes() == original


def test_prepare_memory_context_respects_reference_lines_and_drops_to_fit(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    for index in range(1, 25):
        store.append_record(record(index, kind='constraint', text=f'rule {index} ' + 'x' * 120))
    context = prepare_memory_context(store, 'auto', references=[])
    assert context.prefix
    assert context.reserve == len(json.dumps(
        context.prefix + MEMORY_SEPARATOR, ensure_ascii=False,
    ).encode('utf-8')) - 2


def test_prepare_memory_context_auto_reserve_covers_serialized_json_delta(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.append_record(record(
        1, kind='preference', text='use "wide" shots\\take\nline', subject='model.image',
    ))
    context = prepare_memory_context(store, 'auto', references=[])
    messages = [{'role': 'user', 'content': 'keep the raw text "quoted"\\path\nnext'}]
    base = estimate_context(messages).bytes
    budget = base + context.reserve
    selected, stats = fit_context(messages, budget=budget, reserve=context.reserve)
    assert stats['bytes'] + stats['reserve'] == budget
    selected[-1]['content'] = context.prefix + MEMORY_SEPARATOR + selected[-1]['content']
    assert estimate_context(selected).bytes <= budget


def test_render_envelope_handles_model_dumped_references():
    class Ref:
        def model_dump(self, mode='json'):
            return {'asset': {'id': 'a1', 'name': 'photo.png'}, 'role': 'input'}

    rendered = render_envelope([], [Ref()])
    assert '[references]' in rendered.text
    assert '"role":"input"' in rendered.text
    assert rendered.sections == ('references',)
    assert memory_version(fold([])) in rendered.text
