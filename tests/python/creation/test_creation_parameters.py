"""UI-independent generation intent -> fixed job -> actual protocol requests/files."""
import asyncio
import base64
from email.parser import BytesParser
from email.policy import default
from io import BytesIO
import json
import math
import subprocess
from uuid import UUID, uuid4

import httpx
from PIL import Image
import pytest

from opendirector.application.creation import creation_generation
from opendirector.application.creation.creation_canvas import asset_ref
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.domain.creation.commands import parse_command
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.providers import GenerationProviders
from test_creation_canvas_service import project, media, send, ver
from test_creation_generation_service import anyio_backend
from generation_helpers import prepared


pytestmark = pytest.mark.cpu


def png(size=(32, 24), color='blue'):
    out = BytesIO()
    Image.new('RGB', size, color).save(out, 'PNG')
    return out.getvalue()


def form(request):
    message = BytesParser(policy=default).parsebytes(b'Content-Type: ' + request.headers['content-type'].encode() + b'\r\n\r\n' + request.content)
    fields, files = {}, []
    for part in message.iter_parts():
        name = part.get_param('name', header='content-disposition')
        if part.get_filename(): files.append((name, part.get_payload(decode=True)))
        else: fields[name] = part.get_payload(decode=True).decode()
    return fields, files


def setup(project, kind, parameters, handler, *, model='fixture', protocol='openai', caps=None,
          url='http://fixture.invalid/v1', connection_type='self_hosted'):
    store, pid, session = project
    configs = ModelConfigs(store.local.repository)
    config = configs.save('agent' if kind == 'text' else kind, url, model, 'fixture-key' if protocol == 'volcengine' else '',
                          connection_type=connection_type, protocol=protocol, auth_mode='bearer' if protocol == 'volcengine' else 'none', video_capabilities=caps)
    runner = CreationGeneration(store, configs)
    runner.provider = GenerationProviders(runner.store, transport=httpx.MockTransport(handler), poll_interval=0)
    item, spec = media(project, kind)
    updated = spec.model_copy(update={'prompt': 'Make an output', 'modelConfigId': UUID(config['id']), 'parameters': type(spec.parameters).model_validate(parameters)})
    assert send(store, pid, 'generationSpec.update', session=session, versions=[ver('generation_spec', spec)], spec=updated).status == 'applied'
    return runner, item, spec.id


async def submit(project, runner, item, spec_id):
    store, pid, session = project
    snapshot = store.snapshot(pid)
    spec = next(s for s in snapshot.generationSpecs if s.id == spec_id)
    current = next(i for i in snapshot.canvasItems if i.id == item.id)
    command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
        expectedVersions=[ver('generation_spec', spec), ver('canvas_item', current)],
        payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=item.id)))
    return command, await runner.execute(command, session=session)


async def done(runner):
    await asyncio.wait_for(asyncio.gather(*(job.future for job in list(runner.jobs.values()))), 15)


