import asyncio
from dataclasses import replace
from contextlib import asynccontextmanager
import logging
import sqlite3
from urllib.parse import urlparse
from uuid import UUID

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from filelock import Timeout

from opendirector.domain.creation.contract_messages import CONTRACT_MESSAGES, contract_message
from opendirector.domain.creation.harness_sources import HARNESS_CAPABILITIES, capability_fingerprint
from opendirector.domain.generation import GenerationError
from opendirector.installation import Location, folders as startup_folders, web_root
from opendirector.infrastructure.folder_settings import FolderSettings
from opendirector.wiring import configure_runtime
from opendirector.domain.projects import ProjectError, identifier
from opendirector.domain.providers.capability_messages import MissingToolModelError
from opendirector.domain.creation.validation import ContractError
from opendirector.domain.settings import FolderBrowse, FolderSelection, GeneralSettings, GeneralSettingsPatch
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.application.creation.creation_pipeline import PipelineExecutor
from opendirector.application.providers.model_catalog import ModelCatalog
from opendirector.application.providers.model_availability import ModelAvailability
from opendirector.application.providers.local_engines import ComfyEngine, LocalEngines, MossEngine, OmniEngine
from opendirector.application.providers.local_models import LocalModels
from opendirector.application.preferences import Preferences
from opendirector.application.prompt_optimization import PromptOptimization
from opendirector.application.motion.motion_generation import MotionGeneration
from opendirector.application.motion.motion_web_render import motion_web_render_manager
from opendirector.application.media_tools.tool_tasks import ToolTasks
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.infrastructure.agent_work import prune_all
from opendirector.infrastructure.local_projects import LocalProjects, is_transient_sqlite_error
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.infrastructure.cuda_inference import inference_backend
from opendirector.integrations.chat_completions import ChatCompletions
from opendirector_api.creation import creation_routes, preview_until_disconnect
from opendirector_api.event_hub import ProjectEventHub
from opendirector_api.agent import agent_routes
from opendirector_api.memory import memory_routes
from opendirector_api.motion import motion_routes
from opendirector_api.library import library_routes
from opendirector_api.voices import voice_routes
from opendirector_api.local_h3 import local_h3_routes
from opendirector.local_h3.manager import LocalH3Manager
from opendirector.local_h3.moss_runtime import MossManager
from opendirector.domain.providers.local_models import local_error
from opendirector_api.lan import LanAccess
from opendirector_api.local_models import local_model_routes
from opendirector_api.updates import update_routes
from opendirector_api.examples import router as example_routes
from opendirector_api.localization import localized_error
from opendirector_api.models import (ModelConfigInput, ModelConfigPublic, AgentModelTest,
    ToolModelConnection, ToolModelDiscovery, ModelCapabilityRequest, ModelDiscoveryRequest, ModelBatchInput,
    ConnectionDiscoveryRequest, ConnectionSaveRequest,
    ToolTaskCreate, ToolPlacement, ImageSelectionCreate, AvailabilityRefresh, AvailabilityCatalog,
    ModelAvailability as ModelAvailabilityResponse, ModelStorage, ModelStoragePublic, HarnessCapabilitiesSave, HarnessCapabilityCheck, HarnessRuntime)


async def _cli_prompt_rewrite(runtime, model, thinking, messages):
    from opendirector.agent import prompt_rewrite
    return await prompt_rewrite.rewrite(runtime, model, thinking, messages)


def video_capabilities(value):
    return value.videoCapabilities.model_dump(exclude_none=True) if value.videoCapabilities else None


logger = logging.getLogger(__name__)


def model_options(value: ModelBatchInput):
    return {key: item.model_dump(exclude_unset=True) for key, item in value.modelOptions.items()}


def entry_model_options(entry) -> dict:
    return {key: item.model_dump(exclude_unset=True) for key, item in entry.modelOptions.items()}


def create_app(store: LocalProjects | None = None, chat_provider=None, generation_provider=None, capability_probe=None,
               *, local_inference_backend=None, desktop_updates=None, desktop_media=None, pick_media=None,
               lan_access: LanAccess | None = None) -> FastAPI:
    from .live_folders import LiveFolders

    def build(initial=None, backend=None):
        return _build_app(initial, chat_provider, generation_provider, capability_probe,
                          backend, desktop_updates, desktop_media, pick_media, lan_access)

    app = build(store, local_inference_backend)
    if app.state.project_store is not None:
        LiveFolders(app, build)
    return app


