"""Read service model lists and resolve video capabilities."""
import asyncio
import json
import logging
import time

import httpx

from opendirector.domain.projects import ProjectError
from opendirector.domain.providers.minimax_models import MINIMAX_MODELS
from opendirector.domain.providers.kling_models import KLING_MODELS, kling_capabilities
from opendirector.domain.providers.bigmodel_video import COGVIDEO_MODEL, cogvideo_capabilities
from opendirector.domain.providers import bailian, higgsfield, opendev_magi, openrouter, runninghub_models
from opendirector.domain.providers.video_capabilities import VideoCapabilities
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, auth_headers, trust_environment
from opendirector.integrations.volcengine import endpoint


logger = logging.getLogger(__name__)


def _model_list_hint(status, suffix='/models'):
    if status == 401:
        return '密钥无效、已过期或无权访问该地址'
    if status == 403:
        return '该密钥无权访问此地址，或该接口未对当前账号开放'
    if status == 404:
        return f'该地址没有 {suffix} 接口，请检查 Base URL（通常以 /v1 结尾）'
    if status == 405:
        return f'该地址不接受 GET {suffix}，请检查 Base URL'
    if status == 429:
        return '请求过于频繁或额度不足'
    if status >= 500:
        return '服务端暂时不可用'
    return '服务返回了未预期的状态'


_BAILIAN_MODEL_DEADLINE_SECONDS = 30


async def _bailian_native_models(config, transport=None):
    kind = config.get('kind')
    capability = {'image': 'IG', 'audio': 'TTS', 'agent': 'TG'}.get(kind)
    if capability not in {'IG', 'TTS', 'TG'}:
        raise ProjectError('阿里云百炼模型列表不支持该类别。')
    base, selected, seen = bailian.native_api_base(config['url']), [], set()
    suffix = '/models'
    try:
        async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=transport,
                                     trust_env=trust_environment(config['url'], config=config),
                                     timeout=15, follow_redirects=False) as client:
            deadline = time.monotonic() + _BAILIAN_MODEL_DEADLINE_SECONDS
            for page_no in range(1, 21):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ProjectError('读取阿里云百炼模型列表超时，请重试。', code='request_failed')
                try:
                    async with asyncio.timeout(remaining):
                        async with client.stream('GET', endpoint(base, suffix), headers=auth_headers(config),
                                                 params={'page_no': page_no, 'page_size': 100}) as response:
                            if response.status_code != 200:
                                raise ProjectError(
                                    f'读取模型列表失败（HTTP {response.status_code}，'
                                    f'GET {endpoint(base, suffix)}）：{_model_list_hint(response.status_code, suffix)}；'
                                    f'未修改配置。', code='model_list_http_error')
                            data = bytearray()
                            async for chunk in response.aiter_bytes():
                                data.extend(chunk)
                                if len(data) > 4 * 1024 * 1024:
                                    raise ProjectError('模型声明超过限制，未修改配置。')
                        value = json.loads(data)
                except TimeoutError:
                    raise ProjectError('读取阿里云百炼模型列表超时，请重试。', code='request_failed') from None
                output = value.get('output') if isinstance(value, dict) else None
                models = output.get('models') if isinstance(output, dict) else None
                if not isinstance(models, list):
                    raise ProjectError('服务返回的模型列表格式无效。')
                added = 0
                for item in models:
                    if (not isinstance(item, dict) or not isinstance(item.get('model'), str)
                            or not item['model'].strip() or len(item['model']) > 200):
                        raise ProjectError('服务返回的模型列表格式无效。')
                    tags = item.get('capabilities', [])
                    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
                        raise ProjectError('服务返回的模型列表格式无效。')
                    name = item['model']
                    if name in seen:
                        continue
                    seen.add(name)
                    added += 1
                    if capability in tags and bailian.matches(capability, name):
                        selected.append({'id': name})
                total = output.get('total')
                if not models or len(models) < 100 or (isinstance(total, int) and len(seen) >= total):
                    break
                if page_no > 1 and added == 0:
                    break
    except ProjectError as error:
        logger.error(f'model.error {json.dumps({"stage": "models", "error_type": type(error).__name__, "model": config.get("modelId")})}')
        raise
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
        logger.error(f'model.error {json.dumps({"stage": "models", "error_type": type(error).__name__, "model": config.get("modelId")})}')
        raise ProjectError('无法读取阿里云百炼模型列表，请检查 API Key、接口地址和网络。') from None
    return selected


