"""Desktop-only HTTP adapter for the shared legacy workspace migration."""

import asyncio
from hmac import compare_digest
import logging
from pathlib import Path
from threading import Event
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict

from opendirector.infrastructure.legacy_migration import DATA_ERRORS, LegacyMigration, MigrationProblem, migration_reason


class StartMigration(BaseModel):
    model_config = ConfigDict(extra='forbid')
    preferred: UUID | None = None
    retry: bool = False


class DesktopMigration:
    def __init__(self, target: Path, source: Path | None, token: str | None):
        self.service = LegacyMigration(target, source)
        self.token = token
        self.stop = Event()
        self.task: asyncio.Task | None = None
        self.status = {'phase': 'idle'}
        self.closing = False

    async def close(self):
        self.closing = True
        self.stop.set()
        if self.task is not None:
            await self.task

    async def _run(self, preferred, only, completed):
        loop = asyncio.get_running_loop()
        try:
            self.status = await asyncio.to_thread(
                self.service.run, preferred=preferred, stop=self.stop, only=only,
                report=lambda value: loop.call_soon_threadsafe(self._report, value))
            self.status = {**self.status, 'results': [*completed, *self.status['results']]}
        except (*DATA_ERRORS, MigrationProblem) as error:
            self.status = {**self.status, 'phase': 'error', 'reason': migration_reason(error)}
        except Exception:
            logging.getLogger(__name__).exception('Legacy migration failed')
            self.status = {**self.status, 'phase': 'error', 'reason': 'unexpected'}

    def _report(self, value):
        self.status = value

    def routes(self):
        def authorize(token: Annotated[str | None, Header(alias='X-OpenDirector-Migration')] = None):
            if self.token is None or token is None or not compare_digest(token.encode(), self.token.encode()):
                raise HTTPException(404)

        router = APIRouter(prefix='/api/desktop/legacy-migration', dependencies=[Depends(authorize)])

        @router.get('')
        def detect():
            try:
                return self.service.detect()
            except (*DATA_ERRORS, MigrationProblem) as error:
                return {'enabled': self.service.enabled, 'error': migration_reason(error)}

        @router.get('/status')
        async def status():
            return self.status

        @router.post('/start', status_code=202)
        async def start(value: StartMigration):
            if self.closing:
                return {'phase': 'error', 'reason': 'target_busy'}
            if self.task is None or self.task.done():
                self.stop.clear()
                previous = self.status.get('results', []) if value.retry else []
                frozen = {'reused', 'copied', 'renamed'}
                only = {item['folder'] for item in previous if item['status'] not in frozen} if value.retry else None
                completed = [item for item in previous if item['status'] in frozen]
                self.status = dict(phase='running', current=None, total=0, results=[])
                self.task = asyncio.create_task(self._run(str(value.preferred) if value.preferred else None, only, completed))
            return self.status

        @router.post('/pause')
        async def pause():
            self.stop.set()
            return self.status

        return router
