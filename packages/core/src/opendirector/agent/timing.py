"""Turn-scoped measurement of one agent run.

The turn's time goes into native model thinking, tool calls, and the project
synchronization each tool call triggers. Optimizing any of them needs their
share of the turn, which nothing currently records.

The ledger is written once per turn under `agent-runs/`, beside the other
runtime state, rather than into conversation history: a turn with ~950 tool
events already fills the 64 KB the CLI reads back, and adding two timestamps
per event would make that worse. The ledger keeps the per-call numbers and one
aggregate per turn; shares across turns belong to offline analysis, so a broken
measurement can at most lose one file and never a turn.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time

TERMINAL = frozenset({'complete', 'failed', 'interrupted'})
AUDIT_MAX_BYTES = 16 * 1024
_AUDIT_SECTIONS = frozenset({'memory', 'attachment'})
_AUDIT_LIST_KEYS = ('candidates', 'omitted', 'selected', 'cards', 'observations')
_MAX_AUDIT_ITEMS = 64
_MAX_AUDIT_STRING = 512


def note(ledger, event):
    """Fold one tool event into the turn's ledger.

    The transport reports how much of a call was CLI start-up (`spawn`) and how
    much was the command itself (`work`); a runtime that only sees tool events
    reports neither, and the ledger then keeps the call's wall time alone.
    """
    key = event.get('id')
    if not isinstance(key, str):
        return
    now = time.monotonic()
    entry = ledger.get(key)
    if entry is None:
        entry = ledger[key] = {'id': key, 'name': event.get('name'), 'startedAt': now}
    entry['status'] = event.get('status') or entry.get('status', 'running')
    timing = event.get('timing')
    if isinstance(timing, dict):
        entry.update({name: timing[name] for name in ('spawn', 'work')
                      if isinstance(timing.get(name), (int, float))})
    if entry['status'] in TERMINAL:
        entry['endedAt'] = now


def _percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * fraction))]


def summary(ledger, turn_seconds=None):
    """Aggregate the ledger into the numbers a comparison needs."""
    durations = [entry['endedAt'] - entry['startedAt'] for entry in ledger.values() if 'endedAt' in entry]
    spawns = [entry['spawn'] for entry in ledger.values() if 'spawn' in entry]
    works = [entry['work'] for entry in ledger.values() if 'work' in entry]
    return {'calls': len(ledger), 'measured': len(durations),
            'turnSeconds': turn_seconds, 'callSeconds': round(sum(durations), 3),
            'spawnSeconds': round(sum(spawns), 3), 'workSeconds': round(sum(works), 3),
            'decomposed': len(spawns),
            'p50Seconds': _percentile(durations, 0.5), 'p90Seconds': _percentile(durations, 0.9)}


def _sanitize_audit(value, depth=0):
    if depth > 6:
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= _MAX_AUDIT_STRING else value[:_MAX_AUDIT_STRING - 1] + '…'
    if isinstance(value, (bytes, bytearray, memoryview)):
        return '[omitted bytes]'
    if isinstance(value, (list, tuple)):
        return [_sanitize_audit(item, depth + 1) for item in list(value)[:_MAX_AUDIT_ITEMS]]
    if isinstance(value, dict):
        return {str(key)[:_MAX_AUDIT_STRING]: _sanitize_audit(item, depth + 1)
                for key, item in list(value.items())[:_MAX_AUDIT_ITEMS]}
    return str(value)[:_MAX_AUDIT_STRING]


def _audit_size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))


def _bounded_audit(audit):
    if not isinstance(audit, dict):
        return {}
    sections = {}
    for key, value in audit.items():
        if key not in _AUDIT_SECTIONS or not isinstance(value, dict) or not value:
            continue
        sanitized = _sanitize_audit(value)
        if any(isinstance(value.get(item), list) and len(value[item]) > _MAX_AUDIT_ITEMS
               for item in _AUDIT_LIST_KEYS):
            sanitized['truncated'] = True
        sections[key] = sanitized
    if not sections:
        return {}
    for _ in range(128):
        if _audit_size(sections) <= AUDIT_MAX_BYTES:
            return sections
        options = []
        for section, payload in sections.items():
            for key in _AUDIT_LIST_KEYS:
                value = payload.get(key)
                if isinstance(value, list) and value:
                    options.append((len(value), _audit_size(value), section, key))
        if not options:
            break
        _, _, section, key = max(options)
        payload = sections[section]
        value = payload[key]
        payload[key] = value[:max(0, len(value) // 2)]
        payload['truncated'] = True
    return {}


def write(directory, turn_id, ledger, turn_seconds, *, details=None, audit=None):
    """Persist the turn's raw numbers, never at the cost of the turn itself."""
    bounded_audit = _bounded_audit(audit) if audit else {}
    if not ledger and not details and not bounded_audit:
        return None
    root = Path(directory)
    if not root.is_dir():
        return None
    runs_dir = root / 'agent-runs'
    timing_dir = runs_dir / 'timing'
    path = timing_dir / f'{turn_id}.json'
    try:
        measured = summary(ledger, turn_seconds)
        if details:
            measured.update(details)
        payload = {'summary': measured, 'calls': list(ledger.values())}
        if bounded_audit:
            payload.update(bounded_audit)
        runs_dir.mkdir(exist_ok=True)
        timing_dir.mkdir(exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
        return path
    except OSError:
        return None


def read(directory, turn_id):
    """Read one turn's stored measurement and audit without writing or locking."""
    raw_id = str(turn_id)
    if re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', raw_id) is None:
        return None
    name = f'{raw_id}.json'
    base = os.path.basename(name)
    root = Path(os.path.abspath(Path(directory) / 'agent-runs' / 'timing'))
    target = os.path.abspath(root / base)
    if base != name or not target.startswith(os.path.join(str(root), '')):
        return None
    path = Path(target)
    try:
        raw = path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _audit_text(value):
    return value if isinstance(value, str) else None


def _audit_flag(value):
    return value if isinstance(value, bool) else None


def _audit_count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _project_observation(item):
    if not isinstance(item, dict):
        return None
    status = _audit_text(item.get('status'))
    reason = _audit_text(item.get('reason'))
    if status is None and reason is None:
        return None
    projected = {'status': status or '', 'reason': reason or ''}
    asset_ref = item.get('assetRef') if isinstance(item.get('assetRef'), dict) else {}
    asset_id = _audit_text(asset_ref.get('assetId')) or _audit_text(item.get('assetId'))
    if asset_id is not None:
        projected['assetRef'] = {'assetId': asset_id}
    return projected


def _project_candidate(item):
    if not isinstance(item, dict):
        return None
    status = _audit_text(item.get('status'))
    if status is None:
        return None
    projected = {'status': status}
    asset_ref = item.get('assetRef') if isinstance(item.get('assetRef'), dict) else {}
    asset_id = _audit_text(item.get('assetId')) or _audit_text(asset_ref.get('assetId'))
    if asset_id is not None:
        projected['assetId'] = asset_id
    reason = _audit_text(item.get('reason'))
    if reason is not None:
        projected['reason'] = reason
    mime_type = _audit_text(item.get('mimeType'))
    if mime_type is not None:
        projected['mimeType'] = mime_type
    for key in ('bytes', 'width', 'height'):
        count = _audit_count(item.get(key))
        if count is not None:
            projected[key] = count
    return projected


def _project_capability(value):
    if not isinstance(value, dict):
        return None
    projected = {}
    reason = _audit_text(value.get('reason'))
    if reason is not None:
        projected['reason'] = reason
    for key in ('modelSupportsImage', 'runtimeSupportsImage', 'policyEnabled'):
        flag = _audit_flag(value.get(key))
        if flag is not None:
            projected[key] = flag
    return projected or None


def _project_memory(value):
    if not isinstance(value, dict):
        return None
    projected = {}
    mode = _audit_text(value.get('mode'))
    if mode is not None:
        projected['mode'] = mode
    envelope = value.get('envelope')
    if isinstance(envelope, dict):
        projected_envelope = {}
        version = _audit_text(envelope.get('version'))
        if version is not None:
            projected_envelope['version'] = version
        for key in ('bytes', 'dropped'):
            count = _audit_count(envelope.get(key))
            if count is not None:
                projected_envelope[key] = count
        injected = _audit_flag(envelope.get('injected'))
        if injected is not None:
            projected_envelope['injected'] = injected
        sections = envelope.get('sections')
        if isinstance(sections, list):
            projected_envelope['sections'] = [entry for entry in sections if isinstance(entry, str)]
        if projected_envelope:
            projected['envelope'] = projected_envelope
    capability = _project_capability(value.get('capability'))
    if capability is not None:
        projected['capability'] = capability
    for key in ('model', 'runtime', 'snapshotSource'):
        text = _audit_text(value.get(key))
        if text is not None:
            projected[key] = text
    fallback = value.get('fallback')
    if isinstance(fallback, dict):
        memory = _audit_text(fallback.get('memory'))
        if memory is not None:
            projected['fallback'] = {'memory': memory}
    cards = value.get('cards')
    card_count = _audit_count(value.get('cardCount'))
    if card_count is None and isinstance(cards, list):
        card_count = len(cards)
    if card_count is not None:
        projected['cardCount'] = card_count
    active = _audit_count(value.get('activeObservations'))
    if active is not None:
        projected['activeObservations'] = active
    counts = value.get('observationCounts')
    if isinstance(counts, dict):
        projected_counts = {}
        for key in ('accepted', 'rejected'):
            count = _audit_count(counts.get(key))
            if count is not None:
                projected_counts[key] = count
        if projected_counts:
            projected['observationCounts'] = projected_counts
    observations = value.get('observations')
    if isinstance(observations, list):
        projected['observations'] = [
            entry for entry in (_project_observation(item) for item in observations)
            if entry is not None
        ]
    for key in ('observationsTruncated', 'truncated'):
        flag = _audit_flag(value.get(key))
        if flag is not None:
            projected[key] = flag
    return projected or None


def _project_attachment(value):
    if not isinstance(value, dict):
        return None
    projected = {}
    enabled = _audit_flag(value.get('enabled'))
    if enabled is not None:
        projected['enabled'] = enabled
    reason = _audit_text(value.get('reason'))
    if reason is not None:
        projected['reason'] = reason
    for key in ('selectedCount', 'totalBytes', 'candidateCount'):
        count = _audit_count(value.get(key))
        if count is not None:
            projected[key] = count
    if 'candidateCount' not in projected and isinstance(value.get('candidates'), list):
        projected['candidateCount'] = len(value['candidates'])
    for key in ('candidates', 'omitted'):
        entries = value.get(key)
        if isinstance(entries, list):
            projected[key] = [
                entry for entry in (_project_candidate(item) for item in entries)
                if entry is not None
            ]
    truncated = _audit_flag(value.get('truncated'))
    if truncated is not None:
        projected['truncated'] = truncated
    return projected or None


def read_audit(directory, turn_id):
    stored = read(directory, turn_id)
    if stored is None:
        return {}
    projected = {}
    memory = _project_memory(stored.get('memory'))
    if memory is not None:
        projected['memory'] = memory
    attachment = _project_attachment(stored.get('attachment'))
    if attachment is not None:
        projected['attachment'] = attachment
    return _bounded_audit(projected)
