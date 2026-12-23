"""Switch the project service graph without replacing the listening Host."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import logging
import sqlite3
import time

from fastapi import Request
from fastapi.responses import JSONResponse

from .localization import localized_error
from filelock import Timeout

from opendirector.domain.projects import ProjectError
from opendirector.installation import checked_folder, folder_scope, publish_folders

logger = logging.getLogger(__name__)


def busy():
    return ProjectError('请先结束运行中的任务、停止本地模型并关闭其他编辑窗口，再切换目录。', 409,
                        code='folder_busy')


def check_editors(store, session):
    with store.lease_db_read() as db:
        if db.execute("SELECT 1 FROM sessions WHERE id<>? AND expires>? LIMIT 1",
                      (session, time.time())).fetchone():
            raise busy()


class LiveFolders:
    """One active binding per Host. Only new project roots need a new service graph."""

    def __init__(self, app, build):
        self.host = self.active = app
        self.build = build
        self.route_count = len(app.routes)
        self.context = app.router.lifespan_context
        self.ready = asyncio.Event()
        self.ready.set()
        self.writers = 0
        self.drained = asyncio.Event()
        self.retired_pages = set()
        app.router.lifespan_context = self.lifespan
        app.add_middleware(FolderDispatch, owner=self)
        app.state.live_folders = self

    @asynccontextmanager
    async def lifespan(self, app):
        self.running = self.context(app)
        await self.running.__aenter__()
        try:
            yield
        finally:
            await self.running.__aexit__(None, None, None)

    async def apply(self, request, selection):
        if not self.ready.is_set():
            raise busy()
        self.ready.clear()
        try:
            if self.writers > 1:
                self.drained.clear()
                try:
                    await asyncio.wait_for(self.drained.wait(), timeout=2)
                except TimeoutError:
                    raise busy() from None
            state = self.active.state
            settings = state.folder_settings
            startup = settings.startup
            key = selection.key
            path = None if selection.path is None else await asyncio.to_thread(checked_folder, key, selection.path)
            defaults = startup.defaults
            paths = startup.active
            if key == 'HF_HOME':
                resolved = defaults.resolve(None, path)
                paths = replace(paths, home=resolved.home, hub=resolved.hub)
            else:
                paths = replace(paths, workspace=defaults.resolve(path, None).workspace)
            candidate = replace(startup, active=paths)
            if path is not None:
                selection = selection.model_copy(update={'path': str(path)})
            if paths == startup.active:
                return await asyncio.to_thread(settings.save, selection)
            if state.folder_busy() or any(state.desktop_activity().values()):
                raise busy()
            await asyncio.to_thread(state.check_runtimes)
            if state.folder_busy() or any(state.desktop_activity().values()):
                raise busy()
            if paths.workspace.path == startup.active.workspace.path:
                updates = await asyncio.to_thread(state.local_models.inspect_cache, paths.hub.path)
                await asyncio.to_thread(settings.save, selection)
                state.bind_cache(paths, updates)
                settings.startup = candidate
                publish_folders(candidate)
            else:
                session = request.headers.get('x-opendirector-session', '')
                await asyncio.to_thread(check_editors, state.project_store, session)
                await self.switch_workspace(candidate, selection, session)
                page = request.headers.get('x-opendirector-page')
                if page:
                    self.retired_pages.add(page)
            return await asyncio.to_thread(self.active.state.folder_settings.snapshot)
        except (ValueError, RuntimeError, OSError, sqlite3.Error, Timeout) as exc:
            logger.warning('folder.switch.failed', exc_info=True)
            raise ProjectError('请选择存在且可写的文件夹。', 422, code='folder_unavailable') from exc
        finally:
            self.ready.set()

    async def switch_workspace(self, candidate, selection, session):
        old = self.active
        with folder_scope(candidate):
            target = await asyncio.to_thread(self.build)
            current = old.state.local_models.backend
            replacement = target.state.local_models.backend
            if current.root.resolve() == replacement.root.resolve():
                replacement.lock = current.lock
            target.router.routes.extend(self.host.routes[self.route_count:])
            context = target.router.lifespan_context(target)
            await context.__aenter__()
            try:
                await asyncio.to_thread(target.state.folder_settings.save, selection)
            except BaseException:
                await context.__aexit__(None, None, None)
                raise
        previous = self.running
        self.active, self.running = target, context
        target.state.live_folders = self
        publish_folders(candidate)
        old_store = old.state.project_store
        self.host.state = target.state
        try:
            if session:
                await asyncio.to_thread(old_store.release, session)
        except Exception:
            logger.exception('folder.previous_lease.release_failed')
        try:
            await previous.__aexit__(None, None, None)
        except Exception:
            logger.exception('folder.previous_context.close_failed')


class FolderDispatch:
    def __init__(self, app, owner):
        self.app, self.owner = app, owner

    async def __call__(self, scope, receive, send):
        owner = self.owner
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        writing = scope['method'] not in ('GET', 'HEAD', 'OPTIONS')
        page = dict(scope['headers']).get(b'x-opendirector-page', b'').decode('latin1')
        if not writing:
            await owner.ready.wait()
        if page in owner.retired_pages or not owner.ready.is_set():
            detail = localized_error(Request(scope), chinese='目录已切换或正在切换，请刷新页面后重试。',
                                     code='folder_switching', status=409)
            return await JSONResponse({'code': 'folder_switching', 'detail': detail}, status_code=409)(scope, receive, send)
        if writing:
            owner.writers += 1
        try:
            app = self.app if owner.active is owner.host else owner.active
            with folder_scope(owner.active.state.folder_settings.startup):
                await app(scope, receive, send)
        finally:
            if writing:
                owner.writers -= 1
                if owner.writers == 1:
                    owner.drained.set()
