"""Reconcile the tool records of an agent trace with the CLI calls behind them.

Issue #449 published statistics for a DeepSeek face-replacement run: 954
job.get status queries recorded as complete, 59 distinct responses, 895
repeats and 9,662,495 bytes of recorded results. This script recomputes them
from the trace so later changes can be compared on the same terms, and labels
each completed CLI record as a project change, a necessary wait (a new answer
for a job), an avoidable repeat (an answer the same job already gave) or a
project read made only to build a delivery:

    python3 scripts/trace_job_queries.py OpenDirector-trace-3f68aec5-under10MB.zip --check-published
    python3 scripts/trace_job_queries.py path/to/deepseek.jsonl --json

A zip is read in memory and checked against --sha256; nothing in it is
extracted or executed. The selection follows the published rules: top-level
type "tool", status "complete", name "opendirector job wait" and
arguments.type "job.get", grouped by arguments.objectId; attempts are counted
from "running" records. The snapshot estimate at the end is a model, not a
measurement: it assumes no other commit lands while the jobs are waited on.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import sys
import zipfile

PUBLISHED_SHA256 = 'aa0416ebdda89248914ed46a9a15161db7c75181b5b4d099390ccec082617244'
PUBLISHED = {
    'records': 2715,
    'cliAttempts': 1053,
    'cliFailures': 16,
    'jobStatusQueries': 954,
    'jobStatuses': {'running': 825, 'queued': 114, 'succeeded': 14, 'failed': 1},
    'distinctResponses': 59,
    'repeatedResponses': 895,
    'jobStatusResultBytes': 9662495,
    'deliveryProjectReads': 14,
}
WAIT_COMMAND = 'opendirector job wait'
TERMINAL = {'succeeded', 'failed', 'cancelled', 'interrupted'}


def read_lines(path, member='deepseek.jsonl', sha256=PUBLISHED_SHA256):
    """Return the trace lines and the archive digest (None for a plain file)."""
    path = Path(path)
    data = path.read_bytes()
    if not zipfile.is_zipfile(io.BytesIO(data)):
        return data.decode('utf-8').splitlines(), None
    digest = hashlib.sha256(data).hexdigest()
    if sha256 and digest != sha256:
        raise SystemExit(f'Archive SHA-256 {digest} differs from the expected {sha256}.')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = [name for name in archive.namelist() if Path(name).name == member]
        if len(names) != 1:
            raise SystemExit(f'Expected one {member} in the archive, found {len(names)}.')
        return archive.read(names[0]).decode('utf-8').splitlines(), digest


def parse(lines):
    records, malformed = [], 0
    for line in lines:
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except ValueError:
            malformed += 1
            continue
        if isinstance(value, dict):
            records.append(value)
        else:
            malformed += 1
    return records, malformed


def result_status(record):
    try:
        value = json.loads(record.get('result') or '')
    except ValueError:
        return None
    return value.get('status') if isinstance(value, dict) else None


def is_cli(record):
    return isinstance(record.get('name'), str) and record['name'].startswith('opendirector')


def label(record, seen):
    """Classify one completed CLI record; seen maps job ID to its earlier answers."""
    arguments = record.get('arguments') if isinstance(record.get('arguments'), dict) else {}
    if 'payload' in arguments:
        return 'projectChange'
    if record.get('name') == WAIT_COMMAND and arguments.get('type') == 'job.get':
        answers = seen.setdefault(arguments.get('objectId'), set())
        result = record.get('result')
        if result in answers:
            return 'avoidableRepeat'
        answers.add(result)
        return 'necessaryWait'
    if record.get('name') == WAIT_COMMAND and not arguments:
        return 'deliveryProjectRead'
    return 'other'


def reconcile(records):
    tools = [record for record in records if record.get('type') == 'tool']
    cli = [record for record in tools if is_cli(record)]
    queries = [record for record in tools if record.get('status') == 'complete'
               and record.get('name') == WAIT_COMMAND
               and isinstance(record.get('arguments'), dict) and record['arguments'].get('type') == 'job.get']
    statuses, groups, result_bytes = {}, {}, 0
    for record in queries:
        status = result_status(record)
        statuses[status] = statuses.get(status, 0) + 1
        groups.setdefault(record['arguments'].get('objectId'), []).append(record.get('result'))
        result_bytes += len((record.get('result') or '').encode('utf-8'))
    distinct = sum(len(set(results)) for results in groups.values())
    labels, seen = {}, {}
    for record in cli:
        if record.get('status') == 'complete':
            kind = label(record, seen)
            labels[kind] = labels.get(kind, 0) + 1
    jobs = []
    for job_id, results in groups.items():
        sequence = [result_status({'result': result}) for result in results]
        changes = [status for index, status in enumerate(sequence) if index == 0 or status != sequence[index - 1]]
        jobs.append({'jobId': job_id, 'queries': len(results), 'distinctResponses': len(set(results)),
                     'statusChanges': changes, 'terminal': bool(sequence and sequence[-1] in TERMINAL)})
    return {
        'records': len(records),
        'toolRecords': len(tools),
        'cliAttempts': sum(1 for record in cli if record.get('status') == 'running'),
        'cliFailures': sum(1 for record in cli if record.get('status') == 'failed'),
        'jobStatusQueries': len(queries),
        'jobStatuses': {str(key): value for key, value in sorted(statuses.items(), key=lambda item: -item[1])},
        'completeWhileUnfinished': sum(value for key, value in statuses.items() if key not in TERMINAL),
        'recordedWaits': waits(tools),
        'distinctResponses': distinct,
        'repeatedResponses': len(queries) - distinct,
        'jobStatusResultBytes': result_bytes,
        'deliveryProjectReads': labels.get('deliveryProjectRead', 0),
        'completedCliLabels': labels,
        'jobs': jobs,
        'estimate': estimate(len(queries), distinct, labels.get('deliveryProjectRead', 0)),
    }


def waits(tools):
    """Complete wait records by whether the wait they report had settled."""
    counted = {'settled': 0, 'unsettled': 0}
    for record in tools:
        outcome = record.get('waitOutcome')
        if record.get('status') == 'complete' and isinstance(outcome, dict):
            counted['settled' if outcome.get('settled') is True else 'unsettled'] += 1
    return counted


def estimate(queries, distinct, delivery_reads):
    """Server-side snapshot copies for the same waits, as a model.

    Before: one copy per job.get and one per delivery read. With head-gated
    waits a copy is needed only when an answer changes, so the distinct
    responses bound it from below; any unrelated commit while waiting adds one
    more. job show takes delivery from job.status, so delivery reads go away.
    """
    return {'kind': 'model estimate, not a measurement',
            'snapshotCopiesBefore': queries + delivery_reads,
            'snapshotCopiesAfterLowerBound': distinct,
            'deliveryProjectReadsAfter': 0}


def differences(numbers, expected=PUBLISHED):
    return {key: {'expected': value, 'actual': numbers.get(key)}
            for key, value in expected.items() if numbers.get(key) != value}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('trace', help='The trace archive or its deepseek.jsonl.')
    parser.add_argument('--sha256', default=PUBLISHED_SHA256, help='Expected archive digest; empty to skip.')
    parser.add_argument('--check-published', action='store_true', help='Fail unless the #449 numbers are reproduced.')
    parser.add_argument('--json', action='store_true')
    options = parser.parse_args(argv)
    lines, digest = read_lines(options.trace, sha256=options.sha256)
    records, malformed = parse(lines)
    numbers = reconcile(records)
    numbers.update(archiveSha256=digest, malformedLines=malformed)
    if options.json:
        print(json.dumps(numbers, ensure_ascii=False, indent=2))
    else:
        for key in ('records', 'cliAttempts', 'cliFailures', 'jobStatusQueries', 'jobStatuses',
                    'completeWhileUnfinished', 'recordedWaits', 'distinctResponses', 'repeatedResponses',
                    'jobStatusResultBytes', 'deliveryProjectReads', 'completedCliLabels', 'estimate'):
            print(f'{key}: {numbers[key]}')
    if options.check_published:
        missing = differences(numbers)
        if missing:
            print(json.dumps({'notReproduced': missing}, ensure_ascii=False), file=sys.stderr)
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
