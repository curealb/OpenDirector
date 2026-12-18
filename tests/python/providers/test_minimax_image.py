import asyncio
import base64
import io
import json
from email import policy
from email.parser import BytesParser
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from PIL import Image

from generation_helpers import command as generation_command
from opendirector.domain.providers.capabilities import ImageRequest
from opendirector.domain.generation import GenerationError
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations import providers
from opendirector.integrations.generation_capability_parameters import generation_capability_parameters
from opendirector.integrations.model_adapters import adapter_for
from opendirector.integrations.providers import GenerationProviders
from opendirector.integrations.reference_inputs import generation_references
from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.domain.projects import ProjectError
from opendirector.domain.creation.commands import parse_command
from test_creation_assets import import_asset, ref
from test_creation_canvas_service import project, media, send, ver


pytestmark = pytest.mark.cpu

URL = 'https://api.minimax.cn/v1'
RESULT = 'https://93.184.215.14/output.png'
MODELS = ('MiniMax-H3-Image', 'MiniMax-H3-Image-Highspeed')
HEIF = Path(__file__).resolve().parents[2] / 'fixtures' / 'heif'


def png(color):
    buffer = io.BytesIO()
    Image.new('RGB', (128, 128), color).save(buffer, format='PNG')
    return buffer.getvalue()


def test_self_hosted_h3_aspect_ratios_are_frozen_and_sent(project, monkeypatch):
    projects, pid, session = project
    configs = ModelConfigs(projects.local.repository)
    url = 'http://gpu-box:18152/v1'
    saved = configs.save('image', url, MODELS[0], 'fixture-key', protocol='openai',
                         connection_type='self_hosted', auth_mode='bearer')
    outputs = [
        ('1:1', '1024x1024'), ('1:1', '2048x2048'), ('1:1', '4096x4096'),
        ('3:2', '1536x1024'), ('2:3', '1024x1536'), ('4:3', '1600x1200'),
        ('3:4', '1200x1600'), ('16:9', '1920x1080'), ('9:16', '1080x1920'),
        ('21:9', '2240x960'),
    ]
    rules = saved['inputRules']
    assert [(output['aspectRatio'], output['size']) for output in rules['imageOutputs']] == outputs
    image = png('blue')
    asset, _, _ = import_asset(project, 'source.png', image)
    bounded = providers.bounded

    async def small_asset_limit(response, *, stage, secrets=(), limit=len(image)):
        return await bounded(response, stage=stage, secrets=secrets, limit=limit)

    monkeypatch.setattr(providers, 'MAX_ASSET_BYTES', len(image))
    monkeypatch.setattr(providers, 'bounded', small_asset_limit)
    calls = []

    def respond(request):
        assert request.headers['authorization'] == 'Bearer fixture-key'
        if request.url.path == '/v1/images/edits':
            message = BytesParser(policy=policy.default).parsebytes(
                b'Content-Type: ' + request.headers['content-type'].encode() + b'\r\n\r\n' + request.content)
            fields = {part.get_param('name', header='content-disposition'): part.get_payload(decode=True)
                      for part in message.iter_parts()}
            assert fields['image'] == image
            assert fields['prompt'].decode() == '生成测试'
            calls.append((request.url.path, fields['size'].decode()))
        else:
            calls.append((request.url.path, json.loads(request.content)['size']))
        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(image).decode()}]})

    async def run():
        runner = CreationGeneration(projects, configs)
        runner.provider = GenerationProviders(runner.store, httpx.MockTransport(respond))
        try:
            for ratio, size in outputs:
                edit = ratio == '9:16' or size == '4096x4096'
                params = {'aspectRatio': ratio}
                if size in {'2048x2048', '4096x4096'}:
                    params['size'] = size
                command = generation_command(project, saved, parameters=params,
                                             references=[asset.id] if edit else [])
                source = 'agent' if edit else 'ui'
                receipt = await runner.execute(command, session=session, source=source)
                assert receipt.status == 'accepted', receipt
                await asyncio.gather(*(worker.future for worker in list(runner.jobs.values())))
                job = runner.get_job(pid, receipt.jobIds[0])
                assert job.status == 'succeeded', (ratio, calls, job.errorDetails)
                assert job.execution.size == size
                assert calls[-1] == ('/v1/images/' + ('edits' if edit else 'generations'), size)
        finally:
            await runner.close()

    asyncio.run(run())
    assert len(calls) == len(outputs)
    hosted = configs.save('image', url, MODELS[0], 'fixture-key', protocol='openai')
    assert hosted['inputRules']['profile'] == 'compatible'


