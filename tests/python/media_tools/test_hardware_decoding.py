import json
import logging
import re
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from opendirector.domain.projects import ProjectError
from opendirector.media import processing as media

pytestmark = pytest.mark.cpu


def graph(pixel_format):
    return f'[graph 0 input from stream 0:0 @ 0x4] [verbose] w:64 h:48 pixfmt:{pixel_format} tb:1/30 fr:30/1 sar:1/1\n'


CONFIRMED = '[h264 @ 0x1] Reinit context to 64x48, pix_fmt: videotoolbox_vld\n' + graph('nv12')
FELL_BACK = ('[h264 @ 0x1] [error] VideoToolbox malfunction.\n'
             '[h264 @ 0x1] [error] Failed setup for format videotoolbox_vld: hwaccel initialisation returned error.\n' + graph('yuv420p'))


def stats(errors=0):
    return f'[in#0 @ 0x2]   Input stream #0:0 (video): 3 packets read (9 bytes); 3 frames decoded; {errors} decode errors;\n'


class FakeFFmpeg:
    def __init__(self, *outcomes, codec=('h264', 'yuv420p'), methods='videotoolbox', streams=None, probe_fails=0):
        self.outcomes, self.methods, self.probe_fails = list(outcomes), methods, probe_fails
        self.streams = streams if streams is not None else [{'codec_name': codec[0], 'pix_fmt': codec[1], 'disposition': {'attached_pic': 0}}]
        self.decodes, self.timeouts = [], []

    def __call__(self, arguments, *, capture_output, timeout):
        if arguments[0] == 'ffprobe':
            return self.done(json.dumps({'streams': self.streams}))
        if '-version' in arguments and self.probe_fails:
            self.probe_fails -= 1
            raise subprocess.TimeoutExpired(arguments, timeout)
        if '-version' in arguments:
            return self.done('ffmpeg version test-build\n')
        if '-hwaccels' in arguments:
            return self.done(f'Hardware acceleration methods:\n{self.methods}\n')
        if '-h' in arguments:
            return self.done('-fps_mode  set framerate mode\n')
        self.decodes.append(arguments)
        self.timeouts.append(timeout)
        returncode, written, log = self.outcomes.pop(0) if '-hwaccel' in arguments else (0, 3, '')
        out = Path(arguments[-1]).parent
        for index in range(1, written + 1):
            (out / f'{index:05d}.png').write_bytes(b'hardware' if '-hwaccel' in arguments else b'software')
        if returncode == 'timeout':
            raise subprocess.TimeoutExpired(arguments, timeout)
        return subprocess.CompletedProcess(arguments, returncode, b'', log.encode())

    @staticmethod
    def done(stdout):
        return subprocess.CompletedProcess([], 0, stdout.encode(), b'')


@pytest.fixture
def fake(monkeypatch):
    def install(*outcomes, host=True, **options):
        ffmpeg = FakeFFmpeg(*outcomes, **options)
        monkeypatch.setenv(media.HWACCEL_SETTING, 'auto')
        monkeypatch.setattr(media.subprocess, 'run', ffmpeg)
        monkeypatch.setattr(media.shutil, 'which', lambda name: f'/fake/{name}')
        monkeypatch.setattr(media, '_apple_silicon', lambda: host)
        return ffmpeg
    media._FFMPEG_BUILDS.clear()
    media._FRAME_SYNC.clear()
    yield install
    media._FFMPEG_BUILDS.clear()
    media._FRAME_SYNC.clear()


def hardware(ffmpeg):
    return ['-hwaccel' in arguments for arguments in ffmpeg.decodes]


def contents(folder):
    return sorted((path.name, path.read_bytes()) for path in folder.iterdir())


