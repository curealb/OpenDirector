from collections import deque
from collections.abc import Callable
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import TypeVar

import httpx


Metadata = TypeVar('Metadata')
EMIT_LOCK = threading.Lock()


def install_metal_extensions():
    """Install the versioned MPS adapter only into the pinned, managed wheel."""
    import hashlib
    import sysconfig

    backend = Path(sysconfig.get_path('purelib')) / 'vllm_metal/pytorch_backend'
    runner = backend / 'omni.py'
    original = runner.read_bytes()
    anchor = b'        super().__init__(config)'
    hook = b'        from vllm_metal.pytorch_backend.models import yue2\n        yue2.install(config.model_config)\n'
    base = original.replace(hook, b'')
    if hashlib.sha256(base).hexdigest() != '3ce97e396b9e38ceca7bb95ee5b201088be8ff65b00927c45565886816007dc6':
        raise RuntimeError('Unsupported Metal runner build')
    adapter = Path(__file__).with_name('metal_yue2.py').read_bytes()
    for target, data in [(backend / 'models/yue2.py', adapter), (runner, base.replace(anchor, hook + anchor, 1))]:
        compile(data, str(target), 'exec')
        if not target.exists() or target.read_bytes() != data:
            tmp = target.with_suffix('.py.new')
            tmp.write_bytes(data)
            os.replace(tmp, target)


def verify_runtime(expected: dict[str, str]) -> None:
    from importlib.metadata import distribution, version

    for package, required in expected.items():
        if version(package) != required:
            raise RuntimeError('Runtime version mismatch: ' + package)
    if 'vllm' in expected and 'vllm-metal' not in expected:
        import torch
        if not torch.cuda.is_available():
            raise RuntimeError('CUDA is not available to PyTorch')
        return
    metal = distribution('vllm-metal')
    for package, relative, label in [
        ('torch', 'vllm_metal/pytorch_backend/_mps_ops.torch-version', 'MPS'),
        ('mlx', 'vllm_metal/metal/_paged_ops.mlx-version', 'MLX'),
    ]:
        stamp = metal.locate_file(relative)
        if Path(stamp).read_text().strip() != version(package):
            raise RuntimeError(f'Metal native {label} extension does not match the installed {package} version')


def emit(**value):
    with EMIT_LOCK:
        print(json.dumps(value), flush=True)


class DownloadProgress:
    def __init__(self, sizes, *, clock=time.monotonic):
        self.sizes = sizes
        self.clock = clock
        self.reconstructed = {}
        self.transferred = {}
        self.samples = deque([(clock(), 0)])
        self.lock = threading.Lock()
        self.phase = 'downloading_weights'
        self.artifact = next(iter(sizes))

    def update(self, artifact, kind, completed):
        with self.lock:
            values = self.transferred if kind == 'transfer' else self.reconstructed
            values[artifact] = max(values.get(artifact, 0), int(completed))

    def select(self, artifact, phase):
        with self.lock:
            self.artifact, self.phase = artifact, phase

    def finish(self, artifact):
        with self.lock:
            total, cached = self.sizes[artifact]
            self.reconstructed[artifact] = total - cached

    def snapshot(self):
        with self.lock:
            now = self.clock()
            transferred = sum(self.transferred.values())
            self.samples.append((now, transferred))
            while len(self.samples) > 2 and self.samples[1][0] <= now - 5:
                self.samples.popleft()
            elapsed = now - self.samples[0][0]
            rate = max(0, (transferred - self.samples[0][1]) / elapsed) if elapsed >= .1 else None
            completed = sum(min(total, cached + self.reconstructed.get(artifact, 0))
                            for artifact, (total, cached) in self.sizes.items())
            return dict(phase=self.phase, artifact=self.artifact, completedBytes=completed,
                        totalBytes=sum(total for total, _ in self.sizes.values()),
                        bytesPerSecond=round(rate, 1) if rate is not None else None,
                        sampledAt=round(time.time() * 1000))

    def publish(self):
        emit(**self.snapshot())


