"""Aliyun Model Studio's HappyWan video contract."""
import re
from urllib.parse import urlsplit

from opendirector.domain.projects import ProjectError

MODELS = ('happywan', 'happywan-prime')
REGIONS = ('cn-beijing', 'ap-southeast-1', 'ap-northeast-1', 'eu-central-1', 'us-east-1', 'cn-hongkong')
RATIOS = ('21:9', '16:9', '4:3', '1:1', '3:4', '9:16')
RESOLUTIONS = ('480P', '720P', '1080P')
IMAGE_BYTES = 30 * 1024 * 1024
VIDEO_BYTES = 200 * 1024 * 1024
AUDIO_BYTES = 15 * 1024 * 1024

_WORKSPACE_HOST = re.compile(r'(?:llm|ws)-[a-z0-9]{1,59}\.(' + '|'.join(REGIONS) + r')\.maas\.aliyuncs\.com')


def validate_connection(config):
    url = urlsplit(config['url'])
    if (url.scheme != 'https' or not _WORKSPACE_HOST.fullmatch(url.hostname or '') or url.port not in {None, 443}
            or url.path.rstrip('/') not in {'', '/api/v1'} or url.username or url.password or url.query or url.fragment
            or config.get('authMode', 'bearer') != 'bearer'):
        raise ProjectError('请填写有效的百炼工作空间 ID，并使用同地域的 API Key。', 422, code='happywan_connection')
    if config['modelId'] not in MODELS:
        raise ProjectError('请选择 HappyWan 标准版或优速版。', 422, code='happywan_model')


def capabilities():
    return {'outputs': [{'resolution': label, 'durations': list(range(2, 46))} for label in RESOLUTIONS],
            'defaultResolution': '1080P', 'defaultDuration': 5, 'dimensionStep': 2}


def validate_outputs(value):
    if any(item['resolution'] not in RESOLUTIONS or any(second not in range(2, 46) for second in item['durations'])
           or item.get('width') is not None or item.get('height') is not None for item in value['outputs']):
        raise ProjectError('HappyWan 仅支持官方分辨率档位和 2–45 秒整数时长。', 422, code='happywan_options')


def validate_intent(intent, kinds, *, submitting):
    mode, ratio = intent['videoMode'], intent.get('aspectRatio')
    if ratio is not None and ratio not in RATIOS:
        raise ProjectError('HappyWan 不支持该画幅比例。', 422, code='happywan_options')
    if mode not in {'edit', 'extend'}:
        return
    media = [kind for kind in kinds if kind != 'text']
    if (media and media != ['video']) or (submitting and not media):
        raise ProjectError('视频编辑和续写需要一个源视频。', 422, code='happywan_source')
    if ratio is not None:
        raise ProjectError('HappyWan 视频编辑和续写使用自适应画幅。', 422, code='happywan_options')


def parameters(config, intent, *, watermark):
    mode = intent['videoMode']
    duration = intent.get('durationSeconds')
    resolution = intent.get('resolution') or 'auto'
    preset = config.get('videoCapabilities') or capabilities()
    return dict(
        reference_task_type=mode if mode in {'reference', 'edit', 'extend'} else 'auto',
        ratio=intent.get('aspectRatio') or 'adaptive',
        resolution=preset['defaultResolution'] if resolution == 'auto' and preset['defaultResolution'] != 'auto'
        else '1080P' if resolution == 'auto' else resolution,
        duration=-1 if mode == 'edit' or intent.get('autoDuration') or duration is None else int(duration),
        audio=intent.get('generateAudio', True), watermark=watermark,
        return_last_frame=intent.get('returnLastFrame', False), output_format=intent.get('outputFormat') or 'mp4',
    )
