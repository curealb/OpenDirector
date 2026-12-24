"""Semantic creation commands and projections over the single project aggregate.

Mutations work on a private draft. The repository validates and publishes the
entire transaction once, including versions, receipt and outbox event.
"""
import asyncio
from functools import cache, partial
from uuid import UUID, uuid4

from pydantic import JsonValue
from pydantic_core import to_jsonable_python

from opendirector.application.library.creation_assets import CreationAssets

from opendirector.domain.creation.assets import AssetRef
from opendirector.domain.creation.base import CanvasItemVersion, ObjectVersion, Point
from opendirector.domain.creation.commands import (
    CanvasCreateGeneration, CanvasShow, EditorWrite, Query, SpecWrite, ResultFeedbackCount, ResultFeedbackEntry, ResultFeedbackResult,
)
from opendirector.domain.creation.generation import FollowingSource, ResolvedReference, ResultFeedback
from opendirector.domain.creation.harness_sources import HARNESS_CONFIG_KINDS
from opendirector.domain.creation.canvas import CanvasReferenceSources, canvas_origin, FollowingReferenceSource, PinnedReferenceSource, media_card_size, node_capabilities, TimelineCanvasItem, VideoCanvasItem
from opendirector.domain.creation.models import ModelConfigPublic
from opendirector.domain.creation.project import ProjectSnapshot, asset_references
from opendirector.domain.creation.index import object_index
from opendirector.domain.creation.validation import ContractError
from opendirector.domain.input_rules import input_rules
from opendirector.domain.rule_facts import FRAME_IMAGE_LIMIT
from opendirector.domain.projects import ProjectError
from opendirector.ports.gateway import gateway
from opendirector.ports.execution import live_snapshot

DELIVERY_GUIDANCE = ('Inspect this existing asset directly. Local copies and extracted inspection frames do not need '
    'publishing or new canvas items. Publish only new deliverables; create another display only when requested.')

COLLECTIONS = {'canvas_item': 'canvasItems', 'generation_spec': 'generationSpecs',
               'reference': 'references', 'editor_document': 'editorDocuments',
               'asset': 'assets', 'job': 'jobs', 'result': 'results'}
DOWNSTREAM = {'text': {'text', 'image', 'video', 'motion'}, 'image': {'text', 'image', 'video', 'audio', 'timeline', 'subject', 'motion', 'character_workshop'},
              'video': {'text', 'video', 'audio', 'timeline', 'subject', 'motion', 'character_workshop'}, 'audio': {'text', 'video', 'audio', 'timeline', 'motion'},
              'subject': {'image', 'video', 'audio'}}


def downstream_kinds(snapshot, source):
    if source.kind == 'subject':
        doc = next(doc for doc in snapshot.editorDocuments if doc.id == source.binding.objectRef.id)
        if doc.data.main and doc.data.main.kind == 'video':
            return {'video'}
    return DOWNSTREAM.get(source.kind, set())


def prompt_projection(data, spec):
    """Structured text is authoritative; labels never identify relationships."""
    if spec['promptContent'] is None:
        return spec['prompt']
    references = {ref['id']: ref for ref in data['references']}
    items = {item['id']: item for item in data['canvasItems']}
    assets = {asset['id']: asset for asset in data['assets']}
    result = []
    for part in spec['promptContent']:
        if part['type'] == 'text':
            result.append(part['text'])
        else:
            ref = references.get(part['referenceId'])
            if not ref or not ref['active'] or ref['targetSpecId'] != spec['id']:
                raise ContractError('reference_invalid', '正文引用的参考关系已不存在。')
            source = items.get(ref['source']['id']) if ref['binding'] == 'follow_current' else assets.get(ref['source']['assetId'])
            result.append('@' + ((source.get('title') or source.get('name') or '参考') if source else '参考'))
    return ''.join(result)


def visible_item_ids(snapshot):
    items = {item.id: item for item in snapshot.canvasItems}
    states = {}
    for item in snapshot.canvasItems:
        chain, current = [], item
        while current is not None and current.id not in states:
            chain.append(current)
            current = items.get(current.parentId)
        visible = states[current.id] if current else True
        for value in reversed(chain):
            visible = visible and value.visible
            states[value.id] = visible
    return {key for key, visible in states.items() if visible}


def asset_ref(asset):
    return AssetRef(assetId=asset.id, revision=asset.revision, fingerprint=asset.fingerprint, kind=asset.kind)


def current_asset(snapshot, item):
    if item.binding.role == 'material':
        return next((a for a in snapshot.assets if a.id == item.binding.objectRef.assetId), None)
    if item.binding.role == 'generation':
        if item.binding.materialOverride is not None:
            return next((a for a in snapshot.assets if a.id == item.binding.materialOverride.assetId), None)
        spec = next(s for s in snapshot.generationSpecs if s.id == item.binding.objectRef.id)
        result = next((r for r in snapshot.results if r.id == spec.currentResultId), None)
        return next((a for a in snapshot.assets if result and a.id == result.asset.assetId), None)
    return None


def asset_agent_run_id(snapshot, asset):
    provenance = asset.provenance
    run_id = getattr(provenance, 'agentRunId', None)
    if run_id:
        return str(run_id)
    job_id = getattr(provenance, 'jobId', None)
    if not job_id:
        return ''
    job = next((value for value in (getattr(snapshot, 'jobs', ()) or ())
                if str(getattr(value, 'id', '')) == str(job_id)), None)
    return str(getattr(job, 'agentRunId', '') or '') if job is not None else ''


def resolve_reference(snapshot, reference):
    """Resolve one level only: hidden/current and cyclic sources are ordinary reads."""
    assets = {a.id: a for a in snapshot.assets}
    source_version, document_version, sources, source_title = None, None, [], ''
    if reference.binding == 'pinned':
        source_version = reference.sourceVersion
        sources = [(reference.source, reference.subjectRole)]
    else:
        item = next((i for i in snapshot.canvasItems if i.id == reference.source.id), None)
        if item is None:
            raise ContractError('reference_invalid', '参考节点不存在。', reference.id)
        source_version = ObjectVersion(objectType='canvas_item', id=item.id, revision=item.revision)
        source_title = item.title
        if item.kind == 'subject':
            doc = next(d for d in snapshot.editorDocuments if d.id == item.binding.objectRef.id)
            document_version = ObjectVersion(objectType='editor_document', id=doc.id, revision=doc.revision)
            if doc.data.main:
                sources = [(doc.data.main, 'main'), *((a, 'auxiliary') for a in doc.data.auxiliaries),
                           *(([(doc.data.voice, 'voice')]) if doc.data.voice else [])]
        else:
            asset = current_asset(snapshot, item)
            if asset:
                sources = [(asset_ref(asset), None)]
    if not sources:
        raise ContractError('reference_invalid', '空白节点或缺失素材不能作为参考。', reference.id)
    resolved = []
    for ref, subject_role in sources:
        asset = assets.get(ref.assetId)
        if asset is None or asset.fingerprint != ref.fingerprint:
            raise ContractError('reference_invalid', '参考素材不存在或内容已变化。', reference.id)
        resolved.append(ResolvedReference(referenceId=reference.id, role=reference.role, frameTimeMs=reference.frameTimeMs,
            asset=ref if reference.binding == 'pinned' else asset_ref(asset),
            metadata=asset.metadata, sourceVersion=source_version, documentVersion=document_version, subjectRole=subject_role,
            name=asset.name, sourceTitle=source_title))
    return resolved


def reference_source_key(reference):
    if reference['binding'] == 'follow_current':
        return ('follow_current', reference['source']['id'])
    version = reference.get('sourceVersion') or {}
    return ('pinned', reference['source'], version.get('id'), reference.get('subjectRole'))


def reference_policy(spec, values, rules=None, *, selected_frame=False):
    output = []
    frame_roles = set(rules.frameRoles) if rules and rules.frameRoles else {'first_frame'}
    for value in values:
        kind = value.asset.kind
        accepted = rules is not None and kind in rules.allowedKinds and not (
            (kind == 'image' and not rules.maxImages) or (kind == 'video' and not rules.maxVideos)
            or (kind == 'audio' and not rules.maxAudios))
        ignored = spec.kind == 'audio' and not (kind in {'image', 'video', 'audio'} and accepted)
        if spec.kind == 'video' and spec.parameters.videoMode == 'first_frame':
            ignored = kind not in {'text', 'image'} or kind == 'image' and (value.subjectRole is not None or not selected_frame or value.role not in frame_roles)
            if ignored and rules and rules.profile == 'happywan' and kind in {'image', 'audio', 'video'}:
                raise ContractError('reference_invalid', 'HappyWan 首尾帧与普通媒体参考互斥。', value.referenceId)
            if selected_frame and value.role in {'first_frame', 'last_frame'} and ignored:
                raise ContractError('reference_invalid', '指定的首尾帧不能作为图片传入当前模型；请使用明确的图片素材引用，且不要填写主体槽位 subjectRole。', value.referenceId)
        if value.subjectRole is not None and rules is not None:
            ignored = ignored or kind not in rules.allowedKinds or (kind == 'image' and not rules.maxImages) or (kind == 'video' and not rules.maxVideos) or (kind == 'audio' and not rules.maxAudios)
            if spec.kind == 'video' and spec.parameters.videoMode in {'continuation', 'control'} and kind == 'video':
                ignored = True  # Subject clips are neither a remote continuation ID nor a control video.
        transmission = 'context_only' if ignored else 'latent' if value.role == 'continuation' else 'metadata' if spec.kind == 'text' and kind in {'audio', 'video'} else 'content'
        output.append(value.model_copy(update={'transmission': transmission}))
    return tuple(output)


def resolved_inputs(snapshot, spec_id, rules=None, *, excluded_ids=frozenset()):
    spec = next(s for s in snapshot.generationSpecs if s.id == spec_id)
    mentioned = list(dict.fromkeys(part.referenceId for part in spec.promptContent or () if part.type == 'reference'))
    refs = sorted((r for r in snapshot.references if r.active and r.targetSpecId == spec_id and r.id not in excluded_ids),
        key=lambda r: (mentioned.index(r.id) if r.id in mentioned else len(mentioned), r.order, str(r.id)))
    items = {item.id: item for item in snapshot.canvasItems}
    for ref in refs:
        if ref.binding == 'follow_current':
            source = items.get(ref.source.id)
            if source and spec.kind not in downstream_kinds(snapshot, source):
                raise ContractError('reference_invalid', '来源节点当前内容不支持作为该类型节点的参考。', ref.id)
    return reference_policy(spec, [value for ref in refs for value in resolve_reference(snapshot, ref)], rules,
        selected_frame=any(ref.role in {'first_frame', 'last_frame'} for ref in refs))


