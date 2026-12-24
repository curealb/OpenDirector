"""Desktop-only handoff of user-authorized media and session-scoped import operations."""
from hmac import compare_digest
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from opendirector.application.library.linked_changes import ChangeMedia, LinkedRequest
from opendirector_api.creation import media_response


class SelectedMedia(BaseModel):
    model_config = ConfigDict(extra='forbid')
    files: list[str] = Field(min_length=1, repr=False)
    expectedKind: Literal['image', 'audio', 'video'] | None = None


class RelinkFolder(BaseModel):
    model_config = ConfigDict(extra='forbid')
    folder: str = Field(min_length=1, repr=False)
    targets: list[ChangeMedia] = Field(min_length=1)


class RelinkMedia(ChangeMedia):
    candidate: str = Field(min_length=1, repr=False)


def linked_routes(imports, token):
    router = APIRouter(prefix='/api/creation/projects/{project_id}')

    def authorize(value):
        if not token or not value or not compare_digest(value.encode(), token.encode()):
            raise HTTPException(404)

    @router.post('/linked-media/actions')
    async def linked_action(project_id: UUID, value: LinkedRequest, x_opendirector_session: UUID = Header()):
        return await imports.request(project_id, str(x_opendirector_session), value)

    @router.get('/linked-media')
    def status_list(project_id: UUID):
        return imports.bindings.status(project_id)

    @router.post('/linked-media/relink')
    def relink(project_id: UUID, value: RelinkMedia, x_opendirector_session: UUID = Header(),
               x_opendirector_media: str | None = Header(default=None)):
        authorize(x_opendirector_media)
        return imports.changes.submit(project_id, str(x_opendirector_session), value.change(value.candidate))

    @router.post('/linked-media/relink-folder')
    def relink_folder(project_id: UUID, value: RelinkFolder, x_opendirector_session: UUID = Header(),
                      x_opendirector_media: str | None = Header(default=None)):
        authorize(x_opendirector_media)
        return imports.changes.submit_folder(project_id, str(x_opendirector_session),
                                             [target.change(value.folder) for target in value.targets])

    @router.post('/linked-media/consolidate')
    def consolidate(project_id: UUID, value: ChangeMedia, x_opendirector_session: UUID = Header()):
        return imports.changes.submit(project_id, str(x_opendirector_session), value.change())

    @router.get('/linked-media/operations/{operation_id}')
    def operation(project_id: UUID, operation_id: UUID, x_opendirector_session: UUID = Header()):
        return imports.changes.status(project_id, str(x_opendirector_session), operation_id)

    @router.post('/linked-imports')
    def start(project_id: UUID, value: SelectedMedia, x_opendirector_session: UUID = Header(),
              x_opendirector_media: str | None = Header(default=None)):
        authorize(x_opendirector_media)
        return imports.start(project_id, str(x_opendirector_session), value.files, value.expectedKind)

    @router.get('/linked-imports')
    def statuses(project_id: UUID, x_opendirector_session: UUID = Header()):
        return imports.statuses(project_id, str(x_opendirector_session))

    @router.get('/linked-imports/{import_id}')
    def status(project_id: UUID, import_id: UUID, x_opendirector_session: UUID = Header()):
        return imports.status(project_id, str(x_opendirector_session), import_id)

    @router.delete('/linked-imports/{import_id}')
    def cancel(project_id: UUID, import_id: UUID, x_opendirector_session: UUID = Header()):
        return imports.cancel(project_id, str(x_opendirector_session), import_id)

    @router.post('/linked-imports/{import_id}/retry')
    def retry(project_id: UUID, import_id: UUID, x_opendirector_session: UUID = Header()):
        return imports.retry(project_id, str(x_opendirector_session), import_id)

    @router.get('/linked-imports/{import_id}/content')
    def preview(project_id: UUID, import_id: UUID, previewId: UUID | None = None,
                x_opendirector_session: UUID = Header(),
                range_header: str | None = Header(default=None, alias='Range')):
        stream, metadata, check, close = imports.preview(project_id, str(x_opendirector_session), import_id, previewId)
        headers = {'Cache-Control': 'no-store', 'Accept-Ranges': 'bytes', 'X-Content-Type-Options': 'nosniff'}
        return media_response(stream, metadata, headers, range_header, close=close, check=check)

    return router
