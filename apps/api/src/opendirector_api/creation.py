"""Authoritative project endpoints for the canvas creation workflow."""
from typing import Annotated, Literal
from uuid import UUID
from pathlib import Path
from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import asyncio
import threading
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
import json
import re
from urllib.parse import quote, unquote

from anyio import CancelScope
from fastapi import APIRouter, Header, Query, Request
from pydantic import BaseModel, Field
from fastapi.responses import FileResponse, Response, StreamingResponse
from filelock import Timeout
from starlette.background import BackgroundTask, BackgroundTasks
from starlette.concurrency import run_in_threadpool

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.creation.creation_canvas import CreationCanvas
from opendirector.application.creation.creation_history import CreationHistory
from opendirector.application.timeline.creation_timeline_packages import CreationTimelinePackages
from opendirector.application.media_tools.creation_video_compatibility import CreationVideoCompatibility, VideoConversionTask
from opendirector.domain.creation.timeline_packages import TimelinePackageImportRequest, TimelinePackageImportReceipt
from opendirector.domain.creation.assets import ASSET_REVISION_HEADER, Asset, UploadInfo
from opendirector.domain.creation.character_workshop import WorkshopRequest
from opendirector.domain.creation.base import MediaKind
from opendirector.domain.creation.commands import Command, CommandReceipt, Query as CreationQuery
from opendirector.domain.creation.project import ProjectSnapshot, ViewState
from opendirector.domain.projects import ProjectError
from opendirector.application.prompt_optimization import PromptOptimizationInput
from opendirector.domain.timeline_errors import timeline_error, timeline_error_message
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.ports.execution import live_snapshot
from opendirector.media.fonts import MAX_FONT_BYTES, inspect_font
from opendirector.media.system_fonts import list_local_system_fonts
from opendirector_api.event_hub import ProjectEventHub, _UNSET, probe_db_data_version, probe_manifest_stat
from opendirector_api.models import AssetSource, HarnessRuntime, Session, UrlSource
from opendirector_api.localization import localized_receipt

from opendirector_api.localization import localized_error_for_language, localized_pipeline_issue


CanvasHarness = Annotated[HarnessRuntime | Literal['default'] | None, Header(alias='X-OpenDirector-Harness')]
CommandHarness = Annotated[HarnessRuntime | Literal['default', 'pending'], Header(alias='X-OpenDirector-Harness')]
CanvasHarnessModel = Annotated[str | None, Header(alias='X-OpenDirector-Harness-Model', max_length=200)]


class FontCoverageResponse(BaseModel):
    fingerprint: str = Field(pattern=r'^sha256:[0-9a-f]{64}$')
    # One bit per Unicode scalar position: fixed 139,264 bytes / 185,688 base64 chars.
    coverage: str = Field(min_length=185688, max_length=185688)


