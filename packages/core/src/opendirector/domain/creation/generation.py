"""Generation intent, references and fixed execution facts, independent of nodes."""
import math
import re
from typing import Annotated, Literal
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue, field_validator, model_validator

from opendirector.domain.providers.minimax_models import MINIMAX_MODELS
from opendirector.domain.providers import higgsfield, kling_models, opendev_magi, runninghub_models
from opendirector.domain.media.image_presets import PRESETS
from opendirector.domain.generation import GenerationFailure, ResultCheck
from opendirector.domain.projects import ProjectError
from opendirector.domain.rule_facts import (
    CONTROL_VIDEO_SECONDS, FASTH3_MEDIA_REFERENCE_LIMIT, FRAME_IMAGE_LIMIT, KEYFRAME_FPS, keyframe_frame, LYRICS_MAX_LENGTH,
    MUSIC_SECONDS_INITIAL, MUSIC_SECONDS_MAX, MUSIC_SECONDS_MIN, PROMPT_MAX_LENGTH, VIDEO_PROMPT_MAX_LENGTH,
    REFERENCE_MEDIA_SECONDS, STORED_VOICE_PATTERN, TEXT_DEFAULT_MAX_TOKENS, TEXT_MAX_TOKENS, TEXT_REFERENCE_BYTES,
    duration_matches, effective_video_mode, generate_audio_options, prompt_optional_with_media,
)
from opendirector.domain.providers.video_capabilities import mixed_h3_guide_error, supports_h3_segments, unsupported_h3_segment
from .assets import AssetRef, MediaMetadata
from .base import CanvasItemVersion, Contract, Digest, GenerationKind, NonNegative, ObjectVersion, PositiveInt, ProjectEntity, Revision, digest, unique
from .harness_sources import HARNESS_PROTOCOL
from .models import ImageQuality, ModelConfigPublic, ModelSnapshot, VideoMode


class TextParameters(Contract):
    thinking: Literal['auto', 'low', 'medium', 'high'] = Field(default='auto', description='Requested reasoning effort.')
    maxTokens: Annotated[int, Field(strict=True, ge=1, le=TEXT_MAX_TOKENS)] = Field(default=TEXT_DEFAULT_MAX_TOKENS, description='Maximum generated text tokens for API models. External Harnesses use this as a prompt target and may exceed it.')


class ImageParameters(Contract):
    quality: ImageQuality = Field(default='auto', exclude_if=lambda value: value == 'auto',
        description='Image rendering quality; auto leaves the provider request unchanged.')
    size: str = Field(default='auto', pattern=r'^(?:auto|2K|[1-9]\d{2,3}x[1-9]\d{2,3})$', description='Requested image dimensions or size preset.')
    aspectRatio: str | None = Field(default=None, pattern=r'^[1-9]\d?:[1-9]\d?$', description='Output width-to-height ratio.')
    preset: str = Field(default='none', pattern=r'^(?:none|product-views|[a-z0-9-]{1,40})$',
        description='Selected generation or prompt-skill preset.')
    faceEmphasis: bool = Field(default=False, exclude_if=lambda value: not value,
        description='Preset alternate framing that emphasises the face.')
    responseFormat: Literal['url'] = Field(default='url', description='Provider response representation.')
    outputFormat: Literal['png'] = Field(default='png', description='Generated image encoding.')


class H3Segment(Contract):
    guideReferenceId: UUID | None = Field(default=None, description='Reference to the preceding raw generated video.')
    sourceFrames: tuple[Annotated[int, Field(strict=True, ge=0, le=359)], Annotated[int, Field(strict=True, ge=0, le=359)]] | None = Field(
        default=None, description='Zero-based source frames placed at output frames 0 and 21, in order.')

    @model_validator(mode='after')
    def guide_pair(self):
        if (self.guideReferenceId is None) != (self.sourceFrames is None):
            raise ValueError('导帧来源与源帧号必须同时填写。')
        return self


class VideoReferenceUrl(Contract):
    kind: Literal['image', 'video', 'audio'] = Field(description='Media type of the remote reference.')
    url: str = Field(min_length=9, max_length=4096, pattern=r'^https://',
        description='Public HTTPS media URL readable without signing in.')


class ArkMedia(Contract):
    role: Literal['first_frame', 'last_frame', 'reference_image', 'reference_video', 'reference_audio'] = Field(description='Ark input role.')
    uri: str = Field(pattern=r'^asset://[A-Za-z0-9_-]+$', max_length=256, description='Approved Ark library asset URI, not a local project asset ID.')


class SeedanceOptions(Contract):
    arkMedia: tuple[ArkMedia, ...] = Field(default=(), max_length=50, description='Existing Ark library references, appended after local references.')
    priority: int = Field(default=0, strict=True, ge=0, le=9, description='Remote queue priority within the endpoint.')
    taskType: Literal['auto', 'reference', 'edit', 'extend'] = Field(default='auto', description='Reference intent. Edit and extend require a video and follow its ratio. Edit also follows its duration.')
    webSearch: bool = Field(default=False, description='Allow Ark to search the web.')
    expiresAfter: int = Field(default=172800, strict=True, ge=3600, le=259200, description='Remote task lifetime in seconds.')


class VideoParameters(Contract):
    seedance: SeedanceOptions | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Volcano Ark Seedance 2.6 only. Use reference mode for explicit reference, edit or extend.')
    h3Segment: H3Segment | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Native H3 source-video segment and optional timeline guides.')
    seed: int | None = Field(default=None, strict=True, ge=0, le=2**31 - 1, exclude_if=lambda value: value is None,
        description='Fixed sampling seed for FastH3. Ordinary FastH3 jobs draw a seed when omitted.')
    generateAudio: bool = Field(default=True, description='Include audio; value must be allowed by model inputRules.generateAudioOptions.')
    videoMode: VideoMode = Field(default='first_frame', description='Video generation input mode.')
    autoDuration: bool = Field(default=False, exclude_if=lambda value: not value, description='Let the video model select the duration.')
    outputFormat: Literal['mp4', 'mov'] | None = Field(default=None, exclude_if=lambda value: value is None, description='Requested video container.')
    dynamicRange: Literal['sdr', 'hdr'] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Alibaba Cloud HappyWan Prime 4K only. Use 17:9 for DCI or 16:9 for UHD with text input.')
    returnLastFrame: bool = Field(default=False, exclude_if=lambda value: not value, description='Save the returned final frame as a separate image.')
    durationSeconds: Annotated[float, Field(strict=True, ge=1, le=60)] | None = Field(default=None, description='Duration in seconds; fractional values require model inputRules.fractionalDuration. Generated frames may be aligned by the model.')
    aspectRatio: str | None = Field(default=None, pattern=r'^[1-9]\d?:[1-9]\d?$', description='Output width-to-height ratio.')
    resolution: str = Field(default='auto', pattern=r'^(?:auto|[A-Z0-9][A-Z0-9_.-]{0,23})$', description='Requested output resolution.')
    referenceMediaUrls: tuple[VideoReferenceUrl, ...] = Field(
        default=(), max_length=sum(opendev_magi.REFERENCE_LIMITS.values()), exclude_if=lambda value: not value,
        description='Sand AI and OpenDev MAGI-2 remote references, in the order supplied.')


# Music models count audio frames at 25 per second, between 200 and 9000 frames.
MUSIC_SECONDS = (MUSIC_SECONDS_MIN, MUSIC_SECONDS_MAX)
DEFAULT_MUSIC_SECONDS = MUSIC_SECONDS_INITIAL
# A cover can run a little longer than its reference (tempo, held endings);
# the cap leaves this much room so the model ends the piece itself.
REFERENCE_LENGTH_HEADROOM = 1.1


def reference_music_seconds(reference_seconds):
    """The length cap for a piece that follows a reference recording."""
    return min(MUSIC_SECONDS[1], max(MUSIC_SECONDS[0], math.ceil(reference_seconds * REFERENCE_LENGTH_HEADROOM)))


