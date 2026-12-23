"""Run the live-folder browser journey in a fresh Host and a disposable workspace."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]


@contextmanager
def server(command, env, port):
    address = f'http://127.0.0.1:{port}'
    process = subprocess.Popen(command, env=env, cwd=ROOT)
    try:
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError(f'{command[0]} exited during startup')
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=1):
                    break
            except OSError:
                time.sleep(.1)
        else:
            raise RuntimeError(f'{address} did not start')
        yield address
    finally:
        process.terminate()
        process.wait(timeout=20)


def windows_host():
    from opendirector import local_hardware
    from opendirector_api.main import create_app
    local_hardware.host = lambda: local_hardware.Host(system='Windows', arch='AMD64', memory_bytes=64 << 30)
    card = local_hardware.NvidiaGpu(uuid='GPU-A', name='NVIDIA RTX 3090', vram_mb=24576, driver='590.2')
    local_hardware.nvidia_gpus = lambda usage=False: (card,)
    local_hardware.disk_free_bytes = lambda path: (80 if 'New disk' in Path(path).parts else 10) << 30
    return create_app()


def run(locale):
    with tempfile.TemporaryDirectory(prefix='od-storage-') as directory, ExitStack() as stack:
        root = Path(directory).resolve()
        env = dict(os.environ, TEST_LOCALE=locale, OPENDIRECTOR_DESKTOP_DATA=str(root), OPENDIRECTOR_ROOT=str(root / 'Projects'),
                   HF_HOME=str(root / 'Models'), PYTHONPATH=os.pathsep.join(
                       str(ROOT / sub) for sub in ('apps/api/src', 'packages/core/src', '.')))
        for key in ('OPENDIRECTOR_PROJECT_HOME', 'HF_HUB_CACHE', 'OPENDIRECTOR_LOCAL_MODELS_ROOT',
                    'OPENDIRECTOR_LOCAL_H3_ROOT', '_OPENDIRECTOR_STARTUP_FOLDERS'):
            env.pop(key, None)
        for name in ('Projects', 'Models'):
            (root / name / 'New disk').mkdir(parents=True)
        env['OPENDIRECTOR_API_URL'] = stack.enter_context(server(
            [sys.executable, '-m', 'uvicorn', 'live_folders:windows_host', '--app-dir', 'tests/browser/providers', '--factory',
             '--port', '18682', '--no-access-log'], env, 18682))
        env['CREATION_WEB_URL'] = stack.enter_context(server(
            ['node', 'node_modules/vite/bin/vite.js', '--port', '18683', '--strictPort'], env, 18683))
        subprocess.run(['node', 'tests/browser/providers/live_folders.mjs'], env=env, cwd=ROOT, check=True)


if __name__ == '__main__':
    for language in ("zh-CN", "en-US"):
        run(language)
