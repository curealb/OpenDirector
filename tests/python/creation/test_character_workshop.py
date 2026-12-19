"""Real media and durable project contracts; generation/analysis are explicit doubles."""
import asyncio
import json
from uuid import uuid5, uuid4, UUID
from unittest.mock import AsyncMock

import pytest
from opendirector.media import character_workshop as media
from opendirector.application.character_workshop import CharacterWorkshop
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.workshop_prompt_writer import h3_required_times
from opendirector.installation import h3_image_prompt_guidance
from opendirector.domain.projects import ProjectError
from test_creation_canvas_service import project, send, ver


@pytest.mark.parametrize(('language', 'scope', 'light', 'grip', 'shape'), [
    ('zh', 'whole', '换入的脸、手和服装承接 <Picture 1>', '手指握姿',
     ('高度还原对应角色卡的体型', '肩宽、胸腹厚度', '原有姿势、关节位置与支撑点')),
    ('en', 'whole', 'Every replacement face, hand and garment', 'finger grips',
     ('closely match each assigned card’s physique', 'shoulder width, torso volume', 'source posture, joint positions and points of support')),
    ('en', 'face', 'Each edited surface reads under the same on-set light as <Picture 1>',
     'finger grips', ('Replace only the selected person’s face',)),
    ('zh', 'head', '替换范围内的表面承接 <Picture 1>', '手指握姿', ('从发根到发尾的全部头发',)),
])
def test_guided_keyframe_relights_changed_surfaces_in_the_source_pose(language, scope, light, grip, shape):
    from opendirector.integrations.character_replacement_prompt import compile_prompt

    mappings = [dict(sourceObjectId='a', label='A', targetImageNumbers=[3], anchors=[dict(inputTime=0)])]
    objects = [dict(sourceObjectId='a', targetCharacterId='target', sourceDescription='Seated person',
                    targetDescription='Short hair and dark jacket', temporalObservations=[])]
    prompt = compile_prompt(objects, mappings, start=0, end=6, seconds=1, frame=True, frame_guide=2,
                            language=language, scope=scope, pose=('One hand is partly hidden.',), dimmed_guide=True)
    assert prompt.startswith('<Picture 1>')
    assert prompt.index('<Picture 2>') < prompt.index('<Picture 3>') < prompt.index(light)
    if language == 'zh':
        assert '<Picture 2> 的背景亮度为原帧的 50%' in prompt
        assert '以 <Picture 1> 的原始画面为准' in prompt
    else:
        assert 'The background of <Picture 2> is at 50% of the source brightness' in prompt
        assert 'Use the unmodified <Picture 1> for exposure' in prompt
    assert all(detail in prompt for detail in (grip, *shape, 'One hand is partly hidden.'))
    if scope != 'whole':
        assert 'closely match each assigned card’s physique' not in prompt
        assert '高度还原对应角色卡的体型' not in prompt
    assert '\n' not in prompt


@pytest.mark.parametrize(('language', 'first', 'last', 'boundary'), [
    ('zh', 'B 框', 'A 框', '从发根到发尾的全部头发'),
    ('en', 'box B', 'box A', 'all hair from roots to tips'),
])
def test_compact_keyframe_places_unselected_people_between_their_neighbors(language, first, last, boundary):
    from opendirector.integrations.character_replacement_prompt import compact_keyframe

    mappings = [
        dict(label='A', frameCenter=(70, 40), targetImageNumbers=[3], frameDirection='Tilted left.'),
        dict(label='B', frameCenter=(25, 45), targetImageNumbers=[4], frameDirection='Looking down.'),
    ]
    direction = dict(appearance={'A': 'short hair', 'B': 'curly hair'}, replacementDirection='Visible border.',
                     preserve=[{'after': 'B', 'note': 'Soft silhouette behind both shoulders'}])
    prompt = compact_keyframe(mappings, direction, 'head', '', language, (1280, 640), dimmed_guide=True)
    assert prompt.index(first) < prompt.index('<Picture 4>') < prompt.index('Soft silhouette') < prompt.index(last)
    assert prompt.index(last) < prompt.index('<Picture 3>')
    assert boundary in prompt and '1280×640' in prompt and '50%' in prompt
    assert 'physique' not in prompt and '体型' not in prompt
    if language == 'zh':
        assert '画内身高和头部尺度' in prompt and '同一次曝光' in prompt
    else:
        assert 'apparent height and head scale' in prompt and 'original single exposure' in prompt


@pytest.mark.parametrize(('scene', 'same_time', 'locator', 'pose', 'other', 'speech'), [
    ('输入片段约 7.400 秒，女子开始转位。', '片段内 7.400 秒，女子向右。',
     '片段内 6.756 秒，女子保持原姿势。', '输入片段 6.756秒时，女子保留原人物的姿态。',
     '片段内 9.000 秒，男子停止移动。', '约 11.04–12.20 秒，仅 <Subject 1> 跟随原音轨。'),
    ('At about 7.400s in the input clip, the woman shifts.', 'At input time 7.400s, the woman moves right.',
     'At input time 6.756s, the woman holds her pose.', 'At input time 6.756s preserve the source posture.',
     'At input time 9.000s, the man stops moving.', 'At about 11.04–12.20s, only the woman speaks.'),
])
def test_h3_writer_keeps_distinct_events_even_when_times_coincide(scene, same_time, locator, pose, other, speech):
    assert h3_required_times('\n'.join((locator, scene, same_time, other, pose, same_time, speech))) == [
        locator, scene, same_time, other, speech]
    assert h3_required_times('\n'.join((locator, same_time, other, pose, speech))) == [locator, same_time, other, speech]


def test_workshop_motion_budget_covers_late_handoffs_and_reveals():
    from opendirector.application.character_workshop import MOTION_ONSET_LIMIT, observed_motion_onsets

    events = [dict(time=step / 4, description=f'[A] continues the approach, step {step}.') for step in range(12)]
    release = dict(time=6, description='[A] lets go of the door handle and steps aside.', kind='handoff')
    reveal = dict(time=7, description='[B] emerges from behind the door.', kind='reveal')
    ending = dict(time=8, description='[B] stops at the rail.')
    cues = observed_motion_onsets(events + [ending, reveal, release], {'A', 'B'}, 9)

    assert len(cues) == MOTION_ONSET_LIMIT
    assert cues[0] == events[0]
    assert cues[-3:] == [release, reveal, ending]
    legacy = observed_motion_onsets(events + [ending], {'A', 'B'}, 9)
    assert legacy[-1] == ending


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_h3_group_keeps_intervening_unselected_people_and_their_neighbors_cards(language):
    from opendirector.application.character_workshop import GROUP_BLOCKING_MAX_LENGTH, observed_scene_milestones
    from opendirector.integrations.character_replacement_prompt import compile_prompt

    placement = ('[A] stands at the left edge of the front row, with the unmarked performer in the striped shirt '
                 'visible farther back between the two selected people. [B] is on the right at the rail, with a second '
                 'unmarked performer partly covering the right shoulder. Both marked people have their feet on the near step.')
    cues = observed_scene_milestones([dict(time=2, description=placement), dict(time=3, description='[Z] at the rail')],
                                     {'A', 'B'}, 5, max_length=GROUP_BLOCKING_MAX_LENGTH)
    assert cues == [dict(time=2, description=placement)]
    mappings = [dict(sourceObjectId=label, label=label, targetImageNumbers=numbers, anchors=[dict(inputTime=2)])
                for label, numbers in [('A', [1, 2]), ('B', [3])]]
    objects = [dict(sourceObjectId=label, targetCharacterId=label, sourceDescription=locator, targetDescription='Role',
                    temporalObservations=[]) for label, locator in [('A', 'Performer beside [B]'), ('B', 'Performer at right')]]
    prompt = compile_prompt(objects, mappings, start=0, end=5, seconds=5, h3=True, language=language, group_blocking=cues)
    line, = [line for line in prompt.splitlines() if 'striped shirt' in line]
    assert line.index('<Subject 1> (<Picture 1>)') < line.index('striped shirt') < line.index('<Subject 2> (<Picture 3>)')
    assert 'second unmarked performer' in line
    source_line, = [line for line in prompt.splitlines() if 'Performer beside' in line]
    assert 'Performer beside <Subject 4>' in source_line
    assert '<Subject 1>' in source_line and '<Picture 1>' in source_line


@pytest.mark.anyio
async def test_h3_writer_keeps_role_mappings_inside_the_summary():
    from opendirector.integrations.workshop_prompt_writer import rewrite_h3_prompt

    mapping = 'Replace <Subject 2> with <Subject 1>.'
    draft = '\n'.join(('subject_definitions: <Subject 1> from <Picture 1>, <Subject 2> from <Video 1>.',
                       'summary: ' + mapping, 'retention_analysis: Preserve the source scene.',
                       'detailed_description: Follow the source motion.', 'overall_soundscape: Source audio.',
                       'non_diegetic_music: Source score.'))
    calls = []

    async def complete(request):
        calls.append(request)
        if len(calls) == 1:
            return draft.replace(mapping, 'Edit the cast.').replace('Follow the source motion.', mapping)
        return draft

    assert await rewrite_h3_prompt(None, draft, 'en', '', (), 100_000, complete=complete) == draft
    assert len(calls) == 2


def test_h3_compiler_keeps_a_handoff_once_and_preserves_distinct_motion():
    from opendirector.integrations.character_replacement_prompt import compile_prompt

    mappings = [dict(sourceObjectId='A', label='A', targetImageNumbers=[1], anchors=[dict(inputTime=1)])]
    observations = [dict(time=4, description='Releases the latch and steps aside.'),
                    dict(time=4, description='Looks over their shoulder.'),
                    dict(time=5, description='Releases the latch and steps aside.')]
    objects = [dict(sourceObjectId='A', targetCharacterId='target', sourceDescription='Person by the door',
                    targetDescription='Short-haired person', temporalObservations=observations,
                    visibilityTransition='Head reappears as the door swings open.')]
    motion = [dict(time=4, description='[A] releases the latch and steps aside.', kind='handoff')]
    prompt = compile_prompt(objects, mappings, start=0, end=6, seconds=6, h3=True, motion_onsets=motion)
    detailed = prompt.split('detailed_description:', 1)[1].split('overall_soundscape:', 1)[0]

    assert 'follow this continuous handoff: <Subject 1> releases the latch and steps aside.' in detailed
    assert 'At input time 4.000s, <Subject 1> matches the source action: Looks over their shoulder.' in detailed
    assert 'At input time 4.000s, <Subject 1> matches the source action: Releases' not in detailed
    assert 'At input time 5.000s, <Subject 1> matches the source action: Releases' in detailed
    assert 'keep the hairline, side silhouette and back of the head' in detailed
    face = compile_prompt(objects, mappings, start=0, end=6, seconds=6, h3=True, motion_onsets=motion, scope='face')
    assert 'keep the hairline, side silhouette and back of the head' not in face


def writer_fixture(request):
    text = request.messages[0]['content'][0]['text']
    marker = '\nWorkshop prompt writer: '
    if marker not in text:
        return None
    task, _, payload = text.split(marker, 1)[1].partition('\nVerified input:\n')
    return task, json.loads(payload)


def writer_response(request):
    call = writer_fixture(request)
    if call is None:
        return None
    task, payload = call
    if task == 'h3':
        return payload['draft'].replace('\noverall_soundscape:', '\nvideo writing fixture\noverall_soundscape:')
    directions = []
    for index, entry in enumerate(payload['entries']):
        direction = ('原位替换选框内实际可见的部分。' if 'Simplified Chinese' in request.messages[0]['content'][0]['text'] else
                     f'{task} writing fixture {index + 1}: Edit only the visible subject in place.')
        value = dict(id=entry['id'], direction=direction)
        if task == 'keyframe':
            value['people'] = {track['label']: 'Keep the visible pose and shadows.' for track in entry['tracks']}
        directions.append(value)
    return json.dumps(dict(directions=directions))


async def workshop_chat(self,config,request):
    if response:=writer_response(request):
        return response
    text=request.messages[0]['content'][0]['text']
    mappings=json.loads(text.split('User mapping: ',1)[1])
    return json.dumps(dict(objects=[dict(
        sourceObjectId=m['sourceObjectId'],targetCharacterId=m['targetCharacterId'],
        anchorIds=[a['id'] for a in m['anchors']],sourceDescription='Source person',
        targetDescription='Target person',temporalObservations=[]) for m in mappings],
        preservationRules=[],unresolvedIssues=[]))


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.parametrize(('duration','cuts','expected'), [
    (3.3,[2,2.3],[(0,2.3),(2.3,3.3)]),
    (2,[.3,1.7],[(0,2)]),
    (.5,[],[(0,.5)]),
    (1.4,[.3,.6,.9,1.2],[(0,1.4)]),
])
def test_short_intervals_cover_every_frame(duration,cuts,expected):
    segments=media.merge_cuts(duration,cuts)
    assert [(s['start'],s['end']) for s in segments]==expected
    assert all(s['end']-s['start']>=.5 for s in segments)
    assert sorted(c for s in segments for c in s['internalCuts'])==[c for c in cuts if c not in {s['start'] for s in segments}]


def test_short_input_and_maximum_never_drop_tail():
    with pytest.raises(ProjectError,match='0.5'):
        media.merge_cuts(.49,[])
    segments=media.merge_cuts(15.3,[],15)
    assert segments[0]['start']==0 and segments[-1]['end']==15.3
    assert all(.5<=s['end']-s['start']<=15 for s in segments)


def test_track_split_quantizes_to_the_same_frame_grid_as_the_canvas():
    from opendirector.application.workshop_edits import edit
    from opendirector.domain.creation.character_workshop import CharacterWorkshopData
    sid=uuid4()
    data=CharacterWorkshopData(duration=1.2,fps=25,segments=[dict(id=sid,start=0,end=1.2)])
    edited=CharacterWorkshopData.model_validate(edit(data,'split',dict(segmentId=str(sid),time=.5),uuid4()))
    assert [(s.start,s.end) for s in edited.segments]==[(0,.52),(.52,1.2)]
    assert all(s.resultClips==() for s in edited.segments)


@pytest.mark.parametrize('fps', [25, 24000/1001])
def test_single_frame_split_and_merge(fps):
    from opendirector.application.workshop_edits import edit
    from opendirector.domain.creation.character_workshop import CharacterWorkshopData

    sid = uuid4()
    data = CharacterWorkshopData(duration=1, fps=fps, segments=[dict(id=sid, start=0, end=1)])
    for frame in (2, 1):
        data = CharacterWorkshopData.model_validate(edit(data, 'split',
            dict(segmentId=str(sid), time=frame/fps), uuid4()))
    assert [segment.start for segment in data.segments] == [0, round(1/fps, 6), round(2/fps, 6)]
    with pytest.raises(ProjectError):
        edit(data, 'split', dict(segmentId=str(sid), time=.9/fps), uuid4())
    ids = [str(segment.id) for segment in data.segments[:2]]
    merged = CharacterWorkshopData.model_validate(edit(data, 'merge', dict(segmentIds=ids), uuid4()))
    assert merged.segments[0].end == round(2/fps, 6)


def test_hidden_candidate_is_not_a_fallback_for_export():
    from types import SimpleNamespace
    from opendirector.application.workshop_edits import export_clips
    from opendirector.domain.creation.character_workshop import WorkshopSegment

    segment = WorkshopSegment(id=uuid4(), start=0, end=1, intent='replace')
    run = SimpleNamespace(id=uuid4(), segmentId=segment.id, segment=segment, kind='video', status='succeeded',
                          result=SimpleNamespace(kind='video'), source='source', characters=(), candidateHidden=True)
    data = SimpleNamespace(source=run.source, characters=(), runs=[run])
    assert export_clips(data, segment) == [dict(start=0, end=1, runId=None)]
    selected = segment.model_copy(update={'selectedRunId': run.id})
    assert export_clips(data, selected) == [dict(start=0, end=1, runId=str(run.id))]


def test_merge_rebound_split_preserves_both_targets():
    from opendirector.application.workshop_edits import edit
    from opendirector.domain.creation.character_workshop import CharacterWorkshopData

    sid, first, second, binding_id = (uuid4() for _ in range(4))
    frame = dict(assetId=uuid4(), revision=1, fingerprint='sha256:' + '0' * 64, kind='image')
    anchors = [dict(id=uuid4(), time=t, decodedTime=t, frame=frame, x=.1, y=.1, width=.5, height=.5)
               for t in (.2, .8)]
    binding = dict(id=binding_id, label='A', characterId=first, anchors=anchors)
    data = CharacterWorkshopData(duration=1, fps=24,
        characters=[dict(id=cid, name=str(cid), images=[frame], mainImageId=frame['assetId']) for cid in (first, second)],
        segments=[dict(id=sid, start=0, end=1, bindings=[binding])])
    split = CharacterWorkshopData.model_validate(edit(data, 'split', dict(segmentId=sid, time=.5), uuid4()))
    left, right = split.segments
    request = dict(segmentIds=[left.id, right.id])
    original = CharacterWorkshopData.model_validate(edit(split, 'merge', request, uuid4()))
    assert original.segments[0].bindings == data.segments[0].bindings
    updated = split.model_dump()
    updated['segments'][1]['bindings'][0]['characterId'] = second
    rebound = CharacterWorkshopData.model_validate(updated)
    merged = CharacterWorkshopData.model_validate(edit(rebound, 'merge', request, uuid4()))
    assert [(b.characterId, [a.time for a in b.anchors]) for b in merged.segments[0].bindings] == [
        (first, [.2]), (second, [.8])]


def test_single_frame_tail_keeps_anchor_with_its_decoded_frame():
    from opendirector.application.workshop_edits import edit
    from opendirector.domain.creation.character_workshop import CharacterWorkshopData

    segment_id, character_id, binding_id, anchor_id, asset_id = (uuid4() for _ in range(5))
    frame = dict(assetId=asset_id, revision=1, fingerprint='sha256:' + '0' * 64, kind='image')
    anchor = dict(id=anchor_id, time=.95, decodedTime=.96, frame=frame, x=.1, y=.1, width=.5, height=.5)
    binding = dict(id=binding_id, label='A', characterId=character_id, anchors=[anchor])
    data = CharacterWorkshopData(duration=1, fps=25,
        characters=[dict(id=character_id, name='Character', images=[frame], mainImageId=asset_id)],
        segments=[dict(id=segment_id, start=0, end=1, intent='keep', bindings=[binding])])
    edited = CharacterWorkshopData.model_validate(edit(data, 'split', dict(segmentId=segment_id, time=.96), uuid4()))
    left, tail = edited.segments
    assert not left.bindings
    assert (tail.start, tail.end, tail.intent) == (.96, 1, 'keep')
    retained = tail.bindings[0].anchors[0]
    assert retained.id == anchor_id and retained.time == retained.decodedTime == .96

    merged = CharacterWorkshopData.model_validate(edit(edited, 'merge', dict(segmentIds=[left.id, tail.id]), uuid4()))
    assert len(merged.segments) == 1 and merged.segments[0].end == 1
    assert merged.segments[0].bindings[0].anchors == (retained,)


def test_single_frame_video_reference_round_trip(tmp_path):
    source, prepared, restored = (tmp_path / name for name in ('source.mp4', 'prepared.mp4', 'restored.mp4'))
    fixture_media(source, 1)
    media.prepare(source, .96, 1, 4, 24, prepared)
    assert len(media.facts(prepared)['times']) == 96
    media.restore(prepared, .04, 25, restored)
    assert len(media.facts(restored)['times']) == 1


def test_weak_boundary_is_removed_deterministically():
    assert media.merge_cuts(3.3,[2,2.3],scores={2:1,2.3:100})[0]['end']==2.3
    assert [(s['start'],s['end']) for s in media.merge_cuts(3.3,[2,2.3],scores={2:100,2.3:1})]==[(0,2),(2,3.3)]


def test_hand_annotated_cuts_are_detected_within_one_frame_and_remain_editable(tmp_path):
    source=tmp_path/'shots.mp4';scene_colors(source)
    info,segments=media.detect(source,threshold=3,maximum=10)
    expected=[0,.5,1,1.5]
    actual=[0,*[segment['end'] for segment in segments]]
    assert len(segments)==3
    assert all(abs(a-b)<=1/info['fps'] for a,b in zip(actual,expected))
    assert all(segment['internalCuts']==[] for segment in segments)
    assert [(segment['start'],segment['end']) for segment in media.merge_cuts(1.5,[.5,1],maximum=10)]==[
        (0,.5),(.5,1),(1,1.5)]


def test_scene_detection_ignores_a_flash_and_retains_a_short_final_shot(tmp_path):
    source = tmp_path / 'flash.mp4'
    media.ffmpeg('-f', 'lavfi', '-i', 'color=gray:s=96x54:r=25:d=2',
                 '-vf', "drawbox=color=white:t=fill:enable='eq(n,15)',"
                        "drawbox=color=red:t=fill:enable='gte(n,25)',"
                        "drawbox=color=blue:t=fill:enable='eq(n,49)'",
                 '-c:v', 'libx264', '-pix_fmt', 'yuv420p', source)
    _, segments = media.detect(source)
    assert [(s['start'], s['end'], s['internalCuts']) for s in segments] == [
        (0, 1, []), (1, 2, [1.96])]


def test_scene_score_uses_local_motion_and_keeps_the_stronger_transition_frame():
    import numpy as np

    def detect(levels, threshold):
        frames = ((i / 25, np.array([[level], [128], [128]], dtype=np.int16))
                  for i, level in enumerate(levels))
        return list(media._scene_scores(frames, threshold))

    motion = [50, 60, 70, 110, 120, 130]
    assert detect(motion, 3) == [.12]
    assert detect(motion, 5) == []
    assert detect([40, 40, 40, 80, 180, 180, 180], 3) == [.16]
    assert detect([100, 100, 100, 100, 16], 3) == []


def test_scene_detection_rejects_unaligned_frame_counts(tmp_path):
    source = tmp_path / 'source.mp4'
    scene_colors(source)
    times = media.facts(source)['times']
    for mismatched in (times[:-1], [*times, 2.0]):
        with pytest.raises(ProjectError) as exc:
            list(media._scene_frames(source, mismatched))
        assert exc.value.code == 'workshop_media'


def fixture_media(path,seconds=.8):
    media.ffmpeg('-f','lavfi','-i','testsrc2=size=160x96:rate=25','-f','lavfi','-i','sine=frequency=440:sample_rate=48000',
        '-t',seconds,'-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',path)


def scene_colors(path, *, audio=False):
    media.ffmpeg('-f','lavfi','-i','color=c=red:s=160x96:r=30:d=0.5',
        '-f','lavfi','-i','color=c=blue:s=160x96:r=30:d=0.5',
        '-f','lavfi','-i','color=c=green:s=160x96:r=30:d=0.5',
        *(['-f','lavfi','-i','sine=frequency=440:sample_rate=48000:duration=1.5'] if audio else []),
        '-filter_complex','[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]', '-map','[v]',
        *(['-map','3:a','-c:a','aac'] if audio else []), '-c:v','libx264','-pix_fmt','yuv420p',path)


