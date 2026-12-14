"""Reference images outside a service's edge range are scaled, not rejected."""
import asyncio
from email.parser import BytesParser
from email.policy import default
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import httpx
from PIL import Image
import pytest

from opendirector.domain.input_rules import input_rules
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.providers import GenerationProviders
from opendirector.integrations.reference_inputs import generation_references
from opendirector.media.image_normalize import NormalizedReference, normalize_reference_image, plan_resize

pytestmark = pytest.mark.cpu

EDGES = {'min': 256, 'max': 5760}
OMNI = {'kind': 'video', 'protocol': 'vllm_omni', 'url': 'http://localhost:8096/v1',
        'modelId': 'MiniMax-H3-Ref2VA-BF16-Turbo8', 'videoAdapter': 'minimax_h3',
        'apiKey': 'private', 'authMode': 'bearer'}


def picture(width, height, color=(90, 120, 160), mode='RGB'):
    buffer = BytesIO()
    Image.new(mode, (width, height), color).save(buffer, 'PNG')
    return buffer.getvalue()


def gif(width, height, color=(90, 120, 160)):
    buffer = BytesIO()
    Image.new('RGB', (width, height), color).save(buffer, 'GIF')
    return buffer.getvalue()


def test_both_h3_adapters_declare_the_gateway_edge_range():
    assert input_rules(OMNI)['referenceImageEdges'] == EDGES
    assert input_rules({**OMNI, 'videoAdapter': 'fasth3'})['referenceImageEdges'] == EDGES


def test_images_inside_the_range_are_transmitted_untouched():
    assert plan_resize(1664, 2496, EDGES) is None
    assert plan_resize(5760, 5760, EDGES) is None
    data = picture(1664, 2496)
    assert normalize_reference_image(data, 'image/png', 1664, 2496, EDGES, max_bytes=30 << 20) is None


def test_the_longest_edge_is_scaled_to_the_ceiling_and_the_ratio_kept():
    width, height = plan_resize(6336, 2688, EDGES)
    assert width == 5760
    assert height <= 5760 and height >= 256
    assert abs(width / height - 6336 / 2688) < 0.01


def test_an_odd_ceiling_is_never_exceeded():
    width, height = plan_resize(6336, 2688, {'min': 256, 'max': 5761})
    assert max(width, height) <= 5761


def test_images_below_the_floor_are_refused_instead_of_enlarged():
    with pytest.raises(ProjectError, match='下限'):
        plan_resize(64, 48, EDGES)


def test_extreme_ratios_are_refused_when_the_short_edge_cannot_survive():
    with pytest.raises(ProjectError, match='狭长'):
        plan_resize(20000, 600, EDGES)


def test_normalizing_scales_the_picture_and_reports_the_new_size():
    data = picture(6336, 2688)
    normalised = normalize_reference_image(data, 'image/png', 6336, 2688, EDGES, max_bytes=30 << 20)
    assert isinstance(normalised, NormalizedReference)
    assert (normalised.width, normalised.height) == (5760, 2444)
    with Image.open(BytesIO(normalised.data)) as image:
        assert image.size == (normalised.width, normalised.height)
    assert len(normalised.data) <= 30 << 20


def test_transparency_survives_normalisation():
    data = picture(6336, 2688, (10, 20, 30, 128), mode='RGBA')
    normalised = normalize_reference_image(data, 'image/png', 6336, 2688, EDGES, max_bytes=30 << 20)
    assert normalised.mime == 'image/png'
    with Image.open(BytesIO(normalised.data)) as image:
        assert image.mode == 'RGBA'
        assert image.getchannel('A').getextrema()[0] < 255


def photo_like(size=1600):
    """A smooth gradient with a few shapes: compressible like a real photograph."""
    import math
    image = Image.new('RGB', (size, size))
    pixels = image.load()
    for y in range(size):
        for x in range(size):
            pixels[x, y] = (int(120 + 80 * math.sin(x / 90)), int(110 + 70 * math.cos(y / 110)),
                            int(140 + 60 * math.sin((x + y) / 160)))
    from PIL import ImageDraw
    draw = ImageDraw.Draw(image)
    for index in range(8):
        draw.ellipse((100 + index * 160, 300 + index * 90, 260 + index * 160, 460 + index * 90),
                     outline=(240, 240, 240), width=6)
    buffer = BytesIO()
    image.save(buffer, 'PNG')
    return buffer.getvalue()


def test_an_image_over_the_byte_budget_is_shrunk_until_it_fits():
    data = photo_like()
    budget = 60_000

    tightened = normalize_reference_image(data, 'image/png', 1600, 1600, EDGES, max_bytes=budget)
    assert tightened is not None and len(tightened.data) <= budget
    assert max(tightened.width, tightened.height) < 1600
    assert min(tightened.width, tightened.height) >= EDGES['min']


def store_with(data, meta):
    assets = {meta['id']: (data, meta)}
    return SimpleNamespace(asset=lambda owner, key: assets[key])


def task_for(asset_id):
    return {'kind': 'video', 'projectId': 'owner', 'prompt': '让画面里的角色动起来',
            'referenceIds': [asset_id], 'videoMode': 'reference', 'parameters': {}}


def meta_for(width, height, name='参考图.png'):
    return {'id': str(uuid4()), 'name': name, 'kind': 'image', 'type': 'image/png',
            'fingerprint': 'fixture', 'width': width, 'height': height}


