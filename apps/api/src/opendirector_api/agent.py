"""Project-scoped assistant persistence and native runtime streaming."""
import asyncio
from contextlib import aclosing, suppress
from dataclasses import dataclass, replace
import json
import logging
import shutil
from os import fstat
from os.path import join, normpath
from pathlib import Path
import threading
import time
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID, uuid4, uuid5

from anyio import CancelScope, fail_after
from fastapi import APIRouter, Header, Query
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from opendirector.agent.catalog import model_choices
from opendirector.agent.context import RunContext, RuntimeId
from opendirector.agent.references import TurnReference, resolve_turn_references
from opendirector.agent.citations import referenced_sources, with_trace_sources
from opendirector.agent.runtime import AgentRuntimes, runtime_available, configured_runtimes, runtime_spec, runtime_catalog, runtime_status
from opendirector.agent.skills import skills
from opendirector.agent import native, timing as agent_timing
from opendirector.application.providers.model_availability import requests_for
from opendirector.domain.creation.base import agent_command_id
from opendirector.domain.projects import ProjectError
from opendirector.domain.rule_facts import PROMPT_MAX_LENGTH, REFERENCE_CONTENT_PARTS
from opendirector.infrastructure.creation_projects import durable_json
from opendirector.infrastructure.local_projects import child, read_json
from opendirector.integrations.chat_completions import gateway_output_limit
from opendirector_api.localization import localized_error_for_language

logger = logging.getLogger(__name__)


Runtime = RuntimeId
TRACE_CHUNK_BYTES = 512 * 1024

def _streaming_reply(reply_id: str, message: dict) -> dict:
    reply = {'id': reply_id, 'role': 'assistant', 'text': '', 'status': 'streaming', 'startedAt': _utc_now(),
             **{key: message[key] for key in ('model', 'modelIsCliDefault', 'runtime') if key in message}}
    if message.get('runtime') == 'default' and native.bundled_engine() == 'pi':
        reply['traceEngine'] = 'pi'
    return reply


def _assistant_request(config, thinking: str = 'auto'):
    """Admission uses the same output ceiling as the configured model gateway."""
    return replace(requests_for(config, inputs={'text'})[0],
                   parameters=(gateway_output_limit(config, thinking),))


class Draft(BaseModel):
    conversationId: UUID | None = None
    model_config = ConfigDict(extra='forbid')
    draft: str = Field(default='', max_length=PROMPT_MAX_LENGTH)
    draftContent: list[dict[str, JsonValue]] | None = None
    assets: list[dict[str, JsonValue]] = Field(default_factory=list, max_length=REFERENCE_CONTENT_PARTS)
    runtime: Runtime = 'default'
    runtimeModel: str | None = Field(default=None, max_length=200)
    harnessModels: dict[Literal["opencode", "codex", "claude", "jiuwenswarm", "deepseek", "pi", "antigravity"], Annotated[str, Field(max_length=200)] | None] = Field(default_factory=dict)
    thinking: Literal['auto', 'low', 'medium', 'high'] = 'auto'
    builtinModelThinking: dict[str, Literal['auto', 'low', 'medium', 'high']] = Field(default_factory=dict)
    modelSelections: dict[str, str | None] = Field(default_factory=dict)
    skills: list[str] = Field(default_factory=list, max_length=1)


class Turn(BaseModel):
    conversationId: UUID | None = None
    model_config = ConfigDict(extra='forbid')
    id: UUID
    modelId: UUID | None = None
    text: str = Field(min_length=1, max_length=PROMPT_MAX_LENGTH)
    content: list[dict[str, JsonValue]] | None = None
    assets: list[UUID] = Field(default_factory=list, max_length=REFERENCE_CONTENT_PARTS)
    runtime: Runtime = 'default'
    runtimeModel: str | None = Field(default=None, max_length=200)
    thinking: Literal['auto', 'low', 'medium', 'high'] = 'auto'
    modelSelections: dict[str, str | None] = Field(default_factory=dict)
    skills: list[str] = Field(default_factory=list, max_length=1)
    revisionOf: UUID | None = None
    expectedRevision: int | None = None


def superseded_turn_ids(messages):
    """Turn ids a revision replaced; they stay in history but leave the active path.

    The link is one field per turn, so the active path is derived from the chain
    instead of from message positions.
    """
    return {str(message['revisionOf']) for message in messages if message.get('revisionOf')}


def active_messages(messages):
    """Messages of the surviving attempt, in order.

    A revised turn keeps the replaced request and its reply in history for
    traceability, but neither may reach the next attempt's context. The reply id
    repeats the rule used when a turn is accepted.
    """
    gone = superseded_turn_ids(messages)
    reply_ids = {str(uuid5(UUID(turn_id), 'assistant')) for turn_id in gone}
    return [message for message in messages
            if str(message.get('id')) not in gone and str(message.get('id')) not in reply_ids]


def revision_error(messages, revision_of):
    """Why a turn may not be revised, or None when it may.

    Only the newest turn can be revised, and only once: a second revision would
    have to pick between competing successors.
    """
    if revision_of in superseded_turn_ids(messages):
        return '这条消息已经修订过，请编辑最新一条。'
    if revision_of not in {message['id'] for message in messages}:
        return '找不到要修订的消息，请刷新后重试。'
    turns = [message['id'] for message in messages if message.get('role') == 'user']
    if not turns or turns[-1] != revision_of:
        return '只能修订刚才停止的那条消息。'
    reply = next((message for message in messages
                  if message['id'] == str(uuid5(UUID(revision_of), 'assistant'))), None)
    if reply is None or reply.get('status') not in {'stopped', 'interrupted'}:
        return '只能修订已停止的消息。'
    return None


def inherited_jobs(messages, revision_of, jobs=()):
    """Jobs the replaced turn already had accepted, so a retry does not repeat them.

    The command id is the idempotency key the host derives from the turn and call,
    so it is always present. The job record only exists when the submission was
    accepted; ``jobId`` stays None for a call that never produced one, which is
    what tells the new attempt to submit rather than reuse.

    Only the identity of the inherited calls is written here, because only that
    cannot change. Job status, its asset and its error belong to the job record:
    a copy taken at the moment the new turn is written goes stale as soon as the
    job progresses, and an expanded view that reads it would report a state that
    is no longer true. Readers that want the current state query the job by the
    ids kept here; a missing or failed lookup must not be read as proof that
    resubmitting a side-effectful call is safe.
    """
    reply = next((message for message in messages
                  if message['id'] == str(uuid5(UUID(revision_of), 'assistant'))), None)
    if not reply:
        return []
    turn = UUID(revision_of)
    by_call = {str(job.agentCallId): job for job in jobs if str(job.agentRunId) == revision_of}
    snapshot = []
    for tool in reply.get('tools', []):
        job = by_call.get(str(tool.get('id')))
        snapshot.append({'commandId': str(agent_command_id(turn, tool.get('id'))),
                         'callId': tool.get('id'), 'name': tool.get('name'),
                         'jobId': str(job.id) if job else None})
    return snapshot


def draft_content_is_empty(content):
    """Blank text-only structured drafts are empty; reference or skill parts are not.

    Non-string text values are treated as present content so New does not raise,
    and an accepted non-text or non-string part is not silently reused away.
    """
    if not content:
        return True
    for part in content:
        if not isinstance(part, dict):
            return False
        kind = part.get('type')
        if kind == 'text':
            text_value = part.get('text')
            if not isinstance(text_value, str):
                return False
            if text_value.strip():
                return False
        else:
            return False
    return True


def conversation_is_empty(value):
    """A session with no messages or unsent content can be reused by New."""
    return (not value.get('messages')
            and not (value.get('draft') or '').strip()
            and not value.get('assets')
            and not value.get('skills')
            and draft_content_is_empty(value.get('draftContent')))


