"""Apply an actual output and its recorded creative inputs in one editable commit.

The version family comes from durable node bindings and accepted job ownership,
never filenames or matching bytes. Jobs, results and input snapshots are read only.
"""
from copy import deepcopy
from uuid import UUID, uuid5

from opendirector.application.creation.creation_canvas import (
    CreationCanvas, asset_ref, current_asset, prompt_projection, resolve_reference, resolved_inputs,
)
from opendirector.domain.creation.generation import FollowingReference, validate_generation
from opendirector.domain.creation.canvas import VideoCanvasItem, media_card_size
from opendirector.domain.creation.commands import EditorWrite
from opendirector.domain.creation.harness_sources import HARNESS_PROTOCOL
from opendirector.domain.creation.models import ModelConfigPublic
from opendirector.domain.creation.index import object_index
from opendirector.domain.creation.validation import ContractError
from opendirector.domain.input_rules import input_rules
from opendirector.domain.projects import ProjectError
from opendirector.ports.gateway import gateway


def blocking_version_jobs(snapshot, item):
    binding = item.binding
    owner = binding.objectRef if binding.role == 'generation' else binding.draftSpec if binding.role == 'empty' else None
    # Once a local stop completes, cancel intent fences off automatic adoption.
    def still_active_or_unknown(job):
        if job.status in {'queued', 'running'}:
            return True
        if job.cancelRequested:
            return False
        unknown_submission = (job.errorDetails is not None
                              and job.errorDetails.category == 'submission_unknown')
        return (job.recovery in {'review', 'remote'}
                and (unknown_submission or job.externalTaskId is not None))
    return [
        job.id for job in snapshot.jobs
        if (job.originItemId == item.id or (owner and job.inputSnapshot.spec.id == owner.id))
        and still_active_or_unknown(job)
    ]


def same_rules(current, frozen):
    live, old = current.voiceLibrary, frozen.voiceLibrary
    if (live is None) != (old is None):
        return False
    if live is not None:
        if old.connectionId not in {live.connectionId, live.legacyConnectionId}:
            return False
        if any(getattr(live, name) != getattr(old, name)
               for name in set(type(live).model_fields) - {'connectionId', 'legacyConnectionId'}):
            return False
    return current.model_dump(exclude={'voiceLibrary'}) == frozen.model_dump(exclude={'voiceLibrary'})


def available_model(projects, frozen):
    """A removed or repurposed model remains evidence, never an implicit fallback."""
    try:
        config = gateway().models(projects.local.repository).resolve(str(frozen.modelConfigId), frozen.kind)
        public = ModelConfigPublic.from_service(config, input_rules(config))
        fields = ('kind', 'url', 'modelId', 'protocol', 'connectionType', 'videoAdapter')
        if any(getattr(public, field) != getattr(frozen, field) for field in fields):
            return None
        if frozen.inputRules is not None:
            if public.protocol == HARNESS_PROTOCOL:
                return public.model_copy(update={'inputRules': frozen.inputRules})
            if not same_rules(public.inputRules, frozen.inputRules):
                return None
        return public
    except (ProjectError, ValueError):
        return None


def version_family(item, snapshot, bindings):
    family, spec_ids = {}, set()
    for node_id, spec_id, asset_id, command_id in bindings:
        if node_id != item.id:
            continue
        if spec_id is not None:
            spec_ids.add(spec_id)
        if asset_id is not None:
            family.setdefault(asset_id, dict(commandId=command_id))
    jobs = {job.id: job for job in snapshot.jobs}
    for result in snapshot.results:
        job = jobs[result.jobId]
        owned = job.originItemId == item.id or result.specId in spec_ids
        retained_video = (not owned and item.kind == 'video' and item.binding.role == 'generation'
                          and result.asset.assetId in family)
        if owned or retained_video:
            family.setdefault(result.asset.assetId, dict(commandId=None))
            family[result.asset.assetId].update(result=result, job=job, retained=retained_video)
    return family


def primary_result_kinds(snapshot):
    return {str(result.jobId): result.asset.kind
            for result in snapshot.results if result.role == 'primary'}


def companion_artifact(item, parent, asset, primary_kind):
    return (parent is not None and parent.role != 'primary'
            and (asset.kind != item.kind or primary_kind != item.kind))


def media_item(snapshot, item_id):
    item_id = UUID(str(item_id))
    item = next((i for i in snapshot.canvasItems if i.id == item_id), None)
    if item is None or item.kind not in {'text', 'image', 'video', 'audio'}:
        raise ContractError('missing_object', '该媒体节点不存在。', item_id)
    return item