def _build_app(store, chat_provider, generation_provider, capability_probe, local_inference_backend,
               desktop_updates, desktop_media, pick_media, lan_access):
    configure_runtime()
    startup = startup_folders()
    if startup.unavailable:
        return recovery_app(FolderSettings(startup), lan_access)
    if store is None:
        store = LocalProjects(startup.repository)
        FolderSettings(startup).opened()
    elif store.repository != startup.repository:
        startup = replace(startup, active=replace(startup.active, workspace=Location(store.repository, 'user')))
    model_configs = ModelConfigs(store.repository)
    harness_configuration = asyncio.Lock()
    preferences = Preferences(store.repository)
    creation_projects = CreationProjects(store)
    if desktop_media is not None:
        from opendirector.infrastructure.linked_bindings import MediaBindings
        creation_projects.media_bindings = MediaBindings(creation_projects, desktop_media[0])
    linked_imports = None
    availability = ModelAvailability(model_configs, capability_probe)
    creation_generation = CreationGeneration(creation_projects, model_configs, generation_provider, availability=availability)
    pipelines = PipelineExecutor(creation_projects, creation_generation, model_configs)
    creation_generation.pipelines = pipelines
    from opendirector.agent import prompt_rewrite
    from opendirector.application.character_workshop import CharacterWorkshop
    from opendirector.application.prompt_optimization import PromptOptimization
    prompt_optimization = PromptOptimization(creation_projects, model_configs,
        chat_provider or ChatCompletions(), cli_rewrite=_cli_prompt_rewrite)
    character_workshop = CharacterWorkshop(creation_projects, creation_generation,
        prompt_optimization=prompt_optimization, cli_rewrite=_cli_prompt_rewrite,
        cli_prepare=prompt_rewrite.prepare_model)
    creation_generation.character_workshop = character_workshop
    creation_tools = ToolTasks(store, model_configs, CreationToolAssets(creation_projects), projects=creation_projects, availability=availability)
    creation_generation.tool_tasks = creation_tools
    catalog = ModelCatalog(model_configs, chat_provider or ChatCompletions(), availability)
    motion_generation = MotionGeneration(model_configs, chat_provider or ChatCompletions())
    local_h3 = LocalH3Manager()
    local_moss = creation_generation.provider.comfy_moss.manager if generation_provider is None else MossManager()

    def local_runtime_state(item: dict) -> dict:
        if item.get('protocol') == 'comfyui':
            try:
                runtime = local_moss if item['kind'] == 'image' else local_h3
                port = urlparse(item['url']).port or runtime.supervisor.port
                item['localRuntimeRunning'] = runtime.supervisor.healthy(port)
            except (ValueError, TypeError):
                item['localRuntimeRunning'] = False
        return item

    def require_unmanaged(config_id):
        local_models.unmanaged(config_id)
        if moss.recipes() and any(item['id'] == config_id for item in moss.connections()):
            raise local_error('local_model_managed')

    def local_model_busy(config_id):
        return (bool(creation_generation.accepting) or bool(creation_tools.accepting)
                or any(not job.future.done() and job.model_config_id == config_id for job in creation_generation.jobs.values())
                or any(config_id in ids for ids in creation_tools.model_jobs.values()))
    backend = local_inference_backend or inference_backend(startup.active.workspace.path)
    local_models = LocalModels(model_configs, backend, catalog=getattr(backend, 'catalog', None), busy=local_model_busy)

    comfy = ComfyEngine(local_h3, local_models)
    moss = MossEngine(local_moss, local_models)
    engines = LocalEngines(comfy, OmniEngine(local_models), moss)
    creation_generation.local_engines = engines
    active_agents = {}
    creation_projects.register_activity_checker(active_agents.__contains__)

    @asynccontextmanager
    async def lifespan(app):
        if creation_projects.media_bindings is not None:
            await asyncio.to_thread(creation_projects.media_bindings.recover)
        await local_models.start()
        try:
            await asyncio.to_thread(prune_all, store.root, store.state_dir / 'agent-work')
        except Exception:
            logger.exception('agent.work.prune.failed')
        try:
            await creation_generation.start(workshop=character_workshop)
            await creation_tools.start()
            await pipelines.start()
            yield
        finally:
            if linked_imports:
                await asyncio.to_thread(linked_imports.close)
            agents = [entry.task for runs in list(active_agents.values()) for entry in list(runs.values()) if entry.task is not None]
            for agent in agents:
                agent.cancel()
            await asyncio.gather(*agents, return_exceptions=True)
            try:
                await character_workshop.close()
                await pipelines.close()
                await creation_tools.close()
            finally:
                try:
                    motion_web_render_manager.shutdown()
                    await creation_generation.close()
                    availability.probe.close()
                finally:
                    try:
                        await local_models.close()
                    finally:
                        await asyncio.to_thread(local_h3.shutdown)
                        if moss.recipes():
                            await asyncio.to_thread(local_moss.shutdown)

    app = FastAPI(title="OpenDirector Local API", version="0.1.10", lifespan=lifespan)
    event_hub = ProjectEventHub()
    if desktop_media is not None:
        from opendirector.application.library.linked_imports import LinkedImports
        from opendirector_api.linked_media import linked_routes
        linked_imports = LinkedImports(creation_projects, event_hub.publish_commit, pick=pick_media)
        creation_generation.linked_imports = linked_imports
        app.include_router(linked_routes(linked_imports, desktop_media[1]))
    app.state.event_hub = event_hub
    creation_generation.publish_phase = event_hub.publish_job_phase
    creation_generation.publish_activity = event_hub.publish_job_activity
    app.include_router(update_routes(store.state_dir, desktop_updates))
    app.include_router(creation_routes(creation_projects, creation_generation,
        prompt_optimization, event_hub=event_hub, workshop=character_workshop, linked_imports=linked_imports))
    app.include_router(agent_routes(creation_projects, creation_generation, model_configs, chat_provider, active=active_agents, event_hub=event_hub))
    app.include_router(memory_routes(creation_projects))
    app.include_router(motion_routes(motion_generation, projects=creation_projects))
    app.include_router(library_routes(creation_projects))
    app.include_router(voice_routes(creation_generation.voices))
    app.include_router(local_h3_routes(comfy))
    app.include_router(local_model_routes(local_models, engines, moss))
    app.include_router(example_routes)
    app.state.desktop_activity = lambda: dict(
        agents=sum(map(len, active_agents.values())), generations=sum(not job.future.done() for job in creation_generation.jobs.values()),
        tools=sum(not job.done() for job in creation_tools.jobs.values()) + motion_web_render_manager.active_job_count() + len(local_models.tasks) + int(comfy.installing) + int(moss.installing),
        **({'imports': linked_imports.preparing_count()} if linked_imports else {}))
    app.state.local_engines = engines
    app.state.local_models = local_models


    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, error):
        # Validation errors must not echo request input containing credentials.
        chinese = "请求字段无效，请检查必填项及字段格式。"
        contract = next((item for item in error.errors() if item.get("type") in CONTRACT_MESSAGES), None)
        if contract is not None:
            fields = contract.get("ctx", {}).get("fields")
            detail = (contract_message(contract["type"], request.headers.get("accept-language"), contract["msg"], fields)
                      if fields is not None else localized_error(request, chinese=contract["msg"], status=422, code=contract["type"]))
            return JSONResponse({"detail": detail, "code": contract["type"]}, status_code=422)
        return JSONResponse(
            {
                "detail": localized_error(
                    request, chinese=chinese, status=422, code="invalid_input"
                ),
                "code": "invalid_input",
            },
            status_code=422,
        )

    @app.exception_handler(ContractError)
    async def contract_error(request, error):
        status = 404 if error.issue.code == 'missing_object' else 409 if error.issue.code in {'revision_conflict', 'preview_expired'} else 422
        return JSONResponse(
            {
                "detail": localized_error(
                    request,
                    chinese=error.issue.message,
                    status=status,
                    code=error.issue.code,
                ),
                "code": error.issue.code,
            },
            status_code=status,
        )

    @app.exception_handler(OSError)
    async def disk_error(request, error):
        chinese = "文件操作失败，请检查目录权限、磁盘空间及文件是否被占用；原有项目数据不会自动删除。"
        return JSONResponse(
            {
                "detail": localized_error(
                    request, chinese=chinese, status=503, code="storage_unavailable"
                )
            },
            status_code=503,
        )

    @app.exception_handler(Timeout)
    async def lock_error(request, error):
        chinese = "项目存储正忙，请稍后重试。"
        return JSONResponse(
            {
                "detail": localized_error(
                    request, chinese=chinese, status=409, code="storage_busy"
                ),
                "code": "storage_busy",
            },
            status_code=409,
            headers={"Retry-After": "1"},
        )

    @app.exception_handler(sqlite3.Error)
    async def sqlite_error(request, error):
        if is_transient_sqlite_error(error):
            chinese = "项目存储正忙，请稍后重试。"
            return JSONResponse(
                {
                    "detail": localized_error(
                        request, chinese=chinese, status=409, code="storage_busy"
                    ),
                    "code": "storage_busy",
                },
                status_code=409,
                headers={"Retry-After": "1"},
            )
        chinese = "项目目录数据库操作失败，请检查目录权限、磁盘空间及文件是否被占用；原有项目数据不会自动删除。"
        return JSONResponse(
            {
                "detail": localized_error(
                    request, chinese=chinese, status=503, code="catalog_storage_error"
                ),
                "code": "catalog_storage_error",
            },
            status_code=503,
        )

    app.state.project_store = store
    register_access(app, lan_access)

    @app.get("/api/model-configs", response_model=list[ModelConfigPublic])
    def list_model_configs():
        return local_models.annotate([local_runtime_state(dict(item)) for item in catalog.list()])

    @app.get('/api/harness-generation')
    async def harness_sources(runtime: HarnessRuntime | None = None, model_id: str | None = None):
        from opendirector.agent.harness_generation import checked_generation_environment

        if model_id and model_id != 'default' and runtime and HARNESS_CAPABILITIES[runtime]:
            try:
                environment = await checked_generation_environment(model_configs, runtime, model_id=model_id)
            except ProjectError as error:
                if error.code != 'harness_model_unavailable':
                    raise
                catalog = await asyncio.to_thread(model_configs.harness_catalog, runtime=runtime, environment={})
                return {**catalog, 'modelUnavailable': True}
        else:
            environment = (await checked_generation_environment(model_configs, runtime, observe=True)
                           if runtime and HARNESS_CAPABILITIES[runtime] else {})
        return await asyncio.to_thread(model_configs.harness_catalog, runtime=runtime, environment=environment)

    @app.put('/api/harness-generation')
    async def save_harness_capabilities(value: HarnessCapabilitiesSave):
        await asyncio.to_thread(model_configs.save_harness_capabilities, value.runtime, value.capabilities)
        return await harness_sources(value.runtime)

    @app.post('/api/harness-generation/verify')
    async def verify_harness_capability(value: HarnessCapabilityCheck):
        from opendirector.agent.harness_generation import checked_generation_environment, generate
        from opendirector.application.providers.harness_login import guard_harness_login

        runtime, kind = value.runtime, value.kind
        model_id = None if value.modelId == "default" else value.modelId
        if kind not in HARNESS_CAPABILITIES[runtime]:
            raise ProjectError('此 Harness 未接入所选生成能力。', 422, code='harness_unsupported')
        _, revision = await asyncio.to_thread(model_configs.harness_for_verification, runtime, kind, force=value.force)
        async with harness_configuration:
            environment = await checked_generation_environment(model_configs, runtime, verifying=kind, model_id=model_id)
            fingerprint = capability_fingerprint(environment, kind)
            current = await asyncio.to_thread(model_configs.harness_for_verification, runtime, kind,
                                              expected_revision=revision, fingerprint=fingerprint)
            if current is None:
                return await asyncio.to_thread(model_configs.harness_catalog, runtime=runtime, environment=environment)
            source, revision = current
            if kind == 'image':
                prompt = 'A single red circle centered on a white square background.'
                error_code = 'harness_image_test'
                error_message = '未收到可导入的试生成图片，请检查 Harness 的生图能力。'
            else:
                prompt = 'Write one short sentence about the color of the sky.'
                error_code = 'harness_text_test'
                error_message = '未收到可用的测试文本，请检查 Harness 的登录和模型。'

            async def check_environment():
                current = await checked_generation_environment(model_configs, runtime, verifying=kind, model_id=model_id)
                if capability_fingerprint(current, kind) != fingerprint:
                    raise ProjectError('Harness 环境已变化，请重新验证。', 409, code='harness_settings_changed')
                return current

            async def before_dispatch(*, reported_model=None):
                await check_environment()
                await asyncio.to_thread(model_configs.harness_for_verification, runtime, kind, expected_revision=revision)

            try:
                async with guard_harness_login(model_configs, runtime):
                    config = {**source, **environment, 'harnessModelExplicit': model_id is not None}
                    await generate(config, prompt, max_tokens=100, before_dispatch=before_dispatch)
            except (ProjectError, TimeoutError) as error:
                if isinstance(error, ProjectError) and error.code == 'harness_settings_changed':
                    raise
                if isinstance(error, GenerationError) and error.details.providerCode in {
                        'harness_authentication', 'harness_quota', 'harness_text_invalid', 'harness_image_invalid', 'harness_image_missing',
                        'harness_timeout', 'harness_connection_lost', 'harness_model_unavailable'}:
                    raise ProjectError(error.details.message + error.details.suggestion, 409, code=error.details.providerCode) from error
                raise ProjectError(error_message, 409, code=error_code) from error
            environment = await check_environment()
            await asyncio.to_thread(model_configs.mark_harness_verified, runtime, kind, revision, fingerprint,
                                    input_modalities=environment['inputModalities'])
        return await asyncio.to_thread(model_configs.harness_catalog, runtime=runtime, environment=environment)

    @app.get('/api/model-configs/availability', response_model=AvailabilityCatalog)
    def model_availability():
        return availability.list()

    @app.post('/api/model-configs/availability', response_model=AvailabilityCatalog)
    def refresh_model_availability(value: AvailabilityRefresh):
        return availability.refresh([str(item) for item in value.configIds] if value.configIds is not None else None, manual=value.manual)

    @app.post('/api/model-configs/availability/check', response_model=ModelAvailabilityResponse)
    async def check_model_availability(value: ModelDiscoveryRequest):
        return await catalog.check_availability(value.kind, value.url, value.modelId, value.apiKey.get_secret_value(),
            str(value.configId) if value.configId else None, connection_type=value.connectionType, protocol=value.protocol,
            auth_mode=value.authMode, proxy_mode=value.proxyMode, video_adapter=value.videoAdapter,
            capability_auto_check=value.capabilityAutoCheck)

    folders = FolderSettings(startup)
    app.state.folder_settings = folders

    def check_runtimes():
        from .live_folders import busy
        for manager in (local_h3, local_moss):
            if manager.supervisor.running():
                raise busy()

    def bind_cache(paths, updates):
        local_models.bind_cache(paths.home.path, paths.hub.path, updates)
        for engine in (comfy, moss):
            engine.manager.layout.models = paths.hub.path
            engine.catalog_revision += 1

    app.state.folder_busy = lambda: bool(
        creation_generation.accepting or creation_tools.accepting or pipelines.accepting or pipelines.workers
        or local_models.processes or any(local_models.requests.values()) or local_models.runtime_lock.locked()
        or any(lock.locked() for lock in local_models.lifecycle_locks.values())
        or comfy.lock.locked() or moss.lock.locked())
    app.state.check_runtimes = check_runtimes
    app.state.bind_cache = bind_cache

    @app.get('/api/settings/folders')
    def get_folder_locations():
        return folders.snapshot()

    register_folder_actions(app, folders)

    @app.get('/api/settings', response_model=GeneralSettings)
    def get_settings():
        return preferences.get()

    @app.patch('/api/settings', response_model=GeneralSettings)
    def update_settings(value: GeneralSettingsPatch):
        return preferences.update(value.model_dump(exclude_unset=True))

    @app.get('/api/model-services/{config_id}/storage', response_model=ModelStoragePublic)
    def read_model_storage(config_id: UUID):
        return model_configs.storage(str(config_id))

    @app.post('/api/model-services/{config_id}/storage', response_model=ModelStoragePublic)
    def save_model_storage(config_id: UUID, value: ModelStorage):
        return model_configs.save_storage(str(config_id), value.model_dump())

    @app.delete('/api/model-services/{config_id}', status_code=204)
    def delete_model_service(config_id: UUID):
        require_unmanaged(str(config_id))
        catalog.delete_service(str(config_id))

    @app.post('/api/model-configs/batch', response_model=list[ModelConfigPublic])
    def save_model_batch(value: ModelBatchInput):
        if value.configId:
            require_unmanaged(str(value.configId))
        return catalog.save_many(value.kind, value.url, value.modelIds, value.apiKey.get_secret_value(),
                                 str(value.configId) if value.configId else None, connection_type=value.connectionType,
                                 protocol=value.protocol, auth_mode=value.authMode, proxy_mode=value.proxyMode, video_adapter=value.videoAdapter,
                                 video_capabilities=video_capabilities(value), input_modalities=value.inputModalities,
                                 model_options=model_options(value), append_only=value.appendOnly,
                                 capabilities_supplied='videoCapabilities' in value.model_fields_set, capability_auto_check=value.capabilityAutoCheck,
                                 next_labs_token=value.nextLabsToken.get_secret_value() if value.nextLabsToken is not None else None,
                                 storage=value.storage.model_dump() if value.storage is not None else None)

    @app.post('/api/model-configs/connect-tool', response_model=ModelConfigPublic)
    async def connect_tool_model(value: ToolModelConnection):
        return await catalog.connect_tool(value.capability, value.modelId, value.url, value.apiKey.get_secret_value(),
                                          str(value.configId) if value.configId else None)

    @app.post('/api/model-configs/discover-tool')
    async def discover_tool_models(value: ToolModelDiscovery):
        return await catalog.discover_tool(value.capabilities, value.url, value.apiKey.get_secret_value(),
                                           str(value.configId) if value.configId else None)

    @app.post('/api/model-configs/discover')
    async def discover_models(value: ModelDiscoveryRequest):
        models = await catalog.discover(value.kind, value.url, value.modelId, value.apiKey.get_secret_value(),
                                        str(value.configId) if value.configId else None, connection_type=value.connectionType,
                                        protocol=value.protocol, auth_mode=value.authMode, proxy_mode=value.proxyMode)
        return {'models': models}

    @app.post('/api/model-configs/discover-many')
    async def discover_connection_models(value: ConnectionDiscoveryRequest):
        return {'results': await catalog.discover_many(
            [{'kind': entry.kind, 'protocol': entry.protocol} for entry in value.kinds],
            value.url, value.apiKey.get_secret_value(), connection_type=value.connectionType,
            auth_mode=value.authMode, proxy_mode=value.proxyMode)}

    @app.post('/api/model-configs/connections')
    def save_connection(value: ConnectionSaveRequest):
        return catalog.save_connection(
            [{'kind': entry.kind, 'protocol': entry.protocol, 'modelIds': entry.modelIds,
              'modelOptions': entry_model_options(entry)} for entry in value.entries],
            value.url, value.apiKey.get_secret_value(), connection_type=value.connectionType,
            auth_mode=value.authMode, proxy_mode=value.proxyMode,
            capability_auto_check=value.capabilityAutoCheck,
            provider_id=str(value.providerId) if value.providerId else None,
            request_id=str(value.requestId) if value.requestId else None,
            previous_request_id=str(value.previousRequestId) if value.previousRequestId else None)

    @app.post('/api/model-configs/test-agent')
    async def test_agent_model(value: AgentModelTest):
        elapsed = await catalog.test_agent(value.url, value.modelId, value.apiKey.get_secret_value(),
                                           str(value.configId) if value.configId else None, connection_type=value.connectionType,
                                           protocol=value.protocol, auth_mode=value.authMode, proxy_mode=value.proxyMode,
                                           capability_auto_check=value.capabilityAutoCheck)
        return {'elapsedMs': elapsed}

    @app.post("/api/model-configs", response_model=ModelConfigPublic)
    def create_model_config(value: ModelConfigInput):
        return catalog.save(value.kind, value.url, value.modelId, value.apiKey.get_secret_value(), connection_type=value.connectionType, protocol=value.protocol, auth_mode=value.authMode, proxy_mode=value.proxyMode,
                            video_adapter=value.videoAdapter, video_capabilities=video_capabilities(value),
                            capabilities_supplied='videoCapabilities' in value.model_fields_set, input_modalities=value.inputModalities,
                            capability_auto_check=value.capabilityAutoCheck,
                            next_labs_token=value.nextLabsToken.get_secret_value() if value.nextLabsToken is not None else None)

    @app.post('/api/model-configs/capabilities')
    async def model_capabilities(value: ModelCapabilityRequest):
        capabilities = await catalog.capabilities(value.kind, value.url, value.modelId, value.apiKey.get_secret_value(),
                                                  source=value.source, config_id=str(value.configId) if value.configId else None,
                                                  connection_type=value.connectionType, protocol=value.protocol, auth_mode=value.authMode,
                                                  proxy_mode=value.proxyMode, video_adapter=value.videoAdapter)
        return {'videoCapabilities': capabilities}

    @app.patch("/api/model-configs/{config_id}", response_model=ModelConfigPublic)
    def update_model_config(config_id: UUID, value: ModelConfigInput):
        require_unmanaged(str(config_id))
        return catalog.save(value.kind, value.url, value.modelId, value.apiKey.get_secret_value(), str(config_id), connection_type=value.connectionType, protocol=value.protocol, auth_mode=value.authMode, proxy_mode=value.proxyMode,
                            video_adapter=value.videoAdapter, video_capabilities=video_capabilities(value),
                            capabilities_supplied='videoCapabilities' in value.model_fields_set, input_modalities=value.inputModalities,
                            capability_auto_check=value.capabilityAutoCheck,
                            next_labs_token=value.nextLabsToken.get_secret_value() if value.nextLabsToken is not None else None)

    @app.delete("/api/model-configs/{config_id}", status_code=204)
    def delete_model_config(config_id: UUID):
        require_unmanaged(str(config_id))
        catalog.delete(str(config_id))

    @app.get('/api/tools')
    def tool_catalog():
        return creation_tools.catalog()

    def register_selection_route(service, prefix):
        @app.post(prefix)
        async def image_selection(project_id: UUID, value: ImageSelectionCreate, request: Request,
                                  x_opendirector_session: str = Header()):
            # Preview work has no durable task; disconnecting cancels the local
            # upstream request without disturbing accepted tool executions.
            return await preview_until_disconnect(request, service.selection_preview(
                str(project_id), value.model_dump(mode='json'), identifier(x_opendirector_session)))

    register_selection_route(creation_tools, '/api/creation/projects/{project_id}/image-selections')

    def register_tool_routes(service, prefix):
        @app.get(prefix)
        def tool_tasks(project_id: UUID):
            return {'tasks': service.list(str(project_id))}

        @app.post(prefix, status_code=202)
        async def submit(project_id: UUID, value: ToolTaskCreate, x_opendirector_session: str = Header()):
            return await service.submit(str(project_id), value.model_dump(mode='json', exclude_none=True), identifier(x_opendirector_session))

        @app.get(prefix + '/{task_id}')
        def task(project_id: UUID, task_id: UUID):
            return service.get(str(project_id), str(task_id))

        @app.post(prefix + '/{task_id}/cancel')
        async def cancel(project_id: UUID, task_id: UUID, x_opendirector_session: str = Header()):
            return await service.cancel(str(project_id), str(task_id), identifier(x_opendirector_session), wait=False)

        @app.post(prefix + '/{task_id}/placement')
        def placement(project_id: UUID, task_id: UUID, value: ToolPlacement, x_opendirector_session: str = Header()):
            return service.placement(str(project_id), str(task_id), value.state, identifier(x_opendirector_session), policy=value.policy)

    register_tool_routes(creation_tools, '/api/creation/projects/{project_id}/tool-tasks')

    register_web(app, lan_access)
    return app


