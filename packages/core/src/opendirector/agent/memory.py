from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from json.encoder import encode_basestring
import json
import logging
import math
import os
from operator import itemgetter
from pathlib import Path
import re
import time
from typing import Iterable, Mapping
from uuid import UUID

from filelock import Timeout as FileLockTimeout

from opendirector.agent.capabilities import turn_capability
from opendirector.domain.creation.assets import AssetRef
from opendirector.domain.memory import (
    MEDIA_CARD_ROLES,
    MEMORY_SECTION_NAMES,
    RENDERER_VERSION,
    MemoryConversationState,
    MemoryCounts,
    MemoryEvidence,
    MemoryJournalEntry,
    MemoryObservationEntry,
    MemoryRecord,
    MemoryState,
    ObservationRecordInput,
    canonical_observation_structured,
    config_fingerprint as compute_config_fingerprint,
    journal_id,
    normalize_text,
    record_id,
)
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.memory_store import (
    CONTEXT_INDEX_MAX_BYTES,
    MemoryCorrupt,
    MemoryStore,
)

logger = logging.getLogger(__name__)

MEMORY_ENV = 'OPENDIRECTOR_MEMORY'
MEMORY_MODES = frozenset({'off', 'shadow', 'auto'})
MEMORY_SEPARATOR = '\n\n'
ENVELOPE_SOFT_BYTES = 2048
ENVELOPE_HARD_BYTES = 4096
EXTRACTION_TIMEOUT_SECONDS = 8
RECORD_COMPACT_BYTES = 4 * 1024 * 1024
RECORD_VERSION_RATIO = 8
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
    version: str | None = field(default=None, compare=False, repr=False)
    _sections: tuple | None = field(default=None, compare=False, repr=False)
    _media: dict | None = field(default=None, compare=False, repr=False)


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
    refs: tuple[dict, ...] = ()
    journal_entries: tuple = ()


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
    cards: tuple[dict, ...] = ()
    active_observations: int = 0
    snapshot_source: str = 'none'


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


def _uuid_text(value: UUID) -> str:
    text = value.hex
    return f'{text[:8]}-{text[8:12]}-{text[12:16]}-{text[16:20]}-{text[20:]}'


def fold(records) -> MemoryIndex:
    iterable = records.values() if isinstance(records, Mapping) else records
    by_id: dict[str, MemoryRecord] = {}
    seq = 0
    for item in iterable:
        record = item if isinstance(item, MemoryRecord) else MemoryRecord.model_validate(item)
        if record.seq > seq:
            seq = record.seq
        key = _uuid_text(record.id)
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


def _json_string_content(value: str) -> str:
    if value.isprintable() and '"' not in value and '\\' not in value:
        return value
    return encode_basestring(value)[1:-1]


def _canonical_version_payload(folded: MemoryIndex) -> str:
    active = [(key, record) for key, record in folded.records.items() if record.status == 'active']
    active.sort(key=itemgetter(0))
    rows = []
    append = rows.append
    for key, record in active:
        evidence = record.evidence
        subject = _json_string_content(record.subject)
        text = _json_string_content(record.text)
        if len(evidence) == 1:
            item = evidence[0]
            asset = item.assetRef
            if asset is None:
                fingerprints = f'[["{item.configFingerprint}",null]]'
            else:
                fingerprints = f'[["{item.configFingerprint}","{asset.fingerprint}"]]'
        else:
            pairs = sorted({
                (
                    item.configFingerprint,
                    item.assetRef.fingerprint if item.assetRef is not None else None,
                )
                for item in evidence
            })
            fingerprints = '[' + ','.join(
                f'["{config}",' + ('null' if fingerprint is None else f'"{fingerprint}"') + ']'
                for config, fingerprint in pairs
            ) + ']'
        append(
            f'{{"evidenceFingerprints":{fingerprints},"id":"{key}","kind":"{record.kind}",'
            f'"seq":{record.seq},"subject":"{subject}","text":"{text}"}}'
        )
    return '{"records":[' + ','.join(rows) + '],"renderer":"' + RENDERER_VERSION + '"}'


def memory_version(index: MemoryIndex | list[MemoryRecord]) -> str:
    if isinstance(index, MemoryIndex) and index.version is not None:
        return index.version
    folded = index if isinstance(index, MemoryIndex) else fold(index)
    payload = _canonical_version_payload(folded)
    version = 'sha256:' + sha256(payload.encode('utf-8')).hexdigest()
    if isinstance(index, MemoryIndex):
        object.__setattr__(index, 'version', version)
    return version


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


def _structured_detail(structured: Mapping) -> str:
    for key in ('summary', 'description', 'text'):
        value = structured.get(key)
        if isinstance(value, str) and value.strip():
            return _clean_line(value)
    parts: list[str] = []
    for key in sorted(structured):
        value = structured[key]
        if isinstance(value, str):
            rendered = _clean_line(value)
        elif isinstance(value, bool):
            rendered = 'true' if value else 'false'
        elif value is None or isinstance(value, (int, float)):
            rendered = str(value)
        else:
            rendered = _clean_line(json.dumps(
                value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False,
            ))
        parts.append(f'{key}={rendered}')
    return '; '.join(parts)


