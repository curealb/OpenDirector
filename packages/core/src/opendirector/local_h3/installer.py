"""Install the managed ComfyUI runtime and its ModelScope weights."""
from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit
from zipfile import ZipFile

import httpx

from opendirector import local_hardware
from opendirector.local_download_sources import ORIGINS, SourceRoute, config_root, hub_offline
from opendirector.local_h3 import catalog, modelscope
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_model_paths import huggingface_paths
from opendirector.local_h3.hardware import (
    application_data_dir, installation_space, remember_verified_weight,
    require_space, runtime_space, weight_path,
)

MSVC = catalog.MSVC
MSVC_LIBRARIES = catalog.MSVC_LIBRARIES
EXTRACTOR = catalog.EXTRACTOR
PORTABLE = catalog.PORTABLE


@dataclass
class Layout:
    root: Path
    models: Path = field(default_factory=lambda: huggingface_paths()[1])

    @property
    def portable(self) -> Path: return self.root / 'runtime' / f'portable-{catalog.COMFYUI_VERSION}'
    @property
    def source(self) -> Path: return self.portable / 'ComfyUI'
    @property
    def python(self) -> Path: return self.portable / 'python_embeded' / 'python.exe'

    def temporary_env(self) -> dict[str, str]:
        directory = (self.root / 'runtime' / 'tmp').absolute()
        directory.mkdir(parents=True, exist_ok=True)
        return dict.fromkeys(('TMPDIR', 'TEMP', 'TMP'), str(directory))

    def weight(self, artifact: catalog.Artifact) -> Path:
        return weight_path(self.root, self.models, artifact)

    def has_weight(self, artifact: catalog.Artifact) -> bool:
        path = self.weight(artifact)
        return path.is_file() and path.stat().st_size == artifact.size

    def extra_model_paths(self, artifacts) -> Path | None:
        legacy = self.root / 'models'
        if legacy == self.models:
            return None
        folders = {Path(item.path).parts[0] for item in artifacts
                   if self.weight(item) == legacy / item.path and (legacy / item.path).is_file()}
        if not folders:
            return None
        config = self.root / 'opendirector-extra-model-paths.yaml'
        paths = {name: str((legacy / name).absolute()) for name in sorted(folders)}
        config.write_text(json.dumps({'existing_weights': paths}), encoding='utf-8')
        return config

    @property
    def outputs(self) -> Path: return self.root / 'outputs'
    @property
    def inputs(self) -> Path: return self.root / 'inputs'
    @property
    def temp(self) -> Path: return self.root / 'temp'
    @property
    def user(self) -> Path: return self.root / 'user'
    @property
    def logs(self) -> Path: return self.root / 'logs'
    @property
    def state(self) -> Path: return self.root / 'state.json'
    @property
    def runtime_state(self) -> Path: return self.root / 'runtime.json'

    def ensure(self) -> None:
        for directory in (self.root, self.models, self.outputs, self.inputs, self.temp, self.user, self.logs):
            directory.mkdir(parents=True, exist_ok=True)


@dataclass
class InstallStatus:
    installed: bool
    root: str
    platform_ok: bool
    source_version: str | None
    env_ready: bool
    weights_ready: bool
    weights_bytes: int
    missing: list[str] = field(default_factory=list)
    capabilities: dict[str, bool] = field(default_factory=dict)
    running: bool = False
    port: int | None = None
    pid: int | None = None

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}


def _base_dir() -> Path:
    return application_data_dir()


def root_config_path() -> Path:
    return _base_dir() / 'local-h3-root.json'


def saved_root() -> Path | None:
    try:
        value = json.loads(root_config_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    root = value.get('root') if isinstance(value, dict) else None
    return Path(root).expanduser() if isinstance(root, str) and root else None


def save_root(root: Path) -> None:
    path = root_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'root': str(root)}), encoding='utf-8')


def managed_runtime_root(name: str) -> Path:
    return config_root() / name


def default_root() -> Path:
    explicit = os.environ.get('OPENDIRECTOR_LOCAL_H3_ROOT')
    if explicit:
        return Path(explicit).expanduser()
    saved = saved_root()
    if saved is not None:
        return saved
    return managed_runtime_root('local-h3')


def source_host(url: str) -> str:
    try:
        host = urlsplit(url).hostname or ''
    except ValueError:
        return ''
    return host if re.fullmatch(r'[a-z0-9.:-]{1,253}', host) else ''


