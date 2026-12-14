import importlib
import ipaddress
import json
import os
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path

from opendirector.integrations.http_settings import public_address

BLOCKED = 'opendirector-blocked-address'
TOO_LARGE = 'opendirector-too-large'
BLOCKED_PROGRAM = 'opendirector-blocked-program'
LOCAL_PROGRAMS = frozenset({'ffmpeg', 'ffprobe', 'deno'})
PROXY_VARIABLES = ('http_proxy', 'https_proxy', 'all_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY')


class Rejected(Exception):
    def __init__(self, code, detail=''):
        super().__init__(code)
        self.code, self.detail = code, detail


def global_address(text):
    return public_address(ipaddress.ip_address(text.split('%', 1)[0]))


def guard(resolve):
    def checked(host, port, *args, **kwargs):
        answers = resolve(host, port, *args, **kwargs)
        name = (host.decode() if isinstance(host, bytes) else str(host)).lower().rstrip('.')
        if not answers or not all(global_address(answer[4][0]) for answer in answers):
            raise OSError(f'{BLOCKED}: {name}')
        return answers
    return checked


def confine(yt_dlp):
    external = importlib.import_module('yt_dlp.downloader.external')
    popen = subprocess.Popen.__init__

    def local_only(self, args, *rest, **kwargs):
        program = Path(str(args[0] if isinstance(args, (list, tuple)) else args)).stem.lower()
        if program not in LOCAL_PROGRAMS:
            raise OSError(f'{BLOCKED_PROGRAM}: {program}')
        popen(self, args, *rest, **kwargs)

    def no_external_download(self, filename, info_dict):
        raise yt_dlp.utils.DownloadError(f'{BLOCKED_PROGRAM}: {self.get_basename()}')
    subprocess.Popen.__init__ = local_only
    external.ExternalFD.real_download = no_external_download


def exit_with_parent(stream):
    def watch():
        while stream.read(65536):
            pass
        if hasattr(os, 'killpg') and os.getpgrp() == os.getpid():
            os.killpg(os.getpid(), signal.SIGKILL)
        os._exit(1)
    threading.Thread(target=watch, daemon=True).start()


class _QuietLogger:
    def debug(self, message):
        pass

    info = warning = debug

    def error(self, message):
        pass


def _detail(error):
    text = str(error).removeprefix('ERROR: ').strip()
    return text.splitlines()[0][:200] if text else ''


def fetch(request, yt_dlp):
    folder, max_bytes = Path(request['folder']), request['maxBytes']
    sizes = {}

    def watch(state):
        name = state.get('filename') or state.get('tmpfilename')
        if not name:
            return
        sizes[name] = state.get('downloaded_bytes') or 0
        if sum(sizes.values()) > max_bytes:
            raise yt_dlp.utils.DownloadCancelled(TOO_LARGE)

    options = {
        'quiet': True, 'no_warnings': True, 'noprogress': True, 'logger': _QuietLogger(),
        'noplaylist': True, 'cachedir': False, 'overwrites': True, 'restrictfilenames': True,
        'allowed_extractors': ['default', '-generic'],
        'outtmpl': {'default': str(folder / 'source.%(ext)s')},
        'format': request['format'], 'merge_output_format': 'mp4',
        'max_filesize': max_bytes, 'socket_timeout': 30, 'progress_hooks': [watch], 'proxy': '',
        'external_downloader': {}, 'hls_prefer_native': True,
    }

    def failure(error):
        text = str(error)
        if BLOCKED in text:
            return Rejected('url_import_private')
        if TOO_LARGE in text or sum(sizes.values()) > max_bytes:
            return Rejected('url_import_too_large')
        if 'Unsupported URL' in text or BLOCKED_PROGRAM in text or 'No suitable extractor' in text or 'Requested format is not available' in text:
            return Rejected('url_import_unsupported')
        return Rejected('url_import_failed', _detail(error))

    with yt_dlp.YoutubeDL(options) as client:
        try:
            info = client.extract_info(request['url'], download=False, process=False)
            if info is not None and info.get('_type') not in {'playlist', 'multi_video'}:
                info = client.process_ie_result(info, download=False)
        except yt_dlp.utils.YoutubeDLError as error:
            raise failure(error) from None
        if info is None or info.get('_type') in {'playlist', 'multi_video'}:
            raise Rejected('url_import_playlist')
        if info.get('is_live') or info.get('live_status') in {'is_live', 'is_upcoming'}:
            raise Rejected('url_import_live')
        if info.get('section_start') is not None or info.get('section_end') is not None:
            raise Rejected('url_import_unsupported')
        duration = info.get('duration')
        if duration and duration > request['maxSeconds']:
            raise Rejected('url_import_too_long')
        try:
            info = client.process_ie_result(info, download=True)
        except yt_dlp.utils.YoutubeDLError as error:
            raise failure(error) from None
    files = [Path(item['filepath']) for item in info.get('requested_downloads') or [] if item.get('filepath')]
    path = next((item for item in files if item.is_file()), None)
    if path is None:
        announced = max([info.get('filesize') or 0, info.get('filesize_approx') or 0,
                         *[(item.get('filesize') or item.get('filesize_approx') or 0) for item in info.get('requested_formats') or []]])
        raise Rejected('url_import_too_large' if max(announced, sum(sizes.values())) > max_bytes else 'url_import_failed')
    if path.stat().st_size > max_bytes:
        raise Rejected('url_import_too_large')
    return {'path': str(path), 'title': ((info.get('title') or '').strip() or path.stem)[:200],
            'url': info.get('webpage_url') or request['url'],
            'site': info.get('extractor_key') or info.get('extractor') or '', 'duration': duration}


def main():
    request = json.loads(sys.stdin.readline())
    exit_with_parent(sys.stdin)
    for name in PROXY_VARIABLES:
        os.environ.pop(name, None)
    socket.getaddrinfo = guard(socket.getaddrinfo)
    sys.modules['curl_cffi'] = None
    try:
        import yt_dlp
    except ImportError:
        result = {'code': 'url_import_unavailable'}
    else:
        confine(yt_dlp)
        try:
            result = {'video': fetch(request, yt_dlp)}
        except Rejected as rejected:
            result = {'code': rejected.code, 'detail': rejected.detail}
    sys.stdout.write(json.dumps(result))
    sys.stdout.flush()
    os._exit(0)


if __name__ == '__main__':
    main()
