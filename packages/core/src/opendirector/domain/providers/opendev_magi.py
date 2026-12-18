"""Video generation through the OpenDev MAGI-2 gateway."""
import ipaddress
from urllib.parse import urlsplit

from .higgsfield import normalize_output
from ..projects import ProjectError


BASE = 'https://api.openai-next.com'
MODEL = 'magi-2'
PROTOCOL = 'opendev_magi'
PROFILE = 'opendev-magi-2'
REFERENCE_LIMITS = {'image': 10, 'video': 5, 'audio': 5}
PROMPT_LIMIT = 15000


def validate_model(config):
    if (config['kind'] != 'video' or config['modelId'] != MODEL
            or config['url'].rstrip('/') != BASE
            or config.get('connectionType', 'api') != 'api'
            or config.get('authMode', 'bearer') != 'bearer'):
        raise ProjectError('请选择 OpenDev MAGI-2 及其官方 API 地址。', 422, code='opendev_magi_model')


def public_https_url(url):
    """Check URL syntax without fetching files on behalf of the provider."""
    if not isinstance(url, str) or not url.startswith('https://') or len(url) > 4096:
        return False
    if any(char.isspace() or ord(char) < 32 or char == '\\' for char in url):
        return False
    try:
        parts = urlsplit(url)
        parts.port
        host = (parts.hostname or '').rstrip('.')
    except ValueError:
        return False
    if not host or '@' in parts.netloc or parts.fragment:
        return False
    try:
        address = ipaddress.ip_address(host)
        return address.is_global and not address.is_multicast
    except ValueError:
        return '.' in host and not host.endswith(('.localhost', '.local', '.internal', '.test'))


def validate_reference_urls(links):
    if any(sum(link['kind'] == kind for link in links) > limit for kind, limit in REFERENCE_LIMITS.items()):
        raise ProjectError('MAGI-2 最多支持 10 个图片链接、5 个视频链接和 5 个音频链接。', 422,
                           code='opendev_magi_reference_count')
    if any(link['kind'] not in REFERENCE_LIMITS or not public_https_url(link['url']) for link in links):
        raise ProjectError('请输入无需登录即可读取的公网 HTTPS 素材链接。', 422, code='opendev_magi_url')


def parameters(config, intent):
    validate_model(config)
    output = normalize_output(config, intent)
    links = intent.get('referenceMediaUrls', ())
    validate_reference_urls(links)
    return {**output, 'referenceMediaUrls': list(links)}
