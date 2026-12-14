"""Seed Audio 1.5: verified request shape, accepted intent and one durable job.

The live-service facts behind these expectations are recorded in
``docs/development/seed-audio-1-5-probe.md``.
"""
import asyncio
import json
import subprocess
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest

from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.domain.creation.generation import AudioGenerationSpec, validate_generation
from opendirector.domain.creation.models import InputRules, ModelConfigPublic
from opendirector.domain.generation import GenerationError
from opendirector.domain.input_rules import input_rules
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.generation_results import GenerationResults
from opendirector.integrations.seed_audio import (audio_artifacts, dubbing_artifacts, dubbing_body,
    quoted_speech, request_body, video_type)
from opendirector.integrations.volcengine import VolcengineGeneration
from test_creation_contracts import entity, model as public_model
from test_creation_canvas_service import project  # noqa: F401
from test_creation_generation_service import anyio_backend  # noqa: F401
from test_creation_parameters import done, setup, submit


pytestmark = pytest.mark.cpu
MODEL = 'doubao-seed-audio-1-5-261128'
MODEL_ID = UUID(int=20)
CONTENT_BASE = 'https://ark.cn-beijing.volces.com/api/v3'
PLAN_BASE = 'https://ark.cn-beijing.volces.com/api/plan/v3'


def config(url=CONTENT_BASE, model=MODEL):
    return {'kind': 'audio', 'modelId': model, 'url': url, 'protocol': 'volcengine',
            'connectionType': 'api', 'authMode': 'bearer', 'name': 'Seed Audio 1.5'}


def audio_spec(**parameters):
    fields = {'mode': 'unified', 'creationType': 'audio'}
    fields.update(parameters)
    return AudioGenerationSpec(**entity(66, kind='audio', modelConfigId=MODEL_ID,
                                        prompt='“你好，这里是 Seed Audio 的试音。”', parameters=fields))


def seed_model(url=CONTENT_BASE):
    return public_model('audio', protocol='volcengine', url=url, modelId=MODEL, connectionType='api', authMode='bearer')


def test_a_public_video_url_must_be_public_http():
    accepted = audio_spec(videoUrl=' https://cdn.example/clip.mp4 ')
    assert accepted.parameters.videoUrl == 'https://cdn.example/clip.mp4'
    for value in ('rtmp://cdn.example/live', 'https://user:secret@cdn.example/clip.mp4',
                  'file:///tmp/clip.mp4', 'https://cdn example/clip.mp4', 'cd.example/clip.mp4'):
        with pytest.raises(ValueError):
            audio_spec(videoUrl=value)
    with pytest.raises(ValueError, match='Separation'):
        audio_spec(taskType='separation', videoUrl='https://cdn.example/clip.mp4')


def test_result_subtitles_are_optional_and_dubbing_only():
    assert 'generateSubtitles' not in audio_spec(
        taskType='dubbing', targetLanguage='ja').parameters.model_dump()
    off = audio_spec(taskType='dubbing', targetLanguage='ja', generateSubtitles=False)
    assert off.parameters.model_dump()['generateSubtitles'] is False
    with pytest.raises(ValueError, match='dubbing only'):
        audio_spec(generateSubtitles=False)


def test_execution_records_only_the_video_source_actually_used():
    parameters = {'taskType': 'dubbing', 'video_url': 'https://cdn.example/clip.mp4'}
    connected = SimpleNamespace(asset=SimpleNamespace(kind='video'), transmission='file')
    context = SimpleNamespace(asset=SimpleNamespace(kind='video'), transmission='context_only')
    other = SimpleNamespace(asset=SimpleNamespace(kind='audio'), transmission='file')
    assert CreationGeneration._execution('audio', parameters, config(), [other])['videoUrl'] == \
        'https://cdn.example/clip.mp4'
    assert CreationGeneration._execution('audio', parameters, config(), [connected])['videoUrl'] is None
    assert CreationGeneration._execution('audio', parameters, config(), [context])['videoUrl'] == \
        'https://cdn.example/clip.mp4'
    assert CreationGeneration._execution(
        'audio', {key: value for key, value in parameters.items() if key != 'video_url'}, config())['videoUrl'] is None


def test_adapter_publishes_only_the_verified_operation():
    rules = InputRules.model_validate(input_rules(config()))
    assert rules.profile == 'seed-audio'
    assert rules.audioTasks == ('text2audio', 'dubbing', 'separation')
    assert rules.allowedKinds == ('image', 'audio', 'video') and rules.maxImages == 1 and rules.maxAudios == 6
    assert rules.referencesAllowed is True
    assert rules.maxPromptCharacters == 10000
    assert rules.outputFormats == ('mp3', 'wav')
    assert rules.sampleRates == (8000, 16000, 24000, 32000, 44100, 48000)


def test_text_reading_services_keep_the_reading_profile():
    assert input_rules(config(url=PLAN_BASE, model='seed-tts-2.0'))['profile'] == 'tts'
    assert input_rules({**config(), 'protocol': 'openai'})['profile'] == 'tts'


@pytest.mark.parametrize('format_name', ['mp3', 'wav'])
@pytest.mark.parametrize('rate', [8000, 16000, 24000, 32000, 44100, 48000])
def test_every_published_option_is_accepted_by_the_contract(format_name, rate):
    spec = audio_spec(outputFormat=format_name, sampleRate=rate)
    assert spec.parameters.outputFormat == format_name and spec.parameters.sampleRate == rate
    rules = InputRules.model_validate(input_rules(config()))
    assert format_name in rules.outputFormats and rate in rules.sampleRates


def test_request_body_carries_only_the_accepted_prosody_controls():
    body = request_body(config(), '台词', {'output_format': 'wav', 'sample_rate': 48000,
                                          'speech_rate': -10, 'loudness_rate': 5, 'pitch_rate': 2})
    assert body == {'model': MODEL, 'content': [{'type': 'text', 'text': '台词'}],
                    'output_format': 'wav',
                    'audio_config': {'sample_rate': 48000, 'speech_rate': -10,
                                     'loudness_rate': 5, 'pitch_rate': 2}}
    assert request_body(config(), '台词', {'output_format': 'mp3'}) == {
        'model': MODEL, 'content': [{'type': 'text', 'text': '台词'}], 'output_format': 'mp3'}


def test_incomplete_artifact_lists_are_rejected():
    with pytest.raises(ValueError):
        audio_artifacts({'content': {'audios': []}})
    with pytest.raises(ValueError):
        audio_artifacts({'content': {'audios': [{}]}})
    with pytest.raises(ValueError):
        audio_artifacts({'content': {}})
    assert audio_artifacts({'content': {'audios': [{'url': 'https://a/1.mp3'},
                                                  {'url': 'https://a/2.wav', 'type': 'speaker'}]}}) == (
        ('primary', 'https://a/1.mp3', 'mp3', None, None),
        ('audio_track', 'https://a/2.wav', 'wav', None, 'speaker:0'))


def test_agent_plan_base_is_refused_before_any_request():
    provider = VolcengineGeneration(None, httpx.MockTransport(lambda request: pytest.fail('must not request')))
    with pytest.raises(ProjectError) as caught:
        provider.validate('audio', {**config(url=PLAN_BASE), 'apiKey': 'key'})
    assert caught.value.code == 'seed_audio_base_url'
    provider.validate('audio', {**config(), 'apiKey': 'key'})


def test_output_video_is_refused_before_submission_without_storage():
    ready = audio_spec(outputVideo=True, videoUrl='https://cdn.example/clip.mp4')
    validate_generation(ready, seed_model())
    model = public_model('audio', protocol='volcengine', url=CONTENT_BASE, modelId=MODEL,
                         connectionType='api', authMode='bearer', storageReady=False)
    with pytest.raises(ProjectError) as caught:
        validate_generation(ready, model)
    assert caught.value.code == 'seed_audio_storage'


def test_public_seed_model_reports_storage_readiness():
    base = {**config(), 'id': str(MODEL_ID)}
    rules = input_rules(base)
    assert ModelConfigPublic.from_service(base, rules).storageReady is False
    storage = {'accessKey': 'a', 'secretKey': 's', 'bucket': 'b', 'region': 'r'}
    assert ModelConfigPublic.from_service({**base, 'storage': storage}, rules).storageReady is True


@pytest.mark.anyio
async def test_a_playable_output_is_rejected_at_submission_without_storage(project):
    def handler(request):
        pytest.fail('A no-TOS output video request must not reach the provider')

    runner, item, spec_id = setup(project, 'audio', dict(
        mode='unified', creationType='audio',
        videoUrl='https://cdn.example/clip.mp4', outputVideo=True,
    ), handler, model=MODEL, protocol='volcengine', url=CONTENT_BASE, connection_type='api')
    try:
        _, receipt = await submit(project, runner, item, spec_id)
        assert receipt.status == 'rejected', receipt
        assert receipt.issues[0].code == 'seed_audio_storage'
        assert not project[0].snapshot(project[1]).jobs
    finally:
        await runner.close()


