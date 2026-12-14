import asyncio
import json
import logging
import threading
from dataclasses import dataclass
from typing import Literal, Protocol
from urllib.parse import urlsplit

from opendirector.application.providers.local_models import LocalModels
from opendirector.domain.providers.local_catalog import Recipe, model_library
from opendirector.domain.providers.local_models import local_error
from opendirector.domain.projects import ProjectError
from opendirector.local_h3 import catalog
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.manager import LocalH3Manager


logger = logging.getLogger(__name__)


ActionName = Literal['deploy', 'start', 'stop', 'restart', 'remove']


@dataclass(frozen=True, kw_only=True)
class LocalAction:
    action: ActionName
    deployment_id: str | None = None
    capabilities: tuple[str, ...] = ()
    accept_license: bool = False
    models: bool = False
    framework: bool = False


class Engine(Protocol):
    catalog_revision: int

    async def execute(self, recipe: Recipe, command: LocalAction) -> None: ...

    def recipes(self) -> list[Recipe]: ...

    async def deployment(self, recipe_id: str) -> dict[str, object] | None: ...

    def directories(self) -> dict[str, str]: ...


class LocalEngines:
    def __init__(self, *engines: Engine) -> None:
        self.engines = engines

    @property
    def catalog_revision(self) -> int:
        return sum(engine.catalog_revision for engine in self.engines)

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
                directories[recipe.engine] = engine.directories()
                record = await engine.deployment(recipe.id)
                if record:
                    deployments.append(record)
        return {'library': model_library(recipes), 'deployments': deployments, 'directories': directories}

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

    async def execute(self, recipe_id: str, command: LocalAction) -> dict[str, object]:
        engine, recipe = self.resolve(recipe_id)
        if not recipe.platform_supported:
            raise local_error('local_model_recipe', 409)
        if (not set(command.capabilities).issubset(recipe.capabilities)
                or command.action != 'remove' and (command.models or command.framework)
                or command.action != 'deploy' and command.accept_license
                or command.action in ('start', 'stop', 'restart') and command.capabilities):
            raise local_error('local_model_recipe', 422)
        await engine.execute(recipe, command)
        return {'deployment': await engine.deployment(recipe_id)}


class OmniEngine:
    def __init__(self, service: LocalModels) -> None:
        self.service = service

    @property
    def catalog_revision(self) -> int:
        return self.service.catalog_revision

    def directories(self) -> dict[str, str]:
        return {'runtime': str(self.service.backend.root), 'weights': str(self.service.backend.cache),
                'logs': str(self.service.backend.root / 'logs')}

    def recipes(self) -> list[Recipe]:
        return [
            Recipe(id=item['id'], model_id=item['modelId'], name=item['name'], kind=item['kind'],
                   engine='vllm-omni', backend='metal', capabilities=(item['operation'],),
                   requirement='macOS 15+ · Apple Silicon · Python 3.12',
                   platform_supported=self.service.device['supported'], download_bytes=item['downloadBytes'],
                   dependencies=tuple(dep['modelId'] for dep in item.get('dependencies', ())),
                   experimental=item['experimental'], reference_audio=item['referenceAudio'])
            for item in self.service.recipes.values()
        ]

    async def deployment(self, recipe_id: str) -> dict[str, object] | None:
        return next((record for record in self.service.deployments()
                     if record['recipeId'] == recipe_id), None)

    async def execute(self, recipe: Recipe, command: LocalAction) -> None:
        if command.models or command.framework or command.accept_license or command.capabilities:
            raise local_error('local_model_recipe', 422)
        if command.action == 'deploy':
            if command.deployment_id is not None:
                raise local_error('local_model_recipe', 422)
            await self.service.deploy(recipe.id)
            return
        key = command.deployment_id
        if not key or self.service.record(key)['recipeId'] != recipe.id:
            raise local_error('local_model_recipe', 404)
        if command.action == 'start':
            await self.service.start_deployment(key)
        elif command.action == 'restart':
            await self.service.restart(key)
        elif command.action == 'stop':
            await self.service.stop(key)
        elif command.action == 'remove':
            await self.service.remove(key)


class ComfyEngine:
    def __init__(self, manager: LocalH3Manager, host: LocalModels) -> None:
        self.manager = manager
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

    def connections(self) -> list[dict[str, object]]:
        return [item for item in self.configs.list()
                if item.get('protocol') == 'comfyui' and item.get('kind') == 'video'
                and item.get('modelId') == catalog.MODEL_ID and item.get('localCapabilities')
                and urlsplit(item['url']).hostname == '127.0.0.1']

    def check_idle(self) -> None:
        if self.installing or any(
            self.busy(item['id']) for item in self.configs.list() if item['protocol'] == 'comfyui'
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
            try:
                self.manager.installer.install(accept_license=True, capabilities=capabilities or None)
                self.register_connection(None, True)
            except Exception as error:
                logger.exception('H3 installation or registration failed')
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
        saved = self.configs.save('video', value['url'], value['modelId'], '',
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
                    running = await asyncio.to_thread(self.manager.start)
                    await self.connect(None, False)
                    return {'pid': running.pid, 'port': running.port}
                if command.action == 'stop':
                    stopped = await asyncio.to_thread(self.manager.stop)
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
