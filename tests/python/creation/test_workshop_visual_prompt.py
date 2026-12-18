"""Visual authoring must preserve the workshop's verified H3 instructions."""
import json
from types import SimpleNamespace

import pytest

from opendirector.integrations.character_replacement_prompt import compile_prompt
from opendirector.integrations.workshop_prompt_writer import InvalidWorkshopDirections, h3_sections
from opendirector.integrations.workshop_visual_prompt import VisualReviewConflict, direct_h3, render_visual


def source(language='en', *, rules='Keep the door red.', **options):
    mappings = [dict(sourceObjectId='A', label='A', targetImageNumbers=[1], anchors=[dict(inputTime=1)])]
    objects = [dict(sourceObjectId='A', targetCharacterId='target', sourceDescription='Person by the door',
                    targetDescription='Short-haired person', temporalObservations=[],
                    visibilityTransition='Head reappears as the door swings open.')]
    return compile_prompt(objects, mappings, start=0, end=6, seconds=6, h3=True, language=language, scope='head',
                          rules=rules, **options,
                          motion_onsets=[dict(time=4, description='[A] releases the latch.', kind='handoff')],
                          shot_cuts=[dict(time=5, description='[A] hides behind the door.')])


@pytest.mark.parametrize('diffuse', [False, True])
@pytest.mark.parametrize('language,coverage,reveal,obsolete', [
    ('zh', '垂到颈部、肩背或衣物上的发束', '补全露出的原颈部、衣领和背景', ('脖子以上', '颈部以上', '颈部及以下')),
    ('en', 'strands over the neck, shoulders', 'revealing the original neck, collar and background',
     ('above the neck', 'from the neck down')),
])
def test_head_edit_covers_hair_beyond_the_neck(language, coverage, reveal, obsolete, diffuse):
    prompt = source(language, rules='', diffuse_figures=diffuse)
    assert coverage in prompt and reveal in prompt
    assert not any(term in prompt for term in obsolete)


def writing():
    return dict(traits=['Short hair'], composition='The doorway is in shade.',
                beats=['<Subject 1> is in shadow.', '<Subject 1> lets go.', '<Subject 1> steps behind the door.'])


@pytest.mark.parametrize('language', ['en', 'zh'])
def test_visual_authoring_preserves_bindings_scope_camera_cuts_sound_and_user_rules(language):
    draft = source(language)
    hold = 'From 0.50s until 1.30s, <Subject 1> pauses.'
    speech = 'At about 1.40–1.80s, only <Subject 1> speaks.'
    draft = draft.replace('overall_soundscape:', f'{hold}\n{speech}\noverall_soundscape:')
    before = h3_sections(draft)
    prompt = render_visual(draft, 1, writing(), language)
    after = h3_sections(prompt)
    for section in ('retention_analysis', 'overall_soundscape', 'non_diegetic_music'):
        assert before[section] == after[section]
    assert after['subject_definitions'].splitlines()[2:] == before['subject_definitions'].splitlines()[2:]
    assert '<Picture 1>' in after['subject_definitions']
    assert all(line in after['summary'] for line in before['summary'].splitlines())
    assert 'Keep the door red.' in prompt
    assert prompt.count('[Shot 1]') == prompt.count('[Shot 2] At 00:05.000,') == 1
    assert '4.000' in after['detailed_description']
    assert prompt.count(hold) == prompt.count(speech) == 1


@pytest.mark.parametrize('invalid', ['<Picture 2>', '<Subject 7>', '<Subject 2>', 'At 2.5s', 'says hi', '[Shot 3]'])
def test_reject_unassigned_reference_time_or_speaker(invalid):
    proposal = writing()
    proposal['beats'][1] = invalid
    with pytest.raises(InvalidWorkshopDirections):
        render_visual(source(), 1, proposal, 'en')