def register_access(app, lan_access):
    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        if lan_access is not None:
            rejection = lan_access.reject(request)
            if rejection is not None:
                return rejection
        if request.url.path.startswith("/api/"):
            if lan_access is None and request.url.hostname not in {"localhost", "127.0.0.1", "::1", "testserver"}:
                chinese = "仅允许本机访问项目服务。"
                return JSONResponse(
                    {
                        "detail": localized_error(
                            request, chinese=chinese, status=403, code="local_only"
                        )
                    },
                    status_code=403,
                )
            origin = request.headers.get("origin")
            if lan_access is None and origin and urlparse(origin).hostname not in {"localhost", "127.0.0.1", "::1"}:
                chinese = "不允许来自其他站点的文件访问。"
                return JSONResponse(
                    {
                        "detail": localized_error(
                            request,
                            chinese=chinese,
                            status=403,
                            code="cross_origin",
                        )
                    },
                    status_code=403,
                )
            if request.headers.get("x-opendirector-request") != "1":
                chinese = "无效的本地应用请求。"
                return JSONResponse(
                    {
                        "detail": localized_error(
                            request,
                            chinese=chinese,
                            status=403,
                            code="invalid_local_request",
                        )
                    },
                    status_code=403,
                )
        response = await call_next(request)
        if lan_access is not None:
            response.headers['X-Frame-Options'] = 'DENY'
            response.headers['Cache-Control'] = 'no-store'
            response.headers['Referrer-Policy'] = 'no-referrer'
        return response

    @app.get("/api/health")
    def health():
        return {"status": "ok" if app.state.project_store is not None else "folder_recovery"}


