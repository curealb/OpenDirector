"""Character replacement intent and execution evidence, independent of the canvas."""
from typing import Literal
from uuid import UUID
from pydantic import Field, model_validator
from opendirector.domain.agent_runtime import AssistantModel, IMAGE_PROMPT_HARNESSES
from opendirector.domain.rule_facts import PROMPT_MAX_LENGTH
from .base import Contract, NonNegative, Positive, unique
from .assets import AssetRef
from .generation import ArkAssetId

ReplacementScope = Literal['whole', 'head', 'face']


class CharacterAnchor(Contract):
    id: UUID = Field(description='id')
    time: NonNegative = Field(description='time')
    decodedTime: NonNegative = Field(description='decodedTime')
    frame: AssetRef = Field(description='frame')
    x: float = Field(ge=0, lt=1, description='x')
    y: float = Field(ge=0, lt=1, description='y')
    width: float = Field(gt=0, le=1, description='width')
    height: float = Field(gt=0, le=1, description='height')

    @model_validator(mode='after')
    def bounds(self):
        if self.x + self.width > 1.000001 or self.y + self.height > 1.000001 or self.frame.kind != 'image':
            raise ValueError('Invalid character anchor')
        return self


class WorkshopCharacter(Contract):
    id: UUID = Field(description='id')
    name: str = Field(min_length=1, max_length=255, description='name')
    images: tuple[AssetRef, ...] = Field(min_length=1, max_length=9, description='images')
    mainImageId: UUID = Field(description='mainImageId')

    @model_validator(mode='after')
    def images_valid(self):
        unique([a.assetId for a in self.images], 'character images')
        if any(a.kind != 'image' for a in self.images) or self.mainImageId not in {a.assetId for a in self.images}:
            raise ValueError('Character references must include its primary image')
        return self


class CharacterBinding(Contract):
    id: UUID = Field(description='id')
    label: str = Field(min_length=1, max_length=8, description='label')
    name: str = Field(default='', max_length=64, exclude_if=lambda value: value == '', description='Optional display name of the source person.')
    characterId: UUID = Field(description='characterId')
    anchors: tuple[CharacterAnchor, ...] = Field(min_length=1, max_length=20, description='anchors')


def binding_identity(bindings):
    return [(b.id, b.label, b.characterId, b.anchors) for b in bindings]


def character_reference_identity(characters, bindings):
    selected = {binding.characterId for binding in bindings}
    return tuple((str(character.id), character.images, character.mainImageId)
                 for character in sorted(characters, key=lambda item: str(item.id))
                 if character.id in selected)


class WorkshopResultClip(Contract):
    start: NonNegative = Field(description='Original source start time.')
    end: Positive = Field(description='Original source exclusive end time.')
    runId: UUID | None = Field(default=None, description='Accepted video run, or null for source footage.')


class WorkshopArkReferences(Contract):
    video: ArkAssetId | None = Field(default=None, description='Authorized Ark asset ID of the prepared source segment including its audio.')
    images: dict[UUID, ArkAssetId] = Field(default_factory=dict, max_length=24,
        description='Authorized Ark image asset IDs indexed by local character image asset ID.')


