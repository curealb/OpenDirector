import asyncio
import base64
import gc
import io
import json
import math
import subprocess
import tracemalloc

import httpx
import numpy as np
import pytest
from PIL import Image

from types import SimpleNamespace
from uuid import UUID, uuid4

from opendirector.agent.tools import AgentTools
from opendirector.application.media_tools.creation_tool_assets import CreationToolAssets
from opendirector.application.media_tools.tool_tasks import ToolTasks
from opendirector.application.media_tools.tool_video_recipes import BLOCKOUT_MAX_PEOPLE_FRAMES
from opendirector.domain.providers.capabilities import BodyRequest, CameraRequest, Tracks
from opendirector.domain.projects import ProjectError
from opendirector.domain.generation import GenerationError
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.model_adapters import VllmOmniBodies, VllmOmniCamera, capabilities_of
from opendirector.media import processing
from test_tool_tasks import SAM3, VDA, configure, project, run, sound_mp4, upload  # noqa: F401

pytestmark = pytest.mark.cpu

DA3 = ('video', 'http://gpu:8260/v1', 'depth-anything/DA3-LARGE-1.1')
BODIES = ('video', 'http://gpu:8270/v1', 'jetjodh/sam-3d-body-dinov3')
WIDTH, HEIGHT, FRAMES = 96, 64, 24
FOCAL = 100.0
PERSON_COLUMNS, PERSON_ROWS = (37, 60), (2, 62)


def configure_blockout(store, *, camera=DA3, bodies=True):
    configs = configure(store, SAM3)
    configs.save(*camera, '', connection_type='self_hosted', protocol='vllm_omni_depth')
    if bodies:
        configs.save(*BODIES, '', connection_type='self_hosted', protocol='vllm_omni_bodies')
    return configs


def fields_of(request):
    body = request.read()
    boundary = request.headers['content-type'].split('boundary=', 1)[1].encode()
    fields = {}
    for part in body.split(b'--' + boundary)[1:-1]:
        head, _, value = part.partition(b'\r\n\r\n')
        fields[head.split(b'name="', 1)[1].split(b'"', 1)[0].decode()] = value[:-2]
    return fields


def rle(mask):
    flat = mask.T.ravel()
    edges = np.concatenate([[0], np.flatnonzero(np.diff(flat.astype(np.int8))) + 1, [flat.size]])
    counts = np.diff(edges).tolist()
    return counts if not flat[0] else [0, *counts]


def person_mask():
    mask = np.zeros((HEIGHT, WIDTH), dtype=bool)
    mask[PERSON_ROWS[0]:PERSON_ROWS[1], PERSON_COLUMNS[0]:PERSON_COLUMNS[1]] = True
    mask[HEIGHT - 1, WIDTH - 1] = True
    return mask


def box_mesh():
    corners = np.array([[x, y, z] for x in (-0.3, 0.3) for y in (-1.8, 0.0) for z in (-0.2, 0.2)], dtype=np.float16)
    faces = np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1],
                      [2, 3, 7], [2, 7, 6], [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3]], dtype=np.int32)
    return corners, faces


def services(log, *, people=True, stride=2, overrun=False, tracked=FRAMES, confidence=3.0):
    def handle(request):
        fields = fields_of(request)
        log.append((request.url.path, {key: value.decode() for key, value in fields.items() if key != 'video'}))
        if request.url.path == '/v1/videos/segmentations':
            instance = {'id': 7, 'score': 0.9, 'box': [PERSON_COLUMNS[0], PERSON_ROWS[0], WIDTH - 1, HEIGHT - 1],
                        'mask': {'size': [HEIGHT, WIDTH], 'counts': rle(person_mask())}}
            frames = [{'frame_index': index, 'instances': [instance] if people else []} for index in range(tracked)]
            return httpx.Response(200, json={'width': WIDTH, 'height': HEIGHT, 'num_frames': tracked, 'fps': 24.0, 'objects': [],
                                             'frames': frames})
        if request.url.path == '/v1/videos/depth':
            indices = list(range(0, FRAMES + (stride if overrun else 0), stride))
            depth = np.full((len(indices), HEIGHT, WIDTH), 4.0, dtype=np.float16)
            depth[:, PERSON_ROWS[0]:PERSON_ROWS[1], PERSON_COLUMNS[0]:PERSON_COLUMNS[1]] = 1.4
            archive = io.BytesIO()
            np.savez(archive, depth=depth, conf=np.full_like(depth, confidence))
            intrinsics = [[[FOCAL, 0, WIDTH / 2], [0, FOCAL * 0.9, HEIGHT / 2], [0, 0, 1]]] * len(indices)
            extrinsics = [[[1, 0, 0, -0.01 * index], [0, 1, 0, 0], [0, 0, 1, 0]] for index in range(len(indices))]
            return httpx.Response(200, json={
                'model': DA3[2], 'width': WIDTH, 'height': HEIGHT, 'num_frames': len(indices), 'fps': 12.0,
                'frame_indices': indices, 'metric': False, 'inverse': False, 'depth_min': 1.4, 'depth_max': 4.0, 'video': '',
                'depth': base64.b64encode(archive.getvalue()).decode(),
                'cameras': {'convention': 'opencv_world_to_camera', 'intrinsics': intrinsics, 'extrinsics': extrinsics}})
        assert request.url.path == '/v1/videos/bodies'
        listed = json.loads(fields['frames'])
        corners, faces = box_mesh()
        bodies = [{'frame_index': frame['frame_index'], 'bodies': [
            {'id': item['id'], 'box': item['box'], 'focal_length': FOCAL, 'camera_translation': [0.0, 0.9, 3.0],
             'keypoints_3d': [[0.0, -0.9, 0.0]] * 70, 'keypoints_2d': [[48.0, 32.0]] * 70, 'global_rotation': [0.0, 0.1, 0.0],
             'body_pose': [0.0] * 133, 'hand_pose': [0.0] * 108, 'shape': [0.0] * 45, 'scale': [0.0] * 28}
            for item in frame['instances']]} for frame in listed]
        rows = [(frame['frame_index'], body['id']) for frame in bodies for body in frame['bodies']]
        archive = io.BytesIO()
        np.savez(archive, vertices=np.stack([corners] * len(rows)), faces=faces,
                 frame_index=np.array([row[0] for row in rows], dtype=np.int32), id=np.array([row[1] for row in rows], dtype=np.int32))
        return httpx.Response(200, json={'model': BODIES[2], 'width': WIDTH, 'height': HEIGHT, 'num_frames': FRAMES, 'fps': 24.0,
                                         'keypoint_names': [f'k{index}' for index in range(70)], 'frames': bodies,
                                         'vertices': base64.b64encode(archive.getvalue()).decode()})
    return handle


