import asyncio
from email.utils import parsedate_to_datetime
from hashlib import sha256
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import time
import tomllib
from typing import Literal

import httpx
from pydantic import BaseModel, Field, TypeAdapter

from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.local_projects import write_json


RELEASES = 'https://github.com/ThinkFlowLab/OpenDirector/releases'
API = 'https://api.github.com/repos/ThinkFlowLab/OpenDirector/releases'
VERSION = r'(?:0|[1-9][0-9]*)'
ETAG = r'^(W/)?"[a-zA-Z0-9_.:-]+"$'
STABLE = re.compile(rf'{VERSION}\.{VERSION}\.{VERSION}')
HOUR = 3_600_000
MAX_BYTES = 16 * 1024 * 1024
SUFFIX = {'macOS arm64': 'mac-arm64-adhoc.dmg', 'Windows x64': 'win-x64-unsigned.exe'}
METHOD = {'desktop': 'download', 'source': 'source', 'editable': 'source', 'pip': 'pip', 'uv': 'uv'}


def _installation(desktop):
    source = Path(__file__).resolve().parent
    checkout = source.parent.parts[-3:] == ('packages', 'core', 'src')
    version, kind = 'unknown', 'unknown'
    try:
        dist = metadata.distribution('opendirector')
        version = dist.version
        installer = (dist.read_text('INSTALLER') or '').strip()
        if installer in ('pip', 'uv'):
            kind = installer
        direct = json.loads(dist.read_text('direct_url.json') or '{}')
        if isinstance(direct, dict) and isinstance(direct.get('dir_info'), dict):
            if direct['dir_info'].get('editable') is True:
                kind = 'editable'
    except (metadata.PackageNotFoundError, OSError, ValueError):
        pass
    if checkout:
        try:
            config = (source.parents[3] / 'pyproject.toml').read_text(encoding='utf-8')
            version = tomllib.loads(config)['project']['version']
            if kind != 'editable':
                kind = 'source'
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if desktop or os.getenv('OPENDIRECTOR_DESKTOP_EXECUTABLE'):
        kind = 'desktop'
    return version if isinstance(version, str) else 'unknown', kind


def _platform():
    system = platform.system()
    if system == 'Darwin':
        system = 'macOS'
    machine = platform.machine().lower()
    arch = {'amd64': 'x64', 'x86_64': 'x64', 'aarch64': 'arm64'}.get(machine, machine)
    return f'{system} {arch}'


class Asset(BaseModel):
    name: str
    state: str
    size: int
    browser_download_url: str


class Release(BaseModel):
    tag_name: str
    draft: bool
    prerelease: bool
    html_url: str
    body: str | None = None
    assets: list[Asset]


RELEASE_LIST = TypeAdapter(list[Release])


class Page(BaseModel):
    entries: list[Release] = Field(max_length=100)
    etag: str | None = Field(max_length=128, pattern=ETAG)
    next: bool


class Preferences(BaseModel):
    automatic: bool = True
    skipped: str | None = Field(default=None, pattern=rf'^{STABLE.pattern}$')


class History(BaseModel):
    pages: list[Page] = Field(default_factory=list)
    success: int | None = None
    failure: Literal['timeout', 'limited', 'server', 'invalid', 'network'] | None = None
    failed_at: int = 0
    count: int = 0
    retry_at: int | None = None


def _version(version):
    if not STABLE.fullmatch(version):
        raise ValueError('Invalid release version')
    return tuple(map(int, version.split('.')))


