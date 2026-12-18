from contextlib import AbstractAsyncContextManager, AbstractContextManager
from typing import Protocol


class Execution(Protocol):
    phases: dict[tuple[str, str], str]

    def gpu_slot(self, key: str) -> AbstractAsyncContextManager: ...
    def cloud_slot(self, key: str) -> AbstractAsyncContextManager: ...
    def download_slot(self) -> AbstractAsyncContextManager: ...
    def registration(self, key: tuple[str, str]) -> AbstractContextManager: ...


def provider_slot(scheduler: Execution, config: dict):
    key = (config.get('baseURL') or config.get('url') or config.get('protocol') or 'default').rstrip('/')
    protocol = config.get('protocol') or ''
    if (protocol in {'vllm_omni', 'comfyui'} or protocol.startswith('vllm_omni_')
            or (protocol == 'openai' and config.get('kind') in {'image', 'audio'}
                and config.get('connectionType') == 'self_hosted')):
        return scheduler.gpu_slot(key)
    return scheduler.cloud_slot(key)


def live_snapshot(projects, snapshot):
    scheduler = getattr(projects, 'execution', None)
    if not scheduler or not scheduler.phases:
        return snapshot

    def overlay(job):
        phase = scheduler.phases.get((str(job.projectId), str(job.id)))
        if phase and job.status == 'running':
            return job.model_copy(update={'phase': phase})
        return job

    return snapshot.model_copy(update={'jobs': tuple(map(overlay, snapshot.jobs))})
