from __future__ import annotations

import bisect
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Mapping
from uuid import UUID

from filelock import Timeout as FileLockTimeout

from opendirector.domain.creation.assets import AssetRef
from opendirector.domain.memory import (
    MemoryConversationState,
    MemoryCounts,
    MemoryEvidence,
    MemoryJournalEntry,
    MemoryRecord,
    MemoryState,
    config_fingerprint as compute_config_fingerprint,
    journal_id,
    normalize_text,
    record_id,
)
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.memory_store import MemoryCorrupt, MemoryStore

logger = logging.getLogger(__name__)

MEMORY_ENV = 'OPENDIRECTOR_MEMORY'
MEMORY_MODES = frozenset({'off', 'shadow', 'auto'})
MEMORY_SEPARATOR = '\n\n'
ENVELOPE_SOFT_BYTES = 2048
ENVELOPE_HARD_BYTES = 4096
EXTRACTION_TIMEOUT_SECONDS = 8
RECORD_COMPACT_BYTES = 4 * 1024 * 1024
RECORD_VERSION_RATIO = 8
RENDERER_VERSION = 'opendirector:memory-render:v1'
REMEMBER_PATTERN = re.compile(r'^(?:记住|remember(?![A-Za-z]))[:：]?\s*', re.IGNORECASE)
KIND_PRIORITY = {
    'constraint': 0,
    'preference': 1,
    'correction': 2,
    'observation': 3,
    'fact': 4,
    'decision': 5,
}
SECTION_FOR_KIND = {
    'constraint': 'rules',
    'preference': 'rules',
    'correction': 'observations',
    'observation': 'observations',
    'fact': 'observations',
    'decision': 'decisions',
}


@dataclass(frozen=True)
class MemoryIndex:
    records: dict[str, MemoryRecord]
    seq: int


@dataclass(frozen=True)
class MemoryDraft:
    project_id: UUID
    kind: str
    subject: str
    text: str
    summary: str
    evidence: MemoryEvidence
    confidence: float
    source: str
    status: str = 'active'
    supersedes: UUID | None = None


@dataclass(frozen=True)
class MemoryTurnInput:
    project_id: UUID
    conversation_id: UUID
    turn_id: UUID
    message: dict
    reply: dict
    preferences: dict = field(default_factory=dict)
    published_assets: tuple[dict, ...] = ()
    decisions: tuple[dict, ...] = ()
    snapshot: object | None = None
    config_fingerprint: str = ''


@dataclass(frozen=True)
class RenderedEnvelope:
    text: str
    version: str
    bytes: int
    sections: tuple[str, ...]
    dropped: int


@dataclass(frozen=True)
class MemoryContext:
    prefix: str
    reserve: int
    version: str | None
    stats: dict
    event: dict | None = None


def memory_mode() -> str:
    value = os.environ.get(MEMORY_ENV, 'off').strip().lower()
    return value if value in MEMORY_MODES else 'off'


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _truncate(value: str, limit: int) -> str:
    text = str(value or '').strip()
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[:limit - 1].rstrip() + '…'


def _clean_line(value: str) -> str:
    return ' '.join(str(value or '').split())


def asset_entries(snapshot: object | None) -> dict[str, dict]:
    entries: dict[str, dict] = {}
    for asset in getattr(snapshot, 'assets', ()) or ():
        asset_id = getattr(asset, 'id', None)
        if asset_id is None:
            continue
        entries[str(asset_id)] = {
            'id': asset_id,
            'revision': int(getattr(asset, 'revision', 0) or 0),
            'fingerprint': str(getattr(asset, 'fingerprint', '')),
            'kind': str(getattr(asset, 'kind', '')),
            'name': str(getattr(asset, 'name', '') or ''),
        }
    return entries


def fold(records) -> MemoryIndex:
    iterable = records.values() if isinstance(records, Mapping) else records
    by_id: dict[str, MemoryRecord] = {}
    seq = 0
    for item in iterable:
        record = item if isinstance(item, MemoryRecord) else MemoryRecord.model_validate(item)
        seq = max(seq, record.seq)
        key = str(record.id)
        existing = by_id.get(key)
        if existing is None or record.seq >= existing.seq:
            by_id[key] = record
    return MemoryIndex(records=by_id, seq=seq)


def record_counts(index: MemoryIndex) -> MemoryCounts:
    counts = {status: 0 for status in MemoryCounts.model_fields}
    for record in index.records.values():
        if record.status in counts:
            counts[record.status] += 1
    return MemoryCounts(**counts)