def public_conversation(value):
    # Keys starting with an underscore are bookkeeping the client never sends
    # back; Draft forbids extra members, so they must not reach the payload.
    return {key: item for key, item in value.items()
            if key not in {'archivedConversations', 'reusedCreateIds', 'queueSeq'}
            and not key.startswith('_')}


def reused_ids(value):
    return [str(item) for item in (value.get('reusedCreateIds') or [])]


def conversation_title(value):
    custom = (value.get('title') or '').strip()
    if custom:
        return custom
    return next((message['text'].strip().split('\n')[0][:48] or None
                 for message in value.get('messages', []) if message['role'] == 'user'),
                (value.get('draft') or '').strip().split('\n')[0][:48] or None)


def conversation_summary(value):
    return {'id': value['conversationId'],
            'title': conversation_title(value),
            'titleCustom': bool((value.get('title') or '').strip()),
            'messageCount': len(value['messages']),
            'hasDraft': bool((value.get('draft') or '').strip() or value.get('assets') or value.get('skills'))}


def _monotonic() -> float:
    # Own indirection so turn timing never shares a patch point with other users of `time` in this module.
    return time.monotonic()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _duration_ms(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _timestamp(value):
    return value if isinstance(value, str) and value else None


TIMED_STATUSES = {'complete', 'stopped', 'interrupted'}


class Conversations:
    def __init__(self, projects):
        self.projects = projects
        # Turn timing is recorded here, not in produce(). The window starts right after the begin write
        # succeeded, inside the begin transaction (the begin write is excluded, so persistence latency
        # never counts; `startedAt` is stamped earlier, when the placeholder is built) and ends at entry of the finish
        # update (the finish write is excluded). Job completion never extends it and browser time is
        # never used. The monotonic start lives in this process only: after a restart the duration is
        # unknown and stays absent rather than invented.
        self._started: dict[str, float] = {}
        self._started_lock = threading.Lock()

    def path(self, project_id: UUID, session: str | None = None) -> Path:
        with self.projects.local.transaction() as db:
            self.projects._recover()
            directory, _ = self.projects._find(db if session else None, project_id)
            if session:
                self.projects._lease(db, project_id, directory, session, browser_only=True)
            return directory

    def update(self, project_id: UUID, session: str | None = None, *, draft: Draft | None = None,
               begin: dict | None = None, finish: dict | None = None, conversation_id: UUID | None = None,
               finish_turn_id: UUID | None = None, edited_documents: dict[str, int] | None = None,
               before_begin=None, expected_revision: int | None = None,
               agent_session: str | None = None) -> dict:
        finish_mono, finish_at = (_monotonic(), _utc_now()) if finish is not None else (None, None)
        mutating = draft is not None or begin is not None or finish is not None
        with self.projects.local.transaction() as db:
            self.projects._recover()
            # Chat reads use the published directory while a project command writes its next commit.
            directory, manifest = self.projects._find(db if mutating or session else None, project_id)
            if session:
                self.projects._lease(db, project_id, directory, session, browser_only=True)
            folder = child(directory, 'agent-runs')
            file = child(folder, 'conversation.json')
            value = read_json(file) if file.exists() else {'messages': [], **Draft().model_dump()}
            value['conversationId'] = value.get('conversationId') or str(uuid5(project_id, 'assistant'))
            supplied = draft.conversationId if draft is not None else conversation_id
            if mutating and str(supplied) != value['conversationId'] and (supplied is not None or value.get('archivedConversations')):
                raise ProjectError('当前对话已切换，请重新加载后重试；原对话未覆盖。', 409)
            changed = False
            started = None
            if draft is not None:
                value.update(draft.model_dump(mode="json", exclude={"conversationId"}))
                changed = True
            if begin is not None:
                # Tool commands and completed jobs use project + turn as their origin.
                if any(message['id'] == begin['id']
                       for conversation in [value, *value.get('archivedConversations', [])]
                       for message in conversation['messages']):
                    raise ProjectError('这条消息已接受，请读取对话，不要重复发送。', 409)
                expected = begin.pop('expectedRevision', expected_revision)
                if expected is not None and expected != value.get('revision', 0):
                    raise ProjectError('对话已在别处更新，请刷新后重试。', 409)
                revision_of = begin.get('revisionOf')
                if revision_of is not None:
                    blocked = revision_error(value['messages'], str(revision_of))
                    if blocked:
                        raise ProjectError(blocked, 409)
                    begin['inheritedJobs'] = inherited_jobs(value['messages'], str(revision_of),
                        self.projects.snapshot(project_id).jobs)
                if before_begin is not None:
                    before_begin()
                if agent_session is not None:
                    self.projects.local.start_agent_session(db, project_id, directory, agent_session)
                value['messages'].append(begin)
                reply_id = str(uuid5(UUID(begin['id']), 'assistant'))
                value['messages'].append(_streaming_reply(reply_id, begin))
                value.update(draft='', draftContent=None, assets=[], skills=[],
                             revision=value.get('revision', 0) + 1)
                changed = True
            if finish is not None:
                # Unlike job results, directly published files can later be deleted.
                # Keep just their immutable identity with the reply that delivered them.
                if finish_turn_id is not None:
                    snapshot = self.projects._current(db, project_id, directory, manifest).snapshot
                    outputs = [{'id': str(asset.id), 'name': asset.name, 'fingerprint': asset.fingerprint}
                               for asset in snapshot.assets if asset.provenance.source == 'agent_written'
                               and asset.provenance.agentRunId == finish_turn_id]
                    if outputs:
                        finish = {**finish, 'publishedAssets': {'projectId': str(project_id),
                            'eventCursor': snapshot.eventCursor, 'assets': outputs}}
                    if edited_documents:
                        owners = {str(item.binding.objectRef.id): item for item in snapshot.canvasItems
                                  if item.kind == 'timeline'}
                        timelines = []
                        for doc in snapshot.editorDocuments:
                            revision = edited_documents.get(str(doc.id))
                            if doc.kind == 'timeline' and revision is not None:
                                owner = owners.get(str(doc.id))
                                timelines.append({'editorId': str(doc.id), 'revision': revision,
                                    'itemId': str(owner.id) if owner else None, 'title': owner.title if owner else ''})
                        if timelines:
                            finish = {**finish, 'publishedTimelines': {'projectId': str(project_id),
                                'eventCursor': snapshot.eventCursor, 'timelines': timelines}}
                with self._started_lock:
                    started = self._started.pop(finish['id'], None)
                def stamped(message):
                    result = dict(finish)
                    for key in ('startedAt', 'traceEngine'):
                        if key in message:
                            result[key] = message[key]
                    if finish.get('status') in TIMED_STATUSES and started is not None:
                        result.setdefault('finishedAt', finish_at)
                        result.setdefault('durationMs', max(0, round((finish_mono - started) * 1000)))
                    return result
                value['messages'] = [stamped(message) if message['id'] == finish['id'] else message
                                     for message in value['messages']]
                changed = True
            if changed:
                try:
                    folder.mkdir(exist_ok=True)
                    durable_json(file, value)
                except BaseException:
                    if started is not None:
                        # The finish write failed: the message is still streaming on disk, so keep its start.
                        with self._started_lock:
                            self._started.setdefault(finish['id'], started)
                    raise
                if begin is not None:
                    # The turn counts as accepted only now. The clock starts after the begin write succeeded,
                    # still inside the transaction, so no finish for this reply can run before it is set.
                    with self._started_lock:
                        self._started[reply_id] = _monotonic()
            result = public_conversation(value)
        return with_trace_sources(result, directory)

    def queue(self, project_id: UUID, session: str, message: dict, conversation_id: UUID | None = None) -> dict:
        """Store a supplementary message that runs after the active turn.

        The record keeps the shape of an accepted turn, so the run that picks it
        up later needs nothing but what the user sent and the settings frozen
        with it.
        """
        with self.projects.local.transaction() as db:
            self.projects._recover()
            directory, _ = self.projects._find(db, project_id)
            self.projects._lease(db, project_id, directory, session, browser_only=True)
            folder = child(directory, 'agent-runs')
            folder.mkdir(exist_ok=True)
            file = child(folder, 'conversation.json')
            value = read_json(file) if file.exists() else {'messages': [], **Draft().model_dump()}
            value['conversationId'] = value.get('conversationId') or str(uuid5(project_id, 'assistant'))
            if conversation_id is not None and str(conversation_id) != value['conversationId']:
                raise ProjectError('当前对话已切换，请重新加载后重试；原对话未覆盖。', 409)
            if any(item['id'] == message['id']
                   for conversation in [value, *value.get('archivedConversations', [])]
                   for item in conversation['messages']):
                raise ProjectError('这条消息已接受，请读取对话，不要重复发送。', 409)
            expected = message.pop('expectedRevision', None)
            if expected is not None and expected != value.get('revision', 0):
                raise ProjectError('对话已在别处更新，请刷新后重试。', 409)
            revision_of = message.get('revisionOf')
            if revision_of is not None:
                blocked = revision_error(value['messages'], str(revision_of))
                if blocked:
                    raise ProjectError(blocked, 409)
                message['inheritedJobs'] = inherited_jobs(value['messages'], str(revision_of),
                    self.projects.snapshot(project_id).jobs)
            if 'queueSeq' in value:
                value['_queueSeq'] = value.pop('queueSeq')
            value['_queueSeq'] = value.get('_queueSeq', 0) + 1
            queued = {**message, 'status': 'queued', 'queueSeq': value['_queueSeq']}
            value['messages'].append(queued)
            durable_json(file, value)
        return queued

    def dispatch(self, project_id: UUID, session: str | None = None,
                 agent_session: str | None = None) -> dict | None:
        """Start the oldest queued message as this turn's user message.

        Dispatching takes the same lock as starting a run, so the project slot
        never opens between one turn ending and the next beginning; a second run
        cannot slip in ahead of the message that is already waiting.
        """
        with self.projects.local.transaction() as db:
            self.projects._recover()
            directory, _ = self.projects._find(db, project_id)
            if session:
                self.projects._lease(db, project_id, directory, session)
            folder = child(directory, 'agent-runs')
            folder.mkdir(exist_ok=True)
            file = child(folder, 'conversation.json')
            value = read_json(file) if file.exists() else {'messages': [], **Draft().model_dump()}
            value['conversationId'] = value.get('conversationId') or str(uuid5(project_id, 'assistant'))
            pending = next((item for item in value['messages'] if item.get('status') == 'queued'), None)
            if pending is None:
                return None
            if agent_session is not None:
                self.projects.local.start_agent_session(db, project_id, directory, agent_session)
            index = value['messages'].index(pending)
            pending['status'] = 'complete'
            reply_id = str(uuid5(UUID(pending['id']), 'assistant'))
            value['messages'].insert(index + 1, _streaming_reply(reply_id, pending))
            value.update(draft='', draftContent=None, assets=[], skills=[],
                         revision=value.get('revision', 0) + 1)
            durable_json(file, value)
            # Same boundary as update(begin): the clock starts once the write succeeded, inside the transaction.
            with self._started_lock:
                self._started[reply_id] = _monotonic()
            result = public_conversation(value)
        return {'message': pending, 'conversation': with_trace_sources(result, directory)}

    def cancel_queued(self, project_id: UUID, session: str | None = None) -> list[dict]:
        """Mark messages that will not run as cancelled, keeping them readable."""
        with self.projects.local.transaction() as db:
            self.projects._recover()
            directory, _ = self.projects._find(db, project_id)
            if session:
                self.projects._lease(db, project_id, directory, session)
            file = child(child(directory, 'agent-runs'), 'conversation.json')
            if not file.exists():
                return []
            value = read_json(file)
            cancelled = [item for item in value['messages'] if item.get('status') == 'queued']
            if not cancelled:
                return []
            for item in cancelled:
                item['status'] = 'cancelled'
            durable_json(file, value)
        return cancelled

    def _load(self, file: Path, project_id: UUID) -> dict:
        current = read_json(file) if file.is_file() else {'messages': [], **Draft().model_dump(mode='json')}
        current['conversationId'] = current.get('conversationId') or str(uuid5(project_id, 'assistant'))
        return current

    def _conversation(self, current: dict, archived: list, requested: str) -> dict | None:
        return next((item for item in [current, *archived]
                     if item['conversationId'] == requested or requested in reused_ids(item)), None)

    def _publish(self, file: Path, current: dict, archived: list) -> None:
        durable_json(file, {**current, 'archivedConversations': archived})

    def _cleanup_sessions(self, runs: Path, live: set[str]) -> list[str]:
        """Remove harness sessions of conversations that no longer exist.

        The directory tree is the record: a directory is pending exactly while a
        session folder named after a missing conversation still exists, so the
        next delete retries it without any bookkeeping that could fail on its own.
        """
        pending = []
        for sessions in runs.glob('*-sessions'):
            if not sessions.is_dir():
                continue
            for target in sorted(sessions.iterdir()):
                if target.name in live or not target.is_dir():
                    continue
                try:
                    UUID(target.name)
                except ValueError:
                    continue
                try:
                    shutil.rmtree(target)
                except OSError:
                    pending.append(f'{sessions.name}/{target.name}')
        return pending

    def list(self, project_id: UUID) -> dict:
        directory = self.path(project_id)
        file = child(child(directory, 'agent-runs'), 'conversation.json')
        with self.projects.local.transaction():
            current = self._load(file, project_id)
            return {'activeId': current['conversationId'],
                    'items': [conversation_summary(item)
                              for item in [current, *current.get('archivedConversations', [])]]}

    def delete(self, project_id: UUID, conversation_id: UUID, session: str) -> dict:
        with self.projects.local.transaction() as db:
            self.projects._recover()
            directory, _ = self.projects._find(db, project_id)
            self.projects._lease(db, project_id, directory, session, browser_only=True)
            runs = child(directory, 'agent-runs')
            file = child(runs, 'conversation.json')
            current = self._load(file, project_id)
            archived = current.pop('archivedConversations', [])
            found = self._conversation(current, archived, str(conversation_id))
            if found is None:
                raise ProjectError('对话不存在。', 404)
            remaining = [item for item in archived if item is not found]
            if found is current:
                if remaining:
                    current, remaining = remaining[0], remaining[1:]
                else:
                    current = {'messages': [], **Draft().model_dump(mode='json'),
                               'conversationId': str(uuid4())}
            self._publish(file, current, remaining)
        live = {item['conversationId'] for item in [current, *remaining]}
        live.update(alias for item in [current, *remaining] for alias in reused_ids(item))
        pending = self._cleanup_sessions(runs, live)
        return {'activeId': current['conversationId'], 'cleanupPending': pending,
                'items': [conversation_summary(item) for item in [current, *remaining]]}

    def rename(self, project_id: UUID, conversation_id: UUID, title: str | None, session: str) -> dict:
        with self.projects.local.transaction() as db:
            self.projects._recover()
            directory, _ = self.projects._find(db, project_id)
            self.projects._lease(db, project_id, directory, session, browser_only=True)
            runs = child(directory, 'agent-runs')
            file = child(runs, 'conversation.json')
            current = self._load(file, project_id)
            archived = current.get('archivedConversations', [])
            found = self._conversation(current, archived, str(conversation_id))
            if found is None:
                raise ProjectError('对话不存在。', 404)
            if (title or '').strip():
                found['title'] = title.strip()
            else:
                found.pop('title', None)
            self._publish(file, current, archived)
        return conversation_summary(found)

    def trace(self, project_id: UUID, conversation_id: UUID, running: UUID | None = None) -> dict:
        """Executed turns of one conversation, read-only: no lease, no activation, no log bodies.

        A turn is a user message together with the assistant message whose id is derived from
        it (``uuid5(user id, 'assistant')``), which is how a turn is persisted when it is accepted.
        A user message without that assistant record was never executed and is not a turn.
        """
        directory = self.path(project_id)
        file = child(child(directory, 'agent-runs'), 'conversation.json')
        with self.projects.local.transaction():
            current = read_json(file) if file.is_file() else {'messages': []}
        current['conversationId'] = current.get('conversationId') or str(uuid5(project_id, 'assistant'))
        requested = str(conversation_id)
        found = next((item for item in [current, *current.get('archivedConversations', [])]
                      if item.get('conversationId') == requested or requested in reused_ids(item)), None)
        if found is None:
            raise ProjectError('对话不存在。', 404)
        replies = {message.get('id'): message for message in found.get('messages', [])
                   if message.get('role') == 'assistant'}
        turns = []
        for message in found.get('messages', []):
            if message.get('role') != 'user':
                continue
            try:
                reply = replies.get(str(uuid5(UUID(message['id']), 'assistant')))
            except (KeyError, ValueError, TypeError):
                reply = None
            if reply is None:
                continue
            status = reply.get('status') or 'complete'
            if status == 'streaming' and (found is not current or running != UUID(message['id'])):
                status = 'interrupted'
            turns.append({'id': message['id'], 'number': len(turns) + 1,
                          'text': (message.get('text') or '')[:200],
                          'runtime': reply.get('runtime') or message.get('runtime') or 'default',
                          **({'traceEngine': 'pi'} if reply.get('traceEngine') == 'pi' else {}),
                          'model': reply.get('model') or message.get('model'),
                          'status': status,
                          'startedAt': _timestamp(reply.get('startedAt')),
                          'finishedAt': _timestamp(reply.get('finishedAt')),
                          'durationMs': _duration_ms(reply.get('durationMs'))})
        return {'conversationId': found['conversationId'], 'active': found is current, 'turns': turns}

    def conversation_of(self, project_id: UUID, turn_id: UUID) -> str:
        """Id of the conversation that persisted this executed turn, current or archived."""
        directory = self.path(project_id)
        file = child(child(directory, 'agent-runs'), 'conversation.json')
        with self.projects.local.transaction():
            current = read_json(file) if file.is_file() else {}
        current['conversationId'] = current.get('conversationId') or str(uuid5(project_id, 'assistant'))
        reply = str(uuid5(turn_id, 'assistant'))
        for item in [current, *current.get('archivedConversations', [])]:
            messages = item.get('messages', [])
            if (any(m.get('role') == 'user' and m.get('id') == str(turn_id) for m in messages)
                    and any(m.get('role') == 'assistant' and m.get('id') == reply for m in messages)):
                return item['conversationId']
        raise ProjectError('该轮用户消息不存在。', 404)

    def activate(self, project_id: UUID, conversation_id: UUID, session: str, *, create=False) -> dict:
        with self.projects.local.transaction() as db:
            self.projects._recover()
            directory, _ = self.projects._find(db, project_id)
            self.projects._lease(db, project_id, directory, session, browser_only=True)
            folder = child(directory, 'agent-runs')
            folder.mkdir(exist_ok=True)
            file = child(folder, 'conversation.json')
            current = self._load(file, project_id)
            archives = current.pop('archivedConversations', [])
            requested = str(conversation_id)
            if current['conversationId'] == requested or requested in reused_ids(current):
                return with_trace_sources(public_conversation(current), directory)
            target = self._conversation(current, archives, requested)
            if target is None:
                if not create:
                    raise ProjectError('对话不存在。', 404)
                if conversation_is_empty(current):
                    aliases = reused_ids(current)
                    if requested not in aliases:
                        aliases.append(requested)
                    current['reusedCreateIds'] = aliases
                    self._publish(file, current, archives)
                    return with_trace_sources(public_conversation(current), directory)
                target = {'messages': [], **Draft().model_dump(mode='json'),
                          **{key: current[key] for key in ('runtime', 'runtimeModel', 'harnessModels', 'thinking', 'builtinModelThinking', 'modelSelections') if key in current},
                          'conversationId': requested}
            archives = [item for item in archives if item['conversationId'] != target['conversationId']]
            self._publish(file, target, [current, *archives])
        return with_trace_sources(public_conversation(target), directory)


class ConversationCreate(BaseModel):
    id: UUID


class ConversationTitle(BaseModel):
    title: Annotated[str, Field(max_length=200)] = ''


class RunEvents:
    """Events of one conversation chain, replayable from any cursor.

    The run belongs to the project, not to the HTTP request that started it:
    leaving the project closes the stream, and returning attaches a new one that
    replays from the beginning, or from the last frame a viewer already has. A
    chain keeps its events across turns, so one stream can carry the turn that is
    running and the supplementary messages queued behind it.
    """

    def __init__(self):
        self.items: list[dict] = []
        self.changed = asyncio.Event()
        self.closed = False

    def put(self, event: dict) -> None:
        self.items.append({**event, 'seq': len(self.items)})
        if event['type'] == 'end' and not event.get('nextTurnId'):
            self.closed = True
        self.changed.set()
        self.changed = asyncio.Event()

    async def follow(self, after: int = 0):
        index = max(0, after)
        while True:
            while index < len(self.items):
                event = self.items[index]
                index += 1
                yield 'data: ' + json.dumps(event, ensure_ascii=False) + '\n\n'
                if event['type'] == 'end' and not event.get('nextTurnId'):
                    return
            if self.closed:
                # The chain finished while this viewer was still catching up: its
                # cursor is past the last frame, so serve what is left and stop
                # rather than waiting for events that will never come.
                return
            await self.changed.wait()


@dataclass
class Chain:
    """One running turn and the messages queued behind it.

    The chain owns the project slot rather than the turn: the moment between one
    turn ending and the next starting must stay closed, otherwise a second run
    could be admitted alongside the follow-up that is about to start. A chain
    lives until its queue is empty, so a supplementary message never races the
    turn it was sent during.
    """

    id: UUID
    project_id: UUID
    events: RunEvents
    session: str
    turn: UUID
    conversation_id: UUID | None = None
    task: asyncio.Task | None = None
    stopped: bool = False
    last: dict | None = None


def agent_routes(projects, generation, configs, provider=None, *, active=None) -> APIRouter:
    router = APIRouter(prefix='/api/creation/projects/{project_id}/assistant')
    conversations = Conversations(projects)
    runtimes = AgentRuntimes(projects, generation, configs, provider)

    def running_turn(project_id: UUID) -> UUID | None:
        running = active.get(project_id)
        return running.turn if running is not None and running.task is not None and not running.task.done() else None

    @router.get('/conversations/{conversation_id}/trace')
    def conversation_trace(project_id: UUID, conversation_id: UUID):
        return conversations.trace(project_id, conversation_id, running_turn(project_id))

    @router.get('/traces/{turn_id}/conversation')
    def trace_conversation(project_id: UUID, turn_id: UUID):
        return {'conversationId': conversations.conversation_of(project_id, turn_id)}

    @router.get('/traces/{turn_id}/input')
    def trace_input(project_id: UUID, turn_id: UUID):
        file = child(child(conversations.path(project_id), 'agent-runs'), 'conversation.json')
        with projects.local.transaction():
            conversation = read_json(file) if file.is_file() else {}
        for item in [conversation, *conversation.get('archivedConversations', [])]:
            for message in item.get('messages', []):
                if message['role'] == 'user' and message['id'] == str(turn_id):
                    return {'text': message['text']}
        raise ProjectError('该轮用户消息不存在。', 404)

    @router.get('/traces/{turn_id}/{source}')
    def trace(project_id: UUID, turn_id: UUID,
              source: Literal['opencode', 'codex', 'claude', 'jiuwenswarm', 'deepseek', 'pi', 'antigravity', 'model'],
              cursor: Annotated[str | None, Query(pattern=r'^(?:[0-9]+:[0-9]+:[0-9]+)?$', max_length=64)] = None):
        folder = child(conversations.path(project_id), 'agent-runs')
        filename = normpath(join(folder, f'{turn_id}.{source}.jsonl'))
        if not filename.startswith(join(folder, '')):
            raise ProjectError('轨迹文件不存在。', 404)
        file = Path(filename)
        if file.is_symlink():
            raise ProjectError('项目内部文件不能是符号链接。', 409)
        headers = {'Cache-Control': 'no-store'}
        if cursor is None:
            if not file.is_file():
                raise ProjectError('轨迹文件不存在。', 404)
            return FileResponse(file, media_type='text/plain', headers=headers)

        # Sample liveness before reading. If a turn finishes during this read,
        # the client will still check again and receive every final byte.
        headers['X-Trace-Running'] = '1' if running_turn(project_id) == turn_id else '0'
        if not file.is_file():
            return Response(status_code=404, headers=headers)
        try:
            with file.open('rb') as stream:
                stat = fstat(stream.fileno())
                identity = f'{stat.st_dev}:{stat.st_ino}'
                previous, _, position = cursor.rpartition(':')
                offset = int(position) if position else 0
                if cursor and (previous != identity or offset > stat.st_size):
                    headers['X-Trace-Reset'] = '1'
                    offset = 0
                stream.seek(offset)
                data = stream.read(min(TRACE_CHUNK_BYTES, stat.st_size - offset))
        except FileNotFoundError:
            return Response(status_code=404, headers=headers)
        next_offset = offset + len(data)
        headers['X-Trace-Cursor'] = f'{identity}:{next_offset}'
        headers['X-Trace-More'] = '1' if next_offset < stat.st_size else '0'
        return Response(content=data, media_type='text/plain', headers=headers)

    @router.get('/turns/{turn_id}/jobs')
    def turn_jobs(project_id: UUID, turn_id: UUID):
        # Read-only like the trace routes: no session lease, and the Agent trace is not consulted.
        # It reads the committed snapshot and never starts, resumes or replays a command.
        jobs = sorted((job for job in projects.snapshot(project_id).jobs if job.agentRunId == turn_id),
                      key=lambda job: (job.createdAt, str(job.id)))
        return [dict(jobId=job.id, callId=job.agentCallId, commandId=agent_command_id(turn_id, job.agentCallId),
                     status=job.status, phase=job.phase, recovery=job.recovery, resumeAllowed=job.resumeAllowed,
                     cancelRequested=job.cancelRequested, remoteCancellation=job.remoteCancellation,
                     errorDetails=job.errorDetails, asset=job.asset, adopted=job.adopted)
                for job in jobs]

    if active is None:
        active = {}
    admission: dict[UUID, asyncio.Lock] = {}
    deleting: set[tuple[UUID, str]] = set()
    stop_timeout = 5.0

    async def assert_not_deleting(project_id: UUID, value: Turn) -> None:
        removed = {conversation for project, conversation in deleting if project == project_id}
        if not removed:
            return
        chain = active.get(project_id)
        target = value.conversationId or (chain.conversation_id if chain is not None else None)
        if target is None:
            target = (await asyncio.to_thread(conversations.list, project_id))['activeId']
        if str(target) in removed:
            raise ProjectError('这条对话正在删除，请稍后重试。', 409)

    @router.get('')
    async def conversation(project_id: UUID):
        value = await asyncio.to_thread(conversations.update, project_id)
        running = active.get(project_id)
        # A streaming message without a chain was interrupted (for example by a
        # restart); with one, the client can attach to the turn it is running.
        if running is not None:
            value = {**value, 'activeTurnId': str(running.turn)}
        return value

    @router.get('/conversations')
    async def list_conversations(project_id: UUID):
        return await asyncio.to_thread(conversations.list, project_id)

    async def change_conversation(project_id: UUID, conversation_id: UUID, session: UUID, *, create=False):
        async with admission.setdefault(project_id, asyncio.Lock()):
            if project_id in active:
                raise ProjectError('请先停止或等待当前回复结束，再切换对话。', 409)
            return await asyncio.to_thread(conversations.activate, project_id, conversation_id, str(session), create=create)

    @router.post('/conversations')
    async def new_conversation(project_id: UUID, value: ConversationCreate, x_opendirector_session: UUID = Header()):
        return await change_conversation(project_id, value.id, x_opendirector_session, create=True)

    @router.post('/conversations/{conversation_id}/activate')
    async def activate_conversation(project_id: UUID, conversation_id: UUID, x_opendirector_session: UUID = Header()):
        return await change_conversation(project_id, conversation_id, x_opendirector_session)

    @router.put('/conversations/{conversation_id}/title')
    async def rename_conversation(project_id: UUID, conversation_id: UUID, value: ConversationTitle,
                                  x_opendirector_session: UUID = Header()):
        return await asyncio.to_thread(conversations.rename, project_id, conversation_id, value.title,
                                       str(x_opendirector_session))

    @router.delete('/conversations/{conversation_id}')
    async def delete_conversation(project_id: UUID, conversation_id: UUID, x_opendirector_session: UUID = Header()):
        session = str(x_opendirector_session)
        await asyncio.to_thread(conversations.path, project_id, session)
        gate = (project_id, str(conversation_id))
        async with admission.setdefault(project_id, asyncio.Lock()):
            deleting.add(gate)
        try:
            chain = active.get(project_id)
            if chain is not None and (chain.conversation_id is None
                                      or str(chain.conversation_id) == str(conversation_id)):
                chain.stopped = True
                with CancelScope(shield=True):
                    if chain.task is not None and not chain.task.cancelling():
                        chain.task.cancel()
                    if chain.task is not None:
                        with suppress(asyncio.CancelledError, TimeoutError), fail_after(stop_timeout):
                            await chain.task
                async with admission.setdefault(project_id, asyncio.Lock()):
                    await asyncio.to_thread(conversations.cancel_queued, project_id, session)
            async with admission.setdefault(project_id, asyncio.Lock()):
                running = active.get(project_id)
                if running is not None and str(running.conversation_id) == str(conversation_id):
                    raise ProjectError('对话正在生成，请稍后重试。', 409)
                return await asyncio.to_thread(conversations.delete, project_id, conversation_id, session)
        finally:
            deleting.discard(gate)

    @router.put('/draft')
    async def draft(project_id: UUID, value: Draft, x_opendirector_session: UUID = Header()):
        return await asyncio.to_thread(conversations.update, project_id, str(x_opendirector_session), draft=value)

    @router.get('/runtimes')
    async def available_runtimes(project_id: UUID, probe: bool = True):
        await asyncio.to_thread(conversations.path, project_id)
        if probe:
            return await configured_runtimes()
        return [{**item, 'status': await runtime_status(item['id'], probe=False)}
                for item in runtime_catalog()]

    @router.get('/runtimes/{runtime}/status')
    async def runtime_detail(project_id: UUID, runtime: Runtime):
        await asyncio.to_thread(conversations.path, project_id)
        item = next(item for item in runtime_catalog() if item['id'] == runtime)
        return {**item, 'status': await runtime_status(runtime)}

    @router.get('/runtimes/{runtime}/models')
    async def runtime_models(project_id: UUID, runtime: Literal['opencode', 'codex', 'claude', 'jiuwenswarm', 'deepseek', 'pi', 'antigravity'], selected: str | None = None):
        await asyncio.to_thread(conversations.path, project_id)
        if runtime == 'deepseek':
            from opendirector.agent.deepseek import model_choices as deepseek_models
            return await deepseek_models(selected)
        return await model_choices(runtime)

    @router.get('/skills')
    async def catalog(project_id: UUID):
        directory = await asyncio.to_thread(conversations.path, project_id)
        found = await skills(projects.local.repository, directory)
        return [{key: item[key] for key in ('name', 'description', 'source')} for item in found]

    def preferences_for(model_selections: dict) -> dict:
        names = {row['id']: row['modelId'] for row in configs.list()}
        return {kind: {'modelConfigId': model_id, 'modelName': names.get(model_id)}
                for kind, model_id in model_selections.items() if model_id}

    def revalidate(plan: dict):
        """Re-read the model config just before the message joins the conversation.

        prepare() validates while the user is still typing; the settings can move
        before the message is accepted, so the same gate runs again inside the
        conversation transaction.
        """
        config, prepared = plan.get('config'), plan.get('prepared')
        if config is None or prepared is None:
            return None
        def check() -> None:
            current = configs.resolve(str(plan.get('config_id')), 'agent')
            generation.availability.require(current, _assistant_request(current, plan.get('thinking') or 'auto'), prepared)
        return check

    async def prepare(project_id: UUID, value: Turn, session: str, accept_language: str | None) -> dict:
        """Validate a submitted turn and resolve everything it needs to run.

        Validation happens while the user is still at the keyboard: a message
        that could never run must fail now, not after the active turn, when the
        user has already moved on.
        """
        directory = await asyncio.to_thread(conversations.path, project_id, session)
        if not runtime_available(value.runtime):
            raise ProjectError(f'{value.runtime} 未安装，请安装 CLI 并登录。', 503)
        spec = runtime_spec(value.runtime)
        if not spec.supportsSkills and value.skills:
            raise ProjectError(f'{spec.label} 不支持技能，请移除技能后发送。', 409)
        if value.runtime == 'jiuwenswarm' and value.thinking != 'auto':
            raise ProjectError('JiuwenSwarm 当前使用原生默认推理强度。', 409)
        config = await asyncio.to_thread(configs.resolve, str(value.modelId), 'agent') if spec.modelSource == 'settings' else None
        prepared = None
        if config is not None:
            prepared = await asyncio.to_thread(generation.availability.prepare, config)
            current = await asyncio.to_thread(configs.resolve, str(value.modelId), 'agent')
            generation.availability.require(current, _assistant_request(current, value.thinking), prepared)
            config = current
        available = await skills(projects.local.repository, directory) if spec.supportsSkills else []
        if set(value.skills) - {item['name'] for item in available}:
            raise ProjectError('技能已失效，请重新选择。', 409)
        snapshot = await asyncio.to_thread(projects.snapshot, project_id)
        assets = {str(asset.id): asset for asset in snapshot.assets}
        turn_refs = resolve_turn_references(snapshot, value.id, value.content or (), value.assets)
        attachment_ids = dict.fromkeys(str(ref.asset.assetId) for ref in turn_refs)
        model = config['modelId'] if config else value.runtimeModel
        model_is_cli_default = spec.modelSource == 'cli' and not model
        model_selections = dict(value.modelSelections)
        return {'session': session, 'directory': directory, 'config': config, 'prepared': prepared,
                'config_id': str(value.modelId) if value.modelId else None,
                'available': available,
                'model': model, 'model_is_cli_default': model_is_cli_default,
                'model_selections': model_selections,
                'preferences': preferences_for(model_selections), 'thinking': value.thinking,
                'accept_language': accept_language,
                'message': {'id': str(value.id), 'role': 'user', 'text': value.text, 'content': value.content,
                    'assets': [{'id': str(asset.id), 'name': asset.name, 'type': asset.metadata.mimeType,
                        'size': asset.metadata.size, 'fingerprint': asset.fingerprint}
                        for asset in (assets[key] for key in attachment_ids)],
                    'turnReferences': [ref.model_dump(mode='json', exclude_none=True) for ref in turn_refs],
                    'skills': value.skills, 'runtime': value.runtime, 'runtimeModel': value.runtimeModel,
                    'modelSelections': dict(value.modelSelections), 'model': model,
                    'modelIsCliDefault': model_is_cli_default,
                    'thinking': value.thinking, 'status': 'complete',
                    **({'revisionOf': str(value.revisionOf)} if value.revisionOf is not None else {}),
                    **({'expectedRevision': value.expectedRevision} if value.expectedRevision is not None else {}),
                    **({'modelConfigId': str(value.modelId)} if value.modelId else {})}}

    async def plan_for(project_id: UUID, message: dict, session: str, directory: Path, accept_language: str | None) -> dict:
        """Settings for a message that was accepted earlier and is due now.

        The message was validated when the user sent it, so this rebuilds the
        run settings without rejecting input that is already typed: a model that
        has disappeared in the meantime falls back to the runtime default.
        """
        spec = runtime_spec(message['runtime'])
        config = None
        if spec.modelSource == 'settings' and message.get('modelConfigId'):
            try:
                config = await asyncio.to_thread(configs.resolve, message['modelConfigId'], 'agent')
            except Exception:
                logger.warning('agent.queue.model_missing project_id=%s message_id=%s',
                               project_id, message.get('id'))
        available = await skills(projects.local.repository, directory) if spec.supportsSkills else []
        model_selections = dict(message.get('modelSelections') or {})
        return {'session': session, 'directory': directory, 'config': config, 'available': available,
                'model': message.get('model') or 'CLI 默认模型',
                'model_is_cli_default': bool(message.get('modelIsCliDefault')),
                'model_selections': model_selections,
                'preferences': preferences_for(model_selections), 'accept_language': accept_language,
                'thinking': message.get('thinking') or 'auto', 'message': message}

    async def produce_one(chain: Chain, plan: dict) -> tuple[dict | None, str | None, str]:
        """Run one turn and persist its reply; the caller decides what runs next."""
        project_id = chain.project_id
        message = plan['message']
        turn_id = UUID(message['id'])
        text, status, error, error_code = '', 'complete', None, None
        activities: list[dict] = []
        edited_documents: dict[str, int] = {}
        positions: dict[str, int] = {}
        sources: dict = {}
        previous_sources: dict = {}
        steps = None
        reported_model = None
        run_session = plan['run_session']
        timing: dict = {}
        turn_started = time.monotonic()
        renewal: asyncio.Task | None = None
        stop_renewal = threading.Event()
        in_flight_renewal: asyncio.Task[bool] | None = None

        async def renew_session() -> None:
            """Keep the project writable while a turn outlives the lease it started under."""
            nonlocal in_flight_renewal
            while not stop_renewal.is_set():
                await asyncio.sleep(projects.local.LEASE_SECONDS / 3)
                if stop_renewal.is_set():
                    return
                try:
                    in_flight_renewal = asyncio.create_task(
                        asyncio.to_thread(
                            projects.renew_agent_turn_lease,
                            project_id,
                            run_session,
                            plan['directory'],
                            still_active=lambda: not stop_renewal.is_set(),
                        )
                    )
                    if not await asyncio.shield(in_flight_renewal):
                        return
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(f'agent.session.renew.failed project_id={project_id}')
                finally:
                    in_flight_renewal = None

        try:
            saved = plan['start']
            chain.conversation_id = UUID(saved['conversationId'])
            chain.events.put({'type': 'start', 'conversation': saved})
            renewal = asyncio.create_task(renew_session())
            active = active_messages(saved['messages'])
            previous_sources = {source['id']: source for reply in active[:-2]
                                for source in reply.get('sources', [])}
            snapshot = await asyncio.to_thread(projects.snapshot, project_id)
            assets = {str(asset.id): asset for asset in snapshot.assets}
            context = []
            for reply in active[:-1]:
                content = reply['text'] or '(empty reply)'
                bound = [TurnReference.model_validate(ref).observation() for ref in reply.get('turnReferences', [])]
                if bound:
                    content += '\nProject references in chat order: ' + json.dumps(bound, ensure_ascii=False)
                references = []
                for attachment in reply.get('assets', []):
                    asset = assets.get(attachment['id'])
                    if asset is not None:
                        references.append({'id': str(asset.id), 'name': attachment['name'],
                            'kind': asset.kind, 'path': str((plan['directory'] / asset.path).resolve()),
                            'metadata': asset.metadata.model_dump(mode='json', exclude_none=True)})
                if references:
                    content += '\nReferenced project assets: ' + json.dumps(references, ensure_ascii=False)
                    content += '\nThese are asset references, not visual observations. Inspect media with available tools before describing its contents.'
                context.append({'role': reply['role'], 'content': content})
            if plan['preferences']:
                context[-1]['content'] += '\nUser model preferences for this turn: ' + json.dumps(plan['preferences'], ensure_ascii=False)
                context[-1]['content'] += '\nUse these models for new generation unless the user explicitly requests another. If unavailable or unsuitable, explain and ask before substituting. Keep existing nodes on their configured models unless the user requests a change.'
            run = RunContext(runtime=message['runtime'], project_id=project_id, turn_id=turn_id,
                session=run_session, directory=plan['directory'], config=plan['config'], messages=context,
                selected_skills=message.get('skills') or [], thinking=plan['thinking'],
                model_selections=plan['model_selections'], runtime_model=message.get('runtimeModel'),
                skills=plan['available'], conversation_id=chain.conversation_id, edited_documents=edited_documents,
                turn_references=tuple(TurnReference.model_validate(ref) for ref in message.get('turnReferences', [])),
                earlier_references=tuple(TurnReference.model_validate(ref) for reply in active[:-2]
                    for ref in reply.get('turnReferences', [])))
            async with aclosing(runtimes.stream(run)) as stream:
                async for event in stream:
                    if event['type'] == 'model':
                        reported_model = reported_model or event['model']
                        continue
                    if event['type'] == 'delta':
                        text += event['text']
                        inherited = ([source for source in referenced_sources(text, previous_sources)
                                      if source['id'] not in sources]
                                     if previous_sources and '\ue201' in event['text'] else [])
                        if inherited:
                            sources.update({source['id']: source for source in inherited})
                            chain.events.put({'type': 'sources', 'sources': inherited})
                    if event['type'] == 'replace':
                        text = event['text']
                    if event['type'] == 'sources':
                        for source in event['sources']:
                            sources.setdefault(source['id'], source)
                    if event['type'] == 'plan':
                        steps = event['entries']
                    if event['type'] == 'tool':
                        # Measurement is a side ledger: the per-call numbers must
                        # not become part of the tool call the turn persists.
                        agent_timing.note(timing, event)
                        position = positions.get(event['id'])
                        previous = activities[position] if position is not None else None
                        activity = {**{key: item for key, item in event.items()
                                       if key not in {'type', 'timing'}},
                                    'textOffset': previous['textOffset'] if previous else len(text)}
                        if position is None:
                            positions[event['id']] = len(activities)
                            activities.append(activity)
                        else:
                            activities[position] = activity
                        event = {'type': 'tool', **activity}
                    chain.events.put(event)
        except asyncio.CancelledError:
            status = 'stopped'
            raise
        except Exception as failure:
            # Persist partial output even when an integration fails unexpectedly.
            status = 'interrupted'
            error_code = failure.code if isinstance(failure, ProjectError) else 'operation_rejected'
            if isinstance(failure, ProjectError):
                error = localized_error_for_language(
                    plan.get('accept_language'), chinese=str(failure),
                    status=failure.status, code=failure.code)
            else:
                error = localized_error_for_language(
                    plan.get('accept_language'),
                    chinese='Agent 执行失败，请检查后端日志。',
                    status=500, code='operation_rejected')
            logger.exception(f'agent.turn.failed project_id={project_id} turn_id={turn_id}')
        finally:
            for activity in activities:
                if activity['status'] == 'running':
                    activity['status'] = 'interrupted'
            try:
                saved = await asyncio.to_thread(conversations.update, project_id, finish={
                    'id': str(uuid5(turn_id, 'assistant')), 'role': 'assistant', 'text': text, 'status': status,
                    'model': plan['model'], 'modelIsCliDefault': plan.get('model_is_cli_default', False),
                    **({'reportedModel': reported_model}
                       if reported_model and plan.get('model_is_cli_default') else {}),
                    'runtime': message['runtime'], 'thinking': plan['thinking'], 'tools': activities,
                    'sources': list(sources.values()),
                    **({'plan': steps} if steps is not None else {}),
                    **({'error': error, 'errorCode': error_code} if error else {})},
                    conversation_id=chain.conversation_id,
                    finish_turn_id=turn_id, edited_documents=edited_documents)
            except Exception:
                logger.exception(f'agent.turn.unfinished project_id={project_id} turn_id={turn_id}')
                saved = None
            finally:
                stop_renewal.set()
                pending_renewal = in_flight_renewal
                if renewal is not None:
                    renewal.cancel()
                    with suppress(asyncio.CancelledError):
                        await renewal
                if pending_renewal is not None:
                    with suppress(Exception, asyncio.CancelledError):
                        await pending_renewal
                try:
                    await asyncio.to_thread(agent_timing.write, plan['directory'], turn_id, timing,
                                            round(time.monotonic() - turn_started, 3))
                except Exception:
                    logger.exception(f'agent.turn.timing.failed project_id={project_id} turn_id={turn_id}')
            chain.last = saved
        return saved, error, status

    async def release_session(session: str) -> None:
        try:
            await asyncio.to_thread(projects.local.release_agent_session, session)
        except Exception:
            logger.exception('Could not release Agent project write session')

    async def run_chain(chain: Chain, plan: dict) -> None:
        """Run a turn, then take the next queued message until the queue is empty.

        Dispatching the next message and releasing the project slot happen under
        the admission lock, so a message can never be appended after the queue
        was found empty but before the slot is released: it either runs in this
        chain or it starts a new one.
        """
        project_id = chain.project_id
        turn_id, saved, error, status = chain.turn, None, None, 'complete'
        run_session = plan['run_session']
        stop_dispatch_renewal = threading.Event()
        in_flight_dispatch_renewal: asyncio.Task[bool] | None = None
        try:
            while True:
                saved, error, status = await produce_one(chain, plan)
                turn_id = UUID(plan['message']['id'])
                if status != 'complete' or chain.stopped:
                    break
                next_session = str(uuid4())
                async with admission.setdefault(project_id, asyncio.Lock()):
                    if not chain.stopped and not stop_dispatch_renewal.is_set():
                        in_flight_dispatch_renewal = asyncio.create_task(
                            asyncio.to_thread(
                                projects.renew_agent_turn_lease,
                                project_id,
                                run_session,
                                plan['directory'],
                                still_active=lambda: not chain.stopped and not stop_dispatch_renewal.is_set(),
                            )
                        )
                        try:
                            await asyncio.shield(in_flight_dispatch_renewal)
                        finally:
                            if in_flight_dispatch_renewal.done():
                                in_flight_dispatch_renewal = None
                    dispatched = None if chain.stopped else await asyncio.to_thread(
                        conversations.dispatch, project_id, run_session, next_session)
                    if dispatched is None:
                        # Keep admission closed until the empty chain releases
                        # its lease and synchronously leaves the active slot.
                        await release_session(run_session)
                        run_session = None
                        break
                previous_session, run_session = run_session, next_session
                await release_session(previous_session)
                chain.turn = UUID(dispatched['message']['id'])
                chain.events.put({'type': 'end', 'turnId': str(turn_id), 'nextTurnId': str(chain.turn),
                                  'conversation': dispatched['conversation'], 'error': None})
                plan = await plan_for(project_id, dispatched['message'], chain.session, plan['directory'], None)
                plan['start'] = dispatched['conversation']
                plan['run_session'] = run_session
                saved = None
        except asyncio.CancelledError:
            status, error = 'stopped', None
            raise
        finally:
            stop_dispatch_renewal.set()
            pending_dispatch_renewal = in_flight_dispatch_renewal
            if pending_dispatch_renewal is not None:
                with suppress(Exception, asyncio.CancelledError):
                    await pending_dispatch_renewal
            if run_session is not None:
                await release_session(run_session)
            chain.events.put({'type': 'end', 'turnId': str(turn_id), 'nextTurnId': None,
                              'conversation': saved if saved is not None else chain.last, 'error': error})
            if active.get(project_id) is chain:
                active.pop(project_id, None)

    def launch(project_id: UUID, plan: dict, conversation_id: UUID | None) -> StreamingResponse:
        chain = Chain(id=uuid4(), project_id=project_id, events=RunEvents(), session=plan['session'],
                      turn=UUID(plan['message']['id']), conversation_id=conversation_id)
        active[project_id] = chain
        chain.task = asyncio.create_task(run_chain(chain, plan))
        def release(completed: asyncio.Task) -> None:
            # The chain normally releases the slot itself; this covers a task
            # cancelled before it ever started.
            if active.get(project_id) is chain and completed is chain.task:
                active.pop(project_id, None)
        chain.task.add_done_callback(release)
        # Closing this stream (switching projects, reloading) only detaches the
        # viewer; the run continues and can be attached again.
        return StreamingResponse(chain.events.follow(), media_type='text/event-stream')

    def rejected(turn_id: UUID, failure: ProjectError, accept_language: str | None) -> StreamingResponse:
        """Report a message that cannot be opened as one already closed stream.

        A rejected message never entered the conversation, so the viewer has
        nothing to catch up on: the stream carries the end frame a client
        already knows how to show.
        """
        events = RunEvents()
        events.put({'type': 'end', 'turnId': str(turn_id), 'nextTurnId': None, 'conversation': None,
            'error': localized_error_for_language(accept_language, chinese=str(failure),
                status=failure.status, code=failure.code)})
        return StreamingResponse(events.follow(), media_type='text/event-stream')

    @router.post('/turns/{turn_id}/stop')
    async def stop(project_id: UUID, turn_id: UUID, x_opendirector_session: UUID = Header()):
        session = str(x_opendirector_session)
        await asyncio.to_thread(conversations.path, project_id, session)
        chain = active.get(project_id)
        if chain is not None and turn_id in (chain.turn, chain.id, chain.conversation_id):
            chain.stopped = True
            with CancelScope(shield=True):
                if chain.task is not None and not chain.task.cancelling():
                    chain.task.cancel()
                if chain.task is not None:
                    with suppress(asyncio.CancelledError):
                        await chain.task
            async with admission.setdefault(project_id, asyncio.Lock()):
                await asyncio.to_thread(conversations.cancel_queued, project_id, session)
        return {'ok': True}

    @router.get('/turns/{turn_id}/events')
    async def turn_events(project_id: UUID, turn_id: UUID, after: int = 0):
        await asyncio.to_thread(conversations.path, project_id)
        chain = active.get(project_id)
        if chain is not None and turn_id not in (chain.turn, chain.id):
            # A viewer that lost the stream between two turns remembers the turn
            # it saw last, which is already over while its chain keeps running.
            try:
                settled = await asyncio.to_thread(conversations.conversation_of, project_id, turn_id)
            except ProjectError:
                settled = None
            if settled is None or settled != str(chain.conversation_id):
                chain = None
        if chain is None:
            raise ProjectError('这轮回复已结束，请重新读取对话。', 404)
        return StreamingResponse(chain.events.follow(after), media_type='text/event-stream')

    @router.post('/turns')
    async def turn(project_id: UUID, value: Turn, x_opendirector_session: UUID = Header(),
                   accept_language: str | None = Header(default=None, alias='Accept-Language')):
        session = str(x_opendirector_session)
        async with admission.setdefault(project_id, asyncio.Lock()):
            if project_id in active:
                raise ProjectError('当前工程已有回复正在执行。', 409)
            await assert_not_deleting(project_id, value)
            plan = await prepare(project_id, value, session, accept_language)
            run_session = str(uuid4())
            try:
                plan['start'] = await asyncio.to_thread(conversations.update, project_id, session,
                    begin=plan['message'], conversation_id=value.conversationId,
                    before_begin=revalidate(plan), agent_session=run_session)
            except ProjectError as failure:
                # The message points at a thread that is no longer the active one.
                # Clients of this endpoint read that from the stream, so report it
                # where they already look instead of as a bare status code.
                return rejected(UUID(plan['message']['id']), failure, accept_language)
            plan['run_session'] = run_session
            return launch(project_id, plan, UUID(plan['start']['conversationId']))

    @router.post('/messages')
    async def message(project_id: UUID, value: Turn, x_opendirector_session: UUID = Header(),
                      accept_language: str | None = Header(default=None, alias='Accept-Language')):
        """Accept a message while a turn runs and run it when that turn is done.

        A message that arrives while the project is idle starts a turn right
        away, so a client can use one endpoint for both cases and never has to
        guess whether the active turn has finished.
        """
        session = str(x_opendirector_session)
        async with admission.setdefault(project_id, asyncio.Lock()):
            await assert_not_deleting(project_id, value)
            plan = await prepare(project_id, value, session, accept_language)
            chain = active.get(project_id)
            if chain is not None:
                if value.conversationId is not None and chain.conversation_id is not None \
                        and str(value.conversationId) != str(chain.conversation_id):
                    raise ProjectError('当前对话已切换，请重新加载后重试；原对话未覆盖。', 409)
                queued = await asyncio.to_thread(conversations.queue, project_id, session,
                                                 plan['message'], value.conversationId)
                chain.events.put({'type': 'queued', 'message': queued})
                return JSONResponse({'queued': queued, 'chainId': str(chain.id),
                                     'turnId': str(chain.turn)}, status_code=202)
            check = revalidate(plan)
            if check is not None:
                await asyncio.to_thread(check)
            await asyncio.to_thread(conversations.queue, project_id, session, plan['message'], value.conversationId)
            start_session = str(uuid4())
            dispatched = await asyncio.to_thread(conversations.dispatch, project_id, session, start_session)
            if dispatched is None:
                raise ProjectError('这条消息未能开始执行，请重新发送。', 409)
            started = await plan_for(project_id, dispatched['message'], session, plan['directory'], accept_language)
            started['start'] = dispatched['conversation']
            started['run_session'] = start_session
            return launch(project_id, started, UUID(dispatched['conversation']['conversationId']))

    return router
