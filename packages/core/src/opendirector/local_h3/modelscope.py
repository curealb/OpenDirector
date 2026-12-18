"""ModelScope repository access with resumable parallel downloads.

ModelScope serves repository files through
``/models/{repo}/resolve/{revision}/{path}``. That endpoint redirects to a
signed CDN URL which honours byte ranges, so large safetensors files are
fetched over several connections and resumed after an interruption. Every
chunk is written into a sparse ``.part`` file tracked by a sidecar manifest,
and the finished file is checked against the pinned SHA-256.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import httpx

from opendirector.local_download_sources import ORIGINS
from opendirector.local_h3.errors import LocalH3Error

CHUNK_BYTES = 32 * 1024 ** 2
WORKERS = 6
RETRIES = 5


@dataclass(frozen=True)
class RemoteFile:
    path: str
    size: int
    sha256: str


def list_files(client: httpx.Client, repo: str, revision: str, root: str = '',
               endpoint: str = ORIGINS['modelscope']) -> list[RemoteFile]:
    response = client.get(f'{endpoint}/api/v1/models/{repo}/repo/files',
                          params={'Revision': revision, 'Root': root})
    response.raise_for_status()
    payload = response.json()
    data = payload.get('Data') or {}
    files = []
    for item in data.get('Files') or []:
        if item.get('Type') != 'blob':
            continue
        files.append(RemoteFile(item['Path'], int(item.get('Size') or 0), item.get('Sha256') or ''))
    return files


def resolve_url(repo: str, revision: str, path: str, endpoint: str = ORIGINS['modelscope']) -> str:
    return f'{endpoint}/models/{repo}/resolve/{revision}/{path}'


def sha256_file(path: Path, block: int = 8 * 1024 ** 2) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        while chunk := handle.read(block):
            digest.update(chunk)
    return digest.hexdigest()


def verify(path: Path, size: int, sha256: str) -> bool:
    return path.is_file() and path.stat().st_size == size and sha256_file(path) == sha256


def _chunks(size: int, chunk_bytes: int) -> list[tuple[int, int, int]]:
    return [(index, start, min(start + chunk_bytes, size) - 1)
            for index, start in enumerate(range(0, size, chunk_bytes))]


def _load_meta(part: Path, size: int, sha256: str) -> list[list[int]]:
    meta = part.with_name(part.name + '.json')
    if not meta.is_file():
        return []
    try:
        value = json.loads(meta.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    if value.get('size') != size or value.get('sha256') != sha256:
        return []
    return [list(item) for item in value.get('done') or []]


def _write_meta(part: Path, size: int, sha256: str, done: list[list[int]]) -> None:
    meta = part.with_name(part.name + '.json')
    temporary = meta.with_name(meta.name + '.tmp')
    temporary.write_text(json.dumps({'size': size, 'sha256': sha256, 'done': done}), encoding='utf-8')
    os.replace(temporary, meta)


def _range_target(client: httpx.Client, url: str, size: int) -> str:
    """Follow the ModelScope redirect once; the signed CDN URL serves ranges."""
    with client.stream('GET', url, headers={'Range': 'bytes=0-0'}) as response:
        if response.status_code != 206:
            raise LocalH3Error('local_h3_download', path=Path(url).name)
        content_range = response.headers.get('content-range', '')
        _, separator, total = content_range.rpartition('/')
        total = total.strip()
        if not separator or not total.isascii() or not total.isdigit() or int(total) != size:
            raise LocalH3Error('local_h3_download', path=Path(url).name)
        return str(response.url)


def _fetch_range(client: httpx.Client, url: str, start: int, end: int, part: Path) -> int:
    last_error: Exception | None = None
    expected = end - start + 1
    for attempt in range(RETRIES):
        try:
            with client.stream('GET', url, headers={'Range': f'bytes={start}-{end}'}) as response:
                if response.status_code != 206:
                    raise httpx.HTTPStatusError('range not satisfied',
                                                request=response.request, response=response)
                written = 0
                with part.open('r+b') as handle:
                    handle.seek(start)
                    for block in response.iter_bytes(1024 * 1024):
                        handle.write(block)
                        written += len(block)
                if written != expected:
                    raise OSError(f'short range body: {written} != {expected}')
                return written
        except (httpx.HTTPError, OSError) as error:
            last_error = error
            time.sleep(min(2 ** attempt, 10))
    raise LocalH3Error('local_h3_download', path=part.name) from last_error


def download(client: httpx.Client, url: str, destination: Path, *, size: int, sha256: str,
             workers: int = WORKERS, chunk_bytes: int = CHUNK_BYTES,
             progress: Callable[[int, int], None] | None = None,
             cancel: threading.Event | None = None) -> str:
    """Download one immutable artifact; returns 'reused' or 'downloaded'."""
    if verify(destination, size, sha256):
        if progress:
            progress(size, size)
        return 'reused'
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_name(destination.name + '.part')
    final_url = url if url.startswith(ORIGINS['huggingface'] + '/') else _range_target(client, url, size)
    done = _load_meta(part, size, sha256)
    if not part.is_file() or part.stat().st_size != size:
        done = []
        with part.open('wb') as handle:
            handle.truncate(size)
        _write_meta(part, size, sha256, done)
    done_indexes = {item[0] for item in done}
    pending = [item for item in _chunks(size, chunk_bytes) if item[0] not in done_indexes]
    transferred = sum(item[2] - item[1] + 1 for item in done)
    lock = threading.Lock()

    if progress:
        progress(transferred, size)

    def work(chunk: tuple[int, int, int]) -> None:
        nonlocal transferred
        index, start, end = chunk
        written = _fetch_range(client, final_url, start, end, part)
        with lock:
            done.append([index, start, end])
            done.sort()
            _write_meta(part, size, sha256, done)
            transferred += written
            if progress:
                progress(min(transferred, size), size)

    limit = max(1, workers)
    with ThreadPoolExecutor(max_workers=limit) as pool:
        queue = iter(pending)
        active: set[Future] = set()
        failure: BaseException | None = None

        def fill() -> None:
            while len(active) < limit:
                if cancel is not None and cancel.is_set():
                    return
                chunk = next(queue, None)
                if chunk is None:
                    return
                active.add(pool.submit(work, chunk))

        fill()
        while active:
            finished, active = wait(active, return_when=FIRST_COMPLETED)
            for future in finished:
                error = future.exception()
                if error is not None and failure is None:
                    failure = error
            if failure is None and not (cancel is not None and cancel.is_set()):
                fill()
        if cancel is not None and cancel.is_set():
            raise LocalH3Error('local_h3_download', path=destination.name)
        if failure is not None:
            raise failure
    if progress:
        progress(size, size)
    if sha256_file(part) != sha256:
        part.unlink(missing_ok=True)
        part.with_name(part.name + '.json').unlink(missing_ok=True)
        raise LocalH3Error('local_h3_integrity', path=destination.name)
    os.replace(part, destination)
    part.with_name(part.name + '.json').unlink(missing_ok=True)
    return 'downloaded'


def download_all(client: httpx.Client, base: Path, entries: Iterable[tuple[str, str, int, str]],
                 progress: Callable[[int, int], None] | None = None,
                 cancel: threading.Event | None = None) -> dict[str, str]:
    """entries: (relative path, url, size, sha256). Returns path -> status."""
    entries = list(entries)
    total = sum(size for _, _, size, _ in entries)
    finished = 0
    results = {}
    for relative, url, size, sha256 in entries:
        def report(done: int, _size: int, offset=finished) -> None:
            if progress:
                progress(offset + done, total)
        results[relative] = download(client, url, base / relative, size=size, sha256=sha256,
                                     progress=report, cancel=cancel)
        finished += size
    if progress:
        progress(total, total)
    return results