def memory_version(index: MemoryIndex | list[MemoryRecord]) -> str:
    folded = index if isinstance(index, MemoryIndex) else fold(index)
    rows = []
    for record in folded.records.values():
        if record.status != 'active':
            continue
        evidence = sorted(
            {
                (
                    item.configFingerprint,
                    item.assetRef.fingerprint if item.assetRef is not None else None,
                )
                for item in record.evidence
            }
        )
        rows.append({
            'id': str(record.id),
            'seq': record.seq,
            'kind': record.kind,
            'subject': record.subject,
            'text': record.text,
            'evidenceFingerprints': [list(pair) for pair in evidence],
        })
    rows.sort(key=lambda row: row['id'])
    payload = {'renderer': RENDERER_VERSION, 'records': rows}
    encoded = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return 'sha256:' + sha256(encoded).hexdigest()


def build_state(
    index: MemoryIndex,
    previous: MemoryState | None,
    *,
    conversation_id: UUID | str | None = None,
    turn_id: UUID | str | None = None,
    injected_version: str | None = None,
    journal_seq: int | None = None,
    config_fingerprint: str | None = None,
) -> MemoryState:
    conversations = dict(previous.conversations) if previous is not None else {}
    if conversation_id is not None:
        key = str(UUID(str(conversation_id)))
        prior = conversations.get(key) or MemoryConversationState()
        updates = {}
        if turn_id is not None:
            updates['lastTurnId'] = UUID(str(turn_id))
        if injected_version is not None:
            updates['lastInjectedVersion'] = injected_version
        if journal_seq is not None:
            updates['journalEvents'] = journal_seq
        conversations[key] = prior.model_copy(update=updates)
    fingerprint = config_fingerprint if config_fingerprint is not None else (
        previous.configFingerprint if previous is not None else None
    )
    return MemoryState(
        seq=index.seq,
        version=memory_version(index),
        counts=record_counts(index),
        conversations=conversations,
        configFingerprint=fingerprint,
    )


def _evidence_key(evidence: MemoryEvidence) -> tuple:
    ref = evidence.assetRef
    return (
        str(evidence.turnId),
        evidence.source,
        str(ref.assetId) if ref is not None else None,
        ref.revision if ref is not None else None,
        ref.fingerprint if ref is not None else None,
    )


def _merge_evidence(existing: tuple[MemoryEvidence, ...], incoming: MemoryEvidence) -> tuple[tuple[MemoryEvidence, ...], bool]:
    keys = {_evidence_key(item) for item in existing}
    if _evidence_key(incoming) in keys:
        return existing, False
    return (*existing, incoming), True


def _draft_key(kind: str, subject: str, text: str) -> tuple[str, str, str]:
    return kind, subject, normalize_text(text)


def _evidence(inputs: MemoryTurnInput, source: str, **extra) -> MemoryEvidence:
    return MemoryEvidence(
        turnId=inputs.turn_id,
        conversationId=inputs.conversation_id,
        configFingerprint=inputs.config_fingerprint,
        source=source,
        **extra,
    )


def _message_text(message: Mapping) -> str:
    content = message.get('content')
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        joined = ''.join(
            part.get('text')
            for part in content
            if isinstance(part, Mapping)
            and part.get('type') == 'text'
            and isinstance(part.get('text'), str)
        )
        if joined.strip():
            return joined.strip()
    text = message.get('text')
    return text.strip() if isinstance(text, str) else ''


