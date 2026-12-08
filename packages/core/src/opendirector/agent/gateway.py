"""One turn's tool admission, replay and receipts, independent of transport."""
import asyncio
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import Field, JsonValue, TypeAdapter, ValidationError

from opendirector.agent.context import AgentEvent, RunContext
from opendirector.agent.tools import AgentTools, TASK_TOOLS, parse_query, tools
from opendirector.domain.projects import ProjectError
from opendirector.domain.creation.commands import COMMAND_MODELS, CanvasStatusQuery, JobStatusQuery
from opendirector.domain.creation.contract_messages import CONTRACT_MESSAGES
from opendirector.domain.rule_facts import MAX_REFERENCES

REFERENCE_IDS = TypeAdapter(Annotated[list[UUID], Field(min_length=1, max_length=MAX_REFERENCES)])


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


def _command_conflict(call_id: str) -> ToolResult:
    receipt_command = None
    if call_id.startswith('cli:'):
        raw = call_id.removeprefix('cli:')
        try:
            receipt_command = f'opendirector receipt show {UUID(raw)}'
        except ValueError:
            receipt_command = None
    guidance = (
        f'Reuse an operation ID only for identical retries. Omit --operation-id or pass a new UUID for changed input, '
        f'or run `{receipt_command}` to inspect the original operation receipt.'
        if receipt_command else
        'Reuse a call ID only for identical retries. Use a new call ID for changed input, '
        'or query receipt.get with the commandId from the original tool result to inspect its receipt.'
    )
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
    'model_availability',
    'query',
    'command_schema',
    'prompt_optimize',
    'voice_list',
    'timeline_package_export',
    'asset_download',
    'motion_skills',
    'motion_skill_read',
    'motion_scene',
    'motion_inspect',
    'ask_user',
    'update_plan',
})


_LEASE_MUTATION_TOOLS = frozenset({
    'execute_command',
    'motion_edit',
    'timeline_package_import',
    'video_compress',
    'video_structure_reference',
    'video_blockout',
})
_LEASE_TASK_TOOLS = frozenset({'compression_task', 'structure_reference_task', 'blockout_task'})


def _requires_edit_lease(name: str, arguments: object) -> bool:
    if name in _LEASE_MUTATION_TOOLS:
        return True
    if name == 'motion_render':
        return isinstance(arguments, dict) and bool(arguments.get('publishItemId'))
    if name in _LEASE_TASK_TOOLS:
        return isinstance(arguments, dict) and arguments.get('action') in {'cancel', 'publish'}
    return False


def _read_only(name, arguments) -> bool:
    """Whether this call may skip the execution lock.

    Arguments are validated inside the call itself, so an argument shape that
    is not a mapping or whose type is not a string is simply not read-only.
    Raising here would leave the tool result contract.
    """
    if name in {'motion_skills', 'motion_skill_read', 'motion_scene'} and isinstance(arguments, dict):
        return True
    if name != 'query' or not isinstance(arguments, dict):
        return False
    kind = arguments.get('type')
    return isinstance(kind, str) and kind in READ_ONLY_QUERIES


