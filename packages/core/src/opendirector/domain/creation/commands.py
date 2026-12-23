"""Shared HTTP/Agent command and query schemas. No operation is executed here."""
import json
import shlex
from hashlib import sha256
from typing import Annotated, Literal, Union
from uuid import UUID

from pydantic import ConfigDict, Field, TypeAdapter, create_model, field_serializer, model_serializer, model_validator
from pydantic_core import PydanticCustomError

from .assets import AssetRef, MediaMetadata
from .base import CanvasColor, Contract, Digest, GenerationKind, MediaKind, NonNegative, ObjectVersion, Point, Positive, Revision, digest, unique
from .segment_run import SegmentRunPlan
from .canvas import GroupAssembly, CanvasItem
from .contract_messages import contract_error, contract_text, kebab
from .editors import EditorDocument, TimelineDocument
from .pipeline import PipelineCachePolicy, PipelineScope
from opendirector.domain.rule_facts import VIDEO_PROMPT_MAX_LENGTH
from .generation import GenerationSpec, Job, ResultFeedbackCode, ResultFeedbackReason, VideoPromptPart, Reference


class ProjectCreate(Contract):
    name: str = Field(min_length=1, max_length=100, pattern=r'\S', description='User-visible name.')


    defaultNameIndex: Positive | None = Field(default=None, exclude_if=lambda value: value is None,
                                          description="Index for an automatically named initial project.")


class ProjectRename(Contract):
    name: str = Field(min_length=1, max_length=100, pattern=r'\S', description='User-visible name.')


class AssetImport(Contract):
    uploadHandle: UUID = Field(description='Server-issued staged upload ID.')  # File bytes are transferred separately; no arbitrary path.
    name: str = Field(min_length=1, max_length=255, description='User-visible name.')
    expectedKind: MediaKind = Field(description='Required media kind, when specified.')


class ArtifactPublish(Contract):
    """Publish a file from a server-owned execution context without generating media."""
    model_config = ConfigDict(json_schema_extra={'examples': [
        {'path': 'clips/segment-01.mp4', 'name': '片段 01'},
    ]})

    path: str = Field(min_length=1, max_length=4096, description='Artifact path relative to the server-owned execution directory.')
    name: str = Field(min_length=1, max_length=255, description='User-visible name.')
    expectedKind: MediaKind | None = Field(default=None, description='Required media kind, when specified.')
    sources: tuple[AssetRef, ...] = Field(default=(), max_length=100, description='Ordered source asset versions.')
    sourceItemId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Canvas node holding the source asset, when the derivation should appear on the canvas.')
    sourceAssetId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Asset read from the source canvas node when preparing the artifact.')

    @model_validator(mode='after')
    def canvas_source(self):
        if (self.sourceItemId is None) != (self.sourceAssetId is None):
            raise ValueError('Artifact canvas provenance requires both sourceItemId and sourceAssetId.')
        return self


class AssetWriteText(Contract):
    name: str = Field(min_length=1, max_length=255, description='User-visible name.')
    text: str = Field(max_length=1024 * 1024, description='UTF-8 text content or search query.')
    previousAsset: AssetRef | None = Field(default=None, description='Previous immutable version for a new text asset version.')
    # Manual/Agent provenance is supplied by the trusted application context.


class AssetMetadataUpdate(Contract):
    assetId: UUID = Field(description='Asset ID.')
    name: str = Field(min_length=1, max_length=255, description='User-visible name.')


class AssetDelete(Contract):
    assetIds: tuple[UUID, ...] = Field(min_length=1, max_length=100, description='Target asset IDs.')
    clearHistory: bool = Field(default=False, description='Whether the confirmed deletion also clears dependent history.')

    @model_validator(mode='after')
    def assets(self):
        unique(self.assetIds, 'delete asset IDs')
        return self


class GroupPlanDraft(Contract):
    model_config = ConfigDict(json_schema_extra={'examples': [{
        'groupId': '00000000-0000-0000-0000-000000000001',
        'plan': {
            'source': {
                'assetId': '00000000-0000-0000-0000-000000000002',
                'kind': 'video', 'revision': 1, 'fingerprint': 'sha256:' + '0' * 64,
            },
            'fps': 24, 'frameCount': 24,
            'entries': [{
                'kind': 'generated', 'sourceStart': 0, 'sourceEnd': 24,
                'itemId': '00000000-0000-0000-0000-000000000003',
                'shot': 'opening', 'step': {'kind': 'anchor'},
            }],
        },
        'assembly': {
            'timelineItemId': '00000000-0000-0000-0000-000000000004',
            'outputItemId': '00000000-0000-0000-0000-000000000005',
            'clips': [{
                'itemId': '00000000-0000-0000-0000-000000000003',
                'inFrame': 0, 'outFrame': 24,
            }],
        },
    }]})

    groupId: UUID = Field(description='Canvas group holding the draft.')
    plan: SegmentRunPlan = Field(description='Segment intervals in source order.')
    assembly: GroupAssembly = Field(description='Retained frames for the generated intervals.')
    planLocale: Literal['zh-CN', 'en-US'] = Field(default='zh-CN', description='Language of the published plan.')
    planNotes: str = Field(default='', max_length=16000, description='Notes accompanying the plan.')


PositionSpace = Literal['parent', 'canvas']


class CanvasPlacement(Contract):
    positionSpace: PositionSpace | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Use canvas for absolute coordinates or parent for group-relative coordinates. An explicit choice is required when creating a child item in a group.')


class CanvasShow(CanvasPlacement):
    item: CanvasItem = Field(description='Canvas display item to create or restore.')


class CanvasCreateGeneration(CanvasPlacement):
    spec: GenerationSpec = Field(description='New configuration with purpose=generation.')
    item: CanvasItem = Field(description='Visible item bound to spec.id with role=generation.')
    references: tuple[Reference, ...] = Field(default=(), description='Input references. Every canvas-derived reference must retain its source node: source.id for follow_current, sourceVersion for pinned. Never replace a canvas reference with an asset-only binding.')

    def ordered_references(self) -> tuple[Reference, ...]:
        return tuple(
            reference if 'order' in reference.model_fields_set else reference.model_copy(update={'order': position})
            for position, reference in enumerate(self.references)
        )

    @field_serializer('references', mode='wrap', when_used='json')
    def serialize_reference_orders(self, references, serialize, info):
        order_rule = (info.context or {}).get('reference_order')
        if order_rule == 'position':
            return serialize(self.ordered_references())
        values = serialize(references)
        if order_rule != 'legacy':
            for reference, value in zip(references, values):
                if 'order' not in reference.model_fields_set:
                    value.pop('order', None)
        return values

    @model_validator(mode='after')
    def bindings(self):
        if not self.item.visible:
            raise ValueError('New generation node must be visible')
        if self.spec.purpose != 'generation':
            raise ValueError('Generation node requires spec.purpose=generation')
        if self.item.binding.role != 'generation' or self.item.binding.objectRef.id != self.spec.id:
            raise ValueError('Canvas item must bind to the new generation configuration')
        if self.item.kind != self.spec.kind or self.item.projectId != self.spec.projectId:
            raise ValueError('Canvas item and generation configuration must have the same project and kind')
        if any(ref.targetSpecId != self.spec.id or ref.projectId != self.spec.projectId for ref in self.references):
            raise ValueError('References must belong to the new generation configuration')
        return self