class WorkshopSegment(Contract):
    id: UUID = Field(description='id')
    start: NonNegative = Field(description='start')
    end: Positive = Field(description='end')
    internalCuts: tuple[float, ...] = Field(default=(), description='internalCuts')
    continuesShot: bool | None = Field(default=None, exclude_if=lambda value: value is None,
        description='This boundary was inserted to fit a continuous shot within the video model duration.')
    intent: Literal['replace', 'keep'] = Field(default='replace', description='intent')
    bindings: tuple[CharacterBinding, ...] = Field(default=(), description='bindings')
    rules: str = Field(default='', max_length=4000, exclude_if=lambda value: value == '', description='Additional replacement instructions for this segment.')
    arkReferences: WorkshopArkReferences | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Ark references supplied for this exact source interval.')
    adoptedRunId: UUID | None = Field(default=None, description='adoptedRunId')
    selectedRunId: UUID | None = Field(default=None, exclude_if=lambda value: value is None, description='Video candidate currently placed in the result track without adoption.')
    promptOverride: str = Field(default='', max_length=PROMPT_MAX_LENGTH, exclude_if=lambda value: value == '', description='Manual video prompt used directly for the next generation, or repeatedly while locked.')
    promptLocked: bool = Field(default=False, exclude_if=lambda value: not value, description='Reuse the current video prompt without running analysis or prompt writing.')
    resultClips: tuple[WorkshopResultClip, ...] | None = Field(default=None, exclude_if=lambda value: value is None, description='Retained result slices after editing; an empty list explicitly clears the result.')

    @model_validator(mode='after')
    def range_valid(self):
        if self.end <= self.start:
            raise ValueError('Processing segments must have positive duration')
        unique([b.id for b in self.bindings], 'source object IDs')
        unique([a.id for b in self.bindings for a in b.anchors], 'anchor IDs')
        if any(not self.start <= a.time < self.end or not self.start <= a.decodedTime < self.end
               for b in self.bindings for a in b.anchors):
            raise ValueError('Anchor is outside the source interval')
        if any(not self.start < cut < self.end for cut in self.internalCuts):
            raise ValueError('Internal cut is outside the source interval')
        return self


class WorkshopRun(Contract):
    id: UUID = Field(description='id')
    segmentId: UUID = Field(description='segmentId')
    kind: Literal['video', 'frame', 'prompt'] = Field(description='kind')
    status: Literal['queued', 'analyzing', 'needs_anchor', 'binding_warning', 'generating', 'restoring', 'succeeded', 'failed', 'interrupted', 'cancelled'] = Field(default='queued', description='status')
    continueBindingConflict: bool = Field(default=False, exclude_if=lambda value: not value, description='The user chose to continue this run with its original bindings after an analysis warning.')
    source: AssetRef = Field(description='source')
    segment: WorkshopSegment = Field(description='segment')
    characters: tuple[WorkshopCharacter, ...] = Field(description='characters')
    modelConfigId: UUID = Field(description='modelConfigId')
    analysisModelId: UUID | None = Field(default=None, exclude_if=lambda value: value is None, description='Configured analyzer accepted for this run.')
    analysisHarness: AssistantModel | None = Field(default=None, exclude_if=lambda value: value is None, description='Accepted external harness and model selection for this run.')
    resolution: str = Field(default='auto', description='resolution')
    generationSeconds: Positive = Field(description='generationSeconds')
    previewTime: NonNegative | None = Field(default=None, description='previewTime')
    previewAnchorId: UUID | None = Field(default=None, exclude_if=lambda value: value is None, description='Anchor used to select the decoded keyframe for this image.')
    jobId: UUID | None = Field(default=None, description='jobId')
    specId: UUID | None = Field(default=None, description='specId')
    prepared: AssetRef | None = Field(default=None, description='prepared')
    raw: AssetRef | None = Field(default=None, description='raw')
    result: AssetRef | None = Field(default=None, description='result')
    rules: str = Field(default='', max_length=4000, description='Frozen replacement rules.')
    replacementScope: ReplacementScope = Field(default='whole', exclude_if=lambda value: value == 'whole', description='Frozen appearance region to replace.')
    modelFingerprint: str = Field(default='', description='Accepted public generation configuration digest.')
    analysisFingerprint: str = Field(default='', description='Accepted public analysis configuration digest.')
    requestFingerprint: str = Field(default='', description='Accepted operation input digest.')
    analysisVersion: str = Field(default='', exclude_if=lambda value: value == '', description='Analysis and prompt compiler version used for cache validation.')
    analysisCacheRunId: UUID | None = Field(default=None, exclude_if=lambda value: value is None, description='Previous execution supplying identical, validated multimodal analysis.')
    frameReferenceRunId: UUID | None = Field(default=None, exclude_if=lambda value: value is None, description='Frozen successful replacement-frame attempt supplied as an appearance reference, never a first-frame constraint.')
    frameReferenceRunIds: tuple[UUID, ...] = Field(default=(), exclude_if=lambda value: not value, description='Ordered keyframe images used as video references.')
    keyframeReuseRunIds: tuple[UUID, ...] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Explicitly selected previous keyframe runs. An empty selection regenerates all keyframes.')
    continuityRunId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Frozen preceding segment run supplying the opening continuity image.')
    continuityFrame: AssetRef | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Pinned last frame of the preceding generated segment, uploaded as an ordinary reference image.')
    useKeyframePreviews: bool = Field(default=False, exclude_if=lambda value: not value, description='Prepare and use replacement images for bound keyframes.')
    keyframeImageModelId: UUID | None = Field(default=None, exclude_if=lambda value: value is None, description='Image model accepted for automatic keyframe preparation.')
    keyframeImageFingerprint: str = Field(default='', exclude_if=lambda value: not value, description='Frozen image model configuration fingerprint.')
    keyframeAnalyzer: AssistantModel | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Analyzer for fresh keyframe images when the video prompt is locked.')
    keyframeParentId: UUID | None = Field(default=None, exclude_if=lambda value: value is None, description='Video run preparing this keyframe image.')
    keyframeOnly: bool = Field(default=False, exclude_if=lambda value: not value, description='Keyframe image available in the thumbnail strip rather than the candidate menu.')
    skipFailedKeyframes: bool = Field(default=False, exclude_if=lambda value: not value, description='Continue using the available keyframe images after an image failure.')
    candidateNumber: int | None = Field(default=None, ge=1, exclude_if=lambda value: value is None, description='Stable candidate number within the source segment.')
    combinedPreview: bool = Field(default=False, exclude_if=lambda value: not value, description='Video generated directly from the selected image candidate.')
    candidateHidden: bool = Field(default=False, exclude_if=lambda value: not value, description='Removed from the candidate list while still needed by another execution or result placement.')
    analysisFrames: tuple[AssetRef, ...] = Field(default=(), description='Timestamped sampled source frames retained for analysis evidence.')
    analysis: str = Field(default='', description='analysis')
    prompt: str = Field(default='', description='prompt')
    promptLanguage: Literal['en', 'zh'] = Field(default='en', exclude_if=lambda value: value == 'en', description='Frozen language for generated descriptions and prompt instructions.')
    error: str | None = Field(default=None, description='error')

    @model_validator(mode='after')
    def analysis_selection(self):
        manual = self.segment.promptOverride.strip() and self.analysisModelId is None and self.analysisHarness is None
        if self.kind == 'video' and (self.segment.promptLocked or manual):
            if not self.prompt.strip() or self.analysisModelId is not None or self.analysisHarness is not None:
                raise ValueError('A direct video run requires a prompt and skips the analyzer')
            return self
        if (self.analysisModelId is None) == (self.analysisHarness is None):
            raise ValueError('A workshop run requires exactly one analyzer')
        if self.analysisHarness and self.analysisHarness.runtime not in IMAGE_PROMPT_HARNESSES:
            raise ValueError('Unsupported workshop harness')
        return self


