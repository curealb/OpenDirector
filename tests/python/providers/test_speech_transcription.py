import asyncio
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from uuid import UUID, uuid4
from opendirector.application.creation.creation_canvas import asset_ref
from opendirector.domain.creation.commands import parse_command
import wave

import httpx
import pytest

from generation_helpers import new_project
from opendirector.agent.tools import AgentTools
from opendirector.agent.cli_transport import turn_environment
from opendirector.agent.context import RunContext
from opendirector.agent.gateway import ToolGateway
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.application.media_tools.tool_tasks import ToolTasks
from opendirector.application.providers.model_availability import ModelAvailability, generation_request, tool_request
from opendirector.domain.providers.capabilities import ImageRequest, TranscriptionRequest
from PIL import Image
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.model_adapters import adapter_for, capabilities_of
from opendirector.integrations.capability_probe import CapabilityProbe
from opendirector.integrations.providers import GenerationProviders
from opendirector.integrations.speech_transcription import transcription_result
from opendirector.domain.projects import ProjectError


pytestmark = pytest.mark.cpu
RESULT = {'text': 'Hello there.', 'segments': [
    {'id': 0, 'start': 0.0, 'end': 0.5, 'text': 'Hello', 'speaker': 'speaker_0'},
    {'id': 1, 'start': 0.5, 'end': 1.0, 'text': 'there.', 'speaker': 'speaker_1'}], 'language': 'en'}


def wav():
    output = io.BytesIO()
    with wave.open(output, 'wb') as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(16000)
        file.writeframes(b'\x00\x01' * 16000)
    return output.getvalue()


def test_asr_adapter_sends_audio_and_diarized_format_and_preserves_result(tmp_path):
    configs = ModelConfigs(tmp_path)
    public = configs.save('audio', 'http://asr.test/v1', 'OpenMOSS-Team/MOSS-Transcribe-Diarize', '',
                          connection_type='self_hosted', protocol='vllm_omni_asr')
    config = configs.resolve(public['id'], 'audio')
    calls = []
    def handle(request):
        assert request.url.path == '/v1/audio/transcriptions'
        body = request.read()
        assert b'diarized_json' in body and wav() in body
        calls.append(body)
        return httpx.Response(200, json=RESULT)
    adapter = adapter_for(config, httpx.MockTransport(handle))
    value = asyncio.run(adapter.transcribe(config, TranscriptionRequest(wav(), 'speech.wav')))
    assert value == RESULT and len(calls) == 1
    assert capabilities_of(config) == {'audio.transcribe'}
    with pytest.raises(ProjectError) as caught:
        GenerationProviders(None).validate('audio', config)
    assert caught.value.code == 'transcription_generation'


def test_transcription_catalog_names_the_adapter_without_claiming_remote_support(tmp_path):
    configs = ModelConfigs(tmp_path)
    public = configs.save('audio', 'http://asr.test/v1', 'OpenMOSS-Team/MOSS-Transcribe-Diarize', '',
                          connection_type='self_hosted', protocol='vllm_omni_asr', capability_auto_check=False)
    config = configs.resolve(public['id'], 'audio')
    availability = ModelAvailability(configs)
    value = availability.catalog()[0]['availability']
    operation, = value['operations']
    assert value['status'] == 'unknown' and value['reasonCode'] == 'not_checked'
    assert (operation['operation'], operation['profile'], operation['output'], operation['path']) == (
        'transcription', 'audio_to_text', 'text', '/v1/audio/transcriptions')
    request = tool_request(config, 'audio.transcribe', actual=True)
    assert request.profile == operation['profile'] and request.inputs == {'audio'}
    assert dict(request.input_counts) == {'audio': 1}
    assert tool_request(config, 'audio.speech') is None
    spec = SimpleNamespace(kind='audio', parameters=SimpleNamespace(creationType='speech'))
    assert generation_request(config, spec, []) is None


@pytest.mark.parametrize('changes', [
    {'segments': []}, {'text': ''}, {'segments': [{'text': 'bad', 'start': -1, 'end': 1}]},
    {'segments': [{'text': 'bad', 'start': 2, 'end': 1}]},
    {'segments': [{'text': 'bad', 'start': False, 'end': 1}]},
    {'segments': [{'text': 'bad', 'start': 0, 'end': float('nan')}]},
])
def test_invalid_transcription_cannot_be_registered_as_valid_output(changes):
    with pytest.raises(ValueError):
        transcription_result({**RESULT, **changes})