class CanvasMoveItem(CanvasPlacement):
    itemId: UUID = Field(description='Canvas item ID.')
    position: Point = Field(description='Target position in the selected coordinate space.')


class CanvasMove(Contract):
    items: tuple[CanvasMoveItem, ...] = Field(min_length=1, max_length=500, description='Ordered entries in this collection.')

    @model_validator(mode='after')
    def items_unique(self):
        unique([item.itemId for item in self.items], 'moved canvas IDs')
        return self


class CanvasPresentationUpdate(CanvasPlacement):
    itemId: UUID = Field(description='Canvas item ID.')
    title: str | None = Field(default=None, max_length=255, description='User-visible title.')
    width: Positive | None = Field(default=None, description='Width in pixels.')
    height: Positive | None = Field(default=None, description='Height in pixels.')
    zIndex: int | None = Field(default=None, strict=True, description='Canvas stacking order.')
    locked: bool | None = Field(default=None, description='Whether edits to this object are blocked.')
    # Omitted when unset so commands recorded before this field keep their fingerprint.
    color: CanvasColor | None = Field(default=None, exclude_if=lambda value: value is None, description="Group background color in #RRGGBB format, or '' for the default.")
    parentId: UUID | None = Field(default=None, description='Parent canvas group ID, or null for the root.')
    # Presence of parentId distinguishes retaining a group from ungrouping.
    autoLayout: Literal['run', 'pipeline', 'free'] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Enable Pipeline layout for a top-level group, or use free to return it to manual layout.')

    position: Point | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Target position when setting parentId, relative to that parent by default. Use canvas.move for position-only changes.')
    preserveCanvasPosition: Literal[True] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Retain the absolute position when changing parentId. Use parentId=null to ungroup.')

    @model_serializer(mode='wrap', when_used='json')
    def preserve_parent_presence(self, serialize):
        value = serialize(self)
        if 'parentId' not in self.model_fields_set:
            value.pop('parentId', None)
        return value

    @model_validator(mode='after')
    def validate_placement(self):
        if self.position is not None and not self.preserveCanvasPosition and 'parentId' not in self.model_fields_set:
            def document(kind, payload, revision):
                body = json.dumps({'type': kind, 'payload': payload}, separators=(',', ':'), ensure_ascii=False)
                return (f'{body[:-1]},"expectedVersions":[{{"objectType":"canvas_item",'
                        f'"id":"{self.itemId}","revision":{revision}}}]}}')
            entry = {'itemId': str(self.itemId), 'position': self.position.model_dump(mode='json'),
                     **({'positionSpace': self.positionSpace} if self.positionSpace else {})}
            items = json.dumps([entry], separators=(',', ':'))
            rest = [name for name in type(self).model_fields if name in self.model_fields_set
                    and name not in {'itemId', 'position', 'positionSpace'}]
            unlock = bool(rest) and self.locked is False
            move_revision, update_revision = ('NEXT_REVISION', 'REVISION') if unlock else ('REVISION', 'NEXT_REVISION')
            command = document('canvas.move', {'items': [entry]}, move_revision)
            cli = f"opendirector canvas move --items '{items}' --expected-version canvas_item:{self.itemId}:{move_revision}"
            if not rest:
                raise contract_error('use_canvas_move', command=command, cli=cli)
            payload = self.model_dump(mode='json', include={'itemId', *rest})
            update = document('canvas.update', payload, update_revision)
            options = ' '.join(f'--{kebab(name)} {shlex.quote(value if isinstance(value, str) else json.dumps(value))}'
                               for name, value in payload.items() if name != 'itemId')
            update_cli = (f'opendirector canvas update --item-id {self.itemId} {options} '
                          f'--expected-version canvas_item:{self.itemId}:{update_revision}')
            steps = ((update, update_cli), (command, cli)) if unlock else ((command, cli), (update, update_cli))
            raise contract_error('split_canvas_update', fields=', '.join(rest), first=steps[0][0], first_cli=steps[0][1],
                                 second=steps[1][0], second_cli=steps[1][1])
        if (self.position is not None or self.preserveCanvasPosition) and 'parentId' not in self.model_fields_set:
            raise ValueError('An explicit reparent placement requires parentId')
        if self.preserveCanvasPosition and self.position is not None:
            raise ValueError('preserveCanvasPosition cannot be combined with position')
        if self.positionSpace is not None and self.position is None:
            raise ValueError('positionSpace requires position')
        return self


class CanvasHide(Contract):
    itemId: UUID = Field(description='Canvas item ID.')


class CanvasMaterialize(Contract):
    itemId: UUID = Field(description='Canvas item ID.')
    asset: AssetRef = Field(description='Immutable asset version.')
    discardGenerationDraft: bool = Field(default=False, description='Whether material replacement discards the generation draft.')


class VideoTrim(Contract):
    sourceItemId: UUID = Field(description='Stable canvas video node ID from the plan or project snapshot.')
    source: AssetRef = Field(description='Exact video asset version observed on the source node when planning the trim.',
        examples=[{'assetId': '00000000-0000-0000-0000-000000000000', 'revision': 1,
                   'fingerprint': 'sha256:' + '0' * 64, 'kind': 'video'}])
    startSeconds: NonNegative = Field(description='Start of the retained range in the source video, in seconds.')
    endSeconds: Positive = Field(description='End of the retained range in the source video, in seconds.')
    name: str = Field(min_length=1, max_length=255, pattern=r'\S', description='User-visible name of the new video asset and node.')

    @model_validator(mode='after')
    def source_range(self):
        if self.source.kind != 'video':
            raise ValueError('Video trim requires a video source')
        if self.startSeconds >= self.endSeconds:
            raise ValueError('endSeconds must be greater than startSeconds')
        return self



class CanvasApplyEdit(Contract):
    itemId: UUID = Field(description='Canvas item ID.')
    source: AssetRef = Field(description='Input source or recorded provenance.')
    asset: AssetRef = Field(description='Immutable asset version.')
    editorId: UUID = Field(description='Editable document ID.')


class GroupConfigureAssembly(Contract):
    groupId: UUID = Field(description='Canvas group receiving the assembly configuration.')
    assembly: GroupAssembly | None = Field(description='Saved assembly recipe, or null to remove it. Edits keep confirmed guide requirements and step identities.', examples=[{
        'timelineItemId': '00000000-0000-0000-0000-000000000001',
        'outputItemId': '00000000-0000-0000-0000-000000000002',
        'clips': [{'itemId': '00000000-0000-0000-0000-000000000003', 'inFrame': 18, 'outFrame': 118,
                   'reverse': True, 'frameLimit': 118}],
    }])


