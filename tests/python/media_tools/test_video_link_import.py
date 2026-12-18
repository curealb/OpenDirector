import asyncio
import http.server
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from opendirector import cli
from opendirector.agent.tools import AgentTools
from opendirector.application.library import creation_assets
from opendirector.application.library.creation_assets import CreationAssets
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_files import upload_directory
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.media import download_worker, downloads
from opendirector_api.main import create_app
from generation_helpers import new_project

pytestmark = pytest.mark.cpu


@pytest.fixture(scope='module')
def clip():
    return subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=24:duration=2',
                           '-pix_fmt', 'yuv420p', '-c:v', 'libx264', '-f', 'mp4', '-movflags', 'frag_keyframe+empty_moov',
                           'pipe:1'], capture_output=True, check=True).stdout


@pytest.fixture
def project(tmp_path):
    store, pid, session = new_project(tmp_path, 'Link import')
    return store, str(pid), session


@pytest.mark.parametrize('url, code', [
    ('ftp://example.com/video', 'url_import_invalid'),
    ('not a url', 'url_import_invalid'),
    ('https://user:secret@example.com/v', 'url_import_invalid'),
    ('http://localhost:8000/v', 'url_import_private'),
    ('http://127.0.0.1/v', 'url_import_private'),
    ('http://192.168.1.10/v', 'url_import_private'),
    ('http://[::1]/v', 'url_import_private'),
    ('http://printer.local/v', 'url_import_private'),
])
def test_link_validation_rejects_non_web_and_private_addresses(url, code):
    with pytest.raises(ProjectError) as rejected:
        downloads.validate_url(url)
    assert rejected.value.code == code


class YoutubeDLError(Exception):
    pass


class DownloadError(YoutubeDLError):
    pass


class DownloadCancelled(YoutubeDLError):
    pass


class FakeDownloader:
    info: dict = {}
    options: dict = {}
    chunks: tuple = ()
    files: tuple = ()

    def __init__(self, options):
        FakeDownloader.options = options

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def extract_info(self, url, download, process=True):
        assert download is False and process is False
        if self.info.get('error'):
            raise DownloadError(self.info['error'])
        return dict(self.info)

    def process_ie_result(self, info, download):
        if not download:
            return info
        for downloaded in self.chunks:
            for hook in self.options['progress_hooks']:
                hook({'status': 'downloading', 'tmpfilename': 'source.part', 'downloaded_bytes': downloaded})
        for name, downloaded in self.files:
            for hook in self.options['progress_hooks']:
                hook({'status': 'downloading', 'filename': name, 'tmpfilename': name + '.part',
                      'downloaded_bytes': downloaded})
                hook({'status': 'finished', 'filename': name, 'downloaded_bytes': downloaded})
        path = Path(self.options['outtmpl']['default']).parent / 'source.mp4'
        path.write_bytes(self.info.get('bytes', b'video'))
        if self.info.get('skip'):
            return {**info, 'requested_downloads': []}
        return {**info, 'requested_downloads': [{'filepath': str(path)}]}


FAKE_YTDLP = SimpleNamespace(YoutubeDL=FakeDownloader,
                             utils=SimpleNamespace(DownloadError=DownloadError, DownloadCancelled=DownloadCancelled,
                                                   YoutubeDLError=YoutubeDLError))


def fetch(tmp_path, info, *, chunks=(), files=(), max_bytes=1000):
    FakeDownloader.info, FakeDownloader.chunks, FakeDownloader.files = info, chunks, files
    return download_worker.fetch({'url': 'https://www.example.com/watch?v=1', 'folder': str(tmp_path),
                                  'format': downloads.download_format(), 'maxBytes': max_bytes, 'maxSeconds': 900}, FAKE_YTDLP)