@pytest.mark.anyio
@pytest.mark.parametrize('model,protocol,ratio,size,expected,reference_count', [
    ('fixture', 'openai', '3:2', '1536x1024', '1536x1024', 2),
    ('Qwen/Qwen-Image-2.1', 'openai', '9:16', 'auto', '768x1344', 2),
    ('Tongyi-MAI/Z-Image-Turbo', 'openai', '16:9', 'auto', '1344x768', 0),
    ('fixture', 'volcengine', None, '2K', '2K', 2),
])
async def test_image_parameters_reach_wire_and_real_output_with_fixed_sources(project, model, protocol, ratio, size, expected, reference_count):
    store, pid, session = project
    calls = []
    async def handler(request):
        if request.headers['content-type'].startswith('multipart/'):
            fields, files = form(request)
        else:
            fields, files = json.loads(request.content), []
        calls.append((fields, files))
        width, height = (2048, 2048) if expected == '2K' else map(int, expected.split('x'))
        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(png((width, height))).decode()}]})
    runner, target, spec_id = setup(project, 'image', dict(size=size, aspectRatio=ratio), handler, model=model, protocol=protocol)
    try:
        source_ids = []
        assets = CreationToolAssets(store)
        for color in ['red', 'green'][:reference_count]:
            record = assets.import_file(pid, uuid4(), color+'.png', png(color=color), session)
            asset = assets.assets.get(pid, record['id'])
            item_id = uuid4()
            assert send(store, pid, 'canvas.show', session=session, item=dict(id=item_id, projectId=pid, kind='image', binding=dict(role='material', objectRef=asset_ref(asset)))).status == 'applied'
            current = store.snapshot(pid)
            spec = next(s for s in current.generationSpecs if s.id == spec_id)
            target = next(item for item in current.canvasItems if item.id == target.id)
            added = send(store, pid, 'reference.add', session=session, versions=[ver('generation_spec', spec), ver('canvas_item', target)], reference=dict(id=uuid4(), projectId=pid, targetSpecId=spec_id, order=len(source_ids), binding='follow_current', source=dict(id=item_id)))
            assert added.status == 'applied', added
            source_ids.append(str(asset.id))
        command, receipt = await submit(project, runner, target, spec_id)
        assert receipt.status == 'accepted', receipt
        await done(runner)
        snapshot = store.snapshot(pid)
        job = snapshot.jobs[-1]
        assert job.status == 'succeeded', job.errorDetails
        assert job.adopted
        assert job.inputSnapshot.spec.parameters.aspectRatio == ratio
        assert job.inputSnapshot.spec.parameters.size == size
        assert job.execution.size == job.adapterParameters['size'] == calls[0][0]['size'] == expected
        assert [str(ref.asset.assetId) for ref in job.inputSnapshot.references] == source_ids
        fields, files = calls[0]
        # Only Z-Image-Turbo fixes sampling at acceptance; the job records it and sends it from that record.
        sampling = {'num_inference_steps': 9, 'guidance_scale': 0.0} if model == 'Tongyi-MAI/Z-Image-Turbo' else {}
        assert {key: fields[key] for key in ('num_inference_steps', 'guidance_scale') if key in fields} == sampling
        assert (job.execution.numInferenceSteps, job.execution.guidanceScale) == (sampling.get('num_inference_steps'), sampling.get('guidance_scale'))
        if protocol == 'volcengine': assert len(fields.get('image', [])) == reference_count
        else: assert len(files) == reference_count
        if files: assert [data for _, data in files] == [png(color=color) for color in ['red', 'green']]
        asset = next(a for a in snapshot.assets if a.id == job.asset.assetId)
        assert (asset.metadata.width, asset.metadata.height) == ((2048, 2048) if expected == '2K' else tuple(map(int, expected.split('x'))))
        assert (await runner.execute(command, session=session)) == receipt
        assert len(calls) == 1
        assert CreationProjects(LocalProjects(store.local.repository)).snapshot(pid) == snapshot
    finally: await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('model,first_frame', [('fixture',False),('fixture',True),('MiniMaxAI/MiniMax-H3',False),('MiniMaxAI/MiniMax-H3',True),('FastH3-Omni',False)])
async def test_video_auto_resolution_respects_explicit_ratio_and_duration_on_wire(project, first_frame, model, monkeypatch):
    store, pid, _ = project
    if model == 'FastH3-Omni':
        monkeypatch.setattr(creation_generation, 'new_seed', lambda: 4242)
    calls, uploads = [], []
    clip = subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=blue:s=48x84:r=10','-t','0.3','-threads','1','-c:v','libx264','-pix_fmt','yuv420p','-movflags','frag_keyframe+empty_moov','-f','mp4','pipe:1'],capture_output=True,check=True).stdout
    def handler(request):
        if request.method == 'POST':
            fields, files = form(request)
            calls.append(fields); uploads.extend(files)
            return httpx.Response(200,json={'id':'video-1'})
        if request.url.path.endswith('/content'): return httpx.Response(200,content=clip)
        return httpx.Response(200,json={'status':'completed'})
    caps=dict(outputs=[dict(resolution='480P',width=832,height=480,durations=[5,8])],defaultResolution='480P',defaultDuration=5,dimensionStep=32)
    runner,target,spec_id=setup(project,'video',dict(videoMode='first_frame' if first_frame else 'reference',durationSeconds=8,aspectRatio='9:16',resolution='auto'),handler,model=model,protocol='vllm_omni',caps=caps)
    try:
        if first_frame:
            assets = CreationToolAssets(store)
            for index, color in enumerate(['red', 'green']):
                record = assets.import_file(pid, uuid4(), color+'.png', png((640, 480), color=color), project[2])
                asset = assets.assets.get(pid, record['id']); source_id = uuid4()
                assert send(store, pid, 'canvas.show', session=project[2], item=dict(id=source_id,projectId=pid,kind='image',binding=dict(role='material',objectRef=asset_ref(asset)))).status == 'applied'
                snapshot = store.snapshot(pid); spec = snapshot.generationSpecs[-1]
                current = next(i for i in snapshot.canvasItems if i.id == target.id)
                assert send(store,pid,'reference.add',session=project[2],versions=[ver('generation_spec',spec),ver('canvas_item',current)],reference=dict(id=uuid4(),projectId=pid,targetSpecId=spec_id,order=index,binding='follow_current',source=dict(id=source_id),role='first_frame' if index==1 else 'reference')).status == 'applied'
        _,receipt=await submit(project,runner,target,spec_id)
        assert receipt.status=='accepted',receipt
        await done(runner)
        snapshot=store.snapshot(pid); job=snapshot.jobs[-1]
        assert job.status=='succeeded',job.errorDetails
        assert calls[0]['size']=='480x832'
        if model == 'fixture':
            assert calls[0]['seconds'] == '8'
            assert 'num_frames' not in calls[0] and 'fps' not in calls[0]
            assert job.execution.numFrames is None
        else:
            assert calls[0]['num_frames'] == str(job.execution.numFrames) == '192'
            assert calls[0]['fps'] == str(job.execution.fps) == '24'
            assert 'seconds' not in calls[0]
        if model == 'FastH3-Omni':
            assert 'duration' not in json.loads(calls[0]['extra_params'])
            assert calls[0]['seed'] == '4242' and job.execution.seed == job.adapterParameters['seed'] == 4242
        assert job.execution.generateAudio is None
        assert job.execution.size=='480x832' and job.execution.durationSeconds==8
        assert job.inputSnapshot.spec.parameters.resolution=='auto'
        assert snapshot.generationSpecs[-1].parameters.videoMode==('first_frame' if first_frame else 'reference')
        assert [data for _,data in uploads]==([png((640, 480), color='green')] if first_frame else [])
        if first_frame: assert [r.transmission for r in job.inputSnapshot.references]==['context_only','content']
        assert job.inputSnapshot.spec.parameters.videoMode==('reference' if model=='FastH3-Omni' else 'first_frame')
        assert job.adopted
    finally: await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('protocol', ['openai','volcengine'])