def test_self_hosted_h3_mentions_use_uploaded_image_order():
    first, second, instructions = map(str, (uuid4(), uuid4(), uuid4()))
    config = {'kind': 'image', 'url': 'http://gpu-box:18152/v1', 'modelId': MODELS[0],
              'protocol': 'openai', 'connectionType': 'self_hosted'}
    overrides = {
        first: (png('red'), {'id': first, 'name': '上一轮编辑提示词.png', 'type': 'image/png', 'fingerprint': 'fixture'}),
        second: (png('blue'), {'id': second, 'name': '另一轮编辑提示词.png', 'type': 'image/png', 'fingerprint': 'fixture'}),
        instructions: ('保留背景。'.encode(), {'id': instructions, 'name': '说明.md', 'type': 'text/plain', 'fingerprint': 'fixture'}),
    }
    content = [
        {'type': 'text', 'text': '编辑'},
        {'type': 'reference', 'assetId': second, 'name': '旧节点标题.png'},
        {'type': 'text', 'text': '，按照'},
        {'type': 'reference', 'assetId': instructions, 'name': '说明.md'},
        {'type': 'text', 'text': '保留'},
        {'type': 'reference', 'assetId': first, 'name': '另一个旧节点标题.png'},
        {'type': 'text', 'text': '的主体。'},
    ]
    task = {'kind': 'image', 'projectId': 'fixture', 'prompt': '用户输入',
            'promptContent': content, 'referenceIds': [second, instructions, first]}

    prepared = generation_references(None, task, config, overrides=overrides)

    assert prepared['prompt'] == '编辑第1张参考图，按照［参考2：说明.md］保留第2张参考图的主体。\n\n参考2：说明.md\n保留背景。'
    assert [entry['assetId'] for entry in prepared['manifest']] == [second, instructions, first]
    assert [base64.b64decode(uri.split(',', 1)[1]) for uri in prepared['images']] == [overrides[second][0], overrides[first][0]]


@pytest.mark.parametrize('model', MODELS)
def test_image_generation_and_ordered_edits(tmp_path, model):
    configs = ModelConfigs(tmp_path)
    saved = configs.save('image', URL, model, 'test-key', protocol='openai')
    assert saved['inputRules']['maxImages'] == 16
    config = configs.resolve(saved['id'], 'image')
    first, second = png('red'), png('blue')
    calls = []
    checkpoints = []

    def respond(request):
        if request.method == 'GET':
            assert 'authorization' not in request.headers
            return httpx.Response(200, content=first)
        assert request.headers['authorization'] == 'Bearer test-key'
        assert request.extensions['timeout']['read'] == 600
        body = json.loads(request.content)
        assert body['model'] == model and body['output_format'] == 'png'
        calls.append((request.url.path, body))
        return httpx.Response(200, json={'data': [{'url': RESULT}]})

    class Store:
        def asset(self, owner, asset_id):
            data = {'first': first, 'second': second}[asset_id]
            return data, dict(id=asset_id, name=asset_id + '.png', type='image/png',
                              width=128, height=128, fingerprint='test-fingerprint')

    async def ready(suffix, url):
        checkpoints.append((suffix, url))

    async def run():
        transport = httpx.MockTransport(respond)
        provider = GenerationProviders(Store(), transport)
        task = dict(kind='image', projectId='project', prompt='A portrait',
                    referenceIds=['first', 'second'], parameters={'size': '2720x1536'})
        assert await provider.generate(config, task, None, result_ready=ready) == ('png', first)
        assert await provider.resume_result(config, 'png', RESULT) == ('png', first)
        adapter = adapter_for(config, transport)
        assert (await adapter.image(config, ImageRequest('A landscape', 1024, 1024))).data == first
        assert (await adapter.image(config, ImageRequest('Combine', 1024, 1024, first, references=(second,)))).data == first

    asyncio.run(run())
    assert checkpoints == [('png', RESULT)]
    assert [path for path, _ in calls] == ['/v1/images/edits', '/v1/images/generations', '/v1/images/edits']
    assert calls[0][1]['size'] == '2720x1536'
    expected = [{'image_url': 'data:image/png;base64,' + base64.b64encode(data).decode()} for data in (first, second)]
    assert calls[0][1]['images'] == calls[2][1]['images'] == expected
    adapter = adapter_for(config)
    projections = [
        generation_capability_parameters(config, 'image', {'size': '2720x1536'}, has_images=True),
        adapter.image_parameters(1024, 1024, has_images=False),
        adapter.image_parameters(1024, 1024, has_images=True),
    ]
    actual = [{key: value for key, value in body.items() if key not in {'model', 'prompt', 'images'}}
              for _, body in calls]
    checked = [{key: value for key, value in item.items() if key not in {'width', 'height'}}
               for item in projections]
    assert checked == actual