def preview_font_coverage(value: bytes) -> FontCoverageResponse:
    inspection = inspect_font(BytesIO(value))
    mask = bytearray(0x110000 // 8)
    for code in inspection.characters:
        mask[code >> 3] |= 1 << (code & 7)
    return FontCoverageResponse(fingerprint='sha256:' + sha256(value).hexdigest(),
                                coverage=b64encode(mask).decode('ascii'))


class TemporaryPackageResponse(FileResponse):
    """Package lifetime ends on completion, disconnect, or cancelled response."""
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            Path(self.path).unlink(missing_ok=True)


async def preview_until_disconnect(request: Request, operation):
    async def disconnected():
        # FastAPI has consumed the body. Read ASGI events directly so this
        # also works through BaseHTTPMiddleware's receive stream.
        while (await request.receive())['type'] != 'http.disconnect':
            pass

    work = asyncio.create_task(operation)
    disconnect = asyncio.create_task(disconnected())
    try:
        done, _ = await asyncio.wait((work, disconnect), return_when=asyncio.FIRST_COMPLETED)
        return await work if work in done else Response(status_code=499)
    finally:
        for task in (work, disconnect):
            if not task.done():
                task.cancel()
        await asyncio.gather(work, disconnect, return_exceptions=True)


def creation_routes(projects: CreationProjects, generation=None, prompt_optimization=None,
                    event_hub: ProjectEventHub | None = None, workshop=None, linked_imports=None):
    router = APIRouter(prefix='/api/creation', tags=['Unified creation projects'])
    hub = event_hub or ProjectEventHub()
    reference_checks = asyncio.Semaphore(2)
    assets = CreationAssets(projects)
    canvas = CreationCanvas(projects)
    history = CreationHistory(projects, assets=assets)
    timeline_packages = CreationTimelinePackages(projects)
    video_compat = CreationVideoCompatibility(projects)

    def localized_video_task(request: Request, task: VideoConversionTask) -> VideoConversionTask:
        if not task.error:
            return task
        return task.model_copy(update={
            'error': localized_error_for_language(
                request.headers.get('accept-language'),
                chinese=task.error,
                status=422,
                code=task.errorCode,
            ),
        })

    @router.get('/fonts/local')
    def local_system_fonts(response: Response):
        response.headers['Cache-Control'] = 'private, max-age=300'
        return {'fonts': list(list_local_system_fonts())}

    @router.post('/fonts/inspect', response_model=FontCoverageResponse)
    async def inspect_preview_font(request: Request, response: Response,
                                   content_length: int | None = Header(default=None, ge=0)):
        # Read-only byte inspection also works for unregistered local drafts.
        # No filesystem paths, project changes, text, or session acquisition.
        if content_length is not None and content_length > MAX_FONT_BYTES:
            raise timeline_error('timeline_font_too_large', 413)
        value = bytearray()
        async for chunk in request.stream():
            if len(value) + len(chunk) > MAX_FONT_BYTES:
                raise timeline_error('timeline_font_too_large', 413)
            value.extend(chunk)
        response.headers['Cache-Control'] = 'no-store'
        return await run_in_threadpool(preview_font_coverage, bytes(value))

    if prompt_optimization is not None:
        @router.post('/projects/{project_id}/items/{item_id}/optimize-prompt')
        async def optimize_prompt(project_id: UUID, item_id: UUID, value: PromptOptimizationInput, request: Request):
            return await preview_until_disconnect(request, prompt_optimization.rewrite(
                project_id, item_id, value.prompt, value.inlineReferences,
                value.preferredModelId, value.assistantModel))

    @router.get('/workshops/activity')
    async def workshop_activity():
        return {'active': bool(workshop and workshop.has_active_work())}

    @router.get('/projects/{project_id}/workshops/{editor_id}')
    async def get_workshop(project_id: UUID, editor_id: UUID):
        def read():
            return Response(workshop.get(project_id, editor_id).model_dump_json(), media_type='application/json')
        return await run_in_threadpool(read)

    @router.get('/projects/{project_id}/workshops/{editor_id}/keyframe-reuse')
    def workshop_keyframe_reuse(project_id: UUID, editor_id: UUID, segment_id: list[UUID] = Query()):
        return workshop.keyframe_reuse_options(project_id, editor_id, set(segment_id))

    @router.get('/projects/{project_id}/workshops/{editor_id}/segments/{segment_id}/ark-reference')
    async def workshop_ark_reference(project_id: UUID, editor_id: UUID, segment_id: UUID):
        content = await run_in_threadpool(workshop.ark_source_clip, project_id, editor_id, segment_id)
        return Response(content, media_type='video/mp4', headers={
            'Content-Disposition': 'attachment; filename="seedance-reference.mp4"',
            'Cache-Control': 'no-store',
        })

    @router.post('/projects/{project_id}/workshops/{editor_id}')
    async def workshop_action(project_id: UUID, editor_id: UUID, value: WorkshopRequest, x_opendirector_session: UUID = Header()):
        try:
            return await workshop.action(project_id, editor_id, value.model_dump(mode='json', exclude_unset=True),
                                         str(x_opendirector_session) if x_opendirector_session else None,
                                         include_download=True)
        except (ValueError, KeyError, StopIteration, TypeError):
            raise ProjectError('工坊参数无效，请刷新后重试。', 422, code='invalid_input') from None

    @router.get('/projects')
    def list_projects(navigation: bool = False):
        return projects.list_projects(navigation=navigation)

    @router.post('/projects/cleanup')
    def cleanup_unreadable_projects():
        return projects.cleanup_unreadable()

    @router.get('/storage')
    def storage():
        # Deleting a project is only promised to be recoverable when the
        # platform actually recycles the directory.
        return {'projectDelete': projects.delete_mode}

    @router.get('/projects/{project_id}', response_model=ProjectSnapshot)
    def snapshot(project_id: UUID):
        return live_snapshot(projects, projects.snapshot(project_id))

    @router.post('/projects/{project_id}/open', response_model=ProjectSnapshot)
    def open_project(project_id: UUID, x_opendirector_session: UUID = Header(),
                     x_opendirector_persistent: bool = Header(default=False),
                     x_opendirector_client_partition: str = Header(default='', max_length=64),
                     x_opendirector_page: str = Header(default='', max_length=64),
                     x_opendirector_client_kind: Literal['browser', 'cli'] = Header(default='browser')):
        if x_opendirector_client_kind == 'cli':
            return projects.open(project_id, str(x_opendirector_session), kind='cli')
        if x_opendirector_client_partition:
            return projects.open(project_id, str(x_opendirector_session), persistent=x_opendirector_persistent,
                                 client_partition=x_opendirector_client_partition, page_id=x_opendirector_page)
        if x_opendirector_persistent:
            return projects.open(project_id, str(x_opendirector_session), persistent=True)
        return projects.open(project_id, str(x_opendirector_session))

    @router.post('/projects/{project_id}/open-canvas')
    async def open_project_canvas(project_id: UUID, x_opendirector_session: UUID = Header(),
                            x_opendirector_allow_preview: bool = Header(default=False),
                            x_opendirector_defer_reference_checks: bool = Header(default=False),
                            x_opendirector_defer_texts: bool = Header(default=False),
                            x_opendirector_view_client: UUID | None = Header(default=None),
                            x_opendirector_client_partition: str = Header(default='', max_length=64),
                            x_opendirector_page: str = Header(default='', max_length=64)):
        def open_canvas():
            session = str(x_opendirector_session)
            background = BackgroundTasks()
            editing = {}
            resolved: list[Path] = []
            if x_opendirector_allow_preview:
                snapshot, state = projects.open_canvas(
                    project_id, session, allow_preview=True, after_response=background.add_task,
                    on_resolved=resolved.append, copy_snapshot=False,
                    client_partition=x_opendirector_client_partition, page_id=x_opendirector_page)
                editing['editing'] = state
            else:
                snapshot = (
                    projects.open(project_id, session, client_partition=x_opendirector_client_partition, page_id=x_opendirector_page)
                    if x_opendirector_client_partition
                    else projects.open(project_id, session)
                )
            snapshot = live_snapshot(projects, snapshot)
            defer_checks = x_opendirector_defer_reference_checks and any(ref.active for ref in snapshot.references)
            edges = ([{'referenceId': ref.id, 'state': 'unknown'} for ref in snapshot.references if ref.active]
                     if defer_checks else canvas.reference_edges(project_id, snapshot))
            texts = {} if x_opendirector_defer_texts else canvas.text_contents(snapshot, resolved_path=resolved[0] if resolved else None)
            if x_opendirector_view_client is not None:
                view = projects.view(project_id, x_opendirector_view_client, missing_ok=True,
                                     resolved_path=resolved[0] if resolved else None)
                editing['view'] = view.model_dump(mode='json') if view is not None else None
            encoded = dict(
                snapshot=snapshot.model_dump(mode='json'),
                edges=jsonable_encoder(edges),
                referenceChecksDeferred=defer_checks,
                texts=texts,
                textsDeferred=x_opendirector_defer_texts,
                **editing,
            )
            return JSONResponse(encoded, background=background)
        return await run_in_threadpool(open_canvas)

    @router.get('/projects/{project_id}/canvas-texts')
    def canvas_texts(project_id: UUID, cursor: int = Query(ge=1)):
        snapshot, folder = projects.canvas_read_basis(project_id)
        return {'cursor': snapshot.eventCursor, 'texts': (
            canvas.text_contents(snapshot, resolved_path=folder)
            if snapshot.eventCursor == cursor else {})}

    @router.get('/projects/{project_id}/reference-evidence')
    async def reference_evidence(project_id: UUID, cursor: int = Query(ge=1)):
        def read():
            snapshot = projects.snapshot(project_id)
            return {'cursor': snapshot.eventCursor, 'edges': (
                canvas.reference_edges(project_id, snapshot) if cursor == snapshot.eventCursor else [])}

        async with reference_checks:
            return await run_in_threadpool(read)

    @router.get('/projects/{project_id}/edit-session')
    def edit_session(project_id: UUID, x_opendirector_session: UUID = Header()):
        return projects.editing_state(project_id, str(x_opendirector_session))

    @router.post('/projects/{project_id}/edit-session')
    def take_edit_ownership(project_id: UUID, x_opendirector_session: UUID = Header(),
                            x_opendirector_persistent: bool = Header(default=True),
                            x_opendirector_client_partition: str = Header(default='', max_length=64),
                            x_opendirector_page: str = Header(default='', max_length=64)):
        state = projects.take_edit_ownership(
            project_id, str(x_opendirector_session), persistent=x_opendirector_persistent,
            client_partition=x_opendirector_client_partition, page_id=x_opendirector_page,
        )
        hub.publish_edit_session(project_id)
        return state

    @router.put('/sessions/{session_id}')
    def heartbeat(session_id: UUID, value: Session):
        projects.heartbeat(str(session_id), value.projectId)
        return {'ok': True}

    @router.delete('/sessions/{session_id}')
    def release(session_id: UUID, x_opendirector_page: str = Header(default='', max_length=64)):
        project_id = projects.local.release(str(session_id), page_id=x_opendirector_page)
        if project_id:
            if linked_imports:
                linked_imports.release(str(session_id))
            hub.publish_edit_session(project_id)
        return {'ok': True}

    @router.post('/projects/{project_id}/jobs/{job_id}/confirm-finalization', response_model=CommandReceipt)
    async def confirm_finalization(project_id: UUID, job_id: UUID, value: Command, request: Request,
                                   x_opendirector_session: UUID = Header()):
        if value.projectId != project_id or value.type != 'generation.submit' or value.payload.confirmedUnknownJobId != job_id:
            raise ProjectError('确认的转正任务与请求不匹配。', 409, code='submission_unknown')
        if generation is None:
            raise ProjectError('任务服务不可用。', 503)
        receipt = await generation.execute(value, session=str(x_opendirector_session), consent_job_id=job_id)
        if receipt.status == 'accepted':
            hub.publish_commit(project_id)
        return localized_receipt(request, receipt)

    @router.post('/projects/{project_id}/commands', response_model=CommandReceipt)
    async def execute(project_id: UUID, value: Command, request: Request, x_opendirector_session: UUID | None = Header(default=None),
                      x_canvas_import: str | None = Header(default=None), active_harness: CommandHarness = 'default'):
        # Source is selected by the trusted entrypoint, never by a payload flag.
        if value.projectId != project_id:
            raise ProjectError('命令不属于当前工程。')
        session = str(x_opendirector_session) if x_opendirector_session else None
        if value.type == 'artifact.publish':
            raise ProjectError('产物发布需要服务端执行上下文，不能通过路径直接访问本机文件。', 403)
        if value.type == 'job.checkpoint':
            raise ProjectError('任务执行事实只能由后台写入。', 403)
        if x_canvas_import is not None and value.type != 'asset.import':
            raise ProjectError('归档来源只能随素材导入声明。', 400)
        imported_from = x_canvas_import if x_canvas_import in {'generated', 'edited'} else None
        if x_canvas_import is not None and imported_from is None:
            raise ProjectError('归档来源必须是 generated 或 edited。', 400)
        if value.type in {'generation.submit', 'job.cancel', 'job.recover',
                          'pipeline.start', 'pipeline.pause', 'pipeline.resume',
                          'pipeline.cancel', 'pipeline.retry', 'pipeline.adopt'}:
            if generation is None:
                raise ProjectError('任务服务不可用。', 503)
            receipt = await generation.execute(value, session=session, active_harness=active_harness)
        elif value.type in {'canvas.applyVersion', 'canvas.exportVersion'} and x_canvas_import is None:
            receipt = await run_in_threadpool(history.execute, value, session=session)
        else:
            receipt = await run_in_threadpool(projects.execute, value, session=session, imported_from=imported_from)
        if value.type == 'project.trash' and receipt.status != 'rejected':
            hub.publish_project_deleted(project_id)
        elif receipt.status in {'applied', 'accepted'}:
            hub.publish_commit(project_id)
        return localized_receipt(request, receipt)

    def package_display_receipt(request, result):
        if result.receipt is None:
            return result
        displayed = result.receipt.model_copy(update={'issues': tuple(issue.model_copy(update={
            'message': localized_error_for_language(request.headers.get('accept-language'), chinese=issue.message,
                status=409, code=issue.code),
        }) for issue in result.receipt.issues)})
        return result.model_copy(update={'receipt': displayed})

    @router.get('/projects/{project_id}/timelines/{editor_id}/package')
    def export_timeline_package(project_id: UUID, editor_id: UUID, revision: int = Query(ge=1)):
        path = timeline_packages.export(project_id, editor_id, revision)
        return TemporaryPackageResponse(path, media_type='application/zip', filename=f'{editor_id}.timeline.zip',
            headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    @router.post('/projects/{project_id}/timeline-package-imports', response_model=TimelinePackageImportReceipt)
    def import_timeline_package(project_id: UUID, value: TimelinePackageImportRequest,
                                request: Request, x_opendirector_session: UUID = Header()):
        return package_display_receipt(request, timeline_packages.import_package(project_id, value, session=str(x_opendirector_session)))

    @router.get('/projects/{project_id}/timeline-package-imports/{operation_id}', response_model=TimelinePackageImportReceipt)
    def timeline_package_receipt(project_id: UUID, operation_id: UUID, request: Request):
        return package_display_receipt(request, timeline_packages.receipt(project_id, operation_id))

    @router.get('/projects/{project_id}/canvas/{item_id}/status')
    async def item_status(project_id: UUID, item_id: UUID, wait_seconds: float = Query(default=0, ge=0, le=30)):
        return await canvas.wait_item_status(project_id, item_id, wait_seconds)

    @router.get('/projects/{project_id}/canvas')
    def projection(project_id: UUID, active_harness: CanvasHarness = None,
                   harness_model: CanvasHarnessModel = None):
        return canvas.projection(project_id, active_harness=active_harness, harness_model=harness_model)

    @router.post('/projects/{project_id}/queries')
    async def query(project_id: UUID, value: CreationQuery, request: Request, active_harness: CanvasHarness = 'default',
                    harness_model: CanvasHarnessModel = None):
        if value.projectId != project_id:
            raise ProjectError('查询不属于当前工程。')
        if value.type in {'pipeline.plan', 'pipeline.execution.get', 'pipeline.executions.list'}:
            executor = getattr(generation, 'pipelines', None)
            if executor is None:
                raise ProjectError('流水线执行服务不可用。', 503, code='pipeline_unavailable')
            if value.type == 'pipeline.plan':
                return await executor.plan(
                    project_id, value.scope, cache_policy=value.cachePolicy, force_from_item_id=value.forceFromItemId,
                    active_harness=active_harness, harness_model_id=harness_model,
                )
            listing = value.type == 'pipeline.executions.list'
            executions = (await executor.history(project_id, value.groupId) if listing
                          else [await executor.status(project_id, value.objectId)])
            language = request.headers.get('accept-language')
            for execution in executions:
                for entry in (execution, *execution['steps']):
                    entry['issue'] = localized_pipeline_issue(language, entry.get('issue'))
            return {'executions': executions} if listing else executions[0]
        result = await canvas.query(value, generation=generation, active_harness=active_harness, harness_model=harness_model)
        if value.type == 'receipt.get':
            return localized_receipt(request, CommandReceipt.model_validate(result))
        if value.type == 'asset.preview' and 'preview' in result:
            result['preview'].pop('path')
            result['preview']['url'] = f'/api/creation/projects/{project_id}/assets/{value.objectId}/preview'
        if value.type == 'generation.precheck' and isinstance(result, dict):
            language = request.headers.get('accept-language')
            for item in result.get('items', ()):
                for issue in item.get('issues', ()):
                    issue['message'] = localized_error_for_language(
                        language, chinese=issue['message'], status=422, code=issue['code'],
                    )
        return result

    @router.get('/projects/{project_id}/assets/{asset_id}/preview')
    async def asset_preview(project_id: UUID, asset_id: UUID):
        target = projects.local.state_dir / 'previews' / str(project_id)
        result = await run_in_threadpool(assets.preview, project_id, asset_id, target)
        if 'preview' not in result:
            return result
        return FileResponse(result['preview']['path'], media_type=result['preview']['mimeType'])

    @router.get('/projects/{project_id}/history')
    def operations(project_id: UUID):
        return history.operations(project_id)

    @router.get('/projects/{project_id}/reference-catalog')
    def reference_catalog(project_id: UUID, node_ids: list[UUID] | None = Query(default=None, alias='nodeId', max_length=64)):
        # nodeId limits the read to the media of the nodes being referenced.
        return history.reference_catalog(project_id, node_ids)

    @router.get('/projects/{project_id}/specs/{spec_id}/versions')
    def versions(project_id: UUID, spec_id: UUID):
        return history.versions(project_id, spec_id)

    @router.get('/projects/{project_id}/version-counts')
    def version_counts(project_id: UUID):
        return history.version_counts(project_id)

    @router.get('/projects/{project_id}/items/{item_id}/versions')
    def node_versions(project_id: UUID, item_id: UUID):
        return history.node_versions(project_id, item_id)

    @router.post('/projects/{project_id}/items/{item_id}/video-compatibility', response_model=VideoConversionTask)
    def start_video_compatibility(project_id: UUID, item_id: UUID, request: Request,
                                  x_opendirector_session: UUID = Header()):
        task = video_compat.start(project_id, item_id, session=str(x_opendirector_session), source='ui')
        return localized_video_task(request, task)

    @router.get('/projects/{project_id}/video-compatibility', response_model=list[VideoConversionTask])
    def list_video_compatibility(project_id: UUID, request: Request, item_id: UUID | None = Query(default=None)):
        return [localized_video_task(request, task) for task in video_compat.list(project_id, item_id=item_id)]

    @router.get('/projects/{project_id}/video-compatibility/{task_id}', response_model=VideoConversionTask)
    def video_compatibility_task(project_id: UUID, task_id: UUID, request: Request):
        return localized_video_task(request, video_compat.get(project_id, task_id))

    @router.get('/projects/{project_id}/asset-list')
    def asset_list(project_id: UUID, text: str = Query(default='', max_length=1000),
                   usage: str = Query(default='all', pattern='^(all|used|unused)$'),
                   visibility: str = Query(default='all', pattern='^(all|visible|hidden)$'),
                   category: str = Query(default='all', pattern='^(all|image|video|audio|text|subject|timeline)$'),
                   offset: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=200)):
        return history.asset_list(project_id, text=text, usage=usage, visibility=visibility, category=category, offset=offset, limit=limit)

    @router.post('/projects/{project_id}/asset-delete-preview')
    def asset_delete_preview(project_id: UUID, value: dict):
        try:
            return history.delete_preview(project_id, value['assetIds'], value.get('clearHistory', False))
        except (KeyError, ValueError, TypeError):
            raise ProjectError('删除选择无效。') from None

    @router.get('/projects/{project_id}/receipts/{command_id}', response_model=CommandReceipt)
    def receipt(project_id: UUID, command_id: UUID, request: Request):
        return localized_receipt(request, projects.receipt(project_id, command_id))

    @router.get('/projects/{project_id}/changes')
    def changes(project_id: UUID, after: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=200)):
        # Pull and streaming consumers share this persisted outbox cursor.
        return projects.changes(project_id, after=after, limit=limit)

    @router.get('/projects/{project_id}/subscribe')
    async def subscribe(
        project_id: UUID,
        request: Request,
        after: int = Query(default=0, ge=0),
        protocol: int = Query(default=1, ge=1, le=2),
        x_opendirector_page: str = Header(default='', max_length=64),
        x_opendirector_session: UUID | None = Header(default=None),
    ):
        def locate_manifest():
            directory_version = projects._directory_version()
            path, _ = projects._published_manifest(project_id)
            manifest = path / 'project.json'
            stamp = probe_manifest_stat(manifest)
            return manifest, stamp if directory_version == projects._directory_version() else None

        if protocol == 2:
            initial_manifest = await run_in_threadpool(locate_manifest)
        initial = await run_in_threadpool(projects.changes, project_id, after=after)
        if protocol == 1:
            async def events_v1():
                cursor, changes = after, initial
                while not await request.is_disconnected():
                    if changes is None:
                        try:
                            changes = await run_in_threadpool(projects.changes, project_id, after=cursor)
                        except Timeout:
                            await asyncio.sleep(1)
                            continue
                    if changes['events']:
                        for event in changes['events']:
                            yield json.dumps(event.model_dump(mode='json'), ensure_ascii=False) + '\n'
                            cursor = event.cursor
                    else:
                        yield '\n'
                        await asyncio.sleep(1)
                    changes = None
            return StreamingResponse(events_v1(), media_type='application/x-ndjson', headers={'Cache-Control': 'no-store'})

        session_str = str(x_opendirector_session) if x_opendirector_session else None
        pid_str = str(project_id)

        def frame(kind: str, data) -> str:
            return json.dumps({'type': kind, 'projectId': pid_str, 'data': data}, ensure_ascii=False) + '\n'

        async def events_v2():
            sub = hub.subscribe(project_id, session_id=session_str)
            conn_id = None
            try:
                if session_str is not None:
                    with CancelScope(shield=True):
                        conn_id = await run_in_threadpool(projects.local.attach_stream, session_str, project_id, x_opendirector_page)
                cursor = after
                manifest_path, last_stat = initial_manifest
                last_db_ver = probe_db_data_version(projects.local.database)
                edit_state = (
                    await run_in_threadpool(projects.editing_state, project_id, session_str)
                    if session_str is not None else None
                )
                yield frame('bootstrap', {
                    'eventCursor': initial['currentCursor'],
                    'editSession': edit_state,
                    'assistantRuns': hub.snapshot_assistant_runs(project_id),
                    'jobPhases': hub.snapshot_job_phases(project_id),
                    'jobActivity': hub.snapshot_job_activity(project_id),
                })
                for event in initial['events']:
                    yield frame('project_event', event.model_dump(mode='json'))
                    cursor = event.cursor
                last_edit_state = edit_state
                loop = asyncio.get_running_loop()
                probe_at = loop.time() + 2.5
                more = initial['hasMore']
                retry_commit = retry_edit = False
                while not await request.is_disconnected():
                    if not more:
                        try:
                            await asyncio.wait_for(sub.wake.wait(), timeout=max(0, probe_at - loop.time()))
                        except asyncio.TimeoutError:
                            pass
                    commit_dirty, edit_dirty, assistant_runs, job_phases, job_activity, deleted = hub.drain(sub)
                    if deleted:
                        yield frame('project_deleted', {})
                        return
                    relocate = False
                    if loop.time() >= probe_at:
                        probe_at = loop.time() + 2.5
                        stat = probe_manifest_stat(manifest_path)
                        db_ver = probe_db_data_version(projects.local.database)
                        relocate = stat is None or stat != last_stat
                        commit_dirty |= relocate or retry_commit
                        edit_dirty |= db_ver != last_db_ver or retry_edit
                        last_db_ver = db_ver
                    emitted = False
                    if commit_dirty or more:
                        more = False
                        try:
                            if relocate:
                                manifest_path, last_stat = await run_in_threadpool(locate_manifest)
                            changes = await run_in_threadpool(projects.changes, project_id, after=cursor)
                        except (ProjectError, Timeout) as error:
                            if isinstance(error, ProjectError) and error.status == 404:
                                yield frame('project_deleted', {})
                                return
                            retry_commit = True
                        else:
                            retry_commit = False
                            more = changes['hasMore']
                            for event in changes['events']:
                                yield frame('project_event', event.model_dump(mode='json'))
                                cursor = event.cursor
                                emitted = True
                    if edit_dirty and session_str is not None:
                        try:
                            next_edit = await run_in_threadpool(projects.editing_state, project_id, session_str)
                        except (ProjectError, Timeout):
                            retry_edit = True
                        else:
                            retry_edit = False
                            if next_edit != last_edit_state:
                                last_edit_state = next_edit
                                yield frame('edit_session', next_edit)
                                emitted = True
                    if assistant_runs is not _UNSET:
                        yield frame('assistant_runs', assistant_runs)
                        emitted = True
                    if job_phases:
                        for jid, phase in job_phases.items():
                            yield frame('job_phase', {'jobId': jid, 'phase': phase})
                        emitted = True
                    if job_activity:
                        for jid, activity in job_activity.items():
                            yield frame('job_activity', {'jobId': jid, 'activity': activity})
                        emitted = True
                    if not emitted:
                        yield '\n'
            finally:
                hub.unsubscribe(sub)
                if conn_id is not None:
                    with CancelScope(shield=True):
                        await run_in_threadpool(projects.local.detach_stream, conn_id)

        return StreamingResponse(events_v2(), media_type='application/x-ndjson', headers={'Cache-Control': 'no-store'})

    @router.get('/projects/{project_id}/views/{client_id}', response_model=ViewState)
    def read_view(project_id: UUID, client_id: UUID):
        view = projects.view(project_id, client_id, missing_ok=True)
        return Response(status_code=204) if view is None else view

    @router.put('/projects/{project_id}/views/{client_id}', response_model=ViewState)
    def save_view(project_id: UUID, client_id: UUID, value: ViewState, x_opendirector_session: UUID = Header()):
        return projects.view(project_id, client_id, value, session=str(x_opendirector_session))

    @router.put('/projects/{project_id}/uploads/{handle_id}', response_model=UploadInfo)
    async def upload(project_id: UUID, handle_id: UUID, request: Request,
                     x_opendirector_session: UUID = Header(), x_asset_name: str = Header(max_length=4096),
                     x_asset_kind: MediaKind | None = Header(default=None), x_chat_document: bool = Header(default=False)):
        writer = await run_in_threadpool(assets.uploads.begin, project_id, handle_id, str(x_opendirector_session),
                                        unquote(x_asset_name), expected_kind=x_asset_kind)
        try:
            async for chunk in request.stream():
                await run_in_threadpool(writer.write, chunk)
            return await run_in_threadpool(writer.finish, chat_document=x_chat_document)
        finally:
            # Also runs on ClientDisconnect and cancelled request bodies.
            writer.abort()

    @router.put('/projects/{project_id}/uploads/{handle_id}/copy', response_model=UploadInfo)
    def copy_upload(project_id: UUID, handle_id: UUID, source: AssetSource, x_opendirector_session: UUID = Header()):
        return assets.stage_copy(project_id, handle_id, str(x_opendirector_session), source.projectId, source.assetId,
                                 source.fingerprint)

    @router.put('/projects/{project_id}/uploads/{handle_id}/url', response_model=UploadInfo)
    async def url_upload(project_id: UUID, handle_id: UUID, source: UrlSource, request: Request,
                         x_opendirector_session: UUID = Header()):
        stop = threading.Event()
        try:
            return await preview_until_disconnect(request, run_in_threadpool(
                assets.stage_url, project_id, handle_id, str(x_opendirector_session), source.url, cancelled=stop.is_set))
        finally:
            stop.set()

    @router.get('/projects/{project_id}/uploads/{handle_id}', response_model=UploadInfo)
    def upload_info(project_id: UUID, handle_id: UUID, x_opendirector_session: UUID = Header()):
        return assets.uploads.info(project_id, handle_id, str(x_opendirector_session))

    @router.delete('/projects/{project_id}/uploads/{handle_id}', response_model=UploadInfo)
    def cancel_upload(project_id: UUID, handle_id: UUID, x_opendirector_session: UUID = Header()):
        return assets.uploads.cancel(project_id, handle_id, str(x_opendirector_session))

    @router.get('/projects/{project_id}/assets', response_model=list[Asset])
    def list_assets(project_id: UUID):
        return assets.list(project_id)

    @router.get('/projects/{project_id}/assets/{asset_id}', response_model=Asset)
    def describe_asset(project_id: UUID, asset_id: UUID):
        return assets.get(project_id, asset_id)

    @router.get('/projects/{project_id}/assets/{asset_id}/text')
    def read_asset_text(project_id: UUID, asset_id: UUID):
        return assets.read_text(project_id, asset_id)

    @router.get('/projects/{project_id}/assets/{asset_id}/thumbnail')
    def thumbnail(project_id: UUID, asset_id: UUID):
        return thumbnail_response(*assets.thumbnail(project_id, asset_id))

    @router.get('/projects/{project_id}/assets/{asset_id}/canvas-thumbnail')
    def canvas_thumbnail(project_id: UUID, asset_id: UUID):
        return thumbnail_response(*assets.canvas_thumbnail(project_id, asset_id))

    def thumbnail_response(value, asset):
        return Response(value, media_type='image/webp', headers={
            'Cache-Control': 'private, no-cache', 'ETag': '"thumbnail-' + asset.fingerprint + '"',
            'X-Content-Type-Options': 'nosniff'})

    @router.get('/projects/{project_id}/assets/{asset_id}/browser-image')
    def browser_image(project_id: UUID, asset_id: UUID,
                      if_none_match: str | None = Header(default=None, alias='If-None-Match')):
        match = re.fullmatch(r'"browser-image-v2-(sha256:[0-9a-f]{64})"', if_none_match or '')
        value, asset = assets.browser_image(project_id, asset_id, known_fingerprint=match[1] if match else None)
        return Response(value, status_code=304 if value is None else 200, media_type='image/png', headers={
            'Cache-Control': 'private, no-cache', 'ETag': '"browser-image-v2-' + asset.fingerprint + '"',
            'X-Content-Type-Options': 'nosniff'})

    @router.get('/projects/{project_id}/assets/{asset_id}/content')
    def content(project_id: UUID, asset_id: UUID, revision: int | None = Query(default=None, ge=1),
                range_header: str | None = Header(default=None, alias='Range'),
                if_none_match: str | None = Header(default=None, alias='If-None-Match'),
                retry_verification: bool = Query(default=False, alias='retryVerification')):
        stream, asset = assets.open_media(project_id, asset_id, revision=revision,
                                         purpose='retry' if retry_verification else 'display')
        etag = '"' + asset.fingerprint + '"'
        headers = {'Accept-Ranges': 'bytes', 'ETag': etag, 'Cache-Control': 'private, no-cache',
                   'X-Content-Type-Options': 'nosniff', ASSET_REVISION_HEADER: str(asset.revision),
                   'Content-Disposition': ('attachment' if asset.kind == 'file' else 'inline')
                       + "; filename*=utf-8''" + quote(asset.name, safe='')}
        if range_header is None and if_none_match == etag:
            stream.close()
            return Response(status_code=304, headers=headers)
        return media_response(stream, asset.metadata, headers, range_header, close=stream.close)

    return router


