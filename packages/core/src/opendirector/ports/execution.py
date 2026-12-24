from contextlib import AbstractAsyncContextManager, AbstractContextManager
from contextvars import ContextVar
from typing import Protocol

GENERATION_ACTIVITY: ContextVar = ContextVar('generation_activity', default=None)


def report_generation_activity(*, stage: str | None = None, confirmed: bool = True, clear_stage: bool = False,
                               confirmed_at: int | None = None) -> None:
    reporter = GENERATION_ACTIVITY.get()
    if reporter is not None:
        reporter(stage=stage, confirmed=confirmed, clear_stage=clear_stage, confirmed_at=confirmed_at)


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
    phases = getattr(scheduler, 'phases', None) or {}
    activity = getattr(scheduler, 'activity', None) or {}
    if not phases and not activity:
        return snapshot

    def overlay(job):
        key = (str(job.projectId), str(job.id))
        changes = {}
        phase = phases.get(key)
        if phase and job.status == 'running':
            changes['phase'] = phase
        info = activity.get(key)
        if info and job.status == 'running':
            if info.get('stage') in {'queued', 'running'}:
                changes['liveStage'] = info['stage']
            if isinstance(info.get('confirmedAt'), int) and info['confirmedAt'] >= 0:
                changes['liveConfirmedAt'] = info['confirmedAt']
        return job.model_copy(update=changes) if changes else job

    return snapshot.model_copy(update={'jobs': tuple(map(overlay, snapshot.jobs))})