def _select(pages, current, target, desktop):
    stable = [r for page in pages for r in page.entries
              if not r.draft and not r.prerelease and r.tag_name.startswith('v') and STABLE.fullmatch(r.tag_name[1:])]
    if not stable or any(r.html_url != f'{RELEASES}/tag/{r.tag_name}' for r in stable):
        raise ValueError('Invalid release')
    stable.sort(key=lambda r: _version(r.tag_name[1:]), reverse=True)
    latest = stable[0].tag_name[1:]
    status = 'pending' if _version(latest) > _version(current) else 'current'
    result = dict(latest=latest, releaseUrl=stable[0].html_url, status=status, notes='', compatible=None, downloadUrl=None)
    for release in stable:
        url = None
        if desktop:
            if target not in SUFFIX:
                break
            name = f'OpenDirector-{release.tag_name}-{SUFFIX[target]}'
            url = next((a.browser_download_url for a in release.assets if a.name == name and a.state == 'uploaded'
                        and 0 < a.size < 2**53 and a.browser_download_url == f'{RELEASES}/download/{release.tag_name}/{name}'), None)
            if not url:
                continue
        version = release.tag_name[1:]
        result['compatible'] = version
        if _version(version) > _version(current):
            result.update(status='available', downloadUrl=url, notes=release.body or '')
        break
    return result


def _now():
    return time.time_ns() // 1_000_000


def _retry(headers, limited):
    now = _now()
    times = []
    after = headers.get('retry-after', '')
    try:
        if after.isdecimal():
            times.append(now + int(after) * 1000)
        elif after:
            times.append(int(parsedate_to_datetime(after).timestamp() * 1000))
    except (ValueError, TypeError, OSError, OverflowError):
        pass
    reset = headers.get('x-ratelimit-reset', '')
    if headers.get('x-ratelimit-remaining') == '0' and reset.isdecimal() and len(reset) <= 12:
        times.append(int(reset) * 1000)
    return max((t for t in times if now < t <= 8_640_000_000_000_000), default=now + 60_000 if limited else None)


async def _fetch(previous):
    pages = []
    remaining = MAX_BYTES
    async with asyncio.timeout(10), httpx.AsyncClient(trust_env=False, timeout=10, headers={
            'User-Agent': 'OpenDirector', 'Accept': 'application/vnd.github+json'}) as client:
        while True:
            index = len(pages)
            saved = previous[index] if index < len(previous) else None
            headers = {'If-None-Match': saved.etag} if saved and saved.etag else {}
            url = f'{API}?per_page=100&page={index + 1}'
            for attempt in range(2):
                client.cookies.clear()
                async with client.stream('GET', url, headers=headers) as response:
                    next_page = 'next' in response.links
                    if response.status_code == 304 and headers:
                        pages.append(saved.model_copy(update={'next': next_page}) if 'link' in response.headers else saved)
                        break
                    if response.status_code == 304 and not attempt:
                        continue
                    if response.status_code != 200:
                        raise httpx.HTTPStatusError('Release request failed', request=response.request, response=response)
                    data = bytearray()
                    async for block in response.aiter_bytes():
                        remaining -= len(block)
                        if remaining < 0:
                            raise ValueError('Release response too large')
                        data.extend(block)
                    etag = response.headers.get('etag', '')
                    valid = len(etag) <= 128 and re.fullmatch(ETAG, etag)
                    pages.append(Page(entries=RELEASE_LIST.validate_json(data, strict=True),
                                      etag=etag if valid else None, next=next_page))
                    break
            if not pages[-1].next:
                return pages


def _read(path, model):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES * 2:
        raise ValueError('Invalid update file')
    raw = json.loads(path.read_bytes())
    if not isinstance(raw, dict) or 'data' not in raw or raw.get('digest') != _digest(raw['data']):
        raise ValueError('Invalid update checksum')
    return model.model_validate(raw['data'], strict=True)


def _digest(data):
    return sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _save(path, value):
    data = value.model_dump()
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, {'data': data, 'digest': _digest(data)})