class VoiceSelection(Contract):
    connectionId: str = Field(min_length=1, max_length=200, description='Opaque voice service identity.')
    voiceId: str = Field(min_length=1, max_length=200, pattern=r'^[^/\\\x00-\x1f\x7f]+$', description='Provider voice identity.')
    name: str = Field(min_length=1, max_length=255, description='Readable provider voice name.')
    source: Literal['builtin', 'uploaded'] = Field(description='Provider voice source; used to check checkpoint compatibility.')
    hasReferenceAudio: bool = Field(description='Provider reports a registered reference recording.')
    embeddingDim: int | None = Field(default=None, ge=1, le=65536, description='Registered reference embedding dimension, when the provider reports one.')
    refText: str | None = Field(default=None, max_length=100000, description='Provider reference transcript, when available.')


class AudioParameters(Contract):
    creationType: Literal['audio', 'music'] = Field(default='audio', description='Speech or music creation mode.')
    mode: Literal['tts', 'unified'] = Field(default='tts', description='Operation mode within this contract variant.')
    voice: str | None = Field(default=None, max_length=200, description='Provider voice identifier or name; library voices retain provider naming.')
    voiceSelection: VoiceSelection | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Connection-scoped voice selection; validated against the live registry before generation.')
    # Legacy: a release stored an explicit instrumental choice. It stays readable
    # so those specs and job fingerprints still load; generation ignores it.
    instrumental: bool = Field(default=False, exclude_if=lambda value: value is False, description='Legacy explicit instrumental choice retained for stored records.')
    # Music only: the prompt is the style description; empty lyrics ask for an instrumental piece.
    # Unset music fields stay out of the dump, so specs and job fingerprints
    # recorded before music support keep their identity.
    lyrics: str = Field(default='', max_length=LYRICS_MAX_LENGTH, exclude_if=lambda value: value == '', description='Song lyrics; empty lyrics request instrumental music.')
    durationSeconds: Annotated[float, Field(strict=True, ge=MUSIC_SECONDS[0], le=MUSIC_SECONDS[1])] | None = Field(
        default=None, exclude_if=lambda value: value is None, description='Maximum music duration in seconds.')
    # Music with a reference recording: follow its melody only, or its melody and chords.
    scoreMode: Literal['melody', 'full'] = Field(
        default='melody', exclude_if=lambda value: value == 'melody',
        description='Music with one audio reference: follow its transcribed melody, or melody and chords')
    durationFromReference: bool | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description='Music with one audio reference: cap the length at the reference length (unset follows it) '
                    'instead of durationSeconds')
    taskType: Literal['text2audio', 'reference', 'separation', 'dubbing'] = Field(
        default='text2audio', exclude_if=lambda value: value == 'text2audio',
        description='Audio operation; the adapter derives outgoing reference roles from it.')
    outputVideo: bool = Field(
        default=False, exclude_if=lambda value: value is False,
        description='Mux speech generated from a video reference back onto that video as a playable re-voiced file.')
    speechRate: Annotated[int, Field(strict=True, ge=-50, le=100)] = Field(
        default=0, exclude_if=lambda value: value == 0, description='Speaking-rate percentage offset.')
    loudnessRate: Annotated[int, Field(strict=True, ge=-50, le=100)] = Field(
        default=0, exclude_if=lambda value: value == 0, description='Loudness percentage offset.')
    pitchRate: Annotated[int, Field(strict=True, ge=-12, le=12)] = Field(
        default=0, exclude_if=lambda value: value == 0, description='Pitch offset in semitones.')
    outputFormat: Literal['mp3', 'wav'] = Field(
        default='mp3', exclude_if=lambda value: value == 'mp3', description='Requested audio container format.')
    sampleRate: Literal[8000, 16000, 24000, 32000, 44100, 48000] | None = Field(
        default=None, exclude_if=lambda value: value is None, description='Requested audio samples per second.')
    targetLanguage: Literal['zh', 'en', 'ja', 'ko', 'es', 'fr', 'de', 'it', 'pt', 'ru',
                            'ar', 'th', 'vi', 'id', 'ms', 'tr', 'hi'] | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description='Dubbing: language of the replacement speech track.')
    sourceLanguage: Literal['zh', 'en', 'ja', 'ko', 'es', 'fr', 'de', 'it', 'pt', 'ru',
                            'ar', 'th', 'vi', 'id', 'ms', 'tr', 'hi'] | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description='Dubbing: language of the original speech track, detected when unset.')
    subtitleAssetId: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description='Dubbing: SRT asset that fixes the spoken lines instead of listening to the video.')
    generateSubtitles: bool = Field(
        default=True, exclude_if=lambda value: value is True,
        description='Dubbing: return a target-language subtitle file with the dubbed video.')
    videoUrl: str | None = Field(
        default=None, max_length=2048, exclude_if=lambda value: value is None,
        description='Public http(s) video the provider fetches; replaces a locally uploaded video and needs no storage.')

    @field_validator('videoUrl')
    @classmethod
    def public_video_url(cls, value):
        if value is None:
            return None
        value = value.strip()
        try:
            parts = urlsplit(value)
        except ValueError:
            raise ValueError('The public video URL is invalid') from None
        if (not value or len(value) > 2048 or any(char.isspace() for char in value)
                or parts.scheme not in {'http', 'https'} or not parts.hostname
                or parts.username is not None or parts.password is not None):
            raise ValueError('The public video URL must be an http(s) address')
        return value

    @model_validator(mode='after')
    def separation_shape(self):
        if self.taskType != 'separation':
            return self
        if self.subtitleAssetId is not None:
            raise ValueError('Separation takes no subtitle file')
        if self.videoUrl is not None:
            raise ValueError('Separation takes audio input, not a video URL')
        if self.outputVideo:
            raise ValueError('Separation returns audio tracks, not a video')
        for name in ('speechRate', 'loudnessRate', 'pitchRate'):
            if getattr(self, name):
                raise ValueError('Separation takes no speech, loudness or pitch adjustment')
        return self

    @model_validator(mode='after')
    def dubbing_language(self):
        if self.taskType == 'dubbing':
            if self.targetLanguage is None:
                raise ValueError('Dubbing needs a target language')
        elif self.targetLanguage is not None or self.sourceLanguage is not None:
            raise ValueError('Language selection applies to dubbing only')
        if self.subtitleAssetId is not None and self.taskType != 'dubbing':
            raise ValueError('A subtitle asset applies to dubbing only')
        if not self.generateSubtitles and self.taskType != 'dubbing':
            raise ValueError('Subtitle generation applies to dubbing only')
        if self.outputVideo and self.taskType == 'dubbing':
            raise ValueError('Dubbing already returns a video')
        return self

    @model_validator(mode='after')
    def voice_identity(self):
        if self.voiceSelection is not None:
            if self.voice != self.voiceSelection.voiceId:
                raise ValueError('Selected voice must match the provider voice identity')
        elif self.voice is not None and not re.fullmatch(STORED_VOICE_PATTERN, self.voice):
            raise ValueError('Invalid service voice identity; select a voice from the library')
        return self


class PromptText(Contract):
    type: Literal['text'] = Field(description='Operation or variant discriminator.')
    text: str = Field(max_length=PROMPT_MAX_LENGTH, description='UTF-8 text content or search query.')


class VideoPromptText(PromptText):
    text: str = Field(max_length=VIDEO_PROMPT_MAX_LENGTH, description='Video prompt text.')


class PromptReference(Contract):
    type: Literal['reference'] = Field(description='Operation or variant discriminator.')
    referenceId: UUID = Field(description='Generation reference ID.')


PromptPart = Annotated[PromptText | PromptReference, Field(discriminator='type')]
VideoPromptPart = Annotated[VideoPromptText | PromptReference, Field(discriminator='type')]


class GenerationSpecBase(ProjectEntity):
    purpose: Literal['draft', 'generation'] = Field(default='draft', description='Draft settings or executable generation configuration.')
    modelConfigId: UUID | None = Field(default=None, description='Model configuration ID from the model catalog or user model selections.')  # Drafts can exist before choosing a model.
    prompt: str = Field(default='', max_length=PROMPT_MAX_LENGTH, description='Generation prompt text.')
    promptContent: tuple[PromptPart, ...] | None = Field(default=None, description='Structured prompt text and reference tokens.')
    currentResultId: UUID | None = Field(default=None, description='Currently adopted result ID.')