class PackageTransfer:
    def __init__(self, url):
        self.index = source_host(url)
        self.artifact = urlsplit(url).path.rsplit('/', 1)[-1]
        self.snapshot = None
        self.previous = None

    def update(self, done, total):
        now = time.monotonic()
        stamp = int(time.time() * 1000)
        previous = self.previous
        speed = None
        started = stamp
        if previous and done > previous[0] and previous[1] == total and now > previous[2]:
            speed = round((done - previous[0]) / (now - previous[2]))
            started = previous[3]
        self.previous = (done, total, now, started)
        self.snapshot = dict(step='package', phase='downloading_package', artifact=self.artifact, sourceHost=self.index,
                             fileHost=self.index,
                             completedBytes=done, totalBytes=total, bytesPerSecond=speed,
                             phaseStartedAt=started, sampledAt=stamp,
                             percent=min(100, done * 100 // total) if total else 0)


class Installer:
    capabilities = catalog.CAPABILITIES
    common = catalog.COMMON_ARTIFACTS
    verify_space_cache = False

    @property
    def all_files(self) -> tuple[catalog.Artifact, ...]:
        return catalog.artifacts_for(catalog.CAPABILITY_IDS)

    def artifact_url(self, artifact: catalog.Artifact) -> str:
        return modelscope.resolve_url(catalog.MODELSCOPE_REPO, catalog.MODELSCOPE_REVISION, artifact.path)

    def __init__(self, root: Path | None = None, *, client: httpx.Client | None = None):
        self.layout = Layout(Path(root) if root else default_root())
        self._client = client
        self.on_output: Callable[[str], None] | None = None
        self.transfer: PackageTransfer | None = None
        self.source_host = ''

    @property
    def platform_ok(self) -> bool:
        return catalog.supported_host(platform.system(), platform.machine())

    def _run(self, args, cwd: Path | None = None) -> str:
        env = {**os.environ, **self.layout.temporary_env(),
               'PYTHONIOENCODING': 'utf-8', 'PYTHONUNBUFFERED': '1'}
        detail = ''
        with subprocess.Popen([str(item) for item in args], cwd=str(cwd) if cwd else None,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                              encoding='utf-8', errors='replace', env=env) as process:
            for line in process.stdout:
                if line.strip():
                    detail = line.strip()
                    if self.on_output:
                        self.on_output(line.rstrip())
        if process.returncode:
            raise LocalH3Error('local_h3_python', detail=detail or f'exit {process.returncode}')
        return detail

    def _from_source(self, route, transfer):
        endpoint = asyncio.run(route.select())
        self.source_host = source_host(endpoint)
        try:
            if self.on_output and self.source_host:
                self.on_output(f'{route.name} · {self.source_host}')
            return transfer(endpoint)
        except (LocalH3Error, httpx.HTTPError):
            route.failed()
            raise
        finally:
            self.source_host = ''

    def _package(self, client, prefix, artifact, directory):
        url = prefix + artifact.path
        target = directory / artifact.filename
        self.transfer = PackageTransfer(url)
        try:
            modelscope.download(client, url, target, size=artifact.size, sha256=artifact.sha256,
                                progress=self.transfer.update)
        finally:
            self.transfer = None
        return target

    def ensure_source(self) -> str:
        layout = self.layout
        if self.runtime_ready():
            return self._version()
        directory = layout.portable.parent
        directory.mkdir(parents=True, exist_ok=True)
        route = SourceRoute(config_root(), 'comfyui-portable', '/' + ORIGINS['github'] + PORTABLE.path)

        def portable(endpoint):
            prefix = ORIGINS['github']
            if endpoint != ORIGINS['comfyui-portable']:
                prefix = endpoint + '/' + prefix
            return (self._package(client, prefix, EXTRACTOR, directory),
                    self._package(client, prefix, PORTABLE, directory))

        try:
            client, owned = self._client_or_new()
            try:
                extractor, package = self._from_source(route, portable)
                wheel = self._from_source(
                    SourceRoute(config_root(), 'pypi', ORIGINS['pypi'] + MSVC.path),
                    lambda prefix: self._package(client, prefix, MSVC, directory))
            finally:
                if owned:
                    client.close()
            with tempfile.TemporaryDirectory(dir=directory) as stage:
                self._run([extractor, 'x', '-y', '-bsp0', '-o' + stage, package])
                bundle = Path(stage) / 'ComfyUI_windows_portable'
                if not (bundle / 'ComfyUI/main.py').is_file() or not (bundle / 'python_embeded/python.exe').is_file():
                    raise LocalH3Error('local_h3_source', detail=package.name)
                with ZipFile(wheel) as archive:
                    for name in MSVC_LIBRARIES:
                        data = archive.read('msvc_runtime-14.51.36231.data/data/' + name)
                        (bundle / 'python_embeded' / name).write_bytes(data)
                previous = Path(stage) / 'incomplete'
                if layout.portable.exists():
                    layout.portable.rename(previous)
                try:
                    bundle.rename(layout.portable)
                except OSError:
                    if previous.exists():
                        previous.rename(layout.portable)
                    raise
            package.unlink(missing_ok=True)
            wheel.unlink(missing_ok=True)
            return self._version()
        except (OSError, httpx.HTTPError) as error:
            raise LocalH3Error('local_h3_source', detail=type(error).__name__) from error

    def _version(self) -> str:
        path = self.layout.source / 'comfyui_version.py'
        try:
            for line in path.read_text(encoding='utf-8').splitlines():
                if line.startswith('__version__'):
                    return line.split('=', 1)[1].strip().strip('"\'')
        except OSError:
            pass
        return ''

    def runtime_ready(self) -> bool:
        return ((self.layout.source / 'main.py').is_file()
                and self._version() == catalog.COMFYUI_VERSION and self.env_ready())

    def env_ready(self) -> bool:
        return (self.layout.python.is_file() and (self.layout.portable / 'ready').is_file()
                and all(self.layout.python.with_name(name).is_file() for name in MSVC_LIBRARIES))

    def ensure_env(self) -> None:
        marker = self.layout.portable / 'ready'
        marker.unlink(missing_ok=True)
        self._run([self.layout.python, '-s', '-X', 'utf8', '-c',
                   'import torch, torchvision, torchaudio; print(torch.__version__, torch.version.cuda)'])
        marker.touch()

    def _client_or_new(self) -> tuple[httpx.Client, bool]:
        if self._client is not None:
            return self._client, False
        return httpx.Client(follow_redirects=True, timeout=httpx.Timeout(120, connect=20)), True

    def model_files(self, capabilities=None, reference: bool = False) -> list[catalog.Artifact]:
        selected = list(capabilities) if capabilities else list(catalog.DEFAULT_CAPABILITIES)
        if reference:
            selected.append('r2v')
        return list(catalog.artifacts_for(selected))

    def capability_ready(self, capability: str, files) -> bool:
        spec = next((item for item in self.capabilities if item.id == capability), None)
        return spec is not None and all(self.layout.has_weight(item) for item in (*spec.artifacts, *self.common))

    def weights_ready(self, capabilities=None, reference: bool = False) -> bool:
        return all(self.layout.has_weight(artifact) for artifact in self.model_files(capabilities, reference))

    def ensure_models(self, *, capabilities=None, reference: bool = False,
                      progress: Callable[[str, int, int], None] | None = None) -> dict[str, str]:
        layout = self.layout
        layout.models.mkdir(parents=True, exist_ok=True)
        client, owned = self._client_or_new()
        try:
            files = self.model_files(capabilities, reference)
            total = sum(artifact.size for artifact in files)
            finished = 0
            results = {}
            routes = {}
            for artifact in files:
                url = self.artifact_url(artifact)
                offset = finished

                def report(done: int, _size: int, *, name=artifact.path, base=offset) -> None:
                    if progress:
                        progress(name, base + done, total)

                destination = layout.models / artifact.path
                existing = layout.weight(artifact)
                if modelscope.verify(existing, artifact.size, artifact.sha256):
                    remember_verified_weight(existing, artifact)
                    report(artifact.size, artifact.size)
                    results[artifact.path] = 'reused'
                else:
                    remaining = modelscope.remaining_bytes(destination, artifact.size, artifact.sha256)
                    require_space(layout.models, local_hardware.disk_free_bytes(layout.models), remaining)
                    name = 'huggingface' if url.startswith(ORIGINS['huggingface'] + '/') else 'modelscope'
                    if name == 'huggingface' and hub_offline():
                        raise LocalH3Error('local_h3_download', path=artifact.path)
                    suffix = url.removeprefix(ORIGINS[name])
                    if name not in routes:
                        routes[name] = SourceRoute(config_root(), name, suffix)

                    def transfer(endpoint):
                        return modelscope.download(client, endpoint + suffix, destination,
                                                   size=artifact.size, sha256=artifact.sha256, progress=report)

                    results[artifact.path] = self._from_source(routes[name], transfer)
                    remember_verified_weight(destination, artifact)
                finished += artifact.size
            if progress:
                progress('', total, total)
            return results
        finally:
            if owned:
                client.close()

    def status(self, *, capabilities=None, reference: bool = False,
               running: bool = False, port: int | None = None, pid: int | None = None) -> InstallStatus:
        source_version = self._version() if (self.layout.source / 'main.py').is_file() else None
        files = self.model_files(capabilities, reference)
        missing = [artifact.path for artifact in files if not self.layout.has_weight(artifact)]
        weights_bytes = 0
        for artifact in self.all_files:
            weight_path = self.layout.models / artifact.path
            if weight_path.is_file():
                weights_bytes += weight_path.stat().st_size
        enabled = self._enabled_capabilities()
        ready = {item.id: item.id in enabled and self.capability_ready(item.id, files)
                 for item in self.capabilities}
        available = not missing if capabilities or reference else any(ready.values())
        installed = source_version == catalog.COMFYUI_VERSION and self.env_ready() and available
        return InstallStatus(installed=installed, root=str(self.layout.root),
                             platform_ok=self.platform_ok, source_version=source_version,
                             env_ready=self.env_ready(), weights_ready=not missing,
                             weights_bytes=weights_bytes, missing=missing,
                             capabilities=ready,
                             running=running, port=port, pid=pid)

    def artifact_state(self) -> list[dict]:
        return [{'path': artifact.path, 'bytes': artifact.size,
                 'installed': self.layout.has_weight(artifact)}
                for artifact in self.all_files]

    def _enabled_capabilities(self) -> set[str]:
        state = _read_json(self.layout.state)
        ids = {item.id for item in self.capabilities}
        stored = state.get('enabledCapabilities')
        if stored is None:
            return {capability for capability in ids
                    if self.capability_ready(capability, ())}
        return {capability for capability in stored if capability in ids}

    def _write_enabled(self, enabled: set[str]) -> None:
        state = _read_json(self.layout.state)
        state['enabledCapabilities'] = sorted(enabled)
        state['capabilities'] = sorted(enabled)
        self.layout.state.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')

    def uninstall(self, *, capabilities=None, models: bool = False,
                  framework: bool = False) -> InstallStatus:
        """Remove selected capabilities, all weights, or the inference runtime."""
        layout = self.layout
        layout.ensure()
        enabled = self._enabled_capabilities()
        if framework:
            if (layout.root / 'runtime').exists():
                shutil.rmtree(layout.root / 'runtime')
            layout.runtime_state.unlink(missing_ok=True)
        if models:
            for artifact in self.all_files:
                (layout.models / artifact.path).unlink(missing_ok=True)
            enabled = set()
        elif capabilities:
            selected = set(capabilities)
            unknown = selected - {item.id for item in self.capabilities}
            if unknown:
                raise ValueError(f'unknown local H3 capability: {sorted(unknown)[0]}')
            remaining = enabled - selected
            needed = {artifact.path for capability in remaining
                      for artifact in next(item for item in self.capabilities
                                           if item.id == capability).artifacts}
            for capability in selected:
                for artifact in next(item for item in self.capabilities
                                     if item.id == capability).artifacts:
                    if artifact.path not in needed:
                        (layout.models / artifact.path).unlink(missing_ok=True)
            enabled = remaining
        self._write_enabled(enabled)
        return self.status()

    def install(self, *, accept_license: bool, capabilities=None, reference: bool = False,
                progress: Callable[[dict], None] | None = None) -> InstallStatus:
        if not self.platform_ok:
            raise LocalH3Error('local_h3_platform')
        if not accept_license:
            raise LocalH3Error('local_h3_license')
        files = self.model_files(capabilities, reference)
        require_space(*installation_space(self.layout.root, self.layout.models, files, self.runtime_ready(),
                                          verify=True,
                                          runtime_cached=runtime_space(self.layout.root, self.runtime_ready())['cachedBytes']))
        total = catalog.artifact_bytes(files)
        self.layout.ensure()
        state = _read_json(self.layout.state)
        started = int(time.time())
        selected = list(capabilities) if capabilities else list(catalog.DEFAULT_CAPABILITIES)
        if reference and 'r2v' not in selected:
            selected.append('r2v')
        state.update({'startedAt': started, 'comfyuiVersion': catalog.COMFYUI_VERSION,
                      'capabilities': selected})

        def emit(step: str, **extra) -> None:
            state['step'] = step
            state.update(extra)
            self.layout.state.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
            if progress:
                progress({'step': step, **extra})

        emit('source')
        version = self.ensure_source()
        if version != catalog.COMFYUI_VERSION:
            raise LocalH3Error('local_h3_source', detail=f'ComfyUI {version} != {catalog.COMFYUI_VERSION}')
        emit('environment')
        self.ensure_env()
        emit('weights', total=total, artifact='', downloaded=0, percent=0)
        self.ensure_models(capabilities=capabilities, reference=reference,
                           progress=lambda name, done, total: emit(
                               'weights', artifact=name, downloaded=done, total=total,
                               percent=round(done * 100 / total) if total else 0))
        state.update({'installedAt': int(time.time()), 'step': 'installed',
                      'downloaded': total, 'percent': 100,
                      'enabledCapabilities': sorted(self._enabled_capabilities() | set(selected))})
        self.layout.state.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        if progress:
            progress({'step': 'installed'})
        return self.status(capabilities=capabilities, reference=reference)