class GroupAssemble(Contract):
    groupId: UUID = Field(description='Canvas group with a saved assembly recipe. Include the timeline node, its editor document, and any existing output node in expectedVersions.')
    jobIds: tuple[UUID, ...] = Field(min_length=1, max_length=50, description='Completed jobs selected for this run.')

    @model_validator(mode='after')
    def unique_jobs(self):
        unique(self.jobIds, 'workflow job IDs')
        return self
class PipelineStart(Contract):
    harnessModelId: str | None = Field(default=None, min_length=1, max_length=200, exclude_if=lambda value: value is None,
        description='Current AI assistant model for this Harness generation attempt. Omit to follow the CLI default.')
    scope: PipelineScope = Field(description='Target canvas scope to compile and execute.')
    cachePolicy: PipelineCachePolicy = Field(default='reuse', description='Cache reuse strategy for unchanged nodes.')
    forceFromItemId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Optional step ID from which to force re-execution when cachePolicy is force_from_node.')
    stopOnFailure: bool = Field(default=False, description='Whether to cancel remaining pending steps after the first failure.')
    maxConcurrency: Annotated[int, Field(strict=True, ge=1, le=16)] = Field(default=4,
        description='Maximum number of independent pipeline steps executed concurrently.')


class PipelineControl(Contract):
    executionId: UUID = Field(description='Target Pipeline execution ID.')


class PipelineRetry(Contract):
    harnessModelId: str | None = Field(default=None, min_length=1, max_length=200, exclude_if=lambda value: value is None,
        description='Current AI assistant model for this Harness generation attempt. Omit to follow the CLI default.')
    executionId: UUID = Field(description='Target settled Pipeline execution ID to retry.')
    stopOnFailure: bool = Field(default=False, description='Whether to cancel remaining pending steps after the first failure.')
    maxConcurrency: Annotated[int, Field(strict=True, ge=1, le=16)] = Field(default=4,
        description='Maximum number of independent pipeline steps executed concurrently.')


class PipelineAdopt(Contract):
    executionId: UUID = Field(description='Target Pipeline execution ID awaiting candidate adoption.')
    itemId: UUID = Field(description='Canvas item ID whose candidate is being adopted.')
    jobId: UUID = Field(description='Succeeded candidate job ID to adopt.')


class TimelineCreate(Contract):
    document: TimelineDocument = Field(description='New editable timeline document. Assign a fresh document ID.')
    itemId: UUID = Field(description='Fresh canvas node ID, distinct from the document ID.')
    title: str = Field(default='', max_length=255, description='User-visible canvas node title.')
    position: Point = Field(default_factory=Point, description='Position on the root canvas.')


class TimelinePublishRender(Contract):
    itemId: UUID = Field(description='Canvas item ID.')
    editorId: UUID = Field(description='Editable document ID.')
    asset: AssetRef = Field(description='Immutable asset version.')
    outputId: UUID = Field(description='Published canvas output ID.')
    expectedOutputRevision: Revision | None = Field(default=None, exclude_if=lambda value: value is None, description='Current output node revision when appending a rendered version.')
    title: str = Field(default='合成视频', max_length=255, description='User-visible title.')
    position: Point = Field(default_factory=Point, description='Position in the owning canvas or stage.')


class MediaPublicationOutput(Contract):
    itemId: UUID = Field(description='Canvas item ID.')
    asset: AssetRef = Field(description='Immutable asset version.')
    title: str = Field(min_length=1, max_length=255, description='User-visible title.')
    position: Point = Field(default_factory=Point, description='Position in the owning canvas or stage.')
    width: float = Field(default=352, gt=0, le=10000, description='Width in pixels.')
    height: float = Field(default=198, gt=0, le=10000, description='Height in pixels.')


class CanvasPublishMedia(Contract):
    itemId: UUID = Field(description='Canvas item ID.')
    source: AssetRef | None = Field(default=None, description='Input source or recorded provenance.')
    sourceEditorId: UUID | None = Field(default=None, description='Source editable document ID.')
    document: EditorDocument = Field(description='Editable document owned by this operation.')
    outputs: tuple[MediaPublicationOutput, ...] = Field(min_length=1, max_length=50, description='Ordered published media outputs.')

    @model_validator(mode='after')
    def distinct_outputs(self):
        unique([output.itemId for output in self.outputs], 'output item IDs')
        unique([output.asset.assetId for output in self.outputs], 'output asset IDs')
        if self.document.kind not in {'media_edit', 'director', 'motion'}:
            raise ValueError('Local publication requires a media edit, director, or motion snapshot')
        return self


class CanvasConfigure(Contract):
    itemId: UUID = Field(description='Canvas item ID.')
    specId: UUID = Field(description='Generation configuration ID.')
    # Explicit conversion keeps the immutable handwritten asset in the catalog.
    preserveMaterial: bool = Field(default=False, description='Whether configuring generation retains current material.')


class CanvasEditorAttach(Contract):
    itemId: UUID = Field(description='Canvas item ID.')
    editorId: UUID = Field(description='Editable document ID.')


class SpecRestore(Contract):
    specId: UUID = Field(description='Generation configuration ID.')
    commandId: UUID = Field(description='Historical command providing the settings to restore.')
    referencePolicy: Literal['follow_current', 'pinned'] = Field(default='follow_current', description='Policy for restoring associated reference bindings.')

    restoreModel: bool | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Restore the historical model. Omit when the assistant is asked to restore settings only.')

class NodeVersionApply(Contract):
    itemId: UUID = Field(description='Canvas item ID.')
    asset: AssetRef = Field(description='Immutable asset version.')
    referencePolicy: Literal['follow_current', 'pinned'] = Field(default='follow_current', description='Policy for restoring associated reference bindings.')

    restoreModel: bool | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Allow a historical version to replace the selected model. Set only when the user requests that model.')

class SpecPromptWrite(Contract):
    specId: UUID = Field(description='Generation configuration ID.')
    prompt: str = Field(max_length=VIDEO_PROMPT_MAX_LENGTH, description='Generation prompt text.')
    promptContent: tuple[VideoPromptPart, ...] | None = Field(default=None, description='Structured prompt text and reference tokens.')


class NodeVersionExport(Contract):
    itemId: UUID = Field(description='Canvas item owning the historical generated video.')
    asset: AssetRef = Field(description='Historical generated video asset.')
    outputId: UUID = Field(description='New video generation item ID.')
    position: Point = Field(description='Canvas position for the exported item.')


class SpecWrite(Contract):
    spec: GenerationSpec = Field(description='Complete configuration with its current revision; the server increments it on commit. For updates, read the current spec, preserve unedited fields and submit its current expected version. Accepted job snapshots never change.')


class ReferenceWrite(Contract):
    reference: Reference = Field(description='Generation input reference. Preserve source canvas identity for canvas-derived references, whether following or pinned.')


class ReferenceRemove(Contract):
    referenceId: UUID = Field(description='Generation reference ID.')