def extract_turn(inputs: MemoryTurnInput) -> list[MemoryDraft]:
    reply = inputs.reply if isinstance(inputs.reply, Mapping) else {}
    if reply.get('status') != 'complete':
        return []
    message = inputs.message if isinstance(inputs.message, Mapping) else {}
    drafts: list[MemoryDraft] = []
    for kind in sorted(inputs.preferences or {}):
        preference = inputs.preferences.get(kind)
        if not isinstance(preference, Mapping):
            continue
        model_name = preference.get('modelName') or preference.get('modelConfigId') or preference.get('modelId')
        if not model_name:
            continue
        label = str(model_name)
        drafts.append(MemoryDraft(
            project_id=inputs.project_id,
            kind='preference',
            subject=f'model.{kind}',
            text=f'用户为 {kind} 生成选择 {label}',
            summary=f'{kind} → {label}',
            evidence=_evidence(inputs, 'preference-change'),
            confidence=0.9,
            source='deterministic:v1:preference-change',
        ))
    assets = asset_entries(inputs.snapshot)
    published = sorted(
        (item for item in inputs.published_assets or () if isinstance(item, Mapping)),
        key=lambda item: (str(item.get('name', '')), str(item.get('id', ''))),
    )
    for item in published:
        asset_id = str(item.get('id', ''))
        asset = assets.get(asset_id)
        if asset is None:
            continue
        name = str(item.get('name') or asset['name'] or asset_id)
        try:
            ref = AssetRef(
                assetId=UUID(asset_id),
                revision=asset['revision'],
                fingerprint=asset['fingerprint'],
                kind=asset['kind'],
            )
        except (ValueError, TypeError):
            continue
        drafts.append(MemoryDraft(
            project_id=inputs.project_id,
            kind='fact',
            subject=f'asset.{asset_id}',
            text=f'发布的素材：{name}',
            summary=f'{asset["kind"]} · {name}',
            evidence=_evidence(inputs, 'published-asset', assetRef=ref, assetName=name, assetRole='output'),
            confidence=0.95,
            source='deterministic:v1:published-asset',
        ))
    decisions = sorted(
        (item for item in inputs.decisions or () if isinstance(item, Mapping)),
        key=lambda item: str(item.get('requestId', '')),
    )
    for decision in decisions:
        request_id = str(decision.get('requestId') or '')
        answers = decision.get('answers') or []
        if not request_id or not answers:
            continue
        questions = {
            str(question.get('id')): str(question.get('question') or question.get('id'))
            for question in decision.get('questions') or ()
            if isinstance(question, Mapping)
        }
        parts = []
        for answer in sorted(
            (item for item in answers if isinstance(item, Mapping)),
            key=lambda item: str(item.get('questionId', '')),
        ):
            question_id = str(answer.get('questionId') or '')
            display = answer.get('displayText') or answer.get('customText') or ', '.join(
                str(item) for item in (answer.get('selectedLabels') or answer.get('selectedOptionIds') or ())
            )
            display = str(display or '').strip()
            if not display:
                continue
            prompt = questions.get(question_id, question_id)
            parts.append(f'{prompt}: {display}')
        if not parts:
            continue
        combined = '；'.join(parts)
        drafts.append(MemoryDraft(
            project_id=inputs.project_id,
            kind='decision',
            subject=f'decision.{request_id}',
            text=_truncate(f'决策 {request_id}: {combined}', 2000),
            summary=_truncate(combined, 300),
            evidence=_evidence(inputs, 'decision'),
            confidence=0.95,
            source='deterministic:v1:decision',
        ))
    content = _message_text(message)
    if message.get('revisionOf') and content:
        text = _truncate(content, 500)
        drafts.append(MemoryDraft(
            project_id=inputs.project_id,
            kind='correction',
            subject='revision',
            text=text,
            summary=_truncate(text, 200),
            evidence=_evidence(inputs, 'revision'),
            confidence=0.5,
            source='deterministic:v1:revision',
            status='candidate',
        ))
    remembered_match = REMEMBER_PATTERN.match(content) if content else None
    if remembered_match is not None:
        remembered = content[remembered_match.end():].strip()
        if remembered:
            text = _truncate(remembered, 500)
            drafts.append(MemoryDraft(
                project_id=inputs.project_id,
                kind='fact',
                subject='remember',
                text=text,
                summary=_truncate(text, 200),
                evidence=_evidence(inputs, 'remember'),
                confidence=0.5,
                source='deterministic:v1:remember',
                status='candidate',
            ))
    return drafts


def _same_identity(record: MemoryRecord, draft: MemoryDraft) -> bool:
    return (
        record.projectId == draft.project_id
        and record.kind == draft.kind
        and record.subject == draft.subject
        and normalize_text(record.text) == normalize_text(draft.text)
    )