def _observation_identity(entry: MemoryObservationEntry) -> tuple:
    return (
        str(entry.assetRef.assetId),
        entry.assetRef.fingerprint,
        entry.purpose,
        canonical_observation_structured(entry.structured),
        entry.method,
    )


def _observation_subject(entry: MemoryObservationEntry) -> str:
    identity = '\n'.join((
        entry.assetRef.fingerprint,
        entry.purpose,
        canonical_observation_structured(entry.structured),
        entry.method,
    ))
    digest = sha256(identity.encode('utf-8')).hexdigest()[:16]
    return f'observation.{entry.assetRef.assetId}.{digest}'


def _reference_asset_key(reference, assets: Mapping[str, dict]) -> tuple[str, str] | None:
    parts = _reference_parts(reference)
    if parts is not None:
        asset_id = parts['assetId']
        fingerprint = parts['fingerprint']
    elif isinstance(reference, Mapping):
        nested = reference.get('asset')
        fields = dict(nested) if isinstance(nested, Mapping) else dict(reference)
        raw_id = fields.get('assetId', fields.get('id'))
        if raw_id is None:
            return None
        asset_id = str(raw_id)
        fingerprint = str(fields.get('fingerprint') or '')
    else:
        return None
    if not fingerprint:
        asset = assets.get(asset_id)
        fingerprint = str(asset['fingerprint']) if asset is not None else ''
    if not fingerprint:
        return None
    return asset_id, fingerprint


def _published_asset_key(item, assets: Mapping[str, dict]) -> tuple[str, str] | None:
    if not isinstance(item, Mapping):
        return None
    raw_id = item.get('id', item.get('assetId'))
    if raw_id is None:
        return None
    asset_id = str(raw_id)
    fingerprint = str(item.get('fingerprint') or '')
    if not fingerprint:
        asset = assets.get(asset_id)
        fingerprint = str(asset['fingerprint']) if asset is not None else ''
    if not fingerprint:
        return None
    return asset_id, fingerprint


def _strict_reference_asset_key(reference) -> tuple[str, str] | None:
    parts = _reference_parts(reference)
    if parts is None or not parts['fingerprint']:
        return None
    return parts['assetId'], parts['fingerprint']


def _strict_published_asset_key(item) -> tuple[str, str] | None:
    if not isinstance(item, Mapping):
        return None
    raw_id = item.get('id', item.get('assetId'))
    fingerprint = str(item.get('fingerprint') or '')
    if raw_id is None or not fingerprint:
        return None
    return str(raw_id), fingerprint


def _observation_drafts(inputs: MemoryTurnInput) -> list[MemoryDraft]:
    if not inputs.config_fingerprint:
        return []
    assets = asset_entries(inputs.snapshot)
    journal_entries = tuple(inputs.journal_entries or ())
    complete_turns = {
        str(item.turnId)
        for item in journal_entries
        if isinstance(item, MemoryJournalEntry) and item.status == 'complete'
    }
    incomplete_turns = {
        str(item.turnId)
        for item in journal_entries
        if isinstance(item, MemoryJournalEntry) and item.status != 'complete'
    }
    current_turn = str(inputs.turn_id)

    def eligible_observation(item: MemoryObservationEntry) -> bool:
        turn_id = str(item.turnId)
        if turn_id in incomplete_turns:
            return False
        return turn_id == current_turn or turn_id in complete_turns

    entries = [
        item for item in journal_entries
        if isinstance(item, MemoryObservationEntry) and eligible_observation(item)
    ]
    reference_turns: dict[tuple[str, str], set[str]] = {}
    explicit_reference_turns: dict[tuple[str, str], set[str]] = {}

    def mark(key, turn_id, *, explicit_key=None) -> None:
        if key is not None and turn_id is not None:
            reference_turns.setdefault(key, set()).add(str(turn_id))
            if explicit_key is not None:
                explicit_reference_turns.setdefault(explicit_key, set()).add(str(turn_id))

    for item in journal_entries:
        if isinstance(item, MemoryJournalEntry):
            if item.status != 'complete':
                continue
            for reference in item.refs:
                mark(
                    _reference_asset_key(reference, assets),
                    item.turnId,
                    explicit_key=_strict_reference_asset_key(reference),
                )
            for published in item.publishedAssets:
                mark(
                    _published_asset_key(published, assets),
                    item.turnId,
                    explicit_key=_strict_published_asset_key(published),
                )
        elif isinstance(item, MemoryObservationEntry):
            if not eligible_observation(item):
                continue
            mark((str(item.assetRef.assetId), item.assetRef.fingerprint), item.turnId)
    for reference in inputs.refs or ():
        mark(
            _reference_asset_key(reference, assets),
            inputs.turn_id,
            explicit_key=_strict_reference_asset_key(reference),
        )
    for published in inputs.published_assets or ():
        mark(
            _published_asset_key(published, assets),
            inputs.turn_id,
            explicit_key=_strict_published_asset_key(published),
        )

    groups: dict[tuple, list[MemoryObservationEntry]] = {}
    for entry in sorted(entries, key=lambda item: (item.seq, str(item.id))):
        if entry.configFingerprint != inputs.config_fingerprint:
            continue
        ref = entry.assetRef
        if inputs.snapshot is not None:
            current = assets.get(str(ref.assetId))
            if current is None or current['fingerprint'] != ref.fingerprint:
                continue
        groups.setdefault(_observation_identity(entry), []).append(entry)

    drafts: list[MemoryDraft] = []
    for group in groups.values():
        first = group[0]
        key = (str(first.assetRef.assetId), first.assetRef.fingerprint)
        turns = {str(entry.turnId) for entry in group}
        same_turn_reference = (
            inputs.snapshot is not None
            and bool(turns & explicit_reference_turns.get(key, set()))
        )
        if (
            len(turns) < 2
            and len(reference_turns.get(key, ())) < 2
            and not same_turn_reference
        ):
            continue
        for entry in group:
            purpose = _clean_line(entry.purpose)
            detail = _structured_detail(entry.structured)
            text = _truncate(f'{purpose}: {detail}' if detail else purpose, 2000)
            drafts.append(MemoryDraft(
                project_id=inputs.project_id,
                kind='observation',
                subject=_observation_subject(entry),
                text=text,
                summary=_truncate(text, 240),
                evidence=MemoryEvidence(
                    turnId=entry.turnId,
                    conversationId=entry.conversationId,
                    assetRef=entry.assetRef,
                    assetName=entry.assetName,
                    configFingerprint=entry.configFingerprint,
                    source='observation-record',
                ),
                confidence=entry.confidence,
                source=f'deterministic:v1:observation:{entry.method}',
                status='active',
            ))
    return drafts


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
    drafts.extend(_observation_drafts(inputs))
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


