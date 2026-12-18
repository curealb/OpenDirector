import asyncio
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

from opendirector.installation import data_root


DEFAULTS = Path(__file__).parent / 'domain' / 'download-sources.toml'
CONFIG = tomllib.loads(DEFAULTS.read_text(encoding='utf-8'))
ORIGINS = {key: source['official'] for key, source in CONFIG['sources'].items()}
LOCKED = ('pypi', 'torch-mac', 'github')


def config_root(repository=None):
    base = Path(repository) if repository is not None else data_root()
    return Path(os.environ.get('OPENDIRECTOR_LOCAL_MODELS_ROOT', base / '.opendirector' / 'local-inference'))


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
        return Policy('official-only', {name: [] for name in ORIGINS}, 3, 0)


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
                metadata = await client.get(f'{endpoint}/api/models/{repo}/revision/{revision}')
                if metadata.status_code != 200:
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
                    if name != 'github' or block == b'PK\x03\x04':
                        return time.monotonic() - start
                    break
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, IndexError, TypeError):
        pass
    return None


async def ranked_sources(name, target, policy, health, exclude=None):
    origin = ORIGINS[name]
    candidates = [p for p in policy.mirrors[name] if p not in (origin, exclude) and health.get(p, 0) <= time.time()]
    fallback = [] if origin == exclude else [origin]
    if not candidates:
        return fallback
    if policy.mode == 'auto':
        candidates.extend(fallback)
    sample = target[len(origin):] if name in LOCKED else target
    async with httpx.AsyncClient(follow_redirects=False, limits=httpx.Limits(max_connections=2)) as client:
        async def measure(prefix):
            if name in ('pypi', 'torch-mac'):
                return await probe(client, prefix + sample, policy.timeout)
            return await endpoint_probe(client, name, prefix, sample, policy.timeout)

        timings = await asyncio.gather(*(measure(prefix) for prefix in candidates))
    ranked = sorted((delay, p) for p, delay in zip(candidates, timings) if delay is not None)
    choices = [p for _, p in ranked]
    if origin not in choices:
        choices.extend(fallback)
    if name in LOCKED:
        unconfirmed = [p for p in candidates if p not in choices]
        choices.extend(unconfirmed[:2])
    return choices


class SourceRoute:
    def __init__(self, root, name, sample, policy=None):
        self.root = root
        self.name = name
        self.sample = sample
        self.policy = policy or load_policy(root)
        self.override = hf_override() if name == 'huggingface' else None
        self.current = None
        self.pending = None

    async def next(self, *, missing=False):
        if self.name == 'huggingface' and hub_offline():
            if self.current:
                return None
            self.current = self.override or ORIGINS[self.name]
            return self.current
        if self.current is None and self.override:
            self.current = self.override
            return self.current
        path = self.root / 'source-health.json'
        health, last = read_health(path)
        if self.current and self.current not in (ORIGINS[self.name], self.override) and not missing:
            health[self.current] = time.time() + self.policy.cooldown
            record_health(path, health, last)
        if self.pending is None:
            self.pending = await ranked_sources(self.name, self.sample, self.policy, health, self.override)
        self.current = self.pending.pop(0) if self.pending else None
        return self.current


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
