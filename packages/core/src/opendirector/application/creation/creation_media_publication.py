"""Atomic publication of browser-produced media with a fixed editing basis."""
from pathlib import Path
from uuid import UUID, uuid5

from filelock import FileLock, Timeout
from pydantic import TypeAdapter

from opendirector.domain.creation.contract_messages import contract_text
from opendirector.domain.creation.canvas import CanvasItem, canvas_origin
from opendirector.domain.creation.commands import CanvasPublishMedia, MediaPublicationOutput, parse_command
from opendirector.domain.creation.editors import MotionDocument
from opendirector.domain.creation.project import ProjectSnapshot, asset_references
from opendirector.domain.creation.validation import ContractError
from opendirector.domain.projects import ProjectError
from opendirector.ports.gateway import gateway
from .creation_canvas import CreationCanvas, current_asset, asset_ref


def media_edit_source(snapshot, owner, source):
    actual = current_asset(snapshot, owner)
    if actual is None or source != asset_ref(actual):
        raise ContractError('reference_invalid', '本地编辑的来源素材已变化。', owner.id)
    return actual


def publish_media(service, data, payload, *, staged=frozenset()):
    service._editable(data, payload.itemId)
    snapshot = ProjectSnapshot.model_validate(data)
    owner = next(i for i in snapshot.canvasItems if i.id == payload.itemId)
    doc = payload.document
    if doc.projectId != snapshot.project.id or doc.revision != 1 or any(d.id == doc.id for d in snapshot.editorDocuments):
        raise ContractError('invalid_input', '编辑执行快照必须使用新的工程内身份。', doc.id)
    if doc.inputConnections:
        raise ContractError('invalid_input', '编辑输出不能伪造装配关系。', doc.id)
    if doc.kind == 'director':
        if owner.kind != 'external' or owner.binding.role != 'editor' or owner.binding.objectRef.id != payload.sourceEditorId:
            raise ContractError('reference_invalid', '导演预演来源已变化。', owner.id)
        original = next(d for d in snapshot.editorDocuments if d.id == payload.sourceEditorId)
        if original.kind != 'director' or original.data != doc.data or payload.source is not None:
            raise ContractError('revision_conflict', '预演输出与已确认的舞台版本不一致。', owner.id)
        allowed, sources = {'video'}, []
    elif doc.kind == 'motion':
        if owner.kind != 'motion' or owner.binding.role != 'editor' or owner.binding.objectRef.id != payload.sourceEditorId:
            raise ContractError('reference_invalid', '动效来源已变化。', owner.id)
        original = next(d for d in snapshot.editorDocuments if d.id == payload.sourceEditorId)
        if original.kind != 'motion' or original.data != doc.data or payload.source is not None:
            raise ContractError('revision_conflict', '动效输出与已保存的版本不一致。', owner.id)
        allowed, sources = {'video'}, [entry.asset for entry in doc.data.inputs]
    else:
        actual = media_edit_source(snapshot, owner, payload.source)
        if doc.data.sourceItems != (owner.id,) or doc.data.sources != (payload.source,):
            raise ContractError('reference_invalid', '本地编辑的来源素材已变化。', owner.id)
        if payload.sourceEditorId is not None:
            raise ContractError('invalid_input', '媒体编辑须使用本次固定的素材输入。', owner.id)
        tool = doc.data.tool
        # Local operations preserve source type, except explicit frame/audio extraction.
        if tool == 'video-frame-capture':
            expected, allowed = 'video', {'image'}
        elif tool == 'extract-audio':
            expected, allowed = 'video', {'audio'}
            if not actual.metadata.hasAudio:
                raise ContractError('invalid_input', '来源视频没有可提取的音轨。', actual.id)
        elif tool in {'video-depth-capture', 'video-extend', 'video-partial-reshoot', 'video-trim', 'video-crop', 'video-edit', 'video-upscale', 'video-frame-interpolation', 'video-subtitle-erasure', 'video-matting', 'video-translation', 'video-mask-composite', 'video-structure-reference', 'video-blockout'}:
            expected, allowed = 'video', {'video'}
        elif tool in {'audio-trim', 'audio-separation'}:
            expected, allowed = ('video' if tool == 'audio-separation' and actual.kind == 'video' else 'audio'), {'audio'}
        else:
            expected, allowed = 'image', {'image', 'video'} if tool == 'dynamic-poster' else {'image'}
        if actual.kind != expected:
            raise ContractError('invalid_input', '编辑操作与来源媒体类型不匹配。', actual.id)
        sources = list(asset_references(doc))
    used = set()
    if any(output.asset.assetId not in staged for output in payload.outputs):
        used.update(r.assetId for r in asset_references(snapshot))
        used.update(r.assetId for record in service.projects.records(snapshot.project.id) for r in asset_references(record.snapshot))
    for ref in sources:
        service._available(service.assets._reference(snapshot, ref))
    for output in payload.outputs:
        asset = service.assets._reference(snapshot, output.asset)
        if asset.kind not in allowed or asset.provenance.source != 'upload' or asset.id in used:
            raise ContractError('role_restricted', '输出必须是尚未发布且类型匹配的真实素材。', asset.id)
        if asset.id not in staged:
            service.assets.require_managed_output(snapshot, asset)
        if doc.kind == 'director' and (asset.metadata.durationSeconds is None or abs(asset.metadata.durationSeconds - doc.data.duration) > .15):
            raise ContractError('invalid_input', '预演视频实际时长与执行快照不一致。', asset.id)
        if doc.kind == 'motion' and (asset.metadata.durationSeconds is None or abs(asset.metadata.durationSeconds - doc.data.duration) > max(.25, 2 / doc.data.fps)):
            raise ContractError('invalid_input', '动效视频实际时长与执行快照不一致。', asset.id)
        if any(i['id'] == str(output.itemId) for i in data['canvasItems']):
            raise ContractError('invalid_input', '输出节点身份已存在。', output.itemId)
        record = service._get(data, 'asset', asset.id)
        record['provenance'] = dict(source='rendered' if doc.kind in {'director', 'motion'} else 'edited', sourceItemId=str(owner.id),
            editorDocumentId=str(doc.id), editorRevision=1, sources=[r.model_dump(mode='json') for r in dict((r.assetId, r) for r in sources).values()])
        result = TypeAdapter(CanvasItem).validate_python(dict(id=output.itemId, projectId=snapshot.project.id, kind=asset.kind,
            title=output.title, position=output.position, width=output.width, height=output.height, binding=dict(role='material', objectRef=output.asset)))
        data['canvasItems'].append(result.model_dump(mode='json'))
    # The frozen document belongs to this execution, never to the next draft.
    data['editorDocuments'].append(doc.model_dump(mode='json'))