CARD_MAX_BYTES = 400
MEDIA_SNAPSHOT_MAX_ENTRIES = 256
MEDIA_SNAPSHOT_MAX_BYTES = CONTEXT_INDEX_MAX_BYTES // 2
ROLE_PRIORITY = {'first_frame': 0, 'adopted': 1, 'rejected': 2, 'output': 3, 'reference': 4}
STATUS_PRIORITY = {'current': 0, 'stale': 1, 'missing': 2, 'tombstone': 3}


def _media_key(asset_id, fingerprint) -> str:
    return f'{asset_id}|{fingerprint or ""}'


def _normalize_role(raw) -> str | None:
    text = str(raw or '').strip().lower().replace('-', '_')
    if not text:
        return None
    if text in MEDIA_CARD_ROLES:
        return text
    if text in {'input', 'uploaded', 'attachment', 'attached', 'reference_image', 'source'}:
        return 'reference'
    if text in {'first_frame', 'firstframe', 'start_frame'} or text.startswith('first_frame:'):
        return 'first_frame'
    if text in {'last_frame', 'lastframe', 'end_frame'} or text.startswith('last_frame:'):
        return 'reference'
    return None


def _explicit_role(value: Mapping) -> str | None:
    for key in ('role', 'assetRole', 'sourceRole'):
        role = _normalize_role(value.get(key))
        if role:
            return role
    pinned = value.get('pinned')
    if isinstance(pinned, Mapping):
        return _normalize_role(pinned.get('subjectRole'))
    return None


def _reference_parts(reference) -> dict | None:
    if hasattr(reference, 'model_dump'):
        value = reference.model_dump(mode='json')
    elif isinstance(reference, Mapping):
        value = dict(reference)
    else:
        return None
    if not isinstance(value, Mapping):
        return None
    asset = value.get('asset')
    if isinstance(asset, Mapping):
        fields = dict(asset)
        name = value.get('name', fields.get('name'))
    else:
        fields = value
        name = value.get('name')
    asset_id = fields.get('assetId', fields.get('id'))
    if asset_id is None:
        return None
    return {
        'assetId': str(asset_id),
        'revision': fields.get('revision'),
        'fingerprint': str(fields['fingerprint']) if fields.get('fingerprint') is not None else '',
        'kind': fields.get('kind'),
        'name': _clean_line(str(name or '')),
        'role': _explicit_role(value),
    }


def _asset_field(asset, key, default=None):
    if asset is None:
        return default
    if isinstance(asset, Mapping):
        return asset.get(key, default)
    return getattr(asset, key, default)


def _asset_index(assets) -> dict[str, object]:
    if assets is None:
        return {}
    if isinstance(assets, Mapping):
        return {str(key): value for key, value in assets.items()}
    rows = getattr(assets, 'assets', None)
    if rows is None:
        if isinstance(assets, Iterable) and not isinstance(assets, (str, bytes)):
            rows = assets
        else:
            rows = ()
    index: dict[str, object] = {}
    for row in rows or ():
        asset_id = _asset_field(row, 'id')
        if asset_id is not None:
            index[str(asset_id)] = row
    return index


def _format_number(value) -> str:
    if value is None or isinstance(value, bool):
        return ''
    try:
        number = float(value)
    except (TypeError, ValueError):
        return _clean_line(str(value))
    if not math.isfinite(number):
        return ''
    text = format(number, '.3f').rstrip('0').rstrip('.')
    return text if text not in {'', '-0'} else '0'


