import base64
import copy
import hashlib
import json
import os
import re
import shutil
import tempfile
from contextlib import ExitStack, nullcontext
from uuid import UUID, uuid4, uuid5

from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.directories import sync_directory
from opendirector.infrastructure.local_projects import (
    append_jsonl,
    child,
    read_json,
    staged_json,
    write_jsonl,
)


DRAFT_KEYS = (
    'draft',
    'draftContent',
    'assets',
    'runtime',
    'runtimeModel',
    'harnessModels',
    'thinking',
    'builtinModelThinking',
    'modelSelections',
    'automaticImageSelection',
    'skills',
)
DRAFT_DEFAULTS = {
    'draft': '',
    'draftContent': None,
    'assets': [],
    'runtime': 'default',
    'runtimeModel': None,
    'harnessModels': {},
    'thinking': 'auto',
    'builtinModelThinking': {},
    'modelSelections': {},
    'automaticImageSelection': True,
    'skills': [],
}
STORAGE_KEYS = {'conversationId', 'messages', 'version', 'archivedConversations', '_queueSeq',
                'queueSeq', 'clientId'}
DEFAULT_CLIENT = 'default'
CLIENT_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
HASHED_CLIENT_PATTERN = re.compile(r'^h-[0-9a-f]{32}$')
WINDOWS_RESERVED_NAMES = {'con', 'prn', 'aux', 'nul',
                          *(f'com{index}' for index in range(1, 10)),
                          *(f'lpt{index}' for index in range(1, 10))}


def superseded_turn_ids(messages):
    return {str(message['revisionOf']) for message in messages if message.get('revisionOf')}


def reused_ids(value):
    return [str(item) for item in (value.get('reusedCreateIds') or [])]


def conversation_title(value):
    custom = (value.get('title') or '').strip()
    if custom:
        return custom
    return next((message.get('text', '').strip().split('\n')[0][:48] or None
                 for message in value.get('messages', []) if message.get('role') == 'user'),
                (value.get('draft') or '').strip().split('\n')[0][:48] or None)


def conversation_summary(value):
    return {'id': value['conversationId'],
            'title': conversation_title(value),
            'titleCustom': bool((value.get('title') or '').strip()),
            'messageCount': len(value.get('messages', [])),
            'hasDraft': bool((value.get('draft') or '').strip() or value.get('assets') or value.get('skills'))}


def _first_user_title(messages):
    return next((message.get('text', '').strip().split('\n')[0][:48] or None
                 for message in messages if message.get('role') == 'user'), None)


def _draft_fields(value):
    fields = copy.deepcopy(DRAFT_DEFAULTS)
    for key in DRAFT_KEYS:
        if key in value:
            fields[key] = copy.deepcopy(value[key])
    return fields


def _has_draft(fields):
    return bool((fields.get('draft') or '').strip() or fields.get('assets') or fields.get('skills'))


def _client_key(client_id):
    value = str(client_id or '').strip() or DEFAULT_CLIENT
    if (CLIENT_PATTERN.fullmatch(value) and value == value.lower()
            and not value.endswith('.')
            and not HASHED_CLIENT_PATTERN.fullmatch(value)
            and value.split('.', 1)[0] not in WINDOWS_RESERVED_NAMES):
        return value
    return 'h-' + hashlib.sha256(value.encode('utf-8')).hexdigest()[:32]


def _corrupt(message='对话存储已损坏。', code='conversation_storage_corrupt'):
    return ProjectError(message, 409, code=code)


def _invalid_draft():
    return ProjectError('对话草稿格式无效。', 409, code='conversation_corrupt')


def _validate_draft_fields(fields, error=_corrupt):
    for key in DRAFT_KEYS:
        if key not in fields:
            continue
        value = fields[key]
        if key in ('draft', 'runtime', 'thinking'):
            valid = isinstance(value, str)
        elif key == 'draftContent':
            valid = value is None or isinstance(value, list)
        elif key == 'runtimeModel':
            valid = value is None or isinstance(value, str)
        elif key == 'automaticImageSelection':
            valid = isinstance(value, bool)
        elif key in ('assets', 'skills'):
            valid = isinstance(value, list)
        else:
            valid = isinstance(value, dict)
        if not valid:
            raise error()


def _migration_error():
    return ProjectError('旧对话文件无法转换。', 409, code='conversation_migration_failed')


def _validate_messages(messages):
    if not isinstance(messages, list):
        raise _migration_error()
    for message in messages:
        if not isinstance(message, dict):
            raise _migration_error()
        if not isinstance(message.get('id'), str) or not message.get('id'):
            raise _migration_error()
    return messages


def _validate_conversation(value):
    if not isinstance(value, dict):
        raise _migration_error()
    cid = value.get('conversationId')
    if not isinstance(cid, str):
        raise _migration_error()
    try:
        cid = str(UUID(cid))
    except (ValueError, AttributeError, TypeError):
        raise _migration_error() from None
    value['conversationId'] = cid
    messages = value.get('messages', [])
    value['messages'] = _validate_messages(messages)
    if value.get('title') is not None and not isinstance(value.get('title'), str):
        raise _migration_error()
    if 'reusedCreateIds' in value and not isinstance(value.get('reusedCreateIds'), list):
        raise _migration_error()
    _validate_draft_fields(_draft_fields(value), _migration_error)
    return value


def _index_messages(messages):
    positions = {}
    for index, message in enumerate(messages):
        message_id = message.get('id')
        if isinstance(message_id, str):
            positions.setdefault(message_id, index)
    return positions


def _streaming_ids(messages):
    return [str(message.get('id')) for message in messages
            if message.get('role') == 'assistant' and message.get('status') == 'streaming']