@pytest.mark.parametrize('field', ['mask', 'reference'])
def test_unsupported_auxiliary_image_is_not_silently_dropped(tmp_path, field):
    configs = ModelConfigs(tmp_path)
    saved = configs.save('image', URL, MODELS[0], 'test-key', protocol='openai')
    config = configs.resolve(saved['id'], 'image')
    calls = []

    def respond(request):
        calls.append(request.method)
        return (httpx.Response(200, content=png('blue')) if request.method == 'GET'
                else httpx.Response(200, json={'data': [{'url': RESULT}]}))

    adapter = adapter_for(config, httpx.MockTransport(respond))
    with pytest.raises(ProjectError) as failure:
        asyncio.run(adapter.image(config, ImageRequest('Edit', 128, 128, png('red'), **{field: png('blue')})))
    assert failure.value.code == 'image_input_mask'
    assert calls == []


def test_submission_timeout_does_not_retry(tmp_path):
    configs = ModelConfigs(tmp_path)
    saved = configs.save('image', URL, MODELS[0], 'test-key', protocol='openai')
    config = configs.resolve(saved['id'], 'image')
    calls = []

    def timeout(request):
        calls.append(request.method)
        raise httpx.ReadTimeout('timed out')

    adapter = adapter_for(config, httpx.MockTransport(timeout))
    with pytest.raises(GenerationError) as failure:
        asyncio.run(adapter.image(config, ImageRequest('A landscape', 1024, 1024)))
    assert failure.value.details.category == 'submission_unknown'
    assert calls == ['POST']


