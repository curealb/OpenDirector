from contextlib import ExitStack, nullcontext
from uuid import UUID, uuid5

from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.directories import sync_directory
from opendirector.infrastructure.local_projects import child, read_json, staged_json


def superseded_turn_ids(messages):
    return {str(message['revisionOf']) for message in messages if message.get('revisionOf')}


def reused_ids(value):
    return [str(item) for item in (value.get('reusedCreateIds') or [])]


def conversation_title(value):
    custom = (value.get('title') or '').strip()
    if custom:
        return custom
    return next((message.get('text', '').strip().split('\n')[0][:48] or None
                 for message in value.get('messages', []) if message['role'] == 'user'),
                (value.get('draft') or '').strip().split('\n')[0][:48] or None)


def conversation_summary(value):
    return {'id': value['conversationId'],
            'title': conversation_title(value),
            'titleCustom': bool((value.get('title') or '').strip()),
            'messageCount': len(value.get('messages', [])),
            'hasDraft': bool((value.get('draft') or '').strip() or value.get('assets') or value.get('skills'))}


class ConversationIndex:
    def __init__(self, directory, project_id, defaults=None):
        runs = child(directory, 'agent-runs')
        self.root = child(runs, 'conversations')
        self.file = child(self.root, 'index.json')
        self.initial = {}
        if self.file.exists():
            self.data = read_json(self.file)
            if self.data.get('version') != 2:
                raise ProjectError('当前项目版本不受支持。', 409)
            pending = self.data.pop('pending', None)
            if pending:
                self._record(self.get(pending))
            return
        legacy = child(runs, 'conversation.json')
        value = read_json(legacy) if legacy.exists() else {'messages': [], **(defaults or {})}
        if value.get('version', 1) != 1:
            raise ProjectError('当前项目版本不受支持。', 409)
        value['conversationId'] = value.get('conversationId') or str(uuid5(project_id, 'assistant'))
        self.data = dict(version=2, activeId=value['conversationId'], items={}, aliases={}, turnId={}, deletingIds=[])
        for item in [value, *value.pop('archivedConversations', [])]:
            self.initial[item['conversationId']] = item
            self._record(item)

    def _path(self, cid):
        return child(self.root, f'{UUID(cid)}.json')

    @property
    def active(self):
        return self.data['activeId']

    def resolve(self, requested):
        cid = self.active if requested is None else str(requested)
        return self.data['aliases'].get(cid, cid)

    def get(self, requested=None):
        cid = self.resolve(requested)
        if cid not in self.data['items'] or cid in self.data['deletingIds']:
            raise ProjectError('对话不存在。', 404)
        value = self.initial.get(cid) or read_json(self._path(cid))
        if value['conversationId'] != cid:
            raise ProjectError('对话不存在。', 409)
        return value

    def superseded_turns(self, cid: str) -> set[str]:
        if cid not in self.data['items']:
            return set()
        return superseded_turn_ids(self.get(cid)['messages'])

    def listing(self):
        return {'activeId': self.active, 'items': list(self.data['items'].values())}

    def _record(self, value):
        cid = value['conversationId']
        self.data['items'][cid] = conversation_summary(value)
        for alias in reused_ids(value):
            self.data['aliases'][alias] = cid
        for message in value.get('messages', []):
            self.data['turnId'][message['id']] = cid
            if message.get('segmentKind') in ('continuation', 'execution'):
                self.data['turnId'][message['turnId']] = cid

    def save(self, value=None, *, activate=False, remove=None, publish_guard=None):
        self.root.mkdir(parents=True, exist_ok=True)
        cid = value['conversationId'] if value else None
        updating = bool(value and not self.initial and cid in self.data['items'] and not activate)
        with ExitStack() as stack:
            writes = []

            def stage(path, data):
                writes.append(stack.enter_context(staged_json(path, data)))

            for key, item in self.initial.items():
                if key not in (cid, remove):
                    stage(self._path(key), item)
            if value:
                if cid in self.data['deletingIds']:
                    raise ProjectError('对话不存在。', 404)
                if updating:
                    stage(self.file, {**self.data, 'pending': cid})
                if not activate or self.initial or cid not in self.data['items']:
                    stage(self._path(cid), value)
                self._record(value)
            if remove:
                self.data['items'].pop(remove)
                self.data['deletingIds'].append(remove)
                for field in ('aliases', 'turnId'):
                    for key, owner in list(self.data[field].items()):
                        if owner == remove:
                            if field == 'aliases':
                                self.data['deletingIds'].append(key)
                            del self.data[field][key]
            if activate or self.active == remove:
                self.data['activeId'] = cid or next(iter(self.data['items']))
                items = self.data['items']
                self.data['items'] = {self.active: items.pop(self.active), **items}
            final = stack.enter_context(staged_json(self.file, self.data))
            with publish_guard if publish_guard is not None else nullcontext():
                for publish in writes:
                    publish()
                    sync_directory(self.root)
                try:
                    final()
                    sync_directory(self.root)
                except OSError:
                    if not updating:
                        raise

    def cleanup(self):
        pending = []
        for cid in self.data['deletingIds']:
            try:
                self._path(cid).unlink(missing_ok=True)
            except OSError:
                pending.append(f'conversations/{cid}.json')
        return pending