def output_bytes(store, project_id, task, index):
    return CreationToolAssets(store).read_bytes(project_id, task['outputs'][index]['id'])


def frame_of(data, tmp_path, index):
    path = tmp_path / 'blockout.mp4'
    path.write_bytes(data)
    frame = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-vf', f'select=eq(n\\,{index})', '-frames:v', '1',
                            '-f', 'image2', '-c:v', 'png', 'pipe:1'], capture_output=True, check=True).stdout
    return Image.open(io.BytesIO(frame)).convert('RGB')


def video_facts(data, tmp_path):
    path = tmp_path / 'facts.mp4'
    path.write_bytes(data)
    stream = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-select_streams', 'v:0', '-show_entries',
                                        'stream=width,height,r_frame_rate,nb_read_frames', '-of', 'json', str(path)],
                                       capture_output=True, check=True).stdout)['streams'][0]
    audio = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a', '-show_entries', 'stream=index', '-of', 'csv=p=0',
                            str(path)], capture_output=True, check=True).stdout.strip()
    return stream['width'], stream['height'], stream['r_frame_rate'], int(stream['nb_read_frames']), bool(audio)


def test_blockout_needs_tracking_a_camera_model_and_a_body_model(project):
    store, _, _ = project

    def tool(configs):
        return {item['id']: item for item in ToolTasks(store.local, configs, None, projects=store).catalog()['tools']}['video-blockout']
    assert not tool(configure(store, SAM3))['available']
    vda = tool(configure_blockout(store, camera=VDA))
    assert not vda['available'] and '相机与场景估计' in vda['reason']
    ready = tool(configure_blockout(store))
    assert ready['available'] and [item['capability'] for item in ready['requires']] == ['video.matting', 'video.camera', 'video.body_capture']
    assert ready['models']['video.camera'][0]['label'] == 'DA3-LARGE-1.1'


def test_depth_anything_3_offers_cameras_and_sam_3d_body_offers_bodies_only():
    def config(kind, url, model, protocol):
        return {'kind': kind, 'url': url, 'modelId': model, 'protocol': protocol, 'connectionType': 'self_hosted'}
    assert capabilities_of(config(*DA3, 'vllm_omni_depth')) == {'video.camera'}
    assert capabilities_of(config(*VDA, 'vllm_omni_depth')) == {'video.motion_capture'}
    assert capabilities_of(config(*BODIES, 'vllm_omni_bodies')) == {'video.body_capture'}


def test_body_models_are_saved_as_tool_services_and_never_generate(project):
    store, _, _ = project
    configs = ModelConfigs(store.local.repository)
    saved = configs.save(*BODIES, '', connection_type='self_hosted', protocol='vllm_omni_bodies')
    assert saved['inputRules']['profile'] == 'vllm-omni-bodies' and saved['inputRules']['allowedKinds'] == []
    catalog = ToolTasks(store.local, configs, None, projects=store).catalog()
    assert 'video.generate' not in catalog['capabilities'] and catalog['capabilities']['video.body_capture'][0]['id'] == saved['id']
    with pytest.raises(Exception):
        configs.save('image', BODIES[1], BODIES[2], '', connection_type='self_hosted', protocol='vllm_omni_bodies')