def promote(
    drafts: list[MemoryDraft],
    index: MemoryIndex,
    *,
    config_fingerprint: str | None = None,
    now: str | None = None,
) -> list[MemoryRecord]:
    timestamp = now or now_iso()
    current = dict(index.records)
    seq = index.seq
    new_versions: list[MemoryRecord] = []

    def emit_update(record: MemoryRecord, **updates) -> MemoryRecord:
        nonlocal seq
        seq += 1
        updated = record.model_copy(update={'seq': seq, 'updatedAt': timestamp, **updates})
        new_versions.append(updated)
        current[str(updated.id)] = updated
        return updated

    def emit_new(draft: MemoryDraft, supersedes: UUID | None = None) -> MemoryRecord:
        nonlocal seq
        seq += 1
        record = MemoryRecord(
            seq=seq,
            id=record_id(draft.project_id, draft.kind, draft.subject, draft.text),
            projectId=draft.project_id,
            kind=draft.kind,
            status=draft.status,
            subject=draft.subject,
            text=draft.text,
            summary=draft.summary,
            evidence=(draft.evidence,),
            confidence=draft.confidence,
            source=draft.source,
            supersedes=supersedes,
            createdAt=timestamp,
            updatedAt=timestamp,
        )
        new_versions.append(record)
        current[str(record.id)] = record
        return record

    if config_fingerprint:
        for key in sorted(current):
            record = current[key]
            if record.status != 'active' or not record.evidence:
                continue
            if record.evidence[-1].configFingerprint != config_fingerprint:
                emit_update(record, status='candidate')

    for draft in drafts:
        exact_id = str(record_id(draft.project_id, draft.kind, draft.subject, draft.text))
        existing = current.get(exact_id)
        if existing is None:
            matches = [record for record in current.values() if _same_identity(record, draft)]
            if matches:
                existing = sorted(matches, key=lambda item: (item.seq, str(item.id)))[-1]
        if draft.kind == 'preference' and draft.status == 'active':
            active_same_subject = sorted(
                (
                    record for record in current.values()
                    if record.projectId == draft.project_id
                    and record.kind == 'preference'
                    and record.subject == draft.subject
                    and record.status == 'active'
                ),
                key=lambda item: (item.seq, str(item.id)),
            )
            for old in active_same_subject:
                if normalize_text(old.text) == normalize_text(draft.text):
                    existing = old
                else:
                    emit_update(old, status='superseded')
        if existing is not None and existing.status in {'tombstone', 'suppressed'}:
            continue
        if existing is not None and existing.status == 'superseded':
            if draft.status != 'active':
                continue
            supersedes = None
            if draft.kind == 'preference':
                for old in sorted(
                    (
                        record for record in current.values()
                        if record.projectId == draft.project_id
                        and record.kind == 'preference'
                        and record.subject == draft.subject
                        and record.status == 'active'
                    ),
                    key=lambda item: (item.seq, str(item.id)),
                ):
                    emit_update(old, status='superseded')
                    supersedes = old.id
            merged, _ = _merge_evidence(existing.evidence, draft.evidence)
            emit_update(
                existing,
                status='active',
                evidence=merged,
                confidence=max(existing.confidence, draft.confidence),
                supersedes=supersedes if supersedes is not None else existing.supersedes,
            )
            continue
        if existing is not None and existing.status == 'candidate':
            merged, added = _merge_evidence(existing.evidence, draft.evidence)
            if draft.kind == 'correction':
                turns = {str(item.turnId) for item in merged}
                status = 'active' if len(turns) >= 2 or draft.status == 'active' else 'candidate'
                confidence = min(1.0, round(max(existing.confidence, draft.confidence) + (0.1 if added else 0.0), 3))
            elif draft.status == 'active':
                status = 'active'
                confidence = max(existing.confidence, draft.confidence)
            else:
                status = 'candidate'
                confidence = min(1.0, round(max(existing.confidence, draft.confidence) + (0.05 if added else 0.0), 3))
            if status == existing.status and not added and confidence == existing.confidence:
                continue
            emit_update(existing, status=status, evidence=merged, confidence=confidence)
            continue
        if existing is not None and existing.status == 'active':
            if draft.kind == 'preference':
                continue
            merged, added = _merge_evidence(existing.evidence, draft.evidence)
            if not added and existing.status == draft.status:
                continue
            confidence = min(1.0, round(max(existing.confidence, draft.confidence) + 0.05, 3))
            emit_update(existing, evidence=merged, confidence=confidence)
            continue
        if draft.kind in {'correction', 'fact'} and draft.subject in {'revision', 'remember'}:
            matching = [
                record for record in current.values()
                if record.projectId == draft.project_id
                and record.status in {'active', 'candidate'}
                and _same_identity(record, draft)
            ]
            if matching:
                old = sorted(matching, key=lambda item: (item.seq, str(item.id)))[-1]
                merged, added = _merge_evidence(old.evidence, draft.evidence)
                status = old.status
                if old.kind == 'correction':
                    turns = {str(item.turnId) for item in merged}
                    if len(turns) >= 2 or draft.status == 'active':
                        status = 'active'
                elif draft.status == 'active':
                    status = 'active'
                confidence = min(1.0, round(max(old.confidence, draft.confidence) + (0.05 if added else 0.0), 3))
                emit_update(old, status=status, evidence=merged, confidence=confidence)
                continue
        supersedes = None
        if draft.kind == 'preference' and draft.status == 'active':
            for old in sorted(
                (
                    record for record in current.values()
                    if record.projectId == draft.project_id
                    and record.kind == 'preference'
                    and record.subject == draft.subject
                    and record.status in {'active', 'candidate'}
                    and normalize_text(record.text) != normalize_text(draft.text)
                ),
                key=lambda item: (item.seq, str(item.id)),
            ):
                emit_update(old, status='superseded')
                supersedes = old.id
        emit_new(draft, supersedes=supersedes)
    return new_versions


