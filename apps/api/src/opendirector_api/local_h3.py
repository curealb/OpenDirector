"""HTTP adapter for the managed local H3 runtime."""
from __future__ import annotations

import sys
import time
import traceback

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field, StrictBool
from starlette.concurrency import run_in_threadpool

from opendirector.application.providers.local_engines import ComfyEngine, LocalAction
from opendirector.domain.projects import ProjectError
from opendirector.local_h3.errors import LocalH3Error


class InstallRequest(BaseModel):
    acceptLicense: StrictBool = False
    capabilities: list[str] = Field(default_factory=list)


class UninstallRequest(BaseModel):
    capabilities: list[str] = Field(default_factory=list)
    models: StrictBool = False
    framework: StrictBool = False


class RootRequest(BaseModel):
    path: str = Field(min_length=1, max_length=1024)
    move: bool = True


class ConnectionRequest(BaseModel):
    capabilities: list[str] = Field(default_factory=list)
    allowStopped: bool = False


def _translate(error: Exception) -> ProjectError:
    if isinstance(error, LocalH3Error):
        return ProjectError(str(error), error.status, code=error.code)
    return error


def _selected(value: str | None) -> list[str] | None:
    if value is None:
        return None
    return [item for item in value.split(',') if item]


def _record_failure(manager, error: Exception) -> None:
    """Persist unexpected local-runtime failures beside the runtime logs."""
    try:
        path = manager.installer.layout.logs / 'api-errors.log'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as handle:
            handle.write(f'{time.strftime("%Y-%m-%dT%H:%M:%S")} {error!r}\n')
            handle.write(traceback.format_exc())
            handle.write('\n')
    except OSError:
        pass


def _pick_folder() -> str | None:
    """Open the Windows folder picker on the machine running the API."""
    if sys.platform != 'win32':
        return None
    import ctypes
    from ctypes import wintypes

    class BrowseInfo(ctypes.Structure):
        _fields_ = [('hwndOwner', wintypes.HWND), ('pidlRoot', ctypes.c_void_p),
                    ('pszDisplayName', wintypes.LPWSTR), ('lpszTitle', wintypes.LPCWSTR),
                    ('ulFlags', wintypes.UINT), ('lpfn', ctypes.c_void_p),
                    ('lParam', wintypes.LPARAM), ('iImage', ctypes.c_int)]

    shell32 = ctypes.WinDLL('shell32')
    ole32 = ctypes.WinDLL('ole32')
    shell32.SHBrowseForFolderW.argtypes = [ctypes.POINTER(BrowseInfo)]
    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR]
    shell32.SHGetPathFromIDListW.restype = wintypes.BOOL
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]

    ole32.CoInitialize(None)
    try:
        display = ctypes.create_unicode_buffer(1024)
        info = BrowseInfo()
        info.hwndOwner = None
        info.pszDisplayName = ctypes.cast(display, wintypes.LPWSTR)
        info.ulFlags = 0x00000001 | 0x00000010 | 0x00000040
        pidl = shell32.SHBrowseForFolderW(ctypes.byref(info))
        if not pidl:
            return None
        try:
            path = ctypes.create_unicode_buffer(1024)
            if not shell32.SHGetPathFromIDListW(pidl, path):
                return None
            return path.value or None
        finally:
            ole32.CoTaskMemFree(pidl)
    finally:
        ole32.CoUninitialize()


def local_h3_routes(engine: ComfyEngine) -> APIRouter:
    router = APIRouter(prefix='/api/local-h3')
    manager = engine.manager

    @router.get('/catalog')
    async def catalog():
        return await run_in_threadpool(manager.catalog)

    @router.get('/hardware')
    async def hardware(capabilities: str | None = Query(default=None)):
        try:
            return await run_in_threadpool(manager.hardware, _selected(capabilities))
        except ValueError as error:
            raise ProjectError(str(error), 422, code='local_h3_capabilities') from None

    @router.get('/status')
    async def status(capabilities: str | None = Query(default=None)) -> dict[str, object]:
        try:
            value = await run_in_threadpool(manager.status, _selected(capabilities))
        except (LocalH3Error, ValueError) as error:
            raise _translate(error) from None
        except Exception as error:
            _record_failure(manager, error)
            raise
        value['install'] = {'running': engine.installing, 'error': engine.failure, 'progress': engine.progress()}
        return value

    @router.post('/install', status_code=202)
    async def install(body: InstallRequest) -> dict[str, object]:
        return await engine.perform(LocalAction(action='deploy', accept_license=body.acceptLicense,
                                                capabilities=tuple(body.capabilities)))

    @router.post('/uninstall')
    async def uninstall(body: UninstallRequest) -> dict[str, object]:
        return await engine.perform(LocalAction(action='remove', capabilities=tuple(body.capabilities),
                                                models=body.models, framework=body.framework))

    @router.put('/root')
    async def set_root(body: RootRequest) -> dict[str, object]:
        try:
            async with engine.lock:
                engine.check_idle()
                value = await run_in_threadpool(manager.relocate, body.path, move=body.move)
        except ValueError as error:
            raise ProjectError(str(error), 422, code='local_h3_path') from None
        except LocalH3Error as error:
            raise _translate(error) from None
        except OSError as error:
            _record_failure(manager, error)
            raise ProjectError(f'无法使用该路径：{error}', 409, code='local_h3_path') from None
        result = value if isinstance(value, dict) else value.as_dict()
        result['install'] = {'running': False, 'error': None, 'progress': engine.progress()}
        return result

    @router.post('/pick-folder')
    async def pick_folder():
        if sys.platform != 'win32':
            raise ProjectError('当前平台不支持文件夹选择。', 501, code='local_h3_folder_picker')
        try:
            path = await run_in_threadpool(_pick_folder)
        except OSError as error:
            _record_failure(manager, error)
            raise ProjectError(f'无法打开文件夹选择窗口：{error}', 500,
                               code='local_h3_folder_picker') from None
        except Exception as error:
            _record_failure(manager, error)
            raise ProjectError(f'无法打开文件夹选择窗口：{error}', 500,
                               code='local_h3_folder_picker') from None
        return {'path': path}

    @router.post('/start')
    async def start() -> dict[str, object]:
        return await engine.perform(LocalAction(action='start'))

    @router.post('/stop')
    async def stop() -> dict[str, object]:
        return await engine.perform(LocalAction(action='stop'))

    @router.post('/connection')
    async def connection(body: ConnectionRequest | None = None) -> dict[str, object]:
        async with engine.lock:
            return await engine.connect(body.capabilities if body else None, bool(body and body.allowStopped))

    return router
