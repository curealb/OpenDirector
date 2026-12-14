from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True)
class Recipe:
    id: str
    model_id: str
    name: str
    kind: str
    engine: str
    backend: str
    capabilities: tuple[str, ...]
    platform_supported: bool
    download_bytes: int | None
    setup: str = 'standard'
    requirement: str = ''
    dependencies: tuple[str, ...] = ()
    license: str | None = None
    experimental: bool = False
    reference_audio: bool = False


def model_library(recipes: Iterable[Recipe]) -> list[dict[str, object]]:
    models = {}
    seen = set()
    for recipe in recipes:
        if recipe.id in seen:
            raise ValueError(f'Duplicate recipe ID: {recipe.id}')
        seen.add(recipe.id)
        model = models.setdefault(recipe.model_id, {
            'modelId': recipe.model_id, 'name': recipe.name, 'kind': recipe.kind, 'recipes': [],
        })
        if model['kind'] != recipe.kind or model['name'] != recipe.name:
            raise ValueError(f'Conflicting model metadata: {recipe.model_id}')
        model['recipes'].append({
            'id': recipe.id, 'engine': recipe.engine, 'backend': recipe.backend,
            'setup': recipe.setup, 'requirement': recipe.requirement,
            'capabilities': list(recipe.capabilities), 'platformSupported': recipe.platform_supported,
            'downloadBytes': recipe.download_bytes, 'dependencies': list(recipe.dependencies),
            'license': recipe.license, 'experimental': recipe.experimental,
            'referenceAudio': recipe.reference_audio,
        })
    return list(models.values())