def _media_facts(asset) -> str:
    metadata = _asset_field(asset, 'metadata')
    if metadata is None:
        return ''

    def item(key):
        return _asset_field(metadata, key)

    parts: list[str] = []
    mime = item('mimeType')
    if mime:
        parts.append(_clean_line(str(mime)))
    width, height = item('width'), item('height')
    if width and height:
        parts.append(f'{width}x{height}')
    size = item('size')
    if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
        parts.append(f'{size}B')
    duration = _format_number(item('durationSeconds'))
    if duration:
        parts.append(f'{duration}s')
    frame_rate = _format_number(item('frameRate'))
    if frame_rate:
        parts.append(f'{frame_rate}fps')
    has_audio = item('hasAudio')
    if has_audio is True:
        parts.append('audio')
    elif has_audio is False:
        parts.append('no-audio')
    sample_rate = item('sampleRate')
    if sample_rate:
        parts.append(f'{sample_rate}Hz')
    channels = item('channels')
    if channels:
        parts.append(f'{channels}ch')
    video_codec = item('videoCodec')
    if video_codec:
        parts.append(_clean_line(str(video_codec)))
    audio_codecs = item('audioCodecs')
    if isinstance(audio_codecs, (list, tuple)) and audio_codecs:
        codecs = [_clean_line(str(codec)) for codec in audio_codecs if codec]
        if codecs:
            parts.append('+'.join(codecs))
    return ' '.join(part for part in parts if part)


def _media_projection(index: MemoryIndex) -> dict:
    cached = index._media
    if cached is not None:
        return cached
    observations: dict[str, tuple[tuple, str]] = {}
    tombstones: set[str] = set()
    roles: dict[str, str] = {}
    for record in index.records.values():
        if record.status == 'tombstone':
            for evidence in record.evidence:
                ref = evidence.assetRef
                if ref is not None:
                    tombstones.add(str(ref.assetId))
            continue
        if record.status != 'active':
            continue
        if record.kind == 'observation':
            summary = _clean_line(record.summary or record.text)
            if summary:
                order = (record.updatedAt, record.seq, str(record.id))
                for evidence in record.evidence:
                    ref = evidence.assetRef
                    if ref is None:
                        continue
                    key = _media_key(ref.assetId, ref.fingerprint)
                    existing = observations.get(key)
                    if existing is None or order > existing[0]:
                        observations[key] = (order, summary)
        for evidence in record.evidence:
            ref = evidence.assetRef
            role = evidence.assetRole
            if ref is None or role not in ROLE_PRIORITY:
                continue
            key = _media_key(ref.assetId, ref.fingerprint)
            existing = roles.get(key)
            if existing is None or ROLE_PRIORITY[role] < ROLE_PRIORITY[existing]:
                roles[key] = role
    result = {
        'observations': {
            key: _truncate(_clean_line(value), 240)
            for key, (_, value) in sorted(observations.items())
        },
        'roles': dict(sorted(roles.items())),
        'tombstones': sorted(tombstones),
    }
    object.__setattr__(index, '_media', result)
    return result


def _snapshot_media(index: MemoryIndex) -> dict:
    projection = _media_projection(index)
    count = (
        len(projection['observations'])
        + len(projection['roles'])
        + len(projection['tombstones'])
    )
    if count > MEDIA_SNAPSHOT_MAX_ENTRIES:
        return {'observations': {}, 'roles': {}, 'tombstones': [], 'complete': False}
    encoded = json.dumps(
        projection, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
    ).encode('utf-8')
    if len(encoded) > MEDIA_SNAPSHOT_MAX_BYTES:
        return {'observations': {}, 'roles': {}, 'tombstones': [], 'complete': False}
    return {**projection, 'complete': True}


def _encode_card(payload: dict) -> str:
    return '- [card] ' + json.dumps(
        payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
    )


def _bounded_card_line(payload: dict) -> str:
    payload = {
        key: value for key, value in payload.items()
        if value is not None and value != ''
    }

    def size() -> int:
        return len(_encode_card(payload).encode('utf-8'))

    if size() > CARD_MAX_BYTES:
        for field in ('observation', 'media', 'name'):
            if size() <= CARD_MAX_BYTES:
                break
            if field not in payload:
                continue
            original = str(payload[field])
            low, high = 0, len(original)
            while low < high:
                mid = (low + high + 1) // 2
                candidate = original[:mid].rstrip()
                if mid < len(original) and candidate:
                    candidate += '…'
                payload[field] = candidate
                if size() <= CARD_MAX_BYTES:
                    low = mid
                else:
                    high = mid - 1
            if low == 0:
                payload.pop(field, None)
            else:
                value = original[:low].rstrip()
                if low < len(original) and value:
                    value += '…'
                payload[field] = value
        if size() > CARD_MAX_BYTES:
            for field in ('observation', 'media', 'name'):
                payload.pop(field, None)
                if size() <= CARD_MAX_BYTES:
                    break
    return _encode_card(payload)


