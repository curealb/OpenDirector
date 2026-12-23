"""Editable output contracts. A declaration is data, never executable provider code."""
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from opendirector.domain.projects import ProjectError
from opendirector.domain.rule_facts import duration_matches
from opendirector.domain.providers.minimax_models import MINIMAX_MODELS, minimax_capabilities
from opendirector.domain.providers.kling_models import kling_capabilities
from opendirector.domain.providers.bigmodel_video import cogvideo_capabilities, validate_cogvideo_outputs
from opendirector.domain.providers.higgsfield import magi2_capabilities, validate_outputs as validate_magi2_outputs
from opendirector.domain.providers import higgsfield, opendev_magi, openrouter, runninghub_models

VideoAdapter = Literal['auto', 'fasth3', 'fasth3_dual', 'minimax_h3', 'standard']
Second = Annotated[StrictInt, Field(ge=1, le=60)]
H3_STANDARD_VIDEO_SECONDS = (4, 15)
FASTH3_LONG_VIDEO_MAX_SECONDS = 30


class VideoOutput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    resolution: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,23}$', description='Requested output resolution.')
    durations: list[Second] = Field(min_length=1, max_length=60, description='Supported output durations in seconds.')
    width: Annotated[StrictInt, Field(ge=64, le=8192)] | None = Field(default=None, description='Width in pixels.')
    height: Annotated[StrictInt, Field(ge=64, le=8192)] | None = Field(default=None, description='Height in pixels.')

    @model_validator(mode='after')
    def normalize(self):
        self.resolution = self.resolution.upper()
        if self.resolution in {'AUTO', '自动'}:
            raise ValueError('自动是保留选项，不能作为输出规格。')
        if (self.width is None) != (self.height is None) or self.width is not None and self.width < self.height:
            raise ValueError('尺寸须同时填写横屏宽高，且宽不小于高。')
        self.durations = sorted(set(self.durations))
        return self


class VideoCapabilities(BaseModel):
    model_config = ConfigDict(extra='forbid')
    outputs: list[VideoOutput] = Field(min_length=1, max_length=20, description='Supported output resolution and duration combinations.')
    defaultResolution: str = Field(default='auto', description='Default output resolution or auto.')
    defaultDuration: Second = Field(default=5, description='Default output duration in seconds.')
    dimensionStep: Literal[1, 2, 8, 16, 32, 64] = Field(default=2, description='Required pixel alignment of output dimensions.')

    timelineGuides: bool = Field(default=False, strict=True, exclude_if=lambda value: not value,
        description='Whether this deployed FastH3 endpoint accepts native timeline guide uploads.')

    @model_validator(mode='after')
    def defaults_exist(self):
        labels = [item.resolution for item in self.outputs]
        if len(labels) != len(set(labels)):
            raise ValueError('分辨率不能重复。')
        self.defaultResolution = 'auto' if self.defaultResolution.lower() == 'auto' else self.defaultResolution.upper()
        matching = [item for item in self.outputs if self.defaultResolution in {'auto', item.resolution}]
        if not matching or not any(self.defaultDuration in item.durations for item in matching):
            raise ValueError('默认分辨率和时长必须属于已声明的输出规格。')
        if any(item.width is not None and (item.width % self.dimensionStep or item.height % self.dimensionStep)
               for item in self.outputs):
            raise ValueError('输出宽高须符合像素对齐步长。')
        return self


SEEDANCE_20 = re.compile(r'doubao-seedance-2[.-]0(?:[.-](mini|fast))?(?:[.-]\d{6})?')
SEEDANCE_25 = re.compile(r'doubao-seedance-2[.-]5(?:[.-](flash))?(?:[.-]\d{6})?')


def seedance_20_variant(model):
    """Ark's Seedance 2.0 ids: the full model, mini and fast, with an optional date suffix."""
    match = SEEDANCE_20.fullmatch(model.rsplit('/', 1)[-1].lower())
    return None if match is None else (match.group(1) or 'full')


def seedance_25_variant(model):
    """Ark IDs and the observed full-model gateway alias; preserve wire model IDs."""
    name = model.rsplit('/', 1)[-1].lower()
    if name == 'bytedance-seedance-2.5':
        return 'full'
    match = SEEDANCE_25.fullmatch(name)
    return None if match is None else (match.group(1) or 'full')