@pytest.mark.parametrize('info, code', [
    ({'_type': 'playlist'}, 'url_import_playlist'),
    ({'is_live': True}, 'url_import_live'),
    ({'duration': 16 * 60}, 'url_import_too_long'),
    ({'duration': 10, 'skip': True}, 'url_import_failed'),
    ({'duration': 10, 'skip': True, 'filesize_approx': 5000}, 'url_import_too_large'),
    ({'error': 'ERROR: Unsupported URL: https://example.com/'}, 'url_import_unsupported'),
    ({'error': 'ERROR: No suitable extractor found for URL https://example.com/'}, 'url_import_unsupported'),
    ({'error': 'ERROR: [site] 1: HTTP Error 412'}, 'url_import_failed'),
    ({'error': 'ERROR: [site] 1: <urlopen error opendirector-blocked-address: intranet>'}, 'url_import_private'),
])
def test_worker_rejects_what_it_cannot_import(tmp_path, info, code):
    with pytest.raises(download_worker.Rejected) as rejected:
        fetch(tmp_path, info)
    assert rejected.value.code == code


def test_a_playlist_is_refused_without_reading_its_entries(tmp_path):
    def entries():
        raise AssertionError('playlist entries were read')
        yield
    with pytest.raises(download_worker.Rejected) as rejected:
        fetch(tmp_path, {'_type': 'playlist', 'entries': entries()})
    assert rejected.value.code == 'url_import_playlist'


def test_worker_stops_once_the_streamed_bytes_exceed_the_budget(tmp_path):
    with pytest.raises(download_worker.Rejected) as streamed:
        fetch(tmp_path, {'title': 'Unknown size and duration'}, chunks=(600, 1200))
    assert streamed.value.code == 'url_import_too_large'
    with pytest.raises(download_worker.Rejected) as large:
        fetch(tmp_path, {'title': 'Big', 'bytes': b'x' * 1001})
    assert large.value.code == 'url_import_too_large'


def test_worker_counts_each_separate_stream_once_across_finish_events(tmp_path):
    files = (('source.f30080.mp4', 600), ('source.f30280.m4a', 300))
    video = fetch(tmp_path, {'title': 'Two streams', 'duration': 10}, files=files)
    assert Path(video['path']).read_bytes() == b'video'


def test_worker_uses_site_extractors_direct_connections_and_playable_formats(tmp_path):
    video = fetch(tmp_path, {'title': 'A/B: test', 'duration': 12.5, 'webpage_url': 'https://www.example.com/v/1',
                             'extractor_key': 'Example'})
    assert Path(video['path']).read_bytes() == b'video' and video['title'] == 'A/B: test' and video['site'] == 'Example'
    options = FakeDownloader.options
    assert options['allowed_extractors'] == ['default', '-generic'] and options['noplaylist'] is True and options['proxy'] == ''
    assert options['external_downloader'] == {}
    direct = "[protocol~='^https?$']"
    assert all(choice.count(direct) == choice.count('+') + 1 for choice in options['format'].split('/'))
    assert downloads.video_filename(video['title'], '.webm') == 'A B test.webm'


def answers(*addresses):
    return lambda host, port, *args, **kwargs: [(socket.AF_INET6 if ':' in item else socket.AF_INET, socket.SOCK_STREAM, 6, '',
                                                 (item, port)) for item in addresses]


@pytest.mark.parametrize('addresses, allowed', [
    (('93.184.216.34',), True),
    (('2606:2800:220:1:248:1893:25c8:1946',), True),
    (('93.184.216.34', '10.0.0.5'), False),
    (('127.0.0.1',), False),
    (('169.254.169.254',), False),
    (('100.64.0.1',), False),
    (('::1',), False),
    (('::ffff:192.168.1.10',), False),
    (('fd00::1',), False),
    (('64:ff9b::7f00:1',), False),
    (('::127.0.0.1',), False),
    (('224.0.0.1',), False),
    ((), False),
])
def test_resolver_guard_rejects_any_non_global_answer(addresses, allowed):
    checked = download_worker.guard(answers(*addresses))
    if allowed:
        assert checked('video.example', 443)
    else:
        with pytest.raises(OSError, match=download_worker.BLOCKED):
            checked('video.example', 443)