def test_unified_mode_is_accepted_only_for_the_unified_profile():
    validate_generation(audio_spec(), seed_model())
    for parameters, code in [({'mode': 'tts'}, 'audio_mode_required'),
                             ({'creationType': 'music'}, 'audio_music_unsupported'),
                             ({'taskType': 'reference'}, 'audio_task_unsupported')]:
        with pytest.raises(ProjectError) as caught:
            validate_generation(audio_spec(**parameters), seed_model())
        assert caught.value.code == code
    reading = public_model('audio', protocol='volcengine', url=PLAN_BASE, modelId='seed-tts-2.0')
    with pytest.raises(ValueError, match='文本朗读'):
        validate_generation(audio_spec(), reading)


@pytest.mark.anyio
async def test_unified_text_to_audio_reaches_the_content_api_and_reopens(project):
    store, pid, _ = project
    audio = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                            'sine=frequency=440:sample_rate=44100', '-t', '0.3',
                            '-threads', '1', '-f', 'mp3', 'pipe:1'],
                           capture_output=True, check=True).stdout
    posted = []

    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, content=audio, headers={'content-type': 'audio/mpeg'})
        posted.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={'id': '0217', 'model': MODEL, 'output_format': 'mp3',
            'content': {'audios': [{'url': 'http://fixture.invalid/api/v3/result.mp3'}]},
            'usage': {'duration_ms': 3000, 'final_duration_ms': 300}})

    runner, target, spec_id = setup(
        project, 'audio', dict(mode='unified', creationType='audio', speechRate=8, sampleRate=44100,
                               outputFormat='mp3', taskType='text2audio'),
        handler, protocol='volcengine', model=MODEL, url=CONTENT_BASE)
    try:
        _, receipt = await submit(project, runner, target, spec_id)
        assert receipt.status == 'accepted', receipt
        await done(runner)
        snapshot = store.snapshot(pid)
        job = snapshot.jobs[-1]
        assert job.status == 'succeeded', job.errorDetails
        assert posted == [('/api/v3/contents/generations', {
            'model': MODEL, 'content': [{'type': 'text', 'text': 'Make an output'}],
            'output_format': 'mp3', 'audio_config': {'sample_rate': 44100, 'speech_rate': 8}})]
        assert job.execution.taskType == 'text2audio'
        assert job.execution.speechRate == 8 and job.execution.format == 'mp3'
        assert job.inputSnapshot.spec.parameters.mode == 'unified'
        assert next(a for a in snapshot.assets if a.id == job.asset.assetId).kind == 'audio'
        assert 'fixture-key' not in job.model_dump_json()
    finally:
        await runner.close()


def reference_store(tmp_path):
    from PIL import Image
    import io
    import wave
    from generation_helpers import new_project
    from opendirector.application.creation.creation_generation import CreationGeneration
    from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
    from opendirector.infrastructure.local_projects import LocalProjects
    from opendirector.infrastructure.model_configs import ModelConfigs

    projects, pid, session = new_project(tmp_path, 'Seed Audio 参考')
    store = CreationGeneration(projects, ModelConfigs(tmp_path)).store
    canvas = CreationToolAssets(projects)
    buffer = io.BytesIO(); Image.new('RGB', (512, 512), 'teal').save(buffer, 'PNG')
    image = canvas.import_file(str(pid), str(UUID(int=31)), '场景.png', buffer.getvalue(), session)
    def voice(seconds, name):
        buffer = io.BytesIO()
        with wave.open(buffer, 'wb') as wav:
            wav.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\0\0' * 24000 * seconds)
        return canvas.import_file(str(pid), str(UUID(int=32 + seconds)), name, buffer.getvalue(), session)
    return store, str(pid), image, voice(3, '样音.wav'), voice(1, '过短.wav')


def reference_task(owner, refs, **changes):
    from opendirector.integrations.reference_inputs import generation_references
    return generation_references(store_task(owner, refs), config(), **changes)


def store_task(owner, refs):
    return {'kind': 'audio', 'projectId': owner, 'prompt': '“按这个音色说一句。”',
            'referenceIds': [asset['id'] for asset in refs],
            'parameters': {'mode': 'unified', 'creationType': 'audio'}}


def prepared(store, owner, refs):
    from opendirector.integrations.reference_inputs import generation_references
    return generation_references(store, store_task(owner, refs), config())


def test_one_image_reference_travels_as_a_reference_image(tmp_path):
    store, owner, image, _, _ = reference_store(tmp_path)
    ready = prepared(store, owner, [image])
    assert len(ready['images']) == 1 and ready['audios'] == []
    assert [entry['role'] for entry in ready['manifest']] == ['reference_image']
    body = request_body(config(), ready['prompt'], {'output_format': 'mp3'}, ready['images'], ready['audios'])
    assert body['content'][1]['type'] == 'image_url'
    assert body['content'][1]['role'] == 'reference_image'
    assert body['content'][1]['image_url']['url'].startswith('data:image/png;base64,')


def test_voice_references_travel_as_reference_audio(tmp_path):
    store, owner, _, voice, _ = reference_store(tmp_path)
    ready = prepared(store, owner, [voice, voice])
    assert len(ready['audios']) == 1 and ready['images'] == []
    assert {entry['role'] for entry in ready['manifest']} == {'reference_audio'}
    body = request_body(config(), ready['prompt'], {'output_format': 'mp3'}, ready['images'], ready['audios'])
    assert [item['type'] for item in body['content']] == ['text', 'audio_url']
    assert body['content'][1]['audio_url']['url'].startswith('data:audio/wav;base64,')


def test_an_mp3_voice_reference_uses_the_subtype_ark_accepts(tmp_path):
    from opendirector.integrations.reference_inputs import generation_references
    store, owner, _, voice, _ = reference_store(tmp_path)
    data = store.asset(owner, voice['id'])[0]
    ready = generation_references(store, store_task(owner, [voice]), config(),
                                  overrides={voice['id']: (data, {**voice, 'type': 'audio/mpeg'})})
    assert ready['audios'][0].startswith('data:audio/mp3;base64,')
    body = request_body(config(), ready['prompt'], {'output_format': 'mp3'}, ready['images'], ready['audios'])
    assert body['content'][1]['audio_url']['url'].startswith('data:audio/mp3;base64,')


def test_image_and_voice_references_cannot_be_mixed(tmp_path):
    store, owner, image, voice, _ = reference_store(tmp_path)
    with pytest.raises(ProjectError) as failure:
        prepared(store, owner, [image, voice])
    assert failure.value.code == 'audio_reference_mix'


def test_an_image_reference_cannot_take_a_preset_voice(tmp_path):
    from opendirector.integrations.reference_inputs import generation_references
    store, owner, image, _, _ = reference_store(tmp_path)
    task = store_task(owner, [image])
    task['parameters'].update(taskType='text2audio', voice='zh_female_xiaohe_uranus_bigtts')
    with pytest.raises(ProjectError) as failure:
        generation_references(store, task, config())
    assert failure.value.code == 'audio_reference_mix'


def test_voice_references_must_be_two_to_thirty_seconds(tmp_path):
    store, owner, _, _, short = reference_store(tmp_path)
    with pytest.raises(ProjectError) as failure:
        prepared(store, owner, [short])
    assert failure.value.code == 'audio_reference_audio'


def test_a_video_reference_travels_as_a_reference_video(tmp_path, monkeypatch):
    store, owner, _, _, _ = reference_store(tmp_path)
    video = {'id': str(UUID(int=40)), 'name': '片段.mp4', 'type': 'video/mp4', 'kind': 'video',
             'fingerprint': 'fixture', 'durationMs': 5000}
    original = store.asset
    store.asset = lambda project_id, asset_id: (b'private', video) if asset_id == video['id'] else original(project_id, asset_id)
    ready = prepared(store, owner, [video])
    assert len(ready['videos']) == 1 and ready['audios'] == [] and ready['images'] == []
    assert [entry['role'] for entry in ready['manifest']] == ['reference_video']
    body = request_body(config(), ready['prompt'], {'output_format': 'mp3'}, ready['images'],
                        ready['audios'], videos=['https://storage.example/od/clip.mp4'])
    assert body['content'][-1] == {'type': 'video_url', 'role': 'reference_video',
                                   'video_url': {'url': 'https://storage.example/od/clip.mp4'}}


def test_a_video_and_a_voice_reference_travel_together(tmp_path):
    store, owner, _, voice, _ = reference_store(tmp_path)
    video = {'id': str(UUID(int=41)), 'name': '片段.mov', 'type': 'video/quicktime', 'kind': 'video',
             'fingerprint': 'fixture', 'durationMs': 8000}
    original = store.asset
    store.asset = lambda project_id, asset_id: (b'private', video) if asset_id == video['id'] else original(project_id, asset_id)
    ready = prepared(store, owner, [video, voice])
    assert len(ready['videos']) == 1 and len(ready['audios']) == 1
    assert [entry['role'] for entry in ready['manifest']] == ['reference_video', 'reference_audio']


