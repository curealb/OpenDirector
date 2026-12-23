"""Invalidate only the Harness proofs observed before a rejected CLI login."""

import asyncio
from contextlib import asynccontextmanager

from opendirector.domain.creation.harness_sources import HARNESS_CAPABILITIES
from opendirector.domain.generation import GenerationError
from opendirector.domain.projects import ProjectError


@asynccontextmanager
async def guard_harness_login(configs, runtime: str, *, verifying=None):
    if configs is None or not HARNESS_CAPABILITIES.get(runtime):
        yield
        return
    previous = await asyncio.to_thread(configs.harness_verification_snapshot, runtime)
    try:
        yield
    except ProjectError as error:
        code = error.details.providerCode if isinstance(error, GenerationError) else error.code
        status = (error.details or {}).get('status') if error.code == 'harness_not_ready' else None
        if code in {'agent_cli_login', 'harness_authentication'} or status == 'needs_login':
            await asyncio.to_thread(configs.expire_harness_verifications, previous, {runtime})
        elif verifying and code == 'harness_not_ready' and status is None:
            selected = {key: value for key, value in previous.items() if key[1] == verifying}
            await asyncio.to_thread(configs.expire_harness_verifications, selected, {runtime})
        raise
