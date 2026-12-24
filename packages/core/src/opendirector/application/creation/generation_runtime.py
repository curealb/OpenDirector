"""Provider execution, recovery decisions and concurrency without canvas storage."""
import asyncio
from abc import ABC, abstractmethod
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
import time
from opendirector.ports.execution import GENERATION_ACTIVITY, provider_slot
from opendirector.integrations.downloads import PendingDownload, DownloadPool, download_target

import anyio
from filelock import Timeout as StorageLockTimeout
from opendirector.domain.creation.harness_sources import HARNESS_PROTOCOL
from opendirector.domain.projects import ProjectError
from opendirector.domain.generation import GeneratedVideoTooLarge, GenerationError, GenerationFailure
from opendirector.ports.gateway import gateway
from opendirector.integrations.http_settings import MODEL_JOB_CONTEXT
from opendirector.integrations.generation_errors import transport_failure
from opendirector.integrations.providers import GeneratedArtifact, GenerationProviders

async def retry_storage_lock(operation, *args, **kwargs):
    """Retry local reads and replay-safe writes after catalog lock contention."""
    for attempt in range(3):
        try:
            return await asyncio.to_thread(operation, *args, **kwargs)
        except StorageLockTimeout:
            if attempt == 2:
                raise
            await asyncio.sleep(.25 * (attempt + 1))

def _self_hosted_video(task):
    profile = (task.get('referenceInputs') or {}).get('profile', '')
    return task['kind'] == 'video' and (task.get('protocol') in {'vllm_omni', 'comfyui'}
                                        or profile.startswith('vllm-omni-h3') or profile == 'comfyui-h3')


def _remote_video(task):
    return task['kind'] == 'video' and not _self_hosted_video(task)


def _execution_timeout(task):
    if task['kind'] == 'audio' and (task.get('referenceInputs') or {}).get('profile') == 'seed-audio':
        return 3600
    return 4 * 3600 if _self_hosted_video(task) else 1800


class SubmissionCancelled(Exception):
    def __init__(self, phase):
        self.phase = phase


@dataclass
class GenerationJob:
    future: asyncio.Task
    project_id: str
    directory: str
    model_config_id: str | None = None
    finished: asyncio.Event = field(default_factory=asyncio.Event)


