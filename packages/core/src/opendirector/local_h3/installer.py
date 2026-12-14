"""Install the managed ComfyUI runtime and its ModelScope weights."""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import httpx

from opendirector.local_h3 import catalog, modelscope
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_hardware import disk_free_bytes

TORCH_VERSION = '2.13.0+cu130'
TORCHVISION_VERSION = '0.28.0+cu130'
TORCHAUDIO_VERSION = '2.11.0+cu130'
TORCH_INDEX = 'https://download.pytorch.org/whl/cu130'


@dataclass
class Layout:
    root: Path

    @property
    def source(self) -> Path: return self.root / 'runtime' / 'comfyui'
    @property
    def venv(self) -> Path: return self.root / 'runtime' / 'venv'
    @property
    def python(self) -> Path: return self.venv / 'Scripts' / 'python.exe'
    @property
    def models(self) -> Path: return self.root / 'models'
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
    local = os.environ.get('LOCALAPPDATA')
    return (Path(local) if local else Path.home() / '.local' / 'share') / 'OpenDirector'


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


def default_root() -> Path:
    explicit = os.environ.get('OPENDIRECTOR_LOCAL_H3_ROOT')
    if explicit:
        return Path(explicit).expanduser()
    saved = saved_root()
    if saved is not None:
        return saved
    return _base_dir() / 'local-h3'


def requirements_without_torch(text: str) -> str:
    """Drop the torch wheels installed from the CUDA index, keep torchsde etc."""
    lines = [line for line in text.splitlines()
             if line.strip() and line.strip() not in {'torch', 'torchvision', 'torchaudio'}
             and not line.strip().startswith('#')]
    return '\n'.join(lines) + '\n'