async def test_audio_voice_reaches_actual_protocol_and_reopens(project,protocol):
    store,pid,_=project
    calls=[]
    audio=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','sine=frequency=440:sample_rate=24000','-t','0.3','-threads','1','-f','mp3','pipe:1'],capture_output=True,check=True).stdout
    def handler(request):
        calls.append(json.loads(request.content))
        if protocol=='openai': return httpx.Response(200,content=audio)
        return httpx.Response(200,text=json.dumps({'code':0,'data':base64.b64encode(audio).decode()})+'\n'+json.dumps({'code':20000000})+'\n')
    runner,target,spec_id=setup(project,'audio',dict(voice='voice_test-1',mode='tts',creationType='audio'),handler,protocol=protocol,model='doubao-seed-tts-2.0' if protocol=='volcengine' else 'fixture')
    try:
        _,receipt=await submit(project,runner,target,spec_id)
        assert receipt.status=='accepted',receipt
        await done(runner)
        snapshot=store.snapshot(pid);job=snapshot.jobs[-1]
        assert job.status=='succeeded',job.errorDetails
        if protocol=='openai': assert calls[0]['voice']==job.execution.voice=='voice_test-1'
        else: assert calls[0]['req_params']['speaker']==job.execution.speaker=='voice_test-1'
        assert job.inputSnapshot.spec.parameters.voice=='voice_test-1'
        assert 'fixture-key' not in job.model_dump_json()
        assert CreationProjects(LocalProjects(store.local.repository)).snapshot(pid)==snapshot
    finally: await runner.close()


def music_server(calls):
    audio=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t','0.3','-ac','2','-threads','1','-f','mp3','pipe:1'],capture_output=True,check=True).stdout
    def handler(request):
        assert request.url.path=='/v1/audio/speech'
        calls.append(json.loads(request.content))
        return httpx.Response(200,content=audio)
    return handler


@pytest.mark.anyio
@pytest.mark.parametrize('lyrics,expected', [('[verse]\n雨落在窗前', '[verse]\n雨落在窗前'), ('', '[intro]\n[verse]\n[chorus]\n[outro]')])
async def test_music_style_lyrics_and_length_reach_vllm_omni_music(project,lyrics,expected):
    store,pid,_=project
    calls=[]
    runner,target,spec_id=setup(project,'audio',dict(creationType='music',lyrics=lyrics,durationSeconds=45),music_server(calls),protocol='vllm_omni_music',model='m-a-p/YuE2-3B')
    try:
        _,receipt=await submit(project,runner,target,spec_id)
        assert receipt.status=='accepted',receipt
        await done(runner)
        job=store.snapshot(pid).jobs[-1]
        assert job.status=='succeeded',job.errorDetails
        seed=job.adapterParameters['seed']
        assert isinstance(seed,int) and 0<=seed<2**31
        assert calls==[{'model':'m-a-p/YuE2-3B','input':expected,'instructions':'Make an output','response_format':'mp3','max_new_tokens':1125,'seed':seed}]
        assert job.execution.creationType=='music' and job.execution.maxDurationSeconds==45 and job.execution.seed==seed
        assert job.inputSnapshot.model.inputRules.profile=='vllm-omni-music'
    finally: await runner.close()