class GenerationSubmit(Contract):
    harnessModelId: str | None = Field(default=None, min_length=1, max_length=200, exclude_if=lambda value: value is None,
        description='Current AI assistant model for this Harness generation attempt. Omit to follow the CLI default.')
    specId: UUID = Field(description='Include its current generation_spec revision in expectedVersions.',
        json_schema_extra={'x-version-object-type': 'generation_spec'})
    expectedSpecRevision: Revision = Field(description='Must match the specId revision in expectedVersions.')
    originItemId: UUID | None = Field(default=None,
        description='When set, include its current canvas_item revision in expectedVersions.',
        json_schema_extra={'x-version-object-type': 'canvas_item'})
    sourceDraftJobId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Finalize a successful Kling 4.5 Preview 480P job of this spec on its original account (Kling Open Platform before the output deadline, RunningHub within 14 days, Higgsfield until provider expiry). Separate charge. Returns a 1080P candidate with the original inputs.')
    confirmedUnknownJobId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Reserved for the canvas confirmation endpoint. Agent and ordinary command submissions cannot authorize a new charge. Ask the user to check the provider and confirm in generation history.')
    previousJobId: UUID | None = Field(default=None, description='Previous generation attempt ID.')
    adoptionPolicy: Literal['if_current', 'candidate_only'] = Field(default='if_current', description='Policy for adopting the completed result.')
    batchId: UUID | None = Field(default=None, description='Generation batch ID.')
    batchCount: int | None = Field(default=None, ge=2, le=8, exclude_if=lambda value: value is None,
        description='Atomically accept this many jobs before dispatch; the first may adopt, the remainder are candidates.')
    showAdditionalResult: bool = Field(default=False, description='Whether to display an additional result item.')

    @model_validator(mode='after')
    def presentation(self):
        if self.batchCount is not None and (self.batchId is None or self.sourceDraftJobId is not None):
            raise ValueError('Batch admission requires a batch ID and cannot finalize a draft job')
        if self.confirmedUnknownJobId and (not self.sourceDraftJobId or self.previousJobId):
            raise ValueError('Confirm a specific unknown draft finalization without a separate previousJobId')
        if self.showAdditionalResult and (self.originItemId is None or self.adoptionPolicy != 'candidate_only'):
            raise ValueError('Additional result display requires an origin and candidate-only adoption')
        return self


class JobControl(Contract):
    jobId: UUID = Field(description='Generation job ID.')


class JobCheckpoint(Contract):
    job: Job = Field(description='Generation execution record.')


class ResultSelect(Contract):
    specId: UUID = Field(description='Generation configuration ID.')
    resultId: UUID = Field(description='Generation result ID.')
    reason: ResultFeedbackReason | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Optional structured adoption reason. Omitted by legacy callers; when present, expectedVersions must include the result.')


class ResultReject(Contract):
    specId: UUID = Field(description='Generation configuration ID.')
    resultId: UUID = Field(description='Generation result ID.')
    reason: ResultFeedbackReason | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Optional structured rejection reason; omit to record an explicit rejection without a reason.')


class EditorWrite(Contract):
    document: EditorDocument = Field(description='Editable document owned by this operation.')


class HistoryReplay(Contract):
    targetCommandId: UUID = Field(description='Historical command to undo or redo.')


class EmptyPayload(Contract):
    pass


class CommandBase(Contract):
    commandId: UUID = Field(description='Stable command ID for idempotent replay.')
    projectId: UUID = Field(description='Owning project ID.')
    type: str = Field(description='Operation or variant discriminator.')
    expectedVersions: tuple[ObjectVersion, ...] = Field(default=(), description='Current versions of mutated existing objects; payload revision fields do not replace these.')
    expectedPreview: Digest | None = Field(default=None, description='Fingerprint of the confirmed impact preview.')

    @model_validator(mode='after')
    def scope_and_versions(self):
        unique([(version.objectType, version.id) for version in self.expectedVersions], 'expected object versions')
        payload = self.payload
        owned = getattr(payload, 'item', None) or getattr(payload, 'spec', None) or getattr(payload, 'reference', None) or getattr(payload, 'document', None)
        if owned and owned.projectId != self.projectId:
            raise ValueError('Command payload belongs to a different project')
        required = self.required_versions()
        if self.type == 'asset.delete' and self.expectedPreview is None:
            raise ValueError('Asset deletion requires an impact preview fingerprint')
        versions = {(version.objectType, version.id): version.revision for version in self.expectedVersions}
        if any(key not in versions for key in self.parse_required_versions()):
            raise PydanticCustomError('version_required', '{message}',
                                      {'message': self.missing_versions_message(versions)})
        if self.type == 'generation.submit' and versions[('generation_spec', payload.specId)] != payload.expectedSpecRevision:
            raise ValueError('Submission version differs from expected spec version')
        if self.type == 'timeline.publishRender' and payload.expectedOutputRevision is not None and versions[('canvas_item', payload.outputId)] != payload.expectedOutputRevision:
            raise ValueError('Output revision differs from its expected version')
        if self.type in {'generationSpec.update', 'editor.save', 'reference.update', 'reference.restore'}:
            obj = (payload.spec if self.type == 'generationSpec.update' else
                   payload.document if self.type == 'editor.save' else payload.reference)
            if versions[required[0]] != obj.revision:
                raise ValueError('Payload version differs from its expected version')
        return self


    def required_versions(self) -> list[tuple[str, UUID]]:
        payload = self.payload
        required = []
        if self.type in {'project.rename', 'project.trash', 'project.restore'}:
            required = [('project', self.projectId)]
        elif self.type in {'group.saveRunPlan', 'group.publishRun'}:
            required = [('canvas_item', payload.groupId)]
        elif self.type == 'canvas.publishMedia':
            required = [('canvas_item', payload.itemId), *[('asset', o.asset.assetId) for o in payload.outputs]]
            if payload.sourceEditorId:
                required.append(('editor_document', payload.sourceEditorId))
        elif self.type in {'canvas.applyEdit', 'timeline.publishRender'}:
            required = [('canvas_item', payload.itemId), ('asset', payload.asset.assetId), ('editor_document', payload.editorId)]
            if self.type == 'timeline.publishRender' and payload.expectedOutputRevision is not None:
                required.append(('canvas_item', payload.outputId))
        elif self.type in {'canvas.update', 'canvas.hide', 'canvas.materialize', 'canvas.applyEdit', 'canvas.configure', 'canvas.attachEditor', 'canvas.detachEditor', 'canvas.applyVersion'}:
            required = [('canvas_item', payload.itemId)]
        elif self.type in {'group.configureAssembly', 'group.assemble'}:
            required = [('canvas_item', payload.groupId)]
        elif self.type == 'canvas.exportVersion':
            required = [('canvas_item', payload.itemId), ('asset', payload.asset.assetId)]
        elif self.type == 'canvas.move':
            required = [('canvas_item', item.itemId) for item in payload.items]
        elif self.type == 'asset.updateMetadata':
            required = [('asset', payload.assetId)]
        elif self.type == 'asset.writeText' and payload.previousAsset:
            required = [('asset', payload.previousAsset.assetId)]
        elif self.type == 'asset.delete':
            required = [('asset', asset_id) for asset_id in payload.assetIds]
        elif self.type == 'generationSpec.update':
            required = [('generation_spec', payload.spec.id)]
        elif self.type in {'reference.update', 'reference.restore', 'reference.remove'}:
            required = [('reference', payload.referenceId if self.type == 'reference.remove' else payload.reference.id)]
        elif self.type == 'reference.add':
            required = [('generation_spec', payload.reference.targetSpecId)]
        elif self.type == 'generation.submit':
            required = [('generation_spec', payload.specId)]
            if payload.originItemId is not None:
                required.append(('canvas_item', payload.originItemId))
        elif self.type == 'result.select':
            required = [('generation_spec', payload.specId)]
            if payload.reason is not None:
                required.append(('result', payload.resultId))
        elif self.type == 'result.reject':
            required = [('generation_spec', payload.specId), ('result', payload.resultId)]
        elif self.type == 'editor.save':
            required = [('editor_document', payload.document.id)]
        return required

    def parse_required_versions(self) -> list[tuple[str, UUID]]:
        required = self.required_versions()
        if self.type == 'generation.submit':
            return [key for key in required if key[0] != 'canvas_item']
        return required

    def missing_versions_message(self, supplied) -> str:
        known = ({('generation_spec', self.payload.specId): self.payload.expectedSpecRevision}
                 if self.type == 'generation.submit' else {})
        entries, options = [], []
        for kind, identity in dict.fromkeys(self.required_versions()):
            if (kind, identity) in supplied:
                continue
            revision = known.get((kind, identity))
            entries.append(f'{{"objectType":"{kind}","id":"{identity}","revision":{revision or "REVISION"}}}')
            options.append(f'--expected-version {kind}:{identity}:{revision or "REVISION"}')
        return contract_text('version_required', entries=', '.join(entries), options=' '.join(options))


