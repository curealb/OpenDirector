"""Project-scoped persistence for structured decisions and versioned plan drafts."""
from __future__ import annotations

from collections import Counter
from contextlib import ExitStack, contextmanager
import copy
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4, uuid5

from filelock import FileLock, Timeout

from opendirector.agent.conversations import ConversationIndex
from opendirector.agent.decision_models import (
    AnswerItemInput,
    AskUserInput,
    CompleteStepInput,
    DecisionAnswerSubmit,
    DecisionStatus,
    InteractionMode,
    PlanAdjustInput,
    PlanConfirmInput,
    PlanDraftInput,
    PlanStep,
    PlanStepInput,
    QuestionItemModel,
    QuestionOptionModel,
    TaskStage,
    UpdatePlanInput,
    build_continuation_prompt_block,
    build_execution_prompt_block,
    capture_related_versions,
    extract_plan_steps,
    normalize_answers,
    related_versions_valid,
    strip_recommended_marker,
)
from opendirector.agent.references import invalid_chat_reference
from opendirector.application.creation.creation_media_publication import replay_motion_publication
from opendirector.application.timeline.creation_timeline_packages import CreationTimelinePackages
from opendirector.domain.creation.base import agent_call_command_id
from opendirector.domain.creation.commands import parse_command
from opendirector.application.media_tools.tool_task_lifecycle import cancel_has_no_effect
from opendirector.application.media_tools.tool_tasks import matches_tool_task_submission, reconcile_tool_task_publication
from opendirector.domain.creation.timeline_packages import TimelinePackageImportFile
from opendirector.domain.agent_runtime import ASK_SUPPORTED_RUNTIMES
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import durable_json
from opendirector.infrastructure.local_projects import child, read_json


_PENDING_DECISION_STATUSES = {'waiting_input', 'answer_saved', 'resume_failed'}


def step_operation_id(task: dict, step: dict) -> UUID:
    if step.get('operationId'):
        return UUID(step['operationId'])
    return uuid5(UUID(task['taskId']), f"plan:{task['planRevision']}:{step['id']}")


def _step_for_call(task: dict, call_id: str) -> dict | None:
    return next((step for step in (task.get('plan') or {}).get('steps', [])
                 if call_id == f'cli:{step_operation_id(task, step)}'), None)


def _execution_continuation_id(task_id: str, revision: int) -> str:
    return str(uuid5(UUID(task_id), f'execute:{revision}'))


def write_allowed(task: dict, turn_id: UUID | str) -> bool:
    if task['stage'] == 'running':
        return str(turn_id) == task['taskId']
    return (
        task['stage'] == 'executing'
        and task.get('executionContinuationId') == str(turn_id)
        and task.get('confirmedPlanRevision') == task.get('planRevision')
        and task.get('confirmedPlanRevision') is not None
    )


def _require_write_allowed(task: dict, turn_id: UUID) -> None:
    if not write_allowed(task, turn_id):
        raise ProjectError('当前计划尚未确认，不能派发写入。', 409, code='plan_confirmation_required')


def _tool_task_record(directory: Path, task_id: str) -> dict | None:
    file = child(child(directory, 'tool-tasks'), f'{UUID(task_id)}.json')
    try:
        return read_json(file)
    except FileNotFoundError:
        return None


def tool_task_receipt(action: str, task_id: str, result: dict) -> dict:
    if action == 'submit' or (action == 'cancel' and result.get('cancelRequested')):
        return {'status': 'accepted', 'toolTaskId': task_id, 'action': action, 'result': result}
    status = 'noop' if action == 'cancel' else ('applied' if result.get('placement') == 'placed' else 'rejected')
    return {'status': status, 'toolTaskId': task_id, 'action': action, 'result': result}


def receipt_outcome(receipt: dict, jobs: dict, directory: Path) -> str:
    status = receipt.get('status')
    if status in {'applied', 'noop', 'verified'}:
        return 'completed'
    if status == 'rejected':
        return 'failed'
    media = receipt.get('receipt', receipt)
    if status == 'accepted' and media.get('toolTaskId'):
        task = _tool_task_record(directory, media['toolTaskId'])
        if task is None or task['status'] == 'interrupted':
            return 'pending'
        if task['status'] in {'queued', 'running'}:
            return 'in_progress'
        if task['status'] == 'succeeded' or (media['action'] == 'cancel' and task['status'] == 'cancelled'):
            return 'completed'
        return 'failed'
    if status == 'accepted' and receipt.get('jobIds'):
        linked = [jobs.get(str(job_id)) for job_id in receipt['jobIds']]
        if all(linked):
            if all(job.status == 'succeeded' for job in linked):
                return 'completed'
            if any(job.status in {'queued', 'running'} for job in linked):
                return 'in_progress'
            if all(job.status in {'succeeded', 'failed', 'cancelled'} and
                   getattr(job.errorDetails, 'category', None) != 'submission_unknown' for job in linked):
                return 'failed'
    return 'pending'


def execution_outcome(task: dict, jobs: dict, directory: Path) -> str:
    steps = (task.get('plan') or {}).get('steps', [])
    step_calls = {f"cli:{step_operation_id(task, step)}": step for step in steps}
    relevant = {}
    for receipt in task.get('acceptedReceipts', []):
        call_id = receipt.get('callId')
        if call_id is None:
            continue
        step = step_calls.get(call_id)
        if receipt.get('receipt', {}).get('stepId'):
            kind = 'inspection' if receipt['type'] == 'complete_step' else 'read'
            if step is None or step.get('kind', 'write') != kind:
                continue
        else:
            if step is not None and step.get('kind', 'write') != 'write':
                step = None
            if step is None and receipt.get('turnId') != task.get('executionContinuationId'):
                continue
        outcome = receipt_outcome(receipt, jobs, directory)
        relevant[call_id] = outcome
        if step is not None:
            step['status'] = outcome
    if task.get('pendingWrites') or 'pending' in relevant.values():
        return 'status_unknown'
    if 'in_progress' in relevant.values():
        return 'waiting_jobs'
    if 'failed' in relevant.values():
        return 'execution_failed'
    if steps and all(step['status'] == 'completed' for step in steps):
        return 'completed'
    return 'status_unknown'


class DecisionInvalidated(ProjectError):
    def __init__(self, message: str, conversation_id: str):
        super().__init__(message, 409, code='decision_version_invalidated')
        self.conversation_id = conversation_id


