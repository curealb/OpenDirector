"""Preserve OpenDirector's model configuration and capability vocabulary."""
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator

from opendirector.domain.providers.capabilities import AgentInputModality, agent_input_modalities
from opendirector.domain.providers.video_capabilities import VideoCapabilities as ExistingVideoCapabilities
from opendirector.domain.providers.video_capabilities import VideoAdapter, check_video_config
from opendirector.domain.projects import ProjectError
from opendirector.domain.rule_facts import SERVICE_VOICE_PATTERN
from .base import Contract, Digest
from .harness_sources import HARNESS_CAPABILITIES, HARNESS_PROTOCOL, harness_config, harness_runtime

ModelKind = Literal['agent', 'image', 'video', 'audio', 'vision']
Protocol = Literal['openai', 'volcengine', 'openrouter', 'higgsfield_open', 'opendev_magi', 'sandai_magi', 'bigmodel_video', 'happywan_video', 'bailian_image', 'bailian_audio', 'kling_video', 'runninghub', 'minimax_video_v2', 'vllm_omni', 'vllm_omni_segmentation', 'vllm_omni_music', 'vllm_omni_depth', 'vllm_omni_score', 'vllm_omni_bodies', 'vllm_omni_asr', 'comfyui', 'harness_cli']
VideoMode = Literal['first_frame', 'reference', 'continuation', 'control', 'edit', 'extend']
ImageQuality = Literal['auto', 'low', 'medium', 'high']
Count = Annotated[int, Field(strict=True, ge=0)]


class VideoCapabilities(ExistingVideoCapabilities):
    # Reuse the existing validation and preset semantics, with output defaults
    # explicit in the generated response schema.
    model_config = {**Contract.model_config, 'frozen': False}


class ImageOutput(Contract):
    aspectRatio: str = Field(pattern=r'^(?:auto|[1-9]\d?:[1-9]\d?)$', description='Output width-to-height ratio.')
    size: str = Field(pattern=r'^(?:auto|2K|[1-9]\d{2,3}x[1-9]\d{2,3})$', description='Supported image dimensions, size preset, or auto when the provider chooses dimensions.')


class VoiceLibraryCapabilities(Contract):
    provider: Literal['vllm_omni', 'moss', 'minimax', 'zhipu', 'seed'] = Field(description='Voice registry protocol.')
    connectionId: str = Field(min_length=1, max_length=200, description='Opaque service, endpoint and account identity.')
    autoRecordingId: bool = Field(default=False, exclude_if=lambda value: not value,
        description='Allows an editable local recording ID when consent is omitted.')
    legacyConnectionId: str | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Exact id released before the KDF change, for keyless connections only; older selections may carry it.')
    requiresTranscript: bool = Field(description='Registered voice must have a reference transcript.')
    acceptsTranscript: bool = Field(default=False, description='Registry stores an optional reference transcript when one is supplied.')
    requiresReferenceAudio: bool = Field(description='Registered voice must have actual reference audio.')
    supportsUploadedVoices: bool = Field(default=True, description='Selected model checkpoint accepts uploaded registry voices.')
    referenceEmbeddingDimension: int | None = Field(default=None, ge=1, le=65536,
        description='Accepted registered reference embedding dimension; null requires actual reference audio when required.')
    canDelete: bool = Field(description='Provider supports uploaded voice deletion.')
    maxBytes: int = Field(ge=1, description='Maximum audio sample bytes.')
    formats: tuple[str, ...] = Field(description='Supported recording file extensions.')
    minSeconds: float | None = Field(description='Minimum recording duration, if documented.')
    maxSeconds: float | None = Field(description='Maximum recording duration, if documented.')


class ReferenceImageEdges(Contract):
    """Pixel range a service accepts for each reference image edge."""
    min: Annotated[int, Field(strict=True, ge=1, le=100000)] = Field(description='Smallest accepted reference image edge in pixels.')
    max: Annotated[int, Field(strict=True, ge=1, le=100000)] = Field(description='Largest accepted reference image edge in pixels.')

    @model_validator(mode='after')
    def ordered(self):
        if self.min > self.max:
            raise ValueError('Reference image edge range is inverted')
        return self