def download_adapter(model_id: str, revision: str, filename: str, size: int) -> None:
    from huggingface_hub import hf_hub_download

    cache = Path(os.environ['HF_HUB_CACHE'])
    cache.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(cache).free < size + 1024 ** 3:
        emit(errorCode='local_model_disk')
        raise SystemExit(1)
    emit(phase='downloading_dependency', artifact=model_id, totalBytes=size, completedBytes=0)
    path = hf_hub_download(repo_id=model_id, revision=revision, filename=filename)
    if Path(path).stat().st_size != size:
        raise ValueError(filename)


def fetch_model_info(model_info: Callable[..., Metadata], repo: str, revision: str) -> Metadata:
    for delay in (1, 2, None):
        try:
            info = model_info(repo, revision=revision, files_metadata=True)
            if len(revision) == 40 and getattr(info, 'sha', None) != revision:
                raise ValueError('Model revision mismatch')
            return info
        except httpx.HTTPStatusError as exc:
            if delay is None or exc.response.status_code not in (502, 503, 504):
                raise
        except httpx.TransportError:
            if delay is None:
                raise
        time.sleep(delay)


def download(repo, revision, dependencies=()):
    from huggingface_hub import HfApi, snapshot_download, try_to_load_from_cache
    from tqdm.auto import tqdm

    emit(artifact=repo, phase='resolving_files')
    api = HfApi()
    artifacts = [(repo, fetch_model_info(api.model_info, repo, revision or 'main'))]
    artifacts.extend((item['modelId'], fetch_model_info(api.model_info, item['modelId'], item['revision']))
                     for item in dependencies)
    sizes = {artifact: (sum(item.size or 0 for item in info.siblings),
                        sum(item.size or 0 for item in info.siblings
                            if isinstance(try_to_load_from_cache(artifact, item.rfilename, revision=info.sha), str)))
             for artifact, info in artifacts}
    needed = sum(total - cached for total, cached in sizes.values())
    cache = Path(os.environ['HF_HUB_CACHE'])
    cache.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(cache).free < needed + 1024 ** 3:
        emit(errorCode='local_model_disk')
        raise SystemExit(1)
    tracker = DownloadProgress(sizes)
    emit(artifact=repo, revision=artifacts[0][1].sha, totalBytes=sum(total for total, _ in sizes.values()))
    stopped = threading.Event()
    def heartbeat():
        while not stopped.wait(1):
            tracker.publish()
    reporter = threading.Thread(target=heartbeat, daemon=True)
    reporter.start()
    primary_snapshot = None
    try:
        for index, (artifact, info) in enumerate(artifacts):
            tracker.select(artifact, 'downloading_weights' if index == 0 else 'downloading_dependency')
            tracker.publish()

            class Progress(tqdm):
                def __init__(self, *args, **kwargs):
                    description = kwargs.get('desc') or ''
                    self.channel = ('transfer' if description == 'Downloading bytes' else
                                    'reconstruct' if description.startswith('Reconstructing') else None)
                    kwargs.update(disable=False, file=io.StringIO())
                    super().__init__(*args, **kwargs)
                    self.last_report = 0.0

                def update(self, n=1):
                    with self.get_lock():
                        self.n += n or 0
                        if self.channel:
                            tracker.update(artifact, self.channel, self.n)
                    if self.channel and time.monotonic() - self.last_report > .5:
                        tracker.publish()
                        self.last_report = time.monotonic()

            path = snapshot_download(artifact, revision=info.sha, max_workers=2, tqdm_class=Progress)
            if not info.siblings or any(not (Path(path) / item.rfilename).is_file() or
                   (item.size is not None and (Path(path) / item.rfilename).stat().st_size != item.size)
                   for item in info.siblings):
                raise ValueError('Incomplete model snapshot')
            tracker.finish(artifact)
            if index == 0:
                primary_snapshot = str(Path(path).resolve())
        tracker.select(repo, 'finalizing_download')
        tracker.publish()
    finally:
        stopped.set()
        reporter.join(timeout=2)
    emit(artifact=repo, snapshot=primary_snapshot, revision=artifacts[0][1].sha)


