"""The #449 baseline is only useful if the reconciliation rules are pinned.

A synthetic trace with known answers covers the published selection rules:
complete job.get records under job wait, grouped by job, deduplicated by their
exact result, attempts counted from running records, and delivery reads with
empty arguments. The real trace is not part of the repository.
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('trace_job_queries', ROOT / 'scripts/trace_job_queries.py')
trace = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trace)


def tool(status, name='opendirector job wait', arguments=None, result=None, identity='cli:1'):
    record = {'type': 'tool', 'id': identity, 'name': name, 'status': status, 'arguments': arguments or {}}
    if result is not None:
        record['result'] = result
    return record


def answer(job, status):
    return json.dumps({'id': job, 'status': status}, indent=2)


def synthetic():
    records = [{'type': 'delta', 'text': 'Working'}]
    submit = {'type': 'generation.submit', 'payload': {'specId': 's'}}
    records += [tool('running', 'opendirector generation submit', submit),
                tool('complete', 'opendirector generation submit', submit, '{"status": "accepted"}'),
                tool('running', 'opendirector generation submit', submit),
                tool('failed', 'opendirector generation submit', submit)]
    for job, statuses in (('a', ['queued', 'running', 'running', 'running', 'succeeded']),
                          ('b', ['running', 'running', 'failed'])):
        for status in statuses:
            query = {'type': 'job.get', 'objectId': job}
            records += [tool('running', arguments=query), tool('complete', arguments=query, result=answer(job, status))]
    records += [tool('running'), tool('complete', result='{"project": {}}')]
    records.append({'type': 'tool', 'id': 'deepseek:1', 'name': 'bash', 'status': 'complete'})
    return records


def test_reconciliation_counts_follow_the_published_rules():
    numbers = trace.reconcile(synthetic())
    assert numbers['jobStatusQueries'] == 8
    assert numbers['jobStatuses'] == {'running': 5, 'queued': 1, 'succeeded': 1, 'failed': 1}
    assert numbers['completeWhileUnfinished'] == 6
    assert numbers['distinctResponses'] == 5 and numbers['repeatedResponses'] == 3
    assert numbers['cliAttempts'] == 11 and numbers['cliFailures'] == 1
    assert numbers['deliveryProjectReads'] == 1
    assert numbers['completedCliLabels'] == {'projectChange': 1, 'necessaryWait': 5, 'avoidableRepeat': 3,
                                            'deliveryProjectRead': 1}
    assert numbers['jobStatusResultBytes'] == sum(
        len(answer(job, status).encode()) for job, statuses in (
            ('a', ['queued', 'running', 'running', 'running', 'succeeded']), ('b', ['running', 'running', 'failed']))
        for status in statuses)
    assert [job['statusChanges'] for job in numbers['jobs']] == [['queued', 'running', 'succeeded'], ['running', 'failed']]
    assert numbers['estimate']['snapshotCopiesBefore'] == 9
    assert numbers['estimate']['snapshotCopiesAfterLowerBound'] == 5


def test_recorded_wait_outcomes_separate_settled_from_timed_out_windows():
    status = {'type': 'job.status'}
    records = [dict(tool('complete', arguments=status, result='{}'), waitOutcome={'kind': 'job.status', 'settled': False}),
               dict(tool('complete', arguments=status, result='{}'), waitOutcome={'kind': 'job.status', 'settled': True}),
               dict(tool('failed', arguments=status), waitOutcome={'kind': 'job.status', 'settled': False})]
    assert trace.reconcile(records)['recordedWaits'] == {'settled': 1, 'unsettled': 1}
    assert trace.reconcile(synthetic())['recordedWaits'] == {'settled': 0, 'unsettled': 0}


def test_archive_is_read_in_memory_and_checked_against_its_digest(tmp_path):
    archive = tmp_path / 'trace.zip'
    with zipfile.ZipFile(archive, 'w') as stream:
        stream.writestr('trace/deepseek.jsonl', '\n'.join(json.dumps(record) for record in synthetic()))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    lines, seen = trace.read_lines(archive, sha256=digest)
    assert seen == digest and trace.reconcile(trace.parse(lines)[0])['jobStatusQueries'] == 8
    assert list(tmp_path.iterdir()) == [archive]
    with pytest.raises(SystemExit, match='differs'):
        trace.read_lines(archive, sha256='0' * 64)


def test_check_published_reports_every_number_it_could_not_reproduce(tmp_path, capsys):
    file = tmp_path / 'deepseek.jsonl'
    file.write_text('\n'.join(json.dumps(record) for record in synthetic()) + '\nnot json\n')
    assert trace.main([str(file), '--check-published', '--json']) == 1
    report = json.loads(capsys.readouterr().err)['notReproduced']
    assert report['jobStatusQueries'] == {'expected': 954, 'actual': 8}
    assert set(report) == set(trace.PUBLISHED)
    assert trace.parse(file.read_text().splitlines())[1] == 1