def center_color(path):
    from PIL import Image
    with Image.open(path) as image:
        rgb=image.convert('RGB').getpixel((image.width//2,image.height//2))
    return max(range(3),key=lambda channel:rgb[channel])


@pytest.mark.parametrize('times', [(0, .1, .1, .2, .3), (0, .2, .1, .3)])
def test_frame_ranges_keep_duplicate_and_out_of_order_timestamps(monkeypatch, times):
    probe = dict(streams=[dict(width=160, height=96, avg_frame_rate='10/1')],
                 frames=[dict(best_effort_timestamp_time=t, duration_time=.1) for t in times])
    monkeypatch.setattr(media.subprocess, 'check_output', lambda *args, **kwargs: json.dumps(probe))
    info = media.facts('clip.mp4')
    assert list(media.interval_frames(info, .1, .2)) == [i for i, t in enumerate(times) if t == .1]
    assert list(media.interval_frames(info, .3)) == [len(times) - 1]


def test_frame_sampling_and_reference_exclude_the_next_shot(tmp_path):
    source=tmp_path/'shots.mp4';scene_colors(source)
    sample=tmp_path/'sample.png'
    decoded=media.frame(source,.5-1/30,sample)
    assert decoded==pytest.approx(.466667)
    assert center_color(sample)==0
    media.frame(source,.499999,sample,start=0,end=.5)
    assert center_color(sample)==0
    clip=tmp_path/'segment.mp4'
    assert media.extract_segment(source,.5,1,clip)==.5
    media.frame(clip,10,sample)
    assert center_color(sample)==2
    prepared=tmp_path/'prepared.mp4'
    media.prepare(source,.5,1,4,24,prepared)
    for time in (0,2,3.99):
        media.frame(prepared,time,sample)
        assert center_color(sample)==2
    with pytest.raises(ProjectError):
        media.frame(source,2,sample,start=2,end=3)


def test_frame_indices_survive_color_metadata_changes(tmp_path):
    parts=[]
    for i,color in enumerate(('red','blue')):
        part=tmp_path/f'color-{i}.mp4'
        metadata=('-color_range','tv','-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709') if i else ()
        media.ffmpeg('-f','lavfi','-i',f'color={color}:size=64x64:rate=30:duration=0.5',
            '-c:v','libx264','-pix_fmt','yuv420p',*metadata,part)
        parts.append(part)
    listing=tmp_path/'parts.txt'
    listing.write_text('\n'.join(f"file '{p.as_posix()}'" for p in parts),encoding='utf8')
    source=tmp_path/'mixed-metadata.mp4'
    media.ffmpeg('-f','concat','-safe',0,'-i',listing,'-c','copy',source)
    sample=tmp_path/'sample.png'
    for time,color in ((.5-1/30,0),(.5,2)):
        assert media.frame(source,time,sample)==pytest.approx(time,abs=1e-6)
        assert center_color(sample)==color
    isolated=tmp_path/'isolated.mp4'
    media.extract_segment(source,0,.5,isolated)
    assert media.facts(isolated)['duration']==pytest.approx(.5,abs=1e-6)
    media.frame(isolated,10,sample)
    assert center_color(sample)==0
    prepared=tmp_path/'prepared.mp4'
    media.prepare(source,0,.5,4,24,prepared)
    assert media.facts(prepared)['duration']==pytest.approx(4,abs=1e-6)
    media.frame(prepared,10,sample)
    assert center_color(sample)==0


@pytest.mark.parametrize(('duration','seconds'), [(1.4, 4), (5, 5)])
def test_reference_audio_follows_reference_video_clock(tmp_path, duration, seconds):
    from array import array
    import subprocess

    source = tmp_path / 'source.mp4'
    reference = tmp_path / 'reference.mp4'
    end = 1 + duration
    gate = f'lt(t,0.9)+between(t,{1+.4*duration},{1+.6*duration})+gt(t,{end+.1})'
    media.ffmpeg('-f','lavfi','-i','testsrc2=size=160x96:rate=30','-f','lavfi','-i',
        f'sine=frequency=440:sample_rate=48000:duration={end+.5}', '-t',end+.5,
        '-af',f"volume=enable='not({gate})':volume=0",'-c:v','libx264','-c:a','aac',source)
    media.prepare(source, 1, end, seconds, 24, reference)
    assert media.facts(reference)['duration'] == pytest.approx(seconds, abs=1/24)
    sound = array('h', subprocess.check_output(['ffmpeg','-v','error','-i',str(reference),
        '-map','0:a:0','-ac','1','-ar','8000','-f','s16le','pipe:1']))
    assert len(sound)/8000 == pytest.approx(seconds, abs=.03)
    def peak(start,end):
        return max(map(abs,sound[int(start*8000):int(end*8000)]))
    assert peak(0,.32*seconds) < 200
    assert peak(.46*seconds,.54*seconds) > 1500
    assert peak(.7*seconds,seconds) < 200


def test_whole_action_speed_round_trip_and_audio(tmp_path):
    source=tmp_path/'source.mp4';fixture_media(source)
    prepared=tmp_path/'prepared.mp4';restored=tmp_path/'restored.mp4'
    media.prepare(source,0,.8,4,25,prepared)
    assert abs(media.facts(prepared)['duration']-4)<.041
    media.restore(prepared,.8,25,restored)
    assert abs(media.facts(restored)['duration']-.8)<.041
    audio=tmp_path/'source-audio.m4a'
    assert media.audio_only(source,audio)
    assert audio.stat().st_size>0


@pytest.mark.parametrize(('frames', 'target'), [
    (12, 4), (72, 4), (96, 4), (124, 5), (345, 14), (480, 14),
])
def test_duration_restoration_retimes_the_whole_video_and_preserves_the_tail(tmp_path, frames, target):
    raw = tmp_path / 'raw.mp4'
    restored = tmp_path / 'restored.mp4'
    media.ffmpeg('-f', 'lavfi', '-i', 'color=red:size=64x64:rate=24',
        '-vf', f"drawbox=c=green:t=fill:enable='gte(n,{frames//2})',drawbox=c=blue:t=fill:enable='gte(n,{frames-4})'",
        '-frames:v', frames, '-c:v', 'libx264', '-pix_fmt', 'yuv420p', raw)
    assert media.facts(raw)['duration'] == pytest.approx(frames / 24, abs=1e-6)
    media.restore(raw, target, 30, restored)
    info = media.facts(restored)
    assert info['duration'] == pytest.approx(target, abs=1e-6)
    assert len(info['times']) == target * 30
    sample = tmp_path / 'sample.png'
    for at, color in [(0, 0), (target * .48, 0), (target * .55, 1), (info['times'][-1], 2)]:
        media.frame(restored, at, sample)
        assert center_color(sample) == color


def test_variable_frame_rate_scene_cut_uses_actual_presentation_timestamp(tmp_path):
    source=tmp_path/'vfr.mp4'
    media.ffmpeg('-f', 'lavfi', '-i', 'color=red:size=64x64:rate=10:duration=1.5',
                 '-vf', "drawbox=color=blue:t=fill:enable='gte(n,10)',select='not(between(n,5,9))'",
                 media._frame_sync_option(), 'vfr', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', source)
    info,segments=media.detect(source)
    assert abs(info['times'][5]-1)<1e-8
    assert [(s['start'],s['end']) for s in segments]==[(0,1),(1,1.5)]


class Provider:
    def __init__(self,content):
        self.content,self.calls=content,[]
    def validate(self,*args):
        pass
    async def generate(self,config,task,submitted,**kwargs):
        self.calls.append(task)
        await submitted('fixture-remote')
        if task['kind']=='image':
            from io import BytesIO
            from PIL import Image
            size = tuple(map(int, task['parameters']['size'].split('x')))
            data=BytesIO();Image.new('RGB',size,'green').save(data,'PNG')
            return 'png',data.getvalue()
        return 'mp4',self.content


def setup(project,tmp_path):
    store,pid,session=project
    configs=ModelConfigs(store.local.repository)
    agent=configs.save('agent','http://127.0.0.1:12345/v1','fixture-multimodal','',connection_type='self_hosted',protocol='openai',auth_mode='none',input_modalities=['text','image'])
    video=configs.save('video','http://127.0.0.1:12345/v1','FastH3','',connection_type='self_hosted',protocol='vllm_omni',auth_mode='none',video_adapter='fasth3',video_capabilities={'outputs':[{'resolution':'480P','durations':[4,6]}],'defaultDuration':4,'dimensionStep':32})
    prepared=tmp_path/'generated.mp4';fixture_media(prepared,4)
    provider=Provider(prepared.read_bytes())
    generation=CreationGeneration(store,configs,provider)
    service=CharacterWorkshop(store,generation)
    eid,nid=uuid4(),uuid4()
    receipt=send(store,pid,'creation.batch',session=session,operations=[
        dict(type='editor.create',payload=dict(document=dict(id=eid,projectId=pid,kind='character_workshop',data={}))),
        dict(type='canvas.show',payload=dict(item=dict(id=nid,projectId=pid,kind='character_workshop',binding=dict(role='editor',objectRef=dict(id=eid,kind='character_workshop'))))),
    ])
    assert receipt.status=='applied',receipt
    doc=service.get(pid,eid)
    source=tmp_path/'source.mp4';fixture_media(source)
    ref=service.stage(pid,doc,source,uuid4())
    image=tmp_path/'character.png'
    from PIL import Image
    Image.new('RGB',(64,64),'red').save(image)
    picture=service.stage(pid,doc,image,uuid4())
    cid=uuid4()
    data={**doc.data.model_dump(),'source':ref,'analysisModelId':agent['id'],'videoModelId':video['id'],
          'characters':[dict(id=cid,name='Target',images=[picture],mainImageId=picture.assetId)]}
    doc=service.save(doc,data,session=session)
    return service,generation,provider,doc,cid


@pytest.mark.anyio
@pytest.mark.parametrize(('fault','code'), [
    ('connection', 'workshop_analysis_connect'),
    ('timeout', 'workshop_analysis_timeout'),
    ('budget', 'workshop_analysis_budget'),
    ('unauthorized', 'workshop_analysis_auth'),
    ('bad_gateway', 'workshop_analysis_response'),
    ('malformed', 'workshop_analysis_response'),
    ('length', 'workshop_analysis_incomplete'),
    ('partial_json', 'workshop_analysis_incomplete'),
    ('recovered', None),
    ('qwen_length', None),
    ('qwen_partial_json', None),
    ('unresolved', 'workshop_analysis'),
])
async def test_analysis_transport_failure_reports_its_cause(project,tmp_path,monkeypatch,fault,code):
    import httpx
    from opendirector.application import character_workshop as module
    from opendirector.domain.creation.character_workshop import WorkshopRun
    from opendirector.integrations.model_adapters import OpenAIChat
    service,generation,provider,doc,cid=setup(project,tmp_path)
    payloads=[]
    qwen = fault.startswith('qwen_')
    if fault in {'length', 'recovered'}:
        analyzer=generation.configs.save('agent','https://api.minimax.cn/v1','MiniMax-M3.1-Flash','fixture-key',
            connection_type='api',protocol='openai',input_modalities=['text','image'])
        doc=service.save(doc,{**doc.data.model_dump(),'analysisModelId':analyzer['id']})
    if qwen:
        analyzer=generation.configs.save('agent','http://127.0.0.1:8001/v1','Qwen4-Max','fixture-key',
            connection_type='self_hosted',protocol='openai',input_modalities=['text','image'])
        doc=service.save(doc,{**doc.data.model_dump(),'analysisModelId':analyzer['id']})
    def model(request):
        payloads.append(json.loads(request.content))
        if fault in {'length', 'recovered', 'qwen_length'} and (len(payloads)==1 or fault=='length'):
            return httpx.Response(200,json={'choices':[{'finish_reason':'length','message':{'content':'{"objects":['}}]})
        if fault == 'partial_json' or (fault == 'qwen_partial_json' and len(payloads) == 1):
            return httpx.Response(200,json={'choices':[{'message':{'content':'{"objects":['}}]})
        if qwen or fault in {'recovered','unresolved'}:
            content=json.dumps({'objects':[],'unresolvedIssues':['Unclear'] if fault=='unresolved' else []})
            return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':content}}]})
        if fault == 'connection':
            raise httpx.ConnectError('connection refused', request=request)
        if fault == 'timeout':
            raise httpx.ReadTimeout('response timed out', request=request)
        if fault == 'budget':
            return httpx.Response(400,json={'error': {'code': 400, 'message': 'The decoder prompt contains a(n) video item with 4400 embedding tokens, which exceeds the pre-allocated encoder cache size 4096.'}})
        if fault == 'unauthorized':
            return httpx.Response(401)
        if fault == 'bad_gateway':
            return httpx.Response(502)
        return httpx.Response(200,json={'choices': [{'message': {'content': [1]}}]})
    adapter=OpenAIChat(transport=httpx.MockTransport(model))
    monkeypatch.setattr(module,'adapter_for',lambda config: adapter)
    base=service.get(doc.projectId,doc.id).data.model_dump()
    doc=service.save(service.get(doc.projectId,doc.id),{**base,'duration':.8,
        'segments':[dict(id=uuid4(),start=0,end=.8,intent='replace')]})
    row=WorkshopRun(id=uuid4(),segmentId=doc.data.segments[0].id,kind='video',source=doc.data.source,
        segment=doc.data.segments[0],characters=doc.data.characters,modelConfigId=doc.data.videoModelId,
        analysisModelId=doc.data.analysisModelId,generationSeconds=4)
    doc=service.save(service.get(doc.projectId,doc.id),{**doc.data.model_dump(),
        'runs':[row.model_dump(mode='json')]})
    folder=tmp_path/'run'
    folder.mkdir()
    service.copy(doc.projectId,doc.data.source,folder/'source.mp4')
    try:
        if code:
            with pytest.raises(ProjectError) as failure:
                await service.analyze(doc,row,folder)
            assert failure.value.code == code
        else:
            analysis,_=await service.analyze(doc,row,folder)
            assert json.loads(analysis)['objects']==[]
        assert len(payloads)==(2 if qwen or fault in {'length','partial_json','recovered'} else 1)
        if fault in {'length','recovered'}:
            assert [p['max_completion_tokens'] for p in payloads]==[8192,16384]
            assert all(p['reasoning_effort']=='high' and p['reasoning_split'] and 'max_tokens' not in p for p in payloads)
            assert payloads[0]['messages']==payloads[1]['messages']
        if qwen:
            initial, retry = payloads
            assert [initial['max_tokens'], retry['max_tokens']] == [8192, 16384]
            assert initial['chat_template_kwargs'] == {'enable_thinking': True}
            assert 'response_format' not in initial
            assert retry['chat_template_kwargs'] == {'enable_thinking': False}
            assert retry['response_format'] == {'type': 'json_object'}
            assert retry['messages'] == initial['messages']
        assert not provider.calls
    finally:
        await service.close();await generation.close()



@pytest.mark.anyio
async def test_candidates_are_deletable(project,tmp_path):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid=doc.projectId
    base=service.get(pid,doc.id).data.model_dump()
    doc=service.save(service.get(pid,doc.id),{**base,'duration':.8,
        'segments':[dict(id=uuid4(),start=0,end=.8,intent='replace')]})
    segment=doc.data.segments[0].model_dump(mode='json')
    runs=[dict(id=uuid4(),segmentId=segment['id'],kind='video',status='succeeded',
        source=doc.data.source,segment=segment,characters=doc.data.characters,
        modelConfigId=doc.data.videoModelId,analysisModelId=doc.data.analysisModelId,
        generationSeconds=4,result=doc.data.source) for _ in range(7)]
    current=service.save(service.get(pid,doc.id),{**doc.data.model_dump(),'runs':runs})
    assert len(current.data.runs)==7
    target=current.data.runs[-1]
    after=await service.action(pid,doc.id,dict(action='deleteRun',operationId=str(uuid4()),
        revision=service.get(pid,doc.id).revision,runId=str(target.id)),project[2])
    assert target.id not in {r.id for r in after.data.runs}
    assert len(after.data.runs)==6
    assert all(r.result for r in after.data.runs)


@pytest.mark.anyio
async def test_generation_capacity_confirms_exact_successes_after_dropping_failures(project, tmp_path, monkeypatch):
    service, generation, _, doc, cid = setup(project, tmp_path)
    async def action(name, **fields):
        service.projects.heartbeat(project[2], doc.projectId)
        current = service.get(doc.projectId, doc.id)
        return await service.action(doc.projectId, doc.id, dict(
            action=name, operationId=str(uuid4()), revision=current.revision, **fields), project[2])

    detected = await action('detect')
    sid = str(detected.data.segments[0].id)
    anchored = await action('anchor', segmentId=sid, characterId=str(cid), time=.2,
                            box=dict(x=.1, y=.1, width=.5, height=.5))
    row = await service.prepare_run(anchored, anchored.data.segments[0], {'action':'generate'}, 'video', uuid4())
    statuses = ['succeeded'] * 4 + ['binding_warning', 'failed', 'cancelled']
    candidates = [row.model_copy(update={'id': uuid4(), 'status': status,
                  'result': doc.data.source if status == 'succeeded' else None}) for status in statuses]
    monkeypatch.setattr(service, 'launch', lambda *_: None)
    try:
        service.save(anchored, {**anchored.data.model_dump(), 'runs': candidates})
        admitted = await action('generate', segmentId=sid)
        assert [r.id for r in admitted.data.runs[:-1]] == [r.id for r in candidates[:4]]
        success = admitted.data.runs[-1].model_copy(update={'status':'succeeded','result': doc.data.source})
        full = service.save(admitted, {**admitted.data.model_dump(), 'runs': (*admitted.data.runs[:-1], success)})
        with pytest.raises(ProjectError) as blocked:
            await action('generate', segmentId=sid, discardRunIds=[str(candidates[1].id)])
        assert blocked.value.code == 'workshop_discard_confirmation'
        assert service.get(doc.projectId, doc.id) == full
        confirmed = await action('generate', segmentId=sid, discardRunIds=[str(candidates[0].id)])
        assert [r.candidateNumber for r in confirmed.data.runs] == [2, 3, 4, 8, 9]
    finally:
        await service.close()
        await generation.close()


@pytest.mark.anyio
async def test_workshop_materials_become_canvas_nodes_with_edges(project,tmp_path):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid=doc.projectId
    state=service.projects.snapshot(pid)
    data=doc.data
    picture=data.characters[0].images[0]
    nodes=[i for i in state.canvasItems if i.binding.role=='material']
    assert len(nodes)==2
    video=next(i for i in nodes if i.kind=='video')
    image=next(i for i in nodes if i.kind=='image')
    assert video.binding.objectRef==data.source and image.binding.objectRef==picture
    slots={value.slotId:value for value in doc.inputConnections}
    assert set(slots)=={'source',str(picture.assetId)}
    assert slots['source'].sourceId==video.id
    assert slots[str(picture.assetId)].sourceId==image.id
    again=service.save(doc,doc.data.model_dump(mode='json'))
    assert len([i for i in service.projects.snapshot(pid).canvasItems if i.binding.role=='material'])==2
    assert len(again.inputConnections)==2
    extra=tmp_path/'extra.png'
    from PIL import Image
    Image.new('RGB',(32,32),'green').save(extra)
    reference=service.stage(pid,doc,extra,uuid4())
    existing=uuid4()
    assert send(service.projects,pid,'creation.batch',session=project[2],operations=[dict(
        type='canvas.show',payload=dict(item=dict(id=existing,projectId=pid,kind='image',title='Existing',
            position=dict(x=10,y=10),binding=dict(role='material',objectRef=reference))))]).status=='applied'
    current=service.get(pid,doc.id)
    saved=service.save(current,{**current.data.model_dump(mode='json'),'characters':[
        {**current.data.characters[0].model_dump(mode='json'),'images':[*current.data.characters[0].images,reference]}]})
    connection=next(value for value in saved.inputConnections if value.slotId==str(reference.assetId))
    assert connection.sourceId==existing
    assert len([i for i in service.projects.snapshot(pid).canvasItems
                if i.binding.role=='material' and i.binding.objectRef.assetId==reference.assetId])==1


@pytest.mark.anyio
async def test_anchor_box_can_be_resized_without_reextracting_its_frame(project,tmp_path,monkeypatch):
    from pydantic import ValidationError
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid,eid=doc.projectId,doc.id
    def still(path,time,out,**kwargs):
        from PIL import Image
        Image.new('RGB',(64,64),'blue').save(out)
        return time
    monkeypatch.setattr('opendirector.application.character_workshop.media.frame',still)
    async def action(name,**extra):
        current=service.get(pid,eid)
        return await service.action(pid,eid,dict(action=name,operationId=str(uuid4()),revision=current.revision,**extra),project[2])
    doc=service.save(doc,{**doc.data.model_dump(mode='json'),'duration':3.2,'fps':25,'width':160,'height':288,
        'segments':[dict(id=str(uuid4()),start=0,end=3.2,intent='replace',bindings=[])]},session=project[2])
    sid=str(doc.data.segments[0].id)
    doc=await action('anchor',segmentId=sid,characterId=str(cid),time=.2,box=dict(x=.1,y=.1,width=.5,height=.8))
    anchor=doc.data.segments[0].bindings[0].anchors[0]
    after_first = service.projects.snapshot(pid)
    with monkeypatch.context() as patch:
        def already_decoded(*args, **kwargs):
            pytest.fail('Another person marked at the same time can use the saved source frame')
        patch.setattr('opendirector.application.character_workshop.media.frame', already_decoded)
        doc = await action('anchor', segmentId=sid, characterId=str(cid), time=.2,
                           box=dict(x=.55, y=.1, width=.4, height=.8))
    first, other = doc.data.segments[0].bindings
    assert first.id != other.id and other.anchors[0].frame == anchor.frame
    assert service.projects.snapshot(pid).assets == after_first.assets
    doc = await action('save', segment={**doc.data.segments[0].model_dump(mode='json'),
                                       'bindings': [first.model_dump(mode='json')], 'promptLocked': True})
    assert doc.data.segments[0].bindings == (first,) and doc.data.segments[0].promptLocked
    doc=await action('anchorBox',segmentId=sid,anchorId=str(anchor.id),box=dict(x=.2,y=.15,width=.4,height=.6))
    saved=doc.data.segments[0].bindings[0].anchors[0]
    assert (saved.id,saved.frame)==(anchor.id,anchor.frame)
    assert (saved.x,saved.y,saved.width,saved.height)==(pytest.approx(.2),pytest.approx(.15),pytest.approx(.4),pytest.approx(.6))
    assert doc.data.segments[0].adoptedRunId is None
    with pytest.raises(ProjectError):
        await action('anchorBox',segmentId=sid,anchorId=str(uuid4()),box=dict(x=.2,y=.15,width=.4,height=.6))
    with pytest.raises(ValidationError,match='Selection exceeds the video image'):
        await action('anchorBox',segmentId=sid,anchorId=str(anchor.id),box=dict(x=.8,y=.5,width=.5,height=.2))


@pytest.mark.parametrize('anchor_ids', [
    ['anchor-a'],
    [],
    ['unknown'],
    ['anchor-a', 'unknown'],
    ['anchor-a', 'anchor-b'],
    ['anchor-b'],
])
def test_analysis_source_id_recovery_requires_unambiguous_saved_anchors(anchor_ids):
    from opendirector.application.character_workshop import analysis_source_id_aliases

    expected = {
        'source-a': {'anchors': [{'id': 'anchor-a'}]},
        'source-b': {'anchors': [{'id': 'anchor-b'}]},
    }
    objects = [
        {'sourceObjectId': 'wrong-source-a',
         'anchorPoses': [{'anchorId': anchor, 'description': 'Looks forward'} for anchor in anchor_ids]},
        {'sourceObjectId': 'source-b'},
    ]
    if anchor_ids == ['anchor-a']:
        assert analysis_source_id_aliases(objects, expected) == {'wrong-source-a': 'source-a'}
    else:
        with pytest.raises(ProjectError) as failure:
            analysis_source_id_aliases(objects, expected)
        assert failure.value.code == 'workshop_analysis_incomplete'


@pytest.mark.anyio
@pytest.mark.parametrize('different_targets,same_person', [(False, True), (True, True), (False, False)])
async def test_analysis_groups_same_person_into_one_subject(project,tmp_path,monkeypatch,different_targets,same_person):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid,eid=doc.projectId,doc.id
    async def action(name,**extra):
        current=service.get(pid,eid)
        return await service.action(pid,eid,dict(action=name,operationId=str(uuid4()),revision=current.revision,**extra),project[2])
    from opendirector.integrations.model_adapters import OpenAIChat
    analysis_calls=[]
    async def chat(self,config,request):
        if response := writer_response(request):
            return response
        analysis_calls.append(request)
        instruction=request.messages[0]['content'][0]['text']
        assert 'samePersonGroups' in instruction
        mappings=json.loads(instruction.split('User mapping: ', 1)[1])
        objects = [dict(sourceObjectId=m['sourceObjectId'],targetCharacterId=m['targetCharacterId'],
            anchorIds=[a['id'] for a in m['anchors']],sourceDescription='Source person',targetDescription='Target person',
            temporalObservations=[]) for m in mappings]
        if same_person:
            objects[1]['opticalMatch'] = ['On the stairs match the soft sleeve edge.']
            objects[0]['sourceObjectId'] = str(uuid4())
            objects[0]['anchorPoses'] = [dict(anchorId=a['id'], description='Standing') for a in mappings[0]['anchors']]
        return json.dumps(dict(objects=objects,
            samePersonGroups=[[obj['sourceObjectId'] for obj in objects]] if same_person else [],unresolvedIssues=[]))
    monkeypatch.setattr(OpenAIChat,'chat',chat)
    try:
        doc=await action('detect');sid=str(doc.data.segments[0].id)
        target_id=uuid4() if different_targets else cid
        if different_targets:
            doc=service.save(doc,{**doc.data.model_dump(),'characters':[*doc.data.characters,
                doc.data.characters[0].model_copy(update={'id':target_id,'name':'Other target'})]},session=project[2])
        box=dict(x=.1,y=.1,width=.5,height=.8)
        await action('anchor',segmentId=sid,characterId=str(cid),time=.2,box=box,sourceName='First')
        doc=await action('anchor',segmentId=sid,characterId=str(target_id),time=.6 if same_person else .2,
                         box=box if same_person else dict(x=.65, y=.1, width=.3, height=.8),sourceName='Second')
        decoded = []
        frame = media.frame
        def capture(path, time, output, **options):
            decoded.append(time)
            return frame(path, time, output, **options)
        monkeypatch.setattr(media, 'frame', capture)
        first,second=doc.data.segments[0].bindings
        if different_targets:
            with pytest.raises(ProjectError) as conflict:
                await action('nameAnchor',segmentId=sid,anchorId=str(second.anchors[0].id),sourceName='First')
            assert conflict.value.code=='workshop_binding_conflict'
        await action('generate' if different_targets else 'prompt',segmentId=sid)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        result=service.get(pid,eid).data.runs[-1]
        if different_targets:
            assert result.status=='binding_warning' and result.error=='workshop_binding_conflict'
            assert not result.prompt and not result.jobId and not provider.calls
            warning_id=result.id
            await action('resume',runId=str(warning_id))
            await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
            result=service.get(pid,eid).data.runs[-1]
            assert result.id==warning_id and result.status=='succeeded',result.error
            assert result.continueBindingConflict and len(provider.calls)==1
            assert len(json.loads(result.analysis)['objects'])==2 and '<Subject 4>' in result.prompt
            await action('resume',runId=str(warning_id))
            assert len(provider.calls)==1
            await action('generate',segmentId=sid)
            await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
            fresh=service.get(pid,eid).data.runs[-1]
            assert fresh.id!=warning_id and fresh.status=='binding_warning'
            assert not fresh.continueBindingConflict and not fresh.jobId and len(provider.calls)==1
        elif not same_person:
            assert decoded == [.2]
            images = [part['image_url']['url'] for part in analysis_calls[0].messages[0]['content']
                      if part['type'] == 'image_url']
            assert images[0] != images[1]
            assert result.status=='succeeded' and not provider.calls
            assert len(json.loads(result.analysis)['objects'])==2
        else:
            assert result.status=='succeeded',result.error
            [person]=json.loads(result.analysis)['objects']
            assert person['opticalMatch'] == ['On the stairs match the soft sleeve edge.']
            assert set(person['anchorIds'])=={str(first.anchors[0].id),str(second.anchors[0].id)}
            assert '<Subject 3>' not in result.prompt
            doc=await action('nameAnchor',segmentId=sid,anchorId=str(second.anchors[0].id),sourceName='First')
            [binding]=doc.data.segments[0].bindings
            assert binding.name=='First' and len(binding.anchors)==2
            assert not provider.calls
        assert len(analysis_calls)==(2 if different_targets else 1)
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
@pytest.mark.parametrize('storage_contention', [False, True])
async def test_durable_direct_generation_candidates_adoption_export_and_recovery(project,tmp_path,monkeypatch,storage_contention):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid,eid=doc.projectId,doc.id
    async def action(name,**extra):
        current=service.get(pid,eid)
        return await service.action(pid,eid,dict(action=name,operationId=str(uuid4()),revision=current.revision,**extra),project[2])
    try:
        doc=await action('detect')
        assert len(doc.data.segments)==1
        sid=str(doc.data.segments[0].id)
        doc=await action('anchor',segmentId=sid,characterId=str(cid),time=.2,box=dict(x=.1,y=.1,width=.5,height=.8))
        binding=doc.data.segments[0].bindings[0]
        with pytest.raises(ProjectError):
            await action('anchor',segmentId=sid,characterId=str(cid),bindingId=str(uuid4()),time=.4,box=dict(x=.1,y=.1,width=.5,height=.5))
        assert len(service.get(pid,eid).data.segments[0].bindings)==1
        doc=await action('anchor',segmentId=sid,characterId=str(cid),bindingId=str(binding.id),time=.6,box=dict(x=.2,y=.1,width=.5,height=.8))
        assert len(doc.data.segments[0].bindings)==1 and len(doc.data.segments[0].bindings[0].anchors)==2
        doc=await action('download')
        timeline=next(d for d in service.projects.snapshot(pid).editorDocuments if d.kind=='timeline')
        assert timeline.data.tracks[0].clips[0].resource.asset==doc.data.source
        assert timeline.data.tracks[1].kind=='audio'
        async def chat(config,request):
            if response := writer_response(request):
                return response
            mappings=json.loads(request.messages[0]['content'][0]['text'].split('User mapping: ', 1)[1])
            return json.dumps(dict(objects=[dict(sourceObjectId=m['sourceObjectId'],targetCharacterId=m['targetCharacterId'],
                anchorIds=[a['id'] for a in m['anchors']],sourceDescription='Selected person wearing a blue jacket',targetDescription='A person with dark hair and a white shirt',temporalObservations=[]) for m in mappings],preservationRules=[],unresolvedIssues=[]))
        from opendirector.integrations.model_adapters import OpenAIChat
        monkeypatch.setattr(OpenAIChat,'chat',lambda self,config,request:chat(config,request))
        failures = []
        if storage_contention:
            from filelock import Timeout
            get_job, register_output = generation.get_job, generation._commit_output
            update_run = service.update_run
            def busy_preparation(project_id, editor_id, run_id, **changes):
                if 'prepared' in changes and 'prepare' not in failures:
                    failures.append('prepare')
                    raise Timeout('catalog.lock')
                return update_run(project_id, editor_id, run_id, **changes)
            def busy_status(project_id, job_id):
                if isinstance(job_id, UUID) and provider.calls and 'poll' not in failures:
                    failures.append('poll')
                    raise Timeout('catalog.lock')
                return get_job(project_id, job_id)
            def busy_result(*args):
                if failures.count('save') < 3:
                    failures.append('save')
                    raise Timeout('catalog.lock')
                return register_output(*args)
            monkeypatch.setattr(generation, 'get_job', busy_status)
            monkeypatch.setattr(generation, '_commit_output', busy_result)
            monkeypatch.setattr(service, 'update_run', busy_preparation)
        operation=dict(action='generate',operationId=str(uuid4()),revision=doc.revision,segmentId=sid)
        await service.action(pid,eid,operation,project[2])
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        doc=service.get(pid,eid)
        row=doc.data.runs[-1]
        assert row.status=='succeeded',(row.error,store_jobs(service,pid))
        assert row.generationSeconds==4 and row.result and row.raw
        from opendirector.domain.creation.character_workshop import WorkshopRun
        legacy = row.model_dump(mode='json'); legacy.pop('analysisVersion',None); legacy.pop('analysisCacheRunId',None)
        assert WorkshopRun.model_validate(legacy).model_dump(mode='json') == legacy
        assert not doc.data.segments[0].adoptedRunId
        assert len(provider.calls)==1
        if storage_contention:
            assert sorted(failures) == ['poll', 'prepare', 'save', 'save', 'save']
            assert generation.get_job(pid, row.jobId).externalTaskId == 'fixture-remote'
        task=provider.calls[0]
        assert len(task['referenceIds'])==2 and task['referenceRoles'][0]['role']=='reference'
        await service.action(pid,eid,operation,project[2])
        assert len(provider.calls)==1
        with pytest.raises(ProjectError):
            await service.action(pid,eid,{**operation,'segmentId':str(uuid4())},project[2])
        doc=await action('adopt',segmentId=sid,runId=str(row.id))
        export_request=dict(action='exportTimeline',operationId=str(uuid4()),revision=doc.revision)
        doc=await service.action(pid,eid,export_request,project[2])
        snapshot=service.projects.snapshot(pid)
        owner=next(i for i in snapshot.canvasItems if i.kind=='character_workshop')
        timeline_item=next(i for i in snapshot.canvasItems if i.kind=='timeline')
        timeline=next(d for d in snapshot.editorDocuments if d.id==timeline_item.binding.objectRef.id)
        visual,audio=timeline.data.tracks
        assert visual.kind=='visual' and audio.kind=='audio'
        assert len(visual.clips)==1 and visual.clips[0].resource.asset.assetId==row.result.assetId
        assert visual.clips[0].outPoint==pytest.approx(doc.data.segments[0].end-doc.data.segments[0].start,abs=.01)
        assert audio.clips[0].resource.asset.kind=='audio' and audio.clips[0].start==0
        assert timeline_item.position.x>owner.position.x+owner.width
        assert await service.action(pid,eid,export_request,project[2])==doc
        assert len([i for i in service.projects.snapshot(pid).canvasItems if i.kind=='timeline'])==1
        restarted=CharacterWorkshop(service.projects,generation)
        assert restarted.get(pid,eid)==doc
        from opendirector.infrastructure.creation_projects import CreationProjects
        from opendirector.infrastructure.local_projects import LocalProjects
        reopened = CreationProjects(LocalProjects(service.projects.local.repository))
        assert reopened.snapshot(pid).editorDocuments == service.projects.snapshot(pid).editorDocuments
        assert reopened.snapshot(pid).canvasItems == snapshot.canvasItems
        doc=service.get(pid,eid)
        service.save(doc,{**doc.data.model_dump(), 'segments':[s.model_copy(update={'adoptedRunId':None}) for s in doc.data.segments]})
        service.update_run(pid,eid,row.id,status='failed',result=None)
        await action('resume',runId=str(row.id))
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        assert service.get(pid,eid).data.runs[-1].status=='succeeded'
        assert len(provider.calls)==1
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
@pytest.mark.parametrize('on_failure', [None, 'retry', 'skip'])
async def test_one_step_keyframes_share_clip_analysis_and_keep_unedited_previews(project, tmp_path, monkeypatch, on_failure):
    service, generation, provider, doc, cid = setup(project, tmp_path)
    from opendirector.integrations.generation_errors import provider_failure
    from opendirector.integrations.model_adapters import OpenAIChat
    analyzer = generation.configs.save('agent', 'http://127.0.0.1:12345/v1', 'Qwen3.8-27B', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none', input_modalities=['text', 'image'])
    image = generation.configs.save('image', 'http://127.0.0.1:12345/v1', 'MiniMax-H3-Image', '',
        connection_type='self_hosted', protocol='openai', auth_mode='none')
    doc = service.save(doc, {**doc.data.model_dump(), 'imageModelId': image['id'], 'analysisModelId': analyzer['id']})
    analyses, writes = [], []

    async def chat(self, config, request):
        if response := writer_response(request):
            task, payload = writer_fixture(request)
            parts = request.messages[0]['content']
            assert not any(part['type'] == 'video_url' for part in parts)
            if task == 'keyframe':
                assert sum(part['type'] == 'image_url' for part in parts) == 2 * len(payload['entries']) + 1
                assert all(entry['basePicture'] == 1 and entry['locatorPicture'] == 2 for entry in payload['entries'])
                assert all(entry['frameSize'] == [160, 96] for entry in payload['entries'])
                assert h3_image_prompt_guidance(editing=True) in parts[0]['text']
                assert '# Text-to-image\n' not in parts[0]['text']
                assert 'Return the shared frame edit in direction and the per-person edits in people.' in parts[0]['text']
                assert sum('Read exposure and lighting from the clean source.' in part.get('text', '')
                           for part in parts) == len(payload['entries'])
                if on_failure is None and len(analyses) == 2:
                    assert payload['frameAppearance'] == 'Soft edges and a dark floor.'
                reply = json.loads(response)
                for entry, direction in zip(payload['entries'], reply['directions'], strict=True):
                    direction['appearance'] = {track['label']: track['targetAppearance'] for track in entry['tracks']}
                    direction['preserve'] = [{'after': entry['tracks'][0]['label'], 'note': 'The dancer behind the railing'}]
                    pose = next(anchor['pose'] for track in entry['tracks'] for anchor in track['anchors']
                                if anchor['sourceTime'] == entry['sourceTime'])
                    direction['people'][entry['tracks'][0]['label']] = f'Keep the person {pose.split(", wearing")[0]}.'
                response = json.dumps(reply)
            else:
                assert task == 'h3' and len(parts) == 1
                assert h3_image_prompt_guidance(editing=True) not in parts[0]['text']
                assert 'standing and leaning on the railing' in payload['draft']
            writes.append((task, payload))
            return response
        parts = request.messages[0]['content']
        analyses.append(parts)
        instruction = parts[0]['text']
        mappings = json.loads(instruction.split('User mapping: ', 1)[1])
        still = (on_failure is None and len(analyses) == 2) or (on_failure == 'skip' and len(analyses) == 2)
        assert sum(part['type'] == 'video_url' for part in parts) == (0 if still else 1)
        if still:
            assert all(len(mapping['anchors']) == 1 for mapping in mappings)
        return json.dumps(dict(objects=[dict(sourceObjectId=m['sourceObjectId'], targetCharacterId=m['targetCharacterId'],
            anchorIds=[a['id'] for a in m['anchors']], sourceDescription='Original person', targetDescription=f'Dark hair, analysis {len(analyses)}',
            temporalObservations=[], anchorPoses=[dict(anchorId=a['id'],
                description=('standing and leaning on the railing' if a.get('clipTime', a.get('inputTime')) < 2
                             else 'standing without leaning') + ', wearing the original striped shirt')
                for a in m['anchors']]) for m in mappings], **(
                    {'frameAppearance': 'Soft edges and a dark floor.'} if still else {}
                ), samePersonGroups=[], unresolvedIssues=[]))

    async def action(name, **fields):
        service.projects.heartbeat(project[2], doc.projectId)
        current = service.get(doc.projectId, doc.id)
        return await service.action(doc.projectId, doc.id, dict(action=name, operationId=str(uuid4()),
            revision=current.revision, language='en', **fields), project[2])

    async def finish():
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())), 90)
        return service.get(doc.projectId, doc.id).data.runs

    generate = provider.generate
    failed = False

    async def sometimes_fail(config, task, submitted, **kwargs):
        nonlocal failed
        if on_failure and not failed and task['kind'] == 'image' and 'standing without leaning' in task['prompt']:
            failed = True
            raise provider_failure({'error': {'code': 'fixture_rejected'}}, stage='submit', http_status=400)
        return await generate(config, task, submitted, **kwargs)

    monkeypatch.setattr(OpenAIChat, 'chat', chat)
    monkeypatch.setattr(provider, 'generate', sometimes_fail)
    try:
        detected = await action('detect')
        sid = str(detected.data.segments[0].id)
        marked = await action('anchor', segmentId=sid, characterId=str(cid), time=.2,
            box=dict(x=.1, y=.1, width=.5, height=.5))
        binding = marked.data.segments[0].bindings[0]
        await action('anchor', segmentId=sid, bindingId=str(binding.id), characterId=str(cid), time=.6,
            box=dict(x=.2, y=.1, width=.5, height=.5))
        additional_rules = 'Add a mole on the right cheek.'
        current = service.get(doc.projectId, doc.id)
        service.save(current, {**current.data.model_dump(), 'segments': [
            {**s.model_dump(), 'rules': additional_rules} if str(s.id) == sid else s.model_dump()
            for s in current.data.segments
        ]}, session=project[2])
        admitted = await action('generate', segmentId=sid, useKeyframePreviews=True)
        parent_id = admitted.data.runs[-1].id
        runs = await finish()
        video = next(r for r in runs if r.id == parent_id)
        if on_failure:
            assert video.status == 'failed' and video.error == 'workshop_keyframe_failed'
            assert not any(call['kind'] == 'video' for call in provider.calls)
            await action('resume', runId=str(video.id), skipFailedKeyframes=on_failure == 'skip')
            runs = await finish()
            video = next(r for r in runs if r.id == parent_id)
        previews = [r for r in runs if r.keyframeOnly and r.status == 'succeeded']
        assert video.status == 'succeeded', (video.error, [(r.status, r.error) for r in runs])
        assert len(analyses) == (2 if on_failure == 'retry' else 1)
        assert len(previews) == (1 if on_failure == 'skip' else 2)
        assert [(task, len(payload.get('entries', ()))) for task, payload in writes] == (
            [('h3', 0), ('keyframe', 2)] + ([('h3', 0), ('keyframe', 1)] if on_failure == 'retry' else []))
        assert 'video writing fixture' in video.prompt
        assert 'keyframe writing fixture 1' in previews[0].prompt
        assert all(f'Additional replacement rules: {additional_rules}' in call['prompt']
                   for call in provider.calls if call['kind'] == 'image')
        for preview in previews:
            image_job = generation.get_job(doc.projectId, preview.jobId)
            assert image_job.inputSnapshot.references[0].asset == preview.prepared
            assert image_job.inputSnapshot.references[1].name == 'keyframe-locator.png'
            assert '50% of the source brightness' in image_job.inputSnapshot.spec.prompt
        assert '50% of the source brightness' not in video.prompt
        assert video.frameReferenceRunIds == tuple(r.id for r in previews)
        submitted = provider.calls[-1]['prompt']
        assert 'target identity and relative placement' not in video.prompt
        assert 'target identity and relative placement' in submitted
        assert 'Keep the original speed, blocking, poses, contact, camera, lighting' in video.prompt
        note = '<Picture 2> is a reference for the target identity'
        assert submitted.index('detailed_description:') < submitted.index(note)
        assert submitted.index(note) < submitted.index('overall_soundscape:')
        assert 'standing and leaning on the railing' in previews[0].prompt
        assert 'original striped shirt' not in previews[0].prompt
        assert 'Keep this instant for the person in box A.' in previews[0].prompt
        assert 'Keep heads, elbows, hands, knees, feet and props at their original positions' in previews[0].prompt
        first_prompt = previews[0].prompt
        assert 'canvas at 160×96' in first_prompt
        assert (first_prompt.index('keyframe writing fixture 1') < first_prompt.index('standing and leaning on the railing')
                < first_prompt.index('Apply Dark hair, analysis 1 from <Picture 3>')
                < first_prompt.index('Preserve this unmarked person: The dancer behind the railing'))
        assert 'standing without leaning' not in previews[0].prompt
        assert 'standing and leaning on the railing' in video.prompt
        if on_failure == 'retry':
            assert 'analysis 1' in previews[0].prompt and 'analysis 2' in previews[1].prompt and 'analysis 2' in video.prompt
        job = generation.get_job(doc.projectId, video.jobId)
        assert [r.asset for r in job.inputSnapshot.references[-len(previews):]] == [r.result for r in previews]
        assert '<Picture 2>' in submitted
        if not on_failure:
            assert 'standing without leaning' in previews[1].prompt and '<Picture 3>' in submitted
            published = await action('publishPreview', runId=str(previews[0].id))
            old_node = next(c.sourceId for c in published.inputConnections if c.asset == previews[0].result)
            assert any(i.id == old_node and i.visible for i in service.projects.snapshot(doc.projectId).canvasItems)
            admitted = await action('frame', segmentId=sid, anchorId=str(previews[0].previewAnchorId),
                                    runId=str(previews[0].id), useKeyframePreviews=True)
            assert previews[0].result not in admitted.data.publishedPreviews
            assert not any(c.sourceId == old_node for c in admitted.inputConnections)
            assert not any(i.id == old_node and i.visible for i in service.projects.snapshot(doc.projectId).canvasItems)
            assert next(r for r in admitted.data.runs if r.id == previews[0].id).candidateHidden
            with pytest.raises(ProjectError) as stale_preview:
                await action('publishPreview', runId=str(previews[0].id))
            assert stale_preview.value.code == 'workshop_run_missing'
            regenerated = (await finish())[-1]
            assert regenerated.status == 'succeeded' and regenerated.keyframeOnly
            options = service.keyframe_reuse_options(doc.projectId, doc.id, {video.segmentId})
            assert [option['runId'] for option in options] == [regenerated.id, previews[1].id]
            assert 'analysis 2' in regenerated.prompt
            assert f'Additional replacement rules: {additional_rules}' in provider.calls[-1]['prompt']
            await action('generate', segmentId=sid, useKeyframePreviews=True)
            second = (await finish())[-1]
            assert len(analyses) == 3 and 'analysis 3' in second.prompt
            assert [call['kind'] for call in provider.calls].count('image') == 3
            assert second.status == 'succeeded' and second.frameReferenceRunIds == (regenerated.id, previews[1].id)
            assert video.frameReferenceRunIds == (previews[0].id, previews[1].id)
            await action('generate', segmentId=sid, useKeyframePreviews=False)
            unassisted = (await finish())[-1]
            assert unassisted.status == 'succeeded' and not unassisted.frameReferenceRunIds
            assert unassisted.frameReferenceRunId is None
            unassisted_job = generation.get_job(doc.projectId, unassisted.jobId)
            assert [r.asset.kind for r in unassisted_job.inputSnapshot.references] == ['video', 'image']
            assert 'is a reference for the target identity' not in unassisted.prompt
            assert len(analyses) == 4 and 'analysis 4' in unassisted.prompt
            assert [task for task, _ in writes] == ['h3', 'keyframe', 'keyframe', 'h3', 'h3']
            assert '<Picture 2>' not in writes[-1][1]['draft']
            await action('anchor', segmentId=sid, bindingId=str(binding.id), characterId=str(cid), time=.45,
                box=dict(x=.25, y=.1, width=.5, height=.5))
            admitted = await action('generate', segmentId=sid, useKeyframePreviews=True)
            expanded_id = admitted.data.runs[-1].id
            expanded = next(r for r in await finish() if r.id == expanded_id)
            first, new, last = expanded.frameReferenceRunIds
            assert (first, last) == (regenerated.id, previews[1].id) and new not in {first, last}
            assert len(analyses) == 5 and 'analysis 5' in expanded.prompt
            assert 'analysis 5' in next(r for r in service.get(doc.projectId, doc.id).data.runs if r.id == new).prompt
            assert [call['kind'] for call in provider.calls].count('image') == 4
            published = await action('publishPreview', runId=str(regenerated.id))
            new_node = next(c.sourceId for c in published.inputConnections if c.asset == regenerated.result)
            deleted = await action('deleteRun', runId=str(regenerated.id))
            assert regenerated.result not in deleted.data.publishedPreviews
            assert not any(c.sourceId == new_node for c in deleted.inputConnections)
            assert not any(i.id == new_node and i.visible for i in service.projects.snapshot(doc.projectId).canvasItems)
            assert not any(r.keyframeOnly and r.previewTime == regenerated.previewTime and not r.candidateHidden
                           for r in deleted.data.runs)
            assert next(r for r in deleted.data.runs if r.id == expanded.id).frameReferenceRunIds == (first, new, last)
            await action('generate', segmentId=sid, useKeyframePreviews=True)
            runs = await finish()
            next_video = [r for r in runs if r.kind == 'video'][-1]
            updated, same_new, same_last = next_video.frameReferenceRunIds
            assert next_video.status == 'succeeded' and updated not in {first, previews[0].id}
            assert (same_new, same_last) == (new, last)
            assert len(analyses) == 6 and 'analysis 6' in next_video.prompt
            assert [call['kind'] for call in provider.calls].count('image') == 5
            options = service.keyframe_reuse_options(doc.projectId, doc.id, {next_video.segmentId})
            assert [option['runId'] for option in options] == [updated, same_new, same_last]
            assert all(option['segmentIndex'] == 1 for option in options)
            from filelock import Timeout

            append = service.append_keyframe
            contended = False

            def append_after_contention(*args):
                nonlocal contended
                if not contended:
                    contended = True
                    raise Timeout('catalog.lock')
                return append(*args)

            with monkeypatch.context() as patch:
                patch.setattr(service, 'append_keyframe', append_after_contention)
                await action('generateBatch', segmentIds=[sid], useKeyframePreviews=True,
                             keyframeReuseRunIds=[str(same_new)], discardRunIds=[str(video.id)])
                chosen = [r for r in await finish() if r.kind == 'video'][-1]
            assert contended
            assert chosen.status == 'succeeded' and chosen.keyframeReuseRunIds == (same_new,)
            assert chosen.frameReferenceRunIds[1] == same_new
            assert chosen.frameReferenceRunIds[0] != updated and chosen.frameReferenceRunIds[2] != same_last
            job = generation.get_job(doc.projectId, chosen.jobId)
            assert job.inputSnapshot.references[-2].asset.assetId == options[1]['assetId']
            assert [call['kind'] for call in provider.calls].count('image') == 7
            await action('generate', segmentId=sid, useKeyframePreviews=True,
                         keyframeReuseRunIds=[], discardRunIds=[str(second.id)])
            fresh = [r for r in await finish() if r.kind == 'video'][-1]
            assert fresh.status == 'succeeded' and fresh.keyframeReuseRunIds == ()
            assert not set(fresh.frameReferenceRunIds) & set(chosen.frameReferenceRunIds)
            assert [call['kind'] for call in provider.calls].count('image') == 10
        elif on_failure == 'skip':
            current = service.get(doc.projectId, doc.id)
            await action('save', data={**current.data.model_dump(mode='json'), 'imageModelId': None,
                'segments': [{**s.model_dump(mode='json'), 'promptLocked': True} if str(s.id) == sid else s.model_dump(mode='json')
                             for s in current.data.segments]})
            await action('generate', segmentId=sid, useKeyframePreviews=True)
            locked = (await finish())[-1]
            assert locked.status == 'succeeded' and locked.prompt == video.prompt
            assert locked.frameReferenceRunIds == video.frameReferenceRunIds
            assert provider.calls[-1]['prompt'] == submitted
            assert len(analyses) == 1 and len(writes) == 2
            assert [call['kind'] for call in provider.calls] == ['image', 'video', 'video']
            current = service.get(doc.projectId, doc.id)
            await action('save', data={**current.data.model_dump(mode='json'), 'imageModelId': image['id']})
            await action('generate', segmentId=sid, useKeyframePreviews=True, keyframeReuseRunIds=[str(previews[0].id)])
            with_fresh_frame = [r for r in await finish() if r.kind == 'video'][-1]
            assert with_fresh_frame.status == 'succeeded'
            assert with_fresh_frame.frameReferenceRunIds[0] == previews[0].id and len(with_fresh_frame.frameReferenceRunIds) == 2
            assert len(analyses) == 2 and [task for task, _ in writes] == ['h3', 'keyframe', 'keyframe']
            assert [call['kind'] for call in provider.calls] == ['image', 'video', 'video', 'image', 'video']
            current = service.get(doc.projectId, doc.id)
            manual = 'Opening continuity reference · keep my wording.\nKeyframe appearance reference · custom.'
            await action('save', data={**current.data.model_dump(mode='json'),
                'segments': [{**s.model_dump(mode='json'), 'promptOverride': manual} if str(s.id) == sid
                             else s.model_dump(mode='json') for s in current.data.segments]})
            await action('generate', segmentId=sid, useKeyframePreviews=True)
            edited = (await finish())[-1]
            assert edited.segment.promptLocked and edited.prompt == manual
            assert len(edited.frameReferenceRunIds) == 2
            assert provider.calls[-1]['prompt'].startswith(manual + '\n' + note)
            assert '<Picture 3>' in provider.calls[-1]['prompt']
    finally:
        await service.close()
        await generation.close()


def store_jobs(service,pid):
    return [j.model_dump(mode='json') for j in service.projects.snapshot(pid).jobs]


@pytest.mark.anyio
@pytest.mark.parametrize(('index','outside','analyzer_model'),[(0,False,None),(1,False,None),(1,True,None),(1,False,'Qwen3.8-27B'),(1,True,'Qwen3.8-27B'),(1,False,'Qwen3.8-Max')])
async def test_analysis_and_generation_use_only_selected_interval(project,tmp_path,monkeypatch,index,outside,analyzer_model):
    import base64
    from io import BytesIO
    from PIL import Image
    service,generation,provider,doc,cid=setup(project,tmp_path)
    if not outside and analyzer_model == 'Qwen3.8-Max':
        raw = tmp_path/'fasth3-output.mp4'
        media.ffmpeg('-f', 'lavfi', '-i', 'testsrc2=size=160x96:rate=24',
                     '-frames:v', 107, '-c:v', 'libx264', '-pix_fmt', 'yuv420p', raw)
        provider.content = raw.read_bytes()
    source=tmp_path/'shots.mp4';scene_colors(source,audio=True)
    ref=service.stage(doc.projectId,doc,source,uuid4())
    segments=[dict(id=uuid4(),start=i*.5,end=(i+1)*.5,internalCuts=[i*.5+.3]) for i in range(3)]
    data={**doc.data.model_dump(),'source':ref,'duration':1.5,'fps':30,'segments':segments}
    if analyzer_model:
        model=generation.configs.save('agent','http://127.0.0.1:12345/v1',analyzer_model,'',
            connection_type='self_hosted',protocol='openai',auth_mode='none',input_modalities=['text','image'])
        data['analysisModelId']=model['id']
    doc=service.save(doc,data,session=project[2])
    sid=str(doc.data.segments[index].id)
    async def action(name,**extra):
        current=service.get(doc.projectId,doc.id)
        return await service.action(doc.projectId,doc.id,dict(action=name,operationId=str(uuid4()),revision=current.revision,**extra),project[2])
    captured, writer_payloads=[],[]
    speech_evidence = []
    continuity = 'Starts at the right, moves behind the other person, then comes into view on the left in the same shot.'
    scene = ('[A] opens with back of head and shoulders visible. At about 0.123s, the railing leaves the frame. '
             'An object briefly hides [A], who then comes back into view. The camera path is unclear.')
    person_edit = 'Keep the target hair in the rear view and preserve planted feet near the end.'
    visibility = 'After the occlusion, the side of the head and face become visible again.'
    visibility_edit = 'On reappearance, keep the same short red hair and broad face.'
    appearance_edit = 'Replace the source braid with short red hair from the first rear view and when the head reappears.'
    milestones = []
    from opendirector.application import character_workshop as workshop
    monkeypatch.setattr(workshop, 'speech_intervals', lambda *_: [(0.68, 1.27), (2.8, 3.42)])
    monkeypatch.setattr(workshop.media, 'shot_change_times', lambda *_: [1.5])
    invalid_writer_output = analyzer_model == 'Qwen3.8-Max'
    close_up_edit = ('replace the loose hair beside the cheek with the target short hair ending at the temple. '
                     'Keep the same target nose and eye visible around the railing.')
    scale_edit = 'Keep the small head above the original collar in the full-length dance.'
    optics_edit = 'During the turn, let the jaw soften with the collar.'
    wide_summary = 'Across the landing, the small head sits above broad shoulders in diffuse light.'
    scale_line = '<Subject 1> replaces <Subject 2>: In distant full-body views only, ' + scale_edit
    optics_line = '<Subject 1> replaces <Subject 2>: Match the source optics only in these views: ' + optics_edit
    close_up_line = ('<Subject 1> replaces <Subject 2>: In the source facial close-ups or extreme close-ups only, '
                     + close_up_edit)
    writer_attempts = []
    async def chat(self,config,request):
        if fixture := writer_fixture(request):
            task, payload = fixture
            assert task == 'h3'
            assert '# H3 official-structure prompt optimization' in request.messages[0]['content'][0]['text']
            assert 'Return the full prompt only.' in request.messages[0]['content'][0]['text']
            assert 'briefly link each newly visible region to the same target appearance' in request.messages[0]['content'][0]['text']
            assert payload['timedFacts'] and all(fact in payload['draft'] for fact in payload['timedFacts'])
            appearance_line = f'<Subject 1> replaces <Subject 2>: {appearance_edit}'
            assert payload['appearanceEdits'] == [appearance_line, *([close_up_line, scale_line, optics_line] if invalid_writer_output else [])]
            if analyzer_model:
                writer_attempts.append(payload)
                if invalid_writer_output:
                    missing = close_up_line if len(writer_attempts) == 1 else payload['timedFacts'][0]
                    return payload['draft'].replace(missing, '')
                return json.dumps({'prompt': payload['draft'].replace(continuity, person_edit).replace(
                    '\noverall_soundscape:', f'\n<Subject 1>: {visibility_edit}\noverall_soundscape:')})
            return writer_response(request)
        parts=request.messages[0]['content']
        instructions=parts[0]['text']
        if instructions.startswith('Transcribe only visible dialogue subtitles'):
            assert [part['type'] for part in parts] == ['text', 'text', 'image_url']
            return '{"1":["",""]}'
        captured.append(parts)
        assert 'set openingView' in instructions
        assert 'first settled contact and release' in instructions
        assert 'Omit individual mouth movements and dialogue timing.' in instructions
        assert 'Select consequential changes across the beginning,' in instructions
        assert 'Use kind "handoff" when a gesture or interaction ends' in instructions
        assert 'use appearanceEdits to specify concrete visible source-to-target appearance changes' in instructions
        assert 'choose one distinguishing detail relative to a nearby visible landmark' in instructions
        assert 'An ordinary head-and-shoulders or wider view does not qualify' in instructions
        assert 'Use fullBodyScale only for a distant full-length view' in instructions
        assert 'Write wideShotSummary only for a view supported by fullBodyScale' in instructions
        assert 'their face is only ever small in the clip' in instructions
        assert 'Background blur alone' in instructions
        assert 'Use a single label for each physical person' in instructions
        assert 'Use separate concise cues for first visibility and full disappearance' in instructions
        assert 'visibleSpeech' in instructions
        assert 'Audio candidate windows:' not in instructions
        assert not any(hint in instructions for hint in ('internalCuts', 'Internal scene cuts:', 'scene cut candidates:'))
        mapping=json.loads(instructions.split('User mapping: ', 1)[1])[0]
        if analyzer_model:
            assert 'actionContinuity is the primary motion record' in instructions
            assert 'the footage shows a clear change of shot' in instructions
            assert 'Write one sceneContinuity paragraph for the whole clip' in instructions
            assert 'Compare the motion of people and landmarks' in instructions
            assert 'Include the first visible onset after a hold' in instructions
            assert mapping['anchors'][0]['clipTime']==pytest.approx(1.6,abs=1e-5)
            assert 'sourceTime' not in mapping['anchors'][0]
            assert 'Strong pixel changes in this clip occur at 1.500s' in instructions
            observations=[dict(time=4.25,description='Outside interval')] if outside else [
                dict(time=2.731,description='Looks up'), dict(time=4,description='Keeps both feet planted')]
        else:
            assert 'The timestamped frame grid' in instructions
            assert not any(part['type'] == 'video_url' for part in parts)
            observations = [dict(time=4.25,description='Outside interval')] if outside else []
            if len(captured) == 2:
                assert 'Use the overview and the additional frame grids' in instructions
                assert any(part.get('text','').startswith('Closer view of 1–2s.') for part in parts)
                observations.append(dict(time=2.731,description='Unsupported exact timestamp'))
        review = ([dict(startSeconds=1,endSeconds=2), dict(startSeconds=-1,endSeconds=50)]
                  if not analyzer_model and index and not outside and len(captured)==1 else [])
        times = [1.5, 3.25]
        if not analyzer_model:
            frame_times = next(part['text'].split('Frame times in row order: ', 1)[1].split(', ')
                               for part in parts if 'Frame times in row order: ' in part.get('text', ''))
            times = [float(frame_times[i].removesuffix('s')) for i in (5, 12)]
        milestones[:] = [dict(time=times[0], description='The railing begins to occlude [A].'),
                         dict(time=times[1], description='[A] reappears on the left.')]
        onset = dict(time=times[0], description='[A] begins to move left.',
                     holdStart=0, hold='[A] stays at the right with a slight head movement.')
        speech_frames = [float(value) for part in parts
                         if part.get('text', '').startswith('Source frame sequence for speaker analysis')
                         for value in part['text'].split('Frame times in row order: ', 1)[1].split(', ')]
        assert all((0.68 <= time < 1.27 or 2.8 <= time < 3.42) for time in speech_frames)
        speech_evidence[:] = [time for time in speech_frames if 0.68 <= time < 1.27]
        return json.dumps(dict(objects=[dict(sourceObjectId=mapping['sourceObjectId'],targetCharacterId='mistyped target',
            sourceDescription='Selected person',targetDescription='Target appearance',
            openingView='Back of head and shoulders',actionContinuity=continuity,
            temporalObservations=observations,visibilityTransition=visibility,appearanceEdits=appearance_edit,
            fullBodyScale=[scale_edit, scale_edit, '[Shot 3]', 1] if invalid_writer_output else None,
            opticalMatch=[optics_edit, ' ', '<Picture 2>', 'x'*341] if invalid_writer_output else 'bad',
            closeUpEdits=[close_up_edit, close_up_edit, '<Subject 9>'] if invalid_writer_output else [])],sceneContinuity=scene,
            wideShotSummary=wide_summary,
            motionOnsets=[onset, onset, dict(time=4, description='At exclusive end'),
                          dict(time=times[0], description='[Z] moves.'),
                          *([] if analyzer_model else [dict(time=2.731, description='Unsampled onset')])],
            sceneMilestones=[*reversed(milestones), milestones[0], dict(time=4, description='At exclusive end'),
                             dict(time=True, description='Invalid clock'), dict(time=times[0], description='[Z] moves.'),
                             *([] if analyzer_model else [dict(time=2.731, description='Unsampled transition')])],
            shotCuts=[dict(time=0, description='Opening is not a cut'),
                      dict(time=times[0] + (0.5 if analyzer_model else 0), description='Cut to a close view of [A].'),
                      dict(time=4, description='Outside the clip')],
            visibleSpeech=[dict(sourceLabel='A', startSeconds=speech_evidence[0], endSeconds=speech_evidence[-1],
                                frameTimes=speech_evidence),
                           dict(sourceLabel='A', startSeconds=2.8, endSeconds=3.42, frameTimes=speech_evidence)],
            reviewRanges=review,unresolvedIssues=[]))
    from opendirector.integrations.model_adapters import OpenAIChat
    write = service.write_prompt_directions
    async def write_directions(row, task, payload, parts=()):
        writer_payloads.append(payload)
        return await write(row, task, payload, parts)
    monkeypatch.setattr(service,'write_prompt_directions',write_directions)
    monkeypatch.setattr(OpenAIChat,'chat',chat)
    try:
        await action('anchor',segmentId=sid,characterId=str(cid),time=index*.5+.2,box=dict(x=.1,y=.1,width=.5,height=.8))
        one_step = analyzer_model == 'Qwen3.8-Max'
        await action('generate',segmentId=sid,**({'useKeyframePreviews': False} if one_step else {}))
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        row=service.get(doc.projectId,doc.id).data.runs[-1]
        assert len(captured)==(2 if not analyzer_model and index and not outside else 1)
        all_pictures=[part['image_url']['url'] for part in captured[0] if part['type']=='image_url']
        assert len(all_pictures) == (3 if analyzer_model else 4)
        pictures=all_pictures[:-1]
        videos=[part['video_url']['url'] for part in captured[0] if part['type']=='video_url']
        if analyzer_model:
            assert len(videos)==1 and len(pictures)==2
            assert row.analysisVersion == ('character-workshop-shared-reference-video-v19' if one_step
                                           else 'character-workshop-reference-video-v19')
            assert not row.analysisFrames
            clip=tmp_path/'analyzed.mp4'
            clip.write_bytes(base64.b64decode(videos[0].split(',',1)[1]))
            analyzed=media.facts(clip)
            assert (analyzed['width'], analyzed['height'])==(160,96)
            times=analyzed['times']
            assert analyzed['duration']==pytest.approx(4,abs=1/24) and times[0]==0
            for timestamp in (times[0],times[-1]):
                frame=tmp_path/f'analyzed-{timestamp}.png'
                media.frame(clip,timestamp,frame)
                assert center_color(frame)==2
        else:
            assert not videos
            assert len(row.analysisFrames) == len(captured)
            assert row.analysisVersion=='character-workshop-sampled-reference-v15'
            assert len(pictures) == 3
            with Image.open(BytesIO(base64.b64decode(pictures[1].split(',',1)[1]))) as overview:
                assert overview.size == (1280,800)
                pixel = overview.convert('RGB').getpixel((160,90))
                assert max(range(3),key=lambda channel:pixel[channel]) == (0 if index==0 else 2)
            pictures = [pictures[0], pictures[-1]]
        for picture in pictures[:-1]:
            with Image.open(BytesIO(base64.b64decode(picture.split(',',1)[1]))) as image:
                rgb=image.convert('RGB').getpixel((image.width//2,image.height//2))
                assert max(range(3),key=lambda channel:rgb[channel]) == (0 if index==0 else 2)
        if outside:
            assert row.status=='needs_anchor'
            assert not provider.calls
        else:
            assert row.status=='succeeded',row.error
            assert row.prepared.assetId!=ref.assetId
            job=generation.get_job(doc.projectId,row.jobId)
            assert job.inputSnapshot.references[0].asset==row.prepared
            if one_step:
                assert job.inputSnapshot.model.inputRules.profile == 'fasth3-omni'
                from opendirector.media.probe import probe_file
                assert len(media.facts(raw)['times']) == 107
                assert job.technicalCheck.facts['durationMs'] == probe_file(raw, 'video')['durationMs']
                assert job.technicalCheck.facts['durationMs'] == pytest.approx(107 * 1000 / 24, abs=1)
                restored = tmp_path/'fasth3-restored.mp4'
                service.copy(doc.projectId,row.result,restored)
                assert media.facts(restored)['duration'] == pytest.approx(0.5)
            assert f'[{index*.5:.9f}, {(index+1)*.5:.9f})' not in row.prompt
            assert 'Do not add a turn' in row.prompt
            assert 'back of head and shoulders' in job.inputSnapshot.spec.prompt.lower()
            assert json.loads(row.analysis)['sceneMilestones'] == milestones
            record = json.loads(row.analysis)
            binding = row.segment.bindings[0]
            assert record['objects'][0]['targetCharacterId'] == str(binding.characterId)
            assert record['objects'][0]['anchorIds'] == [str(binding.anchors[0].id)]
            if invalid_writer_output:
                assert record['objects'][0]['closeUpEdits'] == [close_up_edit]
                assert record['objects'][0]['fullBodyScale'] == [scale_edit]
                assert record['objects'][0]['opticalMatch'] == [optics_edit]
                assert record['wideShotSummary'] == wide_summary
                assert wide_summary in row.prompt.split('summary:')[1].split('retention_analysis:')[0]
                assert job.inputSnapshot.spec.prompt.count(wide_summary) == 1
                for line in (close_up_line, scale_line, optics_line):
                    assert job.inputSnapshot.spec.prompt.count(line) == 1
            else:
                assert not {'closeUpEdits', 'fullBodyScale', 'opticalMatch'} & record['objects'][0].keys()
                assert 'wideShotSummary' not in record and wide_summary not in row.prompt
                assert 'extreme close-ups only' not in job.inputSnapshot.spec.prompt
            assert record['shotCuts'] == [dict(time=milestones[0]['time'], description='Cut to a close view of [A].')]
            cut = next(line for line in row.prompt.splitlines() if line.startswith('[Shot 2] At '))
            assert cut.endswith('Cut to a close view of <Subject 1>.')
            assert cut in writer_payloads[-1]['draft']
            dialogue = json.loads(row.analysis)['dialogueTimeline']
            assert [(item['start'], item['end'], item['sourceLabel']) for item in dialogue] == [
                (0.68, 1.27, 'A'), (2.8, 3.42, None)]
            assert 'At about 0.68–1.27s, only <Subject 1> (S1) speaks this line' in job.inputSnapshot.spec.prompt
            assert '2.80–3.42s, only' not in job.inputSnapshot.spec.prompt
            assert 'From 2.80s until 3.42s, preserve the source audio' in job.inputSnapshot.spec.prompt
            for cue in milestones:
                line = (f'At about {cue["time"]:.3f}s in the input clip, match this source transition: '
                        + cue['description'].replace('[A]', '<Subject 1>'))
                assert job.inputSnapshot.spec.prompt.count(line) == 1
            assert json.loads(row.analysis)['motionOnsets'] == [dict(time=milestones[0]['time'],
                description='[A] begins to move left.', holdStart=0,
                hold='[A] stays at the right with a slight head movement.')]
            prompt = job.inputSnapshot.spec.prompt
            hold = f'From 0.000s until {milestones[0]["time"]:.3f}s of the input clip'
            onset = f'Begin this change only at about {milestones[0]["time"]:.3f}s of the input clip: <Subject 1> begins to move left.'
            assert prompt.count(hold) == prompt.count(onset) == 1
            assert prompt.index(hold) < prompt.index(onset) < prompt.index('The railing begins to occlude')
            if analyzer_model:
                staged = tmp_path/'staged.mp4'
                service.copy(doc.projectId,row.prepared,staged)
                assert clip.read_bytes() == staged.read_bytes()
                observation = dict(time=2.731,description='Looks up')
                analysis = json.loads(row.analysis)
                assert analysis['timebase'] == 'reference-video'
                assert analysis['sceneContinuity'] == scene
                assert analysis['objects'][0]['actionContinuity'] == continuity
                assert analysis['objects'][0]['visibilityTransition'] == visibility
                assert analysis['objects'][0]['appearanceEdits'] == appearance_edit
                assert analysis['objects'][0]['temporalObservations'] == [observation]
                assert analysis['objects'][0]['endingObservations'] == ['Keeps both feet planted']
                payload, = writer_payloads
                assert 'Keeps both feet planted' in payload['draft']
                assert row.prompt.count('At input time 2.731s') == 1
                submitted = job.inputSnapshot.spec.prompt
                assert submitted.index(appearance_edit) < submitted.index('The railing begins to occlude')
                assert '<Subject 1> is the target from <Picture 1>: Target appearance.' in submitted
                assert ('When the face of <Subject 2> becomes visible from a turn or occlusion, '
                        'render the facial shape and features of <Subject 1> from the first visible frame') in submitted
                if invalid_writer_output:
                    assert writer_attempts[0] == writer_attempts[1]
                    assert submitted == payload['draft']
                    assert continuity in submitted and 'Target appearance' in submitted
                else:
                    assert continuity not in row.prompt
                    assert person_edit in row.prompt
                    assert submitted.index(person_edit) < submitted.index('An object briefly hides <Subject 1>')
                    assert f'<Subject 1>: {visibility_edit}' in submitted
                summary = submitted.split('summary:\n', 1)[1].split('retention_analysis:', 1)[0]
                assert 'first visible output frame and in every frame where they are visible' in summary
                assert 'reappearances after occlusion' in summary and 'only to identify the source people' in summary
                assert submitted.count('An object briefly hides <Subject 1>') == 1
                assert 'At input time 4.000s' not in row.prompt
                assert '0.123s' not in submitted
                assert 'the railing leaves the frame' in submitted
            else:
                analysis = json.loads(row.analysis)
                assert analysis['objects'][0]['actionContinuity'] == continuity
                assert analysis['sceneContinuity'] == scene
                assert analysis['objects'][0]['temporalObservations'] == []
                assert len(analysis['sampleTimes']) >= (17 if index else 16)
                assert 'the railing leaves the frame' in job.inputSnapshot.spec.prompt
                assert '0.123s' not in job.inputSnapshot.spec.prompt
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
@pytest.mark.parametrize('failure_mode', [None, 'workshop_keyframe_prompt_write', 'workshop_prompt_harness',
                                          'workshop_analysis_timeout', 'workshop_analysis_harness_model'])
async def test_follow_harness_uses_full_clip_and_keeps_keyframes_when_video_rewrite_fails(project, tmp_path, monkeypatch, failure_mode):
    import base64
    from types import SimpleNamespace
    from opendirector.integrations.model_adapters import OpenAIChat

    service, generation, provider, doc, cid = setup(project, tmp_path)
    image = generation.configs.save('image', 'http://127.0.0.1:12345/v1', 'MiniMax-H3-Image', '',
                                    connection_type='self_hosted', protocol='openai', auth_mode='none')
    pid, eid = doc.projectId, doc.id
    calls, clips = [], []
    keyframe_failure = failure_mode in {'workshop_keyframe_prompt_write', 'workshop_prompt_harness'}
    model_failure = failure_mode == 'workshop_analysis_harness_model'
    working_model = 'fixture-cli-default'
    keyframe_retry_started = asyncio.Event()
    allow_keyframe_retry = asyncio.Event()
    scene = '[A] stays visible with steady framing, then turns.'
    movement = 'Starts still and then turns slightly toward the camera.'

    async def prepare(selection):
        assert selection.runtime == 'codex'
        return selection if selection.runtimeModel else selection.model_copy(update={'runtimeModel': working_model})

    async def rewrite(runtime, model, thinking, messages):
        assert (runtime, thinking) == ('codex', 'high')
        if model_failure and model == 'unsupported-model':
            calls.append('rejected model')
            raise ProjectError('Fixture account rejected the model', 409, code='prompt_optimization_cli_model')
        assert model == working_model
        assert messages[0]['role'] == 'system' and messages[1]['role'] == 'user'
        request = SimpleNamespace(messages=messages[1:])
        parts = messages[1]['content']
        direction = writer_response(request)
        if direction:
            task, payload = writer_fixture(request)
            if task == 'keyframe':
                calls.append('keyframe')
                if keyframe_failure:
                    if calls.count('keyframe') == 1:
                        raise TimeoutError('Fixture keyframe prompt timed out')
                    keyframe_retry_started.set()
                    await allow_keyframe_retry.wait()
                return direction
            assert scene.replace('[A]', '<Subject 1>') in payload['draft']
            calls.append('writer')
            raise ProjectError('Fixture CLI temporarily unavailable', 502)
        calls.append('analysis')
        speech_sheets = sum(part.get('text', '').startswith('Source frame sequence for speaker analysis') for part in parts)
        assert sum(part['type'] == 'image_url' for part in parts) == 2 + speech_sheets
        assert 'Use the inspect_clip tool without arguments first' in parts[0]['text']
        assert 'Inspect up to two short intervals only if' in parts[0]['text']
        video, = [part['video_url']['url'] for part in parts if part['type'] == 'video_url']
        clips.append(base64.b64decode(video.split(',', 1)[1]))
        if failure_mode == 'workshop_analysis_timeout':
            raise TimeoutError('Fixture analysis timed out')
        assert not any('Sampled source frame at original time' in part.get('text', '') for part in parts)
        mappings = json.loads(parts[0]['text'].split('User mapping: ', 1)[1])
        mapping, = mappings
        mixed_id = mapping['sourceObjectId'][:14] + mapping['targetCharacterId'][14:]
        return json.dumps(dict(objects=[dict(sourceObjectId=mixed_id,
            anchorPoses=[dict(anchorId=a['id'], description='Standing') for a in mapping['anchors']],
            sourceDescription='Selected person', targetDescription='Target appearance',
            actionContinuity=movement, temporalObservations=[])],
            sceneContinuity=scene, unresolvedIssues=[]))

    async def unexpected_configured_model(*args):
        pytest.fail('Harness requests must use the CLI path')

    service.cli_prepare, service.cli_rewrite = prepare, rewrite
    monkeypatch.setattr(OpenAIChat, 'chat', unexpected_configured_model)

    async def action(name, **extra):
        current = service.get(pid, eid)
        return await service.action(pid, eid, dict(action=name, operationId=str(uuid4()), revision=current.revision, **extra), project[2])

    try:
        detected = await action('detect')
        sid = str(detected.data.segments[0].id)
        await action('anchor', segmentId=sid, characterId=str(cid), time=.2, box=dict(x=.1, y=.1, width=.6, height=.8))
        await action('settings', settings={'followHarnessModel': True, 'imageModelId': image['id']})
        for expected, extra in [('workshop_harness_selection', {}),
                                ('workshop_harness_unsupported', {'assistantModel': {'runtime': 'deepseek'}})]:
            with pytest.raises(ProjectError) as rejected:
                await action('generate', segmentId=sid, **extra)
            assert rejected.value.code == expected
        assert not service.get(pid, eid).data.runs and not calls

        await action('generate', segmentId=sid, useKeyframePreviews=True,
                     assistantModel={'runtime': 'codex', 'thinking': 'high',
                                     **({'runtimeModel': 'unsupported-model'} if model_failure else {})})
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())), 30)
        if model_failure:
            failed, = service.get(pid, eid).data.runs
            assert failed.status == 'failed' and failed.error == failure_mode and not failed.jobId
            assert not provider.calls
            resumed, = (await action('resume', runId=str(failed.id), assistantModel={
                'runtime': 'codex', 'thinking': 'high', 'runtimeModel': working_model})).data.runs
            assert resumed.id == failed.id and resumed.candidateNumber == failed.candidateNumber
            assert resumed.status == 'queued' and resumed.analysisHarness.runtimeModel == working_model
            await asyncio.wait_for(asyncio.gather(*list(service.workers.values())), 30)
        if failure_mode == 'workshop_analysis_timeout':
            failed, = service.get(pid, eid).data.runs
            assert failed.status == 'failed' and failed.error == failure_mode
            assert not failed.analysis and not failed.prompt and not failed.jobId
            assert calls == ['analysis'] and not provider.calls
            return
        if keyframe_failure:
            current = service.get(pid, eid)
            failed, = current.data.runs
            assert failed.status == 'failed' and failed.error == 'workshop_keyframe_prompt_write'
            assert failed.prompt and failed.analysis and not failed.jobId and not provider.calls
            if failure_mode != failed.error:
                previous = failed.model_copy(update={'error': failure_mode})
                service.save(current, {**current.data.model_dump(), 'runs': [previous]}, session=project[2])
            resumed, = (await action('resume', runId=str(failed.id))).data.runs
            assert resumed.status == 'queued' and resumed.error is None
            assert (resumed.id, resumed.prompt, resumed.analysis) == (failed.id, failed.prompt, failed.analysis)
            await asyncio.wait_for(keyframe_retry_started.wait(), 15)
            working, = service.get(pid, eid).data.runs
            assert working.status == 'analyzing' and working.error is None
            assert not provider.calls
            allow_keyframe_retry.set()
            await asyncio.wait_for(asyncio.gather(*list(service.workers.values())), 30)
        result, frame = service.get(pid, eid).data.runs
        assert result.status == 'succeeded' and result.result, (result.error, frame.error)
        assert result.analysisModelId is None and result.analysisHarness.runtimeModel == 'fixture-cli-default'
        assert frame.keyframeOnly and frame.status == 'succeeded' and result.frameReferenceRunIds == (frame.id,)
        person, = json.loads(result.analysis)['objects']
        saved, = result.segment.bindings
        assert (person['sourceObjectId'], person['targetCharacterId'], person['anchorIds']) == (
            str(saved.id), str(saved.characterId), [str(a.id) for a in saved.anchors])
        assert calls == (['rejected model'] if model_failure else []) + ['analysis', 'writer', 'keyframe'] + (['keyframe'] if keyframe_failure else [])
        assert [call['kind'] for call in provider.calls] == ['image', 'video']
        job = generation.get_job(pid, result.jobId)
        assert job.inputSnapshot.references[0].asset == result.prepared
        assert job.inputSnapshot.references[0].asset.kind == 'video'
        assert job.inputSnapshot.references[-1].asset == frame.result
        assert job.inputSnapshot.spec.prompt == provider.calls[-1]['prompt']
        assert '<Picture 2>' in job.inputSnapshot.spec.prompt and '<Picture 2>' not in result.prompt
        assert not result.analysisFrames
        assert json.loads(result.analysis)['objects'][0]['actionContinuity'] == movement
        assert scene.replace('[A]', '<Subject 1>') in result.prompt
        used_clip = tmp_path/'submitted-reference.mp4'
        service.copy(pid, result.prepared, used_clip)
        assert clips == [used_clip.read_bytes()]
    finally:
        await service.close()
        await generation.close()


