import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from opendirector.updates import Updates


class Automatic(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class Skip(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(max_length=64, pattern=r"^[0-9]+[.][0-9]+[.][0-9]+$")


def update_routes(state_dir: Path, desktop_updates=None):
    ready = None

    @asynccontextmanager
    async def lifespan(app):
        nonlocal ready
        if desktop_updates:
            yield
            return
        ready = asyncio.create_task(asyncio.to_thread(
            Updates, state_dir / "updates-web",
            desktop=bool(os.environ.get("OPENDIRECTOR_DESKTOP_EXECUTABLE")),
            development=os.environ.get("OPENDIRECTOR_DEVELOPMENT") == "1",
        ))

        async def schedule():
            service = await ready
            await service.schedule()

        timer = asyncio.create_task(schedule())
        try:
            yield
        finally:
            timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)

    router = APIRouter(prefix="/api/updates", lifespan=lifespan)

    async def request(action, value=None):
        if desktop_updates:
            try:
                return await desktop_updates(action, value)
            except TimeoutError:
                raise HTTPException(status_code=503, detail="updates_unavailable") from None
        if ready is None:
            raise HTTPException(status_code=503, detail="updates_unavailable")
        service = await asyncio.shield(ready)
        if action == "snapshot":
            return service.snapshot()
        if action == "automatic":
            return await service.set_automatic(value)
        if action == "skip":
            return await service.skip(value)
        return await service.check()

    @router.get("")
    async def snapshot():
        return await request("snapshot")

    @router.post("/check")
    async def check():
        return await request("check")

    @router.post("/automatic")
    async def automatic(settings: Automatic):
        return await request("automatic", settings.enabled)

    @router.post("/skip")
    async def skip(settings: Skip):
        return await request("skip", settings.version)

    return router