# HTTP/application contracts; Agent tool registration is a separate boundary.
_COMMANDS = (
    ('ProjectCreateCommand', 'project.create', ProjectCreate, 'Create a project.'),
    ('ProjectRenameCommand', 'project.rename', ProjectRename, 'Rename the project.'),
    ('ProjectTrashCommand', 'project.trash', EmptyPayload, 'Move the project to trash.'),
    ('ProjectRestoreCommand', 'project.restore', EmptyPayload, 'Restore a trashed project.'),
    ('AssetImportCommand', 'asset.import', AssetImport, 'Register an uploaded file as a project asset.'),
    ('ArtifactPublishCommand', 'artifact.publish', ArtifactPublish, 'Register an execution file as a project asset.'),
    ('AssetWriteTextCommand', 'asset.writeText', AssetWriteText, 'Write a text asset or a new version of an existing text asset.'),
    ('AssetMetadataCommand', 'asset.updateMetadata', AssetMetadataUpdate, 'Rename an asset.'),
    ('AssetDeleteCommand', 'asset.delete', AssetDelete, 'Delete assets after an impact preview.'),
    ('CanvasCreateGenerationCommand', 'canvas.createGeneration', CanvasCreateGeneration, 'Create a visible generation node and references atomically, preserving canvas source connections, including pinned ones.'),
    ('GroupSavePlanCommand', 'group.saveRunPlan', GroupPlanDraft, 'Save a draft segment plan.'),
    ('GroupPublishRunCommand', 'group.publishRun', GroupPlanDraft, 'Publish the segment plan as a Markdown canvas node.'),
    ('CanvasShowCommand', 'canvas.show', CanvasShow, 'Create or restore a canvas display item.'),
    ('CanvasMoveCommand', 'canvas.move', CanvasMove, 'Move one or more canvas items.'),
    ('CanvasUpdateCommand', 'canvas.update', CanvasPresentationUpdate, 'Update canvas presentation, grouping or lock state.'),
    ('CanvasLayoutRunsCommand', 'canvas.layoutRuns', EmptyPayload, 'Arrange the current canvas Run groups.'),
    ('CanvasLayoutPipelinesCommand', 'canvas.layoutPipelines', EmptyPayload, 'Arrange the current canvas Pipeline groups and their children without moving locked groups.'),
    ('CanvasHideCommand', 'canvas.hide', CanvasHide, 'Remove a canvas item; preserves project contents. Remove all visible items to clear the canvas.'),
    ('CanvasMaterializeCommand', 'canvas.materialize', CanvasMaterialize, 'Bind an asset to an empty or material canvas item.'),
    ('CanvasApplyEditCommand', 'canvas.applyEdit', CanvasApplyEdit, 'Apply an editor result to a canvas item.'),
    ('VideoTrimCommand', 'video.trim', VideoTrim, 'Trim a source canvas video using its exact asset version, then publish a new video node and its edit snapshot.'),
    ('CanvasPublishMediaCommand', 'canvas.publishMedia', CanvasPublishMedia, 'Publish edited media outputs with their editor snapshot.'),
    ('TimelineCreateCommand', 'timeline.create', TimelineCreate, 'Create an editable timeline and its visible canvas node in one command.'),
    ('TimelinePublishRenderCommand', 'timeline.publishRender', TimelinePublishRender, 'Publish a rendered timeline result.'),
    ('GroupConfigureAssemblyCommand', 'group.configureAssembly', GroupConfigureAssembly, 'Save a canvas assembly plan for adopted segments and their timeline.'),
    ('GroupAssembleCommand', 'group.assemble', GroupAssemble, 'Assemble and publish the completed jobs from a canvas group.'),
    ('PipelineStartCommand', 'pipeline.start', PipelineStart, 'Compile and start a durable concurrent Pipeline execution in the background.'),
    ('PipelinePauseCommand', 'pipeline.pause', PipelineControl, 'Pause an active Pipeline execution after its in-flight steps finish.'),
    ('PipelineResumeCommand', 'pipeline.resume', PipelineControl, 'Resume a paused Pipeline execution.'),
    ('PipelineCancelCommand', 'pipeline.cancel', PipelineControl, 'Cancel pending steps and request cancellation of running steps in a Pipeline execution.'),
    ('PipelineRetryCommand', 'pipeline.retry', PipelineRetry, 'Retry failed or skipped steps of a settled Pipeline execution while reusing succeeded steps.'),
    ('PipelineAdoptCommand', 'pipeline.adopt', PipelineAdopt, 'Adopt a candidate job for an awaiting Pipeline step and continue downstream execution.'),
    ('NodeVersionApplyCommand', 'canvas.applyVersion', NodeVersionApply, 'Apply a historical asset version and its reference policy to a canvas item.'),
    ('NodeVersionExportCommand', 'canvas.exportVersion', NodeVersionExport, 'Export a generated video version to a new generation node with its reference assets and source links.'),
    ('CanvasConfigureCommand', 'canvas.configure', CanvasConfigure, 'Bind a generation configuration to a canvas item.'),
    ('CanvasEditorAttachCommand', 'canvas.attachEditor', CanvasEditorAttach, 'Attach an editor document to a canvas item.'),
    ('CanvasEditorDetachCommand', 'canvas.detachEditor', CanvasEditorAttach, 'Detach an editor document from a canvas item.'),
    ('SpecCreateCommand', 'generationSpec.create', SpecWrite, 'Create a generation configuration without submitting a job.'),
    ('SpecUpdateCommand', 'generationSpec.update', SpecWrite, 'Replace the complete generation configuration; preserve unedited fields and use the current version. Jobs are unchanged.'),
    ('SpecRestoreCommand', 'generationSpec.restore', SpecRestore, 'Restore generation settings from a historical command.'),
    ('SpecPromptCommand', 'generationSpec.setPrompt', SpecPromptWrite, 'Update prompt text and structured references.'),
    ('ReferenceAddCommand', 'reference.add', ReferenceWrite, 'Add a generation reference; expectedVersions must include its target generation_spec.'),
    ('ReferenceUpdateCommand', 'reference.update', ReferenceWrite, 'Update a generation reference.'),
    ('ReferenceRestoreCommand', 'reference.restore', ReferenceWrite, 'Restore a generation reference.'),
    ('ReferenceRemoveCommand', 'reference.remove', ReferenceRemove, 'Deactivate a generation reference.'),
    ('GenerationSubmitCommand', 'generation.submit', GenerationSubmit, 'Submit a generation job with fixed inputs and an adoption policy.'),
    ('JobCancelCommand', 'job.cancel', JobControl, 'Request cancellation of an existing job.'),
    ('JobRecoverCommand', 'job.recover', JobControl, 'Recover an existing job without creating a new attempt.'),
    ('JobCheckpointCommand', 'job.checkpoint', JobCheckpoint, 'Persist a job execution checkpoint.'),
    ('ResultSelectCommand', 'result.select', ResultSelect, 'Adopt an existing generation result, optionally recording a structured adoption reason.'),
    ('ResultRejectCommand', 'result.reject', ResultReject, 'Record an explicit rejection of a generation result; rejecting the current result also clears adoption.'),
    ('EditorCreateCommand', 'editor.create', EditorWrite, 'Create an editable document only. Use timeline create for a visible timeline.'),
    ('EditorSaveCommand', 'editor.save', EditorWrite, 'Save an editable document.'),
    ('HistoryUndoCommand', 'history.undo', HistoryReplay, 'Undo a recorded reversible command.'),
    ('HistoryRedoCommand', 'history.redo', HistoryReplay, 'Reapply an undone command.'),
)
COMMAND_MODELS = {}
for _name, _type, _payload, _description in _COMMANDS:
    _model = create_model(_name, __base__=CommandBase, __doc__=_description, type=(Literal[_type], Field(description='Command discriminator.')),
        payload=(_payload, Field(description=_description)))
    COMMAND_MODELS[_type] = _model
    globals()[_name] = _model

