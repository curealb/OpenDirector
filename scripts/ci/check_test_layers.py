"""Audit a full pytest inventory and protect critical PR representatives."""
import argparse
from collections import Counter
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
LAYERS = {'ready', 'merge', 'nightly'}


def discover_test_files(root=ROOT):
    tests_dir = Path(root) / 'tests'
    return sorted(
        path.relative_to(Path(root)).as_posix()
        for path in tests_dir.rglob('test_*.py')
    )


def load_shards_manifest(manifest, *, test_files=None):
    if manifest.get('schema_version') != 1 or not isinstance(manifest.get('shards'), dict) or not manifest['shards']:
        raise ValueError('Unsupported or empty Python shards manifest')
    default_shard = manifest.get('default_shard')
    if default_shard is not None and (not isinstance(default_shard, str) or default_shard not in manifest['shards']):
        raise ValueError('Invalid default shard: ' + str(default_shard))
    shards = {}
    seen = set()
    for name, files in manifest['shards'].items():
        if not isinstance(name, str) or not name or not isinstance(files, list):
            raise ValueError('Invalid shard entry: ' + str(name))
        if not files and name != default_shard:
            raise ValueError('Invalid shard entry: ' + str(name))
        if any(not isinstance(path, str) or not path.startswith('tests/') for path in files):
            raise ValueError('Invalid test path in shard: ' + name)
        if len(files) != len(set(files)):
            raise ValueError('Duplicate test path in shard: ' + name)
        overlap = seen.intersection(files)
        if overlap:
            raise ValueError('Test path listed in multiple shards: ' + ', '.join(sorted(overlap)))
        seen.update(files)
        shards[name] = list(files)
    if default_shard is not None:
        discovered = sorted(set(discover_test_files() if test_files is None else test_files))
        missing = sorted(seen - set(discovered))
        if missing:
            raise ValueError('Shard manifest references missing test files: ' + ', '.join(missing[:5]))
        remainder = [path for path in discovered if path not in seen]
        shards[default_shard] = sorted(set(shards[default_shard]).union(remainder))
        if not shards[default_shard]:
            raise ValueError('Default shard resolved to no test files: ' + default_shard)
    return shards


def representative_cases(cases, contract, *, modules=None):
    representatives = set()
    capabilities = set()
    for capability in contract['capabilities']:
        if (capability['id'] in capabilities or not capability['tests']
                or set(capability['labels']) != {'zh-CN', 'en-US'}):
            raise ValueError('Invalid or duplicate capability contract')
        capabilities.add(capability['id'])
        for selector in capability['tests']:
            if modules is not None and selector.split('::', 1)[0] not in modules:
                continue
            matched = [case for case in cases if case['nodeid'] == selector
                       or case['nodeid'].startswith(selector + '[')
                       or (selector.endswith('.py') and case['nodeid'].startswith(selector + '::'))]
            if not matched:
                raise ValueError('Missing PR representative: ' + selector)
            for case in matched:
                if case['effective_layer'] != 'ready':
                    raise ValueError('PR representative moved out of ready: ' + case['nodeid'])
                representatives.add(case['nodeid'])
    return representatives


def audit(profile, contract, manifest, *, require_executed=False):
    if profile.get('schema_version') != 1 or contract.get('schema_version') != 1:
        raise ValueError('Unsupported evidence or contract schema')
    scope = profile['metadata']
    if (not profile.get('collection_complete') or scope.get('paths') != ['tests']
            or scope.get('selection') not in ('', 'cpu') or scope.get('keyword') or profile['deselected_count']
            or scope.get('ignore') or scope.get('ignore_glob')):
        raise ValueError('A complete, unfiltered tests/ inventory is required')
    cases = profile['tests']
    ids = [case['nodeid'] for case in cases]
    if len(ids) != len(set(ids)) or len(ids) != profile['collected_count']:
        raise ValueError('Duplicate or missing collected test identities')
    for case in cases:
        if scope.get('selection') == 'cpu' and case.get('hardware') != ['cpu']:
            raise ValueError('CPU inventory contains missing or non-CPU hardware: ' + case['nodeid'])
        layers = case['explicit_layers']
        if len(layers) > 1 or not set(layers) <= LAYERS:
            raise ValueError('Conflicting or unknown CI layer: ' + case['nodeid'])
        expected = layers[0] if layers else 'ready'
        if case['effective_layer'] != expected or case['migration_default'] != (not layers):
            raise ValueError('Unmarked/layer accounting mismatch: ' + case['nodeid'])
    representatives = representative_cases(cases, contract)
    browser = {entry['file']: entry for entry in manifest['scripts']}
    for filename in contract['browser_gate']:
        if filename not in browser or 'gate' not in browser[filename]['lanes']:
            raise ValueError('Missing browser gate representative: ' + filename)
    outcomes = Counter(case.get('outcome', 'not_run') for case in cases
                       if case['nodeid'] in representatives)
    if require_executed and (not profile.get('complete') or profile.get('exit_status') != 0
                             or set(outcomes) != {'passed'}):
        raise ValueError('PR representative execution is missing, skipped or failed')
    return {
        'tests': len(cases), 'layers': dict(Counter(case['effective_layer'] for case in cases)),
        'unmarked': sum(case['migration_default'] for case in cases),
        'capabilities': len(contract['capabilities']), 'representative_cases': len(representatives),
        'representative_outcomes': dict(outcomes),
        'browser_gate': len(contract['browser_gate']),
    }


