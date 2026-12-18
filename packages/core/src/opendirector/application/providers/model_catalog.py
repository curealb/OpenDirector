"""Model discovery, capability probes, and connection tests.

A saved credential is reused only for the address it belongs to. These
probes never write configuration. Tool setup saves only after discovery.
"""
import asyncio
import time
from urllib.parse import urlsplit

from opendirector.domain.input_rules import input_rules
from opendirector.domain.providers.model_connection import connection_fields, connection_key, model_fields
from opendirector.domain.projects import ProjectError
from opendirector.integrations.chat_completions import ChatCompletions, chat_payload
from opendirector.integrations.model_capabilities import read_service_models, read_video_capabilities
from opendirector.application.providers.model_availability import ModelAvailability, requests_for
from opendirector.application.providers.tool_models import TOOL_MODELS


AGENT_TEST_TIMEOUT_SECONDS = 30
MINIMAX_CHAT_TEST_HOSTS = {'api.minimax.cn', 'api.minimax.io'}
MINIMAX_CHAT_TEST_MODELS = {'MiniMax-M4', 'MiniMax-M3.1-Flash'}


def _draft(kind, url, model_id, api_key, connection_type, protocol, auth_mode, proxy_mode, **extra):
    return {**model_fields(url, model_id, api_key), 'kind': kind,
            **connection_fields(kind, connection_type, protocol, auth_mode, proxy_mode), **extra}


async def _discover_ids(config):
    models = await read_service_models(config)
    return list(dict.fromkeys(item['id'] for item in models))


def _tool_preset(capability):
    preset = TOOL_MODELS.get(capability)
    if not preset:
        raise ProjectError('模型与协议不支持所需能力，请检查模型 ID。', code='tool_model_incompatible')
    return preset


async def _tool_ids(config):
    try:
        return await _discover_ids(config)
    except ProjectError as error:
        if error.code == 'model_list_http_error':
            raise
        raise ProjectError('无法读取模型列表，请检查服务地址、密钥和 /models 接口。',
                           code='tool_model_probe_failed') from None


def _matches_tool(capability, config):
    from opendirector.integrations.model_adapters import capabilities_of

    name = config['modelId'].rsplit('/', 1)[-1].lower()
    if capability in {'image.segment', 'video.matting'} and name not in {'sam3', 'sam-3'}:
        return False
    if capability == 'video.body_capture' and not name.startswith(('sam-3d-body', 'sam3d-body')):
        return False
    if capability == 'video.motion_capture' and not name.startswith(('video-depth-anything', 'vda-')) and name != 'vda':
        return False
    if config['protocol'] == 'openai' and input_rules(config)['profile'] == 'compatible':
        return False
    return capability in capabilities_of(config)