@pytest.mark.anyio
async def test_generating_the_same_music_again_sends_a_new_seed(project,monkeypatch):
    # MiniMax Music 3 renders with seed 0 when none is sent, so the same
    # style, lyrics and length used to come back as the same song every time.
    store,pid,_=project
    calls=[]
    seeds=iter([11,22])
    monkeypatch.setattr(creation_generation,'new_seed',lambda:next(seeds))
    runner,target,spec_id=setup(project,'audio',dict(creationType='music',lyrics='[verse]\n雨落在窗前',durationSeconds=30),music_server(calls),protocol='vllm_omni_music',model='MiniMaxAI/MiniMax-Music3')
    try:
        for _ in range(2):
            _,receipt=await submit(project,runner,target,spec_id)
            assert receipt.status=='accepted',receipt
            await done(runner)
        jobs=store.snapshot(pid).jobs
        assert [job.status for job in jobs]==['succeeded','succeeded']
        assert [call['seed'] for call in calls]==[11,22]
        assert [(job.adapterParameters['seed'],job.execution.seed) for job in jobs]==[(11,11),(22,22)]
    finally: await runner.close()


@pytest.mark.anyio
async def test_recovered_music_job_sends_the_seed_fixed_at_acceptance(project,monkeypatch):
    store,pid,_=project
    configs=ModelConfigs(store.local.repository)
    config=configs.save('audio','http://fixture.invalid/v1','MiniMaxAI/MiniMax-Music3','',connection_type='self_hosted',protocol='vllm_omni_music',auth_mode='none')
    monkeypatch.setattr(creation_generation,'new_seed',lambda:7)
    task,_,_=prepared(CreationGeneration(store,configs),project,config,parameters=dict(creationType='music',lyrics='[verse]\n雨落在窗前'))
    # Recovery must send what the job was accepted with, not draw again.
    monkeypatch.setattr(creation_generation,'new_seed',lambda:8)
    calls=[]
    restarted=CreationGeneration(store,configs)
    restarted.provider=GenerationProviders(restarted.store,transport=httpx.MockTransport(music_server(calls)),poll_interval=0)
    try:
        await restarted.recover(str(pid),task['id'])
        await done(restarted)
    finally: await restarted.close()
    job=store.snapshot(pid).jobs[-1]
    assert job.status=='succeeded',job.errorDetails
    assert [call['seed'] for call in calls]==[7] and job.execution.seed==7


@pytest.mark.anyio
@pytest.mark.parametrize('seed_constraint,accepted', [
    ({'support': 'supported', 'type': 'integer', 'enum': [7]}, True),
    ({'support': 'supported', 'type': 'integer', 'enum': [8]}, False),
    ({'support': 'unsupported'}, False),
])
async def test_music_checks_the_seed_that_is_saved_and_sent(project, monkeypatch, seed_constraint, accepted):
    from opendirector.application.providers.model_availability import ModelAvailability
    from opendirector.integrations.capability_probe import CapabilityProbe
    from test_model_availability import document

    store, pid, session = project
    calls, checked = [], []
    monkeypatch.setattr(creation_generation, 'new_seed', lambda: 7)
    model = 'MiniMaxAI/MiniMax-Music3'
    runner, target, spec_id = setup(project, 'audio', dict(creationType='music', lyrics='A test song'),
        music_server(calls), protocol='vllm_omni_music', model=model)
    declaration = document('speech', 'lyrics_to_music', '/v1/audio/speech', 'audio', model=model)
    route = declaration['models'][0]['operations']['speech']['profiles'][0]['routes'][0]
    route['request'] = {'parameters': {'seed': seed_constraint}}
    probe = CapabilityProbe(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=declaration)))
    runner.availability = ModelAvailability(runner.configs, probe)
    require = runner.availability.require

    def check(config, request, prepared=None):
        checked.append(dict(request.parameters))
        return require(config, request, prepared)

    monkeypatch.setattr(runner.availability, 'require', check)
    before = store.snapshot(pid)
    try:
        command, receipt = await submit(project, runner, target, spec_id)
        assert receipt.status == ('accepted' if accepted else 'rejected'), receipt
        if accepted:
            await done(runner)
            job = store.snapshot(pid).jobs[-1]
            assert job.status == 'succeeded', job.errorDetails
            assert checked[-1]['seed'] == job.adapterParameters['seed'] == job.execution.seed == calls[0]['seed'] == 7
            assert await runner.execute(command, session=session) == receipt
            assert len(calls) == len(store.snapshot(pid).jobs) == 1
        else:
            after = store.snapshot(pid)
            assert not after.jobs and calls == []
            assert after.generationSpecs == before.generationSpecs and after.assets == before.assets
    finally:
        await runner.close()
        probe.close()