def register_web(app, lan_access, recovery=False):
    dist = web_root()
    if dist.is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets", check_dir=False), name="assets")
        # Installed builds retain the same public font URLs as the dev server.
        # StaticFiles confines reads to this directory and rejects escaping symlinks.
        font_root = dist / "fonts"
        if font_root.is_dir() and not font_root.is_symlink() and font_root.resolve().is_relative_to(dist.resolve()):
            class _CorsFontStaticFiles(StaticFiles):
                async def get_response(self, path: str, scope):
                    response = await super().get_response(path, scope)
                    response.headers["Access-Control-Allow-Origin"] = "*"
                    return response

            app.mount("/fonts", _CorsFontStaticFiles(directory=font_root), name="fonts")

        def workspace_page():
            path = dist / "index.html"
            if lan_access is None and not recovery:
                return FileResponse(path)
            tags = '<meta name="opendirector-host" content="lan">' if lan_access else ''
            if recovery:
                tags += '<meta name="folder-recovery" content="1">'
            html = path.read_text(encoding="utf-8")
            return HTMLResponse(html.replace("<head>", "<head>" + tags, 1), headers={'Cache-Control': 'no-store'})

        @app.get("/")
        def index():
            return workspace_page()

        # The canvas restores its project from these client-side addresses.
        @app.get("/projects/{path}")
        @app.get("/ai-canvas/{path:path}")
        @app.get("/ai-tool/{path:path}")
        def canvas_route(path: str):
            return workspace_page()