@pytest.mark.anyio
async def test_batch_admits_all_segments_before_launch_and_replays(project,tmp_path,monkeypatch):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    source=tmp_path/'shots.mp4';scene_colors(source)
    ref=service.stage(doc.projectId,doc,source,uuid4())
    segments=[dict(id=str(uuid4()),start=i*.5,end=(i+1)*.5) for i in range(3)]
    session=project[2]
    doc=service.save(doc,{**doc.data.model_dump(),'source':ref,'duration':1.5,'fps':30,'segments':segments},session=session)
    segment_ids=[s['id'] for s in segments]
    launched=[]
    def launch(pid,eid,run_id):
        assert {str(row.segmentId) for row in service.get(pid,eid).data.runs}==set(segment_ids)
        launched.append(run_id)
        service.update_run(pid,eid,run_id,status='analyzing')
    monkeypatch.setattr(service,'launch',launch)
    try:
        for index, segment_id in enumerate(segment_ids):
            if index==2:
                request=dict(action='generateBatch',operationId=str(uuid4()),revision=doc.revision,segmentIds=segment_ids)
                with pytest.raises(ProjectError,match='框选'):
                    await service.action(doc.projectId,doc.id,request,session)
                assert not launched and not service.get(doc.projectId,doc.id).data.runs
            doc=await service.action(doc.projectId,doc.id,dict(action='anchor',operationId=str(uuid4()),
                revision=doc.revision,segmentId=segment_id,characterId=str(cid),time=index*.5+.2,
                box=dict(x=.1,y=.1,width=.5,height=.8)),session)
        request=dict(action='generateBatch',operationId=str(uuid4()),revision=doc.revision,segmentIds=segment_ids)
        accepted=await service.action(doc.projectId,doc.id,request,session)
        assert [str(row.segmentId) for row in accepted.data.runs]==segment_ids
        assert accepted.revision==doc.revision+1
        assert len({row.requestFingerprint for row in accepted.data.runs})==1
        replay=await service.action(doc.projectId,doc.id,request,session)
        assert [row.id for row in replay.data.runs]==launched
        assert all(row.status=='analyzing' for row in replay.data.runs)
        assert not provider.calls
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
@pytest.mark.parametrize(('legacy', 'upstream_failed'), [(False, False), (True, False), (False, True)])
async def test_length_split_uses_previous_result_tail_in_reference_mode(project, tmp_path, monkeypatch, legacy, upstream_failed):
    from PIL import Image, ImageChops

    service, generation, provider, doc, cid = setup(project, tmp_path)
    pid, eid, session = doc.projectId, doc.id, project[2]
    source = tmp_path / 'long-shot.mp4'
    media.ffmpeg('-f', 'lavfi', '-i', 'color=red:s=160x96:r=30:d=8',
                 '-f', 'lavfi', '-i', 'color=blue:s=160x96:r=30:d=4',
                 '-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0', '-c:v', 'libx264', source)
    reference = service.stage(pid, doc, source, uuid4())
    doc = service.save(doc, {**doc.data.model_dump(), 'source': reference}, session=session)

    async def action(name, **extra):
        return await service.action(pid, eid, dict(action=name, operationId=str(uuid4()),
            revision=service.get(pid, eid).revision, **extra), session)

    async def analyze(doc, row, folder, **kwargs):
        if row.segment.start == 8:
            other_shot.set()
        return '{}', (f'detailed_description:\nSegment {row.segment.start:g}. Keep the original actions and dialogue.'
                      '参考图片只提供身份和外观，禁止把照片、背景、姿势或构图作为首帧、过场或任何输出帧。')

    started, release, other_shot = asyncio.Event(), asyncio.Event(), asyncio.Event()
    submit = provider.generate

    async def generate(config, task, submitted, **kwargs):
        if 'Segment 0.' in task['prompt']:
            started.set()
            await release.wait()
            if upstream_failed:
                raise ProjectError('Mock preceding generation failed', 409)
        return await submit(config, task, submitted, **kwargs)

    monkeypatch.setattr(service, 'analyze', analyze)
    monkeypatch.setattr(provider, 'generate', generate)
    try:
        doc = await action('detect')
        assert [(s.start, s.end, s.continuesShot) for s in doc.data.segments] == [
            (0, 4, False), (4, 8, True), (8, 12, False)]
        if legacy:
            data = doc.data.model_dump(mode='json')
            for segment in data['segments']:
                segment.pop('continuesShot')
            doc = service.save(doc, data, session=session)
        ids = [str(segment.id) for segment in doc.data.segments]
        for i, segment_id in enumerate(ids):
            await action('anchor', segmentId=segment_id, characterId=str(cid), time=4*i+.2,
                         box=dict(x=.1, y=.1, width=.5, height=.8))
        await action('generateBatch', segmentIds=ids[::-1], useKeyframePreviews=False, language='zh')
        await asyncio.wait_for(started.wait(), 15)
        await asyncio.wait_for(other_shot.wait(), 15)
        assert not any('Segment 4.' in task['prompt'] for task in provider.calls)
        release.set()
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())), 30)
        doc = service.get(pid, eid)
        first, second, third = sorted(doc.data.runs, key=lambda row: row.segment.start)
        if upstream_failed:
            assert first.status == 'failed' and second.status == third.status == 'succeeded'
            assert not second.continuityFrame and '首帧参考' not in second.prompt
            assert len(next(task for task in provider.calls if 'Segment 4.' in task['prompt'])['referenceIds']) == 2
            return
        assert [row.status for row in (first, second, third)] == ['succeeded'] * 3, doc.data.runs
        assert not first.continuityFrame and not third.continuityFrame
        assert second.continuityRunId == first.id and second.continuityFrame.kind == 'image'
        task = next(task for task in provider.calls if 'Segment 4.' in task['prompt'])
        assert task['videoMode'] == 'reference'
        assert task['referenceIds'][-1] == str(second.continuityFrame.assetId)
        assert len(task['referenceIds']) == 3 and all(item['role'] == 'reference' for item in task['referenceRoles'])
        assert '<Picture 2> 作为本片段第 0.00 秒的首帧参考' in task['prompt']
        assert '开场构图、人物位置、朝向和光线以这张衔接图为准。' in task['prompt']
        assert '角色卡仅用于提供目标人物的身份和替换范围内的外观。' in task['prompt']
        assert '禁止把照片、背景、姿势或构图作为首帧' not in task['prompt']
        assert 'Keep the original actions and dialogue.' in task['prompt']
        previous, expected, actual = [tmp_path / name for name in ('previous.mp4', 'expected.png', 'actual.png')]
        service.copy(pid, first.result, previous)
        media.frame(previous, media.facts(previous)['times'][-1], expected)
        service.copy(pid, second.continuityFrame, actual)
        assert ImageChops.difference(Image.open(actual), Image.open(expected)).getbbox() is None
    finally:
        release.set()
        await service.close()
        await generation.close()