class InputRules(Contract):
    fractionalDuration: bool = Field(default=False, exclude_if=lambda value: not value, description="Accept fractional video seconds within each output duration range.")
    profile: str = Field(min_length=1, max_length=100, description='Model capability profile.')
    voiceLibrary: VoiceLibraryCapabilities | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Supported voice registry and adapter requirements; omitted for unsupported models.')
    maxPromptCharacters: Annotated[int, Field(strict=True, ge=1)] | None = Field(
        default=None, exclude_if=lambda value: value is None, description='Maximum characters in the final prompt including text references.')
    voiceRequired: bool | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Whether speech generation requires an explicit service voice ID.')
    defaultVoice: str | None = Field(default=None, exclude_if=lambda value: value is None,
        pattern=SERVICE_VOICE_PATTERN, description='Service voice ID applied when a required selection is still empty.')
    referencesAllowed: bool | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Whether references may be attached, including context-only references.')
    allowedKinds: tuple[Literal['text', 'image', 'video', 'audio'], ...] = Field(description='Accepted reference media kinds.')
    maxImages: Count = Field(description='Maximum reference image count.')
    maxVideos: Count = Field(description='Maximum reference video count.')
    maxAudios: Count = Field(description='Maximum reference audio count.')
    maxKeyframes: Count = Field(default=0, exclude_if=lambda value: not value,
        description='Maximum pictures that can be pinned at chosen moments of a generated video; omitted when unsupported.')
    imageBytes: Count = Field(description='Maximum bytes per reference image.')
    videoBytes: Count = Field(description='Maximum bytes per reference video.')
    audioBytes: Count | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Maximum bytes per reference audio; omitted preserves the existing request budget.')
    referenceMediaMinSeconds: float | None = Field(default=None, ge=0, exclude_if=lambda value: value is None,
        description='Minimum duration of each reference video or audio clip.')
    referenceMediaSeconds: float | None = Field(default=None, gt=0, exclude_if=lambda value: value is None,
        description='Maximum total reference duration, applied separately to video and audio.')
    requestBytes: Count = Field(description='Maximum aggregate reference bytes per request.')
    videoModes: tuple[VideoMode, ...] = Field(description='Supported video generation modes.')
    imageOutputs: tuple[ImageOutput, ...] = Field(default=(), description='Supported image aspect ratios and sizes.')
    imageQualities: tuple[ImageQuality, ...] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Supported image rendering qualities; omitted for models without quality control.')
    outputResolutions: tuple[str, ...] = Field(default=(), description='Supported output resolution values.')
    referenceImageResolutions: tuple[str, ...] | None = Field(default=None, description='Supported reference image resolution values.')
    referenceImageEdges: ReferenceImageEdges | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Accepted reference image edge range; images outside it are scaled down before transmission.')
    videoCapabilities: VideoCapabilities | None = Field(default=None, description='Supported video generation capabilities.')

    aspectRatiosByResolution: dict[str, tuple[str, ...]] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Replaces aspectRatios for the effective resolution. Auto uses the model default.')
    frameAspectRatiosByResolution: dict[str, tuple[str, ...]] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Overrides aspectRatiosByResolution when a first or last frame is supplied.')
    aspectRatios: tuple[str, ...] | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Supported explicit video output aspect ratios; unset uses existing protocol rules.')
    frameRoles: tuple[Literal['first_frame', 'last_frame'], ...] | None = Field(
        default=None, exclude_if=lambda value: value is None, description='Supported explicit image frame slots.')
    audioReferenceStandalone: bool | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Whether audio-only references are supported.')
    audioTasks: tuple[Literal['text2audio', 'reference', 'separation', 'dubbing'], ...] = Field(
        default=(), exclude_if=lambda value: not value,
        description='Audio operations accepted in unified mode; empty keeps text reading only.')
    outputFormats: tuple[Literal['mp3', 'wav'], ...] = Field(
        default=(), exclude_if=lambda value: not value,
        description='Accepted audio container formats in unified mode.')
    sampleRates: tuple[int, ...] = Field(
        default=(), exclude_if=lambda value: not value,
        description='Accepted audio sample rates in unified mode.')

    generateAudioOptions: tuple[Annotated[bool, Field(strict=True)], ...] | None = Field(
        default=None, min_length=1, max_length=2, exclude_if=lambda value: value is None,
        description='Allowed generateAudio values; omitted in legacy execution snapshots.')

    @model_validator(mode='after')
    def consistent(self):
        from .base import unique
        for name in ('allowedKinds', 'videoModes', 'outputResolutions'):
            unique(getattr(self, name), name)
        if self.videoCapabilities:
            labels = {item.resolution for item in self.videoCapabilities.outputs}
            if set(self.outputResolutions) != labels:
                raise ValueError('Output resolutions must match declared video capabilities')
        if self.referenceImageResolutions is not None and not set(self.referenceImageResolutions) <= set(self.outputResolutions):
            raise ValueError('Reference resolutions must be supported output resolutions')
        return self