_BATCH_TYPES = {'canvas.createGeneration', 'timeline.create', 'canvas.show', 'canvas.move', 'canvas.update', 'canvas.layoutRuns', 'canvas.layoutPipelines', 'canvas.hide', 'canvas.materialize', 'canvas.applyEdit',
                'canvas.configure', 'canvas.attachEditor', 'canvas.detachEditor', 'generationSpec.create', 'generationSpec.update',
                'reference.add', 'reference.update', 'reference.restore', 'reference.remove', 'editor.create', 'editor.save', 'result.select', 'result.reject', 'generationSpec.setPrompt'}
_OPERATIONS = tuple(create_model(name + 'Operation', __base__=Contract,
                    __doc__=description, type=(Literal[kind], Field(description='Operation discriminator.')),
                    payload=(payload, Field(description=description)))
                    for name, kind, payload, description in _COMMANDS if kind in _BATCH_TYPES)
Operation = Annotated[Union[_OPERATIONS], Field(discriminator='type')]


MAX_BATCH_OPERATIONS = 500


class BatchPayload(Contract):
    operations: tuple[Operation, ...] = Field(min_length=1, max_length=MAX_BATCH_OPERATIONS, description='Ordered operations committed as one atomic transaction.')


BatchCommand = create_model('BatchCommand', __base__=CommandBase,
                            __doc__='Apply multiple operations atomically; all succeed or none are committed.',
                            type=(Literal['creation.batch'], Field(description='Batch command discriminator.')),
                            payload=(BatchPayload, Field(description='Ordered operations committed atomically.')))
COMMAND_MODELS['creation.batch'] = BatchCommand
Command = Annotated[Union[tuple(COMMAND_MODELS.values())], Field(discriminator='type')]
COMMAND_ADAPTER = TypeAdapter(Command)


def parse_command(value) -> Command:
    """The same input validator can be used by HTTP and Agent adapters."""
    return COMMAND_ADAPTER.validate_python(value)


def has_ambiguous_reference_orders(command: Command) -> bool:
    operations = command.payload.operations if command.type == 'creation.batch' else (command,)
    return any(
        operation.type == 'canvas.createGeneration'
        and any(reference.order == 0 for reference in operation.payload.references[1:])
        for operation in operations
    )


def materialize_reference_orders(command: Command) -> Command:
    return parse_command(command.model_dump(mode='json', context={'reference_order': 'position'}))


def command_fingerprint(command: Command, *, order_rule: Literal['legacy', 'position'] | None = None) -> str:
    if order_rule is None:
        order_rule = 'position' if has_ambiguous_reference_orders(command) else 'legacy'
    fingerprint = digest(command, context={'reference_order': order_rule})
    if order_rule == 'position':
        return sha256(f'reference-order-by-position:{fingerprint}'.encode()).hexdigest()
    return fingerprint


from opendirector.domain.timeline_errors import TimelineIssueCode

