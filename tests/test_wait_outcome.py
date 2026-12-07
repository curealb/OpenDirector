"""A completed wait records what it observed, not only that the call succeeded.

Issue #449 counted 939 complete job queries for jobs that were still queued or
running. The record's status stays the transport outcome; waitOutcome carries
the business states the wait saw, so a timed-out window is distinguishable
from a settled one in the saved record.
"""
import asyncio
import json
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from capabilities import requires_posix
from opendirector.agent.cli_transport import start_server
from opendirector.agent.gateway import ToolResult, wait_outcome


def test_job_wait_outcome_distinguishes_all_timeout_any_satisfied_and_zero_duration():
    mixed = {'jobs': [{'status': 'succeeded'}, {'status': 'running'}], 'terminal': False}
    all_expired = wait_outcome('query', {'type': 'job.status', 'waitSeconds': 60, 'until': 'all'}, mixed)
    assert all_expired == {
        'kind': 'job.status',
        'settled': False,
        'satisfied': False,
        'until': 'all',
        'waitSeconds': 60,
        'statuses': {'succeeded': 1, 'running': 1},
    }

    any_satisfied = wait_outcome('query', {'type': 'job.status', 'waitSeconds': 60, 'until': 'any'}, mixed)
    assert any_satisfied == {
        'kind': 'job.status',
        'settled': False,
        'satisfied': True,
        'until': 'any',
        'waitSeconds': 60,
        'statuses': {'succeeded': 1, 'running': 1},
    }

    any_expired = wait_outcome(
        'query',
        {'type': 'job.status', 'waitSeconds': 60, 'until': 'any'},
        {'jobs': [{'status': 'running'}, {'status': 'queued'}], 'terminal': False},
    )
    assert any_expired['satisfied'] is False and any_expired['until'] == 'any'

    zero_duration = wait_outcome('query', {'type': 'job.status', 'waitSeconds': 0}, mixed)
    assert zero_duration == {
        'kind': 'job.status',
        'settled': False,
        'satisfied': True,
        'until': 'all',
        'waitSeconds': 0,
        'statuses': {'succeeded': 1, 'running': 1},
    }

    string_duration = wait_outcome('query', {'type': 'job.status', 'waitSeconds': '1', 'until': 'all'}, mixed)
    assert string_duration == {
        'kind': 'job.status',
        'settled': False,
        'satisfied': False,
        'until': 'all',
        'waitSeconds': 1.0,
        'statuses': {'succeeded': 1, 'running': 1},
    }
    assert string_duration == wait_outcome('query', {'type': 'job.status', 'waitSeconds': 1, 'until': 'all'}, mixed)
    assert wait_outcome('query', {'type': 'job.status', 'waitSeconds': '0'}, mixed) == zero_duration

    omitted_duration = wait_outcome('query', {'type': 'job.status'}, mixed)
    assert omitted_duration == zero_duration

    settled = {'jobs': [{'status': 'failed'}, {'status': 'succeeded'}], 'terminal': True}
    assert wait_outcome('query', {'type': 'job.status', 'waitSeconds': 60}, settled) == {
        'kind': 'job.status',
        'settled': True,
        'satisfied': True,
        'until': 'all',
        'waitSeconds': 60,
        'statuses': {'failed': 1, 'succeeded': 1},
    }
    assert wait_outcome('query', {'type': 'job.status', 'waitSeconds': 60}, {'jobs': [], 'terminal': True}) == {
        'kind': 'job.status',
        'settled': True,
        'satisfied': True,
        'until': 'all',
        'waitSeconds': 60,
        'statuses': {},
    }