class TextGenerationSpec(GenerationSpecBase):
    kind: Literal['text'] = Field(description='Business object or media type.')
    parameters: TextParameters = Field(default_factory=TextParameters, description='Typed generation or editing parameters.')


class ImageGenerationSpec(GenerationSpecBase):
    kind: Literal['image'] = Field(description='Business object or media type.')
    parameters: ImageParameters = Field(default_factory=ImageParameters, description='Typed generation or editing parameters.')


ArkAssetId = Annotated[str, Field(pattern=r'^asset-[a-zA-Z0-9-]+$', max_length=128)]


class VideoGenerationSpec(GenerationSpecBase):
    promptContent: tuple[VideoPromptPart, ...] | None = Field(default=None, description='Structured video prompt and references.')
    prompt: str = Field(default='', max_length=VIDEO_PROMPT_MAX_LENGTH, description='Generation prompt text.')
    kind: Literal['video'] = Field(description='Business object or media type.')
    parameters: VideoParameters = Field(default_factory=VideoParameters, description='Typed generation or editing parameters.')
    arkReferenceAssetIds: dict[UUID, ArkAssetId] = Field(default_factory=dict, max_length=24,
        exclude_if=lambda value: not value, description='Authorized Ark asset IDs indexed by the matching local reference asset ID.')


class AudioGenerationSpec(GenerationSpecBase):
    kind: Literal['audio'] = Field(description='Business object or media type.')
    parameters: AudioParameters = Field(default_factory=AudioParameters, description='Typed generation or editing parameters.')


GenerationSpec = Annotated[TextGenerationSpec | ImageGenerationSpec | VideoGenerationSpec | AudioGenerationSpec,
                           Field(discriminator='kind')]


class FollowingSource(Contract):
    objectType: Literal['canvas_item'] = Field(default='canvas_item', description='Referenced business object type.')
    id: UUID = Field(description='Source canvas item ID.')


class ReferenceBase(ProjectEntity):
    targetSpecId: UUID = Field(description='Target generation configuration ID.')
    role: Literal['reference', 'first_frame', 'last_frame', 'continuation', 'control', 'keyframe'] = Field(default='reference', description='Business role of this binding or reference.')
    frameTimeMs: int | None = Field(default=None, ge=0, strict=True, exclude_if=lambda value: value is None,
        description='For role keyframe: where in the generated video this picture is pinned, in milliseconds from its start.')
    order: int = Field(default=0, ge=0, strict=True, description='Reference ordering within the target configuration.')
    active: bool = Field(default=True, description='Whether this reference participates in generation.')  # Retained tombstone prevents revision ABA on undo.


class PinnedReference(ReferenceBase):
    binding: Literal['pinned'] = Field(description='Use a fixed asset version, retaining canvas provenance when supplied.')
    source: AssetRef = Field(description='Fixed asset version used by generation.')
    # Historical provenance only; execution always uses the pinned asset.
    sourceVersion: CanvasItemVersion | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Source canvas item identity and revision. Required for canvas-derived references to retain their connection.')
    subjectRole: Literal['main', 'auxiliary', 'voice'] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Subject media slot provenance only; omit for ordinary image references and explicit first_frame/last_frame assets. main does not mean first frame.')


class FollowingReference(ReferenceBase):
    # A stable logical source item survives hiding; its current Asset/Spec
    # binding may change. It never points to a transient React Flow instance.
    binding: Literal['follow_current'] = Field(description="Follow the source canvas item's current asset.")
    source: FollowingSource = Field(description='Source canvas_item identity.')


Reference = Annotated[PinnedReference | FollowingReference, Field(discriminator='binding',
    description='Generation input reference. Preserve source canvas identity for canvas-derived references, whether following or pinned.')]


class ResolvedReference(Contract):
    referenceId: UUID = Field(description='Generation reference ID.')
    role: Literal['reference', 'first_frame', 'last_frame', 'continuation', 'control', 'keyframe'] = Field(description='Business role of this binding or reference.')
    frameTimeMs: int | None = Field(default=None, ge=0, exclude_if=lambda value: value is None,
        description='For role keyframe: where in the generated video this picture is pinned, in milliseconds from its start.')
    asset: AssetRef = Field(description='Immutable asset version.')
    metadata: MediaMetadata = Field(description='Verified media properties.')
    sourceVersion: ObjectVersion | None = Field(default=None, description='Captured source object version.')
    documentVersion: ObjectVersion | None = Field(default=None, description='Version of the source editable document.')
    subjectRole: Literal['main', 'auxiliary', 'voice'] | None = Field(default=None, description='Subject media slot used by this reference.')
    name: str = Field(default='', max_length=255, description='User-visible name.')
    sourceTitle: str = Field(default='', max_length=255, description='Source canvas title captured for this reference.')
    transmission: Literal['content', 'metadata', 'context_only', 'latent'] = Field(default='content', description='How reference content is sent to the provider.')


def resolve_h3_timeline_guide(spec: GenerationSpec, references: tuple[ResolvedReference, ...], *, required=False):
    segment = spec.parameters.h3Segment if spec.kind == 'video' else None
    reference_id = segment.guideReferenceId if segment is not None else None
    if reference_id is None and not required:
        return None
    if reference_id is not None and segment.sourceFrames is not None and spec.parameters.videoMode == 'reference':
        guides = [reference for reference in references if reference.referenceId == reference_id]
        if len(guides) == 1:
            guide = guides[0]
            if (guide.asset.kind == 'video' and guide.role == 'reference' and guide.transmission == 'content'
                    and (guide.sourceVersion is None or guide.sourceVersion.objectType == 'canvas_item')):
                return guide
    raise ValueError('H3 导帧来源必须是一段可用的原始视频。')


class InputSnapshot(Contract):
    """Only creative inputs; layout, selection and credentials are excluded."""
    sourceDraftJobId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Original Kling 4.5 Preview draft job used to produce this final video.')
    spec: GenerationSpec = Field(description='Generation configuration for this operation.')
    model: ModelSnapshot = Field(description='Fixed model configuration for this execution.')
    references: tuple[ResolvedReference, ...] = Field(default=(), description='Ordered generation reference bindings.')
    presetPrompt: str | None = Field(default=None, exclude_if=lambda value: value is None,
                                    description='Image preset instructions frozen when the job is accepted.')

    @model_validator(mode='after')
    def identity(self):
        expected_kind = 'agent' if self.spec.kind == 'text' else self.spec.kind
        if self.model.kind != expected_kind or self.spec.modelConfigId != self.model.modelConfigId:
            raise ValueError('Snapshot model must match the generation configuration')
        if self.spec.purpose != 'generation':
            raise ValueError('Accepted execution requires a committed generation purpose')
        if self.spec.currentResultId is not None:
            raise ValueError('Current display selection is not a generation input')
        unique([(ref.referenceId, ref.asset.assetId) for ref in self.references], 'resolved reference assets')
        for reference_id in {ref.referenceId for ref in self.references}:
            expanded = [ref for ref in self.references if ref.referenceId == reference_id]
            if len(expanded) > 1 and (any(ref.documentVersion is None or ref.subjectRole is None for ref in expanded)
                    or len({(ref.documentVersion.id, ref.documentVersion.revision) for ref in expanded}) != 1):
                raise ValueError('Multiple assets per reference require one frozen subject document')
        if any(ref.asset.kind == 'file' for ref in self.references):
            raise ValueError('File nodes are not generation media references')
        if self.spec.kind == 'video' and self.spec.arkReferenceAssetIds:
            eligible = {ref.asset.assetId for ref in self.references if ref.asset.kind in {'image', 'video'}}
            if self.model.protocol != 'volcengine' or not self.spec.arkReferenceAssetIds.keys() <= eligible:
                raise ValueError('Ark asset IDs must point to resolved Ark video job references')
        reference_ids = {ref.referenceId for ref in self.references}
        if self.spec.promptContent and any(isinstance(part, PromptReference) and part.referenceId not in reference_ids
                                           for part in self.spec.promptContent):
            raise ValueError('Prompt points to an unresolved reference')
        return self

    def fingerprint(self):
        # Retain exact source revisions for audit, but a display-selection edit
        # can increment the spec revision without changing creative inputs.
        return digest(self, exclude={'spec': {'revision', 'currentResultId'},
            'references': {'__all__': {'name': True, 'sourceTitle': True, 'asset': {'revision'},
                'sourceVersion': {'revision'}, 'documentVersion': {'revision'}}}})


