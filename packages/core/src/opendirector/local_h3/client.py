"""Minimal ComfyUI HTTP client for the managed runtime."""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx

from opendirector.local_h3.errors import LocalH3Error
from opendirector.ports.execution import report_generation_activity

VIDEO_SUFFIXES = ('.mp4', '.webm', '.mkv', '.mov')


def _now_ms() -> int:
    return int(time.time() * 1000)


class ComfyUIClient:
    def __init__(self, base_url: str, *, client: httpx.AsyncClient | None = None, token: str = ''):
        self.base_url = base_url.rstrip('/')
        self._client = client
        self.token = token

    def _headers(self) -> dict:
        return {'X-OpenDirector-Token': self.token} if self.token else {}

    @asynccontextmanager
    async def _session(self):
        if self._client is not None:
            yield self._client
            return
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10), trust_env=False) as client:
            yield client

    async def system_stats(self) -> dict:
        async with self._session() as client:
            response = await client.get(f'{self.base_url}/system_stats', headers=self._headers())
            response.raise_for_status()
            return response.json()

    async def upload_image(self, filename: str, data: bytes) -> str:
        async with self._session() as client:
            response = await client.post(f'{self.base_url}/upload/image',
                                         files={'image': (filename, data, 'application/octet-stream')},
                                         data={'overwrite': 'true'}, headers=self._headers())
            if response.status_code >= 400:
                raise LocalH3Error('local_h3_prompt', detail=response.text[:300])
            value = response.json()
            subfolder = value.get('subfolder') or ''
            name = value.get('name') or filename
            return f'{subfolder}/{name}' if subfolder else name

    async def queue_prompt(self, prompt: dict, client_id: str) -> str:
        async with self._session() as client:
            response = await client.post(f'{self.base_url}/prompt',
                                         json={'prompt': prompt, 'client_id': client_id}, headers=self._headers())
            if response.status_code >= 400:
                try:
                    detail = json.dumps(response.json().get('node_errors') or response.json())[:400]
                except (ValueError, AttributeError):
                    detail = response.text[:400]
                raise LocalH3Error('local_h3_prompt', detail=detail)
            value = response.json()
            confirmed_at = _now_ms()
            prompt_id = value.get('prompt_id') if isinstance(value, dict) else None
            if not isinstance(prompt_id, str) or not prompt_id:
                raise LocalH3Error('local_h3_prompt', detail='missing prompt_id')
            report_generation_activity(confirmed_at=confirmed_at)
            return prompt_id

    async def history(self, prompt_id: str) -> dict | None:
        async with self._session() as client:
            response = await client.get(f'{self.base_url}/history/{prompt_id}', headers=self._headers())
            response.raise_for_status()
            value = response.json()
            confirmed_at = _now_ms()
            if value is None:
                value = {}
            if not isinstance(value, dict):
                report_generation_activity(clear_stage=True, confirmed=False)
                raise LocalH3Error('local_h3_generation', detail='malformed history response')
            report_generation_activity(confirmed_at=confirmed_at)
            return value.get(prompt_id)

    async def queue_stage(self, prompt_id: str) -> str | None:
        try:
            async with self._session() as client:
                response = await client.get(f'{self.base_url}/queue', headers=self._headers())
                response.raise_for_status()
                value = response.json()
                confirmed_at = _now_ms()
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            report_generation_activity(clear_stage=True, confirmed=False)
            return None
        if not isinstance(value, dict):
            report_generation_activity(clear_stage=True, confirmed=False)
            return None
        for key, stage in (('queue_running', 'running'), ('queue_pending', 'queued')):
            items = value.get(key)
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    candidate = item.get('prompt_id')
                elif isinstance(item, (list, tuple)) and len(item) > 1:
                    candidate = item[1]
                else:
                    candidate = None
                if candidate == prompt_id:
                    report_generation_activity(stage=stage, confirmed_at=confirmed_at)
                    return stage
        report_generation_activity(clear_stage=True, confirmed=False)
        return None

    async def wait(self, prompt_id: str, *, poll: float = 2.0, timeout: float = 3600.0) -> dict:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            entry = await self.history(prompt_id)
            if entry:
                status = entry.get('status') or {}
                if status.get('status_str') == 'error':
                    raise LocalH3Error('local_h3_generation', detail=_error_text(status))
                if status.get('completed'):
                    report_generation_activity(clear_stage=True, confirmed=False)
                    return entry
            await self.queue_stage(prompt_id)
            await asyncio.sleep(poll)
        raise LocalH3Error('local_h3_generation', detail='timeout')

    async def view(self, filename: str, subfolder: str = '', folder: str = 'output') -> bytes:
        async with self._session() as client:
            response = await client.get(f'{self.base_url}/view',
                                        params={'filename': filename, 'subfolder': subfolder, 'type': folder},
                                     headers=self._headers())
            response.raise_for_status()
            return response.content

    async def interrupt(self) -> None:
        async with self._session() as client:
            await client.post(f'{self.base_url}/interrupt', headers=self._headers())

    async def cancel(self, prompt_id: str) -> bool:
        """Cancel exactly one job; queued jobs are dequeued, running ones interrupted."""
        async with self._session() as client:
            response = await client.post(f'{self.base_url}/api/jobs/{prompt_id}/cancel', headers=self._headers())
            if response.status_code >= 400:
                raise LocalH3Error('local_h3_generation', detail=response.text[:300])
            return bool((response.json() or {}).get('cancelled'))


def _error_text(status: dict) -> str:
    for item in status.get('messages') or []:
        if isinstance(item, (list, tuple)) and len(item) == 2 and item[0] == 'execution_error':
            value = item[1] if isinstance(item[1], dict) else {}
            return str(value.get('exception_message') or value.get('exception_type') or 'execution error')[:300]
    return 'execution error'


def video_outputs(entry: dict) -> list[dict[str, Any]]:
    """Collect saved video descriptors from a history entry, any output node."""
    found = []
    for output in (entry.get('outputs') or {}).values():
        for key in ('images', 'videos', 'gifs'):
            for item in output.get(key) or []:
                filename = item.get('filename') if isinstance(item, dict) else None
                if filename and Path(filename).suffix.lower() in VIDEO_SUFFIXES:
                    found.append(item)
    return found