def serve(args, *, forward_stdout=False):
    child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if forward_stdout else sys.stderr,
                             stderr=sys.stderr, start_new_session=True)
    emit(childPid=child.pid)
    stopped = threading.Event()
    def watch_parent():
        while os.read(sys.stdin.fileno(), 1):
            pass
        stopped.set()
    threading.Thread(target=watch_parent, daemon=True).start()
    output_thread = None
    if forward_stdout:
        def forward():
            while chunk := os.read(child.stdout.fileno(), 65536):
                os.write(sys.stdout.fileno(), chunk)
        output_thread = threading.Thread(target=forward, daemon=True)
        output_thread.start()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    try:
        while child.poll() is None and not stopped.wait(0.2):
            pass
    finally:
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait()
        if output_thread:
            output_thread.join(timeout=2)
    return child.returncode if not stopped.is_set() else 0


def remove_revision(model_id: str, revision: str) -> None:
    from huggingface_hub import scan_cache_dir

    root = Path(os.environ['HF_HUB_CACHE']).resolve()
    directory = root / ('models--' + model_id.replace('/', '--'))
    cache = scan_cache_dir(root)
    repo = next((item for item in cache.repos if item.repo_path == directory), None)
    if not repo or directory.is_symlink() or repo.repo_id != model_id:
        raise ValueError(model_id)
    snapshot = directory / 'snapshots' / revision
    if snapshot.resolve() != snapshot or not snapshot.is_dir():
        raise ValueError(revision)
    selected = next((item for item in repo.revisions if item.snapshot_path == snapshot), None)
    if not selected:
        raise ValueError(revision)
    plan = cache.delete_files(*selected.files)
    for path in plan.files:
        if not path.parent.resolve().is_relative_to(snapshot):
            raise ValueError(revision)
    for path in plan.blobs:
        if path.parent.resolve() != directory / 'blobs' or path.is_dir():
            raise ValueError(revision)
    plan.execute()
    for folder in sorted(snapshot.rglob('*'), reverse=True):
        if folder.is_dir() and not folder.is_symlink():
            folder.rmdir()
    snapshot.rmdir()
    if any(path.exists() or path.is_symlink() for path in plan.blobs):
        raise OSError(revision)


def hub_command(args):
    try:
        if args[0] == 'download':
            download(args[1], args[2], json.loads(args[3]) if len(args) > 3 else ())
        else:
            adapter = json.loads(args[1])
            download_adapter(adapter['modelId'], adapter['revision'], adapter['file'], adapter['bytes'])
    except Exception as error:
        status = getattr(getattr(error, 'response', None), 'status_code', None)
        if (isinstance(error, (ValueError, httpx.HTTPError, ConnectionError, TimeoutError))
                or (isinstance(error, RuntimeError) and 'CAS service error' in str(error))
                or type(error).__module__.startswith(('huggingface_hub.', 'httpx2.', 'httpcore.'))):
            emit(sourceFailure=status or 0)
        raise


if __name__ == '__main__':
    if sys.argv[1] in ('download', 'download-adapter'):
        hub_command(sys.argv[1:])
    elif sys.argv[1] == 'remove-revision':
        remove_revision(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == 'verify':
        expected = json.loads(sys.argv[2])
        verify_runtime(expected)
        if 'vllm-metal' in expected:
            install_metal_extensions()
    elif sys.argv[1] == 'serve':
        raise SystemExit(serve(sys.argv[2:]))
    elif sys.argv[1] == 'run':
        raise SystemExit(serve(sys.argv[2:], forward_stdout=True))