@pytest.mark.parametrize(('language', 'card_only', 'legacy', 'old_note', 'previous_note', 'keyframe', 'opening'), [
    ('zh', '角色卡仅用于提供目标人物的身份和替换范围内的外观。',
     '参考图片只提供身份和外观，禁止把照片、背景、姿势或构图作为首帧、过场或任何输出帧。',
     '关键帧外观参考 · <Picture 9> 源自输入片段 0.200 秒处。',
     '<Picture 9> 用于视频在 0.200 秒处的人物 A, B, C, D, E 的目标身份、替换范围内的外观和相对站位的参考。',
     '<Picture 6> 用于视频在 3.650 秒处的人物 A, B, C, D, E 的目标身份和相对站位的参考，'
     '姿势、手与道具的接触、动作时序、镜头构图和打光仍逐时刻沿用 <Video 1>。',
     '衔接首帧参考 · 用 <Picture 8> 作为本片段第 0.00 秒的首帧参考'),
    ('en', 'Character cards supply only the target identity and appearance within the replacement scope.',
     'The pictures provide identity and appearance only. Never output a reference photo, its background, pose, or composition as an opening, transition, or other frame.',
     'Keyframe appearance reference · <Picture 9> comes from input time 0.200s.',
     '<Picture 9> is a reference for the target identity, appearance within the edit scope, and relative placement of people A, B, C, D, E at 0.200s in the video.',
     '<Picture 6> is a reference for the target identity and relative placement of people A, B, C, D, E at 3.650s in the video. '
     'Continue to follow <Video 1> moment by moment for poses, hand contact with props, action timing, framing, and lighting.',
     'Opening continuity reference · Use <Picture 8> as the opening-frame reference at 0.00s.'),
])
def test_continuity_prompt_preserves_reference_roles_when_rebinding(language, card_only, legacy, old_note, previous_note, keyframe, opening):
    from opendirector.integrations.character_replacement_prompt import continuity_prompt, keyframe_references, source_view_rule

    generated = source_view_rule(language)
    assert card_only in generated and legacy not in generated
    draft = f'detailed_description:\r\n{old_note}\r\n{previous_note}\r\n{generated.replace(card_only, legacy)}\r\noverall_soundscape:\r\nFollow the source.'
    references = [(6, 3.65, 'A, B, C, D, E'), (7, 9.956, 'A, B, C, D, E')]
    draft = keyframe_references(draft, references, language)
    current = continuity_prompt(draft, 8, language)

    details = current.splitlines()
    assert details[0] == 'detailed_description:'
    assert details[1].startswith(opening)
    assert details[2] == keyframe
    assert details[3] == keyframe.replace('<Picture 6>', '<Picture 7>').replace('3.650', '9.956')
    assert old_note not in draft and previous_note not in draft
    assert draft == keyframe_references(draft, references, language)
    assert card_only in current and legacy not in current
    assert current == continuity_prompt(current, 8, language)
    reused = continuity_prompt(current)
    assert opening not in reused and keyframe in reused and card_only in reused
    assert keyframe not in keyframe_references(reused, (), language)