IssueCode = Literal[TimelineIssueCode, 'invalid_input', 'canvas_position_space_required', 'revision_conflict', 'version_required', 'role_restricted', 'canvas_run_layout_group', 'canvas_run_layout_conflict', 'canvas_run_layout_extent', 'canvas_run_layout_shared_object', 'missing_object', 'reference_invalid', 'result_not_adoptable', 'result_not_rejectable', 'history_model_restore_required', 'image_input_count', 'image_quality_unsupported',
                    'harness_text_selection_changed', 'h3_timeline_guides_source_limit', 'keyframe_unsupported',
                    'keyframe_mode', 'keyframe_kind', 'keyframe_count', 'keyframe_needs_reference', 'keyframe_time', 'keyframe_image',
                    'bigmodel_video_model', 'bigmodel_video_output', 'bigmodel_video_image',
                    'bigmodel_video_frames', 'bigmodel_video_prompt', 'bigmodel_video_cancel',
                    'openrouter_model', 'openrouter_output', 'openrouter_parameters', 'openrouter_image',
                    'openrouter_frames', 'openrouter_media', 'openrouter_prompt', 'openrouter_video_cancel',
                    'runninghub_model', 'runninghub_prompt', 'runninghub_aspect', 'runninghub_output', 'runninghub_frames',
                    'draft_expired', 'draft_final_exists', 'higgsfield_draft_account', 'runninghub_cancel', 'runninghub_draft', 'runninghub_expired', 'runninghub_account',
                    'kling_preview_mode', 'kling_preview_prompt', 'kling_draft_account', 'kling_model', 'kling_mode', 'kling_image', 'kling_frames', 'kling_prompt', 'kling_aspect', 'kling_output', 'kling_cancel',
                    'higgsfield_muse', 'higgsfield_muse_duration', 'higgsfield_muse_media', 'higgsfield_muse_edit', 'higgsfield_muse_extend',
                    'higgsfield_kling_output', 'higgsfield_kling_mode', 'higgsfield_kling_parameters', 'higgsfield_kling_prompt',
                    'higgsfield_model', 'higgsfield_key', 'higgsfield_output', 'higgsfield_parameters', 'higgsfield_mode',
                    'higgsfield_image', 'higgsfield_format', 'higgsfield_media_size', 'higgsfield_duration',
                    'higgsfield_reference_count', 'higgsfield_reference_changed', 'higgsfield_frames', 'higgsfield_references', 'higgsfield_prompt',
                    'sandai_model', 'sandai_key', 'sandai_mode', 'sandai_media',
                    'opendev_magi_model', 'opendev_magi_key', 'opendev_magi_prompt', 'opendev_magi_url',
                    'opendev_magi_reference_count', 'opendev_magi_local_reference', 'opendev_magi_reference_model',
                    'harness_image_selection_changed', 'harness_settings_changed', 'harness_not_ready', 'harness_model_unavailable', 'harness_settings',
                    'harness_catalog_timeout',
                    'capability_unavailable', 'capability_paused', 'capability_connection_changed',
                    'capability_unsupported', 'preview_expired', 'storage_unavailable', 'submission_unknown',
                    'generation_submission_unknown', 'provider_error',
                    'audio_music_unsupported', 'audio_mode_required', 'audio_task_unsupported', 'seed_audio_base_url',
                    'audio_reference_image', 'audio_reference_audio', 'audio_reference_count', 'audio_reference_mix',
                    'audio_reference_video', 'audio_dubbing_video', 'audio_dubbing_source', 'audio_separation_video',
                    'audio_subtitle_scope', 'audio_subtitle_asset', 'audio_subtitle_transport',
                    'audio_subtitle_encoding', 'audio_subtitle_format', 'audio_subtitle_order', 'audio_subtitle_range',
                    'audio_subtitle_source', 'audio_video_source',
                    'audio_voice_scope', 'audio_output_video_scope',
                    'seed_audio_storage', 'seed_audio_storage_rejected', 'seed_audio_storage_timeout',
                    'seed_audio_storage_unreachable',
                    'moss_speech_text', 'moss_speech_voice', 'moss_speech_reference', 'moss_prompt_limit',
                    'moss_image_size', 'moss_image_reference', 'moss_layout_reference',
                    'bigmodel_image_size', 'bigmodel_image_reference', 'bigmodel_image_prompt',
                    'minimax_image_reference', 'minimax_image_count', 'minimax_image_bytes',
                    'minimax_speech_text', 'minimax_speech_voice', 'minimax_speech_reference', 'minimax_speech_model',
                    'zhipu_speech_text', 'zhipu_speech_voice', 'zhipu_speech_reference',
                    'bailian_connection', 'bailian_model', 'bailian_image_prompt', 'bailian_image_reference',
                    'bailian_speech_text', 'bailian_speech_voice', 'bailian_speech_reference',
                    'voice_library_unsupported', 'voice_connection_changed', 'voice_reference_required',
                    'voice_transcript_required', 'voice_transcript_too_long', 'voice_description_too_long',
                    'voice_not_found', 'voice_delete_unsupported',
                    'voice_consent_required', 'voice_name_invalid', 'voice_audio_invalid', 'voice_format',
                    'voice_size', 'voice_duration', 'voice_provider_protocol', 'voice_provider_error', 'voice_provider_timeout', 'voice_model_unsupported',
                    'voice_name_taken', 'voice_provider_quota', 'model_storage_invalid', 'model_storage_incomplete']


class ContractIssue(Contract):
    code: IssueCode = Field(description='Stable error or issue code.')
    message: str = Field(min_length=1, max_length=500, description='Human-readable issue description.')
    objectId: UUID | None = Field(default=None, description='Target business object ID.')
    field: str | None = Field(default=None, max_length=200, description='Path of the field responsible for this issue.')
    relatedObjectId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Other business object involved in the issue.')


class CanvasPlacementReceipt(Contract):
    itemId: UUID = Field(description='Placed canvas item ID.')
    parentId: UUID | None = Field(description='Persisted parent group ID, or null at the canvas root.')
    position: Point = Field(description='Persisted parent-relative position.')
    canvasPosition: Point = Field(description='Final absolute canvas position.')


class CommandReceipt(Contract):
    commandId: UUID = Field(description='Stable command ID for idempotent replay.')
    projectId: UUID = Field(description='Owning project ID.')
    inputFingerprint: Digest = Field(description='Fingerprint of the fixed execution input.')
    status: Literal['applied', 'accepted', 'noop', 'rejected'] = Field(description='Current operation lifecycle state.')
    changed: tuple[ObjectVersion, ...] = Field(default=(), description='Business objects changed by the operation.')
    jobIds: tuple[UUID, ...] = Field(default=(), description='Generation jobs associated with this operation.')
    issues: tuple[ContractIssue, ...] = Field(default=(), description='Validation or execution issues.')
    eventCursor: int | None = Field(default=None, strict=True, ge=0, description='Latest committed project event cursor.')
    canvasPlacements: tuple[CanvasPlacementReceipt, ...] = Field(default=(), exclude_if=lambda value: not value,
        description='Final persisted geometry for explicit canvas placement operations.')
    pipelineExecutionId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Durable execution created or updated by a Pipeline command.')

    @model_validator(mode='after')
    def outcome(self):
        unique(self.jobIds, 'receipt job IDs')
        if self.status == 'rejected' and (self.changed or self.jobIds or not self.issues):
            raise ValueError('Rejected commands need issues and cannot claim changes')
        if self.status == 'accepted' and not self.jobIds:
            raise ValueError('Accepted background work needs a task receipt')
        if self.status == 'noop' and (self.changed or self.jobIds):
            raise ValueError('A noop cannot create objects or tasks')
        return self


class QueryBase(Contract):
    queryId: UUID = Field(description='Caller-supplied query ID.')
    projectId: UUID = Field(description='Owning project ID.')


class ProjectQuery(QueryBase):
    type: Literal['project.get'] = Field(description='Read the current project.')
    view: Literal['full', 'summary'] = Field(default='full', description='Full snapshot or compact object summary.')
    itemIds: tuple[UUID, ...] = Field(default=(), max_length=100, description='Canvas item IDs to scope the returned objects.')

    @model_validator(mode='after')
    def distinct_items(self):
        unique(self.itemIds, 'queried canvas item IDs')
        return self