def test_canvas_wait_outcome_and_non_waits():
    assert wait_outcome('query', {'type': 'canvas.status', 'waitSeconds': 30}, {'status': 'running'}) == {
        'kind': 'canvas.status',
        'settled': False,
        'satisfied': False,
        'waitSeconds': 30,
        'status': 'running',
    }
    assert wait_outcome('query', {'type': 'canvas.status', 'waitSeconds': '1'}, {'status': 'running'}) == {
        'kind': 'canvas.status',
        'settled': False,
        'satisfied': False,
        'waitSeconds': 1.0,
        'status': 'running',
    }
    assert wait_outcome('query', {'type': 'canvas.status', 'waitSeconds': 0}, {'status': 'running'}) == {
        'kind': 'canvas.status',
        'settled': False,
        'satisfied': True,
        'waitSeconds': 0,
        'status': 'running',
    }
    assert wait_outcome('query', {'type': 'canvas.status', 'waitSeconds': 30}, {'status': 'idle'})['satisfied'] is True
    for name, arguments, value in (('query', {'type': 'job.get'}, {'status': 'running'}),
                                   ('read_project', {}, {'project': {}}),
                                   ('query', {'type': 'job.status'}, {'error': 'missing'}),
                                   ('query', ['job.status'], {'jobs': []})):
        assert wait_outcome(name, arguments, value) is None


class _Gateway:
    closed = False

    def __init__(self, project_id, result):
        self.run = SimpleNamespace(project_id=project_id)
        self.result = result

    async def call(self, key, name, arguments):
        return self.result


def transported(result, arguments):
    directory = Path(tempfile.mkdtemp(prefix='od-'))
    socket = str(directory / 'cli.sock')

    async def scenario():
        queue = asyncio.Queue()
        project = uuid4()
        server, _ = await start_server(_Gateway(project, result), queue, socket, set())
        try:
            reader, writer = await asyncio.open_unix_connection(socket)
            writer.write((json.dumps({'id': '1', 'cliCommand': 'opendirector job wait', 'projectId': str(project),
                                      'name': 'query', 'arguments': arguments}) + '\n').encode())
            await writer.drain()
            response = json.loads(await reader.readline())
            writer.close()
            await writer.wait_closed()
            return response, await asyncio.wait_for(queue.get(), 5), await asyncio.wait_for(queue.get(), 5)
        finally:
            server.close()
            await server.wait_closed()
    try:
        return asyncio.run(scenario())
    finally:
        shutil.rmtree(directory, ignore_errors=True)


@requires_posix()
@pytest.mark.parametrize(
    ('arguments', 'value', 'expected_outcome'),
    [
        (
            {'type': 'job.status', 'waitSeconds': 60, 'until': 'all'},
            {'jobs': [{'id': 'a', 'status': 'running'}], 'terminal': False},
            {'kind': 'job.status', 'settled': False, 'satisfied': False, 'until': 'all', 'waitSeconds': 60, 'statuses': {'running': 1}},
        ),
        (
            {'type': 'job.status', 'waitSeconds': 60, 'until': 'any'},
            {'jobs': [{'id': 'a', 'status': 'succeeded'}, {'id': 'b', 'status': 'running'}], 'terminal': False},
            {'kind': 'job.status', 'settled': False, 'satisfied': True, 'until': 'any', 'waitSeconds': 60, 'statuses': {'succeeded': 1, 'running': 1}},
        ),
        (
            {'type': 'job.status', 'waitSeconds': 0},
            {'jobs': [{'id': 'a', 'status': 'running'}], 'terminal': False},
            {'kind': 'job.status', 'settled': False, 'satisfied': True, 'until': 'all', 'waitSeconds': 0, 'statuses': {'running': 1}},
        ),
    ],
    ids=['all-expired', 'any-satisfied', 'zero-duration'],
)
def test_transport_records_wait_outcome_for_all_expired_any_satisfied_and_zero_duration(arguments, value, expected_outcome):
    response, running, finished = transported(ToolResult(value=value), arguments)
    assert response['value'] == value
    assert 'waitOutcome' not in running
    assert finished['status'] == 'complete'
    assert finished['waitOutcome'] == expected_outcome


@requires_posix()
@pytest.mark.parametrize('arguments', [{'type': 'job.status'}, {'type': 'job.get', 'objectId': 'a'}])
def test_failed_calls_and_other_queries_carry_no_outcome(arguments):
    _, _, failed = transported(ToolResult(value={'error': 'gone'}, error='gone'), arguments)
    assert failed['status'] == 'failed' and 'waitOutcome' not in failed
    _, _, other = transported(ToolResult(value={'status': 'running'}), {'type': 'job.get', 'objectId': 'a'})
    assert 'waitOutcome' not in other
