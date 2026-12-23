"""Connection fields for a model service, independent of stored configuration."""
from urllib.parse import urlsplit

from opendirector.domain.projects import ProjectError
from opendirector.domain.rule_facts import bailian_url_parts


def connection_fields(kind, connection_type='api', protocol=None, auth_mode=None, proxy_mode=None):
    if connection_type not in {'api', 'self_hosted'}:
        raise ProjectError('无效的接入方式。')
    protocol = protocol or ('openai' if kind == 'agent' or connection_type == 'self_hosted' and kind not in {'video', 'vision'}
                            else 'vllm_omni' if connection_type == 'self_hosted' else 'volcengine')
    allowed = {'agent': {'openai'}, 'image': {'openai', 'volcengine', 'openrouter', 'bailian_image', 'vllm_omni_segmentation', 'comfyui'},
               'video': {'openrouter', 'higgsfield_open', 'opendev_magi', 'sandai_magi', 'bigmodel_video', 'happywan_video', 'runninghub', 'kling_video', 'minimax_video_v2', 'vllm_omni', 'volcengine', 'vllm_omni_segmentation', 'vllm_omni_depth', 'vllm_omni_bodies', 'comfyui'},
               'audio': {'openai', 'volcengine', 'bailian_audio', 'vllm_omni_music', 'vllm_omni_score', 'vllm_omni_asr'}, 'vision': {'vllm_omni'}}
    auth_mode = auth_mode or ('none' if connection_type == 'self_hosted' else 'bearer')
    proxy_mode = proxy_mode if proxy_mode is not None else 'system'
    if protocol == 'runninghub' and (auth_mode != 'bearer' or connection_type != 'api'):
        raise ProjectError('请选择 RunningHub 的可灵 4.5 Preview 及官方 API 地址。', 422, code='runninghub_model')
    if protocol == 'openrouter' and (auth_mode != 'bearer' or connection_type != 'api'):
        raise ProjectError('OpenRouter 接口需使用 API 密钥鉴权的服务商连接。', 422, code='openrouter_model')
    if protocol not in allowed.get(kind, set()) or auth_mode not in {'bearer', 'none'} or proxy_mode not in {'system', 'direct'}:
        raise ProjectError('接口协议或鉴权方式与模型类别不兼容。')
    return {'connectionType': connection_type, 'protocol': protocol, 'authMode': auth_mode, 'proxyMode': proxy_mode}


def model_fields(url: str, model_id: str, api_key: str) -> dict:
    url, model_id, api_key = url.strip(), model_id.strip(), api_key.strip()
    try:
        parts = urlsplit(url)
        valid = (parts.scheme in {"http", "https"} and parts.hostname and
                 not parts.username and not parts.password and not parts.query and not parts.fragment)
        parts.port  # Validate the port without making any network request.
    except ValueError:
        valid = False
    if not valid or len(url) > 2048 or any(character.isspace() for character in url):
        raise ProjectError("URL 应为 HTTP(S) 基础地址，不能包含账号、密码、查询参数或片段。")
    if not model_id or len(model_id) > 200 or any(ord(character) < 32 for character in model_id):
        raise ProjectError("Model ID 应为 1–200 个字符，不能包含控制字符。")
    if len(api_key) > 8192 or any(ord(character) < 32 for character in api_key):
        raise ProjectError("API Key 格式无效。")
    return {"url": url, "modelId": model_id, "apiKey": api_key}


def connection_url_matches(url: str, existing_url: str) -> bool:
    left, right = url.strip(), existing_url.strip()
    if left == right:
        return True
    left_parts, right_parts = bailian_url_parts(left), bailian_url_parts(right)
    return bool(left_parts and right_parts and left_parts['host'] == right_parts['host'])


def connection_key(url: str, api_key: str, auth_mode: str, existing: dict | None, *, require_key=True) -> str:
    if auth_mode == 'none':
        return ''
    if api_key:
        return api_key
    if not existing or not connection_url_matches(url, existing['url']) or (require_key and not existing['apiKey']):
        raise ProjectError('请填写该服务的 API Key；新地址不能复用原地址的密钥。', code='model_key_required')
    return existing['apiKey']