def test_an_oversized_reference_is_scaled_and_recorded_on_the_job():
    data = picture(6336, 2688)
    meta = meta_for(6336, 2688)
    prepared = generation_references(store_with(data, meta), task_for(meta['id']), OMNI)

    assert prepared['adjustments'] == [{
        'assetId': meta['id'], 'name': '参考图.png', 'from': '6336×2688', 'to': '5760×2444',
        'reason': 'reference_image_edges'}]
    assert prepared['manifest'][0]['adjustment'] == '6336×2688 → 5760×2444'
    uri = prepared['images'][0]
    assert uri.startswith('data:image/')
    with Image.open(BytesIO(__import__('base64').b64decode(uri.split(',', 1)[1]))) as image:
        assert max(image.size) <= 5760


def test_a_reference_inside_the_range_is_sent_verbatim():
    data = picture(1664, 2496)
    meta = meta_for(1664, 2496)
    prepared = generation_references(store_with(data, meta), task_for(meta['id']), OMNI)
    assert prepared['adjustments'] == []
    assert 'adjustment' not in prepared['manifest'][0]
    assert prepared['images'][0].endswith(__import__('base64').b64encode(data).decode())


def test_a_gif_inside_the_range_is_sent_untouched():
    data = gif(1664, 2496)
    assert normalize_reference_image(data, 'image/gif', 1664, 2496, EDGES, max_bytes=30 << 20) is None


def test_an_oversized_gif_is_refused_before_it_is_sent():
    with pytest.raises(ProjectError) as error:
        normalize_reference_image(gif(6336, 2688), 'image/gif', 6336, 2688, EDGES, max_bytes=30 << 20)
    assert (error.value.code, error.value.status) == ('reference_image_format', 422)
    assert 'GIF' in str(error.value)


def noise(width, height):
    from random import Random
    image = Image.frombytes('RGB', (width, height), Random(7).randbytes(width * height * 3))
    buffer = BytesIO()
    image.save(buffer, 'PNG')
    return buffer.getvalue()


def multipart(request):
    prefix = 'Content-Type: ' + request.headers['content-type'] + '\r\n\r\n'
    message = BytesParser(policy=default).parsebytes(prefix.encode() + request.content)
    parts = {}
    for part in message.iter_parts():
        parts.setdefault(part.get_param('name', header='content-disposition'), []).append(part)
    return parts


def uploaded_image(part):
    with Image.open(BytesIO(part.get_payload(decode=True))) as image:
        return part.get_content_type(), image.format, image.size


def submit_and_capture(tmp_path, model_name, task, assets):
    store = LocalProjects(tmp_path)
    configs = ModelConfigs(store.repository)
    public = configs.save('video', 'http://localhost:18091/v1', model_name, '', connection_type='self_hosted',
                          video_adapter='minimax_h3' if model_name.startswith('MiniMax') else 'fasth3')
    config = configs.resolve(public['id'], 'video')
    store.asset = lambda owner, key: assets[key]
    seen = {}

    def handle(request):
        if request.method == 'POST':
            seen.update(multipart(request))
            return httpx.Response(200, json={'id': 'wire-job'})
        if request.url.path.endswith('/content'):
            return httpx.Response(200, content=b'generated-video')
        return httpx.Response(200, json={'id': 'wire-job', 'status': 'completed'})

    provider = GenerationProviders(store, httpx.MockTransport(handle), poll_interval=0)

    async def run():
        async def submitted(value):
            assert value == 'wire-job'
        return await provider.generate(config, task, submitted)

    assert asyncio.run(run()) == ('mp4', b'generated-video')
    return seen


@pytest.mark.parametrize(('model_name', 'height', 'scaled_height'), [
    ('MiniMax-H3-Ref2VA-BF16-Turbo8', 300, 272),
    ('FastH3-Omni', 2688, 2444),
])
def test_the_multipart_carries_the_scaled_bytes_and_their_mime(tmp_path, model_name, height, scaled_height):
    data = noise(6336, height)
    meta = meta_for(6336, height)
    task = {**task_for(meta['id']), 'parameters': {'duration': 5, 'size': '832x480'}}
    seen = submit_and_capture(tmp_path, model_name, task, {meta['id']: (data, meta)})

    parts = seen.get('input_reference', []) + seen.get('input_references', [])
    assert len(parts) == 1
    mime, encoded, size = uploaded_image(parts[0])
    assert size == (5760, scaled_height)
    assert (mime, encoded) == ('image/jpeg', 'JPEG')


@pytest.mark.parametrize('model_name', ['MiniMax-H3-Ref2VA-BF16-Turbo8', 'FastH3-Omni'])
def test_a_timed_keyframe_is_scaled_before_it_reaches_the_wire(tmp_path, model_name):
    data = picture(6336, 2688)
    meta = meta_for(6336, 2688, name='pose.png')
    task = {**task_for(meta['id']), 'parameters': {'duration': 5, 'size': '832x480'},
            'referenceRoles': [{'assetId': meta['id'], 'role': 'keyframe', 'frameTimeMs': 1000}]}
    seen = submit_and_capture(tmp_path, model_name, task, {meta['id']: (data, meta)})

    assert not seen.get('input_reference') and not seen.get('input_references')
    assert len(seen['guide_files']) == 1
    mime, encoded, size = uploaded_image(seen['guide_files'][0])
    assert (size, mime, encoded) == ((5760, 2444), 'image/png', 'PNG')
