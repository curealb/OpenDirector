"""Typed domain contracts, state machine, and deterministic DAG compiler for Pipelines."""

from collections import defaultdict
import hashlib
import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from .base import Contract, Digest, ObjectVersion, unique
from .canvas import CanvasItem, GenerationBinding, GroupCanvasItem
from .generation import FollowingReference, GenerationSpec, Job, PinnedReference
from .plan_guides import GUIDE_MISMATCH, invalid_guides
from .project import ProjectSnapshot


PipelineCachePolicy = Literal['reuse', 'force_from_node', 'force_all']
PipelineExecutionStatus = Literal[
    'queued', 'running', 'pausing', 'paused', 'awaiting_input', 'succeeded', 'failed', 'cancelled',
]
PipelineStepStatus = Literal[
    'pending', 'cached', 'ready', 'running', 'awaiting_input', 'succeeded', 'failed', 'skipped', 'cancelled',
]

ACTIVE_EXECUTION_STATUSES = frozenset({'queued', 'running', 'pausing'})
TERMINAL_EXECUTION_STATUSES = frozenset({'succeeded', 'failed', 'cancelled'})
SETTLED_EXECUTION_STATUSES = frozenset({'paused', 'awaiting_input', 'succeeded', 'failed', 'cancelled'})

ALLOWED_EXECUTION_TRANSITIONS: dict[str, frozenset[str]] = {
    'queued': frozenset({'running', 'pausing', 'paused', 'cancelled', 'failed', 'succeeded'}),
    'running': frozenset({'pausing', 'paused', 'awaiting_input', 'succeeded', 'failed', 'cancelled'}),
    'pausing': frozenset({'paused', 'succeeded', 'failed', 'cancelled'}),
    'paused': frozenset({'queued', 'running', 'cancelled'}),
    'awaiting_input': frozenset({'queued', 'running', 'cancelled', 'failed'}),
    'succeeded': frozenset(),
    'failed': frozenset(),
    'cancelled': frozenset(),
}


def can_transition_execution(current: str, target: str) -> bool:
    return target == current or target in ALLOWED_EXECUTION_TRANSITIONS.get(current, frozenset())


class GroupPipelineScope(Contract):
    kind: Literal['group'] = Field(description='Run all executable nodes inside a canvas group.')
    groupId: UUID = Field(description='Target canvas group ID.')


class SelectionPipelineScope(Contract):
    kind: Literal['selection'] = Field(description='Run an explicit set of canvas nodes.')
    itemIds: tuple[UUID, ...] = Field(min_length=1, max_length=200, description='Selected canvas item IDs.')

    @model_validator(mode='after')
    def distinct_items(self):
        unique(self.itemIds, 'pipeline selection item IDs')
        return self


class FromNodePipelineScope(Contract):
    kind: Literal['from_node'] = Field(description='Run from one node through its downstream dependents.')
    itemId: UUID = Field(description='Starting canvas item ID.')
    groupId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Optional group boundary limiting downstream traversal.')


PipelineScope = Annotated[
    GroupPipelineScope | SelectionPipelineScope | FromNodePipelineScope,
    Field(discriminator='kind'),
]


class PipelineStepIssue(Contract):
    code: str = Field(min_length=1, max_length=100, description='Stable machine-readable issue code.')
    message: str = Field(min_length=1, max_length=1000, description='Human-readable issue summary.')
    itemId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Canvas item associated with this issue, if applicable.')


class CompiledPipelineStep(Contract):
    itemId: UUID = Field(description='Canvas item ID for this execution step.')
    kind: Literal['generation', 'assembly'] = Field(description='Execution step category.')
    upstreamItemIds: tuple[UUID, ...] = Field(default=(), description='Direct upstream step item IDs in this pipeline.')
    inputFingerprint: Digest = Field(description='Deterministic fingerprint of this step inputs and upstream chain.')
    cached: bool = Field(default=False, description='Whether an existing adopted result satisfies this step without re-running.')
    cacheCandidateJobId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Existing succeeded job ID reused when cached is true.')
    cacheCandidateAssetId: UUID | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Existing adopted asset ID reused when cached is true.')
    expectedVersions: tuple[ObjectVersion, ...] = Field(default=(), description='Optimistic concurrency versions captured at compile time.')


