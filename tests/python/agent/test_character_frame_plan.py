import json
import runpy
import subprocess
import sys

import pytest

from opendirector.installation import builtin_skills

ROOT = builtin_skills() / 'character-replacement'
SCRIPT = ROOT / 'scripts' / 'validate_frame_plan.py'
EXAMPLE = ROOT / 'examples' / 'case03-frame-plan.json'
validate_plan = runpy.run_path(str(SCRIPT))['validate_plan']


@pytest.fixture
def plan():
    return json.loads(EXAMPLE.read_text(encoding='utf-8'))


def test_reverse_and_forward_guides_from_later_anchor(tmp_path):
    result = subprocess.run([sys.executable, str(SCRIPT), str(EXAMPLE)], cwd=tmp_path,
                            capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == {'totalFrames': 648, 'intervals': 5}


@pytest.mark.parametrize('change,match', [
    (dict(source=[81, 180]), 'expected 80'),
    (dict(source=[79, 180]), 'expected 80'),
    (dict(keep=[17, 117]), 'keep'),
    (dict(keep=[True, 118]), 'integer'),
    (dict(segment='missing'), 'known generated'),
])
def test_reject_bad_delivery(plan, change, match):
    plan['timeline'][1].update(change)
    with pytest.raises(ValueError, match=match):
        validate_plan(plan)


@pytest.mark.parametrize('change,match', [
    (dict(id='B'), 'Duplicate'),
    (dict(rawFrames=83), 'rawFrames'),
    (dict(reverseLimit=124), 'reverseLimit'),
    (dict(guide=dict(segment='Z', frames=[0, 1])), 'existing guide'),
    (dict(guide=dict(segment='B', frames=[0, 124])), 'distinct guide'),
    (dict(guide=dict(segment='B', frames=[0, 0])), 'distinct guide'),
])
def test_reject_bad_windows(plan, change, match):
    plan['segments'][0].update(change)
    with pytest.raises(ValueError, match=match):
        validate_plan(plan)


def test_dependency_cycle(plan):
    plan['segments'][1]['guide'] = dict(segment='A', frames=[0, 21])
    with pytest.raises(ValueError, match='cycle'):
        validate_plan(plan)


def test_source_only_compares_coverage_and_allows_split_keeps(plan):
    plan['sourceOnly'] = [[181, 190]]
    plan['timeline'][2:3] = [
        dict(source=[180, 181], owner='generated', segment='C', keep=[22, 23]),
        dict(source=[181, 186], owner='source'),
        dict(source=[186, 190], owner='source'),
        dict(source=[190, 308], owner='generated', segment='C', keep=[32, 150]),
    ]
    assert validate_plan(plan) == (648, 8)
    plan['sourceOnly'][0][1] += 1
    with pytest.raises(ValueError, match='sourceOnly'):
        validate_plan(plan)


def test_case03_builds_commands_without_rewriting_the_inspected_plan(plan):
    from uuid import uuid4

    from opendirector.domain.creation.commands import parse_command

    build = runpy.run_path(str(SCRIPT.with_name('build_canvas_batch.py')))['build']
    assets = []

    def asset(kind, frames=648):
        identity = str(uuid4())
        assets.append(dict(id=identity, kind=kind, name=identity, revision=1, fingerprint='sha256:' + 'a' * 64,
                           metadata=dict(frameRate=24, durationSeconds=frames / 24)))
        return identity

    snapshot = dict(project=dict(id=str(uuid4())), assets=assets, canvasItems=[])
    sources = {row['id']: asset('video', row['source'][1] - row['source'][0]) for row in plan['segments']}
    inputs = dict(sources=sources, modelConfigId=str(uuid4()), seed=0, portraits=[asset('image') for _ in range(5)],
                  master=asset('video'), soundtrack=asset('audio'), locale='en-US')
    prompts = dict.fromkeys(sources, 'Keep the shot.')
    files = build(snapshot, plan, prompts, inputs)
    publication = parse_command(files['publish.json']).payload
    assert publication.plan.frameCount == 648
    assert [str(i) for i in publication.plan.execution_order()] == [files['identities.json']['items'][k] for k in 'BACDE']
    assert [clip.reverse for clip in publication.assembly.clips] == [True, True, False, False, False]
    inspection = dict(shots=[dict(source=[0, 80], selectedTracks=['one']),
                             dict(source=[80, 648], selectedTracks=['one', 'two'])])
    build(snapshot, plan, prompts, inputs, inspection=inspection)
    inspection['shots'][0]['source'][1] = inspection['shots'][1]['source'][0] = 81
    with pytest.raises(ValueError, match='81'):
        build(snapshot, plan, prompts, inputs, inspection=inspection)


@pytest.mark.parametrize('field', ['delivery', 'shot', 'portraits'])
def test_canvas_requires_complete_windows(plan, field):
    (plan if field == 'delivery' else plan['segments'][0]).pop(field)
    with pytest.raises(ValueError, match=field):
        validate_plan(plan, canvas=True)


def test_inspection_preserves_cut_and_untouched_ranges(plan):
    shot = dict(source=[0, 648], selectedTracks=[])
    with pytest.raises(ValueError, match='sourceOnly'):
        validate_plan(plan, canvas=True, inspection=dict(shots=[shot]))
    with pytest.raises(ValueError, match='81'):
        validate_plan(plan, canvas=True, inspection=dict(shots=[
            dict(source=[0, 81], selectedTracks=['left']),
            dict(source=[81, 648], selectedTracks=['left'], requiredTimelineCut=True)]))


def test_canvas_rejects_cross_shot_donor(plan):
    plan['segments'][0]['shot'] = 'other'
    with pytest.raises(ValueError, match='same shot'):
        validate_plan(plan, canvas=True)


def test_canvas_rejects_fractional_fps_type(plan):
    plan['delivery']['fps'] = 24.0
    with pytest.raises(ValueError, match='fps'):
        validate_plan(plan, canvas=True)