@pytest.mark.anyio
@pytest.mark.parametrize(('change_rules', 'unsent'), [(False, False), (True, False), (False, True)])
async def test_video_submit_failure_recovery(project,tmp_path,monkeypatch,change_rules,unsent):
    from opendirector.integrations.generation_errors import transport_failure
    from opendirector.integrations.model_adapters import OpenAIChat
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid,eid=doc.projectId,doc.id
    started,release=asyncio.Event(),asyncio.Event()
    provider_generate=provider.generate
    analysis_calls = []

    async def chat(self,config,request):
        if response := writer_response(request):
            return response
        analysis_calls.append(request)
        mappings=json.loads(request.messages[0]['content'][0]['text'].split('User mapping: ', 1)[1])
        return json.dumps(dict(objects=[dict(sourceObjectId=m['sourceObjectId'],targetCharacterId=m['targetCharacterId'],
            anchorIds=[a['id'] for a in m['anchors']],sourceDescription='A person in a blue shirt',
            targetDescription='A person in a white shirt',temporalObservations=[]) for m in mappings],
            preservationRules=[],unresolvedIssues=[]))

    async def submit(config,task,submitted,**kwargs):
        if not provider.calls:
            provider.calls.append(task)
            started.set()
            await release.wait()
            raise transport_failure('submit', timeout=not unsent, kind='ConnectError' if unsent else None)
        if unsent and len(provider.calls) == 1:
            provider.calls.append(task)
            raise transport_failure('submit', kind='ConnectError')
        return await provider_generate(config,task,submitted,**kwargs)

    def request(action, **fields):
        return dict(action=action,operationId=str(uuid4()),revision=service.get(pid,eid).revision,**fields)

    async def act(value):
        return await service.action(pid,eid,value,project[2])

    monkeypatch.setattr(OpenAIChat,'chat',chat)
    monkeypatch.setattr(provider,'generate',submit)
    try:
        detected=await act(request('detect'))
        sid=str(detected.data.segments[0].id)
        await act(request('anchor',segmentId=sid,characterId=str(cid),time=.2,
                          box=dict(x=.1,y=.1,width=.5,height=.8)))
        initial=await act(request('generate',segmentId=sid,useKeyframePreviews=False))
        rid=str(initial.data.runs[-1].id)
        await asyncio.wait_for(started.wait(),30)
        with pytest.raises(ProjectError) as running:
            await act(request('generate',segmentId=sid,useKeyframePreviews=False))
        assert running.value.code=='workshop_active'
        release.set()
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        failed=service.get(pid,eid).data.runs[-1]
        old_job=generation.get_job(pid,failed.jobId)
        if unsent:
            from filelock import Timeout
            assert (failed.status, failed.error) == ('failed', 'workshop_video_not_sent')
            assert old_job.recovery == 'submit' and old_job.resumeAllowed and not old_job.externalTaskId
            resume = request('resume', runId=rid)
            get_job = generation.get_job
            lock_timeouts = []

            def busy_job(project_id, job_id):
                if not lock_timeouts:
                    lock_timeouts.append(job_id)
                    raise Timeout('catalog.lock')
                return get_job(project_id, job_id)

            monkeypatch.setattr(generation, 'get_job', busy_job)
            accepted = await act(resume)
            assert [str(row.id) for row in accepted.data.runs] == [rid]
            await asyncio.wait_for(asyncio.gather(*list(service.workers.values())), 30)
            ready = service.get(pid, eid).data.runs[-1]
            assert ready.status == 'succeeded' and ready.jobId == old_job.id
            assert ready.prepared == failed.prepared and ready.prompt == failed.prompt
            assert len(lock_timeouts) == 1 and len(provider.calls) == 3 and len(analysis_calls) == 1
            return
        assert (failed.status,failed.error)==('failed','workshop_submission_unknown')
        assert old_job.recovery=='review' and not old_job.externalTaskId
        with pytest.raises(ProjectError) as resume:
            await act(request('resume',runId=rid))
        assert resume.value.code=='workshop_submission_unknown'
        for run_ids in ([],[str(uuid4())]):
            with pytest.raises(ProjectError) as retry:
                await act(request('generate',segmentId=sid,useKeyframePreviews=False,runIds=run_ids))
            assert retry.value.code=='workshop_submission_unknown' and retry.value.details=={'runIds':[rid]}
        assert len(provider.calls)==1
        if change_rules:
            latest = service.get(pid, eid)
            data = latest.data.model_dump(mode='json')
            data['segments'][0]['rules'] = 'Preserve the wall and floor.'
            await act(request('save', data=data))
        confirmed=request('generate',segmentId=sid,useKeyframePreviews=False,runIds=[rid])
        accepted=await act(confirmed)
        assert [str(row.id) for row in accepted.data.runs]==[confirmed['operationId']]
        if not change_rules:
            reused=accepted.data.runs[-1]
            assert reused.prompt == failed.prompt and reused.prepared == failed.prepared
        else:
            assert not accepted.data.runs[-1].prompt and not accepted.data.runs[-1].prepared
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        ready=await act(confirmed)
        assert ready.data.runs[-1].status=='succeeded'
        assert ready.data.runs[-1].jobId!=old_job.id
        assert generation.get_job(pid,old_job.id).recovery=='review'
        assert len(provider.calls)==2
        assert len(analysis_calls) == (2 if change_rules else 1)
    finally:
        release.set()
        await service.close();await generation.close()


@pytest.mark.anyio
async def test_ark_workshop_freezes_authorized_asset_ids(project, tmp_path, monkeypatch):
    from PIL import Image
    from opendirector.integrations.model_adapters import OpenAIChat

    async def chat(self, config, request):
        if response := writer_response(request):
            return response
        instruction = request.messages[0]['content'][0]['text']
        mappings = json.loads(instruction.split('User mapping: ', 1)[1])
        return json.dumps(dict(objects=[
            dict(sourceObjectId=m['sourceObjectId'], targetCharacterId=m['targetCharacterId'],
                 anchorIds=[a['id'] for a in m['anchors']], sourceDescription='A person in a blue shirt',
                 targetDescription='A person in a white shirt', temporalObservations=[])
            for m in mappings], preservationRules=[], unresolvedIssues=[]))

    monkeypatch.setattr(OpenAIChat, 'chat', chat)
    service, generation, provider, doc, character = setup(project, tmp_path)
    pid, eid = doc.projectId, doc.id

    async def act(action, **fields):
        return await service.action(pid, eid, dict(action=action, operationId=str(uuid4()),
            revision=service.get(pid, eid).revision, **fields), project[2])

    try:
        model = generation.configs.save('video', 'https://ark.cn-beijing.volces.com/api/plan/v3',
            'doubao-seedance-2.0-mini', 'fixture-key', protocol='volcengine', capability_auto_check=False)
        picture_path = tmp_path/'authorized.png'
        Image.new('RGB', (640, 640), 'green').save(picture_path)
        picture = service.stage(pid, doc, picture_path, uuid4())
        settings = doc.data.model_dump(mode='json')
        settings['videoModelId'] = model['id']
        settings['characters'][0].update(images=[picture.model_dump(mode='json')], mainImageId=str(picture.assetId))
        await act('save', data=settings)
        detected = await act('detect')
        sid = str(detected.data.segments[0].id)
        marked = await act('anchor', segmentId=sid, characterId=str(character), time=.2,
            box=dict(x=.1, y=.1, width=.5, height=.8))
        with pytest.raises(ProjectError) as missing:
            await act('generate', segmentId=sid, useKeyframePreviews=False)
        assert missing.value.code == 'workshop_ark_source_required' and not provider.calls

        downloaded = tmp_path/'seedance-reference.mp4'
        downloaded.write_bytes(await asyncio.to_thread(service.ark_source_clip, pid, eid, UUID(sid)))
        assert abs(media.facts(downloaded)['duration'] - 4) < .08
        settings = marked.data.model_dump(mode='json')
        settings['segments'][0]['arkReferences'] = dict(video='asset-video-approved',
            images={str(picture.assetId): 'asset-image-approved'})
        await act('save', data=settings)
        accepted = await act('generate', segmentId=sid, useKeyframePreviews=False)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())), 40)
        run = service.get(pid, eid).data.runs[-1]
        assert run.id == accepted.data.runs[-1].id and run.status == 'succeeded', run.error
        job = generation.get_job(pid, run.jobId)
        mapping = {run.prepared.assetId: 'asset-video-approved', picture.assetId: 'asset-image-approved'}
        assert job.inputSnapshot.spec.arkReferenceAssetIds == mapping
        assert provider.calls[0]['arkReferenceAssetIds'] == {str(key): value for key, value in mapping.items()}
    finally:
        await service.close()
        await generation.close()