SCORE = 'X:1\nM:4/4\nL:1/16\nK:A\nV: Vocal\nA4A2F2A4A2F2|\n'


def recording(seconds=3):
    return subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i',f'sine=frequency=330:sample_rate=48000','-t',str(seconds),'-ac','2','-threads','1','-f','mp3','pipe:1'],capture_output=True,check=True).stdout


def follow_recording(project, target, spec_id, data, name='reference.mp3'):
    """Connect an imported recording to the music node, as a canvas edge does."""
    store, pid, session = project
    record = CreationToolAssets(store).import_file(pid, uuid4(), name, data, session)
    asset = CreationToolAssets(store).assets.get(pid, record['id'])
    item_id = uuid4()
    assert send(store, pid, 'canvas.show', session=session, item=dict(id=item_id, projectId=pid, kind='audio', binding=dict(role='material', objectRef=asset_ref(asset)))).status == 'applied'
    current = store.snapshot(pid)
    spec = next(s for s in current.generationSpecs if s.id == spec_id)
    target = next(item for item in current.canvasItems if item.id == target.id)
    added = send(store, pid, 'reference.add', session=session, versions=[ver('generation_spec', spec), ver('canvas_item', target)],
                 reference=dict(id=uuid4(), projectId=pid, targetSpecId=spec_id, order=0, binding='follow_current', source=dict(id=item_id)))
    assert added.status == 'applied', added
    return target, asset


def score_model(project, url='http://score.invalid/v1'):
    return ModelConfigs(project[0].local.repository).save('audio', url, 'm-a-p/SheetSage2', '', connection_type='self_hosted',
                                                          protocol='vllm_omni_score', auth_mode='none')


@pytest.mark.anyio
@pytest.mark.parametrize('mode', ['melody', 'full'])
async def test_music_follows_a_reference_recording_through_its_transcribed_score(project,mode):
    store,pid,_=project
    calls=[]
    reference=recording(20)
    def handler(request):
        if request.url.path=='/v1/audio/transcriptions':
            assert request.url.host=='score.invalid'
            calls.append(('score',)+form(request))
            return httpx.Response(200,json={'text':SCORE})
        assert request.url.path=='/v1/audio/speech'
        calls.append(('music',json.loads(request.content)))
        return httpx.Response(200,content=recording(0.3))
    parameters=dict(creationType='music',lyrics='[verse]\n雨落在窗前',durationSeconds=60)
    # By default the length follows the reference; the full-score case keeps the manual cap.
    if mode=='full': parameters.update(scoreMode='full',durationFromReference=False)
    runner,target,spec_id=setup(project,'audio',parameters,handler,protocol='vllm_omni_music',model='m-a-p/YuE2-3B')
    score=score_model(project)
    try:
        target,asset=follow_recording(project,target,spec_id,reference)
        _,receipt=await submit(project,runner,target,spec_id)
        assert receipt.status=='accepted',receipt
        await done(runner)
        job=store.snapshot(pid).jobs[-1]
        assert job.status=='succeeded',job.errorDetails
        # The recording is transcribed first; YuE2 then renders that score with the lyrics and style.
        (_,fields,files),(_,payload)=calls
        assert fields=={'model':'m-a-p/SheetSage2','response_format':'json','melody_only':'true' if mode=='melody' else 'false'}
        assert files==[('file',reference)]
        # A 20 s reference caps the piece at its length plus 10% headroom, 25 frames per second.
        seconds=math.ceil(asset.metadata.durationSeconds*1.1) if mode=='melody' else 60
        assert payload=={'model':'m-a-p/YuE2-3B','input':'[verse]\n雨落在窗前','instructions':'Make an output','response_format':'mp3',
                         'max_new_tokens':seconds*25,'seed':job.execution.seed,'extra_params':{'cot':mode,'abc':SCORE}}
        assert job.execution.maxDurationSeconds==seconds
        assert job.execution.scoreMode==job.adapterParameters['score_mode']==mode
        assert job.adapterParameters['score_model']=={'id':score['id'],'kind':'audio','modelId':'m-a-p/SheetSage2',
                                                      'url':'http://score.invalid/v1','protocol':'vllm_omni_score','connectionType':'self_hosted'}
        assert [ref.asset.assetId for ref in job.inputSnapshot.references]==[asset.id]
    finally: await runner.close()


