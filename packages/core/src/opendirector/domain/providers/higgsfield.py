"""Video operations and limits published by Higgsfield Open."""
from ..projects import ProjectError


BASE = 'https://api.higgsfield.ai'
MODEL = 'sand/magi-2'
PROFILE = 'higgsfield-magi-2'
KLING = 'kling-video/v4.5-preview'
KLING_PROFILE = 'higgsfield-kling-4.5-preview'
RATIOS = ('21:9', '16:9', '4:3', '1:1', '3:4', '9:16')
IMAGE_BYTES = 30 * 1024 * 1024 - 1
VIDEO_BYTES = 200 * 1024 * 1024
AUDIO_BYTES = 15 * 1024 * 1024
IMAGE_TYPES = frozenset({'image/jpeg', 'image/png', 'image/webp', 'image/gif'})


def validate_model(config):
    if (config['kind'] != 'video' or config['modelId'] not in (MODEL, KLING)
            or config['url'].rstrip('/') != BASE
            or config.get('connectionType', 'api') != 'api'
            or config.get('authMode', 'bearer') != 'bearer'):
        raise ProjectError('请选择 Higgsfield Open 支持的视频模型和官方 API 地址。', 422, code='higgsfield_model')


def magi2_capabilities():
    return {'outputs': [{'resolution': '1080P', 'durations': list(range(4, 31))}],
            'defaultResolution': '1080P', 'defaultDuration': 5, 'dimensionStep': 2}


def kling_capabilities():
    return {'outputs': [{'resolution': label, 'durations': list(range(3, 46))} for label in ('480P', '1080P')],
            'defaultResolution': '1080P', 'defaultDuration': 10, 'dimensionStep': 2}


def output_error(model):
    if model == KLING:
        return ProjectError('Kling 4.5 Preview 支持 480p 样片、1080p 正片和 3–45 秒整数时长。', 422, code='higgsfield_kling_output')
    return ProjectError('MAGI-2 支持 1080p 和 4–30 秒整数时长，请调整输出参数。', 422, code='higgsfield_output')


def validate_outputs(capabilities, model=MODEL):
    allowed = range(3, 46) if model == KLING else range(4, 31)
    resolutions = ('480P', '1080P') if model == KLING else ('1080P',)
    if any(item['resolution'] not in resolutions
           or any(second not in allowed for second in item['durations'])
           or item.get('width') is not None or item.get('height') is not None
           for item in capabilities['outputs']):
        raise output_error(model)


def operation(mode, has_images, model=MODEL):
    if model == KLING and mode != 'first_frame':
        raise ProjectError('Kling 4.5 Preview 仅支持文生视频和首尾帧。', 422, code='higgsfield_kling_mode')
    if mode == 'reference':
        return 'reference-to-video'
    if mode == 'first_frame':
        return 'image-to-video' if has_images else 'text-to-video'
    raise ProjectError('MAGI-2 支持首尾帧和参考素材模式。', 422, code='higgsfield_mode')


def parameters(config, intent, mode, has_images):
    validate_model(config)
    output = normalize_output(config, intent)
    route = operation(mode, has_images, config['modelId'])
    if config['modelId'] == KLING and has_images:
        output.pop('ratio')
    return {'operation': route, **output}


def normalize_output(config, intent):
    model = config['modelId']
    capabilities = config.get('videoCapabilities') or (kling_capabilities() if model == KLING else magi2_capabilities())
    validate_outputs(capabilities, model)
    seconds = intent.get('durationSeconds')
    if seconds is None:
        seconds = capabilities['defaultDuration']
    resolution = intent.get('resolution', 'auto')
    if resolution == 'auto':
        eligible = [item['resolution'] for item in capabilities['outputs'] if seconds in item['durations']]
        preferred = capabilities.get('defaultResolution')
        resolution = preferred if preferred in eligible else '1080P' if '1080P' in eligible else next(iter(eligible), None)
    if (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
            or not any(item['resolution'] == resolution and seconds in item['durations']
                       for item in capabilities['outputs'])):
        raise output_error(model)
    ratio = intent.get('aspectRatio') or '16:9'
    audio = intent.get('generateAudio', True)
    if model == KLING:
        if ratio not in RATIOS or audio is not True:
            raise ProjectError('请选择支持的画幅比例。Kling 4.5 Preview 不支持切换音频。', 422, code='higgsfield_kling_parameters')
        return {'duration': int(seconds), 'resolution': resolution, 'ratio': ratio, 'draft': resolution == '480P'}
    if ratio not in RATIOS or not isinstance(audio, bool):
        raise ProjectError('请选择 MAGI-2 支持的画幅比例和音频选项。', 422, code='higgsfield_parameters')
    return {'duration': int(seconds), 'resolution': resolution, 'ratio': ratio, 'generate_audio': audio}