@pytest.mark.anyio
async def test_settings_patch_preserves_existing_workshop_and_replays(project,tmp_path):
    service,generation,_,doc,_=setup(project,tmp_path)
    try:
        change=dict(action='settings', operationId=str(uuid4()), revision=doc.revision,
                    settings={'analysisModelId':None, 'resolution':'480P'})
        result=await service.action(doc.projectId,doc.id,change,project[2])
        assert result.revision==doc.revision+1 and result.data.analysisModelId is None
        assert result.data.resolution=='480P'
        assert result.data.operations[change['operationId']]
        assert result.data.model_dump(exclude={'operations','analysisModelId','resolution'}) == doc.data.model_dump(exclude={'operations','analysisModelId','resolution'})
        assert await service.action(doc.projectId,doc.id,change,project[2])==result
        with pytest.raises(ProjectError) as conflict:
            await service.action(doc.projectId,doc.id,{**change,'operationId':str(uuid4())},project[2])
        assert conflict.value.code=='workshop_conflict'
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
async def test_conflicts_locks_and_unsupported_model_are_preflight(project,tmp_path):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    try:
        with pytest.raises(ProjectError,match='修改'):
            await service.action(doc.projectId,doc.id,dict(action='detect',operationId=str(uuid4()),revision=doc.revision-1),project[2])
        doc=await service.action(doc.projectId,doc.id,dict(action='detect',operationId=str(uuid4()),revision=doc.revision),project[2])
        with pytest.raises(ProjectError,match='框选'):
            service.plan(doc.data,doc.data.segments[0])
        assert not provider.calls
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
@pytest.mark.parametrize('seconds',[.49,.5])
async def test_actual_frame_duration_controls_both_entrypoints(project,tmp_path,seconds):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    path=tmp_path/'boundary.mp4'
    media.ffmpeg('-f','lavfi','-i','color=blue:s=64x64:r=100','-t',seconds,'-c:v','libx264','-pix_fmt','yuv420p',path)
    source=service.stage(doc.projectId,doc,path,uuid4())
    doc=service.save(doc,{**doc.data.model_dump(),'source':source,'duration':0,'segments':[]})
    try:
        async def action(name,**extra):
            d=service.get(doc.projectId,doc.id)
            return await service.action(doc.projectId,doc.id,dict(action=name,operationId=str(uuid4()),revision=d.revision,**extra),project[2])
        if seconds<.5:
            for name,extra in [('detect',{}),('generate',{'segmentId':str(uuid4())})]:
                with pytest.raises(ProjectError) as failure:
                    await action(name,**extra)
                assert failure.value.code=='workshop_short'
        else:
            doc=await action('detect')
            assert doc.data.duration==.5 and len(doc.data.segments)==1
            doc=await action('anchor',segmentId=str(doc.data.segments[0].id),characterId=str(cid),time=.1,box=dict(x=.1,y=.1,width=.5,height=.5))
            assert service.plan(doc.data,doc.data.segments[0])[1]==4
        assert not provider.calls
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
async def test_agent_service_shares_revisions_and_locks(project,tmp_path):
    from opendirector.agent.tools import AgentTools
    service,generation,provider,doc,cid=setup(project,tmp_path)
    generation.character_workshop=service
    agent=AgentTools(service.projects,generation,generation.configs)
    async def call(value):
        return await agent.execute(doc.projectId,uuid4(),project[2],str(uuid4()),'workshop',dict(editorId=str(doc.id),request=value),[],None,'codex')
    try:
        request=dict(action='detect',operationId=str(uuid4()),revision=doc.revision)
        value=await call(request)
        assert value==service.get(doc.projectId,doc.id).model_dump(mode='json')
        assert await call(request)==value
        current=service.get(doc.projectId,doc.id)
        node=service.projects.snapshot(doc.projectId).canvasItems[0]
        assert send(service.projects,doc.projectId,'canvas.update',session=project[2],versions=[ver('canvas_item',node)],itemId=node.id,locked=True).status=='applied'
        with pytest.raises(ProjectError):
            await call(dict(action='save',operationId=str(uuid4()),revision=current.revision,data={**current.data.model_dump(mode='json'),'rules':'changed'}))
        assert not provider.calls
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
@pytest.mark.parametrize('split', [False, True])
async def test_agent_tool_runs_generation_adoption_and_timeline_return(project,tmp_path,monkeypatch,split):
    from opendirector.agent.tools import AgentTools
    from opendirector.integrations.model_adapters import OpenAIChat
    service,generation,provider,doc,cid=setup(project,tmp_path)
    generation.character_workshop=service
    agent=AgentTools(service.projects,generation,generation.configs)
    pid=doc.projectId
    async def call(value):
        return await agent.execute(pid,uuid4(),project[2],str(uuid4()),'workshop',
                                   dict(editorId=str(doc.id),request=value),[],None,'codex')
    async def chat(self,config,request):
        if response:=writer_response(request):
            return response
        text=request.messages[0]['content'][0]['text']
        mappings=json.loads(text.split('User mapping: ',1)[1])
        return json.dumps(dict(objects=[dict(
            sourceObjectId=m['sourceObjectId'],targetCharacterId=m['targetCharacterId'],
            anchorIds=[a['id'] for a in m['anchors']],sourceDescription='Source person',
            targetDescription='Target person',temporalObservations=[]) for m in mappings],
            preservationRules=[],unresolvedIssues=[]))
    monkeypatch.setattr(OpenAIChat,'chat',chat)
    try:
        detected=await call(dict(action='detect',operationId=str(uuid4()),revision=doc.revision))
        sid=str(detected['data']['segments'][0]['id'])
        anchored=await call(dict(action='anchor',operationId=str(uuid4()),revision=detected['revision'],
            segmentId=sid,characterId=str(cid),time=.2,box=dict(x=.1,y=.1,width=.5,height=.5)))
        await call(dict(action='generate',operationId=str(uuid4()),revision=anchored['revision'],segmentId=sid))
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        current=service.get(pid,doc.id)
        run=current.data.runs[-1]
        assert run.status=='succeeded',run.error
        adopted=await call(dict(action='adopt',operationId=str(uuid4()),revision=current.revision,
            segmentId=sid,runId=str(run.id)))
        exported=await call(dict(action='exportTimeline',operationId=str(uuid4()),revision=adopted['revision']))
        assert exported['revision']==adopted['revision']+1
        state=service.projects.snapshot(pid)
        node=next(i for i in state.canvasItems if i.kind=='timeline')
        timeline=next(d for d in state.editorDocuments if d.id==node.binding.objectRef.id)
        assert timeline.data.tracks[0].clips[0].resource.asset.assetId==run.result.assetId
        assert timeline.data.tracks[1].kind=='audio'
        from PIL import Image
        from opendirector.infrastructure.creation_projects import CreationProjects
        from opendirector.infrastructure.local_projects import LocalProjects

        path = tmp_path / 'replacement.png'
        Image.new('RGB', (64, 64), 'blue').save(path)
        picture = service.stage(pid, doc, path, uuid4())
        if split:
            exported = await call(dict(action='split', operationId=str(uuid4()), revision=exported['revision'],
                                       segmentId=sid, time=.4))
            right = exported['data']['segments'][1]
            assert not right['bindings'] and right['resultClips'][0]['runId'] == str(run.id)
        data = exported['data']
        data['characters'][0]['images'].append(picture.model_dump(mode='json'))
        changed = await call(dict(action='save', operationId=str(uuid4()), revision=exported['revision'], data=data))
        assert not changed['data']['segments'][0].get('adoptedRunId')
        with pytest.raises(ProjectError) as rejected:
            await call(dict(action='adopt', operationId=str(uuid4()), revision=changed['revision'],
                            segmentId=sid, runId=str(run.id)))
        assert rejected.value.code == 'workshop_conflict'
        operation = uuid4()
        await call(dict(action='exportTimeline', operationId=str(operation), revision=changed['revision']))
        reopened = CreationProjects(LocalProjects(service.projects.local.repository)).snapshot(pid)
        documents = {item.id: item for item in reopened.editorDocuments}
        assert not documents[doc.id].data.segments[0].adoptedRunId
        assert documents[timeline.id] == timeline
        latest = documents[uuid5(operation, 'timeline-document')]
        assert all(clip.resource.asset == current.data.source for clip in latest.data.tracks[0].clips)
        if split:
            assert not documents[doc.id].data.segments[1].resultClips
            assert documents[doc.id].data.runs[-1].result == run.result
        assert latest.data.tracks[1].kind == 'audio'
        assert len(provider.calls)==1
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
async def test_character_reference_change_invalidates_candidates(project,tmp_path,monkeypatch):
    from opendirector.integrations.model_adapters import OpenAIChat
    from PIL import Image
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid=doc.projectId
    async def action(name,**extra):
        current=service.get(pid,doc.id)
        return await service.action(pid,doc.id,dict(action=name,operationId=str(uuid4()),
            revision=current.revision,**extra),project[2])
    async def chat(self,config,request):
        if response:=writer_response(request):
            return response
        text=request.messages[0]['content'][0]['text']
        mappings=json.loads(text.split('User mapping: ',1)[1])
        return json.dumps(dict(objects=[dict(
            sourceObjectId=m['sourceObjectId'],targetCharacterId=m['targetCharacterId'],
            anchorIds=[a['id'] for a in m['anchors']],sourceDescription='Source person',
            targetDescription='Target person',temporalObservations=[]) for m in mappings],
            preservationRules=[],unresolvedIssues=[]))
    monkeypatch.setattr(OpenAIChat,'chat',chat)
    try:
        detected=await action('detect')
        sid=str(detected.data.segments[0].id)
        await action('anchor',segmentId=sid,characterId=str(cid),time=.2,
            box=dict(x=.1,y=.1,width=.5,height=.5))
        await action('generate',segmentId=sid)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        current=service.get(pid,doc.id)
        run=current.data.runs[-1]
        assert run.status=='succeeded',run.error
        selected=await action('selectCandidate',segmentId=sid,runId=str(run.id))
        assert selected.data.segments[0].selectedRunId==run.id
        current=service.get(pid,doc.id)
        picture_path=tmp_path/'new-reference.png'
        Image.new('RGB',(64,64),'blue').save(picture_path)
        picture=service.stage(pid,doc,picture_path,uuid4())
        data=current.data.model_dump(mode='json')
        data['characters'][0]['images'].append(picture.model_dump(mode='json'))
        assert service.matching_prompt(current.data,current.data.segments[0]) == run
        changed=await action('save',data=data)
        assert service.matching_prompt(changed.data,changed.data.segments[0]) is None
        for key in ('adoptedRunId', 'selectedRunId'):
            stale = changed.data.segments[0].model_dump(mode='json')
            stale[key] = str(run.id)
            with pytest.raises(ProjectError) as saved:
                await action('save',segment=stale)
            assert saved.value.code=='workshop_conflict'
            full = changed.data.model_dump(mode='json')
            full['segments'][0][key] = str(run.id)
            with pytest.raises(ProjectError) as saved:
                await action('save',data=full)
            assert saved.value.code=='workshop_conflict'
        assert not changed.data.segments[0].selectedRunId
        assert not changed.data.segments[0].adoptedRunId
        with pytest.raises(ProjectError) as selected:
            await action('selectCandidate',segmentId=sid,runId=str(run.id))
        assert selected.value.code=='workshop_conflict'
        with pytest.raises(ProjectError) as adopted:
            await action('adopt',segmentId=sid,runId=str(run.id))
        assert adopted.value.code=='workshop_conflict'
        await action('generate',segmentId=sid)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        current=service.get(pid,doc.id)
        fresh=current.data.runs[-1]
        assert fresh.status=='succeeded',fresh.error
        others=[str(r.id) for r in current.data.runs if r.kind=='video' and r.id!=fresh.id]
        adopted=await action('adopt',segmentId=sid,runId=str(fresh.id),discardRunIds=tuple(others))
        assert adopted.data.segments[0].adoptedRunId==fresh.id
        picture_path=tmp_path/'third-reference.png'
        Image.new('RGB',(64,64),'green').save(picture_path)
        third=service.stage(pid,doc,picture_path,uuid4())
        data=adopted.data.model_dump(mode='json')
        data['characters'][0]['images'].append(third.model_dump(mode='json'))
        changed=await action('save',data=data)
        assert not changed.data.segments[0].selectedRunId
        assert not changed.data.segments[0].adoptedRunId
        await action('exportTimeline')
        state=service.projects.snapshot(pid)
        node=next(item for item in reversed(state.canvasItems) if item.kind=='timeline')
        timeline=next(doc for doc in state.editorDocuments if doc.id==node.binding.objectRef.id)
        assert timeline.data.tracks[0].clips[0].resource.asset.assetId==changed.data.source.assetId
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
async def test_binding_change_clears_and_rejects_stale_candidates(project,tmp_path,monkeypatch):
    from opendirector.integrations.model_adapters import OpenAIChat
    from PIL import Image
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid=doc.projectId
    other_cid=uuid4()
    async def action(name,**extra):
        current=service.get(pid,doc.id)
        return await service.action(pid,doc.id,dict(action=name,operationId=str(uuid4()),
            revision=current.revision,**extra),project[2])
    async def chat(self,config,request):
        if response:=writer_response(request):
            return response
        text=request.messages[0]['content'][0]['text']
        mappings=json.loads(text.split('User mapping: ',1)[1])
        return json.dumps(dict(objects=[dict(
            sourceObjectId=m['sourceObjectId'],targetCharacterId=m['targetCharacterId'],
            anchorIds=[a['id'] for a in m['anchors']],sourceDescription='Source person',
            targetDescription='Target person',temporalObservations=[]) for m in mappings],
            preservationRules=[],unresolvedIssues=[]))
    monkeypatch.setattr(OpenAIChat,'chat',chat)
    try:
        image=tmp_path/'second-character.png'
        Image.new('RGB',(64,64),'green').save(image)
        picture=service.stage(pid,doc,image,uuid4())
        data=doc.data.model_dump(mode='json')
        data['characters'].append(dict(id=str(other_cid),name='Other',images=[picture.model_dump(mode='json')],
            mainImageId=str(picture.assetId)))
        await action('save',data=data)
        detected=await action('detect')
        sid=str(detected.data.segments[0].id)
        await action('anchor',segmentId=sid,characterId=str(cid),time=.2,
            box=dict(x=.1,y=.1,width=.5,height=.5))
        await action('generate',segmentId=sid)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        current=service.get(pid,doc.id)
        run=current.data.runs[-1]
        assert run.status=='succeeded',run.error
        await action('selectCandidate',segmentId=sid,runId=str(run.id))
        current=service.get(pid,doc.id)
        segment=current.data.segments[0].model_dump(mode='json')
        for binding in segment['bindings']:
            binding['characterId']=str(other_cid)
        changed=await action('save',segment=segment)
        assert not changed.data.segments[0].selectedRunId
        for key in ('adoptedRunId', 'selectedRunId'):
            full=changed.data.model_dump(mode='json')
            full['segments'][0][key]=str(run.id)
            with pytest.raises(ProjectError) as saved:
                await action('save',data=full)
            assert saved.value.code=='workshop_conflict'
        with pytest.raises(ProjectError) as selected:
            await action('selectCandidate',segmentId=sid,runId=str(run.id))
        assert selected.value.code=='workshop_conflict'
        with pytest.raises(ProjectError) as adopted:
            await action('adopt',segmentId=sid,runId=str(run.id))
        assert adopted.value.code=='workshop_conflict'
        segment=changed.data.segments[0].model_dump(mode='json')
        for binding in segment['bindings']:
            binding['characterId']=str(cid)
        restored=await action('save',segment=segment)
        await action('selectCandidate',segmentId=sid,runId=str(run.id))
        anchor_id=str(restored.data.segments[0].bindings[0].anchors[0].id)
        await action('anchorBox',segmentId=sid,anchorId=anchor_id,
            box=dict(x=.2,y=.2,width=.4,height=.4))
        current=service.get(pid,doc.id)
        assert not current.data.segments[0].selectedRunId
        with pytest.raises(ProjectError) as selected:
            await action('selectCandidate',segmentId=sid,runId=str(run.id))
        assert selected.value.code=='workshop_conflict'
        await action('exportTimeline')
        state=service.projects.snapshot(pid)
        node=next(item for item in reversed(state.canvasItems) if item.kind=='timeline')
        timeline=next(doc for doc in state.editorDocuments if doc.id==node.binding.objectRef.id)
        assert timeline.data.tracks[0].clips[0].resource.asset.assetId==changed.data.source.assetId
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
async def test_delete_anchor_clears_adopted_result(project,tmp_path,monkeypatch):
    from opendirector.integrations.model_adapters import OpenAIChat
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid=doc.projectId
    async def action(name,**extra):
        current=service.get(pid,doc.id)
        return await service.action(pid,doc.id,dict(action=name,operationId=str(uuid4()),
            revision=current.revision,**extra),project[2])
    monkeypatch.setattr(OpenAIChat,'chat',workshop_chat)
    try:
        detected=await action('detect')
        sid=str(detected.data.segments[0].id)
        anchored=await action('anchor',segmentId=sid,characterId=str(cid),time=.2,
            box=dict(x=.1,y=.1,width=.5,height=.5))
        await action('generate',segmentId=sid)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        current=service.get(pid,doc.id)
        run=current.data.runs[-1]
        assert run.status=='succeeded',run.error
        adopted=await action('adopt',segmentId=sid,runId=str(run.id))
        assert adopted.data.segments[0].adoptedRunId==run.id
        anchor_id=str(anchored.data.segments[0].bindings[0].anchors[0].id)
        changed=await action('deleteAnchor',segmentId=sid,anchorId=anchor_id)
        assert not changed.data.segments[0].adoptedRunId
        assert not changed.data.segments[0].selectedRunId
        with pytest.raises(ProjectError) as selected:
            await action('selectCandidate',segmentId=sid,runId=str(run.id))
        assert selected.value.code=='workshop_conflict'
        with pytest.raises(ProjectError) as adopted_again:
            await action('adopt',segmentId=sid,runId=str(run.id))
        assert adopted_again.value.code=='workshop_conflict'
        await action('exportTimeline')
        state=service.projects.snapshot(pid)
        node=next(item for item in reversed(state.canvasItems) if item.kind=='timeline')
        timeline=next(doc for doc in state.editorDocuments if doc.id==node.binding.objectRef.id)
        assert timeline.data.tracks[0].clips[0].resource.asset.assetId==changed.data.source.assetId
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
async def test_segment_timing_change_clears_adopted_result(project,tmp_path,monkeypatch):
    from opendirector.integrations.model_adapters import OpenAIChat
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid=doc.projectId
    async def action(name,**extra):
        current=service.get(pid,doc.id)
        return await service.action(pid,doc.id,dict(action=name,operationId=str(uuid4()),
            revision=current.revision,**extra),project[2])
    monkeypatch.setattr(OpenAIChat,'chat',workshop_chat)
    try:
        detected=await action('detect')
        sid=str(detected.data.segments[0].id)
        await action('anchor',segmentId=sid,characterId=str(cid),time=.2,
            box=dict(x=.1,y=.1,width=.5,height=.5))
        await action('generate',segmentId=sid)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        current=service.get(pid,doc.id)
        run=current.data.runs[-1]
        assert run.status=='succeeded',run.error
        adopted=await action('adopt',segmentId=sid,runId=str(run.id))
        assert adopted.data.segments[0].adoptedRunId==run.id
        data=adopted.data.model_dump(mode='json')
        segments=data['segments']
        if len(segments)>1:
            edge=(segments[0]['start']+segments[1]['end'])/2
            segments[0]['end']=edge
            segments[1]['start']=edge
        else:
            data['duration']=segments[0]['end']/2
            segments[0]['end']=data['duration']
        changed=await action('save',data=data)
        assert not changed.data.segments[0].adoptedRunId
        assert not changed.data.segments[0].selectedRunId
        with pytest.raises(ProjectError) as selected:
            await action('selectCandidate',segmentId=sid,runId=str(run.id))
        assert selected.value.code=='workshop_conflict'
        with pytest.raises(ProjectError) as adopted_again:
            await action('adopt',segmentId=sid,runId=str(run.id))
        assert adopted_again.value.code=='workshop_conflict'
        await action('exportTimeline')
        state=service.projects.snapshot(pid)
        node=next(item for item in reversed(state.canvasItems) if item.kind=='timeline')
        timeline=next(doc for doc in state.editorDocuments if doc.id==node.binding.objectRef.id)
        assert timeline.data.tracks[0].clips[0].resource.asset.assetId==changed.data.source.assetId
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
async def test_source_change_clears_adopted_result(project,tmp_path,monkeypatch):
    from opendirector.integrations.model_adapters import OpenAIChat
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid=doc.projectId
    async def action(name,**extra):
        current=service.get(pid,doc.id)
        return await service.action(pid,doc.id,dict(action=name,operationId=str(uuid4()),
            revision=current.revision,**extra),project[2])
    monkeypatch.setattr(OpenAIChat,'chat',workshop_chat)
    try:
        detected=await action('detect')
        sid=str(detected.data.segments[0].id)
        await action('anchor',segmentId=sid,characterId=str(cid),time=.2,
            box=dict(x=.1,y=.1,width=.5,height=.5))
        await action('generate',segmentId=sid)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        current=service.get(pid,doc.id)
        run=current.data.runs[-1]
        assert run.status=='succeeded',run.error
        adopted=await action('adopt',segmentId=sid,runId=str(run.id))
        assert adopted.data.segments[0].adoptedRunId==run.id
        source_path=tmp_path/'new-source.mp4'
        fixture_media(source_path)
        source=service.stage(pid,doc,source_path,uuid4())
        data=adopted.data.model_dump(mode='json')
        data['source']=source.model_dump(mode='json')
        changed=await action('save',data=data)
        assert not changed.data.segments[0].adoptedRunId
        assert not changed.data.segments[0].selectedRunId
        with pytest.raises(ProjectError) as selected:
            await action('selectCandidate',segmentId=sid,runId=str(run.id))
        assert selected.value.code=='workshop_conflict'
        with pytest.raises(ProjectError) as adopted_again:
            await action('adopt',segmentId=sid,runId=str(run.id))
        assert adopted_again.value.code=='workshop_conflict'
        await action('exportTimeline')
        state=service.projects.snapshot(pid)
        node=next(item for item in reversed(state.canvasItems) if item.kind=='timeline')
        timeline=next(doc for doc in state.editorDocuments if doc.id==node.binding.objectRef.id)
        assert timeline.data.tracks[0].clips[0].resource.asset.assetId==source.assetId
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
async def test_generic_editor_save_cannot_change_workshop_state(project,tmp_path,monkeypatch):
    from opendirector.integrations.model_adapters import OpenAIChat
    service,generation,provider,doc,cid=setup(project,tmp_path)
    store,pid,session=project
    async def action(name,**extra):
        current=service.get(pid,doc.id)
        return await service.action(pid,doc.id,dict(action=name,operationId=str(uuid4()),
            revision=current.revision,**extra),project[2])
    monkeypatch.setattr(OpenAIChat,'chat',workshop_chat)
    try:
        source_path=tmp_path/'new-source.mp4'
        fixture_media(source_path)
        source=service.stage(pid,doc,source_path,uuid4())
        detected=await action('detect')
        sid=str(detected.data.segments[0].id)
        await action('anchor',segmentId=sid,characterId=str(cid),time=.2,
            box=dict(x=.1,y=.1,width=.5,height=.5))
        await action('generate',segmentId=sid)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        current=service.get(pid,doc.id)
        run=current.data.runs[-1]
        assert run.status=='succeeded',run.error
        def rejected(change):
            changed=current.model_dump(mode='json')
            change(changed['data'])
            receipt=send(store,pid,'editor.save',session=session,
                versions=[ver('editor_document',current)],document=changed)
            assert receipt.status=='rejected'
            assert receipt.issues[0].code=='role_restricted'
        rejected(lambda data:data['characters'][0].update(name='Changed'))
        rejected(lambda data:data['segments'][0]['bindings'][0].update(label='B'))
        rejected(lambda data:data['segments'][0].update(selectedRunId=str(run.id)))
        rejected(lambda data:data['segments'][0].update(adoptedRunId=str(run.id)))
        rejected(lambda data:data['segments'][0].update(resultClips=[]))
        changed=current.model_dump(mode='json')
        changed['data']['source']=source.model_dump(mode='json')
        for connection in changed['inputConnections']:
            if connection['slotId']=='source':
                connection['asset']=source.model_dump(mode='json')
        receipt=send(store,pid,'editor.save',session=session,
            versions=[ver('editor_document',current)],document=changed)
        assert receipt.status=='rejected'
        assert receipt.issues[0].code=='role_restricted'
        rejected(lambda data:data['segments'][0].update(intent='keep'))
        def boundary(data):
            segments=data['segments']
            if len(segments)>1:
                edge=(segments[0]['start']+segments[1]['end'])/2
                segments[0]['end']=edge
                segments[1]['start']=edge
            else:
                data['duration']=segments[0]['end']/2
                segments[0]['end']=data['duration']
        rejected(boundary)
        rejected(lambda data:data['segments'][0].update(id=str(uuid4())))
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
async def test_locked_manual_prompt_generates_without_an_analysis_model(project,tmp_path,monkeypatch):
    from opendirector.integrations.model_adapters import OpenAIChat
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid=doc.projectId
    try:
        async def unexpected(*args,**kwargs):
            pytest.fail('No chat model is configured')
        monkeypatch.setattr(OpenAIChat,'chat',unexpected)
        data=doc.data.model_dump(mode='json')
        data['analysisModelId']=None
        data.update(duration=.8,fps=25,width=160,height=96)
        data['segments']=[dict(id=uuid4(),start=0,end=.8,intent='replace',bindings=[dict(
            id=uuid4(),label='A',characterId=str(cid),anchors=[dict(
                id=uuid4(),time=0,decodedTime=0,frame=data['characters'][0]['images'][0],
                x=.1,y=.1,width=.5,height=.5)])],promptLocked=True,
            promptOverride='Manual prompt for <Subject 1>.')]
        doc=service.save(doc,data,session=project[2])
        sid=str(doc.data.segments[0].id)
        await service.action(pid,doc.id,dict(action='generate',operationId=str(uuid4()),revision=doc.revision,
            segmentId=sid),project[2])
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        result=service.get(pid,doc.id).data.runs[-1]
        assert result.status=='succeeded',result.error
        assert result.prompt=='Manual prompt for <Subject 1>.' and not result.analysis
        assert not result.analysisModelId and not result.analysisHarness
        assert len(provider.calls)==1
    finally:
        await service.close();await generation.close()


@pytest.mark.parametrize('language', ['zh', 'en'])
@pytest.mark.parametrize('h3', [True, False])
def test_view_directions_are_independent_and_keep_scope(language, h3):
    from opendirector.integrations.character_replacement_prompt import compile_prompt
    mapping = dict(sourceObjectId='A', label='A', targetImageNumbers=[1], anchors=[dict(inputTime=0)])
    person = dict(sourceObjectId='A', targetCharacterId='B', sourceDescription='Source', targetDescription='Target')
    scale = '维持原片肩宽与头宽比例。' if language == 'zh' else 'Keep the original head to shoulder ratio.'
    optics = '转头时眉眼与领尖同步变柔。' if language == 'zh' else 'During the turn soften the eyes with the collar tip.'

    def render(scope='head', frame=False, **extra):
        return compile_prompt([{**person, **extra}], [mapping], start=0, end=1, seconds=4, h3=h3,
                              frame=frame, language=language, scope=scope)

    both = dict(fullBodyScale=[scale], opticalMatch=[optics])
    assert scale not in render(opticalMatch=[optics])
    assert optics not in render(fullBodyScale=[scale])
    assert render(opticalMatch=[optics]).count(optics) == 1
    assert render(fullBodyScale=[scale]).count(scale) == 1
    assert scale not in render('face', **both) and optics in render('face', **both)
    assert all(cue not in render(frame=True, **both) for cue in (scale, optics))
    assert all(render(**both).count(cue) == 1 for cue in (scale, optics))
    assert render() == render(fullBodyScale=[], opticalMatch=[])
    summary = '台阶前的远景里，两人头部相对肩宽较小。' if language == 'zh' else 'Across the steps both heads are small relative to the shoulders.'
    def with_summary(scope='head', frame=False, **fields):
        return compile_prompt([{**person, **fields}], [mapping], start=0, end=1, seconds=4, h3=h3,
                              frame=frame, language=language, scope=scope, wide_shot_summary=summary)
    assert summary not in with_summary(opticalMatch=[optics])
    assert summary not in with_summary('face', **both)
    assert summary not in with_summary(frame=True, **both)
    prompt = with_summary(**both)
    assert prompt.count(summary) == int(h3)
    if h3:
        assert prompt.index('summary:') < prompt.index(summary) < prompt.index('retention_analysis:')


def test_h3_prompt_has_explicit_target_source_mappings_and_converted_times():
    from opendirector.integrations.character_replacement_prompt import compile_prompt
    mappings=[dict(sourceObjectId='A',label='A',targetImageNumbers=[2],anchors=[dict(inputTime=1)]),
              dict(sourceObjectId='B',label='B',sourceLabels=['B','C'],targetImageNumbers=[1,3],anchors=[dict(inputTime=2)])]
    objects=[dict(sourceObjectId='A',targetCharacterId='targetA',sourceDescription='Blue suit',targetDescription='Red-haired person',openingView='Back of head and shoulders',temporalObservations=[dict(time=10.4,description='Turns toward camera')]),
             dict(sourceObjectId='B',targetCharacterId='targetB',sourceDescription='White suit',targetDescription='Black-haired person',openingView=None,actionContinuity='先静止，随后从画面右侧走到左侧。',temporalObservations=[],endingObservations=['双脚始终着地。'])]
    dialogue = [dict(sourceObjectId='B', start=.20, end=.80), dict(sourceObjectId=None, start=.85, end=1.15),
                dict(sourceObjectId='A', start=1.50, end=2.50)]
    objects[0]['anchorObservations'] = [
        dict(time=10.1, description='Stays near the opposite rail.'),
        dict(time=10.4, description='Static group pose from the marked frame.'),
    ]
    prompt=compile_prompt(objects,mappings,start=10,end=10.8,seconds=4,h3=True,
        scene_continuity='[C]（[B]） passes in front of [A]. Then [B] leaves the frame.',
        scene_milestones=[dict(time=10.25, description='[B] ／ [C] holds position until starting to cross.')], dialogue=dialogue,
        shot_cuts=[dict(time=10.25002, description='Cut to [B] in a wider shot.')],
        group_blocking=[dict(time=10.4, description='Left to right [B][A]. [B] is in front of [A].')])
    assert 'replace <Subject 3> with <Subject 1>' in prompt
    assert 'replace <Subject 4> with <Subject 2>' in prompt
    assert '<Picture 2>: Red-haired person' in prompt
    assert '<Picture 1> and <Picture 3>: Black-haired person' in prompt
    assert 'At input time 2.000s' in prompt
    assert prompt.count('Match the characters’ lip movements to the original footage in <Video 1>.') == 1
    detailed = prompt.split('detailed_description:\n', 1)[1].split('overall_soundscape:', 1)[0]
    onset = 'At about 1.250s in the input clip, match this source transition: <Subject 2> holds position until starting to cross.'
    cut = '[Shot 2] At 00:01.250, Cut to <Subject 2> in a wider shot.'
    assert detailed.index(cut) < detailed.index(onset)
    assert 'preserve this group blocking: Left to right <Subject 2> (<Picture 1>), <Subject 1> (<Picture 2>).' in detailed
    assert 'Stays near the opposite rail.' in detailed
    assert 'Static group pose from the marked frame.' not in detailed
    from opendirector.integrations.workshop_prompt_writer import h3_required_times
    assert cut in h3_required_times(detailed)
    assert detailed.index(onset) < detailed.index('At input time 2.000s')
    assert '<Subject 2>/<Subject 2>' not in detailed
    assert '<Subject 2> passes in front of <Subject 1>. Then <Subject 2> leaves the frame.' in detailed
    assert 'From frame zero, <Subject 1>' in detailed and 'Back of head and shoulders' in detailed
    assert 'From frame zero, <Subject 2>' not in detailed
    first_turn = 'At about 0.20–0.80s, only <Subject 2> (S1)'
    second_turn = ('At about 1.50–2.50s, only <Subject 1> (S2) speaks this line in sync with the source audio. '
                   'Throughout this interval, keep <Subject 2> silent whenever visible, with the original listening reactions and no speech lip movement.')
    assert detailed.index(first_turn) < detailed.index(onset) < detailed.index(second_turn)
    assert 'At about 0.85–1.15s, only' not in detailed
    edited=compile_prompt(objects,mappings,start=10,end=10.8,seconds=4,h3=True,language='zh',rules='人物始终看向镜头',
        scene_continuity='背景墙始终在画面内。约0.4秒起[A] 从 [B] 身后重新露出。',
        motion_onsets=[dict(time=10.25, description='[B] 开始向左移。', holdStart=10, hold='[B] 此前保持四分之三侧面。')],
        scene_milestones=[dict(time=10.6, description='[A] 从 [C] 身后向右重新露出。')], dialogue=dialogue)
    detailed = edited.split('detailed_description:\n', 1)[1].split('overall_soundscape:', 1)[0]
    assert '背景墙始终在画面内。<Subject 1> 从 <Subject 2> 身后重新露出。' in detailed
    assert '约0.4秒' not in detailed
    assert '参考片段长 4 秒' in detailed
    assert '输入片段 0.000–1.250 秒' in detailed and '四分之三侧面' in detailed
    assert detailed.index('输入片段 0.000–1.250 秒') < detailed.index('约 1.250 秒才开始') < detailed.index('约 3.000 秒')
    assert '输入片段约 3.000 秒，按原片复现这一变化：<Subject 1> 从 <Subject 2> 身后向右重新露出。' in detailed
    assert '<Subject 2> 沿用 <Subject 4> 的连续动作：先静止，随后从画面右侧走到左侧。' in edited
    assert '<Video 1> 片尾，<Subject 2> 在可见时遵循原片观察：双脚始终着地。' in edited
    assert edited.count('用户明确要求的改动：人物始终看向镜头') == 1
    assert edited.count('人物口型与 <Video 1> 的原画面保持一致。') == 1
    assert '原片首帧中，<Subject 3>' in detailed and '从首帧起，<Subject 1> 沿用' not in detailed
    assert ('约 1.50–2.50 秒，仅 <Subject 1> (S2) 跟随原音轨说出这一段对白。'
            '这一时段，若 <Subject 2> 在画面中可见，保持原片的无声听者反应，不做说话口型。') in detailed
    summary = edited.split('summary:\n', 1)[1].split('retention_analysis:', 1)[0]
    assert '首次可见的输出帧开始，在整段所有可见帧内' in summary
    assert '背面及遮挡后的再次出现' in summary and '标定时间只用于识别原人物' in summary
    assert all(section+':' in prompt for section in ['subject_definitions','summary','retention_analysis','detailed_description','overall_soundscape','non_diegetic_music'])

    same_card = compile_prompt([objects[0], {**objects[1], 'targetCharacterId': 'targetA'}], mappings,
        start=10,end=10.8,seconds=4,h3=True,scene_continuity='[A] passes behind [B].')
    assert '<Subject 1> in place of <Subject 2> passes behind <Subject 1> in place of <Subject 3>.' in same_card


