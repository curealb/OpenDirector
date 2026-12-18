import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import StreamingResponse
from starlette.routing import Route
import uvicorn

from opendirector.domain.providers.local_models import local_error
from opendirector.infrastructure.local_inference import LocalInferenceBackend, WORKER


pytestmark = pytest.mark.cpu


@pytest.mark.parametrize('exit_code', [0, 3])
def test_command_supervisor_preserves_output_and_exit_status_without_parent_eof(exit_code):
    process = subprocess.Popen([sys.executable, '-I', str(WORKER), 'run', sys.executable,
                                '-c', f'print("command-output", flush=True); raise SystemExit({exit_code})'],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert 'childPid' in json.loads(process.stdout.readline())
        assert process.wait(timeout=5) == exit_code
        assert process.stdout.read() == b'command-output\n'
        assert process.stderr.read() == b''
    finally:
        process.stdin.close()
        if process.poll() is None:
            process.kill()
        process.wait()


def test_gateway_authenticates_streams_and_releases_requests_on_disconnect(tmp_path):
    async def run():
        calls = []
        active = []
        async def speech(request):
            calls.append((request.headers.get('authorization'), await request.body()))
            async def body():
                yield b'RIFF'
                await asyncio.sleep(.03)
                yield b'audio'
            return StreamingResponse(body(), media_type='audio/wav')
        upstream_app = Starlette(routes=[Route('/v1/audio/speech', speech, methods=['POST'])])
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(128)
        upstream = uvicorn.Server(uvicorn.Config(upstream_app, lifespan='off', access_log=False, log_level='warning'))
        serving = asyncio.create_task(upstream.serve(sockets=[listener]))
        while not upstream.started:
            await asyncio.sleep(.01)
        backend = LocalInferenceBackend(tmp_path)
        backend.open()
        handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
        def acquire(deployment, authorization):
            if authorization != 'Bearer gateway-key':
                raise local_error('local_model_auth', 403)
            assert deployment == 'model'
            active.append(deployment)
            def release():
                active.remove(deployment)
            return f'http://127.0.0.1:{listener.getsockname()[1]}', 'upstream-key', release
        try:
            urls = await asyncio.gather(*(backend.start_gateway(acquire) for _ in range(4)))
            assert len(set(urls)) == 1
            assert {sig: signal.getsignal(sig) for sig in handlers} == handlers
            url = urls[0]
            async with httpx.AsyncClient(trust_env=False) as client:
                target = url + '/model/v1/audio/speech'
                denied = await client.post(target, json={})
                assert denied.status_code == 403 and denied.json()['error']['code'] == 'local_model_auth'
                assert 'credentials' in denied.json()['error']['message']
                response = await client.post(target, headers={'Authorization': 'Bearer gateway-key'}, json={'input': 'hello'})
                assert response.status_code == 200 and response.content == b'RIFFaudio'
                assert response.headers['content-type'] == 'audio/wav'
                assert calls == [('Bearer upstream-key', b'{"input":"hello"}')]
                assert not active
                async with client.stream('POST', target, headers={'Authorization': 'Bearer gateway-key'}, json={}) as response:
                    async for part in response.aiter_bytes():
                        assert part
                        break
                for _ in range(100):
                    if not active:
                        break
                    await asyncio.sleep(.01)
                assert not active
        finally:
            await backend.close()
            upstream.should_exit = True
            await serving
            listener.close()
    asyncio.run(run())


@pytest.mark.skipif(os.name != 'posix', reason='The macOS supervisor owns POSIX process groups')
@pytest.mark.parametrize('ignore_term', [False, True])
def test_supervisor_cleans_api_and_workers_when_parent_control_pipe_closes(tmp_path, ignore_term):
    child = tmp_path / 'child.py'
    grandchild_file = tmp_path / 'grandchild.pid'
    child.write_text('import subprocess,sys,time,signal\nfrom pathlib import Path\n'
                     + ('signal.signal(signal.SIGTERM, signal.SIG_IGN)\n' if ignore_term else '') +
                     'p=subprocess.Popen([sys.executable,"-c","import time;time.sleep(120)"])\n'
                     'Path(sys.argv[1]).write_text(str(p.pid))\ntime.sleep(120)\n')
    with (tmp_path / 'model.log').open('wb') as log:
        process = subprocess.Popen([sys.executable, '-I', str(WORKER), 'serve', sys.executable,
                                    str(child), str(grandchild_file)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=log)
        child_pid = json.loads(process.stdout.readline())['childPid']
        try:
            deadline = time.monotonic() + 5
            while not grandchild_file.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            grandchild_pid = int(grandchild_file.read_text())
            process.stdin.close()
            assert process.wait(timeout=12) == 0
            for pid in (child_pid, grandchild_pid):
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    observed = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True).stdout.strip()
                    if not observed or observed.startswith('Z'):
                        break
                    time.sleep(.05)
                assert not observed or observed.startswith('Z'), (pid, observed)
        finally:
            if process.poll() is None:
                process.kill()
            try:
                os.killpg(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