def _fold_blocks(blocks):
    messages = []
    summaries = []
    positions = {}
    for block in blocks:
        if not isinstance(block, dict):
            raise _corrupt()
        kind = block.get('type')
        if kind == 'append':
            items = block.get('messages')
            if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
                raise _corrupt()
            for item in items:
                message_id = item.get('id')
                if isinstance(message_id, str):
                    positions.setdefault(message_id, len(messages))
                messages.append(item)
        elif kind == 'patch':
            updates = block.get('updates') or []
            inserts = block.get('inserts') or []
            if not isinstance(updates, list) or not isinstance(inserts, list):
                raise _corrupt()
            for change in updates:
                if not isinstance(change, dict) or not isinstance(change.get('message'), dict):
                    raise _corrupt()
                message_id = change.get('id')
                index = positions.get(message_id) if isinstance(message_id, str) else None
                if index is None:
                    raise _corrupt()
                messages[index] = change['message']
                new_id = change['message'].get('id')
                if new_id != message_id:
                    if positions.get(message_id) == index:
                        del positions[message_id]
                    if isinstance(new_id, str):
                        positions.setdefault(new_id, index)
            for insertion in inserts:
                if not isinstance(insertion, dict) or not isinstance(insertion.get('message'), dict):
                    raise _corrupt()
                message = insertion['message']
                after = insertion.get('after')
                if after is None:
                    messages.append(message)
                else:
                    target = positions.get(after) if isinstance(after, str) else None
                    if target is None:
                        raise _corrupt()
                    messages.insert(target + 1, message)
                    positions = _index_messages(messages)
        elif kind == 'summary':
            summaries.append(block.get('summary'))
        else:
            raise _corrupt()
    return messages, summaries


def _message_patch(old_messages, new_messages):
    if not isinstance(new_messages, list):
        raise ProjectError('对话消息格式无效。', 409, code='conversation_corrupt')
    old_ids = []
    old_by_id = {}
    for message in old_messages:
        if not isinstance(message, dict) or not isinstance(message.get('id'), str):
            raise ProjectError('对话消息格式无效。', 409, code='conversation_corrupt')
        message_id = message['id']
        if message_id in old_by_id:
            raise ProjectError('对话消息标识重复。', 409, code='conversation_corrupt')
        old_ids.append(message_id)
        old_by_id[message_id] = message
    new_ids = []
    for message in new_messages:
        if not isinstance(message, dict) or not isinstance(message.get('id'), str):
            raise ProjectError('对话消息格式无效。', 409, code='conversation_corrupt')
        new_ids.append(message['id'])
    if len(set(new_ids)) != len(new_ids):
        raise ProjectError('对话消息标识重复。', 409, code='conversation_corrupt')
    if not old_ids:
        if not new_messages:
            return None
        return {'v': 1, 'type': 'append', 'messages': copy.deepcopy(new_messages)}
    existing_order = [message_id for message_id in new_ids if message_id in old_by_id]
    if existing_order != old_ids:
        raise ProjectError('对话历史不可重写或删除。', 409, code='conversation_append_only')
    updates = []
    inserts = []
    for index, message in enumerate(new_messages):
        message_id = message['id']
        if message_id in old_by_id:
            if message != old_by_id[message_id]:
                updates.append({'id': message_id, 'message': copy.deepcopy(message)})
        else:
            after = new_messages[index - 1]['id'] if index else None
            if after is None and old_ids:
                raise ProjectError('对话历史不可重写或删除。', 409, code='conversation_append_only')
            inserts.append({'after': after, 'message': copy.deepcopy(message)})
    if not updates and not inserts:
        return None
    block = {'v': 1, 'type': 'patch'}
    if updates:
        block['updates'] = updates
    if inserts:
        block['inserts'] = inserts
    return block


def _active_turn_from_messages(messages):
    streaming = {message.get('id') for message in messages
                 if message.get('role') == 'assistant' and message.get('status') == 'streaming'}
    if not streaming:
        return None
    active = None
    for message in messages:
        if message.get('role') != 'user':
            continue
        message_id = message.get('id')
        try:
            reply_id = str(uuid5(UUID(str(message_id)), 'assistant'))
        except (ValueError, TypeError, AttributeError):
            continue
        if reply_id in streaming:
            active = message_id
    if active is None:
        active = next(iter(streaming))
    return active