def matches_video_candidate(run: WorkshopRun, segment: WorkshopSegment, source: AssetRef | None,
                            characters=None, *, bindings: bool = False) -> bool:
    if not (run.segmentId == segment.id and run.kind == 'video' and run.status == 'succeeded'
            and run.result is not None and run.result.kind == 'video' and run.source == source
            and run.segment.start == segment.start and run.segment.end == segment.end):
        return False
    if bindings and binding_identity(run.segment.bindings) != binding_identity(segment.bindings):
        return False
    if characters is None:
        return True
    return (character_reference_identity(run.characters, segment.bindings)
            == character_reference_identity(characters, segment.bindings))


def keyframe_bindings(segment, time):
    bindings = []
    for binding in segment.bindings:
        anchors = tuple(anchor for anchor in binding.anchors if abs(anchor.decodedTime - time) < 1e-7)
        if anchors:
            bindings.append(binding.model_copy(update={'anchors': anchors}))
    return tuple(bindings)


def preview_bindings_match(preview, segment):
    if preview.previewTime is None:
        return False
    bindings = keyframe_bindings(segment, preview.previewTime) if preview.previewAnchorId else segment.bindings
    return binding_identity(preview.segment.bindings) == binding_identity(bindings)


class CharacterWorkshopData(Contract):
    operations: dict[str, str] = Field(default_factory=dict, description='Idempotent workshop operation identities and request hashes.')
    source: AssetRef | None = Field(default=None, description='source')
    duration: NonNegative = Field(default=0, description='duration')
    fps: Positive = Field(default=25, description='fps')
    width: int = Field(default=1280, ge=1, description='width')
    height: int = Field(default=720, ge=1, description='height')
    characters: tuple[WorkshopCharacter, ...] = Field(default=(), description='characters')
    segments: tuple[WorkshopSegment, ...] = Field(default=(), description='segments')
    runs: tuple[WorkshopRun, ...] = Field(default=(), description='runs')
    publishedPreviews: tuple[AssetRef, ...] = Field(default=(), exclude_if=lambda value: not value, description='Keyframe preview images published as canvas inputs.')
    analysisModelId: UUID | None = Field(default=None, description='analysisModelId')
    followHarnessModel: bool = Field(default=False, exclude_if=lambda value: not value, description='Follow the assistant model selection at the next run admission.')
    videoModelId: UUID | None = Field(default=None, description='videoModelId')
    imageModelId: UUID | None = Field(default=None, description='imageModelId')
    resolution: str = Field(default='auto', description='resolution')
    rules: str = Field(default='', max_length=4000, description='Legacy workshop-wide instructions retained for historical documents.')
    replacementScope: ReplacementScope = Field(default='whole', exclude_if=lambda value: value == 'whole', description='Appearance region to replace in subsequent preview, prompt and video runs.')
    promptLanguage: Literal['en', 'zh'] = Field(default='en', exclude_if=lambda value: value == 'en', description='Language used when generating the next prompt.')
    promptLanguageOverride: Literal['en', 'zh'] | None = Field(default=None, exclude_if=lambda value: value is None, description='Explicit language selection; otherwise the requesting canvas language is used.')
    @model_validator(mode='after')
    def relations(self):
        unique([c.id for c in self.characters], 'target character IDs')
        unique([s.id for s in self.segments], 'segment IDs')
        unique([r.id for r in self.runs], 'execution IDs')
        unique([a.assetId for a in self.publishedPreviews], 'published keyframe image IDs')
        if any(a.kind != 'image' for a in self.publishedPreviews):
            raise ValueError('Published keyframe previews must be images')
        characters = {c.id for c in self.characters}
        runs = {r.id: r for r in self.runs}
        for run in self.runs:
            if run.continuityRunId is not None:
                previous = runs.get(run.continuityRunId)
                if (not previous or previous.kind != 'video' or run.kind != 'video'
                        or previous.source != run.source or run.segment.continuesShot is False
                        or abs(previous.segment.end - run.segment.start) > 1e-7):
                    raise ValueError('Opening continuity requires a preceding video run on the same source')
            if run.continuityFrame:
                previous = runs.get(run.continuityRunId)
                if (run.continuityFrame.kind != 'image' or not previous
                        or previous.status != 'succeeded' or not previous.result):
                    raise ValueError('Opening continuity requires a pinned image from a completed preceding run')
            references = run.frameReferenceRunIds or ((run.frameReferenceRunId,) if run.frameReferenceRunId else ())
            unique(references, 'video keyframe references')
            unique(run.keyframeReuseRunIds or (), 'selected keyframe references')
            for reference in dict.fromkeys((*references, *(run.keyframeReuseRunIds or ()))):
                preview = runs.get(reference)
                if (run.kind not in {'video', 'prompt'} or not preview or preview.kind != 'frame' or preview.status != 'succeeded'
                        or not preview.result or preview.result.kind != 'image' or preview.source != run.source
                        or preview.segmentId != run.segmentId or preview.segment.start != run.segment.start
                        or preview.segment.end != run.segment.end
                        or not preview_bindings_match(preview, run.segment)
                        or preview.replacementScope != run.replacementScope):
                    raise ValueError('Frame reference requires a successful preview of the same source segment, bindings and replacement scope')
        if self.source and self.source.kind != 'video':
            raise ValueError('Workshop source must be a video')
        previous = 0
        for segment in self.segments:
            if abs(segment.start - previous) > 1e-7 or segment.end > self.duration + 1e-7:
                raise ValueError('Segments must cover the complete source without gaps')
            if not segment.start and segment.continuesShot:
                raise ValueError('The first segment cannot continue an earlier shot')
            previous = segment.end
            if any(b.characterId not in characters for b in segment.bindings):
                raise ValueError('Unknown target character')
            if segment.adoptedRunId:
                run = runs.get(segment.adoptedRunId)
                if not run or run.segmentId != segment.id or run.kind != 'video' or run.status != 'succeeded' or not run.result:
                    raise ValueError('Adoption requires a completed video candidate')
            if segment.selectedRunId:
                run = runs.get(segment.selectedRunId)
                if (segment.intent != 'replace' or segment.adoptedRunId or segment.resultClips is not None
                        or not run or not matches_video_candidate(run, segment, self.source)):
                    raise ValueError('Result selection requires a completed video candidate of this segment')
            if segment.resultClips is not None:
                if segment.adoptedRunId or segment.intent == 'keep':
                    raise ValueError('Retained clips cannot overlap another result mode')
                previous_clip = segment.start
                for clip in segment.resultClips:
                    if clip.start < previous_clip-1e-7 or clip.end <= clip.start or clip.end > segment.end+1e-7:
                        raise ValueError('Invalid retained result interval')
                    previous_clip = clip.end
                    if clip.runId:
                        run = runs.get(clip.runId)
                        if not run or run.kind != 'video' or run.status != 'succeeded' or not run.result or run.source != self.source or clip.start < run.segment.start-1e-7 or clip.end > run.segment.end+1e-7:
                            raise ValueError('Retained clip requires a matching accepted result')
        if self.segments and abs(previous - self.duration) > 1e-7:
            raise ValueError('Segments must include the end of the source')
        return self