class Updates:
    def __init__(self, directory: Path, *, desktop: bool = False, development: bool = False):
        self.current, self.installation = _installation(desktop)
        self.platform = _platform()
        self.can_automate = not development
        self._prefs = directory / 'update-preferences.json'
        self._cache = directory / 'update-cache.json'
        self._errors = set()
        self._running = None
        self._saving = asyncio.Lock()
        self.preferences = Preferences()
        self.history = History()
        self.offer = dict(status='idle', latest=None, compatible=None, releaseUrl=RELEASES, downloadUrl=None, notes='')
        try:
            if self._prefs.exists():
                self.preferences = _read(self._prefs, Preferences)
                if self.preferences.skipped and _version(self.preferences.skipped) <= _version(self.current):
                    self.preferences.skipped = None
        except (OSError, ValueError, RecursionError):
            self.preferences = Preferences(automatic=False)
            self._errors.add(self._prefs)
        try:
            if self._cache.exists():
                history = _read(self._cache, History)
                if history.success is not None:
                    self.offer = self._select(history.pages)
                self.history = history
        except (OSError, ValueError, RecursionError):
            pass

    def _select(self, pages):
        return _select(pages, self.current, self.platform, self.installation == 'desktop')

    def snapshot(self):
        prefs, history = self.preferences, self.history
        return dict(**self.offer, current=self.current, platform=self.platform, installation=self.installation,
                    upgradeMethod=METHOD.get(self.installation, 'manual'), checking=self._running is not None,
                    error='storage' if self._errors else history.failure, lastSuccess=history.success, retryAt=history.retry_at,
                    automatic=self.can_automate and prefs.automatic, canAutomate=self.can_automate, skipped=prefs.skipped,
                    badge=self.offer['status'] == 'available' and self.offer['compatible'] != prefs.skipped)

    async def _persist(self, path, value):
        async with self._saving:
            try:
                await asyncio.to_thread(_save, path, value.model_copy())
                self._errors.discard(path)
            except (OSError, ProjectError, ValueError):
                self._errors.add(path)

    async def set_automatic(self, enabled):
        if self.can_automate and isinstance(enabled, bool):
            self.preferences.automatic = enabled
            await self._persist(self._prefs, self.preferences)
        return self.snapshot()

    async def skip(self, version):
        if self.offer['status'] == 'available' and version == self.offer['compatible']:
            self.preferences.skipped = version
            await self._persist(self._prefs, self.preferences)
        return self.snapshot()

    async def _refresh(self):
        history = self.history
        retry = None
        try:
            pages = await _fetch(history.pages)
            self.offer = self._select(pages)
            self.history = History(pages=pages, success=_now())
            error = None
        except (httpx.TimeoutException, TimeoutError):
            error = 'timeout'
        except httpx.HTTPStatusError as exc:
            limited = exc.response.status_code in (403, 429)
            error = 'limited' if limited else 'server'
            retry = _retry(exc.response.headers, limited)
        except (httpx.HTTPError, OSError):
            error = 'network'
        except (ValueError, RecursionError):
            error = 'invalid'
        if error:
            history.failure = error
            history.failed_at = _now()
            history.retry_at = retry
            history.count += 1
        await self._persist(self._cache, self.history)

    async def check(self, automatic=False):
        if self._running is None:
            now, history = _now(), self.history
            if now < history.failed_at:
                if history.retry_at:
                    history.retry_at -= history.failed_at - now
                history.failed_at = now
            if history.retry_at and now < history.retry_at:
                return self.snapshot()
            if automatic:
                if not self.can_automate or not self.preferences.automatic:
                    return self.snapshot()
                if history.success is not None and 0 <= now - history.success < 24 * HOUR:
                    return self.snapshot()
                if history.failure and now - history.failed_at < HOUR * 2 ** min(4, history.count - 1):
                    return self.snapshot()
            self._running = asyncio.create_task(self._refresh())
            self._running.add_done_callback(self._finished)
        await asyncio.shield(self._running)
        return self.snapshot()

    def _finished(self, task):
        self._running = None

    async def schedule(self):
        if not self.can_automate:
            return
        try:
            await asyncio.sleep(60)
            while True:
                await self.check(automatic=True)
                await asyncio.sleep(3600)
        finally:
            if self._running:
                self._running.cancel()
                await asyncio.gather(self._running, return_exceptions=True)
