"""Generation receipt identity and execution state, independent of adoption."""

from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer

from opendirector.domain.projects import ProjectError


FailureStage = Literal['prepare', 'submit', 'poll', 'download', 'check', 'save', 'adopt', 'cancel']


class ResultCheck(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: Literal['passed', 'failed'] = Field(description='Current operation lifecycle state.')
    facts: dict = Field(default_factory=dict, description='Observed technical validation facts.')
    message: str = Field(description='Human-readable issue description.')
    humanReviewRequired: bool = Field(default=True, description='Whether creative quality still requires human review.')


class VideoSaveLimit(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    limitBytes: int = Field(gt=0, description='Configured limit for saving a generated video, in bytes.')
    bytes: int = Field(gt=0, description='Known total size or the number of bytes received when the limit was exceeded.')
    sizeKind: Literal['total', 'received'] = Field(
        description='Whether bytes is the known total or only a lower bound on the total size.')


class GeneratedVideoTooLarge(ProjectError):
    def __init__(self, limit: int, size: int, size_kind: Literal['total', 'received']):
        self.video_save_limit = VideoSaveLimit(limitBytes=limit, bytes=size, sizeKind=size_kind)
        label = '已接收至少' if size_kind == 'received' else '文件大小'
        super().__init__(f'生成视频超限：{label} {size} 字节，上限 {limit} 字节。',
                         413, code='generated_video_size_limit')


class GenerationFailure(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)
    _optional_fields: ClassVar[frozenset[str]] = frozenset({'videoSaveLimit'})
    category: Literal['input', 'reference', 'authentication', 'permission', 'quota', 'rate_limit',
                      'temporary', 'submission_unknown', 'local', 'protocol', 'provider'] = Field(description='Stable failure category.')
    stage: FailureStage = Field(description='Execution stage where the failure occurred.')
    message: str = Field(max_length=500, description='Human-readable issue description.')
    suggestion: str = Field(max_length=500, description='Suggested action to resolve the failure.')
    providerCode: str | None = Field(default=None, max_length=160, description='Provider error code.')
    requestId: str | None = Field(default=None, max_length=200, description='Provider request ID.')
    httpStatus: int | None = Field(default=None, ge=100, le=599, description='Provider HTTP response status.')
    videoSaveLimit: VideoSaveLimit | None = Field(default=None, description='Generated video save-limit observation when available.')
    providerStatus: Literal['failed', 'cancelled', 'expired'] | None = Field(default=None, description='Provider terminal task status.')

    @model_serializer(mode='wrap')
    def preserve_optional_field_presence(self, serialize):
        data = serialize(self)
        for name in self._optional_fields - self.model_fields_set:
            data.pop(name, None)
        return data


class GenerationError(ProjectError):
    def __init__(self, details: GenerationFailure, status=502, message=None):
        super().__init__(message or f'{details.message} {details.suggestion} 不会自动重新提交。', status)
        self.details = details
