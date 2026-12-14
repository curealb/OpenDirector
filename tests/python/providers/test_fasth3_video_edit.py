import asyncio
import json

import httpx
import pytest

from opendirector.domain.providers.capabilities import EditMask, MediaResult, VideoEditRequest
from opendirector.integrations.model_adapters import FastH3VideoEdit, VllmOmniVideo, adapter_for, capabilities_of
from opendirector.integrations.vllm_omni import capability_parameters


pytestmark = pytest.mark.cpu

CONFIG = {'kind': 'video', 'protocol': 'vllm_omni', 'url': 'http://localhost:18091/v1', 'modelId': 'Pika-H3',
          'videoAdapter': 'fasth3', 'apiKey': '', 'authMode': 'none'}


@pytest.mark.parametrize('adapter', ['fasth3', 'fasth3_dual'])
def test_fasth3_shaped_models_provide_local_redraw_only(adapter):
    config = {**CONFIG, 'videoAdapter': adapter}
    assert isinstance(adapter_for(config), FastH3VideoEdit)
    assert capabilities_of(config) == {'video.edit'}
    assert capabilities_of({**CONFIG, 'videoAdapter': 'minimax_h3'}) == VllmOmniVideo.capabilities


def test_edit_admission_declares_the_reference_picture_the_request_uploads():
    from opendirector.application.providers.model_availability import tool_request
    from opendirector.domain.providers.omni_capabilities import RequestConstraints
    from opendirector.domain.providers.request_constraints import constraint_failure
    edit = tool_request(CONFIG, 'video.edit', actual=True)
    assert {'image', 'reference_image', 'source_video', 'video_noise_mask', 'audio_noise_mask'} <= edit.inputs
    assert 'reference_image' in edit.required_roles and dict(edit.input_counts)['reference_image'] == 1
    native = tool_request({**CONFIG, 'videoAdapter': 'minimax_h3'}, 'video.edit', actual=True)
    assert 'image' not in native.inputs and 'reference_image' not in native.required_roles
    refusing = RequestConstraints.model_validate({'inputs': {'reference_image': {'support': 'unsupported'}}})
    assert constraint_failure(refusing, dict(edit.input_counts), {}) == ('input_unsupported', {'input': 'reference_image'})
    assert constraint_failure(refusing, dict(native.input_counts), {}) is None


def recorded(monkeypatch, adapter):
    calls, reported = [], []

    async def job(config, fields, files, submitted):
        calls.append((fields, files))
        if submitted:
            await submitted(f'job-{len(calls)}')
        return MediaResult(f'draft-{len(calls)}'.encode(), 'mp4')

    async def remote_job(run):
        ids = []
        reported.append(ids)

        async def submitted(external_id):
            ids.append(external_id)
        return await run(submitted)

    monkeypatch.setattr(adapter, '_job', job)
    monkeypatch.setattr(adapter, '_conformed', lambda source, *_: source)
    monkeypatch.setattr(adapter, '_source_still', lambda source, mask: b'source-still-of-' + source)
    monkeypatch.setattr(adapter, '_last_edited_frame', lambda clip, end: b'last-frame-before-%r-of-' % end + clip)
    return calls, reported, remote_job


def test_edit_request_is_ref2va_on_the_fixed_schedule_with_a_source_frame_as_reference(monkeypatch):
    adapter = FastH3VideoEdit()
    calls, _, remote_job = recorded(monkeypatch, adapter)
    checked = capability_parameters(*adapter.edit_parameters(5, 768, 1344))
    asyncio.run(adapter.edit_video(CONFIG, VideoEditRequest(prompt='把背景换成月夜', source=b'video', seconds=5, width=768, height=1344,
                                                         picture=EditMask(1.0, region=((0.0, 1.0),)), avoid='凳子'), remote_job=remote_job))
    fields, files = calls[0]
    extra = json.loads(fields['extra_params'])
    assert extra == {'task': 'ref2va', 'audio_flow_shift': 3}
    assert (fields['num_inference_steps'], fields['guidance_scale'], fields['num_frames'], fields['size']) == ('8', '1', '124', '768x1344')
    sent = {key: value for key, value in fields.items() if key not in {'model', 'prompt', 'extra_params'}} | extra
    assert {key: str(value) for key, value in checked.items() if key not in {'width', 'height'}} == {key: str(value) for key, value in sent.items()}
    assert fields['prompt'] == '<Picture 1> 把背景换成月夜' and 'negative_prompt' not in fields
    assert [name for name, _ in files] == ['input_references', 'source_video', 'video_noise_mask', 'audio_noise_mask']
    assert files[0][1][1] == b'source-still-of-video'
    assert json.loads(files[2][1][1]) == [[0.0, 1.0]] and json.loads(files[3][1][1]) == 0.0