class ModelCatalog:
    """Saved model configuration plus read-only service probes."""

    def __init__(self, configs, tester=None, availability=None):
        self.configs = configs
        self.tester = tester or ChatCompletions()
        self.availability = availability or ModelAvailability(configs)

    def list(self):
        return self.availability.catalog()

    async def check_availability(self, kind, url, model_id, api_key, config_id=None, *, connection_type='api',
                                 protocol=None, auth_mode=None, proxy_mode=None, video_adapter=None, capability_auto_check=None):
        config = _draft(kind, url, model_id, api_key, connection_type, protocol, auth_mode, proxy_mode,
                        videoAdapter=video_adapter or 'auto', _capability_namespace='draft')
        if capability_auto_check is not None:
            config['capabilityAutoCheck'] = capability_auto_check
        config = await self._with_saved_key(config, config_id, kind, require_key=True, threaded=True)
        await asyncio.to_thread(self.availability.prepare, config, manual=True)
        return self.availability.model(config)

    def save(self, kind, url, model_id, api_key, config_id=None, **options):
        return self.configs.save(kind, url, model_id, api_key, config_id, **options)

    def save_many(self, kind, url, model_ids, api_key, config_id=None, **options):
        return self.configs.save_many(kind, url, model_ids, api_key, config_id, **options)

    def delete(self, config_id):
        self.configs.delete(config_id)

    def delete_service(self, config_id):
        self.configs.delete_service(config_id)

    async def _existing(self, config_id, kind, *, threaded):
        if not config_id:
            return None
        # Discovery and agent tests read the saved key off the event loop.
        # Capability lookup stays on the caller, as the previous handler did.
        if threaded:
            return await asyncio.to_thread(self.configs.resolve, config_id, kind)
        return self.configs.resolve(config_id, kind)

    async def _with_saved_key(self, config, config_id, kind, *, require_key, threaded):
        if config['authMode'] != 'bearer' or config['apiKey']:
            return config
        existing = await self._existing(config_id, kind, threaded=threaded)
        config['apiKey'] = connection_key(config['url'], config['apiKey'], config['authMode'], existing, require_key=require_key)
        return config

    async def _tool_connection(self, preset, model_id, url, api_key, config_id):
        source = await self._existing(config_id, preset.kind, threaded=True)
        if source and (url or api_key or source['protocol'] not in preset.source_protocols()):
            raise ProjectError('请选择兼容的已保存服务，或单独填写新地址。', code='tool_connection_invalid')
        config = _draft(preset.kind, source['url'] if source else url, model_id, api_key,
                        source['connectionType'] if source else 'self_hosted', preset.protocol,
                        source['authMode'] if source else ('bearer' if api_key.strip() else 'none'),
                        source['proxyMode'] if source else 'direct')
        config['apiKey'] = connection_key(config['url'], config['apiKey'], config['authMode'], source)
        return config, source

    async def discover_tool(self, capabilities, url='', api_key='', config_id=None):
        presets = {key: _tool_preset(key) for key in capabilities}
        first = next(iter(presets.values()))
        if any(preset.kind != first.kind for preset in presets.values()):
            raise ProjectError('请选择兼容的已保存服务，或单独填写新地址。', code='tool_connection_invalid')
        config, source = await self._tool_connection(first, first.model_id, url, api_key, config_id)
        models = await _tool_ids(config)
        peers = {}
        if source:
            provider = source.get('providerId', source['id'])
            peers = {(row['protocol'], row['modelId']): row for row in await asyncio.to_thread(self.configs.list)
                     if row.get('providerId', row['id']) == provider}
        compatible = {
            key: [name for name in models if _matches_tool(key, peers.get((preset.protocol, name)) or
                    {**config, 'protocol': preset.protocol, 'modelId': name})]
            for key, preset in presets.items()
        }
        return {'models': models, 'compatible': compatible}

    async def connect_tool(self, capability, model_id, url='', api_key='', config_id=None):
        from opendirector.integrations.model_adapters import capabilities_of

        config, source = await self._tool_connection(_tool_preset(capability), model_id, url, api_key, config_id)
        if not _matches_tool(capability, config):
            raise ProjectError('模型与协议不支持所需能力，请检查模型 ID。', code='tool_model_incompatible')
        models = await _tool_ids(config)
        if config['modelId'] not in models:
            raise ProjectError('服务未列出此模型，请检查模型 ID 和服务地址。', code='tool_model_not_listed')
        saved = await asyncio.to_thread(self.configs.add_checked, config, source)
        if capability not in capabilities_of(saved):
            raise ProjectError('现有模型的适配器不支持此能力，请在设置中检查。', 409, code='tool_adapter_conflict')
        return saved

    async def discover(self, kind, url, model_id, api_key, config_id=None, *, connection_type='api', protocol=None,
                       auth_mode=None, proxy_mode=None):
        config = _draft(kind, url, model_id or 'discovery', api_key, connection_type, protocol, auth_mode, proxy_mode)
        config = await self._with_saved_key(config, config_id, kind, require_key=True, threaded=True)
        return await _discover_ids(config)

    async def test_agent(self, url, model_id, api_key, config_id=None, *, connection_type='api', protocol=None,
                         auth_mode=None, proxy_mode=None, timeout=AGENT_TEST_TIMEOUT_SECONDS, capability_auto_check=None):
        config = _draft('agent', url, model_id, api_key, connection_type, protocol, auth_mode, proxy_mode, _capability_namespace='draft')
        if capability_auto_check is not None:
            config['capabilityAutoCheck'] = capability_auto_check
        config = await self._with_saved_key(config, config_id, 'agent', require_key=True, threaded=True)
        await asyncio.to_thread(self.availability.prepare, config)
        self.availability.require(config, requests_for(config, inputs={'text'})[0])
        uses_minimax = (config['modelId'] in MINIMAX_CHAT_TEST_MODELS
                        and urlsplit(config['url']).hostname in MINIMAX_CHAT_TEST_HOSTS)
        thinking = 'low' if uses_minimax else 'auto'
        payload = chat_payload(config, [{'role': 'user', 'content': 'Reply with OK only.'}], thinking, max_tokens=1024)
        started = time.monotonic()
        received = False
        try:
            async with asyncio.timeout(timeout):
                async for event in self.tester.stream(config, payload):
                    if event['type'] == 'delta' and event['text'].strip():
                        received = True
        except TimeoutError:
            raise ProjectError('测试超时（30 秒），请检查服务地址及模型状态。', 504) from None
        if not received:
            raise ProjectError('模型未返回正文，请检查 Chat Completions 兼容性。', 502)
        return round((time.monotonic() - started) * 1000)

    async def capabilities(self, kind, url, model_id, api_key, *, source='preset', config_id=None,
                           connection_type='api', protocol=None, auth_mode=None, proxy_mode=None, video_adapter=None):
        if kind != 'video':
            raise ProjectError('能力配置仅适用于视频模型。')
        config = _draft(kind, url, model_id, api_key, connection_type, protocol, auth_mode, proxy_mode,
                        videoAdapter=video_adapter or 'auto')
        if source == 'preset':
            return input_rules(config).get('videoCapabilities')
        config = await self._with_saved_key(config, config_id, 'video', require_key=False, threaded=False)
        return await read_video_capabilities(config)
