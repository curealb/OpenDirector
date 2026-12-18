from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

import httpx


@dataclass(frozen=True)
class PendingDownload:
    suffix: str
    url: str = field(repr=False)


class DownloadPool:
    def __init__(self):
        self.idle = {}

    @asynccontextmanager
    async def client(self, options):
        key = (options.get('trust_env', True), options.get('follow_redirects', False))
        bucket = self.idle.setdefault(key, [])
        client = bucket.pop() if bucket else httpx.AsyncClient(**options)
        try:
            yield client
        finally:
            client.cookies.clear()
            bucket.append(client)

    async def close(self):
        for clients in self.idle.values():
            while clients:
                await clients.pop().aclose()


_sink = ContextVar('generation_download_sink', default=None)
_pool = ContextVar('generation_download_clients', default=None)


@contextmanager
def download_target(pool, sink):
    pool_token = _pool.set(pool)
    token = _sink.set(sink)
    try:
        yield
    finally:
        _sink.reset(token)
        _pool.reset(pool_token)


def download_client(*, pinned=False, **options):
    pool = _pool.get()
    if pinned:
        return httpx.AsyncClient(**options, limits=httpx.Limits(max_keepalive_connections=0))
    if pool is None or options.get('transport') is not None:
        return httpx.AsyncClient(**options)
    return pool.client(options)


def download_sink():
    return _sink.get()
