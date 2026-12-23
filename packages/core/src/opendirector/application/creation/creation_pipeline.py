"""Persist and concurrently execute compiled Pipelines using shared project services."""

import asyncio
import logging
from time import time_ns
from uuid import UUID, uuid5

from filelock import FileLock, Timeout

from opendirector.application.creation.creation_workflow_assembly import CreationWorkflowAssembly
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.harness_sources import (
    HARNESS_CAPABILITIES, HARNESS_CONFIG_KINDS, HARNESS_PROTOCOL, harness_config_id, pipeline_harness_source_changed,
)
from opendirector.domain.creation.pipeline import (
    ACTIVE_EXECUTION_STATUSES,
    TERMINAL_EXECUTION_STATUSES,
    assembly_input_fingerprint,
    can_transition_execution,
    compile_pipeline,
)
from opendirector.domain.projects import ProjectError
from opendirector.ports.gateway import gateway


logger = logging.getLogger(__name__)


def _version(kind: str, obj) -> dict:
    return {'objectType': kind, 'id': str(obj.id), 'revision': obj.revision}


def _harness_step(step: dict) -> bool:
    return step.get('source', {}).get('modelConfigId') in HARNESS_CONFIG_KINDS


def _step_record(step) -> dict:
    if step.cached:
        return {
            'itemId': str(step.itemId),
            'kind': step.kind,
            'upstreamItemIds': [str(uid) for uid in step.upstreamItemIds],
            'inputFingerprint': step.inputFingerprint,
            'status': 'cached',
            'attempt': 0,
            'command': None,
            'jobId': str(step.cacheCandidateJobId) if step.cacheCandidateJobId else None,
            'assetId': str(step.cacheCandidateAssetId) if step.cacheCandidateAssetId else None,
            'issue': None,
        }
    return {
        'itemId': str(step.itemId),
        'kind': step.kind,
        'upstreamItemIds': [str(uid) for uid in step.upstreamItemIds],
        'inputFingerprint': step.inputFingerprint,
        'status': 'pending',
        'attempt': 1,
        'command': None,
        'jobId': None,
        'assetId': None,
        'issue': None,
    }


def _mark_downstream_skipped(steps_by_id: dict[str, dict], failed_id: str) -> None:
    queue = [failed_id]
    visited = {failed_id}
    while queue:
        current = queue.pop(0)
        for item_id, step in steps_by_id.items():
            if item_id in visited:
                continue
            if current in step['upstreamItemIds']:
                visited.add(item_id)
                if step['status'] in {'pending', 'ready'}:
                    step['status'] = 'skipped'
                queue.append(item_id)


