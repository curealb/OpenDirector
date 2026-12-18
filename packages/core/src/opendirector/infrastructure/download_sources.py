from pathlib import Path
import re
from tempfile import TemporaryDirectory
import tomllib
from urllib.parse import urlsplit

from opendirector.local_download_sources import (
    LOCKED, ORIGINS, SourceRoute, load_policy, read_health, record_health,
)


def locked_files(lock: str) -> dict[str, list[str]]:
    files = {}
    for package in tomllib.loads(lock)['package']:
        for item in [*package.get('wheels', []), package.get('sdist', {})]:
            if not re.fullmatch('sha256:[0-9a-f]{64}', item.get('hash', '')):
                continue
            url = item.get('url', package['source'].get('url', ''))
            for name in LOCKED:
                origin = ORIGINS[name]
                if url.startswith(origin):
                    files.setdefault(name, []).append(url)
    return files


def routed_lock(lock, files, routes):
    replacements = {url: prefix + url[len(ORIGINS[name]):]
                    for name, prefix in routes.items() for url in files[name]}
    return re.sub(r'"https://[^"]+"', lambda m: '"' + replacements.get(m[0][1:-1], m[0][1:-1]) + '"', lock)


def probe_sample(name, urls, error, cached):
    prefix = cached.get(name, ORIGINS[name])
    for url in urls:
        if (prefix + url[len(ORIGINS[name]):]).encode().lower() in error:
            return url
    return next((url for url in urls if url.endswith('-py3-none-any.whl')), urls[0])


def write_project(project, temp, lock, files, routes):
    if all(prefix == ORIGINS[name] for name, prefix in routes.items()):
        return project
    (temp / 'pyproject.toml').write_bytes((project / 'pyproject.toml').read_bytes())
    (temp / 'uv.lock').write_text(routed_lock(lock, files, routes), encoding='utf-8')
    return temp


def log_tail(log, offset):
    if not log.exists():
        return b''
    with log.open('rb') as stream:
        stream.seek(max(offset, log.stat().st_size - 16384))
        return stream.read()


async def sync_runtime(root, project, install, *, managed=None):
    log = root / 'logs' / 'runtime.log'
    policy = load_policy(root)
    lock = (project / 'uv.lock').read_text(encoding='utf-8')
    files = locked_files(lock)
    health_path = root / 'source-health.json'
    _, last = read_health(health_path)
    with TemporaryDirectory(dir=root) as directory:
        temp = Path(directory)
        cached = {name: last[name] for name in files if last.get(name) in policy.mirrors[name]}
        offset = log.stat().st_size if log.exists() else 0
        try:
            await install(write_project(project, temp, lock, files, cached), True)
            return
        except RuntimeError:
            error = log_tail(log, offset).lower()
            if b'offline mode' not in error and b'--offline' not in error and b'network connectivity is disabled' not in error:
                raise
        choices = {name: SourceRoute(root, name, probe_sample(name, urls, error, cached), policy)
                   for name, urls in files.items()}
        if managed and policy.mirrors['python'] and b'managed python download' in error:
            sample = await managed()
            if sample:
                choices['python'] = SourceRoute(root, 'python', sample, policy)
        routes = {name: await route.next() for name, route in choices.items()}
        while True:
            locked = {key: routes[key] for key in files}
            selected = write_project(project, temp, lock, files, locked)
            with log.open('ab') as stream:
                hosts = {k: urlsplit(v).hostname for k, v in routes.items()}
                stream.write(f'\ndownload-sources: {hosts}\n'.encode())
                offset = stream.tell()
            try:
                if 'python' in routes:
                    await install(selected, False, routes['python'])
                else:
                    await install(selected, False)
                record_health(health_path, read_health(health_path)[0], locked)
                return
            except RuntimeError:
                error = log_tail(log, offset)
                failed = next((name for name, prefix in routes.items() if prefix.encode() in error), None)
                if failed is None:
                    raise
                replacement = await choices[failed].next(missing=bool(re.search(rb'\b404\b', error)))
                if not replacement:
                    raise
                routes[failed] = replacement