def test_guarded_resolver_stops_a_host_agnostic_extractor_before_it_connects(tmp_path, monkeypatch):
    yt_dlp = pytest.importorskip('yt_dlp')
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        do_POST = do_GET

        def log_message(self, *args):
            pass
    server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    resolve = socket.getaddrinfo
    monkeypatch.setattr(socket, 'getaddrinfo', download_worker.guard(
        lambda host, *args, **kwargs: resolve('127.0.0.1' if host == 'intranet.example' else host, *args, **kwargs)))
    try:
        url = f'http://intranet.example:{server.server_address[1]}/Mediasite/Play/0123456789abcdef0123456789abcdef1d'
        assert downloads.validate_url(url) == url
        with pytest.raises(download_worker.Rejected) as rejected:
            download_worker.fetch({'url': url, 'folder': str(tmp_path), 'format': 'b', 'maxBytes': 10 ** 6, 'maxSeconds': 900},
                                  yt_dlp)
        assert rejected.value.code == 'url_import_private' and hits == []
    finally:
        server.shutdown()


def local_server(hits):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            body = (b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="/key"\n#EXTINF:2,\n/segment.ts\n#EXT-X-ENDLIST\n'
                    if self.path.endswith('.m3u8') else b'x' * 16)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.parametrize('protocol', ['m3u8', 'm3u8_native', 'http_dash_segments', 'rtmp'])
def test_streamed_formats_are_never_selected_so_no_external_program_fetches(tmp_path, monkeypatch, protocol):
    yt_dlp = pytest.importorskip('yt_dlp')
    hits = []
    server = local_server(hits)
    monkeypatch.setattr(socket, 'getaddrinfo', download_worker.guard(socket.getaddrinfo))
    base = f'http://127.0.0.1:{server.server_address[1]}'
    info = {'id': 'stream', 'title': 'Stream', 'extractor': 'test', 'extractor_key': 'Test', 'webpage_url': 'https://www.example.com/v',
            'formats': [{'format_id': 'stream', 'url': f'{base}/m.m3u8', 'protocol': protocol, 'ext': 'mp4',
                         'vcodec': 'avc1.64001f', 'acodec': 'mp4a.40.2', 'height': 720}]}

    class Offline(yt_dlp.YoutubeDL):
        def extract_info(self, url, download=True, **kwargs):
            return dict(info)
    module = SimpleNamespace(YoutubeDL=Offline, utils=yt_dlp.utils)
    try:
        with pytest.raises(download_worker.Rejected) as rejected:
            download_worker.fetch({'url': 'https://www.example.com/v', 'folder': str(tmp_path), 'format': downloads.download_format(),
                                   'maxBytes': 10 ** 6, 'maxSeconds': 900}, module)
        assert rejected.value.code == 'url_import_unsupported' and hits == []
        info['formats'].append({'format_id': 'direct', 'url': f'{base}/v.mp4', 'protocol': 'http', 'ext': 'mp4',
                                'vcodec': 'avc1.64001f', 'acodec': 'mp4a.40.2', 'height': 360})
        with pytest.raises(download_worker.Rejected) as blocked:
            download_worker.fetch({'url': 'https://www.example.com/v', 'folder': str(tmp_path), 'format': downloads.download_format(),
                                   'maxBytes': 10 ** 6, 'maxSeconds': 900}, module)
        assert blocked.value.code == 'url_import_private' and hits == []
    finally:
        server.shutdown()