def test_a_video_reference_cannot_be_mixed_with_an_image(tmp_path):
    store, owner, image, _, _ = reference_store(tmp_path)
    video = {'id': str(UUID(int=42)), 'name': '片段.mp4', 'type': 'video/mp4', 'kind': 'video',
             'fingerprint': 'fixture', 'durationMs': 5000}
    original = store.asset
    store.asset = lambda project_id, asset_id: (b'private', video) if asset_id == video['id'] else original(project_id, asset_id)
    with pytest.raises(ProjectError) as failure:
        prepared(store, owner, [image, video])
    assert failure.value.code == 'audio_reference_mix'


def test_separation_takes_no_video(tmp_path):
    store, owner, _, _, _ = reference_store(tmp_path)
    video = {'id': str(UUID(int=43)), 'name': '片段.mp4', 'type': 'video/mp4', 'kind': 'video',
             'fingerprint': 'fixture', 'durationMs': 5000}
    original = store.asset
    store.asset = lambda project_id, asset_id: (b'private', video) if asset_id == video['id'] else original(project_id, asset_id)
    task = store_task(owner, [video])
    task['parameters']['taskType'] = 'separation'
    from opendirector.integrations.reference_inputs import generation_references
    with pytest.raises(ProjectError) as failure:
        generation_references(store, task, config())
    assert failure.value.code == 'audio_separation_video'


def dubbing_task(owner, refs, **parameters):
    return {'kind': 'audio', 'projectId': owner, 'prompt': '', 'referenceIds': [r['id'] for r in refs],
            'parameters': {'mode': 'unified', 'creationType': 'audio', 'taskType': 'dubbing',
                           'target_language': 'zh', **parameters}}


def dubbing_ready(store, owner, refs, **parameters):
    from opendirector.integrations.reference_inputs import generation_references
    return generation_references(store, dubbing_task(owner, refs, **parameters), config())


def dubbing_store(tmp_path, duration_ms):
    store, owner, _, _, _ = reference_store(tmp_path)
    video = {'id': str(UUID(int=50)), 'name': '片段.mp4', 'type': 'video/mp4', 'kind': 'video',
             'fingerprint': 'fixture', 'durationMs': duration_ms}
    original = store.asset
    store.asset = lambda project_id, asset_id: (b'private', video) if asset_id == video['id'] else original(project_id, asset_id)
    return store, owner, video


def test_dubbing_carries_the_video_and_language_without_text(tmp_path):
    store, owner, video = dubbing_store(tmp_path, 6000)
    ready = dubbing_ready(store, owner, [video])
    assert ready['videos'] == [b'private'] and ready['images'] == [] and ready['audios'] == []
    assert [entry['role'] for entry in ready['manifest']] == ['dubbing_video']
    body = dubbing_body(config(), 'https://storage.example/od/clip.mp4',
                        {'target_language': 'zh', 'source_language': 'en'})
    assert body['content'] == [{'type': 'video_url', 'role': 'dubbing_video',
                                'video_url': {'url': 'https://storage.example/od/clip.mp4'}}]
    assert body['dubbing_config'] == {'target_language': 'zh', 'source_language': 'en'}
    assert body['include'] == ['video_url', 'subtitles.srt', 'subtitles.jsonl']
    assert 'text' not in body


def test_dubbing_can_skip_the_result_subtitles():
    body = dubbing_body(config(), 'https://storage.example/od/clip.mp4',
                        {'target_language': 'zh', 'generate_subtitles': False})
    assert body['include'] == ['video_url']
    assert 'custom_subtitle' not in body['dubbing_config']


def test_dubbing_artifacts_keep_the_video_track_and_subtitle_order():
    artifacts = dubbing_artifacts({'content': {'video_url': 'https://a/dubbed.mp4',
                                               'audios': [{'url': 'https://a/track.wav', 'type': 'speaker'},
                                                          {'url': 'https://a/music.mp3', 'type': 'bgm'}],
                                               'subtitles': [{'format': 'srt', 'url': 'https://a/line.srt'},
                                                             {'source': 'source', 'url': 'https://a/original.srt'}]}})
    assert artifacts == (('primary', 'https://a/dubbed.mp4', 'mp4', None, None),
                         ('audio_track', 'https://a/track.wav', 'wav', None, 'speaker:0'),
                         ('audio_track', 'https://a/music.mp3', 'mp3', None, 'bgm:0'),
                         ('subtitle', 'https://a/line.srt', 'srt', 'target_srt', None),
                         ('subtitle', 'https://a/original.srt', 'srt', 'source_srt', None))


def test_dubbing_artifacts_store_the_source_subtitle_list():
    artifacts = dubbing_artifacts({'content': {
        'video_url': 'https://a/dubbed.mp4',
        'subtitles': [{'format': 'srt', 'url': 'https://a/en.srt'}],
        'subtitles_source': [{'format': 'srt', 'url': 'https://a/zh.srt'},
                             {'format': 'jsonl', 'url': 'https://a/zh.jsonl'}]}})
    assert artifacts[1:] == (('subtitle', 'https://a/en.srt', 'srt', 'target_srt', None),
                             ('subtitle', 'https://a/zh.srt', 'srt', 'source_srt', None),
                             ('subtitle', 'https://a/zh.jsonl', 'jsonl', 'source_jsonl', None))


def test_dubbing_requests_the_subtitles_it_stores():
    body = dubbing_body({'modelId': MODEL}, 'https://a/in.mp4',
                        {'target_language': 'en', 'source_language': 'zh'})
    assert 'custom_subtitle' not in body['dubbing_config']
    assert body['include'] == ['video_url', 'subtitles.srt', 'subtitles.jsonl']
    artifacts = dubbing_artifacts({'content': {'video_url': 'https://a/dubbed.mp4', 'subtitles': [
        {'format': 'srt', 'url': 'https://a/line.srt'}, {'format': 'jsonl', 'url': 'https://a/line.jsonl'},
        {'source': 'source', 'format': 'jsonl', 'url': 'https://a/plain.jsonl'}]}})
    assert artifacts[1:] == (('subtitle', 'https://a/line.srt', 'srt', 'target_srt', None),
                             ('subtitle', 'https://a/line.jsonl', 'jsonl', 'target_jsonl', None),
                             ('subtitle', 'https://a/plain.jsonl', 'jsonl', 'source_jsonl', None))


@pytest.mark.anyio
async def test_a_provider_track_lands_beside_the_adopted_audio(project):
    store, pid, _ = project
    audio = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                            'sine=frequency=440:sample_rate=44100', '-t', '0.3',
                            '-threads', '1', '-f', 'mp3', 'pipe:1'],
                           capture_output=True, check=True).stdout
    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, content=audio, headers={'content-type': 'audio/mpeg'})
        return httpx.Response(200, json={'id': '0218', 'model': MODEL,
            'content': {'audios': [{'url': 'http://fixture.invalid/api/v3/mix.mp3'},
                                   {'url': 'http://fixture.invalid/api/v3/speaker.wav', 'type': 'speaker'}]}})
    runner, target, spec_id = setup(
        project, 'audio', dict(mode='unified', creationType='audio', outputFormat='mp3', taskType='text2audio'),
        handler, protocol='volcengine', model=MODEL, url=CONTENT_BASE)

    try:
        _, receipt = await submit(project, runner, target, spec_id)
        assert receipt.status == 'accepted', receipt
        await done(runner)
        snapshot = store.snapshot(pid)
    finally:
        await runner.close()
    job = snapshot.jobs[-1]
    assert job.status == 'succeeded', job.errorDetails
    names = sorted(a.name for a in snapshot.assets if a.provenance.jobId == job.id)
    assert names == ['Make an output-audio_track-speaker-0.wav', 'Make an output.mp3'], names
    assert [r.role for r in snapshot.results if r.jobId == job.id] == ['primary', 'audio_track']
    assert [r.track for r in snapshot.results if r.jobId == job.id] == [None, 'speaker:0']


def test_dubbing_requires_a_dubbed_video_in_the_response():
    with pytest.raises(ValueError, match='dubbed video'):
        dubbing_artifacts({'content': {'audios': [{'url': 'https://a/track.wav'}]}})


def test_dubbing_rejects_a_video_outside_the_accepted_duration(tmp_path):
    store, owner, video = dubbing_store(tmp_path, 3000)
    with pytest.raises(ProjectError) as failure:
        dubbing_ready(store, owner, [video])
    assert failure.value.code == 'audio_dubbing_video'


def test_dubbing_cannot_mix_a_video_with_voice_samples(tmp_path):
    store, owner, video = dubbing_store(tmp_path, 6000)
    voice = {'id': str(UUID(int=51)), 'name': '样音.wav', 'type': 'audio/wav', 'kind': 'audio',
             'fingerprint': 'fixture', 'durationMs': 3000}
    original = store.asset
    store.asset = lambda project_id, asset_id: (b'private', voice) if asset_id == voice['id'] else original(project_id, asset_id)
    with pytest.raises(ProjectError) as failure:
        dubbing_ready(store, owner, [video, voice])
    assert failure.value.code == 'audio_reference_mix'


def test_dubbing_carries_a_custom_subtitle_url(tmp_path):
    store, owner, video = dubbing_store(tmp_path, 6000)
    ready = dubbing_ready(store, owner, [video])
    body = dubbing_body(config(), 'https://storage.example/od/clip.mp4',
                        {'target_language': 'en'}, 'https://storage.example/od/lines.srt')
    assert body['dubbing_config']['custom_subtitle'] == {'url': 'https://storage.example/od/lines.srt',
                                                         'format': 'srt'}
    assert ready['subtitle'] is None


