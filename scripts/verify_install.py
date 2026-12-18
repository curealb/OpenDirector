"""Verify an installed distribution outside the checkout, without Node on PATH.

python scripts/verify_install.py --python /tmp/clean-venv/bin/python
"""
import argparse
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from uuid import uuid4

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--python', type=Path, required=True)
parser.add_argument('--media-bin-dir', type=Path, help='Directory containing only the external FFmpeg and ffprobe tools')
args = parser.parse_args()
# Preserve the venv entry path: resolve() would bypass pyvenv.cfg on POSIX.
python = args.python.absolute()
cli = python.parent / ('opendirector.exe' if os.name == 'nt' else 'opendirector')
with tempfile.TemporaryDirectory(prefix='opendirector-installed-') as temporary:
    env = {key: value for key, value in os.environ.items() if key not in ('PYTHONPATH', 'PYTHONHOME', 'OPENDIRECTOR_ROOT')}
    env['OPENDIRECTOR_ROOT'] = str(Path(temporary) / 'data')
    env['PATH'] = str(python.parent) + os.pathsep + os.defpath
    env['NO_PROXY'] = env['no_proxy'] = '127.0.0.1,localhost'
    if args.media_bin_dir:
        media_dir = args.media_bin_dir.absolute()
        suffix = '.exe' if os.name == 'nt' else ''
        for tool in ('ffmpeg', 'ffprobe'):
            if not (media_dir / f'{tool}{suffix}').is_file():
                parser.error(f'Missing {tool}{suffix} in {media_dir}')
        media_env = {**env, 'PATH': os.pathsep.join((str(media_dir), env['PATH']))}
        subprocess.run([str(python), '-c', """
import json
import subprocess
from pathlib import Path
from opendirector.media.processing import trim, video_info

source, clipped = Path('source.mp4'), Path('clipped.mp4')
subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                'color=c=blue:s=64x48:r=24:d=1', '-c:v', 'mpeg4', str(source)], check=True)
trim(source, 0.5, clipped)
info = video_info(clipped)
assert (info['width'], info['height']) == (64, 48)
assert abs(info['duration'] - 0.5) <= 1 / 24, info
probe = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                                 '-show_entries', 'stream=codec_name', '-of', 'json', str(clipped)])
assert json.loads(probe)['streams'][0]['codec_name'] == 'h264'
print('PASS installed video trim with FFmpeg libx264 and ffprobe')
"""], cwd=temporary, env=media_env, check=True, timeout=60)
    subprocess.run([str(python), '-c',
        "from opendirector.installation import builtin_skills, web_root; from opendirector.agent.native import executable; "
        "import subprocess; assert any(builtin_skills().rglob('SKILL.md')); "
        "assert all((web_root() / name).stat().st_size for name in ('NOTICE', 'LICENSE', 'THIRD_PARTY_LICENSES.txt')); "
        "motion_assets = web_root() / 'assets/motion-templates'; "
        "assert (motion_assets / 'three.min.js').is_file() and (motion_assets / 'three.min.js').stat().st_size > 0; "
        "assert 'three.js authors' in (motion_assets / 'LICENSE').read_text(encoding='utf-8'); "
        "subprocess.run([executable('default'), '--version'], check=True)"],
        cwd=temporary, env=env, check=True)
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    with tempfile.TemporaryFile(mode='w+') as log:
        process = subprocess.Popen([str(cli), 'serve', '--port', str(port)],
            cwd=temporary, env=env, stdout=log, stderr=log,
            start_new_session=os.name != 'nt')
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        base = f'http://127.0.0.1:{port}'
        def request(path):
            with opener.open(urllib.request.Request(base + path, headers={'X-OpenDirector-Request': '1'}), timeout=3) as response:
                return response.read()
        try:
            for attempt in range(100):
                if process.poll() is not None:
                    raise RuntimeError('Installed serve process exited')
                try:
                    assert json.loads(request('/api/health')) == {'status': 'ok'}
                    break
                except (urllib.error.URLError, TimeoutError):
                    time.sleep(.2)
            else:
                raise RuntimeError('Installed serve did not become healthy')
            html = request('/').decode()
            asset = re.search(r'(?:src|href)="(/assets/[^"]+)"', html)
            assert asset and request(asset[1]), 'Built web assets missing'
            assert request('/assets/motion-templates/three.min.js'), 'Bundled Three.js missing'
            assert b'three.js authors' in request('/assets/motion-templates/LICENSE'), 'Bundled Three.js LICENSE missing'
            assert b'three.js authors' in request('/api/creation/motion/render-assets/LICENSE'), 'Motion render LICENSE route missing'
            identity = str(uuid4())
            command = [str(cli), '--url', base, '--project', identity]
            subprocess.run([*command, 'project', 'create', '--name', 'Installed smoke'], cwd=temporary, env=env, check=True, capture_output=True)
            result = subprocess.run([*command, 'project', 'show'], cwd=temporary, env=env, check=True, capture_output=True, text=True)
            assert json.loads(result.stdout)['project']['name'] == 'Installed smoke'
            print('PASS installed CLI, OpenCode, skills, health, web assets and persisted project (no Node on PATH)')
        except BaseException:
            log.seek(0)
            print(log.read())
            raise
        finally:
            if process.poll() is None:
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], check=False, capture_output=True)
                else:
                    os.killpg(process.pid, signal.SIGINT)
                process.wait(timeout=15)