def preset_capabilities(profile, model=''):
    if profile == higgsfield.MUSE_PROFILE:
        return higgsfield.muse_capabilities()
    if profile == higgsfield.KLING_PROFILE:
        return higgsfield.kling_capabilities()
    if profile == openrouter.VIDEO_PROFILE:
        return openrouter.video_capabilities(model)
    if profile in {'higgsfield-magi-2', opendev_magi.PROFILE, opendev_magi.SAND_PROFILE}:
        return magi2_capabilities()
    if profile == 'bigmodel-cogvideox-3':
        return cogvideo_capabilities(model)
    if profile == 'happywan':
        from opendirector.domain.providers.happywan import capabilities
        return capabilities(model)
    if profile == 'runninghub':
        return runninghub_models.capabilities()
    if profile == 'kling-official':
        return kling_capabilities(model)
    if profile in {'fasth3-omni', 'vllm-omni-h3', 'comfyui-h3'}:
        minimum, maximum = H3_STANDARD_VIDEO_SECONDS
        return {'outputs': [{'resolution': label, 'durations': list(range(minimum, maximum + 1)), 'width': width, 'height': height}
                            for label, width, height in [('480P', 832, 480), ('768P', 1344, 768)]],
                'defaultResolution': 'auto', 'defaultDuration': 5, 'dimensionStep': 32}
    if profile == 'minimax-h3-official':
        return {'outputs': [{'resolution': label, 'durations': list(range(4, 16))} for label in ['768P', '2K']],
                'defaultResolution': '768P', 'defaultDuration': 5, 'dimensionStep': 2}
    if profile == 'seedance-2.0':
        # mini and fast stop at 720P; the full model adds 1080P and 4K.
        labels = ['480P', '720P'] if seedance_20_variant(model) in {'mini', 'fast'} else ['480P', '720P', '1080P', '4K']
        return {'outputs': [{'resolution': label, 'durations': list(range(4, 16))} for label in labels],
                'defaultResolution': 'auto', 'defaultDuration': 5, 'dimensionStep': 2}
    if profile == 'seedance-2.6':
        return {'outputs': [{'resolution': label, 'durations': list(range(4, 31))}
                            for label in ['720P', '1080P', '4K']],
                'defaultResolution': '720P', 'defaultDuration': 5, 'dimensionStep': 2}
    if profile == 'seedance-2.5':
        # flash stops at 720P; the full model adds 1080P and 4K. Both reach 30 s.
        labels = ['480P', '720P'] if seedance_25_variant(model) == 'flash' else ['480P', '720P', '1080P', '4K']
        return {'outputs': [{'resolution': label, 'durations': list(range(4, 31))} for label in labels],
                'defaultResolution': 'auto', 'defaultDuration': 5, 'dimensionStep': 2}
    return None


def supports_h3_segments(profile, timeline_guides=False):
    return profile == 'vllm-omni-h3' or (profile == 'fasth3-omni' and timeline_guides is True)


def unsupported_h3_segment():
    return ProjectError('当前部署不支持 H3 分段导帧，或未选择参考模式。', 422, code='h3_timeline_guides_unsupported')


def mixed_h3_guide_error():
    return ProjectError('H3 分段视频导帧不能与单独的关键帧同时使用。', 422, code='h3_timeline_guides_mixed')


def timeline_guides_deployment_error():
    return ProjectError('导帧能力配置仅适用于已适配的自部署 FastH3 视频接口。', 422, code='h3_timeline_guides_deployment')


def capability_fields(config, rules):
    capabilities = config.get('videoCapabilities') or preset_capabilities(rules['profile'], config['modelId'])
    if rules['profile'] == 'seedance-2.6':
        capabilities = preset_capabilities(rules['profile'], config['modelId'])
    if capabilities and capabilities.get('timelineGuides') and rules['profile'] != 'fasth3-omni':
        raise timeline_guides_deployment_error()
    if rules['profile'] == 'minimax-h3-official' and config['modelId'] in MINIMAX_MODELS:
        native = minimax_capabilities(config['modelId'])
        if config.get('videoCapabilities'):
            allowed = {item['resolution']: item['durations'] for item in native['outputs']}
            if any(item['resolution'] not in allowed or any(second not in allowed[item['resolution']] for second in item['durations'])
                   for item in capabilities['outputs']):
                raise ProjectError('输出规格超出所选 MiniMax 型号支持的范围。')
        else:
            capabilities = native
    if rules['profile'] == openrouter.VIDEO_PROFILE:
        openrouter.validate_video_outputs(capabilities)
    if rules['profile'] == 'bigmodel-cogvideox-3':
        validate_cogvideo_outputs(capabilities)
    if rules['profile'] == 'kling-official':
        validate_kling_outputs(capabilities, config['modelId'])
    if rules['profile'] in (higgsfield.KLING_PROFILE, higgsfield.MUSE_PROFILE):
        higgsfield.validate_outputs(capabilities, config['modelId'])
    if rules['profile'] in {'higgsfield-magi-2', opendev_magi.PROFILE, opendev_magi.SAND_PROFILE}:
        validate_magi2_outputs(capabilities)
    if rules['profile'] in {'vllm-omni-h3', 'fasth3-omni', 'comfyui-h3'}:
        rules['fractionalDuration'] = True
    rules['videoCapabilities'] = capabilities
    rules['outputResolutions'] = [item['resolution'] for item in capabilities['outputs']] if capabilities else []
    return rules


def validate_kling_outputs(capabilities, model_id='kling-4.0'):
    native = kling_capabilities(model_id)
    allowed = {item['resolution']: item['durations'] for item in native['outputs']}
    if any(item['resolution'] not in allowed or any(second not in allowed[item['resolution']] for second in item['durations'])
           or item.get('width') is not None or item.get('height') is not None for item in capabilities['outputs']):
        raise ProjectError('可灵输出规格无效，请选择所选型号支持的分辨率和整数时长。', 422, code='kling_output')