@pytest.mark.parametrize('mime', ['text/plain', 'application/x-subrip'])
def test_a_subtitle_asset_travels_with_the_dubbed_video(tmp_path, mime):
    store, owner, video = dubbing_store(tmp_path, 6000)
    srt = {'id': str(UUID(int=60)), 'name': '台词.srt', 'type': mime, 'kind': 'text',
           'fingerprint': 'fixture'}
    original = store.asset
    body = b'1\n00:00:00,000 --> 00:00:02,000\n\n'
    store.asset = lambda project_id, asset_id: (body, srt) if asset_id == srt['id'] else original(project_id, asset_id)
    task = dubbing_task(owner, [video])
    task['parameters']['subtitleAssetId'] = srt['id']
    from opendirector.integrations.reference_inputs import generation_references
    ready = generation_references(store, task, config())
    assert ready['subtitle'] == body
    assert [entry['role'] for entry in ready['manifest']] == ['dubbing_video', 'custom_subtitle']


def test_a_subtitle_outside_dubbing_is_refused(tmp_path):
    store, owner, _, voice, _ = reference_store(tmp_path)
    srt = {'id': str(UUID(int=61)), 'name': '台词.srt', 'type': 'text/plain', 'kind': 'text',
           'fingerprint': 'fixture'}
    original = store.asset
    store.asset = lambda project_id, asset_id: (b'1\n-->0\n', srt) if asset_id == srt['id'] else original(project_id, asset_id)
    task = store_task(owner, [voice])
    task['parameters']['subtitleAssetId'] = srt['id']
    from opendirector.integrations.reference_inputs import generation_references
    with pytest.raises(ProjectError) as failure:
        generation_references(store, task, config())
    assert failure.value.code == 'audio_subtitle_scope'


def test_a_video_link_caps_the_custom_subtitle_without_a_known_duration(tmp_path):
    store, owner, _ = dubbing_store(tmp_path, 6000)
    srt = {'id': str(UUID(int=63)), 'name': '台词.srt', 'type': 'application/x-subrip', 'kind': 'text',
           'fingerprint': 'fixture'}
    original = store.asset
    store.asset = lambda project_id, asset_id: (
        b'1\n00:00:00,000 --> 00:06:30,000\n', srt) if asset_id == srt['id'] else original(project_id, asset_id)
    task = dubbing_task(owner, [], video_url='https://cdn.example/clip.mp4',
                        subtitleAssetId=srt['id'])
    from opendirector.integrations.reference_inputs import generation_references
    with pytest.raises(ProjectError) as failure:
        generation_references(store, task, config())
    assert failure.value.code == 'audio_subtitle_range'


def test_a_subtitle_that_is_not_srt_is_refused(tmp_path):
    store, owner, video = dubbing_store(tmp_path, 6000)
    bad = {'id': str(UUID(int=62)), 'name': '台词.txt', 'type': 'text/plain', 'kind': 'text', 'fingerprint': 'x'}
    original = store.asset
    store.asset = lambda project_id, asset_id: (b'no timings', bad) if asset_id == bad['id'] else original(project_id, asset_id)
    task = dubbing_task(owner, [video])
    task['parameters']['subtitleAssetId'] = bad['id']
    from opendirector.integrations.reference_inputs import generation_references
    with pytest.raises(ProjectError) as failure:
        generation_references(store, task, config())
    assert failure.value.code == 'audio_subtitle_format'


def test_srt_cues_accept_utf8_bom_dots_and_coordinates():
    from opendirector.integrations.reference_inputs import subtitle_cues
    cues = subtitle_cues(b'\xef\xbb\xbf1\r\n00:00:00.500 --> 00:00:01.25 X1:0 X2:100\r\n'
                         b'2\r\n00:00:01,250 --> 00:00:02,000\r\n', 2500)
    assert cues == [(500, 1250), (1250, 2000)]


def test_srt_range_checks_every_cue_not_only_the_last():
    from opendirector.integrations.reference_inputs import subtitle_cues
    with pytest.raises(ProjectError) as failure:
        subtitle_cues(b'1\n00:00:00,000 --> 00:00:05,000\n\n'
                      b'2\n00:00:01,000 --> 00:00:02,000\n', 4000)
    assert failure.value.code == 'audio_subtitle_range'


def test_srt_with_invalid_utf8_is_refused():
    from opendirector.integrations.reference_inputs import subtitle_cues
    with pytest.raises(ProjectError) as failure:
        subtitle_cues(b'1\n00:00:00,000 --> 00:00:01,000\n\xff\n', 2000)
    assert failure.value.code == 'audio_subtitle_encoding'


def test_srt_cues_must_be_ordered_and_inside_the_video(tmp_path):
    store, owner, video = dubbing_store(tmp_path, 6000)
    srt = {'id': str(UUID(int=64)), 'name': '台词.srt', 'type': 'text/plain', 'kind': 'text',
           'fingerprint': 'fixture'}
    original = store.asset
    bodies = {
        'audio_subtitle_order': b'1\n00:00:02,000 --> 00:00:03,000\n\n'
                                b'2\n00:00:01,000 --> 00:00:02,000\n',
        'audio_subtitle_range': b'1\n00:00:00,000 --> 00:00:07,000\n',
    }
    for code, body in bodies.items():
        store.asset = lambda project_id, asset_id, body=body: (body, srt) \
            if asset_id == srt['id'] else original(project_id, asset_id)
        task = dubbing_task(owner, [video])
        task['parameters']['subtitleAssetId'] = srt['id']
        from opendirector.integrations.reference_inputs import generation_references
        with pytest.raises(ProjectError) as failure:
            generation_references(store, task, config())
        assert failure.value.code == code


def test_voice_selection_is_refused_for_dubbing(tmp_path):
    store, owner, video = dubbing_store(tmp_path, 6000)
    with pytest.raises(ProjectError) as failure:
        dubbing_ready(store, owner, [video], voice='zh_female_vv_uranus_bigtts')
    assert failure.value.code == 'audio_voice_scope'


def test_a_playable_revoice_video_needs_a_video_reference(tmp_path):
    store, owner, _, voice, _ = reference_store(tmp_path)
    task = {'kind': 'audio', 'projectId': owner, 'prompt': '“照着台词重新配音。”',
            'referenceIds': [voice['id']],
            'parameters': {'mode': 'unified', 'creationType': 'audio', 'taskType': 'text2audio',
                           'output_video': True}}
    from opendirector.integrations.reference_inputs import generation_references
    with pytest.raises(ProjectError) as failure:
        generation_references(store, task, config())
    assert failure.value.code == 'audio_output_video_scope'


def test_a_generated_source_transcript_cannot_be_the_dubbing_subtitle():
    from types import SimpleNamespace
    from opendirector.application.creation.creation_generation import reject_source_subtitle
    from opendirector.domain.creation.validation import ContractError
    subtitle_id = uuid4()
    spec = SimpleNamespace(id=uuid4(), parameters=SimpleNamespace(subtitleAssetId=subtitle_id))
    source = SimpleNamespace(asset=SimpleNamespace(assetId=subtitle_id), role='subtitle', variant='source_srt')
    with pytest.raises(ContractError) as failure:
        reject_source_subtitle(SimpleNamespace(results=[source]), spec)
    assert failure.value.issue.code == 'audio_subtitle_source'
    target = SimpleNamespace(asset=SimpleNamespace(assetId=subtitle_id), role='subtitle', variant='target_srt')
    reject_source_subtitle(SimpleNamespace(results=[target]), spec)
    reject_source_subtitle(SimpleNamespace(results=[source]),
                           SimpleNamespace(id=spec.id, parameters=SimpleNamespace(subtitleAssetId=None)))


def test_input_refusals_keep_their_specific_code_at_the_command_boundary():
    from opendirector.domain.creation.commands import ContractIssue
    from opendirector.domain.creation.validation import ContractError
    for code in ('audio_subtitle_encoding', 'audio_subtitle_format', 'audio_subtitle_order',
                 'audio_subtitle_range', 'audio_subtitle_source', 'audio_video_source',
                 'audio_voice_scope', 'audio_output_video_scope'):
        assert ContractIssue(code=code, message='refused').code == code
        assert ContractError.from_error(ProjectError('refused', 422, code=code)).issue.code == code


def test_a_playable_revoice_video_accepts_one_video_reference(tmp_path):
    store, owner, video = dubbing_store(tmp_path, 6000)
    task = {'kind': 'audio', 'projectId': owner, 'prompt': '“照着台词重新配音。”',
            'referenceIds': [video['id']],
            'parameters': {'mode': 'unified', 'creationType': 'audio', 'taskType': 'text2audio',
                           'output_video': True}}
    from opendirector.integrations.reference_inputs import generation_references
    ready = generation_references(store, task, config())
    assert ready['videos'] == [b'private'] and ready['videoDurationMs'] == 6000
    assert [entry['role'] for entry in ready['manifest']] == ['reference_video']


