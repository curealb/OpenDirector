"""Bounded subprocess shutdown shared by runtime transports."""
import asyncio
from contextlib import suppress
import os
import signal
import subprocess
import sys

from opendirector.domain.projects import ProjectError

WINDOWS = sys.platform == 'win32'


class ProcessCleanupError(ProjectError):
    def __init__(self):
        super().__init__('无法确认 Agent CLI 进程树已退出，可能仍有进程在运行。请检查系统进程后再重试。', 503, code='agent_cli_cleanup_failed')


def _signal_tree(process: asyncio.subprocess.Process, *, force: bool) -> None:
    """Stop the child together with anything it spawned.

    POSIX exposes process groups; Windows has no equivalent, so its process
    tree is walked by taskkill instead of a single group signal.
    """
    if WINDOWS:
        command = ['taskkill', '/PID', str(process.pid), '/T']
        if force:
            command.append('/F')
        subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=0.25)
        return
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)


async def terminate(process: asyncio.subprocess.Process, *, group: bool = False) -> None:
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(process.wait(), 0.2)
    if process.returncode is not None:
        return
    for force in (False, True):
        tree_signalled = False
        try:
            if group:
                await asyncio.to_thread(_signal_tree, process, force=force)
                tree_signalled = True
            else:
                with suppress(ProcessLookupError):
                    if force:
                        process.kill()
                    else:
                        process.terminate()
            await asyncio.wait_for(process.wait(), 0.35)
            return
        except (OSError, subprocess.SubprocessError) as failure:
            if not force:
                if process.returncode is not None and (WINDOWS or not group):
                    if group and not tree_signalled:
                        raise ProcessCleanupError() from failure
                    return
                continue
            if WINDOWS and group and process.returncode is None:
                with suppress(OSError):
                    process.kill()
                    await asyncio.wait_for(process.wait(), 0.25)
            raise ProcessCleanupError() from failure