class VideoExecution(Contract):
    """Resolved adapter parameters, distinct from user intent and source layout."""
    kind: Literal['video'] = Field(description='Business object or media type.')
    durationSeconds: Annotated[float, Field(strict=True, ge=1, le=60)] | None = Field(default=None, description='Duration in seconds.')
    size: str | None = Field(default=None, pattern=r'^\d+x\d+$', description='Effective video dimensions sent to the provider.')
    resolution: str | None = Field(default=None, description='Requested output resolution.')
    fps: PositiveInt | None = Field(default=None, description='Frames per second.')
    numFrames: PositiveInt | None = Field(default=None, description='Requested video frame count.')
    numInferenceSteps: PositiveInt | None = Field(default=None, description='Diffusion sampling step count.')
    guidanceScale: NonNegative | None = Field(default=None, description='Diffusion guidance scale.')
    seed: int | None = Field(default=None, strict=True, description='Random seed, when specified.')
    watermark: bool | None = Field(default=None, description='Whether provider watermarking is enabled.')
    generateAudio: bool | None = Field(default=None, description='Whether video generation includes audio.')


class ImageExecution(Contract):
    kind: Literal['image'] = Field(description='Business object or media type.')
    quality: ImageQuality = Field(default='auto', exclude_if=lambda value: value == 'auto',
        description='Image rendering quality fixed for this execution; auto omits the provider field.')
    size: str = Field(description='Effective image dimensions sent to the provider.')
    responseFormat: Literal['url', 'b64_json'] | None = Field(default=None, description='Provider response representation.')
    outputFormat: Literal['png', 'auto'] = Field(default='png', description='Requested encoding. Auto preserves the format returned by the image tool.')
    watermark: bool | None = Field(default=None, description='Whether provider watermarking is enabled.')
    # Set only when the profile fixes diffusion sampling at acceptance (Z-Image-Turbo).
    numInferenceSteps: PositiveInt | None = Field(default=None, exclude_if=lambda value: value is None, description='Diffusion sampling step count.')
    guidanceScale: NonNegative | None = Field(default=None, exclude_if=lambda value: value is None, description='Diffusion guidance scale.')


class AudioExecution(Contract):
    kind: Literal['audio'] = Field(description='Business object or media type.')
    voice: str | None = Field(default=None, description='Provider voice identifier or name.')
    speaker: str | None = Field(default=None, description='Provider speaker identifier.')
    format: Literal['mp3', 'wav'] = Field(description='Audio container or codec format.')
    sampleRate: PositiveInt | None = Field(default=None, description='Audio samples per second.')
    taskType: Literal['text2audio', 'reference', 'separation', 'dubbing'] | None = Field(
        default=None, exclude_if=lambda value: value is None, description='Audio operation fixed when the job was accepted.')
    speechRate: int | None = Field(default=None, strict=True, exclude_if=lambda value: value is None,
        description='Speaking-rate offset fixed when the job was accepted.')
    loudnessRate: int | None = Field(default=None, strict=True, exclude_if=lambda value: value is None,
        description='Loudness offset fixed when the job was accepted.')
    pitchRate: int | None = Field(default=None, strict=True, exclude_if=lambda value: value is None,
        description='Pitch offset fixed when the job was accepted.')
    targetLanguage: str | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Dubbing: language of the replacement track fixed when the job was accepted.')
    sourceLanguage: str | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Dubbing: language of the original track fixed when the job was accepted.')
    subtitleAssetId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Dubbing: subtitle asset that fixed the spoken lines when the job was accepted.')
    generateSubtitles: bool = Field(default=True, exclude_if=lambda value: value is True,
        description='Whether the accepted dubbing requested a target-language subtitle file.')
    videoUrl: str | None = Field(default=None, max_length=2048, exclude_if=lambda value: value is None,
        description='Public video link the provider fetched when the job was accepted.')
    creationType: Literal['audio', 'music'] = Field(default='audio', exclude_if=lambda value: value == 'audio', description='Speech or music creation mode.')
    outputKind: Literal['audio', 'video'] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Media the provider delivers when it differs from the model kind, as a re-voiced video does.')
    outputVideo: bool = Field(default=False, exclude_if=lambda value: value is False,
        description='Whether the accepted intent muxed speech back onto its referenced video.')
    # Legacy, see AudioParameters.instrumental.
    instrumental: bool = Field(default=False, exclude_if=lambda value: value is False, description='Legacy explicit instrumental choice retained for stored records.')
    # A music model may end the piece earlier than this cap.
    maxDurationSeconds: Annotated[float, Field(strict=True, ge=MUSIC_SECONDS[0], le=MUSIC_SECONDS[1])] | None = Field(
        default=None, exclude_if=lambda value: value is None, description='Maximum generated audio duration in seconds.')
    # Set when the piece follows a reference recording's transcribed score.
    scoreMode: Literal['melody', 'full'] | None = Field(default=None, exclude_if=lambda value: value is None, description='Whether reference music supplies melody or full accompaniment.')
    seed: int | None = Field(default=None, strict=True, exclude_if=lambda value: value is None, description='Random seed fixed when the job was accepted.')


class TextExecution(TextParameters):
    lengthMode: Literal['prompt_target'] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='A prompt target requests an approximate length and preserves the full response.')
    kind: Literal['text'] = Field(description='Business object or media type.')


ExecutionParameters = Annotated[TextExecution | ImageExecution | VideoExecution | AudioExecution, Field(discriminator='kind')]


class KlingDraftOutput(Contract):
    id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$', description='Official Kling output ID for draft conversion.')
    expiresAt: int = Field(gt=0, le=8640000000000000, strict=True, description='Conversion deadline in Unix milliseconds.')


