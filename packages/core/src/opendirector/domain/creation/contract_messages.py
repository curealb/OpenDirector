import re

from pydantic_core import PydanticCustomError

CONTRACT_MESSAGES = {
    'motion_source_limit': (
        '动效 {section} 超过 {limit} 字符上限（当前 {size} 字符）。请缩短内容。',
        'Motion {section} exceeds the {limit} character limit ({size} characters). Shorten the source.',
    ),
    'motion_theme_object': ('主题配置必须是对象。', 'theme must be a JSON object.'),
    'motion_theme_fields': (
        '不支持的主题字段：{fields}。支持字段：{allowed}。',
        'Unsupported theme fields: {fields}. Allowed fields: {allowed}.',
    ),
    'motion_theme_color': (
        '主题颜色 {field} 无效，请使用六位十六进制颜色。',
        'Invalid theme color {field}. Use #RRGGBB.',
    ),
    'motion_version_invalid': (
        '请提供动效文档 {editor} 的有效正整数版本，且与期望版本号一致。',
        'Supply editor_document:{editor}:REVISION with a positive integer revision matching expectedRevision.',
    ),
    'motion_kind_invalid': ('目标文档必须为动效文档。', 'The target document must have kind=motion.'),
    'motion_document_invalid': ('动效文档字段校验失败：{fields}。', 'Motion document validation failed for fields: {fields}.'),
    'motion_edit_failed': (
        '动效编辑未通过校验，请检查片段、样式或脚本参数后重试。',
        'Motion edit did not pass validation. Check the clip, stylesheet, or script parameters and retry.',
    ),
    'role_restricted': (
        '动效片段已锁定，无法修改、重排或删除：{clips}。如需修改请显式启用解锁。',
        'Locked motion clip(s) cannot be modified, reordered, or removed: {clips}. Pass unlock=true to edit locked clips.',
    ),
    'motion_html_empty': (
        '页面源码必须包含至少一个带片段 ID 的非空元素。',
        'html must be a non-empty HTML/SVG string containing [data-clip-id] clips.',
    ),
    'motion_script_invalid': (
        '动效脚本未通过语法或安全校验，请检查脚本后重试。',
        'Motion script failed syntax or safety validation. Check script and retry.',
    ),
    'motion_patches_empty': (
        '补丁列表不能为空。',
        'patches must be a non-empty list.',
    ),
    'motion_clip_not_found': (
        '未找到目标动效片段：{clips}。',
        'Target motion clip(s) not found: {clips}.',
    ),
    'motion_patch_noop': (
        '本次补丁未产生有效变化，提供的值与当前覆盖项一致。',
        'Patch produced no effective changes; supplied values already match current overrides.',
    ),
    'motion_upsert_args_invalid': (
        '更新或插入片段需要提供片段 ID 与非空页面源码。',
        'upsert_clip requires clipId and non-empty html.',
    ),
    'motion_find_not_found': (
        '在当前 {section} 中未找到目标查找片段，请先读取对应源码后再修改。',
        'Target find snippet was not found in current {section}. Read the current source with motion scene before patching.',
    ),
    'motion_find_ambiguous': (
        '目标查找片段在当前 {section} 中匹配了 {count} 处，请补充更多上下文或启用全部替换。',
        'find matched {count} times in current {section}. Supply more surrounding context or pass replaceAll=true.',
    ),
    'motion_patch_args_invalid': (
        '请提供查找与替换片段，或提供完整的 {section} 源码。',
        'Provide either find and replace, or the full {section} source.',
    ),
    'motion_ids_empty': (
        '片段 ID 列表不能为空。',
        'ids must be a non-empty list.',
    ),
    'motion_position_invalid': (
        '不支持的层级位置：{position}。可选值：置顶、置底、上移一层、下移一层。',
        'Unsupported layer position: {position}. Allowed values: front, back, forward, backward.',
    ),
    'motion_inspect_sheet_limit': (
        '检帧输出目录中的同名文件过多，请更换目录。',
        'Too many inspect contact-sheet files in the output directory. Choose another directory.',
    ),
    'motion_theme_empty': (
        '请至少提供一个主题颜色字段或时长。',
        'Supply at least one theme color or duration.',
    ),
    'motion_action_invalid': (
        '不支持的动效编辑操作：{action}。',
        'Unsupported Motion edit action: {action}.',
    ),
    'motion_skill_not_found': (
        '未找到动效导演技能或参考文件：{name}/{file}。请先查看可用技能列表。',
        'Motion Director skill or reference file not found: {name}/{file}. Run motion skills to list available skills.',
    ),
    'motion_skill_invalid': (
        '无法读取动效导演技能文件：{name}/{file}。请使用技能目录内不超过 65536 字节的受支持文本或配置格式文件。',
        'Cannot read Motion Director skill file: {name}/{file}. Use an md, txt or json file within the skill directory, at most 65536 bytes.',
    ),
    'motion_create_action': (
        '新建动效文档请使用文件保存操作。',
        'Use save_files to create a Motion document.',
    ),
    'motion_position_required': (
        '创建动效画布节点需要同时提供横纵坐标。',
        'Supply both x and y to create a Motion canvas node.',
    ),
    'motion_editor_required': (
        '修改已有动效文档需要提供文档 ID。',
        'Supply editorId to edit an existing Motion document.',
    ),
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