class DecisionStore:
    """Persist revision-bound decisions, execution claims and receipts.

    Draft revisions revoke approval and can retain step evidence. Dispatch
    checks the approved revision and execution turn, and interrupted segments
    reconcile authoritative receipts before an operation may be retried.
    """

    def __init__(self, projects, *, is_running_turn=None):
        self.is_running_turn = is_running_turn
        self.projects = projects

    def _file(self, directory: Path) -> Path:
        return child(child(directory, 'agent-runs'), 'decisions.json')

    def _read_raw(self, directory: Path) -> dict:
        file = self._file(directory)
        if not file.is_file():
            return {'tasks': {}, 'decisions': {}}
        data = read_json(file)
        return {'tasks': dict(data.get('tasks') or {}), 'decisions': dict(data.get('decisions') or {})}

    def _write_raw(self, directory: Path, data: dict, *, publish_guard=None) -> None:
        file = self._file(directory)
        file.parent.mkdir(exist_ok=True)
        durable_json(file, data, publish_guard=publish_guard)

    @contextmanager
    def _open_store(
        self, project_id: UUID, *, session: str | None = None,
        include_snapshot: bool = False, wait_for_publication: bool = False,
    ):
        pub_lock = self.projects._publication_lock(project_id)
        timeout = 0 if not wait_for_publication and self.projects._journal(project_id).exists() else pub_lock.timeout
        with pub_lock.acquire(timeout=timeout), self.projects._conv_lock(project_id):
            self.projects._recover_project(project_id)
            directory, manifest = self.projects._find(None, project_id)
            if session is not None:
                with self.projects.local.lease_db_read() as db:
                    self.projects._lease(db, project_id, directory, session, browser_only=True)
            snapshot = self.projects._current(None, project_id, directory, manifest).snapshot if include_snapshot else None
            data = self._read_raw(directory)
            yield self._lease_write_guard(project_id, directory, session), directory, snapshot, data

    @contextmanager
    def _lease_write_guard(self, project_id: UUID, directory: Path, session: str | None):
        with self.projects.local.lease_db_write() as db:
            self.projects._lease(db, project_id, directory, session, browser_only=True)
            self.projects.local.acquire_edit_lease(db, {'id': str(project_id), 'path': str(directory)}, session)
            yield

    @contextmanager
    def _open_existing_store(self, project_id: UUID):
        directory, _ = self.projects._published_manifest(project_id)
        if not self._file(directory).is_file():
            yield directory, None
            return
        with self._open_store(project_id) as (_, directory, _, data):
            yield directory, data

    @staticmethod
    def _lazy_auto_task(directory: Path, data: dict, project_id: UUID, turn_id: UUID) -> dict | None:
        index = ConversationIndex(directory, project_id)
        tid = str(turn_id)
        cid = index.data['turnId'].get(tid)
        if not cid:
            return None
        conv = index.get(cid)
        user_msg = next((m for m in conv.get('messages', []) if m.get('role') == 'user' and m.get('id') == tid), None)
        if user_msg is None:
            return None
        cid = conv.get('conversationId') or str(uuid5(project_id, 'assistant'))
        mode = user_msg.get('mode') or 'auto'
        runtime = user_msg.get('runtime') or conv.get('runtime') or 'default'
        if mode == 'ask' and runtime not in ASK_SUPPORTED_RUNTIMES:
            raise ProjectError('当前 Agent 运行时暂不支持询问模式。', 409, code='ask_mode_runtime_unsupported')
        task = {
            'taskId': tid,
            'conversationId': cid,
            'mode': mode,
            'runtime': runtime,
            'planOnly': bool(user_msg.get('planOnly')),
            'stage': 'planning' if mode == 'ask' or user_msg.get('planOnly') else 'running',
            'latestTurnId': tid,
            'referencedAssetIds': [str(item['id']) for item in (user_msg.get('assets') or []) if isinstance(item, dict) and 'id' in item],
            'planRevision': 0,
            'plan': None,
            'confirmedPlanRevision': None,
            'executionContinuationId': None,
            'activeDecisionId': None,
            'pendingContinuationId': None,
            'segmentTurnIds': [tid],
            'acceptedReceipts': [],
            'pendingWrites': [],
            'error': None,
            'errorCode': None,
        }
        data['tasks'][tid] = task
        return task

    @staticmethod
    def _find_task(data: dict, turn_id: UUID | str) -> dict | None:
        tid = str(turn_id)
        return data['tasks'].get(tid) or next(
            (item for item in data['tasks'].values() if tid in item.get('segmentTurnIds', [])),
            None,
        )

    @staticmethod
    def _receipt_entry(
        command_id: str,
        call_id: str,
        turn_id: UUID | str,
        kind: str,
        receipt: dict,
        *,
        input_fingerprint: str | None = None,
        retryable: bool = False,
    ) -> dict:
        entry = {
            'commandId': command_id,
            'callId': call_id,
            'turnId': str(turn_id),
            'type': kind,
            'status': receipt.get('status'),
            'inputFingerprint': input_fingerprint,
            'changed': receipt.get('changed', []),
            'jobIds': receipt.get('jobIds', []),
            'receipt': receipt,
        }
        if retryable:
            entry['retryable'] = True
        return entry

    @staticmethod
    def _store_committed_receipt(task: dict, entry: dict) -> None:
        cid = entry['commandId']
        task['acceptedReceipts'] = [
            r for r in task.get('acceptedReceipts', []) if not (r.get('commandId') == cid and r.get('retryable'))
        ]
        if not any(r.get('commandId') == cid for r in task['acceptedReceipts']):
            task['acceptedReceipts'].append(entry)

    @classmethod
    def _retryable_rejection(
        cls, command_id: str, call_id: str, turn_id: UUID | str, kind: str, message: str,
        *, code: str | None = None, input_fingerprint: str | None = None,
    ) -> dict:
        receipt = {
            'status': 'rejected',
            'retryable': True,
            'issues': [{'code': code or 'operation_rejected', 'message': message}],
        }
        return cls._receipt_entry(
            command_id, call_id, turn_id, kind, receipt, input_fingerprint=input_fingerprint, retryable=True,
        )

    def _require_current_conversation(
        self, directory: Path, task: dict, project_id: UUID, turn_id=None, *, conversation_id: UUID | None = None,
    ) -> ConversationIndex:
        index = ConversationIndex(directory, project_id)
        cid = task['conversationId']
        switched = conversation_id is not None and str(conversation_id) != cid
        if switched or (cid != index.active and not (
            turn_id and cid in index.data['items'] and self.is_running_turn
            and self.is_running_turn(project_id, UUID(cid), turn_id)
        )):
            raise ProjectError('请切回任务所属对话后再继续。', 409, code='task_conversation_changed')
        return index

    @staticmethod
    def _require_current_turn(data: dict, task: dict, turn_id: UUID) -> None:
        stage = task['stage']
        current_turn = None
        if stage in {'running', 'planning'}:
            current_turn = task['latestTurnId']
        elif stage == 'executing':
            if task.get('confirmedPlanRevision') == task['planRevision']:
                current_turn = task.get('executionContinuationId')
        else:
            decision = data['decisions'].get(task.get('activeDecisionId'), {})
            pending_turn = task.get('pendingContinuationId')
            resuming_turn = pending_turn if (
                decision.get('status') == 'resuming' and decision.get('continuationId') == pending_turn
            ) else None
            if stage == 'resuming':
                current_turn = resuming_turn
            elif stage == 'waiting_input' and decision.get('status') == stage:
                current_turn = decision.get('turnId')
            elif stage == 'waiting_confirmation':
                plan = task.get('plan') or {}
                draft_turn = plan.get('updatedAtTurnId')
                if plan.get('modelAuthored', plan.get('revision') == 1) and draft_turn in {task['latestTurnId'], resuming_turn}:
                    current_turn = draft_turn

        if current_turn != str(turn_id):
            raise ProjectError('此回合已无权更新任务，请查看当前任务状态。', 409, code='plan_revision_stale')

    def _plan_snapshot(self, project_id, directory, task, snapshot=None):
        if snapshot is None and task.get('referencedAssetIds'):
            _, manifest = self.projects._find(None, project_id)
            return self.projects._current(None, project_id, directory, manifest).snapshot
        return snapshot

    def _plan_inputs_current(self, index, task, snapshot):
        if task['latestTurnId'] in index.superseded_turns(task['conversationId']):
            return False
        if not task.get('referencedAssetIds'):
            return True
        if task['stage'] == 'planning' and 'previousPlanInputs' in task:
            return self._missing_plan_input(task, snapshot) is None
        return related_versions_valid(snapshot.model_dump(mode='json', include={'assets'}), task, task['plan'])

    @staticmethod
    def _missing_plan_input(task, snapshot):
        refs = task.get('referencedAssetIds')
        if not refs:
            return None
        available = {str(asset.id) for asset in snapshot.assets}
        return next((ref for ref in refs if ref not in available), None)

    def _require_planning_inputs(self, project_id, directory, data, task, snapshot=None):
        snapshot = self._plan_snapshot(project_id, directory, task, snapshot)
        missing = self._missing_plan_input(task, snapshot)
        if missing is None:
            return snapshot
        if task['stage'] in {'planning', 'resuming'}:
            decision = data['decisions'].get(task.get('activeDecisionId'))
            if decision is not None:
                self._invalidate_decision(decision, task)
            task.update(stage='interrupted', errorCode='reference_invalid')
            task.pop('pendingModelTurnId', None)
            self._write_raw(directory, data)
        raise invalid_chat_reference(missing)

    @staticmethod
    def _replace_plan_inputs(task, index, turn_id, asset_ids):
        cid = task['conversationId']
        turns = set(task['segmentTurnIds'])
        messages = index.get(cid)['messages'] if cid in index.data['items'] else []

        def selection(ids, fallback):
            for message in reversed(messages):
                if message['id'] in ids and message.get('turnReferences'):
                    return [[ref['asset'], ref.get('sourceVersion'), ref.get('sourceRole')]
                            for ref in message['turnReferences']]
            return fallback

        previous = task.get('previousPlanInputs')
        if previous is None:
            previous = selection(turns, task['referencedAssetIds'])
        task['referencedAssetIds'] = list(dict.fromkeys(map(str, asset_ids)))
        if selection({turn_id}, task['referencedAssetIds']) == previous:
            task.pop('previousPlanInputs', None)
        else:
            task['previousPlanInputs'] = previous

    def begin_task(
        self,
        project_id: UUID,
        conversation_id: UUID,
        turn_id: UUID,
        *,
        mode: InteractionMode,
        runtime: str,
        referenced_asset_ids: list[str],
        plan_only: bool = False,
        continue_existing: bool = False,
        owns_execution: bool = False,
    ) -> dict:
        if mode == 'ask' and runtime not in ASK_SUPPORTED_RUNTIMES:
            raise ProjectError('当前 Agent 运行时暂不支持询问模式。', 409, code='ask_mode_runtime_unsupported')
        initial_stage: TaskStage = 'planning' if (mode == 'ask' or plan_only) else 'running'
        with self._open_store(project_id) as (_, directory, _, data):
            tid, cid = str(turn_id), str(conversation_id)
            index = self._require_current_conversation(directory, {'conversationId': cid}, project_id, turn_id)
            existing = self._find_task(data, turn_id)
            if existing is not None:
                if existing['conversationId'] != cid:
                    raise ProjectError('请切回任务所属对话后再继续。', 409, code='task_conversation_changed')
                return existing
            if continue_existing and mode == 'ask':
                candidate = next(
                    (task for task in reversed(data['tasks'].values()) if task['conversationId'] == cid),
                    None,
                )
                reusable = None
                if candidate is not None and owns_execution:
                    self._recover_task(project_id, directory, data, candidate, owns_execution=True)
                if candidate is not None and not candidate.get('pendingWrites'):
                    stage = candidate.get('stage')
                    if stage == 'waiting_input':
                        active_id = candidate.get('activeDecisionId')
                        if active_id and active_id in data['decisions']:
                            old_dec = data['decisions'][active_id]
                            if old_dec.get('status') == 'waiting_input':
                                old_dec['status'] = 'invalidated'
                        candidate['activeDecisionId'] = None
                        candidate['stage'] = 'interrupted'
                    if (
                        candidate.get('plan') is not None
                        and candidate['stage'] in {'planning', 'waiting_confirmation', 'execution_failed', 'interrupted'}
                        and candidate['latestTurnId'] not in index.superseded_turns(cid)
                    ):
                        missing = None if referenced_asset_ids else self._missing_plan_input(
                            candidate, self._plan_snapshot(project_id, directory, candidate),
                        )
                        if missing is None:
                            reusable = candidate
                        elif candidate['acceptedReceipts'] or not any(
                            d['taskId'] == candidate['taskId'] and d['turnId'] == candidate['latestTurnId']
                            and d['status'] == 'invalidated' and d['answers'] is None
                            for d in data['decisions'].values()
                        ):
                            raise invalid_chat_reference(missing)
                if reusable is not None:
                    reusable.update(
                        mode=mode,
                        runtime=runtime,
                        planOnly=plan_only or bool(reusable.get('planOnly')),
                        stage='planning',
                        latestTurnId=tid,
                        confirmedPlanRevision=None,
                        error=None,
                        errorCode=None,
                    )
                    if referenced_asset_ids:
                        self._replace_plan_inputs(reusable, index, tid, referenced_asset_ids)
                    if tid not in reusable.setdefault('segmentTurnIds', []):
                        reusable['segmentTurnIds'].append(tid)
                    self._write_raw(directory, data)
                    return reusable
            task = {
                'taskId': tid,
                'conversationId': cid,
                'mode': mode,
                'runtime': runtime,
                'planOnly': plan_only,
                'stage': initial_stage,
                'latestTurnId': tid,
                'referencedAssetIds': [str(aid) for aid in referenced_asset_ids],
                'planRevision': 0,
                'plan': None,
                'confirmedPlanRevision': None,
                'executionContinuationId': None,
                'activeDecisionId': None,
                'pendingContinuationId': None,
                'segmentTurnIds': [tid],
                'acceptedReceipts': [],
                'pendingWrites': [],
                'error': None,
                'errorCode': None,
            }
            data['tasks'][tid] = task
            self._write_raw(directory, data)
            return task

    def get_task(self, project_id: UUID, task_id: UUID | str) -> dict | None:
        self.projects._published_manifest(project_id)
        with self.projects._conv_lock(project_id):
            directory, _ = self.projects._find(None, project_id)
            if not self._file(directory).is_file():
                return None
            data = self._read_raw(directory)
            return data['tasks'].get(str(task_id))

    def task_for_turn(self, project_id: UUID, turn_id: UUID | str) -> dict | None:
        try:
            self.projects._published_manifest(project_id)
            with self.projects._conv_lock(project_id):
                directory, _ = self.projects._find(None, project_id)
                if not self._file(directory).is_file():
                    return None
                return self._find_task(self._read_raw(directory), turn_id)
        except ProjectError as err:
            if err.status == 404:
                return None
            raise

    def decisions_for_turn(self, project_id: UUID, turn_id: UUID | str, *, directory: Path | None = None) -> list[dict]:
        tid = str(turn_id)
        if directory is None:
            try:
                directory, _ = self.projects._published_manifest(project_id)
            except ProjectError as err:
                if err.status == 404:
                    return []
                raise
        if not self._file(directory).is_file():
            return []
        data = self._read_raw(directory)
        matches = []
        for decision in data['decisions'].values():
            if decision.get('answers') is None or decision.get('status') == 'invalidated':
                continue
            task = data['tasks'].get(decision.get('taskId')) or {}
            belongs = (
                decision.get('turnId') == tid
                or decision.get('continuationId') == tid
                or (tid in task.get('segmentTurnIds', []) and task.get('latestTurnId') == tid)
            )
            if belongs:
                matches.append(copy.deepcopy(decision))
        return sorted(matches, key=lambda item: str(item.get('requestId', '')))

    def record_question(self, project_id: UUID, turn_id: UUID, call_id: str, payload: AskUserInput) -> dict:
        request_id = str(uuid5(turn_id, f'ask_user:{call_id}'))
        request_fingerprint = 'sha256:' + sha256(payload.model_dump_json().encode('utf-8')).hexdigest()
        with self._open_store(project_id, include_snapshot=True) as (_, directory, snapshot, data):
            task = self._find_task(data, turn_id) or self._lazy_auto_task(directory, data, project_id, turn_id)
            if task is None:
                raise ProjectError('找不到当前对话任务上下文。', 404, code='missing_object')
            index = self._require_current_conversation(directory, task, project_id, turn_id)

            existing = data['decisions'].get(request_id)
            if existing is not None:
                if existing.get('requestFingerprint') != request_fingerprint:
                    raise ProjectError('工具调用标识被用于不同输入。', 409, code='command_conflict')
                if (
                    existing['status'] in _PENDING_DECISION_STATUSES
                    and task.get('activeDecisionId') == request_id
                    and not self._decision_is_current(
                        snapshot.model_dump(mode='json'), task, existing,
                        index.superseded_turns(task['conversationId']),
                    )
                ):
                    self._invalidate_decision(existing, task)
                    self._write_raw(directory, data)
                return {'decision': existing, 'task': task}

            self._require_current_turn(data, task, turn_id)
            if task.get('activeDecisionId'):
                active_dec = data['decisions'].get(task['activeDecisionId'])
                if active_dec and active_dec.get('status') == 'waiting_input':
                    raise ProjectError('当前任务已有待回答的问题，请等待用户回答后再继续。', 409, code='task_waiting_input')

            requires_new_confirmation = task['stage'] == 'executing' and task.get('plan') is not None
            if payload.plan is not None:
                summary = payload.plan if isinstance(payload.plan, str) else payload.plan.summary
                steps = (
                    extract_plan_steps(payload.plan)
                    if isinstance(payload.plan, str)
                    else (payload.plan.steps or extract_plan_steps(payload.plan.summary))
                )
                self._apply_plan_update_locked(
                    task, summary, steps, str(turn_id), snapshot=snapshot, force_revision=requires_new_confirmation,
                )
            elif requires_new_confirmation:
                plan = task['plan']
                self._apply_plan_update_locked(
                    task, plan['summary'], self._plan_step_inputs(plan), str(turn_id),
                    snapshot=snapshot, force_revision=True, pause_only=True,
                )

            assistant_message_id = str(uuid5(turn_id, 'assistant'))
            decision = {
                'requestId': request_id,
                'requestFingerprint': request_fingerprint,
                'taskId': task['taskId'],
                'conversationId': task['conversationId'],
                'turnId': str(turn_id),
                'messageId': assistant_message_id,
                'callId': call_id,
                'stage': payload.stage,
                'planRevision': int(task.get('planRevision', 0)),
                'relatedVersions': capture_related_versions(snapshot.model_dump(mode='json'), task),
                'questions': [q.model_dump(mode='json') for q in payload.questions],
                'status': 'waiting_input',
                'answers': None,
                'answerFingerprint': None,
                'continuationId': None,
                'error': None,
                'errorCode': None,
            }
            data['decisions'][request_id] = decision
            task['stage'] = 'waiting_input'
            task['activeDecisionId'] = request_id
            task['confirmedPlanRevision'] = None
            self._write_raw(directory, data)
            return {'decision': decision, 'task': task}

    @staticmethod
    def _plan_step_inputs(plan: dict) -> list[PlanStepInput]:
        return [PlanStepInput(content=step['content'], kind=step.get('kind', 'write')) for step in plan['steps']]

    @staticmethod
    def _normalize_plan_steps(summary: str, steps: list[PlanStep]) -> list[PlanStepInput]:
        return [
            PlanStepInput(content=step, kind='write') if isinstance(step, str) else step
            for step in steps or extract_plan_steps(summary)
        ]

    def _apply_plan_update_locked(
        self, task: dict, summary: str, steps: list[PlanStep], turn_id: str, *,
        snapshot=None, force_revision=False, retain_step_ids: list[str] | None = None,
        allow_auto_append: bool = False, pause_only: bool = False,
    ) -> dict:
        cleaned_summary = summary.strip()
        if not cleaned_summary:
            return task.get('plan') or {}
        current_plan = task.get('plan')
        steps = self._normalize_plan_steps(cleaned_summary, steps)
        old_steps = current_plan['steps'] if current_plan else []
        old_keys = [(step['content'], step.get('kind', 'write')) for step in old_steps]
        keys = [(step.content, step.kind) for step in steps]
        same_summary = bool(current_plan and current_plan['summary'] == cleaned_summary)
        inputs = None
        if snapshot is not None and task.get('referencedAssetIds'):
            inputs = snapshot.model_dump(mode='json', include={'assets'})
        inputs_changed = 'previousPlanInputs' in task or (
            inputs is not None and current_plan is not None and not related_versions_valid(inputs, task, current_plan)
        )
        unchanged = same_summary and old_keys == keys and not inputs_changed
        if unchanged and not force_revision:
            return current_plan

        appended_steps = keys[len(old_keys):]
        auto_append = (
            allow_auto_append and same_summary and not inputs_changed and bool(appended_steps)
            and keys[:len(old_keys)] == old_keys and not set(old_keys).intersection(appended_steps)
        )
        if (
            retain_step_ids is None and task['stage'] == 'running'
            and current_plan and current_plan.get('modelAuthored') is False and not auto_append
        ):
            raise ProjectError('此回合已无权更新任务，请查看当前任务状态。', 409, code='plan_revision_stale')
        previous_by_key = {}
        keep_by_position = (pause_only or unchanged or auto_append) and retain_step_ids is None
        if retain_step_ids is not None:
            old_counts, counts = Counter(old_keys), Counter(keys)
            previous_by_key = {
                key: step for key, step in zip(old_keys, old_steps)
                if old_counts[key] == counts[key] == 1 and step['id'] in retain_step_ids
                and (not inputs_changed or key[1] == 'write')
            }
            if len(previous_by_key) != len(retain_step_ids):
                raise ProjectError('计划步骤已变更，请检查保留的步骤。', 409, code='plan_revision_stale')

        pending_calls = {entry.get('callId') for entry in task.get('pendingWrites', [])}
        accepted_receipts = [entry for entry in task.get('acceptedReceipts', []) if not entry.get('retryable')]
        write_calls = {
            entry.get('callId') for entry in accepted_receipts if entry.get('status') in {'applied', 'accepted', 'noop'}
        }
        execution_calls = pending_calls | set(task.get('pendingReads', {})) | write_calls | {
            entry.get('callId') for entry in accepted_receipts if entry.get('status') == 'verified'
        }

        rejected_calls = {
            entry.get('callId') for entry in task.get('acceptedReceipts', []) if entry.get('status') == 'rejected'
        } - execution_calls
        old_operation_ids = {}
        drops_executed_write = False
        for key, previous in zip(old_keys, old_steps):
            previous_id = previous.get('operationId') or str(uuid5(
                UUID(task['taskId']), f"plan:{current_plan['revision']}:{previous['id']}",
            ))
            old_operation_ids[previous['id']] = previous_id
            if previous['status'] != 'failed' and (keep_by_position or previous_by_key.get(key) is previous):
                continue
            call_id = f'cli:{previous_id}'
            if call_id in pending_calls:
                raise ProjectError('原操作状态待核对，暂不能执行新版计划。', 409, code='continuation_status_unknown')
            if not pause_only and (call_id in write_calls or (key[1] == 'write' and previous['status'] == 'completed')):
                drops_executed_write = True

        has_write_steps = any(step.kind == 'write' for step in steps)
        old_calls = {f'cli:{operation_id}' for operation_id in old_operation_ids.values()}
        if has_write_steps and pending_calls - old_calls:
            raise ProjectError('原操作状态待核对，暂不能执行新版计划。', 409, code='continuation_status_unknown')
        revises_detached_write = has_write_steps and write_calls - old_calls and not pause_only
        if retain_step_ids is None and (drops_executed_write or revises_detached_write):
            raise ProjectError(
                '修订可能重做已执行的写入。请先确认要沿用或重做的步骤。', 409,
                code='plan_step_reexecution_required',
            )

        next_revision = int(task.get('planRevision', 0)) + 1
        plan_steps = []
        for index, (key, step) in enumerate(zip(keys, steps), start=1):
            step_id = f'step-{index}'
            previous = old_steps[index - 1] if keep_by_position and index <= len(old_steps) else previous_by_key.get(key)
            status = 'pending'
            operation_id = None
            previous_id = old_operation_ids[previous['id']] if previous is not None else None
            if pause_only and previous is not None:
                status, operation_id = previous['status'], previous_id
            elif previous is not None and previous['status'] != 'failed' and f'cli:{previous_id}' not in rejected_calls:
                if previous['status'] == 'completed' or f'cli:{previous_id}' in execution_calls:
                    status, operation_id = previous['status'], previous_id
                elif keep_by_position:
                    status, operation_id = previous['status'], previous.get('operationId')
            if retain_step_ids is not None and previous is not None and operation_id is None:
                raise ProjectError('保留的步骤缺少执行记录，请检查当前计划。', 409, code='plan_revision_stale')
            plan_steps.append({
                'id': step_id, **step.model_dump(), 'status': status,
                **({'operationId': operation_id} if operation_id else {}),
            })
        plan_obj = {
            'revision': next_revision,
            'summary': cleaned_summary,
            'steps': plan_steps,
            'updatedAtTurnId': str(turn_id),
            'modelAuthored': True,
        }
        if pause_only and inputs_changed:
            task.setdefault('previousPlanInputs', task['referencedAssetIds'])
        else:
            task.pop('previousPlanInputs', None)
        task['planRevision'] = next_revision
        if inputs is not None:
            plan_obj['relatedVersions'] = capture_related_versions(inputs, task)
        task['plan'] = plan_obj
        task['confirmedPlanRevision'] = None
        return plan_obj

    def save_plan(self, project_id: UUID, turn_id: UUID, payload: UpdatePlanInput) -> dict:
        with self._open_store(project_id) as (_, directory, _, data):
            task = self._find_task(data, turn_id) or self._lazy_auto_task(directory, data, project_id, turn_id)
            if task is None:
                raise ProjectError('找不到当前对话任务上下文。', 404, code='missing_object')
            self._require_current_conversation(directory, task, project_id, turn_id)
            stage = task['stage']
            plan = task.get('plan') or {}
            tid = str(turn_id)
            if (
                stage == 'waiting_confirmation'
                and plan.get('modelAuthored') is True
                and plan.get('updatedAtTurnId') == task.get('executionContinuationId') == tid
                and plan.get('revision') == task['planRevision']
                and plan['summary'] == payload.summary.strip()
                and (payload.planOnly is None or payload.planOnly == task.get('planOnly', False))
                and self._plan_step_inputs(plan) == self._normalize_plan_steps(payload.summary, payload.steps)
            ):
                return {'plan': plan, 'task': task}

            self._require_current_turn(data, task, turn_id)
            if stage == 'executing' and task.get('planOnly') and payload.planOnly is False:
                raise ProjectError('此回合已无权更新任务，请查看当前任务状态。', 409, code='plan_revision_stale')
            snapshot = self._require_planning_inputs(project_id, directory, data, task)
            if payload.planOnly:
                task['planOnly'] = True
            previous_revision = task['planRevision']
            force_revision = (
                stage == 'resuming'
                or (stage == 'executing' and bool(task.get('planOnly')))
                or (stage == 'planning' and bool(plan) and plan.get('updatedAtTurnId') != tid)
            )
            plan_obj = self._apply_plan_update_locked(
                task, payload.summary, payload.steps, tid, snapshot=snapshot, force_revision=force_revision,
                allow_auto_append=stage == 'running' and task.get('mode') == 'auto' and not task.get('planOnly'),
            )
            if (
                (task.get('mode') == 'ask' or bool(task.get('planOnly')))
                and stage != 'waiting_input'
                and plan_obj.get('updatedAtTurnId') == tid
                and (stage != 'executing' or task['planRevision'] != previous_revision)
            ):
                task['stage'] = 'waiting_confirmation'
            elif stage == 'running' and task['mode'] == 'auto' and not task.get('planOnly'):
                for step in plan_obj['steps']:
                    step['operationId'] = str(step_operation_id(task, step))
            self._write_raw(directory, data)
            return {'plan': plan_obj, 'task': task}

    def _refresh_write_steps(self, project_id, directory, tasks, manifest=None):
        jobs = None
        changed = False
        for task in tasks:
            auto = task.get('mode') == 'auto' and not task.get('planOnly')
            if not task.get('acceptedReceipts') or (
                not auto and task['stage'] not in {'waiting_confirmation', 'answer_saved', 'status_unknown'}
            ):
                continue
            steps = {
                f'cli:{step_operation_id(task, step)}': step
                for step in (task.get('plan') or {}).get('steps', [])
                if step.get('kind', 'write') == 'write' and step['status'] in {'pending', 'in_progress'}
            }
            if not steps:
                continue
            for receipt in task['acceptedReceipts']:
                step = steps.get(receipt.get('callId'))
                if step is None or receipt.get('retryable') or receipt.get('receipt', {}).get('stepId'):
                    continue
                if receipt.get('jobIds') and jobs is None:
                    if manifest is None:
                        _, manifest = self.projects._find(None, project_id)
                    snapshot = self.projects._current(None, project_id, directory, manifest).snapshot
                    jobs = {str(job.id): job for job in snapshot.jobs}
                outcome = receipt_outcome(receipt, jobs or {}, directory)
                if outcome != step['status']:
                    step['status'] = outcome
                    changed = True
        return changed

    def finalize_segment(
        self,
        project_id: UUID,
        turn_id: UUID,
        *,
        reply_text: str,
        segment_status: str,
        error: str | None = None,
        before_model: bool = False,
    ) -> dict | None:
        """Update task and decision state when a turn or continuation segment ends."""
        with self._open_store(project_id, wait_for_publication=True) as (_, directory, _, data):
            task = self._find_task(data, turn_id)
            if task is None:
                return None
            tid = str(turn_id)
            stage = task['stage']
            decision = next(
                (d for d in data['decisions'].values() if d['taskId'] == task['taskId'] and d.get('continuationId') == tid),
                None,
            )
            question = data['decisions'].get(task.get('activeDecisionId'), {})
            model_pending = task.get('pendingModelTurnId') == tid
            if stage in {'waiting_input', 'answer_saved', 'resuming'} and question.get('turnId') == tid:
                if model_pending:
                    task.pop('pendingModelTurnId')
                continuation_completed = decision is not None and decision['status'] == 'resuming'
                if continuation_completed:
                    self._complete_continuation(task, decision)
                if model_pending or continuation_completed:
                    self._write_raw(directory, data)
                return task

            if (
                decision is not None
                and decision['status'] == 'resuming'
                and task.get('activeDecisionId') != decision['requestId']
                and task.get('pendingContinuationId') != tid
                and any(
                    child['taskId'] == task['taskId'] and child.get('turnId') == tid and child.get('answers') is not None
                    for child in data['decisions'].values()
                )
            ):
                self._complete_continuation(task, decision)
                self._write_raw(directory, data)
                return task

            if stage == 'waiting_confirmation':
                plan = task.get('plan') or {}
                if (
                    plan.get('updatedAtTurnId') != tid
                    or not plan.get('modelAuthored', plan.get('revision') == 1)
                    or task.get('executionContinuationId') == _execution_continuation_id(task['taskId'], task['planRevision'])
                ):
                    return task

            saved_continuation_plan = decision is not None and self._has_continuation_plan(task, decision)
            if stage == 'executing':
                current = write_allowed(task, turn_id)
            elif decision is not None:
                expected_status = 'status_unknown' if stage == 'status_unknown' else 'resuming'
                current = (
                    (stage in {'resuming', 'waiting_confirmation'} or (stage == 'status_unknown' and saved_continuation_plan))
                    and decision['status'] == expected_status
                    and task.get('activeDecisionId') == decision['requestId']
                    and task.get('pendingContinuationId') == tid
                )
            else:
                current = stage in {'planning', 'running', 'waiting_confirmation'} and task.get('latestTurnId') == tid
            if not current:
                return task

            if stage == 'running':
                self._refresh_write_steps(project_id, directory, [task])
            if model_pending:
                before_model = True
                task.pop('pendingModelTurnId')

            if segment_status in {'interrupted', 'stopped'} and not saved_continuation_plan:
                if decision is not None and decision['status'] == 'resuming':
                    if before_model and segment_status == 'stopped':
                        decision.update(status='answer_saved', error=None, errorCode=None)
                    elif before_model:
                        decision.update(status='resume_failed', error=None, errorCode='continuation_resume_failed')
                    else:
                        decision.update(status='status_unknown', error=None, errorCode='continuation_status_unknown')
                    task['stage'] = 'answer_saved' if before_model else 'status_unknown'
                    task.update(error=None, errorCode=decision['errorCode'] if segment_status == 'interrupted' else None)
                elif task.get('executionContinuationId') == tid:
                    task['stage'] = 'waiting_confirmation' if before_model else 'status_unknown'
                    if before_model:
                        task['confirmedPlanRevision'] = None
                    code = 'plan_execution_start_failed' if before_model else 'continuation_status_unknown'
                    task.update(error=None, errorCode=code if segment_status == 'interrupted' else None)
                else:
                    task['stage'] = 'interrupted'
                    task['error'] = error
                self._write_raw(directory, data)
                return task

            if decision is not None and not saved_continuation_plan:
                decision['status'] = 'resume_failed'
                decision['errorCode'] = 'continuation_plan_missing'
                task['stage'] = 'answer_saved'
                self._write_raw(directory, data)
                return task

            if decision is not None and decision['status'] in {'resuming', 'status_unknown', 'answer_saved'}:
                self._complete_continuation(task, decision)
                if task['stage'] == 'status_unknown':
                    task['stage'] = 'resuming'

            if task.get('executionContinuationId') == str(turn_id):
                if write_allowed(task, turn_id):
                    _, manifest = self.projects._find(None, project_id)
                    snapshot = self.projects._current(None, project_id, directory, manifest).snapshot
                    jobs = {str(job.id): job for job in snapshot.jobs}
                    task['stage'] = execution_outcome(task, jobs, directory)
            elif task['stage'] in {'planning', 'resuming', 'waiting_confirmation', 'running'}:
                plan_updated_in_turn = (
                    task['stage'] != 'running'
                    and task.get('plan') is not None
                    and task['plan'].get('updatedAtTurnId') == str(turn_id)
                )
                if plan_updated_in_turn:
                    task['stage'] = 'waiting_confirmation'
                elif task['stage'] != 'running' and task.get('plan') is not None:
                    task['stage'] = 'planning'
                elif task.get('planOnly') and reply_text.strip():
                    snapshot = self._require_planning_inputs(project_id, directory, data, task)
                    self._apply_plan_update_locked(
                        task, reply_text.strip(), extract_plan_steps(reply_text), str(turn_id), snapshot=snapshot,
                    )
                    task['stage'] = 'waiting_confirmation'
                else:
                    task['stage'] = 'completed'

            self._write_raw(directory, data)
            return task

    @staticmethod
    def _decision_is_current(snapshot: dict, task: dict | None, decision: dict, superseded: set[str]) -> bool:
        return (
            task is not None
            and task.get('activeDecisionId') == decision['requestId']
            and decision['turnId'] not in superseded
            and related_versions_valid(snapshot, task, decision)
        )

    @staticmethod
    def _invalidate_decision(decision: dict, task: dict | None) -> bool:
        changed = decision['status'] != 'invalidated'
        decision['status'] = 'invalidated'
        if decision.get('errorCode') in {'continuation_resume_failed', 'continuation_plan_missing'}:
            decision.update(error=None, errorCode=None)
            changed = True
        if task is None:
            return changed

        if task.get('activeDecisionId') == decision['requestId']:
            task['activeDecisionId'] = None
            changed = True
        continuation_id = decision.get('continuationId')
        if continuation_id and task.get('pendingContinuationId') == continuation_id:
            task['pendingContinuationId'] = None
            changed = True

        waiting_for_answer = task['stage'] == 'waiting_input'
        waiting_to_continue = task['stage'] == 'answer_saved' and not task.get('pendingContinuationId')
        if not task.get('activeDecisionId') and (waiting_for_answer or waiting_to_continue):
            task['stage'] = 'interrupted'
            if task.get('errorCode') == 'continuation_resume_failed':
                task.update(error=None, errorCode=None)
            changed = True
        return changed

    def submit_answer(
        self,
        project_id: UUID,
        session: str,
        request_id: UUID | str,
        submission: DecisionAnswerSubmit,
        *, recover_if_idle: bool = False,
    ) -> dict:
        req_id = str(request_id)
        with self._open_store(project_id, session=session, include_snapshot=True) as (lease_write, directory, snapshot, data):
            decision = data['decisions'].get(req_id)
            if decision is None:
                raise ProjectError('待回答的问题不存在。', 404, code='missing_object')
            task = data['tasks'].get(decision['taskId'])
            if task is None:
                raise ProjectError('所属对话任务不存在。', 404, code='missing_object')

            index = self._require_current_conversation(directory, task, project_id)
            normalized, fingerprint = normalize_answers(decision['questions'], submission.answers)

            recovered = recover_if_idle and self._recover_task(project_id, directory, data, task)
            status = decision['status']
            if status == 'invalidated' or (
                status in _PENDING_DECISION_STATUSES
                and not self._decision_is_current(
                    snapshot.model_dump(mode='json'), task, decision,
                    index.superseded_turns(task['conversationId']),
                )
            ):
                if self._invalidate_decision(decision, task):
                    self._write_raw(directory, data, publish_guard=lease_write)
                else:
                    with lease_write:
                        pass
                raise DecisionInvalidated('该问题已失效。请查看当前任务状态后再继续。', task['conversationId'])

            if decision.get('answers') is not None:
                if decision.get('answerFingerprint') == fingerprint:
                    if recovered:
                        self._write_raw(directory, data, publish_guard=lease_write)
                    else:
                        with lease_write:
                            pass
                    return {
                        'replayed': True,
                        'requestId': req_id,
                        'status': decision['status'],
                        'continuationId': decision['continuationId'],
                        'decision': decision,
                        'task': task,
                    }
                raise ProjectError('该问题已在其他页面提交了不同答案，已展示当前保存的结果。', 409, code='decision_answer_conflict')

            continuation_id = str(uuid5(UUID(req_id), 'continuation'))
            decision.update(
                answers=normalized,
                answerFingerprint=fingerprint,
                continuationId=continuation_id,
                status='answer_saved',
                error=None,
                errorCode=None,
            )
            task['stage'] = 'answer_saved'
            task['pendingContinuationId'] = continuation_id
            if continuation_id not in task['segmentTurnIds']:
                task['segmentTurnIds'].append(continuation_id)

            self._write_raw(directory, data, publish_guard=lease_write)
            return {
                'replayed': False,
                'requestId': req_id,
                'status': 'answer_saved',
                'continuationId': continuation_id,
                'decision': decision,
                'task': task,
            }

    def claim_continuation(
        self, project_id: UUID, session: str, continuation_id: UUID | str, *, conversation_id: UUID | None = None,
    ) -> dict:
        """Atomically transition a continuation from answer_saved (or resume_failed) to resuming."""
        cid = str(continuation_id)
        with self._open_store(project_id, session=session, include_snapshot=True) as (lease_write, directory, snapshot, data):
            decision = next((d for d in data['decisions'].values() if d.get('continuationId') == cid), None)
            if decision is None:
                raise ProjectError('接续记录不存在。', 404, code='missing_object')
            task = data['tasks'].get(decision['taskId'])
            if task is None:
                raise ProjectError('所属对话任务不存在。', 404, code='missing_object')

            index = self._require_current_conversation(directory, task, project_id, conversation_id=conversation_id)
            if decision['status'] == 'completed':
                return {'state': 'already_completed', 'decision': decision, 'task': task}
            if decision['status'] == 'status_unknown':
                raise ProjectError('上一次接续执行状态待核对，为避免重复付费调用，未自动重发。', 409, code='continuation_status_unknown')
            if decision['status'] == 'resuming':
                return {'state': 'already_resuming', 'decision': decision, 'task': task}
            if decision['status'] == 'invalidated' or not self._decision_is_current(
                snapshot.model_dump(mode='json'), task, decision,
                index.superseded_turns(task['conversationId']),
            ):
                if self._invalidate_decision(decision, task):
                    self._write_raw(directory, data, publish_guard=lease_write)
                raise DecisionInvalidated('相关素材或计划版本已变更，旧问题已失效，不会覆盖新内容。', task['conversationId'])
            if decision['status'] not in {'answer_saved', 'resume_failed'}:
                raise ProjectError('当前问题尚未保存答案，无法接续。', 409, code='decision_not_answered')

            decision.update(status='resuming', error=None, errorCode=None)
            task.update(stage='resuming', error=None, errorCode=None)
            task['pendingModelTurnId'] = cid
            if cid not in task['segmentTurnIds']:
                task['segmentTurnIds'].append(cid)
            self._write_raw(directory, data, publish_guard=lease_write)
            return {'state': 'claimed', 'decision': decision, 'task': task}

    def claim_plan_execution(
        self,
        project_id: UUID,
        session: str,
        task_id: UUID | str,
        payload: PlanConfirmInput,
        *,
        inspect_only: bool = False,
        conversation_id: UUID | None = None,
    ) -> dict:
        tid = str(task_id)
        with self._open_store(project_id, session=session) as (lease_write, directory, _, data):
            task = data['tasks'].get(tid)
            if task is None:
                raise ProjectError('对话任务不存在。', 404, code='missing_object')
            index = self._require_current_conversation(directory, task, project_id, conversation_id=conversation_id)
            if task.get('planOnly'):
                raise ProjectError('此任务只要求规划。', 409, code='plan_confirmation_required')
            if not task.get('plan') or int(task.get('planRevision', 0)) < 1:
                raise ProjectError('当前任务尚无可确认的计划版本。', 409, code='plan_missing')
            if int(payload.planRevision) != int(task['planRevision']):
                raise ProjectError('计划版本已变更，旧确认已失效，请确认最新计划版本。', 409, code='plan_revision_stale')
            if task.get('stage') == 'waiting_input':
                raise ProjectError('请先回答待决问题后再确认执行计划。', 409, code='task_waiting_input')
            if task.get('stage') == 'status_unknown':
                raise ProjectError('当前任务执行状态待核对，请先核对已生成产物或回执。', 409, code='continuation_status_unknown')

            exec_cid = _execution_continuation_id(tid, payload.planRevision)
            if (
                task.get('confirmedPlanRevision') == payload.planRevision
                and task.get('executionContinuationId') == exec_cid
            ):
                if task['stage'] == 'completed':
                    return {'state': 'already_completed', 'continuationId': exec_cid, 'task': task}
                if (
                    task['stage'] in {'executing', 'interrupted'}
                    or any(r.get('turnId') == exec_cid for r in task.get('acceptedReceipts', []))
                    or any(p.get('turnId') == exec_cid for p in task.get('pendingWrites', []))
                ):
                    return {'state': 'already_executing', 'continuationId': exec_cid, 'task': task}

            if task['stage'] != 'waiting_confirmation':
                raise ProjectError('当前计划尚未准备好确认。', 409, code='plan_confirmation_required')
            if task.get('pendingWrites'):
                raise ProjectError('原操作状态待核对，暂不能执行新版计划。', 409, code='continuation_status_unknown')
            if not self._plan_inputs_current(index, task, self._plan_snapshot(project_id, directory, task)):
                raise ProjectError('计划版本已变更，旧确认已失效，请确认最新计划版本。', 409, code='plan_revision_stale')
            if inspect_only:
                return {'state': 'ready', 'continuationId': exec_cid, 'task': task}
            for step in task['plan']['steps']:
                step.setdefault('operationId', str(step_operation_id(task, step)))
            task['confirmedPlanRevision'] = payload.planRevision
            task['executionContinuationId'] = exec_cid
            task.update(stage='executing', error=None, errorCode=None)
            task['pendingModelTurnId'] = exec_cid
            if exec_cid not in task['segmentTurnIds']:
                task['segmentTurnIds'].append(exec_cid)
            self._write_raw(directory, data, publish_guard=lease_write)
            return {'state': 'claimed', 'continuationId': exec_cid, 'task': task}

    def mark_model_dispatched(
        self, project_id: UUID, task_id: UUID, turn_id: UUID, *, inspect_only: bool = False,
    ) -> None:
        with self._open_store(project_id, include_snapshot=True) as (_, directory, snapshot, data):
            task = data['tasks'].get(str(task_id))
            if task and task['stage'] == 'planning' and task['latestTurnId'] == str(turn_id):
                self._require_planning_inputs(project_id, directory, data, task, snapshot)
                return
            if (
                task is None or task.get('pendingModelTurnId') != str(turn_id)
                or task['stage'] not in {'resuming', 'executing'}
            ):
                raise ProjectError('此执行片段的启动许可已失效。', 409, code='plan_revision_stale')
            index = ConversationIndex(directory, project_id)
            if task['stage'] == 'resuming':
                decision = data['decisions'].get(task.get('activeDecisionId'))
                if decision is None or not self._decision_is_current(
                    snapshot.model_dump(mode='json'), task, decision, index.superseded_turns(task['conversationId']),
                ):
                    if decision is not None:
                        self._invalidate_decision(decision, task)
                    task.update(stage='interrupted', activeDecisionId=None, pendingContinuationId=None)
                    task.pop('pendingModelTurnId')
                    self._write_raw(directory, data)
                    raise DecisionInvalidated('相关素材或计划版本已变更，旧问题已失效，不会覆盖新内容。', task['conversationId'])
            elif not self._plan_inputs_current(index, task, snapshot):
                task.update(stage='waiting_confirmation', confirmedPlanRevision=None)
                task.pop('pendingModelTurnId')
                self._write_raw(directory, data)
                raise ProjectError('计划版本已变更，旧确认已失效，请确认最新计划版本。', 409, code='plan_revision_stale')
            if not inspect_only:
                task.pop('pendingModelTurnId')
                self._write_raw(directory, data)

    def adjust_plan(
        self, project_id: UUID, session: str, task_id: UUID | str, payload: PlanAdjustInput,
        *, recover_if_idle: bool = False,
    ) -> dict:
        tid = str(task_id)
        explicit_selection = payload.retainStepIds is not None
        with self._open_store(
            project_id, session=session, include_snapshot=explicit_selection,
        ) as (lease_write, directory, snapshot, data):
            task = data['tasks'].get(tid)
            if task is None:
                raise ProjectError('对话任务不存在。', 404, code='missing_object')
            index = self._require_current_conversation(directory, task, project_id)
            if payload.planRevision != task['planRevision']:
                raise ProjectError('计划版本已变更，请按最新版本调整。', 409, code='plan_revision_stale')
            if recover_if_idle:
                self._recover_task(project_id, directory, data, task)
            stage = task['stage']
            running_auto = stage == 'running' and task.get('mode') == 'auto' and not task.get('planOnly')
            resolving_planning = explicit_selection and stage == 'planning'
            resolving_answer = explicit_selection and stage in {'answer_saved', 'resuming'}
            bind_to_turn = resolving_planning or resolving_answer
            resolving_refinement = bind_to_turn or (explicit_selection and running_auto)
            if not task.get('plan') or (
                stage not in {'executing', 'waiting_confirmation', 'status_unknown', 'execution_failed'}
                and not resolving_refinement
            ):
                raise ProjectError('当前计划不能调整。', 409, code='plan_confirmation_required')
            plan = task['plan']
            if stage == 'status_unknown' and task.get('executionContinuationId'):
                jobs = {}
                if any(receipt.get('jobIds') for receipt in task.get('acceptedReceipts', [])):
                    if snapshot is None:
                        _, manifest = self.projects._find(None, project_id)
                        snapshot = self.projects._current(None, project_id, directory, manifest).snapshot
                    jobs = {str(job.id): job for job in snapshot.jobs}
                execution_outcome(task, jobs, directory)
            if stage == 'status_unknown' and (
                task.get('pendingWrites') or not any(step['status'] == 'completed' for step in plan['steps'])
            ):
                raise ProjectError('原操作状态待核对，暂不能执行新版计划。', 409, code='continuation_status_unknown')
            adjusted_turn = task['latestTurnId'] if resolving_planning else plan['updatedAtTurnId']
            decision = None
            if resolving_answer:
                decision = data['decisions'].get(task.get('activeDecisionId'))
                eligible_statuses = {'resuming'} if stage == 'resuming' else {'answer_saved', 'resume_failed'}
                if (
                    decision is None or decision['taskId'] != tid or decision['status'] not in eligible_statuses
                    or decision.get('answers') is None or not decision.get('continuationId')
                    or decision['continuationId'] != task.get('pendingContinuationId')
                ):
                    raise ProjectError('当前计划不能调整。', 409, code='plan_confirmation_required')
                if (
                    decision['planRevision'] != task['planRevision']
                    or not self._decision_is_current(
                        snapshot.model_dump(mode='json'), task, decision,
                        index.superseded_turns(task['conversationId']),
                    )
                ):
                    raise DecisionInvalidated('该问题已失效。请查看当前任务状态后再继续。', task['conversationId'])
                adjusted_turn = decision['continuationId']

            snapshot = self._plan_snapshot(project_id, directory, task, snapshot)
            if not self._plan_inputs_current(index, task, snapshot):
                raise ProjectError('计划版本已变更，请按最新版本调整。', 409, code='plan_revision_stale')
            expected_turn = str(payload.expectedTurnId) if payload.expectedTurnId is not None else None
            if expected_turn != (adjusted_turn if bind_to_turn else None):
                raise ProjectError('此回合已无权更新任务，请查看当前任务状态。', 409, code='plan_revision_stale')

            task['confirmedPlanRevision'] = None
            summary = payload.prompt.strip() if payload.prompt else ''
            steps = payload.steps
            if steps is None:
                steps = extract_plan_steps(summary) if summary else self._plan_step_inputs(plan)
            adjusted = self._apply_plan_update_locked(
                task, summary or plan['summary'], steps, adjusted_turn, force_revision=True,
                snapshot=snapshot, retain_step_ids=payload.retainStepIds,
            )
            if decision is not None:
                decision.update(status='completed', error=None, errorCode=None)
                task.update(activeDecisionId=None, pendingContinuationId=None)
                if task.get('pendingModelTurnId') == adjusted_turn:
                    task.pop('pendingModelTurnId')
            adjusted['modelAuthored'] = False
            task.update(stage='running' if running_auto else 'waiting_confirmation', error=None, errorCode=None)
            self._refresh_write_steps(project_id, directory, [task])
            task.pop('pendingModelTurnId', None)
            self._write_raw(directory, data, publish_guard=lease_write)
            return task

    def require_write_authorization(self, project_id: UUID, turn_id: UUID, *unbound_call_ids: str) -> None:
        task = self.task_for_turn(project_id, turn_id)
        if task is None:
            return
        _require_write_allowed(task, turn_id)
        for call_id in unbound_call_ids:
            if _step_for_call(task, call_id) is not None or any(
                entry.get('callId') == call_id for entry in (*task['acceptedReceipts'], *task['pendingWrites'])
            ):
                raise ProjectError('工具调用标识被用于不同输入。', 409, code='command_conflict')
            self._guard_read_operation(project_id, task, call_id)

    def _guard_read_operation(self, project_id: UUID, task: dict, call_id: str, preflight: ExitStack | None = None) -> None:
        if preflight is None and call_id in task.get('pendingReads', {}):
            raise ProjectError('工具调用标识被用于不同输入。', 409, code='command_conflict')
        if not call_id.startswith('cli:'):
            return
        try:
            operation_id = UUID(call_id[4:])
        except ValueError:
            return
        path = child(child(self.projects.state_dir, 'locks'), f'read-{project_id}-{operation_id}.lock')
        if preflight is None and not path.exists():
            return
        lock = FileLock(path, timeout=0, thread_local=False)
        try:
            if preflight is None:
                with lock:
                    return
            preflight.enter_context(lock)
        except Timeout:
            raise ProjectError('工具调用标识被用于不同输入。', 409, code='command_conflict') from None

    def record_pending_write(
        self,
        project_id: UUID,
        turn_id: UUID,
        call_id: str,
        command_dict: dict,
        input_fingerprint: str,
        *,
        session: str | None = None,
    ) -> dict | None:
        """Fix operation identity before dispatch, or return an already-accepted receipt."""
        command_id = str(command_dict['commandId'])
        try:
            with self._open_existing_store(project_id) as (directory, data):
                if data is None:
                    return None
                task = self._find_task(data, turn_id)
                if task is None:
                    return None
                if session is not None:
                    with self.projects.local.lease_db_read() as db:
                        self.projects._lease(db, project_id, directory, session)
                _require_write_allowed(task, turn_id)
                step = _step_for_call(task, call_id)
                if step is not None and step.get('kind', 'write') != 'write':
                    raise ProjectError('工具调用标识被用于不同输入。', 409, code='command_conflict')
                for key in ('acceptedReceipts', 'pendingWrites'):
                    for existing in task.get(key, []):
                        same_command = existing.get('commandId') == command_id
                        same_cli_call = call_id.startswith('cli:') and existing.get('callId') == call_id
                        if not same_command and not same_cli_call:
                            continue
                        if (
                            existing.get('receipt', {}).get('stepId') or not same_command
                            or existing.get('type') != command_dict['type']
                            or (existing.get('inputFingerprint') and existing['inputFingerprint'] != input_fingerprint)
                        ):
                            raise ProjectError('工具调用标识被用于不同输入。', 409, code='command_conflict')
                        if key == 'pendingWrites':
                            raise ProjectError('原操作状态待核对，未重新派发。', 409, code='continuation_status_unknown')
                        if not existing.get('retryable') and existing.get('receipt'):
                            return existing['receipt']
                if step is None:
                    self._guard_read_operation(project_id, task, call_id)
                if task['stage'] == 'running' and step is None:
                    return None

                task.setdefault('pendingWrites', []).append({
                    'commandId': command_id,
                    'callId': call_id,
                    'turnId': str(turn_id),
                    'type': command_dict['type'],
                    'inputFingerprint': input_fingerprint,
                    'command': command_dict,
                    'dispatchState': 'reserved',
                })
                self._write_raw(directory, data)
                return None
        except ProjectError as err:
            if err.status == 404:
                return None
            raise

    def begin_pending_write(self, project_id: UUID, turn_id: UUID, command_id: str, session: str) -> None:
        with self._open_existing_store(project_id) as (directory, data):
            if data is None:
                return
            task = self._find_task(data, turn_id)
            if task is None:
                return
            pending = next((item for item in task.get('pendingWrites', []) if item['commandId'] == command_id), None)
            if pending is None and task['stage'] == 'running':
                return
            if pending is None or pending.get('dispatchState') != 'reserved' or pending['turnId'] != str(turn_id):
                raise ProjectError('该操作的派发状态已变更。', 409, code='continuation_status_unknown')
            try:
                with self.projects.local.lease_db_read() as db:
                    self.projects._lease(db, project_id, directory, session)
                _require_write_allowed(task, turn_id)
            except ProjectError:
                task['pendingWrites'].remove(pending)
                self._write_raw(directory, data)
                raise
            pending['dispatchState'] = 'dispatched'
            self._write_raw(directory, data)

    def command_id_for_write(self, project_id: UUID, turn_id: UUID, call_id: str) -> UUID:
        if call_id.startswith('cli:'):
            task = self.task_for_turn(project_id, turn_id)
            if task is not None:
                for item in (*task.get('acceptedReceipts', []), *task.get('pendingWrites', [])):
                    if item.get('callId') == call_id and not item.get('receipt', {}).get('stepId'):
                        return UUID(item['commandId'])
        return agent_call_command_id(turn_id, call_id)

    def record_accepted_receipt(
        self,
        project_id: UUID,
        turn_id: UUID,
        call_id: str,
        command_dict: dict,
        input_fingerprint: str,
        receipt: dict,
    ) -> None:
        command_id = str(command_dict['commandId'])
        try:
            with self._open_existing_store(project_id) as (directory, data):
                if data is None:
                    return
                task = self._find_task(data, turn_id)
                if task is None:
                    return
                if task['stage'] == 'running':
                    step = _step_for_call(task, call_id)
                    if step is None or step.get('kind', 'write') != 'write':
                        return
                    jobs = {}
                    if receipt.get('jobIds'):
                        _, manifest = self.projects._find(None, project_id)
                        snapshot = self.projects._current(None, project_id, directory, manifest).snapshot
                        jobs = {str(job.id): job for job in snapshot.jobs}
                    step['status'] = receipt_outcome(receipt, jobs, directory)
                task['pendingWrites'] = [p for p in task.get('pendingWrites', []) if p.get('commandId') != command_id]
                self._store_committed_receipt(
                    task,
                    self._receipt_entry(command_id, call_id, turn_id, command_dict['type'], receipt, input_fingerprint=input_fingerprint),
                )
                if task['stage'] == 'waiting_confirmation':
                    self._refresh_write_steps(project_id, directory, [task])
                self._write_raw(directory, data)
        except ProjectError as err:
            if err.status == 404:
                return
            raise

    def record_pre_write_failure(
        self,
        project_id: UUID,
        turn_id: UUID,
        call_id: str,
        command_dict: dict,
        input_fingerprint: str,
        error: str,
        code: str | None = None,
        *,
        invalid_input: bool = False,
    ) -> bool:
        """Record a failure proven to have occurred before any business write was committed."""
        command_id = str(command_dict['commandId'])
        try:
            with self._open_existing_store(project_id) as (directory, data):
                if data is None:
                    return False
                task = self._find_task(data, turn_id)
                if task is None:
                    return False
                pending = task.get('pendingWrites', [])
                task['pendingWrites'] = [p for p in pending if p.get('commandId') != command_id]
                if task['stage'] == 'running':
                    if len(task['pendingWrites']) == len(pending):
                        return False
                    if invalid_input:
                        self._write_raw(directory, data)
                        return False
                existing_receipts = task.setdefault('acceptedReceipts', [])
                if any(r.get('commandId') == command_id and not r.get('retryable') for r in existing_receipts):
                    self._write_raw(directory, data)
                    return True
                task['acceptedReceipts'] = [r for r in existing_receipts if r.get('commandId') != command_id]
                task['acceptedReceipts'].append(
                    self._retryable_rejection(
                        command_id, call_id, turn_id, command_dict['type'], error,
                        code=code, input_fingerprint=input_fingerprint,
                    )
                )
                self._write_raw(directory, data)
                return True
        except ProjectError as err:
            if err.status == 404:
                return False
            raise

    def release_read_output(self, project_id: UUID, turn_id: UUID, call_id: str, result_id: str) -> None:
        with self._open_store(project_id) as (_, directory, _, data):
            task = self._find_task(data, turn_id)
            if task and task.get('pendingReads', {}).get(call_id, {}).get('resultId') == result_id:
                del task['pendingReads'][call_id]
                if not task['pendingReads']:
                    del task['pendingReads']
                self._write_raw(directory, data)

    def _read_output_path(self, directory: Path, result_id: str) -> Path:
        return child(self._file(directory).parent, f'read-{UUID(result_id)}.json')

    def _load_read_output(self, directory: Path, result_id: str) -> dict:
        try:
            result = read_json(self._read_output_path(directory, result_id))
            if not isinstance(result, dict) or not result:
                raise ValueError
            return result
        except (FileNotFoundError, ValueError):
            raise ProjectError('原操作状态待核对，未重新派发。', 409, code='continuation_status_unknown') from None

    def _accept_read(self, task, call_id, turn_id, step_id, tool_name, summary, input_fingerprint, file_receipt):
        receipt = {'status': 'verified', 'stepId': step_id, 'tool': tool_name, 'summary': summary}
        if pending := task.get('pendingReads', {}).pop(call_id, None):
            receipt['resultId'] = pending['resultId']
            receipt['result'] = {
                k: file_receipt[k] for k in ('ok', 'filmstripPath', 'mobileFilmstripPath') if k in file_receipt
            } if tool_name == 'motion_inspect' else file_receipt
            if not task['pendingReads']:
                del task['pendingReads']
        task['acceptedReceipts'].append(self._receipt_entry(
            call_id.removeprefix('cli:'), call_id, turn_id, tool_name, receipt, input_fingerprint=input_fingerprint,
        ))

    def record_step_completion(
        self,
        project_id: UUID,
        turn_id: UUID,
        call_id: str,
        tool_name: str,
        summary: str,
        *,
        step_id: str | None = None,
        input_fingerprint: str | None = None,
        preflight: ExitStack | None = None,
        read_step_id: str | None = None,
        file_output: bool = False,
        file_receipt: dict | None = None,
    ) -> dict | None:
        """Check a read before dispatch or record a verified read or inspection."""
        try:
            with self._open_store(project_id) as (_, directory, _, data):
                task = self._find_task(data, turn_id)
                if task is None:
                    if step_id is not None:
                        raise ProjectError('找不到当前对话任务上下文。', 404, code='missing_object')
                    return None
                allowed = write_allowed(task, turn_id)
                if step_id is not None and not allowed:
                    raise ProjectError('当前计划尚未确认，不能标记执行步骤完成。', 409, code='plan_confirmation_required')
                steps = (task.get('plan') or {}).get('steps', [])
                by_call = {f"cli:{step_operation_id(task, step)}": step for step in steps}
                by_id = {step['id']: step for step in steps}
                if step_id is not None:
                    target = by_id.get(step_id)
                    if target is None:
                        err = ProjectError(f'未知计划步骤：{step_id}。', 422, code='invalid_input')
                        err._invalid_tool_input = True
                        raise err
                    expected_call = f"cli:{step_operation_id(task, target)}"
                    if call_id != expected_call and (
                        call_id in by_call or any(
                            entry.get('callId') == call_id
                            for entry in (*task.get('acceptedReceipts', []), *task.get('pendingWrites', []))
                        )
                    ):
                        raise ProjectError('工具调用标识被用于不同输入。', 409, code='command_conflict')
                    if call_id != expected_call:
                        self._guard_read_operation(project_id, task, call_id)
                    if call_id != expected_call and task['stage'] != 'running':
                        raise ProjectError('步骤标识与操作 ID 不一致。', 409)
                    effective_call = expected_call
                else:
                    if not call_id.startswith('cli:'):
                        return None
                    target = by_call.get(call_id) if allowed else None
                    effective_call = call_id

                kind = 'inspection' if step_id is not None else 'read'
                if target is not None and target.get('kind', 'write') != kind:
                    if step_id is not None:
                        raise ProjectError('只有检查步骤可以登记检查结果。', 422, code='plan_step_kind_mismatch')
                    raise ProjectError('工具调用标识被用于不同输入。', 409, code='command_conflict')

                if any(item.get('callId') == effective_call for item in task.get('pendingWrites', [])):
                    raise ProjectError('工具调用标识被用于不同输入。', 409, code='command_conflict')
                existing = next((
                    r for r in task.get('acceptedReceipts', []) if r.get('callId') == effective_call
                ), None)
                if existing is not None and (
                    not existing.get('receipt', {}).get('stepId') or existing.get('type') != tool_name
                    or existing['receipt'].get('summary') != summary
                    or existing.get('inputFingerprint') != input_fingerprint
                ):
                    raise ProjectError('工具调用标识被用于不同输入。', 409, code='command_conflict')
                pending = task.get('pendingReads', {}).get(effective_call)
                if pending and (pending['type'] != tool_name or pending['inputFingerprint'] != input_fingerprint):
                    raise ProjectError('工具调用标识被用于不同输入。', 409, code='command_conflict')
                if preflight is not None:
                    if existing is not None:
                        receipt = existing['receipt']
                        if tool_name == 'motion_inspect' and 'resultId' in receipt:
                            return {**receipt, 'result': self._load_read_output(directory, receipt['resultId'])}
                        return receipt
                    if pending and target is None:
                        raise ProjectError('原操作状态待核对，未重新派发。', 409, code='continuation_status_unknown')
                    self._guard_read_operation(project_id, task, call_id, preflight if target is not None else None)
                    if target is None:
                        return None
                    if pending:
                        file_receipt = self._load_read_output(directory, pending['resultId'])
                    else:
                        prior = {'status': 'pending', 'stepId': target['id']}
                        if file_output:
                            prior['resultId'] = str(uuid4())
                            task.setdefault('pendingReads', {})[call_id] = dict(
                                resultId=prior['resultId'], type=tool_name, inputFingerprint=input_fingerprint,
                                stepId=target['id'], turnId=str(turn_id), summary=summary,
                            )
                            self._write_raw(directory, data)
                        return prior
                if target is None and read_step_id is None:
                    return None
                if existing is None:
                    if pending and preflight is None:
                        durable_json(self._read_output_path(directory, pending['resultId']), file_receipt)
                    self._accept_read(task, effective_call, turn_id, read_step_id or target['id'],
                                      tool_name, summary, input_fingerprint, file_receipt)
                if target is not None:
                    target['status'] = 'completed'
                self._write_raw(directory, data)
                if preflight is not None:
                    return {'status': 'verified', 'result': file_receipt}
                if target is None:
                    return None
                return {
                    'status': 'completed',
                    'stepId': target['id'],
                    'taskId': task['taskId'],
                    'planRevision': task['planRevision'],
                    'task': task,
                }
        except ProjectError as err:
            if err.status == 404 and step_id is None:
                return None
            raise

    @staticmethod
    def _has_continuation_plan(task: dict, decision: dict) -> bool:
        plan = task.get('plan')
        return bool(
            plan and plan['updatedAtTurnId'] == decision.get('continuationId')
            and plan['revision'] > decision['planRevision']
        )

    @staticmethod
    def _complete_continuation(task: dict, decision: dict) -> None:
        decision.update(status='completed', error=None, errorCode=None)
        if task.get('activeDecisionId') == decision['requestId']:
            task['activeDecisionId'] = None
        if task.get('pendingContinuationId') == decision['continuationId']:
            task['pendingContinuationId'] = None

    @staticmethod
    def _needs_recovery(task):
        return (
            task.get('pendingWrites') or task.get('pendingReads') or task.get('pendingModelTurnId')
            or (task['stage'] in {'resuming', 'waiting_confirmation'} and task.get('pendingContinuationId'))
            or (task['stage'] in {'executing', 'status_unknown', 'waiting_jobs'} and task.get('executionContinuationId'))
        )

    def _recover_task(self, project_id, directory, data, task, *, owns_execution=False):
        if not self._needs_recovery(task):
            return False
        if not owns_execution and self.projects._assistant_execution_busy(project_id, UUID(task['conversationId'])):
            return False
        _, manifest = self.projects._find(None, project_id)
        decisions = [d for d in data['decisions'].values() if d['taskId'] == task['taskId']]
        return self._reconcile_tasks(project_id, directory, manifest, [task], decisions)

    def _reconcile_tasks(self, project_id, directory, manifest, tasks, decisions):
        changed = False
        for task in tasks:
            for call_id, pending in list(task.get('pendingReads', {}).items()):
                try:
                    with ExitStack() as stack:
                        self._guard_read_operation(project_id, task, call_id, stack)
                        result = self._load_read_output(directory, pending['resultId'])
                except (ProjectError, OSError, ValueError):
                    continue
                step = _step_for_call(task, call_id)
                if step is not None and step.get('kind') != 'read':
                    continue
                self._accept_read(task, call_id, pending['turnId'], step['id'] if step else pending['stepId'],
                                  pending['type'], pending['summary'], pending['inputFingerprint'], result)
                if step is not None:
                    step['status'] = 'completed'
                changed = True
            remaining_pending: list[dict] = []
            for pending in task.get('pendingWrites', []):
                cmd_uuid = UUID(pending['commandId'])
                uncertain = False
                committed = None
                if pending['type'] == 'timeline_package_import':
                    try:
                        request = TimelinePackageImportFile.model_validate(pending['command']['payload'])
                        result = CreationTimelinePackages(self.projects).reconcile_execution_import(project_id, request)
                    except (ProjectError, ValueError, KeyError, OSError):
                        uncertain = True
                    else:
                        if result is not None:
                            uncertain = result.status == 'registered'
                            if not uncertain:
                                committed = {'status': result.status, 'result': result.model_dump(mode='json')}
                elif pending['type'] == 'tool_task':
                    request = pending['command']['payload']
                    tool_task = _tool_task_record(directory, request['taskId'])
                    action = request['action']
                    dispatched = pending.get('dispatchState') != 'reserved'
                    uncertain = dispatched and action != 'submit'
                    if dispatched and tool_task is not None and tool_task['tool'] == request['tool']:
                        if action == 'submit' and matches_tool_task_submission(tool_task, request):
                            committed = tool_task_receipt(action, request['taskId'], tool_task)
                        elif action == 'cancel' and (tool_task.get('cancelRequested') or cancel_has_no_effect(tool_task)):
                            committed = tool_task_receipt(action, request['taskId'], tool_task)
                        elif action == 'publish':
                            publication = reconcile_tool_task_publication(self.projects, tool_task, cmd_uuid)
                            if publication is not None:
                                state, result = publication
                                uncertain = False
                                if state == 'placed':
                                    committed = tool_task_receipt(action, request['taskId'], result)
                elif pending['type'] in {'voice_create', 'voice_delete'}:
                    uncertain = pending.get('dispatchState') != 'reserved'
                else:
                    try:
                        if pending['type'] == 'motion_publication':
                            payload = pending['command']['payload']
                            publication = replay_motion_publication(
                                self.projects, project_id, command_id=cmd_uuid, item_id=UUID(payload['publishItemId']),
                                editor_id=UUID(payload['editorId']) if 'editorId' in payload else None,
                                title=str(payload['title']) if payload.get('title') is not None else None,
                            )
                            receipt = publication[0] if publication else None
                        else:
                            command = parse_command(pending['command'])
                            if command.projectId != project_id or command.commandId != cmd_uuid or command.type != pending['type']:
                                remaining_pending.append(pending)
                                continue
                            receipt = self.projects.replay(command)
                    except ProjectError as err:
                        if err.code != 'command_conflict':
                            raise
                        uncertain = True
                    except (ValueError, KeyError):
                        uncertain = True
                    else:
                        if receipt is not None:
                            committed = receipt.model_dump(mode='json')
                        elif pending['type'] == 'motion_publication' and pending.get('dispatchState') != 'reserved':
                            try:
                                imported = self.projects.receipt(project_id, uuid5(cmd_uuid, 'motion-import'))
                            except ProjectError as missing_import:
                                if missing_import.status != 404:
                                    raise
                            else:
                                uncertain = imported.status == 'applied'

                if committed is not None:
                    self._store_committed_receipt(
                        task,
                        self._receipt_entry(
                            pending['commandId'], pending['callId'], pending['turnId'], pending['type'],
                            committed, input_fingerprint=pending.get('inputFingerprint'),
                        ),
                    )
                    changed = True
                elif uncertain:
                    remaining_pending.append(pending)
                elif pending.get('dispatchState') != 'reserved':
                    if not any(r.get('commandId') == pending['commandId'] for r in task.get('acceptedReceipts', [])):
                        task.setdefault('acceptedReceipts', []).append(
                            self._retryable_rejection(
                                pending['commandId'], pending['callId'], pending['turnId'], pending['type'],
                                '操作在提交工程写入前中断，可按原输入重试。',
                                input_fingerprint=pending.get('inputFingerprint'),
                            )
                        )
                    changed = True

            if remaining_pending != task.get('pendingWrites', []):
                task['pendingWrites'] = remaining_pending
                changed = True

        changed = self._project_segments(project_id, directory, manifest, tasks, decisions) or changed
        if changed:
            self._refresh_write_steps(project_id, directory, tasks, manifest)
        return changed

    def _project_segments(self, project_id, directory, manifest, tasks, decisions):
        changed = False
        jobs = None
        resuming_decisions = {decision['taskId']: decision for decision in decisions if decision['status'] == 'resuming'}
        for task in tasks:
            pending_model = task.pop('pendingModelTurnId', None)
            if pending_model:
                changed = True
            decision = resuming_decisions.get(task['taskId'])
            if (decision is not None and decision['requestId'] == task.get('activeDecisionId')
                    and self._has_continuation_plan(task, decision)):
                self._complete_continuation(task, decision)
                if task['stage'] == 'resuming':
                    task['stage'] = 'waiting_confirmation'
                changed = True
            elif task['stage'] == 'resuming':
                can_retry = decision is not None and decision.get('continuationId') == pending_model
                task['stage'] = 'answer_saved' if can_retry else 'status_unknown'
                if decision is not None:
                    decision['status'] = 'answer_saved' if can_retry else 'status_unknown'
                changed = True
            if task['stage'] == 'executing' and pending_model == task.get('executionContinuationId') and pending_model:
                task['stage'] = 'waiting_confirmation'
                task['confirmedPlanRevision'] = None
                changed = True
            elif (
                task['stage'] in {'executing', 'status_unknown', 'waiting_jobs'}
                and task.get('executionContinuationId')
                and task.get('confirmedPlanRevision') == task.get('planRevision')
            ):
                previous_steps = [step['status'] for step in (task.get('plan') or {}).get('steps', [])]
                if jobs is None:
                    snapshot = self.projects._current(None, project_id, directory, manifest).snapshot
                    jobs = {str(job.id): job for job in snapshot.jobs}
                next_stage = execution_outcome(task, jobs, directory)
                changed = changed or task['stage'] != next_stage or previous_steps != [
                    step['status'] for step in (task.get('plan') or {}).get('steps', [])
                ]
                task['stage'] = next_stage
                if next_stage != 'status_unknown' and task.get('errorCode') == 'continuation_status_unknown':
                    task.update(error=None, errorCode=None)

        return changed

    def public_state(
        self, project_id: UUID, conversation_id: UUID | str, active_turn_id: UUID | None = None,
        *, read_only: bool = False,
    ) -> dict:
        """Project recovered receipts on reads and persist them only during writable recovery."""
        cid = str(conversation_id)

        def evaluate(directory, manifest, *, reconcile=False):
            if not self._file(directory).is_file():
                return None, False, {'tasks': [], 'decisions': []}
            data = self._read_raw(directory)
            decisions = [decision for decision in data['decisions'].values() if decision['conversationId'] == cid]
            tasks = [task for task in data['tasks'].values() if task['conversationId'] == cid]
            active_id = str(active_turn_id) if active_turn_id is not None else None
            recovery_tasks = [
                task for task in tasks
                if (active_id is None or active_id not in (task['taskId'], *task.get('segmentTurnIds', [])))
                and self._needs_recovery(task)
            ]
            snapshot = None
            changed = self._refresh_write_steps(project_id, directory, tasks, manifest)
            if reconcile and recovery_tasks:
                changed = self._reconcile_tasks(project_id, directory, manifest, recovery_tasks, decisions) or changed
            resuming = {
                (d['taskId'], d['continuationId']): d for d in decisions
                if d['status'] == 'resuming' and d.get('continuationId') != active_id
            }
            for decision in decisions:
                task = data['tasks'].get(decision['taskId'])
                if decision['status'] in _PENDING_DECISION_STATUSES:
                    if snapshot is None:
                        snapshot = self.projects._current(None, project_id, directory, manifest).snapshot.model_dump(mode='json')
                        superseded = ConversationIndex(directory, project_id).superseded_turns(cid)
                    if self._decision_is_current(snapshot, task, decision, superseded):
                        parent = resuming.get((decision['taskId'], decision['turnId']))
                        if parent is not None:
                            self._complete_continuation(task, parent)
                            changed = True
                        continue
                elif decision['status'] != 'invalidated':
                    continue
                if self._invalidate_decision(decision, task):
                    changed = True
            return data, changed or (not reconcile and bool(recovery_tasks)), {
                'tasks': tasks,
                'decisions': decisions,
            }

        self.projects._published_manifest(project_id)
        with self.projects._conv_lock(project_id):
            directory, manifest = self.projects._find(None, project_id)
            _, changed, state = evaluate(directory, manifest)
        if changed and (not read_only or active_turn_id is None):
            try:
                with self.projects._publication_lock(project_id).acquire(timeout=0), self.projects._conv_lock(project_id):
                    if read_only:
                        if self.projects._assistant_execution_busy(project_id, UUID(cid)):
                            return state
                    else:
                        self.projects._recover_project(project_id)
                    directory, manifest = self.projects._find(None, project_id)
                    data, still_changed, state = evaluate(directory, manifest, reconcile=True)
                    if not read_only and still_changed and data is not None:
                        self._write_raw(directory, data)
            except Timeout:
                pass
        return state
