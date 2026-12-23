import importlib.util
import json
import threading
import time
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5

import pytest
from opendirector.agent import memory as agent_memory
from opendirector.agent.budget import estimate_context, fit_context
from opendirector.agent.decisions import (
    AnswerItemInput,
    AskUserInput,
    DecisionAnswerSubmit,
    DecisionStore,
)
from opendirector.agent.memory import (
    ENVELOPE_HARD_BYTES,
    ENVELOPE_SOFT_BYTES,
    MEMORY_SEPARATOR,
    MemoryDraft,
    MemoryIndex,
    MemoryTurnInput,
    build_turn_audit,
    config_mismatch,
    extract_turn,
    fold,
    memory_version,
    prepare_memory_context,
    promote,
    reconcile_assets,
    record_observation,
    record_turn,
    record_validity,
    render_envelope,
    transition_record,
)
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.memory import (
    MemoryEvidence,
    MemoryJournalEntry,
    MemoryObservationEntry,
    MemoryRecord,
    MemoryScope,
    ObservationRecordInput,
    config_fingerprint,
    content_hash,
    journal_id,
    record_id,
)
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.memory_store import MemoryStore
from pydantic import ValidationError

pytestmark = pytest.mark.cpu


# Memory render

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
    check_render_envelope_orders_sections_and_excludes_inactive_records()
    check_render_envelope_places_correction_in_observations_section()
    check_render_envelope_soft_and_hard_byte_bounds()
    check_render_envelope_handles_model_dumped_references()


def check_render_envelope_orders_sections_and_excludes_inactive_records():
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
    assert any('- [card]' in line and '"assetId":"a1"' in line and '"name":"shot.png"' in line for line in body)
    assert any('- [card]' in line and '"role":"output"' in line for line in body)
    assert all('"id":"a1"' not in line for line in body)
    assert any('observation' in line for line in body)
    assert any('decision text' in line for line in body)
    assert render_envelope(records, references) == rendered


def check_render_envelope_places_correction_in_observations_section():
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


def check_render_envelope_soft_and_hard_byte_bounds():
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
    check_memory_version_is_stable_and_ignores_inactive_records()
    check_memory_version_matches_canonical_json_hash()
    check_memory_version_matches_json_dumps_for_escaped_and_multi_evidence_records()


def check_memory_version_is_stable_and_ignores_inactive_records():
    active = record(1, kind='fact', text='stable')
    candidate = record(2, kind='fact', status='candidate', text='candidate')
    first = memory_version(fold([active, candidate]))
    second = memory_version(fold([candidate, active]))
    assert first == second and first.startswith('sha256:')
    changed = memory_version(fold([record(1, kind='fact', text='changed')]))
    assert changed != memory_version(fold([active]))
    assert memory_version(fold([candidate])) == memory_version(fold([]))


def check_memory_version_matches_canonical_json_hash():
    item = MemoryRecord(
        seq=2,
        id=UUID('00000000-0000-0000-0000-000000000001'),
        projectId=PROJECT,
        kind='fact',
        status='active',
        scope=MemoryScope(),
        subject='a\u2028b',
        text='中文 "q" \\next',
        summary='summary',
        evidence=(MemoryEvidence(
            turnId=UUID('22222222-2222-2222-2222-222222222222'),
            conversationId=UUID('33333333-3333-3333-3333-333333333333'),
            configFingerprint=FINGERPRINT,
            source='remember',
        ),),
        confidence=0.5,
        source='test',
        createdAt='2026-01-01T00:00:00Z',
        updatedAt='2026-01-01T00:00:00Z',
    )
    payload = {
        'renderer': 'opendirector:memory-render:v2',
        'records': [{
            'id': '00000000-0000-0000-0000-000000000001',
            'seq': 2,
            'kind': 'fact',
            'subject': 'a\u2028b',
            'text': '中文 "q" \\next',
            'evidenceFingerprints': [[FINGERPRINT, None]],
        }],
    }
    expected = 'sha256:' + sha256(json.dumps(
        payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
    ).encode('utf-8')).hexdigest()
    index = fold([item])
    assert memory_version(index) == expected
    assert memory_version(index) == expected
    assert memory_version([item]) == expected


def test_media_cards_render_bounded_facts_roles_observations_and_dedupe():
    check_media_cards_render_bounded_facts_roles_observations_and_dedupe()


def test_media_cards_report_statuses_and_filter_observations():
    check_media_cards_report_statuses_and_filter_observations()


def test_media_cards_map_roles_and_fit_budget_deterministically():
    check_media_cards_map_roles_and_fit_budget_deterministically()