@pytest.mark.parametrize(('scope','language','h3','frame','instruction','boundary','contradiction'), [
    ('face','zh',True,False,'仅用 <Subject 1> 的脸部替换 <Subject 2> 的脸部','保留原发型、发际线、耳朵和头部外轮廓','不要将原人物的脸、头发和衣服转移'),
    ('head','zh',False,True,'仅用 <Subject 1> 的头部替换 <Subject 2> 的头部','从发根到发尾的全部头发','保持参考图中的脸、发型、体型与服装'),
    ('face','en',False,True,'replace only the face of <Subject 2>','Preserve the original hair, hairline, ears and outer head silhouette','Keep the target face, hair, physique and clothing'),
    ('head','en',False,False,'replace only the head of <Subject 2>','Preserve the original neck, body, clothing','Do not transfer the source face, hair or clothing'),
])
def test_partial_replacement_preserves_source_appearance_outside_the_region(scope,language,h3,frame,instruction,boundary,contradiction):
    from opendirector.integrations.character_replacement_prompt import compile_prompt
    mappings=[dict(sourceObjectId='A',label='A',targetImageNumbers=[2],anchors=[dict(inputTime=0)])]
    objects=[dict(sourceObjectId='A',targetCharacterId='B',sourceDescription='Source',targetDescription='Target')]
    prompt=compile_prompt(objects,mappings,start=0,end=1,seconds=4,h3=h3,frame=frame,language=language,scope=scope)
    assert instruction in prompt and boundary in prompt and contradiction not in prompt
    if h3 and not frame:
        assert '替换范围内始终使用同一目标角色的外观，去掉原人物在该范围内的外观' in prompt
    if frame:
        assert '<Video 1>' not in prompt
    else:
        lip_motion = ('人物口型与 <Video 1> 的原画面保持一致。' if language == 'zh'
                      else 'Match the characters’ lip movements to the original footage in <Video 1>.')
        assert prompt.count(lip_motion) == 1


@pytest.mark.anyio
async def test_optional_middle_frame_uses_image_references_without_becoming_first_frame(project,tmp_path,monkeypatch):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    image=generation.configs.save('image','http://127.0.0.1:12345/v1','MiniMax-H3-Image','',connection_type='self_hosted',protocol='openai',auth_mode='none')
    from opendirector.domain.media.image_output import keyframe_image_parameters, resolve_image_output
    from opendirector.domain.input_rules import input_rules
    config = generation.configs.resolve(image['id'], 'image')
    rules = input_rules(config)
    parameters = keyframe_image_parameters(config, rules, 720, 1270)
    assert resolve_image_output(config, rules, parameters) == '720x1270'
    doc=service.save(doc,{**doc.data.model_dump(),'imageModelId':image['id'],'replacementScope':'head'})
    async def action(name,**extra):
        d=service.get(doc.projectId,doc.id)
        return await service.action(doc.projectId,doc.id,dict(action=name,operationId=str(uuid4()),revision=d.revision,**extra),project[2])
    from opendirector.integrations.model_adapters import OpenAIChat
    analysis_requests=[]
    async def chat(self,config,request):
        if response := writer_response(request):
            return response
        instruction=request.messages[0]['content'][0]['text']
        analysis_requests.append(instruction)
        mapping=json.loads(instruction.split('User mapping: ', 1)[1])[0]
        observations = ([dict(time=0, description='Looks into the camera')]
                        if 'same marked keyframe' in instruction else [])
        draft_input = next((part['text'] for part in request.messages[0]['content'] if part.get('text', '').startswith('User video prompt draft:')), '')
        assert 'is a reference for the target identity' not in draft_input
        return json.dumps(dict(objects=[dict(sourceObjectId=mapping['sourceObjectId'],targetCharacterId=mapping['targetCharacterId'],anchorIds=[a['id'] for a in mapping['anchors']],sourceDescription='Blue shirt',targetDescription='Broad face',temporalObservations=observations)],unresolvedIssues=[]))
    monkeypatch.setattr(OpenAIChat,'chat',chat)
    try:
        doc=await action('detect');sid=str(doc.data.segments[0].id)
        marked=await action('anchor',segmentId=sid,characterId=str(cid),time=.4,box=dict(x=.1,y=.1,width=.5,height=.5))
        binding=marked.data.segments[0].bindings[0]
        await action('anchor',segmentId=sid,bindingId=str(binding.id),characterId=str(cid),time=.6,box=dict(x=.2,y=.1,width=.5,height=.5))
        await action('frame',segmentId=sid,anchorId=str(binding.anchors[0].id),time=.6)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        row=service.get(doc.projectId,doc.id).data.runs[-1]
        assert row.status=='succeeded' and row.result.kind=='image'
        assert row.previewTime==.4 and len(provider.calls)==1
        assert row.previewAnchorId==binding.anchors[0].id
        assert row.segment.bindings[0].anchors==binding.anchors
        assert 'All source images show the same marked keyframe' in analysis_requests[-1]
        assert 'temporalObservations:[]' in analysis_requests[-1]
        assert 'temporalObservations:[{time:' not in analysis_requests[-1]
        assert json.loads(row.analysis)['objects'][0]['temporalObservations'] == []
        assert row.analysisFrames == ()
        assert '<Picture 1>' in row.prompt and '<Video 1>' not in row.prompt
        assert row.prepared.fingerprint==binding.anchors[0].frame.fingerprint
        job=generation.get_job(doc.projectId,row.jobId)
        assert job.inputSnapshot.spec.kind=='image'
        assert row.replacementScope=='head' and 'all hair from roots to tips' in job.inputSnapshot.spec.prompt
        assert 'Compare visible source and target hair endpoints' in analysis_requests[-1]
        assert [r.asset.kind for r in job.inputSnapshot.references]==['image','image','image']
        assert job.adapterParameters['size'] == '1920x1080'
        assert '<Picture 2> is a selection diagram' in row.prompt
        assert job.inputSnapshot.references[1].name == 'keyframe-locator.png'
        from PIL import Image
        base_ref, locator_ref = job.inputSnapshot.references[:2]
        assert base_ref.asset == row.prepared
        base_file, locator_file = tmp_path / 'base.png', tmp_path / 'locator.png'
        service.copy(doc.projectId, base_ref.asset, base_file)
        service.copy(doc.projectId, locator_ref.asset, locator_file)
        with Image.open(base_file) as base, Image.open(locator_file) as locator:
            assert locator.size == base.size
            background = (0, base.height - 1)
            source_rgb = base.convert('RGB').getpixel(background)
            assert any(source_rgb)
            assert locator.getpixel(background) == tuple(channel // 2 for channel in source_rgb)
            legacy = service.draw_keyframe_guide(base, row.model_copy(update={'analysisVersion': 'character-workshop-keyframe-v7'}))
            assert legacy.getpixel(background) == (22, 22, 22)
            box = binding.anchors[0]
            corner = (int(box.x * base.width), int((box.y + box.height) * base.height))
            assert locator.getpixel(corner) == legacy.getpixel(corner) == (255, 109, 104)
        meta = service.assets.get(doc.projectId, row.result.assetId).metadata
        assert (meta.width, meta.height) == (160, 96)
        with pytest.raises(ProjectError) as wrong_geometry:
            service.keyframe_result(doc, row, row.raw, '1024x1536', tmp_path)
        assert wrong_geometry.value.code == 'workshop_image_geometry'
        assert '<Picture 3>' in row.prompt
        assert all(r.role=='reference' for r in job.inputSnapshot.references)
        assert not service.get(doc.projectId,doc.id).data.segments[0].adoptedRunId
        published=await action('publishPreview',runId=str(row.id))
        assert published.data.publishedPreviews==(row.result,)
        edge=next(c for c in published.inputConnections if c.asset==row.result)
        snapshot=service.projects.snapshot(doc.projectId)
        assert any(i.id==edge.sourceId and i.kind=='image' and i.binding.objectRef==row.result for i in snapshot.canvasItems)
        repeated=await action('publishPreview',runId=str(row.id))
        assert repeated.revision==published.revision
        await action('generate',segmentId=sid,runId=str(row.id))
        doc=service.get(doc.projectId,doc.id)
        accepted=doc.data.runs[-1]
        assert accepted.frameReferenceRunId==row.id
        assert accepted.combinedPreview and accepted.candidateNumber == row.candidateNumber
        assert next(r for r in doc.data.runs if r.id == row.id).candidateHidden
        doc=service.save(doc,{**doc.data.model_dump(),'replacementScope':'face'},session=project[2])
        assert service.frame_reference(doc.data,doc.data.segments[0]) is None
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        video=service.get(doc.projectId,doc.id).data.runs[-1]
        assert video.status=='succeeded' and video.frameReferenceRunId==row.id
        assert video.replacementScope=='head'
        job=generation.get_job(doc.projectId,video.jobId)
        assert [r.asset.kind for r in job.inputSnapshot.references]==['video','image','image']
        assert job.inputSnapshot.references[-1].asset==row.result
        assert all(r.role=='reference' for r in job.inputSnapshot.references)
        note = '<Picture 2> is a reference for the target identity and relative placement of people A at '
        assert note not in video.prompt
        assert f'{note}2.000s in the video.' in provider.calls[-1]['prompt']
        assert 'Keep the original speed, blocking, poses, contact, camera, lighting' in video.prompt
        assert 'all hair from roots to tips' in job.inputSnapshot.spec.prompt
        current=service.get(doc.projectId,doc.id)
        current=service.save(current,{**current.data.model_dump(),'replacementScope':'head'},session=project[2])
        later=current.data.segments[0].bindings[0].anchors[-1]
        await action('frame',segmentId=sid,anchorId=str(later.id))
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        current=service.get(doc.projectId,doc.id)
        later_frame=current.data.runs[-1]
        assert later_frame.status=='succeeded'
        draft='Add a mole on the right cheek.'
        manual = job.inputSnapshot.spec.prompt.replace('people A at 2.000s', 'people B at 2.000s') + '\n' + draft
        assert 'people B at 2.000s' in manual
        service.save(current,{**current.data.model_dump(),'segments':[
            {**s.model_dump(),'promptOverride':manual} for s in current.data.segments
        ]},session=project[2])
        calls_before_batch=len(analysis_requests)
        await action('generateBatch',segmentIds=[sid])
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        current=service.get(doc.projectId,doc.id)
        batch=current.data.runs[-1]
        assert batch.status=='succeeded' and batch.frameReferenceRunId==later_frame.id
        assert len(analysis_requests)==calls_before_batch and batch.analysisCacheRunId is None
        assert not current.data.segments[0].promptOverride
        batch_job=generation.get_job(doc.projectId,batch.jobId)
        assert batch_job.inputSnapshot.references[-1].asset==later_frame.result
        assert f'{note}3.000s in the video.' in batch_job.inputSnapshot.spec.prompt
        assert batch_job.inputSnapshot.spec.prompt.count(note) == 1
        assert batch.prompt == manual
        assert provider.calls[-1]['prompt'] == batch_job.inputSnapshot.spec.prompt
        from opendirector.integrations.character_replacement_prompt import keyframe_reference_note
        assert provider.calls[-1]['prompt'] == manual + '\n' + keyframe_reference_note(2, 3, 'A', 'en')
        service.save(current, {**current.data.model_dump(), 'segments': [
            {**s.model_dump(), 'promptLocked': True} if str(s.id) == sid else s.model_dump()
            for s in current.data.segments]}, session=project[2])
        await action('generate', segmentId=sid)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())), 30)
        current = service.get(doc.projectId, doc.id)
        assert current.data.runs[-1].status == 'succeeded'
        assert current.data.runs[-1].prompt == manual
        assert provider.calls[-1]['prompt'] == batch_job.inputSnapshot.spec.prompt
        await action('deleteRun', runId=str(current.data.runs[-1].id))
        current = service.get(doc.projectId, doc.id)
        current=service.save(current,{**current.data.model_dump(),'replacementScope':'face'},session=project[2])
        service.save(current,{**current.data.model_dump(),'segments':[
            {**s.model_dump(),'promptLocked':False,'promptOverride':video.prompt+'\n'+draft} if str(s.id)==sid else s.model_dump() for s in current.data.segments
        ]},session=project[2])
        await action('generate',segmentId=sid)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        face=service.get(doc.projectId,doc.id).data.runs[-1]
        assert face.status=='succeeded' and face.replacementScope=='face' and face.frameReferenceRunId is None
        job=generation.get_job(doc.projectId,face.jobId)
        assert [r.asset.kind for r in job.inputSnapshot.references]==['video','image']
        assert len(analysis_requests)==calls_before_batch
        assert draft in job.inputSnapshot.spec.prompt
        assert 'is a reference for the target identity' not in job.inputSnapshot.spec.prompt
        assert not service.get(doc.projectId,doc.id).data.segments[0].promptOverride

        await action('generate',segmentId=sid)
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        automatic=service.get(doc.projectId,doc.id).data.runs[-1]
        assert automatic.status=='succeeded', automatic.error
        assert draft not in automatic.prompt
        assert 'Preserve the original hair, hairline, ears' in automatic.prompt
        assert 'only facial features and skin inside the face' in analysis_requests[-1]
        await action('deleteRun', runId=str(automatic.id))
        from opendirector.domain.generation import GenerationError, GenerationFailure
        monkeypatch.setattr(provider,'generate',AsyncMock(side_effect=GenerationError(GenerationFailure(
            category='reference', stage='submit', message='Input declined', suggestion='Check inputs',
            providerCode='InputImageSensitiveContentDetected', httpStatus=400,
        ))))
        await action('frame',segmentId=sid,anchorId=str(binding.anchors[0].id))
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        blocked=service.get(doc.projectId,doc.id).data.runs[-1]
        assert blocked.status=='failed' and blocked.error=='workshop_image_moderation'
        with pytest.raises(ProjectError) as failure:
            await action('resume',runId=str(blocked.id))
        assert failure.value.code=='workshop_image_moderation'
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
async def test_track_history_restores_both_tracks_and_retains_operation_receipts(project,tmp_path):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    try:
        source=tmp_path/'longer.mp4';fixture_media(source,1.6)
        ref=service.stage(doc.projectId,doc,source,uuid4())
        doc=service.save(doc,{**doc.data.model_dump(),'source':ref},session=project[2])
        doc=await service.action(doc.projectId,doc.id,dict(action='detect',operationId=str(uuid4()),revision=doc.revision),project[2])
        before=doc.data.segments
        operation=dict(action='split',operationId=str(uuid4()),revision=doc.revision,segmentId=str(before[0].id),time=.8)
        doc=await service.action(doc.projectId,doc.id,operation,project[2])
        split=doc.data.segments
        assert len(split)==2
        def step(name):
            current=service.get(doc.projectId,doc.id)
            receipt=send(service.projects,doc.projectId,name,session=project[2],versions=[ver('editor_document',current)],targetCommandId=operation['operationId'])
            assert receipt.status=='applied',receipt
            return service.get(doc.projectId,doc.id)
        doc=step('history.undo')
        assert doc.data.segments==before and operation['operationId'] in doc.data.operations
        assert await service.action(doc.projectId,doc.id,operation,project[2])==doc
        doc=step('history.redo')
        assert doc.data.segments==split and not provider.calls
        doc=step('history.undo')
        assert doc.data.segments==before
        newer={**operation,'operationId':str(uuid4()),'revision':doc.revision}
        doc=await service.action(doc.projectId,doc.id,newer,project[2])
        doc=service.save(doc,{**doc.data.model_dump(),'rules':'Independent text edit'},session=project[2])
        receipt=send(service.projects,doc.projectId,'history.undo',session=project[2],versions=[ver('editor_document',doc)],targetCommandId=newer['operationId'])
        assert receipt.status=='applied',receipt
        doc=service.get(doc.projectId,doc.id)
        assert doc.data.rules=='Independent text edit' and doc.data.segments==before
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
async def test_supplement_anchor_commits_its_selected_material_atomically(project,tmp_path):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    async def action(name,**extra):
        current=service.get(doc.projectId,doc.id)
        return await service.action(doc.projectId,doc.id,dict(action=name,operationId=str(uuid4()),revision=current.revision,**extra),project[2])
    try:
        doc=await action('detect');sid=str(doc.data.segments[0].id)
        doc=await action('anchor',segmentId=sid,characterId=str(cid),time=.1,box=dict(x=.1,y=.1,width=.5,height=.8))
        binding=doc.data.segments[0].bindings[0]
        alternate=doc.data.characters[0].model_copy(update={'id':uuid4(),'name':'Alternate appearance'})
        doc=service.save(doc,{**doc.data.model_dump(),'characters':(*doc.data.characters,alternate)},session=project[2])
        doc=await action('anchor',segmentId=sid,bindingId=str(binding.id),characterId=str(alternate.id),time=.4,box=dict(x=.2,y=.2,width=.4,height=.7))
        assert len(doc.data.segments[0].bindings)==1
        updated=doc.data.segments[0].bindings[0]
        assert updated.id==binding.id and updated.characterId==alternate.id
        assert len(updated.anchors)==2 and updated.anchors[0]==binding.anchors[0]
        assert not provider.calls
    finally:
        await service.close();await generation.close()


@pytest.mark.anyio
@pytest.mark.parametrize('phase',['analysis','submitted','admission'])
async def test_cancel_workshop_attempt_before_and_after_provider_submission(project,tmp_path,monkeypatch,phase):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    during_analysis=phase=='analysis'
    entered=asyncio.Event()
    gate=asyncio.Event()
    import threading
    release=threading.Event()
    if phase=='admission':
        original=generation.prepare
        loop=asyncio.get_running_loop()
        def prepare(*args,**kwargs):
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(15)
            return original(*args,**kwargs)
        monkeypatch.setattr(generation,'prepare',prepare)
    cancelled=[]
    from opendirector.integrations.model_adapters import OpenAIChat
    async def chat(self,config,request):
        if response := writer_response(request):
            return response
        if during_analysis:
            entered.set();await gate.wait()
        m=json.loads(request.messages[0]['content'][0]['text'].split('User mapping: ', 1)[1])[0]
        return json.dumps(dict(objects=[dict(sourceObjectId=m['sourceObjectId'],targetCharacterId=m['targetCharacterId'],anchorIds=[a['id'] for a in m['anchors']],sourceDescription='Blue shirt',targetDescription='Green shirt',temporalObservations=[])],unresolvedIssues=[]))
    monkeypatch.setattr(OpenAIChat,'chat',chat)
    async def generate(config,task,submitted,**kwargs):
        provider.calls.append(task);await submitted('cancel-fixture');entered.set();await gate.wait()
        return 'mp4',provider.content
    async def cancel(config,external): cancelled.append(external)
    monkeypatch.setattr(provider,'generate',generate)
    monkeypatch.setattr(provider,'cancel',cancel,raising=False)
    async def action(name,**extra):
        d=service.get(doc.projectId,doc.id)
        return await service.action(doc.projectId,doc.id,dict(action=name,operationId=str(uuid4()),revision=d.revision,**extra),project[2])
    try:
        doc=await action('detect');sid=str(doc.data.segments[0].id)
        await action('anchor',segmentId=sid,characterId=str(cid),time=.1,box=dict(x=.1,y=.1,width=.5,height=.5))
        doc=await action('generate',segmentId=sid);rid=doc.data.runs[-1].id
        await asyncio.wait_for(entered.wait(),20)
        request=dict(action='cancel',operationId=str(uuid4()),revision=1,runIds=[str(rid)])
        pending=asyncio.create_task(service.action(doc.projectId,doc.id,request,project[2]))
        if phase=='admission':
            await asyncio.sleep(.05)
            assert not pending.done()
            release.set()
        doc=await pending
        assert doc.data.runs[-1].status=='cancelled' and not doc.data.runs[-1].result
        assert len(provider.calls)<=1
        if phase!='admission': assert len(provider.calls)==(0 if during_analysis else 1)
        if not during_analysis:
            assert generation.get_job(doc.projectId,doc.data.runs[-1].jobId).status=='cancelled'
            if phase=='submitted': assert cancelled==['cancel-fixture']
        assert await service.action(doc.projectId,doc.id,request,project[2])==doc
        assert not service.workers
    finally:
        release.set();gate.set();await service.close();await generation.close()


@pytest.mark.anyio
async def test_workshop_recovers_interrupted_analysis_on_startup(project, tmp_path, monkeypatch):
    service, generation, provider, doc, cid = setup(project, tmp_path)

    async def action(name, **fields):
        service.projects.heartbeat(project[2], doc.projectId)
        current = service.get(doc.projectId, doc.id)
        return await service.action(doc.projectId, doc.id, dict(action=name,
            operationId=str(uuid4()), revision=current.revision, **fields), project[2])

    detected = await action('detect')
    sid = str(detected.data.segments[0].id)
    await action('anchor', segmentId=sid, characterId=str(cid), time=.2,
        box=dict(x=.1, y=.1, width=.5, height=.5))
    monkeypatch.setattr(service, 'launch', lambda *args: None)
    admitted = await action('generate', segmentId=sid)
    run = admitted.data.runs[-1]
    service.update_run(doc.projectId, doc.id, run.id, status='analyzing')

    restarted = CharacterWorkshop(service.projects, generation)
    assert not restarted.has_active_work()
    await generation.start(workshop=restarted)
    recovered = restarted.get(doc.projectId, doc.id)
    assert recovered.data.runs[-1] == run.model_copy(update={
        'status': 'interrupted', 'error': 'workshop_interrupted',
    })
    assert not provider.calls and not restarted.has_active_work()
    await generation.start(workshop=restarted)
    assert restarted.get(doc.projectId, doc.id).revision == recovered.revision
    launched = []
    monkeypatch.setattr(restarted, 'launch', lambda pid, eid, rid: launched.append(rid))
    resumed = await restarted.action(doc.projectId, doc.id, dict(action='resume', runId=str(run.id),
        operationId=str(uuid4()), revision=recovered.revision), project[2])
    assert resumed.data.runs[-1] == run and launched == [run.id]


@pytest.mark.anyio
@pytest.mark.parametrize('interruption', [None, 'download', 'connect'])
async def test_locked_workshop_prompt_bypasses_analysis_and_writing(project, tmp_path, monkeypatch, interruption):
    from filelock import Timeout as StorageLockTimeout
    from opendirector.integrations.generation_errors import transport_failure

    service, generation, provider, doc, cid = setup(project, tmp_path)
    resumed = []
    attempts = []
    generate = provider.generate

    async def generate_with_failure(config, task, submitted):
        attempts.append(task['id'])
        if interruption == 'connect' and len(attempts) == 1:
            raise transport_failure('submit', kind='ConnectError')
        if task.get('externalTaskId'):
            resumed.append(task['externalTaskId'])
            return 'mp4', provider.content
        result = await generate(config, task, submitted)
        if interruption == 'download' and len(provider.calls) == 1:
            raise transport_failure('download')
        return result

    if interruption:
        monkeypatch.setattr(provider, 'generate', generate_with_failure)
    if interruption == 'download':
        prepare = generation.prepare
        admissions = []

        def prepare_with_lock_contention(command, **kwargs):
            admissions.append(command.commandId)
            if len(admissions) == 1:
                raise StorageLockTimeout('simulated publication lock')
            return prepare(command, **kwargs)

        monkeypatch.setattr(generation, 'prepare', prepare_with_lock_contention)

    async def action(name, **fields):
        service.projects.heartbeat(project[2], doc.projectId)
        current = service.get(doc.projectId, doc.id)
        return await service.action(doc.projectId, doc.id, dict(action=name,
            operationId=str(uuid4()), revision=current.revision, **fields), project[2])

    detected = await action('detect')
    sid = str(detected.data.segments[0].id)
    current = await action('anchor', segmentId=sid, characterId=str(cid), time=.2,
        box=dict(x=.1, y=.1, width=.5, height=.5))
    assert not current.data.segments[0].promptLocked
    assert 'promptLocked' not in current.data.segments[0].model_dump()

    async def edit(**fields):
        latest = service.get(doc.projectId, doc.id)
        data = latest.data.model_dump(mode='json')
        data.update(followHarnessModel=True, analysisModelId=None)
        next(s for s in data['segments'] if s['id'] == sid).update(fields)
        return await action('save', data=data)

    async def unexpected(*args, **kwargs):
        pytest.fail('A locked video run called analysis or prompt writing')

    monkeypatch.setattr(service, 'analyze', unexpected)
    monkeypatch.setattr(service, 'write_keyframe_prompts', unexpected)
    await edit(promptLocked=True)
    with pytest.raises(ProjectError) as rejected:
        await action('generate', segmentId=sid)
    assert rejected.value.code == 'workshop_prompt_missing'
    assert not provider.calls and not service.workers

    wording = 'Use <Picture 1> to replace the marked person in every visible frame of <Video 1>.\n'
    await edit(promptOverride=wording)
    admitted = await action('generate', segmentId=sid, useKeyframePreviews=True)
    run = admitted.data.runs[-1]
    assert run.segment.promptLocked and run.prompt == wording
    assert not run.analysisModelId and not run.analysisHarness
    await asyncio.wait_for(asyncio.gather(*list(service.workers.values())), 30)
    completed = service.get(doc.projectId, doc.id).data.runs[-1]
    assert completed.status == 'succeeded', completed.error
    assert completed.prompt == wording and not completed.frameReferenceRunIds
    assert resumed == (['fixture-remote'] if interruption == 'download' else [])
    if interruption == 'download':
        assert len(admissions) == 2 and admissions[0] == admissions[1]
    if interruption == 'connect':
        assert attempts == [str(completed.jobId)] * 2
    spec = next(s for s in service.projects.snapshot(doc.projectId).generationSpecs if s.id == completed.specId)
    assert spec.prompt == wording and [call['kind'] for call in provider.calls] == ['video']

    await edit(promptOverride='')
    batch = await action('generateBatch', segmentIds=[sid], useKeyframePreviews=False)
    assert batch.data.runs[-1].prompt == wording
    await asyncio.wait_for(asyncio.gather(*list(service.workers.values())), 30)
    assert [call['kind'] for call in provider.calls] == ['video', 'video']

    await edit(promptLocked=False, promptOverride='Use this prompt once.')
    once = await action('generate', segmentId=sid)
    assert once.data.runs[-1].prompt == 'Use this prompt once.'
    assert not once.data.segments[0].promptOverride and not once.data.segments[0].promptLocked
    await asyncio.wait_for(asyncio.gather(*list(service.workers.values())), 30)
    with pytest.raises(ProjectError) as rejected:
        await action('generate', segmentId=sid)
    assert rejected.value.code == 'workshop_harness_selection'