def test_confirmed_hardware_frames_move_into_place_and_are_logged(fake, tmp_path, caplog):
    ffmpeg = fake((0, 3, CONFIRMED + stats()))
    with caplog.at_level(logging.INFO, logger=media.__name__):
        frames = media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert hardware(ffmpeg) == [True]
    assert [path.name for path in frames] == ['00001.png', '00002.png', '00003.png']
    assert contents(tmp_path / 'frames') == [(f'{index:05d}.png', b'hardware') for index in (1, 2, 3)]
    command = ffmpeg.decodes[0]
    assert command[command.index('-hwaccel') + 1] == 'videotoolbox' and command.index('-hwaccel') < command.index('-i')
    assert command[command.index('-vf') + 1] == 'format=yuv420p,format=rgb24'
    assert 'ffmpeg=/fake/ffmpeg (ffmpeg version test-build) requested=videotoolbox confirmed=videotoolbox' in caplog.text


def test_ffmpeg_internal_fallback_with_a_clean_exit_is_used_once(fake, tmp_path, caplog):
    ffmpeg = fake((0, 3, FELL_BACK + stats()))
    with caplog.at_level(logging.INFO, logger=media.__name__):
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames', gray=True)
    assert hardware(ffmpeg) == [True]
    assert ffmpeg.decodes[0][ffmpeg.decodes[0].index('-vf') + 1] == 'format=yuv420p,format=gray'
    assert 'confirmed=software reason=ffmpeg-fallback' in caplog.text


def test_unconfirmed_backend_is_logged_as_unknown(fake, tmp_path, caplog):
    fake((0, 3, graph('nv12') + stats()))
    with caplog.at_level(logging.INFO, logger=media.__name__):
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert 'requested=videotoolbox confirmed=unknown' in caplog.text


@pytest.mark.parametrize('outcome, reason', [
    ((1, 5, '[h264 @ 0x1] [error] hardware accelerator failed to decode picture\n[fatal] Conversion failed!\n'), 'hardware-failure'),
    ((1, 5, '[fatal] Device creation failed: -12.\n'), 'hardware-failure'),
    ((0, 5, CONFIRMED + stats(errors=4)), 'decode-errors'),
    ((0, 2, CONFIRMED + '[h264 @ 0x1] [error] corrupted macroblock 3 4 (total_coeff=-1)\n'), 'decode-errors'),
    ((0, 3, FELL_BACK), 'decode-errors'),
    ((0, 5, CONFIRMED + graph('nv24') + stats()), 'input-format'),
    ((0, 5, '[h264 @ 0x1] Reinit context to 64x48, pix_fmt: videotoolbox_vld\n' + stats()), 'input-format'),
    ((0, 5, '[in#0 @ 0x2] [info]     comment         : Input stream #0:0 (video): 3 packets read (9 bytes); '
          '3 frames decoded; 0 decode errors;\n' + CONFIRMED + stats(errors=4)), 'decode-errors'),
])
def test_a_recognised_hardware_failure_retries_software_once_without_partial_output(fake, tmp_path, caplog, outcome, reason):
    ffmpeg = fake(outcome)
    with caplog.at_level(logging.INFO, logger=media.__name__):
        frames = media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert hardware(ffmpeg) == [True, False]
    assert len(frames) == 3 and contents(tmp_path / 'frames') == [(f'{index:05d}.png', b'software') for index in (1, 2, 3)]
    assert ffmpeg.timeouts[1] <= ffmpeg.timeouts[0] <= 900
    assert f'confirmed=software reason={reason}' in caplog.text


def test_other_failures_keep_the_software_error_without_a_retry(fake, tmp_path):
    ffmpeg = fake((1, 1, '[in#0 @ 0x2] [error] Error opening input: Invalid data found when processing input\n'
                         '[fatal] Error opening input files: Invalid data found when processing input\n'))
    with pytest.raises(ProjectError) as error:
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert error.value.status == 422
    assert str(error.value) == '本地媒体处理失败：Error opening input files: Invalid data found when processing input'
    assert hardware(ffmpeg) == [True] and list((tmp_path / 'frames').iterdir()) == []