def reconcile_assets(
    index: MemoryIndex,
    assets: Mapping[str, dict],
    *,
    now: str | None = None,
) -> list[MemoryRecord]:
    timestamp = now or now_iso()
    seq = index.seq
    current = dict(index.records)
    versions: list[MemoryRecord] = []
    for key in sorted(current):
        record = current[key]
        if record.status not in {'active', 'candidate'}:
            continue
        refs = [item.assetRef for item in record.evidence if item.assetRef is not None]
        if not refs or all(str(ref.assetId) in assets for ref in refs):
            continue
        seq += 1
        updated = record.model_copy(update={
            'seq': seq,
            'status': 'tombstone',
            'updatedAt': timestamp,
            'tombstonedAt': timestamp,
        })
        versions.append(updated)
        current[key] = updated
    return versions


def record_validity(record: MemoryRecord, assets: Mapping[str, object]) -> str:
    refs = [item.assetRef for item in record.evidence if item.assetRef is not None]
    if not refs:
        return 'current'
    ref = refs[-1]
    asset = assets.get(str(ref.assetId))
    if asset is None:
        return 'missing'
    fingerprint = asset.get('fingerprint') if isinstance(asset, Mapping) else getattr(asset, 'fingerprint', None)
    return 'current' if str(fingerprint) == ref.fingerprint else 'stale'


def config_mismatch(record: MemoryRecord, current_fingerprint: str | None) -> bool:
    if not current_fingerprint or not record.evidence:
        return False
    return record.evidence[-1].configFingerprint != current_fingerprint


def _reference_line(reference) -> str:
    if hasattr(reference, 'model_dump'):
        value = reference.model_dump(mode='json')
    elif isinstance(reference, Mapping):
        value = dict(reference)
    else:
        value = {'value': str(reference)}
    if isinstance(value, Mapping) and isinstance(value.get('asset'), Mapping):
        asset = dict(value['asset'])
        merged = {**asset, **{key: item for key, item in value.items() if key != 'asset' and item is not None}}
        value = merged
    payload = {}
    for key in sorted(value):
        item = value[key]
        if item is None:
            continue
        if isinstance(item, UUID):
            item = str(item)
        payload[key] = item
    return '- ' + json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def _assemble_envelope(version: str, items: list[tuple[str, str]]) -> tuple[str, tuple[str, ...]]:
    if not items:
        return '', ()
    lines = [f'<memory version="{version}">']
    sections: list[str] = []
    current = None
    for section, line in items:
        if section != current:
            lines.append(f'[{section}]')
            sections.append(section)
            current = section
        lines.append(line)
    lines.append('</memory>')
    return '\n'.join(lines), tuple(sections)