async def run_writer(responses, trace, *, views=()):
    media = [dict(type='image_url', image_url=dict(url='data:image/jpeg;base64,eA=='))]

    async def reply(request):
        parts = request.messages[0]['content']
        assert parts[1:] == media
        assert ('In a distant full-length shot' in parts[0]['text']) == ('fullBodyScale' in views)
        assert ('Within an extreme facial crop' in parts[0]['text']) == ('closeUpEdits' in views)
        assert ('inside the face (eyes, nose, mouth)' in parts[0]['text']) == ('opticalMatch' in views)
        assert ('Inspect just below each chin' in parts[0]['text']) == ('headBoundary' in views)
        assert ("where that subject's target hair ends" in parts[0]['text']) == ('headBoundary' in views)
        assert ('The very first frame contains an active gesture' in parts[0]['text']) == ('openingGesture' in views)
        assert ('Hold the haze at rest' in parts[0]['text']) == ('persistentDiffusion' in views)
        assert ('Unmarked passers occupy' in parts[0]['text']) == ('foregroundCrossing' in views)
        assert ('dominant BACK view' in parts[0]['text']) == ('sustainedTurnAway' in views)
        assert ('inside the observed row' in parts[0]['text']) == ('crowdLayer' in views)
        if {'sustainedTurnAway', 'crowdLayer'}.intersection(views):
            assert 'This single take follows' not in parts[0]['text']
        body = json.loads(parts[0]['text'].split('Verified input:\n')[1])
        assert body['beatOrder'][1]['required'] == ['<Subject 1>']
        assert 'releases the latch' not in body['draft']
        if 'repair' in body:
            assert body['previous'] and body['repair']
        return json.dumps(next(responses))

    return await direct_h3(source(), 'en', 1, media, reply, 100_000, trace, views=views)


@pytest.mark.anyio
@pytest.mark.parametrize('views', [{'fullBodyScale', 'opticalMatch'}, {'closeUpEdits'}, {'opticalMatch'},
                                   {'headBoundary', 'opticalMatch'}, {'openingGesture'}, {'foregroundCrossing'},
                                   {'openingGesture', 'foregroundCrossing'}, {'opticalMatch', 'persistentDiffusion'},
                                   {'sustainedTurnAway'}, {'crowdLayer'}, {'sustainedTurnAway', 'crowdLayer',
                                                                          'continuousMotion'}])
async def test_only_observed_views_receive_special_instructions(views):
    trace = {}
    await run_writer(iter([writing(), dict(issues=[], conflict=False)]), trace, views=views)
    assert trace['views'] == sorted(views)


@pytest.mark.anyio
async def test_review_corrects_only_affected_field_and_rechecks_fixed_facts():
    trace = {}
    review = dict(issues=['Arm is hidden.'], conflict=False, edits={'beats.1': '<Subject 1> drops the hidden latch.'})
    prompt = await run_writer(iter([writing(), review]), trace)
    assert 'drops the hidden latch' in prompt and 'lets go' not in prompt
    assert trace['outcome'] == 'corrected' and trace['attempts'] == trace['reviews'] == 1
    assert trace['fields'] == ['beats.1']


@pytest.mark.anyio
async def test_failed_repair_does_not_discard_actor_or_replace_picture():
    trace = {}
    invalid = dict(issues=['Bad edit'], conflict=False, edits={'beats.1': '<Subject 9> releases it.'})
    missing = dict(issues=['Missing motion.'], conflict=False)
    prompt = await run_writer(iter([writing(), invalid, writing(), missing, writing(),
                                   dict(issues=[], conflict=False)]), trace)
    assert '<Subject 9>' not in prompt and trace['outcome'] == 'accepted'
    assert trace['attempts'] == 3 and trace['reviews'] == 3


@pytest.mark.anyio
async def test_review_must_not_silently_reverse_a_binding():
    with pytest.raises(VisualReviewConflict):
        await run_writer(iter([writing(), dict(conflict=True, issues=['Track conflict'])]), {})


@pytest.mark.anyio
async def test_writer_is_bounded_and_never_uses_unchecked_prose():
    invalid = writing()
    invalid['beats'].pop()
    trace = {}
    with pytest.raises(InvalidWorkshopDirections):
        await run_writer(iter([invalid] * 3), trace)
    assert trace['attempts'] == 3 and trace['reviews'] == 0