def recovery_app(settings: FolderSettings, lan_access: LanAccess | None) -> FastAPI:
    app = FastAPI()
    app.state.project_store = None
    app.state.desktop_activity = lambda: dict(agents=0, generations=0, tools=0)
    register_access(app, lan_access)
    register_web(app, lan_access, recovery=True)

    @app.get('/api/settings/folders/unavailable')
    def unavailable():
        return settings.startup.unavailable

    register_folder_actions(app, settings)
    return app


def register_folder_actions(app: FastAPI, settings: FolderSettings):
    @app.exception_handler(ProjectError)
    async def project_error(request, error):
        required_capability = error.capability if isinstance(error, MissingToolModelError) else None
        return JSONResponse(
            {
                "detail": localized_error(
                    request,
                    chinese=str(error),
                    status=error.status,
                    code=error.code,
                    required_capability=required_capability,
                ),
                "code": error.code,
                **({'requiredCapability': required_capability} if required_capability else {}),
                **({"details": error.details} if error.details is not None else {}),
            },
            status_code=error.status,
        )

    @app.post('/api/settings/folders/browse')
    def browse_folder(value: FolderBrowse):
        return settings.browse(value)

    @app.put('/api/settings/folders')
    async def set_folder_location(request: Request, value: FolderSelection,
                                  token: str | None = Header(None, alias='If-Match')):
        if settings.startup.unavailable:
            return await asyncio.to_thread(settings.save, value, token)
        return await app.state.live_folders.apply(request, value)
