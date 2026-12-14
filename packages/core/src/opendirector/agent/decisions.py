"""Project-scoped persistence for structured decisions and versioned plan drafts."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid5

from filelock import Timeout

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
from opendirector.domain.agent_runtime import ASK_SUPPORTED_RUNTIMES
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import durable_json
from opendirector.infrastructure.local_projects import child, read_json


_PENDING_DECISION_STATUSES = {'waiting_input', 'answer_saved', 'resume_failed'}


class DecisionStore:
    """Atomically persist tasks, questions and plan drafts in one project file.

    The execution gateway consumes ``stage``, ``plan.revision``,
    ``confirmedPlanRevision`` and ``executionContinuationId`` for write gating:
    executing a draft requires approval of that exact revision and the bound
    execution turn. Saving or adjusting a revision clears approval; this store
    never grants it or dispatches a write.

    ``plan.steps[].id`` is stable within a revision. The execution layer derives
    stepOperationId from taskId, plan.revision and step ID, and owns any persisted
    operationId, pendingWrites and acceptedReceipts used for write/receipt
    recovery. Draft edits retain these journals and the old executionContinuationId.
    Unchanged steps with completion or write evidence can retain their status
    and operation ID. User adjustments can explicitly select unaffected steps
    when the draft itself cannot establish equivalence. The execution layer
    reconciles receipts and advances execution outcomes.
    ``planRevision`` mirrors ``plan.revision`` (zero before the first draft)
    for question dependency snapshots. Runtime and API imports remain here.
    """

    def __init__(self, projects):
        self.projects = projects

    def _file(self, directory: Path) -> Path:
        return child(child(directory, 'agent-runs'), 'decisions.json')

    def _read_raw(self, directory: Path) -> dict:
        file = self._file(directory)
        if not file.is_file():
            return {'tasks': {}, 'decisions': {}}
        data = read_json(file)
        return {'tasks': dict(data.get('tasks') or {}), 'decisions': dict(data.get('decisions') or {})}

    def _write_raw(self, directory: Path, data: dict) -> None:
        file = self._file(directory)
        file.parent.mkdir(exist_ok=True)
        durable_json(file, data)

    @contextmanager
    def _open_store(
        self, project_id: UUID, *, session: str | None = None,
        open_project: bool = False, include_snapshot: bool = False,
    ):
        with self.projects.local.transaction() as db:
            self.projects._recover()
            directory, manifest = self.projects._find(db, project_id)
            if session is not None:
                self.projects._lease(db, project_id, directory, session, browser_only=open_project)
                if open_project:
                    self.projects.local.acquire_edit_lease(db, {'id': str(project_id), 'path': str(directory)}, session)
            snapshot = self.projects._current(db, project_id, directory, manifest).snapshot if include_snapshot else None
            yield db, directory, snapshot, self._read_raw(directory)

    @staticmethod
    def _lazy_auto_task(directory: Path, data: dict, project_id: UUID, turn_id: UUID) -> dict | None:
        conv_file = child(child(directory, 'agent-runs'), 'conversation.json')
        if not conv_file.is_file():
            return None
        conv = read_json(conv_file)
        tid = str(turn_id)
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
    def _require_current_conversation(directory: Path, task: dict, project_id: UUID) -> None:
        file = child(child(directory, 'agent-runs'), 'conversation.json')
        current = read_json(file).get('conversationId') if file.is_file() else None
        if task['conversationId'] != (current or str(uuid5(project_id, 'assistant'))):
            raise ProjectError('请切回任务所属对话后再继续。', 409, code='task_conversation_changed')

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
    ) -> dict:
        if mode == 'ask' and runtime not in ASK_SUPPORTED_RUNTIMES:
            raise ProjectError('当前 Agent 运行时暂不支持询问模式。', 409, code='ask_mode_runtime_unsupported')
        initial_stage: TaskStage = 'planning' if (mode == 'ask' or plan_only) else 'running'
        with self._open_store(project_id) as (_, directory, _, data):
            tid, cid = str(turn_id), str(conversation_id)
            self._require_current_conversation(directory, {'conversationId': cid}, project_id)
            existing = self._find_task(data, turn_id)
            if existing is not None:
                self._require_current_conversation(directory, existing, project_id)
                return existing
            if continue_existing and mode == 'ask':
                candidate = next(
                    (task for task in reversed(data['tasks'].values()) if task['conversationId'] == cid),
                    None,
                )
                reusable = None
                if candidate is not None and not candidate.get('pendingWrites'):
                    stage = candidate.get('stage')
                    if stage == 'waiting_input':
                        active_id = candidate.get('activeDecisionId')
                        if active_id and active_id in data['decisions']:
                            old_dec = data['decisions'][active_id]
                            if old_dec.get('status') == 'waiting_input':
                                old_dec['status'] = 'invalidated'
                        candidate['activeDecisionId'] = None
                        if candidate.get('plan') is not None:
                            reusable = candidate
                        else:
                            candidate['stage'] = 'interrupted'
                            reusable = None
                    elif (
                        candidate.get('plan') is not None
                        and stage in {'planning', 'waiting_confirmation', 'execution_failed', 'interrupted'}
                    ):
                        reusable = candidate
                if reusable is not None:
                    reusable.update(
                        mode=mode,
                        runtime=runtime,
                        planOnly=plan_only,
                        stage='planning',
                        latestTurnId=tid,
                        confirmedPlanRevision=None,
                        error=None,
                        errorCode=None,
                    )
                    existing_refs = list(reusable.get('referencedAssetIds') or [])
                    for aid in referenced_asset_ids:
                        if str(aid) not in existing_refs:
                            existing_refs.append(str(aid))
                    reusable['referencedAssetIds'] = existing_refs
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
        with self.projects.local.transaction():
            self.projects._recover()
            directory, _ = self.projects._find(None, project_id)
            if not self._file(directory).is_file():
                return None
            data = self._read_raw(directory)
            return data['tasks'].get(str(task_id))

    def task_for_turn(self, project_id: UUID, turn_id: UUID | str) -> dict | None:
        try:
            with self.projects.local.transaction():
                self.projects._recover()
                directory, _ = self.projects._find(None, project_id)
                if not self._file(directory).is_file():
                    return None
                return self._find_task(self._read_raw(directory), turn_id)
        except ProjectError as err:
            if err.status == 404:
                return None
            raise

    def record_question(self, project_id: UUID, turn_id: UUID, call_id: str, payload: AskUserInput) -> dict:
        request_id = str(uuid5(turn_id, f'ask_user:{call_id}'))
        request_fingerprint = 'sha256:' + sha256(payload.model_dump_json().encode('utf-8')).hexdigest()
        with self._open_store(project_id, include_snapshot=True) as (_, directory, snapshot, data):
            task = self._find_task(data, turn_id) or self._lazy_auto_task(directory, data, project_id, turn_id)
            if task is None:
                raise ProjectError('找不到当前对话任务上下文。', 404, code='missing_object')
            self._require_current_conversation(directory, task, project_id)

            existing = data['decisions'].get(request_id)
            if existing is not None:
                if existing.get('requestFingerprint') != request_fingerprint:
                    raise ProjectError('工具调用标识被用于不同输入。', 409, code='command_conflict')
                if (
                    existing['status'] in _PENDING_DECISION_STATUSES
                    and task.get('activeDecisionId') == request_id
                    and not related_versions_valid(snapshot.model_dump(mode='json'), task, existing)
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
                self._apply_plan_update_locked(task, summary, steps, str(turn_id), force_revision=requires_new_confirmation)
            elif requires_new_confirmation:
                plan = task['plan']
                self._apply_plan_update_locked(
                    task, plan['summary'], self._plan_step_inputs(plan), str(turn_id), force_revision=True,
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
        force_revision=False, retain_step_ids: list[str] | None = None,
        allow_auto_append: bool = False,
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
        unchanged = same_summary and old_keys == keys
        if unchanged and not force_revision:
            return current_plan

        appended_steps = keys[len(old_keys):]
        auto_append = (
            allow_auto_append and same_summary and bool(appended_steps)
            and keys[:len(old_keys)] == old_keys and not set(old_keys).intersection(appended_steps)
        )
        if (
            retain_step_ids is None and task['stage'] == 'running'
            and current_plan and current_plan.get('modelAuthored') is False and not auto_append
        ):
            raise ProjectError('此回合已无权更新任务，请查看当前任务状态。', 409, code='plan_revision_stale')
        previous_by_key = {}
        keep_by_position = (unchanged or auto_append) and retain_step_ids is None
        if retain_step_ids is not None:
            old_counts, counts = Counter(old_keys), Counter(keys)
            previous_by_key = {
                key: step for key, step in zip(old_keys, old_steps)
                if old_counts[key] == counts[key] == 1 and step['id'] in retain_step_ids
            }
            if len(previous_by_key) != len(retain_step_ids):
                raise ProjectError('计划步骤已变更，请检查保留的步骤。', 409, code='plan_revision_stale')

        pending_calls = {entry.get('callId') for entry in task.get('pendingWrites', [])}
        accepted_receipts = [entry for entry in task.get('acceptedReceipts', []) if not entry.get('retryable')]
        write_calls = {
            entry.get('callId') for entry in accepted_receipts if entry.get('status') in {'applied', 'accepted', 'noop'}
        }
        execution_calls = pending_calls | write_calls | {
            entry.get('callId') for entry in accepted_receipts if entry.get('status') == 'verified'
        }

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
            if call_id in write_calls or (key[1] == 'write' and previous['status'] == 'completed'):
                drops_executed_write = True

        has_write_steps = any(step.kind == 'write' for step in steps)
        old_calls = {f'cli:{operation_id}' for operation_id in old_operation_ids.values()}
        if has_write_steps and pending_calls - old_calls:
            raise ProjectError('原操作状态待核对，暂不能执行新版计划。', 409, code='continuation_status_unknown')
        if retain_step_ids is None and (drops_executed_write or (has_write_steps and write_calls - old_calls)):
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
            if previous is not None and previous['status'] != 'failed':
                previous_id = old_operation_ids[previous['id']]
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
        task['planRevision'] = next_revision
        task['plan'] = plan_obj
        task['confirmedPlanRevision'] = None
        return plan_obj

    def save_plan(self, project_id: UUID, turn_id: UUID, payload: UpdatePlanInput) -> dict:
        with self._open_store(project_id) as (_, directory, _, data):
            task = self._find_task(data, turn_id) or self._lazy_auto_task(directory, data, project_id, turn_id)
            if task is None:
                raise ProjectError('找不到当前对话任务上下文。', 404, code='missing_object')
            self._require_current_conversation(directory, task, project_id)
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
            if payload.planOnly:
                task['planOnly'] = True
            previous_revision = task['planRevision']
            force_revision = (
                stage == 'resuming'
                or (stage == 'executing' and bool(task.get('planOnly')))
                or (stage == 'planning' and bool(plan) and plan.get('updatedAtTurnId') != tid)
            )
            plan_obj = self._apply_plan_update_locked(
                task, payload.summary, payload.steps, tid, force_revision=force_revision,
                allow_auto_append=stage == 'running' and task.get('mode') == 'auto' and not task.get('planOnly'),
            )
            if (
                (task.get('mode') == 'ask' or bool(task.get('planOnly')))
                and stage != 'waiting_input'
                and plan_obj.get('updatedAtTurnId') == tid
                and (stage != 'executing' or task['planRevision'] != previous_revision)
            ):
                task['stage'] = 'waiting_confirmation'
            self._write_raw(directory, data)
            return {'plan': plan_obj, 'task': task}

    @staticmethod
    def _decision_is_current(snapshot: dict, task: dict | None, decision: dict) -> bool:
        return (
            task is not None
            and task.get('activeDecisionId') == decision['requestId']
            and related_versions_valid(snapshot, task, decision)
        )

    @staticmethod
    def _invalidate_decision(decision: dict, task: dict | None) -> bool:
        changed = decision['status'] != 'invalidated'
        decision['status'] = 'invalidated'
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
            changed = True
        return changed

    def submit_answer(
        self,
        project_id: UUID,
        session: str,
        request_id: UUID | str,
        submission: DecisionAnswerSubmit,
    ) -> dict:
        req_id = str(request_id)
        with self._open_store(project_id, session=session, open_project=True, include_snapshot=True) as (_, directory, snapshot, data):
            decision = data['decisions'].get(req_id)
            if decision is None:
                raise ProjectError('待回答的问题不存在。', 404, code='missing_object')
            task = data['tasks'].get(decision['taskId'])
            if task is None:
                raise ProjectError('所属对话任务不存在。', 404, code='missing_object')

            self._require_current_conversation(directory, task, project_id)
            normalized, fingerprint = normalize_answers(decision['questions'], submission.answers)

            status = decision['status']
            if status == 'invalidated' or (
                status in _PENDING_DECISION_STATUSES
                and not self._decision_is_current(snapshot.model_dump(mode='json'), task, decision)
            ):
                if self._invalidate_decision(decision, task):
                    self._write_raw(directory, data)
                raise ProjectError('该问题已失效。请查看当前任务状态后再继续。', 409, code='decision_version_invalidated')

            if decision.get('answers') is not None:
                if decision.get('answerFingerprint') == fingerprint:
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

            self._write_raw(directory, data)
            return {
                'replayed': False,
                'requestId': req_id,
                'status': 'answer_saved',
                'continuationId': continuation_id,
                'decision': decision,
                'task': task,
            }

    def adjust_plan(self, project_id: UUID, session: str, task_id: UUID | str, payload: PlanAdjustInput) -> dict:
        tid = str(task_id)
        explicit_selection = payload.retainStepIds is not None
        with self._open_store(
            project_id, session=session, open_project=True, include_snapshot=explicit_selection,
        ) as (_, directory, snapshot, data):
            task = data['tasks'].get(tid)
            if task is None:
                raise ProjectError('对话任务不存在。', 404, code='missing_object')
            self._require_current_conversation(directory, task, project_id)
            if payload.planRevision != task['planRevision']:
                raise ProjectError('计划版本已变更，请按最新版本调整。', 409, code='plan_revision_stale')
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
                    or not self._decision_is_current(snapshot.model_dump(mode='json'), task, decision)
                ):
                    raise ProjectError('该问题已失效。请查看当前任务状态后再继续。', 409, code='decision_version_invalidated')
                adjusted_turn = decision['continuationId']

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
                retain_step_ids=payload.retainStepIds,
            )
            if decision is not None:
                decision.update(status='completed', error=None, errorCode=None)
                task.update(activeDecisionId=None, pendingContinuationId=None)
                if task.get('pendingModelTurnId') == adjusted_turn:
                    task.pop('pendingModelTurnId')
            adjusted['modelAuthored'] = False
            task['stage'] = 'running' if running_auto else 'waiting_confirmation'
            self._write_raw(directory, data)
            return task

    def public_state(self, project_id: UUID, conversation_id: UUID | str, active_turn_id: UUID | None = None) -> dict:
        """Return conversation state, invalidating stale dependencies without execution recovery.

        ``active_turn_id`` is reserved for active-turn recovery integration; a read
        never guesses whether a segment, remote job or pending write finished.
        """
        cid = str(conversation_id)
        with self.projects.local.transaction() as db:
            self.projects._recover()
            directory, manifest = self.projects._find(None, project_id)
            if not self._file(directory).is_file():
                return {'tasks': [], 'decisions': []}
            data = self._read_raw(directory)
            decisions = [decision for decision in data['decisions'].values() if decision['conversationId'] == cid]
            snapshot = None
            changed = False
            for decision in decisions:
                task = data['tasks'].get(decision['taskId'])
                if decision['status'] in _PENDING_DECISION_STATUSES:
                    if snapshot is None:
                        snapshot = self.projects._current(None, project_id, directory, manifest).snapshot.model_dump(mode='json')
                    if self._decision_is_current(snapshot, task, decision):
                        continue
                elif decision['status'] != 'invalidated':
                    continue
                if self._invalidate_decision(decision, task):
                    changed = True
            if changed:
                try:
                    self.projects._find(db, project_id)
                except Timeout:
                    pass
                else:
                    self._write_raw(directory, data)
            return {
                'tasks': [task for task in data['tasks'].values() if task['conversationId'] == cid],
                'decisions': decisions,
            }
