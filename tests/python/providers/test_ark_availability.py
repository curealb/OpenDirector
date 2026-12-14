"""Ark generation has its own task route, separate from standalone video tools."""
from types import SimpleNamespace

import pytest

from opendirector.application.providers.model_availability import ModelAvailability, generation_request, requests_for, tool_request
from opendirector.integrations.generation_capability_parameters import generation_capability_parameters
from test_model_availability import document, service


pytestmark = pytest.mark.cpu


def config():
    return {'kind': 'video', 'protocol': 'volcengine', 'modelId': 'doubao-seedance-2-0-260128',
            'url': 'https://gateway.test/doubao/api/v3', 'apiKey': 'fixture-key'}


def test_ark_catalogue_maps_the_configured_task_route_without_claiming_remote_success():
    availability = ModelAvailability(None)
    try:
        model = availability.model(config())
        assert model['status'] == 'unknown'
        assert model['reasonCode'] == 'not_checked'
        assert {item['profile'] for item in model['operations']} == {'text_to_video', 'image_to_video', 'video_to_video'}
        assert all(item['path'] == '/doubao/api/v3/contents/generations/tasks'
                   and item['method'] == 'POST' for item in model['operations'])
        for request in requests_for(config()):
            availability.require(config(), request)
        assert tool_request(config(), 'video.first_frame') is None
    finally:
        availability.probe.close()


@pytest.mark.parametrize('first_frame', [False, True])
def test_ark_admission_uses_its_json_fields_and_first_frame_role(first_frame):
    spec = SimpleNamespace(kind='video', parameters=SimpleNamespace(videoMode='first_frame'))
    references = [SimpleNamespace(transmission='content', role='first_frame',
                                  asset=SimpleNamespace(kind='image'))] if first_frame else []
    parameters = dict(duration=8.0, ratio='16:9', resolution='720p', generate_audio=False, watermark=False)
    request = generation_request(config(), spec, references, parameters=parameters)
    assert request.profile == ('image_to_video' if first_frame else 'text_to_video')
    assert request.path == '/doubao/api/v3/contents/generations/tasks'
    assert dict(request.parameters) == parameters
    assert type(dict(request.parameters)['duration']) is int
    assert 'seconds' not in dict(request.parameters)
    assert dict(request.input_counts) == ({'text': 1, 'image': 1, 'first_frame': 1} if first_frame else {'text': 1})
    assert generation_capability_parameters(config(), 'video', parameters) == dict(request.parameters)


@pytest.mark.parametrize('path,accepted', [('/doubao/api/v3/contents/generations/tasks', False),
                                         ('/doubao/api/v3/videos', True)])
def test_ark_checks_duration_only_on_its_actual_json_route(service, path, accepted):
    _, _, state, availability = service
    selected = config()
    declaration = document('video_generation', 'text_to_video', path, 'video',
                           model=selected['modelId'], now=state['clock'])
    declaration['models'][0]['operations']['video_generation']['profiles'][0]['routes'][0]['request'] = {
        'parameters': {'duration': {'type': 'integer', 'maximum': 5}}}
    state['document'] = declaration
    availability.prepare(selected, manual=True)
    request = generation_request(selected, SimpleNamespace(kind='video',
        parameters=SimpleNamespace(videoMode='first_frame')), [], parameters={'duration': 8.0})
    if accepted:
        availability.require(selected, request)
        assert availability.decision(selected, request)['reasonCode'] == 'route_not_declared'
    else:
        from opendirector.domain.projects import ProjectError
        with pytest.raises(ProjectError):
            availability.require(selected, request)


@pytest.mark.parametrize('parameters', [
    {'duration': 5.0}, {'duration': 5}, {'duration': 5.5},
    {'duration': False}, {'duration': '5'}, {},
])
def test_ark_checked_duration_matches_actual_json_without_mutating_intent(parameters, monkeypatch):
    import asyncio
    import json
    import httpx
    from opendirector.domain.generation import GenerationError
    from opendirector.integrations.volcengine import VolcengineGeneration
    selected = config()
    original = dict(parameters)
    checked = generation_capability_parameters(selected, 'video', parameters)
    payloads = []
    def handle(request):
        payloads.append(json.loads(request.content))
        return httpx.Response(400, json={'error': {'code': 'InvalidParameter'}})
    monkeypatch.setattr('opendirector.integrations.volcengine.generation_references',
        lambda *args, **kwargs: dict(prompt='fixture', images=[], imageRoles=[], audios=[],
                                    rules={'requestBytes': 1024 * 1024}))
    async def run():
        with pytest.raises(GenerationError):
            await VolcengineGeneration(None, httpx.MockTransport(handle)).generate(selected,
                dict(kind='video', prompt='fixture', parameters=parameters), None)
    asyncio.run(run())
    assert len(payloads) == 1
    sent = payloads[0]
    assert ('duration' in checked) == ('duration' in sent)
    if 'duration' in checked:
        assert checked['duration'] == sent['duration']
        assert type(checked['duration']) is type(sent['duration'])
        if type(original['duration']) in {int, float} and original['duration'] == 5:
            assert type(sent['duration']) is int
        else:
            assert type(sent['duration']) is type(original['duration'])
            assert sent['duration'] == original['duration']
    assert parameters == original
    if 'duration' in original:
        assert type(parameters['duration']) is type(original['duration'])
