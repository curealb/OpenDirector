"""Output choices implemented by the existing image protocol adapters.

Sizes are wire dimensions, not a promise about an arbitrary remote model.
Unknown compatible services retain the adapter's fixed-size choices.
"""
from math import log
from ..projects import ProjectError
from .video_output import RATIOS
from ..providers.bigmodel_image import BIGMODEL_IMAGE_OUTPUTS
from ..providers.openrouter import (
    IMAGE_OUTPUTS as OPENROUTER_IMAGE_OUTPUTS,
    IMAGE_PROFILE as OPENROUTER_IMAGE_PROFILE,
    validate_image_output as validate_openrouter_image_output,
)


def image_outputs(config, profile):
    if profile == 'bailian-image':
        return [dict(aspectRatio='1:1', size='2048x2048')]
    if profile == 'vllm-omni-moss-image':
        return [dict(aspectRatio='1:1', size=size) for size in ('512x512', '1024x1024')]
    if profile == 'harness':
        return [dict(aspectRatio='auto', size='auto')]
    if profile == OPENROUTER_IMAGE_PROFILE:
        return [dict(aspectRatio=ratio, size=size) for ratio, size in OPENROUTER_IMAGE_OUTPUTS]
    if profile == 'bigmodel-glm-image':
        return [dict(aspectRatio=ratio, size=size) for ratio, size in BIGMODEL_IMAGE_OUTPUTS]
    if profile == 'minimax-h3-image':
        return [dict(aspectRatio=ratio, size=size) for ratio, size in [
            ('1:1', '2048x2048'), ('4:3', '2368x1760'), ('3:4', '1760x2368'),
            ('16:9', '2720x1536'), ('9:16', '1536x2720'), ('3:2', '2496x1664'),
            ('2:3', '1664x2496'), ('21:9', '3136x1344'), ('9:21', '1344x3136'),
        ]]
    if profile == 'vllm-omni-minimax-h3-image':
        return [dict(aspectRatio=ratio, size=size) for ratio, size in [
            ('1:1', '1024x1024'), ('1:1', '2048x2048'), ('1:1', '4096x4096'),
            ('3:2', '1536x1024'), ('2:3', '1024x1536'),
            ('4:3', '1600x1200'), ('3:4', '1200x1600'),
            ('16:9', '1920x1080'), ('9:16', '1080x1920'), ('21:9', '2240x960'),
        ]]
    if config.get('protocol') == 'volcengine':
        # This adapter only declares the existing automatic 2K request. Do not
        # promise a ratio without an explicit output contract for that service.
        return [dict(aspectRatio='auto', size='2K')]
    if profile in {'vllm-omni-image', 'vllm-omni-qwen-image'}:
        outputs = []
        for ratio in RATIOS:
            w, h = map(int, ratio.split(':'))
            width, height = (768 * w / h, 768) if w >= h else (768, 768 * h / w)
            if ratio in {'16:9', '9:16'}:
                width, height = (1344, 768) if w > h else (768, 1344)
            scale = min(1, 1536 / max(width, height))
            width, height = (max(256, round(value * scale / 16) * 16) for value in (width, height))
            outputs.append(dict(aspectRatio=ratio, size=f'{width}x{height}'))
        return outputs
    # The documented gpt-image wire sizes; every other ratio is resampled locally.
    return [dict(aspectRatio=ratio, size=size) for ratio, size in
            [('1:1', '1024x1024'), ('3:2', '1536x1024'), ('2:3', '1024x1536')]]


def resolve_image_output(config, rules, parameters):
    if rules['profile'] == OPENROUTER_IMAGE_PROFILE:
        return validate_openrouter_image_output(parameters.get('aspectRatio'), parameters.get('size', 'auto'))
    outputs = rules['imageOutputs']
    ratio, size = parameters.get('aspectRatio'), parameters.get('size', 'auto')
    if _minimax_h3_edit_sizes(config) and ratio is None and 'x' in size:
        width, height = map(int, size.split('x'))
        if 100 <= min(width, height) and max(width, height) <= 8192 and width * height <= 20_000_000:
            return size
    if ratio is None and size in {'auto', '2K'}:
        ratio = '16:9' if rules['profile'] in {'vllm-omni-image', 'vllm-omni-qwen-image'} else outputs[0]['aspectRatio']
    choices = [item for item in outputs if ratio is None or item['aspectRatio'] == ratio]
    match = next((item for item in choices if size == 'auto' or item['size'] == size), None)
    if not match:
        raise ProjectError('当前图片适配器不支持所选比例或尺寸，请重新选择。', 422)
    return match['size']


def _minimax_h3_edit_sizes(config):
    return (config.get('protocol') == 'openai' and config.get('connectionType') == 'self_hosted'
            and config['modelId'].rsplit('/', 1)[-1].lower() == 'minimax-h3-image')


def keyframe_image_parameters(config, rules, width, height):
    if _minimax_h3_edit_sizes(config) and 100 <= min(width, height) and max(width, height) <= 8192 and width * height <= 20_000_000:
        return {'size': f'{width}x{height}'}
    def distance(output):
        ratio = output['aspectRatio']
        if ratio == 'auto':
            return 0
        w, h = map(int, ratio.split(':'))
        return abs(log((w / h) / (width / height)))
    output = min(rules['imageOutputs'], key=distance)
    return {'size': output['size'], **({'aspectRatio': output['aspectRatio']} if output['aspectRatio'] != 'auto' else {})}
