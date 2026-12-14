from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from opendirector.application.providers.local_engines import ActionName, LocalAction, LocalEngines
from opendirector.application.providers.local_models import LocalModels
from opendirector.domain.providers.local_models import CachedWeight, local_error


class ActionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: ActionName
    deploymentId: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    acceptLicense: StrictBool = False
    models: StrictBool = False
    framework: StrictBool = False


class WeightRemoval(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    modelId: str = Field(min_length=1, max_length=200)
    revision: str = Field(pattern='^[a-f0-9]{40}$')
    confirm: StrictBool


class DeploymentInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    recipeId: str = Field(min_length=1, max_length=100)


def local_model_routes(service: LocalModels, engines: LocalEngines) -> APIRouter:
    router = APIRouter(prefix='/api/local-models')

    @router.get('/weights')
    async def weights() -> list[CachedWeight]:
        return await service.weights()

    @router.post('/weights/remove', status_code=204)
    async def remove_weights(value: WeightRemoval) -> None:
        if not value.confirm:
            raise local_error('local_weights_changed', 422)
        await service.remove_weights(value.modelId, value.revision)

    @router.get('/catalog')
    async def catalog() -> dict[str, object]:
        return engines.library()

    @router.get('/recipes/{recipe_id}')
    async def deployment(recipe_id: str) -> dict[str, object]:
        return {'deployment': await engines.deployment(recipe_id)}

    @router.post('/recipes/{recipe_id}/actions')
    async def execute(recipe_id: str, value: ActionInput) -> dict[str, object]:
        return await engines.execute(recipe_id, LocalAction(
            action=value.action, deployment_id=value.deploymentId, capabilities=tuple(value.capabilities),
            accept_license=value.acceptLicense, models=value.models, framework=value.framework))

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