async def read_service_models(config, transport=None):
    if config.get('protocol') in {'bailian_image', 'bailian_audio'} or (
            config.get('kind') == 'agent' and bailian.is_bailian_url(config.get('url'))):
        return await _bailian_native_models(config, transport)
    if config.get('protocol') in {opendev_magi.PROTOCOL, opendev_magi.SAND_PROTOCOL}:
        return [{'id': opendev_magi.MODEL, 'videoCapabilities': higgsfield.magi2_capabilities()}]
    if config.get('protocol') == 'higgsfield_open':
        return [{'id': higgsfield.MODEL, 'videoCapabilities': higgsfield.magi2_capabilities()},
                {'id': higgsfield.KLING, 'videoCapabilities': higgsfield.kling_capabilities()},
                {'id': higgsfield.MUSE, 'videoCapabilities': higgsfield.muse_capabilities()}]
    if config.get('protocol') == 'bigmodel_video':
        return [{'id': COGVIDEO_MODEL, 'videoCapabilities': cogvideo_capabilities()}]
    if config.get('protocol') == 'happywan_video':
        from opendirector.domain.providers.happywan import MODELS, capabilities
        return [{'id': name, 'videoCapabilities': capabilities(name)} for name in MODELS]
    if config.get('protocol') == 'runninghub':
        return [{'id': runninghub_models.MODEL, 'videoCapabilities': runninghub_models.capabilities()}]
    if config.get('protocol') == 'kling_video':
        return [{'id': name, 'videoCapabilities': kling_capabilities(name)} for name in KLING_MODELS]
    if config.get('protocol') == 'minimax_video_v2':
        return [{'id': name} for name in MINIMAX_MODELS]
    is_text_model = config.get('kind') == 'agent'
    is_openrouter = config.get('protocol') == openrouter.PROTOCOL
    models_suffix = (
        '/images/models' if is_openrouter and config.get('kind') == 'image'
        else '/videos/models' if is_openrouter and config.get('kind') == 'video'
        else '/models'
    )
    byte_limit = 2 * 1024 * 1024 if is_openrouter else 1024 * 1024
    try:
        async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=transport, trust_env=trust_environment(config['url'], config=config),
                                     timeout=15, follow_redirects=False) as client:
            async with client.stream('GET', endpoint(config['url'], models_suffix), headers=auth_headers(config)) as response:
                if response.status_code != 200:
                    raise ProjectError(
                        f'读取模型列表失败（HTTP {response.status_code}，'
                        f'GET {endpoint(config["url"], models_suffix)}）：{_model_list_hint(response.status_code, models_suffix)}；'
                        f'未修改配置。',
                        code='model_list_http_error')
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > byte_limit:
                        limit_mb = byte_limit // (1024 * 1024)
                        raise ProjectError(f'模型声明超过 {limit_mb} MB，未修改配置。')
                models = json.loads(data).get('data', None if is_text_model else [])
        if not isinstance(models, list) or any(not isinstance(item, dict) or not isinstance(item.get('id'), str)
                                               or not item['id'].strip() or len(item['id']) > 200 for item in models):
            raise ProjectError('服务返回的模型列表格式无效。')
        if is_openrouter and config.get('kind') == 'video':
            return [{**item, 'videoCapabilities': openrouter.capabilities_from_catalog(item)} for item in models]
        return models
    except ProjectError as error:
        logger.error(f'model.error {json.dumps({"stage": "models", "error_type": type(error).__name__, "model": config.get("modelId")})}')
        raise
    except (httpx.HTTPError, ValueError, TypeError, AttributeError) as error:
        logger.error(f'model.error {json.dumps({"stage": "models", "error_type": type(error).__name__, "model": config.get("modelId")})}')
        raise ProjectError('无法读取模型列表，请检查服务地址、鉴权和 /models 接口。') from None


async def read_video_capabilities(config, transport=None):
    models = await read_service_models(config, transport)
    matching = [item for item in models if item['id'] == config['modelId']]
    if len(matching) != 1 or not matching[0].get('videoCapabilities'):
        raise ProjectError('服务未为该 Model ID 返回明确的 videoCapabilities 声明，请手动配置输出规格；未修改配置。')
    try:
        return VideoCapabilities.model_validate(matching[0]['videoCapabilities']).model_dump(exclude_none=True)
    except (ValueError, TypeError):
        raise ProjectError('无法读取有效的视频能力声明，请检查连接或手动配置；未修改配置。') from None