@pytest.mark.anyio
async def test_prompt_drafts_languages_and_separate_clip_publication(project,tmp_path,monkeypatch):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    source=tmp_path/'two-tones.mp4'
    media.ffmpeg('-f','lavfi','-i','testsrc2=size=160x96:rate=25',
        '-f','lavfi','-i',r'aevalsrc=sin(2*PI*if(lt(t\,0.8)\,440\,880)*t):s=16000',
        '-t',2.4,'-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',source)
    ref=service.stage(doc.projectId,doc,source,uuid4())
    segments=[dict(id=uuid4(),start=i*.8,end=(i+1)*.8,intent='keep' if i==2 else 'replace') for i in range(3)]
    segments[0]['rules']='人物始终看向镜头'
    doc=service.save(doc,{**doc.data.model_dump(),'source':ref,'duration':2.4,'fps':25,'segments':segments,'promptLanguage':'zh','rules':'Legacy project-wide instruction'},session=project[2])
    async def action(name,**extra):
        current=service.get(doc.projectId,doc.id)
        return await service.action(doc.projectId,doc.id,dict(action=name,operationId=str(uuid4()),revision=current.revision,**extra),project[2],source='agent')
    requests=[]
    async def chat(self,config,request):
        if response := writer_response(request):
            return response
        text=request.messages[0]['content'][0]['text'];requests.append(text)
        mappings=json.loads(text.split('User mapping: ', 1)[1])
        chinese='values in Chinese' in text
        draft_input = next((part['text'] for part in request.messages[0]['content'] if part.get('text', '').startswith('User video prompt draft:')), '')
        assert not draft_input
        return json.dumps(dict(objects=[dict(sourceObjectId=m['sourceObjectId'],targetCharacterId=m['targetCharacterId'],anchorIds=[a['id'] for a in m['anchors']],
            sourceDescription='框内原人物' if chinese else 'Source person',targetDescription='白色背心、黑发' if chinese else 'Black hair and white tank top',temporalObservations=[]) for m in mappings],unresolvedIssues=[]))
    from opendirector.integrations.model_adapters import OpenAIChat
    monkeypatch.setattr(OpenAIChat,'chat',chat)
    async def completed():
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())),30)
        value=service.get(doc.projectId,doc.id)
        assert value.data.runs[-1].status=='succeeded',value.data.runs[-1].error
        return value
    try:
        for s in segments[:2]:
            await action('anchor',segmentId=str(s['id']),characterId=str(cid),time=s['start']+.2,box=dict(x=.1,y=.1,width=.5,height=.8))
        await action('prompt',segmentId=str(segments[0]['id']))
        doc=await completed();prepared=doc.data.runs[-1]
        assert prepared.kind=='prompt' and prepared.promptLanguage=='zh'
        assert '用 <Subject 1> 替换 <Subject 2>' in prepared.prompt and '白色背心' in prepared.prompt
        assert prepared.rules=='人物始终看向镜头' and prepared.rules in prepared.prompt
        assert not prepared.jobId and not provider.calls and not service.projects.snapshot(doc.projectId).generationSpecs
        assert not doc.data.segments[0].promptOverride
        edited='按 <Video 1> 当前片段，以 <Picture 1> 替换人物，保留原动作。'
        red=tmp_path/'red.mp4';media.ffmpeg('-f','lavfi','-i','color=red:size=160x96:rate=25:duration=4','-c:v','libx264','-pix_fmt','yuv420p',red);provider.content=red.read_bytes()
        doc=service.save(doc,{**doc.data.model_dump(),'segments':[s.model_copy(update={'promptOverride':edited}) if i==0 else s for i,s in enumerate(doc.data.segments)]},session=project[2])
        await action('generate',segmentId=str(segments[0]['id']))
        accepted=service.get(doc.projectId,doc.id).data.runs[-1]
        doc=service.get(doc.projectId,doc.id)
        doc=service.save(doc,{**doc.data.model_dump(),'promptLanguage':'en','segments':[s.model_copy(update={'promptOverride':'Later draft'}) if i==0 else s for i,s in enumerate(doc.data.segments)]},session=project[2])
        doc=await completed();first=doc.data.runs[-1]
        assert first.id==accepted.id and first.segment.promptOverride==edited
        assert first.promptLanguage=='zh' and first.analysisCacheRunId is None
        spec=next(s for s in service.projects.snapshot(doc.projectId).generationSpecs if s.id==first.specId)
        assert spec.prompt==first.prompt==edited
        assert doc.data.segments[0].promptOverride=='Later draft'
        blue=tmp_path/'blue.mp4';media.ffmpeg('-f','lavfi','-i','color=blue:size=160x96:rate=25:duration=4','-c:v','libx264','-pix_fmt','yuv420p',blue);provider.content=blue.read_bytes()
        await action('generate',segmentId=str(segments[1]['id']))
        doc=await completed();second=doc.data.runs[-1]
        assert second.promptLanguage=='en' and 'Black hair and white tank top' in second.prompt
        assert second.rules=='' and prepared.rules not in second.prompt and 'Legacy project-wide instruction' not in second.prompt
        assert 'Later draft' not in second.prompt and len(provider.calls)==2
        assert len(requests)==2
        alternate=first.model_copy(update={'id':uuid4(),'result':second.result})
        doc=service.save(doc,{**doc.data.model_dump(),'runs':[*doc.data.runs,alternate]},session=project[2])
        doc=await action('selectCandidate',segmentId=str(segments[0]['id']),runId=str(first.id))
        assert doc.data.segments[0].selectedRunId==first.id
        assert not doc.data.segments[0].adoptedRunId
        before={i.id for i in service.projects.snapshot(doc.projectId).canvasItems}
        doc=await action('exportTimeline')
        state=service.projects.snapshot(doc.projectId)
        nodes=[i for i in state.canvasItems if i.kind=='timeline' and i.id not in before]
        assert len(nodes)==1
        timeline=next(d for d in state.editorDocuments if d.id==nodes[0].binding.objectRef.id)
        visual,audio=timeline.data.tracks
        assert [c.resource.asset.assetId for c in visual.clips]==[
            first.result.assetId, second.result.assetId, doc.data.source.assetId]
        assert audio.kind=='audio' and audio.clips[0].start==0
        other = [str(r.id) for r in doc.data.runs if r.segmentId == first.segmentId and r.kind != 'prompt' and r.id != first.id]
        with pytest.raises(ProjectError) as confirmation:
            await action('adopt',segmentId=str(segments[0]['id']),runId=str(first.id))
        assert confirmation.value.code == 'workshop_discard_confirmation'
        doc=await action('adopt',segmentId=str(segments[0]['id']),runId=str(first.id),discardRunIds=other)
        assert [r.id for r in doc.data.runs if r.segmentId == first.segmentId and r.kind != 'prompt' and not r.candidateHidden] == [first.id]
        doc=await action('adopt',segmentId=str(segments[1]['id']),runId=str(second.id))
        history=doc.data.runs
        doc=await action('merge',segmentIds=[str(segments[0]['id']),str(segments[1]['id'])])
        assert len(doc.data.segments)==2 and len(doc.data.segments[0].resultClips)==2
        assert doc.data.segments[0].end==pytest.approx(1.6) and doc.data.runs==history
        with pytest.raises(ProjectError):
            await action('adopt',segmentId=str(doc.data.segments[0].id),runId=str(first.id))
        doc=await action('exportTimeline')
        state=service.projects.snapshot(doc.projectId)
        node=next(i for i in reversed(state.canvasItems) if i.kind=='timeline')
        timeline=next(d for d in state.editorDocuments if d.id==node.binding.objectRef.id)
        assert [c.resource.asset.assetId for c in timeline.data.tracks[0].clips]==[
            first.result.assetId, second.result.assetId, doc.data.source.assetId]
        sid=str(doc.data.segments[0].id)
        with pytest.raises(ProjectError) as at_edge:
            await action('split',segmentId=sid,time=.001)
        assert at_edge.value.code=='workshop_edit_range'
        doc=await action('split',segmentId=sid,time=.8)
        assert len(doc.data.segments)==3
        assert str(doc.data.segments[0].resultClips[0].runId)==str(first.id)
        assert str(doc.data.segments[1].resultClips[0].runId)==str(second.id)
        with pytest.raises(ProjectError) as confirmation:
            await action('keep',segmentIds=[sid])
        assert confirmation.value.code=='workshop_replace_confirmation'
        assert service.get(doc.projectId,doc.id).data.segments[0].resultClips
        doc=await action('keep',segmentIds=[sid],replaceConfirmed=True)
        assert doc.data.segments[0].intent=='keep' and doc.data.segments[0].resultClips is None
        doc=await action('deleteResult',segmentIds=[sid])
        assert doc.data.segments[0].intent=='replace' and doc.data.segments[0].resultClips==()
        forged=doc.data.model_dump(mode='json')
        forged['segments'][0]['resultClips']=[dict(start=0,end=.8,runId=str(first.id))]
        with pytest.raises(ProjectError) as restricted: await action('save',data=forged)
        assert restricted.value.code=='workshop_conflict'
        doc=await action('merge',segmentIds=[sid,str(doc.data.segments[1].id)])
        assert doc.data.segments[0].resultClips[0].start==pytest.approx(.8)
        doc=await action('exportTimeline')
        state=service.projects.snapshot(doc.projectId)
        node=next(i for i in reversed(state.canvasItems) if i.kind=='timeline')
        timeline=next(d for d in state.editorDocuments if d.id==node.binding.objectRef.id)
        clips=timeline.data.tracks[0].clips
        assert [c.resource.asset.assetId for c in clips]==[
            doc.data.source.assetId, second.result.assetId, doc.data.source.assetId]
        assert (clips[0].inPoint,clips[0].outPoint)==pytest.approx((0,.8))
        assert (clips[1].inPoint,clips[1].outPoint)==pytest.approx((0,.8))
        doc=await action('split',segmentId=sid,time=.8)
        assert doc.data.segments[0].resultClips==() and doc.data.segments[1].resultClips[0].runId==second.id
        doc=await action('keep',segmentIds=[sid])
        with pytest.raises(ProjectError): await action('merge',segmentIds=[sid,str(doc.data.segments[2].id)])
        assert doc.data.runs==history and len(provider.calls)==2
        from opendirector.domain.creation.character_workshop import WorkshopSegment,CharacterWorkshopData
        assert 'promptOverride' not in WorkshopSegment(id=uuid4(),start=0,end=1).model_dump(mode='json')
        assert 'selectedRunId' not in WorkshopSegment(id=uuid4(),start=0,end=1).model_dump(mode='json')
        assert 'promptLanguage' not in CharacterWorkshopData().model_dump(mode='json')
    finally:
        await service.close();await generation.close()

def export_fixture(project, tmp_path):
    service,generation,provider,doc,cid=setup(project,tmp_path)
    pid=doc.projectId
    source=tmp_path/'cuts.mp4'
    media.ffmpeg('-f','lavfi','-i','testsrc2=size=160x96:rate=25','-f','lavfi','-i','sine=frequency=440:sample_rate=48000',
        '-t',1.6,'-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',source)
    ref=service.stage(pid,doc,source,uuid4())
    segments=[dict(id=uuid4(),start=0,end=.8,intent='keep'),dict(id=uuid4(),start=.8,end=1.6,intent='keep')]
    doc=service.save(doc,{**doc.data.model_dump(),'source':ref,'duration':1.6,'fps':25,'width':160,'height':96,'segments':segments},session=project[2])
    before={i.id for i in service.projects.snapshot(pid).canvasItems}
    return service, doc, segments, before


def test_workshop_publish_requires_prepared_render_timeline(project, tmp_path):
    from types import SimpleNamespace
    from opendirector.application.character_workshop import download_timeline_id
    from opendirector.application.creation.creation_canvas import CreationCanvas
    from opendirector.domain.creation.validation import ContractError

    service, doc, _, _ = export_fixture(project, tmp_path)
    snapshot = service.projects.snapshot(doc.projectId)
    owner = next(i for i in snapshot.canvasItems if i.kind == 'character_workshop')
    payload = SimpleNamespace(itemId=owner.id, editorId=download_timeline_id(doc.id))
    with pytest.raises(ContractError) as caught:
        CreationCanvas(service.projects).publish_render(snapshot.model_dump(mode='json'), payload)
    assert caught.value.issue.code == 'reference_invalid'


@pytest.mark.anyio
async def test_repeat_export_creates_a_new_timeline_without_overwriting_edits(project, tmp_path):
    service, doc, segments, before = export_fixture(project, tmp_path)
    store, pid, session = project

    async def export():
        current = service.get(pid, doc.id)
        return await service.action(pid, doc.id, dict(action='exportTimeline', operationId=str(uuid4()),
            revision=current.revision, language='en'), session)

    def outputs():
        return [item for item in store.snapshot(pid).canvasItems if item.id not in before]

    await export()
    node, = outputs()
    assert node.kind == 'timeline' and node.title.endswith(' · Timeline')
    timeline = next(d for d in store.snapshot(pid).editorDocuments if d.id == node.binding.objectRef.id)
    edited = timeline.model_dump(mode='json')
    edited['data']['tracks'][0]['title'] = 'My edit'
    assert send(store, pid, 'editor.save', session=session, versions=[ver('editor_document', timeline)],
                document=edited).status == 'applied'
    assert send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', node)],
                itemId=node.id, title='My edit').status == 'applied'
    assert send(store, pid, 'canvas.move', session=session, versions=[ver('canvas_item', outputs()[0])],
                items=[dict(itemId=node.id, position=dict(x=240, y=420))]).status == 'applied'
    assert send(store, pid, 'canvas.update', session=session, versions=[ver('canvas_item', outputs()[0])],
                itemId=node.id, locked=True).status == 'applied'
    await export()
    nodes = outputs()
    assert len(nodes) == 2
    original = next(item for item in nodes if item.id == node.id)
    assert original.title == 'My edit' and original.locked
    assert (original.position.x, original.position.y) == (240, 420)
    second = next(item for item in nodes if item.id != node.id)
    assert second.kind == 'timeline' and (second.position.x, second.position.y) != (240, 420)
    snapshot = store.snapshot(pid)
    kept = next(d for d in snapshot.editorDocuments if d.id == node.binding.objectRef.id)
    assert kept.data.tracks[0].title == 'My edit' and len(kept.data.tracks[0].clips) == 2
    newer = next(d for d in snapshot.editorDocuments if d.id == second.binding.objectRef.id)
    assert newer.id != timeline.id and len(newer.data.tracks[0].clips) == 2


@pytest.mark.anyio
async def test_export_to_timeline_keeps_editable_source_spans_and_audio(project,tmp_path):
    service, doc, segments, before = export_fixture(project, tmp_path)
    pid = doc.projectId
    doc=await service.action(pid,doc.id,dict(action='exportTimeline',operationId=str(uuid4()),revision=doc.revision),project[2])
    state=service.projects.snapshot(pid)
    nodes=[i for i in state.canvasItems if i.id not in before]
    assert len(nodes)==1 and nodes[0].kind=='timeline',nodes
    node=nodes[0]
    owner=next(i for i in state.canvasItems if i.kind=='character_workshop')
    assert node.position.x>owner.position.x+owner.width
    assert node.binding.role=='editor' and node.binding.objectRef.id is not None
    timeline=next(d for d in state.editorDocuments if d.id==node.binding.objectRef.id)
    assert timeline.kind=='timeline'
    track, audio = timeline.data.tracks
    assert track.kind=='visual' and len(track.clips)==2
    assert [clip.resource.asset.assetId for clip in track.clips]==[doc.data.source.assetId]*2
    assert [(clip.inPoint,clip.outPoint) for clip in track.clips]==[(0,.8),(.8,1.6)]
    assert all(clip.muted for clip in track.clips)
    assert audio.kind=='audio' and len(audio.clips)==1
    assert audio.clips[0].resource.asset.kind=='audio' and audio.clips[0].resource.asset.assetId!=doc.data.source.assetId
    assert audio.clips[0].start==0 and audio.clips[0].outPoint==pytest.approx(1.6)
    assert timeline.data.fps==25 and timeline.data.width==160 and timeline.data.height==96
    assert len(timeline.inputConnections)==1
    assert timeline.inputConnections[0].sourceId==owner.id
    assert timeline.inputConnections[0].slotId==track.clips[0].id
    assert timeline.inputConnections[0].asset==track.clips[0].resource.asset

@pytest.mark.anyio
async def test_download_receipt_pins_timeline_and_rejects_superseded_replay(project, tmp_path):
    service, doc, segments, _ = export_fixture(project, tmp_path)
    pid = doc.projectId
    first = dict(action='download', operationId=str(uuid4()), revision=doc.revision)

    async def download(operation):
        return await service.action(pid, doc.id, operation, project[2], include_download=True)

    original = await download(first)
    assert await download(first) == original
    merged = await service.action(pid, doc.id, dict(action='merge', operationId=str(uuid4()),
        revision=original['revision'], segmentIds=[str(s['id']) for s in segments]), project[2])
    latest = await download(dict(action='download', operationId=str(uuid4()), revision=merged.revision))
    before, after = original['renderTimeline'], latest['renderTimeline']
    assert before['id'] == after['id'] and before['revision'] + 1 == after['revision']
    assert len(before['data']['tracks'][0]['clips']) == 2
    assert len(after['data']['tracks'][0]['clips']) == 1
    timeline, = (d for d in service.projects.snapshot(pid).editorDocuments if d.kind == 'timeline')
    assert after == timeline.model_dump(mode='json')
    with pytest.raises(ProjectError) as exc:
        await download(first)
    assert exc.value.code == 'workshop_conflict'


@pytest.mark.anyio
async def test_download_builds_result_timeline_without_a_canvas_node(project,tmp_path):
    service, doc, segments, before = export_fixture(project, tmp_path)
    pid = doc.projectId
    operation=dict(action='download',operationId=str(uuid4()),revision=doc.revision,language='zh')
    exported=await service.action(pid,doc.id,operation,project[2])
    state=service.projects.snapshot(pid)
    assert [i for i in state.canvasItems if i.id not in before]==[]
    timeline=next(d for d in state.editorDocuments if d.kind=='timeline')
    assert timeline.data.tracks[1].title=='原声'
    assert [(clip.inPoint,clip.outPoint) for clip in timeline.data.tracks[0].clips]==[(0,.8),(.8,1.6)]
    assert await service.action(pid,doc.id,operation,project[2])==exported
    assert len([d for d in service.projects.snapshot(pid).editorDocuments if d.kind=='timeline'])==1
    repeated=await service.action(pid,doc.id,dict(action='download',operationId=str(uuid4()),
        revision=exported.revision,language='zh'),project[2])
    assert repeated.revision==exported.revision+1
    timelines=[d for d in service.projects.snapshot(pid).editorDocuments if d.kind=='timeline']
    assert len(timelines)==1 and timelines[0].id==timeline.id


@pytest.mark.anyio
@pytest.mark.parametrize('invalid', ['wrong_id', 'duplicate', 'missing', 'own_reference', 'own_section'])
async def test_prompt_writer_keeps_reference_and_identity_slots_authoritative(monkeypatch, invalid):
    from opendirector.integrations import workshop_prompt_writer as writer

    payload = {'entries': [{'id': 'existing-track'}]}
    valid = {'id': 'existing-track', 'direction': 'Replace the person behind the railing in place.'}
    directions = {
        'wrong_id': [{**valid, 'id': 'another-track'}],
        'duplicate': [valid, valid],
        'missing': [],
        'own_reference': [{**valid, 'direction': 'Use <Picture 4> as the opening view.'}],
        'own_section': [{**valid, 'direction': 'summary: Render another person.'}],
    }
    fake_chat = AsyncMock(return_value=json.dumps({'directions': directions[invalid]}))
    monkeypatch.setattr(writer, 'adapter_for', lambda _: type('FixtureAdapter', (), {'chat': fake_chat})())
    with pytest.raises(ValueError):
        await writer.write_directions({}, 'video', payload, 'en', 5000)
    assert fake_chat.await_count == 2


@pytest.mark.anyio
@pytest.mark.parametrize('failure_mode', ['json', 'length', 'validation'])
async def test_prompt_writer_retries_rejected_output_without_changing_the_inputs(monkeypatch, failure_mode):
    from opendirector.domain.generation import GenerationError, GenerationFailure
    from opendirector.integrations import workshop_prompt_writer as writer

    failure = {
        'json': '{"directions":[',
        'length': GenerationError(GenerationFailure(category='protocol', stage='check', providerCode='chat_output_length',
            message='Output limit', suggestion='Increase the output budget.')),
        'validation': json.dumps({'directions': [{'id': 'track', 'direction': 'Use <Picture 1> as the opening view.'}]}),
    }[failure_mode]
    reply = '```JSON\n{"directions":[{"id":"track","direction":"Give the replacement a sturdier build."}]}\n```'
    chat = AsyncMock(side_effect=[failure, reply])
    monkeypatch.setattr(writer, 'adapter_for', lambda _: type('FixtureAdapter', (), {'chat': chat})())
    config = {'modelId': 'MiniMax-M3.1-Flash', 'url': 'https://api.minimax.cn/v1'}
    payload = {'entries': [{'id': 'track'}], 'rules': 'Give the replacement a sturdier build.'}
    assert await writer.write_directions(config, 'video', payload, 'en', 5000) == {'track': {'replacementDirection': payload['rules']}}
    first, second = (call.args[1] for call in chat.await_args_list)
    if failure_mode == 'validation':
        correction = second.messages[0]['content'][0]['text']
        assert correction.startswith('The previous response failed validation:')
        assert correction.endswith(first.messages[0]['content'][0]['text'])
    else:
        assert first.messages == second.messages
    assert not first.thinking and not second.thinking
    assert (first.max_tokens, second.max_tokens) == (4096, 8192 if failure_mode == 'length' else 4096)


@pytest.mark.anyio
async def test_resume_after_prompt_writer_failure_reuses_the_analysis_and_original_rules(project, tmp_path, monkeypatch):
    from opendirector.integrations.model_adapters import OpenAIChat

    service, generation, provider, doc, cid = setup(project, tmp_path)
    analyses, rules = [], []

    async def chat(self, config, request):
        if fixture := writer_fixture(request):
            _, payload = fixture
            rules.append(payload['rules'])
            return '{"directions":[' if len(rules) <= 2 else writer_response(request)
        instructions = request.messages[0]['content'][0]['text']
        mapping, = json.loads(instructions.split('User mapping: ', 1)[1])
        analyses.append(mapping['sourceObjectId'])
        return json.dumps({'objects': [dict(sourceObjectId=mapping['sourceObjectId'],
            targetCharacterId=mapping['targetCharacterId'], anchorIds=[a['id'] for a in mapping['anchors']],
            sourceDescription='A person by the railing', targetDescription='A broad-shouldered person',
            temporalObservations=[])], 'unresolvedIssues': []})

    async def action(name, **extra):
        current = service.get(doc.projectId, doc.id)
        return await service.action(doc.projectId, doc.id, dict(action=name, operationId=str(uuid4()),
            revision=current.revision, **extra), project[2])

    async def finish():
        await asyncio.wait_for(asyncio.gather(*list(service.workers.values())), 90)
        return service.get(doc.projectId, doc.id).data.runs[-1]

    monkeypatch.setattr(OpenAIChat, 'chat', chat)
    requirement = 'Make the character taller and sturdier.'
    try:
        segment = dict(id=uuid4(), start=0, end=.8, rules=requirement)
        doc = service.save(doc, {**doc.data.model_dump(), 'duration': .8, 'segments': [segment]}, session=project[2])
        sid = str(doc.data.segments[0].id)
        await action('anchor', segmentId=sid, characterId=str(cid), time=.2, box=dict(x=.1,y=.1,width=.5,height=.8))
        await action('generate', segmentId=sid, useKeyframePreviews=False)
        failed = await finish()
        assert failed.error == 'workshop_prompt_write' and failed.analysis and not failed.jobId
        assert not provider.calls and rules == [requirement, requirement]

        queued, = (await action('resume', runId=str(failed.id))).data.runs
        assert queued.status == 'queued' and queued.analysis == failed.analysis and not queued.jobId
        completed = await finish()
        assert completed.id == failed.id and completed.status == 'succeeded'
        assert requirement in completed.prompt
        assert len(analyses) == 1 and rules == [requirement] * 3
        assert [call['kind'] for call in provider.calls] == ['video']
    finally:
        await service.close()
        await generation.close()
