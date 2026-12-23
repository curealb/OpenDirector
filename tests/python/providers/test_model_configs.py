from contextlib import contextmanager
import json
import os
import threading
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector_api.localization import localized_error_for_language
from opendirector_api.main import create_app


pytestmark = pytest.mark.cpu


@contextmanager
def make_api_case(tmp_path):
    store = LocalProjects(tmp_path)
    headers = {"X-OpenDirector-Request": "1", "X-OpenDirector-Session": str(uuid4())}
    with TestClient(create_app(store), headers=headers) as client:
        yield client, store


@pytest.fixture
def api(tmp_path):
    with make_api_case(tmp_path) as value:
        yield value


def payload(kind="agent", **changes):
    return {"kind": kind, "url": "https://models.example/v1", "modelId": "demo-model", "apiKey": "test-secret", **changes}


def test_four_categories_survive_restart_without_exposing_secrets(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_four_categories_survive_restart_without_exposing_secrets(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_edit_preserves_blank_key_and_stable_id_then_delete(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_direct_proxy_mode_survives_restart_and_edits_without_changing_credentials(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_batch_service_applies_and_preserves_proxy_mode_for_its_models(api)


def check_four_categories_survive_restart_without_exposing_secrets(api):
    client, store = api
    configs = []
    for kind in ("agent", "image", "video", "audio", "agent"):
        response = client.post("/api/model-configs", json=payload(kind))
        assert response.status_code == 200
        assert "test-secret" not in response.text
        assert set(response.json()) == {"id", "kind", "url", "modelId", "inputRules", "connectionType", "protocol", "authMode", "proxyMode", "videoAdapter", "videoCapabilities", "inputModalities", "storageReady"}
        configs.append(response.json())
    assert len({item["id"] for item in configs}) == 5
    observed = client.get("/api/model-configs").json()
    assert all(item['availability']['status'] == 'unknown' for item in observed)
    assert [{key: value for key, value in item.items() if key != 'availability'} for item in observed] == configs
    assert ModelConfigs(store.repository).list() == configs
    assert not store.root.exists()
    path = store.state_dir / "models.json"
    assert json.loads(path.read_text())["models"][0]["apiKey"] == "test-secret"
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700


def test_model_catalog_reports_storage_readiness(api):
    client, store = api
    config = client.post("/api/model-configs", json=payload("audio")).json()
    assert config["storageReady"] is False
    assert client.get("/api/model-configs").json()[0]["storageReady"] is False
    saved = client.post(f"/api/model-services/{config['id']}/storage", json={
        "accessKey": "ak-test", "secretKey": "sk-test", "bucket": "bucket-test", "region": "region-test",
    })
    assert saved.status_code == 200, saved.text
    assert client.get("/api/model-configs").json()[0]["storageReady"] is True


def check_edit_preserves_blank_key_and_stable_id_then_delete(api):
    client, store = api
    config = client.post("/api/model-configs", json=payload()).json()
    path = f"/api/model-configs/{config['id']}"
    response = client.patch(path, json=payload(modelId="edited", apiKey=""))
    assert response.status_code == 200
    assert response.json()["id"] == config["id"]
    assert response.json()["modelId"] == "edited"
    file = store.state_dir / "models.json"
    assert json.loads(file.read_text())["models"][0]["apiKey"] == "test-secret"
    assert client.patch(path, json=payload(apiKey="replacement-secret")).status_code == 200
    assert json.loads(file.read_text())["models"][0]["apiKey"] == "replacement-secret"
    before = file.read_bytes()
    assert client.patch(path, json=payload("image")).status_code == 400
    assert file.read_bytes() == before
    assert client.delete(path).status_code == 204
    assert client.get("/api/model-configs").json() == []
    assert client.patch(path, json=payload()).status_code == 404


def check_direct_proxy_mode_survives_restart_and_edits_without_changing_credentials(api):
    client, store = api
    config = client.post('/api/model-configs', json=payload('image', proxyMode='direct')).json()
    assert config['proxyMode'] == 'direct'
    path = f"/api/model-configs/{config['id']}"
    edited = client.patch(path, json=payload('image', modelId='updated-image', apiKey='')).json()
    assert edited['proxyMode'] == 'direct'
    saved = ModelConfigs(store.repository).resolve(config['id'], 'image')
    assert saved['proxyMode'] == 'direct' and saved['apiKey'] == 'test-secret'
    assert client.patch(path, json=payload('image', apiKey='', proxyMode='system')).json()['proxyMode'] == 'system'
    before = (store.state_dir / 'models.json').read_bytes()
    assert client.patch(path, json=payload('image', proxyMode='invalid')).status_code == 422
    assert (store.state_dir / 'models.json').read_bytes() == before


def check_batch_service_applies_and_preserves_proxy_mode_for_its_models(api):
    client, store = api
    data = {**payload('image', proxyMode='direct'), 'modelIds': ['image-a', 'image-b']}
    response = client.post('/api/model-configs/batch', json=data)
    assert response.status_code == 200
    configs = response.json()
    assert {config['proxyMode'] for config in configs} == {'direct'}
    data.pop('proxyMode')
    data.update(configId=configs[0]['id'], apiKey='')
    updated = client.post('/api/model-configs/batch', json=data)
    assert updated.status_code == 200
    assert {config['proxyMode'] for config in updated.json()} == {'direct'}
    assert all(config['proxyMode'] == 'direct' for config in ModelConfigs(store.repository).list())


def test_validation_and_save_failures_preserve_file_and_hide_request_values(api, monkeypatch):
    from opendirector.infrastructure import model_configs

    client, store = api
    config = client.post("/api/model-configs", json=payload()).json()
    path = store.state_dir / "models.json"
    before = path.read_bytes()
    for changes in ({"url": "file:///private"}, {"url": "https://user:test-secret@models.example"},
                    {"url": "https://models.example?key=test-secret"}, {"modelId": "  "},
                    {"apiKey": ""}, {"kind": "unknown"}, {"modelId": None}):
        response = client.post("/api/model-configs", json=payload(**changes))
        assert response.status_code in {400, 422}
        assert "test-secret" not in response.text
        assert path.read_bytes() == before

    def fail_write(*args):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(model_configs, "write_json", fail_write)
    assert client.patch(f"/api/model-configs/{config['id']}", json=payload(modelId="unsaved")).status_code == 503
    assert path.read_bytes() == before
    assert client.delete(f"/api/model-configs/{config['id']}").status_code == 503
    assert client.get("/api/model-configs").json()[0]["modelId"] == "demo-model"


def test_corrupt_configuration_is_reported_without_overwriting(tmp_path):
    store = ModelConfigs(tmp_path)
    store.path.write_text('{"version":1,"models":[{"apiKey":"private"}]}')
    before = store.path.read_bytes()
    for operation in (store.list, lambda: store.save("agent", "https://example.com", "new", "new-secret")):
        with pytest.raises(ProjectError, match="原文件未覆盖") as failure:
            operation()
        assert "private" not in str(failure.value)
        assert store.path.read_bytes() == before


def test_model_config_routes_keep_local_request_protection(api):
    client, _ = api
    assert client.get("/api/model-configs", headers={"Origin": "https://untrusted.example"}).status_code == 403
    assert client.post("/api/model-configs", json=payload(), headers={"X-OpenDirector-Request": ""}).status_code == 403


def test_segmentation_protocol_serves_both_tools_without_generation(tmp_path_factory):
    for kind in ['image', 'video']:
        tmp_path = tmp_path_factory.mktemp('case')
        with make_api_case(tmp_path) as api:
            check_segmentation_protocol_serves_both_tools_without_generation(api, kind)


def check_segmentation_protocol_serves_both_tools_without_generation(api, kind):
    from opendirector.domain.creation.models import ModelConfigPublic, ModelSnapshot
    from opendirector.integrations.model_adapters import capabilities_of
    from opendirector.integrations.providers import GenerationProviders
    client, store = api
    response = client.post('/api/model-configs', json=payload(kind, protocol='vllm_omni_segmentation', modelId='facebook/sam3'))
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved['inputRules']['profile'] == 'vllm-omni-segmentation'
    assert saved['inputRules']['allowedKinds'] == [] and saved['inputRules']['videoModes'] == []
    assert ModelConfigs(store.repository).list() == [saved]
    public = ModelConfigPublic.model_validate(saved)
    ModelSnapshot(modelConfigId=public.id, **public.model_dump(exclude={'id', 'providerId', 'authMode', 'videoCapabilities', 'storageReady'}))
    private = ModelConfigs(store.repository).resolve(saved['id'], kind)
    assert capabilities_of(private) == {'image.segment', 'video.matting'}
    with pytest.raises(ProjectError, match='视觉分割模型'):
        GenerationProviders(store).validate(kind, private)
    catalog = client.get('/api/tools').json()
    assert catalog['selectionPreview']['available']
    for capability in ('image.segment', 'video.matting'):
        assert catalog['capabilities'][capability][0]['id'] == saved['id']
    assert not any(saved['id'] == model['id'] for model in catalog['capabilities'].get('image.generate', []))
    normal = 'openai' if kind == 'image' else 'vllm_omni'
    changed = client.patch(f"/api/model-configs/{saved['id']}", json=payload(kind, protocol=normal, apiKey=''))
    assert changed.status_code == 200, changed.text
    assert changed.json()['id'] == saved['id'] and changed.json()['protocol'] == normal
    assert ModelConfigs(store.repository).resolve(saved['id'], kind)['apiKey'] == 'test-secret'


def test_legacy_sam_configuration_can_be_edited_in_media_category(tmp_path_factory):
    for segmentation in [False, True]:
        for kind in ['image', 'video']:
            tmp_path = tmp_path_factory.mktemp('case')
            with make_api_case(tmp_path) as api:
                client, store = api
                legacy = client.post('/api/model-configs', json=payload('vision', protocol='vllm_omni', modelId='facebook/sam3')).json()
                assert client.get('/api/tools').json()['selectionPreview']['available']
                protocol = 'vllm_omni_segmentation' if segmentation else 'openai' if kind == 'image' else 'vllm_omni'
                changed = client.patch(f"/api/model-configs/{legacy['id']}", json=payload(kind,
                    protocol=protocol, modelId=legacy['modelId'], apiKey=''))
                assert changed.status_code == 200, changed.text
                assert changed.json()['id'] == legacy['id'] and changed.json()['kind'] == kind
                assert ModelConfigs(store.repository).resolve(legacy['id'], kind)['apiKey'] == 'test-secret'


def test_segmentation_rejects_generation_specific_configuration_and_wrong_categories(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_segmentation_rejects_generation_specific_configuration_and_wrong_categories(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_depth_protocol_serves_depth_capture_without_generation(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_score_protocol_transcribes_for_music_without_generating(api)


def check_segmentation_rejects_generation_specific_configuration_and_wrong_categories(api):
    client, store = api
    for kind in ('agent', 'audio'):
        assert client.post('/api/model-configs', json=payload(kind, protocol='vllm_omni_segmentation')).status_code == 400
    assert client.post('/api/model-configs', json=payload('video', protocol='vllm_omni_segmentation', videoAdapter='fasth3')).status_code == 400
    assert ModelConfigs(store.repository).list() == []


def check_depth_protocol_serves_depth_capture_without_generation(api):
    from opendirector.integrations.model_adapters import capabilities_of
    from opendirector.integrations.providers import GenerationProviders
    client, store = api
    response = client.post('/api/model-configs', json=payload('video', protocol='vllm_omni_depth',
                                                               modelId='depth-anything/Video-Depth-Anything-Small'))
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved['inputRules']['profile'] == 'vllm-omni-depth'
    assert saved['inputRules']['allowedKinds'] == [] and saved['inputRules']['videoModes'] == []
    private = ModelConfigs(store.repository).resolve(saved['id'], 'video')
    assert capabilities_of(private) == {'video.motion_capture'}
    with pytest.raises(ProjectError, match='视频深度模型'):
        GenerationProviders(store).validate('video', private)
    catalog = client.get('/api/tools').json()
    assert catalog['capabilities']['video.motion_capture'][0]['id'] == saved['id']
    assert 'video.generate' not in catalog['capabilities']
    for kind in ('agent', 'image', 'audio'):
        assert client.post('/api/model-configs', json=payload(kind, protocol='vllm_omni_depth')).status_code == 400
    assert client.post('/api/model-configs', json=payload('video', protocol='vllm_omni_depth', videoAdapter='fasth3')).status_code == 400
    assert ModelConfigs(store.repository).list() == [saved]


def check_score_protocol_transcribes_for_music_without_generating(api):
    from opendirector.integrations.model_adapters import capabilities_of
    from opendirector.integrations.providers import GenerationProviders
    client, store = api
    response = client.post('/api/model-configs', json=payload('audio', protocol='vllm_omni_score', modelId='m-a-p/SheetSage2'))
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved['inputRules']['profile'] == 'vllm-omni-score' and saved['inputRules']['allowedKinds'] == []
    private = ModelConfigs(store.repository).resolve(saved['id'], 'audio')
    assert capabilities_of(private) == {'audio.score'}
    with pytest.raises(ProjectError, match='扒谱模型'):
        GenerationProviders(store).validate('audio', private)
    for kind in ('agent', 'image', 'video'):
        assert client.post('/api/model-configs', json=payload(kind, protocol='vllm_omni_score')).status_code == 400
    # Only YuE2 follows a score, so only it accepts one reference recording.
    music = [client.post('/api/model-configs', json=payload('audio', protocol='vllm_omni_music', modelId=model)).json()['inputRules']
             for model in ('m-a-p/YuE2-3B', 'MiniMaxAI/MiniMax-Music3')]
    assert [(rules['allowedKinds'], rules['maxAudios']) for rules in music] == [(['audio'], 1), ([], 0)]


def test_generation_boundary_rejects_sam_before_creating_a_task(tmp_path_factory):
    for kind in ['image', 'video']:
        tmp_path = tmp_path_factory.mktemp('case')
        from generation_helpers import new_project, prepared
        from opendirector.application.creation.creation_generation import CreationGeneration
        project = new_project(tmp_path)
        configs = ModelConfigs(tmp_path)
        generation = CreationGeneration(project[0], configs)
        sam = configs.save(kind, 'http://fixture.invalid/v1', 'sam3', '',
            connection_type='self_hosted', protocol='vllm_omni_segmentation')
        with pytest.raises(ProjectError, match='视觉分割模型'):
            prepared(generation, project, sam)
        assert project[0].snapshot(project[1]).jobs == ()


def test_agent_model_test_uses_draft_without_saving(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_agent_model_test_uses_draft_without_saving(api, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_agent_model_test_requires_reply(api, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_discover_models_without_model_id_and_preserve_key(api, monkeypatch)


def check_agent_model_test_uses_draft_without_saving(api, monkeypatch):
    from opendirector.integrations.chat_completions import ChatCompletions

    client, store = api
    saved = client.post('/api/model-configs', json=payload()).json()
    before = (store.state_dir / 'models.json').read_bytes()
    calls = []

    async def stream(self, config, request):
        calls.append((config, request))
        yield {'type': 'delta', 'text': 'OK'}

    monkeypatch.setattr(ChatCompletions, 'stream', stream)
    response = client.post('/api/model-configs/test-agent', json=payload(
        configId=saved['id'], apiKey='', modelId='draft-model'))
    assert response.status_code == 200
    assert response.json()['elapsedMs'] >= 0
    assert calls[0][0]['apiKey'] == 'test-secret'
    assert calls[0][1]['model'] == 'draft-model'
    assert calls[0][1]['stream'] is True
    assert 'test-secret' not in response.text
    assert (store.state_dir / 'models.json').read_bytes() == before
    response = client.post('/api/model-configs/test-agent', json=payload(
        configId=saved['id'], apiKey='', url='https://other.example/v1'))
    assert response.status_code == 400
    assert len(calls) == 1


def check_agent_model_test_requires_reply(api, monkeypatch):
    from opendirector.integrations.chat_completions import ChatCompletions

    client, _ = api

    async def stream(self, config, request):
        yield {'type': 'thinking'}

    monkeypatch.setattr(ChatCompletions, 'stream', stream)
    response = client.post('/api/model-configs/test-agent', json=payload())
    assert response.status_code == 502
    assert '未返回正文' in response.json()['detail']
    assert client.post('/api/model-configs/test-agent', json=payload(kind='image')).status_code == 422


def check_discover_models_without_model_id_and_preserve_key(api, monkeypatch):
    client, store = api
    saved = client.post('/api/model-configs', json=payload()).json()
    before = (store.state_dir / 'models.json').read_bytes()
    calls = []

    async def models(config):
        calls.append(config)
        return [{'id': 'model-a'}, {'id': 'model-b'}, {'id': 'model-a'}]

    monkeypatch.setattr('opendirector.application.providers.model_catalog.read_service_models', models)
    response = client.post('/api/model-configs/discover', json=payload(
        modelId='', apiKey='', configId=saved['id']))
    assert response.status_code == 200
    assert response.json() == {'models': ['model-a', 'model-b']}
    assert calls[0]['apiKey'] == 'test-secret'
    assert (store.state_dir / 'models.json').read_bytes() == before
    response = client.post('/api/model-configs/discover', json=payload(
        modelId='', apiKey='', configId=saved['id'], url='https://other.example/v1'))
    assert response.status_code == 400
    assert len(calls) == 1


def test_connection_routes_accept_omitted_and_null_protocol(tmp_path_factory):
    for protocol in ["omitted", None]:
        tmp_path = tmp_path_factory.mktemp('case')
        with make_api_case(tmp_path) as api:
            with pytest.MonkeyPatch.context() as monkeypatch:
                check_connection_routes_accept_omitted_and_null_protocol(api, monkeypatch, protocol)


def check_connection_routes_accept_omitted_and_null_protocol(api, monkeypatch, protocol):
    client, _ = api

    async def models(config):
        return [{"id": "model-a"}]

    monkeypatch.setattr('opendirector.application.providers.model_catalog.read_service_models', models)
    extra = {} if protocol == "omitted" else {"protocol": None}
    discover = client.post('/api/model-configs/discover', json=payload(modelId='', **extra))
    assert discover.status_code == 200, discover.text
    assert discover.json() == {'models': ['model-a']}
    discover_many = client.post('/api/model-configs/discover-many', json={
        "url": "https://models.example/v1", "apiKey": "test-secret",
        "kinds": [{"kind": "agent", **extra}],
    })
    assert discover_many.status_code == 200, discover_many.text
    assert discover_many.json()["results"][0]["protocol"] == "openai"
    batch = client.post('/api/model-configs/batch', json=payload(modelIds=['model-a'], **extra))
    assert batch.status_code == 200, batch.text
    assert batch.json()[0]["protocol"] == "openai"
    connection = client.post('/api/model-configs/connections', json={
        "url": "https://models.example/v1", "apiKey": "test-secret",
        "entries": [{"kind": "agent", "modelIds": ["chat-a"], **extra}],
    })
    assert connection.status_code == 200, connection.text
    assert connection.json()["rejected"] == []


def test_read_service_models_protocol():
    import asyncio
    import httpx
    from opendirector.integrations.model_capabilities import read_service_models

    config = payload(protocol='openai', authMode='bearer')

    def respond(request):
        assert request.method == 'GET'
        assert request.url.path == '/v1/models'
        assert request.headers['Authorization'] == 'Bearer test-secret'
        return httpx.Response(200, json={'data': [{'id': 'model-a'}]})

    assert asyncio.run(read_service_models(config, httpx.MockTransport(respond))) == [{'id': 'model-a'}]
    with pytest.raises(ProjectError, match='HTTP 503') as failure:
        asyncio.run(read_service_models(config, httpx.MockTransport(
            lambda request: httpx.Response(503))))
    assert failure.value.code == 'model_list_http_error'
    assert 'GET https://models.example/v1/models' in str(failure.value)
    assert '服务端暂时不可用' in str(failure.value)
    with pytest.raises(ProjectError):
        asyncio.run(read_service_models(config, httpx.MockTransport(
            lambda request: httpx.Response(200, json={'data': [{'id': 123}]}))))
    with pytest.raises(ProjectError):
        asyncio.run(read_service_models(config, httpx.MockTransport(
            lambda request: httpx.Response(200, json={'error': {'message': 'Upstream rejected the request'}}))))


def test_every_model_kind_keeps_the_model_list_failure_code():
    for kind in ['agent', 'image', 'video', 'audio']:
        check_every_model_kind_keeps_the_model_list_failure_code(kind)


def check_every_model_kind_keeps_the_model_list_failure_code(kind):
    import asyncio
    import httpx
    from opendirector.integrations.model_capabilities import read_service_models

    config = payload(kind, protocol='openai', authMode='bearer')
    with pytest.raises(ProjectError, match='HTTP 401') as failure:
        asyncio.run(read_service_models(
            config, httpx.MockTransport(lambda request: httpx.Response(401))))
    assert failure.value.code == 'model_list_http_error'
    english = localized_error_for_language(
        'en-US', chinese=str(failure.value), status=failure.value.status,
        code=failure.value.code)
    assert english.startswith(
        'Could not load the model list (HTTP 401, GET https://models.example/v1/models): ')
    assert 'the key is invalid' in english
    assert localized_error_for_language(
        'zh-CN', chinese=str(failure.value), status=failure.value.status,
        code=failure.value.code) == str(failure.value)


def test_minimax_video_model_list_does_not_contact_provider():
    import asyncio
    import httpx
    from opendirector.integrations.model_capabilities import read_service_models

    config = payload('video', protocol='minimax_video_v2', authMode='bearer')
    transport = httpx.MockTransport(lambda _: pytest.fail('No catalog request expected'))
    models = asyncio.run(read_service_models(config, transport))
    assert [item['id'] for item in models] == ['MiniMax-H3', 'MiniMax-H3-Highspeed', 'MiniMax-H3-Lite', 'MiniMax-H3-Max']


def test_shared_service_batch_persists_one_credential_and_stable_models(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_shared_service_batch_persists_one_credential_and_stable_models(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_shared_service_batch_is_atomic_and_preserves_legacy_identity(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_delete_service_removes_group_atomically(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_batch_edit_legacy_segmentation_preserves_identity(api)


def check_shared_service_batch_persists_one_credential_and_stable_models(api):
    client, store = api
    response = client.post('/api/model-configs/batch', json=payload(modelIds=['one', 'two']))
    assert response.status_code == 200, response.text
    saved = response.json()
    assert len({item['providerId'] for item in saved}) == 1
    assert 'test-secret' not in response.text
    path = store.state_dir / 'models.json'
    raw = json.loads(path.read_text())
    assert len(raw['services']) == 1
    assert all('apiKey' not in item and 'url' not in item for item in raw['models'])
    assert path.read_text().count('test-secret') == 1
    configs = ModelConfigs(store.repository)
    assert configs.resolve(saved[1]['id'], 'agent')['apiKey'] == 'test-secret'
    updated = client.post('/api/model-configs/batch', json=payload(
        configId=saved[0]['id'], modelIds=['one', 'two', 'three'], apiKey='rotated'))
    assert updated.status_code == 200, updated.text
    assert [item['id'] for item in updated.json()[:2]] == [item['id'] for item in saved]
    assert configs.resolve(saved[1]['id'], 'agent')['apiKey'] == 'rotated'
    response = client.post('/api/model-configs/batch', json=payload(
        configId=saved[0]['id'], modelIds=['two'], apiKey=''))
    assert response.status_code == 200
    assert response.json()[0]['id'] == saved[1]['id']
    assert len(configs.list()) == 1
    client.delete('/api/model-configs/' + saved[1]['id'])
    assert json.loads(path.read_text())['services'] == {}


def check_shared_service_batch_is_atomic_and_preserves_legacy_identity(api):
    client, store = api
    saved = client.post('/api/model-configs', json=payload(modelId='one')).json()
    path = store.state_dir / 'models.json'
    before = path.read_bytes()
    response = client.post('/api/model-configs/batch', json=payload(
        configId=saved['id'], modelIds=['one', ''], apiKey=''))
    assert response.status_code == 400
    assert path.read_bytes() == before
    response = client.post('/api/model-configs/batch', json=payload(
        configId=saved['id'], modelIds=['one', 'two'], apiKey=''))
    assert response.status_code == 200, response.text
    assert response.json()[0]['id'] == saved['id']
    before = path.read_bytes()
    response = client.post('/api/model-configs/batch', json=payload(
        configId=saved['id'], modelIds=['one'], apiKey='', url='https://other.example/v1'))
    assert response.status_code == 400
    assert path.read_bytes() == before


def check_delete_service_removes_group_atomically(api):
    client, store = api
    saved = client.post('/api/model-configs/batch', json=payload(modelIds=['one', 'two'])).json()
    other = client.post('/api/model-configs', json=payload(modelId='other')).json()
    response = client.delete('/api/model-services/' + saved[0]['id'])
    assert response.status_code == 204
    observed = client.get('/api/model-configs').json()
    assert [{key: value for key, value in item.items() if key != 'availability'} for item in observed] == [other]
    assert json.loads((store.state_dir / 'models.json').read_text())['services'] == {}


def check_batch_edit_legacy_segmentation_preserves_identity(api):
    client, _ = api
    saved = client.post('/api/model-configs', json=payload('vision', protocol='vllm_omni', modelId='facebook/sam3')).json()
    response = client.post('/api/model-configs/batch', json=payload(
        'image', protocol='vllm_omni_segmentation', configId=saved['id'],
        modelIds=['facebook/sam3', 'other-segmentation'], apiKey=''))
    assert response.status_code == 200, response.text
    assert response.json()[0]['id'] == saved['id']
    assert len(client.get('/api/model-configs').json()) == 2


def test_agent_media_inputs_persist_through_batch_edits_and_restart(api):
    client, store = api
    modalities = ['text', 'image', 'video', 'audio']
    saved = client.post('/api/model-configs/batch', json=payload(modelIds=['vision-agent'],
        inputModalities=list(reversed(modalities)))).json()[0]
    assert saved['inputModalities'] == modalities
    resolved = ModelConfigs(store.repository).resolve(saved['id'], 'agent')
    assert resolved['inputModalities'] == modalities
    unchanged = client.patch('/api/model-configs/' + saved['id'], json=payload(modelId='vision-agent', apiKey=''))
    assert unchanged.status_code == 200
    assert unchanged.json()['inputModalities'] == modalities
    disabled = client.post('/api/model-configs/batch', json=payload(configId=saved['id'],
        modelIds=['vision-agent'], apiKey='', inputModalities=['text']))
    assert disabled.status_code == 200
    assert disabled.json()[0]['inputModalities'] == ['text']


def test_invalid_agent_input_modalities_do_not_write(tmp_path_factory):
    for modalities in [[], ['image'], ['text', 'text'], ['text', 'file']]:
        tmp_path = tmp_path_factory.mktemp('case')
        with make_api_case(tmp_path) as api:
            client, store = api
            response = client.post('/api/model-configs', json=payload(inputModalities=modalities))
            assert response.status_code in {400, 422}
            assert ModelConfigs(store.repository).list() == []


def test_media_generation_model_cannot_declare_agent_modalities(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_media_generation_model_cannot_declare_agent_modalities(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_batch_model_options_are_independent_and_survive_connection_edits(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_batch_video_cards_keep_distinct_adapter_and_output_settings(api)


def check_media_generation_model_cannot_declare_agent_modalities(api):
    client, _ = api
    response = client.post('/api/model-configs', json=payload(kind='image', inputModalities=['text', 'image']))
    assert response.status_code == 400


def check_batch_model_options_are_independent_and_survive_connection_edits(api):
    client, store = api
    request = payload(protocol='openai', modelIds=['text-model', 'vision-model'], modelOptions={
        'text-model': {'inputModalities': ['text']},
        'vision-model': {'inputModalities': ['text', 'image']}})
    response = client.post('/api/model-configs/batch', json=request)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert [item['inputModalities'] for item in saved] == [['text'], ['text', 'image']]
    assert saved[0]['providerId'] == saved[1]['providerId']
    refreshed = client.post('/api/model-configs/batch', json={**request, 'configId': saved[0]['id'], 'apiKey': '', 'modelOptions': {}, 'modelIds': ['text-model', 'vision-model', 'new-model']})
    assert refreshed.status_code == 200, refreshed.text
    assert [item['inputModalities'] for item in refreshed.json()][:2] == [['text'], ['text', 'image']]
    assert [item['id'] for item in refreshed.json()][:2] == [item['id'] for item in saved]
    assert ModelConfigs(store.repository).list() == refreshed.json()
    before = client.get('/api/model-configs').json()
    failed = client.post('/api/model-configs/batch', json={**request, 'configId': saved[0]['id'], 'modelOptions': {'not-selected': {'inputModalities': ['text']}}})
    assert failed.status_code == 400
    assert client.get('/api/model-configs').json() == before


def check_batch_video_cards_keep_distinct_adapter_and_output_settings(api):
    client, _ = api
    caps = {'outputs': [{'resolution': '540P', 'durations': [5], 'width': 960, 'height': 540}], 'defaultResolution': '540P', 'defaultDuration': 5}
    response = client.post('/api/model-configs/batch', json=payload('video', protocol='vllm_omni', modelIds=['custom', 'MiniMax-H3'], modelOptions={
        'custom': {'videoAdapter': 'standard', 'videoCapabilities': caps},
        'MiniMax-H3': {'videoAdapter': 'minimax_h3', 'videoCapabilities': None}}))
    assert response.status_code == 200, response.text
    first, second = response.json()
    assert first['videoCapabilities']['outputs'][0]['resolution'] == '540P'
    assert second['videoCapabilities'] is None and second['inputRules']['profile'] == 'vllm-omni-h3'


def connection_payload(**changes):
    return {
        "url": "https://models.example/v1",
        "apiKey": "test-secret",
        "entries": [
            {"kind": "agent", "modelIds": ["chat-a", "chat-b"]},
            {"kind": "image", "protocol": "openai", "modelIds": ["image-a"]},
        ],
        **changes,
    }


def test_connection_saves_every_kind_under_one_provider_id(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_connection_saves_every_kind_under_one_provider_id(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_connection_carries_per_model_options_and_connection_type(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_connection_reports_partial_failure_and_a_retry_reuses_the_same_provider_id(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_rotating_a_connection_credential_updates_every_kind(api)


def check_connection_saves_every_kind_under_one_provider_id(api):
    client, store = api
    response = client.post("/api/model-configs/connections", json=connection_payload())
    assert response.status_code == 200, response.text
    assert "test-secret" not in response.text
    receipt = response.json()
    assert receipt["rejected"] == []
    assert receipt["kinds"] == ["agent", "image"]
    assert sorted(item["kind"] for item in receipt["saved"]) == ["agent", "agent", "image"]
    listed = client.get("/api/model-configs").json()
    assert {item["providerId"] for item in listed} == {receipt["providerId"]}
    raw = json.loads((store.state_dir / "models.json").read_text())
    assert len(raw["services"]) == 1
    assert (store.state_dir / "models.json").read_text().count("test-secret") == 1


def check_connection_carries_per_model_options_and_connection_type(api):
    client, store = api
    response = client.post("/api/model-configs/connections", json=connection_payload(
        connectionType="self_hosted", apiKey="",
        entries=[
            {"kind": "agent", "modelIds": ["chat-a"],
             "modelOptions": {"chat-a": {"inputModalities": ["text", "image"]}}},
            {"kind": "audio", "protocol": "openai", "modelIds": ["cosyvoice3-0.5b"]},
        ]))
    assert response.status_code == 200, response.text
    saved = {item["kind"]: item for item in response.json()["saved"]}
    assert saved["agent"]["inputModalities"] == ["text", "image"]
    assert saved["agent"]["connectionType"] == "self_hosted"
    assert saved["audio"]["connectionType"] == "self_hosted"
    assert saved["audio"]["inputRules"]["voiceLibrary"]["provider"] == "vllm_omni"
    assert not store.root.exists()


def test_connection_save_keeps_matching_credentials_separate(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_matching_credentials_keep_separate_models_and_options(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_identical_create_requests_stay_separate_without_request_id(api)


def check_matching_credentials_keep_separate_models_and_options(api):
    client, store = api
    first = client.post("/api/model-configs/connections", json=connection_payload(
        entries=[{"kind": "agent", "modelIds": ["chat-a"],
                  "modelOptions": {"chat-a": {"inputModalities": ["text"]}}}]))
    assert first.status_code == 200, first.text
    second = client.post("/api/model-configs/connections", json=connection_payload(
        entries=[{"kind": "agent", "modelIds": ["chat-b"],
                  "modelOptions": {"chat-b": {"inputModalities": ["text", "image"]}}}]))
    assert second.status_code == 200, second.text
    assert second.json()["providerId"] != first.json()["providerId"]
    listed = client.get("/api/model-configs").json()
    assert len(listed) == 2
    by_model = {item["modelId"]: item for item in listed}
    assert set(by_model) == {"chat-a", "chat-b"}
    assert by_model["chat-a"]["providerId"] == first.json()["providerId"]
    assert by_model["chat-a"]["inputModalities"] == ["text"]
    assert by_model["chat-b"]["providerId"] == second.json()["providerId"]
    assert by_model["chat-b"]["inputModalities"] == ["text", "image"]
    raw = json.loads((store.state_dir / "models.json").read_text())
    assert set(raw["services"]) == {first.json()["providerId"], second.json()["providerId"]}


def check_identical_create_requests_stay_separate_without_request_id(api):
    client, store = api
    first = client.post("/api/model-configs/connections", json=connection_payload())
    assert first.status_code == 200, first.text
    second = client.post("/api/model-configs/connections", json=connection_payload())
    assert second.status_code == 200, second.text
    assert second.json()["providerId"] != first.json()["providerId"]
    listed = client.get("/api/model-configs").json()
    assert len(listed) == 6
    assert {item["providerId"] for item in listed} == {
        first.json()["providerId"], second.json()["providerId"]}
    raw = json.loads((store.state_dir / "models.json").read_text())
    assert len(raw["services"]) == 2


def test_connection_save_retry_with_same_request_id_reuses_provider(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_connection_save_retry_with_same_request_id_reuses_provider(api)


def check_connection_save_retry_with_same_request_id_reuses_provider(api):
    client, store = api
    request_id = str(uuid4())
    first = client.post("/api/model-configs/connections", json=connection_payload(
        requestId=request_id))
    assert first.status_code == 200, first.text
    retried = client.post("/api/model-configs/connections", json=connection_payload(
        requestId=request_id))
    assert retried.status_code == 200, retried.text
    assert retried.json()["providerId"] == first.json()["providerId"]
    listed = client.get("/api/model-configs").json()
    assert len(listed) == 3
    assert {item["providerId"] for item in listed} == {first.json()["providerId"]}
    raw = json.loads((store.state_dir / "models.json").read_text())
    assert list(raw["services"]) == [first.json()["providerId"]]
    other = client.post("/api/model-configs/connections", json=connection_payload(
        requestId=str(uuid4())))
    assert other.status_code == 200, other.text
    assert other.json()["providerId"] != first.json()["providerId"]
    assert len(client.get("/api/model-configs").json()) == 6


def test_connection_request_replay_does_not_overwrite_later_edit(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_connection_request_replay_does_not_overwrite_later_edit(api)


def check_connection_request_replay_does_not_overwrite_later_edit(api):
    client, store = api
    request_id = str(uuid4())
    original = connection_payload(requestId=request_id, entries=[
        {"kind": "agent", "modelIds": ["chat-a"]},
        {"kind": "image", "protocol": "openai", "modelIds": ["image-a"]},
    ])
    first = client.post("/api/model-configs/connections", json=original)
    assert first.status_code == 200, first.text
    provider_id = first.json()["providerId"]
    edited = client.post("/api/model-configs/connections", json=connection_payload(
        providerId=provider_id,
        entries=[{"kind": "agent", "modelIds": ["chat-b"]}],
    ))
    assert edited.status_code == 200, edited.text
    assert edited.json()["providerId"] == provider_id
    assert {item["modelId"] for item in client.get("/api/model-configs").json()} == {
        "chat-b", "image-a"}
    replay = client.post("/api/model-configs/connections", json=original)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()
    listed = client.get("/api/model-configs").json()
    assert {item["modelId"] for item in listed} == {"chat-b", "image-a"}
    assert {item["providerId"] for item in listed} == {provider_id}
    raw = json.loads((store.state_dir / "models.json").read_text())
    assert list(raw["services"]) == [provider_id]


def test_connection_edited_retry_replaces_previous_committed_modalities(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_connection_edited_retry_replaces_previous_committed_modalities(api)


def check_connection_edited_retry_replaces_previous_committed_modalities(api):
    client, store = api
    first_id = str(uuid4())
    original = connection_payload(requestId=first_id, entries=[
        {"kind": "agent", "modelIds": ["chat-a"]},
        {"kind": "image", "protocol": "openai", "modelIds": ["image-a"]},
        {"kind": "video", "protocol": "minimax_video_v2", "modelIds": ["MiniMax-H3"]},
    ])
    first = client.post("/api/model-configs/connections", json=original)
    assert first.status_code == 200, first.text
    provider_id = first.json()["providerId"]
    retry_id = str(uuid4())
    edited = client.post("/api/model-configs/connections", json=connection_payload(
        requestId=retry_id, previousRequestId=first_id,
        entries=[
            {"kind": "agent", "modelIds": ["chat-a"]},
            {"kind": "video", "protocol": "minimax_video_v2", "modelIds": ["MiniMax-H3"]},
        ]))
    assert edited.status_code == 200, edited.text
    assert edited.json()["providerId"] == provider_id
    assert edited.json()["kinds"] == ["agent", "video"]
    listed = client.get("/api/model-configs").json()
    assert {item["providerId"] for item in listed} == {provider_id}
    assert sorted(item["kind"] for item in listed) == ["agent", "video"]
    replay = client.post("/api/model-configs/connections", json=original)
    assert replay.status_code == 200, replay.text
    assert replay.json()["providerId"] == provider_id
    assert replay.json()["kinds"] == ["agent", "image", "video"]
    assert sorted(item["kind"] for item in client.get("/api/model-configs").json()) == [
        "agent", "video"]
    edited_request = connection_payload(
        requestId=retry_id, previousRequestId=first_id,
        entries=[
            {"kind": "agent", "modelIds": ["chat-a"]},
            {"kind": "video", "protocol": "minimax_video_v2", "modelIds": ["MiniMax-H3"]},
        ])
    replay_edited = client.post("/api/model-configs/connections", json=edited_request)
    assert replay_edited.status_code == 200, replay_edited.text
    assert replay_edited.json() == edited.json()
    assert sorted(item["kind"] for item in client.get("/api/model-configs").json()) == [
        "agent", "video"]
    raw = json.loads((store.state_dir / "models.json").read_text())
    assert list(raw["services"]) == [provider_id]


def test_connection_request_id_rejects_changed_draft(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_connection_request_id_rejects_changed_draft(api)


def check_connection_request_id_rejects_changed_draft(api):
    client, store = api
    request_id = str(uuid4())
    first = client.post("/api/model-configs/connections", json=connection_payload(
        requestId=request_id, entries=[{"kind": "agent", "modelIds": ["chat-a"]}]))
    assert first.status_code == 200, first.text
    changed = client.post("/api/model-configs/connections", json=connection_payload(
        requestId=request_id, entries=[{"kind": "agent", "modelIds": ["chat-b"]}]))
    assert changed.status_code == 409, changed.text
    assert changed.json()["code"] == "connection_request_conflict"
    listed = client.get("/api/model-configs").json()
    assert [(item["modelId"], item["providerId"]) for item in listed] == [
        ("chat-a", first.json()["providerId"])]
    raw = json.loads((store.state_dir / "models.json").read_text())
    assert list(raw["services"]) == [first.json()["providerId"]]


def test_connection_interrupted_write_persists_config_and_receipt_together(tmp_path, monkeypatch):
    from opendirector.infrastructure import model_configs

    store = ModelConfigs(tmp_path)
    request_id = str(uuid4())
    body = connection_payload(requestId=request_id, entries=[
        {"kind": "agent", "modelIds": ["chat-a"]},
        {"kind": "image", "protocol": "openai", "modelIds": ["image-a"]},
    ])
    original_write = model_configs.write_json
    calls = []

    def crash_after_commit(path, value):
        calls.append((path, value))
        original_write(path, value)
        raise OSError("simulated interruption after commit")

    monkeypatch.setattr(model_configs, "write_json", crash_after_commit)
    with pytest.raises(OSError):
        store.save_connection(
            body["url"], body["apiKey"], body["entries"], request_id=request_id)
    assert len(calls) == 1
    assert calls[0][0] == store.path
    assert not (store.directory / "connection_requests.json").exists()
    raw = json.loads(store.path.read_text())
    assert request_id in raw["connectionRequests"]
    assert len(raw["models"]) == 2
    provider_id = raw["connectionRequests"][request_id]["receipt"]["providerId"]
    assert {item["providerId"] for item in raw["models"]} == {provider_id}
    before_replay = store.path.read_bytes()

    monkeypatch.setattr(model_configs, "write_json", original_write)
    replay_calls = []
    monkeypatch.setattr(
        model_configs, "write_json",
        lambda path, value: replay_calls.append((path, value)))
    replayed = store.save_connection(
        body["url"], body["apiKey"], body["entries"], request_id=request_id)
    assert replay_calls == []
    assert replayed == raw["connectionRequests"][request_id]["receipt"]
    assert store.path.read_bytes() == before_replay
    assert len(store.list()) == 2


def check_connection_reports_partial_failure_and_a_retry_reuses_the_same_provider_id(api):
    client, store = api
    response = client.post("/api/model-configs/connections", json=connection_payload(entries=[
        {"kind": "agent", "modelIds": ["chat-a"]},
        {"kind": "video", "protocol": "openai", "modelIds": ["video-a"]},
    ]))
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert [item["kind"] for item in receipt["saved"]] == ["agent"]
    assert [item["kind"] for item in receipt["rejected"]] == ["video"]
    assert receipt["rejected"][0]["code"] == "invalid_input"
    assert receipt["rejected"][0]["message"], "the receipt keeps the server diagnostic"
    assert receipt["kinds"] == ["agent"]
    retried = client.post("/api/model-configs/connections", json=connection_payload(providerId=receipt["providerId"], entries=[
        {"kind": "video", "protocol": "minimax_video_v2", "modelIds": ["MiniMax-H3"]},
    ]))
    assert retried.status_code == 200, retried.text
    retry_receipt = retried.json()
    assert retry_receipt["providerId"] == receipt["providerId"]
    assert retry_receipt["kinds"] == ["agent", "video"]
    assert {item["providerId"] for item in client.get("/api/model-configs").json()} == {receipt["providerId"]}


def check_rotating_a_connection_credential_updates_every_kind(api):
    client, store = api
    receipt = client.post("/api/model-configs/connections", json=connection_payload()).json()
    provider_id = receipt["providerId"]
    rotated = client.post("/api/model-configs/connections", json=connection_payload(
        apiKey="rotated-secret", providerId=provider_id,
        entries=[{"kind": "image", "protocol": "openai", "modelIds": ["image-a"]}]))
    assert rotated.status_code == 200, rotated.text
    raw = (store.state_dir / "models.json").read_text()
    assert "test-secret" not in raw
    saved = json.loads(raw)
    assert {item["kind"] for item in saved["models"]} == {"agent", "image"}
    assert {item["providerId"] for item in saved["models"]} == {provider_id}
    assert saved["services"][provider_id]["apiKey"] == "rotated-secret"


def test_deleting_a_connection_during_a_save_cannot_resurrect_it(tmp_path, monkeypatch):
    configs = ModelConfigs(tmp_path)
    created = configs.save_connection('https://models.example/v1', 'test-secret',
                                      [{'kind': 'agent', 'modelIds': ['chat-a']}])
    provider_id = created['providerId']
    model_id = created['saved'][0]['id']

    writing = threading.Event()
    deleted = []
    original = ModelConfigs.save_many

    def stalled_save(self, *args, **kwargs):
        writing.set()
        time.sleep(0.3)
        return original(self, *args, **kwargs)

    def delete_connection():
        writing.wait(timeout=5)
        configs.delete_service(model_id)
        deleted.append(True)

    monkeypatch.setattr(ModelConfigs, 'save_many', stalled_save)
    deleting = threading.Thread(target=delete_connection)
    deleting.start()
    receipt = configs.save_connection('https://models.example/v1', 'test-secret',
                                      [{'kind': 'agent', 'modelIds': ['chat-a']}],
                                      provider_id=provider_id)
    deleting.join(timeout=5)
    assert deleted == [True]
    assert [item['kind'] for item in receipt['saved']] == ['agent']
    assert configs.list() == []


def test_connection_rejects_duplicate_kinds_unknown_connections_and_bad_address(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_connection_rejects_duplicate_kinds_unknown_connections_and_bad_address(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_connection_with_no_saveable_entry_fails_without_writing(api)


def check_connection_rejects_duplicate_kinds_unknown_connections_and_bad_address(api):
    client, store = api
    before = (store.state_dir / "models.json").read_bytes() if (store.state_dir / "models.json").exists() else None
    for payload in (
        connection_payload(entries=[{"kind": "agent", "modelIds": ["a"]}, {"kind": "agent", "modelIds": ["b"]}]),
        connection_payload(providerId=str(uuid4())),
        connection_payload(url="file:///private"),
        connection_payload(entries=[]),
    ):
        response = client.post("/api/model-configs/connections", json=payload)
        assert response.status_code in {400, 404, 422}, response.text
        assert "test-secret" not in response.text
    path = store.state_dir / "models.json"
    assert (path.read_bytes() if path.exists() else None) == before


def check_connection_with_no_saveable_entry_fails_without_writing(api):
    client, store = api
    response = client.post("/api/model-configs/connections", json=connection_payload(entries=[
        {"kind": "video", "protocol": "openai", "modelIds": ["video-a"]},
    ]))
    assert response.status_code == 400
    assert response.json()["code"] == "connection_entries_rejected"
    path = store.state_dir / "models.json"
    assert not path.exists() or json.loads(path.read_text())["models"] == []


def test_nextlabs_token_is_private_preserved_and_removable(api):
    client, store = api
    body = dict(kind='video', url='https://api.openai-next.com', modelId='magi-2',
                protocol='opendev_magi', apiKey='fixture-model-key', nextLabsToken='nlab_fixture_upload')
    saved = client.post('/api/model-configs', json=body)
    assert saved.status_code == 200, saved.text
    model = saved.json()
    assert model['inputRules']['maxImages'] == 10
    assert 'nlab_fixture_upload' not in saved.text and 'nextLabsToken' not in saved.text
    path = '/api/model-configs/' + model['id']
    body.pop('nextLabsToken')
    body['apiKey'] = ''
    assert client.patch(path, json=body).json()['inputRules']['maxImages'] == 10
    configs = ModelConfigs(store.repository)
    assert configs.resolve(model['id'], 'video')['nextLabsToken'] == 'nlab_fixture_upload'
    assert 'nlab_fixture_upload' not in client.get('/api/model-configs').text
    batch = {**body, 'modelIds': ['magi-2'], 'configId': model['id']}
    assert client.post('/api/model-configs/batch', json=batch).json()[0]['inputRules']['maxImages'] == 10
    batch['nextLabsToken'] = ''
    response = client.post('/api/model-configs/batch', json=batch)
    assert response.status_code == 200, response.text
    assert response.json()[0]['inputRules']['maxImages'] == 0
    assert 'nextLabsToken' not in configs.resolve(model['id'], 'video')


def test_object_storage_belongs_to_the_provider_account(tmp_path):
    configs = ModelConfigs(tmp_path)
    saved = configs.save_many('audio', 'https://ark.example/api/v3', ['doubao-seed-audio-1-5-261128', 'seed-tts-2.0'],
                              'test-secret', protocol='volcengine', auth_mode='bearer')
    first = saved[0]['id']
    account = {'accessKey': 'ak-probe', 'secretKey': 'sk-probe', 'bucket': 'bucket-a', 'region': 'cn-beijing'}
    assert configs.storage(first) == {'bucket': None, 'region': None, 'configured': False}
    assert configs.save_storage(first, account) == {'bucket': 'bucket-a', 'region': 'cn-beijing', 'configured': True}
    assert configs.resolve(saved[1]['id'], 'audio')['storage'] == account
    assert 'ak-probe' not in json.dumps(configs.storage(first))
    configs.save('audio', 'https://ark.example/api/v3', 'doubao-seed-audio-1-5-261128', 'new-secret', first,
                 protocol='volcengine', auth_mode='bearer')
    assert ModelConfigs(tmp_path).resolve(first, 'audio')['storage'] == account
    assert configs.save_storage(first, {'secretKey': '', 'bucket': 'bucket-b'})['bucket'] == 'bucket-b'
    assert configs.resolve(first, 'audio')['storage']['secretKey'] == 'sk-probe'
    other = configs.save('image', 'https://image.example/v1', 'demo', 'test-secret')
    with pytest.raises(ProjectError, match='同时填写'):
        configs.save_storage(other['id'], {'bucket': 'bucket-a'})
    with pytest.raises(ProjectError, match='对象存储设置无效'):
        configs.save_storage(other['id'], {'bucket': 'bucket-a', 'token': 'x'})


def test_batch_edit_keeps_stored_storage_when_keys_are_not_reentered(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_batch_edit_keeps_stored_storage_when_keys_are_not_reentered(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_batch_storage_is_atomic_and_a_failed_retry_leaves_one_connection(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_storage_settings_are_configured_through_the_api(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_storage_values_are_rejected_when_http_headers_cannot_encode_them(api)


def check_batch_edit_keeps_stored_storage_when_keys_are_not_reentered(api):
    client, store = api
    account = {'accessKey': 'ak-probe', 'secretKey': 'sk-probe', 'bucket': 'bucket-a', 'region': 'cn-beijing'}
    saved = client.post('/api/model-configs/batch', json={
        **payload('audio', protocol='volcengine', modelIds=['doubao-seed-audio-1-5-261128', 'seed-tts-2.0']),
        'storage': account,
    }).json()
    path = f"/api/model-services/{saved[0]['id']}/storage"
    assert client.get(path).json() == {'bucket': 'bucket-a', 'region': 'cn-beijing', 'configured': True}

    # The edit form only reads bucket/region back; blank keys mean "keep the stored ones".
    updated = client.post('/api/model-configs/batch', json=payload(
        'audio', protocol='volcengine', configId=saved[0]['id'], apiKey='',
        modelIds=['doubao-seed-audio-1-5-261128', 'seed-tts-2.0'],
        storage={'bucket': 'bucket-b', 'region': 'cn-beijing'}))
    assert updated.status_code == 200, updated.text
    assert 'ak-probe' not in updated.text and 'sk-probe' not in updated.text
    stored = ModelConfigs(store.repository).resolve(saved[0]['id'], 'audio')['storage']
    assert stored == {'accessKey': 'ak-probe', 'secretKey': 'sk-probe', 'bucket': 'bucket-b',
                      'region': 'cn-beijing'}
    assert client.get(path).json() == {'bucket': 'bucket-b', 'region': 'cn-beijing', 'configured': True}

    # A save that does not mention storage at all (the read may still be pending) keeps it too.
    untouched = client.post('/api/model-configs/batch', json=payload(
        'audio', protocol='volcengine', configId=saved[0]['id'], apiKey='',
        modelIds=['doubao-seed-audio-1-5-261128', 'seed-tts-2.0']))
    assert untouched.status_code == 200, untouched.text
    assert ModelConfigs(store.repository).resolve(saved[1]['id'], 'audio')['storage'] == stored


def check_batch_storage_is_atomic_and_a_failed_retry_leaves_one_connection(api):
    client, store = api
    path = store.state_dir / 'models.json'
    account = {'accessKey': 'ak-probe', 'secretKey': 'sk-probe', 'bucket': 'bucket-a', 'region': 'cn-beijing'}
    failed = client.post('/api/model-configs/batch', json={
        **payload('audio', protocol='volcengine', modelIds=['doubao-seed-audio-1-5-261128']),
        'storage': {'bucket': 'bucket-a'},
    })
    assert failed.status_code == 409 and failed.json()['code'] == 'model_storage_incomplete'
    assert client.get('/api/model-configs').json() == []
    assert not path.exists()

    # Retrying in the same form creates exactly one service, not a second orphan.
    saved = client.post('/api/model-configs/batch', json={
        **payload('audio', protocol='volcengine', modelIds=['doubao-seed-audio-1-5-261128']),
        'storage': account,
    })
    assert saved.status_code == 200, saved.text
    models = client.get('/api/model-configs').json()
    assert len(models) == 1
    assert set(json.loads(path.read_text())['services']) == {str(models[0]['providerId'])}
    assert client.get(f"/api/model-services/{models[0]['id']}/storage").json()['configured'] is True


def check_storage_settings_are_configured_through_the_api(api):
    client, _ = api
    created = client.post('/api/model-configs', json=payload('audio')).json()
    path = f"/api/model-services/{created['id']}/storage"
    assert client.get(path).json() == {'bucket': None, 'region': None, 'configured': False}
    saved = client.post(path, json={'accessKey': 'ak-probe', 'secretKey': 'sk-probe',
                                    'bucket': 'bucket-a', 'region': 'cn-beijing'})
    assert saved.status_code == 200
    assert saved.json() == {'bucket': 'bucket-a', 'region': 'cn-beijing', 'configured': True}
    assert 'sk-probe' not in saved.text and 'ak-probe' not in saved.text
    assert client.get(path).json()['configured'] is True
    assert client.post(path, json={'bucket': ''}).json()['bucket'] == 'bucket-a'
    fresh = client.post('/api/model-configs', json=payload('image')).json()
    refused = client.post(f"/api/model-services/{fresh['id']}/storage", json={'bucket': 'bucket-a'})
    assert refused.status_code == 409 and refused.json()['code'] == 'model_storage_incomplete'
    english = client.post(f"/api/model-services/{fresh['id']}/storage", json={'bucket': 'bucket-a'},
                          headers={'accept-language': 'en-US'})
    assert english.json()['detail'].startswith('Object storage needs an access key')
    assert client.post(f"/api/model-services/{uuid4()}/storage", json={}).status_code == 404


def check_storage_values_are_rejected_when_http_headers_cannot_encode_them(api):
    client, _ = api
    created = client.post('/api/model-configs', json=payload('audio')).json()
    path = f"/api/model-services/{created['id']}/storage"
    for field, value in (('region', '北京'), ('bucket', 'bucket a'), ('accessKey', 'ak\tprobe')):
        refused = client.post(path, json={'accessKey': 'ak-probe', 'secretKey': 'sk-probe',
                                          'bucket': 'bucket-a', 'region': 'cn-beijing', field: value})
        assert refused.status_code == 409 and refused.json()['code'] == 'model_storage_invalid'
        assert client.get(path).json()['configured'] is False
    saved = client.post(path, json={'accessKey': 'ak-probe', 'secretKey': 'sk-probe',
                                    'bucket': 'bucket-a', 'region': 'cn-beijing'})
    assert saved.status_code == 200 and saved.json()['configured'] is True


def test_happywan_settings_reject_placeholder_workspace_on_save_and_edit(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_happywan_settings_reject_placeholder_workspace_on_save_and_edit(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_happywan_legacy_placeholder_service_can_be_listed_and_repaired(api)


def check_happywan_settings_reject_placeholder_workspace_on_save_and_edit(api):
    client, _ = api
    valid = payload('video', url='https://llm-example.cn-beijing.maas.aliyuncs.com/api/v1',
                    modelId='happywan', protocol='happywan_video')
    placeholder = {**valid, 'url': valid['url'].replace('llm-example', 'workspace-id')}
    response = client.post('/api/model-configs/batch', json={**placeholder, 'modelIds': ['happywan']})
    assert response.status_code == 422
    assert response.json()['code'] == 'happywan_connection'
    assert client.get('/api/model-configs').json() == []

    saved = client.post('/api/model-configs', json=valid)
    assert saved.status_code == 200
    response = client.patch(f"/api/model-configs/{saved.json()['id']}", json=placeholder)
    assert response.status_code == 422
    assert response.json()['code'] == 'happywan_connection'
    assert client.get('/api/model-configs').json()[0]['url'] == valid['url']


def check_happywan_legacy_placeholder_service_can_be_listed_and_repaired(api):
    client, store = api
    agent_id = client.post('/api/model-configs', json=payload()).json()['id']
    saved = payload('video', url='https://ws-example.ap-southeast-1.maas.aliyuncs.com/api/v1',
                    modelId='happywan', protocol='happywan_video')
    original_id = client.post('/api/model-configs', json=saved).json()['id']
    path = ModelConfigs(store.repository).path
    path.write_text(path.read_text().replace('ws-example', 'workspace-id'))

    listed = client.get('/api/model-configs')
    assert listed.status_code == 200
    assert {model['id'] for model in listed.json()} == {agent_id, original_id}
    assert any('workspace-id' in model['url'] for model in listed.json())

    updated = client.post('/api/model-configs/batch', json={**saved, 'configId': original_id, 'modelIds': ['happywan']})
    assert updated.status_code == 200
    assert updated.json()[0]['id'] == original_id
    assert updated.json()[0]['url'] == saved['url']


def test_magi_migration_preserves_private_upload_token_and_source(tmp_path_factory):
    for existing in [False, True]:
        tmp_path = tmp_path_factory.mktemp('case')
        source = ModelConfigs(tmp_path / 'source')
        model = source.save('video', 'https://api.openai-next.com', 'magi-2',
                            'fixture-model-key', protocol='opendev_magi',
                            next_labs_token='nlab_fixture_upload')
        original = source.path.read_bytes()
        destination = tmp_path / 'destination'
        target = ModelConfigs(destination)
        if existing:
            target.save('agent', 'https://models.example/v1', 'demo', 'fixture-agent-key')
        target.adopt_legacy(source.path)
        target.adopt_legacy(source.path)
        reopened = ModelConfigs(destination)
        private = reopened.resolve(model['id'], 'video')
        assert private['nextLabsToken'] == 'nlab_fixture_upload'
        assert private['apiKey'] == 'fixture-model-key'
        public = reopened.list()
        assert len(public) == 1 + int(existing)
        assert 'nlab_fixture_upload' not in json.dumps(public)
        assert 'fixture-model-key' not in json.dumps(public)
        assert source.path.read_bytes() == original


def test_connect_tool_checks_then_adds_once(tmp_path_factory):
    for capability, model_id, protocol in [
        ('video.matting', 'facebook/sam3', 'vllm_omni_segmentation'),
        ('video.camera', 'depth-anything/DA3-LARGE-1.1', 'vllm_omni_depth'),
        ('video.motion_capture', 'depth-anything/Video-Depth-Anything-Small', 'vllm_omni_depth'),
        ('video.body_capture', 'jetjodh/sam-3d-body-dinov3', 'vllm_omni_bodies'),
        ('video.edit', 'MiniMaxAI/MiniMax-H3', 'vllm_omni'),
        ('video.first_frame', 'MiniMaxAI/MiniMax-H3', 'vllm_omni'),
        ('image.segment', 'facebook/sam3', 'vllm_omni_segmentation'),
        ('image.edit', 'Qwen/Qwen-Image-2.1', 'openai'),
        ('image.generate', 'Qwen/Qwen-Image-2.1', 'openai'),
        ('video.generate', 'MiniMaxAI/MiniMax-H3', 'vllm_omni'),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        with make_api_case(tmp_path) as api:
            with pytest.MonkeyPatch.context() as monkeypatch:
                check_connect_tool_checks_then_adds_once(api, monkeypatch, capability, model_id, protocol)


def check_connect_tool_checks_then_adds_once(api, monkeypatch, capability, model_id, protocol):
    client, _ = api

    async def models(config):
        assert config['protocol'] == protocol and config['authMode'] == 'none'
        return [{'id': model_id}]

    monkeypatch.setattr('opendirector.application.providers.model_catalog.read_service_models', models)
    setup = client.get('/api/tools').json()['modelSetup']
    preset = next(item for item in setup if item['capability'] == capability)
    assert not preset['available']
    assert (preset['modelId'], preset['protocol']) == (model_id, protocol)
    assert {'kind': preset['kind'], 'protocol': protocol} in preset['allowedSources']
    data = dict(capability=capability, modelId=preset['modelId'], url='http://localhost:9011/v1')
    first = client.post('/api/model-configs/connect-tool', json=data)
    assert first.status_code == 200, first.text
    assert client.post('/api/model-configs/connect-tool', json=data).json() == first.json()
    assert len(client.get('/api/model-configs').json()) == 1
    catalog = client.get('/api/tools').json()
    assert first.json()['kind'] == preset['kind']
    assert next(item['available'] for item in catalog['modelSetup'] if item['capability'] == capability)
    assert [item['id'] for item in catalog['capabilities'][capability]] == [first.json()['id']]
    if capability not in {'image.generate', 'video.generate'}:
        assert any(first.json()['id'] in [m['id'] for m in tool['models'].get(capability, [])] for tool in catalog['tools'])


def test_discover_tool_matches_only_known_models_without_saving(tmp_path_factory):
    for listed, matches in [
        (['facebook/sam3'], {'video.matting': ['facebook/sam3'], 'video.edit': [], 'video.camera': [],
                             'video.motion_capture': [], 'video.body_capture': []}),
        (['facebook/sam3', 'MiniMaxAI/MiniMax-H3', 'FastH3-Omni', 'DA3-LARGE', 'Video-Depth-Anything-Small',
          'jetjodh/sam-3d-body-dinov3', 'unknown'], {
             'video.matting': ['facebook/sam3'], 'video.edit': ['MiniMaxAI/MiniMax-H3', 'FastH3-Omni'],
             'video.first_frame': ['MiniMaxAI/MiniMax-H3'], 'video.camera': ['DA3-LARGE'],
             'video.motion_capture': ['Video-Depth-Anything-Small'], 'video.body_capture': ['jetjodh/sam-3d-body-dinov3'],
         }),
        (['facebook/sam3', 'Qwen/Qwen-Image-2.1', 'Qwen-Image-2.1-Turbo', 'unknown'], {
             'image.segment': ['facebook/sam3'], 'image.edit': ['Qwen/Qwen-Image-2.1', 'Qwen-Image-2.1-Turbo'],
         }),
    ]:
        tmp_path = tmp_path_factory.mktemp('case')
        with make_api_case(tmp_path) as api:
            with pytest.MonkeyPatch.context() as monkeypatch:
                check_discover_tool_matches_only_known_models_without_saving(api, monkeypatch, listed, matches)


def check_discover_tool_matches_only_known_models_without_saving(api, monkeypatch, listed, matches):
    client, _ = api
    calls = []

    async def models(config):
        calls.append((config['url'], config['apiKey']))
        return [{'id': name} for name in listed + listed]

    monkeypatch.setattr('opendirector.application.providers.model_catalog.read_service_models', models)
    result = client.post('/api/model-configs/discover-tool', json=dict(
        capabilities=list(matches), url='http://localhost:9011/v1', apiKey='test-secret'))
    assert result.json() == {'models': listed, 'compatible': matches}
    assert calls == [('http://localhost:9011/v1', 'test-secret')]
    assert client.get('/api/model-configs').json() == []


def test_discover_tool_binds_saved_key_and_honors_existing_adapter(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_discover_tool_binds_saved_key_and_honors_existing_adapter(api, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_connect_tool_respects_a_saved_adapter_instead_of_claiming_success(api, monkeypatch)


def check_discover_tool_binds_saved_key_and_honors_existing_adapter(api, monkeypatch):
    client, store = api
    model = 'MiniMaxAI/MiniMax-H3'
    saved = client.post('/api/model-configs', json=payload(
        'video', protocol='vllm_omni', modelId=model, videoAdapter='fasth3')).json()
    file = store.state_dir / 'models.json'
    before = file.read_bytes()
    calls = []

    async def models(config):
        calls.append((config['url'], config['apiKey']))
        return [{'id': model}]

    monkeypatch.setattr('opendirector.application.providers.model_catalog.read_service_models', models)
    path = '/api/model-configs/discover-tool'
    data = dict(capabilities=['video.first_frame', 'video.edit'], configId=saved['id'])
    for invalid in [{'url': 'https://other.example/v1'}, {'apiKey': 'other'}, {'capabilities': ['video.edit', 'image.edit']},
                    {'capabilities': ['unknown']}, {'capabilities': []}]:
        assert client.post(path, json={**data, **invalid}).status_code in {400, 422}
    assert calls == []
    response = client.post(path, json=data)
    assert response.json() == {'models': [model], 'compatible': {'video.first_frame': [], 'video.edit': [model]}}
    assert calls == [('https://models.example/v1', 'test-secret')]
    assert file.read_bytes() == before


def test_connect_tool_reuses_only_original_endpoint_and_preserves_peers(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_connect_tool_reuses_only_original_endpoint_and_preserves_peers(api, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_connect_tool_rejects_unlisted_model_and_changed_source(api, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_tool_setup_rejects_unadvertised_service_before_discovery(api, monkeypatch)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        with pytest.MonkeyPatch.context() as monkeypatch:
            check_connect_tool_rejects_listed_model_excluded_from_discovery(api, monkeypatch)


def check_connect_tool_reuses_only_original_endpoint_and_preserves_peers(api, monkeypatch):
    client, _ = api
    saved = client.post('/api/model-configs/batch', json=payload(
        'video', protocol='vllm_omni_depth', modelIds=['vda', 'other'])).json()
    calls = []

    async def models(config):
        calls.append((config['url'], config['apiKey']))
        return [{'id': 'DA3-LARGE'}]

    monkeypatch.setattr('opendirector.application.providers.model_catalog.read_service_models', models)
    data = dict(capability='video.camera', modelId='DA3-LARGE', configId=saved[0]['id'])
    path = '/api/model-configs/connect-tool'
    assert client.post(path, json={**data, 'url': 'https://other.example/v1'}).status_code == 400
    assert client.post(path, json={**data, 'modelId': 'Video-Depth-Anything-Small'}).status_code == 400
    assert calls == []
    response = client.post(path, json=data)
    assert response.status_code == 200 and 'test-secret' not in response.text
    assert calls == [('https://models.example/v1', 'test-secret')]
    assert response.json()['providerId'] == saved[0]['providerId']
    assert {entry['modelId'] for entry in client.get('/api/model-configs').json()} == {'vda', 'other', 'DA3-LARGE'}


def check_connect_tool_rejects_unlisted_model_and_changed_source(api, monkeypatch):
    client, store = api
    saved = client.post('/api/model-configs', json=payload('video', protocol='vllm_omni_depth')).json()
    path = '/api/model-configs/connect-tool'
    data = dict(capability='video.camera', modelId='DA3-LARGE', configId=saved['id'])

    async def models(config):
        return [{'id': 'other'}]

    monkeypatch.setattr('opendirector.application.providers.model_catalog.read_service_models', models)
    failure = client.post(path, json=data, headers={'Accept-Language': 'en-US'})
    assert failure.json()['code'] == 'tool_model_not_listed'
    assert 'Check the model ID' in failure.json()['detail']
    assert len(client.get('/api/model-configs').json()) == 1

    async def deleted(config):
        ModelConfigs(store.repository).delete(saved['id'])
        return [{'id': 'DA3-LARGE'}]

    monkeypatch.setattr('opendirector.application.providers.model_catalog.read_service_models', deleted)
    assert client.post(path, json=data).json()['code'] == 'tool_connection_changed'
    assert client.get('/api/model-configs').json() == []


def test_append_only_preserves_the_service_and_retry_is_a_noop(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_append_only_preserves_the_service_and_retry_is_a_noop(api)
    tmp_path = tmp_path_factory.mktemp('case')
    with make_api_case(tmp_path) as api:
        check_append_only_single_service_cannot_rename_an_existing_model(api)


def check_append_only_preserves_the_service_and_retry_is_a_noop(api):
    client, store = api
    path = '/api/model-configs/batch'
    original = payload(modelIds=['one', 'two'], modelOptions={'one': {'inputModalities': ['text', 'image']}},
                       capabilityAutoCheck=False)
    saved = client.post(path, json=original).json()
    request = payload(appendOnly=True, configId=saved[0]['id'], modelIds=['one', 'three'], apiKey='',
                      modelOptions={'one': {'inputModalities': ['text']}})
    response = client.post(path, json=request)
    assert response.status_code == 200
    first, added = response.json()
    assert first == saved[0]
    assert added['providerId'] == first['providerId']
    assert added['capabilityAutoCheck'] is False
    assert ModelConfigs(store.repository).list() == [*saved, added]
    file = store.state_dir / 'models.json'
    before = file.read_bytes()
    assert client.post(path, json=request).json() == [first, added]
    assert file.read_bytes() == before
    for patch in (dict(url='https://other.example/v1'), dict(apiKey='rotated'),
                  dict(authMode='none'), dict(proxyMode='direct'), dict(modelIds=['four', ''])):
        assert client.post(path, json={**request, **patch}).status_code in {400, 409}
        assert file.read_bytes() == before
    assert client.post(path, json={**request, 'appendOnly': False, 'modelIds': ['three'], 'modelOptions': {}}).status_code == 200
    assert [item['id'] for item in ModelConfigs(store.repository).list()] == [added['id']]


def check_append_only_single_service_cannot_rename_an_existing_model(api):
    client, store = api
    saved = client.post('/api/model-configs', json=payload('image', protocol='openai')).json()
    request = payload('image', protocol='openai', appendOnly=True, configId=saved['id'],
                      modelIds=['Qwen/Qwen-Image-2.1'], apiKey='')
    added = client.post('/api/model-configs/batch', json=request).json()[0]
    assert added['id'] != saved['id']
    assert [item['modelId'] for item in ModelConfigs(store.repository).list()] == ['demo-model', 'Qwen/Qwen-Image-2.1']
    result = client.patch('/api/model-configs/' + saved['id'], json=payload(
        'image', protocol='openai', url='https://other.example/v1', apiKey=''))
    assert result.status_code == 400
    assert ModelConfigs(store.repository).resolve(added['id'], 'image')['url'] == saved['url']


def check_tool_setup_rejects_unadvertised_service_before_discovery(api, monkeypatch):
    client, _ = api
    source = client.post('/api/model-configs', json=payload('image', protocol='volcengine')).json()
    monkeypatch.setattr('opendirector.application.providers.model_catalog.read_service_models',
                        lambda _: pytest.fail('unexpected provider call'))
    data = dict(capability='image.edit', modelId='Qwen/Qwen-Image-2.1', configId=source['id'])
    rejected = client.post('/api/model-configs/connect-tool', json=data)
    assert rejected.json()['code'] == 'tool_connection_invalid'
    assert len(client.get('/api/model-configs').json()) == 1


def check_connect_tool_respects_a_saved_adapter_instead_of_claiming_success(api, monkeypatch):
    client, store = api
    model = 'MiniMaxAI/MiniMax-H3'
    saved = client.post('/api/model-configs', json=payload(
        'video', protocol='vllm_omni', modelId=model, videoAdapter='fasth3')).json()

    async def models(config):
        return [{'id': model}]

    monkeypatch.setattr('opendirector.application.providers.model_catalog.read_service_models', models)
    file = store.state_dir / 'models.json'
    before = file.read_bytes()
    response = client.post('/api/model-configs/connect-tool', json=dict(
        capability='video.first_frame', modelId=model, configId=saved['id']))
    assert response.status_code == 409
    assert response.json()['code'] == 'tool_adapter_conflict'
    assert file.read_bytes() == before


def check_connect_tool_rejects_listed_model_excluded_from_discovery(api, monkeypatch):
    client, _ = api

    async def models(config):
        return [{'id': 'facebook/sam3'}]

    monkeypatch.setattr('opendirector.application.providers.model_catalog.read_service_models', models)
    response = client.post('/api/model-configs/connect-tool', json=dict(
        capability='video.motion_capture', url='http://gpu:8250/v1', modelId='facebook/sam3'))
    assert response.json().get('code') == 'tool_model_incompatible'
    assert client.get('/api/model-configs').json() == []


def test_batch_validation_does_not_resolve_voice_accounts_before_commit(tmp_path, monkeypatch):
    from opendirector.domain import voices

    models = ModelConfigs(LocalProjects(tmp_path).repository)
    original = voices.voice_library_capabilities
    observed = []

    def scoped(config):
        observed.append(config['id'])
        return original(config)

    monkeypatch.setattr(voices, 'voice_library_capabilities', scoped)

    def save(key, config_id=None):
        return models.save_many('audio', 'https://voice.example/v1', ['MOSS-TTS'], key,
                                connection_type='self_hosted', protocol='openai', auth_mode='bearer',
                                config_id=config_id)[0]

    first = save('test-account-one')
    assert observed == [first['id']]
    second = save('test-account-two', first['id'])
    assert second['id'] == first['id']
    assert second['inputRules']['voiceLibrary']['connectionId'] != first['inputRules']['voiceLibrary']['connectionId']
    assert 'test-account' not in json.dumps([first, second])


def test_harness_capabilities_are_saved_and_verified_per_runtime(api, monkeypatch):
    from opendirector.agent import harness_generation
    from opendirector.integrations.providers import GeneratedArtifact

    client, store = api
    endpoint = '/api/harness-generation'
    calls = []

    async def environment(name):
        return {'harnessModelId': f'{name}-fixture', 'inputModalities': ['text'], 'verificationFingerprint': f'{name}-proof'}

    async def generate(source, prompt, **kwargs):
        calls.append(source['kind'])
        if source['kind'] == 'image':
            raise ProjectError('No image was returned.')
        return GeneratedArtifact('md', b'The sky is blue.')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    assert client.get(endpoint).json()['connections'] == []
    connection = {'runtime': 'codex', 'capabilities': []}
    assert client.post(endpoint + '/verify', json={'runtime': 'codex', 'kind': 'agent'}).json()['code'] == 'harness_save_first'
    saved = client.put(endpoint, json={**connection, 'capabilities': ['agent', 'image', 'video']}).json()
    assert saved['models'] == [] and calls == []
    assert client.post(endpoint + '/verify', json={'runtime': 'codex', 'kind': 'video'}).json()['code'] == 'harness_unsupported'
    result = client.post(endpoint + '/verify', json={'runtime': 'codex', 'kind': 'agent'}).json()
    assert result['connections'][0]['verified'] == ['agent']
    assert [model['kind'] for model in result['models']] == ['agent']
    assert client.post(endpoint + '/verify', json={'runtime': 'codex', 'kind': 'agent'}).json() == result
    assert client.post(endpoint + '/verify', json={'runtime': 'codex', 'kind': 'image'}).json()['code'] == 'harness_image_test'
    assert calls == ['agent', 'image']
    reopened = ModelConfigs(store.repository).harness_catalog()
    assert reopened['connections'] == result['connections']
    assert reopened['models'] == result['models']
    assert client.put(endpoint, json={**connection, 'capabilities': ['video']}).json()['models'] == []
    other = client.put(endpoint, json={'runtime': 'claude', 'capabilities': ['agent']}).json()
    assert other['connections'][1] == {'runtime': 'claude', 'capabilities': ['agent'], 'verified': []}
    assert other['models'] == []


def test_harness_capabilities_can_be_disabled_after_selected_model_is_removed(api, monkeypatch):
    from opendirector.agent import harness_generation

    client, store = api
    endpoint = '/api/harness-generation'
    selected_endpoint = endpoint + '?runtime=codex&model_id=retired'
    configs = ModelConfigs(store.repository)
    configs.save_harness_capabilities('codex', ['agent', 'image'])
    for kind in ('agent', 'image'):
        _, revision = configs.harness_for_verification('codex', kind)
        configs.mark_harness_verified('codex', kind, revision, 'current-proof')

    async def environment(runtime, *, model_id=None):
        if model_id == 'retired':
            raise ProjectError('Model was removed.', 409, code='harness_model_unavailable')
        return {'harnessModelId': 'current', 'inputModalities': ['text'], 'verificationFingerprint': 'current-proof'}

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    saved = client.get(selected_endpoint).raise_for_status().json()
    assert saved['modelUnavailable'] and saved['models'] == []
    assert saved['connections'][0]['capabilities'] == ['agent', 'image']
    assert client.put(endpoint, json={'runtime': 'codex', 'capabilities': ['agent']}).is_success
    updated = client.get(selected_endpoint).raise_for_status().json()
    assert updated['modelUnavailable'] and updated['models'] == []
    assert updated['connections'][0]['capabilities'] == ['agent']
    reopened = ModelConfigs(store.repository).harness_catalog()
    assert reopened['connections'] == [{'runtime': 'codex', 'capabilities': ['agent'], 'verified': ['agent']}]


@pytest.mark.parametrize('change', ['fresh-image-setting', 'unrelated-text-setting', 'expired-login'])
def test_inflight_harness_verification_only_updates_its_original_setting(api, monkeypatch, change):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from opendirector.agent import harness_generation
    from opendirector.integrations.providers import GeneratedArtifact

    client, store = api
    endpoint = '/api/harness-generation'
    started = Event()
    release = Event()
    calls = []

    async def environment(name):
        return {'harnessModelId': 'codex-fixture', 'inputModalities': ['text'], 'verificationFingerprint': 'proof'}

    async def generate(source, prompt, **kwargs):
        calls.append(source['kind'])
        started.set()
        assert await asyncio.to_thread(release.wait, 5)
        return GeneratedArtifact('png', b'simulated image result')

    def save(capabilities):
        return client.put(endpoint, json={'runtime': 'codex', 'capabilities': capabilities}).raise_for_status().json()

    def verify():
        return client.post(endpoint + '/verify', json={'runtime': 'codex', 'kind': 'image'})

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    save(['image'])
    with ThreadPoolExecutor(max_workers=1) as requests:
        pending = requests.submit(verify)
        try:
            assert started.wait(5)
            if change == 'fresh-image-setting':
                save([])
            elif change == 'expired-login':
                async def expired(name):
                    raise ProjectError('Sign in', 409, code='harness_not_ready', details={'status': 'needs_login'})
                with monkeypatch.context() as patch:
                    patch.setattr(harness_generation, 'generation_environment', expired)
                    client.get(endpoint + '?runtime=codex').raise_for_status()
            settings = save(['agent', 'image'])
            assert settings['connections'][0]['verified'] == []
        finally:
            release.set()
        response = pending.result(timeout=5)

    configured = ModelConfigs(store.repository)
    if change != 'unrelated-text-setting':
        assert response.status_code == 409
        assert response.json()['code'] == 'harness_settings_changed'
        assert configured.harness_catalog()['models'] == []
        response = verify()
    assert response.status_code == 200
    assert configured.harness_catalog()['connections'][0]['verified'] == ['image']
    assert verify().json() == response.json()
    assert calls == (['image', 'image'] if change != 'unrelated-text-setting' else ['image'])


def test_harness_verification_runs_the_model_selected_in_assistant(api, monkeypatch):
    from opendirector.agent import harness_generation
    from opendirector.integrations.providers import GeneratedArtifact

    client, store = api
    configs = ModelConfigs(store.repository)
    configs.save_harness_capabilities('codex', ['agent'])
    resolved, sent = [], []

    async def environment(runtime, *, model_id=None):
        assert runtime == 'codex'
        resolved.append(model_id)
        return {'harnessModelId': model_id or 'default', 'inputModalities': ['text'],
                'verificationFingerprint': 'proof'}

    async def generate(config, prompt, *, before_dispatch, **kwargs):
        await before_dispatch()
        sent.append(config['harnessModelId'])
        if not config.get('harnessModelExplicit') or config['harnessModelId'] != 'selected':
            raise harness_generation._generation_error('harness_text_invalid', terminal=True)
        return GeneratedArtifact('md', b'The sky is blue.')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    endpoint = '/api/harness-generation'
    response = client.post(endpoint + '/verify', json={
        'runtime': 'codex', 'kind': 'agent', 'modelId': 'selected',
    })
    assert response.status_code == 200, response.text
    assert sent == ['selected']
    assert resolved and set(resolved) == {'selected'}
    catalog = client.get(endpoint, params={'runtime': 'codex', 'model_id': 'another'}).raise_for_status().json()
    assert catalog['connections'][0]['verified'] == ['agent']
    assert sent == ['selected']


@pytest.mark.parametrize('later_success', [False, True])
def test_harness_failed_image_login_only_revokes_prior_text_verification(api, monkeypatch, later_success):
    from opendirector.agent import harness_generation

    client, store = api
    configs = ModelConfigs(store.repository)
    configs.save_harness_capabilities('codex', ['agent', 'image'])
    _, revision = configs.harness_for_verification('codex', 'agent')
    if not later_success:
        configs.mark_harness_verified('codex', 'agent', revision, 'proof')

    async def environment(runtime):
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': 'proof'}

    async def unauthorized(source, prompt, **kwargs):
        await kwargs['before_dispatch']()
        if later_success:
            configs.mark_harness_verified('codex', 'agent', revision, 'proof')
        raise harness_generation._generation_error('harness_authentication', terminal=True)

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', unauthorized)
    response = client.post('/api/harness-generation/verify', json={'runtime': 'codex', 'kind': 'image'})
    assert response.status_code == 409 and response.json()['code'] == 'harness_authentication'
    assert [item['kind'] for item in configs.harness_sources()] == (['agent'] if later_success else [])


def test_unbound_harness_settings_keep_choices_but_require_reverification(api):
    client, store = api
    config_store = ModelConfigs(store.repository)
    config_store.harness_path.write_text(json.dumps({'codex': ['agent', 'image'], 'claude': []}))
    result = client.get('/api/harness-generation').json()
    assert [connection['runtime'] for connection in result['connections']] == ['codex']
    assert result['connections'][0]['capabilities'] == ['agent', 'image']
    assert result['connections'][0]['verified'] == []
    assert result['models'] == []


def test_workbuddy_has_no_harness_generation_adapters(api):
    client, _ = api
    catalog = client.get('/api/harness-generation?runtime=workbuddy').raise_for_status().json()
    assert catalog['adapters']['workbuddy'] == []
    assert catalog['models'] == []


@pytest.mark.parametrize(('expired_login', 'force'), [(False, True), (True, True), (True, False)])
def test_harness_reverification_clears_only_the_failed_capability(api, monkeypatch, expired_login, force):
    from opendirector.agent import harness_generation
    from opendirector.integrations.providers import GeneratedArtifact

    client, _ = api
    endpoint = '/api/harness-generation'
    calls = []
    fail_text = False

    async def environment(runtime):
        if expired_login and fail_text:
            raise ProjectError('Login expired', 409, code='harness_not_ready')
        return {'harnessModelId': 'fixture', 'inputModalities': ['text'], 'verificationFingerprint': 'same-profile'}

    async def generate(source, prompt, **kwargs):
        calls.append(source['kind'])
        if fail_text and source['kind'] == 'agent':
            raise ProjectError('Test account is unavailable.')
        return GeneratedArtifact('md', b'The sky is blue.')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    assert client.put(endpoint, json={'runtime': 'codex', 'capabilities': ['agent', 'image']}).is_success
    for kind in ('agent', 'image'):
        assert client.post(endpoint + '/verify', json={'runtime': 'codex', 'kind': kind}).is_success
    request = {'runtime': 'codex', 'kind': 'agent'}
    assert client.post(endpoint + '/verify', json=request).is_success
    assert calls == ['agent', 'image']

    fail_text = True
    retry = client.post(endpoint + '/verify', json={**request, 'force': force})
    assert retry.status_code == 409
    assert retry.json()['code'] == ('harness_not_ready' if expired_login else 'harness_text_test')
    fail_text = False
    settings = client.get(endpoint + '?runtime=codex').raise_for_status().json()
    assert settings['connections'][0]['verified'] == ['image']
    assert [item['kind'] for item in settings['models']] == ['image']

    renewed = client.post(endpoint + '/verify', json=request).raise_for_status().json()
    assert set(renewed['connections'][0]['verified']) == {'agent', 'image'}
    assert calls == ['agent', 'image'] + ['agent'] * (1 if expired_login else 2)


def test_harness_reverification_tracks_current_cli_model_and_readiness(api, monkeypatch):
    from opendirector.agent import catalog, harness_generation, prompt_rewrite, runtime
    from opendirector.integrations.providers import GeneratedArtifact

    client, store = api
    environment = {'status': 'ready', 'model': 'fixture-vision', 'modalities': ['text', 'image'],
                   'account': 'first-fixture-account', 'image_tool': True}
    executable = store.repository / 'fixture-cli'
    executable.write_text('first install', encoding='utf-8')
    dispatched = []

    async def readiness(name):
        assert name == 'codex'
        return environment['status']

    async def model(*, verification_context):
        verification_context['user'] = environment['account']
        verification_context['imageGeneration'] = environment['image_tool']
        return {'id': environment['model'], 'inputModalities': environment['modalities']}

    async def generate(config, prompt, **_kwargs):
        dispatched.append(config['harnessModelId'])
        return GeneratedArtifact('md', b'The sky is blue.')

    monkeypatch.setattr(runtime, 'runtime_readiness', readiness)
    monkeypatch.setattr(catalog, 'codex_default_choice', model)
    monkeypatch.setattr(prompt_rewrite, 'cli_args', lambda _runtime: [str(executable)])
    monkeypatch.setattr(harness_generation, 'generate', generate)
    endpoint = '/api/harness-generation'
    assert client.put(endpoint, json={'runtime': 'codex', 'capabilities': ['agent']}).is_success
    request = {'runtime': 'codex', 'kind': 'agent'}

    original = client.post(endpoint + '/verify', json=request).raise_for_status().json()
    assert original['connections'][0]['verified'] == ['agent']
    assert original['models'][0]['inputRules']['allowedKinds'] == ['text', 'image']
    assert client.post(endpoint + '/verify', json=request).raise_for_status().json() == original

    environment.update(model='fixture-text', modalities=['text'])
    changed = client.get(endpoint + '?runtime=codex').raise_for_status().json()
    assert changed['connections'][0]['verified'] == ['agent']
    assert changed['models'][0]['id'] == original['models'][0]['id']
    assert changed['models'][0]['inputRules']['allowedKinds'] == ['text']
    assert client.post(endpoint + '/verify', json=request).raise_for_status().json() == changed
    assert dispatched == ['fixture-vision']

    environment['account'] = 'second-fixture-account'
    assert client.get(endpoint + '?runtime=codex').json()['models'] == []
    assert client.post(endpoint + '/verify', json=request).raise_for_status().json()['connections'][0]['verified'] == ['agent']
    stored = ModelConfigs(store.repository).harness_path.read_text(encoding='utf-8')
    assert 'fixture-account' not in stored

    assert client.put(endpoint, json={'runtime': 'codex', 'capabilities': ['agent', 'image']}).is_success
    both = client.post(endpoint + '/verify', json={**request, 'kind': 'image'}).raise_for_status().json()
    assert set(both['connections'][0]['verified']) == {'agent', 'image'}
    environment['image_tool'] = False
    assert client.get(endpoint + '?runtime=codex').json()['connections'][0]['verified'] == ['agent']
    assert client.post(endpoint + '/verify', json=request).raise_for_status().json()['connections'][0]['verified'] == ['agent']

    environment['status'] = 'unknown'
    assert client.get(endpoint + '?runtime=codex').json()['models'] == []
    environment['status'] = 'ready'
    assert client.get(endpoint + '?runtime=codex').json()['connections'][0]['verified'] == ['agent']
    executable.write_text('second install with different metadata', encoding='utf-8')
    assert client.get(endpoint + '?runtime=codex').json()['models'] == []
    environment['status'] = 'needs_login'
    assert client.get(endpoint + '?runtime=codex').json()['models'] == []
    assert not ModelConfigs(store.repository).harness_sources()
    assert client.post(endpoint + '/verify', json=request).json()['code'] == 'harness_not_ready'
    assert dispatched == ['fixture-vision', 'fixture-text', 'fixture-text']


@pytest.mark.parametrize('change', ['account', 'disabled'])
def test_verification_rechecks_before_sending_the_test_request(api, monkeypatch, change):
    from opendirector.agent import harness_generation

    client, store = api
    endpoint = '/api/harness-generation'
    fingerprint = 'a' * 64
    sent = []

    async def environment(runtime):
        return {'harnessModelId': 'same-model', 'inputModalities': ['text'], 'verificationFingerprint': fingerprint}

    async def image(parts, model, *, before_dispatch=None):
        nonlocal fingerprint
        if change == 'account':
            fingerprint = 'b' * 64
        else:
            ModelConfigs(store.repository).save_harness_capabilities('codex', [])
        if before_dispatch:
            await before_dispatch()
        sent.append(model)

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'codex_image', image)
    assert client.put(endpoint, json={'runtime': 'codex', 'capabilities': ['image']}).is_success
    rejected = client.post(endpoint + '/verify', json={'runtime': 'codex', 'kind': 'image'})
    assert not sent
    assert rejected.status_code == 409 and rejected.json()['code'] == 'harness_settings_changed'


def test_verification_cannot_record_an_environment_that_changed_during_the_test(api, monkeypatch):
    from opendirector.agent import harness_generation
    from opendirector.integrations.providers import GeneratedArtifact

    client, _ = api
    current = 'first-model'

    async def environment(_runtime):
        return {'harnessModelId': current, 'inputModalities': ['text'], 'verificationFingerprint': current}

    async def generate(source, _prompt, **_kwargs):
        nonlocal current
        assert source['harnessModelId'] == current
        current = 'replacement-model'
        return GeneratedArtifact('md', b'The sky is blue.')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    endpoint = '/api/harness-generation'
    assert client.put(endpoint, json={'runtime': 'codex', 'capabilities': ['agent']}).is_success
    rejected = client.post(endpoint + '/verify', json={'runtime': 'codex', 'kind': 'agent'})
    assert rejected.status_code == 409 and rejected.json()['code'] == 'harness_settings_changed'
    assert client.get(endpoint + '?runtime=codex').json()['connections'][0]['verified'] == []


def test_save_response_does_not_restore_stale_harness_verification(api, monkeypatch):
    from opendirector.agent import harness_generation
    from opendirector.integrations.providers import GeneratedArtifact

    client, _ = api
    endpoint = '/api/harness-generation'
    effective_model = 'model-a'

    async def environment(runtime):
        assert runtime == 'codex'
        return {'harnessModelId': effective_model, 'inputModalities': ['text', 'image'],
                'verificationFingerprint': effective_model}

    async def generate(config, prompt, **kw):
        return GeneratedArtifact('md', b'An isolated test response.')

    monkeypatch.setattr(harness_generation, 'generation_environment', environment)
    monkeypatch.setattr(harness_generation, 'generate', generate)
    client.put(endpoint, json={'runtime': 'codex', 'capabilities': ['agent']}).raise_for_status()
    verified = client.post(endpoint + '/verify', json={'runtime': 'codex', 'kind': 'agent'}).raise_for_status().json()
    assert verified['connections'][0]['verified'] == ['agent']
    effective_model = 'model-b'
    refreshed = client.get(endpoint + '?runtime=codex').raise_for_status().json()
    assert refreshed['connections'][0]['verified'] == [] and refreshed['models'] == []
    save_result = client.put(endpoint, json={'runtime': 'codex', 'capabilities': ['agent', 'image']}).raise_for_status().json()
    assert save_result['connections'][0]['verified'] == []
    assert save_result['models'] == []