def indexed_bindings(facts):
    return ((item_id, spec_id, asset_id, fact.command_id)
            for fact in reversed(facts)
            for item_id, spec_id, asset_id in fact.media_bindings)


def record_bindings(records, item_id):
    for record in reversed(records):
        previous = next((i for i in record.snapshot.canvasItems if i.id == item_id), None)
        if previous is None:
            continue
        binding = previous.binding
        owner = binding.objectRef if binding.role == 'generation' else binding.draftSpec if binding.role == 'empty' else None
        asset = current_asset(record.snapshot, previous)
        yield (item_id, owner.id if owner else None, asset.id if asset else None, record.command.commandId)


def current_references_differ(snapshot, frozen):
    """Compare content, not source revisions (moves/renames do not change inputs)."""
    groups = {}
    for reference in frozen.references:
        groups.setdefault(reference.referenceId, []).append(reference)
    for reference_id, historical in groups.items():
        first = historical[0]
        if first.sourceVersion is None:
            continue  # An explicit asset has no live node to follow.
        reference = FollowingReference(id=reference_id, projectId=snapshot.project.id,
            targetSpecId=frozen.spec.id, role=first.role, binding='follow_current',
            source=dict(id=first.sourceVersion.id))
        try:
            current = resolve_reference(snapshot, reference)
        except ContractError:
            return True  # Applying still performs the authoritative validation.
        def content(values):
            return [(value.asset, value.subjectRole, value.role) for value in values]
        if content(current) != content(historical):
            return True
    return False


def node_versions(projects, project_id, item_id, *, assets):
    snapshot, facts, path = projects.snapshot_with_history_facts(project_id)
    item = media_item(snapshot, item_id)
    family = version_family(item, snapshot, indexed_bindings(facts))
    primary_kinds = primary_result_kinds(snapshot)
    check = assets.snapshot_availability(snapshot, resolved_path=path) if item.kind != 'video' else None
    models = {}
    rows, artifacts = [], []
    for asset in reversed(snapshot.assets):
        evidence = family.get(asset.id)
        if evidence is None:
            continue
        parent = evidence.get('result')
        asset_id = asset.id
        available = True
        try:
            # Empty text is a valid stored version, even if it cannot be a reference.
            if check is not None:
                check(asset)
            else:
                available = assets.media_file_present(path, asset)
        except (ProjectError, ContractError, OSError, ValueError):
            available = False
        job = evidence.get('job')
        if job:
            key = job.inputSnapshot.model.model_dump_json()
            if key not in models:
                models[key] = available_model(projects, job.inputSnapshot.model) is not None
        row = dict(asset=asset, source='generated' if job else asset.provenance.source,
            role=getattr(parent, 'role', 'primary') if job else None,
            variant=getattr(parent, 'variant', None) if job else None,
            track=getattr(parent, 'track', None) if job else None,
            available=available, commandId=evidence['commandId'], resultId=evidence['result'].id if job else None,
            jobId=job.id if job else None, createdAt=job.createdAt if job else None, inputSnapshot=job.inputSnapshot if job else None,
            targetLanguage=getattr(job.inputSnapshot.spec.parameters, 'targetLanguage', None) if job else None,
            modelAvailable=models[key] if job else None,
            currentReferencesDiffer=bool(job and not evidence['retained'] and current_references_differ(snapshot, job.inputSnapshot)))
        if companion_artifact(item, parent, asset,
                              primary_kinds.get(str(job.id), item.kind) if job else item.kind):
            row['inputSnapshot'] = None
            artifacts.append(row)
        else:
            rows.append(row)
    current = current_asset(snapshot, item)
    return deepcopy(dict(item=item, versions=rows, artifacts=artifacts, currentAssetId=current.id if current else None,
        blockingJobIds=blocking_version_jobs(snapshot, item),
        eventCursor=snapshot.eventCursor,
        expectedVersions=[dict(objectType=kind, id=obj.id, revision=obj.revision)
                          for (kind, _), obj in object_index(snapshot).items()]))


