import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
import tomllib
from urllib.parse import quote, urlsplit

import httpx

from opendirector.installation import folders
from opendirector.workspace_directories import WorkspaceDirectories


DEFAULTS = Path(__file__).parent / 'domain' / 'download-sources.toml'
CONFIG = tomllib.loads(DEFAULTS.read_text(encoding='utf-8'))
ORIGINS = {key: source['official'] for key, source in CONFIG['sources'].items()}
LOCKED = ('pypi', 'torch-mac', 'github')


def config_root(workspace=None):
    if override := os.environ.get('OPENDIRECTOR_LOCAL_MODELS_ROOT'):
        return Path(override).expanduser().absolute()
    if workspace is None:
        startup = folders()
        if 'OPENDIRECTOR_ROOT' in startup.unavailable:
            raise NotADirectoryError(startup.file('OPENDIRECTOR_ROOT'))
        workspace = startup.active.workspace.path
    return WorkspaceDirectories(Path(workspace)).inference


@dataclass(frozen=True)
class Policy:
    mode: str
    mirrors: dict[str, list[str]]
    timeout: float
    cooldown: int


def mirrors_for(name, values):
    if not isinstance(values, list) or len(values) > 8:
        raise ValueError
    normalized = []
    for url in values:
        if not isinstance(url, str) or not re.fullmatch(r'https://[a-zA-Z0-9.-]+(?::[0-9]+)?(?:/[a-zA-Z0-9._/-]*)?', url):
            raise ValueError
        if '..' in url or urlsplit(url).port == 0 or len(url) > 512:
            raise ValueError
        normalized.append(url.rstrip('/') + ('/' if name in LOCKED else ''))
    return list(dict.fromkeys(normalized))


def policy_for(root: Path) -> Policy:
    defaults = CONFIG
    path = root / DEFAULTS.name
    user = tomllib.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    version = user.get('version', 1)
    if user.keys() - {'version', 'policy', 'sources'} or type(version) is not int or version != 1:
        raise ValueError
    policy = defaults['policy'].copy()
    options = user.get('policy', {})
    sources = user.get('sources', {})
    if not isinstance(options, dict) or options.keys() - policy.keys():
        raise ValueError
    if not isinstance(sources, dict) or sources.keys() - ORIGINS.keys():
        raise ValueError
    policy.update(options)
    mode = policy['mode']
    if mode not in ('auto', 'prefer-mirrors', 'official-only', 'custom'):
        raise ValueError
    timeout, cooldown = policy['probe_timeout_ms'], policy['cooldown_seconds']
    if type(timeout) is not int or not 100 <= timeout <= 15000 or type(cooldown) is not int or not 0 <= cooldown <= 86400:
        raise ValueError
    mirrors = {}
    for name in ORIGINS:
        source = sources.get(name, {})
        if not isinstance(source, dict) or source.keys() - {'official', 'mirrors'}:
            raise ValueError
        if source.get('official', ORIGINS[name]) != ORIGINS[name]:
            raise ValueError
        builtin = [] if mode == 'custom' else defaults['sources'][name]['mirrors']
        mirrors[name] = mirrors_for(name, source.get('mirrors', builtin)) if mode != 'official-only' else []
    return Policy(mode, mirrors, timeout / 1000, cooldown)


async def probe(client, url, timeout):
    start = time.monotonic()
    try:
        async with asyncio.timeout(timeout):
            async with client.stream('GET', url, headers={'Range': 'bytes=0-3'}) as response:
                if response.status_code in (200, 206):
                    async for chunk in response.aiter_bytes(4):
                        if chunk == b'PK\x03\x04':
                            return time.monotonic() - start
                        break
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL):
        pass
    return None


def load_policy(root):
    try:
        return policy_for(root)
    except (OSError, ValueError, RecursionError):
        log = root / 'logs' / 'runtime.log'
        if log.parent.exists():
            with log.open('ab') as stream:
                stream.write(b'download-sources.toml: invalid configuration, using original URLs\n')
        return Policy('official-only', {name: [] for name in ORIGINS}, 6, 0)


def hub_offline():
    return os.environ.get('HF_HUB_OFFLINE', '').upper() in ('1', 'YES', 'TRUE', 'ON')


