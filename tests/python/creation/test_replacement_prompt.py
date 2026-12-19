import runpy
from uuid import uuid4

import pytest

from opendirector.installation import builtin_skills


pytestmark = pytest.mark.cpu
build = runpy.run_path(str(builtin_skills() / 'character-replacement/scripts/build_canvas_batch.py'))['build']


@pytest.fixture
def case():
    assets = []

    def asset(kind):
        identity = str(uuid4())
        assets.append(dict(id=identity, kind=kind, name=identity, fingerprint='sha256:' + 'b' * 64,
                           revision=1, metadata=dict(frameRate=24, durationSeconds=107 / 24)))
        return identity

    snapshot = dict(project=dict(id=str(uuid4())), canvasItems=[], assets=assets)
    inputs = dict(seed=0, locale='en-US', modelConfigId=str(uuid4()), master=asset('video'),
                  sources=dict(A=asset('video')), portraits=[asset('image'), asset('image')], soundtrack=asset('audio'))
    plan = dict(totalFrames=107, delivery=dict(width=1344, height=768, fps=24), sourceOnly=[],
                segments=[dict(id='A', source=[0, 107], rawFrames=107, portraits=[2, 1], shot='room')],
                timeline=[dict(owner='generated', source=[0, 107], keep=[0, 107], segment='A')])
    prompt = dict(people=[
        dict(source='left performer', portrait=inputs['portraits'][1], appearance='dark curls'),
        dict(source='right performer', portrait=inputs['portraits'][0], appearance='silver hair and glasses')],
        shots=[dict(visible=[1, 2], framing='low two-shot', background='bookcase', action='both wave', speaker=1),
               dict(visible=[2], framing='right close-up', background='window', action='looks left')])
    return snapshot, plan, dict(A=prompt), inputs


def test_shot_bindings_follow_local_picture_order(case):
    operations = build(*case)['batch.json']['payload']['operations']
    spec, = [op['payload']['spec'] for op in operations if op['type'] == 'generationSpec.create']
    prompt = spec['prompt']
    assert '<Subject 3>' in prompt and '<Subject 4>' in prompt
    assert prompt.count('Only <Subject 1> speaks') == 2
    assert 'keeps their mouth still' in prompt
    last = prompt.split('[Shot 2]')[1].split('overall_soundscape:')[0]
    assert '<Subject 4> as <Subject 2>' in last and 'silver hair and glasses' in last
    assert 'Off-screen: <Subject 3>' in last and 'right close-up' in last and 'window' in last
    pictures = [op['payload']['reference']['source']['assetId'] for op in operations if op['type'] == 'reference.add']
    assert pictures[1:] == case[3]['portraits'][::-1]


def test_reject_missing_slot_in_saved_text(case):
    case[2]['A'] = 'Use <Picture 3>.'
    with pytest.raises(ValueError, match='Picture'):
        build(*case)


def test_reject_reordered_picture_ids(case):
    case[1]['segments'][0]['portraits'] = [1, 2]
    with pytest.raises(ValueError, match='portrait'):
        build(*case)


def test_reject_offscreen_speaker(case):
    case[2]['A']['shots'][1]['speaker'] = 1
    with pytest.raises(ValueError, match='speaker'):
        build(*case)


def test_explicit_plain_prompt_is_preserved(case):
    case[2]['A'] = '  Keep <Picture 2> in the right close-up.  '
    operations = build(*case)['batch.json']['payload']['operations']
    spec, = [op['payload']['spec'] for op in operations if op['type'] == 'generationSpec.create']
    assert spec['prompt'] == case[2]['A']