def test_a_boxed_redraw_runs_again_with_its_own_last_edited_frame_as_reference(monkeypatch):
    adapter = FastH3VideoEdit()
    calls, reported, remote_job = recorded(monkeypatch, adapter)
    result = asyncio.run(adapter.edit_video(CONFIG, VideoEditRequest(prompt='moon', source=b'video', seconds=5, width=768, height=1344,
                                                                    picture=EditMask(1.0, region=((1.0, 0.0),))), remote_job=remote_job))
    assert [files[0][1][1] for _, files in calls] == [b'source-still-of-video', b'last-frame-before-None-of-draft-1']
    assert calls[0][0] == calls[1][0] and calls[0][1][1:] == calls[1][1][1:]
    assert result.data == b'draft-2'
    assert reported == [['job-1'], ['job-2']]


def test_a_boxed_redraw_that_stops_early_takes_the_last_frame_it_covers(monkeypatch):
    adapter = FastH3VideoEdit()
    calls, _, remote_job = recorded(monkeypatch, adapter)
    asyncio.run(adapter.edit_video(CONFIG, VideoEditRequest(prompt='moon', source=b'video', seconds=5, width=768, height=1344,
                                                           picture=EditMask(1.0, region=((1.0, 0.0),), start=1.0, end=3.0)), remote_job=remote_job))
    assert calls[1][1][0][1][1] == b'last-frame-before-3.0-of-draft-1'


@pytest.mark.parametrize('mask', [EditMask(1.0, None, 1.0, 3.0), EditMask(1.0, None, 0.0, 2.5), EditMask(1.0, None), None],
                         ids=['span-inside', 'span-opens-clip', 'whole-clip', 'sound-only'])
def test_a_whole_frame_redraw_runs_once(monkeypatch, mask):
    adapter = FastH3VideoEdit()
    calls, _, remote_job = recorded(monkeypatch, adapter)
    result = asyncio.run(adapter.edit_video(CONFIG, VideoEditRequest(prompt='green dress', source=b'video', seconds=5, width=768, height=1344,
                                                                    picture=mask, sound=EditMask(1.0)), remote_job=remote_job))
    assert len(calls) == 1 and result.data == b'draft-1'
    assert calls[0][1][0][1][1] == b'source-still-of-video'


@pytest.fixture(scope='module')
def two_tone(tmp_path_factory):
    import shutil
    import subprocess
    if not shutil.which('ffmpeg'):
        pytest.skip('FFmpeg is required to build the clip')
    clip = tmp_path_factory.mktemp('edit') / 'clip.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=red:s=64x48:r=24:d=1', '-f', 'lavfi', '-i', 'color=c=blue:s=64x48:r=24:d=1',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3', '-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0[v]',
                    '-map', '[v]', '-map', '2:a', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(clip)], check=True)
    return clip.read_bytes()


def colour(still):
    from io import BytesIO

    from PIL import Image
    red, _, blue = Image.open(BytesIO(still)).convert('RGB').getpixel((32, 24))
    return 'red' if red > 200 and blue < 60 else 'blue' if blue > 200 and red < 60 else (red, blue)