@pytest.mark.parametrize(('entry', 'target'), [('agent', 'none'), ('ui', 'none'), ('ui', 'moved'), ('ui', 'edited')])
def test_transcription_tool_saves_text_and_structured_segments_as_project_assets(tmp_path, entry, target):
    projects, project_id, session = new_project(tmp_path, 'Transcription')
    project_id = str(project_id)
    assets = CreationToolAssets(projects)
    source = assets.import_file(project_id, uuid4(), 'speech.wav', wav(), session)['id']
    source_node = uuid4()
    item = dict(id=source_node, projectId=project_id, kind='audio', binding=dict(
        role='material', objectRef=asset_ref(assets.assets.get(project_id, source))))
    command = parse_command(dict(commandId=uuid4(), projectId=project_id, type='canvas.show', payload=dict(item=item)))
    assert projects.execute(command, session=session).status == 'applied'
    canvas = {'nodeId': str(source_node), 'sourceNodeIds': [str(source_node)]}
    if target != 'none':
        target_id, spec_id = uuid4(), uuid4()
        spec = dict(id=spec_id, projectId=project_id, kind='text', purpose='draft')
        placeholder = dict(id=target_id, projectId=project_id, kind='text', title='Transcript',
                           binding=dict(role='empty', draftSpec=dict(id=spec_id)))
        show = parse_command(dict(commandId=uuid4(), projectId=project_id, type='creation.batch', payload=dict(operations=[
            dict(type='generationSpec.create', payload=dict(spec=spec)),
            dict(type='canvas.show', payload=dict(item=placeholder)),
        ])))
        assert projects.execute(show, session=session).status == 'applied'
        canvas.update(targetNodeId=str(target_id), targetKind='text', targetTitle='Transcript')
    configs = ModelConfigs(projects.local.repository)
    model = configs.save('audio', 'http://asr.test/v1', 'OpenMOSS-Team/MOSS-Transcribe-Diarize', '',
                         connection_type='self_hosted', protocol='vllm_omni_asr', capability_auto_check=False)
    calls = []
    def handle(request):
        calls.append(request.url.path)
        return httpx.Response(200, json=RESULT)
    async def run():
        service = ToolTasks(projects.local, configs, assets, projects=projects, transport=httpx.MockTransport(handle))
        try:
            task_id = str(uuid4())
            if entry == 'agent':
                business = AgentTools(projects, SimpleNamespace(tool_tasks=service), configs)
                async def call(name, arguments):
                    return await business.execute(UUID(project_id), uuid4(), session, str(uuid4()), name, arguments, [], None)
                arguments = dict(taskId=task_id, sourceAssetId=str(source), modelConfigId=model['id'])
                task = await call('audio_transcribe', arguments)
            else:
                task = await service.submit(project_id, {'id': task_id, 'tool': 'audio-transcribe', 'canvas': canvas,
                    'sourceAssetIds': [str(source)], 'boxes': [], 'parameters': {},
                    'modelConfigIds': {'audio.transcribe': model['id']}}, session)
            await asyncio.gather(*service.jobs.values())
            result = service.get(project_id, task['id'])
            if entry == 'agent':
                assert await call('transcription_task', dict(taskId=task_id, action='get')) == result
                assert (await call('audio_transcribe', arguments))['outputs'] == result['outputs']
                assert len(service.list(project_id)) == 1
                assert (await call('transcription_task', dict(taskId=task_id, action='publish')))['placement'] == 'placed'
                with pytest.raises(ProjectError):
                    await call('compression_task', dict(taskId=task_id, action='get'))
                return service.get(project_id, task_id)
            if target != 'none':
                current = projects.snapshot(project_id).canvasItems[1]
                if target == 'moved':
                    operation = dict(type='canvas.move', payload=dict(items=[dict(itemId=target_id, position=dict(x=650, y=125))]))
                else:
                    own = assets.import_file(project_id, uuid4(), 'edit.txt', b'My own text', session)
                    operation = dict(type='canvas.materialize', payload=dict(itemId=target_id, asset=asset_ref(
                        assets.assets.get(project_id, own['id']))))
                edit = parse_command(dict(commandId=uuid4(), projectId=project_id,
                    expectedVersions=[dict(objectType='canvas_item', id=target_id, revision=current.revision)], **operation))
                assert projects.execute(edit, session=session).status == 'applied'
            placed = service.placement(project_id, task['id'], 'placed', session)
            if target == 'edited':
                assert placed['placement'] == 'unplaced'
                return placed
            assert placed['placement'] == 'placed'
            assert service.placement(project_id, task['id'], 'placed', session, policy='explicit') == placed
            return placed
        finally:
            await service.close()
    result = asyncio.run(run())
    assert result['status'] == 'succeeded', result
    assert calls == ['/v1/audio/transcriptions']
    outputs = {item['name'].rsplit('.', 1)[-1]: item for item in result['outputs']}
    assert (outputs['json']['canvasItemId'] is None) == (target != 'none')
    reopened_project = type(projects)(projects.local).snapshot(project_id)
    original, transcript, *extra = reopened_project.canvasItems
    assert len(extra) == (1 if target == 'none' else 0)
    assert original.id == source_node
    assert transcript.kind == 'text' and transcript.id == UUID(outputs['txt']['canvasItemId'])
    if target != 'none':
        assert transcript.id == target_id and transcript.visible
    if target == 'moved':
        assert (transcript.position.x, transcript.position.y) == (650, 125)
    if target == 'edited':
        assert assets.read_bytes(project_id, str(transcript.binding.objectRef.assetId)) == b'My own text'
        return
    assert str(transcript.binding.objectRef.assetId) == outputs['txt']['id']
    assert assets.read_bytes(project_id, outputs['txt']['id']).decode() == RESULT['text']
    assert json.loads(assets.read_bytes(project_id, outputs['json']['id'])) == RESULT
    reopened = CreationToolAssets(type(projects)(projects.local))
    assert json.loads(reopened.read_bytes(project_id, outputs['json']['id']))['segments'][1]['speaker'] == 'speaker_1'