def media_response(stream, metadata, headers, range_header, *, close, check=None):
    """Stream a range-aware media response, allowing temporary previews to close mid-stream."""
    size = metadata.size
    start, end = 0, size - 1
    if range_header is not None:
        try:
            match = re.fullmatch(r'bytes=(\d*)-(\d*)', range_header) if len(range_header) <= 128 else None
            if match is None or not any(match.groups()) or not size:
                raise ValueError()
            first, last = match.groups()
            if first:
                start, end = int(first), min(int(last), size - 1) if last else size - 1
            else:
                suffix = int(last)
                if suffix <= 0:
                    raise ValueError()
                start = max(0, size - suffix)
            if start > end or start >= size:
                raise ValueError()
        except ValueError:
            close()
            return Response(status_code=416, headers={**headers, 'Content-Range': f'bytes */{size}'})
        headers['Content-Range'] = f'bytes {start}-{end}/{size}'
    if check is None:
        headers['Content-Length'] = str(end - start + 1)
    else:
        headers['X-OpenDirector-Preview-Length'] = str(end - start + 1)
    def read(amount):
        if check:
            check()
        chunk = stream.read(amount)
        if check:
            check()
        return chunk

    async def chunks():
        try:
            stream.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                data = await run_in_threadpool(read, min(1024 * 1024, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data
        except ProjectError as error:
            if check is None or error.code != 'import_closed':
                raise
        finally:
            close()
    return StreamingResponse(chunks(), status_code=206 if range_header else 200,
        media_type=metadata.mimeType, headers=headers, background=BackgroundTask(close))
