"""Subtitle evidence can fill a line, never choose a speaker or clock."""
import json

from PIL import Image
import pytest

from opendirector.integrations.character_replacement_prompt import compile_prompt
from opendirector.integrations.workshop_prompt_writer import h3_required_times, h3_sections
from opendirector.integrations.workshop_subtitles import caption_text, check_dialogue
from opendirector.media import character_workshop as media

LIMITS = dict(maxImages=6, imageBytes=200000, requestBytes=500000)
PEOPLE = [dict(label='A', sourceObjectId='one', targetImageNumbers=[1], anchors=[dict(inputTime=0)])]


def turn(start, end):
    return dict(start=start, end=end, sourceLabel='A', sourceObjectId='one')


@pytest.mark.parametrize('pair', [
    None, [], ['abc'], ['yes', 'no'], [1, 1], ['', ''], ['<Subject 2>'] * 2, ['x\nsummary:'] * 2,
    ['我曾发誓我要忘记她去爱一个活在眼前的人'] * 2, ['A: Hello'] * 2,
])
def test_reject_unreliable_captions(pair):
    assert caption_text(pair, .8) is None


@pytest.mark.anyio
async def test_read_captions_only_after_visual_verification(monkeypatch):
    monkeypatch.setattr(media, 'facts', lambda _: {})
    def strips(clip, info, windows):
        assert windows == [(0, .8), (2, 3), (4, 5)]
        return [Image.new('RGB', (160, 60)) for _ in windows]
    monkeypatch.setattr(media, 'subtitle_strips', strips)

    async def complete(request):
        assert sum(x['type'] == 'image_url' for x in request.messages[0]['content']) == 3
        return json.dumps({'1': ['我也不在意'] * 2, '2': ['hello'] * 2, '3': ['hello'] * 2})

    turns = [turn(.1, .75), turn(2, 3), turn(4, 5)]
    same, cues = await check_dialogue(None, [(0, .8), (1, 1.4), (2, 3), (4, 5)], turns, PEOPLE, complete, LIMITS)
    assert same == turns and cues[1]['status'] == 'preserve_source'
    assert cues[0]['subtitle'] == dict(language='Chinese', text='我也不在意')
    assert all('subtitle' not in c for c in cues[1:])
    for lang in ['zh', 'en']:
        objects = [dict(sourceObjectId='one', targetCharacterId='new', sourceDescription='At left',
                        targetDescription='Short hair', temporalObservations=[])]
        prompt = compile_prompt(objects, PEOPLE, start=0, end=6, seconds=6, h3=True, dialogue=cues,
                                language=lang, motion_onsets=[dict(time=.2, description='[A] moves.',
                                                                   holdStart=0, hold='Long still pose')])
        facts = h3_required_times(h3_sections(prompt)['detailed_description'])
        assert sum('<Subject 1> (S1)' in line and '<d>[Chinese] 我也不在意' in line for line in facts) == 1
        assert 'Long still pose' not in prompt and '0.200' in prompt


@pytest.mark.anyio
@pytest.mark.parametrize('long', [True, False])
async def test_doubtful_mouth_motion_checked_before_reading_text(monkeypatch, long):
    monkeypatch.setattr(media, 'facts', lambda _: {'times': [i / 10 for i in range(110)]})
    monkeypatch.setattr(media, 'render_frame_sheets', lambda clip, times, indices, *_:
                        [(b'pixels', [times[i] for i in indices])])
    monkeypatch.setattr(media, 'subtitle_strips', lambda *_: [Image.new('RGB', (160, 60))])

    async def complete(request):
        if 'Transcribe' in request.messages[0]['content'][0]['text']:
            assert not long
            return 'invalid JSON'
        return json.dumps(dict(visibleSpeech=[] if long else [
            dict(sourceLabel='A', startSeconds=.1, endSeconds=.9, frameTimes=[.1, .4, .7, .9])]))

    turns, cues = await check_dialogue(None, [(0, 10 if long else 1)],
                                      [turn(2, 5) if long else turn(.2, .5)], PEOPLE, complete, LIMITS)
    if long:
        assert turns == [] and cues[0]['status'] == 'preserve_source'
    else:
        assert turns[0]['start'] == .1 and cues[0]['status'] == 'onscreen'
        assert 'subtitle' not in cues[0]


def test_subtitle_regions_sample_two_distinct_frames_inside_each_turn(monkeypatch):
    def decode(*args, **kwargs):
        graph = args[args.index('-vf') + 1]
        assert "select='eq(n,2)+eq(n,5)'" in graph
        return bytes(20 * 4 * 3) + bytes([255]) * (20 * 4 * 3)
    monkeypatch.setattr(media, 'ffmpeg', decode)
    info = dict(width=20, height=20, times=[i / 10 for i in range(10)])
    band, = media.subtitle_strips(None, info, [(.1, .7)])
    assert band.getpixel((0, 0)) == (0, 0, 0)
    assert band.getpixel((0, 7)) == (255, 255, 255)


@pytest.mark.parametrize('language,listener', [
    ('en', 'keep <Subject {}> silent whenever visible'),
    ('zh', '若 <Subject {}> 在画面中可见，保持原片的无声听者反应'),
])
def test_captioned_turns_keep_the_other_person_silent_across_a_cut(language, listener):
    people = [*PEOPLE, dict(label='B', sourceObjectId='two', targetImageNumbers=[2], anchors=[dict(inputTime=0)])]
    objects = [dict(sourceObjectId=p['sourceObjectId'], targetCharacterId=p['label'],
                    sourceDescription=side, targetDescription=hair)
               for p, side, hair in zip(people, ['left', 'right'], ['black hair', 'grey hair'], strict=True)]
    turns = [dict(start=i, end=i+1, sourceObjectId=p['sourceObjectId'], status='onscreen',
                  subtitle=dict(language='English', text=text))
             for i, (p, text) in enumerate(zip(people, ['Good night.', 'See you.'], strict=True))]
    prompt = compile_prompt(objects, people, start=0, end=2, seconds=2, h3=True, scope='head', language=language,
                            dialogue=turns, shot_cuts=[dict(time=1, description='[B] in close-up, [A] off screen.')])
    facts = h3_required_times(h3_sections(prompt)['detailed_description'])
    first, cut, second = facts
    assert '<Subject 2> in close-up, <Subject 1> off screen.' in cut
    for number, line, cue in zip([1, 2], [first, second], turns, strict=True):
        assert f'<Subject {number}> (S{number})' in line
        assert listener.format(3-number) in line and listener.format(number) not in line
        assert line.endswith('<d>[English] ' + cue['subtitle']['text'])
    assert prompt.count('<d>') == 2