def read_version_media(history, before, payload, bindings):
    item = media_item(before, payload.itemId)
    family = version_family(item, before, bindings)
    evidence = family.get(payload.asset.assetId)
    if evidence is None:
        raise ContractError('reference_invalid', '该素材不属于此节点的历史版本。', payload.asset.assetId)
    assets = history.assets
    asset = assets._reference(before, payload.asset)
    job = evidence.get('job')
    result = evidence.get('result')
    playable = (item.kind == 'audio' and asset.kind == 'video' and job is not None
                and job.inputSnapshot.spec.kind == 'audio' and getattr(result, 'role', 'primary') == 'primary')
    if asset.kind != item.kind and not playable:
        raise ContractError('invalid_input', '历史素材类型与节点不匹配。', item.id)
    read_media = assets.snapshot_media_reader(before)
    if asset.id in assets._prepared:
        assets.reference_available(before.project.id, asset.id, snapshot=before)
    else:
        stream, _ = read_media(asset.id)
        stream.close()
    return item, asset, evidence, read_media


def apply_node_version(history, before, command, records):
    projects, payload = history.projects, command.payload
    bindings = indexed_bindings(records) if payload.asset.kind == 'video' else record_bindings(records, payload.itemId)
    item, asset, evidence, read_media = read_version_media(history, before, payload, bindings)
    assets = history.assets
    data = before.model_dump(mode='json')
    target = CreationCanvas._editable(data, item.id)
    current_spec_id = item.binding.objectRef.id if item.binding.role == 'generation' else item.binding.draftSpec.id if item.binding.role == 'empty' and item.binding.draftSpec else None
    if blocking_version_jobs(before, item):
        raise ContractError('revision_conflict', '节点有未结束或待确认任务，请先处理任务。', item.id)
    job = evidence.get('job')
    role = getattr(evidence.get('result'), 'role', 'primary')
    if job is not None and role != 'primary':
        raise ContractError('result_not_adoptable', '附加产物（音轨、字幕）不能替代主结果采用。', payload.asset.assetId)
    if job is None:
        if item.binding.role == 'generation':
            if item.kind != 'text' and not (item.kind == 'image' and asset.provenance.source == 'edited'):
                raise ContractError('role_restricted', '生成节点不能采用手工素材版本。', item.id)
            target['binding']['materialOverride'] = asset_ref(asset).model_dump(mode='json')
        else:
            target['binding'] = dict(role='material', objectRef=asset_ref(asset).model_dump(mode='json'))
        if item.kind == 'image':
            target['editors'] = [ref for ref in target['editors'] if ref['kind'] not in {'layers', 'image_crop'}]
            provenance = asset.provenance
            if provenance.source == 'edited':
                document = next((doc for record in reversed(records)
                    for doc in record.snapshot.editorDocuments
                    if doc.id == provenance.editorDocumentId and doc.revision == provenance.editorRevision), None)
                if document is None or document.kind not in {'layers', 'image_crop'}:
                    raise ContractError('reference_invalid', '编辑版本的文档无法恢复。', asset.id)
                current = CreationCanvas._get(data, 'editor_document', document.id)
                # Restoring a shared document must respect every owner's lock.
                CreationCanvas(projects)._mutate(data, 'editor.save', EditorWrite(document=document.model_copy(update={'revision': current['revision']})))
                target['editors'].append(dict(objectType='editor_document', id=str(document.id), kind=document.kind))
        return history._revisions(before, data)

    frozen, result = job.inputSnapshot, evidence['result']
    retained_video = item.kind == 'video' and current_spec_id is not None and current_spec_id != frozen.spec.id
    if current_spec_id is not None and current_spec_id != frozen.spec.id and not retained_video:
        raise ContractError('reference_invalid', '历史执行不属于节点的生成配置。', item.id)
    spec = CreationCanvas._get(data, 'generation_spec', current_spec_id if retained_video else frozen.spec.id)
    model = available_model(projects, frozen.model)
    spec.update(frozen.spec.model_dump(mode='json', exclude={'id', 'revision', 'currentResultId'}))
    spec.update(currentResultId=None if retained_video else str(result.id),
                modelConfigId=str(frozen.spec.modelConfigId) if model else None)
    target['binding'] = dict(role='generation', objectRef=dict(objectType='generation_spec', id=spec['id']))
    if retained_video:
        target['binding']['materialOverride'] = asset_ref(asset).model_dump(mode='json')
    if item.kind == 'image':
        target['editors'] = [ref for ref in target['editors'] if ref['kind'] not in {'layers', 'image_crop'}]
    policy = 'pinned' if retained_video else payload.referencePolicy
    restore_version_references(data, frozen, spec, command, policy, remap_ids=retained_video)
    after = history._revisions(before, data)
    configured = next(s for s in after.generationSpecs if str(s.id) == spec['id'])
    resolved = resolved_inputs(after, configured.id, model.inputRules if model else frozen.model.inputRules)
    checked = set()
    for value in resolved:
        asset_id = value.asset.assetId
        assets._reference(after, value.asset)
        if asset_id not in checked:
            if asset_id in assets._prepared:
                assets.reference_available(before.project.id, asset_id, snapshot=before)
            else:
                assets.check_reference_media(*read_media(asset_id))
            checked.add(asset_id)
    if model:
        try:
            validate_generation(configured, model, resolved)
        except (ValueError, ProjectError) as error:
            raise ContractError.from_error(error, item.id) from error
    return after