def test_blockout_renders_the_person_over_the_scene_on_the_source_timeline_and_saves_the_layout(project, tmp_path):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1, size=f'{WIDTH}x{HEIGHT}'))
    log = []
    task = run(store, configure_blockout(store), httpx.MockTransport(services(log)), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'succeeded', task['error']
    assert set(task['modelConfigIds']) == {'video.matting', 'video.camera', 'video.body_capture'}
    assert [call['capability'] for call in task['modelCalls']] == ['video.matting', 'video.camera', 'video.body_capture',
                                                                   'video.body_capture']
    paths = [path for path, _ in log]
    assert paths == ['/v1/videos/segmentations', '/v1/videos/depth', '/v1/videos/bodies', '/v1/videos/bodies']
    assert [frame['frame_index'] for frame in json.loads(log[2][1]['frames'])] == list(range(0, FRAMES, 2))
    assert log[0][1]['prompt'] == 'person'
    assert log[1][1] == {'model': DA3[2], 'max_res': '504', 'return_depth': 'true', 'colormap': 'grayscale'}
    sent = json.loads(log[3][1]['frames'])
    assert len(sent) == FRAMES and sent[0]['instances'][0]['id'] == 7
    assert sent[0]['instances'][0]['box'] == [PERSON_COLUMNS[0], PERSON_ROWS[0], PERSON_COLUMNS[1] - 1, PERSON_ROWS[1] - 1]
    matrices = json.loads(log[3][1]['intrinsics'])
    assert set(matrices) == {str(index) for index in range(FRAMES)} and matrices['5'] == [[FOCAL, 0, 48], [0, FOCAL, 32], [0, 0, 1]]
    assert log[3][1]['return_vertices'] == 'true' and log[3][1]['use_masks'] == 'true'

    video, layout = task['outputs']
    assert (video['kind'], video['type'], video['title']) == ('video', 'video/mp4', 'clip-blockout')
    assert layout['kind'] == 'file' and layout['name'] == 'clip-blockout-layout.json'
    data = output_bytes(store, project_id, task, 0)
    assert video_facts(data, tmp_path) == (WIDTH, HEIGHT, '24/1', FRAMES, False)
    for index in (0, 5, 23):
        image = frame_of(data, tmp_path, index)
        red, green, blue = image.getpixel((48, 40))
        assert red > 150 and green < 90 and blue < 90
        left = image.getpixel((12, 32))
        assert max(left) - min(left) < 16 and min(left) > 90

    record = json.loads(output_bytes(store, project_id, task, 1))
    assert record['format'] == 'opendirector.video-blockout.layout' and record['frames'] == FRAMES and record['fps'] == 24.0
    assert record['timeline'] == {'frameSeconds': 'frame / fps', 'sourceFrames': FRAMES, 'resampled': False}
    camera = record['camera']
    assert camera['model'] == DA3[2] and camera['unit'] == 'meter' and camera['estimatedFrames'] == list(range(0, FRAMES, 2))
    assert camera['metersPerDepthUnit'] == pytest.approx(2.0, rel=0.02)
    assert [item['estimated'] for item in camera['frames'][:3]] == [True, False, True]
    assert camera['frames'][1]['extrinsics'][0][3] == pytest.approx(-0.005 * camera['metersPerDepthUnit'], rel=0.01)
    people = record['people']
    assert people['model'] == BODIES[2] and len(people['keypointNames']) == 70
    (person,) = people['tracks']
    assert person['id'] == 7 and person['color'] == '#db2b1f' and len(person['frames']) == FRAMES
    first = person['frames'][0]
    assert first['depthCorrection'] == pytest.approx(1.0, abs=0.02) and first['cameraTranslation'] == [0.0, 0.9, 3.0]
    assert first['worldRoot'] == pytest.approx([0.0, 0.9, 3.0], abs=0.06)
    assert len(first['bodyPose']) == 133 and len(first['keypoints3d']) == 70 and len(first['skeletonScale']) == 28


def test_blockout_without_people_renders_the_scene_and_skips_body_reconstruction(project, tmp_path):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1, size=f'{WIDTH}x{HEIGHT}'))
    log = []
    task = run(store, configure_blockout(store), httpx.MockTransport(services(log, people=False)), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'succeeded', task['error']
    assert [path for path, _ in log] == ['/v1/videos/segmentations', '/v1/videos/depth']
    record = json.loads(output_bytes(store, project_id, task, 1))
    assert record['camera']['unit'] == 'depth_model_unit' and record['people']['tracks'] == []
    pixel = frame_of(output_bytes(store, project_id, task, 0), tmp_path, 3).getpixel((48, 40))
    assert max(pixel) - min(pixel) < 16


def test_blockout_of_a_clip_with_no_people_and_no_confident_depth_is_the_background_alone(project, tmp_path):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1, size=f'{WIDTH}x{HEIGHT}'))
    task = run(store, configure_blockout(store), httpx.MockTransport(services([], people=False, confidence=1.0)), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'succeeded', task['error']
    data = output_bytes(store, project_id, task, 0)
    assert video_facts(data, tmp_path) == (WIDTH, HEIGHT, '24/1', FRAMES, False)
    assert all(abs(value - 238) < 6 for value in frame_of(data, tmp_path, 12).getpixel((48, 32)))
    assert json.loads(output_bytes(store, project_id, task, 1))['scene']['triangles'] == 0


@pytest.mark.parametrize(('seconds', 'rate', 'code'), [(31, 24, 'tool_blockout_duration'), (30, 72, 'tool_blockout_frames')])
def test_blockout_refuses_long_clips_before_any_model_call(project, seconds, rate, code):
    store, project_id, session = project
    clip = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc=size=32x24:rate={rate}', '-t', str(seconds),
                           '-pix_fmt', 'yuv420p', '-f', 'mp4', '-movflags', 'frag_keyframe+empty_moov', 'pipe:1'],
                          capture_output=True, check=True).stdout
    source = upload(store, project_id, session, 'long.mp4', clip)
    log = []
    task = run(store, configure_blockout(store), httpx.MockTransport(services(log)), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'failed' and task['errorDetails']['code'] == code
    assert log == [] and task['modelCalls'] == []


def test_blockout_puts_a_variable_frame_rate_source_on_a_constant_timeline_and_records_that_it_was_resampled(project, tmp_path):
    store, project_id, session = project
    path = tmp_path / 'variable.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc2=size={WIDTH}x{HEIGHT}:rate=12:duration=2',
                    '-vf', "select='lt(n,3)+eq(n,9)+eq(n,14)+eq(n,23)'", processing._frame_sync_option(), 'passthrough',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True, capture_output=True)
    source = upload(store, project_id, session, 'variable.mp4', path.read_bytes())
    task = run(store, configure_blockout(store), httpx.MockTransport(services([])), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'succeeded', task['error']
    assert video_facts(output_bytes(store, project_id, task, 0), tmp_path) == (WIDTH, HEIGHT, '12/1', FRAMES, False)
    record = json.loads(output_bytes(store, project_id, task, 1))
    assert (record['frames'], record['fps']) == (FRAMES, 12.0)
    timeline = record['timeline']
    assert (timeline['sourceFrames'], timeline['resampled']) == (6, True)
    assert timeline['sourceFrameOf'] == [0, 1, 2, 2, 2, 2, 2, 2, 2, 3, 3, 3, 3, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4, 5]


def test_blockout_records_a_resampled_timeline_when_the_frame_count_is_unchanged_but_the_gaps_are_not(project, tmp_path):
    store, project_id, session = project
    path = tmp_path / 'uneven.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc2=size={WIDTH}x{HEIGHT}:rate=24:duration=1',
                    '-vf', "settb=1/2400,setpts='N/24/TB+eq(N\\,12)*0.7/24/TB'", processing._frame_sync_option(), 'passthrough',
                    '-c:v', 'libx264', '-bf', '0', '-pix_fmt', 'yuv420p', str(path)], check=True, capture_output=True)
    assert processing.frame_count(path) == FRAMES
    source = upload(store, project_id, session, 'uneven.mp4', path.read_bytes())
    task = run(store, configure_blockout(store), httpx.MockTransport(services([])), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'succeeded', task['error']
    record = json.loads(output_bytes(store, project_id, task, 1))
    timeline = record['timeline']
    assert (record['frames'], record['fps'], timeline['sourceFrames'], timeline['resampled']) == (FRAMES, 24.0, FRAMES, True)
    shown = timeline['sourceFrameOf']
    assert len(shown) == FRAMES and shown != list(range(FRAMES)) and shown == sorted(shown)
    assert shown.count(11) == 2 and 12 not in shown


@pytest.mark.parametrize(('rate', 'shown', 'name', 'container'), [
    pytest.param(rate, shown, name, container, id=f'{label}-{rate}-{shown}',
                 marks=pytest.mark.ready if rate == ready_rate else pytest.mark.nightly)
    for label, name, container, ready_rate in [
        ('matroska', 'clip.mkv', ['-c:v', 'libx264', '-pix_fmt', 'yuv420p'], '24'),
        ('mp4-milliseconds', 'clip.mp4', ['-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-video_track_timescale', '1000'], '30000/1001'),
        ('webm', 'clip.webm', ['-c:v', 'libvpx', '-b:v', '200k'], '60'),
    ]
    for rate, shown in [('24', '24/1'), ('30000/1001', '30000/1001'), ('60', '60/1')]
])
def test_blockout_keeps_a_constant_rate_clip_with_millisecond_timestamps_frame_for_frame(project, tmp_path, rate, shown, name, container):
    store, project_id, session = project
    path = tmp_path / name
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc2=size={WIDTH}x{HEIGHT}:rate={rate}', '-frames:v', str(FRAMES),
                    *container, str(path)], check=True, capture_output=True)
    source = upload(store, project_id, session, name, path.read_bytes())
    task = run(store, configure_blockout(store), httpx.MockTransport(services([])), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'succeeded', task['error']
    assert video_facts(output_bytes(store, project_id, task, 0), tmp_path)[2:4] == (shown, FRAMES)
    record = json.loads(output_bytes(store, project_id, task, 1))
    assert (record['frames'], record['timeline']['resampled']) == (FRAMES, False)


@pytest.mark.parametrize(('step', 'digits', 'probed', 'rate'), [
    (1001 / 30000, 9, 30.0, 30000 / 1001), (1 / 30, 9, 30000 / 1001, 30.0), (1 / 24, 3, 24.0, 24.0),
], ids=['ntsc-labelled-30', '30-labelled-ntsc', '24-in-milliseconds'])
def test_a_regular_source_takes_the_rate_its_timestamps_fit_best_whatever_the_container_says(step, digits, probed, rate):
    times = [round(index * step, digits) for index in range(124)]
    assert processing.nominal_rate(times, probed) == (rate, True)


@pytest.mark.parametrize('jitter', [0.008, 0.010])
def test_a_jittered_source_keeps_the_rate_its_container_states_when_no_other_fits_clearly_better(jitter):
    times = [index / 30 + jitter * math.sin(index * 2.4 + 1) for index in range(124)]
    assert processing.nominal_rate(times, 30.0) == (30.0, True)


@pytest.mark.parametrize('rate', ['24', '30000/1001'])
def test_a_regular_source_is_retimed_with_every_frame(tmp_path, rate):
    path = tmp_path / 'long.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc2=size={WIDTH}x{HEIGHT}:rate={rate}', '-frames:v', '124',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True, capture_output=True)
    fps, regular = processing.nominal_rate(processing.frame_times(path), processing.video_info(path)['fps'])
    out = processing.constant_rate_picture(path, tmp_path / 'out.mp4', width=WIDTH, height=HEIGHT, fps=fps, regular=regular)
    assert regular and processing.frame_count(out) == 124