STORAGE_KEYS = ('accessKey', 'secretKey', 'bucket', 'region')


def storage_ready(storage: dict | None) -> bool:
    return all((storage or {}).get(key) for key in STORAGE_KEYS)


class ModelStorage(Contract):
    accessKey: str = Field(default='', max_length=512, description='Object-storage access key ID; blank keeps the stored one.')
    secretKey: str = Field(default='', max_length=512, description='Object-storage secret access key; blank keeps the stored one.')
    bucket: str = Field(default='', max_length=200, description='Bucket the provider may read generated media from.')
    region: str = Field(default='', max_length=100, description='Object-storage region of that bucket.')


class ModelStoragePublic(Contract):
    bucket: str | None = Field(default=None, description='Stored bucket, or null when no account is configured.')
    region: str | None = Field(default=None, description='Stored region, or null when no account is configured.')
    configured: bool = Field(description='Whether the provider account can publish media for remote fetch.')


class ModelConnection(Contract):
    kind: ModelKind = Field(description='Business object or media type.')
    url: str = Field(min_length=1, max_length=2048, description='Provider API base URL.')
    modelId: str = Field(min_length=1, max_length=200, description='Provider-native model identifier.')
    connectionType: Literal['api', 'self_hosted', 'harness'] = Field(description='Hosted, local, or native Harness connection type.')
    protocol: Protocol = Field(description='Provider wire protocol.')
    authMode: Literal['none', 'bearer'] = Field(description='Authentication mode for the provider connection.')
    proxyMode: Literal['system', 'direct'] = Field(default='system', description='Use the system proxy or connect directly to the model service.')
    inputModalities: tuple[AgentInputModality, ...] | None = Field(default=None, description='Supported model input media kinds.')
    videoAdapter: VideoAdapter = Field(default='auto', description='Provider-specific video adapter.')
    videoCapabilities: VideoCapabilities | None = Field(default=None, description='Supported video generation capabilities.')

    @field_validator('url')
    @classmethod
    def service_url(cls, value):
        value = value.strip()
        if harness_runtime(value) in HARNESS_CAPABILITIES:
            return value
        try:
            parsed = urlsplit(value)
            valid = (parsed.scheme in {'http', 'https'} and parsed.hostname and not parsed.username
                     and not parsed.password and not parsed.query and not parsed.fragment)
            parsed.port
        except ValueError:
            valid = False
        if not valid or any(char.isspace() for char in value):
            raise ValueError('Invalid service base URL')
        return value

    @field_validator('modelId')
    @classmethod
    def model_name(cls, value):
        if not value.strip() or any(ord(char) < 32 for char in value):
            raise ValueError('Invalid remote model ID')
        return value.strip()

    @model_validator(mode='after')
    def connection(self):
        runtime = harness_runtime(self.url)
        if self.protocol == HARNESS_PROTOCOL or self.connectionType == 'harness' or runtime:
            if (self.kind not in HARNESS_CAPABILITIES.get(runtime, ()) or self.protocol != HARNESS_PROTOCOL
                    or self.connectionType != 'harness' or self.authMode != 'none' or self.videoAdapter != 'auto'
                    or self.videoCapabilities is not None or self.modelId != harness_config(runtime, self.kind)['modelId']):
                raise ValueError('Invalid Harness generation source')
            return self
        allowed = {'agent': {'openai'}, 'image': {'openai', 'volcengine', 'openrouter', 'bailian_image', 'vllm_omni_segmentation', 'comfyui'},
                   'video': {'openrouter', 'higgsfield_open', 'opendev_magi', 'sandai_magi', 'bigmodel_video', 'happywan_video', 'kling_video', 'runninghub', 'minimax_video_v2', 'vllm_omni', 'volcengine', 'vllm_omni_segmentation', 'vllm_omni_depth', 'vllm_omni_bodies', 'comfyui'},
                   'audio': {'openai', 'volcengine', 'bailian_audio', 'vllm_omni_music', 'vllm_omni_score'}, 'vision': {'vllm_omni'}}
        if self.protocol not in allowed[self.kind]:
            raise ValueError('Protocol is incompatible with model category')
        try:
            agent_input_modalities(self.kind, self.inputModalities)
            check_video_config(self.kind, self.protocol, self.videoAdapter,
                               self.videoCapabilities.model_dump(exclude_none=True) if self.videoCapabilities else None, self.modelId)
        except ProjectError as error:
            raise ValueError(str(error)) from None
        return self