def test_prepare_memory_context_renders_media_cards_from_snapshot_and_fallback(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        check_prepare_memory_context_renders_media_cards_from_snapshot_and_fallback(tmp_path, monkeypatch)


def _card_payloads(text, *, max_bytes=400):
    cards = []
    for line in text.splitlines():
        if line.startswith('- [card] '):
            assert len(line.encode('utf-8')) <= max_bytes
            cards.append(json.loads(line[len('- [card] '):]))
    return cards


def _asset_evidence(seq, *, kind='observation', status='active', text='note', asset_ref,
                    asset_role=None, source='remember', updated='2026-01-01T00:00:00Z'):
    item = record(seq, kind=kind, status=status, text=text, updated=updated)
    evidence = MemoryEvidence(
        turnId=uuid4(), conversationId=uuid4(), configFingerprint=FINGERPRINT,
        source=source, assetRef=asset_ref, assetRole=asset_role,
    )
    return item.model_copy(update={'evidence': (evidence,)})


def _asset(asset_id, fingerprint, *, kind='image', name='shot.png', metadata=None,
           revision=1, path=None):
    value = {
        'id': asset_id,
        'revision': revision,
        'fingerprint': fingerprint,
        'kind': kind,
        'name': name,
        'path': path or f'assets/{asset_id}',
        'metadata': metadata or {
            'mimeType': 'image/png', 'size': 2048, 'width': 1024, 'height': 768,
        },
    }
    return value


def _reference(name, asset_id, fingerprint, kind='image', *, revision=1, **extra):
    value = {
        'id': str(uuid4()),
        'name': name,
        'asset': {
            'assetId': str(asset_id), 'revision': revision,
            'fingerprint': fingerprint, 'kind': kind,
        },
    }
    value.update(extra)
    return value


def check_media_cards_render_bounded_facts_roles_observations_and_dedupe():
    from opendirector.domain.creation.assets import AssetRef

    image_id = uuid4()
    video_id = uuid4()
    audio_id = uuid4()
    image_fp = 'sha256:' + '1' * 64
    video_fp = 'sha256:' + '2' * 64
    audio_fp = 'sha256:' + '3' * 64
    assets = {
        str(image_id): _asset(
            image_id, image_fp, kind='image', name='hero.png',
            metadata={
                'mimeType': 'image/png', 'size': 2048, 'width': 1024, 'height': 768,
            },
            path='assets/secret/hero.png',
        ),
        str(video_id): _asset(
            video_id, video_fp, kind='video', name='clip.mp4', revision=3,
            metadata={
                'mimeType': 'video/mp4', 'size': 4096, 'width': 1920, 'height': 1080,
                'durationSeconds': 12.5, 'frameRate': 24, 'hasAudio': True,
                'videoCodec': 'h264',
            },
        ),
        str(audio_id): _asset(
            audio_id, audio_fp, kind='audio', name='voice.wav',
            metadata={
                'mimeType': 'audio/wav', 'size': 1024, 'durationSeconds': 4.2,
                'hasAudio': True, 'sampleRate': 48000, 'channels': 2,
                'audioCodecs': ['pcm_s16le'],
            },
        ),
    }
    image_evidence = MemoryEvidence(
        turnId=uuid4(), conversationId=uuid4(), configFingerprint=FINGERPRINT,
        source='remember', assetRef=AssetRef(
            assetId=image_id, revision=2, fingerprint=image_fp, kind='image',
        ),
    )
    records = [
        _asset_evidence(
            1, text='older observation',
            asset_ref=image_evidence.assetRef, updated='2026-01-01T00:00:01Z',
        ).model_copy(update={'summary': 'older observation'}),
        _asset_evidence(
            2, text='wide framing, warm light',
            asset_ref=image_evidence.assetRef, updated='2026-01-01T00:00:02Z',
        ).model_copy(update={'summary': 'wide framing, warm light'}),
        _asset_evidence(
            3, kind='observation', status='candidate', text='candidate observation',
            asset_ref=image_evidence.assetRef, updated='2026-01-01T00:00:03Z',
        ),
    ]
    image_ref = _reference('Hero image', image_id, image_fp, revision=2, role='input')
    image_duplicate = _reference('Hero image', image_id, image_fp, revision=2, role='reference')
    refs = [
        image_ref,
        image_duplicate,
        _reference('First frame', video_id, video_fp, kind='video', revision=3, role='first_frame'),
        _reference('Voice', audio_id, audio_fp, kind='audio', assetRole='adopted'),
    ]
    rendered = render_envelope(records, refs, assets=assets)
    assert render_envelope(records, list(reversed(refs)), assets=assets) == rendered
    text = rendered.text
    assert 'secret' not in text and 'base64' not in text and 'http' not in text
    cards = _card_payloads(text)
    assert len(cards) == 3
    by_kind = {card['kind']: card for card in cards}
    image = by_kind['image']
    assert image['assetId'] == str(image_id)
    assert image['revision'] == 2
    assert image['fingerprint'] == image_fp
    assert image['name'] == 'Hero image'
    assert image['role'] == 'reference'
    assert image['status'] == 'current'
    assert image['media'] == 'image/png 1024x768 2048B'
    assert image['observation'] == 'wide framing, warm light'
    assert 'candidate observation' not in text
    assert all('older observation' not in card.get('observation', '') for card in cards)

    video = by_kind['video']
    assert video['role'] == 'first_frame' and video['status'] == 'current'
    assert all(part in video['media'] for part in ('video/mp4', '1920x1080', '12.5s', '24fps', 'audio', 'h264'))

    audio = by_kind['audio']
    assert audio['role'] == 'adopted' and audio['status'] == 'current'
    assert all(part in audio['media'] for part in ('audio/wav', '48000Hz', '2ch', 'pcm_s16le'))

    long_id = uuid4()
    long_fp = 'sha256:' + '4' * 64
    long_asset = _asset(long_id, long_fp, name='N' * 500)
    long_ref = _reference('N' * 500, long_id, long_fp, role='reference')
    long_evidence = MemoryEvidence(
        turnId=uuid4(), conversationId=uuid4(), configFingerprint=FINGERPRINT,
        source='remember', assetRef=AssetRef(assetId=long_id, revision=1, fingerprint=long_fp, kind='image'),
    )
    long_record = record(10, kind='observation', text='O' * 900,
                         updated='2026-01-01T00:00:10Z').model_copy(
        update={'summary': 'O' * 900, 'evidence': (long_evidence,)}
    )
    bounded = render_envelope([long_record], [long_ref], assets={str(long_id): long_asset})
    bounded_text = bounded.text
    assert render_envelope([long_record], [long_ref], assets={str(long_id): long_asset}).text == bounded_text
    bounded_cards = _card_payloads(bounded_text)
    assert len(bounded_cards) == 1
    assert len(next(line for line in bounded_text.splitlines() if line.startswith('- [card] ')).encode('utf-8')) <= 400


def check_media_cards_report_statuses_and_filter_observations():
    from opendirector.domain.creation.assets import AssetRef

    current_id, stale_id, missing_id, tombstone_id = (uuid4() for _ in range(4))
    current_fp = 'sha256:' + '5' * 64
    old_fp = 'sha256:' + '6' * 64
    missing_fp = 'sha256:' + '7' * 64
    tombstone_fp = 'sha256:' + '8' * 64
    assets = {
        str(current_id): _asset(current_id, current_fp),
        str(stale_id): _asset(stale_id, 'sha256:' + '9' * 64),
    }
    records = []
    seq = 0
    for asset_id, fingerprint, summary, status, kind in (
        (current_id, current_fp, 'current observation', 'active', 'observation'),
        (current_id, current_fp, 'candidate observation', 'candidate', 'observation'),
        (stale_id, old_fp, 'stale observation', 'active', 'observation'),
        (missing_id, missing_fp, 'missing observation', 'active', 'observation'),
        (tombstone_id, tombstone_fp, 'tombstone observation', 'active', 'observation'),
    ):
        seq += 1
        updated = f'2026-01-01T00:00:{seq:02d}Z'
        records.append(_asset_evidence(
            seq, kind=kind, status=status, text=summary, updated=updated,
            asset_ref=AssetRef(assetId=asset_id, revision=1, fingerprint=fingerprint,
                               kind='image'),
        ).model_copy(update={'summary': summary}))
    seq += 1
    records.append(_asset_evidence(
        seq, text='old revision observation', updated='2026-01-01T00:00:09Z',
        asset_ref=AssetRef(assetId=current_id, revision=1, fingerprint=old_fp, kind='image'),
    ).model_copy(update={'summary': 'old revision observation'}))
    seq += 1
    records.append(_asset_evidence(
        seq, kind='fact', status='tombstone', text='deleted asset', updated='2026-01-01T00:00:10Z',
        asset_ref=AssetRef(assetId=tombstone_id, revision=1, fingerprint=tombstone_fp, kind='image'),
    ))
    refs = [
        _reference('Current', current_id, current_fp),
        _reference('Stale', stale_id, old_fp),
        _reference('Missing', missing_id, missing_fp),
        _reference('Deleted', tombstone_id, tombstone_fp),
    ]
    rendered = render_envelope(records, refs, assets=assets)
    cards = {card['assetId']: card for card in _card_payloads(rendered.text)}
    assert cards[str(current_id)]['status'] == 'current'
    assert cards[str(current_id)]['observation'] == 'current observation'
    assert cards[str(stale_id)]['status'] == 'stale'
    assert cards[str(missing_id)]['status'] == 'missing'
    assert cards[str(tombstone_id)]['status'] == 'tombstone'
    for forbidden in ('candidate observation', 'stale observation', 'missing observation',
                      'tombstone observation', 'old revision observation'):
        assert all(card.get('observation') != forbidden for card in cards.values())
    assert 'candidate observation' not in rendered.text
    for card in cards.values():
        assert card.get('observation') is None or card['status'] == 'current'


def check_media_cards_map_roles_and_fit_budget_deterministically():
    from opendirector.domain.creation.assets import AssetRef

    adopted_id, output_id = uuid4(), uuid4()
    adopted_fp = 'sha256:' + 'a' * 64
    output_fp = 'sha256:' + 'b' * 64
    assets = {
        str(adopted_id): _asset(adopted_id, adopted_fp),
        str(output_id): _asset(output_id, output_fp, kind='image'),
    }
    records = [
        _asset_evidence(
            1, kind='fact', text='adopted asset',
            asset_ref=AssetRef(assetId=adopted_id, revision=1, fingerprint=adopted_fp, kind='image'),
            asset_role='adopted',
        ),
        _asset_evidence(
            2, kind='fact', text='published asset',
            asset_ref=AssetRef(assetId=output_id, revision=1, fingerprint=output_fp, kind='image'),
            asset_role='output', source='published-asset',
        ),
    ]
    refs = [
        _reference('Adopted', adopted_id, adopted_fp),
        _reference('Output', output_id, output_fp),
        _reference('Rejected', uuid4(), 'sha256:' + 'c' * 64, role='rejected'),
    ]
    cards = {card['name']: card for card in _card_payloads(
        render_envelope(records, refs, assets=assets).text,
    )}
    assert cards['Adopted']['role'] == 'adopted'
    assert cards['Output']['role'] == 'output'
    assert cards['Rejected']['role'] == 'rejected'

    many_assets = {}
    many_refs = []
    for index in range(1, 31):
        asset_id = uuid4()
        fingerprint = 'sha256:' + f'{index:064x}'
        many_assets[str(asset_id)] = _asset(asset_id, fingerprint, name=f'Image {index:02d}')
        many_refs.append(_reference(f'Image {index:02d}', asset_id, fingerprint,
                                    revision=1, role='reference'))
    first = render_envelope([], many_refs, assets=many_assets)
    second = render_envelope([], list(reversed(many_refs)), assets=many_assets)
    assert first == second
    assert first.dropped > 0
    assert first.bytes <= ENVELOPE_SOFT_BYTES
    kept = _card_payloads(first.text)
    assert 0 < len(kept) < len(many_refs)
    assert kept == sorted(kept, key=lambda card: card['assetId'])


def check_prepare_memory_context_renders_media_cards_from_snapshot_and_fallback(tmp_path, monkeypatch):
    from opendirector.domain.creation.assets import AssetRef

    asset_id = uuid4()
    fingerprint = 'sha256:' + 'd' * 64
    assets = {str(asset_id): _asset(
        asset_id, fingerprint, name='snapshot.png',
        metadata={'mimeType': 'image/png', 'size': 123, 'width': 640, 'height': 480},
    )}
    ref = _reference('Snapshot image', asset_id, fingerprint, revision=2)
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.append_record(record(1, kind='preference', text='keep framing'))
    store.append_record(_asset_evidence(
        2, text='subject on left',
        asset_ref=AssetRef(assetId=asset_id, revision=2, fingerprint=fingerprint, kind='image'),
    ).model_copy(update={'summary': 'subject on left'}))
    versions, _ = store.read_versions()
    baseline = prepare_memory_context(store, 'auto', references=[ref], assets=assets)
    assert '- [card]' in baseline.prefix
    assert 'image/png 640x480 123B' in baseline.prefix
    assert '"status":"current"' in baseline.prefix
    assert '"observation":"subject on left"' in baseline.prefix
    assert '- [card]' in baseline.prefix
    assert not store.context_index_path.exists()

    index = fold(versions)
    assert store.write_context_index(agent_memory.build_context_snapshot(index)) is True
    assert store.read_context_index()['media']['complete'] is True

    def forbidden(self):
        raise AssertionError('snapshot path must not parse records')

    monkeypatch.setattr(MemoryStore, 'read_versions', forbidden)
    cached = prepare_memory_context(MemoryStore(root), 'auto', references=[ref], assets=assets)
    assert cached.prefix == baseline.prefix
    monkeypatch.undo()

    old = json.loads(store.context_index_path.read_text(encoding='utf-8'))
    old['renderer'] = 'opendirector:memory-render:v1'
    old['checksum'] = store._context_checksum(old)
    store.context_index_path.write_text(json.dumps(old), encoding='utf-8')
    old_raw = store.context_index_path.read_bytes()
    fallback = prepare_memory_context(store, 'auto', references=[ref], assets=assets)
    assert fallback.prefix == baseline.prefix
    assert store.context_index_path.read_bytes() == old_raw


def test_text_only_turns_keep_snapshot_fast_path_above_media_cap(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with pytest.MonkeyPatch.context() as monkeypatch:
        check_text_only_turns_keep_snapshot_fast_path_above_media_cap(tmp_path, monkeypatch)


def check_text_only_turns_keep_snapshot_fast_path_above_media_cap(tmp_path, monkeypatch):
    from opendirector.domain.creation.assets import AssetRef

    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    records = []
    for index in range(257):
        asset_id = uuid4()
        fingerprint = 'sha256:' + f'{index:064x}'
        records.append(_asset_evidence(
            index + 1, text=f'observation {index}',
            asset_ref=AssetRef(assetId=asset_id, revision=1, fingerprint=fingerprint, kind='image'),
        ).model_copy(update={'summary': f'observation {index}'}))
    store.replace_records(records)
    versions, _ = store.read_versions()
    index = fold(versions)
    snapshot = agent_memory.build_context_snapshot(index)
    assert snapshot['media']['complete'] is False
    assert store.write_context_index(snapshot) is True

    expected = render_envelope(versions, [], max_bytes=ENVELOPE_HARD_BYTES - 2)
    baseline = prepare_memory_context(MemoryStore(root), 'auto')
    assert baseline.prefix == expected.text
    assert baseline.snapshot_source == 'context-index'
    assert len(agent_memory._media_projection(index)['observations']) > 256

    def forbidden(self):
        raise AssertionError('text-only snapshot path must not parse records')

    monkeypatch.setattr(MemoryStore, 'read_versions', forbidden)
    cached = prepare_memory_context(MemoryStore(root), 'auto')
    assert cached.prefix == expected.text
    assert cached.stats == baseline.stats
    assert cached.snapshot_source == 'context-index'
    monkeypatch.undo()

    latest = records[-1].evidence[0].assetRef
    reference = _reference('Latest', latest.assetId, latest.fingerprint)
    assets = {str(latest.assetId): _asset(latest.assetId, latest.fingerprint)}
    fallback = prepare_memory_context(
        MemoryStore(root), 'auto', references=[reference], assets=assets)
    assert '- [card]' in fallback.prefix
    assert '"status":"current"' in fallback.prefix
    assert fallback.snapshot_source == 'full-render'


def test_media_snapshot_serialized_byte_cap_marks_incomplete(tmp_path):
    from opendirector.domain.creation.assets import AssetRef

    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    summary = '😀' * 240
    records = []
    for index in range(200):
        asset_id = uuid4()
        fingerprint = 'sha256:' + f'{index:064x}'
        records.append(_asset_evidence(
            index + 1, text='observation',
            asset_ref=AssetRef(assetId=asset_id, revision=1, fingerprint=fingerprint, kind='image'),
        ).model_copy(update={'summary': summary}))
    store.replace_records(records)
    versions, _ = store.read_versions()
    index = fold(versions)
    snapshot = agent_memory.build_context_snapshot(index)
    assert snapshot['media']['complete'] is False
    assert len(agent_memory._media_projection(index)['observations']) == 200
    assert store.write_context_index(snapshot) is True
    cached = store.read_context_index()
    assert cached is not None
    assert cached['media']['complete'] is False


def test_write_context_index_rejects_oversized_payload(tmp_path):
    from opendirector.infrastructure.memory_store import CONTEXT_INDEX_MAX_BYTES

    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.append_record(record(1, kind='preference', text='rule'))
    versions, _ = store.read_versions()
    snapshot = agent_memory.build_context_snapshot(fold(versions))
    assert store.write_context_index(snapshot) is True
    before = store.context_index_path.read_bytes()
    oversized = json.loads(json.dumps(snapshot))
    oversized['sections']['rules']['lines'] = ['x' * (CONTEXT_INDEX_MAX_BYTES + 1)]
    assert store.write_context_index(oversized) is False
    assert store.context_index_path.read_bytes() == before


def test_prepare_memory_context_shadow_records_metrics_without_prefix(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    check_prepare_memory_context_shadow_records_metrics_without_prefix(tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    check_prepare_memory_context_auto_returns_bounded_prefix_and_reserve(tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    check_prepare_memory_context_auto_reserve_covers_serialized_json_delta(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_prepare_memory_context_uses_snapshot_and_falls_back_safely(tmp_path, monkeypatch)


def test_prepare_memory_context_reports_activation_counts_from_snapshot(tmp_path, monkeypatch):
    from opendirector.infrastructure.memory_store import CONTEXT_INDEX_VERSION

    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.replace_records([
        record(1, kind='fact', text='fact'),
        record(2, kind='correction', text='correction'),
        record(3, kind='observation', text='observation'),
        record(4, kind='observation', status='candidate', text='candidate observation'),
    ])
    versions, _ = store.read_versions()
    snapshot = agent_memory.build_context_snapshot(fold(versions))
    assert CONTEXT_INDEX_VERSION == 3
    assert snapshot['active'] == 3
    assert snapshot['sections']['observations']['total'] == 3
    assert snapshot['activeObservations'] == 1
    full = prepare_memory_context(store, 'auto')
    assert full.snapshot_source == 'full-render'
    assert full.active_observations == 1
    assert store.write_context_index(snapshot) is True

    def forbidden(self):
        raise AssertionError('snapshot path must not parse records')

    monkeypatch.setattr(MemoryStore, 'read_versions', forbidden)
    cached = prepare_memory_context(MemoryStore(root), 'auto')
    assert cached.snapshot_source == 'context-index'
    assert cached.active_observations == full.active_observations == 1
    assert cached.prefix == full.prefix


def check_prepare_memory_context_shadow_records_metrics_without_prefix(tmp_path):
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


def check_prepare_memory_context_auto_returns_bounded_prefix_and_reserve(tmp_path):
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


def test_prepare_memory_context_does_not_wait_for_the_store_lock(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    check_prepare_memory_context_does_not_wait_for_the_store_lock(tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    check_prepare_memory_context_is_read_only_for_missing_off_or_corrupt_store(tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    check_prepare_memory_context_respects_reference_lines_and_drops_to_fit(tmp_path)


def check_prepare_memory_context_does_not_wait_for_the_store_lock(tmp_path):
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


def check_prepare_memory_context_is_read_only_for_missing_off_or_corrupt_store(tmp_path):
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


def check_prepare_memory_context_respects_reference_lines_and_drops_to_fit(tmp_path):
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


def check_prepare_memory_context_auto_reserve_covers_serialized_json_delta(tmp_path):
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


def check_render_envelope_handles_model_dumped_references():
    class Ref:
        def model_dump(self, mode='json'):
            return {'asset': {'id': 'a1', 'name': 'photo.png'}, 'role': 'input'}

    rendered = render_envelope([], [Ref()])
    assert '[references]' in rendered.text
    assert '- [card]' in rendered.text
    assert '"assetId":"a1"' in rendered.text
    assert '"role":"reference"' in rendered.text
    assert '"status":"missing"' in rendered.text
    assert '"role":"input"' not in rendered.text
    assert rendered.sections == ('references',)
    assert memory_version(fold([])) in rendered.text


def test_context_snapshot_rendering_matches_full_render(tmp_path_factory):
    check_context_snapshot_rendering_matches_full_render()
    tmp_path = tmp_path_factory.mktemp('case')
    check_context_snapshot_file_mode_and_metadata_validation(tmp_path)
    check_render_envelope_matches_reference_budget_walk()


def check_context_snapshot_rendering_matches_full_render():
    from opendirector.domain.creation.assets import AssetRef

    asset_id = uuid4()
    asset_fp = 'sha256:' + 'b' * 64
    asset_ref = AssetRef(
        assetId=asset_id, revision=1, fingerprint=asset_fp, kind='image',
    )
    evidence = MemoryEvidence(
        turnId=uuid4(), conversationId=uuid4(), configFingerprint=FINGERPRINT,
        source='remember', assetRef=asset_ref, assetRole='output',
    )
    observation_evidence = MemoryEvidence(
        turnId=uuid4(), conversationId=uuid4(), configFingerprint=FINGERPRINT,
        source='remember', assetRef=asset_ref,
    )
    records = [
        record(1, kind='preference', text='prefer "wide" \\ shots\nnext', updated='2026-01-01T00:00:01Z'),
        record(2, kind='constraint', text='rule ' + 'x' * 700, updated='2026-01-01T00:00:02Z'),
        record(3, kind='fact', text='observation 中文\u2028text',
               updated='2026-01-01T00:00:03Z').model_copy(update={'summary': 'summary only'}),
        record(4, kind='decision', text='decision 中文',
               updated='2026-01-01T00:00:04Z').model_copy(update={'summary': 'decision summary'}),
        record(5, kind='decision', text='z' * 4000, updated='2026-01-01T00:00:05Z'),
        MemoryRecord(**{
            **record(6, kind='fact', text='with asset').model_dump(),
            'evidence': (evidence,),
        }),
        record(7, kind='correction', status='candidate', text='candidate hidden'),
        record(8, kind='fact', status='tombstone', text='tombstone hidden'),
        MemoryRecord(**{
            **record(9, kind='observation', text='wide framing').model_dump(),
            'evidence': (observation_evidence,),
        }),
    ]
    assets = {
        str(asset_id): {
            'id': asset_id,
            'revision': 1,
            'fingerprint': asset_fp,
            'kind': 'image',
            'name': 'shot.png',
            'metadata': {
                'mimeType': 'image/png', 'size': 2048, 'width': 1024, 'height': 768,
            },
        },
    }
    folded = fold(records)
    snapshot = json.loads(json.dumps(agent_memory.build_context_snapshot(folded), ensure_ascii=False))
    references = [
        [],
        [{'asset': {'id': 'a1', 'name': 'shot.png'}, 'role': 'output', 'note': None}],
        [{
            'id': str(uuid4()), 'name': 'Shot', 'role': 'first_frame',
            'asset': {'assetId': str(asset_id), 'revision': 1, 'fingerprint': asset_fp, 'kind': 'image'},
        }],
        [{'id': f'ref-{index}', 'value': 'v' * (index * 7)} for index in range(1, 20)],
    ]
    for refs in references:
        for max_bytes in (0, 100, 1000, 2048, 4094, 4096):
            expected = render_envelope(
                records, refs, max_bytes=max_bytes, index=fold(records), assets=assets,
            )
            actual = agent_memory.render_context_snapshot(
                snapshot, refs, max_bytes=max_bytes, assets=assets,
            )
            assert actual == expected
    truncated = json.loads(json.dumps(snapshot, ensure_ascii=False))
    lines = truncated['sections']['rules']['lines']
    truncated['sections']['rules']['lines'] = lines[:1]
    assert agent_memory.render_context_snapshot(truncated, [], max_bytes=4096) is None
    old_renderer = json.loads(json.dumps(snapshot, ensure_ascii=False))
    old_renderer['renderer'] = 'opendirector:memory-render:v1'
    assert agent_memory.render_context_snapshot(old_renderer, [], max_bytes=4096) is None
    incomplete = json.loads(json.dumps(snapshot, ensure_ascii=False))
    incomplete['media']['complete'] = False
    text_only = agent_memory.render_context_snapshot(incomplete, [], max_bytes=4096)
    assert text_only == agent_memory.render_context_snapshot(snapshot, [], max_bytes=4096)
    assert agent_memory.render_context_snapshot(incomplete, references[2], max_bytes=4096) is None


def check_prepare_memory_context_uses_snapshot_and_falls_back_safely(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.append_record(record(1, kind='preference', text='first rule'))
    store.append_record(record(2, kind='fact', text='first fact'))
    versions, _ = store.read_versions()
    expected = render_envelope(versions, [{'id': 'a1'}], max_bytes=ENVELOPE_HARD_BYTES - 2)
    baseline = prepare_memory_context(store, 'auto', references=[{'id': 'a1'}])
    assert baseline.prefix == expected.text
    assert not store.context_index_path.exists()
    index = fold(versions)
    assert store.write_context_index(agent_memory.build_context_snapshot(index)) is True

    def forbidden(self):
        raise AssertionError('snapshot path must not parse records')

    monkeypatch.setattr(MemoryStore, 'read_versions', forbidden)
    cached = prepare_memory_context(MemoryStore(root), 'auto', references=[{'id': 'a1'}])
    assert cached.prefix == expected.text
    assert cached.stats['records'] == 2
    assert cached.stats['version'] == memory_version(index)
    monkeypatch.undo()

    raw_cache = store.context_index_path.read_bytes()
    tampered = json.loads(raw_cache)
    tampered['sections']['rules']['lines'] = ['- [preference] tampered']
    store.context_index_path.write_text(json.dumps(tampered), encoding='utf-8')
    fallback = prepare_memory_context(MemoryStore(root), 'auto', references=[{'id': 'a1'}])
    assert fallback.prefix == expected.text
    assert 'tampered' not in fallback.prefix

    store.context_index_path.write_bytes(raw_cache)
    with store.records_path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(record(3, kind='constraint', text='direct append').model_dump(mode='json'),
                              ensure_ascii=False) + '\n')
    updated_versions, _ = store.read_versions()
    updated_expected = render_envelope(updated_versions, [{'id': 'a1'}], max_bytes=ENVELOPE_HARD_BYTES - 2)
    stale = prepare_memory_context(MemoryStore(root), 'auto', references=[{'id': 'a1'}])
    assert stale.prefix == updated_expected.text
    assert 'direct append' in stale.prefix
    assert store.context_index_path.read_bytes() == raw_cache

    store.context_index_path.unlink()
    store.context_index_path.write_text('{broken', encoding='utf-8')
    broken = prepare_memory_context(MemoryStore(root), 'auto', references=[{'id': 'a1'}])
    assert broken.prefix == updated_expected.text
    store.context_index_path.unlink()

    outside = root / 'outside.json'
    outside.write_text('{"keep":true}', encoding='utf-8')
    store.context_index_path.symlink_to(outside)
    symlinked = prepare_memory_context(MemoryStore(root), 'auto', references=[{'id': 'a1'}])
    assert symlinked.prefix == updated_expected.text
    assert store.write_context_index(agent_memory.build_context_snapshot(fold(updated_versions))) is False
    assert outside.read_text(encoding='utf-8') == '{"keep":true}'
    store.context_index_path.unlink()

    store.context_index_path.mkdir()
    nonregular = prepare_memory_context(MemoryStore(root), 'auto', references=[{'id': 'a1'}])
    assert nonregular.prefix == updated_expected.text
    assert store.write_context_index(agent_memory.build_context_snapshot(fold(updated_versions))) is False
    store.context_index_path.rmdir()


def check_memory_version_matches_json_dumps_for_escaped_and_multi_evidence_records():
    from opendirector.domain.creation.assets import AssetRef

    asset_ref = AssetRef(
        assetId=uuid4(), revision=2, fingerprint='sha256:' + 'c' * 64, kind='video',
    )
    item = MemoryRecord(
        seq=7,
        id=UUID('00000000-0000-0000-0000-000000000002'),
        projectId=PROJECT,
        kind='decision',
        status='active',
        scope=MemoryScope(),
        subject='a\u2028b "q" \\x',
        text='中文\n\t"quote" \\ 😀 \x00\x1f / <>&',
        summary='summary',
        evidence=(
            MemoryEvidence(
                turnId=uuid4(), conversationId=uuid4(), configFingerprint=FINGERPRINT,
                source='remember',
            ),
            MemoryEvidence(
                turnId=uuid4(), conversationId=uuid4(), configFingerprint='sha256:' + 'd' * 64,
                source='decision', assetRef=asset_ref,
            ),
        ),
        confidence=0.5,
        source='test',
        createdAt='2026-01-01T00:00:00Z',
        updatedAt='2026-01-01T00:00:00Z',
    )
    payload = {
        'renderer': 'opendirector:memory-render:v2',
        'records': [{
            'id': '00000000-0000-0000-0000-000000000002',
            'seq': 7,
            'kind': 'decision',
            'subject': 'a\u2028b "q" \\x',
            'text': '中文\n\t"quote" \\ 😀 \x00\x1f / <>&',
            'evidenceFingerprints': [
                [FINGERPRINT, None],
                ['sha256:' + 'd' * 64, 'sha256:' + 'c' * 64],
            ],
        }],
    }
    expected = 'sha256:' + sha256(json.dumps(
        payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
    ).encode('utf-8')).hexdigest()
    assert memory_version(fold([item])) == expected


def check_context_snapshot_file_mode_and_metadata_validation(tmp_path):
    from opendirector.infrastructure.memory_store import CONTEXT_INDEX_MAX_BYTES, CONTEXT_INDEX_VERSION

    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    store.append_record(record(1, kind='preference', text='rule'))
    versions, _ = store.read_versions()
    index = fold(versions)
    snapshot = agent_memory.build_context_snapshot(index)
    assert store.write_context_index(snapshot) is True
    assert (store.context_index_path.stat().st_mode & 0o777) == 0o600
    valid = json.loads(store.context_index_path.read_text(encoding='utf-8'))

    mutations = []
    extra = dict(valid)
    extra['extra'] = True
    mutations.append(extra)
    bad_version = dict(valid)
    bad_version['version'] = 'sha256:' + 'g' * 64
    bad_version['checksum'] = store._context_checksum(bad_version)
    mutations.append(bad_version)
    bad_signature = dict(valid)
    bad_signature['signature'] = [*valid['signature'][:-1], valid['signature'][-1] + 1]
    bad_signature['checksum'] = store._context_checksum(bad_signature)
    mutations.append(bad_signature)
    new_keys = {key: value for key, value in valid.items()}
    new_keys['v'] = CONTEXT_INDEX_VERSION + 1
    new_keys['checksum'] = store._context_checksum(new_keys)
    mutations.append(new_keys)
    old_renderer = dict(valid)
    old_renderer['renderer'] = 'opendirector:memory-render:v1'
    old_renderer['checksum'] = store._context_checksum(old_renderer)
    mutations.append(old_renderer)
    bad_observation_count = dict(valid)
    bad_observation_count['activeObservations'] = valid['sections']['observations']['total'] + 1
    bad_observation_count['checksum'] = store._context_checksum(bad_observation_count)
    mutations.append(bad_observation_count)
    negative_observation_count = dict(valid)
    negative_observation_count['activeObservations'] = -1
    negative_observation_count['checksum'] = store._context_checksum(negative_observation_count)
    mutations.append(negative_observation_count)
    bad_media = dict(valid)
    bad_media['media'] = {'complete': True, 'observations': {}, 'roles': {}, 'tombstones': 'bad'}
    bad_media['checksum'] = store._context_checksum(bad_media)
    mutations.append(bad_media)
    for mutation in mutations:
        store.context_index_path.write_text(json.dumps(mutation), encoding='utf-8')
        assert store.read_context_index() is None
    store.context_index_path.write_bytes(b'{"padding":"' + b'x' * CONTEXT_INDEX_MAX_BYTES + b'"}')
    assert store.read_context_index() is None
    store.context_index_path.write_bytes(b'\xff')
    assert store.read_context_index() is None


def check_render_envelope_matches_reference_budget_walk():
    records = [
        record(index, kind='decision', text=f'decision {index} ' + 'x' * (index * 17),
               updated=f'2026-01-01T00:00:{index:02d}Z')
        for index in range(1, 25)
    ]
    folded = fold(records)
    version = memory_version(folded)
    ordered = sorted(
        (item for item in folded.records.values() if item.status == 'active'),
        key=lambda item: (agent_memory.KIND_PRIORITY[item.kind], item.updatedAt, item.id.int),
    )
    lines = [f'- [decision] {item.text}' for item in ordered]
    for max_bytes in (0, 1, 60, 100, 500, 2048, 4094, 4096):
        rendered = render_envelope(records, [], max_bytes=max_bytes)
        budget = max(0, max_bytes)
        soft = min(ENVELOPE_SOFT_BYTES, budget)
        base = len(f'<memory version="{version}">'.encode('utf-8')) + 1 + len('</memory>'.encode('utf-8'))
        total = base
        chosen = []
        for line in lines:
            addition = len(line.encode('utf-8')) + 1
            if not chosen:
                addition += len('[decisions]'.encode('utf-8')) + 1
            if total + addition > soft and (chosen or total + addition > budget):
                break
            total += addition
            chosen.append(line)
        if not chosen:
            expected_text, expected_sections = '', ()
        else:
            expected_text = '\n'.join(
                [f'<memory version="{version}">', '[decisions]', *chosen, '</memory>'])
            expected_sections = ('decisions',)
        assert rendered.text == expected_text
        assert rendered.bytes == len(expected_text.encode('utf-8'))
        assert rendered.sections == expected_sections
        assert rendered.dropped == len(lines) - len(chosen)


def _load_benchmark_module():
    path = Path(__file__).resolve().parents[3] / 'scripts' / 'bench_agent_memory.py'
    spec = importlib.util.spec_from_file_location('bench_agent_memory_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_benchmark_cross_side_digest_mismatch_fails_despite_passing_local_checks():
    bench = _load_benchmark_module()
    first = render_envelope([record(1, kind='decision', text='alpha')])
    second = render_envelope([record(1, kind='decision', text='beta')])
    first_digest = bench._render_digest(first)
    second_digest = bench._render_digest(second)
    assert first_digest != second_digest

    def side(digest):
        return {
            'operations': {'render_cold_100': {'samples': [1.0]}},
            'digests': {'render_cold_100': digest},
            'checks': {'errors': 0, 'verified': 1},
            'errors': [],
        }

    candidate = bench.merge_results([side(first_digest)])
    baseline = bench.merge_results([side(first_digest)])
    assert bench.compare_output_digests(candidate, baseline) == []
    assert bench.result_errors(candidate, baseline, []) == 0

    mismatched = bench.merge_results([side(second_digest)])
    assert mismatched['checks']['errors'] == 0
    mismatches = bench.compare_output_digests(mismatched, baseline)
    assert mismatches == ['render_cold_100']
    assert bench.result_errors(mismatched, baseline, mismatches) > 0
    mixed = bench.merge_results([side(first_digest), side(second_digest)])
    assert mixed['digestErrors']
    assert bench.result_errors(mixed, baseline, []) > 0


# Memory extraction

CONVERSATION = UUID('22222222-2222-2222-2222-222222222222')
TURN = UUID('33333333-3333-3333-3333-333333333333')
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
    check_extract_turn_consumes_complete_turn_signals_only()
    check_extract_turn_reads_text_parts_from_structured_content()
    check_extract_turn_skips_non_complete_and_non_trigger_text()
    check_extract_turn_requires_published_asset_in_snapshot()


def check_extract_turn_consumes_complete_turn_signals_only():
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


def check_extract_turn_reads_text_parts_from_structured_content():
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


def check_extract_turn_skips_non_complete_and_non_trigger_text():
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


def check_extract_turn_requires_published_asset_in_snapshot():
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
    check_repeated_inputs_append_evidence_without_duplicate_active_records()
    check_config_change_downgrades_active_records_and_stays_read_only_on_read()
    check_tombstone_and_suppressed_records_do_not_resurrect()
    check_asset_reconciliation_and_read_time_validity()


def check_repeated_inputs_append_evidence_without_duplicate_active_records():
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


def check_config_change_downgrades_active_records_and_stays_read_only_on_read():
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


def check_tombstone_and_suppressed_records_do_not_resurrect():
    draft = extract_turn(inputs(message={'id': str(TURN), 'role': 'user', 'text': '记住：keep'}))[0]
    first = promote([draft], fold([]), config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:00Z')
    for status in ('tombstone', 'suppressed'):
        dead = first[0].model_copy(update={'seq': 2, 'status': status})
        index = fold([*first, dead])
        assert promote([draft], index, config_fingerprint=FINGERPRINT, now='2026-01-01T00:02:00Z') == []


def check_asset_reconciliation_and_read_time_validity():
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


def test_record_turn_writes_journal_state_and_events_without_creating_duplicates(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    check_record_turn_writes_journal_state_and_events_without_creating_duplicates(tmp_path)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_record_turn_stops_before_writing_when_deadline_expires_inside_the_worker(tmp_path, monkeypatch)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_record_turn_checks_deadline_before_each_record_append(tmp_path, monkeypatch)
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_record_turn_recovers_journal_sequence_after_timeout_following_journal_append(tmp_path, monkeypatch)


def check_record_turn_writes_journal_state_and_events_without_creating_duplicates(tmp_path):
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


def check_record_turn_stops_before_writing_when_deadline_expires_inside_the_worker(tmp_path, monkeypatch):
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


def check_record_turn_checks_deadline_before_each_record_append(tmp_path, monkeypatch):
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


def check_record_turn_recovers_journal_sequence_after_timeout_following_journal_append(tmp_path, monkeypatch):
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


def test_record_turn_tombstones_deleted_asset_on_next_complete_turn(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    check_record_turn_tombstones_deleted_asset_on_next_complete_turn(tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    check_transition_record_is_idempotent_and_project_scoped(tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    check_suppress_then_tombstone_and_project_mismatch(tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    check_record_turn_and_transition_refresh_context_snapshot(tmp_path)


def check_record_turn_tombstones_deleted_asset_on_next_complete_turn(tmp_path):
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


def check_transition_record_is_idempotent_and_project_scoped(tmp_path):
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


def check_suppress_then_tombstone_and_project_mismatch(tmp_path):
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


def test_decisions_for_turn_is_read_only_and_skips_invalidated(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    check_decisions_for_turn_is_read_only_and_skips_invalidated(tmp_path)
    check_extract_turn_includes_answered_decision_from_read_only_store()


def check_decisions_for_turn_is_read_only_and_skips_invalidated(tmp_path):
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


def check_extract_turn_includes_answered_decision_from_read_only_store():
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


def check_record_turn_and_transition_refresh_context_snapshot(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    settings = {
        'snapshot': snapshot(),
    }
    result = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=TURN,
        message={'id': str(TURN), 'role': 'user', 'text': '记住：keep'},
        reply={'status': 'complete', 'text': 'done'},
        preferences={'image': {'modelConfigId': 'cfg', 'modelName': 'M'}},
        config_fingerprint=FINGERPRINT,
        **settings,
    )
    assert store.context_index_path.exists()
    snapshot_data = MemoryStore(root).read_context_index()
    assert snapshot_data is not None
    assert snapshot_data['version'] == result['version']
    assert snapshot_data['active'] == 1
    assert snapshot_data['sections']['rules']['total'] == 1
    assert snapshot_data['sections']['observations']['total'] == 0
    assert not list(store.directory.glob('.opendirector-*.tmp'))
    entry = next(item for item in store.read_versions()[0] if item.kind == 'preference')
    updated, idempotent, version = transition_record(
        store, PROJECT, entry.id, 'tombstone', now='2026-01-01T00:05:00Z',
    )
    assert idempotent is False and updated.status == 'tombstone'
    transitioned = MemoryStore(root).read_context_index()
    assert transitioned is not None
    assert transitioned['version'] == version
    assert transitioned['active'] == 0
    assert transitioned['sections']['rules']['total'] == 0
    assert transitioned['sections']['observations']['total'] == 0
    context = agent_memory.prepare_memory_context(MemoryStore(root), 'auto')
    assert context.stats['version'] == version
    assert context.stats['records'] == transitioned['active']


def test_snapshot_refreshes_without_new_records_and_isolates_write_failure(tmp_path_factory):
    with pytest.MonkeyPatch.context() as monkeypatch:
        tmp_path = tmp_path_factory.mktemp('case')
        check_snapshot_refreshes_without_new_records_and_isolates_write_failure(tmp_path, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    check_idempotent_transition_refreshes_missing_snapshot(tmp_path)


def check_snapshot_refreshes_without_new_records_and_isolates_write_failure(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    first = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=TURN,
        message={'id': str(TURN), 'role': 'user', 'text': '记住：keep'},
        reply={'status': 'complete', 'text': 'done'},
        preferences={'image': {'modelConfigId': 'cfg', 'modelName': 'M'}},
        snapshot=snapshot(), config_fingerprint=FINGERPRINT,
    )
    assert store.read_context_index() is not None
    store.context_index_path.unlink()
    second = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=uuid4(),
        message={'id': str(uuid4()), 'role': 'user', 'text': 'no changes'},
        reply={'status': 'incomplete', 'text': 'pending'},
        snapshot=snapshot(), config_fingerprint=FINGERPRINT,
    )
    refreshed = MemoryStore(root).read_context_index()
    assert refreshed is not None
    assert refreshed['version'] == second['version'] == first['version']
    assert refreshed['active'] == 1
    store.context_index_path.unlink()

    def broken_write(self, snapshot):
        raise OSError('disk full')

    monkeypatch.setattr(MemoryStore, 'write_context_index', broken_write)
    third = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=uuid4(),
        message={'id': str(uuid4()), 'role': 'user', 'text': 'still no changes'},
        reply={'status': 'incomplete', 'text': 'pending'},
        snapshot=snapshot(), config_fingerprint=FINGERPRINT,
    )
    assert third['version'] == first['version']
    assert not store.context_index_path.exists()
    assert store.read_versions()[0]
    monkeypatch.undo()


def check_idempotent_transition_refreshes_missing_snapshot(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=TURN,
        message={'id': str(TURN), 'role': 'user', 'text': '记住：keep'},
        reply={'status': 'complete', 'text': 'done'},
        preferences={'image': {'modelConfigId': 'cfg', 'modelName': 'M'}},
        snapshot=snapshot(), config_fingerprint=FINGERPRINT,
    )
    entry = next(item for item in store.read_versions()[0] if item.kind == 'preference')
    updated, idempotent, version = transition_record(
        store, PROJECT, entry.id, 'tombstone', now='2026-01-01T00:05:00Z',
    )
    assert idempotent is False and updated.status == 'tombstone'
    store.context_index_path.unlink()
    again, repeated, repeated_version = transition_record(
        store, PROJECT, entry.id, 'tombstone', now='2026-01-01T00:06:00Z',
    )
    assert repeated is True and again.status == 'tombstone'
    assert repeated_version == version
    snapshot_data = MemoryStore(root).read_context_index()
    assert snapshot_data is not None
    assert snapshot_data['version'] == version
    assert snapshot_data['active'] == 0


def _observation(asset_ref, *, purpose='composition', structured=None, confidence=0.8,
                 method='vision-model'):
    return ObservationRecordInput(
        assetRef=asset_ref,
        purpose=purpose,
        structured=structured if structured is not None else {'summary': 'centered portrait'},
        confidence=confidence,
        method=method,
    )


def test_observation_input_validates_bounds_and_rejects_embedded_bytes():
    from opendirector.domain.creation.assets import AssetRef

    ref = AssetRef(assetId=uuid4(), revision=1, fingerprint=FINGERPRINT, kind='image')
    valid = _observation(ref, purpose='  composition  ', method=' vision-model ')
    assert valid.purpose == 'composition' and valid.method == 'vision-model'
    bad_values = [
        {'purpose': '   '},
        {'method': '\t'},
        {'confidence': 1.1},
        {'confidence': -0.1},
        {'structured': {}},
        {'structured': {'data': 'data:image/png;base64,AAAA'}},
        {'structured': {'bytes': 'A' * 128}},
        {'structured': {'lines': ['x' * 500 for _ in range(5)]}},
        {'structured': {'value': 'x' * 513}},
        {'structured': {'a': {'b': {'c': {'d': {'e': {'f': {'g': 1}}}}}}}},
    ]
    for changes in bad_values:
        with pytest.raises(ValidationError):
            _observation(ref, **changes)
    with pytest.raises(ValidationError):
        ObservationRecordInput(
            assetRef=ref, purpose='composition', structured={'summary': 'ok'},
            confidence=0.8, method='vision-model', extra=True,
        )
    good = _observation(ref, structured={'summary': 'ok', 'scores': [1, 2.5, True, None]})
    assert good.structured['summary'] == 'ok'


def test_record_observation_writes_journal_only_and_advances_cursor(tmp_path, monkeypatch):
    from opendirector.domain.creation.assets import AssetRef

    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'shadow')
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    asset_id = uuid4()
    fingerprint = 'sha256:' + 'f' * 64
    ref = AssetRef(assetId=asset_id, revision=2, fingerprint=fingerprint, kind='image')
    observation = _observation(ref)
    first = record_observation(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=TURN,
        observation=observation, asset_name='  shot.png  ', config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:00:00Z',
    )
    second = record_observation(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=uuid4(),
        observation=observation, asset_name='shot.png', config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:01:00Z',
    )
    assert first['status'] == 'recorded' and first['recorded'] is True
    assert first['journalSeq'] == 1 and second['journalSeq'] == 2
    assert first['assetId'] == str(asset_id) and first['fingerprint'] == fingerprint
    assert first['observationId'] != second['observationId']
    journal, corrupt = store.read_journal(CONVERSATION)
    assert not corrupt and len(journal) == 2
    assert all(isinstance(entry, MemoryObservationEntry) for entry in journal)
    assert journal[0].assetName == 'shot.png'
    assert journal[0].purpose == 'composition' and journal[0].method == 'vision-model'
    assert journal[0].configFingerprint == FINGERPRINT
    assert store.read_versions() == ([], False)
    assert not store.context_index_path.exists()
    state = store.read_state()
    assert state.seq == 0 and state.counts.active == 0
    assert state.conversations[str(CONVERSATION)].journalEvents == 2
    events = [json.loads(line) for line in store.events_path.read_text(encoding='utf-8').splitlines()]
    assert [event['type'] for event in events] == ['observation', 'observation']
    assert events[0]['assetId'] == str(asset_id) and events[0]['journalSeq'] == 1
    record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=TURN,
        message={'id': str(TURN), 'role': 'user', 'text': 'continue'},
        reply={'status': 'complete'}, snapshot=snapshot(asset(asset_id, fingerprint)),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:02:00Z',
    )
    mixed, corrupt = store.read_journal(CONVERSATION)
    assert not corrupt and [type(entry) for entry in mixed[:2]] == [MemoryObservationEntry, MemoryObservationEntry]
    assert isinstance(mixed[-1], MemoryJournalEntry)
    assert [entry.seq for entry in mixed] == [1, 2, 3]


def test_single_turn_observation_with_current_reference_promotes_and_injects_next_turn(
    tmp_path, monkeypatch,
):
    from opendirector.domain.creation.assets import AssetRef

    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    root = tmp_path / 'single-turn'
    root.mkdir()
    store = MemoryStore(root)
    asset_id = uuid4()
    fingerprint = 'sha256:' + 'c' * 64
    ref = AssetRef(assetId=asset_id, revision=1, fingerprint=fingerprint, kind='image')
    observation = _observation(ref)
    assets = snapshot(asset(asset_id, fingerprint))
    reference = _reference('Hero', asset_id, fingerprint)
    turn = uuid4()
    record_observation(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=turn,
        observation=observation, asset_name='shot.png', config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:00:00Z',
    )
    result = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=turn,
        message={'id': str(turn), 'role': 'user', 'text': 'look closely'},
        reply={'status': 'complete'}, snapshot=assets, refs=(reference,),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:01Z',
    )
    assert result['records'] == 1
    versions, corrupt = store.read_versions()
    assert not corrupt and len(versions) == 1
    promoted = versions[0]
    assert promoted.kind == 'observation' and promoted.status == 'active'
    assert promoted.source == 'deterministic:v1:observation:vision-model'
    assert promoted.subject.startswith(f'observation.{asset_id}.')
    assert promoted.summary == 'composition: centered portrait'
    assert len(promoted.evidence) == 1
    assert promoted.evidence[0].source == 'observation-record'
    assert promoted.evidence[0].assetRef == ref
    assert promoted.evidence[0].turnId == turn

    next_turn = uuid4()
    follow = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=next_turn,
        message={'id': str(next_turn), 'role': 'user', 'text': 'continue'},
        reply={'status': 'complete'}, snapshot=assets, refs=(),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:01:00Z',
    )
    assert follow['records'] == 0
    assert len(store.read_versions()[0]) == 1
    context = prepare_memory_context(
        MemoryStore(root), 'auto', references=[reference, reference], assets=assets.assets,
    )
    cards = _card_payloads(context.prefix)
    assert len(cards) == 1
    assert cards[0]['assetId'] == str(asset_id)
    assert cards[0]['fingerprint'] == fingerprint
    assert cards[0]['status'] == 'current'
    assert cards[0]['observation'] == 'composition: centered portrait'
    assert context.prefix.count('"observation":"composition: centered portrait"') == 1
    assert context.active_observations == 1
    audit = build_turn_audit(
        memory_mode='auto',
        memory_context=context,
        capability=None,
        runtime='default',
        model='vision-model',
        config_fingerprint=FINGERPRINT,
    )
    assert audit['memory']['activeObservations'] == 1
    assert audit['memory']['envelope']['injected'] is True
    assert audit['memory']['cards'] == [{
        'assetId': str(asset_id),
        'fingerprint': fingerprint,
        'status': 'current',
        'role': 'reference',
    }]


def test_failed_turn_reference_does_not_promote_single_turn_observation(tmp_path, monkeypatch):
    from opendirector.domain.creation.assets import AssetRef

    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    root = tmp_path / 'failed-turn'
    root.mkdir()
    store = MemoryStore(root)
    asset_id = uuid4()
    fingerprint = 'sha256:' + 'd' * 64
    ref = AssetRef(assetId=asset_id, revision=1, fingerprint=fingerprint, kind='image')
    observation = _observation(ref)
    assets = snapshot(asset(asset_id, fingerprint))
    reference = _reference('Hero', asset_id, fingerprint)
    failed_turn = uuid4()
    record_observation(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=failed_turn,
        observation=observation, asset_name='shot.png', config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:00:00Z',
    )
    record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=failed_turn,
        message={'id': str(failed_turn), 'role': 'user', 'text': 'look closely'},
        reply={'status': 'failed'}, snapshot=assets, refs=(reference,),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:01Z',
    )
    next_turn = uuid4()
    result = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=next_turn,
        message={'id': str(next_turn), 'role': 'user', 'text': 'continue'},
        reply={'status': 'complete'}, snapshot=assets, refs=(),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:01:00Z',
    )
    assert result['records'] == 0
    assert store.read_versions()[0] == []


@pytest.mark.parametrize('status', ('cancelled', 'failed', 'interrupted'))
def test_incomplete_turn_observation_does_not_promote_after_later_reference(
    tmp_path, monkeypatch, status,
):
    from opendirector.domain.creation.assets import AssetRef

    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    root = tmp_path / status
    root.mkdir()
    store = MemoryStore(root)
    asset_id = uuid4()
    fingerprint = 'sha256:' + 'a' * 64
    ref = AssetRef(assetId=asset_id, revision=1, fingerprint=fingerprint, kind='image')
    observation = _observation(ref)
    assets = snapshot(asset(asset_id, fingerprint))
    reference = _reference('Hero', asset_id, fingerprint)
    first_turn = uuid4()
    record_observation(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=first_turn,
        observation=observation, asset_name='shot.png', config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:00:00Z',
    )
    record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=first_turn,
        message={'id': str(first_turn), 'role': 'user', 'text': 'look'},
        reply={'status': status}, snapshot=assets, refs=(),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:01Z',
    )
    next_turn = uuid4()
    result = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=next_turn,
        message={'id': str(next_turn), 'role': 'user', 'text': 'use it'},
        reply={'status': 'complete'}, snapshot=assets, refs=(reference,),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:01:00Z',
    )
    assert result['records'] == 0
    assert store.read_versions()[0] == []


def test_observations_across_incomplete_turns_do_not_promote(tmp_path, monkeypatch):
    from opendirector.domain.creation.assets import AssetRef

    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    root = tmp_path / 'incomplete-turns'
    root.mkdir()
    store = MemoryStore(root)
    asset_id = uuid4()
    fingerprint = 'sha256:' + 'b' * 64
    ref = AssetRef(assetId=asset_id, revision=1, fingerprint=fingerprint, kind='image')
    observation = _observation(ref)
    assets = snapshot(asset(asset_id, fingerprint))
    for offset in range(2):
        turn = uuid4()
        record_observation(
            store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=turn,
            observation=observation, asset_name='shot.png', config_fingerprint=FINGERPRINT,
            now=f'2026-01-01T00:0{offset}:00Z',
        )
        record_turn(
            store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=turn,
            message={'id': str(turn), 'role': 'user', 'text': 'look'},
            reply={'status': 'failed'}, snapshot=assets, refs=(),
            config_fingerprint=FINGERPRINT, now=f'2026-01-01T00:0{offset}:01Z',
        )
    final_turn = uuid4()
    result = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=final_turn,
        message={'id': str(final_turn), 'role': 'user', 'text': 'continue'},
        reply={'status': 'complete'}, snapshot=assets, refs=(),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:02:00Z',
    )
    assert result['records'] == 0
    assert store.read_versions()[0] == []


@pytest.mark.parametrize('status', ('failed', 'stopped'))
@pytest.mark.parametrize('field', ('refs', 'published_assets'))
def test_incomplete_turn_reference_or_publish_does_not_promote_complete_observation(
    tmp_path, monkeypatch, status, field,
):
    from opendirector.domain.creation.assets import AssetRef

    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    root = tmp_path / f'{status}-{field}'
    root.mkdir()
    store = MemoryStore(root)
    asset_id = uuid4()
    fingerprint = 'sha256:' + 'f' * 64
    ref = AssetRef(assetId=asset_id, revision=1, fingerprint=fingerprint, kind='image')
    observation = _observation(ref)
    assets = snapshot(asset(asset_id, fingerprint))
    reference = _reference('Hero', asset_id, fingerprint)
    observed_turn = uuid4()
    record_observation(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=observed_turn,
        observation=observation, asset_name='shot.png', config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:00:00Z',
    )
    first = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=observed_turn,
        message={'id': str(observed_turn), 'role': 'user', 'text': 'look'},
        reply={'status': 'complete'}, snapshot=assets, refs=(),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:01Z',
    )
    assert first['records'] == 0
    incomplete_turn = uuid4()
    record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=incomplete_turn,
        message={'id': str(incomplete_turn), 'role': 'user', 'text': 'look again'},
        reply={'status': status}, snapshot=assets,
        refs=(reference,) if field == 'refs' else (),
        published_assets=(
            ({'id': str(asset_id), 'fingerprint': fingerprint},)
            if field == 'published_assets' else ()
        ),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:01:00Z',
    )
    final_turn = uuid4()
    result = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=final_turn,
        message={'id': str(final_turn), 'role': 'user', 'text': 'continue'},
        reply={'status': 'complete'}, snapshot=assets, refs=(),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:02:00Z',
    )
    assert result['records'] == 0
    assert store.read_versions()[0] == []


def test_observation_without_complete_turn_entry_does_not_promote(tmp_path, monkeypatch):
    from opendirector.domain.creation.assets import AssetRef

    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    asset_id = uuid4()
    fingerprint = 'sha256:' + '9' * 64
    ref = AssetRef(assetId=asset_id, revision=1, fingerprint=fingerprint, kind='image')
    observation = _observation(ref)
    assets = snapshot(asset(asset_id, fingerprint))
    reference = _reference('Hero', asset_id, fingerprint)

    reference_root = tmp_path / 'orphan-reference'
    reference_root.mkdir()
    reference_store = MemoryStore(reference_root)
    record_observation(
        reference_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=uuid4(),
        observation=observation, asset_name='shot.png', config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:00:00Z',
    )
    reference_turn = uuid4()
    result = record_turn(
        reference_store, project_id=PROJECT, conversation_id=CONVERSATION,
        turn_id=reference_turn,
        message={'id': str(reference_turn), 'role': 'user', 'text': 'use it'},
        reply={'status': 'complete'}, snapshot=assets, refs=(reference,),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:01:00Z',
    )
    assert result['records'] == 0
    assert reference_store.read_versions()[0] == []

    repeat_root = tmp_path / 'orphan-repeat'
    repeat_root.mkdir()
    repeat_store = MemoryStore(repeat_root)
    record_observation(
        repeat_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=uuid4(),
        observation=observation, asset_name='shot.png', config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:00:00Z',
    )
    current = uuid4()
    record_observation(
        repeat_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=current,
        observation=observation, asset_name='shot.png', config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:01:00Z',
    )
    result = record_turn(
        repeat_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=current,
        message={'id': str(current), 'role': 'user', 'text': 'same observation'},
        reply={'status': 'complete'}, snapshot=assets, refs=(),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:01:01Z',
    )
    assert result['records'] == 0
    assert repeat_store.read_versions()[0] == []


@pytest.mark.parametrize('field', ('refs', 'published_assets'))
def test_id_only_current_reference_or_publish_does_not_promote_single_turn_observation(
    tmp_path, monkeypatch, field,
):
    from opendirector.domain.creation.assets import AssetRef

    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    root = tmp_path / f'current-id-only-{field}'
    root.mkdir()
    store = MemoryStore(root)
    asset_id = uuid4()
    fingerprint = 'sha256:' + '1' * 64
    ref = AssetRef(assetId=asset_id, revision=2, fingerprint=fingerprint, kind='image')
    observation = _observation(ref)
    assets = snapshot(asset(asset_id, fingerprint, revision=2))
    turn = uuid4()
    record_observation(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=turn,
        observation=observation, asset_name='shot.png', config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:00:00Z',
    )
    result = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=turn,
        message={'id': str(turn), 'role': 'user', 'text': 'look closely'},
        reply={'status': 'complete'}, snapshot=assets,
        refs=({'assetId': str(asset_id), 'revision': 1},) if field == 'refs' else (),
        published_assets=(
            ({'id': str(asset_id), 'name': 'shot.png'},)
            if field == 'published_assets' else ()
        ),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:01Z',
    )
    records = store.read_versions()[0]
    assert all(item.kind != 'observation' for item in records)
    if field == 'refs':
        assert result['records'] == 0 and records == []


@pytest.mark.parametrize('field', ('refs', 'published_assets'))
def test_id_only_historical_complete_reference_or_publish_does_not_promote_single_turn_observation(
    tmp_path, field,
):
    from opendirector.domain.creation.assets import AssetRef

    root = tmp_path / f'historical-id-only-{field}'
    root.mkdir()
    store = MemoryStore(root)
    asset_id = uuid4()
    fingerprint = 'sha256:' + '2' * 64
    ref = AssetRef(assetId=asset_id, revision=2, fingerprint=fingerprint, kind='image')
    observation = _observation(ref)
    assets = snapshot(asset(asset_id, fingerprint, revision=2))
    history = uuid4()
    record_observation(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=history,
        observation=observation, asset_name='shot.png', config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:00:00Z',
    )
    entries, corrupt = store.read_journal(CONVERSATION)
    assert not corrupt and len(entries) == 1
    turn_entry = MemoryJournalEntry(
        id=journal_id(history, 'turn', 'turn', 2, f'{history}:2'),
        seq=2,
        at='2026-01-01T00:00:01Z',
        conversationId=CONVERSATION,
        turnId=history,
        status='complete',
        refs=({'assetId': str(asset_id), 'revision': 1},) if field == 'refs' else (),
        publishedAssets=(
            ({'id': str(asset_id), 'name': 'shot.png'},)
            if field == 'published_assets' else ()
        ),
    )
    drafts = extract_turn(inputs(
        turn_id=uuid4(),
        message={'id': str(uuid4()), 'role': 'user', 'text': 'continue'},
        reply={'status': 'complete'},
        snapshot=assets,
        journal_entries=(*entries, turn_entry),
    ))
    assert drafts == []


def test_observation_promotion_requires_repeat_reference_and_current_fingerprint(tmp_path, monkeypatch):
    from opendirector.domain.creation.assets import AssetRef

    monkeypatch.setenv('OPENDIRECTOR_MEMORY', 'auto')
    root = tmp_path / 'project'
    root.mkdir()
    store = MemoryStore(root)
    asset_id = uuid4()
    fingerprint = 'sha256:' + 'e' * 64
    ref = AssetRef(assetId=asset_id, revision=1, fingerprint=fingerprint, kind='image')
    observation = _observation(ref)
    assets = snapshot(asset(asset_id, fingerprint))
    reference = _reference('Hero', asset_id, fingerprint)

    first_turn = uuid4()
    record_observation(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=first_turn,
        observation=observation, asset_name='shot.png', config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:00:00Z',
    )
    result = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=first_turn,
        message={'id': str(first_turn), 'role': 'user', 'text': 'look'},
        reply={'status': 'complete'}, snapshot=assets, refs=(),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:01Z',
    )
    assert result['records'] == 0
    assert store.read_versions() == ([], False)

    second_turn = uuid4()
    result = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=second_turn,
        message={'id': str(second_turn), 'role': 'user', 'text': 'use it again'},
        reply={'status': 'complete'}, snapshot=assets, refs=(reference,),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:01:00Z',
    )
    assert result['records'] == 1
    versions, _ = store.read_versions()
    assert len(versions) == 1
    promoted = versions[0]
    assert promoted.kind == 'observation' and promoted.status == 'active'
    assert promoted.source == 'deterministic:v1:observation:vision-model'
    assert promoted.subject.startswith(f'observation.{asset_id}.')
    assert promoted.summary == 'composition: centered portrait'
    assert len(promoted.evidence) == 1
    assert promoted.evidence[0].source == 'observation-record'
    assert promoted.evidence[0].assetRef == ref
    assert promoted.evidence[0].turnId == first_turn

    repeat = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=uuid4(),
        message={'id': str(uuid4()), 'role': 'user', 'text': 'no change'},
        reply={'status': 'complete'}, snapshot=assets, config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:02:00Z',
    )
    assert repeat['records'] == 0
    assert len(store.read_versions()[0]) == 1
    context = prepare_memory_context(
        MemoryStore(root), 'auto', references=[reference], assets=assets.assets,
    )
    cards = _card_payloads(context.prefix)
    assert len(cards) == 1
    assert cards[0]['status'] == 'current'
    assert cards[0]['observation'] == 'composition: centered portrait'
    snapshot_data = MemoryStore(root).read_context_index()
    assert snapshot_data['media']['observations'][f'{asset_id}|{fingerprint}'] == 'composition: centered portrait'

    other_root = tmp_path / 'repeat'
    other_root.mkdir()
    other_store = MemoryStore(other_root)
    repeated = uuid4()
    record_observation(
        other_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=TURN,
        observation=observation, config_fingerprint=FINGERPRINT,
    )
    first_repeat = record_turn(
        other_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=TURN,
        message={'id': str(TURN), 'role': 'user', 'text': 'first observation'},
        reply={'status': 'complete'}, snapshot=assets, config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:00:01Z',
    )
    assert first_repeat['records'] == 0
    record_observation(
        other_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=repeated,
        observation=observation, config_fingerprint=FINGERPRINT,
    )
    result = record_turn(
        other_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=repeated,
        message={'id': str(repeated), 'role': 'user', 'text': 'same observation'},
        reply={'status': 'complete'}, snapshot=assets, config_fingerprint=FINGERPRINT,
        now='2026-01-01T00:01:00Z',
    )
    assert result['records'] == 2
    latest = sorted(other_store.read_versions()[0], key=lambda item: item.seq)[-1]
    assert latest.kind == 'observation' and latest.status == 'active'
    assert len(latest.evidence) == 2
    assert {item.turnId for item in latest.evidence} == {TURN, repeated}

    stale_root = tmp_path / 'stale'
    stale_root.mkdir()
    stale_store = MemoryStore(stale_root)
    record_observation(
        stale_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=TURN,
        observation=observation, config_fingerprint=FINGERPRINT,
    )
    first_stale = record_turn(
        stale_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=TURN,
        message={'id': str(TURN), 'role': 'user', 'text': 'first observation'},
        reply={'status': 'complete'}, snapshot=assets, refs=(),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:00:01Z',
    )
    assert first_stale['records'] == 0
    stale_result = record_turn(
        stale_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=uuid4(),
        message={'id': str(uuid4()), 'role': 'user', 'text': 'changed'},
        reply={'status': 'complete'},
        snapshot=snapshot(asset(asset_id, 'sha256:' + 'd' * 64)), refs=(reference,),
        config_fingerprint=FINGERPRINT,
    )
    assert stale_result['records'] == 0
    other_fp_result = record_turn(
        stale_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=uuid4(),
        message={'id': str(uuid4()), 'role': 'user', 'text': 'other config'},
        reply={'status': 'complete'}, snapshot=assets, refs=(reference,),
        config_fingerprint=OTHER_FINGERPRINT,
    )
    assert other_fp_result['records'] == 0

    tombstones = record_turn(
        store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=uuid4(),
        message={'id': str(uuid4()), 'role': 'user', 'text': 'delete asset'},
        reply={'status': 'complete'}, snapshot=snapshot(),
        config_fingerprint=FINGERPRINT, now='2026-01-01T00:03:00Z',
    )
    assert tombstones['tombstoned'] == 1
    latest = fold(store.read_versions()[0]).records[str(promoted.id)]
    assert latest.status == 'tombstone'

    suppressed_root = tmp_path / 'suppressed'
    suppressed_root.mkdir()
    suppressed_store = MemoryStore(suppressed_root)
    for offset in range(2):
        turn = uuid4()
        record_observation(
            suppressed_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=turn,
            observation=observation, config_fingerprint=FINGERPRINT,
            now=f'2026-01-01T00:0{offset}:00Z',
        )
        record_turn(
            suppressed_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=turn,
            message={'id': str(turn), 'role': 'user', 'text': 'promote'},
            reply={'status': 'complete'}, snapshot=assets, config_fingerprint=FINGERPRINT,
            now=f'2026-01-01T00:0{offset}:01Z',
        )
    observation_record = sorted(suppressed_store.read_versions()[0], key=lambda item: item.seq)[-1]
    transition_record(suppressed_store, PROJECT, observation_record.id, 'suppressed')
    revived = record_turn(
        suppressed_store, project_id=PROJECT, conversation_id=CONVERSATION, turn_id=uuid4(),
        message={'id': str(uuid4()), 'role': 'user', 'text': 'again'},
        reply={'status': 'complete'}, snapshot=assets, refs=(reference,),
        config_fingerprint=FINGERPRINT,
    )
    assert revived['records'] == 0
    folded = fold(suppressed_store.read_versions()[0]).records[str(observation_record.id)]
    assert folded.status == 'suppressed'
