"""Protect critical coverage and reject incomplete/misclassified inventories."""
import copy
import importlib.util
from pathlib import Path

import pytest


pytestmark = [pytest.mark.cpu, pytest.mark.ready]
spec = importlib.util.spec_from_file_location('layer_audit',
    Path(__file__).resolve().parents[3] / 'scripts/ci/check_test_layers.py')
audit_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit_module)


@pytest.fixture
def evidence():
    profile = {
        'schema_version': 1, 'collection_complete': True, 'collected_count': 2,
        'deselected_count': 0,
        'metadata': {'paths': ['tests'], 'selection': '', 'keyword': ''},
        'complete': True, 'exit_status': 0,
        'tests': [
            {'nodeid': 'tests/test_sample.py::test_core[one]', 'explicit_layers': [],
             'effective_layer': 'ready', 'migration_default': True, 'outcome': 'passed'},
            {'nodeid': 'tests/test_sample.py::test_matrix', 'explicit_layers': ['merge'],
             'effective_layer': 'merge', 'migration_default': False, 'outcome': 'passed'},
        ],
    }
    contract = {'schema_version': 1, 'capabilities': [{
        'id': 'core', 'labels': {'zh-CN': '核心', 'en-US': 'Core'},
        'tests': ['tests/test_sample.py::test_core'],
    }], 'browser_gate': ['export.mjs']}
    manifest = {'scripts': [{'file': 'export.mjs', 'lanes': ['gate']}]}
    return profile, contract, manifest


def test_unmarked_representative_and_complete_partition(evidence):
    result = audit_module.audit(*evidence, require_executed=True)
    assert result['layers'] == {'ready': 1, 'merge': 1}
    assert result['representative_cases'] == 1
    assert result['representative_outcomes'] == {'passed': 1}


@pytest.mark.parametrize('field,value', [
    ('paths', ['tests/test_sample.py']), ('selection', 'ready'), ('keyword', 'core'),
    ('ignore', ['tests/test_other.py']), ('ignore_glob', ['tests/test_media*']),
])
def test_partial_scope_cannot_claim_full_coverage(evidence, field, value):
    evidence[0]['metadata'][field] = value
    with pytest.raises(ValueError, match='unfiltered'):
        audit_module.audit(*evidence)


def test_missing_representative_is_rejected(evidence):
    evidence[0]['tests'][0]['nodeid'] = 'tests/test_sample.py::test_other'
    with pytest.raises(ValueError, match='Missing PR representative'):
        audit_module.audit(*evidence)


def test_representative_cannot_be_moved_to_merge(evidence):
    evidence[0]['tests'][0].update(explicit_layers=['merge'], effective_layer='merge', migration_default=False)
    with pytest.raises(ValueError, match='moved out of ready'):
        audit_module.audit(*evidence)


def test_overlapping_layers_are_rejected(evidence):
    evidence[0]['tests'][0]['explicit_layers'] = ['ready', 'merge']
    with pytest.raises(ValueError, match='Conflicting'):
        audit_module.audit(*evidence)


def test_duplicate_ids_cannot_hide_a_missing_case(evidence):
    evidence[0]['tests'][1] = copy.deepcopy(evidence[0]['tests'][0])
    with pytest.raises(ValueError, match='Duplicate'):
        audit_module.audit(*evidence)


def test_incomplete_collection_is_rejected(evidence):
    evidence[0]['collection_complete'] = False
    with pytest.raises(ValueError, match='complete'):
        audit_module.audit(*evidence)


def test_missing_collected_case_is_rejected(evidence):
    evidence[0]['collected_count'] += 1
    with pytest.raises(ValueError, match='missing collected'):
        audit_module.audit(*evidence)


def test_deselection_cannot_hide_nonrepresentative_tests(evidence):
    evidence[0]['deselected_count'] = 1
    with pytest.raises(ValueError, match='unfiltered'):
        audit_module.audit(*evidence)


def test_export_cannot_be_removed_from_browser_gate(evidence):
    evidence[2]['scripts'][0]['lanes'] = ['extended']
    with pytest.raises(ValueError, match='browser gate'):
        audit_module.audit(*evidence)