def _reference_lines(
    references,
    assets,
    observations: Mapping,
    roles: Mapping,
    tombstones,
) -> list[str]:
    if not references:
        return []
    asset_index = _asset_index(assets)
    tombstone_ids = {str(item) for item in tombstones or ()}
    cards: dict[str, tuple[tuple, str]] = {}
    fallbacks: set[str] = set()
    for reference in references or ():
        parts = _reference_parts(reference)
        if parts is None:
            if hasattr(reference, 'model_dump'):
                value = reference.model_dump(mode='json')
            elif isinstance(reference, Mapping):
                value = dict(reference)
            else:
                value = {'value': str(reference)}
            payload = {
                key: str(item) if isinstance(item, UUID) else item
                for key, item in sorted(value.items())
                if item is not None
            }
            fallbacks.add('- ' + json.dumps(
                payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
            ))
            continue
        asset_id = parts['assetId']
        asset = asset_index.get(asset_id)
        fingerprint = parts['fingerprint']
        if asset is None:
            status = 'tombstone' if asset_id in tombstone_ids else 'missing'
        elif not fingerprint or str(_asset_field(asset, 'fingerprint', '')) == fingerprint:
            status = 'current'
        else:
            status = 'stale'
        name = parts['name'] or _clean_line(str(_asset_field(asset, 'name', '') or ''))
        revision = parts['revision']
        if revision is None:
            revision = _asset_field(asset, 'revision')
        kind = parts['kind'] or _asset_field(asset, 'kind')
        key = _media_key(asset_id, fingerprint)
        inferred_role = roles.get(key)
        if inferred_role is None and asset is not None:
            provenance = _asset_field(asset, 'provenance')
            if _asset_field(provenance, 'source') == 'agent_written':
                inferred_role = 'output'
        role = parts['role'] or inferred_role or 'reference'
        observation = ''
        if status == 'current' and fingerprint:
            observation = _clean_line(str(observations.get(key, '') or ''))
        payload = {
            'assetId': asset_id,
            'revision': revision,
            'fingerprint': fingerprint,
            'kind': kind,
            'name': name,
            'role': role,
            'status': status,
            'media': _media_facts(asset) if asset is not None else '',
            'observation': observation,
        }
        line = _bounded_card_line(payload)
        priority = (
            STATUS_PRIORITY[status],
            ROLE_PRIORITY.get(role, 99),
            asset_id,
            fingerprint,
            str(revision),
            line,
        )
        existing = cards.get(asset_id)
        if existing is None or priority < existing[0]:
            cards[asset_id] = (priority, line)
    ordered = [item for _, item in sorted(cards.values(), key=lambda entry: entry[0])]
    ordered.extend(sorted(fallbacks))
    return ordered


def reference_card_audit(
    references,
    assets,
    observations: Mapping,
    roles: Mapping,
    tombstones,
    *,
    limit: int = 32,
) -> tuple[dict, ...]:
    """Metadata-only audit view of the Cards rendered for this turn's references."""
    asset_index = _asset_index(assets)
    tombstone_ids = {str(item) for item in tombstones or ()}
    cards: dict[str, tuple[tuple, dict]] = {}
    for reference in references or ():
        parts = _reference_parts(reference)
        if parts is None:
            continue
        asset_id = parts['assetId']
        asset = asset_index.get(asset_id)
        fingerprint = parts['fingerprint']
        if asset is None:
            status = 'tombstone' if asset_id in tombstone_ids else 'missing'
        elif not fingerprint or str(_asset_field(asset, 'fingerprint', '')) == fingerprint:
            status = 'current'
        else:
            status = 'stale'
        key = _media_key(asset_id, fingerprint)
        role = parts['role'] or roles.get(key)
        if role is None and asset is not None:
            provenance = _asset_field(asset, 'provenance')
            if _asset_field(provenance, 'source') == 'agent_written':
                role = 'output'
        role = role or 'reference'
        entry = {
            'assetId': asset_id,
            'fingerprint': fingerprint,
            'status': status,
            'role': role,
        }
        priority = (
            STATUS_PRIORITY[status],
            ROLE_PRIORITY.get(role, 99),
            asset_id,
            fingerprint,
        )
        existing = cards.get(asset_id)
        if existing is None or priority < existing[0]:
            cards[asset_id] = (priority, entry)
    ordered = [entry for _, entry in sorted(cards.values(), key=lambda item: item[0])]
    return tuple(ordered[:max(0, limit)])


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


def _render_sections(folded: MemoryIndex) -> tuple[tuple[MemoryRecord, ...], ...]:
    cached = folded._sections
    if cached is not None:
        return cached
    rules: list[MemoryRecord] = []
    observations: list[MemoryRecord] = []
    decisions: list[MemoryRecord] = []
    sections_for_kind = SECTION_FOR_KIND
    for record in folded.records.values():
        if record.status != 'active':
            continue
        section = sections_for_kind[record.kind]
        if section == 'rules':
            rules.append(record)
        elif section == 'observations':
            observations.append(record)
        else:
            decisions.append(record)
    priorities = KIND_PRIORITY
    order = lambda record: (priorities[record.kind], record.updatedAt, record.id.int)
    rules.sort(key=order)
    observations.sort(key=order)
    decisions.sort(key=order)
    result = (tuple(rules), tuple(observations), tuple(decisions))
    object.__setattr__(folded, '_sections', result)
    return result


def _record_line(section: str, record: MemoryRecord) -> str:
    if section == 'decisions':
        return f'- [decision] {_clean_line(record.text or record.summary)}'
    return f'- [{record.kind}] {_clean_line(record.summary or record.text)}'


def _line_addition(section: str, line: str, section_name: str | None) -> int:
    addition = len(line.encode('utf-8')) + 1
    if section != section_name:
        addition += len(f'[{section}]'.encode('utf-8')) + 1
    return addition