def test_separation_accepts_a_minute_of_audio_reference(tmp_path):
    store, owner, _, voice, _ = reference_store(tmp_path)
    long = {'id': str(UUID(int=70)), 'name': '访谈.wav', 'type': 'audio/wav', 'kind': 'audio',
            'fingerprint': 'fixture', 'durationMs': 120000}
    original = store.asset
    store.asset = lambda project_id, asset_id: (b'private', long) if asset_id == long['id'] else original(project_id, asset_id)
    task = store_task(owner, [long])
    task['parameters']['taskType'] = 'separation'
    from opendirector.integrations.reference_inputs import generation_references
    ready = generation_references(store, task, config())
    assert len(ready['audios']) == 1
    assert ready['audio_role'] == 'separate_audio'
    assert [entry['role'] for entry in ready['manifest']] == ['separate_audio']


def test_a_voice_reference_keeps_the_reference_audio_role(tmp_path):
    store, owner, _, voice, _ = reference_store(tmp_path)
    ready = prepared(store, owner, [voice])
    assert ready['audio_role'] == 'reference_audio'
    assert request_body(config(), ready['prompt'], {'output_format': 'mp3'}, ready['images'],
                        ready['audios'], audio_role=ready['audio_role'])['content'][1]['role'] == 'reference_audio'


@pytest.mark.anyio
async def test_the_separation_job_sends_the_prepared_audio_role(monkeypatch):
    from opendirector.integrations import volcengine as module
    audio = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                            'sine=frequency=440:sample_rate=44100', '-t', '0.2',
                            '-threads', '1', '-f', 'mp3', 'pipe:1'],
                           capture_output=True, check=True).stdout
    posted = []

    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, content=audio, headers={'content-type': 'audio/mpeg'})
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={'id': '0219', 'model': MODEL,
            'content': {'audios': [{'url': 'http://fixture.invalid/api/v3/vocal.mp3', 'type': 'speaker'}]}})

    ready = {'prompt': '分出人声与配乐。', 'images': [], 'audios': ['data:audio/wav;base64,AAAA'],
             'videos': [], 'manifest': [], 'subtitle': None, 'continueFrom': None,
             'continueSize': None, 'control': None, 'guides': [], 'audio_role': 'separate_audio',
             'rules': input_rules({**config(), 'kind': 'audio'})}
    monkeypatch.setattr(module, 'generation_references', lambda store, task, configuration: ready)
    provider = VolcengineGeneration(None, transport=httpx.MockTransport(handler), poll_interval=0)
    task = {'kind': 'audio', 'projectId': 'p', 'prompt': '分出人声与配乐。', 'referenceIds': ['asset'],
            'parameters': {'taskType': 'separation', 'output_format': 'mp3'}}
    suffix, _ = await provider.generate({**config(), 'apiKey': 'fixture-key'}, task, lambda external_id: None)
    assert suffix == 'mp3'
    assert posted[0]['content'][1] == {'type': 'audio_url', 'role': 'separate_audio',
                                       'audio_url': {'url': 'data:audio/wav;base64,AAAA'}}


def test_the_declared_video_type_follows_the_container_brand():
    assert video_type(b'\x00\x00\x00\x18ftypmp42') == 'video/mp4'
    assert video_type(b'\x00\x00\x00\x14ftypqt  ') == 'video/quicktime'


@pytest.mark.anyio
async def test_a_video_reference_is_published_before_the_request(monkeypatch):
    from opendirector.integrations import volcengine as module
    audio = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                            'sine=frequency=440:sample_rate=44100', '-t', '0.2',
                            '-threads', '1', '-f', 'mp3', 'pipe:1'],
                           capture_output=True, check=True).stdout
    posted = []

    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, content=audio, headers={'content-type': 'audio/mpeg'})
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={'id': '0219', 'model': MODEL,
            'content': {'audios': [{'url': 'http://fixture.invalid/api/v3/mix.mp3'}]}})

    clip = b'\x00\x00\x00\x18ftypmp42'
    ready = {'prompt': '跟着画面配一段动效声。', 'images': [], 'audios': ['data:audio/wav;base64,AAAA'],
             'videos': [clip], 'manifest': [], 'subtitle': None, 'continueFrom': None,
             'continueSize': None, 'control': None, 'guides': [], 'audio_role': 'reference_audio',
             'rules': input_rules({**config(), 'kind': 'audio'})}
    monkeypatch.setattr(module, 'generation_references', lambda store, task, configuration: ready)
    published = []

    async def publish(configuration, task_id, data, suffix, content_type, *, noun='素材'):
        published.append((data, suffix, content_type, noun))
        return 'https://storage.example/od/clip.mp4'

    monkeypatch.setattr(VolcengineGeneration, '_publish_media', staticmethod(publish))
    provider = VolcengineGeneration(None, transport=httpx.MockTransport(handler), poll_interval=0)
    task = {'id': 'job', 'kind': 'audio', 'projectId': 'p', 'prompt': '跟着画面配一段动效声。',
            'referenceIds': ['asset'], 'parameters': {'taskType': 'reference', 'output_format': 'mp3'}}
    suffix, _ = await provider.generate({**config(), 'apiKey': 'fixture-key'}, task, lambda external_id: None)
    assert suffix == 'mp3'
    assert published == [(clip, 'mp4', 'video/mp4', '视频')]
    assert posted[0]['content'][-1] == {'type': 'video_url', 'role': 'reference_video',
                                        'video_url': {'url': 'https://storage.example/od/clip.mp4'}}
    assert posted[0]['content'][1] == {'type': 'audio_url', 'role': 'reference_audio',
                                       'audio_url': {'url': 'data:audio/wav;base64,AAAA'}}


def ffmpeg_bytes(*arguments):
    return subprocess.run(['ffmpeg', '-v', 'error', *arguments], capture_output=True, check=True).stdout


def test_quoted_speech_is_told_apart_from_a_sound_design_prompt():
    assert quoted_speech('参考样音中的女声音色说：“欢迎来到课堂。”语速自然。') == '欢迎来到课堂。'
    assert quoted_speech('Say "Hello there." warmly.') == 'Hello there.'
    assert quoted_speech('说：“第一句。”然后说：“第二句。”') == '第一句。\n第二句。'
    assert quoted_speech('跟着画面配一段动效声。') is None
    assert quoted_speech(None) is None


def test_a_voice_reference_uses_the_registered_scheme():
    assert request_body(config(), '台词', {'output_format': 'mp3'},
                        voice='zh_female_vv_uranus_bigtts')['content'][1] == {
        'type': 'audio_url', 'role': 'reference_audio',
        'audio_url': {'url': 'speaker://zh_female_vv_uranus_bigtts'}}
    assert request_body(config(), '台词', {'output_format': 'mp3'},
                        voice='file-v-fixture-voice')['content'][1]['audio_url'] == {
        'url': 'file://file-v-fixture-voice'}


@pytest.mark.anyio
async def test_a_scripted_revoice_keeps_the_video_out_of_speech_generation(tmp_path, monkeypatch):
    from opendirector.integrations import volcengine as module
    path = tmp_path / 'clip.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=black:s=160x90:d=1',
                    '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(path)], check=True)
    video = path.read_bytes()
    speech = ffmpeg_bytes('-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100', '-t', '1',
                          '-threads', '1', '-f', 'mp3', 'pipe:1')
    posted = []

    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, content=speech, headers={'content-type': 'audio/mpeg'})
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={'content': {'audios': [
            {'url': 'http://fixture.invalid/api/v3/voice.mp3'}]}})

    ready = {'prompt': '“照着台词重新配音。”', 'images': [], 'audios': [], 'videos': [video],
             'manifest': [], 'subtitle': None, 'continueFrom': None, 'continueSize': None,
             'control': None, 'guides': [], 'videoDurationMs': 1000, 'audio_role': 'reference_audio',
             'rules': input_rules({**config(), 'kind': 'audio'})}
    monkeypatch.setattr(module, 'generation_references', lambda store, task, configuration: ready)
    published = []

    async def publish(configuration, task_id, data, suffix, content_type, *, noun='素材'):
        published.append((suffix, content_type))
        return 'https://storage.example/od/revoiced.mp4'

    monkeypatch.setattr(VolcengineGeneration, '_publish_media', staticmethod(publish))
    provider = VolcengineGeneration(None, transport=httpx.MockTransport(handler), poll_interval=0)
    task = {'id': 'job', 'kind': 'audio', 'projectId': 'p', 'prompt': '“照着台词重新配音。”',
            'referenceIds': ['asset'], 'parameters': {
                'taskType': 'text2audio', 'output_format': 'mp3', 'output_video': True}}
    produced = await provider.generate_all({**config(), 'apiKey': 'fixture-key'}, task,
                                           lambda external_id: None)
    assert published == [('mp4', 'video/mp4')]
    assert [(item.suffix, item.role, item.track) for item in produced] == [
        ('mp4', 'primary', None), ('mp3', 'audio_track', 'composite:0')]
    revoiced = tmp_path / 'revoiced.mp4'
    revoiced.write_bytes(produced[0].data)
    probe = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type',
                            '-of', 'json', str(revoiced)], capture_output=True, check=True)
    assert {stream['codec_type'] for stream in json.loads(probe.stdout)['streams']} == {'video', 'audio'}
    assert [entry['type'] for entry in posted[0]['content']] == ['text']