def check_shard_coverage(inventory, shards_manifest, *, test_files=None):
    test_files = discover_test_files() if test_files is None else test_files
    shards = load_shards_manifest(shards_manifest, test_files=test_files)
    assigned = {path for files in shards.values() for path in files}
    collected = {case['nodeid'].split('::', 1)[0] for case in inventory['tests']}
    missing = (set(test_files) | collected) - assigned
    extra = assigned - set(test_files)
    if missing or extra:
        raise ValueError(f'Shard paths do not match test inventory: missing={sorted(missing)}, extra={sorted(extra)}')
    return {name: len(files) for name, files in shards.items()}


def verify_shard(profile, contract, files):
    scope = profile['metadata']
    if (profile.get('schema_version') != 1 or scope.get('paths') != files
            or scope.get('selection') != 'cpu' or scope.get('keyword')
            or profile['deselected_count'] or scope.get('ignore') or scope.get('ignore_glob')
            or not profile.get('collection_complete') or not profile.get('complete')
            or profile.get('exit_status') != 0):
        raise ValueError('A completed full CPU shard run is required')
    cases = profile['tests']
    representatives = representative_cases(cases, contract, modules=set(files))
    failed = sorted(case['nodeid'] for case in cases
                    if case['nodeid'] in representatives and case.get('outcome') != 'passed')
    if failed:
        raise ValueError('Shard representatives did not pass: ' + ', '.join(failed))
    return {'representative_cases': len(representatives)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', type=Path)
    parser.add_argument('--shards-manifest', type=Path, default=ROOT / 'scripts/ci/python_shards.json')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--list-shard')
    mode.add_argument('--check-shards', action='store_true')
    mode.add_argument('--verify-shard')
    parser.add_argument('--require-executed', action='store_true')
    parser.add_argument('--contract', type=Path, default=ROOT / 'tests/ci_ready_contract.json')
    parser.add_argument('--browser-manifest', type=Path, default=ROOT / 'tests/browser/manifest.json')
    args = parser.parse_args()
    try:
        shard_name = args.list_shard or args.verify_shard
        if shard_name:
            shards = load_shards_manifest(json.loads(args.shards_manifest.read_text(encoding='utf-8')))
            if shard_name not in shards:
                raise ValueError('Unknown shard: ' + shard_name)
            if args.list_shard:
                print('\n'.join(shards[shard_name]))
                return
        if not args.profile:
            raise ValueError('--profile is required')
        profile = json.loads(args.profile.read_text(encoding='utf-8'))
        contract = json.loads(args.contract.read_text(encoding='utf-8'))
        if args.verify_shard:
            result = verify_shard(profile, contract, shards[shard_name])
        else:
            browser_manifest = json.loads(args.browser_manifest.read_text(encoding='utf-8'))
            result = audit(profile, contract, browser_manifest, require_executed=args.require_executed)
            if args.check_shards:
                shards_manifest = json.loads(args.shards_manifest.read_text(encoding='utf-8'))
                result['shards'] = check_shard_coverage(profile, shards_manifest)
    except (ValueError, KeyError, TypeError, OSError) as error:
        raise SystemExit('Layer audit failed / 分层核对失败: ' + str(error)) from None
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