class CapabilityDeclaration(Contract):
    status: Literal['available', 'unavailable', 'unknown'] = Field(description='Support decision excluding execution state.')
    reasonCode: str = Field(description='Localizable declaration decision.')
    checkedAt: int | None = Field(description='Completion time in Unix milliseconds.')
    expiresAt: int | None = Field(description='Declaration expiry in Unix milliseconds.')


class CapabilityExecution(Contract):
    state: Literal['unpaused', 'paused', 'unknown'] = Field(description='Observed execution pause state.')
    scope: Literal['deployment', 'worker'] | None = Field(description='Scope proved by the service observation.')
    checkedAt: int | None = Field(description='Observation receipt time in Unix milliseconds.')
    expiresAt: int | None = Field(description='Execution observation expiry in Unix milliseconds.')


class CapabilityInputDetail(Contract):
    name: str = Field(description='Canonical input role or parameter name.')
    support: Literal['supported', 'unsupported', 'unknown'] = Field(description='Explicit fact, with omission kept unknown.')
    source: Literal['service', 'application'] = Field(default='service', description='Owner of this restriction.')
    minCount: int | None = Field(default=None, description='Minimum transmitted inputs of this role.')
    maxCount: int | None = Field(default=None, description='Maximum transmitted inputs of this role.')
    values: tuple[str | int | float | bool, ...] | None = Field(default=None, description='Explicit allowed parameter values.')
    min: float | None = Field(default=None, description='Inclusive parameter lower bound.')
    max: float | None = Field(default=None, description='Inclusive parameter upper bound.')
    multipleOf: float | None = Field(default=None, description='Parameter step from zero.')


class OperationAvailability(Contract):
    operation: str = Field(description='Canonical remote operation identifier.')
    profile: str = Field(description='Input and output mode used by the configured adapter.')
    method: str = Field(description='Actual HTTP method used for submission.')
    path: str = Field(description='Actual HTTP submission path.')
    output: str = Field(description='Output modality consumed by the adapter.')
    status: Literal['available', 'unavailable', 'unknown'] = Field(description='Current evidence for this exact request.')
    reasonCode: str = Field(description='Stable, localizable decision reason.')
    checkedAt: int | None = Field(description='Observation completion time in Unix milliseconds.')
    expiresAt: int | None = Field(description='Decision expiry in Unix milliseconds; recompute after expiry.')
    declaration: CapabilityDeclaration | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Request support independently expires from the short execution observation.')
    execution: CapabilityExecution | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Short-lived execution observation, separate from declared support.')
    inputDetails: tuple[CapabilityInputDetail, ...] = Field(default=(),
        description='Known role and parameter facts for the actual request route; no saved configuration changes.')


class ModelAvailability(Contract):
    configId: UUID | None = Field(description='Saved model identity; null for an unsaved draft.')
    modelId: str = Field(description='Exact remote model identifier requested.')
    identity: str = Field(description='Opaque identity of the checked connection and model.')
    autoCheck: bool = Field(description='Effective service automatic-check preference.')
    status: Literal['available', 'unavailable', 'unknown'] = Field(description='Summary across the configured adapter operations.')
    reasonCode: str = Field(description='Stable, localizable summary reason.')
    checkedAt: int | None = Field(description='Observation completion time in Unix milliseconds.')
    expiresAt: int | None = Field(description='Earliest operation expiry in Unix milliseconds.')
    revision: str = Field(description='Projection version; changes on observations, identity changes and expiration.')
    operations: tuple[OperationAvailability, ...] = Field(description='Exact operations consumed by the configured adapter.')


class AvailabilityCatalog(Contract):
    revision: str = Field(description='Version of the complete observation projection.')
    models: tuple[ModelAvailability, ...] = Field(description='Current saved model observations; reading does not query providers.')