class CompiledPipelineGraph(Contract):
    projectId: UUID = Field(description='Owning project ID.')
    scope: PipelineScope = Field(description='Requested execution scope.')
    cachePolicy: PipelineCachePolicy = Field(description='Cache reuse policy applied during compilation.')
    steps: tuple[CompiledPipelineStep, ...] = Field(default=(), description='Compiled pipeline steps in topological order.')
    topologicalOrder: tuple[UUID, ...] = Field(default=(), description='Deterministic topological execution order of step item IDs.')
    issues: tuple[PipelineStepIssue, ...] = Field(default=(), description='Pre-flight validation or cycle issues.')
    plannedNewJobs: int = Field(default=0, strict=True, ge=0, description='Number of non-cached steps that will submit new jobs.')


def _sha256_json(payload) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def assembly_input_fingerprint(group: GroupCanvasItem, upstream_fingerprints: list[str]) -> str:
    payload = {
        'groupId': str(group.id),
        'assembly': group.assembly.model_dump(mode='json'),
        'upstream': upstream_fingerprints,
    }
    if group.runPlan and any(entry.kind == 'source' for entry in group.runPlan.entries):
        payload['plan'] = group.runPlan.model_dump(mode='json')
    return _sha256_json(payload)


def _group_descendants(items: dict[UUID, CanvasItem], group_id: UUID) -> list[CanvasItem]:
    children: dict[UUID | None, list[CanvasItem]] = defaultdict(list)
    for item in items.values():
        if item.visible:
            children[item.parentId].append(item)
    result: list[CanvasItem] = []
    stack = list(reversed(children.get(group_id, [])))
    seen: set[UUID] = set()
    while stack:
        current = stack.pop()
        if current.id in seen:
            continue
        seen.add(current.id)
        result.append(current)
        if isinstance(current, GroupCanvasItem):
            stack.extend(reversed(children.get(current.id, [])))
    return result


def _is_generation_step(item: CanvasItem, specs: dict[UUID, GenerationSpec], active_target_specs: set[UUID]) -> bool:
    if not isinstance(item.binding, GenerationBinding):
        return False
    spec = specs.get(item.binding.objectRef.id)
    if spec is None or spec.modelConfigId is None:
        return False
    has_prompt = bool(spec.prompt.strip() or spec.promptContent)
    if spec.kind == 'text':
        return has_prompt
    return has_prompt or spec.id in active_target_specs


def _current_item_asset_fingerprint(snapshot: ProjectSnapshot, item: CanvasItem) -> str | None:
    assets = {asset.id: asset for asset in snapshot.assets}
    binding = item.binding
    if getattr(binding, 'materialOverride', None) is not None:
        asset = assets.get(binding.materialOverride.assetId)
        return asset.fingerprint if asset else None
    if binding.role == 'material':
        asset = assets.get(binding.asset.assetId)
        return asset.fingerprint if asset else None
    if isinstance(binding, GenerationBinding):
        spec = next((candidate for candidate in snapshot.generationSpecs if candidate.id == binding.objectRef.id), None)
        if spec and spec.currentResultId:
            result = next((candidate for candidate in snapshot.results if candidate.id == spec.currentResultId), None)
            if result:
                asset = assets.get(result.asset.assetId)
                return asset.fingerprint if asset else None
    return None


def _build_reference_graph(snapshot: ProjectSnapshot, items: dict[UUID, CanvasItem], specs: dict[UUID, GenerationSpec]):
    """Map each canvas item ID to upstream canvas item IDs referenced by its spec or editor."""
    spec_to_items: dict[UUID, list[UUID]] = defaultdict(list)
    for item in items.values():
        if isinstance(item.binding, GenerationBinding):
            spec_to_items[item.binding.objectRef.id].append(item.id)

    sources_by_item: dict[UUID, list[UUID]] = defaultdict(list)
    for ref in snapshot.references:
        if not ref.active or not isinstance(ref, FollowingReference):
            continue
        source_id = ref.source.id
        if source_id not in items:
            continue
        for target_item_id in spec_to_items.get(ref.targetSpecId, ()):
            if source_id != target_item_id and source_id not in sources_by_item[target_item_id]:
                sources_by_item[target_item_id].append(source_id)
    return sources_by_item


def _downstream_closure(start_id: UUID, sources_by_item: dict[UUID, list[UUID]], allowed: set[UUID]) -> set[UUID]:
    dependents: dict[UUID, list[UUID]] = defaultdict(list)
    for target_id, sources in sources_by_item.items():
        if target_id not in allowed:
            continue
        for source_id in sources:
            if source_id in allowed:
                dependents[source_id].append(target_id)
    visited = {start_id}
    queue = [start_id]
    while queue:
        current = queue.pop(0)
        for nxt in dependents.get(current, ()):
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    return visited