class PipelineExecutor:
    """Backend concurrent DAG executor for compiled Pipelines."""

    def __init__(self, projects, generation, configs=None):
        self.projects = projects
        self.generation = generation
        self.configs = configs
        self.assembly = CreationWorkflowAssembly(projects)
        self.directory = gateway().directory(gateway().child(projects.state_dir, 'pipeline-executions'))
        self.directory.mkdir(exist_ok=True)
        gateway().sync_directory(self.directory.parent)
        self.accepting: set[asyncio.Task] = set()
        self.workers: dict[tuple[str, str], asyncio.Task] = {}
        self.record_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self.closed = False

    def _path(self, project_id, execution_id, extension='json'):
        return gateway().child(self.directory, f'{project_id}-{execution_id}.{extension}')

    def _project_lock(self, project_id):
        return FileLock(gateway().child(self.directory, f'{project_id}.pipeline.lock'), timeout=5)

    def _state_lock(self, project_id, execution_id):
        return FileLock(self._path(project_id, execution_id, 'state.lock'), timeout=5)

    def _mem_lock(self, project_id: str, execution_id: str) -> asyncio.Lock:
        key = (project_id, execution_id)
        lock = self.record_locks.get(key)
        if lock is None:
            lock = self.record_locks[key] = asyncio.Lock()
        return lock

    def _read(self, path):
        return gateway().read_json(gateway().child(self.directory, path.name))

    def _write(self, record):
        path = self._path(record['projectId'], record['executionId'])
        gateway().write_json(path, record)
        gateway().sync_directory(self.directory)

    def _save(self, record):
        project_id, execution_id = record['projectId'], record['executionId']
        path = self._path(project_id, execution_id)
        with self._state_lock(project_id, execution_id):
            if path.exists():
                current = self._read(path)
                for key in ('pauseRequested', 'cancelRequested', 'controlOperations'):
                    if key in current and key not in record:
                        record[key] = current[key]
                    elif key in ('pauseRequested', 'cancelRequested') and current.get(key):
                        record[key] = True
                    elif key == 'controlOperations' and key in current:
                        merged = dict(current[key])
                        merged.update(record.get(key, {}))
                        record[key] = merged
            self._write(record)

    async def _persist(self, record):
        async with self._mem_lock(record['projectId'], record['executionId']):
            pending = asyncio.create_task(asyncio.to_thread(self._save, record))
            try:
                await asyncio.shield(pending)
            except asyncio.CancelledError:
                await asyncio.gather(pending, return_exceptions=True)
                raise

    def _check_lease(self, project_id, session):
        self.projects.verify_session(project_id, str(session) if session is not None else None)

    def _executions(self, project_id):
        records = [
            (self._read(path), path.stat().st_mtime_ns)
            for path in self.directory.glob(f'{project_id}-*.json')
        ]
        return [record for record, _ in sorted(records, key=lambda pair: pair[0].get('createdAt', pair[1]), reverse=True)]

    def _public(self, record) -> dict:
        status = record['status']
        if status in {'queued', 'running'} and record.get('pauseRequested') and not record.get('cancelRequested'):
            status = 'pausing'
        steps = [
            {
                'itemId': step['itemId'],
                'kind': step['kind'],
                'upstreamItemIds': list(step['upstreamItemIds']),
                'inputFingerprint': step['inputFingerprint'],
                'status': step['status'],
                'jobId': step.get('jobId'),
                'assetId': step.get('assetId'),
                'issue': step.get('issue'),
            }
            for step in record['steps']
        ]
        return {
            'executionId': record['executionId'],
            'projectId': record['projectId'],
            'scope': record['scope'],
            'cachePolicy': record['cachePolicy'],
            'status': status,
            'steps': steps,
            'issue': record.get('issue'),
            'createdAt': record.get('createdAt'),
            'updatedAt': record.get('updatedAt'),
        }

    def _compile(self, project_id: UUID, scope, *, cache_policy='reuse', force_from_item_id=None,
                 active_harness=None, harness_model_id=None):
        snapshot = self.projects.snapshot(project_id)
        harness_models = {UUID(harness_config_id(active_harness, kind)): harness_model_id or 'default'
                          for kind in HARNESS_CAPABILITIES.get(active_harness, ())}
        return snapshot, compile_pipeline(
            snapshot,
            scope,
            cache_policy=cache_policy,
            force_from_item_id=force_from_item_id,
            harness_models=harness_models,
        )

    async def plan(self, project_id: UUID, scope, *, cache_policy='reuse', force_from_item_id=None,
                   active_harness=None, harness_model_id=None) -> dict:
        _, graph = await asyncio.to_thread(
            self._compile,
            UUID(str(project_id)),
            scope,
            cache_policy=cache_policy,
            force_from_item_id=force_from_item_id,
            active_harness=active_harness, harness_model_id=harness_model_id,
        )
        return graph.model_dump(mode='json')

    def _bind_sources(self, steps, snapshot, active_harness, harness_model_id):
        items = {str(item.id): item for item in snapshot.canvasItems}
        specs = {spec.id: spec for spec in snapshot.generationSpecs}
        proofs = self.generation.pipeline_harness_proofs(active_harness, specs.values())
        for step in steps:
            if step['kind'] != 'generation':
                continue
            item = items.get(step['itemId'])
            spec = specs.get(item.binding.objectRef.id) if item and item.binding.role == 'generation' else None
            if active_harness == 'pending' and spec is not None and str(spec.modelConfigId) in HARNESS_CONFIG_KINDS:
                raise ProjectError('正在读取助手所选模型，请加载完成后重试。', 409, code='harness_selection_pending')
            if step.get('jobId'):
                continue
            if spec is None:
                raise ProjectError('找不到节点的生成配置。', 409, code='pipeline_step_invalid')
            model_id = str(spec.modelConfigId)
            if pipeline_harness_source_changed(step.get('source'), spec.id, model_id):
                raise ProjectError('节点的生成来源已变更。请恢复原来源后重试，或使用新来源启动新的流水线。',
                                   409, code='pipeline_source_changed')
            step['source'] = {'specId': str(spec.id), 'modelConfigId': model_id,
                              'harnessVerificationFingerprint': proofs.get(model_id)}
            if model_id in HARNESS_CONFIG_KINDS:
                step['source']['activeHarness'] = active_harness or 'default'
            if model_id in proofs and harness_model_id:
                step['source']['harnessModelId'] = harness_model_id

    def _accept_start(self, project_id: UUID, payload, operation_id: UUID, session, input_fingerprint,
                      active_harness=None):
        self._check_lease(project_id, session)
        execution_id = str(operation_id)
        try:
            with self._project_lock(project_id):
                path = self._path(project_id, execution_id)
                if path.exists():
                    record = self._read(path)
                    if record.get('inputFingerprint') != input_fingerprint:
                        raise ProjectError('此操作 ID 已用于不同的流水线请求。', 409, code='command_conflict')
                    return record
                for existing in self._executions(project_id):
                    if execution_id in existing.get('controlOperations', {}):
                        raise ProjectError('此操作 ID 已用于不同的流水线请求。', 409, code='command_conflict')

                snapshot, graph = self._compile(
                    project_id,
                    payload.scope,
                    cache_policy=payload.cachePolicy,
                    force_from_item_id=payload.forceFromItemId,
                    active_harness=active_harness, harness_model_id=payload.harnessModelId,
                )
                if graph.issues:
                    first = graph.issues[0]
                    raise ProjectError(first.message, 409, code=first.code)

                steps = [_step_record(step) for step in graph.steps]
                self._bind_sources(steps, snapshot, active_harness, payload.harnessModelId)
                all_cached = all(step['status'] == 'cached' for step in steps)
                now = time_ns()
                record = {
                    'projectId': str(project_id),
                    'executionId': execution_id,
                    'scope': payload.scope.model_dump(mode='json'),
                    'activeHarness': 'default' if active_harness in (None, 'pending') else active_harness,
                    'cachePolicy': payload.cachePolicy,
                    'stopOnFailure': bool(payload.stopOnFailure),
                    'maxConcurrency': int(payload.maxConcurrency),
                    'createdAt': now,
                    'updatedAt': now,
                    'status': 'succeeded' if all_cached else 'queued',
                    'pauseRequested': False,
                    'cancelRequested': False,
                    'steps': steps,
                    'issue': None,
                    'inputFingerprint': input_fingerprint,
                    'controlOperations': {},
                }
                self._save(record)
                return record
        except Timeout as error:
            raise ProjectError('流水线正在处理，请稍后重试。', 409, code='pipeline_busy') from error

    async def _accept_and_launch(self, accept, *args):
        if self.closed:
            raise ProjectError('流水线执行服务正在关闭。', 503)

        async def accept_and_launch():
            record = await asyncio.to_thread(accept, *args)
            self._launch(record)
            return self._public(record)

        def finished(task):
            self.accepting.discard(task)
            if not task.cancelled():
                task.exception()

        continuation = asyncio.create_task(accept_and_launch())
        self.accepting.add(continuation)
        continuation.add_done_callback(finished)
        return await asyncio.shield(continuation)

    async def submit(self, project_id, payload, operation_id, session, *, input_fingerprint=None,
                     active_harness=None):
        return await self._accept_and_launch(
            self._accept_start, UUID(str(project_id)), payload, UUID(str(operation_id)), session, input_fingerprint,
            active_harness,
        )

    def _mutate_control(self, project_id: UUID, execution_id: UUID, session, operation_id: UUID, input_fingerprint,
                        action: str, payload=None, active_harness=None):
        self._check_lease(project_id, session)
        op_id = str(operation_id)
        op_entry = {'action': action, 'inputFingerprint': input_fingerprint}
        try:
            with self._project_lock(project_id):
                for existing in self._executions(project_id):
                    prev = existing.get('controlOperations', {}).get(op_id)
                    if prev is not None:
                        if prev == op_entry and existing['executionId'] == str(execution_id):
                            return existing
                        raise ProjectError('此操作 ID 已用于不同的流水线请求。', 409, code='command_conflict')
                    if existing['executionId'] == op_id:
                        raise ProjectError('此操作 ID 已用于不同的流水线请求。', 409, code='command_conflict')

                path = self._path(project_id, execution_id)
                if not path.is_file():
                    raise ProjectError('找不到此流水线执行。', 404, code='pipeline_not_found')

                with self._state_lock(str(project_id), str(execution_id)):
                    record = self._read(path)
                    status = record['status']
                    if action == 'pause':
                        if status not in {'queued', 'running', 'pausing', 'paused'}:
                            raise ProjectError('当前流水线状态不支持暂停。', 409, code='pipeline_invalid_state')
                        record['pauseRequested'] = True
                    elif action == 'resume':
                        if status != 'paused':
                            raise ProjectError('当前流水线尚未暂停。', 409, code='pipeline_invalid_state')
                        record['pauseRequested'] = False
                        record['status'] = 'queued'
                    elif action == 'cancel':
                        if status in TERMINAL_EXECUTION_STATUSES:
                            raise ProjectError('当前流水线已结束，无法取消。', 409, code='pipeline_invalid_state')
                        record['cancelRequested'] = True
                        record['pauseRequested'] = False
                        for step in record['steps']:
                            if step['status'] in {'pending', 'ready'}:
                                step['status'] = 'cancelled'
                        if status in {'paused', 'awaiting_input'}:
                            record['status'] = 'cancelled'
                    elif action == 'retry':
                        if status not in {'failed', 'paused', 'cancelled'}:
                            raise ProjectError('仅失败、暂停或已取消的流水线可以重试。', 409, code='pipeline_invalid_state')
                        record['pauseRequested'] = False
                        record['cancelRequested'] = False
                        record['issue'] = None
                        if payload is not None:
                            record['stopOnFailure'] = bool(payload.stopOnFailure)
                            record['maxConcurrency'] = int(payload.maxConcurrency)
                        retry_steps = []
                        for step in record['steps']:
                            if step['status'] not in {'failed', 'skipped', 'cancelled'}:
                                continue
                            step['status'] = 'pending'
                            step['issue'] = None
                            job_id = step.get('jobId')
                            harness = _harness_step(step)
                            job = self.generation.get_job(project_id, job_id) if job_id and harness else None
                            if job_id and harness and job is None:
                                raise ProjectError('找不到流水线步骤对应的生成任务。', 409, code='pipeline_job_missing')
                            if job and (job.status in {'queued', 'running', 'succeeded'} or
                                        (job.resumeAllowed and not job.cancelRequested
                                         and job.recovery in {'local', 'download', 'remote'})):
                                step['recoverOnly'] = True
                                continue
                            if job and job.harness_submission_unconfirmed:
                                raise ProjectError('原任务是否已提交尚不明确。请先核对原任务，再决定是否重新生成。',
                                                   409, code='pipeline_submission_unknown')
                            step.pop('recoverOnly', None)
                            step['attempt'] = int(step.get('attempt', 0)) + 1
                            step['command'] = None
                            step['jobId'] = None
                            retry_steps.append(step)
                        self._bind_sources(retry_steps, self.projects.snapshot(project_id), active_harness,
                                           payload.harnessModelId if payload else None)
                        record['status'] = 'queued'
                    elif action == 'adopt':
                        if status != 'awaiting_input':
                            raise ProjectError('当前流水线没有等待采用的节点。', 409, code='pipeline_invalid_state')
                        target_id = str(payload.itemId)
                        step = next((s for s in record['steps'] if s['itemId'] == target_id and s['status'] == 'awaiting_input'), None)
                        if step is None:
                            raise ProjectError('找不到等待采用的流水线节点。', 409, code='pipeline_invalid_state')
                        job = self.generation.get_job(project_id, payload.jobId)
                        if job is None or job.status != 'succeeded' or job.asset is None or str(job.originItemId) != target_id:
                            raise ProjectError('指定的候选任务无效或尚未完成。', 409, code='pipeline_candidate_invalid')
                        step['status'] = 'succeeded'
                        step['jobId'] = str(job.id)
                        step['assetId'] = str(job.asset.assetId)
                        step['issue'] = None
                        record['status'] = 'queued'
                    record['updatedAt'] = time_ns()
                    record.setdefault('controlOperations', {})[op_id] = op_entry
                    self._write(record)
                    return record
        except Timeout as error:
            raise ProjectError('流水线正在处理，请稍后重试。', 409, code='pipeline_busy') from error

    async def pause(self, project_id, payload, session, *, operation_id, input_fingerprint):
        return await self._accept_and_launch(
            self._mutate_control, UUID(str(project_id)), payload.executionId, session,
            UUID(str(operation_id)), input_fingerprint, 'pause',
        )

    async def resume(self, project_id, payload, session, *, operation_id, input_fingerprint):
        return await self._accept_and_launch(
            self._mutate_control, UUID(str(project_id)), payload.executionId, session,
            UUID(str(operation_id)), input_fingerprint, 'resume',
        )

    async def cancel(self, project_id, payload, session, *, operation_id, input_fingerprint):
        result = await self._accept_and_launch(
            self._mutate_control, UUID(str(project_id)), payload.executionId, session,
            UUID(str(operation_id)), input_fingerprint, 'cancel',
        )
        # Request cancellation on any running jobs immediately.
        path = self._path(UUID(str(project_id)), payload.executionId)
        if path.is_file():
            record = await asyncio.to_thread(self._read, path)
            for step in record['steps']:
                if step['status'] != 'running' or not step.get('jobId'):
                    continue
                if _harness_step(step):
                    await self._cancel_step_job(project_id, payload.executionId, step['jobId'])
                    continue
                cancel_cmd = parse_command({
                    'type': 'job.cancel',
                    'projectId': str(project_id),
                    'commandId': str(uuid5(UUID(str(operation_id)), f"cancel:{step['jobId']}")),
                    'payload': {'jobId': step['jobId']},
                })
                try:
                    await self.generation.execute(cancel_cmd, source='background')
                except ProjectError:
                    pass
        return result

    async def _cancel_step_job(self, project_id, execution_id, job_id):
        for _ in range(6):
            job = await asyncio.to_thread(self.generation.get_job, project_id, job_id)
            if job is None or job.cancelRequested or job.status not in {'queued', 'running', 'interrupted'}:
                return
            command = parse_command({
                'type': 'job.cancel',
                'projectId': str(project_id),
                'commandId': str(uuid5(execution_id, f'cancel:{job_id}:{job.revision}')),
                'expectedVersions': [_version('job', job)],
                'payload': {'jobId': str(job_id)},
            })
            receipt = await self.generation.execute(command, source='background')
            if receipt.status != 'rejected':
                return
            issue = receipt.issues[0]
            if issue.code != 'revision_conflict':
                raise ProjectError(issue.message, 409, code=issue.code)
        raise ProjectError(issue.message, 409, code=issue.code)

    async def retry(self, project_id, payload, session, *, operation_id, input_fingerprint,
                    active_harness=None):
        return await self._accept_and_launch(
            self._mutate_control, UUID(str(project_id)), payload.executionId, session,
            UUID(str(operation_id)), input_fingerprint, 'retry', payload, active_harness,
        )

    async def adopt(self, project_id, payload, session, *, operation_id, input_fingerprint):
        return await self._accept_and_launch(
            self._mutate_control, UUID(str(project_id)), payload.executionId, session,
            UUID(str(operation_id)), input_fingerprint, 'adopt', payload,
        )

    async def status(self, project_id, execution_id) -> dict:
        project_id, execution_id = UUID(str(project_id)), UUID(str(execution_id))
        path = self._path(project_id, execution_id)
        if not path.is_file():
            raise ProjectError('找不到此流水线执行。', 404, code='pipeline_not_found')
        record = await asyncio.to_thread(self._read, path)
        return self._public(record)

    async def history(self, project_id, group_id=None) -> list[dict]:
        records = await asyncio.to_thread(self._executions, UUID(str(project_id)))
        if group_id is not None:
            target = str(group_id)
            records = [
                record for record in records
                if record.get('scope', {}).get('groupId') == target
            ]
        return [self._public(record) for record in records]

    def _launch(self, record):
        key = (record['projectId'], record['executionId'])
        running = self.workers.get(key)
        if (running is None or running.done()) and record['status'] in ACTIVE_EXECUTION_STATUSES:
            worker = self.workers[key] = asyncio.create_task(self._run(record['projectId'], record['executionId']))
            worker.add_done_callback(lambda future: self._finished(key, future))

    def _finished(self, key, future):
        if self.workers.get(key) is future:
            self.workers.pop(key, None)
        if not future.cancelled() and (error := future.exception()) is not None:
            logger.error('Pipeline %s in project %s exited unexpectedly', key[1], key[0], exc_info=error)

    async def start(self):
        self.closed = False
        for path in self.directory.glob('*.json'):
            try:
                record = await asyncio.to_thread(self._read, path)
                if path != self._path(UUID(record['projectId']), UUID(record['executionId'])):
                    continue
                self._launch(record)
            except (OSError, ValueError, KeyError, ProjectError, Timeout):
                logger.warning('Could not recover pipeline execution %s', path.name)

    async def close(self):
        self.closed = True
        await asyncio.gather(*tuple(self.accepting), return_exceptions=True)
        workers = tuple(self.workers.values())
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)

    async def _wait_job(self, project_id: UUID, job_id: str, *, recover_only=False):
        job = await asyncio.to_thread(self.generation.get_job, project_id, job_id)
        if job and (job.status in {'queued', 'running'} or job.status in {'interrupted', 'failed'} and job.resumeAllowed):
            await self.generation.recover(str(project_id), str(job_id), explicit=recover_only, allow_submit=not recover_only)
        while True:
            job = await asyncio.to_thread(self.generation.get_job, project_id, job_id)
            if job is None:
                raise ProjectError('找不到流水线步骤对应的生成任务。', 409, code='pipeline_job_missing')
            worker = self.generation.jobs.get(str(job_id))
            if job.status == 'succeeded':
                return job
            if job.status == 'cancelled':
                raise ProjectError('任务已取消。', 409, code='pipeline_job_cancelled')
            if worker is None or worker.future.done():
                latest = await asyncio.to_thread(self.generation.get_job, project_id, job_id)
                if latest is not None:
                    if latest.status == 'succeeded':
                        return latest
                    if latest.status == 'cancelled':
                        raise ProjectError('任务已取消。', 409, code='pipeline_job_cancelled')
                    if latest.errorDetails is not None:
                        details = latest.errorDetails
                        code = details.providerCode if (details.providerCode or '').startswith('harness_') else details.category
                        raise ProjectError(details.message, 409, code=code)
                    if latest.harness_submission_unconfirmed:
                        raise ProjectError('原任务是否已提交尚不明确。请先核对原任务，再决定是否重新生成。',
                                           409, code='pipeline_submission_unknown')
                raise ProjectError('生成任务异常中止。', 409, code='pipeline_job_failed')
            await worker.finished.wait()

    async def _replay_or_check_cancelled(self, record, command):
        receipt = await asyncio.to_thread(self.projects.replay, command)
        if receipt is None:
            await asyncio.to_thread(self._reload_flags, record)
            if record.get('cancelRequested'):
                raise ProjectError('任务已取消。', 409, code='pipeline_job_cancelled')
        return receipt

    async def _execute_step(self, record: dict, step: dict, semaphore: asyncio.Semaphore):
        project_id = UUID(record['projectId'])
        execution_id = UUID(record['executionId'])
        item_id = UUID(step['itemId'])

        async with semaphore:
            if step['kind'] == 'assembly':
                group_id = UUID(record['scope']['groupId'])
                if step['command'] is None:
                    snapshot = await asyncio.to_thread(self.projects.snapshot, project_id)
                    items = {c.id: c for c in snapshot.canvasItems}
                    group = items.get(group_id)
                    if group is None or group.kind != 'group' or group.assembly is None:
                        raise ProjectError('找不到有效的分组组装配置。', 409, code='pipeline_assembly_invalid')
                    timeline = items.get(group.assembly.timelineItemId)
                    if timeline is None or timeline.kind != 'timeline':
                        raise ProjectError('找不到组装目标时间线节点。', 409, code='pipeline_assembly_invalid')
                    document = next((d for d in snapshot.editorDocuments if d.id == timeline.binding.objectRef.id), None)
                    if document is None:
                        raise ProjectError('找不到组装时间线文档。', 409, code='pipeline_assembly_invalid')
                    steps_by_id = {s['itemId']: s for s in record['steps']}
                    upstream_fingerprints = [steps_by_id[up]['inputFingerprint'] for up in step['upstreamItemIds']]
                    fingerprint = assembly_input_fingerprint(group, upstream_fingerprints)
                    if fingerprint != step['inputFingerprint']:
                        raise ProjectError('分组组装配置在执行期间改变。', 409, code='pipeline_assembly_changed')
                    job_ids = [steps_by_id[up]['jobId'] for up in step['upstreamItemIds'] if steps_by_id[up].get('jobId')]
                    if len(job_ids) != len(step['upstreamItemIds']):
                        raise ProjectError('上游片段缺少有效的生成任务。', 409, code='pipeline_assembly_invalid')
                    versions = [_version('canvas_item', group), _version('canvas_item', timeline), _version('editor_document', document)]
                    if (output := items.get(group.assembly.outputItemId)) is not None:
                        versions.append(_version('canvas_item', output))
                    command = parse_command({
                        'type': 'group.assemble',
                        'projectId': str(project_id),
                        'commandId': str(uuid5(execution_id, f"pipeline-assemble:{step['attempt']}")),
                        'expectedVersions': versions,
                        'payload': {'groupId': str(group_id), 'jobIds': job_ids},
                    })
                    step['command'] = command.model_dump(mode='json')
                    step['status'] = 'running'
                    record['updatedAt'] = time_ns()
                    await self._persist(record)
                command = parse_command(step['command'])
                receipt = await self._replay_or_check_cancelled(record, command)
                if receipt is None:
                    receipt = await asyncio.to_thread(self.assembly.execute, command, source='background')
                if receipt.status == 'rejected':
                    issue = receipt.issues[0]
                    raise ProjectError(issue.message, 409, code=issue.code)
                step['status'] = 'succeeded'
                step['issue'] = None
                record['updatedAt'] = time_ns()
                await self._persist(record)
                return

            if step['jobId'] is None:
                if step['command'] is None:
                    snapshot = await asyncio.to_thread(self.projects.snapshot, project_id)
                    item = next((c for c in snapshot.canvasItems if c.id == item_id), None)
                    if item is None or item.binding.role != 'generation':
                        raise ProjectError('节点已变更，不再是有效的生成节点。', 409, code='pipeline_step_invalid')
                    spec = next((s for s in snapshot.generationSpecs if s.id == item.binding.objectRef.id), None)
                    if spec is None:
                        raise ProjectError('找不到节点的生成配置。', 409, code='pipeline_step_invalid')
                    step_key = f"pipeline-step:{item_id}:{step['attempt']}"
                    command = parse_command({
                        'type': 'generation.submit',
                        'projectId': str(project_id),
                        'commandId': str(uuid5(execution_id, step_key)),
                        'expectedVersions': [_version('generation_spec', spec), _version('canvas_item', item)],
                        'payload': {
                            'specId': str(spec.id),
                            'expectedSpecRevision': spec.revision,
                            'originItemId': str(item.id),
                            'batchId': str(execution_id),
                            'harnessModelId': step.get('source', {}).get('harnessModelId'),
                        },
                    })
                    step['command'] = command.model_dump(mode='json')
                    step['status'] = 'running'
                    record['updatedAt'] = time_ns()
                    await self._persist(record)

                command = parse_command(step['command'])
                receipt = await self._replay_or_check_cancelled(record, command)
                if receipt is None:
                    source = step.get('source', {})
                    receipt = await self.generation.execute(
                        command, source='background', active_harness=source.get('activeHarness', record.get('activeHarness')),
                        pipeline_source=source,
                    )
                if receipt.status == 'rejected':
                    issue = receipt.issues[0]
                    raise ProjectError(issue.message, 409, code=issue.code)
                if not receipt.jobIds:
                    raise ProjectError('生成回执缺少任务 ID。', 409, code='pipeline_job_missing')
                step['jobId'] = str(receipt.jobIds[0])
                step['status'] = 'running'
                record['updatedAt'] = time_ns()
                await self._persist(record)

            if _harness_step(step):
                await asyncio.to_thread(self._reload_flags, record)
                if record.get('cancelRequested'):
                    await self._cancel_step_job(project_id, execution_id, step['jobId'])
                    raise ProjectError('任务已取消。', 409, code='pipeline_job_cancelled')
            job = await self._wait_job(project_id, step['jobId'], recover_only=step.get('recoverOnly', False))
            step['assetId'] = str(job.asset.assetId) if job.asset else None
            if (job.inputSnapshot.model.protocol == HARNESS_PROTOCOL and not job.adopted
                    and any(step['itemId'] in follower['upstreamItemIds'] for follower in record['steps'])):
                snapshot = await asyncio.to_thread(self.projects.snapshot, project_id)
                spec = next((value for value in snapshot.generationSpecs if value.id == job.inputSnapshot.spec.id), None)
                if spec is None or not any(result.id == spec.currentResultId and result.jobId == job.id
                                           for result in snapshot.results):
                    raise ProjectError('请先采用已保存的 Harness 结果，再重试流水线。', 409,
                                       code='harness_pipeline_result_unadopted')
            step['status'] = 'succeeded'
            step['issue'] = None
            record['updatedAt'] = time_ns()
            await self._persist(record)

    def _reload_flags(self, record: dict) -> None:
        path = self._path(record['projectId'], record['executionId'])
        if path.is_file():
            disk = self._read(path)
            record['pauseRequested'] = bool(disk.get('pauseRequested'))
            record['cancelRequested'] = bool(disk.get('cancelRequested'))

    def cancellation_requested(self, project_id: UUID, execution_id: UUID) -> bool:
        path = self._path(project_id, execution_id)
        return path.is_file() and bool(self._read(path).get('cancelRequested'))

    async def _run(self, project_id_str: str, execution_id_str: str):
        lock = FileLock(self._path(project_id_str, execution_id_str, 'lock'), timeout=0)
        try:
            lock.acquire()
        except Timeout:
            return
        in_flight: dict[str, asyncio.Task] = {}
        try:
            record = await asyncio.to_thread(self._read, self._path(project_id_str, execution_id_str))
            if record['status'] not in ACTIVE_EXECUTION_STATUSES:
                return
            if can_transition_execution(record['status'], 'running'):
                record['status'] = 'running'
                record['updatedAt'] = time_ns()
                await self._persist(record)

            steps_by_id = {step['itemId']: step for step in record['steps']}
            semaphore = asyncio.Semaphore(max(1, int(record.get('maxConcurrency', 4))))
            failed_any = False

            while True:
                await asyncio.to_thread(self._reload_flags, record)

                cancelled = record.get('cancelRequested')
                can_admit = not (cancelled or record.get('pauseRequested') or (record.get('stopOnFailure') and failed_any))
                for step in record['steps']:
                    item_id = step['itemId']
                    if item_id in in_flight:
                        continue
                    if step['status'] == 'running' and (step.get('jobId') or step.get('command')):
                        in_flight[item_id] = asyncio.create_task(self._execute_step(record, step, semaphore))
                    elif step['status'] in {'pending', 'ready'}:
                        if cancelled:
                            step['status'] = 'cancelled'
                        elif can_admit and all(steps_by_id[up]['status'] in {'succeeded', 'cached'} for up in step['upstreamItemIds']):
                            step['status'] = 'ready'
                            in_flight[item_id] = asyncio.create_task(self._execute_step(record, step, semaphore))

                if not in_flight:
                    if record.get('cancelRequested'):
                        record['status'] = 'cancelled'
                    elif record.get('pauseRequested') and any(step['status'] in {'pending', 'ready'} for step in record['steps']):
                        record['status'] = 'paused'
                    elif any(step['status'] == 'awaiting_input' for step in record['steps']):
                        record['status'] = 'awaiting_input'
                    elif any(step['status'] == 'failed' for step in record['steps']):
                        record['status'] = 'failed'
                    else:
                        record['status'] = 'succeeded'
                    record['updatedAt'] = time_ns()
                    await self._persist(record)
                    return

                done, _ = await asyncio.wait(in_flight.values(), return_when=asyncio.FIRST_COMPLETED)
                finished_ids = [item_id for item_id, task in in_flight.items() if task in done]
                for item_id in finished_ids:
                    task = in_flight.pop(item_id)
                    step = steps_by_id[item_id]
                    try:
                        await task
                    except ProjectError as error:
                        if _harness_step(step):
                            await asyncio.to_thread(self._reload_flags, record)
                        if error.code == 'pipeline_job_cancelled' or record.get('cancelRequested'):
                            step['status'] = 'cancelled'
                        else:
                            failed_any = True
                            step['status'] = 'failed'
                            issue = {'code': error.code, 'message': str(error), 'itemId': item_id}
                            step['issue'] = issue
                            if record.get('issue') is None:
                                record['issue'] = issue
                            _mark_downstream_skipped(steps_by_id, item_id)
                            if record.get('stopOnFailure'):
                                for pending_step in record['steps']:
                                    if pending_step['status'] in {'pending', 'ready'}:
                                        pending_step['status'] = 'cancelled'
                        record['updatedAt'] = time_ns()
                        await self._persist(record)
                    except Exception as error:
                        logger.exception('Pipeline %s step %s failed unexpectedly', execution_id_str, item_id)
                        failed_any = True
                        step['status'] = 'failed'
                        issue = {'code': 'pipeline_step_error', 'message': str(error) or '步骤执行异常。', 'itemId': item_id}
                        step['issue'] = issue
                        if record.get('issue') is None:
                            record['issue'] = issue
                        _mark_downstream_skipped(steps_by_id, item_id)
                        record['updatedAt'] = time_ns()
                        await self._persist(record)
        finally:
            try:
                harness_tasks = [task for item_id, task in in_flight.items() if _harness_step(steps_by_id[item_id])]
                for task in harness_tasks:
                    task.cancel()
                await asyncio.gather(*harness_tasks, return_exceptions=True)
            finally:
                lock.release()