@pytest.mark.anyio
async def test_separation_stems_are_mixed_into_a_composite_track(tmp_path, monkeypatch):
    from opendirector.integrations import volcengine as module
    stems = {
        'speaker': ffmpeg_bytes('-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100',
                                '-t', '0.4', '-threads', '1', '-f', 'mp3', 'pipe:1'),
        'sfx': ffmpeg_bytes('-f', 'lavfi', '-i', 'sine=frequency=660:sample_rate=44100',
                            '-t', '0.4', '-threads', '1', '-f', 'mp3', 'pipe:1'),
        'bgm': ffmpeg_bytes('-f', 'lavfi', '-i', 'sine=frequency=880:sample_rate=44100',
                            '-t', '0.4', '-threads', '1', '-f', 'mp3', 'pipe:1'),
    }

    def handler(request):
        if request.method == 'GET':
            name = str(request.url).rsplit('/', 1)[-1].split('.')[0]
            return httpx.Response(200, content=stems[name], headers={'content-type': 'audio/mpeg'})
        return httpx.Response(200, json={'content': {'audios': [
            {'url': f'http://fixture.invalid/api/v3/{name}.mp3', 'type': name}
            for name in ('speaker', 'sfx', 'bgm')]}})

    ready = {'prompt': '', 'images': [], 'audios': ['data:audio/wav;base64,AAAA'], 'videos': [],
             'manifest': [], 'subtitle': None, 'continueFrom': None, 'continueSize': None,
             'control': None, 'guides': [], 'videoDurationMs': None, 'audio_role': 'separate_audio',
             'rules': input_rules({**config(), 'kind': 'audio'})}
    monkeypatch.setattr(module, 'generation_references', lambda store, task, configuration: ready)
    provider = VolcengineGeneration(None, transport=httpx.MockTransport(handler), poll_interval=0)
    task = {'id': 'job', 'kind': 'audio', 'projectId': 'p', 'prompt': '',
            'referenceIds': ['asset'], 'parameters': {'taskType': 'separation', 'output_format': 'mp3'}}
    produced = await provider.generate_all({**config(), 'apiKey': 'fixture-key'}, task,
                                           lambda external_id: None)
    assert [(item.role, item.track) for item in produced] == [
        ('primary', 'speaker:0'), ('audio_track', 'sfx:0'), ('audio_track', 'bgm:0'),
        ('audio_track', 'composite:0')]
    assert produced[-1].data


def test_separation_refuses_more_than_six_minutes_in_one_clip(tmp_path):
    store, owner, _, _, _ = reference_store(tmp_path)
    too_long = {'id': str(UUID(int=71)), 'name': '长访谈.wav', 'type': 'audio/wav', 'kind': 'audio',
                'fingerprint': 'fixture', 'durationMs': 400000}
    original = store.asset
    store.asset = lambda project_id, asset_id: (b'private', too_long) if asset_id == too_long['id'] else original(project_id, asset_id)
    task = store_task(owner, [too_long])
    task['parameters']['taskType'] = 'separation'
    from opendirector.integrations.reference_inputs import generation_references
    with pytest.raises(ProjectError) as failure:
        generation_references(store, task, config())
    assert failure.value.code == 'audio_reference_audio'


def test_six_tracks_come_back_as_one_primary_and_five_tracks():
    import sys
    tracks = [{'url': f'https://a/{name}.wav', 'type': name} for name in
              ('speaker', 'speaker', 'sfx', 'bgm', 'composite')]
    value = {'content': {'audios': [{'url': 'https://a/mix.wav'}] + tracks}}
    artifacts = audio_artifacts(value)
    assert artifacts[0][0] == 'primary'
    assert [(a[0], a[4]) for a in artifacts[1:]] == [
        ('audio_track', 'speaker:0'), ('audio_track', 'speaker:1'), ('audio_track', 'sfx:0'),
        ('audio_track', 'bgm:0'), ('audio_track', 'composite:0')]


def test_separation_keeps_the_stem_identity_of_the_adopted_result():
    value = {'content': {'audios': [{'url': 'https://a/voice.wav', 'type': 'speaker'},
                                    {'url': 'https://a/voice-2.wav', 'type': 'speaker'},
                                    {'url': 'https://a/sfx.wav', 'type': 'sfx'}]}}
    artifacts = audio_artifacts(value, separation=True)
    assert [(a[0], a[4]) for a in artifacts] == [
        ('primary', 'speaker:0'), ('audio_track', 'speaker:1'), ('audio_track', 'sfx:0')]
    assert [a[4] for a in audio_artifacts(value)] == [None, 'speaker:0', 'sfx:0']


def test_a_subtitle_without_storage_explains_the_transport_requirement(tmp_path):
    store, owner, video = dubbing_store(tmp_path, 6000)
    srt = {'id': str(UUID(int=63)), 'name': '台词.srt', 'type': 'text/plain', 'kind': 'text',
           'fingerprint': 'fixture'}
    original = store.asset
    store.asset = lambda project_id, asset_id: (b'1\n00:00:00,000 --> 00:00:02,000\n', srt) \
        if asset_id == srt['id'] else original(project_id, asset_id)
    task = dubbing_task(owner, [video])
    task['parameters']['subtitleAssetId'] = srt['id']
    from opendirector.integrations.reference_inputs import generation_references
    ready = generation_references(store, task, config())
    assert ready['subtitle'] is not None
    from opendirector_api.localization import ENGLISH_BY_CODE
    assert 'audio_subtitle_transport' in ENGLISH_BY_CODE


def seed_dubbing_ready():
    return {'prompt': '', 'images': [], 'audios': [], 'videos': [b'\0\0\0\x18ftypmp42'], 'manifest': [],
            'subtitle': None, 'continueFrom': None, 'continueSize': None, 'control': None, 'guides': [],
            'audio_role': 'reference_audio', 'rules': input_rules({**config(), 'kind': 'audio'})}


def seed_dubbing_task():
    return {'kind': 'audio', 'projectId': 'p', 'id': 'job', 'prompt': '',
            'parameters': {'taskType': 'dubbing', 'target_language': 'en', 'output_format': 'mp4'}}


def configured_storage(tmp_path, monkeypatch):
    from opendirector.infrastructure.model_configs import ModelConfigs
    from opendirector.integrations import volcengine as module
    configs = ModelConfigs(tmp_path)
    saved = configs.save('audio', CONTENT_BASE, MODEL, 'fixture-key', protocol='volcengine', auth_mode='bearer')
    configs.save_storage(saved['id'], {'accessKey': 'ak', 'secretKey': 'sk', 'bucket': 'bucket-a',
                                       'region': 'cn-beijing'})
    uploaded = []
    monkeypatch.setattr(module, 'generation_references', lambda store, task, configuration: seed_dubbing_ready())
    monkeypatch.setattr(module.tos_transfer, 'put', lambda configuration, bucket, region, key, path,
                        access_key, secret_key, **kwargs: uploaded.append((bucket, key)))
    monkeypatch.setattr(module.tos_transfer, 'presign',
                        lambda bucket, region, key, access_key, secret_key, expires=0: f'https://tos.example/{key}')
    return configs.resolve(saved['id'], 'audio'), uploaded


@pytest.mark.anyio
async def test_a_configured_account_lets_the_service_fetch_the_video(tmp_path, monkeypatch):
    dubbed = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                             'sine=frequency=440:sample_rate=44100', '-t', '0.2',
                             '-threads', '1', '-f', 'mp3', 'pipe:1'],
                            capture_output=True, check=True).stdout
    posted = []

    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, content=dubbed, headers={'content-type': 'video/mp4'})
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={'content': {'video_url': 'http://fixture.invalid/api/v3/dubbed.mp4',
            'audios': [{'url': 'http://fixture.invalid/api/v3/mix.mp3', 'type': 'composite'}]}})

    account, uploaded = configured_storage(tmp_path, monkeypatch)
    provider = VolcengineGeneration(None, transport=httpx.MockTransport(handler), poll_interval=0)
    suffix, _ = await provider.generate(account, seed_dubbing_task(), lambda external_id: None)
    assert suffix == 'mp4'
    (bucket, key), = uploaded
    assert bucket == 'bucket-a' and key.startswith('od/job/') and key.endswith('.mp4')
    assert posted[0]['content'][0] == {'type': 'video_url', 'role': 'dubbing_video',
                                       'video_url': {'url': f'https://tos.example/{key}'}}
    assert posted[0]['dubbing_config'] == {'target_language': 'en'}