def render_envelope(
    records,
    references=(),
    *,
    max_bytes: int = ENVELOPE_HARD_BYTES,
    index: MemoryIndex | None = None,
) -> RenderedEnvelope:
    folded = index if index is not None else fold(records)
    active = [record for record in folded.records.values() if record.status == 'active']
    version = memory_version(folded)
    items: list[tuple[str, str]] = []
    rules = sorted(
        (record for record in active if SECTION_FOR_KIND[record.kind] == 'rules'),
        key=lambda record: (KIND_PRIORITY[record.kind], record.updatedAt, str(record.id)),
    )
    items.extend(('rules', f'- [{record.kind}] {_clean_line(record.summary or record.text)}') for record in rules)
    reference_lines = sorted({_reference_line(reference) for reference in references or ()})
    items.extend(('references', line) for line in reference_lines)
    observations = sorted(
        (record for record in active if SECTION_FOR_KIND[record.kind] == 'observations'),
        key=lambda record: (KIND_PRIORITY[record.kind], record.updatedAt, str(record.id)),
    )
    items.extend(('observations', f'- [{record.kind}] {_clean_line(record.summary or record.text)}') for record in observations)
    decisions = sorted(
        (record for record in active if SECTION_FOR_KIND[record.kind] == 'decisions'),
        key=lambda record: (KIND_PRIORITY[record.kind], record.updatedAt, str(record.id)),
    )
    items.extend(('decisions', f'- [decision] {_clean_line(record.text or record.summary)}') for record in decisions)
    budget = max(0, int(max_bytes))
    soft_limit = min(ENVELOPE_SOFT_BYTES, budget)
    if not items:
        return RenderedEnvelope(text='', version=version, bytes=0, sections=(), dropped=0)
    base_size = len(f'<memory version="{version}">'.encode('utf-8')) + 1 + len('</memory>'.encode('utf-8'))
    prefix_sizes: list[int] = []
    section_name = None
    total = base_size
    for section, line in items:
        addition = len(line.encode('utf-8')) + 1
        if section != section_name:
            addition += len(f'[{section}]'.encode('utf-8')) + 1
            section_name = section
        total += addition
        prefix_sizes.append(total)
    if total <= soft_limit:
        kept = len(items)
    else:
        kept = bisect.bisect_right(prefix_sizes, soft_limit)
        if kept == 0 and prefix_sizes[0] <= budget:
            kept = 1
    text, sections = _assemble_envelope(version, items[:kept])
    size = len(text.encode('utf-8'))
    return RenderedEnvelope(
        text=text,
        version=version,
        bytes=size,
        sections=sections,
        dropped=len(items) - kept,
    )