@pytest.mark.parametrize('mask, expected', [
    (None, 'red'),
    (EditMask(1.0, ((1.0, 0.0),)), 'red'),
    (EditMask(1.0, None, 1.0, 1.5), 'red'),
    (EditMask(1.0, None, 0.0, 1.0), 'blue'),
    (EditMask(1.0, None, None, 0.5), 'red'),
    (EditMask(1.0, None, 0.0, 2.0), 'red'),
    (EditMask(1.0, None, 0.0, 2.9), 'red'),
    (EditMask(1.0, None, 0.0, 47 / 24), 'blue'),
], ids=['no-picture-mask', 'boxed', 'span-inside', 'span-opens-clip', 'short-opening-span', 'span-to-the-end', 'span-past-the-picture', 'last-frame-kept'])
def test_the_source_still_is_a_frame_the_edit_keeps(two_tone, mask, expected):
    assert colour(FastH3VideoEdit._source_still(two_tone, mask)) == expected


def test_the_final_picture_is_found_when_the_sound_runs_longer(tmp_path):
    import shutil
    import subprocess

    from opendirector.media import processing as media
    if not shutil.which('ffmpeg'):
        pytest.skip('FFmpeg is required to build the clip')
    clip = tmp_path / 'clip.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=red:s=64x48:r=24:d=1', '-f', 'lavfi', '-i', 'color=c=blue:s=64x48:r=24',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3', '-filter_complex', '[1:v]trim=end_frame=23[b];[0:v][b]concat=n=2:v=1:a=0[v]',
                    '-map', '[v]', '-map', '2:a', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(clip)], check=True)
    assert media.video_info(clip)['duration'] == pytest.approx(3, abs=0.1)
    assert media.last_frame_time(clip) == pytest.approx(46 / 24)
    from io import BytesIO

    from PIL import Image
    red, green, blue = Image.open(BytesIO(FastH3VideoEdit._last_edited_frame(clip.read_bytes(), None))).convert('RGB').getpixel((32, 24))
    assert blue > 200 and red < 60
    red, green, blue = Image.open(BytesIO(FastH3VideoEdit._last_edited_frame(clip.read_bytes(), 0.5))).convert('RGB').getpixel((32, 24))
    assert red > 200 and blue < 60


def test_vllm_omni_video_poll_retries_transient_500_without_resubmitting():
    from opendirector.domain.providers.capabilities import VideoRequest
    from opendirector.domain.generation import GenerationError

    calls, accepted = [], []
    def handle(request):
        calls.append((request.method, request.url.path))
        if request.method == 'POST':
            return httpx.Response(200, json={'id': 'remote-adapter-1', 'status': 'queued'})
        if request.url.path.endswith('/content'):
            return httpx.Response(200, content=b'mp4-bytes')
        polls = [p for m, p in calls if m == 'GET' and p == '/v1/videos/remote-adapter-1']
        if len(polls) == 1:
            return httpx.Response(500, json={'error': {'message': 'temporary outage'}})
        if len(polls) == 2:
            raise httpx.ReadTimeout('poll timeout', request=request)
        return httpx.Response(200, json={'id': 'remote-adapter-1', 'object': 'video', 'status': 'completed'})

    adapter = VllmOmniVideo(httpx.MockTransport(handle), poll_interval=0, retry_delays=(0, 0))
    async def on_submitted(external_id):
        accepted.append(external_id)
    result = asyncio.run(adapter.video(CONFIG, VideoRequest(prompt='test', seconds=5), submitted=on_submitted))
    assert result.data == b'mp4-bytes' and result.suffix == 'mp4'
    assert accepted == ['remote-adapter-1']
    assert sum(method == 'POST' for method, _ in calls) == 1
    assert sum(method == 'GET' and path == '/v1/videos/remote-adapter-1' for method, path in calls) == 3

    terminal_calls = []
    def terminal(request):
        terminal_calls.append(request.method)
        if request.method == 'POST':
            return httpx.Response(200, json={'id': 'remote-adapter-2', 'status': 'queued'})
        return httpx.Response(500, json={'id': 'remote-adapter-2', 'object': 'video', 'status': 'failed',
            'error': {'code': 500, 'message': 'fatal'}})
    terminal_adapter = VllmOmniVideo(httpx.MockTransport(terminal), poll_interval=0, retry_delays=(0, 0))
    with pytest.raises(GenerationError) as caught:
        asyncio.run(terminal_adapter.video(CONFIG, VideoRequest(prompt='test', seconds=5)))
    assert caught.value.details.providerStatus == 'failed'
    assert terminal_calls == ['POST', 'GET']