def test_two_people_with_one_card_keep_both_source_tracks_and_the_same_time():
    objects, mappings = [], []
    for index, label in enumerate(('A', 'B')):
        mappings.append(dict(sourceObjectId=label, label=label, targetImageNumbers=[1], anchors=[dict(inputTime=1)]))
        objects.append(dict(sourceObjectId=label, targetCharacterId='shared', sourceDescription=label,
                            targetDescription='Short hair', temporalObservations=[
                                dict(time=2, description=('Waves.', 'Looks down.')[index])]))
    draft = compile_prompt(objects, mappings, start=0, end=4, seconds=4, h3=True)
    proposal = writing()
    proposal['beats'][1:] = ['<Subject 1> on <Subject 2> waves.', '<Subject 1> on <Subject 3> looks down.']
    assert render_visual(draft, 1, proposal, 'en').count('At 2.000s') == 2
    proposal['beats'][2] = '<Subject 1> on <Subject 2> looks down.'
    with pytest.raises(InvalidWorkshopDirections, match='Subject 3'):
        render_visual(draft, 1, proposal, 'en')


def test_visual_evidence_uses_one_sheet_and_mark_per_person_within_image_limit(monkeypatch):
    from opendirector.application.character_workshop import CharacterWorkshop, media

    monkeypatch.setattr(media, 'facts', lambda clip: {})
    monkeypatch.setattr(media, 'timestamped_frame_sheet', lambda clip, info: (b'jpeg', [0, 1.2]))
    parts = [dict(type='video_url', video_url=dict(url='mp4'))]
    for label in ('Marked source person A, anchor 1', 'Marked source person A, anchor 2',
                  'Marked source person B, anchor 1', 'Target appearance reference picture 1.'):
        parts.extend((dict(type='text', text=label), dict(type='image_url', image_url=dict(url=label))))
    result = CharacterWorkshop.visual_evidence(None, parts, 4)
    assert len(result) == 8 and '1.200' in result[0]['text']
    assert [item['text'] for item in result[2::2]] == [
        'Target appearance reference picture 1.', 'Marked source person A, anchor 1',
        'Marked source person B, anchor 1']
    assert CharacterWorkshop.visual_evidence(None, parts, 1) == []


@pytest.mark.parametrize('zh', [True, False])
def test_defocus_is_scoped_to_verified_soft_head_edits(zh):
    from opendirector.integrations.workshop_visual_prompt import _diffuse_scale

    views = {'headBoundary', 'opticalMatch', 'persistentDiffusion'}
    for flag in views:
        assert not _diffuse_scale(views - {flag}, zh)
    close = _diffuse_scale(views, zh)
    full = _diffuse_scale(views | {'fullBodyScale'}, zh)
    assert close and full.endswith(close) and len(full) > len(close)


def test_diffuse_full_figure_requires_consistent_evidence_across_tracks():
    from opendirector.application.character_workshop import diffuse_full_figure

    confirmed = dict(diffuseFullFigure=True, persistentDiffusion=True)
    wide = dict(fullBodyScale=['Distant figure'])
    soft = dict(opticalMatch=['Diffusion at rest'])
    both = wide | soft
    assert diffuse_full_figure(confirmed, [both, both])
    for tracks in ([], [wide, soft], [both, soft], [both, wide], [both, dict(both, closeUpEdits=['Profile'])]):
        assert not diffuse_full_figure(confirmed, tracks)
    for key in confirmed:
        assert not diffuse_full_figure({**confirmed, key: 'true'}, [both])


