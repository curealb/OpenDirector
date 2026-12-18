"""Commit documents published by project storage.

A commit record fixes the command, snapshot, receipt, and optional outbox
event. ``object_changes`` checks revisions when a service hands storage a new
snapshot. Choosing which service runs a command stays in the application layer.
"""
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import Field, model_serializer, model_validator

from opendirector.domain.creation.base import Contract, Digest, ObjectVersion, digest
from opendirector.domain.creation.commands import Command, CommandReceipt, ProjectEvent, command_fingerprint
from opendirector.domain.creation.index import object_index
from opendirector.domain.creation.project import ProjectSnapshot
from opendirector.domain.creation.validation import ContractError
from opendirector.domain.projects import project_name
from opendirector.infrastructure.directories import sync_directory
from opendirector.infrastructure.local_projects import staged_json, write_json
from opendirector.ports.files import AssetFileDelete, AssetFileWrite


class Manifest(Contract):
    format: Literal['opendirector-project'] = Field(default='opendirector-project', description='Serialized format identifier.')
    formatVersion: Literal[2] = Field(default=2, description='Project format version.')
    id: UUID = Field(description='Stable object ID.')
    name: str = Field(description='User-visible name.')
    head: UUID = Field(description='Current committed command ID.')


class CommitRecord(Contract):
    schemaVersion: Literal[1] = Field(default=1,
        description='Record schema version. An omitted version on a rejected receipt denotes stored effective orders.')
    command: Command = Field(description='Immutable command recorded in this commit.')
    previousHead: UUID | None = Field(description='Previous commit ID, or null for project creation.')
    snapshot: ProjectSnapshot = Field(description='Authoritative project snapshot.')
    receipt: CommandReceipt = Field(description='Immutable command execution receipt.')
    event: ProjectEvent | None = Field(description='Project change event, if emitted.')

    @property
    def legacy_compatible_rejection(self) -> bool:
        return self.receipt.status == 'rejected' and 'schemaVersion' not in self.model_fields_set

    @model_serializer(mode='wrap', when_used='json')
    def serialize_record(self, serialize):
        value = serialize(self)
        if self.legacy_compatible_rejection:
            value.pop('schemaVersion', None)
        return value

    def _replay_rule(self) -> Literal['legacy', 'position', 'legacy_compatible_rejection'] | None:
        fingerprint = self.receipt.inputFingerprint
        legacy = command_fingerprint(self.command, order_rule='legacy')
        if self.legacy_compatible_rejection:
            effective = digest(self.command, context={'reference_order': 'position'})
            return 'legacy_compatible_rejection' if fingerprint == legacy == effective else None
        if fingerprint == legacy:
            return 'legacy'
        if fingerprint == command_fingerprint(self.command, order_rule='position'):
            return 'position'
        return None

    def matches_command(self, command: Command) -> bool:
        rule = self._replay_rule()
        if rule is None:
            return False
        if rule == 'legacy_compatible_rejection':
            fingerprint = digest(command, context={'reference_order': 'position'})
        else:
            fingerprint = command_fingerprint(command, order_rule=rule)
        return self.receipt.inputFingerprint == fingerprint

    def history_entry(self):
        """Detached user-history metadata. A source created off-canvas has no display edit to undo."""
        if self.event is None:
            return None
        if self.command.type == 'creation.batch' and len(self.command.payload.operations) == 2:
            show, hide = self.command.payload.operations
            if show.type == 'canvas.show' and hide.type == 'canvas.hide':
                item = show.payload.item
                changed = self.event.changed
                if (item.kind in {'audio', 'video'} and item.binding.role == 'material' and item.id == hide.payload.itemId
                        and len(changed) == 1 and changed[0].change == 'created'
                        and changed[0].version.objectType == 'canvas_item' and changed[0].version.id == item.id):
                    return None
        return dict(commandId=self.command.commandId, type=self.command.type, cursor=self.event.cursor,
                    source=self.event.source, targetCommandId=getattr(self.command.payload, 'targetCommandId', None))

    @model_validator(mode='after')
    def consistent(self):
        if (self.command.projectId != self.snapshot.project.id
                or self.receipt.projectId != self.command.projectId
                or self.receipt.commandId != self.command.commandId
                or self.receipt.eventCursor != self.snapshot.eventCursor
                or self._replay_rule() is None):
            raise ValueError('Commit identity is inconsistent')
        applied = self.receipt.status in {'applied', 'accepted'}
        if applied != (self.event is not None):
            raise ValueError('Only applied commits have outbox events')
        if self.event is not None:
            if (self.event.projectId != self.command.projectId or self.event.commandId != self.command.commandId
                    or self.event.cursor != self.snapshot.eventCursor or self.event.jobIds != self.receipt.jobIds
                    or tuple(change.version for change in self.event.changed) != self.receipt.changed):
                raise ValueError('Outbox event differs from the committed receipt')
        return self