@pytest.mark.parametrize(('rate', 'jitter', 'phase'), [
    pytest.param(30, 0.005, 0, id='30-5ms', marks=pytest.mark.nightly),
    pytest.param(30, 0.012, 0, id='30-12ms', marks=pytest.mark.ready),
    pytest.param(30, 0.012, 1, id='30-12ms-first-frame-off', marks=pytest.mark.nightly),
    pytest.param(60, 0.005, 1, id='60-5ms-first-frame-off', marks=pytest.mark.ready),
])
def test_blockout_keeps_every_frame_of_a_constant_rate_clip_with_jittered_timestamps(project, tmp_path, rate, jitter, phase):
    store, project_id, session = project
    path = tmp_path / 'jittered.mkv'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc2=size={WIDTH}x{HEIGHT}:rate={rate}', '-frames:v', str(FRAMES),
                    '-vf', f"settb=1/1000,setpts='(N/{rate}+{jitter}*sin(N*2.4+{phase}))/TB'", processing._frame_sync_option(), 'passthrough',
                    '-c:v', 'libx264', '-bf', '0', '-pix_fmt', 'yuv420p', str(path)], check=True, capture_output=True)
    source = upload(store, project_id, session, 'jittered.mkv', path.read_bytes())
    task = run(store, configure_blockout(store), httpx.MockTransport(services([])), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'succeeded', task['error']
    record = json.loads(output_bytes(store, project_id, task, 1))
    assert (record['frames'], record['fps'], record['timeline']['resampled']) == (FRAMES, rate, False)


@pytest.mark.parametrize(('last', 'refused'), [(2047, False), (2048, True)], ids=['2048-frames', '2049-frames'])
def test_blockout_bounds_the_frames_it_sends_when_the_container_understates_its_length(project, tmp_path, monkeypatch, last, refused):
    store, project_id, session = project
    path = tmp_path / 'variable.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'color=c=gray:size=32x24:rate=100:duration={(last + 1) / 100}',
                    '-vf', f"select='lt(n,8)+eq(n,{last})'", processing._frame_sync_option(), 'passthrough',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True, capture_output=True)
    source = upload(store, project_id, session, 'variable.mp4', path.read_bytes())
    stated = processing.video_info
    monkeypatch.setattr(processing, 'video_info', lambda clip: {**stated(clip), 'duration': 10.0})
    requests = []

    def server(request):
        clip = tmp_path / 'sent.mp4'
        clip.write_bytes(fields_of(request)['video'])
        requests.append((request.url.path, processing.frame_count(clip)))
        return httpx.Response(500)

    task = run(store, configure_blockout(store), httpx.MockTransport(server), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'failed' and task['outputs'] == []
    if refused:
        assert task['errorDetails']['code'] == 'tool_blockout_frames' and requests == []
    else:
        assert requests == [('/v1/videos/segmentations', 2048)]


def test_blockout_fails_on_a_camera_answer_for_frames_the_clip_does_not_have(project):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1, size=f'{WIDTH}x{HEIGHT}'))
    log = []
    task = run(store, configure_blockout(store), httpx.MockTransport(services(log, overrun=True)), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'failed' and task['errorDetails']['code'] != 'tool_blockout_misaligned'
    assert [call['capability'] for call in task['modelCalls']] == ['video.matting', 'video.camera']
    assert [path for path, _ in log] == ['/v1/videos/segmentations', '/v1/videos/depth']


def test_blockout_refuses_tracks_that_do_not_cover_every_frame_of_the_clip(project):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1, size=f'{WIDTH}x{HEIGHT}'))
    log = []
    task = run(store, configure_blockout(store), httpx.MockTransport(services(log, tracked=FRAMES - 1)), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'failed' and task['errorDetails']['code'] == 'tool_blockout_misaligned'
    assert [path for path, _ in log] == ['/v1/videos/segmentations']


@pytest.mark.ready
def test_blockout_refuses_more_person_frames_than_it_holds_before_the_camera_call(project, monkeypatch):
    store, project_id, session = project
    monkeypatch.setattr('opendirector.application.media_tools.tool_video_recipes.BLOCKOUT_MAX_PEOPLE_FRAMES', FRAMES - 1)
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1, size=f'{WIDTH}x{HEIGHT}'))
    log = []
    task = run(store, configure_blockout(store), httpx.MockTransport(services(log)), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'failed' and task['errorDetails']['code'] == 'tool_blockout_people'
    assert [path for path, _ in log] == ['/v1/videos/segmentations']


def maps_archive(depth=(2, HEIGHT, WIDTH), conf=(2, HEIGHT, WIDTH)):
    archive = io.BytesIO()
    np.savez(archive, depth=np.ones(depth, dtype=np.float16), conf=np.ones(conf, dtype=np.float16))
    return archive.getvalue()


def camera_answer(**changes):
    intrinsics = [[[100.0, 0, 48], [0, 100.0, 32], [0, 0, 1]]] * 2
    extrinsics = [[[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]]] * 2
    value = {'model': DA3[2], 'width': WIDTH, 'height': HEIGHT, 'num_frames': 2, 'frame_indices': [0, 2], 'inverse': False,
             'metric': False, 'depth': base64.b64encode(maps_archive()).decode(),
             'cameras': {'convention': 'opencv_world_to_camera', 'intrinsics': intrinsics, 'extrinsics': extrinsics}}
    for key, item in changes.items():
        if key in {'convention', 'intrinsics', 'extrinsics'}:
            value['cameras'][key] = item
        else:
            value[key] = item
    return value


def call_camera(answer, frames=3):
    config = {'kind': 'video', 'url': DA3[1], 'modelId': DA3[2], 'protocol': 'vllm_omni_depth', 'connectionType': 'self_hosted'}
    adapter = VllmOmniCamera(httpx.MockTransport(lambda request: httpx.Response(200, json=answer)))
    return asyncio.run(adapter.camera(config, CameraRequest(video=b'clip', frames=frames)))


def test_camera_adapter_reads_cameras_and_maps():
    track = call_camera(camera_answer())
    assert track.frame_indices == (0, 2) and track.maps == maps_archive() and track.model == DA3[2]
    assert track.intrinsics[1][0][0] == 100.0 and track.extrinsics[0][2] == (0.0, 0.0, 1.0, 0.0)


@pytest.mark.parametrize('changes', [
    {'inverse': True},
    {'convention': 'opengl_camera_to_world'},
    {'intrinsics': [[[100.0, 0], [0, 100.0], [0, 0]]] * 2},
    {'extrinsics': [[[1, 0, 0], [0, 1, 0], [0, 0, 1]]] * 2},
    {'frame_indices': [2, 0]},
    {'num_frames': 3},
    {'cameras': None},
    {'frame_indices': [0, 3]},
    {'depth': base64.b64encode(maps_archive(conf=(2, HEIGHT, WIDTH - 2))).decode()},
    {'depth': base64.b64encode(maps_archive(depth=(3, HEIGHT, WIDTH))).decode()},
    {'depth': base64.b64encode(b'not an archive').decode()},
])
def test_camera_adapter_rejects_answers_that_are_not_opencv_cameras_for_each_map(changes):
    with pytest.raises(GenerationError):
        call_camera(camera_answer(**changes))


@pytest.mark.parametrize('matrix', [
    [[0.0, 0, 48], [0, 100.0, 32], [0, 0, 1]],
    [[100.0, 0, 48], [0, -100.0, 32], [0, 0, 1]],
    [[float('nan'), 0, 48], [0, 100.0, 32], [0, 0, 1]],
    [[float('inf'), 0, 48], [0, 100.0, 32], [0, 0, 1]],
])
def test_camera_adapter_refuses_focal_lengths_that_are_not_finite_and_positive(matrix):
    with pytest.raises(GenerationError):
        call_camera(camera_answer(intrinsics=[matrix] * 2))


@pytest.mark.parametrize('changes', [
    {'extrinsics': [[[1, 0, 0, float('nan')], [0, 1, 0, 0], [0, 0, 1, 0]]] * 2},
    {'extrinsics': [[[1, 0, 0, 0], [0, float('inf'), 0, 0], [0, 0, 1, 0]]] * 2},
    {'intrinsics': [[[100.0, 0, float('nan')], [0, 100.0, 32], [0, 0, 1]]] * 2},
])
def test_camera_adapter_refuses_any_value_that_is_not_finite(changes):
    with pytest.raises(GenerationError):
        call_camera(camera_answer(**changes))


@pytest.mark.parametrize('size', [(505, 211), (291, 505), (0, 211)])
def test_camera_adapter_refuses_maps_outside_the_requested_edge(size):
    width, height = size
    answer = camera_answer(width=width, height=height,
                           depth=base64.b64encode(maps_archive((2, height, width), (2, height, width))).decode())
    with pytest.raises(GenerationError):
        call_camera(answer)


def test_camera_adapter_accepts_maps_at_the_requested_edge():
    answer = camera_answer(width=504, height=211, depth=base64.b64encode(maps_archive((2, 211, 504), (2, 211, 504))).decode())
    assert (call_camera(answer).width, call_camera(answer).height) == (504, 211)


def test_camera_adapter_refuses_more_frames_than_the_clip_has():
    with pytest.raises(GenerationError):
        call_camera(camera_answer(), frames=2)


def body_tracks(frames, people):
    counts = (0, 4)
    return Tracks(2, 2, 24.0, tuple(tuple(counts for _ in range(people if index in frames else 0)) for index in range(max(frames) + 2)),
                  tuple(tuple(range(people if index in frames else 0)) for index in range(max(frames) + 2)),
                  tuple(tuple((0.0, 0.0, 1.0, 1.0) for _ in range(people if index in frames else 0)) for index in range(max(frames) + 2)))


def body_record(identity):
    return {'id': identity, 'box': [0.0, 0.0, 1.0, 1.0], 'camera_translation': [0, 0, 3], 'global_rotation': [0.0, 0.0, 0.0],
            'body_pose': [0.0] * 133, 'hand_pose': [0.0] * 108, 'shape': [0.0] * 45, 'scale': [0.0] * 28,
            'keypoints_3d': [[0.0, 0.0, 0.0]] * 70}


def bodies_server(log, *, drop=0, mutate=None, rows_of=None, vertices=(2, 3)):
    def handle(request):
        fields = fields_of(request)
        listed = json.loads(fields['frames'])
        log.append((listed, json.loads(fields['intrinsics'])))
        frames = [{'frame_index': frame['frame_index'], 'bodies': [body_record(item['id']) for item in frame['instances']]}
                  for frame in listed]
        if drop:
            frames[-1]['bodies'] = frames[-1]['bodies'][:-drop]
        if mutate:
            mutate(frames)
        rows = [(frame['frame_index'], body['id']) for frame in frames for body in frame['bodies']]
        rows = rows_of(rows) if rows_of else rows
        archive = io.BytesIO()
        np.savez(archive, vertices=np.zeros((len(rows), *vertices), dtype=np.float16), faces=np.zeros((1, 3), dtype=np.int32),
                 frame_index=np.array([row[0] for row in rows], dtype=np.int32), id=np.array([row[1] for row in rows], dtype=np.int32))
        return httpx.Response(200, json={'model': BODIES[2], 'keypoint_names': ['nose'], 'frames': frames,
                                         'vertices': base64.b64encode(archive.getvalue()).decode()})
    return handle


def call_bodies(tracks, server):
    config = {'kind': 'video', 'url': BODIES[1], 'modelId': BODIES[2], 'protocol': 'vllm_omni_bodies', 'connectionType': 'self_hosted'}
    intrinsics = tuple(((float(index), 0.0, 1.0), (0.0, 1.0, 1.0), (0.0, 0.0, 1.0)) for index in range(len(tracks.frames)))
    adapter = VllmOmniBodies(httpx.MockTransport(server))
    return asyncio.run(adapter.bodies(config, BodyRequest(video=b'clip', tracks=tracks, intrinsics=intrinsics)))


def test_body_adapter_sends_the_frames_it_is_given_in_one_request_with_their_intrinsics():
    log = []
    capture = call_bodies(body_tracks({0, 1, 2, 4, 5, 6}, 200), bodies_server(log))
    assert [[frame['frame_index'] for frame in listed] for listed, _ in log] == [[0, 1, 2, 4, 5, 6]]
    assert [sorted(matrices) for _, matrices in log] == [['0', '1', '2', '4', '5', '6']]
    assert log[0][1]['4'][0][0] == 4.0
    assert len(capture.bodies) == 1200 and len(capture.meshes) == 1
    assert {(body['frame_index'], body['id']) for body in capture.bodies} == {(frame, person) for frame in (0, 1, 2, 4, 5, 6)
                                                                             for person in range(200)}


def test_body_adapter_refuses_an_answer_missing_a_body():
    with pytest.raises(GenerationError):
        call_bodies(body_tracks({0, 1}, 3), bodies_server([], drop=1))


def renamed(frames):
    frames[0]['bodies'][0]['id'] = 99


def doubled(frames):
    frames[0]['bodies'][1]['id'] = frames[0]['bodies'][0]['id']


def without(key):
    def change(frames):
        del frames[0]['bodies'][0][key]
    return change


def replaced(key, value):
    def change(frames):
        frames[0]['bodies'][0][key] = value
    return change


@pytest.mark.parametrize('server', [
    {'mutate': renamed},
    {'mutate': doubled},
    *({'mutate': without(key)} for key in ('box', 'camera_translation', 'global_rotation', 'body_pose', 'hand_pose', 'shape',
                                            'scale', 'keypoints_3d')),
    {'mutate': replaced('camera_translation', [0, 3])},
    {'mutate': replaced('box', [0.0, 0.0, 'wide', 1.0])},
    {'mutate': replaced('keypoints_3d', [[0.0, 0.0]] * 70)},
    {'mutate': replaced('camera_translation', [0.0, float('nan'), 3.0])},
    {'rows_of': lambda rows: rows[:-1]},
    {'rows_of': lambda rows: [(rows[0][0], 99), *rows[1:]]},
    {'vertices': (2,)},
    {'vertices': (2, 2)},
])
def test_body_adapter_refuses_answers_that_do_not_hold_every_requested_body_and_mesh(server):
    with pytest.raises(GenerationError):
        call_bodies(body_tracks({0, 1}, 3), bodies_server([], **server))


def crowd_services(log, frames, *, people=4, vertices=18439):
    width, height, focal = 8 * people, 24, 40.0
    masks = []
    for person in range(people):
        mask = np.zeros((height, width), dtype=bool)
        mask[2:22, person * 8 + 1:person * 8 + 7] = True
        masks.append(mask)

    def handle(request):
        fields = fields_of(request)
        log.append(request.url.path)
        if request.url.path == '/v1/videos/segmentations':
            instances = [{'id': person, 'score': 0.9, 'box': [person * 8 + 1, 2, person * 8 + 6, 21],
                          'mask': {'size': [height, width], 'counts': rle(mask)}} for person, mask in enumerate(masks)]
            return httpx.Response(200, json={'width': width, 'height': height, 'num_frames': frames, 'fps': 24.0, 'objects': [],
                                             'frames': [{'frame_index': index, 'instances': instances} for index in range(frames)]})
        if request.url.path == '/v1/videos/depth':
            indices = list(range(0, frames, -(-frames // 128)))
            depth = np.full((len(indices), height, width), 4.0, dtype=np.float16)
            depth[:, np.any(masks, axis=0)] = 1.4
            archive = io.BytesIO()
            np.savez(archive, depth=depth, conf=np.full_like(depth, 3.0))
            return httpx.Response(200, json={
                'model': DA3[2], 'width': width, 'height': height, 'num_frames': len(indices), 'frame_indices': indices,
                'metric': False, 'inverse': False, 'depth': base64.b64encode(archive.getvalue()).decode(),
                'cameras': {'convention': 'opencv_world_to_camera', 'intrinsics': [[[focal, 0, width / 2], [0, focal, 12], [0, 0, 1]]] * len(indices),
                            'extrinsics': [[[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]]] * len(indices)}})
        gc.collect()
        listed = json.loads(fields['frames'])
        corners, faces = box_mesh()
        mesh = np.zeros((vertices, 3), dtype=np.float16)
        mesh[:8] = corners * np.float16(0.5)
        rows, answer = [], []
        for frame in listed:
            bodies = []
            for item in frame['instances']:
                rows.append((frame['frame_index'], item['id']))
                bodies.append({'id': item['id'], 'box': item['box'], 'camera_translation': [((item['id'] * 8 + 4) - width / 2) / focal * 3.0, 0.45, 3.0],
                               'keypoints_3d': [[0.0, -0.45, 0.0]] * 70, 'global_rotation': [0.0] * 3, 'body_pose': [0.0] * 133,
                               'hand_pose': [0.0] * 108, 'shape': [0.0] * 45, 'scale': [0.0] * 28})
            answer.append({'frame_index': frame['frame_index'], 'bodies': bodies})
        archive = io.BytesIO()
        np.savez(archive, vertices=np.broadcast_to(mesh, (len(rows), vertices, 3)), faces=faces,
                 frame_index=np.array([row[0] for row in rows], dtype=np.int32), id=np.array([row[1] for row in rows], dtype=np.int32))
        return httpx.Response(200, json={'model': BODIES[2], 'keypoint_names': [f'k{index}' for index in range(70)], 'frames': answer,
                                         'vertices': base64.b64encode(archive.getvalue()).decode()})
    return handle


def crowd_clip(frames, *, people=4, rate=24):
    return subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc=size={8 * people}x24:rate={rate}', '-frames:v', str(frames),
                           '-pix_fmt', 'yuv420p', '-f', 'mp4', '-movflags', 'frag_keyframe+empty_moov', 'pipe:1'],
                          capture_output=True, check=True).stdout


@pytest.mark.nightly
def test_blockout_memory_is_bounded_by_the_person_frame_cap(project):
    store, project_id, session = project
    configs = configure_blockout(store)
    peaks, cases = {}, {'short': (4, 120, 24, 2 + 2), 'cap': (8, 1020, 34, 4 + 32)}
    for name, (people, frames, rate, requests) in cases.items():
        source = upload(store, project_id, session, f'crowd-{name}.mp4', crowd_clip(frames, people=people, rate=rate))
        log = []
        tracemalloc.start()
        try:
            task = run(store, configs, httpx.MockTransport(crowd_services(log, frames, people=people)), project_id, session,
                       {'tool': 'video-blockout', 'sourceAssetIds': [source]})
            peaks[name] = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert task['status'] == 'succeeded', task['error']
        record = json.loads(output_bytes(store, project_id, task, 1))
        assert [len(track['frames']) for track in record['people']['tracks']] == [frames] * people
        assert log.count('/v1/videos/bodies') == requests
    assert 8 * 1020 <= BLOCKOUT_MAX_PEOPLE_FRAMES
    assert peaks['cap'] < 320 * 1024 * 1024
    assert (peaks['cap'] - peaks['short']) / (8 * 1020 - 4 * 120) < 16 * 1024


def test_blockout_runs_through_the_agent_tools_and_publishes_its_outputs(project, tmp_path):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1, size=f'{WIDTH}x{HEIGHT}'))
    log = []

    async def go():
        service = ToolTasks(store.local, configure_blockout(store), CreationToolAssets(store),
                            transport=httpx.MockTransport(services(log)), poll_interval=0, projects=store)
        agent = AgentTools(store, SimpleNamespace(tool_tasks=service), service.configs)

        async def call(name, arguments):
            return await agent.execute(UUID(project_id), uuid4(), session, str(uuid4()), name, arguments, [], None)
        try:
            task_id = str(uuid4())
            first = await call('video_blockout', dict(taskId=task_id, sourceAssetId=source))
            assert first['tool'] == 'video-blockout' and first['status'] in {'queued', 'running'}
            await asyncio.gather(*service.jobs.values())
            done = await call('blockout_task', dict(taskId=task_id, action='get'))
            assert done['status'] == 'succeeded', done['error']
            assert [output['kind'] for output in done['outputs']] == ['video', 'file']
            replay = await call('video_blockout', dict(taskId=task_id, sourceAssetId=source))
            assert replay['outputs'] == done['outputs'] and len(service.list(project_id)) == 1
            placed = await call('blockout_task', dict(taskId=task_id, action='publish'))
            assert placed['placement'] == 'placed'
            items = {str(item.id) for item in store.snapshot(project_id).canvasItems}
            assert {output['canvasItemId'] for output in placed['outputs']} <= items
            with pytest.raises(ProjectError):
                await call('compression_task', dict(taskId=task_id, action='get'))
            other = str(uuid4())
            await call('video_compress', dict(taskId=other, sourceAssetId=source, preset='preview'))
            await asyncio.gather(*service.jobs.values())
            with pytest.raises(ProjectError):
                await call('blockout_task', dict(taskId=other, action='publish'))
        finally:
            await service.close()
    asyncio.run(go())
    assert [path for path, _ in log] == ['/v1/videos/segmentations', '/v1/videos/depth', '/v1/videos/bodies', '/v1/videos/bodies']