def motion_output_dimensions(width: int, height: int) -> tuple[float, float]:
    w, h = max(1, int(width)), max(1, int(height))
    if w >= h:
        return 352.0, round(max(120.0, min(640.0, 352.0 * h / w)), 2)
    return round(max(120.0, min(640.0, 352.0 * w / h)), 2), 352.0


def resolve_motion_publication_target(snapshot: ProjectSnapshot, item_id: UUID, editor_id: UUID | None = None):
    owner = next((item for item in snapshot.canvasItems if item.id == item_id), None)
    if owner is None:
        raise ProjectError('未找到来源动效节点。', 404, code='missing_object')
    if owner.kind != 'motion' or owner.binding.role != 'editor':
        raise ProjectError('动效来源已变化。', 409, code='reference_invalid')
    bound_editor_id = owner.binding.objectRef.id
    if editor_id is not None and bound_editor_id != editor_id:
        raise ProjectError('动效来源已变化。', 409, code='reference_invalid')
    original = next((doc for doc in snapshot.editorDocuments if doc.id == bound_editor_id and doc.kind == 'motion'), None)
    if original is None:
        raise ProjectError('未找到对应的动效编辑文档。', 404, code='missing_object')
    return owner, original


def replay_motion_publication(
    projects,
    project_id: UUID,
    *,
    command_id: UUID,
    item_id: UUID,
    editor_id: UUID | None = None,
    title: str | None = None,
):
    record = next((entry for entry in projects.records(project_id) if entry.command.commandId == command_id), None)
    if record is None:
        return None
    if record.command.type != 'canvas.publishMedia':
        raise ProjectError('该 commandId 已用于不同输入，请使用新的命令标识。', 409, code='command_conflict')
    payload = record.command.payload
    if (
        payload.itemId != item_id
        or payload.source is not None
        or payload.document.kind != 'motion'
        or (editor_id is not None and payload.sourceEditorId != editor_id)
    ):
        raise ProjectError('该 commandId 已用于不同输入，请使用新的命令标识。', 409, code='command_conflict')
    owner_in_snap = next((item for item in record.snapshot.canvasItems if item.id == item_id), None)
    base_title = ((owner_in_snap.title if owner_in_snap is not None else '') or 'Motion').strip() or 'Motion'
    expected_title = gateway().asset_name(title if title and title.strip() else f'{base_title}.mp4')
    if payload.outputs[0].title != expected_title:
        raise ProjectError('该 commandId 已用于不同输入，请使用新的命令标识。', 409, code='command_conflict')
    meta = {
        'sourceItemId': str(payload.itemId),
        'sourceEditorId': str(payload.sourceEditorId),
        'executionDocumentId': str(payload.document.id),
        'width': int(payload.document.data.width),
        'height': int(payload.document.data.height),
        'fps': int(payload.document.data.fps),
        'duration': float(payload.document.data.duration),
    }
    if record.receipt.status == 'applied':
        meta['outputItemId'] = str(payload.outputs[0].itemId)
        meta['assetId'] = str(payload.outputs[0].asset.assetId)
    return record.receipt.model_copy(deep=True), meta