@pytest.mark.anyio
async def test_reference_music_requires_a_transcription_model_and_a_model_that_follows_scores(project):
    calls=[]
    runner,target,spec_id=setup(project,'audio',dict(creationType='music'),lambda request:calls.append(request),protocol='vllm_omni_music',model='m-a-p/YuE2-3B')
    try:
        target,_=follow_recording(project,target,spec_id,recording())
        _,receipt=await submit(project,runner,target,spec_id)
        assert receipt.status=='rejected' and '扒谱模型' in receipt.issues[0].message,receipt
    finally: await runner.close()
    runner,target,spec_id=setup(project,'audio',dict(creationType='music'),lambda request:calls.append(request),protocol='vllm_omni_music',model='MiniMaxAI/MiniMax-Music3')
    score_model(project)
    try:
        target,_=follow_recording(project,target,spec_id,recording())
        _,receipt=await submit(project,runner,target,spec_id)
        assert receipt.status=='rejected' and '不支持参照音乐' in receipt.issues[0].message,receipt
        assert not project[0].snapshot(project[1]).jobs and not calls
    finally: await runner.close()


@pytest.mark.anyio
async def test_reference_music_fails_when_its_transcription_model_changed_after_acceptance(project):
    store,pid,_=project
    calls=[]
    runner,target,spec_id=setup(project,'audio',dict(creationType='music'),lambda request:calls.append(request),protocol='vllm_omni_music',model='m-a-p/YuE2-3B')
    score=score_model(project)
    try:
        target,_=follow_recording(project,target,spec_id,recording())
        original=runner.recover
        async def later(*args,**kwargs): return None
        runner.recover=later  # Accept without running, then edit the transcription model.
        _,receipt=await submit(project,runner,target,spec_id)
        assert receipt.status=='accepted',receipt
        ModelConfigs(store.local.repository).save('audio','http://moved.invalid/v1','m-a-p/SheetSage2','',score['id'],
                                                  connection_type='self_hosted',protocol='vllm_omni_score',auth_mode='none')
        runner.recover=original
        await runner.recover(str(pid),str(store.snapshot(pid).jobs[-1].id))
        await done(runner)
        job=store.snapshot(pid).jobs[-1]
        assert job.status=='failed' and '扒谱模型配置已变化' in job.errorDetails.message,job.errorDetails
        assert not calls
    finally: await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('kind,parameters,protocol', [
    ('audio',dict(creationType='audio'), 'vllm_omni_music'),
    ('audio',dict(creationType='music'), 'vllm_omni_score'),
    ('image',dict(aspectRatio='16:9'), 'openai'),
    ('image',dict(size='4096x4096'), 'openai'),
    ('image',dict(preset='product-views'), 'openai'),
    ('audio',dict(creationType='music'), 'openai'),
    ('audio',dict(mode='unified'), 'openai'),
    ('video',dict(generateAudio=False), 'vllm_omni'),
    ('video',dict(aspectRatio='9:16',resolution='auto'), 'vllm_omni'),
])
async def test_unsupported_intent_rejected_before_acceptance(project,kind,parameters,protocol):
    calls=[]
    runner,target,spec_id=setup(project,kind,parameters,lambda request:calls.append(request),protocol=protocol)
    try:
        _,receipt=await submit(project,runner,target,spec_id)
        assert receipt.status=='rejected',receipt
        assert not project[0].snapshot(project[1]).jobs and not calls
    finally: await runner.close()


@pytest.mark.anyio
async def test_text_token_limit_and_thinking_reach_streaming_request(project):
    calls=[]
    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, text='data: '+json.dumps({'choices':[{'delta':{'content':'Actual text'},'finish_reason':'stop'}]})+'\n\ndata: [DONE]\n\n', headers={'Content-Type':'text/event-stream'})
    runner,target,spec_id=setup(project,'text',dict(thinking='high',maxTokens=2048),handler)
    try:
        _,receipt=await submit(project,runner,target,spec_id)
        assert receipt.status=='accepted',receipt
        await done(runner)
        job=project[0].snapshot(project[1]).jobs[-1]
        assert job.status=='succeeded',job.errorDetails
        assert calls[0]['max_tokens']==job.execution.maxTokens==2048
        assert calls[0]['reasoning_effort']==job.execution.thinking=='high'
    finally: await runner.close()