def test_blockout_cancels_through_the_agent_task_tool(project):
    store, project_id, session = project
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1, size=f'{WIDTH}x{HEIGHT}'))
    log, answer = [], services([])

    async def go():
        held = asyncio.Event()

        async def handle(request):
            log.append(request.url.path)
            if request.url.path == '/v1/videos/depth':
                held.set()
                await asyncio.sleep(60)
            return answer(request)
        service = ToolTasks(store.local, configure_blockout(store), CreationToolAssets(store),
                            transport=httpx.MockTransport(handle), poll_interval=0, projects=store)
        agent = AgentTools(store, SimpleNamespace(tool_tasks=service), service.configs)

        async def call(name, arguments):
            return await agent.execute(UUID(project_id), uuid4(), session, str(uuid4()), name, arguments, [], None)
        try:
            task_id = str(uuid4())
            await call('video_blockout', dict(taskId=task_id, sourceAssetId=source))
            await asyncio.wait_for(held.wait(), 30)
            requested = await call('blockout_task', dict(taskId=task_id, action='cancel'))
            assert requested['cancelRequested'] is True
            await asyncio.wait_for(asyncio.gather(*service.controls.values(), return_exceptions=True), 30)
            final = await call('blockout_task', dict(taskId=task_id, action='get'))
            assert final['status'] == 'cancelled' and final['outputs'] == []
        finally:
            await service.close()
    asyncio.run(go())
    assert log == ['/v1/videos/segmentations', '/v1/videos/depth']


def test_blockout_of_a_source_above_the_working_size_keeps_the_source_size_and_lays_out_at_the_working_size(
        project, tmp_path, monkeypatch):
    store, project_id, session = project
    monkeypatch.setattr('opendirector.application.media_tools.tool_video_recipes.BLOCKOUT_SHORT_EDGE', HEIGHT)
    source = upload(store, project_id, session, 'clip.mp4', sound_mp4(1, size=f'{WIDTH * 2}x{HEIGHT * 2}'))
    log = []
    task = run(store, configure_blockout(store), httpx.MockTransport(services(log)), project_id, session,
               {'tool': 'video-blockout', 'sourceAssetIds': [source]})
    assert task['status'] == 'succeeded', task['error']
    assert video_facts(output_bytes(store, project_id, task, 0), tmp_path) == (WIDTH * 2, HEIGHT * 2, '24/1', FRAMES, False)
    record = json.loads(output_bytes(store, project_id, task, 1))
    assert (record['width'], record['height']) == (WIDTH, HEIGHT)
    assert json.loads(log[3][1]['frames'])[0]['instances'][0]['mask']['size'] == [HEIGHT, WIDTH]