def prepare_motion_publication(
    projects,
    project_id: UUID,
    *,
    command_id: UUID,
    item_id: UUID,
    editor_id: UUID | None = None,
    title: str | None = None,
    session: str | None = None,
    source: str = 'ui',
):
    replayed = replay_motion_publication(
        projects,
        project_id,
        command_id=command_id,
        item_id=item_id,
        editor_id=editor_id,
        title=title,
    )
    if replayed is not None:
        return True, replayed
    if source in {'ui', 'agent'}:
        projects.verify_session(project_id, session)
    snapshot = projects.snapshot(project_id)
    owner, original = resolve_motion_publication_target(snapshot, item_id, editor_id)
    try:
        CreationCanvas(projects)._editable(snapshot.model_dump(mode='json'), owner.id)
    except ContractError as error:
        raise ProjectError(error.issue.message, 422, code=error.issue.code) from error
    if original.data.web is None or not str(original.data.web.html or '').strip():
        raise ProjectError('动效编辑文档尚未包含可渲染的 Web 画面内容。', 422, code='invalid_input')
    return False, (owner, original)


def publish_rendered_motion_mp4(
    projects,
    project_id: UUID,
    *,
    item_id: UUID,
    editor_id: UUID | None = None,
    mp4_path: Path,
    expected_editor_revision: int | None = None,
    command_id: UUID,
    title: str | None = None,
    session: str | None = None,
    source: str = 'ui',
):
    def current_target(snapshot):
        owner, original = resolve_motion_publication_target(snapshot, item_id, editor_id)
        if expected_editor_revision is not None and original.revision != expected_editor_revision:
            raise ProjectError(contract_text('revision_conflict', current=original.revision,
                                             expected=expected_editor_revision), 409, code='revision_conflict')
        return owner, original

    lock = gateway().child(projects.state_dir, f'motion-publish-{project_id}-{command_id}.lock')
    try:
        with FileLock(lock, timeout=0):
            replayed = replay_motion_publication(
                projects,
                project_id,
                command_id=command_id,
                item_id=item_id,
                editor_id=editor_id,
                title=title,
            )
            if replayed is not None:
                return replayed
            if source in {'ui', 'agent'}:
                projects.verify_session(project_id, session)
            snapshot = projects.snapshot(project_id)
            owner, original = current_target(snapshot)
            canvas = CreationCanvas(projects)
            base_title = (owner.title or 'Motion').strip() or 'Motion'
            resolved_title = gateway().asset_name(title if title and title.strip() else f'{base_title}.mp4')
            handle = uuid5(command_id, 'motion-upload')
            import_command_id = uuid5(command_id, 'motion-import')
            asset_id = gateway().upload_asset_id(project_id, handle)
            registered_asset = next((a for a in snapshot.assets if a.id == asset_id), None)
            if registered_asset is not None:
                if (
                    gateway().file_identity(mp4_path) != (registered_asset.fingerprint, registered_asset.metadata.size)
                    or registered_asset.name != resolved_title
                ):
                    raise ProjectError('该 commandId 已用于不同输入，请使用新的命令标识。', 409, code='command_conflict')
            else:
                canvas.assets.stage_output(project_id, handle, resolved_title, mp4_path, expected_kind='video')
                import_cmd = parse_command(
                    {
                        'commandId': import_command_id,
                        'projectId': project_id,
                        'type': 'asset.import',
                        'payload': {
                            'uploadHandle': handle,
                            'name': resolved_title,
                            'expectedKind': 'video',
                        },
                    }
                )
                import_receipt = canvas.assets.register(
                    import_cmd,
                    session=session,
                    source=source,
                    trusted_upload=True,
                )
                if import_receipt.status != 'applied':
                    projects.discard_uncommitted_files(project_id, ())
                    return import_receipt, {
                        'sourceItemId': str(owner.id),
                        'sourceEditorId': str(original.id),
                        'executionDocumentId': str(uuid5(command_id, 'motion-editor')),
                        'width': int(original.data.width),
                        'height': int(original.data.height),
                        'fps': int(original.data.fps),
                        'duration': float(original.data.duration),
                    }
                snapshot = projects.snapshot(project_id)
                owner, original = current_target(snapshot)
                registered_asset = next(a for a in snapshot.assets if a.id == asset_id)
            exec_doc = MotionDocument(
                id=uuid5(command_id, 'motion-editor'),
                projectId=project_id,
                revision=1,
                inputConnections=(),
                kind='motion',
                data=original.data,
            )
            output_item_id = uuid5(command_id, 'motion-output')
            out_w, out_h = motion_output_dimensions(original.data.width, original.data.height)
            snap_data = snapshot.model_dump(mode='json')
            lookup = canvas._placement_lookup({entry['id']: entry for entry in snap_data['canvasItems']})
            origin = canvas_origin(
                str(owner.parentId) if owner.parentId is not None else None,
                lookup,
                item_id=str(owner.id),
            )
            publication = CanvasPublishMedia(
                itemId=owner.id,
                source=None,
                sourceEditorId=original.id,
                document=exec_doc,
                outputs=(
                    MediaPublicationOutput(
                        itemId=output_item_id,
                        asset=asset_ref(registered_asset),
                        title=resolved_title,
                        position={'x': origin.x + owner.position.x + owner.width + 100.0, 'y': origin.y + owner.position.y},
                        width=out_w,
                        height=out_h,
                    ),
                ),
            )
            command = parse_command(
                {
                    'commandId': command_id,
                    'projectId': project_id,
                    'type': 'canvas.publishMedia',
                    'expectedVersions': [
                        {'objectType': 'canvas_item', 'id': owner.id, 'revision': owner.revision},
                        {'objectType': 'editor_document', 'id': original.id, 'revision': original.revision},
                        {'objectType': 'asset', 'id': registered_asset.id, 'revision': registered_asset.revision},
                    ],
                    'payload': publication.model_dump(mode='json'),
                }
            )
            receipt = projects.execute(command, session=session, source=source)
            meta = {
                'sourceItemId': str(owner.id),
                'sourceEditorId': str(original.id),
                'executionDocumentId': str(exec_doc.id),
                'width': int(original.data.width),
                'height': int(original.data.height),
                'fps': int(original.data.fps),
                'duration': float(original.data.duration),
            }
            if receipt.status == 'applied':
                meta['outputItemId'] = str(output_item_id)
                meta['assetId'] = str(asset_id)
            return receipt, meta
    except Timeout as error:
        raise ProjectError('此动效发布正在进行，请等待结果。', 409, code='storage_busy') from error
