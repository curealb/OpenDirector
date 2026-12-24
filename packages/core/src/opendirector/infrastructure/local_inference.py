import asyncio
from collections.abc import Callable, KeysView
from contextlib import contextmanager, suppress
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import platform
import secrets
import signal
import socket
import sys
from typing import Literal

from filelock import FileLock, Timeout
import httpx
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route
import uvicorn

from opendirector import local_hardware
from opendirector.workspace_directories import ensure_private
from opendirector.domain.providers.local_models import ERRORS, ModelRecipe, ProgressEvent, RuntimeSpec, load_catalog, local_error
from opendirector.local_download_sources import ORIGINS, SourceRoute, config_root
from opendirector.infrastructure.download_sources import sync_runtime
from opendirector.local_model_paths import huggingface_paths


WORKER = Path(__file__).with_name('local_model_worker.py')
RUNTIME_PROJECT = Path(__file__).parents[1] / 'domain' / 'local-omni-runtime'
GIB = 1024 ** 3
Progress = Callable[[ProgressEvent], None]


class LocalGatewayServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        yield


def _private_directory(path):
    try:
        return ensure_private(path)
    except ValueError as error:
        raise local_error('local_model_state') from error


def _atomic_json(path, value):
    temporary = path.with_name(path.name + '.' + secrets.token_hex(8))
    try:
        with temporary.open('x', encoding='utf-8') as output:
            temporary.chmod(0o600)
            json.dump(value, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class InferenceProcess:
    def __init__(self, process, child_pid, log, url, token, *, image_adapter=None):
        self.image_adapter = image_adapter
        self.process, self.child_pid, self.log = process, child_pid, log
        self.url, self.token = url, token

    @property
    def alive(self):
        return self.process.returncode is None

    async def stop(self):
        if self.process.stdin:
            self.process.stdin.close()
        with suppress(ProcessLookupError):
            os.killpg(self.child_pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(self.process.wait(), 12)
        except asyncio.TimeoutError:
            self.process.kill()
            await self.process.wait()
        finally:
            with suppress(ProcessLookupError):
                os.killpg(self.child_pid, signal.SIGKILL)
            self.log.close()


class LocalInferenceBackend:
    def __init__(self, repository):
        self.root = config_root(repository)
        self.catalog = getattr(self, 'catalog', None) or load_catalog()
        self.spec = self.catalog['runtime']
        self.runtime = self.root / self.spec['id']
        self.hf_home, self.cache = huggingface_paths()
        self.state_file = self.root / 'local-models.json'
        self.lock = None
        self.gateway = None
        self.gateway_task = None
        self.gateway_listener = None
        self.gateway_url = None
        self.python = self.runtime / 'bin/python'
        self.gateway_lock = asyncio.Lock()

    gpu: local_hardware.NvidiaGpu | None = None

    def memory_usage(self, device) -> dict[str, str | int | None] | None:
        """Sample the inference host independently of catalog and deployment refreshes."""
        if device['platform'] == 'Darwin' and device['arch'] == 'arm64':
            total = device['memoryBytes']
            used = local_hardware.unified_memory_used()
            name = None
        elif device['platform'] in ('Windows', 'Linux'):
            devices = local_hardware.nvidia_gpus(usage=True) or ()
            if self.gpu:
                gpu = next((item for item in devices if item.uuid == self.gpu.uuid), None)
            else:
                gpu = max(local_hardware.visible_gpus(devices), key=lambda item: item.vram_mb, default=None)
            if not gpu:
                return None
            name = gpu.name
            total = gpu.vram_mb << 20
            used = gpu.used_mb << 20 if gpu.used_mb is not None else None
        else:
            return None
        if not total or total < 0:
            return None
        return {'gpuName': name, 'totalBytes': total,
                'usedBytes': used if used is not None and 0 <= used <= total else None}

    def disk_space(self) -> dict[str, int]:
        return {'runtimeFreeBytes': local_hardware.disk_free_bytes(self.runtime),
                'weightsFreeBytes': local_hardware.disk_free_bytes(self.cache)}

    def device(self) -> dict[str, str | int | bool | None]:
        host = local_hardware.host()
        mac_version = platform.mac_ver()[0]
        is_supported = (
            host.system == 'Darwin' and host.arch == 'arm64'
            and sys.version_info[:2] == (3, 12) and bool(mac_version)
            and int(mac_version.split('.')[0]) >= 15
        )
        return {'supported': is_supported, 'platform': host.system, 'arch': host.arch,
                'memoryBytes': host.memory_bytes, **self.disk_space()}

    def open(self):
        _private_directory(self.root)
        _private_directory(self.root / 'logs')
        self.lock = self.lock or FileLock(self.root / 'manager.lock', timeout=0, thread_local=False)
        try:
            self.lock.acquire()
        except Timeout:
            raise local_error('local_model_locked') from None
        try:
            if self.state_file.is_symlink():
                raise ValueError()
            value = json.loads(self.state_file.read_text()) if self.state_file.exists() else {'version': 1, 'deployments': []}
            if not isinstance(value, dict) or value.get('version') != 1 or not isinstance(value.get('deployments'), list):
                raise ValueError()
            recipes = {item['id']: item for item in self.catalog['models']}
            cache_changed = value.get('cache') != str(self.cache)
            for record in value['deployments']:
                recipe = recipes.get(record['recipeId'])
                if not recipe:
                    continue
                stale = record.get('installed') and record.get('snapshot') != str(self.snapshot_directory(recipe))
                if cache_changed or stale:
                    status = self.cache_status(recipe)
                    if 'cache' in value or record.get('installed') or status['installed']:
                        record.update(status)
            return value['deployments']
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            self.lock.release()
            raise local_error('local_model_state') from None

    def save(self, deployments):
        _atomic_json(self.state_file, {'version': 1, 'cache': str(self.cache), 'deployments': deployments})

    def environment(self):
        env = {key: value for key, value in os.environ.items()
               if key not in {'PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV', 'VLLM_API_KEY', 'OPENDIRECTOR_OMNI_PYTHON'}
               and not key.startswith('UV_')}
        env.update(HF_HOME=str(self.hf_home), HF_HUB_CACHE=str(self.cache),
                   HF_MODULES_CACHE=str(self.root / 'cache' / 'hf-modules'),
                   XDG_CACHE_HOME=str(self.root / 'cache'), TORCH_HOME=str(self.root / 'cache' / 'torch'),
                   PIP_CACHE_DIR=str(self.root / 'cache' / 'pip'),
                   VLLM_METAL_BACKEND='mps',
                   PYTORCH_ENABLE_MPS_FALLBACK='0', VLLM_USE_HW_AGNOSTIC='1',
                   VLLM_WORKER_MULTIPROC_METHOD='spawn', VLLM_OMNI_TARGET_DEVICE='cpu',
                   PYTHONUNBUFFERED='1', PYTHONDONTWRITEBYTECODE='1',
                   HF_HUB_DISABLE_PROGRESS_BARS='0')
        return env

    async def _run(self, arguments, *, log_id, on_progress=None, timeout=None, env=None):
        log_path = self.root / 'logs' / (log_id + '.log')
        with log_path.open('ab') as log:
            log_path.chmod(0o600)
            process = await asyncio.create_subprocess_exec(sys.executable, '-I', '-B', str(WORKER), 'run', *map(str, arguments),
                env=env or self.environment(), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE if on_progress else log, stderr=log, start_new_session=True)
            try:
                async with asyncio.timeout(timeout):
                    if on_progress:
                        while line := await process.stdout.readline():
                            if len(line) > 65536:
                                raise ValueError('Oversized runtime control message')
                            try:
                                on_progress(json.loads(line))
                            except (ValueError, TypeError):
                                log.write(line)
                    code = await process.wait()
                    if code:
                        raise RuntimeError('Inference subprocess failed')
            finally:
                process.stdin.close()
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    await asyncio.wait_for(process.wait(), 10)
                except asyncio.TimeoutError:
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    await process.wait()

    async def prepare(self, spec: RuntimeSpec, *, on_progress: Progress = lambda value: None) -> None:
        if not self.device()['supported']:
            raise local_error('local_model_platform')
        await self.prepare_runtime(spec, RUNTIME_PROJECT, on_progress)

    async def prepare_runtime(self, spec: RuntimeSpec, project: Path, on_progress: Progress, *,
                              managed_python: bool = False) -> None:
        marker = self.runtime / 'manifest.json'
        if spec != self.spec or self.runtime.is_symlink():
            raise local_error('local_model_runtime')
        prepared = self.runtime_intact()
        try:
            if version('uv') != spec['uvVersion']:
                raise local_error('local_model_runtime')
        except PackageNotFoundError:
            raise local_error('local_model_runtime') from None
        for filename, field in [('pyproject.toml', 'projectSha256'), ('uv.lock', 'lockSha256')]:
            if hashlib.sha256((project / filename).read_bytes()).hexdigest() != spec[field]:
                raise local_error('local_model_runtime')
        if not prepared and self.disk_space()['runtimeFreeBytes'] < (20 if managed_python else 6) * GIB:
            raise local_error('local_model_disk')
        install_env = self.environment()
        install_env.update(UV_PROJECT_ENVIRONMENT=str(self.runtime),
            UV_CACHE_DIR=str(self.root / 'cache' / 'uv'), UV_NO_PROGRESS='1', UV_LINK_MODE='copy')
        if managed_python:
            install_env.update(UV_PYTHON_INSTALL_DIR=str(self.root / 'python'), UV_PYTHON_DOWNLOADS='automatic')
            interpreter = ['--python', spec['python']]
        else:
            install_env['UV_PYTHON_DOWNLOADS'] = 'never'
            interpreter = ['--python', getattr(sys, '_base_executable', sys.executable), '--no-managed-python']
        repairs = self.missing_packages() if self.python.is_file() else []
        on_progress({'phase': 'installing_dependencies'})
        marker.unlink(missing_ok=True)

        async def interpreter_sample():
            process = await asyncio.create_subprocess_exec(
                sys.executable, '-I', '-B', '-m', 'uv', 'python', 'list', spec['python'],
                '--only-downloads', '--output-format', 'json', stdout=asyncio.subprocess.PIPE, env=install_env)
            output, _ = await process.communicate()
            prefix = ORIGINS['python']
            if not process.returncode:
                for item in json.loads(output):
                    url = item.get('url') or ''
                    if url.startswith(prefix + '/'):
                        return url[len(prefix):]
            return None

        async def install(directory, offline, python_source=None):
            args = [sys.executable, '-I', '-B', '-m', 'uv', 'sync', '--frozen', '--no-dev',
                    '--no-editable', '--project', directory, *interpreter]
            for package in repairs:
                args.extend(['--reinstall-package', package])
            if offline:
                args.append('--offline')
            env = install_env.copy()
            if python_source:
                env['UV_PYTHON_INSTALL_MIRROR'] = python_source
            await self._run(args, log_id='runtime', timeout=3600, env=env)

        async with asyncio.timeout(3600):
            await sync_runtime(self.root, project, install, managed=interpreter_sample if managed_python else None)
        on_progress({'phase': 'checking_environment'})
        try:
            await self._run([self.python, '-I', '-B', WORKER, 'verify', json.dumps(spec['versions'])],
                            log_id='runtime', timeout=90 if managed_python else 30)
        except Exception:
            marker.unlink(missing_ok=True)
            raise
        _atomic_json(marker, spec)

    @property
    def site_packages(self) -> Path:
        return self.runtime / 'lib' / ('python' + self.spec['python']) / 'site-packages'

    def missing_packages(self) -> list[str]:
        site = self.site_packages
        files = {name: name.replace('-', '_') + '/__init__.py' for name in self.spec['versions']}
        if 'mlx' in files:
            files['mlx'] = 'mlx/core.cpython-' + self.spec['python'].replace('.', '') + '-darwin.so'
        if 'vllm-metal' in files:
            files['vllm-metal'] = 'vllm_metal/pytorch_backend/omni.py'
        missing = [name for name, path in files.items() if not (site / path).is_file()]
        if 'vllm-metal' not in files and not (self.runtime / 'bin/vllm').is_file() and 'vllm' not in missing:
            missing.append('vllm')
        return missing

    def runtime_intact(self) -> bool:
        try:
            if self.runtime.is_symlink() or not self.python.is_file() or not os.access(self.python, os.X_OK):
                return False
            if json.loads((self.runtime / 'manifest.json').read_text()) != self.spec or self.missing_packages():
                return False
            if 'vllm-metal' in self.spec['versions']:
                adapter = self.site_packages / 'vllm_metal/pytorch_backend/models/yue2.py'
                return adapter.read_bytes() == WORKER.with_name('metal_yue2.py').read_bytes()
            return True
        except (OSError, ValueError):
            return False

    def cached_weights(self, artifacts: KeysView[tuple[str, str]]) -> dict[tuple[str, str], tuple[str, int, bool]]:
        cache = self.cache.resolve()
        result = {}
        for model_id, revision in artifacts:
            folder = cache / ('models--' + model_id.replace('/', '--'))
            snapshot = folder / 'snapshots' / revision
            if not snapshot.is_dir() or snapshot.resolve() != snapshot:
                continue
            files = {}
            complete = True
            for entry in snapshot.rglob('*'):
                if entry.is_dir() and not entry.is_symlink():
                    continue
                target = entry.resolve()
                if not (target.is_relative_to(folder) or target.is_relative_to(cache / 'blobs')) or not target.is_file():
                    complete = False
                    continue
                stat = target.stat()
                files[stat.st_dev, stat.st_ino] = stat.st_size
            result[model_id, revision] = str(snapshot), sum(files.values()), complete and bool(files)
        return result

    @property
    def cleanup_python(self) -> Path | None:
        python = self.python
        if not self.runtime.is_symlink() and python.is_file() and os.access(python, os.X_OK):
            return python
        return None

    async def remove_weights(self, model_id: str, revision: str) -> None:
        python = self.cleanup_python
        if python is None:
            raise local_error('local_weights_changed')
        try:
            await self._run([python, '-I', '-B', WORKER, 'remove-revision', model_id, revision],
                            log_id='runtime', timeout=60)
        except (OSError, RuntimeError, TimeoutError) as error:
            raise local_error('local_weights_changed') from error

    async def _hub_download(self, args, sample, log_id, on_progress):
        route = SourceRoute(self.root, 'huggingface', sample)
        endpoint = await route.select()
        env = self.environment()
        env['HF_ENDPOINT'] = endpoint
        if endpoint != ORIGINS['huggingface']:
            env['HF_HUB_DISABLE_IMPLICIT_TOKEN'] = '1'
            for key in ('HF_TOKEN', 'HUGGING_FACE_HUB_TOKEN', 'HF_TOKEN_PATH'):
                env.pop(key, None)

        def progress(value):
            if 'sourceFailure' not in value:
                on_progress(value)
            else:
                route.failed()

        await self._run([self.python, '-I', '-B', WORKER, *args], env=env,
                        log_id=log_id, on_progress=progress)

    async def download(self, recipe: ModelRecipe, revision: str | None, on_progress: Progress, *,
                       log_id: str | None = None) -> tuple[str, str]:
        self.cache.mkdir(parents=True, exist_ok=True)
        if recipe.get('requiredFiles') and self.weights_available(recipe):
            return str(self.snapshot_directory(recipe)), recipe['revision']
        receipt: ProgressEvent = {}

        def progress(value: ProgressEvent) -> None:
            if value.get('artifact') == recipe['modelId']:
                receipt.update(value)
            on_progress(value)

        pinned = revision or recipe['revision'] or ''
        await self._hub_download(['download', recipe['modelId'], pinned, json.dumps(recipe.get('dependencies', []))],
                                 (recipe['modelId'], pinned), log_id or recipe['id'], progress)
        snapshot, resolved_revision = receipt.get('snapshot'), receipt.get('revision')
        if not isinstance(snapshot, str) or not isinstance(resolved_revision, str):
            raise local_error('local_model_download')
        return snapshot, resolved_revision

    async def download_adapter(self, recipe: ModelRecipe, on_progress: Progress, *,
                               log_id: str | None = None) -> None:
        if self.adapter_path(recipe).exists():
            raise local_error('local_model_start')
        adapter = recipe['optionalAdapter']
        sample = f"/{adapter['modelId']}/resolve/{adapter['revision']}/{adapter['file']}"
        await self._hub_download(['download-adapter', json.dumps(adapter)], sample, log_id or recipe['id'], on_progress)

    def adapter_path(self, recipe: ModelRecipe) -> Path:
        adapter = recipe['optionalAdapter']
        manual = self.root / 'adapters' / recipe['id'] / adapter['file']
        return manual if manual.exists() else self.snapshot_directory(adapter) / adapter['file']

    def acceleration(self, recipe: ModelRecipe) -> Literal['available', 'missing']:
        path = self.adapter_path(recipe)
        size = recipe['optionalAdapter']['bytes']
        try:
            return 'available' if path.is_file() and path.stat().st_size == size else 'missing'
        except OSError:
            return 'missing'

    def snapshot_directory(self, artifact):
        return self.cache / ('models--' + artifact['modelId'].replace('/', '--')) / 'snapshots' / artifact['revision']

    def cache_status(self, recipe):
        if self.weights_complete(recipe):
            return dict(installed=True, snapshot=str(self.snapshot_directory(recipe)),
                        revision=recipe['revision'], totalBytes=recipe['downloadBytes'])
        return dict(installed=False, snapshot=None, revision=None, totalBytes=None)

    def weights_complete(self, recipe):
        if not self.weights_available(recipe):
            return False
        for item in (recipe, *recipe.get('dependencies', [])):
            if item.get('requiredFiles'):
                continue
            path = self.snapshot_directory(item)
            expected = item['downloadBytes'] - sum(dep['downloadBytes'] for dep in item.get('dependencies', []))
            if sum(file.stat().st_size for file in path.rglob('*') if file.is_file()) != expected:
                return False
        return True

    def weights_available(self, recipe):
        try:
            for artifact in (recipe, *recipe.get('dependencies', [])):
                directory = self.snapshot_directory(artifact)
                if not directory.is_dir():
                    return False
                for name in artifact.get('requiredFiles', []):
                    path = directory / name
                    if not path.is_file() or not path.stat().st_size:
                        return False
            return True
        except OSError:
            return False

    async def launch(self, recipe, snapshot):
        token = secrets.token_hex(32)
        snapshot = Path(snapshot)
        expected = self.cache / ('models--' + recipe['modelId'].replace('/', '--')) / 'snapshots' / snapshot.name
        if recipe.get('requiredFiles'):
            expected = self.snapshot_directory(recipe)
            if not self.weights_available(recipe):
                raise local_error('local_model_download')
        if snapshot.resolve() != expected.resolve() or not snapshot.is_dir():
            raise local_error('local_model_download')
        env = self.environment()
        voices = _private_directory(_private_directory(self.root / 'voices') / recipe['id'])
        env.update(VLLM_API_KEY=token, HF_HUB_OFFLINE='1', SPEAKER_SAMPLES_DIR=str(voices))
        args = list(recipe['args'])
        overrides = {}
        if '--hf-overrides' in args:
            index = args.index('--hf-overrides')
            overrides.update(json.loads(args[index + 1]))
            del args[index:index + 2]
        for dependency in recipe.get('dependencies', []):
            path = self.snapshot_directory(dependency)
            if not path.is_dir():
                raise local_error('local_model_download')
            overrides[dependency['configKey']] = str(path)
        if overrides:
            args.extend(['--hf-overrides', json.dumps(overrides)])
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        image_adapter = None
        entrypoint = ['-m', 'vllm_omni.entrypoints.cli.main']
        if recipe.get('metalDeploy'):
            args.extend(['--deploy-config', str(RUNTIME_PROJECT / recipe['metalDeploy'])])
        elif recipe['modelId'] == 'BreezeBlue/Breeze-TTS-2':
            if recipe.get('backend') != 'cuda':
                env['TORCHDYNAMO_DISABLE'] = '1'
                args.extend(['--deploy-config', str(RUNTIME_PROJECT / 'breeze_tts_2_mps.yaml')])
            entrypoint = [str(WORKER.parent / 'local_breeze' / 'serve.py')]
        elif recipe.get('backend') == 'cuda':
            entrypoint = [str(self.runtime / 'bin/vllm')]
        elif recipe['id'] == 'qwen3-asr-0.6b':
            env.update(VLLM_METAL_BACKEND='mlx', VLLM_USE_HW_AGNOSTIC='0')
            entrypoint = ['-m', 'vllm.entrypoints.cli.main']
        elif recipe['id'] == 'moss-transcribe-diarize':
            entrypoint = [str(WORKER.parent / 'local_asr' / 'serve.py')]
        elif 'optionalAdapter' in recipe and recipe.get('accelerated', True):
            adapter = recipe['optionalAdapter']
            path = self.adapter_path(recipe)
            if recipe.get('accelerated') or path.exists() or path.is_symlink():
                if not path.is_file() or path.stat().st_size != adapter['bytes']:
                    with (self.root / 'logs' / (recipe['id'] + '.log')).open('a') as log:
                        log.write(f"Invalid adapter file: {adapter['file']}\n")
                    raise local_error('local_model_start')
                entrypoint = [str(WORKER.parent / 'local_moss_image' / 'serve.py'),
                              str(path.absolute()), adapter['sha256']]
                image_adapter = {'id': adapter['id'], 'sampling': adapter['sampling']}
        arguments = [str(self.python), '-I', '-B', *entrypoint, 'serve', str(snapshot),
                     '--served-model-name', recipe['modelId'], '--host', '127.0.0.1', '--port', str(port), *args]
        return await self.spawn_worker(recipe, arguments, env, port, token, image_adapter)

    async def spawn_worker(self, recipe, arguments, env, port, token, image_adapter=None):
        log_path = self.root / 'logs' / (recipe['id'] + '.log')
        log = log_path.open('ab')
        log_path.chmod(0o600)
        process = await asyncio.create_subprocess_exec(arguments[0], '-I', '-B', str(WORKER), 'serve', *arguments,
            env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=log, start_new_session=True)
        try:
            value = json.loads(await asyncio.wait_for(process.stdout.readline(), 10))
            return InferenceProcess(process, int(value['childPid']), log, f'http://127.0.0.1:{port}', token,
                                    image_adapter=image_adapter)
        except BaseException:
            if process.stdin:
                process.stdin.close()
            with suppress(ProcessLookupError):
                process.terminate()
            await process.wait()
            log.close()
            raise

    async def ready(self, process: InferenceProcess, recipe: ModelRecipe, *, timeout: float | None = None,
                    on_progress: Progress = lambda value: None) -> None:
        if timeout is None:
            timeout = recipe.get('startupTimeoutSeconds', 600)
        on_progress({'phase': 'waiting_service'})
        async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
            async with asyncio.timeout(timeout):
                while process.alive:
                    try:
                        health = await client.get(process.url + '/health', headers={'Authorization': 'Bearer ' + process.token})
                        if health.status_code == 200:
                            on_progress({'phase': 'checking_service'})
                        models = await client.get(process.url + '/v1/models', headers={'Authorization': 'Bearer ' + process.token})
                        if health.status_code == 200 and models.status_code == 200 and any(
                                item.get('id') == recipe['modelId'] for item in models.json().get('data', [])):
                            return
                    except (httpx.HTTPError, ValueError, TypeError):
                        pass
                    await asyncio.sleep(1)
        raise local_error('local_model_start')

    async def start_gateway(self, acquire):
        async with self.gateway_lock:
            return await self._start_gateway(acquire)

    async def _start_gateway(self, acquire):
        if self.gateway_url:
            return self.gateway_url
        async def proxy(request):
            path = request.path_params['path']
            if '..' in path.split('/'):
                return JSONResponse({'error': 'Invalid path'}, status_code=400)
            try:
                target, token, release = acquire(request.path_params['deployment_id'], request.headers.get('authorization', ''))
            except Exception as error:
                from opendirector.domain.projects import ProjectError
                if not isinstance(error, ProjectError):
                    raise
                language = 0 if request.headers.get('accept-language', '').lower().startswith('zh') else 1
                return JSONResponse({'error': {'code': error.code, 'message': ERRORS[error.code][language]}}, status_code=error.status)
            client = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(1800, connect=5), follow_redirects=False)
            try:
                headers = {key: value for key, value in request.headers.items()
                           if key.lower() in {'content-type', 'accept'}}
                headers['Authorization'] = 'Bearer ' + token
                upstream = client.build_request(request.method, target + '/v1/' + path,
                    params=request.query_params, headers=headers, content=request.stream())
                response = await client.send(upstream, stream=True)
                cleaned = False
                async def cleanup():
                    nonlocal cleaned
                    if cleaned:
                        return
                    cleaned = True
                    release()
                    try:
                        await response.aclose()
                    finally:
                        await client.aclose()
                async def body():
                    try:
                        async for chunk in response.aiter_raw():
                            yield chunk
                    finally:
                        await cleanup()
                return StreamingResponse(body(), status_code=response.status_code,
                    headers={key: value for key, value in response.headers.items()
                             if key.lower() in {'content-type', 'content-length', 'content-disposition'}},
                    background=BackgroundTask(cleanup))
            except BaseException:
                await client.aclose()
                release()
                raise
        app = Starlette(routes=[Route('/{deployment_id}/v1/{path:path}', proxy, methods=['GET', 'POST', 'DELETE'])])
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(128)
        self.gateway_listener = listener
        self.gateway = LocalGatewayServer(uvicorn.Config(app, host='127.0.0.1', access_log=False,
            log_level='warning', lifespan='off', timeout_graceful_shutdown=2))
        self.gateway_task = asyncio.create_task(self.gateway.serve(sockets=[listener]))
        while not self.gateway.started:
            if self.gateway_task.done():
                await self.gateway_task
                raise local_error('local_model_start')
            await asyncio.sleep(0.01)
        self.gateway_url = f'http://127.0.0.1:{listener.getsockname()[1]}'
        return self.gateway_url

    async def close(self):
        if self.gateway:
            self.gateway.should_exit = True
            await self.gateway_task
        if self.gateway_listener:
            self.gateway_listener.close()
        if self.lock and self.lock.is_locked:
            self.lock.release()
