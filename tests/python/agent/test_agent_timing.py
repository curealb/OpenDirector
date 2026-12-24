import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import time
from uuid import UUID, uuid4

import pytest

from capabilities import requires_posix

from opendirector.agent import timing
from opendirector.agent.cli_transport import start_server


def test_a_running_then_finished_call_becomes_one_ledger_entry():
    check_a_running_then_finished_call_becomes_one_ledger_entry()
    check_a_runtime_without_transport_timing_still_records_call_time()
    check_summary_separates_call_time_from_start_up_and_work()


def check_a_running_then_finished_call_becomes_one_ledger_entry():
    ledger = {}
    timing.note(ledger, {'type': 'tool', 'id': 'cli:1', 'name': 'generation.submit', 'status': 'running',
                         'timing': {'spawn': 1.2}})
    timing.note(ledger, {'type': 'tool', 'id': 'cli:1', 'name': 'generation.submit', 'status': 'complete',
                         'timing': {'spawn': 1.2, 'work': 0.4}})
    assert list(ledger) == ['cli:1']
    entry = ledger['cli:1']
    assert entry['status'] == 'complete'
    assert (entry['spawn'], entry['work']) == (1.2, 0.4)
    assert entry['endedAt'] >= entry['startedAt']


def check_a_runtime_without_transport_timing_still_records_call_time():
    ledger = {}
    timing.note(ledger, {'type': 'tool', 'id': 'deepseek:a', 'name': 'bash', 'status': 'running'})
    timing.note(ledger, {'type': 'tool', 'id': 'deepseek:a', 'name': 'bash', 'status': 'complete'})
    summary = timing.summary(ledger, turn_seconds=3.0)
    assert summary['calls'] == 1 and summary['measured'] == 1
    assert summary['decomposed'] == 0
    assert summary['spawnSeconds'] == 0


def test_events_without_identity_are_ignored():
    ledger = {}
    timing.note(ledger, {'type': 'tool', 'name': 'bash', 'status': 'complete'})
    assert ledger == {}


def check_summary_separates_call_time_from_start_up_and_work():
    ledger = {}
    for index, spawn in enumerate([1.0, 1.2, 1.4]):
        timing.note(ledger, {'type': 'tool', 'id': f'cli:{index}', 'name': 'read_project',
                             'status': 'running', 'timing': {'spawn': spawn}})
        timing.note(ledger, {'type': 'tool', 'id': f'cli:{index}', 'name': 'read_project',
                             'status': 'complete', 'timing': {'spawn': spawn, 'work': 0.1}})
        ledger[f'cli:{index}']['startedAt'] = 0.0
        ledger[f'cli:{index}']['endedAt'] = 0.5
    summary = timing.summary(ledger, turn_seconds=12.0)
    assert summary['calls'] == 3 and summary['measured'] == 3
    assert round(summary['spawnSeconds'], 3) == 3.6
    assert round(summary['workSeconds'], 3) == 0.3
    assert summary['callSeconds'] == 1.5
    assert summary['p50Seconds'] == summary['p90Seconds'] == 0.5
    assert summary['turnSeconds'] == 12.0


def test_an_empty_turn_writes_nothing(tmp_path):
    assert timing.write(tmp_path, uuid4(), {}, 1.0) is None
    assert not (tmp_path / 'agent-runs').exists()


def test_context_budget_is_written_without_tool_calls(tmp_path):
    turn = uuid4()
    path = timing.write(tmp_path, turn, {}, 1.0,
                        details={'contextBudget': {'bytes': 123, 'omittedTurns': 0}})
    stored = json.loads(path.read_text())
    assert stored['summary']['contextBudget'] == {'bytes': 123, 'omittedTurns': 0}
    assert stored['calls'] == []


