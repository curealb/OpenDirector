"""Audit a full pytest inventory and protect critical PR representatives."""
import argparse
from collections import Counter
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
LAYERS = {'ready', 'merge', 'nightly'}


def discover_test_files(root=ROOT):
    return sorted(f'tests/{path.name}' for path in (Path(root) / 'tests').glob('test_*.py'))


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
    representatives = set()
    capabilities = set()
    for capability in contract['capabilities']:
        if (capability['id'] in capabilities or not capability['tests']
                or set(capability['labels']) != {'zh-CN', 'en-US'}):
            raise ValueError('Invalid or duplicate capability contract')
        capabilities.add(capability['id'])
        for selector in capability['tests']:
            matched = [case for case in cases if case['nodeid'] == selector
                       or case['nodeid'].startswith(selector + '[')
                       or (selector.endswith('.py') and case['nodeid'].startswith(selector + '::'))]
            if not matched:
                raise ValueError('Missing PR representative: ' + selector)
            for case in matched:
                if case['effective_layer'] != 'ready':
                    raise ValueError('PR representative moved out of ready: ' + case['nodeid'])
                representatives.add(case['nodeid'])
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
        'capabilities': len(capabilities), 'representative_cases': len(representatives),
        'representative_outcomes': dict(outcomes),
        'browser_gate': len(contract['browser_gate']),
    }


def audit_shards(
    inventory, shard_profiles, shards_manifest, contract, manifest,
    *, require_executed=False, test_files=None,
):
    audit(inventory, contract, manifest, require_executed=False)
    shards = load_shards_manifest(shards_manifest, test_files=test_files)
    if len(shard_profiles) != len(shards):
        raise ValueError(f'Expected {len(shards)} shard profiles, got {len(shard_profiles)}')
    expected_selection = inventory['metadata'].get('selection', '')
    paths_to_shard = {tuple(files): name for name, files in shards.items()}
    matched_shards = set()
    shard_outcomes = {}
    shard_counts = {}
    for shard_profile in shard_profiles:
        if shard_profile.get('schema_version') != 1:
            raise ValueError('Unsupported shard evidence schema')
        scope = shard_profile['metadata']
        shard_paths = tuple(scope.get('paths') or [])
        shard_name = paths_to_shard.get(shard_paths)
        if shard_name is None or shard_name in matched_shards:
            raise ValueError('Unexpected or duplicate shard profile paths')
        if (not shard_profile.get('collection_complete') or scope.get('selection') != expected_selection
                or scope.get('keyword') or shard_profile['deselected_count']
                or scope.get('ignore') or scope.get('ignore_glob')):
            raise ValueError('Incomplete or filtered shard profile: ' + shard_name)
        if require_executed and (not shard_profile.get('complete') or shard_profile.get('exit_status') != 0):
            raise ValueError('Shard execution did not complete cleanly: ' + shard_name)
        cases = shard_profile['tests']
        if len(cases) != shard_profile['collected_count']:
            raise ValueError('Missing collected test identities in shard: ' + shard_name)
        for case in cases:
            nodeid = case['nodeid']
            if nodeid in shard_outcomes:
                raise ValueError('Duplicate test identity across shards: ' + nodeid)
            shard_outcomes[nodeid] = case.get('outcome', 'not_run')
        matched_shards.add(shard_name)
        shard_counts[shard_name] = len(cases)
    if matched_shards != set(shards):
        raise ValueError('Missing shard profiles: ' + ', '.join(sorted(set(shards) - matched_shards)))
    inventory_ids = {case['nodeid'] for case in inventory['tests']}
    shard_ids = set(shard_outcomes)
    if inventory_ids != shard_ids:
        missing = sorted(inventory_ids - shard_ids)
        extra = sorted(shard_ids - inventory_ids)
        detail = []
        if missing:
            detail.append('missing=' + ', '.join(missing[:5]))
        if extra:
            detail.append('extra=' + ', '.join(extra[:5]))
        raise ValueError('Shard coverage does not match full inventory: ' + '; '.join(detail))
    merged = {
        **inventory,
        'complete': all(bool(p.get('complete')) for p in shard_profiles),
        'exit_status': 0 if all(p.get('exit_status') == 0 for p in shard_profiles) else 1,
        'tests': [{**case, 'outcome': shard_outcomes[case['nodeid']]} for case in inventory['tests']],
    }
    result = audit(merged, contract, manifest, require_executed=require_executed)
    result['shards'] = shard_counts
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', type=Path)
    parser.add_argument('--shard-profiles', type=Path, nargs='+')
    parser.add_argument('--shards-manifest', type=Path, default=ROOT / 'scripts/ci/python_shards.json')
    parser.add_argument('--list-shard', type=str)
    parser.add_argument('--require-executed', action='store_true')
    parser.add_argument('--contract', type=Path, default=ROOT / 'tests/ci_ready_contract.json')
    parser.add_argument('--browser-manifest', type=Path, default=ROOT / 'tests/browser/manifest.json')
    args = parser.parse_args()
    try:
        if args.list_shard:
            shards = load_shards_manifest(json.loads(args.shards_manifest.read_text(encoding='utf-8')))
            if args.list_shard not in shards:
                raise ValueError('Unknown shard: ' + args.list_shard)
            print('\n'.join(shards[args.list_shard]))
            return
        if not args.profile:
            raise ValueError('--profile is required')
        inventory = json.loads(args.profile.read_text(encoding='utf-8'))
        contract = json.loads(args.contract.read_text(encoding='utf-8'))
        browser_manifest = json.loads(args.browser_manifest.read_text(encoding='utf-8'))
        if args.shard_profiles:
            shard_profiles = [json.loads(path.read_text(encoding='utf-8')) for path in args.shard_profiles]
            shards_manifest = json.loads(args.shards_manifest.read_text(encoding='utf-8'))
            result = audit_shards(
                inventory, shard_profiles, shards_manifest, contract, browser_manifest,
                require_executed=args.require_executed,
            )
        else:
            result = audit(inventory, contract, browser_manifest, require_executed=args.require_executed)
    except (ValueError, KeyError, TypeError, OSError) as error:
        raise SystemExit('Layer audit failed / 分层核对失败: ' + str(error)) from None
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