def test_an_output_error_naming_the_attempt_directory_is_not_a_hardware_failure(fake, tmp_path, monkeypatch):
    source = tmp_path / 'videotoolbox-hwaccel.mp4'
    ffmpeg = fake()
    def failing(arguments, **options):
        if '-hwaccel' in arguments:
            ffmpeg.decodes.append(arguments)
            out = Path(arguments[-1]).parent
            log = f'[fatal] Error opening input {source}\n[image2 @ 0x3] [error] Could not open file : {out}/00001.png\n'
            return subprocess.CompletedProcess(arguments, 1, b'', log.encode())
        return FakeFFmpeg.__call__(ffmpeg, arguments, **options)
    monkeypatch.setattr(media.subprocess, 'run', failing)
    with pytest.raises(ProjectError) as error:
        media.frames_of(source, tmp_path / 'frames')
    assert error.value.status == 422 and hardware(ffmpeg) == [True]
    assert str(error.value) == f"本地媒体处理失败：{f'Could not open file : {tmp_path / 'frames'}/00001.png'[:200]}"
    assert list((tmp_path / 'frames').iterdir()) == []


def test_a_failed_capability_probe_is_not_remembered(fake, tmp_path, caplog):
    ffmpeg = fake((0, 3, CONFIRMED + stats()), probe_fails=1)
    with caplog.at_level(logging.INFO, logger=media.__name__):
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'first')
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'second')
    assert 'confirmed=software reason=ffmpeg-probe' in caplog.text
    assert hardware(ffmpeg) == [False, True]


def test_a_hardware_timeout_keeps_the_timeout_and_removes_partial_output(fake, tmp_path):
    ffmpeg = fake(('timeout', 2, ''))
    with pytest.raises(ProjectError) as error:
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert error.value.status == 504
    assert hardware(ffmpeg) == [True] and list((tmp_path / 'frames').iterdir()) == []