def test_the_ledger_lands_beside_the_other_runtime_state(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    check_the_ledger_lands_beside_the_other_runtime_state(tmp_path)
    tmp_path = tmp_path_factory.mktemp('case')
    check_an_unwritable_ledger_never_raises(tmp_path)


def check_the_ledger_lands_beside_the_other_runtime_state(tmp_path):
    ledger = {}
    timing.note(ledger, {'type': 'tool', 'id': 'cli:1', 'name': 'bash', 'status': 'complete'})
    turn = uuid4()
    path = timing.write(tmp_path, turn, ledger, 2.5)
    assert path == tmp_path / 'agent-runs' / 'timing' / f'{turn}.json'
    stored = json.loads(path.read_text())
    assert stored['summary']['turnSeconds'] == 2.5
    assert [call['id'] for call in stored['calls']] == ['cli:1']


def check_an_unwritable_ledger_never_raises(tmp_path):
    (tmp_path / 'agent-runs').write_text('not a directory')
    ledger = {}
    timing.note(ledger, {'type': 'tool', 'id': 'cli:1', 'name': 'bash', 'status': 'complete'})
    assert timing.write(tmp_path, uuid4(), ledger, 1.0) is None


class _Outcome:
    value = {'ok': True}
    error = None

    def event(self, name):
        return {'type': 'tool', 'name': name, 'status': 'complete'}


class _Gateway:
    closed = False

    def __init__(self, project_id):
        self.run = SimpleNamespace(project_id=project_id)

    async def call(self, key, name, arguments):
        return _Outcome()


@requires_posix()
def test_the_cli_reports_its_own_start_up_through_the_transport(tmp_path):
    async def scenario():
        queue = asyncio.Queue()
        project = uuid4()
        server, _ = await start_server(_Gateway(project), queue, str(tmp_path / 'cli.sock'), set())
        try:
            reader, writer = await asyncio.open_unix_connection(str(tmp_path / 'cli.sock'))
            writer.write((json.dumps({'id': '1', 'cliCommand': 'opendirector', 'projectId': str(project),
                                      'name': 'read_project', 'arguments': {},
                                      'timing': {'startedAt': time.monotonic() - 1.5}}) + '\n').encode())
            await writer.drain()
            await reader.readline()
            writer.close()
            await writer.wait_closed()
            running = await asyncio.wait_for(queue.get(), 5)
            finished = await asyncio.wait_for(queue.get(), 5)
            return running, finished
        finally:
            server.close()
            await server.wait_closed()

    running, finished = asyncio.run(scenario())
    assert 1.4 <= running['timing']['spawn'] < 10
    assert finished['timing']['spawn'] == running['timing']['spawn']
    assert finished['timing']['work'] >= 0


@requires_posix()
def test_a_clock_disagreement_is_dropped_instead_of_poisoning_the_turn(tmp_path):
    async def scenario():
        queue = asyncio.Queue()
        project = uuid4()
        server, _ = await start_server(_Gateway(project), queue, str(tmp_path / 'cli.sock'), set())
        try:
            reader, writer = await asyncio.open_unix_connection(str(tmp_path / 'cli.sock'))
            writer.write((json.dumps({'id': '1', 'cliCommand': 'opendirector', 'projectId': str(project),
                                      'name': 'read_project', 'arguments': {},
                                      'timing': {'startedAt': time.monotonic() + 60}}) + '\n').encode())
            await writer.drain()
            await reader.readline()
            writer.close()
            await writer.wait_closed()
            running = await asyncio.wait_for(queue.get(), 5)
            finished = await asyncio.wait_for(queue.get(), 5)
            return running, finished
        finally:
            server.close()
            await server.wait_closed()

    running, finished = asyncio.run(scenario())
    assert 'timing' not in running
    assert finished['timing'] == {'spawn': None, 'work': finished['timing']['work']}


@requires_posix()
def test_start_up_is_counted_once_per_process(tmp_path):
    async def scenario():
        queue = asyncio.Queue()
        project = uuid4()
        server, _ = await start_server(_Gateway(project), queue, str(tmp_path / 'cli.sock'), set())

        async def send(first, identity):
            reader, writer = await asyncio.open_unix_connection(str(tmp_path / 'cli.sock'))
            writer.write((json.dumps({'id': identity, 'cliCommand': 'opendirector job wait',
                                      'projectId': str(project), 'name': 'job.wait', 'arguments': {},
                                      'timing': {'startedAt': time.monotonic() - 1.5,
                                                 'firstCall': first}}) + '\n').encode())
            await writer.drain()
            await reader.readline()
            writer.close()
            await writer.wait_closed()
            return [await asyncio.wait_for(queue.get(), 5) for _ in range(2)]

        try:
            # A wait that polls sends one request per window from one process:
            # only the first one paid for the interpreter.
            first = await send(True, '1')
            second = await send(False, '2')
            return first, second
        finally:
            server.close()
            await server.wait_closed()

    first, second = asyncio.run(scenario())
    assert 1.4 <= first[0]['timing']['spawn'] < 10
    assert second[0]['timing']['spawn'] == 0.0
    assert second[1]['timing']['spawn'] == 0.0


def test_audit_sections_are_stored_beside_summary_without_changing_details(tmp_path):
    turn = uuid4()
    path = timing.write(
        tmp_path, turn, {}, 1.0,
        details={'contextBudget': {'bytes': 10}},
        audit={
            'memory': {
                'mode': 'shadow',
                'envelope': {'version': 'v1', 'bytes': 120, 'sections': ['rules'], 'dropped': 0},
                'cards': [{'assetId': 'a', 'fingerprint': 'sha256:x', 'status': 'current', 'role': 'reference'}],
                'observations': [{'status': 'accepted', 'reason': 'observation_accepted',
                                  'assetRef': {'assetId': 'a'}, 'fingerprint': 'sha256:x'}],
            },
            'attachment': {
                'enabled': True,
                'reason': 'image_input_ready',
                'candidates': [], 'selected': [], 'omitted': [],
            },
        },
    )
    stored = json.loads(path.read_text(encoding='utf-8'))
    assert stored['summary']['contextBudget'] == {'bytes': 10}
    assert 'memory' not in stored['summary'] and 'attachment' not in stored['summary']
    assert stored['memory']['mode'] == 'shadow'
    assert stored['attachment']['enabled'] is True
    assert stored['calls'] == []


def test_audit_only_write_and_read_do_not_create_or_modify_files(tmp_path):
    turn = uuid4()
    path = timing.write(tmp_path, turn, {}, 1.0,
                        audit={'memory': {'mode': 'shadow', 'envelope': {'bytes': 1}}})
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    loaded = timing.read(tmp_path, turn)
    assert loaded is not None and loaded['memory']['mode'] == 'shadow'
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert timing.read(tmp_path, uuid4()) is None
    broken = tmp_path / 'agent-runs' / 'timing' / f'{uuid4()}.json'
    broken.write_text('{not json', encoding='utf-8')
    assert timing.read(tmp_path, UUID(broken.stem)) is None
    unreadable = tmp_path / 'agent-runs' / 'timing' / f'{uuid4()}.json'
    unreadable.write_bytes(b'\xff\xfe\x00')
    assert timing.read(tmp_path, UUID(unreadable.stem)) is None
    empty = tmp_path / 'empty-project'
    empty.mkdir()
    assert timing.read(empty, uuid4()) is None
    assert not (empty / 'agent-runs').exists()


def test_read_audit_returns_only_bounded_audit_sections(tmp_path):
    turn = uuid4()
    timing.write(
        tmp_path, turn, {}, 1.0,
        details={'contextBudget': {'bytes': 1}},
        audit={
            'memory': {
                'mode': 'shadow',
                'observations': [{
                    'status': 'accepted',
                    'reason': 'observation_accepted',
                    'text': 'SENTINEL_USER_TEXT',
                    'dataUri': 'data:image/png;base64,AAAA',
                }],
                'cards': [{'assetId': 'a', 'title': 'SENTINEL_USER_TEXT'}],
                'extra': {'dataUri': 'data:image/png;base64,AAAA'},
            },
            'attachment': {
                'enabled': True,
                'reason': 'image_input_ready',
                'candidates': [{
                    'assetId': 'a',
                    'status': 'selected',
                    'reason': None,
                    'mimeType': 'image/png',
                    'bytes': 1,
                    'dataUri': 'data:image/png;base64,AAAA',
                    'title': 'SENTINEL_USER_TEXT',
                }],
                'selected': [{'assetId': 'a', 'dataUri': 'data:image/png;base64,AAAA'}],
                'extra': 'SENTINEL_USER_TEXT',
            },
            'ignored': {'userText': 'must not be exposed'},
        },
    )
    audit = timing.read_audit(tmp_path, turn)
    assert set(audit) == {'memory', 'attachment'}
    assert audit['memory'] == {
        'mode': 'shadow',
        'cardCount': 1,
        'observations': [{'status': 'accepted', 'reason': 'observation_accepted'}],
    }
    assert audit['attachment'] == {
        'enabled': True,
        'reason': 'image_input_ready',
        'candidates': [{'assetId': 'a', 'status': 'selected', 'mimeType': 'image/png', 'bytes': 1}],
        'candidateCount': 1,
    }
    serialized = json.dumps(audit, ensure_ascii=False)
    assert 'SENTINEL_USER_TEXT' not in serialized and 'data:image' not in serialized
    assert 'cards' not in audit['memory'] and 'selected' not in audit['attachment']
    assert timing.read_audit(tmp_path, uuid4()) == {}
    empty = tmp_path / 'empty-project'
    empty.mkdir()
    assert timing.read_audit(empty, uuid4()) == {}
    assert not (empty / 'agent-runs').exists()
    broken = tmp_path / 'agent-runs' / 'timing' / f'{uuid4()}.json'
    broken.write_text('{not json', encoding='utf-8')
    assert timing.read_audit(tmp_path, UUID(broken.stem)) == {}
    unreadable = tmp_path / 'agent-runs' / 'timing' / f'{uuid4()}.json'
    unreadable.write_bytes(b'\xff\xfe\x00')
    assert timing.read_audit(tmp_path, UUID(unreadable.stem)) == {}
    outside = tmp_path / 'agent-runs' / 'outside.json'
    outside.write_text(json.dumps({'memory': {'mode': 'shadow'}}), encoding='utf-8')
    assert timing.read_audit(tmp_path, '../outside') == {}

    big = tmp_path / 'big'
    big.mkdir()
    big_turn = uuid4()
    path = timing.write(big, big_turn, {}, 1.0, audit={'memory': {'mode': 'shadow'}})
    raw = json.loads(path.read_text(encoding='utf-8'))
    raw['memory']['cards'] = [{'assetId': f'a{index}', 'title': 'SENTINEL_USER_TEXT'} for index in range(1000)]
    raw['memory']['observations'] = [{
        'status': 'accepted',
        'reason': 'observation_accepted',
        'assetRef': {'assetId': f'a{index}'},
        'text': 'SENTINEL_USER_TEXT',
    } for index in range(1000)]
    raw['memory']['raw'] = 'y' * 100000
    path.write_text(json.dumps(raw), encoding='utf-8')
    bounded = timing.read_audit(big, big_turn)
    assert 'cards' not in bounded['memory'] and 'raw' not in bounded['memory']
    assert len(bounded['memory']['observations']) <= timing._MAX_AUDIT_ITEMS
    assert bounded['memory']['truncated'] is True
    assert len(json.dumps({'memory': bounded.get('memory')}, ensure_ascii=False,
                          separators=(',', ':')).encode('utf-8')) <= timing.AUDIT_MAX_BYTES
    assert 'SENTINEL_USER_TEXT' not in json.dumps(bounded)


def test_read_audit_reads_the_canonical_uuid_file_without_listing_history(tmp_path, monkeypatch):
    turn = uuid4()
    timing.write(tmp_path, turn, {}, 1.0, audit={'memory': {'mode': 'shadow'}})
    for _ in range(32):
        timing.write(tmp_path, uuid4(), {}, 1.0, audit={'memory': {'mode': 'shadow'}})

    def fail(self):
        raise AssertionError('timing directory was listed')

    monkeypatch.setattr(Path, 'iterdir', fail)
    assert timing.read_audit(tmp_path, turn) == {'memory': {'mode': 'shadow'}}
    assert timing.read_audit(tmp_path, str(turn).upper()) == {}


def test_oversized_audit_is_bounded_and_never_keeps_raw_bytes(tmp_path):
    turn = uuid4()
    audit = {
        'memory': {
            'mode': 'shadow',
            'cards': [{'assetId': f'asset-{index}', 'fingerprint': 'sha256:' + 'a' * 64}
                      for index in range(500)],
            'observations': [{'status': 'rejected', 'reason': 'x' * 5000}],
            'secret': 's' * 5000,
        },
        'attachment': {
            'enabled': True,
            'candidates': [{'assetId': f'candidate-{index}', 'bytes': index} for index in range(500)],
            'raw': b'\x89PNG\r\n\x1a\n image bytes',
        },
        'ignored': {'userText': 'must not be persisted'},
    }
    path = timing.write(tmp_path, turn, {}, 1.0, audit=audit)
    stored = json.loads(path.read_text(encoding='utf-8'))
    assert 'ignored' not in stored
    assert 'raw' not in stored['attachment'] or stored['attachment']['raw'] == '[omitted bytes]'
    section_bytes = len(json.dumps({'memory': stored.get('memory'),
                                    'attachment': stored.get('attachment')},
                                   ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
    assert section_bytes <= timing.AUDIT_MAX_BYTES
    assert stored['memory'].get('truncated') or stored['attachment'].get('truncated')
    assert all(len(value) <= timing._MAX_AUDIT_STRING for value in (
        stored['memory']['mode'], stored['attachment'].get('reason', '')))