def _render_sectioned_envelope(
    version: str,
    sections: tuple[tuple[str, Iterable[str], int | None], ...],
    total_items: int,
    max_bytes: int,
) -> RenderedEnvelope | None:
    budget = max(0, int(max_bytes))
    soft_limit = min(ENVELOPE_SOFT_BYTES, budget)
    if not total_items:
        return RenderedEnvelope(text='', version=version, bytes=0, sections=(), dropped=0)
    base_size = len(f'<memory version="{version}">'.encode('utf-8')) + 1 + len('</memory>'.encode('utf-8'))
    items: list[tuple[str, str]] = []
    total = base_size
    section_name = None
    stopped = False
    incomplete = False

    def visit(section: str, lines: Iterable[str], declared_total: int | None) -> None:
        nonlocal total, section_name, stopped, incomplete
        consumed = 0
        for line in lines:
            if stopped:
                return
            consumed += 1
            addition = _line_addition(section, line, section_name)
            candidate = total + addition
            if candidate > soft_limit and (items or candidate > budget):
                stopped = True
                return
            section_name = section
            total = candidate
            items.append((section, line))
        if not stopped and declared_total is not None and consumed < declared_total:
            incomplete = True

    for section, lines, declared_total in sections:
        visit(section, lines, declared_total)
    if incomplete:
        return None
    text, rendered_sections = _assemble_envelope(version, items)
    return RenderedEnvelope(
        text=text,
        version=version,
        bytes=len(text.encode('utf-8')),
        sections=rendered_sections,
        dropped=total_items - len(items),
    )


def render_envelope(
    records,
    references=(),
    *,
    max_bytes: int = ENVELOPE_HARD_BYTES,
    index: MemoryIndex | None = None,
    assets=None,
) -> RenderedEnvelope:
    folded = index if index is not None else fold(records)
    version = memory_version(folded)
    rules, observations, decisions = _render_sections(folded)
    if references:
        media = _media_projection(folded)
        reference_lines = _reference_lines(
            references,
            assets,
            media['observations'],
            media['roles'],
            media['tombstones'],
        )
    else:
        reference_lines = []
    total_items = len(rules) + len(reference_lines) + len(observations) + len(decisions)
    rendered = _render_sectioned_envelope(
        version,
        (
            ('rules', (_record_line('rules', record) for record in rules), None),
            ('references', reference_lines, None),
            ('observations', (_record_line('observations', record) for record in observations), None),
            ('decisions', (_record_line('decisions', record) for record in decisions), None),
        ),
        total_items,
        max_bytes,
    )
    assert rendered is not None
    return rendered


def build_context_snapshot(index: MemoryIndex, *, version: str | None = None) -> dict:
    resolved_version = version if version is not None else memory_version(index)
    rules, observations, decisions = _render_sections(index)
    active = len(rules) + len(observations) + len(decisions)
    base_size = len(f'<memory version="{resolved_version}">'.encode('utf-8')) + 1 + len('</memory>'.encode('utf-8'))

    def section_payload(section: str, records: tuple[MemoryRecord, ...]) -> dict:
        lines: list[str] = []
        used = base_size
        section_name = None
        for record in records:
            line = _record_line(section, record)
            lines.append(line)
            used += _line_addition(section, line, section_name)
            section_name = section
            if used > ENVELOPE_HARD_BYTES:
                break
        return {'total': len(records), 'lines': lines}

    grouped = {'rules': rules, 'observations': observations, 'decisions': decisions}
    active_observations = sum(1 for record in observations if record.kind == 'observation')
    return {
        'seq': index.seq,
        'version': resolved_version,
        'active': active,
        'activeObservations': active_observations,
        'sections': {name: section_payload(name, grouped[name]) for name in MEMORY_SECTION_NAMES},
        'renderer': RENDERER_VERSION,
        'media': _snapshot_media(index),
    }


def render_context_snapshot(
    snapshot: dict,
    references=(),
    *,
    max_bytes: int = ENVELOPE_HARD_BYTES,
    assets=None,
) -> RenderedEnvelope | None:
    if not isinstance(snapshot, Mapping) or snapshot.get('renderer') != RENDERER_VERSION:
        return None
    media = snapshot.get('media')
    if (
        not isinstance(media, Mapping)
        or type(media.get('complete')) is not bool
        or not isinstance(media.get('observations'), Mapping)
        or not isinstance(media.get('roles'), Mapping)
        or not isinstance(media.get('tombstones'), list)
    ):
        return None
    if references and media['complete'] is not True:
        return None
    version = snapshot['version']
    sections = snapshot['sections']
    reference_lines = (
        _reference_lines(
            references,
            assets,
            media['observations'],
            media['roles'],
            media['tombstones'],
        )
        if references
        else []
    )
    total_items = sum(sections[name]['total'] for name in MEMORY_SECTION_NAMES) + len(reference_lines)
    return _render_sectioned_envelope(
        version,
        (
            ('rules', sections['rules']['lines'], sections['rules']['total']),
            ('references', reference_lines, len(reference_lines)),
            ('observations', sections['observations']['lines'], sections['observations']['total']),
            ('decisions', sections['decisions']['lines'], sections['decisions']['total']),
        ),
        total_items,
        max_bytes,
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
    policy_enabled: bool | None = None,
    capability=None,
) -> str:
    resolved = dict(config or {})
    runtime_name = '' if runtime is None else str(runtime)
    effective = capability if capability is not None else turn_capability(
        runtime_name, resolved, policy_enabled=policy_enabled,
    )
    return compute_config_fingerprint(
        runtime=runtime_name,
        engine_version=resolved.get('engineVersion'),
        model_config_id=model_config_id or resolved.get('id'),
        model_id=resolved.get('modelId'),
        provider_id=resolved.get('providerId'),
        protocol=resolved.get('protocol'),
        input_modalities=tuple(resolved.get('inputModalities') or ()),
        capability_version=effective.capability_version,
        image_input=effective.supported,
        image_input_reason=effective.reason,
        image_transport=effective.transport,
        image_transport_version=effective.transport_version,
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


def _memory_context_from_rendered(
    rendered: RenderedEnvelope,
    active: int,
    mode: str,
    conversation_id: UUID | str | None,
    turn_id: UUID | str | None,
    *,
    cards=(),
    active_observations: int = 0,
    snapshot_source: str = 'none',
) -> MemoryContext:
    version = rendered.version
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
        cards=tuple(cards),
        active_observations=active_observations,
        snapshot_source=snapshot_source,
    )