class Job(ProjectEntity):
    schemaVersion: Literal[1] = Field(default=1, description='Record schema version.')
    createdAt: datetime | None = Field(default=None, description='Execution acceptance timestamp.')
    inputSnapshot: InputSnapshot = Field(description='Fixed generation inputs accepted for this execution.')
    inputFingerprint: Digest = Field(description='Fingerprint of the fixed execution input.')
    execution: ExecutionParameters = Field(description='Fixed effective parameters submitted to the provider.')
    status: Literal['queued', 'running', 'succeeded', 'failed', 'cancelled', 'interrupted'] = Field(default='queued', description='Current operation lifecycle state.')
    phase: Literal['queued', 'prepare', 'submit', 'poll', 'download', 'check', 'save', 'adopt', 'complete'] = Field(default='queued', description='Current execution phase.')
    liveStage: Literal['queued', 'running'] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Service-confirmed stage of a running execution; omitted unless a backend signal supplies it.')
    liveConfirmedAt: Annotated[int, Field(strict=True, ge=0)] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Last confirmed backend response time for a running execution, in Unix milliseconds.')
    externalTaskId: str | None = Field(default=None, min_length=1, max_length=256, description='Provider task ID for polling or recovery.')
    klingDraftOutput: KlingDraftOutput | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Official Kling 480p output and conversion deadline.')
    runningHubSucceededAt: AwareDatetime | None = Field(default=None, exclude_if=lambda value: value is None,
        description='First observed remote success, independent of media download and adoption.')
    harnessExecutionModelId: str | None = Field(default=None, min_length=1, max_length=200, exclude_if=lambda value: value is None,
        description='Model reported at Harness thread start or passed to the text CLI, when known. Excludes internal tool models.')
    providerRequestId: str | None = Field(default=None, min_length=1, max_length=200, exclude_if=lambda value: value is None,
        description='Provider request ID reported when the generation was accepted.')
    asset: AssetRef | None = Field(default=None, description='Immutable asset version.')
    errorDetails: GenerationFailure | None = Field(default=None, description='Structured execution failure, if any.')
    recovery: Literal['submit', 'remote', 'download', 'local', 'review', 'retry', 'done'] = Field(default='submit', description='Available recovery strategy for this execution.')
    resumeAllowed: bool = Field(default=False, description='Whether the existing execution can be resumed.')
    cancelRequested: bool = Field(default=False, description='Whether cancellation was requested locally.')
    remoteCancellation: Literal['not_requested', 'requested', 'confirmed', 'unknown'] = Field(default='not_requested', description='Provider cancellation confirmation state.')
    originItemId: UUID | None = Field(default=None, description='Originating canvas item ID.')  # Optional display provenance, not execution ownership.
    previousJobId: UUID | None = Field(default=None, description='Previous generation attempt ID.')
    technicalCheck: ResultCheck | None = Field(default=None, description='Technical validation outcome for the generated asset.')
    adoptionPolicy: Literal['if_current', 'candidate_only'] = Field(default='if_current', description='Policy for adopting the completed result.')
    batchId: UUID | None = Field(default=None, description='Generation batch ID.')
    showAdditionalResult: bool = Field(default=False, description='Whether to display an additional result item.')
    adoptionResultId: UUID | None = Field(default=None, description='Result ID reserved for adoption.')
    adoptionMaterial: AssetRef | None = Field(default=None, description='Material version reserved for adoption.')
    adopted: bool = Field(default=False, description='Whether the generated result was adopted.')
    adapterParameters: dict[str, JsonValue] = Field(default_factory=dict, description='Fixed provider-specific execution parameters.')
    agentRunId: UUID | None = Field(default=None, exclude_if=lambda value: value is None, description='Agent turn that submitted this job; omitted for jobs not submitted by an Agent.')
    agentCallId: str | None = Field(default=None, min_length=1, max_length=512, exclude_if=lambda value: value is None, description='Tool call within that turn that submitted this job; CLI operation IDs set the command ID directly, other calls derive it from both.')

    @property
    def submission_unconfirmed(self) -> bool:
        if self.errorDetails is not None:
            return self.errorDetails.category == 'submission_unknown' and self.recovery != 'retry'
        return (self.recovery == 'review' and self.phase == 'submit' and not self.externalTaskId
                and self.status in {'interrupted', 'cancelled'})

    @property
    def harness_submission_unconfirmed(self) -> bool:
        return self.inputSnapshot.model.protocol == HARNESS_PROTOCOL and self.submission_unconfirmed

    @model_validator(mode='after')
    def execution_identity(self):
        if self.harnessExecutionModelId is not None and self.inputSnapshot.model.protocol != HARNESS_PROTOCOL:
            raise ValueError('Only a Harness job can record a Harness execution model')
        if (self.agentRunId is None) != (self.agentCallId is None):
            raise ValueError('Agent run and call identity are recorded together')
        if self.showAdditionalResult and (self.originItemId is None or self.adoptionPolicy != 'candidate_only'):
            raise ValueError('Additional result display requires an origin and candidate-only adoption')
        if self.inputSnapshot.spec.projectId != self.projectId:
            raise ValueError('Job and generation snapshot belong to different projects')
        if self.inputFingerprint != self.inputSnapshot.fingerprint():
            raise ValueError('Job input fingerprint differs from its snapshot')
        output = getattr(self.execution, 'outputKind', None) or self.execution.kind
        if self.execution.kind != self.inputSnapshot.spec.kind or self.asset and self.asset.kind != output:
            raise ValueError('Job execution/output kind differs from its inputs')
        if self.status == 'succeeded' and self.asset is None:
            raise ValueError('Successful jobs require an actual output asset')
        if self.errorDetails and self.errorDetails.category == 'submission_unknown':
            replay = (self.inputSnapshot.model.protocol == 'higgsfield_open' and self.recovery == 'submit'
                      and self.errorDetails.stage == 'submit' and not self.externalTaskId)
            review = self.recovery == 'review' and not self.resumeAllowed
            if self.status in {'queued', 'running', 'succeeded'} or not (replay or review):
                raise ValueError('Unknown submissions require review or idempotent recovery')
        if self.previousJobId == self.id:
            raise ValueError('A new attempt cannot refer to itself')
        if self.recovery == 'remote' and self.externalTaskId is None:
            raise ValueError('Remote recovery requires the original task ID')
        if self.resumeAllowed and self.recovery not in {'submit', 'remote', 'download', 'local'}:
            raise ValueError('Recovery mode cannot resume execution')
        if self.remoteCancellation != 'not_requested' and not self.cancelRequested:
            raise ValueError('Remote cancellation facts require a cancellation request')
        return self


def is_kling_draft(job: Job) -> bool:
    model = job.inputSnapshot.model
    return (job.status == 'succeeded' and bool(job.externalTaskId)
            and job.execution.kind == 'video' and job.execution.resolution == '480P'
            and ((model.protocol == 'kling_video' and model.modelId == kling_models.PREVIEW
                  and job.klingDraftOutput is not None)
                 or (model.protocol == 'runninghub' and model.modelId == runninghub_models.MODEL
                  and job.runningHubSucceededAt is not None)
                 or (model.protocol == 'higgsfield_open' and model.modelId == higgsfield.KLING
                     and job.adapterParameters.get('draft') is True)))


ResultFeedbackCode = Literal[
    'ignored_instruction', 'poor_quality', 'duplicate_content', 'text_error', 'blurry',
    'unable_to_generate', 'too_slow', 'ignored_reference', 'other',
]


class ResultFeedbackReason(Contract):
    code: ResultFeedbackCode = Field(description='Stable adoption or rejection reason code; presentation labels are localized separately.')
    detail: str | None = Field(default=None, min_length=1, max_length=2000, exclude_if=lambda value: value is None,
        description='Optional free-form explanation for the decision, including the other code fallback.')


class ResultFeedback(Contract):
    decision: Literal['adopted', 'rejected'] = Field(description='Latest explicit adoption or rejection decision recorded for the result.')
    reason: ResultFeedbackReason | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Optional structured reason for the decision.')


class ResultVersion(ProjectEntity):
    specId: UUID = Field(description='Generation configuration ID.')
    jobId: UUID = Field(description='Generation job ID.')
    asset: AssetRef = Field(description='Immutable asset version.')
    inputFingerprint: Digest = Field(description='Fingerprint of the fixed execution input.')
    role: Literal['primary', 'dubbed_video', 'audio_track', 'subtitle', 'last_frame'] = Field(default='primary',
        description='File this version is; only the primary one is the adopted job output.')
    variant: str | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Same-role distinction, such as a target and a source subtitle.')
    track: str | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Separated stem identity, such as speaker:0.')
    feedback: ResultFeedback | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Latest explicit adoption or rejection feedback recorded on this result; omitted until recorded. Current adoption in GenerationSpec remains authoritative.')


def execution_spec(spec, references, rules):
    """Resolve effective video mode from transmitted inputs, preserving intent.

    Use the same resolution when freezing a job and comparing current inputs
    for automatic adoption. Reference layout without media is text-to-video.
    """
    if spec.kind != 'video':
        return spec
    mode = effective_video_mode({
        'mode': spec.parameters.videoMode,
        'allowedModes': rules.videoModes,
        'hasNonTextMedia': bool(spec.parameters.referenceMediaUrls or (spec.parameters.seedance and spec.parameters.seedance.arkMedia)) or any(
            ref.transmission != 'context_only' and ref.asset.kind != 'text' for ref in references),
        'configured': True,
    })
    if mode == spec.parameters.videoMode:
        return spec
    return spec.model_copy(update={'parameters': spec.parameters.model_copy(update={'videoMode': mode})})


def implicit_text_prompt(spec: GenerationSpec, references: tuple[ResolvedReference, ...] = ()) -> bool:
    """A connected text reference implicitly supplies an image or video prompt.

    Its body is already appended to the provider prompt, so a blank prompt that
    is backed by transmitted text still carries a creative instruction. Speech
    and music never read text references, and text generation keeps its own
    instruction requirement.
    """
    return spec.kind in {'image', 'video'} and any(
        ref.asset.kind == 'text' and ref.transmission == 'content' for ref in references)


