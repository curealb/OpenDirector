import asyncio
from collections.abc import KeysView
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

from filelock import FileLock, Timeout
import httpx
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route
import uvicorn

from opendirector import local_hardware
from opendirector.domain.providers.local_models import ERRORS, local_error


WORKER = Path(__file__).with_name('local_model_worker.py')
RUNTIME_PROJECT = Path(__file__).parents[1] / 'domain' / 'local-omni-runtime'
GIB = 1024 ** 3


class LocalGatewayServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        yield


def _private_directory(path):
    if path.is_symlink():
        raise local_error('local_model_state')
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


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
    def __init__(self, process, child_pid, log, url, token):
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
        self.root = Path(os.environ.get('OPENDIRECTOR_LOCAL_MODELS_ROOT',
                                       Path(repository) / '.opendirector' / 'local-inference'))
        self.runtime = self.root / 'runtime'
        self.hf_home = Path(os.environ.get('HF_HOME') or
                            Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'huggingface').expanduser().absolute()
        self.cache = Path(os.environ.get('HF_HUB_CACHE') or self.hf_home / 'hub').expanduser().absolute()
        self.state_file = self.root / 'local-models.json'
        self.lock = None
        self.gateway = None
        self.gateway_task = None
        self.gateway_listener = None
        self.gateway_url = None
        self.python = None
        self.gateway_lock = asyncio.Lock()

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
        self.lock = FileLock(self.root / 'manager.lock', timeout=0, thread_local=False)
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
            return value['deployments']
        except (OSError, ValueError, TypeError):
            self.lock.release()
            raise local_error('local_model_state') from None

    def save(self, deployments):
        _atomic_json(self.state_file, {'version': 1, 'deployments': deployments})

    def environment(self):
        env = {key: value for key, value in os.environ.items()
               if key not in {'PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV', 'VLLM_API_KEY'}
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

    async def prepare(self, spec, *, on_progress=lambda value: None):
        if not self.device()['supported']:
            raise local_error('local_model_platform')
        external = os.environ.get('OPENDIRECTOR_OMNI_PYTHON')
        self.python = Path(external) if external else self.runtime / 'bin' / 'python'
        marker = self.runtime / 'manifest.json'
        try:
            prepared = self.python.exists() and marker.exists() and json.loads(marker.read_text()) == spec
        except (OSError, ValueError):
            prepared = False
        if not external:
            try:
                if version('uv') != spec['uvVersion']:
                    raise local_error('local_model_runtime')
            except PackageNotFoundError:
                raise local_error('local_model_runtime') from None
            for filename, field in [('pyproject.toml', 'projectSha256'), ('uv.lock', 'lockSha256')]:
                if hashlib.sha256((RUNTIME_PROJECT / filename).read_bytes()).hexdigest() != spec[field]:
                    raise local_error('local_model_runtime')
            if not prepared and self.disk_space()['runtimeFreeBytes'] < 6 * GIB:
                raise local_error('local_model_disk')
            install_env = self.environment()
            install_env.update(UV_PROJECT_ENVIRONMENT=str(self.runtime),
                UV_CACHE_DIR=str(self.root / 'cache' / 'uv'), UV_PYTHON_DOWNLOADS='never',
                UV_NO_PROGRESS='1', UV_LINK_MODE='copy')
            on_progress({'phase': 'installing_dependencies'})
            await self._run([sys.executable, '-I', '-B', '-m', 'uv', 'sync', '--frozen', '--no-dev',
                '--no-editable', '--project', RUNTIME_PROJECT, '--python',
                getattr(sys, '_base_executable', sys.executable),
                '--no-managed-python'], log_id='runtime', timeout=3600, env=install_env)
        on_progress({'phase': 'checking_environment'})
        try:
            await self._run([self.python, '-I', '-B', WORKER, 'verify', json.dumps(spec['versions'])], log_id='runtime', timeout=30)
        except Exception:
            if not external:
                marker.unlink(missing_ok=True)
            raise
        if not external:
            _atomic_json(marker, spec)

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
        python = Path(os.environ.get('OPENDIRECTOR_OMNI_PYTHON') or self.runtime / 'bin' / 'python')
        if python.is_file() and os.access(python, os.X_OK):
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

    async def download(self, recipe, revision, on_progress):
        self.cache.mkdir(parents=True, exist_ok=True)
        result = {}
        def progress(value):
            if value.get('artifact') == recipe['modelId']:
                result.update(value)
            on_progress(value)
        await self._run([self.python, '-I', '-B', WORKER, 'download', recipe['modelId'], revision or recipe['revision'] or '',
                         json.dumps(recipe.get('dependencies', []))],
                        log_id=recipe['id'], on_progress=progress)
        if not isinstance(result.get('snapshot'), str) or not isinstance(result.get('revision'), str):
            raise local_error('local_model_download')
        return result['snapshot'], result['revision']

    async def launch(self, recipe, snapshot):
        token = secrets.token_hex(32)
        snapshot = Path(snapshot)
        expected = self.cache / ('models--' + recipe['modelId'].replace('/', '--')) / 'snapshots' / snapshot.name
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
            path = self.cache / ('models--' + dependency['modelId'].replace('/', '--')) / 'snapshots' / dependency['revision']
            if not path.is_dir():
                raise local_error('local_model_download')
            overrides[dependency['configKey']] = str(path)
        if overrides:
            args.extend(['--hf-overrides', json.dumps(overrides)])
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        arguments = [str(self.python), '-I', '-B', '-m', 'vllm_omni.entrypoints.cli.main', 'serve', str(snapshot),
                     '--served-model-name', recipe['modelId'], '--host', '127.0.0.1', '--port', str(port), *args]
        log_path = self.root / 'logs' / (recipe['id'] + '.log')
        log = log_path.open('ab')
        log_path.chmod(0o600)
        process = await asyncio.create_subprocess_exec(str(self.python), '-I', '-B', str(WORKER), 'serve', *arguments,
            env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=log, start_new_session=True)
        try:
            value = json.loads(await asyncio.wait_for(process.stdout.readline(), 10))
            return InferenceProcess(process, int(value['childPid']), log, f'http://127.0.0.1:{port}', token)
        except BaseException:
            if process.stdin:
                process.stdin.close()
            with suppress(ProcessLookupError):
                process.terminate()
            await process.wait()
            log.close()
            raise

    async def ready(self, process, recipe, *, timeout=600, on_progress=lambda value: None):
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