@pytest.mark.anyio
@pytest.mark.parametrize('language', ['zh', 'en'])
async def test_diffuse_figures_keep_identity_at_first_cut_and_preserve_locked_fields(language):
    from opendirector.integrations.character_replacement_prompt import LIP_MOTION_INSTRUCTIONS, preview_instruction

    assert source(language, diffuse_figures=True) == source(language)
    preview = dict(picture=2, time=1.5)
    draft = source(language, rules='', preview=preview, diffuse_figures=True)
    before = h3_sections(draft)
    views = {'headBoundary', 'fullBodyScale', 'opticalMatch', 'persistentDiffusion', 'diffuseFullFigure'}
    proposal = writing()
    proposal['beats'][2] = '<Subject 1> steps into view.'
    corrected = '<Subject 1> has short hair and glasses as soft as the collar.'
    replies = iter((proposal, dict(issues=['Restore eyewear'], conflict=False, edits={'beats.2': corrected})))

    async def reply(request):
        text = request.messages[0]['content'][0]['text']
        assert 'where the heads FIRST appear' in text and 'Soft outlines alone' in text
        assert 'in the composition by its' not in text
        return json.dumps(next(replies))

    trace = {}
    prompt = await direct_h3(draft, language, 1, [], reply, 100_000, trace, views=views)
    after = h3_sections(prompt)
    assert trace['outcome'] == 'corrected'
    assert after['summary'].splitlines() == [before['summary'].splitlines()[0], proposal['composition'],
                                            before['summary'].splitlines()[-1]]
    assert '[Shot 2] At 00:05.000, ' + corrected in prompt and '4.000' in prompt
    assert 'Person by the door' in prompt and LIP_MOTION_INSTRUCTIONS[language] in prompt
    assert preview_instruction(preview, language).strip() in prompt
    assert after['retention_analysis'] == before['retention_analysis']


def test_collar_opening_is_visual_but_speech_stays_locked():
    from opendirector.integrations.workshop_visual_prompt import _prose, InvalidWorkshopDirections

    phrase = '下颌在领口开口上方收窄，尖领开口处可见颈部。'
    assert _prose(phrase, set()) == phrase
    with pytest.raises(InvalidWorkshopDirections):
        _prose(phrase + '他随后开口。', set())


def test_motion_detail_uses_source_frames_and_never_displaces_reference_cards(monkeypatch):
    from opendirector.application.character_workshop import CharacterWorkshop, media

    times = [i / 25 for i in range(100)]
    monkeypatch.setattr(media, 'facts', lambda clip: {'times': times})
    monkeypatch.setattr(media, 'timestamped_frame_sheet', lambda clip, info: (b'overview', [0, 1.2]))
    calls = []

    def render(clip, timestamps, indices, *layout):
        calls.append(indices)
        return [(b'details', [timestamps[i] for i in indices])]

    monkeypatch.setattr(media, 'render_frame_sheets', render)
    parts = [dict(type='text', text='Target appearance reference picture 1.'),
             dict(type='image_url', image_url=dict(url='card'))]
    events = [{'time': t} for t in (0, 1.2, 1.201, 2.76)]
    views = {'openingGesture', 'foregroundCrossing'}
    base = CharacterWorkshop.visual_evidence(None, parts, 3, events=events)
    assert CharacterWorkshop.visual_evidence(None, parts, 2, motion_views=views, events=events) == base
    assert not calls
    extra = CharacterWorkshop.visual_evidence(None, parts, 3, motion_views=views, events=events)
    assert extra[:-2] == base and extra[-2]['text'].endswith('0.000, 0.160, 0.400, 1.200, 2.760')
    assert calls == [[0, 4, 10, 30, 69]]
    for view in ('foregroundCrossing', 'sustainedTurnAway', 'crowdLayer'):
        CharacterWorkshop.visual_evidence(None, parts, 3, motion_views={view}, events=events)
    assert calls[1:] == [[0, 30, 69]] * 3


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_compact_single_track_preserves_clocks_and_yields_to_cuts_scope_and_rules(language):
    mappings = [dict(sourceObjectId='A', label='A', targetImageNumbers=[1], anchors=[dict(inputTime=1)])]
    objects = [dict(sourceObjectId='A', targetCharacterId='target', sourceDescription='Person in row two',
                    targetDescription='Loose waves', temporalObservations=[])]

    def draft(**options):
        return compile_prompt(objects, mappings, start=0, end=6, seconds=6, language=language, h3=True,
                              scene_milestones=[dict(time=2, description='[A] faces away.')], **options)

    compact = draft(compact_track=True)
    assert len(compact) < len(draft())
    proposal = dict(traits=['Loose waves'], composition='Back view.',
                    beats=['<Subject 1> turns.', '<Subject 1> faces away.'])
    prompt = render_visual(compact, 1, proposal, language, views={'sustainedTurnAway'})
    details = h3_sections(prompt)['detailed_description']
    assert details.startswith('[Shot 1]') and details.count('[Shot 1]') == 1
    assert h3_sections(compact)['detailed_description'].split('[Shot 1]')[0].strip() in details
    assert '2.000' in prompt and '<Picture 1>' in prompt
    assert ('保留其余人原貌' if language == 'zh' else 'Leave all others unchanged') in prompt
    for guard in (dict(rules='Keep the scarf.'), dict(scope='head'), dict(scope='face'),
                  dict(shot_cuts=[dict(time=3, description='[A] reappears.')])):
        assert draft(compact_track=True, **guard) == draft(**guard)


