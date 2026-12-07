import re

from pydantic_core import PydanticCustomError

CONTRACT_MESSAGES = {
    'version_required': (
        'expectedVersions 缺少本命令修改对象的当前版本。请读取每个对象的当前版本（query object.get --object-id ID），'
        '并一次全部提供：expectedVersions += [{entries}]；CLI：{options}',
        'expectedVersions missing current versions for objects this command changes. '
        'Read each current revision (query object.get --object-id ID) and send all of them: '
        'expectedVersions += [{entries}]; CLI: {options}',
    ),
    'use_canvas_move': (
        'canvas.update 只带 position、不带 parentId 时是移动节点，请改用 canvas.move（如需换分组，再加 parentId）：'
        '{command}；CLI：{cli}',
        'canvas.update with position but no parentId is a move. Use canvas.move instead '
        '(add parentId only to change its group): {command}; CLI: {cli}',
    ),
    'split_canvas_update': (
        'canvas.update 同时修改了 position 和 {fields}，但没有 parentId；位置只能用 canvas.move 修改。请按顺序提交两条命令。'
        '第 1 步：{first}；CLI：{first_cli}；第 2 步使用第 1 步回执中该节点的新版本（NEXT_REVISION）：{second}；CLI：{second_cli}',
        'canvas.update changes position and {fields} without parentId; position changes go through canvas.move. '
        'Send two commands in order. Step 1: {first}; CLI: {first_cli}; step 2, with the node revision from the step 1 '
        'receipt (NEXT_REVISION): {second}; CLI: {second_cli}',
    ),
    'revision_conflict': (
        '内容在读取后已被修改：当前版本为 {current}，提供的是 {expected}。请重新读取后再试。',
        'This item changed since it was loaded: it is at revision {current}, expected {expected}. Reload it and try again.',
    ),
    'result_not_adoptable': (
        '附加产物（音轨、字幕）不能替代主结果采用。',
        'A side artifact (audio track or subtitle) cannot replace the adopted result.',
    ),
    'help_field_invalid': (
        '字段路径 {requested} 无效。最近的合法路径：{nearest}；{level} 层可用字段：{fields}；示例：{example}',
        'Invalid schema field path {requested}. Nearest valid path: {nearest}; fields at {level}: {fields}; example: {example}',
    ),
}


def _pattern(template: str) -> re.Pattern:
    parts = re.split(r'\{(\w+)\}', template)
    return re.compile(''.join(re.escape(part) if index % 2 == 0 else f'(?P<{part}>.*?)'
                              for index, part in enumerate(parts)), re.DOTALL)


_PATTERNS = {code: _pattern(texts[1]) for code, texts in CONTRACT_MESSAGES.items()}


def kebab(name: str) -> str:
    return re.sub(r'(?<!^)(?=[A-Z])', '-', name).replace('_', '-').lower()


def contract_text(code: str, **fields: object) -> str:
    return CONTRACT_MESSAGES[code][1].format(**fields)


def contract_error(code: str, **fields: str) -> PydanticCustomError:
    return PydanticCustomError(code, '{message}', {'message': contract_text(code, **fields), 'fields': fields})


def contract_message(code: str | None, language: str | None, message: str,
                     fields: dict[str, str] | None = None) -> str | None:
    if code not in CONTRACT_MESSAGES:
        return None
    if fields is None:
        match = _PATTERNS[code].fullmatch(message)
        if match is None:
            return None
        fields = match.groupdict()
    primary = (language or '').strip().split(',', 1)[0].split(';', 1)[0].strip().lower()
    if primary and not primary.startswith('zh'):
        return message
    return CONTRACT_MESSAGES[code][0].format(**fields)