def check_video_config(kind, protocol, adapter, capabilities, model_id=None):
    if adapter not in {'auto', 'fasth3', 'fasth3_dual', 'minimax_h3', 'standard'}:
        raise ProjectError('无效的视频适配方式。')
    if kind != 'video' and (adapter != 'auto' or capabilities is not None):
        raise ProjectError('输出能力配置仅适用于视频模型。')
    if protocol == 'vllm_omni_segmentation' and (adapter != 'auto' or capabilities is not None):
        raise ProjectError('视觉分割接口不支持视频生成输出规格。')
    if protocol == 'vllm_omni_depth' and (adapter != 'auto' or capabilities is not None):
        raise ProjectError('视频深度接口不支持视频生成输出规格。')
    if protocol == 'vllm_omni_bodies' and (adapter != 'auto' or capabilities is not None):
        raise ProjectError('三维人体接口不支持视频生成输出规格。')
    if adapter != 'auto' and protocol != 'vllm_omni':
        raise ProjectError('所选视频适配方式需要 /videos 接口协议。')
    if capabilities is not None:
        try:
            capabilities = VideoCapabilities.model_validate(capabilities).model_dump(exclude_none=True)
        except ValueError:
            raise ProjectError('视频输出规格无效，请检查分辨率、尺寸、时长和默认值。') from None
        if capabilities.get('timelineGuides') and (protocol != 'vllm_omni' or adapter not in {'auto', 'fasth3', 'fasth3_dual'}):
            raise timeline_guides_deployment_error()
        if protocol == openrouter.PROTOCOL:
            openrouter.validate_video_outputs(capabilities)
            return capabilities
        if protocol == 'bigmodel_video':
            validate_cogvideo_outputs(capabilities)
            return capabilities
        if protocol == 'higgsfield_open':
            higgsfield.validate_outputs(capabilities, model_id)
            return capabilities
        if protocol in {opendev_magi.PROTOCOL, opendev_magi.SAND_PROTOCOL}:
            validate_magi2_outputs(capabilities)
            return capabilities
        if protocol == 'happywan_video':
            from opendirector.domain.providers.happywan import validate_outputs
            validate_outputs(capabilities, model_id)
            return capabilities
        if protocol == 'runninghub':
            if capabilities != runninghub_models.capabilities():
                raise runninghub_models.output_error()
            return capabilities
        if protocol == 'kling_video':
            validate_kling_outputs(capabilities, model_id or 'kling-4.0')
            return capabilities
        if protocol == 'minimax_video_v2':
            if any(item['resolution'].upper() not in {'480P', '768P', '2K'} or
                   any(second not in range(4, 16) for second in item['durations']) or
                   item.get('width') is not None or item.get('height') is not None for item in capabilities['outputs']):
                raise ProjectError('MiniMax-H3 官方接口支持 480P、768P、2K 和 4—15 秒，具体取决于型号，不接受自定义像素尺寸。')
            return capabilities
        if adapter in {'fasth3', 'fasth3_dual', 'minimax_h3'}:
            minimum, maximum = H3_STANDARD_VIDEO_SECONDS
            if adapter == 'fasth3':
                maximum = FASTH3_LONG_VIDEO_MAX_SECONDS
            if any(not minimum <= second <= maximum for item in capabilities['outputs'] for second in item['durations']):
                raise ProjectError(f'当前 H3 适配的输出时长须为 {minimum}–{maximum} 秒。', 422,
                                   code='fasth3_duration' if adapter == 'fasth3' else 'h3_duration')
            if capabilities['dimensionStep'] != 32:
                raise ProjectError('H3 输出宽高必须按 32 像素对齐（像素对齐步长须为 32）。')
        # The /videos resolver needs explicit pixels, except for the two H3 buckets
        # it derives itself; saving an unusable declaration would only fail later.
        derived = {'480P', '768P'} if adapter in {'fasth3', 'fasth3_dual', 'minimax_h3'} else set()
        if any(item.get('width') is None and item['resolution'] not in derived for item in capabilities['outputs']):
            raise ProjectError('该适配方式需要为每个输出规格填写像素宽高（H3 的 480P、768P 可按档位推算）。')
    return capabilities


def validate_video_duration(config, seconds, resolution=None):
    from opendirector.domain.input_rules import input_rules
    rules = input_rules(config)
    if config.get('protocol') == 'vllm_omni' and not rules.get('fractionalDuration', False) and not float(seconds).is_integer():
        raise ProjectError('当前模型的分辨率与时长组合不受支持，请重新选择；未提交生成。')
    capabilities = rules.get('videoCapabilities')
    if capabilities:
        choices = [item for item in capabilities['outputs']
                   if not resolution or resolution in {'auto', '自动'} or item['resolution'] == resolution.upper()]
        if not any(duration_matches(seconds, item['durations'], rules.get('fractionalDuration', False)) for item in choices):
            raise ProjectError('当前模型的分辨率与时长组合不受支持，请重新选择；未提交生成。')