class Installer:
    def __init__(self, root: Path | None = None, *, python: str | None = None, client: httpx.Client | None = None):
        self.layout = Layout(Path(root) if root else default_root())
        self.python = python or sys.executable
        self._client = client

    @property
    def platform_ok(self) -> bool:
        return catalog.supported_host(platform.system(), platform.machine())

    def _run(self, args, cwd: Path | None = None) -> subprocess.CompletedProcess:
        process = subprocess.run([str(item) for item in args], cwd=str(cwd) if cwd else None,
                                 capture_output=True, text=True,
                                 env={**os.environ, 'PYTHONIOENCODING': 'utf-8', 'PIP_DISABLE_PIP_VERSION_CHECK': '1'})
        if process.returncode != 0:
            detail = (process.stderr or process.stdout or '').strip().splitlines()
            raise LocalH3Error('local_h3_python', detail=detail[-1] if detail else f'exit {process.returncode}')
        return process

    def ensure_source(self) -> str:
        source = self.layout.source
        if (source / 'main.py').is_file():
            return self._version()
        source.parent.mkdir(parents=True, exist_ok=True)
        errors = []
        for mirror in catalog.COMFYUI_MIRRORS:
            if source.exists():
                shutil.rmtree(source, ignore_errors=True)
            try:
                self._run(['git', '-c', 'http.sslBackend=openssl', '-c', 'http.version=HTTP/1.1',
                           'clone', '--depth', '1', mirror, source])
                self._run(['git', '-C', source, 'fetch', '--depth', '1', 'origin', catalog.COMFYUI_COMMIT])
                self._run(['git', '-C', source, 'checkout', '--detach', catalog.COMFYUI_COMMIT])
                return self._version()
            except (LocalH3Error, OSError) as error:
                errors.append(f'{mirror}: {error}')
        raise LocalH3Error('local_h3_source', detail=errors[-1] if errors else 'no mirror reachable')

    def _version(self) -> str:
        path = self.layout.source / 'comfyui_version.py'
        try:
            for line in path.read_text(encoding='utf-8').splitlines():
                if line.startswith('__version__'):
                    return line.split('=', 1)[1].strip().strip('"\'')
        except OSError:
            pass
        return ''

    def env_ready(self) -> bool:
        return self.layout.python.is_file() and (self.layout.venv / 'torch-installed.txt').is_file() \
            and (self.layout.venv / 'requirements-installed.txt').is_file()

    def _imports(self, module: str) -> bool:
        if not self.layout.python.is_file():
            return False
        probe = subprocess.run([str(self.layout.python), '-c', f'import {module}'], capture_output=True, text=True)
        return probe.returncode == 0

    def ensure_env(self) -> None:
        layout = self.layout
        if not layout.python.is_file():
            self._run([self.python, '-m', 'venv', layout.venv])
            self._run([layout.python, '-m', 'pip', 'install', '--upgrade', 'pip'])
        if not (layout.venv / 'torch-installed.txt').is_file():
            if self._imports('torch'):
                (layout.venv / 'torch-installed.txt').write_text('preinstalled', encoding='utf-8')
            else:
                self._run([layout.python, '-m', 'pip', 'install', '--no-cache-dir', '--index-url', TORCH_INDEX,
                           f'torch=={TORCH_VERSION}', f'torchvision=={TORCHVISION_VERSION}',
                           f'torchaudio=={TORCHAUDIO_VERSION}'])
                (layout.venv / 'torch-installed.txt').write_text(TORCH_VERSION, encoding='utf-8')
        if not (layout.venv / 'requirements-installed.txt').is_file():
            requirements = layout.source / 'requirements.txt'
            filtered = layout.venv / 'requirements-no-torch.txt'
            filtered.write_text(requirements_without_torch(requirements.read_text(encoding='utf-8')),
                                encoding='utf-8')
            self._run([layout.python, '-m', 'pip', 'install', '--no-cache-dir', '-r', filtered])
            (layout.venv / 'requirements-installed.txt').write_text(requirements.read_text(encoding='utf-8'), encoding='utf-8')

    def _client_or_new(self) -> tuple[httpx.Client, bool]:
        if self._client is not None:
            return self._client, False
        return httpx.Client(follow_redirects=True, timeout=httpx.Timeout(120, connect=20)), True

    def model_files(self, capabilities=None, reference: bool = False) -> list[catalog.Artifact]:
        selected = list(capabilities) if capabilities else ['t2v', 'i2v', 'flf2v']
        if reference:
            selected.append('r2v')
        return list(catalog.artifacts_for(selected))

    def capability_ready(self, capability: str, files) -> bool:
        capability_spec = next((item for item in catalog.CAPABILITIES if item.id == capability), None)
        return bool(capability_spec) and all(
            (self.layout.models / artifact.path).is_file()
            and (self.layout.models / artifact.path).stat().st_size == artifact.size
            for artifact in capability_spec.artifacts) and all(
            (self.layout.models / artifact.path).is_file()
            and (self.layout.models / artifact.path).stat().st_size == artifact.size
            for artifact in catalog.COMMON_ARTIFACTS)

    def weights_ready(self, capabilities=None, reference: bool = False) -> bool:
        return all((self.layout.models / artifact.path).is_file()
                   and (self.layout.models / artifact.path).stat().st_size == artifact.size
                   for artifact in self.model_files(capabilities, reference))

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
            for artifact in files:
                url = modelscope.resolve_url(catalog.MODELSCOPE_REPO, catalog.MODELSCOPE_REVISION, artifact.path)
                offset = finished

                def report(done: int, _size: int, *, name=artifact.path, base=offset) -> None:
                    if progress:
                        progress(name, base + done, total)

                results[artifact.path] = modelscope.download(
                    client, url, layout.models / artifact.path, size=artifact.size, sha256=artifact.sha256,
                    progress=report)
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
        missing = [artifact.path for artifact in files
                   if not (self.layout.models / artifact.path).is_file()
                   or (self.layout.models / artifact.path).stat().st_size != artifact.size]
        weights_bytes = 0
        for artifact in catalog.artifacts_for(catalog.CAPABILITY_IDS):
            weight_path = self.layout.models / artifact.path
            if weight_path.is_file():
                weights_bytes += weight_path.stat().st_size
        enabled = self._enabled_capabilities()
        ready = {item.id: item.id in enabled and self.capability_ready(item.id, files)
                 for item in catalog.CAPABILITIES}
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
                 'installed': (self.layout.models / artifact.path).is_file()
                 and (self.layout.models / artifact.path).stat().st_size == artifact.size}
                for artifact in catalog.artifacts_for(catalog.CAPABILITY_IDS)]

    def _enabled_capabilities(self) -> set[str]:
        state = _read_json(self.layout.state)
        stored = state.get('enabledCapabilities')
        if stored is None:
            return {capability for capability in catalog.CAPABILITY_IDS
                    if self.capability_ready(capability, ())}
        return {capability for capability in stored if capability in catalog.CAPABILITY_IDS}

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
            for artifact in catalog.artifacts_for(catalog.CAPABILITY_IDS):
                (layout.models / artifact.path).unlink(missing_ok=True)
            enabled = set()
        elif capabilities:
            selected = set(capabilities)
            unknown = selected - set(catalog.CAPABILITY_IDS)
            if unknown:
                raise ValueError(f'unknown local H3 capability: {sorted(unknown)[0]}')
            remaining = enabled - selected
            needed = {artifact.path for capability in remaining
                      for artifact in next(item for item in catalog.CAPABILITIES
                                           if item.id == capability).artifacts}
            for capability in selected:
                for artifact in next(item for item in catalog.CAPABILITIES
                                     if item.id == capability).artifacts:
                    if artifact.path not in needed:
                        (layout.models / artifact.path).unlink(missing_ok=True)
            enabled = remaining
        self._write_enabled(enabled)
        for folder in ('diffusion_models', 'text_encoders', 'vae', 'loras'):
            path = layout.models / folder
            try:
                path.rmdir()
            except OSError:
                pass
        return self.status()

    def install(self, *, accept_license: bool, capabilities=None, reference: bool = False,
                progress: Callable[[dict], None] | None = None) -> InstallStatus:
        if not self.platform_ok:
            raise LocalH3Error('local_h3_platform')
        if not accept_license:
            raise LocalH3Error('local_h3_license')
        needed = catalog.artifact_bytes(self.model_files(capabilities, reference)) + catalog.EXTRA_BYTES
        if disk_free_bytes(self.layout.root) < needed:
            raise LocalH3Error('local_h3_space', needed=f'{needed / 1024 ** 3:.0f}')
        self.layout.ensure()
        state = _read_json(self.layout.state)
        started = int(time.time())
        selected = list(capabilities) if capabilities else ['t2v', 'i2v', 'flf2v']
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
        emit('weights', total=needed, artifact='', downloaded=0, percent=0)
        self.ensure_models(capabilities=capabilities, reference=reference,
                           progress=lambda name, done, total: emit(
                               'weights', artifact=name, downloaded=done, total=total,
                               percent=round(done * 100 / total) if total else 0))
        state.update({'installedAt': int(time.time()), 'step': 'installed',
                      'downloaded': needed, 'percent': 100,
                      'enabledCapabilities': sorted(self._enabled_capabilities() | set(selected))})
        self.layout.state.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        if progress:
            progress({'step': 'installed'})
        return self.status(capabilities=capabilities, reference=reference)