def validate_keyframes(spec, rules, keyframes, *, has_reference):
    if not rules.maxKeyframes:
        raise ProjectError('当前模型不支持指定帧生成，请移除关键帧或更换模型。', 422, code='keyframe_unsupported')
    if spec.parameters.videoMode != 'reference':
        raise ProjectError('关键帧只能用于素材参考模式，不能与首尾帧、接续或结构控制同时使用。', 422, code='keyframe_mode')
    if any(ref.asset.kind != 'image' for ref in keyframes):
        raise ProjectError('关键帧必须是图片。', 422, code='keyframe_kind')
    if len(keyframes) > rules.maxKeyframes:
        raise ProjectError(f'最多指定 {rules.maxKeyframes} 个关键帧，当前为 {len(keyframes)} 个。', 422, code='keyframe_count')
    if not has_reference:
        raise ProjectError('指定帧生成还需要至少一张普通参考图片或一段参考视频。', 422, code='keyframe_needs_reference')
    seconds = spec.parameters.durationSeconds
    times = [ref.frameTimeMs for ref in keyframes]
    if any(value is None for value in times):
        raise ProjectError('每个关键帧都需要指定时间点。', 422, code='keyframe_time')
    if seconds is None:
        raise ProjectError('指定关键帧时需要先设置视频时长。', 422, code='keyframe_time')
    frames = [keyframe_frame(value) for value in times]
    if any(frame >= round(seconds * KEYFRAME_FPS) for frame in frames):
        raise ProjectError(f'关键帧的时间点必须早于视频结束（{seconds:g} 秒）。', 422, code='keyframe_time')
    if len(set(frames)) != len(frames):
        raise ProjectError('两个关键帧不能落在同一帧上，请把时间点至少错开 1/24 秒。', 422, code='keyframe_time')