def skills_digest(selected, available) -> str:
    rows = []
    for name in sorted({str(item) for item in (selected or ())}):
        entry = next(
            (item for item in (available or ()) if isinstance(item, Mapping) and str(item.get('name')) == name),
            None,
        )
        fingerprint = None
        if entry and entry.get('filePath'):
            try:
                fingerprint = 'sha256:' + sha256(Path(entry['filePath']).read_bytes()).hexdigest()
            except OSError:
                fingerprint = None
        rows.append({'name': name, 'fingerprint': fingerprint})
    encoded = json.dumps(rows, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return 'sha256:' + sha256(encoded).hexdigest()


def turn_config_fingerprint(
    runtime: str,
    config: Mapping | None,
    *,
    model_config_id: str | None = None,
    selected_skills=(),
    available_skills=(),
) -> str:
    resolved = dict(config or {})
    return compute_config_fingerprint(
        runtime=str(runtime or 'default'),
        engine_version=resolved.get('engineVersion'),
        model_config_id=model_config_id or resolved.get('id'),
        model_id=resolved.get('modelId'),
        provider_id=resolved.get('providerId'),
        protocol=resolved.get('protocol'),
        input_modalities=tuple(resolved.get('inputModalities') or ()),
        skills_digest=skills_digest(selected_skills, available_skills),
    )


def _append_event_safe(store: MemoryStore, event: dict) -> None:
    try:
        with store.lock:
            store.append_event(event)
    except Exception:
        logger.exception('agent.memory.event.failed')


def check_deadline(cancel=None, deadline: float | None = None) -> None:
    if cancel is not None and cancel.is_set():
        raise TimeoutError('memory extraction deadline exceeded')
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError('memory extraction deadline exceeded')


@contextmanager
def memory_lock(store: MemoryStore, cancel=None, deadline: float | None = None, guard=None):
    if cancel is None and deadline is None and guard is None:
        with store.lock:
            yield
        return
    if deadline is None:
        deadline = time.monotonic() + store.lock.timeout
    while True:
        check_deadline(cancel, deadline)
        acquired = False
        try:
            if guard is None:
                store.lock.acquire(timeout=0)
                acquired = True
            else:
                with guard():
                    store.lock.acquire(timeout=0)
                    acquired = True
            break
        except FileLockTimeout:
            if acquired:
                store.lock.release()
            remaining = max(0.0, deadline - time.monotonic())
            timeout = min(0.05, remaining)
            if timeout > 0:
                time.sleep(timeout)
        except BaseException:
            if acquired:
                store.lock.release()
            raise
    try:
        check_deadline(cancel, deadline)
        yield
    finally:
        store.lock.release()


def prepare_memory_context(
    store: MemoryStore,
    mode: str,
    *,
    references=(),
    conversation_id: UUID | str | None = None,
    turn_id: UUID | str | None = None,
) -> MemoryContext:
    if mode not in {'shadow', 'auto'} or not store.exists():
        return MemoryContext('', 0, None, {})
    try:
        versions, _ = store.read_versions()
    except (MemoryCorrupt, ProjectError, OSError, ValueError):
        return MemoryContext('', 0, None, {})
    index = fold(versions)
    rendered = render_envelope(
        index.records,
        references,
        max_bytes=ENVELOPE_HARD_BYTES - len(MEMORY_SEPARATOR.encode('utf-8')),
        index=index,
    )
    version = rendered.version
    active = sum(1 for record in index.records.values() if record.status == 'active')
    stats = {
        'bytes': rendered.bytes,
        'sections': list(rendered.sections),
        'dropped': rendered.dropped,
        'records': active,
        'version': version,
    }
    prefix = rendered.text if mode == 'auto' and rendered.sections else ''
    event = {
        'type': 'shadow_envelope' if mode == 'shadow' else 'auto_envelope',
        'at': now_iso(),
        'mode': mode,
        'conversationId': str(conversation_id) if conversation_id is not None else None,
        'turnId': str(turn_id) if turn_id is not None else None,
        'bytes': rendered.bytes,
        'sections': list(rendered.sections),
        'dropped': rendered.dropped,
        'records': active,
        'version': version,
        'injected': bool(prefix),
    }
    return MemoryContext(
        prefix=prefix,
        reserve=len(json.dumps(prefix + MEMORY_SEPARATOR, ensure_ascii=False).encode('utf-8')) - 2 if prefix else 0,
        version=version if prefix else None,
        stats=stats,
        event=event,
    )


def record_turn(
    store: MemoryStore,
    *,
    project_id: UUID,
    conversation_id: UUID,
    turn_id: UUID,
    message: dict,
    reply: dict,
    preferences: dict | None = None,
    published_assets=(),
    decisions=(),
    snapshot: object | None = None,
    config_fingerprint: str,
    refs=(),
    mode: str = 'shadow',
    injected_version: str | None = None,
    now: str | None = None,
    cancel=None,
    deadline: float | None = None,
) -> dict:
    check_deadline(cancel, deadline)
    timestamp = now or now_iso()
    store.ensure()
    with memory_lock(store, cancel, deadline):
        check_deadline(cancel, deadline)
        versions, corrupt_tail = store.read_versions()
        index = fold(versions)
        previous = store.read_state()
        conversation_key = str(conversation_id)
        prior_conversation = previous.conversations.get(conversation_key) if previous is not None else None
        prior_journal_seq = prior_conversation.journalEvents if prior_conversation is not None else 0
        existing_entries, _ = store.read_journal(conversation_id)
        durable_journal_seq = max((item.seq for item in existing_entries), default=0)
        journal_seq = max(prior_journal_seq, durable_journal_seq) + 1
        complete = isinstance(reply, Mapping) and reply.get('status') == 'complete'
        new_versions: list[MemoryRecord] = []
        reconciled: list[MemoryRecord] = []
        if complete:
            inputs = MemoryTurnInput(
                project_id=project_id,
                conversation_id=conversation_id,
                turn_id=turn_id,
                message=dict(message),
                reply=dict(reply),
                preferences=dict(preferences or {}),
                published_assets=tuple(published_assets or ()),
                decisions=tuple(decisions or ()),
                snapshot=snapshot,
                config_fingerprint=config_fingerprint,
            )
            drafts = extract_turn(inputs)
            if snapshot is not None:
                reconciled = reconcile_assets(index, asset_entries(snapshot), now=timestamp)
            if reconciled:
                index = fold([*versions, *reconciled])
            promoted = promote(drafts, index, config_fingerprint=config_fingerprint, now=timestamp)
            new_versions = [*reconciled, *promoted]
        check_deadline(cancel, deadline)
        if new_versions:
            if corrupt_tail or not store.records_path.exists():
                store.replace_records([*versions, *new_versions])
            else:
                for item in new_versions:
                    check_deadline(cancel, deadline)
                    store.append_record(item)
        all_versions = [*versions, *new_versions]
        new_index = fold(all_versions)
        compacted = False
        if new_versions:
            size = store.records_bytes()
            if size > RECORD_COMPACT_BYTES or len(all_versions) > RECORD_VERSION_RATIO * max(1, len(new_index.records)):
                check_deadline(cancel, deadline)
                store.compact_records(all_versions, new_index.records)
                compacted = True
        entry = MemoryJournalEntry(
            id=journal_id(turn_id, 'turn', 'turn', journal_seq, f'{turn_id}:{journal_seq}'),
            seq=journal_seq,
            at=timestamp,
            conversationId=conversation_id,
            turnId=turn_id,
            type='turn',
            status=str((reply or {}).get('status') or 'missing') if isinstance(reply, Mapping) else 'missing',
            preferences=dict(preferences or {}),
            refs=tuple(refs or ()),
            publishedAssets=tuple(published_assets or ()),
            decisionIds=tuple(
                str(item.get('requestId'))
                for item in (decisions or ())
                if isinstance(item, Mapping) and item.get('requestId')
            ),
            revised=bool(isinstance(message, Mapping) and message.get('revisionOf')),
        )
        check_deadline(cancel, deadline)
        store.append_journal_entry(conversation_id, entry)
        new_state = build_state(
            new_index,
            previous,
            conversation_id=conversation_id,
            turn_id=turn_id,
            injected_version=injected_version,
            journal_seq=journal_seq,
            config_fingerprint=config_fingerprint if complete else None,
        )
        check_deadline(cancel, deadline)
        store.write_state(new_state)
        _append_event_safe(store, {
            'type': 'extract',
            'at': timestamp,
            'mode': mode,
            'conversationId': str(conversation_id),
            'turnId': str(turn_id),
            'status': entry.status,
            'records': len(new_versions),
            'tombstoned': len(reconciled),
            'compacted': compacted,
            'version': new_state.version,
        })
        if compacted:
            _append_event_safe(store, {
                'type': 'compact',
                'at': timestamp,
                'conversationId': str(conversation_id),
                'turnId': str(turn_id),
                'records': len(new_index.records),
            })
        return {
            'records': len(new_versions),
            'tombstoned': len(reconciled),
            'journalSeq': journal_seq,
            'version': new_state.version,
            'mode': mode,
        }


def transition_record(
    store: MemoryStore,
    project_id: UUID | str,
    record_id_value: UUID | str,
    status: str,
    *,
    now: str | None = None,
) -> tuple[MemoryRecord, bool, str]:
    if status not in {'tombstone', 'suppressed'}:
        raise ValueError('unsupported memory status')
    if not store.exists():
        raise ProjectError('记忆记录不存在。', 404, code='missing_object')
    store.ensure()
    timestamp = now or now_iso()
    with store.lock:
        versions, corrupt_tail = store.read_versions()
        index = fold(versions)
        existing = index.records.get(str(record_id_value))
        if existing is None or str(existing.projectId) != str(UUID(str(project_id))):
            raise ProjectError('记忆记录不存在。', 404, code='missing_object')
        state = store.read_state()
        if existing.status == status or existing.status == 'tombstone':
            return existing, True, memory_version(index)
        seq = max(index.seq, state.seq if state is not None else 0) + 1
        updated = existing.model_copy(update={
            'seq': seq,
            'status': status,
            'updatedAt': timestamp,
            'tombstonedAt': timestamp if status == 'tombstone' else existing.tombstonedAt,
        })
        if corrupt_tail:
            store.replace_records([*versions, updated])
        else:
            store.append_record(updated)
        all_versions = [*versions, updated]
        new_index = fold(all_versions)
        compact = False
        if store.records_bytes() > RECORD_COMPACT_BYTES or len(all_versions) > RECORD_VERSION_RATIO * max(1, len(new_index.records)):
            store.compact_records(all_versions, new_index.records)
            compact = True
        new_state = build_state(new_index, state)
        store.write_state(new_state)
        _append_event_safe(store, {
            'type': 'status',
            'at': timestamp,
            'recordId': str(record_id_value),
            'status': status,
            'compacted': compact,
            'version': new_state.version,
        })
        return updated, False, new_state.version


def remove_conversation_memory(store: MemoryStore, conversation_id: UUID | str) -> None:
    if memory_mode() == 'off' or not store.exists():
        return
    with store.lock:
        store.delete_journal(conversation_id)
        state = store.read_state()
        if state is None:
            return
        key = str(UUID(str(conversation_id)))
        if key not in state.conversations:
            return
        conversations = {name: value for name, value in state.conversations.items() if name != key}
        store.write_state(state.model_copy(update={'conversations': conversations}))


def record_event(store: MemoryStore, event: dict) -> None:
    store.ensure()
    with store.lock:
        store.append_event(event)