class CommitIntent(Contract):
    schemaVersion: Literal[1, 2] = Field(default=1,
        description='Journal schema version. Version 2 requires a reader that preserves the rejection replay rule.')
    fromName: str | None = Field(description='Original project directory name.')
    toName: str = Field(description='Destination project directory name.')
    beforeFingerprint: Digest | None = Field(description='Fingerprint of the project before this commit.')
    record: CommitRecord = Field(description='Immutable commit awaiting publication.')
    files: tuple[AssetFileWrite, ...] = Field(default=(), description='Staged asset files installed before commit publication.')
    deletes: tuple[AssetFileDelete, ...] = Field(default=(), description='Asset file removals performed after publication.')

    @model_validator(mode='after')
    def consistent(self):
        if (self.schemaVersion == 2) != self.record.legacy_compatible_rejection:
            raise ValueError('Journal version does not match the record replay rule')
        project_name(self.toName)
        if self.fromName is not None:
            project_name(self.fromName)
        creating = self.fromName is None
        if creating != (self.record.previousHead is None) or creating != (self.beforeFingerprint is None):
            raise ValueError('Creation intent has no prior project')
        if creating and self.record.command.type != 'project.create':
            raise ValueError('First commit must create a project')
        ids = [write.assetId for write in self.files]
        if len(ids) != len(set(ids)):
            raise ValueError('File destinations must be unique')
        assets = {asset.id: asset for asset in self.record.snapshot.assets}
        created = {version.id for version in self.record.receipt.changed if version.objectType == 'asset'}
        for write in self.files:
            asset = assets.get(write.assetId)
            if (asset is None or asset.id not in created or asset.fingerprint != write.fingerprint
                    or asset.metadata.size != write.size):
                raise ValueError('File write must match its committed asset')
        deleted = {change.version.id for change in self.record.event.changed if change.change == 'deleted' and change.version.objectType == 'asset'} if self.record.event else set()
        if any(value.assetId not in deleted or value.assetId in assets for value in self.deletes):
            raise ValueError('Deleted files must have committed asset deletions')
        return self


def durable_json(path: Path, value, *, publish_guard=None):
    if publish_guard is None:
        write_json(path, value)
        sync_directory(path.parent)
        return
    with staged_json(path, value) as publish, publish_guard:
        publish()
        sync_directory(path.parent)


def object_changes(before, after, command, *, derived_canvas=frozenset()):
    """The storage boundary also checks revisions on trusted service writes."""
    old = object_index(before) if before else {}
    new = object_index(after)
    expected = {(item.objectType, item.id): item.revision for item in command.expectedVersions}
    changed = []
    for key in sorted(old.keys() | new.keys(), key=lambda item: (item[0], str(item[1]))):
        previous, current = old.get(key), new.get(key)
        if previous == current:
            continue
        kind, object_id = key
        derived = kind == 'canvas_item' and object_id in derived_canvas
        if previous is not None and not derived and expected.get(key) != previous.revision:
            raise ContractError('revision_conflict', 'Every changed object requires its current version', object_id)
        if current is not None and current.revision != (previous.revision + 1 if previous else 1):
            raise ContractError('revision_conflict', 'Object revisions must advance exactly once', object_id)
        change = 'created' if previous is None else 'deleted' if current is None else 'updated'
        if kind == 'canvas_item' and previous and current and previous.visible and not current.visible:
            change = 'hidden'
        changed.append(dict(version=ObjectVersion(objectType=kind, id=object_id,
                            revision=current.revision if current else previous.revision), change=change))
    return changed