def _nearest_upstream_steps(step_ids: set[UUID], sources_by_item: dict[UUID, list[UUID]]) -> dict[UUID, tuple[UUID, ...]]:
    upstream: dict[UUID, tuple[UUID, ...]] = {}
    for step_id in step_ids:
        found: list[UUID] = []
        seen = {step_id}
        pending = list(sources_by_item.get(step_id, ()))
        while pending:
            node_id = pending.pop(0)
            if node_id in seen:
                continue
            seen.add(node_id)
            if node_id in step_ids:
                found.append(node_id)
            else:
                pending.extend(sources_by_item.get(node_id, ()))
        upstream[step_id] = tuple(found)
    return upstream


def _topological_sort(step_ids: list[UUID], upstream: dict[UUID, tuple[UUID, ...]]) -> tuple[list[UUID], list[UUID]]:
    """Return (topological_order, cycle_path). When a cycle exists, cycle_path is non-empty."""
    visiting: list[UUID] = []
    visiting_set: set[UUID] = set()
    visited: set[UUID] = set()
    order: list[UUID] = []

    def dfs(node_id: UUID) -> list[UUID]:
        if node_id in visited:
            return []
        if node_id in visiting_set:
            start = visiting.index(node_id)
            return visiting[start:] + [node_id]
        visiting.append(node_id)
        visiting_set.add(node_id)
        for dep in upstream.get(node_id, ()):
            cycle = dfs(dep)
            if cycle:
                return cycle
        visiting.pop()
        visiting_set.remove(node_id)
        visited.add(node_id)
        order.append(node_id)
        return []

    for step_id in step_ids:
        cycle = dfs(step_id)
        if cycle:
            return [], cycle
    return order, []


def _step_spec_signature(spec: GenerationSpec) -> dict:
    return spec.model_dump(mode='json', exclude={'revision', 'currentResultId'})


def _active_references_signature(
    snapshot: ProjectSnapshot,
    spec_id: UUID,
    items: dict[UUID, CanvasItem],
    upstream_fingerprints: dict[UUID, str],
) -> list[dict]:
    assets = {asset.id: asset for asset in snapshot.assets}
    refs = sorted(
        (ref for ref in snapshot.references if ref.active and ref.targetSpecId == spec_id),
        key=lambda ref: (ref.order, str(ref.id)),
    )
    signature = []
    for ref in refs:
        if isinstance(ref, PinnedReference):
            asset = assets.get(ref.source.assetId)
            signature.append({
                'id': str(ref.id),
                'mode': 'pinned',
                'role': ref.role,
                'order': ref.order,
                'assetFingerprint': asset.fingerprint if asset else ref.source.fingerprint,
            })
        elif isinstance(ref, FollowingReference):
            source_id = ref.source.id
            if source_id in upstream_fingerprints:
                source_fp = f'step:{upstream_fingerprints[source_id]}'
            elif source_id in items:
                source_fp = f'asset:{_current_item_asset_fingerprint(snapshot, items[source_id]) or "none"}'
            else:
                source_fp = 'missing'
            signature.append({
                'id': str(ref.id),
                'mode': 'follow',
                'role': ref.role,
                'order': ref.order,
                'sourceId': str(source_id),
                'sourceFingerprint': source_fp,
            })
    return signature


def _matching_cached_job(
    snapshot: ProjectSnapshot,
    item: CanvasItem,
    spec: GenerationSpec,
    items: dict[UUID, CanvasItem],
    model_fingerprint: str | None,
    harness_model_id: str | None,
) -> tuple[Job, UUID] | None:
    """Return (job, asset_id) when the node's adopted result matches current inputs."""
    if not isinstance(item.binding, GenerationBinding) or item.binding.materialOverride is not None:
        return None
    if spec.currentResultId is None:
        return None
    result = next((candidate for candidate in snapshot.results if candidate.id == spec.currentResultId), None)
    if result is None:
        return None
    assets = {asset.id: asset for asset in snapshot.assets}
    if result.asset.assetId not in assets:
        return None
    job = next((candidate for candidate in snapshot.jobs if candidate.id == result.jobId), None)
    if job is None or job.status != 'succeeded' or not job.adopted or job.asset is None:
        return None
    if job.asset.assetId != result.asset.assetId:
        return None
    if _step_spec_signature(job.inputSnapshot.spec) != _step_spec_signature(spec):
        return None
    model = job.inputSnapshot.model
    if model.modelConfigId != spec.modelConfigId:
        return None
    if harness_model_id is not None:
        cached_selection = model.harnessModelId if model.harnessModelExplicit else 'default'
        if cached_selection != harness_model_id:
            return None
    if model_fingerprint is not None and _sha256_json(job.inputSnapshot.model.model_dump(mode='json')) == '':
        return None

    active_refs = sorted(
        (ref for ref in snapshot.references if ref.active and ref.targetSpecId == spec.id),
        key=lambda ref: (ref.order, str(ref.id)),
    )
    job_refs_by_id: dict[UUID, list] = defaultdict(list)
    for resolved in job.inputSnapshot.references:
        job_refs_by_id[resolved.referenceId].append(resolved)

    if {ref.id for ref in active_refs} != set(job_refs_by_id):
        return None

    for ref in active_refs:
        resolved_list = job_refs_by_id[ref.id]
        if isinstance(ref, PinnedReference):
            if len(resolved_list) != 1 or resolved_list[0].asset.fingerprint != ref.source.fingerprint:
                return None
        elif isinstance(ref, FollowingReference):
            source_item = items.get(ref.source.id)
            if source_item is None:
                return None
            current_fp = _current_item_asset_fingerprint(snapshot, source_item)
            if current_fp is None:
                return None
            if len(resolved_list) != 1 or resolved_list[0].asset.fingerprint != current_fp:
                return None
    return job, result.asset.assetId