class ModelConfigPublic(ModelConnection):
    """Application-level, never embedded in an editable project's credential data."""
    id: UUID = Field(description='Stable object ID.')
    providerId: UUID | None = Field(default=None, exclude=True, description='Shared provider connection ID.')
    inputRules: InputRules = Field(description='Verified model input limits and output choices.')
    capabilityAutoCheck: bool | None = Field(default=None, strict=True, exclude_if=lambda value: value is None,
        description='Service preference; omitted defaults to automatic for self-hosted connections.')
    storageReady: bool = Field(default=True, description='Whether object-storage credentials are complete for this connection.')
    availability: ModelAvailability | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Ephemeral observation, never persisted in project snapshots.')

    @classmethod
    def from_service(cls, config: dict, rules: InputRules) -> 'ModelConfigPublic':
        fields = set(cls.model_fields)
        storage = config.get('storage') or {}
        return cls.model_validate({key: value for key, value in config.items()
                                   if key not in {'apiKey', 'storage', 'nextLabsToken'} and key in fields}
                                  | {'inputRules': rules, 'storageReady': storage_ready(storage)})


class ModelConfigWrite(ModelConnection):
    """Only the model-settings write boundary accepts a credential."""
    apiKey: SecretStr | None = Field(default=None, max_length=8192, description='Provider credential; omitted from public model records.')
    capabilityAutoCheck: bool | None = Field(default=None, strict=True, exclude_if=lambda value: value is None,
        description='Service automatic-check override; omission preserves the existing preference.')

    nextLabsToken: SecretStr | None = Field(default=None, max_length=8192, description='NextLabs upload token; omission preserves it, an empty string removes it. Never included in public records.')

    @field_validator('apiKey', 'nextLabsToken')
    @classmethod
    def credential(cls, value):
        if value and any(ord(char) < 32 for char in value.get_secret_value()):
            raise ValueError('Invalid credential')
        return value


class ModelSnapshot(Contract):
    localEngine: str | None = Field(description="Local inference engine at acceptance.", default=None, exclude_if=lambda value: value is None, min_length=1, max_length=128)
    localRecipeId: str | None = Field(description="Local deployment recipe at acceptance.", default=None, exclude_if=lambda value: value is None, min_length=1, max_length=200)
    modelConfigId: UUID = Field(description='Model configuration ID from the model catalog or user model selections.')
    kind: ModelKind = Field(description='Business object or media type.')
    modelId: str = Field(min_length=1, max_length=200, description='Provider-native model identifier.')
    harnessModelId: str | None = Field(default=None, exclude_if=lambda value: value is None,
        min_length=1, max_length=200, description='Explicit CLI model or Harness default observed at job acceptance, when available.')
    harnessModelExplicit: bool = Field(default=False, exclude_if=lambda value: not value,
        description='Keep the requested Harness model through queueing and recovery.')
    harnessVerificationFingerprint: Digest | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Fingerprint of the verified Harness environment at job acceptance.')
    url: str = Field(min_length=1, max_length=2048, description='Provider API base URL.')
    protocol: Protocol = Field(description='Provider wire protocol.')
    connectionType: Literal['api', 'self_hosted', 'harness'] = Field(description='Hosted, local, or native Harness connection type.')
    proxyMode: Literal['system', 'direct'] = Field(default='system', exclude_if=lambda value: value == 'system', description='Network routing selected when the job was accepted.')
    inputModalities: tuple[AgentInputModality, ...] | None = Field(default=None, exclude_if=lambda value: value is None, description='Supported model input media kinds.')
    videoAdapter: VideoAdapter = Field(default='auto', description='Provider-specific video adapter.')
    inputRules: InputRules | None = Field(default=None, description='Verified model input limits and output choices.')

    @field_validator('url')
    @classmethod
    def service_url(cls, value):
        return ModelConnection.service_url(value)

    @field_validator('modelId', 'harnessModelId')
    @classmethod
    def model_name(cls, value):
        return ModelConnection.model_name(value) if value is not None else None

    @model_validator(mode='after')
    def connection(self):
        if self.harnessModelExplicit and self.harnessModelId is None:
            raise ValueError('Explicit Harness model selection requires a model ID')
        if self.protocol != HARNESS_PROTOCOL and (self.harnessModelId is not None or self.harnessVerificationFingerprint is not None):
            raise ValueError('Native model selection and verification require a Harness generation source')
        ModelConnection(kind=self.kind, url=self.url, modelId=self.modelId,
                        connectionType=self.connectionType, protocol=self.protocol,
                        authMode='none', videoAdapter=self.videoAdapter, inputModalities=self.inputModalities)
        return self
