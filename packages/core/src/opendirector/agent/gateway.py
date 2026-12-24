"""One turn's tool admission, replay and receipts, independent of transport."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
import json
import threading
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import Field, JsonValue, TypeAdapter, ValidationError

from opendirector.agent.context import AgentEvent, RunContext
from opendirector.agent.tools import TASK_ACTION, TASK_TOOLS, AgentTools, parse_query, tools
from opendirector.domain.projects import ProjectError
from opendirector.domain.creation.commands import COMMAND_MODELS, CanvasStatusQuery, JobStatusQuery
from opendirector.domain.creation.contract_messages import CONTRACT_MESSAGES, contract_text

REFERENCE_IDS = TypeAdapter(Annotated[list[UUID], Field(min_length=1)])


@dataclass(frozen=True, kw_only=True)
class ToolResult:
    value: JsonValue
    error: str | None = None
    retryable: bool = False
    release_id: bool = False
    wait_outcome: dict[str, JsonValue] | None = None

    def event(self, name: str) -> AgentEvent:
        code = self.value.get('code') if isinstance(self.value, dict) else None
        if code is None and isinstance(self.value, dict):
            issues = self.value.get('issues')
            if issues is None and isinstance(self.value.get('receipt'), dict):
                issues = self.value['receipt'].get('issues')
            if isinstance(issues, list) and len(issues) == 1 and isinstance(issues[0], dict):
                code = issues[0].get('code')
        return {'type': 'tool', 'name': name,
                'status': 'failed' if self.error else 'complete',
                **({'error': self.error} if self.error else {}),
                **({'code': code} if self.error and isinstance(code, str) else {})}


# Reads are answered from immutable snapshots, so a wait cannot block unrelated
# work; writes still hold the turn's single execution slot.
READ_ONLY_QUERIES = frozenset({'job.status', 'job.get', 'object.get', 'canvas.status', 'receipt.get'})
# Queries that wait for a business state. Closing a turn cancels them; a read
# that has not been answered is worth nothing once the turn is over.
WAITING_QUERIES = frozenset({'job.status', 'canvas.status'})
TERMINAL_JOB_STATES = frozenset({'succeeded', 'failed', 'cancelled', 'interrupted'})

COMMAND_CONFLICT_ZH = (
    '工具调用标识被用于不同输入。修改输入后请省略 --operation-id 或使用新的操作标识；'
    '如需确认原操作是否已提交，请查询原操作回执。'
)


DUPLICATE_PROJECT_CONFLICT_ZH = '该工程标识已经使用。'


def _command_conflict_receipt_command(call_id: str) -> str | None:
    if not call_id.startswith('cli:'):
        return None
    raw = call_id.removeprefix('cli:')
    try:
        return f'opendirector receipt show {UUID(raw)}'
    except ValueError:
        return None


def _command_conflict_guidance(call_id: str) -> str:
    receipt_command = _command_conflict_receipt_command(call_id)
    return (
        f'Reuse an operation ID only for identical retries. Omit --operation-id or pass a new UUID for changed input, '
        f'or run `{receipt_command}` to inspect the original operation receipt.'
        if receipt_command else
        'Reuse a call ID only for identical retries. Use a new call ID for changed input, '
        'or query receipt.get with the commandId from the original tool result to inspect its receipt.'
    )


def _command_conflict(call_id: str) -> ToolResult:
    receipt_command = _command_conflict_receipt_command(call_id)
    guidance = _command_conflict_guidance(call_id)
    value: dict[str, JsonValue] = {
        'error': COMMAND_CONFLICT_ZH,
        'code': 'command_conflict',
        'callId': call_id,
        'guidance': guidance,
        **({'receiptCommand': receipt_command} if receipt_command else {}),
    }
    return ToolResult(value=value, error=COMMAND_CONFLICT_ZH)


_PLACEHOLDER_ID = UUID(int=0)


def wait_outcome_for_query(query, value):
    if not isinstance(value, dict):
        return None
    if isinstance(query, JobStatusQuery) and isinstance(value.get('jobs'), list):
        statuses = {}
        for job in value['jobs']:
            status = job.get('status') if isinstance(job, dict) else None
            if isinstance(status, str):
                statuses[status] = statuses.get(status, 0) + 1
        all_terminal = value.get('terminal') is True
        has_terminal = any(state in TERMINAL_JOB_STATES for state in statuses)
        satisfied = query.waitSeconds <= 0 or all_terminal or (query.until == 'any' and has_terminal)
        return {
            'kind': query.type,
            'settled': all_terminal,
            'satisfied': satisfied,
            'until': query.until,
            'waitSeconds': query.waitSeconds,
            'statuses': statuses,
        }
    if isinstance(query, CanvasStatusQuery) and isinstance(value.get('status'), str):
        settled = value['status'] not in {'queued', 'running'}
        return {
            'kind': query.type,
            'settled': settled,
            'satisfied': query.waitSeconds <= 0 or settled,
            'waitSeconds': query.waitSeconds,
            'status': value['status'],
        }
    return None


def wait_outcome(name, arguments, value):
    """What a completed status query or wait observed, recorded beside the tool record."""
    if name != 'query' or not isinstance(arguments, dict) or not isinstance(value, dict):
        return None
    kind = arguments.get('type')
    if kind == 'job.status':
        try:
            query = JobStatusQuery.model_validate({
                'projectId': _PLACEHOLDER_ID,
                'queryId': _PLACEHOLDER_ID,
                **arguments,
            })
        except ValidationError:
            return None
        return wait_outcome_for_query(query, value)
    if kind == 'canvas.status':
        try:
            query = CanvasStatusQuery.model_validate({
                'projectId': _PLACEHOLDER_ID,
                'queryId': _PLACEHOLDER_ID,
                'objectId': _PLACEHOLDER_ID,
                **arguments,
            })
        except ValidationError:
            return None
        return wait_outcome_for_query(query, value)
    return None

READ_AND_PLANNING_TOOLS = frozenset({
    'read_project',
    'read',
    'local_models',
    'model_availability',
    'query',
    'command_schema',
    'prompt_optimize',
    'voice_list',
    'timeline_package_export',
    'asset_download',
    'skill_content',
    'motion_skills',
    'motion_skill_read',
    'motion_scene',
    'motion_inspect',
    'ask_user',
    'update_plan',
    'observation_record',
})


_LEASE_MUTATION_TOOLS = frozenset({
    'local_model_control',
    'execute_command',
    'motion_edit',
    'timeline_package_import',
    'audio_transcribe',
    'video_compress',
    'video_matting',
    'video_depth_capture',
    'video_mask_composite',
    'video_structure_reference',
    'video_blockout',
})


def _requires_edit_lease(name: str, arguments: object) -> bool:
    if name == 'linked_media':
        return isinstance(arguments, dict) and arguments.get('action') not in {'status', 'operation'}
    if name == 'workshop':
        return isinstance(arguments, dict) and 'request' in arguments
    if name in _LEASE_MUTATION_TOOLS:
        return True
    if name == 'motion_render':
        return isinstance(arguments, dict) and bool(arguments.get('publishItemId'))
    if name in TASK_TOOLS and isinstance(arguments, dict):
        action = TASK_ACTION.validate_python(arguments.get('action'))
        return action in {'cancel', 'publish'}
    return False


def _query_type(name, arguments) -> str | None:
    kind = arguments.get('type') if name == 'query' and isinstance(arguments, dict) else None
    return kind if isinstance(kind, str) else None


def _read_only(name, arguments) -> bool:
    return (
        name in {'skill_content', 'motion_skills', 'motion_skill_read', 'motion_scene', 'read_project', 'voice_list'} and isinstance(arguments, dict)
        or _query_type(name, arguments) in READ_ONLY_QUERIES
    )


def _resource_keys(name: str, arguments: dict) -> list[str] | None:
    """Return lexicographically sorted per-resource lock keys for Class B tools, or None for global barrier."""
    if name == 'motion_inspect':
        return ['motion:inspect']
    if name == 'prompt_optimize':
        return []
    if name in {'asset_download', 'timeline_package_export'} and arguments.get('path'):
        return [f"file:{arguments['path']}"]
    if name in {'motion_edit', 'motion_render'}:
        keys = [f"motion:{arguments['editorId']}"] if arguments.get('editorId') else []
        keys.extend(f'item:{arguments[key]}' for key in ('itemId', 'publishItemId') if arguments.get(key))
        if arguments.get('path'):
            keys.append(f"file:{arguments['path']}")
        return keys or None
    if name == 'execute_command':
        cmd_type = arguments.get('type')
        payload = arguments.get('payload') if isinstance(arguments.get('payload'), dict) else {}
        if payload.get('autoLayout') or payload.get('materialize'):
            return None
        if isinstance(cmd_type, str) and cmd_type in {'canvas.update', 'canvas.show', 'generation.submit', 'job.cancel', 'asset.writeText'}:
            keys = [f'item:{payload[k]}' for k in ('itemId', 'originItemId', 'specId', 'jobId', 'assetId') if payload.get(k)]
            if isinstance(payload.get('item'), dict) and payload['item'].get('id'):
                keys.append(f"item:{payload['item']['id']}")
            return keys or None
    return None


class _AsyncRWLock:
    """Writer-preferring async RWLock: Class B per-key tools share read_lock();
    global-barrier tools take exclusive write_lock()."""
    def __init__(self):
        self._cond = asyncio.Condition()
        self._readers = 0
        self._writer = False
        self._waiting_writers = 0

    @asynccontextmanager
    async def read_lock(self):
        async with self._cond:
            while self._writer or self._waiting_writers > 0:
                await self._cond.wait()
            self._readers += 1
        try:
            yield
        finally:
            async with self._cond:
                self._readers -= 1
                if self._readers == 0:
                    self._cond.notify_all()

    @asynccontextmanager
    async def write_lock(self):
        async with self._cond:
            self._waiting_writers += 1
            try:
                while self._writer or self._readers > 0:
                    await self._cond.wait()
                self._writer = True
            finally:
                self._waiting_writers -= 1
                self._cond.notify_all()
        try:
            yield
        finally:
            async with self._cond:
                self._writer = False
                self._cond.notify_all()


class ToolGateway:
    def __init__(self, business: AgentTools, run: RunContext, *, follows_cli_default: bool = False):
        self.business = business
        self.run = run
        self.selected_harness_model = None if follows_cli_default else run.runtime_model
        self.model_selections = dict(run.model_selections)
        self.preferred_image_model = None if run.automatic_image_selection else self.model_selections.get('image')
        self.execution_directory: Path | None = None
        self.roots: list[Path] = []
        self.closed = False
        self.stop_event = threading.Event()
        self.motion_inspect_session = None
        self.waiting_input = False
        self.waiting_decision: dict | None = None
        self.waiting_task: dict | None = None
        self.waiting_event = asyncio.Event()
        self.attempted_after_waiting = asyncio.Event()
        self.calls: dict[str, tuple[str, asyncio.Task[ToolResult] | None]] = {}
        self.lock = asyncio.Lock()
        self._question_lock = asyncio.Lock()
        self._rw_lock = _AsyncRWLock()
        self._key_locks: dict[str, asyncio.Lock] = {}
        self._renewal = None
        self.names = {item['function']['name'] for item in tools()}

    async def _current_stage(self) -> str:
        if self.waiting_input:
            return 'waiting_input'
        if self.run.task_stage == 'running' and (self.waiting_task is None or self.waiting_task.get('stage') == 'running'):
            return 'running'
        decisions = getattr(self.business, 'decisions', None)
        if decisions is not None:
            task = await asyncio.to_thread(decisions.task_for_turn, self.run.project_id, self.run.turn_id)
            if task is not None and isinstance(task.get('stage'), str):
                return task['stage']
        return self.run.task_stage

    async def call(self, call_id: str, name: str, arguments: dict[str, JsonValue]) -> ToolResult:
        identity = json.dumps([name, arguments], ensure_ascii=False, sort_keys=True)
        async with self.lock:
            if self.closed:
                return ToolResult(value={'error': '本轮工具入口已关闭。'}, error='本轮工具入口已关闭。')
            previous = self.calls.get(call_id)
            if previous is not None:
                if previous[0] != identity:
                    return _command_conflict(call_id)
                task = previous[1]
            else:
                task = None
            if task is None:
                task = asyncio.create_task(self._execute_call(call_id, identity, name, deepcopy(arguments)))
                self.calls[call_id] = (identity, task)
        # Transport cancellation must not discard an accepted write or its receipt.
        return await asyncio.shield(task)

    def _note_observation(self, name: str, arguments: dict[str, JsonValue], outcome: ToolResult) -> None:
        if name != 'observation_record':
            return
        audit = getattr(self.run, 'observation_audit', None)
        if not isinstance(audit, list):
            return
        raw = arguments.get('assetRef') if isinstance(arguments, dict) else None
        ref = raw if isinstance(raw, dict) else {}
        asset_ref = {
            key: ref[key] for key in ('assetId', 'revision', 'fingerprint', 'kind')
            if isinstance(ref.get(key), (str, int)) and not isinstance(ref.get(key), bool)
        }
        fingerprint = str(asset_ref.get('fingerprint') or '')
        value = outcome.value if isinstance(outcome.value, dict) else {}
        if value.get('status') == 'recorded' and value.get('recorded') is True:
            entry = {'status': 'accepted', 'reason': 'observation_accepted',
                     'assetRef': asset_ref, 'fingerprint': fingerprint}
            if isinstance(value.get('observationId'), str):
                entry['observationId'] = value['observationId']
        else:
            if value.get('status') == 'disabled':
                reason = 'observation_disabled'
            elif isinstance(value.get('code'), str) and value['code']:
                reason = value['code']
            else:
                reason = 'observation_rejected'
            entry = {'status': 'rejected', 'reason': reason,
                     'assetRef': asset_ref, 'fingerprint': fingerprint}
        audit.append(entry)

    async def _execute_call(self, call_id: str, identity: str, name: str, arguments: dict[str, JsonValue]) -> ToolResult:
        outcome = await self.execute(call_id, name, arguments)
        self._note_observation(name, arguments, outcome)
        if outcome.retryable or outcome.release_id:
            async with self.lock:
                if self.calls.get(call_id) == (identity, asyncio.current_task()):
                    if outcome.retryable:
                        self.calls[call_id] = (identity, None)
                    else:
                        del self.calls[call_id]
        return outcome

    async def execute(self, call_id: str, name: str, arguments: dict[str, JsonValue]) -> ToolResult:
        async with AsyncExitStack() as stack:
            if name == 'ask_user':
                await stack.enter_async_context(self._question_lock)
            if _read_only(name, arguments):
                if self._question_lock.locked():
                    async with self._question_lock:
                        pass
            else:
                keys = _resource_keys(name, arguments) if isinstance(arguments, dict) else None
                if keys is None:
                    await stack.enter_async_context(self._rw_lock.write_lock())
                else:
                    await stack.enter_async_context(self._rw_lock.read_lock())
                    for key in sorted(set(keys)):
                        await stack.enter_async_context(self._key_locks.setdefault(key, asyncio.Lock()))
            try:
                if self.closed:
                    raise ProjectError('本轮工具入口已关闭。', 409)
                if not call_id or len(call_id) > 512 or name not in self.names:
                    raise ProjectError('工具调用标识或名称无效。')
                if self.run.on_dispatched is not None and self.run.runtime != 'deepseek':
                    await self.run.on_dispatched()
                stage = await self._current_stage()
                if stage == 'waiting_input':
                    self.attempted_after_waiting.set()
                    raise ProjectError('当前任务正在等待用户回答，已停止派发后续业务操作。', 409, code='task_waiting_input')
                task_inspection = name in TASK_TOOLS and isinstance(arguments, dict) and arguments.get('action') == 'get'
                if name == 'linked_media' and isinstance(arguments, dict):
                    task_inspection = arguments.get('action') in {'status', 'operation'}
                workshop_read = name == 'workshop' and isinstance(arguments, dict) and 'request' not in arguments
                if (stage in {'planning', 'resuming', 'waiting_confirmation'}
                        and name not in READ_AND_PLANNING_TOOLS and not task_inspection and not workshop_read):
                    raise ProjectError(
                        '当前处于交互式计划阶段，需用户确认当前计划版本后才能修改工程或发起生成。',
                        409,
                        code='plan_confirmation_required',
                    )
                try:
                    arguments = TypeAdapter(dict[str, JsonValue]).validate_python(arguments, strict=True)
                except ValidationError as failure:
                    failure._invalid_tool_input = True
                    raise
                schema = next(item['function']['parameters'] for item in tools() if item['function']['name'] == name)
                if 'properties' in schema and (set(arguments) - set(schema['properties']) or set(schema.get('required', [])) - set(arguments)):
                    err = ProjectError('工具参数缺失或包含未定义字段。')
                    err._invalid_tool_input = True
                    raise err
                validated_query = parse_query(self.run.project_id, self.run.turn_id, call_id, arguments) if name == 'query' else None
                forwarded = (
                    validated_query.model_dump(mode='json', exclude={'projectId', 'queryId'})
                    if validated_query is not None else arguments
                )
                try:
                    reference_ids = (
                        REFERENCE_IDS.validate_python(arguments['referenceIds'])
                        if name == 'read_project' and 'referenceIds' in arguments else None
                    )
                    requires_edit_lease = _requires_edit_lease(name, arguments)
                except ValidationError as failure:
                    failure._invalid_tool_input = True
                    raise
                references = self.run.turn_references
                if reference_ids is not None:
                    known = {ref.id: ref for ref in (*self.run.earlier_references, *references)}
                    unknown = next((identity for identity in reference_ids if identity not in known), None)
                    if unknown is not None:
                        raise ProjectError(f'聊天引用 {unknown} 不属于当前对话。', 409, code='reference_invalid')
                    references = tuple(known[identity] for identity in dict.fromkeys(reference_ids))
                if requires_edit_lease:
                    if self._renewal is None or self._renewal.done():
                        self._renewal = asyncio.create_task(asyncio.to_thread(
                            self.business.projects.renew_agent_turn_lease, self.run.project_id,
                            self.run.session, self.run.directory, still_active=lambda: not self.closed))
                    renewed = await asyncio.shield(self._renewal)
                    if name == 'local_model_control' and not renewed:
                        raise ProjectError(contract_text('session_expired'), 409, code='session_expired')
                if name == 'motion_inspect' and self.motion_inspect_session is None:
                    from opendirector.application.motion.motion_web_render import MotionInspectSession
                    self.motion_inspect_session = MotionInspectSession()
                value = await self.business.execute(self.run.project_id, self.run.turn_id, self.run.session,
                    call_id, name, forwarded, self.roots, self.run.config,
                    self.run.runtime if self.run.config is None else None,
                    self.execution_directory, **({'runtime_model': self.run.runtime_model, 'thinking': self.run.thinking}
                        if name in {'prompt_optimize', 'workshop'} else {}),
                    **({'runtime_model': self.selected_harness_model}
                       if name in {'execute_command', 'read_project', 'query', 'command_schema'}
                       and self.run.runtime in {'codex', 'claude'} and self.selected_harness_model else {}),
                    **({'skill_catalog': self.run.skills} if name == 'skill_content' else {}),
                    **({'stop_event': self.stop_event} if name in {'motion_inspect', 'motion_render'} else {}),
                    **({'preferred_image_model': self.preferred_image_model}
                       if name == 'execute_command' and self.preferred_image_model else {}),
                    **({'motion_inspect_session': self.motion_inspect_session} if name == 'motion_inspect' else {}),
                    **({'conversation_id': self.run.conversation_id,
                        'config_fingerprint': self.run.config_fingerprint}
                       if name == 'observation_record' else {}))
                if name in {'execute_command', 'timeline_package_import', 'motion_edit'} and isinstance(value, dict):
                    receipt = value.get('receipt') if name == 'timeline_package_import' else value
                    if receipt and receipt.get('status') == 'applied':
                        for changed in receipt.get('changed', ()):
                            if changed['objectType'] == 'editor_document':
                                self.run.edited_documents[changed['id']] = changed['revision']
                if name == 'read_project':
                    value['modelSelections'] = dict(self.model_selections)
                    if self.run.automatic_image_selection:
                        value['automaticImageSelection'] = True
                    if references:
                        value['turnReferences'] = [ref.observation() for ref in references]
                elif name == 'ask_user' and isinstance(value, dict) and value.get('status') == 'waiting_input':
                    self.waiting_input = True
                    self.run.task_stage = 'waiting_input'
                    self.waiting_decision = value.get('decision')
                    self.waiting_task = value.get('task')
                    self.waiting_event.set()
                elif name == 'update_plan' and isinstance(value, dict):
                    self.waiting_task = value.get('task')
                error = None
                if isinstance(value, dict):
                    if value.get('status') == 'rejected':
                        error = '; '.join(issue['message'] for issue in value.get('issues', (value.get('receipt') or {}).get('issues', []))) or 'Timeline package import was rejected.'
                    elif value.get('error'):
                        error = str(value['error'])
                observed = None if error or validated_query is None else wait_outcome_for_query(validated_query, value)
                return ToolResult(value={**value, 'error': error} if error else value, error=error, wait_outcome=observed)
            except ValidationError as failure:
                messages, codes = [], []
                for issue in failure.errors(include_input=False, include_url=False):
                    location = issue['loc']
                    if location and location[0] in COMMAND_MODELS:
                        location = location[1:]
                    path = '.'.join(str(part) for part in location)
                    messages.append(f"{path or 'command'}: {issue['msg']}")
                    if issue['type'] in CONTRACT_MESSAGES:
                        codes.append(issue['type'])
                error = '; '.join(messages)
                retryable = bool(getattr(failure, '_retryable_pre_write', False))
                return ToolResult(value={'error': error, **({'code': codes[0]} if codes else {})}, error=error,
                    retryable=retryable,
                    release_id=not retryable and bool(getattr(failure, '_invalid_tool_input', False)))
            except (ProjectError, ValueError, KeyError, OSError, UnicodeError) as failure:
                if (name == 'execute_command' and call_id.startswith('cli:')
                        and isinstance(failure, ProjectError) and failure.code == 'command_conflict'
                        and str(failure) != DUPLICATE_PROJECT_CONFLICT_ZH):
                    return _command_conflict(call_id)
                details = {'error': str(failure)}
                if isinstance(failure, ProjectError):
                    details['code'] = failure.code
                retryable = bool(getattr(failure, '_retryable_pre_write', False))
                return ToolResult(
                    value=details,
                    error=str(failure),
                    retryable=retryable,
                    release_id=not retryable and bool(getattr(failure, '_invalid_tool_input', False)),
                )

    async def close(self) -> None:
        self.closed = True
        self.stop_event.set()
        for identity, task in self.calls.values():
            if task is None:
                continue
            name, arguments = json.loads(identity)
            if name == 'prompt_optimize' or _query_type(name, arguments) in WAITING_QUERIES:
                task.cancel()
        await asyncio.gather(*(task for _, task in self.calls.values() if task is not None), return_exceptions=True)
        if self.motion_inspect_session is not None:
            session = self.motion_inspect_session
            self.motion_inspect_session = None
            await asyncio.to_thread(session.close)
