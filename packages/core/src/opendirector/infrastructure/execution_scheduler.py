import asyncio
from contextlib import asynccontextmanager
import hashlib
import os
from pathlib import Path
import threading
import time
from weakref import WeakValueDictionary

from filelock import FileLock, Timeout

from opendirector.infrastructure.directories import directory


def rate_limited(error):
    details = getattr(error, 'details', None)
    if details is not None:
        return details.category == 'rate_limit'
    return getattr(error, 'status', None) == 429


class CloudBucket:
    def __init__(self, ceiling):
        self.condition = asyncio.Condition()
        self.limit = self.ceiling = ceiling
        self.active = self.successes = 0
        self.resume_at = 0.0

    @asynccontextmanager
    async def slot(self):
        while True:
            async with self.condition:
                await self.condition.wait_for(lambda: self.active < self.limit)
                delay = self.resume_at - time.monotonic()
                if delay <= 0:
                    self.active += 1
                    break
            await asyncio.sleep(delay)
        try:
            yield
        except Exception as error:
            if rate_limited(error):
                self.successes = 0
                self.limit = max(1, self.limit // 2)
                self.resume_at = time.monotonic() + 1.5
            raise
        else:
            self.successes += 1
            if self.successes >= 3:
                self.limit = min(self.ceiling, self.limit + 1)
                self.successes = 0
        finally:
            async with self.condition:
                self.active -= 1
                self.condition.notify_all()


class ExecutionScheduler:
    def __init__(self, state_dir: Path, *, cloud=None, downloads=3):
        self.folder = state_dir / 'creation-job-locks'
        if cloud is None:
            value = os.getenv('OPENDIRECTOR_CLOUD_CONCURRENCY', '')
            cloud = int(value) if value in {'2', '3', '4'} else 3
        self.ceiling = max(2, min(4, cloud))
        self.buckets = {}
        self.phases = {}
        self.activity = {}
        self.local = {}
        self.downloads = asyncio.Semaphore(max(1, downloads))
        self.registrations = WeakValueDictionary()
        self.guard = threading.Lock()

    def cloud_slot(self, key):
        if key not in self.buckets:
            self.buckets[key] = CloudBucket(self.ceiling)
        return self.buckets[key].slot()

    @asynccontextmanager
    async def gpu_slot(self, key):
        key = key.rstrip('/')
        async with self.local.setdefault(key, asyncio.Lock()):
            directory(self.folder).mkdir(exist_ok=True)
            digest = hashlib.sha256(key.encode()).hexdigest()
            lock = FileLock(self.folder / f'service-{digest}.lock', timeout=0, thread_local=False)
            while True:
                try:
                    lock.acquire()
                    break
                except Timeout:
                    await asyncio.sleep(.1)
            try:
                yield
            finally:
                lock.release()

    def registration(self, key):
        with self.guard:
            return self.registrations.setdefault(key, threading.Lock())

    def download_slot(self):
        return self.downloads