def hf_override():
    endpoint = os.environ.get('HF_ENDPOINT', '').strip().rstrip('/')
    if not endpoint:
        return None
    parsed = urlsplit(endpoint)
    if (parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment):
        raise ValueError('HF_ENDPOINT')
    return endpoint


async def endpoint_probe(client, name, endpoint, sample, timeout):
    start = time.monotonic()
    try:
        async with asyncio.timeout(timeout):
            if name == 'huggingface' and isinstance(sample, tuple):
                repo, revision = sample
                metadata = await client.get(f'{endpoint}/api/models/{repo}/revision/{revision}',
                                            follow_redirects=True)
                if metadata.status_code != 200 or metadata.url.scheme != 'https':
                    return None
                info = metadata.json()
                if info['sha'] != revision:
                    return None
                files = [entry['rfilename'] for entry in info['siblings']]
                target = next((f for f in files if f.endswith('.safetensors')), files[0])
                sample = f'/{repo}/resolve/{revision}/' + quote(target)
            url = endpoint + sample
            async with client.stream('GET', url, headers={'Range': 'bytes=0-3'},
                                     follow_redirects=name not in ('comfyui', 'pip', 'torch-cu130')) as response:
                if response.status_code not in (200, 206) or response.url.scheme != 'https':
                    return None
                if name not in ('pip', 'torch-cu130') and 'text/html' in response.headers.get('content-type', ''):
                    return None
                async for block in response.aiter_bytes(4):
                    if name == 'comfyui-portable':
                        if response.status_code != 206 or block != b'7z\xbc\xaf':
                            return None
                    if name != 'github' or block == b'PK\x03\x04':
                        return time.monotonic() - start
                    break
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, IndexError, TypeError):
        pass
    return None


async def select_source(name, target, policy, health):
    origin = ORIGINS[name]
    candidates = [p for p in policy.mirrors[name] if p != origin and health.get(p, 0) <= time.time()]
    if not candidates:
        return origin
    sample = target[len(origin):] if name in LOCKED else target
    async with httpx.AsyncClient(follow_redirects=False, timeout=policy.timeout) as client:
        async def measure(prefix):
            if name in ('pypi', 'torch-mac'):
                return await probe(client, prefix + sample, policy.timeout)
            return await endpoint_probe(client, name, prefix, sample, policy.timeout)

        for delay in (0, .5, 1, 2):
            if delay:
                await asyncio.sleep(delay)
            timings = await asyncio.gather(*(measure(prefix) for prefix in candidates))
            available = [(elapsed, prefix) for prefix, elapsed in zip(candidates, timings) if elapsed is not None]
            if available:
                return min(available)[1]
    return origin


_selected_sources = ContextVar('selected_sources', default=None)


@contextmanager
def download_session():
    token = _selected_sources.set({})
    try:
        yield
    finally:
        _selected_sources.reset(token)


class SourceRoute:
    def __init__(self, root, name, sample, policy=None):
        self.root = root
        self.name = name
        self.sample = sample
        self.policy = policy or load_policy(root)
        self.override = hf_override() if name == 'huggingface' else None
        self.current = None

    async def select(self):
        session = _selected_sources.get()
        key = (self.root, self.name)
        if session is not None and key in session:
            self.current = session[key]
            return self.current
        if self.current is None:
            if self.override or (self.name == 'huggingface' and hub_offline()):
                self.current = self.override or ORIGINS[self.name]
            else:
                health, _ = read_health(self.root / 'source-health.json')
                self.current = await select_source(self.name, self.sample, self.policy, health)
        if session is not None:
            session[key] = self.current
        return self.current

    def failed(self):
        if self.current and self.current not in (ORIGINS[self.name], self.override):
            path = self.root / 'source-health.json'
            health, last = read_health(path)
            health[self.current] = time.time() + self.policy.cooldown
            record_health(path, health, last)


def read_health(path: Path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        cooldowns = {k: v for k, v in data['cooldowns'].items()
                     if type(v) in (float, int) and time.time() < v <= time.time() + 86400}
        return cooldowns, {key: data.get(key) for key in LOCKED}
    except (OSError, ValueError, AttributeError, TypeError, KeyError, RecursionError):
        return {}, {}


def record_health(path, cooldowns, routes):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as folder:
            temp = Path(folder) / 'health.json'
            temp.write_text(json.dumps({'cooldowns': cooldowns, **routes}), encoding='utf-8')
            temp.replace(path)
    except OSError:
        pass
