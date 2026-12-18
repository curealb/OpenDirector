import asyncio
import json
import logging
import threading
from dataclasses import dataclass
from typing import Literal, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from .deployment_logs import DeploymentLogs
from opendirector.application.providers.local_models import LocalModels
from opendirector.domain.providers.local_catalog import ActionName, Recipe, model_library
from opendirector.domain.providers.local_models import CachedWeight, local_error
from opendirector.domain.projects import ProjectError
from opendirector.local_h3 import catalog, moss
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.manager import LocalH3Manager
from opendirector.local_h3.moss_runtime import MossManager


logger = logging.getLogger(__name__)


class DeploymentControl(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    recipeId: str = Field(min_length=1, max_length=200)
    deploymentId: str = Field(min_length=1, max_length=200)
    action: Literal['start', 'stop']


@dataclass(frozen=True, kw_only=True)
class LocalAction:
    action: ActionName
    deployment_id: str | None = None
    capabilities: tuple[str, ...] = ()
    accept_license: bool = False
    models: bool = False
    framework: bool = False
    accelerated: bool | None = None


class Engine(Protocol):
    catalog_revision: int

    async def execute(self, recipe: Recipe, command: LocalAction) -> None: ...

    def recipe_for_config(self, config: dict[str, object]) -> str | None: ...

    def recipes(self) -> list[Recipe]: ...

    async def deployment(self, recipe_id: str) -> dict[str, object] | None: ...

    def directories(self) -> dict[str, str]: ...


class LocalEngines:
    def __init__(self, *engines: Engine) -> None:
        self.engines = engines

    @property
    def catalog_revision(self) -> int:
        return sum(engine.catalog_revision for engine in self.engines)

    def job_metadata(self, config: dict[str, object]) -> dict[str, str]:
        matches = [(engine, key) for engine in self.engines if (key := engine.recipe_for_config(config))]
        if not matches:
            return {}
        engine, key = matches[0]
        owner, recipe = self.resolve(key)
        if len(matches) != 1 or owner is not engine or recipe.model_id != config['modelId']:
            raise local_error('local_model_recipe')
        return {'localEngine': recipe.engine, 'localRecipeId': key}

    def library(self) -> dict[str, object]:
        return {'models': model_library(recipe for engine in self.engines for recipe in engine.recipes())}

    async def snapshot(self) -> dict[str, object]:
        recipes = []
        deployments = []
        directories = {}
        for engine in self.engines:
            for recipe in engine.recipes():
                recipes.append(recipe)
                if not recipe.platform_supported:
                    continue
                directories[getattr(engine, 'directory_key', recipe.engine)] = engine.directories()
                record = await engine.deployment(recipe.id)
                if record:
                    deployments.append(record)
        return {'library': model_library(recipes), 'deployments': deployments, 'directories': directories}

    @staticmethod
    def public_record(record: dict[str, object]) -> dict[str, object]:
        return {key: record[key] for key in ('id', 'recipeId', 'state', 'installed', 'errorCode', 'capabilities', 'configId')
                if key in record}

    async def inventory(self) -> dict[str, object]:
        snapshot = await self.snapshot()
        return {'models': snapshot['library'],
                'deployments': [self.public_record(item) for item in snapshot['deployments']]}

    async def control(self, value: DeploymentControl) -> dict[str, object]:
        record = await self.deployment(value.recipeId)
        if not record or not record['installed'] or record['id'] != value.deploymentId:
            raise local_error('local_model_recipe')
        result = await self.execute(value.recipeId, LocalAction(action=value.action, deployment_id=value.deploymentId))
        deployment = result['deployment']
        return {'deployment': self.public_record(deployment) if deployment else None}

    async def logs(self, recipe_id, attempt, cursors, previous):
        engine, recipe = self.resolve(recipe_id)
        if not recipe.platform_supported:
            raise local_error('local_model_recipe', 404)
        source = DeploymentLogs(engine.directories()['logs'], recipe.id, comfy=recipe.engine == 'comfyui')
        return await asyncio.to_thread(source.read, attempt, cursors, previous)

    def resolve(self, recipe_id: str) -> tuple[Engine, Recipe]:
        matches = [(engine, recipe) for engine in self.engines for recipe in engine.recipes()
                   if recipe.id == recipe_id]
        if len(matches) != 1:
            raise local_error('local_model_recipe', 404)
        return matches[0]

    async def deployment(self, recipe_id: str) -> dict[str, object] | None:
        engine, recipe = self.resolve(recipe_id)
        if not recipe.platform_supported:
            return None
        return await engine.deployment(recipe.id)

    async def execute(self, recipe_id: str, command: LocalAction) -> dict[str, dict[str, object] | None]:
        engine, recipe = self.resolve(recipe_id)
        if not recipe.platform_supported:
            raise local_error('local_model_recipe', 409)
        if command.accelerated is not None and (
            command.action not in ('start', 'deploy') or not recipe.acceleration
        ):
            raise local_error('local_model_recipe', 422)
        if (command.action not in recipe.actions
                or not set(command.capabilities).issubset(recipe.capabilities)
                or command.action != 'remove' and (command.models or command.framework)
                or command.action != 'deploy' and command.accept_license
                or command.action in ('start', 'stop', 'restart') and command.capabilities):
            raise local_error('local_model_recipe', 422)
        await engine.execute(recipe, command)
        return {'deployment': await engine.deployment(recipe_id)}


class OmniEngine:
    def __init__(self, service: LocalModels) -> None:
        self.service = service
        self.other_platform_recipes = getattr(service.backend, 'other_platform_recipes', ())

    @property
    def catalog_revision(self) -> int:
        return self.service.catalog_revision

    def recipe_for_config(self, config: dict[str, object]) -> str | None:
        record = self.service.for_config(config['id'])
        return record['recipeId'] if record else None

    def directories(self) -> dict[str, str]:
        return {'runtime': str(self.service.backend.root), 'weights': str(self.service.backend.cache),
                'logs': str(self.service.backend.root / 'logs')}

    def recipes(self) -> list[Recipe]:
        recipes = []
        for item in (*self.service.recipes.values(), *self.other_platform_recipes):
            is_local = item['id'] in self.service.recipes
            if is_local and 'optionalAdapter' in item:
                acceleration = self.service.backend.acceleration(item)
            else:
                acceleration = None
            adapter_bytes = item['optionalAdapter']['bytes'] if acceleration == 'missing' else 0
            recipes.append(Recipe(id=item['id'], model_id=item['modelId'], name=item['name'], kind=item['kind'],
                   engine='vllm-omni', backend=item.get('backend', 'metal'), capabilities=(item['operation'],),
                   actions=('deploy', 'start', 'stop', 'restart', 'remove'),
                   requirement=item.get('requirement', 'macOS 15+ · Apple Silicon · Python 3.12'),
                   setup=item.get('setup', 'standard'),
                   platform_supported=is_local and self.service.device['supported'],
                   download_bytes=item['downloadBytes'] + adapter_bytes, adapter_bytes=adapter_bytes,
                   dependencies=tuple(dep['modelId'] for dep in item.get('dependencies', ())),
                   acceleration=acceleration,
                   experimental=item['experimental'], reference_audio=item['referenceAudio']))
        return recipes

    async def deployment(self, recipe_id: str) -> dict[str, object] | None:
        return next((record for record in self.service.deployments()
                     if record['recipeId'] == recipe_id), None)

    async def execute(self, recipe: Recipe, command: LocalAction) -> None:
        if command.models or command.framework or command.accept_license or command.capabilities:
            raise local_error('local_model_recipe', 422)
        if command.action == 'deploy':
            if command.deployment_id is not None:
                raise local_error('local_model_recipe', 422)
            await self.service.deploy(recipe.id, accelerated=command.accelerated)
            return
        key = command.deployment_id
        if not key or self.service.record(key)['recipeId'] != recipe.id:
            raise local_error('local_model_recipe', 404)
        if command.action == 'start':
            await self.service.start_deployment(key, accelerated=command.accelerated)
        elif command.action == 'restart':
            await self.service.restart(key)
        elif command.action == 'stop':
            await self.service.stop(key)
        elif command.action == 'remove':
            await self.service.remove(key)


class ComfyEngine:
    kind = 'video'

    def __init__(self, manager: LocalH3Manager, host: LocalModels) -> None:
        self.manager = manager
        self.logs = DeploymentLogs(manager.layout.logs, getattr(self, 'directory_key', 'comfyui-h3-lite'), comfy=True)
        self.catalog_revision = 0
        self.device = host.device
        self.configs = host.configs
        self.busy = host.busy
        self.worker: threading.Thread | None = None
        self.failure: str | None = None
        self.lock = asyncio.Lock()

    def directories(self) -> dict[str, str]:
        return {'runtime': str(self.manager.root / 'runtime'), 'weights': str(self.manager.layout.models),
                'logs': str(self.manager.layout.logs)}

    def recipes(self) -> list[Recipe]:
        return [catalog.library_recipe(system=self.device['platform'], arch=self.device['arch'])]

    async def deployment(self, recipe_id: str) -> dict[str, object] | None:
        if self.installing:
            return {'id': recipe_id, 'recipeId': recipe_id, 'installed': False,
                    'state': 'downloading',
                    'progress': await asyncio.to_thread(self.progress)}
        status = await asyncio.to_thread(self.manager.status)
        capabilities = [key for key, enabled in status['capabilities'].items() if enabled]
        if not self.failure and not capabilities and not status['env_ready'] and not status['weights_bytes']:
            return None
        if status['running']:
            state = 'running'
        elif self.failure:
            state = 'failed'
        else:
            state = 'stopped'
        return {'id': recipe_id, 'recipeId': recipe_id, 'installed': status['installed'],
                'state': state, 'errorCode': 'local_model_download' if self.failure else None,
                'capabilities': capabilities, 'totalBytes': status['weights_bytes']}

    @property
    def installing(self) -> bool:
        return self.worker is not None and self.worker.is_alive()

    def progress(self) -> dict[str, object] | None:
        try:
            value = json.loads(self.manager.installer.layout.state.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        return {key: value[key] for key in ('step', 'artifact', 'downloaded', 'total', 'percent') if key in value}

    def recipe_for_config(self, config: dict[str, object]) -> str | None:
        if (config.get('protocol') == 'comfyui' and config.get('kind') == 'video'
                and config.get('modelId') == catalog.MODEL_ID and config.get('localCapabilities')
                and urlsplit(config['url']).hostname == '127.0.0.1'):
            return self.recipes()[0].id
        return None

    def connections(self) -> list[dict[str, object]]:
        return [item for item in self.configs.list() if self.recipe_for_config(item)]

    def check_idle(self) -> None:
        if self.installing or any(
            self.busy(item['id']) for item in self.configs.list()
            if item['protocol'] == 'comfyui' and item['kind'] == self.kind
        ):
            raise local_error('local_model_busy')

    def begin_install(self, accept_license: bool, capabilities: list[str]) -> dict[str, bool]:
        if not accept_license:
            error = LocalH3Error('local_h3_license')
            raise ProjectError(str(error), 409, code=error.code)
        if not set(capabilities).issubset(catalog.CAPABILITY_IDS):
            raise local_error('local_model_recipe', 422)
        self.failure = None

        def run() -> None:
            self.logs.mark('download', begin=True)
            try:
                self.manager.installer.install(accept_license=True, capabilities=capabilities or None)
                self.register_connection(None, True)
                self.logs.mark('stopped')
            except Exception as error:
                logger.exception('H3 installation or registration failed')
                self.logs.mark('failed', error='local_model_download')
                self.failure = str(error)

        self.worker = threading.Thread(target=run, name='local-h3-install', daemon=True)
        self.worker.start()
        return {'started': True}

    async def connect(self, capabilities: list[str] | None, allow_stopped: bool) -> dict[str, object]:
        self.check_idle()
        return await asyncio.to_thread(self.register_connection, capabilities, allow_stopped)

    def register_connection(self, capabilities: list[str] | None, allow_stopped: bool) -> dict[str, object]:
        try:
            value = self.manager.connection(capabilities, require_running=not allow_stopped)
        except LookupError:
            error = LocalH3Error('local_h3_not_running')
            raise ProjectError(str(error), 409, code=error.code) from None
        if not value['localCapabilities']:
            error = LocalH3Error('local_h3_not_installed')
            raise ProjectError(str(error), 409, code=error.code)
        existing = next(iter(self.connections()), None)
        saved = self.configs.save(value['kind'], value['url'], value['modelId'], '',
                                 existing['id'] if existing else None, connection_type='self_hosted',
                                 protocol='comfyui', auth_mode='none', local_capabilities=value['localCapabilities'])
        self.catalog_revision += 1
        return saved

    async def perform(self, command: LocalAction) -> dict[str, object]:
        async with self.lock:
            self.check_idle()
            capabilities = list(command.capabilities)
            try:
                if command.action == 'deploy':
                    return self.begin_install(command.accept_license, capabilities)
                if command.action in ('start', 'restart'):
                    if command.action == 'restart':
                        await asyncio.to_thread(self.manager.stop)
                        self.catalog_revision += 1
                    self.logs.mark('start', begin=True)
                    try:
                        running = await asyncio.to_thread(self.manager.start)
                        await self.connect(None, False)
                    except Exception:
                        self.logs.mark('failed', error='local_model_start')
                        raise
                    self.logs.mark('service')
                    return {'pid': running.pid, 'port': running.port}
                if command.action == 'stop':
                    stopped = await asyncio.to_thread(self.manager.stop)
                    self.logs.mark('stopped')
                    self.catalog_revision += 1
                    return {'stopped': stopped}
                if command.action != 'remove' or not (capabilities or command.models or command.framework):
                    raise local_error('local_model_recipe', 422)
                if not set(capabilities).issubset(catalog.CAPABILITY_IDS):
                    raise local_error('local_model_recipe', 422)
                value = await asyncio.to_thread(self.manager.uninstall, capabilities or None,
                                                models=command.models, framework=command.framework)
                self.failure = None
                if not any(value.capabilities.values()) or command.framework:
                    for item in self.connections():
                        self.configs.delete(item['id'])
                        self.catalog_revision += 1
                elif self.connections():
                    await self.connect(None, True)
                result = value.as_dict()
                result['install'] = {'running': False, 'error': None, 'progress': self.progress()}
                return result
            except LocalH3Error as error:
                raise ProjectError(str(error), error.status, code=error.code) from None

    async def execute(self, recipe: Recipe, command: LocalAction) -> None:
        if command.action != 'deploy' and command.deployment_id != recipe.id:
            raise local_error('local_model_recipe', 404)
        if command.action == 'deploy' and command.deployment_id is not None:
            raise local_error('local_model_recipe', 404)
        await self.perform(command)


class MossEngine(ComfyEngine):
    kind = 'image'
    manager: MossManager
    directory_key = moss.RECIPE_ID
    install_accelerated = True

    def cached_weight(self) -> CachedWeight | None:
        if not self.recipes() or not self.manager.layout.models.is_dir():
            return None
        status = self.manager.installer.status()
        if not status.weights_bytes:
            return None
        return CachedWeight(modelId=moss.MODEL_ID, revision=moss.REVISION,
                            path=str(self.manager.layout.models), bytes=status.weights_bytes,
                            complete=status.weights_ready, recipeIds=[moss.RECIPE_ID],
                            inUse=self.installing or not self.manager.removed, cleanupAvailable=True)

    async def remove_cached_weight(self) -> None:
        async with self.lock:
            self.check_idle()
            weight = await asyncio.to_thread(self.cached_weight)
            if not weight:
                raise local_error('local_weights_changed')
            if weight.inUse or self.connections():
                raise local_error('local_weights_busy')
            await asyncio.to_thread(self.manager.remove, models=True, framework=False)

    def recipes(self) -> list[Recipe]:
        if not catalog.supported_host(self.device['platform'], self.device['arch']):
            return []
        return [Recipe(
            id=moss.RECIPE_ID, model_id=moss.MODEL_ID, name='MOSS-Image-SFT', kind='image',
            engine='comfyui', backend='cuda', capabilities=('t2i',), acceleration='available',
            actions=('deploy', 'start', 'stop', 'restart', 'remove'), platform_supported=True,
            requirement='Windows x64 · NVIDIA CUDA', download_bytes=catalog.artifact_bytes(self.manager.installer.profile.artifacts),
            memory_profile=self.manager.memory_profile,
            adapter_bytes=moss.LORA.size,
        )]

    def recipe_for_config(self, config: dict[str, object]) -> str | None:
        if (config.get('protocol') == 'comfyui' and config.get('kind') == 'image'
                and config.get('modelId') == moss.MODEL_ID and 't2i' in (config.get('localCapabilities') or [])
                and urlsplit(config['url']).hostname == '127.0.0.1' and self.recipes()):
            return moss.RECIPE_ID
        return None

    async def deployment(self, recipe_id: str) -> dict[str, object] | None:
        if not self.installing and not self.failure and self.manager.removed:
            return None
        record = await super().deployment(recipe_id)
        if record:
            if record['state'] == 'running':
                record['state'] = 'ready'
            record['accelerated'] = self.install_accelerated if self.installing else self.manager.accelerated
            record['configId'] = next((item['id'] for item in self.connections()), None)
            if self.failure:
                record.update(state='failed', errorCode=self.failure)
            if progress := record.get('progress'):
                step = progress.get('step')
                if step == 'weights':
                    progress.update(phase='downloading_weights', completedBytes=progress.get('downloaded'),
                                    totalBytes=progress.get('total'))
                elif step == 'installed':
                    record.update(state='starting', progress={'phase': 'launching_process'})
                else:
                    record.update(state='preparing', progress={'phase': 'creating_environment'})
        return record

    def install(self, accelerated: bool) -> None:
        self.logs.mark('download', begin=True)
        try:
            capabilities = ['t2i', 'accelerated'] if accelerated else ['t2i']
            self.manager.installer.install(accept_license=True, capabilities=capabilities)
            self.logs.mark('start')
            self.start_and_connect(accelerated)
        except Exception as error:
            logger.exception('MOSS installation or startup failed')
            if isinstance(error, ProjectError):
                self.failure = error.code
            else:
                self.failure = {'local_h3_space': 'local_model_disk', 'local_h3_source': 'local_model_runtime',
                                'local_h3_python': 'local_model_runtime'}.get(getattr(error, 'code', None), 'local_model_download')

            self.logs.mark('failed', error=self.failure)

    def start_and_connect(self, accelerated: bool | None) -> None:
        try:
            self.manager.start(accelerated)
            self.logs.mark('service')
            try:
                self.register_connection(None, False)
            except Exception:
                self.manager.stop()
                raise
            self.failure = None
        except (LocalH3Error, OSError) as error:
            raise local_error('local_model_start') from error

    async def execute(self, recipe: Recipe, command: LocalAction) -> None:
        if command.deployment_id != (None if command.action == 'deploy' else recipe.id):
            raise local_error('local_model_recipe', 404)
        if command.action == 'stop':
            await self.perform(command)
            return
        async with self.lock:
            self.check_idle()
            if command.action == 'remove':
                try:
                    await asyncio.to_thread(self.manager.remove, models=command.models, framework=command.framework)
                except LocalH3Error as error:
                    raise ProjectError(str(error), error.status, code=error.code) from None
                for item in self.connections():
                    self.configs.delete(item['id'])
                    self.catalog_revision += 1
                self.failure = None
                return
            if command.action == 'deploy':
                if await asyncio.to_thread(self.manager.supervisor.running):
                    raise local_error('local_model_busy')
                await asyncio.to_thread(self.manager.installer.select_profile)
                self.failure = None
                self.install_accelerated = command.accelerated is not False
                self.worker = threading.Thread(target=self.install, args=(self.install_accelerated,),
                                               name='local-moss-install', daemon=True)
                self.worker.start()
                return
            if command.action == 'restart':
                await asyncio.to_thread(self.manager.stop)
            self.logs.mark('start', begin=True)
            try:
                await asyncio.to_thread(self.start_and_connect, command.accelerated)
            except Exception:
                self.logs.mark('failed', error='local_model_start')
                raise