@pytest.mark.anyio
async def test_a_failed_extra_download_is_resumed_without_reposting(tmp_path, monkeypatch):
    from opendirector.integrations.providers import GeneratedArtifact

    video = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                            'color=c=teal:s=64x48:d=0.2', '-c:v', 'libx264',
                            '-pix_fmt', 'yuv420p', '-movflags', 'frag_keyframe+empty_moov',
                            '-f', 'mp4', 'pipe:1'],
                           capture_output=True, check=True).stdout
    mix = b'\xff\xfb\x90\x00composite'
    target = b'1\n00:00:00,000 --> 00:00:01,000\nHello\n'
    source = '1\n00:00:00,000 --> 00:00:01,000\n你好\n'.encode()
    healthy = False
    posted = []

    def handler(request):
        if request.method == 'POST':
            posted.append(json.loads(request.content))
            return httpx.Response(200, json={'content': {
                'video_url': 'http://fixture.invalid/api/v3/dubbed.mp4',
                'audios': [{'url': 'http://fixture.invalid/api/v3/mix.mp3', 'type': 'composite'}],
                'subtitles': [{'format': 'srt', 'url': 'http://fixture.invalid/api/v3/target.srt'}],
                'subtitles_source': [{'format': 'srt', 'url': 'http://fixture.invalid/api/v3/source.srt'}]}})
        name = request.url.path.rsplit('/', 1)[-1]
        if name == 'mix.mp3':
            return httpx.Response(200, content=mix, headers={'content-type': 'audio/mpeg'})
        if not healthy:
            raise httpx.ReadTimeout('subtitle download failed', request=request)
        return httpx.Response(200, content=target if name == 'target.srt' else source,
                              headers={'content-type': 'application/x-subrip'})

    account, _ = configured_storage(tmp_path, monkeypatch)
    provider = VolcengineGeneration(None, transport=httpx.MockTransport(handler), poll_interval=0,
                                    retry_delays=(0, 0))
    cache = GenerationResults(tmp_path, str(uuid4()))
    with pytest.raises(GenerationError):
        await provider.generate_all(account, seed_dubbing_task(), lambda external_id: None,
                                    recovery_cache=cache)
    assert len(posted) == 1
    locators = cache.artifact_locators()
    assert [(record['role'], record.get('variant'), record.get('track')) for record in locators] == [
        ('audio_track', None, 'composite:0'), ('subtitle', 'target_srt', None),
        ('subtitle', 'source_srt', None)]
    assert not cache.artifacts()

    healthy = True
    produced = await provider.resume_artifacts(account, seed_dubbing_task(), locators,
                                               primary=GeneratedArtifact('mp4', video))
    assert [(item.role, item.variant, item.track) for item in produced] == [
        ('audio_track', None, 'composite:0'), ('subtitle', 'target_srt', None),
        ('subtitle', 'source_srt', None)]
    cache.save_artifacts([{'role': item.role, 'variant': item.variant, 'track': item.track,
                           'suffix': item.suffix, 'data': item.data} for item in produced])
    assert [record['role'] for record in cache.artifacts()] == ['audio_track', 'subtitle', 'subtitle']
    assert len(posted) == 1


@pytest.mark.anyio
async def test_dubbing_refuses_before_any_request_without_an_account(tmp_path, monkeypatch):
    from opendirector.infrastructure.model_configs import ModelConfigs
    from opendirector.integrations import volcengine as module
    configs = ModelConfigs(tmp_path)
    saved = configs.save('audio', CONTENT_BASE, MODEL, 'fixture-key', protocol='volcengine', auth_mode='bearer')
    monkeypatch.setattr(module, 'generation_references', lambda store, task, configuration: seed_dubbing_ready())
    posted = []
    provider = VolcengineGeneration(None, transport=httpx.MockTransport(
        lambda request: posted.append(request)), poll_interval=0)
    with pytest.raises(ProjectError) as failure:
        await provider.generate(configs.resolve(saved['id'], 'audio'), seed_dubbing_task(), lambda external_id: None)
    assert failure.value.code == 'seed_audio_storage'
    assert posted == []


def test_a_public_video_url_replaces_a_connected_dubbing_video(tmp_path):
    store, owner, _ = dubbing_store(tmp_path, 6000)
    ready = dubbing_ready(store, owner, [], video_url='https://cdn.example/clip.mp4')
    assert ready['videos'] == [] and ready['images'] == [] and ready['audios'] == []
    assert ready['videoUrls'] == ['https://cdn.example/clip.mp4']
    assert ready['manifest'] == [{'kind': 'video', 'transmission': 'url',
                                  'url': 'https://cdn.example/clip.mp4', 'role': 'dubbing_video'}]


def test_a_connected_video_wins_over_a_saved_public_link(tmp_path):
    store, owner, video = dubbing_store(tmp_path, 6000)
    ready = dubbing_ready(store, owner, [video], video_url='https://cdn.example/clip.mp4')
    assert ready['videos'] == [b'private']
    assert ready['videoUrls'] == []
    assert [entry['role'] for entry in ready['manifest']] == ['dubbing_video']
    assert ready['manifest'][0].get('transmission') != 'url'


def test_separation_refuses_a_public_video_url(tmp_path):
    from opendirector.integrations.reference_inputs import generation_references
    store, owner, _, voice, _ = reference_store(tmp_path)
    task = store_task(owner, [voice])
    task['parameters'].update(taskType='separation', video_url='https://cdn.example/clip.mp4')
    with pytest.raises(ProjectError) as failure:
        generation_references(store, task, config())
    assert failure.value.code == 'audio_separation_video'


def test_a_public_link_can_carry_a_dubbing_subtitle(tmp_path):
    from opendirector.integrations.reference_inputs import generation_references
    store, owner, _ = dubbing_store(tmp_path, 6000)
    srt = {'id': str(UUID(int=61)), 'name': '台词.srt', 'type': 'text/plain', 'kind': 'text',
           'fingerprint': 'fixture'}
    original = store.asset
    body = b'1\n00:00:00,000 --> 00:00:02,000\n\n'
    store.asset = lambda project_id, asset_id: (body, srt) if asset_id == srt['id'] else original(project_id, asset_id)
    task = dubbing_task(owner, [], video_url='https://cdn.example/clip.mp4')
    task['parameters']['subtitleAssetId'] = srt['id']
    ready = generation_references(store, task, config())
    assert ready['subtitle'] == body
    assert [entry['role'] for entry in ready['manifest']] == ['dubbing_video', 'custom_subtitle']


@pytest.mark.anyio
async def test_a_public_video_url_lets_dubbing_skip_object_storage(tmp_path, monkeypatch):
    from opendirector.infrastructure.model_configs import ModelConfigs
    from opendirector.integrations import video_ingest
    from opendirector.integrations import volcengine as module

    async def head(client, url, *, secrets=()):
        return 'video/mp4'

    monkeypatch.setattr(video_ingest, '_head_content_type', head)
    configs = ModelConfigs(tmp_path)
    saved = configs.save('audio', CONTENT_BASE, MODEL, 'fixture-key', protocol='volcengine', auth_mode='bearer')
    ready = seed_dubbing_ready()
    ready['videos'] = []
    ready['videoUrls'] = ['https://cdn.example/clip.mp4']
    monkeypatch.setattr(module, 'generation_references', lambda store, task, configuration: ready)
    dubbed = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                             'sine=frequency=440:sample_rate=44100', '-t', '0.2',
                             '-threads', '1', '-f', 'mp3', 'pipe:1'],
                            capture_output=True, check=True).stdout
    posted = []

    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, content=dubbed, headers={'content-type': 'video/mp4'})
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={'content': {'video_url': 'http://fixture.invalid/api/v3/dubbed.mp4',
            'audios': [{'url': 'http://fixture.invalid/api/v3/mix.mp3', 'type': 'composite'}]}})

    provider = VolcengineGeneration(None, transport=httpx.MockTransport(handler), poll_interval=0)
    suffix, _ = await provider.generate(configs.resolve(saved['id'], 'audio'), seed_dubbing_task(),
                                       lambda external_id: None)
    assert suffix == 'mp4'
    assert posted[0]['content'] == [{'type': 'video_url', 'role': 'dubbing_video',
                                     'video_url': {'url': 'https://cdn.example/clip.mp4'}}]


@pytest.mark.anyio
async def test_direct_media_links_are_checked_but_used_as_is(monkeypatch):
    from opendirector.integrations import video_ingest

    async def head(client, url, *, secrets=()):
        return 'video/mp4'

    def fail(*args, **kwargs):
        raise AssertionError('a direct media link must not be downloaded locally')

    monkeypatch.setattr(video_ingest, '_head_content_type', head)
    monkeypatch.setattr(video_ingest, 'download_video', fail)
    source = await video_ingest.ark_video_source(None, 'https://cdn.example/clip.mp4?token=1')
    assert (source.url, source.data, source.suffix) == (
        'https://cdn.example/clip.mp4?token=1', None, 'mp4')


@pytest.mark.anyio
async def test_a_link_serving_media_is_used_as_is(monkeypatch):
    from opendirector.integrations import video_ingest

    async def head(client, url, *, secrets=()):
        return 'video/mp4'

    monkeypatch.setattr(video_ingest, '_head_content_type', head)
    source = await video_ingest.ark_video_source(None, 'https://example.com/watch?v=1')
    assert (source.url, source.data) == ('https://example.com/watch?v=1', None)


