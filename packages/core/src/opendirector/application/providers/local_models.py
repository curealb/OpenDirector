import asyncio
from contextlib import AsyncExitStack
from copy import copy
import logging
import secrets
import time
from uuid import UUID, uuid4, uuid5

from .deployment_logs import DeploymentLogs
from opendirector.local_download_sources import download_session
from opendirector.domain.projects import ProjectError, identifier
from opendirector.domain.providers.local_models import BUSY, CachedWeight, ProgressEvent, local_error


logger = logging.getLogger(__name__)


class LocalModels:
    def __init__(self, configs, backend, *, catalog=None, busy=None):
        self.configs, self.backend = configs, backend
        self.catalog = catalog or backend.catalog
        self.recipes = {item['id']: item for item in self.catalog['models']}
        self.records = {}
        self.tasks = {}
        self.processes = {}
        self.requests = {}
        self.token = secrets.token_hex(32)
        self.runtime_state = 'not_installed'
        self.runtime_lock = asyncio.Lock()
        self.lifecycle_locks = {recipe_id: asyncio.Lock() for recipe_id in self.recipes}
        self.revision = self.catalog_revision = 0
        self.monitor = None
        self.closed = False
        self.busy = busy or (lambda config_id: False)
        self.device = backend.device()

    async def memory_usage(self):
        return await asyncio.to_thread(self.backend.memory_usage, self.device)

    async def start(self):
        values = await asyncio.to_thread(self.backend.open)
        try:
            seen = set()
            configured = {item['id'] for item in self.configs.list()}
            for value in values:
                identifier(value['id'])
                if value['recipeId'] not in self.recipes or value['recipeId'] in seen:
                    raise ValueError()
                seen.add(value['recipeId'])
                if value.get('configId'):
                    identifier(value['configId'])
                self.records[value['id']] = {**value, 'registered': value.get('registered', False) or value.get('configId') in configured,
                                              'state': 'stopped', 'errorCode': None, 'progress': None}
            if any(item['registered'] for item in self.records.values()):
                await self.backend.start_gateway(self.acquire)
                for record in self.records.values():
                    if record['registered']:
                        self._register(record)
            self.configs.local_deployment = self.for_config
            self.configs.running_check = self.require_config
            self.monitor = asyncio.create_task(self._monitor())
        except BaseException:
            await self.backend.close()
            raise

    def inspect_cache(self, cache):
        probe = copy(self.backend)
        probe.cache = cache
        return {key: probe.cache_status(self.recipes[item['recipeId']]) for key, item in self.records.items()}

    def bind_cache(self, home, cache, updates):
        self.backend.hf_home, self.backend.cache = home, cache
        for key, fields in updates.items():
            self.records[key].update(fields, state='stopped', errorCode=None, progress=None)
        self.revision += 1
        self.catalog_revision += 1

    def _save(self):
        self.backend.save([{key: item.get(key) for key in
            ('id', 'recipeId', 'configId', 'snapshot', 'revision', 'installed', 'totalBytes', 'registered', 'accelerated')}
            for item in self.records.values()])

    def _update(self, record, *, affects_catalog=False, **changes):
        record.update(changes)
        self.revision += 1
        if affects_catalog:
            self.catalog_revision += 1

    def status(self):
        return {'revision': self.revision, 'catalogRevision': self.catalog_revision,
                'device': {**self.device, **self.backend.disk_space()},
                'directory': str(self.backend.root), 'modelCacheDirectory': str(self.backend.cache),
                'runtime': {'id': self.catalog['runtime']['id'], 'state': self.runtime_state, 'shared': True},
                'recipes': [{key: item[key] for key in ('id', 'name', 'modelId', 'kind', 'operation',
                            'downloadBytes', 'experimental', 'referenceAudio')} for item in self.recipes.values()],
                'deployments': self.deployments()}

    def deployments(self) -> list[dict[str, object]]:
        fields = ('id', 'recipeId', 'configId', 'state', 'errorCode', 'progress', 'installed', 'revision', 'totalBytes', 'accelerated')
        return [{key: item.get(key) for key in fields} for item in self.records.values()]

    def record(self, deployment_id):
        value = self.records.get(deployment_id)
        if value is None:
            raise local_error('local_model_recipe', 404)
        return value

    def for_config(self, config_id):
        return next((item for item in self.records.values() if item.get('configId') == config_id), None)

    def require_config(self, config_id: str) -> dict | None:
        record = self.for_config(config_id)
        if not record:
            return None
        process = self.processes.get(record['id'])
        if record['state'] != 'ready' or not process or not process.alive:
            raise local_error('local_model_stopped')
        if process.image_adapter:
            return {'imageAdapter': process.image_adapter}
        return {}

    def unmanaged(self, config_id):
        if self.for_config(config_id):
            raise local_error('local_model_managed')

    def annotate(self, models):
        result = []
        for model in models:
            record = self.for_config(model['id'])
            if record:
                model = {**model, 'localDeployment': {'id': record['id'], 'state': record['state'],
                         'operation': self.recipes[record['recipeId']]['operation']}}
            result.append(model)
        return result

    def _lifecycle_lock(self, deployment_id):
        return self.lifecycle_locks[self.record(deployment_id)['recipeId']]

    async def deploy(self, recipe_id, *, accelerated: bool | None = None):
        if recipe_id not in self.recipes:
            raise local_error('local_model_recipe')
        async with self.lifecycle_locks[recipe_id]:
            record = next((item for item in self.records.values() if item['recipeId'] == recipe_id), None)
            return self._schedule(recipe_id, record, accelerated)

    async def start_deployment(self, deployment_id, *, accelerated: bool | None = None):
        async with self._lifecycle_lock(deployment_id):
            record = self.record(deployment_id)
            return self._schedule(record['recipeId'], record, accelerated)

    def _schedule(self, recipe_id, record, accelerated: bool | None = None):
        if self.closed:
            raise local_error('local_model_recipe')
        if not self.device['supported']:
            raise local_error('local_model_platform')
        if record and (record['id'] in self.tasks or record['state'] in BUSY or record['state'] == 'ready'):
            return record
        if record is None:
            deployment_id = str(uuid4())
            record = {'id': deployment_id, 'recipeId': recipe_id,
                      'configId': str(uuid5(UUID(deployment_id), 'model-config')), 'installed': False, 'registered': False,
                      'revision': None, 'snapshot': None, 'totalBytes': None}
            self.records[record['id']] = record
        if accelerated is not None:
            record['accelerated'] = accelerated
        elif 'optionalAdapter' in self.recipes[recipe_id] and record.get('accelerated') is None:
            record['accelerated'] = True
        self._update(record, state='preparing', errorCode=None, progress=None)
        self._save()
        self.tasks[record['id']] = asyncio.create_task(self._deploy(record))
        return record

    def _progress(self, record, value):
        previous = record.get('progress') or {}
        phase = value.get('phase', previous.get('phase', 'resolving_files'))
        started = previous.get('phaseStartedAt') if previous.get('phase') == phase else None
        self._update(record, progress={**value, 'phase': phase,
                     'phaseStartedAt': started or round(time.time() * 1000)})

    async def _ensure_runtime(self, record, logs):
        self._progress(record, {'phase': 'waiting_runtime'})
        async with self.runtime_lock:
            if self.runtime_state == 'ready' and self.backend.runtime_intact():
                return
            logs.mark('environment')
            if self.processes or any(other['state'] in ('downloading', 'starting') for other in self.records.values()):
                self.runtime_state = 'failed'
                raise local_error('local_runtime_in_use')
            self.runtime_state = 'preparing'
            try:
                await self.backend.prepare(self.catalog['runtime'],
                    on_progress=lambda value: self._progress(record, value))
            except asyncio.CancelledError:
                self.runtime_state = 'not_installed'
                raise
            except Exception:
                self.runtime_state = 'failed'
                raise
            self.runtime_state = 'ready'

    async def _deploy(self, record):
        recipe = self.recipes[record['recipeId']]
        logs = DeploymentLogs(self.backend.root / 'logs', recipe['id'])
        logs.mark('waiting', begin=True)
        phase_error = 'local_model_runtime'
        try:
            await self._ensure_runtime(record, logs)
            phase_error = 'local_model_download'

            def progress(value: ProgressEvent) -> None:
                if value.get('errorCode'):
                    record['errorCode'] = value['errorCode']
                primary = value.get('artifact', recipe['modelId']) == recipe['modelId']
                if primary and value.get('revision'):
                    record['revision'] = value['revision']
                if primary and value.get('totalBytes') is not None:
                    record['totalBytes'] = value['totalBytes']
                fields = ('phase', 'artifact', 'completedBytes', 'totalBytes', 'bytesPerSecond', 'sampledAt',
                          'completed', 'total', 'unit')
                self._progress(record, {key: value[key] for key in fields if key in value})

            with download_session():
                if (not record.get('installed') or recipe.get('setup') == 'cuda'
                        or not self.backend.weights_available(recipe)):
                    logs.mark('download')
                    self._update(record, state='downloading')
                    self._progress(record, {'phase': 'resolving_files'})
                    snapshot, revision = await self.backend.download(recipe, record.get('revision'), progress)
                    record.update(snapshot=snapshot, revision=revision, installed=True,
                                  totalBytes=record.get('totalBytes') or recipe['downloadBytes'])
                    self._save()
                if (record.get('accelerated') and 'optionalAdapter' in recipe
                        and self.backend.acceleration(recipe) == 'missing'):
                    logs.mark('download')
                    self._update(record, state='downloading')
                    await self.backend.download_adapter(recipe, progress)
            logs.mark('start')
            phase_error = 'local_model_start'
            self._update(record, state='starting', progress=None)
            self._progress(record, {'phase': 'launching_process'})
            if record.get('accelerated') is not None:
                recipe = {**recipe, 'accelerated': record['accelerated']}
            process = await self.backend.launch(recipe, record['snapshot'])
            self.processes[record['id']] = process
            logs.mark('check')
            await self.backend.ready(process, recipe, on_progress=lambda value: self._progress(record, value))
            logs.mark('register')
            self._progress(record, {'phase': 'registering_model'})
            await self.backend.start_gateway(self.acquire)
            self._register(record)
            self._save()
            logs.mark('service')
            self._update(record, affects_catalog=True, state='ready', progress=None)
        except asyncio.CancelledError:
            await self._stop_process(record)
            self._update(record, affects_catalog=True, state='stopped', progress=None)
            logs.mark('stopped')
            self._save()
            raise
        except Exception as error:
            logger.exception('Managed local model deployment failed (%s)', recipe['id'])
            await self._stop_process(record)
            code = error.code if isinstance(error, ProjectError) else record.get('errorCode') or phase_error
            logs.mark('failed', error=code)
            self._update(record, affects_catalog=True, state='failed', errorCode=code, progress=None)
            self._save()
        finally:
            self.tasks.pop(record['id'], None)

    def _register(self, record):
        recipe = self.recipes[record['recipeId']]
        value = self.configs.save(recipe['kind'], f"{self.backend.gateway_url}/{record['id']}/v1",
            recipe['modelId'], self.token, record.get('configId'), _create=True,
            connection_type='self_hosted',
            protocol={'asr': 'vllm_omni_asr', 'music': 'vllm_omni_music'}.get(recipe['operation'], 'openai'),
            auth_mode='bearer', proxy_mode='direct')
        record['configId'] = value['id']
        record['registered'] = True

    def acquire(self, deployment_id, authorization):
        if not secrets.compare_digest(authorization.encode('utf-8'), ('Bearer ' + self.token).encode('utf-8')):
            raise local_error('local_model_auth', 403)
        record = self.record(deployment_id)
        process = self.processes.get(deployment_id)
        if record['state'] != 'ready' or not process or not process.alive:
            raise local_error('local_model_stopped', 503)
        self.requests[deployment_id] = self.requests.get(deployment_id, 0) + 1
        released = False
        def release():
            nonlocal released
            if not released:
                self.requests[deployment_id] -= 1
                released = True
        return process.url, process.token, release

    async def restart(self, deployment_id: str) -> None:
        async with self._lifecycle_lock(deployment_id):
            record = self.record(deployment_id)
            if not record['installed'] or record['state'] != 'ready':
                raise local_error('local_model_recipe')
            await self._stop(record)
            self._schedule(record['recipeId'], record)

    def weight_owners(self) -> dict[tuple[str, str], list[str]]:
        owners = {}
        for recipe in self.recipes.values():
            for item in (recipe, *recipe.get('dependencies', []), recipe.get('optionalAdapter')):
                if item and item.get('revision'):
                    owners.setdefault((item['modelId'], item['revision']), []).append(recipe['id'])
        return owners

    async def weights(self) -> list[CachedWeight]:
        owners = self.weight_owners()
        try:
            weights = await asyncio.to_thread(self.backend.cached_weights, owners.keys())
        except (OSError, RuntimeError) as error:
            raise local_error('local_weights_changed') from error
        deployed = {record['recipeId'] for record in self.records.values()}
        result = []
        available = self.device['supported'] and self.backend.cleanup_python is not None
        for (model, revision), (path, size, complete) in weights.items():
            recipes = owners[model, revision]
            result.append(CachedWeight(modelId=model, revision=revision, path=path, bytes=size,
                                       complete=complete, recipeIds=recipes, cleanupAvailable=available,
                                       inUse=bool(deployed.intersection(recipes))))
        return result

    async def remove_weights(self, model_id: str, revision: str) -> None:
        owners = self.weight_owners().get((model_id, revision))
        if not owners or not self.device['supported']:
            raise local_error('local_model_recipe', 404)
        async with AsyncExitStack() as stack:
            for key in sorted(owners):
                await stack.enter_async_context(self.lifecycle_locks[key])
            if any(record['recipeId'] in owners for record in self.records.values()):
                raise local_error('local_weights_busy')
            async with self.runtime_lock:
                await self.backend.remove_weights(model_id, revision)

    async def stop(self, deployment_id):
        async with self._lifecycle_lock(deployment_id):
            await self._stop(self.record(deployment_id))

    async def _stop(self, record, *, force=False):
        deployment_id = record['id']
        if not force and (self.requests.get(deployment_id, 0) or record.get('configId') and self.busy(record['configId'])):
            raise local_error('local_model_busy')
        task = self.tasks.get(deployment_id)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._stop_process(record)
        DeploymentLogs(self.backend.root / 'logs', record['recipeId']).mark('stopped')
        self._update(record, affects_catalog=True, state='stopped', progress=None)
        self._save()

    async def _stop_process(self, record):
        process = self.processes.get(record['id'])
        if process:
            self._update(record, affects_catalog=True, state='stopping', progress=None)
            await process.stop()
            if self.processes.get(record['id']) is process:
                del self.processes[record['id']]
                self._update(record, affects_catalog=True, state='stopped')

    async def remove(self, deployment_id):
        async with self._lifecycle_lock(deployment_id):
            record = self.record(deployment_id)
            await self._stop(record)
            if record.get('configId') and any(item['id'] == record['configId'] for item in self.configs.list()):
                self.configs.delete(record['configId'])
            del self.records[deployment_id]
            self._save()
            self.revision += 1
            self.catalog_revision += 1

    async def _monitor(self):
        while True:
            await asyncio.sleep(1)
            for deployment_id, process in list(self.processes.items()):
                record = self.records.get(deployment_id)
                if record is None:
                    continue
                async with self.lifecycle_locks[record['recipeId']]:
                    record = self.records.get(deployment_id)
                    if record and self.processes.get(deployment_id) is process and record['state'] == 'ready' and not process.alive:
                        await self._stop_process(record)
                        DeploymentLogs(self.backend.root / 'logs', record['recipeId']).mark('failed', error='local_model_start')
                        self._update(record, affects_catalog=True, state='failed', errorCode='local_model_start')

    async def close(self):
        self.closed = True
        if self.monitor:
            self.monitor.cancel()
            await asyncio.gather(self.monitor, return_exceptions=True)
        async def stop_record(record):
            async with self.lifecycle_locks[record['recipeId']]:
                if self.records.get(record['id']) is record:
                    await self._stop(record, force=True)
        stopped = await asyncio.gather(*(stop_record(record) for record in list(self.records.values())), return_exceptions=True)
        await self.backend.close()
        for error in stopped:
            if isinstance(error, BaseException):
                raise error