def test_a_section_result_is_refused_before_anything_downloads(tmp_path, monkeypatch):
    yt_dlp = pytest.importorskip('yt_dlp')
    hits = []
    server = local_server(hits)
    monkeypatch.setattr(socket, 'getaddrinfo', download_worker.guard(socket.getaddrinfo))
    info = {'id': 'clip', 'title': 'Clip', 'extractor': 'test', 'extractor_key': 'Test', 'section_start': 1, 'section_end': 3,
            'formats': [{'format_id': 'direct', 'url': f'http://127.0.0.1:{server.server_address[1]}/v.mp4', 'protocol': 'http',
                         'ext': 'mp4', 'vcodec': 'avc1.64001f', 'acodec': 'mp4a.40.2', 'height': 360}]}

    class Offline(yt_dlp.YoutubeDL):
        def extract_info(self, url, download=True, **kwargs):
            return dict(info)
    try:
        with pytest.raises(download_worker.Rejected) as rejected:
            download_worker.fetch({'url': 'https://www.example.com/v', 'folder': str(tmp_path), 'format': downloads.download_format(),
                                   'maxBytes': 10 ** 6, 'maxSeconds': 900}, SimpleNamespace(YoutubeDL=Offline, utils=yt_dlp.utils))
        assert rejected.value.code == 'url_import_unsupported' and hits == []
    finally:
        server.shutdown()