@pytest.mark.parametrize('model', MODELS)
@pytest.mark.parametrize('source', ['ui', 'agent'])
def test_mixed_heif_edits_share_original_assets_and_frozen_order(project, model, source):
    projects, pid, session = project
    configs = ModelConfigs(projects.local.repository)
    saved = configs.save('image', URL, model, 'fixture-key', protocol='openai')
    inputs = [('oriented.heif', (HEIF / 'oriented.heif').read_bytes()), ('red.png', png('red')),
              ('oriented.heic', (HEIF / 'oriented.heic').read_bytes())]
    for fmt in ('JPEG', 'WEBP'):
        output = io.BytesIO()
        Image.new('RGB', (128, 128), 'green').save(output, fmt)
        inputs.append((f'green.{fmt.lower()}', output.getvalue()))
    assets = [import_asset(project, name, data)[0] for name, data in inputs]
    target, spec = media(project, kind='image')
    spec = spec.model_copy(update={'prompt': 'Combine in reference order', 'modelConfigId': UUID(saved['id'])})
    assert send(projects, pid, 'generationSpec.update', session=session,
        versions=[ver('generation_spec', spec)], spec=spec).status == 'applied'
    for index, asset in enumerate(assets):
        spec = projects.snapshot(pid).generationSpecs[-1]
        target = projects.snapshot(pid).canvasItems[-1]
        receipt = send(projects, pid, 'reference.add', session=session,
            versions=[ver('generation_spec', spec), ver('canvas_item', target)], reference=dict(id=uuid4(), projectId=pid,
                targetSpecId=spec.id, binding='pinned', source=ref(asset), order=index))
        assert receipt.status == 'applied', receipt
    calls = []
    result = png('purple')

    def respond(request):
        if request.method == 'GET':
            return httpx.Response(200, content=result)
        assert request.url.path == '/v1/images/edits'
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={'data': [{'url': RESULT}]})

    async def run():
        transport = httpx.MockTransport(respond)
        runner = CreationGeneration(projects, configs)
        runner.provider = GenerationProviders(runner.store, transport)
        try:
            snapshot = projects.snapshot(pid)
            spec, target = snapshot.generationSpecs[-1], snapshot.canvasItems[-1]
            command = parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
                expectedVersions=[ver('generation_spec', spec), ver('canvas_item', target)],
                payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=target.id)))
            receipt = await runner.execute(command, session=session, source=source)
            assert receipt.status == 'accepted', receipt
            await asyncio.gather(*(job.future for job in list(runner.jobs.values())))
            snapshot = projects.snapshot(pid)
            job = snapshot.jobs[0]
            assert job.status == 'succeeded' and job.adopted, job
            assert [r.asset for r in job.inputSnapshot.references] == [ref(asset) for asset in assets]
            assert len(snapshot.results) == 1
            assert (await runner.execute(command, session=session, source=source)) == receipt
            with runner.assets.open_media(pid, snapshot.results[0].asset.assetId)[0] as stream:
                assert stream.read() == result
            config = configs.resolve(saved['id'], 'image')
            adapter = adapter_for(config, transport)
            assert (await adapter.image(config, ImageRequest('Combine', 1024, 1024,
                inputs[0][1], references=tuple(data for _, data in inputs[1:])))).data == result
        finally:
            await runner.close()

    asyncio.run(run())
    expected = [{'image_url': f'data:{asset.metadata.mimeType};base64,' + base64.b64encode(data).decode()}
                for asset, (_, data) in zip(assets, inputs)]
    assert len(calls) == 2
    assert calls[0]['images'] == calls[1]['images'] == expected


@pytest.mark.parametrize('invalid', ['corrupt', 'small', 'edge', 'ratio', 'count', 'bytes'])
def test_heif_reference_limits_reject_before_provider_request(tmp_path, invalid):
    configs = ModelConfigs(tmp_path)
    saved = configs.save('image', URL, MODELS[0], 'fixture-key', protocol='openai')
    config = configs.resolve(saved['id'], 'image')
    data = (HEIF / 'oriented.heic').read_bytes()
    references = ()
    if invalid == 'corrupt':
        data = data[:100]
    elif invalid in {'small', 'edge', 'ratio'}:
        output = io.BytesIO()
        Image.new('RGB', {'small': (127, 128), 'edge': (8193, 2048), 'ratio': (128, 513)}[invalid]).save(output, 'HEIF')
        data = output.getvalue()
    elif invalid == 'count':
        references = (data,) * 16
    elif invalid == 'bytes':
        # Each valid file fits, but their Base64 JSON exceeds the request budget.
        data += b'\0' * (25 * 1024 * 1024)
        references = (data,)

    def unexpected(request):
        pytest.fail('Invalid input reached the provider')

    with pytest.raises(ProjectError) as failure:
        asyncio.run(adapter_for(config, httpx.MockTransport(unexpected)).image(config,
            ImageRequest('Combine', 1024, 1024, data, references=references)))
    assert failure.value.status == (413 if invalid == 'bytes' else 422)
