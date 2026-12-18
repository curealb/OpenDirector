"""Turn-scoped transport and executable environment for the business CLI."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import shlex
import sys
import time

from opendirector.agent.gateway import wait_outcome
from opendirector.domain.projects import ProjectError


def environment(work, socket, bridge_env=None):
    env = dict(os.environ)
    env['PWD'] = str(work)
    env.update(bridge_env or {'OPENDIRECTOR_AGENT_SOCKET': socket})
    cli_bin = work / '.opendirector-bin'
    cli_bin.mkdir(exist_ok=True)
    if os.name == 'nt':
        (cli_bin / 'opendirector.cmd').write_text(f'@"{sys.executable}" -B -X utf8 -m opendirector.cli %*\n')
    else:
        launcher = cli_bin / 'opendirector'
        launcher.write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, '-B', '-m', 'opendirector.cli']) + ' "$@"\n')
        launcher.chmod(0o700)
    env['PATH'] = str(cli_bin) + os.pathsep + env.get('PATH', '')
    return env


def _spawn(timing):
    """How long the CLI spent starting up before it asked for this command.

    Only the CLI can see its own start, so this arrives in the request. The
    process reports that start once: a command that polls in a loop sends
    several requests from one process, and the second one onward are already
    warm, so counting the time since the process began again would bill every
    earlier poll as start-up. An impossible value means the two clocks disagree
    and is dropped rather than poisoning the turn's totals.
    """
    started = timing.get('startedAt') if isinstance(timing, dict) else None
    if not isinstance(started, (int, float)):
        return None
    if not timing.get('firstCall', True):
        return 0.0
    spawn = round(time.monotonic() - started, 3)
    return spawn if 0 <= spawn < 600 else None


async def start_server(gateway, queue, endpoint, pending):
    async def connection(reader, writer):
        task = asyncio.current_task()
        pending.add(task)
        try:
            try:
                request = json.loads(await asyncio.wait_for(reader.readline(), 15))
                received = time.monotonic()
                if gateway.closed:
                    raise ProjectError('Agent run is closed', 409)
                if request.get('projectId') and request['projectId'] != str(gateway.run.project_id):
                    raise ProjectError('CLI project does not match the active agent project.', 403)
                key, name, arguments = str(request['id']), request['name'], request.get('arguments', {})
                display_name = request['cliCommand']
                spawn = _spawn(request.get('timing'))
                await queue.put({'type': 'tool', 'id': 'cli:' + key, 'name': display_name,
                    'status': 'running', 'arguments': arguments,
                    **({'timing': {'spawn': spawn}} if spawn is not None else {})})
                outcome = await gateway.call('cli:' + key, name, arguments)
                response = {'value': outcome.value, 'error': outcome.error}
                if outcome.error and isinstance(outcome.value, dict) and isinstance(outcome.value.get('code'), str):
                    response['code'] = outcome.value['code']
                detail = json.dumps(outcome.value, ensure_ascii=False, indent=2)
                observed = None if outcome.error else getattr(outcome, 'wait_outcome', None)
                if not outcome.error and observed is None:
                    observed = wait_outcome(name, arguments, outcome.value)
                await queue.put({**outcome.event(display_name), 'id': 'cli:' + key,
                    'arguments': arguments, 'result': detail[:65536],
                    'resultTruncated': len(detail) > 65536,
                    **({'waitOutcome': observed} if observed else {}),
                    'timing': {'spawn': spawn, 'work': round(time.monotonic() - received, 3)}})
                if not outcome.error and isinstance(outcome.value, dict):
                    if name == 'ask_user' and outcome.value.get('status') == 'waiting_input' and outcome.value.get('decision'):
                        await queue.put({
                            'type': 'decision',
                            'decision': outcome.value['decision'],
                            'task': outcome.value.get('task'),
                        })
                    elif name == 'update_plan' and outcome.value.get('task'):
                        await queue.put({
                            'type': 'task',
                            'task': outcome.value['task'],
                        })
            except (ProjectError, ValueError, KeyError, OSError, TimeoutError) as failure:
                response = {'error': str(failure)}
            writer.write(json.dumps(response, ensure_ascii=False).encode() + b'\n')
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()
            pending.discard(task)

    if hasattr(asyncio, 'start_unix_server'):
        return await asyncio.start_unix_server(connection, endpoint, limit=4 * 1024 * 1024), None
    server = await asyncio.start_server(connection, '127.0.0.1', 0, limit=4 * 1024 * 1024)
    host, port = server.sockets[0].getsockname()[:2]
    return server, {'OPENDIRECTOR_AGENT_HOST': str(host), 'OPENDIRECTOR_AGENT_PORT': str(port)}


@asynccontextmanager
async def turn_environment(work, gateway, queue, temporary):
    endpoint = str(Path(temporary) / 'cli.sock')
    calls = set()
    server, bridge_env = await start_server(gateway, queue, endpoint, calls)
    try:
        env = environment(work, endpoint, bridge_env)
        env['OPENDIRECTOR_PROJECT_ID'] = str(gateway.run.project_id)
        yield env
    finally:
        await gateway.close()
        server.close()
        await server.wait_closed()
        await asyncio.gather(*calls, return_exceptions=True)