def _refresh_context_index_safe(store: MemoryStore, index: MemoryIndex, version: str | None = None) -> None:
    try:
        snapshot = build_context_snapshot(index, version=version)
        store.write_context_index(snapshot)
    except Exception:
        logger.exception('agent.memory.context_index.failed')


def prepare_memory_context(
    store: MemoryStore,
    mode: str,
    *,
    references=(),
    assets=None,
    conversation_id: UUID | str | None = None,
    turn_id: UUID | str | None = None,
) -> MemoryContext:
    if mode not in {'shadow', 'auto'} or not store.exists():
        return MemoryContext('', 0, None, {})
    try:
        snapshot = store.read_context_index()
    except (OSError, ValueError, TypeError):
        snapshot = None
    if snapshot is not None:
        try:
            rendered = render_context_snapshot(
                snapshot,
                references,
                max_bytes=ENVELOPE_HARD_BYTES - len(MEMORY_SEPARATOR.encode('utf-8')),
                assets=assets,
            )
        except (KeyError, TypeError, ValueError):
            rendered = None
        if rendered is not None:
            media = snapshot.get('media') or {}
            cards = reference_card_audit(
                references,
                assets,
                media.get('observations') or {},
                media.get('roles') or {},
                media.get('tombstones') or (),
            )
            return _memory_context_from_rendered(
                rendered, snapshot['active'], mode, conversation_id, turn_id,
                cards=cards,
                active_observations=int(snapshot['activeObservations']),
                snapshot_source='context-index',
            )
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
        assets=assets,
    )
    active = sum(1 for record in index.records.values() if record.status == 'active')
    media = _media_projection(index)
    cards = reference_card_audit(
        references,
        assets,
        media['observations'],
        media['roles'],
        media['tombstones'],
    )
    active_observations = sum(
        1 for record in index.records.values()
        if record.status == 'active' and record.kind == 'observation'
    )
    return _memory_context_from_rendered(
        rendered, active, mode, conversation_id, turn_id,
        cards=cards,
        active_observations=active_observations,
        snapshot_source='full-render',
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
                refs=tuple(refs or ()),
                journal_entries=tuple(existing_entries),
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
        if new_versions or store.read_context_index() is None:
            _refresh_context_index_safe(store, new_index, new_state.version)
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


def record_observation(
    store: MemoryStore,
    *,
    project_id: UUID,
    conversation_id: UUID,
    turn_id: UUID,
    observation: ObservationRecordInput,
    asset_name: str | None = None,
    config_fingerprint: str,
    now: str | None = None,
    cancel=None,
    deadline: float | None = None,
    guard=None,
) -> dict:
    check_deadline(cancel, deadline)
    timestamp = now or now_iso()
    store.ensure()
    with memory_lock(store, cancel, deadline, guard):
        check_deadline(cancel, deadline)
        with (guard() if guard is not None else nullcontext()):
            versions, _ = store.read_versions()
            index = fold(versions)
            previous = store.read_state()
            conversation_key = str(conversation_id)
            prior_conversation = previous.conversations.get(conversation_key) if previous is not None else None
            prior_journal_seq = prior_conversation.journalEvents if prior_conversation is not None else 0
            existing_entries, _ = store.read_journal(conversation_id)
            durable_journal_seq = max((item.seq for item in existing_entries), default=0)
            journal_seq = max(prior_journal_seq, durable_journal_seq) + 1
            canonical = canonical_observation_structured(observation.structured)
            entry = MemoryObservationEntry(
                id=journal_id(turn_id, 'observation', 'observation', journal_seq, canonical),
                seq=journal_seq,
                at=timestamp,
                conversationId=conversation_id,
                turnId=turn_id,
                type='observation',
                assetRef=observation.assetRef,
                assetName=_truncate(_clean_line(asset_name), 255) if asset_name else None,
                purpose=observation.purpose,
                structured=observation.structured,
                confidence=observation.confidence,
                method=observation.method,
                configFingerprint=config_fingerprint,
            )
            check_deadline(cancel, deadline)
            store.append_journal_entry(conversation_id, entry)
            check_deadline(cancel, deadline)
            new_state = build_state(
                index,
                previous,
                conversation_id=conversation_id,
                turn_id=turn_id,
                journal_seq=journal_seq,
            )
            store.write_state(new_state)
            _append_event_safe(store, {
                'type': 'observation',
                'at': timestamp,
                'mode': memory_mode(),
                'conversationId': str(conversation_id),
                'turnId': str(turn_id),
                'journalSeq': journal_seq,
                'observationId': str(entry.id),
                'assetId': str(entry.assetRef.assetId),
                'revision': entry.assetRef.revision,
                'fingerprint': entry.assetRef.fingerprint,
                'purpose': entry.purpose,
                'method': entry.method,
                'confidence': entry.confidence,
            })
            return {
                'status': 'recorded',
                'recorded': True,
                'mode': memory_mode(),
                'journalSeq': journal_seq,
                'observationId': str(entry.id),
                'assetId': str(entry.assetRef.assetId),
                'fingerprint': entry.assetRef.fingerprint,
                'purpose': entry.purpose,
                'method': entry.method,
                'confidence': entry.confidence,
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
            version = memory_version(index)
            if store.read_context_index() is None:
                _refresh_context_index_safe(store, index, version)
            return existing, True, version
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
        _refresh_context_index_safe(store, new_index, new_state.version)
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

TURN_AUDIT_ITEM_LIMIT = 32


def build_turn_audit(
    *,
    memory_mode: str,
    memory_context: MemoryContext | None,
    capability,
    runtime: str,
    model: str | None,
    config_fingerprint: str | None,
    observation_audit=(),
    attachment_plan=None,
    budget: dict | None = None,
) -> dict:
    """Metadata-only memory/attachment audit for one turn's timing file."""
    from opendirector.agent import attachments as attachment_module

    audit: dict = {}
    if attachment_plan is not None:
        policy_enabled = bool(getattr(attachment_plan, 'policy_enabled', False))
    else:
        policy_enabled = bool(getattr(capability, 'policy_enabled', False))
    fallback_reason = None
    if capability is not None and not getattr(capability, 'supported', False):
        fallback_reason = getattr(capability, 'reason', None)
    elif not policy_enabled:
        fallback_reason = getattr(attachment_module, 'ATTACHMENT_POLICY_OFF', 'image_input_policy_off')
    elif attachment_plan is not None and attachment_plan.omitted:
        reasons = [item.get('reason') for item in attachment_plan.omitted if isinstance(item, dict)]
        fallback_reason = (getattr(attachment_module, 'ATTACHMENT_BUDGET', 'image_attachment_budget')
                           if getattr(attachment_module, 'ATTACHMENT_BUDGET', None) in reasons
                           else next((reason for reason in reasons if reason), None))
    if memory_mode != 'off':
        context = memory_context
        stats = (context.stats if context is not None else {}) or {}
        observations = [
            {
                'status': str(item.get('status') or ''),
                'reason': str(item.get('reason') or ''),
                'assetRef': dict(item.get('assetRef') or {}),
                'fingerprint': str(item.get('fingerprint') or ''),
                **({'observationId': str(item['observationId'])}
                   if isinstance(item.get('observationId'), str) else {}),
            }
            for item in list(observation_audit or ())[:TURN_AUDIT_ITEM_LIMIT]
            if isinstance(item, dict)
        ]
        all_observations = [item for item in (observation_audit or ()) if isinstance(item, dict)]
        cards = [dict(item) for item in ((context.cards if context is not None else ()) or ())][
            :TURN_AUDIT_ITEM_LIMIT
        ]
        snapshot_source = context.snapshot_source if context is not None else 'none'
        budget_view = dict(budget or {})
        if attachment_plan is not None:
            budget_view['attachmentReserve'] = attachment_plan.wire_reserve()
            budget_view['attachmentBytes'] = sum(item.bytes for item in attachment_plan.selected)
        audit['memory'] = {
            'mode': memory_mode,
            'envelope': {
                'version': stats.get('version'),
                'bytes': int(stats.get('bytes') or 0),
                'sections': list(stats.get('sections') or []),
                'dropped': int(stats.get('dropped') or 0),
                'injected': bool(stats.get('version')) and bool(context is not None and context.prefix),
            },
            'cards': cards,
            'cardCount': len(cards),
            'observations': observations,
            'observationCounts': {
                'accepted': sum(1 for item in all_observations if item.get('status') == 'accepted'),
                'rejected': sum(1 for item in all_observations if item.get('status') == 'rejected'),
            },
            'observationsTruncated': len(all_observations) > TURN_AUDIT_ITEM_LIMIT,
            'activeObservations': int(context.active_observations if context is not None else 0),
            'capability': capability.as_dict() if capability is not None else None,
            'model': model,
            'runtime': runtime,
            'configFingerprint': config_fingerprint,
            'snapshotSource': snapshot_source,
            'fallback': {
                'attachment': fallback_reason,
                'memory': 'snapshot_fallback' if snapshot_source == 'full-render' else None,
            },
            'fallbackReason': fallback_reason,
            'budget': budget_view or None,
        }
    if attachment_plan is not None and policy_enabled:
        section = attachment_plan.as_dict()
        section.update({
            'model': model,
            'runtime': runtime,
            'configFingerprint': config_fingerprint,
            'fallbackReason': fallback_reason,
            'reserveBytes': attachment_plan.wire_reserve(),
        })
        audit['attachment'] = section
    return audit