class CharacterBox(Contract):
    x: float = Field(ge=0, lt=1, description='Normalized horizontal coordinate inside the video image.')
    y: float = Field(ge=0, lt=1, description='Normalized vertical coordinate inside the video image.')
    width: float = Field(gt=0, le=1, description='Normalized rectangle width.')
    height: float = Field(gt=0, le=1, description='Normalized rectangle height.')

    @model_validator(mode='after')
    def bounds(self):
        if self.x + self.width > 1.000001 or self.y + self.height > 1.000001:
            raise ValueError('Selection exceeds the video image')
        return self


class WorkshopSettingsPatch(Contract):
    analysisModelId: UUID | None = Field(default=None, description='Multimodal analysis model.')
    followHarnessModel: bool = Field(default=False, description='Use the assistant model for future analysis and prompt writing.')
    videoModelId: UUID | None = Field(default=None, description='Joint reference video model.')
    imageModelId: UUID | None = Field(default=None, description='Keyframe image model.')
    resolution: str = Field(default='auto', description='Output resolution.')


class WorkshopRequest(Contract):
    operationId: UUID = Field(description='Stable operation ID; replay with identical input only.')
    assistantModel: AssistantModel | None = Field(default=None, exclude_if=lambda value: value is None, description='Current assistant selection when starting a run in follow mode.')
    revision: int = Field(ge=1, description='Last observed workshop document revision.')
    action: Literal['save', 'settings', 'detect', 'anchor', 'anchorBox', 'nameAnchor', 'deleteAnchor', 'split', 'merge', 'keep', 'deleteResult', 'deleteRun', 'exportTimeline', 'prompt', 'generate', 'generateBatch', 'frame', 'publishPreview', 'resume', 'cancel', 'selectCandidate', 'adopt', 'download'] = Field(description='Shared editing and execution operation. split/merge change both tracks; keep requires confirmation when replacing a result. exportTimeline publishes the editable result timeline as a new canvas node; download builds an editable result timeline document without a canvas node for browser rendering.')
    runIds: tuple[UUID, ...] = Field(default=(), description='Accepted execution IDs to cancel, or failed video run IDs whose unconfirmed submissions were acknowledged before generating again.')
    data: CharacterWorkshopData | None = Field(default=None, description='Editable workshop intent for save; execution evidence must remain unchanged.')
    segment: WorkshopSegment | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Save a single existing segment without resending the rest of the workshop.')
    settings: WorkshopSettingsPatch | None = Field(default=None, description='Changed workshop model settings only; explicit null clears a model.')
    segmentId: UUID | None = Field(default=None, description='Selected source segment ID.')
    characterId: UUID | None = Field(default=None, description='Selected reusable character ID.')
    bindingId: UUID | None = Field(default=None, description='Existing source person to receive a new or renamed anchor.')
    anchorId: UUID | None = Field(default=None, description='Existing anchor to resize, name or delete.')
    sourceName: str | None = Field(default=None, max_length=64, description='Source person name for a new or renamed anchor.')
    sourceLabel: str | None = Field(default=None, pattern='^[A-Z]$', description='Preferred default label for a new source person.')
    runId: UUID | None = Field(default=None, description='Candidate to resume, place, adopt, or use as the explicit preview when generating a video.')
    time: NonNegative | None = Field(default=None, description='Original source time in seconds.')
    box: CharacterBox | None = Field(default=None, description='Normalized selection excluding player letterboxing.')
    threshold: float = Field(default=3, ge=1, le=10, description='Adaptive scene detection threshold.')
    segmentIds: tuple[UUID, ...] = Field(default=(), description='Selected segment IDs for merge, keep, deleteResult or generateBatch.')
    replaceConfirmed: bool = Field(default=False, description='Explicit confirmation to replace existing result content.')
    discardRunIds: tuple[UUID, ...] = Field(default=(), exclude_if=lambda value: not value, description='Exact candidate IDs approved for deletion during generation or adoption.')
    language: Literal['en', 'zh'] | None = Field(default=None, description='Current canvas language for new analysis and prompt generation.')
    useKeyframePreviews: bool | None = Field(default=None, description='Generate missing bound keyframe images and use them as video references.')
    keyframeReuseRunIds: tuple[UUID, ...] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Previous keyframe runs to reuse for this generation. An empty selection regenerates all keyframes.')
    skipFailedKeyframes: bool = Field(default=False, description='Resume a video after a keyframe failure using its available images.')

    @model_validator(mode='after')
    def required_fields(self):
        if self.action == 'save' and (self.data is None) == (self.segment is None):
            raise ValueError('Workshop save requires either the data or one existing segment')
        if self.segment is not None and self.action != 'save':
            raise ValueError('An edited segment is only used when saving the workshop')
        if self.keyframeReuseRunIds is not None:
            if self.action not in {'generate', 'generateBatch'} or not self.useKeyframePreviews:
                raise ValueError('Keyframe selection requires video generation with keyframe previews')
            unique(self.keyframeReuseRunIds, 'selected keyframe references')
        if self.action == 'cancel' and not self.runId and not self.runIds:
            raise ValueError('Cancellation requires accepted run IDs')
        if self.runIds and self.action not in {'cancel', 'generate', 'generateBatch'}:
            raise ValueError('Execution IDs are only used when cancelling or acknowledging an unconfirmed video submission')
        if self.action == 'generateBatch' and (not self.segmentIds or len(set(self.segmentIds)) != len(self.segmentIds)):
            raise ValueError('Batch generation requires distinct segment IDs')
        if self.action == 'settings' and (not self.settings or not self.settings.model_fields_set):
            raise ValueError('Workshop settings require at least one changed field')
        fields = {'anchor': ('segmentId', 'characterId', 'time', 'box'),
                  'anchorBox': ('segmentId', 'anchorId', 'box'), 'nameAnchor': ('segmentId', 'anchorId', 'sourceName'),
                  'deleteAnchor': ('segmentId', 'anchorId'),
                  'split': ('segmentId', 'time'),
                  'prompt': ('segmentId',), 'generate': ('segmentId',), 'frame': ('segmentId',),
                  'publishPreview': ('runId',),
                  'resume': ('runId',), 'deleteRun': ('runId',), 'selectCandidate': ('segmentId', 'runId'),
                  'adopt': ('segmentId', 'runId')}.get(self.action, ())
        if any(getattr(self, name) is None for name in fields):
            raise ValueError('Missing required workshop operation fields: ' + ', '.join(fields))
        return self
