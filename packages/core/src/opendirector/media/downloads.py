import ipaddress
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from opendirector.domain.library.url_import import MAX_DOWNLOAD_BYTES, MAX_DOWNLOAD_SECONDS, url_import_error

MAX_URL_LENGTH = 2048
MAX_DOWNLOAD_HEIGHT = 1080
DOWNLOAD_TIMEOUT_SECONDS = 30 * 60
WINDOWS = sys.platform == 'win32'
WORKER = (sys.executable, '-X', 'utf8', '-P', '-m', 'opendirector.media.download_worker')


@dataclass(frozen=True)
class DownloadedVideo:
    path: Path
    title: str
    url: str
    site: str
    duration: float | None


def validate_url(url: str) -> str:
    value = (url or '').strip()
    if not value or len(value) > MAX_URL_LENGTH or any(char.isspace() for char in value):
        raise url_import_error('url_import_invalid')
    parts = urlsplit(value)
    if parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username or parts.password:
        raise url_import_error('url_import_invalid')
    host = parts.hostname.rstrip('.').lower()
    if host == 'localhost' or host.endswith('.localhost') or host.endswith('.local'):
        raise url_import_error('url_import_private')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return value
    if not address.is_global:
        raise url_import_error('url_import_private')
    return value


PLAYABLE_VIDEO = "[vcodec~='^(avc1|h264|vp0?9|av01)']"
DIRECT = "[protocol~='^https?$']"

def download_format():
    limit = f'[height<={MAX_DOWNLOAD_HEIGHT}]{DIRECT}'
    return '/'.join([f'bv*{limit}{PLAYABLE_VIDEO}+ba{DIRECT}', f'b{limit}{PLAYABLE_VIDEO}',
                     f'bv*{limit}+ba{DIRECT}', f'b{limit}', f'bv*{DIRECT}+ba{DIRECT}', f'b{DIRECT}'])


def _stop(worker):
    if WINDOWS:
        if worker.poll() is None:
            try:
                subprocess.run(['taskkill', '/PID', str(worker.pid), '/T', '/F'], capture_output=True, check=False, timeout=5)
            except (OSError, subprocess.SubprocessError):
                with suppress(ProcessLookupError):
                    worker.kill()
    else:
        try:
            os.killpg(worker.pid, signal.SIGKILL)
        except OSError:
            if worker.poll() is None:
                with suppress(ProcessLookupError):
                    worker.kill()
    worker.wait()


def rejection(code, detail=''):
    return url_import_error(code, detail if code == 'url_import_failed' else '')


def download_video(url: str, folder: Path, *, cancelled=None,
                   max_bytes: int = MAX_DOWNLOAD_BYTES,
                   max_seconds: int = MAX_DOWNLOAD_SECONDS) -> DownloadedVideo:
    url = validate_url(url)
    request = {'url': url, 'folder': str(folder), 'format': download_format(),
               'maxBytes': max_bytes, 'maxSeconds': max_seconds}
    worker = subprocess.Popen(WORKER, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, encoding='utf-8', start_new_session=not WINDOWS)
    chunks = []
    reader = threading.Thread(target=lambda: chunks.append(worker.stdout.read()), daemon=True)
    reader.start()
    try:
        worker.stdin.write(json.dumps(request) + '\n')
        worker.stdin.flush()
        deadline = time.monotonic() + DOWNLOAD_TIMEOUT_SECONDS
        while worker.poll() is None:
            if cancelled is not None and cancelled():
                raise rejection('url_import_cancelled')
            if time.monotonic() > deadline:
                raise rejection('url_import_timeout')
            time.sleep(0.2)
        reader.join(timeout=10)
        output = ''.join(chunks)
    finally:
        _stop(worker)
        with suppress(OSError):
            worker.stdin.close()
        reader.join(timeout=10)
        if not reader.is_alive():
            worker.stdout.close()
    try:
        result = json.loads(output)
    except ValueError:
        raise rejection('url_import_failed') from None
    if 'video' not in result:
        raise rejection(result.get('code', 'url_import_failed'), result.get('detail', ''))
    video = result['video']
    return DownloadedVideo(path=Path(video['path']), title=video['title'][:200], url=video['url'],
                           site=video['site'], duration=video['duration'])


def video_filename(title: str, suffix: str = '.mp4') -> str:
    stem = re.sub(r'\s+', ' ', re.sub(r'[\\/:*?"<>|\x00-\x1f]+', ' ', title)).strip(' .') or 'video'
    return stem[:120] + suffix