@pytest.mark.anyio
async def test_parameter_edits_leave_accepted_input_fixed_and_restore_is_explicit(project):
    store,pid,session=project
    started,finish=asyncio.Event(),asyncio.Event()
    async def handler(request):
        started.set();await finish.wait()
        return httpx.Response(200,json={'data':[{'b64_json':base64.b64encode(png((1536,1024))).decode()}]})
    runner,target,spec_id=setup(project,'image',dict(aspectRatio='3:2',size='auto'),handler)
    try:
        command,receipt=await submit(project,runner,target,spec_id)
        assert receipt.status=='accepted'
        await asyncio.wait_for(started.wait(),3)
        spec=store.snapshot(pid).generationSpecs[-1]
        next_spec=spec.model_copy(update={'parameters':spec.parameters.model_copy(update={'aspectRatio':'1:1'})})
        assert send(store,pid,'generationSpec.update',session=session,versions=[ver('generation_spec',spec)],spec=next_spec).status=='applied'
        finish.set();await done(runner)
        snapshot=store.snapshot(pid);job=snapshot.jobs[-1];result=snapshot.results[-1]
        assert job.status=='succeeded' and not job.adopted
        assert job.inputSnapshot.spec.parameters.aspectRatio=='3:2' and job.execution.size=='1536x1024'
        current=snapshot.generationSpecs[-1]
        assert current.parameters.aspectRatio=='1:1' and current.currentResultId is None
        assert send(store,pid,'result.select',session=session,versions=[ver('generation_spec',current)],specId=spec_id,resultId=result.id).status=='applied'
        current=store.snapshot(pid).generationSpecs[-1]
        assert send(store,pid,'generationSpec.restore',session=session,versions=[ver('generation_spec',current)],specId=spec_id,commandId=command.commandId,referencePolicy='pinned').status=='applied'
        snapshot=store.snapshot(pid)
        assert snapshot.generationSpecs[-1].parameters.aspectRatio=='3:2'
        assert snapshot.generationSpecs[-1].currentResultId==result.id
        assert snapshot.jobs[-1].inputSnapshot==job.inputSnapshot
        assert CreationProjects(LocalProjects(store.local.repository)).snapshot(pid)==snapshot
    finally: finish.set();await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('generate_audio', [True, False])
async def test_seedance_audio_ratio_duration_and_resolution_reach_wire(project, generate_audio):
    calls=[]
    clip=subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=blue:s=48x84:r=10','-t','0.3','-threads','1','-c:v','libx264','-pix_fmt','yuv420p','-movflags','frag_keyframe+empty_moov','-f','mp4','pipe:1'],capture_output=True,check=True).stdout
    def handler(request):
        if request.method=='POST':
            calls.append(json.loads(request.content))
            return httpx.Response(200,json={'id':'seedance-1'})
        if request.url.path.endswith('/result.mp4'): return httpx.Response(200,content=clip)
        return httpx.Response(200,json={'status':'succeeded','content':{'video_url':'http://fixture.invalid/result.mp4'}})
    runner,target,spec_id=setup(project,'video',dict(durationSeconds=8,aspectRatio='9:16',resolution='720P',generateAudio=generate_audio),handler,model='doubao-seedance-2.0',protocol='volcengine',url='https://ark.cn-beijing.volces.com/api/plan/v3')
    try:
        _,receipt=await submit(project,runner,target,spec_id)
        assert receipt.status=='accepted',receipt
        await done(runner)
        job=project[0].snapshot(project[1]).jobs[-1]
        assert job.status=='succeeded',job.errorDetails
        assert calls[0]['generate_audio']==job.execution.generateAudio==generate_audio
        assert calls[0]['ratio']==job.inputSnapshot.spec.parameters.aspectRatio=='9:16'
        assert calls[0]['duration']==job.execution.durationSeconds==8
        assert calls[0]['resolution']==job.execution.resolution=='720p'
        assert job.adopted
    finally: await runner.close()


def test_unsupported_image_output_draft_blocks_only_its_own_generation(project):
    """#86: a 1:1 draft on an auto-only adapter must not make the canvas query fail."""
    from opendirector.application.creation.creation_canvas import CreationCanvas
    store, pid, session = project

    def handler(request):  # pragma: no cover - the query must never call the model
        raise AssertionError('canvas query must not reach the model service')

    runner, item, spec_id = setup(project, 'image', dict(size='2K', aspectRatio='1:1'), handler,
                                  model='doubao-seedream-5.0-flash', protocol='volcengine')
    canvas = CreationCanvas(store)
    projection = canvas.projection(pid)
    assert projection['capabilities'][str(item.id)].canGenerate is False
    assert projection['capabilities'][str(item.id)].canConfigureGeneration is True
    assert not store.snapshot(pid).jobs

    spec = next(s for s in store.snapshot(pid).generationSpecs if s.id == spec_id)
    fixed = spec.model_copy(update={'parameters': type(spec.parameters).model_validate(dict(size='2K', aspectRatio=None))})
    assert send(store, pid, 'generationSpec.update', session=session,
                versions=[ver('generation_spec', spec)], spec=fixed).status == 'applied'
    assert canvas.projection(pid)['capabilities'][str(item.id)].canGenerate is True