class ConversationIndex:
    def __init__(self, directory, project_id, defaults=None, client_id=None):
        runs = child(directory, 'agent-runs')
        self.root = child(runs, 'conversations')
        self.file = child(self.root, 'index.json')
        self.state_file = child(self.root, 'state.json')
        self.summaries_file = child(self.root, 'summaries.json')
        self.migration_file = child(self.root, 'migration.json')
        self.journal_file = child(self.root, 'publication.json')
        self.streams_dir = child(self.root, 'streams')
        self.drafts_dir = child(self.root, 'drafts')
        self.archive_dir = child(self.root, 'archive')
        self.legacy_file = child(runs, 'conversation.json')
        self.project_id = str(project_id)
        self.client_id = str(client_id or DEFAULT_CLIENT).strip() or DEFAULT_CLIENT
        self.defaults = copy.deepcopy(DRAFT_DEFAULTS)
        if defaults:
            for key in DRAFT_KEYS:
                if key in defaults:
                    self.defaults[key] = copy.deepcopy(defaults[key])
        self.initial = {}
        self.data = None
        self._meta = {}
        self._state = {}
        self._disk_messages = {}
        self._summary_blocks = {}
        self._initialized = False
        if self.journal_file.exists():
            self._recover_publication()
        if self.state_file.exists():
            if self.migration_file.exists():
                try:
                    self.migration_file.unlink()
                    sync_directory(self.root)
                except OSError:
                    pass
            self._load()
        elif self.migration_file.exists():
            if not (self.file.exists() or self.legacy_file.exists()):
                raise _migration_error()
            try:
                self._discard_v3_artifacts()
                self.migration_file.unlink(missing_ok=True)
                sync_directory(self.root)
            except OSError:
                raise _migration_error() from None
            if self.file.exists():
                self._migrate_v2()
            else:
                self._migrate_v1()
        elif self._has_v3_artifacts():
            raise _corrupt()
        elif self.file.exists():
            self._migrate_v2()
        elif self.legacy_file.exists():
            self._migrate_v1()
        else:
            self._blank()

    def _has_v3_artifacts(self):
        if self.summaries_file.exists():
            return True
        for folder in (self.streams_dir, self.drafts_dir, self.archive_dir):
            try:
                if folder.exists() and any(folder.iterdir()):
                    return True
            except OSError:
                return True
        return False

    def _discard_v3_artifacts(self):
        for folder in (self.streams_dir, self.drafts_dir, self.archive_dir):
            if folder.exists():
                shutil.rmtree(folder)
        for path in (self.summaries_file, self.state_file):
            path.unlink(missing_ok=True)
        self._cleanup_temps(self.root)

    def _blank(self):
        cid = str(uuid5(UUID(self.project_id), 'assistant'))
        self.data = dict(version=3, activeId=cid, items={}, aliases={}, turnId={}, deletingIds=[])
        self._meta = {cid: self._empty_meta()}
        self._state = {'activeTurn': None, 'queues': {}}
        self._disk_messages = {cid: []}
        self._summary_blocks = {cid: []}
        self.data['items'][cid] = self._stored_item(cid)

    @staticmethod
    def _empty_meta():
        return {'title': None, 'revision': 0, 'reusedCreateIds': [], 'derivedTitle': None,
                'fields': {}, 'messageCount': 0, 'streaming': []}

    def _stored_item(self, cid):
        meta = self._meta.get(cid) or self._empty_meta()
        draft = self._read_draft(cid, DEFAULT_CLIENT)
        return {'id': cid,
                'title': meta.get('title') or meta.get('derivedTitle'),
                'titleCustom': bool(meta.get('title')),
                'messageCount': meta.get('messageCount', 0),
                'hasDraft': _has_draft(draft)}

    def _stream_path(self, cid):
        return child(self.streams_dir, f'{UUID(cid)}.jsonl')

    def _draft_dir(self, cid):
        return child(self.drafts_dir, str(UUID(cid)))

    def _draft_path(self, cid, client_id=None):
        return child(self._draft_dir(cid), f'{_client_key(client_id or self.client_id)}.json')

    def _archive_dir(self, cid):
        return child(self.archive_dir, str(UUID(cid)))

    def _read_stream_file(self, path):
        if not path.exists():
            return [], []
        try:
            raw = path.read_bytes()
        except OSError:
            raise _corrupt() from None
        lines = raw.split(b'\n')
        complete = lines[:-1]
        blocks = []
        for line in complete:
            if not line:
                continue
            try:
                blocks.append(json.loads(line.decode('utf-8')))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise _corrupt() from None
        return _fold_blocks(blocks)

    def _read_state_file(self, path):
        try:
            data = read_json(path)
        except (OSError, ValueError, ProjectError):
            raise _corrupt() from None
        if not isinstance(data, dict) or data.get('version') != 3:
            raise _corrupt()
        return data

    def _load(self):
        state = self._read_state_file(self.state_file)
        if not self.summaries_file.exists():
            raise _corrupt()
        try:
            summaries = read_json(self.summaries_file)
        except (OSError, ValueError, ProjectError):
            raise _corrupt() from None
        if not isinstance(summaries, dict) or summaries.get('version') != 3:
            raise _corrupt()
        items = summaries.get('items')
        meta = summaries.get('meta')
        aliases = summaries.get('aliases')
        turns = summaries.get('turnId')
        deleting = state.get('deletingIds')
        if not isinstance(items, dict) or not isinstance(meta, dict):
            raise _corrupt()
        if not isinstance(aliases, dict) or not isinstance(turns, dict):
            raise _corrupt()
        if not all(isinstance(key, str) and isinstance(value, str) for key, value in aliases.items()):
            raise _corrupt()
        if not all(isinstance(key, str) and isinstance(value, str) for key, value in turns.items()):
            raise _corrupt()
        if not isinstance(deleting, list) or not all(isinstance(item, str) for item in deleting):
            raise _corrupt()
        active_turn = state.get('activeTurn')
        if active_turn is not None and not isinstance(active_turn, str):
            raise _corrupt()
        queues = state.get('queues') or {}
        if not isinstance(queues, dict):
            raise _corrupt()
        order = {}
        stored_items = {}
        clean_meta = {}
        for cid in items:
            try:
                normalized = str(UUID(str(cid)))
            except (ValueError, TypeError, AttributeError):
                raise _corrupt() from None
            if normalized != cid:
                raise _corrupt()
            entry = meta.get(cid) or {}
            if not isinstance(entry, dict):
                raise _corrupt()
            stored = items.get(cid) or {}
            if not isinstance(stored, dict):
                raise _corrupt()
            if not self._stream_path(cid).exists():
                if self._archive_dir(cid).exists():
                    continue
                raise _corrupt()
            fields = entry.get('fields') or {}
            if not isinstance(fields, dict):
                raise _corrupt()
            streaming = entry.get('streaming', stored.get('streaming', None))
            if streaming is not None and (not isinstance(streaming, list)
                                          or not all(isinstance(item, str) for item in streaming)):
                raise _corrupt()
            clean = {'title': entry.get('title') if isinstance(entry.get('title'), str) else None,
                     'revision': entry.get('revision', stored.get('revision', 0)) or 0,
                     'reusedCreateIds': [str(item) for item in (entry.get('reusedCreateIds') or [])],
                     'derivedTitle': entry.get('derivedTitle'),
                     'fields': fields,
                     'messageCount': entry.get('messageCount', stored.get('messageCount', 0)) or 0,
                     'streaming': list(streaming) if streaming is not None else None}
            if not isinstance(clean['revision'], int) or isinstance(clean['revision'], bool):
                clean['revision'] = 0
            if not isinstance(clean['messageCount'], int) or isinstance(clean['messageCount'], bool):
                clean['messageCount'] = 0
            if clean['derivedTitle'] is None and stored.get('title') and not stored.get('titleCustom'):
                clean['derivedTitle'] = stored.get('title')
            clean_meta[cid] = clean
            stored_items[cid] = {
                'id': cid,
                'title': clean['title'] or clean['derivedTitle'],
                'titleCustom': bool(clean['title']),
                'messageCount': clean['messageCount'],
                'hasDraft': bool(stored.get('hasDraft')),
            }
            order[cid] = None
        active = state.get('activeId')
        if not isinstance(active, str) or active not in order:
            raise _corrupt()
        self._meta = clean_meta
        clean_queues = {}
        for key, value in queues.items():
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise _corrupt()
            clean_queues[str(key)] = value
        self._state = {'activeTurn': active_turn, 'queues': clean_queues}
        self.data = {'version': 3, 'activeId': active, 'items': stored_items,
                     'aliases': {str(k): str(v) for k, v in aliases.items()},
                     'turnId': {str(k): str(v) for k, v in turns.items()},
                     'deletingIds': [str(item) for item in deleting]}
        self._initialized = True

    def _migrate_v1(self):
        try:
            value = read_json(self.legacy_file)
        except (OSError, ValueError, ProjectError):
            raise _migration_error() from None
        if not isinstance(value, dict) or value.get('version', 1) != 1:
            raise _migration_error()
        value = dict(value)
        archived = value.pop('archivedConversations', [])
        if archived is None:
            archived = []
        if not isinstance(archived, list):
            raise _migration_error()
        value.setdefault('conversationId', str(uuid5(UUID(self.project_id), 'assistant')))
        entries = []
        seen = set()
        for raw in [value, *archived]:
            item = _validate_conversation(dict(raw) if isinstance(raw, dict) else raw)
            cid = item['conversationId']
            if cid in seen:
                raise _migration_error()
            seen.add(cid)
            entries.append(item)
        queues = {}
        root = entries[0]
        for key in ('queueSeq', '_queueSeq'):
            if isinstance(root.get(key), int) and not isinstance(root.get(key), bool):
                queues[root['conversationId']] = max(0, root[key])
        self._publish_migration(entries, entries[0]['conversationId'], {}, {}, [], queues)

    def _migrate_v2(self):
        try:
            index_data = read_json(self.file)
        except (OSError, ValueError, ProjectError):
            raise _migration_error() from None
        if not isinstance(index_data, dict) or index_data.get('version') != 2:
            raise _migration_error()
        items = index_data.get('items')
        if not isinstance(items, dict):
            raise _migration_error()
        aliases = index_data.get('aliases')
        turns = index_data.get('turnId')
        deleting = index_data.get('deletingIds')
        if aliases is not None and not isinstance(aliases, dict):
            raise _migration_error()
        if turns is not None and not isinstance(turns, dict):
            raise _migration_error()
        if deleting is not None and not isinstance(deleting, list):
            raise _migration_error()
        entries = []
        seen = set()
        queues = {}
        for raw_cid in items:
            try:
                cid = str(UUID(str(raw_cid)))
            except (ValueError, TypeError, AttributeError):
                raise _migration_error() from None
            if cid != raw_cid:
                raise _migration_error()
            path = child(self.root, f'{cid}.json')
            if not path.exists():
                raise _migration_error()
            try:
                value = read_json(path)
            except (OSError, ValueError, ProjectError):
                raise _migration_error() from None
            item = _validate_conversation(dict(value) if isinstance(value, dict) else value)
            if item['conversationId'] != cid or cid in seen:
                raise _migration_error()
            seen.add(cid)
            entries.append(item)
            for key in ('queueSeq', '_queueSeq'):
                if isinstance(item.get(key), int) and not isinstance(item.get(key), bool):
                    queues[cid] = max(0, item[key])
        active = index_data.get('activeId')
        if not isinstance(active, str) or active not in seen:
            raise _migration_error()
        self._publish_migration(entries, active,
                                {str(k): str(v) for k, v in (aliases or {}).items()},
                                {str(k): str(v) for k, v in (turns or {}).items()},
                                [str(item) for item in (deleting or [])], queues)

    def _publish_migration(self, entries, active, aliases, turns, deleting, queues):
        ids = [value['conversationId'] for value in entries]
        if len(set(ids)) != len(ids) or active not in ids:
            raise _migration_error()
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with staged_json(self.migration_file, {'version': 1}) as publish:
                publish()
            sync_directory(self.root)
            self.streams_dir.mkdir(parents=True, exist_ok=True)
            self.drafts_dir.mkdir(parents=True, exist_ok=True)
            self.archive_dir.mkdir(parents=True, exist_ok=True)
            meta = {}
            order = {}
            normalized_aliases = dict(aliases)
            normalized_turns = dict(turns)
            disk_messages = {}
            summary_blocks = {}
            for value in entries:
                cid = value['conversationId']
                messages = value['messages']
                blocks = [{'v': 1, 'type': 'append', 'messages': messages}] if messages else []
                write_jsonl(self._stream_path(cid), blocks)
                disk_messages[cid] = messages
                summary_blocks[cid] = []
                custom = (value.get('title') or '').strip() or None
                revision = value.get('revision', 0)
                if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
                    revision = 0
                reused = reused_ids(value)
                fields = {key: copy.deepcopy(item) for key, item in value.items()
                          if key not in STORAGE_KEYS and key not in DRAFT_KEYS
                          and key not in {'title', 'revision', 'reusedCreateIds', 'queueSeq'}
                          and not key.startswith('_')}
                meta[cid] = {'title': custom, 'revision': revision, 'reusedCreateIds': reused,
                             'derivedTitle': _first_user_title(messages), 'fields': fields,
                             'messageCount': len(messages), 'streaming': _streaming_ids(messages)}
                for alias in reused:
                    normalized_aliases[alias] = cid
                for message in messages:
                    message_id = message.get('id')
                    if message_id:
                        normalized_turns[message_id] = cid
                order[cid] = None
                draft = _draft_fields(value)
                if draft != self.defaults:
                    directory = self._draft_dir(cid)
                    directory.mkdir(parents=True, exist_ok=True)
                    with staged_json(self._draft_path(cid, DEFAULT_CLIENT),
                                     {'version': 1, 'clientId': DEFAULT_CLIENT, **draft}) as publish:
                        publish()
                    sync_directory(directory)
            sync_directory(self.streams_dir)
            sync_directory(self.drafts_dir)
            active_cid = str(UUID(str(active)))
            self._meta = meta
            self._state = {'activeTurn': _active_turn_from_messages(disk_messages.get(active_cid, [])),
                           'queues': dict(queues)}
            self.data = {'version': 3, 'activeId': active_cid, 'items': order,
                         'aliases': normalized_aliases, 'turnId': normalized_turns,
                         'deletingIds': [item for item in deleting if item not in order]}
            self._disk_messages = disk_messages
            self._summary_blocks = summary_blocks
            for cid in order:
                self.data['items'][cid] = self._stored_item(cid)
            summaries = {'version': 3, 'items': copy.deepcopy(self.data['items']),
                         'meta': self._meta, 'aliases': self.data['aliases'], 'turnId': self.data['turnId']}
            state = {'version': 3, 'activeId': active_cid, 'activeTurn': self._state['activeTurn'],
                     'queues': self._state['queues'], 'deletingIds': self.data['deletingIds']}
            for path, payload in ((self.summaries_file, summaries), (self.state_file, state)):
                with staged_json(path, payload) as publish:
                    publish()
                sync_directory(self.root)
            self.migration_file.unlink(missing_ok=True)
            sync_directory(self.root)
        except Exception:
            try:
                self._discard_v3_artifacts()
                self.migration_file.unlink(missing_ok=True)
                sync_directory(self.root)
            except OSError:
                pass
            raise _migration_error() from None
        self._initialized = True

    @property
    def active(self):
        return self.data['activeId']

    def resolve(self, requested):
        cid = self.active if requested is None else str(requested)
        return self.data['aliases'].get(cid, cid)

    def _messages(self, cid):
        if cid in self._disk_messages:
            return self._disk_messages[cid]
        messages, summaries = self._read_stream_file(self._stream_path(cid))
        self._disk_messages[cid] = messages
        self._summary_blocks[cid] = summaries
        return messages

    def _read_draft(self, cid, client_id=None):
        fields = copy.deepcopy(self.defaults)
        path = self._draft_path(cid, client_id or self.client_id)
        if not path.exists():
            fallback = self._draft_path(cid, DEFAULT_CLIENT)
            if fallback != path and fallback.exists():
                path = fallback
        if path.exists():
            try:
                data = read_json(path)
            except (OSError, ValueError, ProjectError):
                raise _corrupt() from None
            if not isinstance(data, dict):
                raise _corrupt()
            for key in DRAFT_KEYS:
                if key in data:
                    fields[key] = copy.deepcopy(data[key])
            _validate_draft_fields(fields)
        return fields

    def get(self, requested=None, client_id=None):
        cid = self.resolve(requested)
        if cid in self.data['deletingIds'] or cid not in self.data['items']:
            raise ProjectError('对话不存在。', 404)
        messages = self._messages(cid)
        meta = self._meta.get(cid) or self._empty_meta()
        value = copy.deepcopy(meta.get('fields') or {})
        if meta.get('title'):
            value['title'] = meta['title']
        if meta.get('revision'):
            value['revision'] = meta['revision']
        if meta.get('reusedCreateIds'):
            value['reusedCreateIds'] = list(meta['reusedCreateIds'])
        value['conversationId'] = cid
        value.update(self._read_draft(cid, client_id))
        value['messages'] = copy.deepcopy(messages)
        value['_queueSeq'] = int(self._state.get('queues', {}).get(cid, 0))
        return value

    def superseded_turns(self, cid: str) -> set[str]:
        if cid not in self.data['items']:
            return set()
        return superseded_turn_ids(self.get(cid)['messages'])

    def listing(self, client_id=None):
        items = []
        for cid in self.data['items']:
            meta = self._meta.get(cid) or self._empty_meta()
            draft = self._read_draft(cid, client_id)
            custom = meta.get('title')
            title = custom or meta.get('derivedTitle')
            if not title:
                title = (draft.get('draft') or '').strip().split('\n')[0][:48] or None
            items.append({'id': cid, 'title': title, 'titleCustom': bool(custom),
                          'messageCount': meta.get('messageCount', 0),
                          'hasDraft': _has_draft(draft)})
        return {'activeId': self.active, 'items': items}

    def _relative_path(self, path):
        try:
            relative = path.relative_to(self.root)
        except ValueError:
            raise _corrupt() from None
        if not relative.parts:
            raise _corrupt()
        return relative.as_posix()

    def _resolve_relative_path(self, value):
        if not isinstance(value, str) or not value or '\\' in value or value.startswith('/'):
            raise _corrupt()
        parts = value.split('/')
        if any(part in ('', '.', '..') for part in parts):
            raise _corrupt()
        return self.root.joinpath(*parts)

    def _stream_token(self, path):
        existed = path.exists()
        before = 0
        if existed:
            raw = path.read_bytes()
            if raw and not raw.endswith(b'\n'):
                boundary = raw.rfind(b'\n')
                before = boundary + 1 if boundary >= 0 else 0
            else:
                before = len(raw)
        return path, existed, before

    def _append_stream(self, path, block, token=None):
        token = token or self._stream_token(path)
        path, existed, before = token
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if existed and path.stat().st_size > before:
                with path.open('r+b') as stream:
                    stream.truncate(before)
                    stream.flush()
                    os.fsync(stream.fileno())
            append_jsonl(path, block)
        except BaseException:
            self._rollback_stream(token)
            raise
        return token

    @staticmethod
    def _rollback_stream(token, strict=False):
        if not token:
            return
        path, existed, before = token
        try:
            if not existed:
                path.unlink(missing_ok=True)
            else:
                with path.open('r+b') as stream:
                    stream.truncate(before)
                    stream.flush()
                    os.fsync(stream.fileno())
        except OSError:
            if strict:
                raise

    @staticmethod
    def _restore_files(snapshots, strict=False):
        for path, content in snapshots.items():
            try:
                if content is None:
                    path.unlink(missing_ok=True)
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                fd, temporary = tempfile.mkstemp(prefix='.opendirector-', suffix='.tmp', dir=str(path.parent))
                try:
                    with os.fdopen(fd, 'wb') as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, path)
                finally:
                    if os.path.exists(temporary):
                        os.unlink(temporary)
            except OSError:
                if strict:
                    raise

    def _archive_plan(self, cid):
        source_stream = self._stream_path(cid)
        source_drafts = self._draft_dir(cid)
        target_dir = self._archive_dir(cid)
        target_stream = child(target_dir, 'stream.jsonl')
        target_drafts = child(target_dir, 'drafts')
        moves = []
        created = []
        backups = []
        if source_stream.exists():
            if target_stream.exists():
                backups.append((target_stream, child(target_dir, f'.backup-{uuid4().hex}')))
            moves.append((source_stream, target_stream))
        elif not target_stream.exists():
            created.append(target_stream)
        if source_drafts.exists():
            if target_drafts.exists():
                backups.append((target_drafts, child(target_dir, f'.backup-{uuid4().hex}')))
            moves.append((source_drafts, target_drafts))
        return {'target_dir': target_dir, 'moves': moves, 'created': created, 'backups': backups}

    @staticmethod
    def _apply_archive(plan):
        target_dir = plan['target_dir']
        target_dir.mkdir(parents=True, exist_ok=True)
        for target, backup in plan['backups']:
            if target.exists():
                os.replace(target, backup)
        for source, target in plan['moves']:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, target)
        for target in plan['created']:
            if not target.exists():
                write_jsonl(target, [])

    @staticmethod
    def _cleanup_temps(directory):
        try:
            entries = list(directory.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith('.opendirector-') and entry.name.endswith('.tmp'):
                try:
                    entry.unlink()
                except OSError:
                    continue

    @staticmethod
    def _undo_archive(plan, strict=False):
        target_dir = plan['target_dir']
        backup_for = {target: backup for target, backup in plan['backups']}
        try:
            for target in plan['created']:
                target.unlink(missing_ok=True)
            for source, target in reversed(plan['moves']):
                backup = backup_for.get(target)
                if target.exists():
                    if source.exists():
                        if backup is None or not backup.exists():
                            continue
                        raise OSError('archive restore conflict')
                    source.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(target, source)
                elif not source.exists():
                    raise FileNotFoundError(str(source))
            for target, backup in reversed(plan['backups']):
                if backup.exists():
                    if target.exists():
                        if target.is_dir() and not target.is_symlink():
                            shutil.rmtree(target)
                        else:
                            target.unlink()
                    os.replace(backup, target)
            ConversationIndex._cleanup_temps(target_dir)
            try:
                target_dir.rmdir()
            except OSError:
                pass
        except OSError:
            if strict:
                raise

    def _serialize_archive(self, plan):
        return {
            'targetDir': self._relative_path(plan['target_dir']),
            'moves': [{'source': self._relative_path(source), 'target': self._relative_path(target)}
                      for source, target in plan['moves']],
            'created': [self._relative_path(target) for target in plan['created']],
            'backups': [{'path': self._relative_path(target), 'backup': self._relative_path(backup)}
                        for target, backup in plan['backups']],
        }

    def _deserialize_archive(self, value):
        if not isinstance(value, dict):
            raise _corrupt()
        target_dir = self._resolve_relative_path(value.get('targetDir'))
        moves = value.get('moves')
        created = value.get('created')
        backups = value.get('backups')
        if not isinstance(moves, list) or not isinstance(created, list) or not isinstance(backups, list):
            raise _corrupt()
        normalized_moves = []
        for item in moves:
            if not isinstance(item, dict):
                raise _corrupt()
            normalized_moves.append((self._resolve_relative_path(item.get('source')),
                                     self._resolve_relative_path(item.get('target'))))
        normalized_created = [self._resolve_relative_path(item) for item in created]
        normalized_backups = []
        for item in backups:
            if not isinstance(item, dict):
                raise _corrupt()
            normalized_backups.append((self._resolve_relative_path(item.get('path')),
                                       self._resolve_relative_path(item.get('backup'))))
        return {'target_dir': target_dir, 'moves': normalized_moves,
                'created': normalized_created, 'backups': normalized_backups}

    def _publication_journal(self, snapshots, stream_token, archive_plan):
        encoded = {}
        for path, content in snapshots.items():
            relative = self._relative_path(path)
            if content is None:
                encoded[relative] = None
            else:
                encoded[relative] = base64.b64encode(content).decode('ascii')
        stream = None
        if stream_token:
            path, existed, before = stream_token
            stream = {'path': self._relative_path(path), 'existed': existed, 'before': before}
        archive = self._serialize_archive(archive_plan) if archive_plan is not None else None
        return {'version': 1, 'snapshots': encoded, 'stream': stream, 'archive': archive}

    def _undo_publication(self, data):
        if not isinstance(data, dict) or data.get('version') != 1:
            raise _corrupt()
        encoded = data.get('snapshots')
        if not isinstance(encoded, dict):
            raise _corrupt()
        snapshots = {}
        for relative, content in encoded.items():
            path = self._resolve_relative_path(relative)
            if content is None:
                snapshots[path] = None
            elif isinstance(content, str):
                try:
                    snapshots[path] = base64.b64decode(content.encode('ascii'), validate=True)
                except (ValueError, UnicodeEncodeError):
                    raise _corrupt() from None
            else:
                raise _corrupt()
        stream = data.get('stream')
        stream_token = None
        if stream is not None:
            if not isinstance(stream, dict):
                raise _corrupt()
            existed = stream.get('existed')
            before = stream.get('before')
            if (not isinstance(existed, bool) or not isinstance(before, int)
                    or isinstance(before, bool) or before < 0):
                raise _corrupt()
            stream_token = (self._resolve_relative_path(stream.get('path')), existed, before)
        archive = data.get('archive')
        archive_plan = self._deserialize_archive(archive) if archive is not None else None
        touched = {self.root}
        for path in snapshots:
            touched.add(path.parent)
        if stream_token is not None:
            touched.add(stream_token[0].parent)
        cleanup = set(touched)
        if archive_plan is not None:
            touched.add(archive_plan['target_dir'].parent)
            cleanup.add(archive_plan['target_dir'])
            for source, target in archive_plan['moves']:
                touched.add(source.parent)
                touched.add(target.parent)
            for target, backup in archive_plan['backups']:
                touched.add(target.parent)
        try:
            for directory in cleanup:
                self._cleanup_temps(directory)
            if archive_plan is not None:
                self._undo_archive(archive_plan, strict=True)
            if stream_token is not None:
                self._rollback_stream(stream_token, strict=True)
            self._restore_files(snapshots, strict=True)
            for path in snapshots:
                if self.drafts_dir in path.parents:
                    try:
                        path.parent.rmdir()
                    except OSError:
                        pass
            for directory in touched:
                if directory.exists():
                    sync_directory(directory)
        except OSError:
            raise _corrupt() from None

    def _recover_publication(self):
        try:
            data = read_json(self.journal_file)
        except (OSError, ValueError, ProjectError):
            raise _corrupt() from None
        self._undo_publication(data)
        try:
            self.journal_file.unlink(missing_ok=True)
            sync_directory(self.root)
        except OSError:
            raise _corrupt() from None

    def save(self, value=None, *, activate=False, remove=None, publish_guard=None,
             establish_draft=True):
        self.root.mkdir(parents=True, exist_ok=True)
        cid = value['conversationId'] if value else None
        if cid is not None:
            try:
                cid = str(UUID(str(cid)))
            except (ValueError, TypeError, AttributeError):
                raise ProjectError('对话不存在。', 404) from None
            value = {**value, 'conversationId': cid}
        remove_cid = str(UUID(str(remove))) if remove else None
        if cid is not None and cid in self.data['deletingIds']:
            raise ProjectError('对话不存在。', 404)
        order = list(self.data['items'])
        new_meta = copy.deepcopy(self._meta)
        new_aliases = dict(self.data['aliases'])
        new_turns = dict(self.data['turnId'])
        new_deleting = list(self.data['deletingIds'])
        new_queues = copy.deepcopy(self._state.get('queues', {}))
        new_active = self.active
        summaries_changed = not self._initialized
        meta_changed = summaries_changed
        state_changed = not self._initialized
        stream_patch = None
        new_messages = None
        draft_fields = None
        draft_changed = False
        ensure_stream = False
        if value is not None:
            existed = cid in self.data['items']
            old_messages = self._messages(cid) if existed else []
            new_messages = value.get('messages', [])
            if not isinstance(new_messages, list):
                raise ProjectError('对话消息格式无效。', 409, code='conversation_corrupt')
            if existed and old_messages == new_messages:
                stream_patch = None
            else:
                stream_patch = _message_patch(old_messages, new_messages)
            old_draft = self._read_draft(cid, self.client_id) if existed else copy.deepcopy(self.defaults)
            draft_fields = _draft_fields(value)
            _validate_draft_fields(draft_fields, _invalid_draft)
            own_draft_path = self._draft_path(cid, self.client_id)
            draft_changed = (draft_fields != old_draft
                             or (establish_draft
                                 and own_draft_path != self._draft_path(cid, DEFAULT_CLIENT)
                                 and not own_draft_path.exists()))
            old_meta = new_meta.get(cid) or self._empty_meta()
            custom = (value.get('title') or '').strip() or None
            revision = value.get('revision', old_meta.get('revision', 0))
            if not isinstance(revision, int) or isinstance(revision, bool) or revision < 0:
                revision = old_meta.get('revision', 0)
            reused = reused_ids(value)
            fields = {key: copy.deepcopy(item) for key, item in value.items()
                      if key not in STORAGE_KEYS and key not in DRAFT_KEYS
                      and key not in {'title', 'revision', 'reusedCreateIds'}
                      and not key.startswith('_')}
            meta = {'title': custom, 'revision': revision, 'reusedCreateIds': reused,
                    'derivedTitle': _first_user_title(new_messages), 'fields': fields,
                    'messageCount': len(new_messages),
                    'streaming': _streaming_ids(new_messages)}
            if not existed or cid not in order:
                order.append(cid)
                meta_changed = True
                state_changed = True
            if meta != old_meta:
                new_meta[cid] = meta
                meta_changed = True
                summaries_changed = True
            for alias in reused:
                if new_aliases.get(alias) != cid:
                    new_aliases[alias] = cid
                    summaries_changed = True
            for message in new_messages:
                message_id = message.get('id') if isinstance(message, dict) else None
                if isinstance(message_id, str) and message_id:
                    if new_turns.get(message_id) != cid:
                        new_turns[message_id] = cid
                        summaries_changed = True
                if isinstance(message, dict) and message.get('segmentKind') in ('continuation', 'execution'):
                    segment_turn = message.get('turnId')
                    if isinstance(segment_turn, str) and segment_turn and new_turns.get(segment_turn) != cid:
                        new_turns[segment_turn] = cid
                        summaries_changed = True
            queue_seq = value.get('_queueSeq')
            if isinstance(queue_seq, int) and not isinstance(queue_seq, bool):
                if queue_seq != new_queues.get(cid, 0):
                    new_queues[cid] = queue_seq
                    state_changed = True
            if stream_patch is None and not self._stream_path(cid).exists():
                ensure_stream = True
        if activate:
            if cid not in order:
                raise ProjectError('对话不存在。', 404)
            if order and order[0] != cid:
                order.remove(cid)
                order.insert(0, cid)
                summaries_changed = True
            if new_active != cid:
                new_active = cid
                state_changed = True
        archive_moves = None
        if remove_cid:
            if remove_cid not in order:
                raise ProjectError('对话不存在。', 404)
            order.remove(remove_cid)
            new_meta.pop(remove_cid, None)
            for alias, owner in list(new_aliases.items()):
                if owner == remove_cid:
                    del new_aliases[alias]
                    if alias not in new_deleting:
                        new_deleting.append(alias)
                    summaries_changed = True
            for message_id, owner in list(new_turns.items()):
                if owner == remove_cid:
                    del new_turns[message_id]
                    summaries_changed = True
            if remove_cid not in new_deleting:
                new_deleting.append(remove_cid)
            new_queues.pop(remove_cid, None)
            if new_active == remove_cid:
                replacement = cid if cid in order else (order[0] if order else None)
                if replacement is None:
                    raise ProjectError('对话不存在。', 404)
                new_active = replacement
                order.remove(replacement)
                order.insert(0, replacement)
            summaries_changed = True
            state_changed = True
        if new_active not in order:
            new_active = order[0]
            state_changed = True
        if new_messages is not None and cid is not None and new_active == cid:
            active_turn = _active_turn_from_messages(new_messages)
            if self._state.get('activeTurn') != active_turn:
                state_changed = True
        else:
            source_cid = new_active
            if source_cid == cid and new_messages is not None:
                source_messages = new_messages
            elif source_cid in self.data['items']:
                source_messages = self._messages(source_cid)
            else:
                source_messages = []
            active_turn = _active_turn_from_messages(source_messages)
            if self._state.get('activeTurn') != active_turn:
                state_changed = True
        if new_deleting != self.data['deletingIds'] or new_queues != self._state.get('queues', {}):
            state_changed = True
        if new_meta != self._meta:
            summaries_changed = True
        new_items = {}
        for key in order:
            if key == cid and new_meta.get(key):
                meta = new_meta[key]
                draft = draft_fields if draft_changed else self._read_draft(key, DEFAULT_CLIENT)
                new_items[key] = {'id': key, 'title': meta.get('title') or meta.get('derivedTitle'),
                                  'titleCustom': bool(meta.get('title')),
                                  'messageCount': meta.get('messageCount', 0),
                                  'hasDraft': _has_draft(draft)}
            else:
                stored_item = self.data['items'].get(key)
                new_items[key] = dict(stored_item) if stored_item else self._stored_item(key)
        summaries = {'version': 3, 'items': new_items, 'meta': new_meta,
                     'aliases': new_aliases, 'turnId': new_turns}
        state = {'version': 3, 'activeId': new_active, 'activeTurn': active_turn,
                 'queues': new_queues, 'deletingIds': new_deleting}
        for directory in (self.root, self.streams_dir, self.drafts_dir, self.archive_dir):
            directory.mkdir(parents=True, exist_ok=True)
        if draft_changed and cid is not None:
            self._draft_dir(cid).mkdir(parents=True, exist_ok=True)
        changed_files = []
        if draft_changed and cid is not None:
            changed_files.append(self._draft_path(cid, self.client_id))
        if summaries_changed:
            changed_files.append(self.summaries_file)
        if state_changed:
            changed_files.append(self.state_file)
        journal_needed = (stream_patch is not None or ensure_stream or bool(remove_cid)
                          or len(changed_files) > 1)
        writes = []
        staged_paths = []
        snapshots = {}
        with ExitStack() as stack:
            def stage(path, data):
                writes.append(stack.enter_context(staged_json(path, data)))
                staged_paths.append(path)
            if draft_changed and cid is not None:
                stage(self._draft_path(cid, self.client_id),
                      {'version': 1, 'clientId': self.client_id, **draft_fields})
            if summaries_changed:
                stage(self.summaries_file, summaries)
            if state_changed:
                stage(self.state_file, state)
            journal_payload = None
            committed = False
            try:
                with publish_guard if publish_guard is not None else nullcontext():
                    snapshots = {path: path.read_bytes() if path.exists() else None
                                 for path in changed_files}
                    stream_token = None
                    archive_plan = None
                    if stream_patch is not None and cid is not None:
                        stream_token = self._stream_token(self._stream_path(cid))
                    elif ensure_stream and cid is not None:
                        stream_token = (self._stream_path(cid), False, 0)
                    if remove_cid:
                        archive_plan = self._archive_plan(remove_cid)
                    if journal_needed:
                        journal_payload = self._publication_journal(
                            snapshots, stream_token, archive_plan)
                        with staged_json(self.journal_file, journal_payload) as journal_publish:
                            journal_publish()
                        sync_directory(self.root)
                    if stream_patch is not None and cid is not None:
                        self._append_stream(self._stream_path(cid), stream_patch,
                                            token=stream_token)
                    elif ensure_stream and cid is not None:
                        write_jsonl(self._stream_path(cid), [])
                    if archive_plan is not None:
                        self._apply_archive(archive_plan)
                    for publish in writes:
                        publish()
                    touched = {path.parent for path in staged_paths}
                    if stream_patch is not None or ensure_stream:
                        touched.add(self.streams_dir)
                    if remove_cid:
                        touched.add(self.streams_dir)
                        touched.add(self.drafts_dir)
                        touched.add(self.archive_dir)
                    if archive_plan is not None:
                        touched.add(archive_plan['target_dir'].parent)
                        touched.add(archive_plan['target_dir'])
                        for source, target in archive_plan['moves']:
                            touched.add(target.parent)
                        for target in archive_plan['created']:
                            touched.add(target.parent)
                        for target, backup in archive_plan['backups']:
                            touched.add(target.parent)
                    touched.add(self.root)
                    for directory in touched:
                        sync_directory(directory)
                    if journal_needed:
                        self.journal_file.unlink(missing_ok=True)
                        committed = True
                        sync_directory(self.root)
            except BaseException:
                if committed:
                    raise
                if journal_payload is not None:
                    try:
                        self._undo_publication(journal_payload)
                        self.journal_file.unlink(missing_ok=True)
                        sync_directory(self.root)
                    except (OSError, ProjectError):
                        pass
                else:
                    self._restore_files(snapshots)
                raise
        self._meta = new_meta
        self._state = {'activeTurn': active_turn, 'queues': new_queues}
        self.data = {'version': 3, 'activeId': new_active, 'items': new_items,
                     'aliases': new_aliases, 'turnId': new_turns, 'deletingIds': new_deleting}
        if cid is not None and new_messages is not None:
            self._disk_messages[cid] = copy.deepcopy(new_messages)
            self._summary_blocks.setdefault(cid, [])
        if remove_cid:
            self._disk_messages.pop(remove_cid, None)
            self._meta.pop(remove_cid, None)
            self._summary_blocks.pop(remove_cid, None)
        self._initialized = True

    def append_summary(self, conversation_id, summary, publish_guard=None):
        cid = self.resolve(conversation_id)
        if cid not in self.data['items'] or cid in self.data['deletingIds']:
            raise ProjectError('对话不存在。', 404)
        block = {'v': 1, 'type': 'summary', 'summary': copy.deepcopy(summary)}
        with publish_guard if publish_guard is not None else nullcontext():
            self._append_stream(self._stream_path(cid), block)
        self._summary_blocks.setdefault(cid, []).append(block['summary'])
        try:
            sync_directory(self.streams_dir)
        except OSError:
            pass

    def summary_blocks(self, conversation_id):
        cid = self.resolve(conversation_id)
        if cid not in self.data['items'] or cid in self.data['deletingIds']:
            raise ProjectError('对话不存在。', 404)
        self._messages(cid)
        return copy.deepcopy(self._summary_blocks.get(cid, []))

    def needs_settle(self, conversation_id=None, keep_reply_ids=()):
        cid = self.resolve(conversation_id)
        if cid not in self.data['items'] or cid in self.data['deletingIds']:
            raise ProjectError('对话不存在。', 404)
        keep = {str(item) for item in keep_reply_ids}
        streaming = (self._meta.get(cid) or {}).get('streaming')
        if streaming is not None:
            return any(str(reply_id) not in keep for reply_id in streaming)
        return any(message.get('role') == 'assistant' and message.get('status') == 'streaming'
                   and str(message.get('id')) not in keep for message in self._messages(cid))

    def settle_streaming(self, conversation_id=None, keep_reply_ids=(), publish_guard=None):
        cid = self.resolve(conversation_id)
        if cid not in self.data['items'] or cid in self.data['deletingIds']:
            raise ProjectError('对话不存在。', 404)
        messages = self._messages(cid)
        keep = {str(item) for item in keep_reply_ids}
        changed = False
        settled = []
        for message in messages:
            if (message.get('role') == 'assistant' and message.get('status') == 'streaming'
                    and str(message.get('id')) not in keep):
                value = copy.deepcopy(message)
                value['status'] = 'interrupted'
                settled.append(value)
                changed = True
            else:
                settled.append(copy.deepcopy(message))
        if not changed:
            return None
        value = self.get(cid)
        value['messages'] = settled
        self.save(value, publish_guard=publish_guard, establish_draft=False)
        return value

    def cleanup(self):
        return []