def test_the_software_retry_shares_the_original_deadline(fake, tmp_path, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(media.time, 'monotonic', lambda: now[0])
    ffmpeg = fake((1, 0, '[fatal] Device creation failed: -12.\n'))
    def slow(arguments, **options):
        if '-hwaccel' in arguments:
            now[0] += 900.5
        return ffmpeg(arguments, **options)
    monkeypatch.setattr(media.subprocess, 'run', slow)
    with pytest.raises(ProjectError) as error:
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert error.value.status == 504 and hardware(ffmpeg) == [True]


@pytest.mark.parametrize('spent, outcomes, limits', [
    ({'-version': 10.0}, [], [10, 890]),
    ({'-version': 9.0, '-hwaccels': 9.0, 'ffprobe': 60.0}, [], [10, 10, 60, 822]),
    ({'-version': 9.0, '-hwaccels': 9.0, 'ffprobe': 1.0}, [(0, 3, CONFIRMED + stats())], [10, 10, 60, 881]),
])
def test_capability_and_stream_probes_spend_the_same_deadline(fake, tmp_path, monkeypatch, spent, outcomes, limits):
    now = [0.0]
    monkeypatch.setattr(media.time, 'monotonic', lambda: now[0])
    ffmpeg = fake(*outcomes)
    probes = []
    def slow(arguments, **options):
        step = next((key for key in spent if key in arguments), None)
        if step is not None:
            probes.append(options['timeout'])
            now[0] += spent[step]
            if spent[step] >= options['timeout']:
                raise subprocess.TimeoutExpired(arguments, options['timeout'])
        return ffmpeg(arguments, **options)
    monkeypatch.setattr(media.subprocess, 'run', slow)
    media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert probes + ffmpeg.timeouts == limits
    assert hardware(ffmpeg) == [bool(outcomes)]


def test_probes_that_exhaust_the_deadline_time_out_without_decoding(fake, tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(media.time, 'monotonic', lambda: now[0])
    ffmpeg = fake()
    def stalled(arguments, **options):
        if arguments[0] == 'ffprobe':
            now[0] += 900
            raise subprocess.TimeoutExpired(arguments, options['timeout'])
        return ffmpeg(arguments, **options)
    monkeypatch.setattr(media.subprocess, 'run', stalled)
    with pytest.raises(ProjectError) as error:
        media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert error.value.status == 504 and ffmpeg.decodes == []



def test_a_cold_frame_sync_probe_spends_the_same_deadline(fake, tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(media.time, 'monotonic', lambda: now[0])
    ffmpeg = fake()
    spent, limits = {'-version': 9.0, '-hwaccels': 9.0, 'ffprobe': 1.0, '-h': 5.0}, []
    def slow(arguments, **options):
        step = next(key for key in (*spent, None) if key is None or key in arguments)
        if step is not None:
            limits.append(options['timeout'])
            now[0] += spent[step]
            if spent[step] >= options['timeout']:
                raise subprocess.TimeoutExpired(arguments, options['timeout'])
        return ffmpeg(arguments, **options)
    monkeypatch.setattr(media.subprocess, 'run', slow)
    folder = tmp_path / 'frames'
    folder.mkdir()
    with pytest.raises(ProjectError) as error:
        media._decoded(tmp_path / 'in.mp4', folder, lambda decoder, out: ['ffmpeg', media._frame_sync_option(), str(out / '%05d.png')],
                       timeout=20)
    assert error.value.status == 504
    assert limits == [10, 10, 2, 1] and ffmpeg.decodes == [] and list(folder.iterdir()) == []

@pytest.mark.parametrize('setting, options, host', [
    (None, {}, True),
    ('off', {}, True),
    ('auto', {}, False),
    ('auto', {'methods': ''}, True),
    ('auto', {'codec': ('hevc', 'yuv420p')}, True),
    ('auto', {'codec': ('h264', 'yuv420p10le')}, True),
    ('auto', {'codec': ('h264', 'yuv422p')}, True),
    ('auto', {'codec': ('h264', 'yuvj420p')}, True),
    ('auto', {'streams': []}, True),
    ('auto', {'streams': [{'codec_name': 'h264', 'pix_fmt': 'yuv420p', 'side_data_list': [{'side_data_type': 'Display Matrix'}]}]}, True),
    ('auto', {'streams': [{'codec_name': 'h264', 'pix_fmt': 'yuv420p'}, {'codec_name': 'h264', 'pix_fmt': 'yuv444p'}]}, True),
])
def test_unverified_combinations_keep_the_original_software_command(fake, tmp_path, monkeypatch, setting, options, host):
    ffmpeg = fake(host=host, **options)
    if setting is None:
        monkeypatch.delenv(media.HWACCEL_SETTING)
    else:
        monkeypatch.setenv(media.HWACCEL_SETTING, setting)
    media.frames_of(tmp_path / 'in.mp4', tmp_path / 'frames')
    assert hardware(ffmpeg) == [False]
    assert ffmpeg.decodes[0][:4] == ['ffmpeg', '-v', 'error', '-y']
    assert ffmpeg.decodes[0][ffmpeg.decodes[0].index('-vf') + 1] == 'format=rgb24'


def _videotoolbox_build():
    executable = shutil.which('ffmpeg')
    if not (executable and media._apple_silicon()):
        return False
    try:
        return 'videotoolbox' in media._ffmpeg_build(executable, time.monotonic() + 30)[1]
    except ProjectError:
        return False


real_videotoolbox = pytest.mark.skipif(not _videotoolbox_build(), reason='needs Apple Silicon and an FFmpeg with VideoToolbox')


def _encode(path, *arguments):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *arguments, str(path)], check=True, capture_output=True)
    return path


def samples(folder):
    plain = _encode(folder / 'bframes.mp4', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=30:duration=1',
                    '-c:v', 'libx264', '-bf', '2', '-pix_fmt', 'yuv420p')
    variable = _encode(folder / 'variable.mp4', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=12:duration=2',
                       '-vf', "select='lt(n,3)+eq(n,9)+eq(n,14)+eq(n,23)'", media._frame_sync_option(), 'passthrough',
                       '-c:v', 'libx264', '-pix_fmt', 'yuv420p')
    rotated = _encode(folder / 'rotated.mp4', '-display_rotation', '90', '-i', str(plain), '-c', 'copy')
    return {'bframes': plain, 'variable': variable, 'rotated': rotated}


EXPECTED = {'bframes': (30, (360, 640)), 'variable': (6, (360, 640)), 'rotated': (30, (640, 360))}


def pixels(frames):
    return [np.asarray(Image.open(path)) for path in frames]


@real_videotoolbox
@pytest.mark.parametrize('gray', [False, True])
def test_videotoolbox_frames_match_software_order_count_orientation_and_colour(tmp_path, monkeypatch, caplog, gray):
    media._FFMPEG_BUILDS.clear()
    for name, source in samples(tmp_path).items():
        monkeypatch.setenv(media.HWACCEL_SETTING, 'off')
        software = media.frames_of(source, tmp_path / f'{name}-software', gray=gray)
        monkeypatch.setenv(media.HWACCEL_SETTING, 'auto')
        caplog.clear()
        with caplog.at_level(logging.INFO, logger=media.__name__):
            hardware_frames = media.frames_of(source, tmp_path / f'{name}-hardware', gray=gray)
        if name == 'rotated':
            assert 'requested=auto confirmed=software reason=input-format' in caplog.text
        elif 'confirmed=videotoolbox' not in caplog.text:
            pytest.skip(f'VideoToolbox did not decode {name} on this host: {caplog.text.strip()}')
        assert [path.name for path in hardware_frames] == [path.name for path in software], name
        decoded = pixels(hardware_frames)
        assert all(np.array_equal(a, b) for a, b in zip(decoded, pixels(software), strict=True)), name
        assert (len(decoded), decoded[0].shape[:2]) == EXPECTED[name], name



@real_videotoolbox
def test_a_mid_stream_format_change_is_redecoded_in_software(tmp_path, monkeypatch, caplog):
    parts = [_encode(tmp_path / f'{layout}.ts', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=30:duration=1',
                     '-c:v', 'libx264', '-pix_fmt', layout, '-f', 'mpegts') for layout in ('yuv420p', 'yuv444p')]
    source = tmp_path / 'joined.ts'
    source.write_bytes(b''.join(part.read_bytes() for part in parts))
    monkeypatch.setenv(media.HWACCEL_SETTING, 'off')
    software = media.frames_of(source, tmp_path / 'software')
    monkeypatch.setenv(media.HWACCEL_SETTING, 'auto')
    media._FFMPEG_BUILDS.clear()
    with caplog.at_level(logging.INFO, logger=media.__name__):
        mixed = media.frames_of(source, tmp_path / 'mixed')
    assert 'requested=videotoolbox confirmed=software reason=input-format' in caplog.text
    assert all(np.array_equal(a, b) for a, b in zip(pixels(mixed), pixels(software), strict=True))

@real_videotoolbox
def test_videotoolbox_unavailable_inside_a_sandbox_falls_back_inside_ffmpeg(tmp_path, monkeypatch, caplog):
    real = shutil.which('ffmpeg')
    wrapper = tmp_path / 'bin' / 'ffmpeg'
    wrapper.parent.mkdir()
    profile = ('(version 1)(allow default)(deny iokit-open)'
               '(deny mach-lookup (global-name-regex #"^com\\.apple\\.(coremedia|videotoolbox|VTDecoder)"))')
    wrapper.write_text(f"#!/bin/sh\nexec /usr/bin/sandbox-exec -p '{profile}' '{real}' \"$@\"\n")
    wrapper.chmod(0o755)
    if subprocess.run(['/usr/bin/sandbox-exec', '-p', profile, '/usr/bin/true'], capture_output=True).returncode:
        pytest.skip('sandbox-exec cannot apply a profile inside the current sandbox')
    source = samples(tmp_path)['bframes']
    monkeypatch.setenv(media.HWACCEL_SETTING, 'off')
    software = media.frames_of(source, tmp_path / 'software')
    monkeypatch.setenv('PATH', f"{wrapper.parent}:{Path(real).parent}:/usr/bin:/bin")
    monkeypatch.setenv(media.HWACCEL_SETTING, 'auto')
    media._FFMPEG_BUILDS.clear()
    with caplog.at_level(logging.INFO, logger=media.__name__):
        fallback = media.frames_of(source, tmp_path / 'fallback')
    media._FFMPEG_BUILDS.clear()
    assert re.search(r'requested=videotoolbox confirmed=software reason=(ffmpeg-fallback|hardware-failure)', caplog.text)
    assert all(np.array_equal(a, b) for a, b in zip(pixels(fallback), pixels(software), strict=True))