@pytest.mark.anyio
@pytest.mark.parametrize('seconds,frames', [(4, 96), (107 / 24, 107), (4.5, 108), (5.25, 126), (6.583333, 158), (15, 360)])
@pytest.mark.parametrize('model', ['MiniMaxAI/MiniMax-H3', 'FastH3-Omni'])
async def test_fractional_video_duration_survives_acceptance_and_wire(project, seconds, frames, model):
    calls = []
    clip = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=48x84:r=24',
        '-t', '0.3', '-threads', '1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
        '-movflags', 'frag_keyframe+empty_moov', '-f', 'mp4', 'pipe:1'], capture_output=True, check=True).stdout

    def handler(request):
        if request.method == 'POST':
            calls.append(form(request)[0])
            return httpx.Response(200, json={'id': 'fractional-video'})
        if request.url.path.endswith('/content'):
            return httpx.Response(200, content=clip)
        return httpx.Response(200, json={'status': 'completed'})

    runner, item, spec_id = setup(project, 'video',
        dict(videoMode='reference' if model == 'FastH3-Omni' else 'first_frame',
             durationSeconds=seconds, resolution='480P', aspectRatio='16:9'), handler,
        model=model, protocol='vllm_omni', caps=dict(outputs=[dict(resolution='480P', width=832,
            height=480, durations=[4, 15])], defaultResolution='480P', defaultDuration=4, dimensionStep=32))
    store, pid, _ = project
    try:
        _, receipt = await submit(project, runner, item, spec_id)
        assert receipt.status == 'accepted', receipt
        await done(runner)
        snapshot = store.snapshot(pid)
        job = snapshot.jobs[-1]
        assert job.status == 'succeeded', job.errorDetails
        assert job.inputSnapshot.spec.parameters.durationSeconds == seconds
        assert job.execution.durationSeconds == seconds
        assert calls[0]['num_frames'] == str(frames)
        assert calls[0]['fps'] == '24'
        assert 'seconds' not in calls[0]
        assert 'duration' not in json.loads(calls[0].get('extra_params', '{}'))
        assert job.execution.numFrames == frames
        assert CreationProjects(LocalProjects(store.local.repository)).snapshot(pid) == snapshot
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('caps', [None, dict(outputs=[dict(resolution='480P', width=832, height=480, durations=[4, 8])],
                                          defaultResolution='480P', defaultDuration=4, dimensionStep=32)])
async def test_generic_video_rejects_fractional_duration_before_submission(project, caps):
    def handler(request):
        pytest.fail('A fractional generic-video request must not reach the provider')

    runner, item, spec_id = setup(project, 'video', dict(durationSeconds=5.25, resolution='auto'), handler,
                                 model='fixture', protocol='vllm_omni', caps=caps)
    try:
        _, receipt = await submit(project, runner, item, spec_id)
        assert receipt.status == 'rejected', receipt
        assert not project[0].snapshot(project[1]).jobs
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_score_preparation_is_checkpointed_before_post_and_not_replayed(project):
    store, pid, _ = project
    calls = []

    def handler(request):
        calls.append((request.url.path, store.snapshot(pid).jobs[-1].phase))
        raise httpx.ReadTimeout('lost score response', request=request)

    runner, target, spec_id = setup(project, 'audio', dict(creationType='music'), handler,
                                    protocol='vllm_omni_music', model='m-a-p/YuE2-3B')
    score_model(project)
    try:
        target, _ = follow_recording(project, target, spec_id, recording())
        _, receipt = await submit(project, runner, target, spec_id)
        assert receipt.status == 'accepted'
        await done(runner)
        assert store.snapshot(pid).jobs[-1].recovery == 'review'
    finally:
        await runner.close()
    restarted = CreationGeneration(store, ModelConfigs(store.local.repository))
    restarted.provider = GenerationProviders(restarted.store, transport=httpx.MockTransport(handler))
    try:
        await restarted.start()
        await done(restarted)
        assert calls == [('/v1/audio/transcriptions', 'submit')]
    finally:
        await restarted.close()