class ToolGateway:
    def __init__(self, business: AgentTools, run: RunContext):
        self.business = business
        self.run = run
        self.model_selections = dict(run.model_selections)
        self.execution_directory: Path | None = None
        self.roots: list[Path] = []
        self.closed = False
        self.motion_inspect_session = None
        self.waiting_input = False
        self.waiting_decision: dict | None = None
        self.waiting_task: dict | None = None
        self.waiting_event = asyncio.Event()
        self.attempted_after_waiting = asyncio.Event()
        self.calls: dict[str, tuple[str, asyncio.Task[ToolResult] | None]] = {}
        self.lock = asyncio.Lock()
        self.execution_lock = asyncio.Lock()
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
                task = asyncio.create_task(self.execute(call_id, name, deepcopy(arguments)))
                self.calls[call_id] = (identity, task)
        # Transport cancellation must not discard an accepted write or its receipt.
        outcome = await asyncio.shield(task)
        if outcome.release_id or outcome.retryable:
            async with self.lock:
                if self.calls.get(call_id) == (identity, task):
                    if outcome.release_id:
                        self.calls.pop(call_id, None)
                    else:
                        self.calls[call_id] = (identity, None)
        return outcome

    async def execute(self, call_id: str, name: str, arguments: dict[str, JsonValue]) -> ToolResult:
        async with (nullcontext() if _read_only(name, arguments) else self.execution_lock):
            dispatched = False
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
                if (stage in {'planning', 'resuming', 'waiting_confirmation'}
                        and name not in READ_AND_PLANNING_TOOLS and not task_inspection):
                    raise ProjectError(
                        '当前处于交互式计划阶段，需用户确认当前计划版本后才能修改工程或发起生成。',
                        409,
                        code='plan_confirmation_required',
                    )
                arguments = TypeAdapter(dict[str, JsonValue]).validate_python(arguments, strict=True)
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
                if _requires_edit_lease(name, arguments):
                    await asyncio.to_thread(
                        self.business.projects.renew_agent_turn_lease,
                        self.run.project_id,
                        self.run.session,
                        self.run.directory,
                        still_active=lambda: not self.closed,
                    )
                if name == 'motion_inspect' and self.motion_inspect_session is None:
                    from opendirector.application.motion_web_render import MotionInspectSession
                    self.motion_inspect_session = MotionInspectSession()
                dispatched = True
                value = await self.business.execute(self.run.project_id, self.run.turn_id, self.run.session,
                    call_id, name, forwarded, self.roots, self.run.config,
                    self.run.runtime if self.run.config is None else None,
                    self.execution_directory, **({'runtime_model': self.run.runtime_model, 'thinking': self.run.thinking}
                        if name == 'prompt_optimize' else {}),
                    **({'motion_inspect_session': self.motion_inspect_session} if name == 'motion_inspect' else {}))
                if name in {'execute_command', 'timeline_package_import', 'motion_edit'} and isinstance(value, dict):
                    receipt = value.get('receipt') if name == 'timeline_package_import' else value
                    if receipt and receipt.get('status') == 'applied':
                        for changed in receipt.get('changed', ()):
                            if changed['objectType'] == 'editor_document':
                                self.run.edited_documents[changed['id']] = changed['revision']
                if name == 'read_project':
                    value['modelSelections'] = dict(self.model_selections)
                    references = self.run.turn_references
                    if 'referenceIds' in arguments:
                        ids = REFERENCE_IDS.validate_python(arguments['referenceIds'])
                        known = {ref.id: ref for ref in (*self.run.earlier_references, *references)}
                        unknown = next((identity for identity in ids if identity not in known), None)
                        if unknown is not None:
                            raise ProjectError(f'聊天引用 {unknown} 不属于当前对话。', 409, code='reference_invalid')
                        references = tuple(known[identity] for identity in dict.fromkeys(ids))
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
                # Business failures can also be ValidationErrors after a write.
                return ToolResult(value={'error': error, **({'code': codes[0]} if codes else {})}, error=error,
                    retryable=bool(getattr(failure, '_retryable_pre_write', False)),
                    release_id=not dispatched or bool(getattr(failure, '_invalid_tool_input', False)))
            except (ProjectError, ValueError, KeyError, OSError, UnicodeError) as failure:
                details = {'error': str(failure)}
                if isinstance(failure, ProjectError):
                    details['code'] = failure.code
                return ToolResult(
                    value=details,
                    error=str(failure),
                    retryable=bool(getattr(failure, '_retryable_pre_write', False)),
                    release_id=bool(getattr(failure, '_invalid_tool_input', False)),
                )

    async def close(self) -> None:
        self.closed = True
        for identity, task in self.calls.values():
            if task is None:
                continue
            name, arguments = json.loads(identity)
            if name == 'query' and isinstance(arguments, dict) and arguments.get('type') in WAITING_QUERIES:
                task.cancel()
        await asyncio.gather(*(task for _, task in self.calls.values() if task is not None), return_exceptions=True)
        if self.motion_inspect_session is not None:
            session = self.motion_inspect_session
            self.motion_inspect_session = None
            await asyncio.to_thread(session.close)
