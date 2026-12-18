"""RunningHub's Kling 4.5 Preview standard video operations."""
from opendirector.domain.projects import ProjectError


MODEL = 'kling-v4.5-preview'
BASE = 'https://www.runninghub.cn/openapi/v2'
RATIOS = ('21:9', '16:9', '4:3', '1:1', '3:4', '9:16')
RESOLUTIONS = ('480P', '1080P')
DURATIONS = range(3, 46)
IMAGE_BYTES = 30 * 1024 * 1024
REQUEST_BYTES = 2 * (IMAGE_BYTES * 4 // 3) + 1024 * 1024
ENGLISH_LIMIT = 52000
OTHER_LIMIT = 22000
ROUTES = {'text': 'text-to-video', 'frames': 'image-to-video', 'draft': 'draft-to-video'}


def validate_model(config):
    if (config['kind'] != 'video' or config['modelId'] != MODEL or config['url'].rstrip('/') != BASE
            or config.get('connectionType', 'api') != 'api' or config.get('authMode', 'bearer') != 'bearer'):
        raise ProjectError('请选择 RunningHub 的可灵 4.5 Preview 及官方 API 地址。', 422, code='runninghub_model')


def capabilities():
    return {'outputs': [{'resolution': label, 'durations': list(DURATIONS)} for label in RESOLUTIONS],
            'defaultResolution': '1080P', 'defaultDuration': 5, 'dimensionStep': 2}


def output_error():
    return ProjectError('RunningHub 仅支持 480P 或 1080P，时长为 3 到 45 整秒。', 422, code='runninghub_output')


def validate_runninghub_prompt(prompt, has_images):
    english = sum(char.isascii() for char in prompt)
    weighted = english * OTHER_LIMIT + (len(prompt) - english) * ENGLISH_LIMIT
    if (not has_images and not prompt.strip()) or weighted > ENGLISH_LIMIT * OTHER_LIMIT:
        raise ProjectError('文生视频需填写提示词。英文最多 52000 字符，非英文最多 22000 字符，混合文本按比例计算。',
                           422, code='runninghub_prompt')


def frame_error():
    return ProjectError('RunningHub 图生视频支持首帧、尾帧或首尾帧，每个槽位限一张图片。', 422, code='runninghub_frames')


def runninghub_parameters(config, intent, has_images):
    validate_model(config)
    if intent.get('videoMode', 'first_frame') != 'first_frame':
        raise frame_error()
    ratio = 'adaptive' if has_images else intent.get('aspectRatio') or 'adaptive'
    if ratio != 'adaptive' and ratio not in RATIOS:
        raise ProjectError('请选择支持的画幅，图生视频需设为自动。', 422, code='runninghub_aspect')
    native = capabilities()
    duration = intent.get('durationSeconds', native['defaultDuration'])
    resolution = intent.get('resolution', 'auto')
    if resolution == 'auto':
        resolution = native['defaultResolution']
    if isinstance(duration, bool) or duration not in DURATIONS or resolution not in RESOLUTIONS:
        raise output_error()
    return dict(operation='frames' if has_images else 'text', duration=int(duration),
                resolution=resolution, ratio=ratio, watermark=intent.get('watermark', False))