@pytest.mark.parametrize('language', ['zh', 'en'])
@pytest.mark.parametrize('views', [set(), {'crowdLayer'}])
def test_whole_person_silhouette_edit_survives_without_repeating_view_notes(language, views):
    mappings = [dict(sourceObjectId='A', label='A', targetImageNumbers=[1], anchors=[dict(inputTime=1)])]
    change = 'Replace the high ponytail with loose waves.'
    objects = [dict(sourceObjectId='A', targetCharacterId='target', sourceDescription='Person on the left',
                    targetDescription='Loose waves', temporalObservations=[], appearanceEdits=change,
                    opticalMatch=['Soft as the collar.'])]
    draft = compile_prompt(objects, mappings, start=0, end=6, seconds=6, language=language, h3=True)
    proposal = dict(traits=['Loose waves'], composition='Soft as the collar.', beats=['<Subject 1> turns.'])
    prompt = render_visual(draft, 1, proposal, language, appearance=(change,), views=views)
    assert prompt.count(change) == prompt.count('Soft as the collar.') == 1


@pytest.mark.anyio
async def test_oversize_request_never_reaches_harness():
    async def unexpected(request):
        pytest.fail('The request was too large.')

    with pytest.raises(InvalidWorkshopDirections):
        await direct_h3(source(), 'en', 1, [], unexpected, 5, {})


@pytest.mark.anyio
@pytest.mark.parametrize('conflict', [False, True])
async def test_harness_writes_and_reviews_the_same_frames_without_editing_immutable_facts(conflict):
    from opendirector.application.character_workshop import CharacterWorkshop
    from opendirector.domain.projects import ProjectError

    calls = []
    parts = [dict(type='image_url', image_url=dict(url='data:image/jpeg;base64,eA=='))]

    async def reply(runtime, model, thinking, messages):
        assert runtime == 'codex' and model == 'test-model'
        body = messages[-1]['content']
        assert body[1:] == parts
        calls.append(body[0]['text'])
        if len(calls) == 1:
            return json.dumps(writing())
        return json.dumps(dict(issues=['Fixed track contradiction'] if conflict else [], conflict=conflict))

    service = CharacterWorkshop(None, None, cli_rewrite=reply)
    row = SimpleNamespace(analysisHarness=SimpleNamespace(runtime='codex', runtimeModel='test-model',
                                                         thinking='auto'), promptLanguage='en', id='test')
    payload = dict(draft=source(), trace={}, views=set(), canFallback=True, targetCount=1)
    if conflict:
        with pytest.raises(ProjectError) as error:
            await service.write_prompt_directions(row, 'h3', payload, parts)
        assert error.value.code == 'workshop_analysis'
    else:
        result = await service.write_prompt_directions(row, 'h3', payload, parts)
        assert 'lets go' in result and payload['trace']['outcome'] == 'accepted'
    assert len(calls) == 2 and 'h3-review' in calls[1]