def validate_generation(spec: GenerationSpec, model: ModelConfigPublic, references: tuple[ResolvedReference, ...] = (),
                        *, submitting: bool = False):
    """Pure shared validation; it never submits, uploads or changes a project."""
    if spec.modelConfigId != model.id or model.kind != ('agent' if spec.kind == 'text' else spec.kind):
        raise ValueError('所选模型与生成类型不匹配。')
    if model.inputRules.profile == 'vllm-omni-segmentation':
        raise ValueError('视觉分割模型仅用于选区、分割和抠像，请选择生成模型。')
    if model.inputRules.profile == 'vllm-omni-depth':
        raise ValueError('视频深度模型仅用于深度动作捕捉，请选择生成模型。')
    if model.inputRules.profile == 'vllm-omni-bodies':
        raise ValueError('三维人体模型仅用于视频脱模，请选择生成模型。')
    if model.inputRules.profile == 'vllm-omni-score':
        raise ValueError('扒谱模型仅用于参照音乐生成，请选择音乐生成模型。')
    long_prompt = (model.inputRules.profile in {'runninghub', higgsfield.KLING_PROFILE, higgsfield.MUSE_PROFILE}
                   or model.protocol == 'kling_video' and model.modelId == kling_models.PREVIEW)
    if not long_prompt and (len(spec.prompt) > PROMPT_MAX_LENGTH or any(
            isinstance(part, PromptText) and len(part.text) > PROMPT_MAX_LENGTH for part in spec.promptContent or ())):
        raise ValueError(f'生成提示词不能超过 {PROMPT_MAX_LENGTH} 个字符。')
    if submitting and model.inputRules.profile == higgsfield.MUSE_PROFILE:
        higgsfield.validate_muse_media(spec.parameters.videoMode, [ref.asset.kind for ref in references])
    if submitting and model.protocol == 'runninghub' and any(
            ref.asset.kind != 'text' and ref.transmission == 'context_only' for ref in references):
        from opendirector.domain.providers.runninghub_models import frame_error
        raise frame_error()
    written = (any(isinstance(part, PromptReference) or part.text.strip() for part in spec.promptContent)
               if spec.promptContent is not None else bool(spec.prompt.strip()))
    optional_prompt = prompt_optional_with_media({
        'profile': model.inputRules.profile,
        'mode': spec.parameters.videoMode if spec.kind == 'video' else None,
        'hasMedia': (spec.kind == 'video' and model.inputRules.profile == opendev_magi.SAND_PROFILE
                     and bool(spec.parameters.referenceMediaUrls)) or any(
            ref.transmission != 'context_only' and ref.asset.kind in {'image', 'video', 'audio'} for ref in references),
    })
    has_preset = spec.kind == 'image' and spec.parameters.preset in PRESETS
    dubbing = spec.kind == 'audio' and spec.parameters.taskType == 'dubbing'
    if (not dubbing and not written and not has_preset
            and not implicit_text_prompt(spec, references) and not optional_prompt):
        raise ValueError('请填写生成提示词。')
    rules = model.inputRules
    if spec.kind == 'video':
        links = spec.parameters.referenceMediaUrls
        if rules.profile == opendev_magi.SAND_PROFILE:
            urls = [link.model_dump() for link in links]
            kinds = [ref.asset.kind for ref in references if ref.transmission != 'context_only']
            opendev_magi.validate_sand_counts(kinds, urls)
            opendev_magi.validate_reference_urls(urls)
            opendev_magi.sand_frames(spec.parameters.videoMode, [
                (str(ref.asset.assetId), ref.asset.kind, ref.role) for ref in references
                if submitting or ref.transmission != 'context_only'], urls)
        elif rules.profile == opendev_magi.PROFILE:
            if any(ref.asset.kind in {'video', 'audio'} or ref.asset.kind == 'image' and not rules.maxImages for ref in references):
                raise ProjectError('本地图片需在模型服务中配置 NextLabs 上传令牌；视频和音频参考请使用公网链接。', 422,
                                   code='opendev_magi_local_reference')
            opendev_magi.validate_reference_urls([link.model_dump() for link in links])
            if len({ref.asset.assetId for ref in references if ref.asset.kind == 'image'}) + sum(link.kind == 'image' for link in links) > 10:
                raise ProjectError('图片参考（本地图片与链接合计）最多 10 张。', 422, code='opendev_magi_reference_count')
        elif links:
            raise ProjectError('此视频模型不支持通过链接添加素材。', 422, code='opendev_magi_reference_model')
    if rules.referencesAllowed is False and references:
        raise ValueError('当前模型不支持参考素材，请移除参考后重试。')
    if rules.profile in {'moss-speech', 'minimax-speech'}:
        from opendirector.domain.providers.minimax_speech import validate_minimax_speech_input
        from opendirector.domain.providers.moss_speech import validate_moss_speech_input
        text = spec.prompt if spec.promptContent is None else ''.join(part.text for part in spec.promptContent if part.type == 'text')
        validate = validate_moss_speech_input if rules.profile == 'moss-speech' else validate_minimax_speech_input
        validate(text, spec.parameters.voice)
    elif rules.profile == 'zhipu-speech':
        from opendirector.domain.providers.zhipu_speech import validate_zhipu_speech_input
        text = spec.prompt if spec.promptContent is None else ''.join(part.text for part in spec.promptContent if part.type == 'text')
        validate_zhipu_speech_input(text, spec.parameters.voice)
    elif rules.profile == 'bailian-image':
        from opendirector.domain.providers import bailian
        text = spec.prompt if spec.promptContent is None else ''.join(part.text for part in spec.promptContent if part.type == 'text')
        bailian.validate_image_input(text, has_images=any(ref.asset.kind == 'image' for ref in references))
    elif rules.profile == 'bailian-speech':
        from opendirector.domain.providers import bailian
        text = spec.prompt if spec.promptContent is None else ''.join(part.text for part in spec.promptContent if part.type == 'text')
        bailian.validate_speech_input(text, spec.parameters.voice, has_references=bool(references))
    elif spec.kind == 'audio' and rules.voiceRequired and not spec.parameters.voice:
        raise ValueError('请填写服务音色 ID。')
    unique([(ref.referenceId, ref.asset.assetId) for ref in references], 'resolved reference assets')
    if spec.promptContent and any(isinstance(part, PromptReference) and part.referenceId not in {ref.referenceId for ref in references} for part in spec.promptContent):
        raise ValueError('提示词引用了未解析的参考素材。')
    h3_segment = spec.parameters.h3Segment if spec.kind == 'video' else None
    guide_id = h3_segment.guideReferenceId if h3_segment else None
    if h3_segment is not None:
        timeline_guides = rules.videoCapabilities is not None and rules.videoCapabilities.timelineGuides
        if not supports_h3_segments(rules.profile, timeline_guides) or spec.parameters.videoMode != 'reference':
            raise unsupported_h3_segment()
        guide = resolve_h3_timeline_guide(spec, references)
        if guide is not None and any(ref.role == 'keyframe' for ref in references):
            raise mixed_h3_guide_error()
        if guide is not None and any(r.asset.assetId == guide.asset.assetId for r in references if r.referenceId != guide_id):
            raise ValueError('H3 导帧视频和普通参考必须使用不同的素材。')
        if guide_id and any(isinstance(part, PromptReference) and part.referenceId == guide_id for part in spec.promptContent or ()):
            raise ValueError('导帧视频不能作为提示词中的普通素材引用。')
    keyframes = [ref for ref in references if ref.role == 'keyframe']
    references = tuple(ref for ref in references if ref not in keyframes)
    transmitted = [ref for ref in references if ref.role != 'continuation' and ref.transmission != 'context_only'
                   and ref.referenceId != guide_id]
    if sum(ref.metadata.size for ref in (*transmitted, *keyframes)) > rules.requestBytes:
        raise ValueError('参考素材总大小超过模型请求上限。')
    for ref in transmitted:
        if model.protocol == HARNESS_PROTOCOL:
            if ref.asset.kind == 'text' and ref.metadata.size > TEXT_REFERENCE_BYTES:
                raise ProjectError('文本参考文件应不超过 64 KB，请缩短文件后重新添加。', 422, code='reference_invalid')
            if ref.asset.kind == 'image' and ref.metadata.mimeType not in {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}:
                raise ProjectError('此 Harness 不支持该参考图格式，请改用 PNG、JPEG、WebP 或 GIF。', 422, code='reference_invalid')
        limit = (rules.imageBytes if ref.asset.kind == 'image' else rules.videoBytes if ref.asset.kind == 'video'
                 else rules.audioBytes if ref.asset.kind == 'audio' and rules.audioBytes is not None else rules.requestBytes)
        if ref.metadata.size > limit:
            raise ValueError('参考文件超过模型的单文件大小限制。')
    kinds = [ref.asset.kind for ref in references if ref.transmission != 'context_only']
    if spec.kind == 'audio' and rules.profile == 'vllm-omni-music':
        # Count connected recordings even where the policy would leave them
        # unsent: a music piece silently ignoring its reference would mislead.
        recordings = sum(ref.asset.kind == 'audio' for ref in references)
        if recordings and 'audio' not in rules.allowedKinds:
            raise ValueError('所选音乐模型不支持参照音乐，请换用 YuE2 或断开参照。')
        if recordings > rules.maxAudios:
            raise ValueError('参照音乐最多连接 1 个音频节点。')
    if any(kind not in rules.allowedKinds for kind in kinds):
        raise ValueError('当前模型不支持这种参考素材类型。')
    limits = [('image', rules.maxImages), ('video', 1 if h3_segment is not None else rules.maxVideos), ('audio', rules.maxAudios)]
    for kind, limit in limits if spec.kind != 'text' or model.protocol == HARNESS_PROTOCOL else ():
        count = sum(ref.asset.kind == kind for ref in transmitted)
        if count > limit:
            label = {'image': '图片', 'video': '视频', 'audio': '音频'}[kind]
            if kind == 'image':
                raise ProjectError(f'最多支持 {limit} 张图片，当前为 {count} 张。', code='image_input_count')
            raise ValueError(f'{label}参考素材数量超过上限。')
    if spec.kind == 'image':
        from opendirector.domain.media.image_output import resolve_image_output
        if spec.parameters.quality != 'auto' and spec.parameters.quality not in (rules.imageQualities or ()):
            raise ProjectError('当前模型不支持所选图片质量，请选择自动或切换模型。', 422, code='image_quality_unsupported')
        # Only the legacy service-side preset is unsupported here.
        if spec.parameters.preset == 'product-views':
            raise ValueError('当前服务不支持产品三视图预设，请使用自由创作。')
        resolve_image_output(model.model_dump(), rules.model_dump(), spec.parameters.model_dump())
    if spec.kind == 'audio' and spec.parameters.videoUrl is not None and rules.profile != 'seed-audio':
        raise ProjectError('公开视频链接只用于 Seed Audio。', 422, code='audio_video_source')
    if spec.kind == 'audio' and rules.profile == 'vllm-omni-music':
        if spec.parameters.creationType != 'music':
            raise ValueError('所选模型用于音乐生成，请切换为音乐生成。')
    elif spec.kind == 'audio' and rules.profile == 'seed-audio':
        if spec.parameters.creationType != 'audio':
            raise ProjectError('Seed Audio 只做旁白和对白配音，纯音乐请使用音乐生成模型。', 422, code='audio_music_unsupported')
        if spec.parameters.mode != 'unified':
            raise ProjectError('Seed Audio 需要使用“全能配音”模式。', 422, code='audio_mode_required')
        if spec.parameters.taskType not in tuple(rules.audioTasks or ()):
            raise ProjectError('当前 Seed Audio 适配器尚未实现该音频任务。', 422, code='audio_task_unsupported')
        source_videos = [ref for ref in transmitted if ref.asset.kind == 'video']
        if spec.parameters.taskType == 'dubbing' and not spec.parameters.videoUrl and not source_videos:
            raise ProjectError('翻配需要引用一段视频，或粘贴方舟可访问的公开视频链接。', 422,
                               code='audio_dubbing_source')
        if spec.parameters.outputVideo and not model.storageReady:
            raise ProjectError('可播放配音成片需要先配置对象存储。', 422, code='seed_audio_storage')
    elif spec.kind == 'audio' and (spec.parameters.creationType != 'audio' or spec.parameters.mode != 'tts'):
        raise ValueError('当前语音服务仅支持文本朗读。')
    if (spec.kind == 'audio' and spec.parameters.taskType != 'dubbing'
            and spec.promptContent is not None
            and not any(part.type == 'text' and part.text.strip() for part in spec.promptContent)):
        raise ValueError('语音生成需要实际文本，不能只使用参考标签。')
    if spec.kind != 'video':
        if keyframes or any(ref.role != 'reference' for ref in references):
            raise ValueError('首尾帧和续写参考只能用于视频生成。')
        return
    if keyframes:
        validate_keyframes(spec, rules, keyframes, has_reference=any(ref.asset.kind in {'image', 'video'} for ref in transmitted))
    params = spec.parameters
    if params.seedance is not None and rules.profile != 'seedance-2.6':
        raise ProjectError('这些参数仅适用于火山方舟 Seedance 2.6。', 422, code='seedance_model')
    if rules.profile == 'seedance-2.6':
        options = params.seedance or SeedanceOptions()
        remote = [item.role for item in options.arkMedia]
        if params.videoMode == 'first_frame':
            slots = ['first_frame' if ref.role == 'reference' else ref.role
                     for ref in transmitted if ref.asset.kind == 'image'] + remote
            if (set(slots) - {'first_frame', 'last_frame'} or len(slots) != len(set(slots))
                    or submitting and 'last_frame' in slots and 'first_frame' not in slots):
                raise ProjectError('首尾帧模式需要一张首帧，可额外指定一张尾帧。', 422, code='seedance_frames')
        elif any(role in {'first_frame', 'last_frame'} for role in remote):
            raise ProjectError('首尾帧素材需要使用首尾帧模式。', 422, code='seedance_frames')
        for kind, maximum in [('image', rules.maxImages), ('video', rules.maxVideos), ('audio', rules.maxAudios)]:
            if kinds.count(kind) + remote.count('reference_' + kind) > maximum:
                raise ProjectError('本地与方舟参考合计最多 30 张图片、10 段视频、10 段音频。', 422, code='seedance_count')
        if params.aspectRatio and params.aspectRatio not in rules.aspectRatios:
            raise ProjectError('请选择 Seedance 2.6 支持的画幅比例。', 422, code='seedance_ratio')
        if options.taskType != 'auto' and (params.videoMode != 'reference' or
                submitting and not remote and not any(ref.asset.kind in {'image', 'video', 'audio'} for ref in transmitted)):
            raise ProjectError('请切换到素材参考模式并添加参考素材。', 422, code='seedance_reference')
        if submitting and options.taskType in {'edit', 'extend'}:
            minimum = 4 if options.taskType == 'edit' else 2
            if 'reference_video' not in remote and not any(ref.asset.kind == 'video' and (ref.metadata.durationSeconds or 0) >= minimum for ref in transmitted):
                raise ProjectError('编辑需要至少一段 4–30 秒的视频，延长需要至少一段 2–30 秒的视频。', 422, code='seedance_video')
        if params.dynamicRange:
            raise ProjectError('当前模型不支持所选的智能时长或产物选项。', 422, code='happywan_options')
    elif rules.profile == 'happywan':
        from opendirector.domain.providers.happywan import validate_intent
        validate_intent(params.model_dump(), [ref.asset.kind for ref in transmitted], submitting=submitting,
                        model=model.modelId, default=rules.videoCapabilities.defaultResolution if rules.videoCapabilities else '1080P')
    elif params.dynamicRange or params.autoDuration or params.outputFormat is not None or params.returnLastFrame:
        raise ProjectError('当前模型不支持所选的智能时长或产物选项。', 422, code='happywan_options')
    if rules.profile == 'minimax-h3-official':
        if model.modelId not in MINIMAX_MODELS:
            raise ValueError('当前官方协议不支持所选型号。')
        if params.aspectRatio is not None and params.aspectRatio not in rules.aspectRatios:
            raise ValueError('MiniMax-H3 不支持所选画幅比例。')
    audio_options = generate_audio_options({
        'published': None if rules.generateAudioOptions is None else list(rules.generateAudioOptions),
        'protocol': model.protocol,
    })
    if params.generateAudio not in audio_options:
        raise ValueError('当前视频适配器不支持关闭生成音频。')
    if params.videoMode == 'first_frame' and len({ref.referenceId for ref in references if ref.asset.kind == 'image' and ref.subjectRole is None}) > FRAME_IMAGE_LIMIT:
        raise ValueError(f'首尾帧模式最多连接 {FRAME_IMAGE_LIMIT} 个图片节点，请先断开多余连线。')
    if params.videoMode not in rules.videoModes:
        raise ValueError(f"当前模型不支持视频模式 {params.videoMode}；允许值：{', '.join(rules.videoModes)}。")
    if submitting and model.videoAdapter == 'fasth3_dual' and params.videoMode == 'first_frame':
        # Both anchors are the point of this adapter; a lone anchor or a
        # text-to-video request belongs to another adapter or mode. Auxiliary
        # media would otherwise be filtered to context_only without a word.
        if any(ref.asset.kind in {'audio', 'video'} for ref in references):
            raise ValueError('FastH3 首尾帧模式不接受音频或视频参考，请移除后再生成。')
        slots = {ref.role for ref in references if ref.asset.kind == 'image'}
        if slots != {'first_frame', 'last_frame'}:
            raise ValueError('FastH3 首尾帧需要同时提供首帧和尾帧，请补齐两个槽位后再生成。')
    if params.videoMode == 'continuation':
        continuation = [ref for ref in references if ref.role == 'continuation']
        if len(continuation) != 1 or continuation[0].asset.kind != 'video' or kinds.count('video') != 1:
            raise ValueError('视频续写需要且只能连接一个原视频。')
        if params.resolution != 'auto':
            raise ValueError('视频续写会沿用原视频尺寸，不能修改分辨率。')
    elif any(ref.role == 'continuation' for ref in references):
        raise ValueError('续写参考必须使用续写模式。')
    if params.videoMode == 'control':
        # FastH3 + ControlNet: one structure (depth) video fixes motion and layout; images give the look.
        control = [ref for ref in transmitted if ref.role == 'control']
        if len(control) != 1 or control[0].asset.kind != 'video' or kinds.count('video') != 1:
            raise ValueError('结构控制需要且只能连接一个控制视频（例如人物深度视频）。')
        if kinds.count('audio'):
            raise ValueError('结构控制模式不接受音频参考。')
        seconds = control[0].metadata.durationSeconds
        if seconds is None or not CONTROL_VIDEO_SECONDS[0] <= seconds <= CONTROL_VIDEO_SECONDS[1] + 0.05:
            low, high = CONTROL_VIDEO_SECONDS
            raise ValueError(f'控制视频需要 {low:g}–{high:g} 秒，生成时长与它一致。')
    elif any(ref.role == 'control' for ref in references):
        raise ValueError('控制视频必须使用结构控制模式。')
    if params.videoMode == 'first_frame' and (kinds.count('image') > (FRAME_IMAGE_LIMIT if rules.frameRoles and 'last_frame' in rules.frameRoles else 1) or any(kind in {'audio', 'video'} for kind in kinds)):
        raise ValueError('首帧模式最多只能连接一个图片参考和文本。')
    for role in ('first_frame', 'last_frame'):
        frames = [ref for ref in transmitted if ref.role == role]
        if len(frames) > 1 or any(ref.asset.kind != 'image' for ref in frames):
            raise ValueError('每个首尾帧槽位只能使用一张图片。')
        if role == 'last_frame' and any(ref.role == role for ref in references) and (not rules.frameRoles or role not in rules.frameRoles):
            raise ValueError('当前模型不支持尾帧。')
    if params.videoMode != 'first_frame' and any(ref.role in {'first_frame', 'last_frame'} for ref in references):
        raise ValueError('首帧参考必须使用首帧模式。')
    if kinds.count('audio') and not rules.audioReferenceStandalone and not (kinds.count('image') or kinds.count('video')):
        raise ValueError('音频参考必须同时连接图片或视频参考。')
    for kind in ('audio', 'video'):
        # The control video is the output's timeline, not a reference clip; its own limit applies above.
        seconds = [ref.metadata.durationSeconds for ref in transmitted if ref.asset.kind == kind and ref.role != 'control']
        minimum = 2 if kind == 'audio' or rules.profile == 'minimax-h3-official' else 0
        minimum = rules.referenceMediaMinSeconds if rules.referenceMediaMinSeconds is not None else minimum
        maximum = rules.referenceMediaSeconds if rules.referenceMediaSeconds is not None else REFERENCE_MEDIA_SECONDS
        if any(value is None or value < minimum or value <= 0 for value in seconds) or sum(seconds) > maximum:
            label = '视频' if kind == 'video' else '音频'
            if rules.profile == 'happywan':
                raise ProjectError('HappyWan 参考视频和音频每段须为 2–45 秒，同类素材总时长最多 45 秒。', 422, code='happywan_duration')
            if rules.profile == higgsfield.MUSE_PROFILE:
                raise higgsfield.muse_duration_error()
            if rules.referenceMediaSeconds is not None:
                raise ProjectError('参考视频和音频每段须为 2–30 秒，同类素材总时长不能超过 30 秒。', 422, code='higgsfield_duration')
            raise ValueError(f'{label}参考的时长必须已知，且总时长不能超过 {REFERENCE_MEDIA_SECONDS} 秒。')
    if rules.profile == 'fasth3-omni' and sum(ref.asset.kind in {'image', 'video', 'audio'} and ref.referenceId != guide_id
            for ref in references if ref.transmission != 'context_only') > FASTH3_MEDIA_REFERENCE_LIMIT:
        raise ValueError(f'FastH3 最多支持 {FASTH3_MEDIA_REFERENCE_LIMIT} 个媒体参考。')
    if params.resolution != 'auto':
        choices = rules.referenceImageResolutions if params.videoMode == 'reference' and 'image' in kinds and rules.referenceImageResolutions is not None else rules.outputResolutions
        if params.resolution not in choices:
            raise ValueError('当前参考模式不支持该输出分辨率。')
    caps = rules.videoCapabilities
    if caps and params.durationSeconds is not None and params.videoMode != 'control':
        choices = [output for output in caps.outputs if params.resolution == 'auto' or output.resolution == params.resolution]
        if not any(duration_matches(params.durationSeconds, output.durations, rules.fractionalDuration) for output in choices):
            raise ValueError('当前时长与分辨率组合不受支持。')