@pytest.mark.anyio
async def test_web_pages_are_downloaded_for_rehosting(monkeypatch):
    from opendirector.integrations import video_ingest

    async def head(client, url, *, secrets=()):
        return 'text/html'

    monkeypatch.setattr(video_ingest, '_head_content_type', head)
    monkeypatch.setattr(video_ingest, '_download_page_video', lambda url: video_ingest.VideoSource(
        None, b'page-video', 'mp4', 'video/mp4'))
    source = await video_ingest.ark_video_source(None, 'https://www.bilibili.com/video/BV1x')
    assert source.url is None
    assert source.data == b'page-video'


def test_page_links_use_the_hardened_downloader_with_their_own_bounds(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from opendirector.integrations import video_ingest

    target = tmp_path / 'video.mp4'
    target.write_bytes(b'page-video')
    calls = []

    def download(url, folder, **options):
        calls.append((url, folder, options))
        return SimpleNamespace(path=target, duration=19.8)

    monkeypatch.setattr(video_ingest, 'download_video', download)
    source = video_ingest._download_page_video('https://www.bilibili.com/video/BV1x')
    assert source == video_ingest.VideoSource(None, b'page-video', 'mp4', 'video/mp4')
    assert calls[0][0] == 'https://www.bilibili.com/video/BV1x'
    assert calls[0][2] == {'max_bytes': video_ingest.MAX_ASSET_BYTES,
                           'max_seconds': video_ingest.MAX_VIDEO_SECONDS}


def test_a_page_link_outside_the_dubbing_duration_is_refused(monkeypatch):
    from types import SimpleNamespace
    from opendirector.integrations import video_ingest

    monkeypatch.setattr(video_ingest, 'download_video',
                        lambda *args, **kwargs: SimpleNamespace(duration=600))
    with pytest.raises(ProjectError) as failure:
        video_ingest._download_page_video('https://www.bilibili.com/video/BV1x')
    assert failure.value.code == 'audio_video_link_duration'


def test_download_rejections_keep_their_public_status(monkeypatch):
    from opendirector.integrations import video_ingest
    from opendirector.media.downloads import rejection

    for code, expected in [('url_import_private', 'audio_video_link_url'),
                           ('url_import_too_large', 'audio_video_link_size'),
                           ('url_import_unsupported', 'audio_video_link_unsupported'),
                           ('url_import_timeout', 'audio_video_link_download')]:
        monkeypatch.setattr(video_ingest, 'download_video',
                            lambda *args, __code=code, **kwargs: (_ for _ in ()).throw(rejection(__code)))
        with pytest.raises(ProjectError) as failure:
            video_ingest._download_page_video('https://www.bilibili.com/video/BV1x')
        assert failure.value.code == expected


@pytest.mark.anyio
async def test_a_video_page_link_is_downloaded_and_rehosted_for_dubbing(tmp_path, monkeypatch):
    from opendirector.integrations import video_ingest
    from opendirector.integrations import volcengine as module
    configuration, uploaded = configured_storage(tmp_path, monkeypatch)
    ready = seed_dubbing_ready()
    ready['videos'] = []
    ready['videoUrls'] = ['https://www.bilibili.com/video/BV1x']
    monkeypatch.setattr(module, 'generation_references', lambda *args: ready)

    async def ingest(client, url, *, secrets=()):
        return video_ingest.VideoSource(None, b'page-video-bytes', 'mp4', 'video/mp4')

    monkeypatch.setattr(video_ingest, 'ark_video_source', ingest)
    dubbed = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                             'sine=frequency=440:sample_rate=44100', '-t', '0.2',
                             '-threads', '1', '-f', 'mp3', 'pipe:1'],
                            capture_output=True, check=True).stdout
    posted = []

    def handler(request):
        if request.method == 'GET':
            return httpx.Response(200, content=dubbed, headers={'content-type': 'video/mp4'})
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={'content': {'video_url': 'http://fixture.invalid/api/v3/dubbed.mp4',
            'audios': [{'url': 'http://fixture.invalid/api/v3/mix.mp3', 'type': 'composite'}]}})

    provider = VolcengineGeneration(None, transport=httpx.MockTransport(handler), poll_interval=0)
    await provider.generate(configuration, seed_dubbing_task(), lambda external_id: None)
    assert [key.rsplit('.', 1)[-1] for _, key in uploaded] == ['mp4']
    host = posted[0]['content'][0]['video_url']['url']
    assert host.startswith('https://tos.example/')
    assert host.endswith('.mp4')


@pytest.mark.anyio
async def test_a_video_page_link_needs_storage_when_it_must_be_rehosted(tmp_path, monkeypatch):
    from opendirector.infrastructure.model_configs import ModelConfigs
    from opendirector.integrations import video_ingest
    from opendirector.integrations import volcengine as module
    configs = ModelConfigs(tmp_path)
    saved = configs.save('audio', CONTENT_BASE, MODEL, 'fixture-key', protocol='volcengine', auth_mode='bearer')
    ready = seed_dubbing_ready()
    ready['videos'] = []
    ready['videoUrls'] = ['https://www.bilibili.com/video/BV1x']
    monkeypatch.setattr(module, 'generation_references', lambda *args: ready)

    async def ingest(client, url, *, secrets=()):
        return video_ingest.VideoSource(None, b'page-video-bytes', 'mp4', 'video/mp4')

    monkeypatch.setattr(video_ingest, 'ark_video_source', ingest)
    posted = []
    provider = VolcengineGeneration(None, transport=httpx.MockTransport(
        lambda request: posted.append(request)), poll_interval=0)
    with pytest.raises(ProjectError) as failure:
        await provider.generate(configs.resolve(saved['id'], 'audio'), seed_dubbing_task(),
                                lambda external_id: None)
    assert failure.value.code == 'audio_video_link_storage'
    assert posted == []


@pytest.mark.anyio
async def test_output_video_is_muxed_from_a_public_video_url(tmp_path, monkeypatch):
    from opendirector.infrastructure.model_configs import ModelConfigs
    from opendirector.integrations import video_ingest
    from opendirector.integrations import volcengine as module

    async def head(client, url, *, secrets=()):
        return 'video/mp4'

    monkeypatch.setattr(video_ingest, '_head_content_type', head)
    configs = ModelConfigs(tmp_path)
    saved = configs.save('audio', CONTENT_BASE, MODEL, 'fixture-key', protocol='volcengine', auth_mode='bearer')
    configs.save_storage(saved['id'], {'accessKey': 'ak', 'secretKey': 'sk', 'bucket': 'bucket-a',
                                       'region': 'cn-beijing'})
    ready = {'prompt': '朗读一段旁白。', 'images': [], 'audios': [], 'videos': [],
             'videoUrls': ['https://cdn.example/clip.mp4'], 'manifest': [], 'subtitle': None,
             'continueFrom': None, 'continueSize': None, 'control': None, 'guides': [],
             'audio_role': 'reference_audio', 'rules': input_rules({**config(), 'kind': 'audio'})}
    monkeypatch.setattr(module, 'generation_references', lambda store, task, configuration: ready)

    async def public(url):
        return url, {}, {}

    monkeypatch.setattr(module, '_public_result_url', public)
    monkeypatch.setattr(module.tos_transfer, 'put',
                        lambda configuration, bucket, region, key, path, access_key, secret_key, **kwargs: None)
    monkeypatch.setattr(module.tos_transfer, 'presign',
                        lambda bucket, region, key, access_key, secret_key, expires=0: f'https://tos.example/{key}')
    video = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                            'color=c=teal:s=64x48:d=0.2', '-c:v', 'libx264',
                            '-pix_fmt', 'yuv420p', '-movflags', 'frag_keyframe+empty_moov',
                            '-f', 'mp4', 'pipe:1'],
                           capture_output=True, check=True).stdout
    audio = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                            'sine=frequency=440:sample_rate=44100', '-t', '0.2',
                            '-threads', '1', '-f', 'mp3', 'pipe:1'],
                           capture_output=True, check=True).stdout
    fetched, posted = [], []

    def handler(request):
        if request.method == 'GET':
            fetched.append(request.url.path)
            if request.url.path.endswith('clip.mp4'):
                return httpx.Response(200, content=video, headers={'content-type': 'video/mp4'})
            return httpx.Response(200, content=audio, headers={'content-type': 'audio/mpeg'})
        posted.append(json.loads(request.content))
        return httpx.Response(200, json={'content': {'audios': [
            {'url': 'http://fixture.invalid/api/v3/speech.mp3'}]}})

    task = {'kind': 'audio', 'projectId': 'p', 'id': 'job', 'prompt': '朗读一段旁白。',
            'parameters': {'taskType': 'text2audio', 'output_format': 'mp3', 'output_video': True}}
    provider = VolcengineGeneration(None, transport=httpx.MockTransport(handler), poll_interval=0)
    suffix, _ = await provider.generate(configs.resolve(saved['id'], 'audio'), task,
                                       lambda external_id: None)
    assert suffix == 'mp4'
    assert posted[0]['content'][-1] == {'type': 'video_url', 'role': 'reference_video',
                                        'video_url': {'url': 'https://cdn.example/clip.mp4'}}
    assert '/clip.mp4' in fetched