def test_agent_cli_transcribes_and_publishes_when_optional_declaration_is_absent(tmp_path):
    projects, pid, session = new_project(tmp_path, 'CLI transcription')
    assets = CreationToolAssets(projects)
    source = assets.import_file(str(pid), uuid4(), 'recording.wav', wav(), session)['id']
    configs = ModelConfigs(projects.local.repository)
    model = configs.save('audio', 'http://asr.test/v1', 'OpenMOSS-Team/MOSS-Transcribe-Diarize', '',
                         connection_type='self_hosted', protocol='vllm_omni_asr')
    calls = []
    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(404 if request.method == 'GET' else 200, json=RESULT)
    transport = httpx.MockTransport(respond)
    probe = CapabilityProbe(transport=transport, clock=lambda: 0.0)
    availability = ModelAvailability(configs, probe)
    availability.refresh([model['id']], manual=True)
    assert availability.catalog()[0]['availability']['reasonCode'] == 'protocol_unavailable'
    directory, _ = projects._published_manifest(pid)
    async def run():
        service = ToolTasks(projects.local, configs, assets, projects=projects, transport=transport, availability=availability)
        business = AgentTools(projects, SimpleNamespace(tool_tasks=service, availability=availability), configs)
        context = RunContext(runtime='codex', project_id=pid, turn_id=uuid4(), session=session,
            directory=directory, config=None, messages=[], selected_skills=[])
        gateway = ToolGateway(business, context)
        work = tmp_path / 'work'
        work.mkdir()
        task = str(uuid4())
        try:
            with tempfile.TemporaryDirectory(prefix='od-asr-') as temporary:
                async with turn_environment(work, gateway, asyncio.Queue(), Path(temporary)) as env:
                    env['PYTHONPATH'] = os.environ.get('PYTHONPATH', '')
                    async def invoke(*arguments):
                        result = await asyncio.to_thread(subprocess.run,
                            [sys.executable, '-m', 'opendirector.cli', *arguments], env=env,
                            capture_output=True, text=True, timeout=30)
                        assert result.returncode == 0, result.stderr + result.stdout
                        return json.loads(result.stdout)
                    listed = await invoke('capabilities', '--compact')
                    assert 'audio transcribe' in {item['command'] for item in listed['commands']}
                    accepted = await invoke('audio', 'transcribe', '--asset-id', str(source),
                        '--operation-id', task, '--model', model['id'])
                    assert accepted['id'] == task
                    await asyncio.gather(*service.jobs.values())
                    done = await invoke('audio', 'transcription-task', task)
                    assert done['status'] == 'succeeded', done
                    published = await invoke('audio', 'transcription-task', task, '--action', 'publish')
                    assert published['placement'] == 'placed'
                    outputs = {item['name'].rsplit('.', 1)[-1]: item for item in done['outputs']}
                    assert assets.read_bytes(str(pid), outputs['txt']['id']).decode() == RESULT['text']
                    assert json.loads(assets.read_bytes(str(pid), outputs['json']['id'])) == RESULT
        finally:
            await service.close()
            probe.close()
    asyncio.run(run())
    assert calls == ['/v1/omni/capabilities', '/v1/audio/transcriptions']


def test_local_moss_images_only_advertise_text_to_image_and_start_at_small_size(tmp_path):
    configs = ModelConfigs(tmp_path)
    model = configs.save('image', 'http://local.test/v1', 'OpenMOSS-Team/MOSS-Image-Base', '', connection_type='self_hosted')
    assert capabilities_of(configs.resolve(model['id'], 'image')) == {'image.generate'}
    assert model['inputRules']['maxImages'] == 0
    assert model['inputRules']['imageOutputs'][0] == {'aspectRatio': '1:1', 'size': '512x512'}


@pytest.mark.parametrize('model_id,connection,minimum_read_timeout', [
    ('OpenMOSS-Team/MOSS-Image-Base', 'self_hosted', 900),
    ('gpt-image-1', 'api', 240),
])
def test_image_http_timeout_allows_slow_local_moss_without_changing_api_defaults(model_id, connection, minimum_read_timeout):
    output = io.BytesIO()
    Image.new('RGB', (16, 16), 'red').save(output, 'PNG')
    config = {'kind': 'image', 'url': 'http://image.test/v1', 'modelId': model_id, 'apiKey': '',
              'protocol': 'openai', 'connectionType': connection, 'authMode': 'none'}
    def handle(request):
        assert request.extensions['timeout']['read'] >= minimum_read_timeout
        if connection == 'api':
            assert request.extensions['timeout']['read'] == 240
        assert request.extensions['timeout']['connect'] == 15
        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(output.getvalue()).decode()}]})
    result = asyncio.run(adapter_for(config, httpx.MockTransport(handle)).image(config,
        ImageRequest(prompt='A red mug.', width=1024, height=1024)))
    assert result.suffix == 'png' and result.data == output.getvalue()