def reference_source_visible(ref, visible):
    if ref.binding == 'follow_current':
        return ref.source.id in visible
    return ref.sourceVersion is None or ref.sourceVersion.id in visible


def current_generation_inputs(snapshot, spec, rules, visible=None):
    """Resolve active business references independently of canvas visibility.

    ``visible`` remains a projection hint for callers; hiding a display object
    does not deactivate references, remove prompt parts, or change adoption.
    """
    return spec, resolved_inputs(snapshot, spec.id, rules)


def validate_frame_reference_limit(snapshot):
    items = {item.id: item for item in snapshot.canvasItems}
    for spec in snapshot.generationSpecs:
        if spec.kind != 'video' or spec.parameters.videoMode != 'first_frame':
            continue
        images = set()
        for ref in snapshot.references:
            if not ref.active or ref.targetSpecId != spec.id:
                continue
            if ref.binding == 'pinned' and ref.source.kind == 'image' and ref.subjectRole is None:
                images.add(('asset', ref.source.assetId))
            elif ref.binding == 'follow_current' and items[ref.source.id].kind == 'image':
                images.add(('node', ref.source.id))
        if len(images) > FRAME_IMAGE_LIMIT:
            raise ContractError('reference_invalid', f'首尾帧模式最多连接 {FRAME_IMAGE_LIMIT} 个图片节点，请先断开多余连线。', spec.id)


def reference_evidence(snapshot, spec, reference):
    result = next((r for r in snapshot.results if r.id == spec.currentResultId), None)
    if result is None:
        return 'pending'
    job = next((j for j in snapshot.jobs if j.id == result.jobId), None)
    if job is None:
        return 'unknown'
    old = [r for r in job.inputSnapshot.references if r.referenceId == reference.id and r.transmission != 'context_only']
    if reference.binding == 'pinned' and reference.sourceVersion:
        # A historical subject reference expands into independent fixed slots.
        # Match the recorded source + asset + role, not the newly split ID.
        old = [r for r in job.inputSnapshot.references
               if r.sourceVersion and r.sourceVersion.id == reference.sourceVersion.id
               and r.asset.assetId == reference.source.assetId and r.role == reference.role
               and r.subjectRole == reference.subjectRole and r.transmission != 'context_only']
        old = old[:1]

    try:
        now = reference_policy(spec, resolve_reference(snapshot, reference), job.inputSnapshot.model.inputRules,
            selected_frame=any(r.active and r.role in {'first_frame', 'last_frame'} and r.targetSpecId == spec.id for r in snapshot.references))
        now = [r for r in now if r.transmission != 'context_only']
    except ContractError:
        return 'unavailable'
    # Layout/visibility/title revisions are not evidence of a creative change.
    identity = lambda refs: [(r.asset.assetId, r.asset.fingerprint, r.role, r.subjectRole) for r in refs]
    if reference.binding == 'pinned' and reference.sourceVersion:
        source = next((i for i in snapshot.canvasItems if i.id == reference.sourceVersion.id), None)
        asset = current_asset(snapshot, source) if source else None
        if source and source.kind == 'subject':
            doc = next(d for d in snapshot.editorDocuments if d.id == source.binding.objectRef.id)
            candidates = ([doc.data.main] if reference.subjectRole == 'main' else
                          [doc.data.voice] if reference.subjectRole == 'voice' else doc.data.auxiliaries)
            matches = any(ref and ref.assetId == reference.source.assetId and ref.fingerprint == reference.source.fingerprint for ref in candidates)
        else:
            matches = bool(asset and asset.id == reference.source.assetId and asset.fingerprint == reference.source.fingerprint)
        if not matches:
            return 'pending'
    return 'used' if old and identity(old) == identity(now) else 'pending'


def _timeline_clip_ids(document):
    if not document or document.get('kind') != 'timeline':
        return set()
    return {clip['id'] for track in document['data']['tracks'] for clip in track['clips']}


def _asset_key(ref):
    return (str(ref.assetId), ref.revision, ref.fingerprint, ref.kind)


def bind_unique_timeline_sources(data, document, *, new_slot_ids):
    """Attach assembly provenance for new timeline clips with one visible source.

    Multiple visible nodes that share the same asset are left unconnected. Existing
    connections and already saved clips are left unchanged. External imports with
    no canvas node stay unconnected.
    """
    if document.get('kind') != 'timeline' or not new_slot_ids:
        return
    snapshot = ProjectSnapshot.model_validate(data)
    visible = visible_item_ids(snapshot)
    connections = list(document.get('inputConnections') or [])
    used_sources = {str(value['sourceId']) for value in connections}
    used_slots = {value['slotId'] for value in connections}
    by_asset = {}
    for item in snapshot.canvasItems:
        if item.id not in visible:
            continue
        asset = current_asset(snapshot, item)
        if asset is None or 'timeline' not in downstream_kinds(snapshot, item):
            continue
        try:
            CreationCanvas._editable(data, item.id)
        except ContractError:
            continue
        by_asset.setdefault(_asset_key(asset_ref(asset)), []).append(item)
    for track in document['data']['tracks']:
        for clip in track['clips']:
            if clip['id'] not in new_slot_ids or clip['id'] in used_slots:
                continue
            ref = AssetRef.model_validate(clip['resource']['asset'])
            candidates = by_asset.get(_asset_key(ref), [])
            if len(candidates) != 1:
                continue
            source = candidates[0]
            if source.kind != ref.kind or str(source.id) in used_sources:
                continue
            connections.append(dict(id=str(uuid4()), sourceId=str(source.id), slotId=clip['id'],
                                    asset=asset_ref(current_asset(snapshot, source)).model_dump(mode='json')))
            used_sources.add(str(source.id))
            used_slots.add(clip['id'])
    document['inputConnections'] = connections


def validate_agent_source_change(kind, current_model, requested_model, spec_id):
    current, requested = str(current_model), str(requested_model)
    harness_kinds = (HARNESS_CONFIG_KINDS.get(current), HARNESS_CONFIG_KINDS.get(requested))
    if current == requested:
        return
    if kind == 'image' and 'image' in harness_kinds:
        raise ContractError('harness_image_selection_changed',
                            '图片来源与节点或助手的选择不一致。已有节点请在画布确认来源。使用助手生成时，请在「媒体模型」中选择相同来源后重试。',
                            spec_id)
    if kind == 'text' and 'agent' in harness_kinds:
        raise ContractError('harness_text_selection_changed',
            '文本来源与节点当前选择不一致。请沿用原来源，或在画布节点上手动选择新的文本来源后重试。',
            spec_id)