def test_skipped_representative_is_not_execution_evidence(evidence):
    evidence[0]['tests'][0]['outcome'] = 'skipped'
    assert audit_module.audit(*evidence)['representative_outcomes'] == {'skipped': 1}
    with pytest.raises(ValueError, match='execution'):
        audit_module.audit(*evidence, require_executed=True)


def test_cpu_inventory_requires_matching_hardware_evidence(evidence):
    profile = evidence[0]
    profile['metadata']['selection'] = 'cpu'
    for case in profile['tests']:
        case['hardware'] = ['cpu']
    assert audit_module.audit(*evidence)['tests'] == 2
    profile['tests'][1]['hardware'] = ['cuda']
    with pytest.raises(ValueError, match='non-CPU hardware'):
        audit_module.audit(*evidence)


def test_cpu_filter_cannot_hide_accelerator_cases_from_full_audit(evidence):
    evidence[0]['metadata']['selection'] = 'cpu'
    evidence[0]['deselected_count'] = 1
    with pytest.raises(ValueError, match='unfiltered'):
        audit_module.audit(*evidence)


def test_shard_coverage_checks_collected_and_discovered_modules(evidence):
    inventory, _, _ = evidence
    manifest = {'schema_version': 1, 'shards': {'core': ['tests/test_sample.py']}}
    assert audit_module.check_shard_coverage(
        inventory, manifest, test_files=['tests/test_sample.py'],
    ) == {'core': 1}

    with pytest.raises(ValueError, match='missing=.*test_unassigned.py'):
        audit_module.check_shard_coverage(
            inventory, manifest, test_files=['tests/test_sample.py', 'tests/test_unassigned.py'],
        )

    inventory['tests'].append({'nodeid': 'tests/nested/test_unassigned.py::test_nested'})
    with pytest.raises(ValueError, match='missing=.*nested/test_unassigned.py'):
        audit_module.check_shard_coverage(
            inventory, manifest, test_files=['tests/test_sample.py'],
        )


def test_shard_coverage_rejects_overlapping_assignments(evidence):
    manifest = {
        'schema_version': 1,
        'shards': {'core': ['tests/test_sample.py'], 'media': ['tests/test_sample.py']},
    }
    with pytest.raises(ValueError, match='listed in multiple shards'):
        audit_module.check_shard_coverage(
            evidence[0], manifest, test_files=['tests/test_sample.py'],
        )


def test_default_shard_automatically_absorbs_new_test_modules(evidence):
    manifest = {
        'schema_version': 1,
        'default_shard': 'core',
        'shards': {'core': [], 'media': ['tests/test_media.py']},
    }
    assert audit_module.check_shard_coverage(
        evidence[0], manifest,
        test_files=['tests/test_sample.py', 'tests/test_media.py', 'tests/test_new_feature.py'],
    ) == {'core': 2, 'media': 1}


def test_shard_execution_checks_only_its_own_representatives(evidence):
    profile, contract, _ = evidence
    paths = ['tests/test_sample.py']
    profile['metadata'].update(paths=paths, selection='cpu')
    contract['capabilities'][0]['tests'].append('tests/test_other_shard.py::test_other')
    assert audit_module.verify_shard(profile, contract, paths) == {'representative_cases': 1}

    profile['tests'][0]['outcome'] = 'skipped'
    with pytest.raises(ValueError, match='representatives did not pass.*test_core'):
        audit_module.verify_shard(profile, contract, paths)

    profile['tests'].pop(0)
    with pytest.raises(ValueError, match='Missing PR representative.*test_core'):
        audit_module.verify_shard(profile, contract, paths)


def test_default_shard_rejects_missing_explicit_module():
    shards_manifest = {
        'schema_version': 1,
        'default_shard': 'core',
        'shards': {'core': [], 'media': ['tests/test_deleted.py']},
    }
    with pytest.raises(ValueError, match='missing test files'):
        audit_module.load_shards_manifest(shards_manifest, test_files=['tests/test_core.py'])


def test_repo_python_shards_manifest_covers_every_test_module_once():
    import json
    root = Path(__file__).resolve().parents[3]
    manifest = json.loads((root / 'scripts/ci/python_shards.json').read_text(encoding='utf-8'))
    assert manifest['default_shard'] == 'core'
    on_disk = audit_module.discover_test_files(root)
    shards = audit_module.load_shards_manifest(manifest, test_files=on_disk)
    listed = {path for files in shards.values() for path in files}
    assert listed == set(on_disk)