class ObjectQuery(QueryBase):
    type: Literal['object.get', 'job.get'] = Field(description='Read an object or generation job.')
    objectId: UUID = Field(description='Target business object ID.')
    revision: Revision | None = Field(default=None, description='Historical object revision, or current when omitted.')


class VersionsQuery(QueryBase):
    type: Literal['generationSpec.versions', 'canvas.versions'] = Field(description='Read object versions.')
    objectId: UUID = Field(description='Target configuration or canvas item ID.')


class AssetSearchQuery(QueryBase):
    type: Literal['asset.search'] = Field(description='Search project assets.')
    text: str = Field(default='', max_length=1000, description='Asset search text.')
    offset: int = Field(default=0, strict=True, ge=0, description='Number of matching records to skip.')
    limit: int = Field(default=50, strict=True, ge=1, le=200, description='Maximum number of records to return.')


class AssetUsageQuery(QueryBase):
    type: Literal['asset.usage'] = Field(description='Read asset dependencies.')
    objectId: UUID | None = Field(default=None, description='Asset ID, or all assets when omitted.')
    offset: int = Field(default=0, strict=True, ge=0, description='Number of matching records to skip.')
    limit: int = Field(default=50, strict=True, ge=1, le=200, description='Maximum number of records to return.')


class CanvasStatusQuery(QueryBase):
    type: Literal['canvas.status'] = Field(description='Read node status, current asset and reusable referenceSources.')
    objectId: UUID = Field(description='Canvas item ID.')
    waitSeconds: float = Field(default=0, ge=0, le=30, description='Wait for generation changes; zero returns immediately.')


class JobStatusQuery(QueryBase):
    type: Literal['job.status'] = Field(description='Read several generation jobs, optionally waiting for terminal states. Each delivery lists the adopted output and every further artifact the job produced (audio tracks, subtitles).')
    objectIds: tuple[UUID, ...] = Field(default=(), max_length=50, description='Generation job IDs; every unfinished project job when empty.')
    waitSeconds: float = Field(default=0, ge=0, le=300, description='Wait for terminal states; zero returns immediately.')
    until: Literal['all', 'any'] = Field(default='all', description='Return after every selected job or any job reaches a terminal state.')


class AssetPreviewQuery(QueryBase):
    type: Literal['asset.preview'] = Field(description='Preview an asset; does not establish model observation.')
    objectId: UUID = Field(description='Asset ID.')


class ReceiptQuery(QueryBase):
    type: Literal['receipt.get'] = Field(description='Read the persisted receipt for a command ID or operation ID.')
    objectId: UUID = Field(description='Command ID or operation ID to inspect.')


class PipelinePlanQuery(QueryBase):
    type: Literal['pipeline.plan'] = Field(description='Compile a Pipeline DAG read-only and preview cache hits, dependencies, and issues.')
    scope: PipelineScope = Field(description='Target canvas scope to compile.')
    cachePolicy: PipelineCachePolicy = Field(default='reuse', description='Cache reuse strategy to preview.')
    forceFromItemId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Optional step ID from which to force re-execution when cachePolicy is force_from_node.')


class PipelineExecutionQuery(QueryBase):
    type: Literal['pipeline.execution.get'] = Field(description='Read a durable Pipeline execution.')
    objectId: UUID = Field(description='Pipeline execution ID returned by pipeline.start.')


class PipelineExecutionsQuery(QueryBase):
    type: Literal['pipeline.executions.list'] = Field(description='List Pipeline execution history for the project or one group.')
    groupId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Optional canvas group ID filter.')


class GenerationPrecheckQuery(QueryBase):
    type: Literal['generation.precheck'] = Field(description='Validate and estimate generation configurations without creating jobs.')
    specIds: tuple[UUID, ...] = Field(min_length=1, max_length=50, description='Target generation configuration IDs.')

    @model_validator(mode='after')
    def distinct_specs(self):
        unique(self.specIds, 'precheck configuration IDs')
        return self


class ResultFeedbackQuery(QueryBase):
    type: Literal['result.feedback'] = Field(description='Read effective result adoption and rejection feedback aggregated by reason with per-result details; current adoption overrides stale stored rejection feedback.')
    specId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Optional generation configuration ID filter.')


class ResultFeedbackCount(Contract):
    decision: Literal['adopted', 'rejected'] = Field(description='Recorded result decision.')
    reasonCode: ResultFeedbackCode | None = Field(default=None,
        description='Stable reason code; null counts results without a recorded reason, including current adoption without an explicit reason.')
    count: int = Field(strict=True, ge=1, description='Number of results with this decision and reason code.')


class ResultFeedbackEntry(Contract):
    specId: UUID = Field(description='Generation configuration ID.')
    jobId: UUID = Field(description='Generation job ID.')
    resultId: UUID = Field(description='Generation result ID.')
    assetId: UUID = Field(description='Result asset ID.')
    role: Literal['primary', 'dubbed_video', 'audio_track', 'subtitle', 'last_frame'] = Field(description='Result role in its generation job.')
    decision: Literal['adopted', 'rejected'] = Field(description='Effective decision for this result; current adoption overrides stale stored rejection feedback.')
    reason: ResultFeedbackReason | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Optional structured reason recorded for the decision.')


class ResultFeedbackResult(Contract):
    specId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Applied generation configuration filter, omitted when all specs are included.')
    counts: tuple[ResultFeedbackCount, ...] = Field(default=(), description='Adoption and rejection counts aggregated by decision and reason code.')
    results: tuple[ResultFeedbackEntry, ...] = Field(default=(), description='Per-result feedback details including job, result and asset identities.')


Query = Annotated[ProjectQuery | ObjectQuery | VersionsQuery | AssetSearchQuery | AssetUsageQuery |
                  CanvasStatusQuery | JobStatusQuery | AssetPreviewQuery | ReceiptQuery | PipelinePlanQuery |
                  PipelineExecutionQuery | PipelineExecutionsQuery | GenerationPrecheckQuery | ResultFeedbackQuery, Field(discriminator='type')]


class ChangedObject(Contract):
    version: ObjectVersion = Field(description='Version of the referenced record.')
    change: Literal['created', 'updated', 'hidden', 'deleted'] = Field(description='Kind of business object change.')


class ProjectEvent(Contract):
    schemaVersion: Literal[1] = Field(default=1, description='Record schema version.')
    projectId: UUID = Field(description='Owning project ID.')
    cursor: int = Field(strict=True, ge=1, description='Monotonically increasing project event cursor.')
    commandId: UUID | None = Field(default=None, description='Stable command ID for idempotent replay.')
    source: Literal['ui', 'agent', 'background', 'external'] = Field(description='Input source or recorded provenance.')
    changed: tuple[ChangedObject, ...] = Field(default=(), description='Business objects changed by the operation.')
    jobIds: tuple[UUID, ...] = Field(default=(), description='Generation jobs associated with this operation.')
