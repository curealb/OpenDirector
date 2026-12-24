import asyncio
from uuid import UUID

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from opendirector.application.providers.local_engines import DeploymentControl, LocalAction, LocalEngines, MossEngine
from opendirector.application.providers.local_models import LocalModels
from opendirector.domain.providers.local_catalog import ActionName
from opendirector.domain.providers.local_models import CachedWeight, local_error
from opendirector.local_h3 import moss


class ActionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: ActionName
    deploymentId: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    acceptLicense: StrictBool = False
    models: StrictBool = False
    framework: StrictBool = False
    accelerated: StrictBool | None = None


class WeightRemoval(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    modelId: str = Field(min_length=1, max_length=200)
    revision: str = Field(pattern='^[a-f0-9]{40}$')
    confirm: StrictBool


class DeploymentInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    recipeId: str = Field(min_length=1, max_length=100)


def local_model_routes(service: LocalModels, engines: LocalEngines, windows: MossEngine) -> APIRouter:
    router = APIRouter(prefix='/api/local-models')

    @router.get('/memory')
    async def memory() -> dict[str, str | int | None] | None:
        return await service.memory_usage()

    @router.get('/weights')
    async def weights() -> list[CachedWeight]:
        result = await service.weights()
        if weight := await asyncio.to_thread(windows.cached_weight):
            result.append(weight)
        return result

    @router.post('/weights/remove', status_code=204)
    async def remove_weights(value: WeightRemoval) -> None:
        if not value.confirm:
            raise local_error('local_weights_changed', 422)
        if (value.modelId, value.revision) == (moss.MODEL_ID, moss.REVISION) and windows.recipes():
            await windows.remove_cached_weight()
        else:
            await service.remove_weights(value.modelId, value.revision)

    @router.get('/inventory')
    async def inventory() -> dict[str, object]:
        return await engines.inventory()

    @router.post('/control')
    async def control(value: DeploymentControl) -> dict[str, object]:
        return await engines.control(value)

    @router.get('/catalog')
    async def catalog() -> dict[str, object]:
        return engines.library()

    @router.get('/recipes/{recipe_id}/space')
    async def space(recipe_id: str, accelerated: bool = True):
        engine, _ = engines.resolve(recipe_id)
        if engine is not windows:
            raise local_error('local_model_recipe')
        installer = windows.manager.installer
        capabilities = ['t2i', 'accelerated'] if accelerated else ['t2i']
        files = installer.model_files(capabilities)
        return await asyncio.to_thread(installer.space_plan, files, capabilities=capabilities)

    @router.get('/recipes/{recipe_id}/logs')
    async def logs(recipe_id: str, response: Response, attempt: str = Query('', max_length=32),
                   previous: str = Query('', max_length=32),
                   cursor: str = Query('', pattern=r'^(?:[0-9]{1,18},){0,9}[0-9]{0,18}$')):
        response.headers['Cache-Control'] = 'no-store'
        offsets = [int(value) for value in cursor.split(',') if value]
        return await engines.logs(recipe_id, attempt, offsets, previous)

    @router.get('/recipes/{recipe_id}')
    async def deployment(recipe_id: str) -> dict[str, object]:
        return {'deployment': await engines.deployment(recipe_id)}

    @router.post('/recipes/{recipe_id}/actions')
    async def execute(recipe_id: str, value: ActionInput) -> dict[str, object]:
        return await engines.execute(recipe_id, LocalAction(
            action=value.action, deployment_id=value.deploymentId, capabilities=tuple(value.capabilities),
            accept_license=value.acceptLicense, models=value.models, framework=value.framework, accelerated=value.accelerated))

    @router.get('')
    async def status(library: bool = False) -> dict[str, object]:
        status = {**service.status(), 'catalogRevision': engines.catalog_revision}
        if library:
            status.update(await engines.snapshot())
        return status

    @router.post('', status_code=202)
    async def deploy(value: DeploymentInput):
        return dict(await service.deploy(value.recipeId))

    @router.post('/{deployment_id}/start', status_code=202)
    async def start(deployment_id: UUID):
        return dict(await service.start_deployment(str(deployment_id)))

    @router.post('/{deployment_id}/stop', status_code=204)
    async def stop(deployment_id: UUID):
        await service.stop(str(deployment_id))

    @router.delete('/{deployment_id}', status_code=204)
    async def remove(deployment_id: UUID):
        await service.remove(str(deployment_id))

    return router