class CreationCanvas:
    def __init__(self, projects):
        self.projects = projects
        from opendirector.application.library.creation_assets import CreationAssets
        self.assets = CreationAssets(projects)

    def _available(self, asset):
        return self.assets.reference_available(asset.projectId, asset.id)

    def execute(self, command, *, session=None, source='ui', preferred_image_model=None, assignment_models=None):
        service = self
        if self.projects.media_bindings is not None:
            operations = command.payload.operations if command.type == 'creation.batch' else (command,)
            ids, references, editors = set(), [], set()
            shown_subjects = {}
            for op in operations:
                if op.type in {'editor.create', 'editor.save', 'timeline.create'}:
                    document = op.payload.document
                    if document.kind == 'timeline':
                        from ..timeline.creation_timeline import timeline_source_refs
                        ids.update(ref.assetId for ref in timeline_source_refs(document.data))
                    ids.update(connection.asset.assetId for connection in document.inputConnections)
                    if document.kind in {'layers', 'image_crop', 'subject'}:
                        ids.update(ref.assetId for ref in asset_references(document))
                elif op.type == 'canvas.applyEdit':
                    ids.add(op.payload.source.assetId)
                    editors.add(op.payload.editorId)
                elif op.type == 'canvas.publishMedia':
                    ids.update(ref.assetId for ref in asset_references(op.payload.document))
                elif op.type in {'canvas.materialize', 'canvas.show'} and len(operations) > 1:
                    ids.update(ref.assetId for ref in asset_references(op.payload))
                    if op.type == 'canvas.show':
                        item = op.payload.item
                        if item.kind == 'subject' and item.binding.role == 'editor':
                            shown_subjects[item.id] = item.binding.objectRef.id
                elif op.type == 'canvas.createGeneration':
                    references.extend(op.payload.ordered_references())
                elif op.type in {'reference.add', 'reference.restore', 'reference.update'}:
                    references.append(op.payload.reference)
            if ids or references:
                replay = self.projects.replay(command)
                if replay is not None:
                    return replay
                if source in {'agent', 'ui'}:
                    self.projects.verify_session(command.projectId, session)
                snapshot = self.projects.snapshot(command.projectId)
                for ref in references:
                    if ref.binding == 'follow_current' and ref.source.id in shown_subjects:
                        editors.add(shown_subjects[ref.source.id])
                for doc in snapshot.editorDocuments:
                    if doc.id in editors:
                        ids.update(ref.assetId for ref in asset_references(doc))
                for reference in references:
                    try:
                        ids.update(value.asset.assetId for value in resolve_reference(snapshot, reference))
                    except ContractError:
                        continue
                service = CreationCanvas(self.projects)
                service.assets.prepare_references(snapshot, ids)
        apply = partial(service.apply, command=command, source=source, preferred_image_model=preferred_image_model,
                        assignment_models=assignment_models)
        return self.projects.commit(command, apply, session=session, source=source)

    def apply(self, before, command, *, source='ui', preferred_image_model=None, assignment_models=None):
        data = before.model_dump(mode='json')
        operations = command.payload.operations if command.type == 'creation.batch' else [command]
        for operation in operations:
            if operation.type != 'canvas.applyEdit':
                self._mutate(data, operation.type, operation.payload)
        # Publish against the final document in this atomic batch.
        published = set()
        for operation in operations:
            if operation.type == 'canvas.applyEdit':
                if operation.payload.itemId in published:
                    raise ContractError('invalid_input', '一次提交只能对同一节点应用一次编辑。')
                published.add(operation.payload.itemId)
                self._apply_edit(data, operation.payload, before, command)
        previous_specs = {str(spec.id): spec.model_dump(mode='json') for spec in before.generationSpecs}
        for spec in data['generationSpecs']:
            previous = previous_specs.get(spec['id'])
            if source == 'agent':
                current_model = previous['modelConfigId'] if previous else None
                if current_model:
                    validate_agent_source_change(spec['kind'], current_model, spec['modelConfigId'], UUID(spec['id']))
                elif assignment_models is not None and spec['modelConfigId']:
                    requested = spec['modelConfigId']
                    kind = 'agent' if spec['kind'] == 'text' else spec['kind']
                    if requested in HARNESS_CONFIG_KINDS and assignment_models.get(requested) != kind:
                        raise ContractError('harness_settings_changed', 'Harness 环境已变化，请在设置中重新验证。', UUID(spec['id']))
                    if kind == 'image' and assignment_models.get(preferred_image_model) == 'image':
                        validate_agent_source_change('image', preferred_image_model, requested, UUID(spec['id']))
            if spec['promptContent'] is not None and (previous is None or any(spec[key] != previous[key] for key in ('prompt', 'promptContent'))):
                spec['prompt'] = prompt_projection(data, spec)
        # Bind after every mutation in this transaction so a later canvas.show
        # in the same batch can still identify a unique visible source.
        previous_docs = {str(doc.id): doc.model_dump(mode='json') for doc in before.editorDocuments}
        for document in data['editorDocuments']:
            prior = previous_docs.get(str(document['id']))
            bind_unique_timeline_sources(
                data, document,
                new_slot_ids=_timeline_clip_ids(document) - _timeline_clip_ids(prior or {}),
            )
        # One revision per object per atomic transaction, regardless of how many
        # semantic operations touch it. New objects always begin at revision 1.
        for collection in COLLECTIONS.values():
            old = {str(obj.id): obj.model_dump(mode='json') for obj in getattr(before, collection)}
            for obj in data[collection]:
                previous = old.get(str(obj['id']))
                obj['revision'] = previous['revision'] if previous else 1
                if previous and obj != previous:
                    obj['revision'] += 1
        result = ProjectSnapshot.model_validate(data)
        validate_frame_reference_limit(result)
        from opendirector.application.library.subject_library import SubjectLibrary
        SubjectLibrary(self.projects).validate_imports(before, result)
        for doc in result.editorDocuments:
            if doc.kind == 'character_workshop':
                old = next((d for d in before.editorDocuments if d.id == doc.id), None)
                anchors = {a.id:a for s in old.data.segments for b in s.bindings for a in b.anchors} if old else {}
                if any(anchors.get(a.id) != a for s in doc.data.segments for b in s.bindings for a in b.anchors):
                    raise ContractError('role_restricted', 'Create video anchors through the workshop service.', doc.id)
                if doc.data.operations != (old.data.operations if old else {}):
                    raise ContractError('role_restricted', 'Workshop receipts are written by the service.', doc.id)
                if doc.data.runs != (old.data.runs if old else ()):
                    raise ContractError('role_restricted', 'Execution evidence is written by the workshop service.', doc.id)
                if old and doc.data.characters != old.data.characters:
                    raise ContractError('role_restricted', 'Character references are edited by the workshop service.', doc.id)
                if old and doc.data.source != old.data.source:
                    raise ContractError('role_restricted', 'Workshop sources are edited by the service.', doc.id)
                if old and {segment.id for segment in doc.data.segments} != {segment.id for segment in old.data.segments}:
                    raise ContractError('role_restricted', 'Workshop segment structure is edited by the workshop service.', doc.id)
                previous_segments = {segment.id: segment for segment in old.data.segments} if old else {}
                if any(prior and (
                    segment.bindings != prior.bindings
                    or segment.start != prior.start
                    or segment.end != prior.end
                    or segment.intent != prior.intent
                    or segment.selectedRunId != prior.selectedRunId
                    or segment.adoptedRunId != prior.adoptedRunId
                    or segment.resultClips != prior.resultClips
                ) for segment in doc.data.segments for prior in [previous_segments.get(segment.id)]):
                    raise ContractError('role_restricted', 'Bindings, timing and candidate placements are edited by the workshop service.', doc.id)
                retained={s.id:s.resultClips for s in old.data.segments} if old else {}
                if any(s.resultClips and s.resultClips!=retained.get(s.id) for s in doc.data.segments):
                    raise ContractError('role_restricted', 'Retained results are edited by the workshop service.', doc.id)
        previous_inputs = {value.id: value for doc in before.editorDocuments for value in doc.inputConnections}
        items = {item.id: item for item in result.canvasItems}
        for doc in result.editorDocuments:
            for value in doc.inputConnections:
                # The retained snapshot survives later source changes. New assembly
                # still requires an editable source of the declared media type.
                if previous_inputs.get(value.id) == value:
                    continue
                source = items.get(value.sourceId)
                if source is None or source.kind != value.asset.kind or doc.kind not in downstream_kinds(result, source):
                    raise ContractError('reference_invalid', '该节点类型不能装配到目标节点。', value.sourceId)
                self._editable(data, value.sourceId)
                actual = current_asset(result, source)
                if actual is None or asset_ref(actual) != value.asset:
                    raise ContractError('reference_invalid', '装配素材与来源节点当前内容不一致，请重新读取。', value.sourceId)
                if actual.kind in {'video', 'audio'} and actual.metadata.durationSeconds is None:
                    raise ContractError('invalid_input', '请先读取视频或音频的实际时长，再添加到目标节点。', value.sourceId)
                self._available(actual)
        return result

    def _apply_edit(self, data, payload, before, command):
        item = self._editable(data, payload.itemId)
        if item['kind'] != 'image' or item['binding']['role'] not in {'material', 'generation'}:
            raise ContractError('role_restricted', '图片编辑只能应用到已有图片内容。', payload.itemId)
        snapshot = ProjectSnapshot.model_validate(data)
        current = current_asset(snapshot, next(i for i in snapshot.canvasItems if i.id == payload.itemId))
        if current is None or asset_ref(current) != payload.source:
            raise ContractError('revision_conflict', '编辑来源已变化，请重新打开图片编辑器。', payload.itemId)
        doc = next((d for d in snapshot.editorDocuments if d.id == payload.editorId), None)
        if doc is None or doc.kind not in {'layers', 'image_crop'} or not any(ref['id'] == str(doc.id) for ref in item['editors']):
            raise ContractError('reference_invalid', '请先关联本次图片编辑文档。', payload.editorId)
        old_doc = next((d for d in before.editorDocuments if d.id == doc.id), None)
        if doc.kind == 'image_crop':
            # A reopened crop keeps its original input; a new crop starts at the
            # current image. Swapping unrelated sources is not a crop operation.
            prior_item = next((i for i in before.canvasItems if i.id == payload.itemId), None)
            retained = old_doc is not None and old_doc.kind == 'image_crop' and old_doc.data.source == doc.data.source and prior_item is not None and any(ref.id == doc.id for ref in prior_item.editors)
            if doc.data.source != payload.source and not retained:
                raise ContractError('reference_invalid', '裁剪来源不属于当前图片或保留的编辑文档。', doc.id)
            source_asset = self.assets._reference(snapshot, doc.data.source)
            if not source_asset.metadata.width or not source_asset.metadata.height:
                raise ContractError('invalid_input', '裁剪来源缺少实际图片尺寸。', source_asset.id)
            if doc.data.options.output_size(source_asset.metadata.width, source_asset.metadata.height) != (doc.data.width, doc.data.height):
                raise ContractError('invalid_input', '裁剪参数与输出尺寸不一致。', doc.id)

        expected = {(v.objectType, v.id): v.revision for v in command.expectedVersions}
        if old_doc and expected.get(('editor_document', doc.id)) != old_doc.revision:
            raise ContractError('revision_conflict', '应用编辑需要编辑文档版本。', doc.id)
        output = self.assets._reference(snapshot, payload.asset)
        if output.kind != 'image' or output.id == current.id:
            raise ContractError('invalid_input', '编辑输出必须是独立图片素材。', output.id)
        if (output.metadata.width, output.metadata.height) != (doc.data.width, doc.data.height):
            raise ContractError('invalid_input', '编辑输出尺寸与编辑文档不一致。', output.id)
        if output.provenance.source != 'upload' or any(ref.assetId == output.id for ref in asset_references(snapshot)):
            raise ContractError('role_restricted', '编辑输出已被使用，请保留其原有来源。', output.id)
        # A detached historical upload is not an unpublished render artifact.
        if any(ref.assetId == output.id for record in self.projects.history(before.project.id)
               for ref in asset_references(record.snapshot)):
            raise ContractError('role_restricted', '编辑输出已有历史用途，不能改写其来源。', output.id)
        sources = {current.id: asset_ref(current)}
        for ref in asset_references(doc):
            sources[ref.assetId] = ref
        for ref in sources.values():
            self._available(self.assets._reference(snapshot, ref))
        self.assets.require_managed_output(snapshot, output)
        revision = 1 if old_doc is None else old_doc.revision + (old_doc != doc)
        asset = self._get(data, 'asset', output.id)
        asset['provenance'] = dict(source='edited', editorDocumentId=str(doc.id),
            editorRevision=revision, sources=[ref.model_dump(mode='json') for ref in sources.values()])
        item['editors'] = [ref for ref in item['editors'] if ref['kind'] not in {'layers', 'image_crop'} or ref['id'] == str(doc.id)]
        if item['binding']['role'] == 'generation':
            item['binding']['materialOverride'] = payload.asset.model_dump(mode='json')
        else:
            item['binding']['objectRef'] = payload.asset.model_dump(mode='json')

    @staticmethod
    def _get(data, kind, object_id):
        obj = next((o for o in data[COLLECTIONS[kind]] if str(o['id']) == str(object_id)), None)
        if obj is None:
            raise ContractError('missing_object', '业务对象不存在。', object_id)
        return obj

    @classmethod
    def _editable(cls, data, item_id, *, unlocking=False):
        item = cls._get(data, 'canvas_item', item_id)
        current = item
        seen = set()
        while current:
            if str(current['id']) in seen:
                raise ContractError('invalid_input', '分组层级存在循环。', item_id)
            seen.add(str(current['id']))
            if current['locked'] and not (unlocking and current is item):
                raise ContractError('role_restricted', '节点或所属分组已锁定。', item_id)
            current = cls._get(data, 'canvas_item', current['parentId']) if current['parentId'] else None
        return item

    @staticmethod
    def _placement_lookup(items, moves=None):
        def lookup(parent_id):
            parent = items.get(parent_id)
            if parent is None:
                raise ContractError('missing_object', '业务对象不存在。', UUID(parent_id))
            if parent['kind'] != 'group':
                raise ContractError('invalid_input', '父节点必须是同一工程中的分组。', UUID(parent_id))
            move = moves.get(parent_id) if moves else None
            if move is not None:
                return move.position, None if move.positionSpace == 'canvas' else parent['parentId']
            return Point.model_validate(parent['position']), parent['parentId']
        return lookup

    @staticmethod
    def _relative_position(position, parent_id, lookup, item_id):
        origin = canvas_origin(parent_id, lookup, item_id=item_id)
        return Point(x=position.x - origin.x, y=position.y - origin.y).model_dump()

    @classmethod
    def require_editable_owner(cls, data, object_id):
        for item in data['canvasItems']:
            binding = item['binding']
            ref = binding.get('objectRef') or binding.get('draftSpec')
            attached = any(str(editor['id']) == str(object_id) for editor in item.get('editors', []))
            if (ref and str(ref.get('id')) == str(object_id)) or attached:
                cls._editable(data, item['id'])

    def _validate_timeline(self, document, snapshot, *, staged=frozenset(), retained=frozenset(), retained_font_texts=None):
        from ..timeline.creation_timeline import validate_timeline_resources
        validate_timeline_resources(
            document.data, snapshot, self.assets,
            staged=staged, retained=retained, retained_font_texts=retained_font_texts,
        )

    def publish_render(self, data, payload, *, staged=frozenset()):
        from ..timeline.creation_timeline import timeline_source_refs
        from opendirector.domain.creation.editors import timeline_duration
        item = self._editable(data, payload.itemId)
        workshop = item['kind'] == 'character_workshop'
        if workshop:
            from ..character_workshop import download_timeline_id, export_position
            matches = download_timeline_id(UUID(item['binding']['objectRef']['id'])) == payload.editorId
        else:
            matches = item['kind'] == 'timeline' and item['binding']['objectRef']['id'] == str(payload.editorId)
        if not matches:
            raise ContractError('reference_invalid', '合成来源不是当前时间线。', payload.itemId)
        snapshot = ProjectSnapshot.model_validate(data)
        doc = next((d for d in snapshot.editorDocuments if d.id == payload.editorId), None)
        if doc is None or doc.kind != 'timeline':
            raise ContractError('reference_invalid', '合成来源不是当前时间线。', payload.itemId)
        self._validate_timeline(doc, snapshot, staged=staged)
        output = self.assets._reference(snapshot, payload.asset)
        if output.kind != 'video' or output.provenance.source != 'upload' or any(r.assetId == output.id for r in asset_references(snapshot)):
            raise ContractError('role_restricted', '合成输出必须是尚未发布的视频素材。', output.id)
        if output.id not in staged and any(r.assetId == output.id for record in self.projects.history(snapshot.project.id) for r in asset_references(record.snapshot)):
            raise ContractError('role_restricted', '合成输出已有历史用途，不能改写来源。', output.id)
        duration = timeline_duration(doc.data)
        meta = output.metadata
        if (meta.width, meta.height) != (doc.data.width, doc.data.height) or meta.durationSeconds is None or abs(meta.durationSeconds - duration) > max(.15, 2 / doc.data.fps):
            raise ContractError('invalid_input', '合成视频的实际尺寸或时长与时间线不一致。', output.id)
        sources = timeline_source_refs(doc.data)
        for ref in sources:
            resolved = self.assets._reference(snapshot, ref)
            if resolved.id not in staged:
                self._available(resolved)
        if output.id not in staged:
            self.assets.require_managed_output(snapshot, output)
        asset = self._get(data, 'asset', output.id)
        existing = next((i for i in snapshot.canvasItems if i.id == payload.outputId), None)
        if existing is not None:
            if payload.expectedOutputRevision is None:
                raise ContractError('revision_conflict', '输出节点已存在，请提供其当前版本。', payload.outputId)
            target = self._editable(data, payload.outputId)
            previous = current_asset(snapshot, existing)
            if (existing.kind != 'video' or existing.binding.role != 'material' or previous is None
                    or previous.provenance.source != 'rendered' or previous.provenance.editorDocumentId != doc.id
                    or previous.provenance.sourceItemId not in {None, payload.itemId}):
                raise ContractError('role_restricted', '输出节点不属于当前时间线。', payload.outputId)
            target['binding'] = dict(role='material', objectRef=payload.asset.model_dump(mode='json'))
        else:
            result = VideoCanvasItem(id=payload.outputId, projectId=snapshot.project.id, kind='video', title=payload.title,
                position=payload.position, binding=dict(role='material', objectRef=payload.asset))
            node = result.model_dump(mode='json')
            if workshop:
                owner = next(i for i in snapshot.canvasItems if i.id == payload.itemId)
                node['parentId'] = item.get('parentId')
                node['position'] = export_position(snapshot, owner, result.width, result.height, owner.position.y)
            data['canvasItems'].append(node)
        asset['provenance'] = dict(source='rendered', sourceItemId=str(payload.itemId),
                                  editorDocumentId=str(doc.id), editorRevision=doc.revision,
                                  sources=[ref.model_dump(mode='json') for ref in sources])

    def _write_reference(self, data, kind, reference) -> str | None:
        ref = reference.model_dump(mode='json')
        source_key = reference_source_key(ref)
        connected = [r for r in data['references'] if r['active'] and r['targetSpecId'] == ref['targetSpecId']
                     and reference_source_key(r) == source_key]
        changed_source = False
        if str(ref['projectId']) != str(data['project']['id']):
            raise ContractError('invalid_input', '参考不属于当前工程。')
        spec = self._get(data, 'generation_spec', reference.targetSpecId)
        for item in data['canvasItems']:
            binding_ref = item['binding'].get('objectRef') or item['binding'].get('draftSpec')
            if binding_ref and binding_ref.get('id') == spec['id']:
                self._editable(data, item['id'])
        if kind == 'reference.add':
            if not reference.active:
                raise ContractError('invalid_input', '新增参考必须为有效关系。', reference.id)
            if connected:
                return None
            if any(r['id'] == ref['id'] for r in data['references']):
                raise ContractError('invalid_input', '参考标识已使用。', reference.id)
            spec['purpose'] = 'generation'
            for item in data['canvasItems']:
                if (item['binding'].get('draftSpec') or {}).get('id') == spec['id']:
                    item['binding'] = {'role': 'generation', 'objectRef': {'objectType': 'generation_spec', 'id': spec['id']}}
            data['references'].append(ref)
        else:
            old = self._get(data, 'reference', reference.id)
            changed_source = reference_source_key(old) != source_key
            if kind == 'reference.restore':
                if old['revision'] != ref['revision']:
                    raise ContractError('revision_conflict', '参考已发生变化，请重新读取后恢复。', reference.id)
                if old['active'] or not ref['active']:
                    raise ContractError('invalid_input', '仅能恢复已移除的参考关系。', reference.id)
                if old['targetSpecId'] != ref['targetSpecId'] or changed_source:
                    raise ContractError('invalid_input', '恢复参考不能改变原有来源和目标。', reference.id)
            elif old['active'] != ref['active']:
                raise ContractError('role_restricted', '参考的移除与恢复需使用对应生命周期命令。', reference.id)
            if old['targetSpecId'] != ref['targetSpecId']:
                raise ContractError('invalid_input', '不能转移参考的目标配置。', reference.id)
            if any(other['id'] != old['id'] for other in connected):
                raise ContractError('reference_invalid', '该参考来源已连接到目标配置。', reference.id)
            old.clear()
            old.update(ref)
        if reference.binding == 'follow_current':
            if kind in {'reference.add', 'reference.restore'} or changed_source:
                self._editable(data, reference.source.id)
            else:
                self._get(data, 'canvas_item', reference.source.id)
        return spec['kind']

    def _validate_reference_source(self, snapshot, reference, target_kind):
        source_item = None
        if reference.binding == 'follow_current':
            source_item = next(item for item in snapshot.canvasItems if item.id == reference.source.id)
            allowed = downstream_kinds(snapshot, source_item)
        else:
            allowed = DOWNSTREAM.get(reference.source.kind, set())
        if target_kind not in allowed:
            raise ContractError('reference_invalid', '该节点类型不能作为目标节点的参考。', reference.id)
        if source_item is not None and source_item.binding.role == 'generation' and current_asset(snapshot, source_item) is None:
            return
        for value in resolve_reference(snapshot, reference):
            self._available(next(asset for asset in snapshot.assets if asset.id == value.asset.assetId))

    def _mutate(self, data, kind, payload):
        value = payload.model_dump(mode='json', exclude_unset=True)
        if kind in {'editor.create', 'editor.save'} and payload.document.kind == 'timeline':
            snapshot = ProjectSnapshot.model_validate(data)
            retained = frozenset()
            retained_font_texts = None
            if kind == 'editor.save':
                previous = next(
                    (doc for doc in snapshot.editorDocuments if doc.id == payload.document.id and doc.kind == 'timeline'),
                    None,
                )
                if previous is not None:
                    from ..timeline.creation_timeline import timeline_source_refs
                    retained = frozenset(timeline_source_refs(previous.data))
                    retained_font_texts = {}
                    for overlay in previous.data.overlays:
                        retained_font_texts.setdefault(overlay.fontId, []).append(overlay.text)
            self._validate_timeline(
                payload.document, snapshot,
                retained=retained, retained_font_texts=retained_font_texts,
            )
        if kind == 'canvas.publishMedia':
            from .creation_media_publication import publish_media
            publish_media(self, data, payload)
        elif kind == 'timeline.create':
            if any(item['id'] == str(payload.itemId) for item in data['canvasItems']):
                raise ContractError('invalid_input', '对象标识已存在。', payload.itemId)
            self._mutate(data, 'editor.create', EditorWrite(document=payload.document))
            item = TimelineCanvasItem(id=payload.itemId, projectId=payload.document.projectId,
                kind='timeline', title=payload.title, position=payload.position,
                binding=dict(role='editor', objectRef=dict(id=payload.document.id, kind='timeline')))
            self._mutate(data, 'canvas.show', CanvasShow(item=item))
        elif kind == 'timeline.publishRender':
            self.publish_render(data, payload)
        elif kind == 'group.configureAssembly':
            group = self._editable(data, payload.groupId)
            if group['kind'] != 'group':
                raise ContractError('role_restricted', '仅分组可以配置成片组装。', payload.groupId)
            if payload.assembly is None:
                group.pop('assembly', None)
            else:
                group['assembly'] = value['assembly']
        elif kind == 'canvas.createGeneration':
            self._mutate(data, 'generationSpec.create', SpecWrite(spec=payload.spec))
            self._mutate(data, 'canvas.show', CanvasShow(item=payload.item, positionSpace=payload.positionSpace))
            added_references = []
            for reference in payload.ordered_references():
                if self._write_reference(data, 'reference.add', reference) is not None:
                    added_references.append(reference)
            if added_references:
                snapshot = ProjectSnapshot.model_validate(data)
                for reference in added_references:
                    self._validate_reference_source(snapshot, reference, payload.spec.kind)
        elif kind in {'generationSpec.create', 'editor.create'}:
            key, collection = ('spec', 'generationSpecs') if kind.startswith('generation') else ('document', 'editorDocuments')
            obj = getattr(payload, key).model_dump(mode='json')
            if str(obj['projectId']) != str(data['project']['id']):
                raise ContractError('invalid_input', '对象不属于当前工程。')
            if any(str(o['id']) == str(obj['id']) for o in data[collection]):
                raise ContractError('invalid_input', '对象标识已存在。', UUID(obj['id']))
            if key == 'spec' and obj['currentResultId'] is not None:
                raise ContractError('invalid_input', '新配置不能指定生成结果。')
            data[collection].append(obj)
        elif kind in {'generationSpec.update', 'editor.save'}:
            key, object_type = ('spec', 'generation_spec') if kind.startswith('generation') else ('document', 'editor_document')
            obj = getattr(payload, key).model_dump(mode='json')
            old = self._get(data, object_type, obj['id'])
            immutable = ('kind', 'purpose', 'currentResultId') if key == 'spec' else ('kind',)
            if any(obj[field] != old[field] for field in (*immutable, 'projectId')):
                raise ContractError('role_restricted', '配置编辑不能修改对象角色或结果选择。', UUID(obj['id']))
            self.require_editable_owner(data, obj['id'])
            old.update(obj)
        elif kind in {'canvas.layoutRuns', 'canvas.layoutPipelines'}:
            pass  # The commit arranges the authoritative canvas after validating edits.
        elif kind == 'canvas.show':
            obj = payload.item.model_dump(mode='json')
            if obj.get('autoLayout') in {'run', 'pipeline'} and obj['parentId'] is not None:
                raise ContractError('canvas_run_layout_group', '自动排列只适用于顶层分组。', payload.item.id)
            if str(obj['projectId']) != str(data['project']['id']):
                raise ContractError('invalid_input', '节点不属于当前工程。')
            old = next((o for o in data['canvasItems'] if o['id'] == obj['id']), None)
            if obj['parentId'] is not None:
                if old is None and payload.positionSpace is None:
                    raise ContractError('canvas_position_space_required',
                        '新建分组子节点时，请显式指定 positionSpace 为 canvas 或 parent。', payload.item.id)
                if payload.positionSpace == 'canvas':
                    if old is None:
                        self._editable(data, obj['parentId'])
                    lookup = self._placement_lookup({item['id']: item for item in data['canvasItems']})
                    obj['position'] = self._relative_position(payload.item.position, obj['parentId'], lookup, obj['id'])
            if old:
                # Restoring an existing identity cannot replace its binding or
                # overwrite newer presentation data supplied by another client.
                if {**old, 'visible': True} != {**obj, 'visible': True}:
                    raise ContractError('revision_conflict', '请读取原节点后恢复显示。', payload.item.id)
                old['visible'] = True
                parent_id = old['parentId']
                seen = {old['id']}
                while parent_id:
                    if parent_id in seen:
                        raise ContractError('invalid_input', '分组层级存在循环。', payload.item.id)
                    seen.add(parent_id)
                    parent = self._get(data, 'canvas_item', parent_id)
                    parent['visible'] = True
                    parent_id = parent['parentId']
            else:
                if obj['binding']['role'] == 'material':
                    asset = self._get(data, 'asset', obj['binding']['objectRef']['assetId'])
                    if not ({'width', 'height'} & payload.item.model_fields_set):
                        metadata = asset.get('metadata') or {}
                        obj['width'], obj['height'] = media_card_size(obj['kind'], metadata.get('width'),
                            metadata.get('height'), obj['width'], obj['height'])
                    if 'title' not in payload.item.model_fields_set:
                        obj['title'] = asset['name'][:255]
                obj['visible'] = True
                data['canvasItems'].append(obj)
        elif kind == 'canvas.move':
            items = {item['id']: item for item in data['canvasItems']}
            lookup = self._placement_lookup(items, {str(move.itemId): move for move in payload.items})
            for move in payload.items:
                item = self._editable(data, move.itemId)
                item['position'] = (
                    self._relative_position(move.position, item['parentId'], lookup, item['id'])
                    if move.positionSpace == 'canvas' else move.position.model_dump()
                )
        elif kind == 'canvas.update':
            item = self._editable(data, payload.itemId, unlocking=value.get('locked') is False)
            value.pop('positionSpace', None)
            value.pop('preserveCanvasPosition', None)
            target_parent = value.get('parentId', item['parentId'])
            explicit_placement = payload.position is not None or payload.preserveCanvasPosition
            if explicit_placement and target_parent is not None and target_parent != item['parentId']:
                self._editable(data, target_parent)
            if payload.preserveCanvasPosition or payload.positionSpace == 'canvas':
                lookup = self._placement_lookup({entry['id']: entry for entry in data['canvasItems']})
                position = payload.position
                if payload.preserveCanvasPosition:
                    origin = canvas_origin(item['parentId'], lookup, item_id=item['id'])
                    position = Point(x=item['position']['x'] + origin.x, y=item['position']['y'] + origin.y)
                value['position'] = self._relative_position(position, target_parent, lookup, item['id'])
            elif payload.position is not None:
                value['position'] = payload.position.model_dump()
            layout = value.pop('autoLayout', None)
            if layout is not None and item['kind'] != 'group':
                raise ContractError('canvas_run_layout_group', '自动排列只适用于顶层分组。', payload.itemId)
            if layout in {'run', 'pipeline'}:
                item['autoLayout'] = layout
            elif layout == 'free':
                item.pop('autoLayout', None)
            item.update({key: val for key, val in value.items() if key != 'itemId' and (val is not None or key == 'parentId')})
            if item.get('autoLayout') in {'run', 'pipeline'} and item['parentId'] is not None:
                raise ContractError('canvas_run_layout_group', '自动排列只适用于顶层分组。', payload.itemId)
            if item.get('color') == '':
                item.pop('color')
        elif kind == 'canvas.hide':
            self._editable(data, payload.itemId)['visible'] = False
        elif kind == 'canvas.materialize':
            item = self._editable(data, payload.itemId)
            binding = item['binding']
            if item['kind'] == 'text' and binding['role'] == 'generation' and payload.discardGenerationDraft:
                binding['materialOverride'] = payload.asset.model_dump(mode='json')
                return
            if binding['role'] not in {'empty', 'material'} or item['kind'] != payload.asset.kind:
                raise ContractError('role_restricted', '该节点不能替换为素材。', payload.itemId)
            draft = binding.get('draftSpec')
            if draft:
                spec = self._get(data, 'generation_spec', draft['id'])
                if (spec['prompt'] or spec['modelConfigId'] or spec['promptContent']) and not payload.discardGenerationDraft:
                    raise ContractError('revision_conflict', '替换已有生成草稿需要明确确认。', payload.itemId)
            item['binding'] = {'role': 'material', 'objectRef': payload.asset.model_dump(mode='json')}
            asset = next((entry for entry in data['assets'] if entry['id'] == str(payload.asset.assetId)), None)
            if asset:
                metadata = asset.get('metadata') or {}
                item['width'], item['height'] = media_card_size(item['kind'], metadata.get('width'), metadata.get('height'), item['width'], item['height'])
            if item['kind'] == 'image':
                item['editors'] = [ref for ref in item.get('editors', []) if ref['kind'] not in {'layers', 'image_crop'}]
        elif kind == 'canvas.configure':
            item = self._editable(data, payload.itemId)
            spec = self._get(data, 'generation_spec', payload.specId)
            binding = item['binding']
            if item['kind'] != spec['kind'] or item['kind'] not in {'text', 'image', 'video', 'audio'}:
                raise ContractError('role_restricted', '生成配置类型不匹配。', payload.itemId)
            if binding['role'] == 'material' and not (item['kind'] == 'text' and payload.preserveMaterial):
                raise ContractError('role_restricted', '素材节点不能直接改为生成节点。', payload.itemId)
            if binding['role'] == 'generation' and binding['objectRef']['id'] != str(payload.specId):
                raise ContractError('role_restricted', '不能替换节点已有生成配置。', payload.itemId)
            if binding['role'] == 'material':
                spec['purpose'] = 'generation'
                item['binding'] = {'role': 'generation', 'objectRef': {'objectType': 'generation_spec', 'id': spec['id']},
                    'materialOverride': binding['objectRef']}
            elif spec['purpose'] == 'generation':
                item['binding'] = {'role': 'generation', 'objectRef': {'objectType': 'generation_spec', 'id': spec['id']}}
            else:
                item['binding'] = {'role': 'empty', 'draftSpec': {'objectType': 'generation_spec', 'id': spec['id']}}
        elif kind == 'canvas.attachEditor':
            item = self._editable(data, payload.itemId)
            doc = self._get(data, 'editor_document', payload.editorId)
            if 'editors' not in item:
                raise ContractError('role_restricted', '仅媒体节点可附加媒体编辑器。', payload.itemId)
            if not any(ref['id'] == doc['id'] for ref in item['editors']):
                if any(ref['kind'] == doc['kind'] for ref in item['editors']):
                    raise ContractError('role_restricted', '节点已有同类型编辑文档，请更新或先解除关联。', payload.itemId)
                item['editors'].append({'objectType': 'editor_document', 'id': doc['id'], 'kind': doc['kind']})
        elif kind == 'canvas.detachEditor':
            item = self._editable(data, payload.itemId)
            self._get(data, 'editor_document', payload.editorId)
            if 'editors' not in item:
                raise ContractError('role_restricted', '仅媒体节点可解除附属编辑器。', payload.itemId)
            item['editors'] = [ref for ref in item['editors'] if ref['id'] != str(payload.editorId)]
        elif kind in {'reference.add', 'reference.update', 'reference.restore'}:
            target_kind = self._write_reference(data, kind, payload.reference)
            if target_kind is not None:
                self._validate_reference_source(ProjectSnapshot.model_validate(data), payload.reference, target_kind)
        elif kind == 'reference.remove':
            ref = self._get(data, 'reference', payload.referenceId)
            spec = self._get(data, 'generation_spec', ref['targetSpecId'])
            for item in data['canvasItems']:
                owner = item['binding'].get('objectRef') or item['binding'].get('draftSpec')
                if owner and owner.get('id') == spec['id']:
                    self._editable(data, item['id'])
            if spec['promptContent'] is not None:
                spec['promptContent'] = [part for part in spec['promptContent'] if part.get('referenceId') != ref['id']]
            ref['active'] = False
        elif kind == 'generationSpec.setPrompt':
            spec = self._get(data, 'generation_spec', payload.specId)
            for item in data['canvasItems']:
                owner = item['binding'].get('objectRef') or item['binding'].get('draftSpec')
                if owner and owner.get('id') == spec['id']:
                    self._editable(data, item['id'])
            spec.update(prompt=payload.prompt, promptContent=[part.model_dump(mode='json') for part in payload.promptContent] if payload.promptContent is not None else None)
        elif kind in {'result.select', 'result.reject'}:
            spec = self._get(data, 'generation_spec', payload.specId)
            result = self._get(data, 'result', payload.resultId)
            if result['specId'] != spec['id']:
                raise ContractError('invalid_input', '结果不属于该生成配置。', payload.resultId)
            if result.get('role', 'primary') != 'primary':
                code = 'result_not_adoptable' if kind == 'result.select' else 'result_not_rejectable'
                message = ('附加产物（音轨、字幕）不能替代主结果采用。' if kind == 'result.select'
                           else '附加产物（音轨、字幕）不能单独否决。')
                raise ContractError(code, message, payload.resultId)
            if kind == 'result.select':
                for item in data['canvasItems']:
                    if item['binding'].get('objectRef', {}).get('id') == spec['id']:
                        self._editable(data, item['id'])
                stream, _ = self.assets.open_media(data['project']['id'], result['asset']['assetId'])
                stream.close()
                spec['currentResultId'] = result['id']
                self._unbind_generation_items(data, spec['id'])
                if payload.reason is not None:
                    result['feedback'] = ResultFeedback(decision='adopted', reason=payload.reason).model_dump(mode='json')
            else:
                if spec['currentResultId'] == result['id']:
                    for item in data['canvasItems']:
                        if item['binding'].get('objectRef', {}).get('id') == spec['id']:
                            self._editable(data, item['id'])
                    spec['currentResultId'] = None
                    self._unbind_generation_items(data, spec['id'])
                result['feedback'] = ResultFeedback(decision='rejected', reason=payload.reason).model_dump(mode='json')
        else:
            raise ContractError('capability_unsupported', '未实现该业务命令。')

    @staticmethod
    def _unbind_generation_items(data, spec_id):
        for item in data['canvasItems']:
            if item['binding'].get('objectRef', {}).get('id') == spec_id and item['binding']['role'] == 'generation':
                item['binding']['materialOverride'] = None
                item['editors'] = [ref for ref in item.get('editors', []) if ref['kind'] not in {'layers', 'image_crop'}]

    def item_status(self, project_id: UUID, item_id: UUID) -> dict:
        return self._item_view(self.projects.snapshot(project_id), item_id)

    def _item_view(self, snapshot, item_id: UUID) -> dict:
        snapshot = live_snapshot(self.projects, snapshot)
        item = next((item for item in snapshot.canvasItems if item.id == item_id), None)
        if item is None:
            raise ProjectError('画布组件不在当前工程中。', 404)
        spec_id = (item.binding.objectRef.id if item.binding.role == 'generation' else
            item.binding.draftSpec.id if item.binding.role == 'empty' and item.binding.draftSpec else None)
        spec = next((spec for spec in snapshot.generationSpecs if spec.id == spec_id), None)
        related = [job for job in reversed(snapshot.jobs) if job.originItemId == item.id or
            spec_id is not None and job.inputSnapshot.spec.id == spec_id]
        active = [job for job in related if job.status in {'queued', 'running'}]
        jobs = active[:50] if active else related[:1]
        asset = current_asset(snapshot, item)
        reference_sources = CanvasReferenceSources(
            followCurrent=FollowingReferenceSource(source=FollowingSource(id=item.id)),
            pinned=PinnedReferenceSource(source=asset_ref(asset), sourceVersion=CanvasItemVersion(
                objectType='canvas_item', id=item.id, revision=item.revision))) if asset else None
        return {'referenceSources': reference_sources.model_dump(mode='json') if reference_sources else None, 'item': item.model_dump(mode='json'),
            'generationSpec': {'id': str(spec.id), 'revision': spec.revision,
                'modelConfigId': str(spec.modelConfigId) if spec.modelConfigId else None,
                'currentResultId': str(spec.currentResultId) if spec.currentResultId else None} if spec else None,
            'status': jobs[0].status if jobs else 'idle',
            'jobs': [job.model_dump(mode='json', include={'id', 'revision', 'status', 'phase',
                'errorDetails', 'technicalCheck', 'cancelRequested', 'adopted', 'asset'}) for job in jobs],
            'asset': asset.model_dump(mode='json') if asset else None}

    TERMINAL_JOB_STATES = frozenset({'succeeded', 'failed', 'cancelled', 'interrupted'})

    def job_states(self, project_id: UUID, object_ids: tuple[UUID, ...] = ()) -> dict:
        """Read the requested jobs and their deliveries from one snapshot; unfinished jobs when none are named."""
        return self._job_views(self.projects.snapshot(project_id), object_ids)

    def _job_views(self, snapshot, object_ids: tuple[UUID, ...] = ()) -> dict:
        snapshot = live_snapshot(self.projects, snapshot)
        jobs = {job.id: job for job in snapshot.jobs}
        if object_ids:
            missing = [str(identity) for identity in object_ids if identity not in jobs]
            if missing:
                raise ContractError('missing_object', '未找到该对象或历史版本。', missing[0])
            selected = [jobs[identity] for identity in object_ids]
        else:
            selected = [job for job in snapshot.jobs if job.status not in self.TERMINAL_JOB_STATES]
        results_by_asset = {}
        extras_by_job = {}
        for result in snapshot.results:
            results_by_asset.setdefault(result.asset.assetId, []).append(result)
            if result.role != 'primary':
                extras_by_job.setdefault(result.jobId, []).append(result)
        adopted_results = {spec.currentResultId for spec in snapshot.generationSpecs if spec.currentResultId}
        views = []
        for job in selected:
            view = job.model_dump(mode='json', include={'id', 'revision', 'status', 'phase', 'asset',
                'errorDetails', 'recovery', 'resumeAllowed', 'cancelRequested', 'adopted', 'originItemId',
                'externalTaskId', 'createdAt'})
            if job.status == 'succeeded' and job.asset:
                results = results_by_asset.get(job.asset.assetId, ())
                specs = {result.specId for result in results if result.id in adopted_results}
                items = [item for item in snapshot.canvasItems if
                    (item.binding.role == 'generation' and item.binding.objectRef.id in specs
                     and not item.binding.materialOverride) or
                    (item.binding.role == 'material' and item.binding.objectRef.assetId == job.asset.assetId)]
                view['delivery'] = {'registered': True, 'asset': view['asset'],
                    'artifacts': [{'id': str(result.id), 'role': result.role, 'variant': result.variant,
                        'track': result.track, 'asset': result.asset.model_dump(mode='json')}
                        for result in extras_by_job.get(job.id, ())],
                    'adopted': any(result.id in adopted_results for result in results),
                    'canvasItems': [item.model_dump(mode='json', include={'id', 'revision', 'visible',
                        'position', 'width', 'height'}) for item in items], 'guidance': DELIVERY_GUIDANCE}
            views.append(view)
        return {'jobs': views, 'terminal': all(job.status in self.TERMINAL_JOB_STATES for job in selected)}

    def unfinished_jobs(self, project_id: UUID) -> tuple[UUID, ...]:
        """The wait group a caller means by "everything that is still running now".

        A wait is one interaction, so this is read once at its start. Re-reading
        it on every poll would drop each job the moment it settles, and the
        caller would never learn which of them failed.
        """
        return tuple(job.id for job in self.projects.snapshot(project_id).jobs
                     if job.status not in self.TERMINAL_JOB_STATES)

    def _refresh(self, project_id: UUID, head, view, build):
        """One project read per poll tick; copy and rebuild only after a commit.

        Every job, result and canvas change is a commit with a new head, and the
        views read nothing but the snapshot, so an unchanged head leaves the
        previous view current. The head and snapshot come from the same record,
        so a commit landing between them cannot be missed.
        """
        head, snapshot = self.projects.snapshot_if_changed(project_id, head)
        return head, view if snapshot is None else build(snapshot)

    async def wait_jobs(self, project_id: UUID, object_ids: tuple[UUID, ...] = (), wait_seconds: float = 0,
                        until: str = 'all') -> dict:
        """Answer for a whole set of jobs, copying the snapshot only when the project changed."""
        group = object_ids or await asyncio.to_thread(self.unfinished_jobs, project_id)
        deadline = asyncio.get_running_loop().time() + wait_seconds
        head, state = None, None
        while True:
            head, state = await asyncio.to_thread(self._refresh, project_id, head, state,
                                                  lambda snapshot: self._job_views(snapshot, group))
            jobs = state['jobs']
            settled = state['terminal'] or (bool(jobs) and until == 'any' and any(
                job['status'] in self.TERMINAL_JOB_STATES for job in jobs))
            remaining = deadline - asyncio.get_running_loop().time()
            if settled or remaining <= 0:
                return state
            await asyncio.sleep(min(0.5, remaining))

    async def wait_item_status(self, project_id: UUID, item_id: UUID, wait_seconds: float = 0) -> dict:
        def build(snapshot):
            return self._item_view(snapshot, item_id)
        head, current = await asyncio.to_thread(self._refresh, project_id, None, None, build)
        deadline = asyncio.get_running_loop().time() + wait_seconds
        while current['status'] in {'queued', 'running'}:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            await asyncio.sleep(min(0.5, remaining))
            head, updated = await asyncio.to_thread(self._refresh, project_id, head, current, build)
            if updated != current:
                return updated
        return current

    def _asset_checker(self, snapshot):
        """One verified snapshot and one file check per asset in this query.

        Failures are cached too; the next query retries files that were restored.
        A projection shares one checker across reference edges and capabilities.
        """
        availability = {}
        read = None

        def check_asset(asset):
            nonlocal read
            if asset.id not in availability:
                try:
                    if read is None:
                        read = self.assets.snapshot_availability(snapshot, reference=True)
                    availability[asset.id] = read(asset)
                except (ContractError, ProjectError, OSError) as error:
                    availability[asset.id] = error
            value = availability[asset.id]
            if isinstance(value, Exception):
                raise value
            return value

        return check_asset

    def text_contents(self, snapshot, *, resolved_path=None):
        """Text shown by canvas items, read with the snapshot that opens the canvas.

        An unreadable body is left out so only that item reports it.
        """
        contents = {}
        read = None
        for item in snapshot.canvasItems:
            asset = current_asset(snapshot, item)
            if asset is None or asset.kind != 'text' or str(asset.id) in contents:
                continue
            try:
                if read is None:
                    read = self.assets.snapshot_media_reader(snapshot, resolved_path=resolved_path)
                stream, _ = read(asset.id)
                with stream:
                    contents[str(asset.id)] = stream.read().decode('utf-8-sig', 'replace')
            except (ContractError, ProjectError, OSError):
                continue
        return contents

    def reference_edges(self, project_id, snapshot=None, check_asset=None):
        """Authoritative canvas reference states for one snapshot.

        The canvas renders connection evidence from these states, so the open
        path may compute them without also resolving per-node capabilities and
        models. `projection()` passes its shared asset checker so both passes
        still check each asset file only once.
        """
        if snapshot is None:
            snapshot = self.projects.snapshot(project_id)
        if check_asset is None:
            check_asset = self._asset_checker(snapshot)

        edges = []
        for reference in snapshot.references:
            if not reference.active:
                continue
            spec = next(s for s in snapshot.generationSpecs if s.id == reference.targetSpecId)
            state = reference_evidence(snapshot, spec, reference)
            try:
                for value in resolve_reference(snapshot, reference):
                    check_asset(next(asset for asset in snapshot.assets if asset.id == value.asset.assetId))
            except (ContractError, ProjectError, OSError):
                state = 'unavailable'
            edges.append(dict(referenceId=reference.id, sourceItemId=reference.source.id if reference.binding == 'follow_current' else reference.sourceVersion.id if reference.sourceVersion else None,
                targetSpecId=spec.id, state=state))
        return edges

    @staticmethod
    def _harness_environment(configs, runtime, *, model_id=None):
        try:
            selection = {'model_id': model_id} if model_id and model_id != 'default' else {}
            return gateway().harness_generation_environment(configs, runtime, **selection)
        except ProjectError:
            return {}

    def model_catalog(self, availability, active_harness, *, harness_model=None):
        configs = gateway().models(self.projects.local.repository)
        models = availability.catalog() if availability is not None else configs.list()
        if active_harness and configs.harness_sources(runtime=active_harness):
            environment = self._harness_environment(configs, active_harness, model_id=harness_model)
            models.extend(configs.harness_sources(runtime=active_harness, environment=environment))
        return models

    def models_for_assignment(self, command, preferred_image_model, availability, active_harness, *, harness_model=None):
        operations = command.payload.operations if command.type == 'creation.batch' else (command,)
        assignments = [
            operation for operation in operations
            if isinstance(operation.payload, (CanvasCreateGeneration, SpecWrite))
            and operation.payload.spec.modelConfigId
            and (str(operation.payload.spec.modelConfigId) in HARNESS_CONFIG_KINDS
                 or (operation.payload.spec.kind == 'image' and preferred_image_model in HARNESS_CONFIG_KINDS))
        ]
        if not assignments:
            return None
        if all(operation.type == 'generationSpec.update' for operation in assignments):
            snapshot = self.projects.snapshot(command.projectId)
            configured = {spec.id for spec in snapshot.generationSpecs if spec.modelConfigId}
            if all(operation.payload.spec.id in configured for operation in assignments):
                return None
        models = self.model_catalog(availability, active_harness, harness_model=harness_model)
        return {model['id']: model['kind'] for model in models}

    def projection(self, project_id, snapshot=None, *, active_harness=None, harness_model=None):
        from opendirector.application.creation.creation_generation import CreationGeneration

        snapshot = self.projects.snapshot(project_id) if snapshot is None else snapshot
        snapshot = live_snapshot(self.projects, snapshot)
        check_asset = self._asset_checker(snapshot)
        visible = visible_item_ids(snapshot)
        edges = self.reference_edges(project_id, snapshot, check_asset)
        capabilities = {}
        models = gateway().models(self.projects.local.repository)
        public_models = {}

        read_environment = cache(partial(self._harness_environment, models, model_id=harness_model))
        presentation = snapshot.model_dump(mode='json')
        for item in snapshot.canvasItems:
            spec, model, references, available = None, None, (), False
            owner = item.binding.objectRef if item.binding.role == 'generation' else item.binding.draftSpec if item.binding.role == 'empty' else None
            if owner:
                spec = next(s for s in snapshot.generationSpecs if s.id == owner.id)
                try:
                    key = (str(spec.modelConfigId), spec.kind)
                    if key not in public_models:
                        config = models.resolve(str(spec.modelConfigId), 'agent' if spec.kind == 'text' else spec.kind,
                                                active_harness=active_harness)
                        if active_harness is not None:
                            config = CreationGeneration.with_harness_inputs(config, read_environment)
                        public_models[key] = ModelConfigPublic.from_service(config, input_rules(config))
                    model = public_models[key]
                    spec, references = current_generation_inputs(snapshot, spec, model.inputRules, visible)
                    for reference in references:
                        if reference.transmission != 'context_only':
                            check_asset(next(asset for asset in snapshot.assets if asset.id == reference.asset.assetId))
                except (ContractError, ProjectError, OSError, ValueError):
                    model = None
            asset = current_asset(snapshot, item)
            if asset:
                try:
                    check_asset(asset)
                    available = True
                except (ProjectError, ContractError, OSError):
                    pass
            effective = item
            try:
                self._editable(presentation, item.id)
            except ContractError:
                effective = item.model_copy(update={'locked': True})
            value = node_capabilities(effective, spec=spec, model=model, references=references, assetAvailable=available)
            if item.kind == 'subject':
                doc = next(d for d in snapshot.editorDocuments if d.id == item.binding.objectRef.id)
                if doc.data.main:
                    try:
                        check_asset(next(asset for asset in snapshot.assets if asset.id == doc.data.main.assetId))
                        value = value.model_copy(update={'canUseAsReference': not effective.locked})
                    except (ProjectError, ContractError, OSError):
                        pass
            capabilities[str(item.id)] = value
        return dict(snapshot=snapshot, visibleItemIds=[i.id for i in snapshot.canvasItems if i.id in visible],
                    hiddenItemIds=[i.id for i in snapshot.canvasItems if i.id not in visible], edges=edges, capabilities=capabilities)

    def project_view(self, snapshot: ProjectSnapshot, *, view: str = 'full', item_ids: tuple[UUID, ...] = (), model_entries=None):
        snapshot = live_snapshot(self.projects, snapshot)
        if view == 'full' and not item_ids:
            return snapshot
        items_by_id = {item.id: item for item in snapshot.canvasItems}
        for requested in item_ids:
            if requested not in items_by_id:
                raise ContractError('missing_object', '业务对象不存在。', requested)
        selected_items = [items_by_id[requested] for requested in item_ids] if item_ids else list(snapshot.canvasItems)
        selected_item_ids = {item.id for item in selected_items}
        specs_by_id = {spec.id: spec for spec in snapshot.generationSpecs}
        docs_by_id = {doc.id: doc for doc in snapshot.editorDocuments}

        spec_ids = set()
        doc_ids = set()
        for item in selected_items:
            if item.binding.role == 'generation':
                spec_ids.add(item.binding.objectRef.id)
            elif item.binding.role == 'empty' and item.binding.draftSpec:
                spec_ids.add(item.binding.draftSpec.id)
            elif item.binding.role == 'editor':
                doc_ids.add(item.binding.objectRef.id)
            for editor_ref in getattr(item, 'editors', ()):
                doc_ids.add(editor_ref.id)
        if not item_ids:
            spec_ids = set(specs_by_id)
            doc_ids = set(docs_by_id)

        selected_specs = [spec for spec in snapshot.generationSpecs if spec.id in spec_ids]
        selected_refs = [ref for ref in snapshot.references if ref.active and ref.targetSpecId in spec_ids]
        for ref in selected_refs:
            if ref.binding == 'follow_current' and ref.source.id in items_by_id:
                source_item = items_by_id[ref.source.id]
                if source_item.kind == 'subject':
                    doc_ids.add(source_item.binding.objectRef.id)
        selected_docs = [doc for doc in snapshot.editorDocuments if doc.id in doc_ids]
        selected_results = [result for result in snapshot.results if result.specId in spec_ids]
        selected_jobs = [job for job in snapshot.jobs if not item_ids or job.originItemId in selected_item_ids
                         or job.inputSnapshot.spec.id in spec_ids]

        if item_ids:
            linked_asset_ids = {ref.assetId for ref in asset_references(
                (selected_items, selected_specs, selected_refs, selected_docs, selected_results, selected_jobs))}
            for item in selected_items:
                current = current_asset(snapshot, item)
                if current is not None:
                    linked_asset_ids.add(current.id)
            for ref in selected_refs:
                if ref.binding == 'follow_current' and ref.source.id in items_by_id:
                    source_asset = current_asset(snapshot, items_by_id[ref.source.id])
                    if source_asset is not None:
                        linked_asset_ids.add(source_asset.id)
            selected_assets = [asset for asset in snapshot.assets if asset.id in linked_asset_ids]
        else:
            selected_assets = list(snapshot.assets)

        if view == 'full':
            return {
                'format': snapshot.format,
                'formatVersion': snapshot.formatVersion,
                'project': snapshot.project.model_dump(mode='json'),
                'scopedItemIds': [str(item_id) for item_id in item_ids],
                'assets': [asset.model_dump(mode='json') for asset in selected_assets],
                'generationSpecs': [spec.model_dump(mode='json') for spec in selected_specs],
                'references': [ref.model_dump(mode='json') for ref in selected_refs],
                'canvasItems': [item.model_dump(mode='json') for item in selected_items],
                'editorDocuments': [doc.model_dump(mode='json') for doc in selected_docs],
                'jobs': [job.model_dump(mode='json') for job in selected_jobs],
                'results': [result.model_dump(mode='json') for result in selected_results],
                'eventCursor': snapshot.eventCursor,
                'undoClearedThrough': snapshot.undoClearedThrough,
            }

        visible = visible_item_ids(snapshot)
        active_jobs = [job for job in selected_jobs if job.status in {'queued', 'running', 'interrupted'}]
        active_ref_counts: dict[UUID, int] = {}
        for ref in snapshot.references:
            if ref.active:
                active_ref_counts[ref.targetSpecId] = active_ref_counts.get(ref.targetSpecId, 0) + 1
        canvas_summary = []
        for item in selected_items:
            owner_spec_id = (item.binding.objectRef.id if item.binding.role == 'generation' else
                             item.binding.draftSpec.id if item.binding.role == 'empty' and item.binding.draftSpec else None)
            spec = specs_by_id.get(owner_spec_id) if owner_spec_id else None
            related_jobs = [job for job in reversed(snapshot.jobs) if job.originItemId == item.id
                            or (owner_spec_id is not None and job.inputSnapshot.spec.id == owner_spec_id)]
            running_job = next((job for job in related_jobs if job.status in {'queued', 'running'}), None)
            status_job = running_job or (related_jobs[0] if related_jobs else None)
            asset = current_asset(snapshot, item)
            canvas_summary.append({
                'id': str(item.id),
                'kind': item.kind,
                'title': item.title,
                'revision': item.revision,
                'visible': item.id in visible,
                'locked': item.locked,
                'parentId': str(item.parentId) if item.parentId else None,
                'position': item.position.model_dump(mode='json'),
                'width': item.width,
                'height': item.height,
                'bindingRole': item.binding.role,
                'specId': str(spec.id) if spec else None,
                'specRevision': spec.revision if spec else None,
                'modelConfigId': str(spec.modelConfigId) if spec and spec.modelConfigId else None,
                'currentResultId': str(spec.currentResultId) if spec and spec.currentResultId else None,
                'activeReferenceCount': active_ref_counts.get(spec.id, 0) if spec else 0,
                'promptPreview': (spec.prompt or '')[:120] if spec else None,
                'currentAssetId': str(asset.id) if asset else None,
                'editorId': str(item.binding.objectRef.id) if item.binding.role == 'editor' else None,
                'status': status_job.status if status_job else 'idle',
            })
        if model_entries is None:
            model_entries = gateway().models(self.projects.local.repository).list()
        result = {
            'view': 'summary',
            'project': snapshot.project.model_dump(mode='json'),
            'eventCursor': snapshot.eventCursor,
            'counts': {
                'canvasItems': len(snapshot.canvasItems),
                'visibleCanvasItems': len(visible),
                'generationSpecs': len(snapshot.generationSpecs),
                'activeReferences': sum(1 for ref in snapshot.references if ref.active),
                'assets': len(snapshot.assets),
                'editorDocuments': len(snapshot.editorDocuments),
                'jobs': len(snapshot.jobs),
                'activeJobs': sum(1 for job in snapshot.jobs if job.status in {'queued', 'running', 'interrupted'}),
                'results': len(snapshot.results),
            },
            'canvasItems': canvas_summary,
            'assets': [{
                'id': str(asset.id),
                'name': asset.name,
                'kind': asset.kind,
                'revision': asset.revision,
                'fingerprint': asset.fingerprint,
                'size': asset.metadata.size,
                'durationSeconds': asset.metadata.durationSeconds,
                'width': asset.metadata.width,
                'height': asset.metadata.height,
                'hasAudio': asset.metadata.hasAudio,
            } for asset in selected_assets],
            'editorDocuments': [{
                'id': str(doc.id),
                'kind': doc.kind,
                'revision': doc.revision,
            } for doc in selected_docs],
            'activeJobs': [{
                'id': str(job.id),
                'revision': job.revision,
                'status': job.status,
                'phase': job.phase,
                'specId': str(job.inputSnapshot.spec.id),
                'originItemId': str(job.originItemId) if job.originItemId else None,
            } for job in active_jobs],
            'models': [{
                'id': model['id'],
                'kind': model['kind'],
                'modelId': model['modelId'],
                'protocol': model.get('protocol'),
                'connectionType': model.get('connectionType'),
                'videoAdapter': model.get('videoAdapter'),
                **({'availabilityStatus': model['availability']['status']}
                   if isinstance(model.get('availability'), dict) else {}),
            } for model in model_entries],
        }
        if item_ids:
            result['scopedItemIds'] = [str(item_id) for item_id in item_ids]
        return result

    def generation_precheck(self, snapshot: ProjectSnapshot, spec_ids: tuple[UUID, ...], *,
                            generation=None, active_harness=None, harness_model=None) -> dict:
        if generation is None:
            from opendirector.application.creation.creation_generation import CreationGeneration
            generation = CreationGeneration(self.projects, gateway().models(self.projects.local.repository))
        return generation.precheck(snapshot, spec_ids, active_harness=active_harness, harness_model=harness_model)

    @staticmethod
    def result_feedback(snapshot, query):
        current = {spec.id: spec.currentResultId for spec in snapshot.generationSpecs}
        counts = {}
        rows = []
        for result in snapshot.results:
            if query.specId is not None and result.specId != query.specId:
                continue
            feedback = result.feedback
            adopted = current.get(result.specId) == result.id
            if feedback is None and not adopted:
                continue
            if adopted:
                decision = 'adopted'
                reason = feedback.reason if feedback is not None and feedback.decision == 'adopted' else None
            else:
                decision = feedback.decision
                reason = feedback.reason
            code = reason.code if reason is not None else None
            counts[(decision, code)] = counts.get((decision, code), 0) + 1
            rows.append(ResultFeedbackEntry(
                specId=result.specId, jobId=result.jobId, resultId=result.id, assetId=result.asset.assetId,
                role=result.role, decision=decision, reason=reason))
        ordered_counts = tuple(
            ResultFeedbackCount(decision=decision, reasonCode=code, count=count)
            for (decision, code), count in sorted(
                counts.items(), key=lambda item: (item[0][0], item[0][1] or '')))
        return ResultFeedbackResult(specId=query.specId, counts=ordered_counts, results=tuple(rows))

    async def query(self, query: Query, *, generation=None, availability=None, active_harness=None, harness_model=None) -> JsonValue:
        if query.type == 'canvas.status':
            return await self.wait_item_status(query.projectId, query.objectId, query.waitSeconds)
        if query.type == 'job.status':
            return await self.wait_jobs(query.projectId, query.objectIds, query.waitSeconds, query.until)
        if query.type == 'receipt.get':
            return to_jsonable_python(await asyncio.to_thread(self.projects.receipt, query.projectId, query.objectId))
        if query.type == 'asset.preview':
            target = self.projects.local.state_dir / 'previews' / str(query.projectId)
            return await asyncio.to_thread(CreationAssets(self.projects).preview, query.projectId, query.objectId, target)
        return to_jsonable_python(await asyncio.to_thread(
            self.query_snapshot, query, generation=generation, availability=availability,
            active_harness=active_harness, harness_model=harness_model,
        ))

    def query_snapshot(self, query, *, generation=None, availability=None, active_harness=None, harness_model=None):
        from opendirector.application.creation.creation_history import CreationHistory
        snapshot = self.projects.snapshot(query.projectId)
        history = CreationHistory(self.projects)
        if query.type == 'project.get':
            resolved_availability = availability or getattr(generation, 'availability', None)
            models = (self.model_catalog(resolved_availability, active_harness, harness_model=harness_model)
                      if query.view == 'summary' else None)
            return self.project_view(snapshot, view=query.view, item_ids=query.itemIds, model_entries=models)
        if query.type == 'generation.precheck':
            return self.generation_precheck(snapshot, query.specIds, generation=generation,
                                            active_harness=active_harness, harness_model=harness_model)
        if query.type == 'generationSpec.versions':
            return history.versions(query.projectId, query.objectId)
        if query.type == 'canvas.versions':
            return history.node_versions(query.projectId, query.objectId)
        if query.type == 'asset.search':
            return history.asset_list(query.projectId, text=query.text, offset=query.offset, limit=query.limit)
        if query.type == 'asset.usage':
            assets = [a for a in snapshot.assets if query.objectId is None or a.id == query.objectId]
            return [history.usage(snapshot, a.id) for a in assets[query.offset:query.offset+query.limit]]
        if query.type == 'result.feedback':
            return self.result_feedback(snapshot, query)
        def find(state):
            for (kind, object_id), value in object_index(state).items():
                if (object_id == query.objectId
                        and (query.type != 'job.get' or kind == 'job')
                        and (query.revision is None or value.revision == query.revision)):
                    return value
            return None

        found = find(snapshot)
        if found is not None:
            return found
        if query.revision is not None:
            for record in self.projects.records(query.projectId):
                found = find(record.snapshot)
                if found is not None:
                    return found.model_copy(deep=True)
        raise ContractError('missing_object', '未找到该对象或历史版本。', query.objectId)