def compile_pipeline(
    snapshot: ProjectSnapshot,
    scope: PipelineScope,
    *,
    cache_policy: PipelineCachePolicy = 'reuse',
    force_from_item_id: UUID | None = None,
    model_fingerprints: dict[UUID, str] | None = None,
    harness_models: dict[UUID, str] | None = None,
) -> CompiledPipelineGraph:
    """Compile a deterministic, validated DAG from a ProjectSnapshot."""
    items = {item.id: item for item in snapshot.canvasItems}
    specs = {spec.id: spec for spec in snapshot.generationSpecs}
    issues: list[PipelineStepIssue] = []

    sources_by_item = _build_reference_graph(snapshot, items, specs)
    active_target_specs = {ref.targetSpecId for ref in snapshot.references if ref.active}

    candidate_items: list[CanvasItem] = []
    if scope.kind == 'group':
        group = items.get(scope.groupId)
        if not isinstance(group, GroupCanvasItem) or not group.visible:
            issues.append(PipelineStepIssue(
                code='pipeline_scope_not_found',
                message='找不到目标分组或分组已隐藏。',
                itemId=scope.groupId,
            ))
            return CompiledPipelineGraph(
                projectId=snapshot.project.id, scope=scope, cachePolicy=cache_policy,
                issues=tuple(issues),
            )
        candidate_items = _group_descendants(items, scope.groupId)
    elif scope.kind == 'selection':
        for item_id in scope.itemIds:
            item = items.get(item_id)
            if item is None or not item.visible:
                issues.append(PipelineStepIssue(
                    code='pipeline_scope_not_found',
                    message='所选节点不存在或已隐藏。',
                    itemId=item_id,
                ))
            else:
                candidate_items.append(item)
        if issues:
            return CompiledPipelineGraph(
                projectId=snapshot.project.id, scope=scope, cachePolicy=cache_policy,
                issues=tuple(issues),
            )
    elif scope.kind == 'from_node':
        root = items.get(scope.itemId)
        if root is None or not root.visible:
            issues.append(PipelineStepIssue(
                code='pipeline_scope_not_found',
                message='起点节点不存在或已隐藏。',
                itemId=scope.itemId,
            ))
            return CompiledPipelineGraph(
                projectId=snapshot.project.id, scope=scope, cachePolicy=cache_policy,
                issues=tuple(issues),
            )
        if scope.groupId is not None:
            boundary_items = _group_descendants(items, scope.groupId)
            allowed = {item.id for item in boundary_items} | {scope.itemId}
        else:
            allowed = {item.id for item in items.values() if item.visible}
        closure = _downstream_closure(scope.itemId, sources_by_item, allowed)
        candidate_items = [item for item in items.values() if item.id in closure]

    step_items = [item for item in candidate_items if _is_generation_step(item, specs, active_target_specs)]
    if not step_items:
        issues.append(PipelineStepIssue(
            code='pipeline_no_runnable_steps',
            message='当前范围内没有可运行的生成节点，请先配置模型并填写提示词或连接参考。',
            itemId=scope.groupId if scope.kind == 'group' else (scope.itemId if scope.kind == 'from_node' else None),
        ))
        return CompiledPipelineGraph(
            projectId=snapshot.project.id, scope=scope, cachePolicy=cache_policy,
            issues=tuple(issues),
        )

    step_id_list = [item.id for item in step_items]
    step_id_set = set(step_id_list)
    for key in invalid_guides(snapshot):
        if key in step_id_set or (scope.kind == 'group' and group.runPlan and key in group.runPlan.by_item()):
            issues.append(PipelineStepIssue(code='reference_invalid', message=GUIDE_MISMATCH, itemId=key))
    upstream = _nearest_upstream_steps(step_id_set, sources_by_item)

    topo_order, cycle = _topological_sort(step_id_list, upstream)
    if cycle:
        cycle_label = ', '.join(str(node_id) for node_id in cycle)
        issues.append(PipelineStepIssue(
            code='pipeline_cycle',
            message=f'流水线存在循环依赖：{cycle_label}',
            itemId=cycle[0],
        ))
        return CompiledPipelineGraph(
            projectId=snapshot.project.id, scope=scope, cachePolicy=cache_policy,
            issues=tuple(issues),
        )

    forced_ids: set[UUID] = set()
    if cache_policy == 'force_all':
        forced_ids = set(step_id_set)
    elif cache_policy == 'force_from_node' and force_from_item_id is not None and force_from_item_id in step_id_set:
        forced_ids = _downstream_closure(force_from_item_id, {k: list(v) for k, v in upstream.items()}, step_id_set)
    elif scope.kind == 'from_node':
        forced_ids = set(step_id_set)

    step_fingerprints: dict[UUID, str] = {}
    step_cached: dict[UUID, bool] = {}
    compiled_steps: list[CompiledPipelineStep] = []

    for item_id in topo_order:
        item = items[item_id]
        spec = specs[item.binding.objectRef.id]
        deps = upstream[item_id]
        model_fp = model_fingerprints.get(spec.modelConfigId) if (model_fingerprints and spec.modelConfigId) else None
        harness_model_id = (harness_models or {}).get(spec.modelConfigId)
        ref_sig = _active_references_signature(snapshot, spec.id, items, step_fingerprints)
        fp = _sha256_json({
            'itemId': str(item_id),
            'spec': _step_spec_signature(spec),
            'modelFingerprint': model_fp,
            **({'harnessModelId': harness_model_id} if harness_model_id else {}),
            'references': ref_sig,
        })
        step_fingerprints[item_id] = fp

        all_upstreams_cached = all(step_cached.get(dep, False) for dep in deps)
        cached_match = None
        if cache_policy != 'force_all' and item_id not in forced_ids and all_upstreams_cached:
            cached_match = _matching_cached_job(snapshot, item, spec, items, model_fp, harness_model_id)

        is_cached = cached_match is not None
        step_cached[item_id] = is_cached

        if not is_cached and item.locked:
            issues.append(PipelineStepIssue(
                code='pipeline_step_locked',
                message='流水线包含已锁定的待运行节点，请先解锁后再运行。',
                itemId=item_id,
            ))

        compiled_steps.append(CompiledPipelineStep(
            itemId=item_id,
            kind='generation',
            upstreamItemIds=deps,
            inputFingerprint=fp,
            cached=is_cached,
            cacheCandidateJobId=cached_match[0].id if cached_match else None,
            cacheCandidateAssetId=cached_match[1] if cached_match else None,
            expectedVersions=(
                ObjectVersion(objectType='generation_spec', id=spec.id, revision=spec.revision),
                ObjectVersion(objectType='canvas_item', id=item.id, revision=item.revision),
            ),
        ))

    if scope.kind == 'group':
        group = items.get(scope.groupId)
        if isinstance(group, GroupCanvasItem) and group.assembly is not None:
            clip_ids = tuple(clip.itemId for clip in group.assembly.clips)
            timeline = items.get(group.assembly.timelineItemId)
            unpublished = group.draftRunPlan and any(entry.kind == 'source' for entry in group.draftRunPlan.entries)
            if unpublished or not set(clip_ids).issubset(step_id_set) or timeline is None or timeline.kind != 'timeline':
                issues.append(PipelineStepIssue(code='pipeline_assembly_invalid',
                    message='流水线组装缺少目标时间线或生成片段。', itemId=group.id))
            else:
                compiled_steps.append(CompiledPipelineStep(
                    itemId=group.assembly.timelineItemId,
                    kind='assembly',
                    upstreamItemIds=clip_ids,
                    inputFingerprint=assembly_input_fingerprint(
                        group, [step_fingerprints[cid] for cid in clip_ids],
                    ),
                    cached=False,
                ))
                topo_order.append(group.assembly.timelineItemId)

    planned_new = sum(1 for step in compiled_steps if step.kind == 'generation' and not step.cached)
    return CompiledPipelineGraph(
        projectId=snapshot.project.id,
        scope=scope,
        cachePolicy=cache_policy,
        steps=tuple(compiled_steps),
        topologicalOrder=tuple(topo_order),
        issues=tuple(issues),
        plannedNewJobs=planned_new,
    )