class GenerationRuntime(ABC):
    def __init__(self):
        self.jobs: dict[str, GenerationJob] = {}
        self.accepting: dict[tuple[str, str], tuple[str, asyncio.Task]] = {}
        self.cancelled = set()
        self.committing = set()
        self.downloads = DownloadPool()
        self.publish_phase = None
        self.publish_activity = None
        self.live_activity = {}

    def _report(self, task, *, stage=None, confirmed=True, clear_stage=False, confirmed_at=None):
        key = (str(task['projectId']), str(task['id']))
        info = dict(self.live_activity.get(key) or {})
        if stage in {'queued', 'running'}:
            info['stage'] = stage
        elif clear_stage:
            info.pop('stage', None)
        if confirmed:
            info['confirmedAt'] = confirmed_at if confirmed_at is not None else int(time.time() * 1000)
        if info:
            self.live_activity[key] = info
        else:
            self.live_activity.pop(key, None)
        if self.publish_activity:
            self.publish_activity(*key, dict(info) if info else None)

    def _phase(self, task, phase):
        key = (str(task['projectId']), str(task['id']))
        if phase is None:
            self.live_phases.pop(key, None)
            self.live_activity.pop(key, None)
        else:
            self.live_phases[key] = phase
            info = dict(self.live_activity.get(key) or {})
            if phase != 'poll':
                info.pop('stage', None)
            if info:
                self.live_activity[key] = info
            else:
                self.live_activity.pop(key, None)
        if self.publish_phase:
            self.publish_phase(*key, phase)
        if self.publish_activity:
            self.publish_activity(*key, dict(self.live_activity[key]) if key in self.live_activity else None)

    @abstractmethod
    def checkpoint(self, project_id, task, pinned):
        """Persist execution facts through the project's commit boundary."""

    @abstractmethod
    def _result_asset(self, task, directory):
        """Return a verified committed result, if present."""

    @abstractmethod
    def _commit_output(self, task, pinned, suffix, data):
        """Commit the output and apply the project's adoption policy."""

    def _launch(self, task, pinned, config, mode='submit'):
        old = self.jobs.get(task['id'])
        if old and not old.future.done():
            return
        future = asyncio.create_task(self._run(dict(task), pinned, config, mode))
        self.jobs[task["id"]] = GenerationJob(future, task["projectId"], pinned, task.get('modelConfigId'))
        worker = self.jobs[task["id"]]
        def done(completed):
            worker.finished.set()
            if self.jobs.get(task['id']) and self.jobs[task['id']].future is completed:
                self.jobs.pop(task['id'], None)
                self._phase(task, None)
            if not completed.cancelled():
                completed.exception()
        future.add_done_callback(done)


    @staticmethod
    def _technical_check(asset):
        keys = ('kind', 'type', 'size', 'fingerprint', 'width', 'height', 'durationMs', 'frameRate', 'hasAudio', 'sampleRate', 'channels')
        return {'status': 'passed', 'facts': {key: asset[key] for key in keys if asset.get(key) is not None},
                'message': '文件已通过格式和可读取性检查；创意效果、人物一致性及内容质量仍需人工确认。', 'humanReviewRequired': True}


    def recovery(self, task, directory):
        """One decision table for startup and same-task canvas recovery."""
        if task['status'] == 'succeeded':
            return 'done'
        if self._result_asset(task, directory):
            return 'local'
        cache = gateway().results(directory, task['id'])
        metadata = cache.metadata()
        if metadata and gateway().child(cache.directory, 'output').is_file():
            return 'local'
        details = task.get('errorDetails') or {}
        if details.get('providerStatus') in {'failed', 'cancelled', 'expired'}:
            return 'retry'  # The original remote task is confirmed terminal.
        if task.get('externalTaskId') and (task['kind'] == 'video' or task.get('protocol') == 'comfyui'):
            return 'remote'
        if metadata and metadata.get('url'):
            return 'download'
        if task.get('phase') == 'queued' or (details.get('stage') == 'submit' and details.get('providerCode') == 'submission_not_sent'):
            return 'submit'
        if (details.get('stage') == 'submit' and details.get('httpStatus') in {400, 401, 402, 403, 404, 413, 422, 429}
                and details.get('category') not in {'submission_unknown', 'local', 'protocol'}):
            return 'retry'  # An explicit continuation may create a new attempt.
        if task.get('protocol') == 'higgsfield_open':
            submission = cache.submission()
            if submission:
                return 'remote' if submission.get('remote') else 'submit'
        if task.get('protocol') == 'openrouter':
            submission = cache.submission()
            if isinstance(submission, dict) and submission.get('external_id'):
                return 'remote'
        return 'review'

    def _persisted_recovery(self, task, directory):
        recovery = self.recovery(task, directory)
        if recovery == 'remote' and not task.get('externalTaskId'):
            return 'submit'
        return recovery


    async def _produce(self, config, task, submitted, result_ready, cache):
        if hasattr(self.provider, 'generate_all'):
            return tuple(await self.provider.generate_all(config, task, submitted,
                result_ready=result_ready, recovery_cache=cache))
        if task.get('protocol') in {'higgsfield_open', 'opendev_magi', 'sandai_magi', 'openrouter'}:
            suffix, data = await self.provider.generate(config, task, submitted,
                result_ready=result_ready, recovery_cache=cache)
        elif hasattr(self.provider, 'resume_result'):
            suffix, data = await self.provider.generate(config, task, submitted, result_ready=result_ready)
        else:
            suffix, data = await self.provider.generate(config, task, submitted)
        return (GeneratedArtifact(suffix, data),)

    async def _download(self, config, cache, pending, artifact=None):
        sink = (partial(cache.stream, pending.suffix, artifact=artifact)
                if pending.suffix in {'mp4', 'mov', 'webm'} or artifact else None)
        with download_target(self.downloads, sink):
            if not artifact and hasattr(self.provider, 'resume_cached_result'):
                return await self.provider.resume_cached_result(config, pending.suffix, pending.url, cache)
            return await self.provider.resume_result(config, pending.suffix, pending.url)

    async def _resume_artifacts(self, config, task, cache, primary):
        if not hasattr(self.provider, 'resume_artifacts'):
            return ()
        if await asyncio.to_thread(cache.artifacts):
            return ()
        records = await asyncio.to_thread(cache.artifact_locators)
        if not records:
            return ()
        if task['kind'] == 'video':
            extras = []
            for record in records:
                pending = PendingDownload(record['suffix'], record['url'])
                suffix, data = await self._download(config, cache, pending, artifact=record)
                extras.append(GeneratedArtifact(suffix, data, record['role'], record.get('variant'), record.get('track')))
            return extras
        return await self.provider.resume_artifacts(config, task, records, primary=primary)

    async def _save_artifacts(self, cache, extras):
        if extras:
            await asyncio.to_thread(cache.save_artifacts, [
                {'role': item.role, 'variant': item.variant, 'track': item.track,
                 'suffix': item.suffix, 'data': item.data} for item in extras])

    async def _run(self, task, pinned, config, mode='submit'):
        stage = 'save'
        cache = gateway().results(pinned, task['id'], video_limit_mib=self.settings.generated_video_limit_mib)
        trace_token = MODEL_JOB_CONTEXT.set((str(task['projectId']), str(task['id'])))
        def report(*, stage=None, confirmed=True, clear_stage=False, confirmed_at=None):
            self._report(task, stage=stage if task.get('phase') == 'poll' else None,
                         confirmed=confirmed, clear_stage=clear_stage, confirmed_at=confirmed_at)
        activity_token = GENERATION_ACTIVITY.set(report)
        async def save():
            async def write_checkpoint():
                try:
                    await retry_storage_lock(self.checkpoint, task['projectId'], dict(task), pinned)
                except ProjectError as error:
                    if error.code != 'revision_conflict':
                        raise
                    return error
                return None

            # Cancelling to_thread does not stop the underlying write. Drain it
            # before saving the terminal state so an old running receipt cannot
            # overwrite a later cancellation.
            pending = asyncio.create_task(write_checkpoint())
            try:
                conflict = await asyncio.shield(pending)
            except asyncio.CancelledError:
                conflict = await pending
                # An accepted cancel advances the job revision. A stale
                # checkpoint must not replace cancellation with failure.
                if conflict is not None and task['id'] not in self.cancelled:
                    raise conflict
                raise
            if conflict is not None:
                raise conflict

        timer = None
        unbounded_poll = False

        async def submitted(external_id, *, request_id=None):
            nonlocal stage, unbounded_poll
            task["externalTaskId"] = external_id
            if request_id is not None:
                task["providerRequestId"] = request_id
            task['phase'] = 'poll'
            stage = 'save'
            await save()
            stage = 'submit'
            if timer is not None and _remote_video(task):
                timer.reschedule(None)
                unbounded_poll = True

        async def result_ready(suffix, url):
            nonlocal stage, unbounded_poll
            if timer is not None and unbounded_poll:
                timer.reschedule(asyncio.get_running_loop().time() + _execution_timeout(task))
                unbounded_poll = False
            stage = 'save'
            if task.get('klingDraftOutput'):
                await save()
            await asyncio.to_thread(cache.locator, suffix, url)
            stage = 'download'
            if task['kind'] == 'video':
                return PendingDownload(suffix, url)
            self._phase(task, 'download')

        scheduler = self.projects.execution
        try:
            prepared_score = None
            async with AsyncExitStack() as slots:
                if mode in {'submit', 'remote'}:
                    params = task.get('parameters', {})
                    if mode == 'submit' and params.get('score_model') and isinstance(self.provider, GenerationProviders):
                        async with provider_slot(scheduler, params['score_model']), asyncio.timeout(_execution_timeout(task)):
                            task.update(status='running', phase='submit', resumeAllowed=False, error=None, errorDetails=None)
                            await save()
                            stage = 'submit'
                            prepared_score = await self.provider.prepare_score(task, params)
                    slot = (scheduler.gpu_slot(task['baseURL']) if _self_hosted_video(task)
                            else provider_slot(scheduler, config or task))
                    await slots.enter_async_context(slot)
                async with asyncio.timeout(_execution_timeout(task)) as timer:
                    if (_remote_video(task)
                            and (mode == 'remote' or mode == 'submit' and task.get('externalTaskId'))):
                        timer.reschedule(None)
                        unbounded_poll = True
                    if task.get('phase') in {'download', 'save'}:
                        task['phase'] = 'poll' if task.get('externalTaskId') else 'submit'
                    task.update(status="running", resumeAllowed=False, error=None, errorDetails=None)
                    await save()
                    asset = await retry_storage_lock(self._result_asset, task, pinned)
                    cached = await asyncio.to_thread(cache.data, load=task['kind'] != 'video') if asset is None else None
                    extras = ()
                    if asset is None and cached is None:
                        if mode == 'local':
                            raise ProjectError('本地结果缺失，请保留任务并核对；不会重新生成。', 409)
                        if mode == 'download':
                            metadata = cache.metadata()
                            data = PendingDownload(metadata['suffix'], metadata['url'])
                        else:
                            stage = 'poll' if task.get('externalTaskId') else 'submit'
                            task['phase'] = stage
                            await save()
                            inputs = task if prepared_score is None else dict(task, preparedScore=prepared_score)
                            produced = await self._produce(config, inputs, submitted, result_ready, cache)
                            if task.get('runningHubSucceededAt') or (task.get('klingDraftOutput')
                                    and not isinstance(produced[0].data, PendingDownload)):
                                await save()
                            suffix, data = produced[0].suffix, produced[0].data
                            extras = produced[1:]
                    elif cached:
                        suffix, data = cached
                        if task['protocol'] == HARNESS_PROTOCOL:
                            model = (cache.metadata() or {}).get('harnessExecutionModelId')
                            if isinstance(model, str) and model.strip() and len(model) <= 200 and model.isprintable():
                                task['harnessExecutionModelId'] = model
                    await slots.aclose()
                    if asset is None and (isinstance(data, PendingDownload) or cached):
                        stage = 'download'
                        if unbounded_poll:
                            timer.reschedule(asyncio.get_running_loop().time() + _execution_timeout(task))
                        async with scheduler.download_slot():
                            if isinstance(data, PendingDownload):
                                self._phase(task, 'download')
                                if task['kind'] == 'video':
                                    siblings = await self._resume_artifacts(config, task, cache, None)
                                    await self._save_artifacts(cache, siblings)
                                suffix, data = await self._download(config, cache, data)
                            if cached or task['kind'] != 'video':
                                extras = await self._resume_artifacts(config, task, cache, GeneratedArtifact(suffix, data))
                # Preserve complete bytes before catalog/link writes. Cancellation
                # waits for local commit; recovery reconciles partial commits.
                with anyio.CancelScope(shield=True):
                    if task["id"] in self.cancelled:
                        raise asyncio.CancelledError()
                    self.committing.add(task["id"])
                    stage = 'save'
                    if asset is None and (cached is None or extras):
                        self._phase(task, 'save')
                        await self._save_artifacts(cache, extras)
                        if cached is None and data is not None:
                            if isinstance(data, Path):
                                if data != cache.directory / 'output':
                                    raise ProjectError('生成结果未写入任务缓存。', 409)
                            else:
                                if model := task.get('harnessExecutionModelId'):
                                    await asyncio.to_thread(cache.save, suffix, data, harness_execution_model_id=model)
                                else:
                                    await asyncio.to_thread(cache.save, suffix, data)
                    try:
                        asset = await retry_storage_lock(self._commit_output, task, pinned, suffix if asset is None else None, data if asset is None else None)
                    except BaseException:
                        if task.get('phase') == 'adopt':
                            stage = 'adopt'
                        raise
                    task.update(status="succeeded", assetId=asset["id"], phase='complete', recovery='done')
        except SubmissionCancelled as stopped:
            task.update(status='cancelled', phase=stopped.phase, resumeAllowed=False)
            if task['protocol'] == HARNESS_PROTOCOL:
                task['cancelRequested'] = True
        except asyncio.CancelledError:
            task["status"] = "cancelled" if task["id"] in self.cancelled else "interrupted"
            task['resumeAllowed'] = False
            if (task['status'] == 'cancelled' and mode == 'submit' and task['phase'] == 'submit'
                    and task['protocol'] == HARNESS_PROTOCOL and not task.get('harnessDispatchAdmitted')):
                task.update(phase='queued', cancelRequested=True)
            else:
                task["error"] = "已停止本地生成；已提交任务和费用需在服务控制台核对。" if task["status"] == "cancelled" else "服务中断；有供应商任务 ID 的视频将在重启后查询，其他任务不会自动重复提交。"
            if task["status"] == "cancelled" and task["externalTaskId"]:
                try:
                    cancel_config = config or self.configs.resolve(task['modelConfigId'], task['kind'])
                    if cancel_config['url'] != task['baseURL'] or cancel_config['modelId'] != task['model'] or task.get('protocol') and cancel_config.get('protocol') != task['protocol']:
                        raise ProjectError('原模型配置已变化，供应商取消未确认。', 409)
                    if task.get('protocol') == 'higgsfield_open':
                        await self.provider.cancel(cancel_config, task["externalTaskId"], recovery_cache=cache)
                    else:
                        result = await self.provider.cancel(cancel_config, task["externalTaskId"])
                        if result == 'confirmed':
                            task['remoteCancellation'] = 'confirmed'
                    task["error"] = "已请求取消供应商任务，实际取消与费用以服务控制台为准。"
                except (ProjectError, OSError) as failure:
                    task["error"] = "本地已停止，供应商取消未确认，请在控制台核对任务。"
                    # Cancellation confirmation is distinct from local stop.
                    # Never infer a refund or a successful remote cancellation.
                    task['errorDetails'] = (failure.details if isinstance(failure, GenerationError) else GenerationFailure(
                        category='temporary', stage='cancel', message='供应商取消未确认。',
                        suggestion='请在控制台核对原任务、取消状态及费用。')).model_dump(mode='json')
        except (ProjectError, OSError, TimeoutError) as failure:
            task["status"] = "interrupted" if isinstance(failure, TimeoutError) or getattr(failure, "status", None) in {503, 504} else "failed"
            task["error"] = (str(failure) if isinstance(failure, ProjectError) else
                "等待超过允许时长，本地已停止查询；已提交的云端任务未自动取消，请恢复原任务继续查询，或取消云端任务。"
                if isinstance(failure, TimeoutError) and task.get('externalTaskId') and stage not in {'save', 'adopt'} else
                "生成或本地保存失败，请检查服务和磁盘；不会自动重新提交。")
            if isinstance(failure, GenerationError):
                details = failure.details
                if details.stage == 'check':
                    task['technicalCheck'] = {'status': 'failed', 'facts': {}, 'message': details.message, 'humanReviewRequired': True}
            elif isinstance(failure, GeneratedVideoTooLarge):
                details = GenerationFailure(category='local', stage=stage, httpStatus=413, message=task['error'],
                    videoSaveLimit=failure.video_save_limit,
                    suggestion='请在通用设置里调高上限，再恢复原任务。 / Raise the limit in General settings and resume the original job.')
            elif isinstance(failure, TimeoutError) and stage not in {'save', 'adopt'}:
                details = transport_failure('poll' if task.get('externalTaskId') else stage, timeout=True).details
                if task.get('externalTaskId'):
                    details = details.model_copy(update={'message': task['error']})
            else:
                refused_input = stage not in {'save', 'adopt'} and getattr(failure, 'status', None) == 422
                details = GenerationFailure(
                    category='local' if stage in {'save', 'adopt'} else 'input' if refused_input else 'provider',
                    stage=stage, message=task['error'],
                    suggestion='请检查本地项目、磁盘和采用状态，保留已有结果。' if stage in {'save', 'adopt'}
                    else '请调整提示词、参数或参考素材后重新提交。' if refused_input
                    else '请核对原任务和模型服务后再处理。')
            task['errorDetails'] = details.model_dump(mode='json')
        except Exception:
            # Do not leak provider responses, signed download URLs or credentials.
            task.update(status="failed", error="生成结果处理失败，请检查服务协议；不会自动重新提交。")
            task['errorDetails'] = GenerationFailure(category='local' if stage in {'save', 'adopt'} else 'protocol', stage=stage,
                message=task['error'], suggestion='请检查本地项目和保存结果。' if stage in {'save', 'adopt'} else '请核对原任务和接口协议。').model_dump(mode='json')
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    if task['status'] != 'succeeded':
                        try:
                            task['recovery'] = self._persisted_recovery(task, pinned)
                        except (ProjectError, OSError):
                            task['recovery'] = 'review'
                        task['resumeAllowed'] = task['recovery'] in {'submit', 'remote', 'download', 'local'}
                    await save()
                    if task['status'] == 'succeeded':
                        await asyncio.to_thread(cache.clear)
                except (OSError, ProjectError):
                    pass  # Original task receipt remains available for startup reconciliation.
            GENERATION_ACTIVITY.reset(activity_token)
            MODEL_JOB_CONTEXT.reset(trace_token)
            self.cancelled.discard(task["id"])
            self.committing.discard(task["id"])