def test_confined_yt_dlp_starts_only_local_media_programs_and_no_external_downloader(monkeypatch):
    yt_dlp = pytest.importorskip('yt_dlp')
    external = pytest.importorskip('yt_dlp.downloader.external')
    monkeypatch.setattr(subprocess.Popen, '__init__', subprocess.Popen.__init__)
    monkeypatch.setattr(external.ExternalFD, 'real_download', external.ExternalFD.real_download)
    download_worker.confine(yt_dlp)
    for program in (['phantomjs', '--version'], ['/usr/bin/curl', 'http://127.0.0.1/'], ['aria2c'], ['rtmpdump']):
        with pytest.raises(OSError, match=download_worker.BLOCKED_PROGRAM):
            yt_dlp.utils.Popen(program)
    with yt_dlp.utils.Popen(['ffprobe', '-version'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as probe:
        assert probe.wait() == 0
    with yt_dlp.YoutubeDL({'quiet': True}) as client:
        downloader = external.FFmpegFD(client, {})
        with pytest.raises(yt_dlp.utils.DownloadError, match=download_worker.BLOCKED_PROGRAM):
            downloader.real_download('out.mp4', {'url': 'http://127.0.0.1/v.mp4', 'protocol': 'http'})


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX process groups')
def test_killing_the_calling_process_group_also_ends_the_worker_and_its_children(tmp_path):
    pids = tmp_path / 'pids'
    worker = ('import pathlib, subprocess, sys, time; '
              'from opendirector.media.download_worker import exit_with_parent; '
              'sys.stdin.readline(); exit_with_parent(sys.stdin); '
              'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]); '
              f'part = pathlib.Path({str(pids) + ".part"!r}); part.write_text(f"{{__import__(\'os\').getpid()}} {{child.pid}}"); '
              f'part.rename({str(pids)!r}); time.sleep(60)')
    caller = ('import sys; from pathlib import Path; from opendirector.media import downloads; '
              f'downloads.WORKER = (sys.executable, "-c", {worker!r}); '
              f'downloads.download_video("https://www.example.com/v/1", Path({str(tmp_path)!r}))')
    cli = subprocess.Popen([sys.executable, '-c', caller], start_new_session=True)
    deadline = time.monotonic() + 20
    while not pids.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    started = [int(pid) for pid in pids.read_text().split()]
    os.killpg(cli.pid, signal.SIGTERM)
    assert cli.wait(timeout=10) == -signal.SIGTERM

    deadline = time.monotonic() + 5
    while any(map(alive, started)) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not any(map(alive, started))


def alive(pid):
    proc_stat = Path(f'/proc/{pid}/stat')
    if proc_stat.parent.parent.exists():
        try:
            stat_text = proc_stat.read_text()
            return stat_text.rpartition(')')[2].split()[0] != 'Z'
        except (OSError, IndexError):
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def worker_script(monkeypatch, body):
    monkeypatch.setattr(downloads, 'WORKER', (sys.executable, '-c', body))


def test_parent_kills_a_cancelled_worker_and_maps_its_results(monkeypatch, tmp_path):
    worker_script(monkeypatch, 'import time; time.sleep(30)')
    started = time.monotonic()
    calls = iter([False, False, True])
    with pytest.raises(ProjectError) as cancelled:
        downloads.download_video('https://www.example.com/v/1', tmp_path, cancelled=lambda: next(calls))
    assert cancelled.value.code == 'url_import_cancelled' and cancelled.value.status == 499
    assert time.monotonic() - started < 10
    worker_script(monkeypatch, 'import json; print(json.dumps({"code": "url_import_unavailable"}))')
    with pytest.raises(ProjectError) as missing:
        downloads.download_video('https://www.example.com/v/1', tmp_path)
    assert missing.value.code == 'url_import_unavailable' and missing.value.status == 503
    worker_script(monkeypatch, 'print("not json")')
    with pytest.raises(ProjectError) as broken:
        downloads.download_video('https://www.example.com/v/1', tmp_path)
    assert broken.value.code == 'url_import_failed'
    target = tmp_path / 'source.webm'
    worker_script(monkeypatch, 'import json, pathlib; pathlib.Path(%r).write_bytes(b"v"); print(json.dumps({"video": {"path": %r, '
                  '"title": "Clip", "url": "https://www.example.com/v/1", "site": "Example", "duration": 2.0}}))' % (str(target), str(target)))
    video = downloads.download_video('https://www.example.com/v/1', tmp_path)
    assert video.path == target and video.title == 'Clip' and video.site == 'Example'


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX process groups')
def test_cancel_also_stops_processes_the_worker_started(monkeypatch, tmp_path):
    marker = tmp_path / 'child.pid'
    worker_script(monkeypatch, 'import pathlib, subprocess, sys, time; '
                  f'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]); '
                  f'part = pathlib.Path({str(marker) + ".part"!r}); part.write_text(str(child.pid)); '
                  f'part.rename({str(marker)!r}); time.sleep(60)')
    with pytest.raises(ProjectError) as cancelled:
        downloads.download_video('https://www.example.com/v/1', tmp_path, cancelled=lambda: marker.exists())
    assert cancelled.value.code == 'url_import_cancelled'
    child = int(marker.read_text())
    deadline = time.monotonic() + 5
    while alive(child) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(child)


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX process groups')
def test_stop_kills_process_group_even_after_worker_exits(tmp_path):
    marker = tmp_path / 'orphan.pid'
    worker = subprocess.Popen(
        [sys.executable, '-c',
         'import pathlib, subprocess, sys; '
         'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]); '
         f'part = pathlib.Path({str(marker) + ".part"!r}); part.write_text(str(child.pid)); '
         f'part.rename({str(marker)!r})'],
        start_new_session=True,
    )
    deadline = time.monotonic() + 5
    while (not marker.exists() or worker.poll() is None) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert marker.exists() and worker.poll() is not None
    child = int(marker.read_text())
    downloads._stop(worker)
    deadline = time.monotonic() + 5
    while alive(child) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(child)


@pytest.mark.parametrize('encoding', ['cp936', 'cp1252'])
def test_non_ascii_titles_and_paths_survive_a_non_utf8_worker(monkeypatch, tmp_path, encoding):
    pytest.importorskip('yt_dlp')
    target = tmp_path / '中文目录 Café' / 'source.webm'
    worker_script(monkeypatch, 'from opendirector.media import download_worker as worker; '
                  f'worker.fetch = lambda request, yt_dlp: {{"path": {str(target)!r}, "title": "中文标题 Café", '
                  '"url": "https://www.example.com/v/1", "site": "Example", "duration": 2.0}; worker.main()')
    monkeypatch.setenv('PYTHONIOENCODING', encoding)
    video = downloads.download_video('https://www.example.com/v/1', tmp_path)
    assert video.title == '中文标题 Café' and video.path == target


def test_real_worker_reports_an_unsupported_site_without_a_network_request(tmp_path):
    pytest.importorskip('yt_dlp')
    with pytest.raises(ProjectError) as rejected:
        downloads.download_video('https://www.example.com/not-a-video-site', tmp_path)
    assert rejected.value.code == 'url_import_unsupported'


class FakeDownload:
    def __init__(self, clip):
        self.clip, self.calls, self.info = clip, [], {}

    def __call__(self, url, folder, *, cancelled=None):
        url = downloads.validate_url(url)
        if cancelled is not None and cancelled():
            raise downloads.rejection('url_import_cancelled')
        if self.info.get('code'):
            raise downloads.rejection(self.info['code'], self.info.get('detail', ''))
        self.calls.append(url)
        path = Path(folder) / 'source.mp4'
        path.write_bytes(self.clip)
        return downloads.DownloadedVideo(path=path, title='Reference clip', url=url, site='Example', duration=2.0)


@pytest.fixture
def fake_download(monkeypatch, clip):
    fake = FakeDownload(clip)
    monkeypatch.setattr(downloads, 'download_video', fake)
    monkeypatch.setattr(creation_assets, 'download_video', fake)
    return fake


def test_link_staging_registers_through_asset_import_and_does_not_download_twice(project, fake_download):
    store, project_id, session = project
    handle = uuid4()
    assets = CreationAssets(store)
    staged = assets.stage_url(project_id, handle, session, 'https://www.example.com/v/1')
    assert staged.status == 'ready' and staged.kind == 'video' and staged.name == 'Reference clip.mp4'
    again = assets.stage_url(project_id, handle, session, 'https://www.example.com/v/1')
    assert again.fingerprint == staged.fingerprint and len(fake_download.calls) == 1
    with pytest.raises(ProjectError) as conflict:
        assets.stage_url(project_id, handle, session, 'https://www.example.com/v/2')
    assert conflict.value.code == 'url_import_handle_conflict' and conflict.value.status == 409
    assert len(fake_download.calls) == 1
    receipt = assets.execute(parse_command(dict(commandId=uuid4(), projectId=project_id, type='asset.import',
        payload=dict(uploadHandle=handle, name=staged.name, expectedKind='video'))), session=session)
    assert receipt.status == 'applied'
    asset = next(item for item in store.snapshot(project_id).assets if item.kind == 'video')
    assert asset.name == 'Reference clip.mp4' and asset.provenance.source == 'upload'


def test_cancelled_download_stages_nothing(project, fake_download):
    store, project_id, session = project
    handle = uuid4()
    assets = CreationAssets(store)
    with pytest.raises(ProjectError) as cancelled:
        assets.stage_url(project_id, handle, session, 'https://www.example.com/v/1', cancelled=lambda: True)
    assert cancelled.value.code == 'url_import_cancelled' and fake_download.calls == []
    assert assets.uploads.owner(project_id, handle, session) is None and store.snapshot(project_id).assets == ()


@pytest.mark.parametrize('cancel_at', [3, 7])
def test_cancelling_while_staging_leaves_no_staged_copy(monkeypatch, project, fake_download, clip, cancel_at):
    store, project_id, session = project
    handle = uuid4()
    assets = CreationAssets(store)
    monkeypatch.setattr(creation_assets, 'CHUNK_BYTES', len(clip) // 4 + 1)
    checks = []

    def cancelled():
        checks.append(1)
        return len(checks) >= cancel_at
    with pytest.raises(ProjectError) as stopped:
        assets.stage_url(project_id, handle, session, 'https://www.example.com/v/1', cancelled=cancelled)
    assert stopped.value.code == 'url_import_cancelled' and len(checks) >= cancel_at
    assert assets.uploads.info(project_id, handle, session).status == 'cancelled'
    folder = upload_directory(assets.uploads.projects.state_dir, UUID(project_id), handle)
    assert sorted(path.name for path in folder.iterdir()) == ['owner.json']
    assert store.snapshot(project_id).assets == ()


def test_a_cancelled_handle_is_refused_before_downloading(project, fake_download):
    store, project_id, session = project
    handle = uuid4()
    assets = CreationAssets(store)
    assets.uploads.begin(project_id, handle, session, 'old.mp4', expected_kind='video', source_url='https://www.example.com/v/1').abort()
    assets.uploads.cancel(project_id, handle, session)
    with pytest.raises(ProjectError) as refused:
        assets.stage_url(project_id, handle, session, 'https://www.example.com/v/1')
    assert refused.value.code == 'url_import_handle_conflict' and refused.value.status == 409 and fake_download.calls == []


@pytest.mark.parametrize('language, private, failed', [
    ('en-US', 'Videos cannot be downloaded from this computer or the local network.',
     'Could not download the video from this link. [site] 1: HTTP Error 412'),
    ('zh-CN', '不能从本机或局域网地址下载视频。', '无法从该链接下载视频：[site] 1: HTTP Error 412'),
])
def test_cli_errors_follow_the_cli_language(monkeypatch, capsys, language, private, failed, fake_download):
    monkeypatch.setenv("OPENDIRECTOR_API_URL", "http://testserver")
    monkeypatch.setenv('OPENDIRECTOR_LANGUAGE', language)
    monkeypatch.delenv('OPENDIRECTOR_AGENT_SOCKET', raising=False)
    monkeypatch.setattr(sys, 'argv', ['opendirector', '--project', str(uuid4()), 'asset', 'import-url', 'http://192.168.1.10/v'])
    with pytest.raises(SystemExit):
        cli.main()
    assert json.loads(capsys.readouterr().out) == {'error': private, 'code': 'url_import_private'}
    fake_download.info = {'code': 'url_import_failed', 'detail': '[site] 1: HTTP Error 412'}
    monkeypatch.setattr(cli.Client, 'request', lambda self, *args, **kwargs: {})
    monkeypatch.setattr(cli.httpx.Client, 'get', lambda self, *args, **kwargs: httpx.Response(404))
    monkeypatch.setattr(sys, 'argv', ['opendirector', '--project', str(uuid4()), 'asset', 'import-url', 'https://www.example.com/v/2'])
    with pytest.raises(SystemExit):
        cli.main()
    assert json.loads(capsys.readouterr().out) == {'error': failed, 'code': 'url_import_failed'}


def test_link_staging_route_localizes_rejections_and_registers_nothing(tmp_path, fake_download):
    local = LocalProjects(tmp_path)
    projects = CreationProjects(local)
    project, session = uuid4(), str(uuid4())
    projects.execute(parse_command(dict(type='project.create', projectId=project, commandId=uuid4(), payload=dict(name='Link'))))
    projects.open(project, session)
    api = TestClient(create_app(local))
    headers = {'X-OpenDirector-Request': '1', 'X-OpenDirector-Session': session}
    fake_download.info = {'code': 'url_import_playlist'}
    path = f'/api/creation/projects/{project}/uploads/{uuid4()}/url'
    english = api.put(path, headers={**headers, 'Accept-Language': 'en-US'}, json={'url': 'https://www.example.com/list'})
    assert english.status_code == 422 and english.json()['detail'].startswith('This link is a playlist')
    chinese = api.put(path, headers={**headers, 'Accept-Language': 'zh-CN'}, json={'url': 'https://www.example.com/list'})
    assert chinese.status_code == 422 and '播放列表' in chinese.json()['detail']
    private = api.put(path, headers={**headers, 'Accept-Language': 'en-US'}, json={'url': 'http://127.0.0.1/v'})
    assert private.status_code == 422 and 'local network' in private.json()['detail']
    fake_download.info = {'code': 'url_import_failed', 'detail': '[site] 1: HTTP Error 412: Precondition Failed'}
    blocked = api.put(path, headers={**headers, 'Accept-Language': 'en-US'}, json={'url': 'https://www.example.com/v/2'})
    assert blocked.json()['detail'] == 'Could not download the video from this link. [site] 1: HTTP Error 412: Precondition Failed'
    assert projects.snapshot(project).assets == ()


@pytest.fixture(params=['http', 'live'], ids=['http-testclient', 'live-bridge'])
def link_cli(request, tmp_path, monkeypatch, fake_download):
    monkeypatch.setenv("OPENDIRECTOR_API_URL", "http://testserver")
    local = LocalProjects(tmp_path / 'data')
    projects = CreationProjects(local)
    project, turn = uuid4(), uuid4()
    projects.execute(parse_command(dict(type='project.create', projectId=project, commandId=uuid4(), payload=dict(name='CLI'))))
    api = TestClient(create_app(local))
    original = httpx.Client

    def forward(req):
        response = api.request(req.method, req.url.path, headers=dict(req.headers), content=req.read())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)
    monkeypatch.setattr(cli.httpx, 'Client', lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(forward)))
    if request.param == 'live':
        session = str(uuid4())
        projects.open(project, session)
        business = AgentTools(projects, None, ModelConfigs(local.repository))
        work = tmp_path / 'work'
        work.mkdir()
        monkeypatch.chdir(work)
        monkeypatch.setenv('OPENDIRECTOR_AGENT_SOCKET', 'in-process-test')

        def call(self, name, arguments, *, identity=None):
            return asyncio.run(business.execute(project, turn, session, str(identity or uuid4()), name, arguments,
                                                roots=[], config=None, native_runtime='codex', execution_directory=work))
        monkeypatch.setattr(cli.Client, 'call', call)
    else:
        monkeypatch.delenv('OPENDIRECTOR_AGENT_SOCKET', raising=False)
        monkeypatch.delenv('OPENDIRECTOR_AGENT_HOST', raising=False)
    runner = CliRunner()

    def invoke(args, status=0):
        result = runner.invoke(cli.app, ['--project', str(project), *args])
        assert result.exit_code == status, (result.output, result.exception)
        return json.loads(result.output)
    yield invoke, runner, projects, project, request.param, fake_download


def test_cli_imports_a_link_as_a_video_asset_and_replays_by_operation(link_cli):
    invoke, runner, projects, project, transport, fake = link_cli
    operation = str(uuid4())
    imported = invoke(['--operation-id', operation, 'asset', 'import-url', 'https://www.example.com/v/1'])
    assert imported['status'] == 'applied' and imported['source']['title'] == 'Reference clip'
    assert ('file' in imported) == (transport == 'live')
    asset = next(item for item in projects.snapshot(project).assets if str(item.id) == imported['assetId'])
    assert asset.kind == 'video' and asset.name == 'Reference clip.mp4'
    replayed = invoke(['--operation-id', operation, 'asset', 'import-url', 'https://www.example.com/v/1'])
    assert replayed['assetId'] == imported['assetId'] and len(projects.snapshot(project).assets) == 1
    assert len(fake.calls) == 1
    result = runner.invoke(cli.app, ['--project', str(project), '--operation-id', operation, 'asset', 'import-url',
                                     'https://www.example.com/v/2'])
    assert isinstance(result.exception, ProjectError) and result.exception.code == 'url_import_operation_conflict'
    assert len(fake.calls) == 1 and len(projects.snapshot(project).assets) == 1
    shown = invoke(['canvas', 'add-material', '--asset', imported['assetId'], '--x', '0', '--y', '0'])
    item = next(item for item in projects.snapshot(project).canvasItems if str(item.id) == shown['itemId'])
    assert item.kind == 'video' and str(item.binding.objectRef.assetId) == imported['assetId']


def test_cli_rejects_a_private_link_before_any_download(link_cli):
    _, runner, projects, project, _, fake = link_cli
    result = runner.invoke(cli.app, ['--project', str(project), 'asset', 'import-url', 'http://127.0.0.1:8000/v'])
    assert isinstance(result.exception, ProjectError) and result.exception.code == 'url_import_private'
    assert fake.calls == [] and projects.snapshot(project).assets == ()
