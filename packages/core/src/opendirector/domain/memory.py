from __future__ import annotations

from hashlib import sha256
import json
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field

from opendirector.domain.creation.assets import AssetRef


MemoryKind = Literal['constraint', 'preference', 'decision', 'fact', 'observation', 'correction']
MemoryStatus = Literal['candidate', 'active', 'superseded', 'suppressed', 'tombstone']
MemorySource = Literal['preference-change', 'published-asset', 'revision', 'decision', 'remember']
FINGERPRINT_PATTERN = r'^sha256:[0-9a-f]{64}$'
TOOLS_DIGEST = 'sha256:' + sha256(b'opendirector:agent-tools:v1').hexdigest()


class MemoryModel(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)


class MemoryScope(MemoryModel):
    type: Literal['project'] = 'project'


class MemoryEvidence(MemoryModel):
    turnId: UUID
    conversationId: UUID
    assetRef: AssetRef | None = None
    assetName: str | None = Field(default=None, max_length=255)
    assetRole: str | None = Field(default=None, max_length=64)
    configFingerprint: str = Field(pattern=FINGERPRINT_PATTERN)
    source: MemorySource


class MemoryRecord(MemoryModel):
    v: Literal[1] = 1
    seq: int = Field(ge=1)
    id: UUID
    projectId: UUID
    kind: MemoryKind
    status: MemoryStatus
    scope: MemoryScope = Field(default_factory=MemoryScope)
    subject: str = Field(min_length=1, max_length=512)
    text: str = Field(min_length=1, max_length=4000)
    summary: str = Field(min_length=1, max_length=1000)
    evidence: tuple[MemoryEvidence, ...] = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)
    source: str = Field(min_length=1, max_length=128)
    supersedes: UUID | None = None
    createdAt: str = Field(min_length=1, max_length=64)
    updatedAt: str = Field(min_length=1, max_length=64)
    tombstonedAt: str | None = Field(default=None, max_length=64)


class MemoryJournalEntry(MemoryModel):
    v: Literal[1] = 1
    id: UUID
    seq: int = Field(ge=1)
    at: str = Field(min_length=1, max_length=64)
    conversationId: UUID
    turnId: UUID
    type: Literal['turn'] = 'turn'
    status: str = Field(min_length=1, max_length=64)
    preferences: dict = Field(default_factory=dict)
    refs: tuple[dict, ...] = ()
    publishedAssets: tuple[dict, ...] = ()
    decisionIds: tuple[str, ...] = ()
    revised: bool = False


class MemoryCounts(MemoryModel):
    active: int = 0
    candidate: int = 0
    superseded: int = 0
    suppressed: int = 0
    tombstone: int = 0


class MemoryConversationState(MemoryModel):
    lastTurnId: UUID | None = None
    lastInjectedVersion: str | None = Field(default=None, pattern=FINGERPRINT_PATTERN)
    journalEvents: int = Field(default=0, ge=0)


class MemoryState(MemoryModel):
    v: Literal[1] = 1
    seq: int = Field(default=0, ge=0)
    version: str = Field(pattern=FINGERPRINT_PATTERN)
    counts: MemoryCounts = Field(default_factory=MemoryCounts)
    conversations: dict[str, MemoryConversationState] = Field(default_factory=dict)
    configFingerprint: str | None = Field(default=None, pattern=FINGERPRINT_PATTERN)


def normalize_text(value: str) -> str:
    return ' '.join(str(value).split()).casefold()


def content_hash(text: str) -> str:
    return sha256(normalize_text(text).encode('utf-8')).hexdigest()


def record_id(project_id: UUID | str, kind: str, subject: str, text: str) -> UUID:
    key = f'opendirector:memory:record:{UUID(str(project_id))}:{kind}:{subject}:{content_hash(text)}'
    return uuid5(NAMESPACE_URL, key)


def journal_id(turn_id: UUID | str, rule: str, kind: str, index: int, text: str) -> UUID:
    key = f'opendirector:memory:journal:{UUID(str(turn_id))}:{rule}:{kind}:{index}:{content_hash(text)}'
    return uuid5(NAMESPACE_URL, key)


def config_fingerprint(
    *,
    runtime: str,
    engine_version: str | None = None,
    model_config_id: str | None = None,
    model_id: str | None = None,
    provider_id: str | None = None,
    protocol: str | None = None,
    input_modalities: tuple[str, ...] | list[str] = (),
    skills_digest: str = '',
    tools_digest: str = TOOLS_DIGEST,
) -> str:
    payload = {
        'runtime': runtime,
        'engineVersion': engine_version,
        'modelConfigId': model_config_id,
        'modelId': model_id,
        'providerId': provider_id,
        'protocol': protocol,
        'inputModalities': sorted(str(item) for item in input_modalities),
        'skillsDigest': skills_digest,
        'toolsDigest': tools_digest,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return 'sha256:' + sha256(encoded).hexdigest()