def export_node_version(history, before, command, facts):
    payload = command.payload
    if payload.asset.kind != 'video':
        raise ContractError('invalid_input', '仅支持导出视频生成版本。', payload.itemId)
    item, asset, evidence, _ = read_version_media(history, before, payload, indexed_bindings(facts))
    job = evidence.get('job')
    if job is None:
        raise ContractError('role_restricted', '此版本没有可恢复的生成记录。', item.id)
    if any(other.id == payload.outputId for other in before.canvasItems):
        raise ContractError('revision_conflict', '导出节点标识已存在。', payload.outputId)

    frozen = job.inputSnapshot
    model = available_model(history.projects, frozen.model)
    data = before.model_dump(mode='json')
    spec_id = uuid5(command.commandId, 'exported-generation-spec')
    spec = frozen.spec.model_dump(mode='json', exclude={'revision', 'currentResultId'})
    spec.update(id=str(spec_id), revision=1, currentResultId=None,
                modelConfigId=str(frozen.spec.modelConfigId) if model else None)
    data['generationSpecs'].append(spec)
    width, height = media_card_size('video', asset.metadata.width, asset.metadata.height, item.width, item.height)
    exported = VideoCanvasItem(
        id=payload.outputId, projectId=command.projectId, kind='video', title=item.title,
        position=payload.position, width=width, height=height,
        binding=dict(role='generation', objectRef=dict(id=spec_id), materialOverride=asset_ref(asset)),
    )
    data['canvasItems'].append(exported.model_dump(mode='json'))
    restore_version_references(data, frozen, spec, command, 'pinned', remap_ids=True)
    return history._revisions(before, data)


def restore_version_references(data, frozen, spec, command, reference_policy, *, remap_ids=False):
    old_refs = {ref['id']: ref for ref in data['references']}
    groups = {}
    for resolved in frozen.references:
        groups.setdefault(resolved.referenceId, []).append(resolved)
    refs, replacements = [], {}
    namespace = UUID(spec['id']) if remap_ids else command.commandId
    for reference_id, resolved in groups.items():
        first = resolved[0]
        follow = reference_policy == 'follow_current' and first.sourceVersion is not None
        values = [first] if follow else resolved
        replacements[str(reference_id)] = []
        for index, value in enumerate(values):
            key = str(reference_id if not remap_ids and index == 0 else uuid5(namespace, f'{reference_id}:{index}'))
            prior = old_refs.get(key)
            if prior and prior['targetSpecId'] != spec['id']:
                raise ContractError('reference_invalid', '参考身份已用于另一配置。', UUID(prior['id']))
            ref = dict(id=key, projectId=str(command.projectId), revision=prior['revision'] if prior else 1,
                active=True, targetSpecId=spec['id'], order=len(refs), role=value.role,
                binding='follow_current' if follow else 'pinned',
                source=dict(objectType='canvas_item', id=str(first.sourceVersion.id)) if follow else value.asset.model_dump(mode='json'))
            if value.frameTimeMs is not None:
                ref['frameTimeMs'] = value.frameTimeMs
            if not follow:
                ref['subjectRole'] = value.subjectRole
                ref['sourceVersion'] = value.sourceVersion.model_dump(mode='json') if value.sourceVersion else None
            refs.append(ref)
            replacements[str(reference_id)].append(key)
    restored = {r['id'] for r in refs}
    data['references'] = [{**r, 'active': False} if r['targetSpecId'] == spec['id'] else r
                          for r in data['references'] if r['id'] not in restored] + refs
    if spec['promptContent'] is not None:
        spec['promptContent'] = [deepcopy(part) if part['type'] == 'text' else dict(type='reference', referenceId=key)
            for part in spec['promptContent']
            for key in ([None] if part['type'] == 'text' else replacements[part['referenceId']])]
        spec['prompt'] = prompt_projection(data, spec)
