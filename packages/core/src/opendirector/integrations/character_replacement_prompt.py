"""Compile validated user mappings into provider-specific reference instructions.

H3's full-reference format distinguishes reusable subject appearance from a
picture used as an actual target frame. Picture ordinals come from uploaded
references, never character names or canvas positions.
"""

import re
from collections import Counter

LIP_MOTION_INSTRUCTIONS = {
    'zh': '人物口型与 <Video 1> 的原画面保持一致。原片中沉默的人物保留当时的表情与反应。',
    'en': 'Match the characters’ lip movements to the original footage in <Video 1>. Keep each silent person’s original expressions and reactions.',
}
_CHARACTER_CARD_INSTRUCTIONS = {
    'zh': '角色卡仅用于提供目标人物的身份和替换范围内的外观。',
    'en': 'Character cards supply only the target identity and appearance within the replacement scope.',
}
_LEGACY_UNSCOPED_IMAGE_INSTRUCTIONS = {
    'zh': '参考图片只提供身份和外观，禁止把照片、背景、姿势或构图作为首帧、过场或任何输出帧。',
    'en': 'The pictures provide identity and appearance only. Never output a reference photo, its background, pose, or composition as an opening, transition, or other frame.',
}
_PREVIEW_INSTRUCTIONS = {
    'zh': ('<Picture {picture}> 用于视频在 {time} 秒处的{people}的目标身份和相对站位的参考，'
           '姿势、手与道具的接触、动作时序、镜头构图和打光仍逐时刻沿用 <Video 1>。'),
    'en': ('<Picture {picture}> is a reference for the target identity and relative placement of {people} at {time}s in the video. '
           'Continue to follow <Video 1> moment by moment for poses, hand contact with props, action timing, framing, and lighting.'),
}
_LEGACY_PREVIEW_INSTRUCTIONS = (
    '<Picture {picture}> 用于视频在 {time} 秒处的{people}的目标身份、替换范围内的外观和相对站位的参考。',
    '<Picture {picture}> is a reference for the target identity, appearance within the edit scope, and relative placement of {people} at {time}s in the video.',
    '<Picture {picture}> 源自输入片段 {time} 秒处的角色替换效果图，仅用于参考对应角色的身份、替换范围内的外观和相对站位。姿势、手与道具的接触、镜头、构图、打光和动作时序逐时刻沿用 <Video 1>。',
    '<Picture {picture}> is a replacement preview from input time {time}s. Use it only for the matched characters’ identity, appearance within the edit scope, and relative placement. Follow <Video 1> moment by moment for pose, contact with props, camera, framing, lighting, and action timing.',
    '<Picture {picture}> 是输入片段 {time}秒处的角色替换效果预览，仅作为外观与场景融合参考。它不是视频首帧约束；不要复制该帧的姿势到整段，不要据此增加动作，动作和时间仍完全遵循 <Video 1>。',
    '<Picture {picture}> is a replacement-frame preview at input time {time}s, used only as an appearance and scene-integration reference. It is not a first-frame constraint. Do not hold its pose throughout the clip or invent actions from it; motion and timing still follow <Video 1> exclusively.',
)
_PREVIEW_INSTRUCTION_PATTERN = re.compile('|'.join(
    re.escape(template).replace(r'\{picture\}', r'\d+').replace(r'\{time\}', r'\d+\.\d{3}')
    .replace(r'\{people\}', r'[^<>\r\n]+?')
    for template in (*_PREVIEW_INSTRUCTIONS.values(), *_LEGACY_PREVIEW_INSTRUCTIONS)
))
_SECONDS = r'\d+(?:\.\d+)?'
_CLOCK = r'\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?'
_PROSE_TIMES = re.compile(
    rf'(?:从|在|直到|直至|截至|至|到|持续|维持)?(?:大约|大概|约)?(?:第\s*)?'
    rf'(?:{_SECONDS}\s*(?:秒\s*)?[–—~～至到-]\s*(?:约\s*)?)?{_SECONDS}\s*秒(?:开始|左右|之间|为止|起|后|前|时)?[，、]?'
    rf'|\b(?:(?:from|until|at|after|before|around|by|over|within|for)\s+)?'
    rf'(?:the first\s+)?(?:about\s+|approximately\s+|around\s+)?'
    rf'(?:{_SECONDS}\s*(?:seconds?|sec\.?|s)?\s*(?:[–—~-]|to)\s*)?'
    rf'{_SECONDS}\s*(?:seconds?|sec\.?|s)\b(?:\s+in\b)?(?:,\s*)?'
    rf'|(?<![\d:]){_CLOCK}(?:\s*[–—~～-]\s*{_CLOCK})?(?![\d:])',
    re.IGNORECASE,
)


def untimed_motion_prose(description):
    return ' '.join(_PROSE_TIMES.sub('', description).split())


_HEAD_EDIT = {
    'zh': '只替换选中人物的头部，包括脸、耳朵和从发根到发尾的全部头发，含垂到颈部、肩背或衣物上的发束。'
          '全程匹配目标发长和轮廓。目标发型更短时，去掉耳后、后颈和肩上多余的原发，自然补全露出的原颈部、衣领和背景。',
    'en': 'Replace only the selected person’s head, including face, ears and all hair from roots to tips, '
          'even strands over the neck, shoulders, back or clothing. Match the target hair length and outline throughout. '
          'For shorter styles remove excess source hair behind the ears, at the nape and on the shoulders, '
          'naturally revealing the original neck, collar and background.',
}


def replacement_boundary(scope, language):
    """The region constraint applies even when a user edits the prompt."""
    if scope == 'whole':
        return ''
    if language == 'zh':
        area = ('只替换选中人物的脸部，保留原发型、发际线、耳朵和头部外轮廓。' if scope == 'face'
                else _HEAD_EDIT[language])
        return ('替换范围优先于其他提示和补充要求。' + area
                + '保留原片的脖子、身体、服装、替换范围外的配饰和场景。匹配原有的头部姿态、视线、表情、动作、遮挡和光照，在边界自然融合。不要引入参考图中超出替换范围的外观。')
    area = ('Replace only the selected person’s face. Preserve the original hair, hairline, ears and outer head silhouette.' if scope == 'face'
            else _HEAD_EDIT[language])
    return ('This replacement boundary takes priority over other instructions. ' + area
            + ' Preserve the original neck, body, clothing, accessories outside the edit region and scene. Match the original head pose, gaze, expressions, motion, occlusion and lighting, and blend naturally along the boundary. Do not import any appearance outside the edit region from the target pictures.')


def source_view_rule(language, rules=''):
    if language == 'zh':
        instruction = ('画面的构图、人物朝向和可见区域默认沿用 <Video 1>。'
                '将目标外观应用于原人物当时可见的部位，保留背面、侧面、遮挡、出画和景深。'
                '禁止展示原片中被挡住或不朝向镜头的脸和身体部位。')
        if rules.strip():
            instruction = (f'用户明确要求的改动：{rules.strip()}。在所选人物和替换范围内，优先执行这些改动。'
                           '原片的朝向、视线、可见部位和动作只作为默认参考，凡与明确要求冲突的观察都让位。其余构图、场景和人物保持原样。')
        return instruction + _CHARACTER_CARD_INSTRUCTIONS['zh']
    instruction = ('Use <Video 1> as the default for framing, facing direction, and visible regions. '
            'Apply target appearance to the visible surfaces of the source person. Preserve rear and side views, occlusions, exits, and depth of field. '
            'Keep faces and body parts hidden whenever they are hidden or turned away in the source. ')
    if rules.strip():
        instruction = (f'Explicit user edits: {rules.strip()}. Apply these edits within the selected subjects and replacement scope. '
                       'Source orientation, gaze, visibility, and action are defaults. Apply explicit edits where they conflict with those observations. Preserve the remaining framing, scene, and people. ')
    return instruction + _CHARACTER_CARD_INSTRUCTIONS['en']


def opening_instruction(objects, transfers, language, rules=''):
    views = [(source, target, obj['openingView'])
             for obj, (source, target) in zip(objects, transfers, strict=True) if obj.get('openingView')]
    if language == 'zh':
        if rules.strip():
            return ' '.join(f'原片首帧中，<Subject {source}> 的可见部位和朝向为：{view}。按用户要求编辑为 <Subject {target}>。'
                            for source, target, view in views)
        return ' '.join(f'从首帧起，<Subject {target}> 沿用原人物 <Subject {source}> 此刻的可见部位和朝向：{view}。'
                        for source, target, view in views)
    if rules.strip():
        return ' '.join(f'Opening observation of source <Subject {source}>: {view}. Apply the requested edits to <Subject {target}>.'
                        for source, target, view in views)
    return ' '.join(f'From frame zero, <Subject {target}> follows the visible regions and orientation of <Subject {source}>: {view}.'
                    for source, target, view in views)


def preview_instruction(preview, language):
    if not preview:
        return ''
    return ' ' + keyframe_reference_note(preview['picture'], preview['time'], preview.get('labels'), language)


def keyframe_reference_note(picture, time, labels, language):
    if language == 'zh':
        people = f'人物 {labels} ' if labels else '对应人物'
    else:
        people = f'people {labels}' if labels else 'the matched people'
    return _PREVIEW_INSTRUCTIONS[language].format(picture=picture, time=f'{time:.3f}', people=people)


def h3_preservation(boundary, rules, preview, language, *, diffuse_figures=False, compact_track=False):
    if compact_track:
        keep = ('沿用 <Video 1> 的速度、动作、神态、朝向、接触、遮挡、运镜和背景。角色图只提供身份和服饰，保留现场光影与质感。'
                if language == 'zh' else
                'Keep speed, actions, expression, orientation, contact, occlusion, camera and background from <Video 1>. '
                'Use the picture only for identity and clothing. Retain scene lighting and texture.')
        return ' '.join((keep, LIP_MOTION_INSTRUCTIONS[language])) + preview_instruction(preview, language)
    if diffuse_figures:
        keep = ('沿用 <Video 1> 的脖子、身体、服饰、姿势、视线、神态、遮挡和接触关系。'
                '保持原片速度、运镜、景深、现场光线、背景和其他人物。角色卡只提供头部身份，忽略图中文字与装饰。'
                if language == 'zh' else
                'Keep the neck, body, clothing, accessories, pose, gaze, '
                'expression, occlusion and contact from <Video 1>. Preserve speed, camera, depth of field, '
                'scene lighting, background and other people. Use only head identity from the pictures. '
                'Ignore text and decorations.')
        return ' '.join((_HEAD_EDIT[language], keep, LIP_MOTION_INSTRUCTIONS[language])) + preview_instruction(preview, language)
    if language == 'zh':
        instruction = ('沿用 <Video 1> 的原速、人物走位、姿态、接触关系、运镜、光照、背景和未选人物。'
                       '以片段首帧为零点，按原片顺序衔接持续的小动作、停顿、动作交接和切镜。'
                       '只编辑当前片段，不添加动作、人物或标记。忽略角色图中的文字和装饰。')
    else:
        instruction = ('Keep the original speed, blocking, poses, contact, camera, lighting, background and unselected people in <Video 1>. '
                       'From the first frame, follow the source order of small movements, pauses, action handoffs and cuts. '
                       'Edit only this clip. Do not add a turn, gesture, camera move, person or marker. '
                       'Ignore text and decorations in the character pictures.')
    return ' '.join(filter(None, (
        instruction, LIP_MOTION_INSTRUCTIONS[language], source_view_rule(language, rules), boundary,
    ))) + preview_instruction(preview, language)


def h3_replacement_coverage(scope, language, *, diffuse_figures=False, compact_track=False):
    if compact_track:
        return ('仅此人从首次可见起各角度及遮挡后重现均保持目标身份、发型、配饰和全身服装。保留其余人原貌。'
                if language == 'zh' else
                'Only this person keeps the target identity, hair, accessories and full outfit in every visible '
                'view from first appearance, including reappearances. Leave all others unchanged.')
    if diffuse_figures:
        return ('从首次露面到片尾，每人始终原位呈现对应角色的脸、耳朵、发型、眼镜状态和头部配饰，'
                '转身或遮挡后重现也一致。保留原颈部、身体和服装。' if language == 'zh' else
                'From first visibility through the end, each person in place keeps the assigned face, ears, '
                'hair, eyewear and head accessories, including turns and reappearances. Keep the original '
                'neck, body and clothes.')
    if language == 'zh':
        features = {'whole': '头发、发型、饰品和服装', 'head': '头发、发型和头部饰品'}.get(scope)
        face = '脸型和五官' if scope != 'face' else '替换范围内的五官和皮肤'
        surface_rule = (f'原片当时可见的{features}也全部按目标参考图替换，去掉原有款式。' if features else '')
        return ('每组替换从原人物首次可见的输出帧开始，在整段所有可见帧内原位生效，覆盖正面、侧面、背面及遮挡后的再次出现。'
                '替换范围内始终使用同一目标角色的外观，去掉原人物在该范围内的外观。'
                f'脸部只要露出，就使用对应目标图中的{face}，去掉原脸的身份特征。'
                + surface_rule + '角色定义里的原人物外观和标定时间只用于识别原人物。')
    features = {'whole': 'hair, hairstyle, accessories and clothing', 'head': 'hair, hairstyle and head accessories'}.get(scope)
    face = 'facial shape and features' if scope != 'face' else 'facial features and skin within the edit region'
    surface_rule = f' Use the target reference for all visible {features}, removing the source styles.' if features else ''
    return ('For each pair, replace the source person in place from their first visible output frame and in every frame where they are visible, '
            'including front, side and rear views and reappearances after occlusion. Keep the same target appearance throughout and remove the original '
            f'appearance within the edit region. Whenever the face is visible, use the {face} from the assigned target pictures and remove the source facial identity.'
            + surface_rule + ' Use the source descriptions and anchor times in the subject definitions only to identify the source people.')


def h3_visibility_directions(objects, transfers, scope, language):
    for obj, (source, target) in zip(objects, transfers, strict=True):
        direction = obj.get('visibilityDirection')
        if obj.get('visibilityTransition') or direction:
            if language == 'zh':
                face = '脸型和五官' if scope != 'face' else '替换范围内的五官和皮肤'
                yield f'<Subject {source}> 的脸在转向或遮挡后露出时，从第一帧起就呈现 <Subject {target}> 参考图中的{face}，侧脸与正脸维持同一目标身份。'
                if scope != 'face':
                    yield f'<Subject {target}> 转头或从遮挡中露出时，最先可见的发际线、侧面和后脑轮廓也延续此角色的目标发型。'
            else:
                face = 'facial shape and features' if scope != 'face' else 'facial features and skin within the edit region'
                yield (f'When the face of <Subject {source}> becomes visible from a turn or occlusion, render the {face} '
                       f'of <Subject {target}> from the first visible frame, with the same target identity in profile and frontal views.')
                if scope != 'face':
                    yield (f'On a turn or reveal, keep the hairline, side silhouette and back of the head of <Subject {target}> '
                           'in the same target hairstyle from the first visible frame.')
        if direction:
            separator = '：' if language == 'zh' else ': '
            yield f'<Subject {target}>{separator}{direction}'


def h3_appearance_directions(objects, transfers, scope, language):
    if scope != 'whole':
        return
    for obj, (source, target) in zip(objects, transfers, strict=True):
        if appearance := obj.get('appearanceEdits'):
            if language == 'zh':
                yield f'<Subject {target}> 替换 <Subject {source}> 时：{appearance}'
            else:
                yield f'<Subject {target}> replaces <Subject {source}>: {appearance}'


def view_appearance_directions(objects, transfers, scope, language):
    zh = language == 'zh'
    for obj, (source, target) in zip(objects, transfers, strict=True):
        prefix = (f'<Subject {target}> 替换 <Subject {source}> 时：' if zh
                  else f'<Subject {target}> replaces <Subject {source}>: ')
        if edits := obj.get('closeUpEdits'):
            yield prefix + ('仅在原片的面部大特写或极近镜头中，' if zh else
                            'In the source facial close-ups or extreme close-ups only, ') + ' '.join(edits)
        if scope != 'face' and (scale := obj.get('fullBodyScale')):
            yield prefix + ('仅在原片全身远景中，' if zh else 'In distant full-body views only, ') + ' '.join(scale)
        if optics := obj.get('opticalMatch'):
            yield prefix + ('仅在以下原片画面中匹配成像质感：' if zh else
                            'Match the source optics only in these views: ') + ' '.join(optics)


def h3_timed_actions(objects, transfers, *, start, end, seconds, reference_times, language, scene_cues=()):
    cues = list(scene_cues)
    shared_targets = {target for target, count in Counter(target for _, target in transfers).items() if count > 1}
    for obj, (source, target) in zip(objects, transfers, strict=True):
        subject = f'<Subject {target}>'
        if language == 'zh':
            if target in shared_targets:
                subject = f'用 {subject} 替换后的 <Subject {source}>'
        else:
            if target in shared_targets:
                subject += f' in place of <Subject {source}>'
        for observation in obj.get('temporalObservations', []):
            time = observation['time'] if reference_times else (observation['time'] - start) * seconds / (end - start)
            description = observation['description']
            line = (f'片段内 {time:.3f} 秒，{subject} 对齐原片动作：{description}' if language == 'zh'
                    else f'At input time {time:.3f}s, {subject} matches the source action: {description}')
            cues.append((time, line))
    if not cues:
        return ''
    timing = (f'动作时序以 <Video 1> 首帧为 0 秒，参考片段长 {seconds:g} 秒。按以下时间复现动作，保持区间内沿用原片的小动作。'
              if language == 'zh' else
              f'Use the first frame of <Video 1> as time zero in this {seconds:g}-second clip. '
              'Follow these action times, including the source’s small movements during each hold.')
    ordered = sorted(cues, key=lambda cue: (round(cue[0] * 1000), not cue[1].startswith('[Shot ')))
    return '\n'.join((timing, *(line for _, line in ordered)))


def action_key(time, description):
    normalized = re.sub(r'(>)\s*[:：,，]?\s*', r'\1 ', description.casefold())
    return round(time * 1000), ' '.join(normalized.split()).rstrip(' .。;；')


def update_preview_instruction(prompt, preview, language):
    """Rebind a generated instruction in an edited or cached video prompt."""
    instruction = preview_instruction(preview, language).strip()
    existing = _PREVIEW_INSTRUCTION_PATTERN.search(prompt)
    if existing:
        tail = _PREVIEW_INSTRUCTION_PATTERN.sub('', prompt[existing.end():])
        return (prompt[:existing.start()] + instruction + tail).strip()
    return f'{prompt}\n{instruction}' if instruction else prompt


def keyframe_references(prompt, references, language):
    """Rebind the generated reference lines to the accepted video inputs."""
    lines = prompt.splitlines()
    content = [line for line in lines
               if not line.startswith(('关键帧外观参考 · ', 'Keyframe appearance reference · '))
               and not _PREVIEW_INSTRUCTION_PATTERN.fullmatch(line)]
    if len(content) != len(lines):
        prompt = '\n'.join(content)
    prompt = update_preview_instruction(prompt, None, language)
    notes = [keyframe_reference_note(picture, time, labels, language) for picture, time, labels in references]
    if not notes:
        return prompt
    body = '\n'.join(notes)
    if (header := re.search(r'^detailed_description:[ \t]*\r?\n', prompt, re.MULTILINE)):
        return prompt[:header.end()] + body + '\n' + prompt[header.end():]
    return '\n'.join(filter(None, (prompt.rstrip('\r\n'), body)))


def continuity_prompt(prompt, picture=None, language='en'):
    prefixes = ('衔接首帧参考 · ', 'Opening continuity reference · ')
    base = ''.join(line for line in prompt.splitlines(keepends=True) if not line.startswith(prefixes))
    for lang, legacy in _LEGACY_UNSCOPED_IMAGE_INSTRUCTIONS.items():
        base = base.replace(legacy, _CHARACTER_CARD_INSTRUCTIONS[lang])
    if picture is None:
        return base
    note = (f'{prefixes[0]}用 <Picture {picture}> 作为本片段第 0.00 秒的首帧参考。开场构图、人物位置、朝向和光线以这张衔接图为准。从下一帧起直接跟随 <Video 1> 同时刻的姿势、景别、运动和对白，衔接动作不另占时长。'
            if language == 'zh' else
            f'{prefixes[1]}Use <Picture {picture}> as the opening-frame reference at 0.00s. Use its opening framing, positions, orientation and lighting. From the next frame follow the pose, shot size, motion and dialogue at the corresponding instant of <Video 1>, with no extra time for the join.')
    if header := re.search(r'^detailed_description:[ \t]*\r?\n', base, re.MULTILINE):
        return base[:header.end()] + note + '\n' + base[header.end():]
    return f'{note}\n{base}'


_KEYFRAME_WHOLE_APPEARANCE = {
    'zh': ('在每个原位替换可见的脸、发型、服装和配饰，并高度还原对应角色卡的体型。'
           '按角色卡呈现可见的肩宽、胸腹厚度、腰身、四肢粗细和身体比例。'
           '将目标体型适配到原有姿势、关节位置与支撑点，延续原帧的遮挡和裁切。'),
    'en': ('Replace the visible face, hair, clothing and accessories in place and closely match each assigned card’s physique. '
           'Use the visible shoulder width, torso volume, waist shape, limb thickness and body proportions of that card. '
           'Fit that build to the source posture, joint positions and points of support, keeping the original overlaps and crop.'),
}


def compact_keyframe(mappings, direction, scope, rules, language, frame_size, *, dimmed_guide):
    looks = direction['appearance']
    ordered = sorted(mappings, key=lambda mapping: mapping['frameCenter'][0])
    preserve = {}
    for person in direction.get('preserve', ()):
        note = person['note'].rstrip('。.!?！？')
        line = f'保留未标记人物：{note}。' if language == 'zh' else f'Preserve this unmarked person: {note}.'
        preserve.setdefault(person['after'], []).append(line)
    edits = list(preserve.get(None, ()))
    for mapping in ordered:
        label = mapping['label']
        pictures = ', '.join(f'<Picture {n}>' for n in mapping['targetImageNumbers'])
        look = looks[label].rstrip('。.!?！？')
        note = mapping['frameDirection']
        if language == 'zh':
            edits.append(f'{label} 框原位保留这一拍。{note} 换成 {pictures} 的{look}。')
        else:
            edits.append(f'Keep this instant for the person in box {label}. {note} Apply {look} from {pictures}.')
        edits.extend(preserve.get(label, ()))
    boundary = replacement_boundary(scope, language)
    size = f'{frame_size[0]}×{frame_size[1]}' if frame_size and all(frame_size) else ''
    if language == 'zh':
        return ' '.join(filter(None, (
            f'就地编辑 <Picture 1> 的这一瞬间，保持原帧画幅{f" {size}" if size else ""}及其边缘、景别和透视。',
            direction['replacementDirection'],
            '新脸和衣料融入原帧同一次曝光，沿用原位置的亮暗分界、暗部密度、边缘虚实和镜头颗粒。背光轮廓仍以原片可见的亮度和细节呈现，脚底接回原有暗影及地面反光。',
            '保持人物在原镜头里的远近、画内身高和头部尺度，头部接回原来的颈肩位置。锁定头、肘、手、膝、脚和道具在原帧中的位置及可见范围，保留原有遮挡。',
            boundary or '将角色卡的脸、发型、服装和体型适配到各自身体的原有姿势与支撑点。',
            '沿 <Picture 2> 的定位框从左到右核对人物。每张角色卡只用于对应的原人物。即使未标记人物与框相交，其原脸、头发、衣服和遮挡边缘仍沿用 <Picture 1> 的可见像素。',
            *edits,
            ('<Picture 2> 的背景亮度为原帧的 50%，仅用于定位。' if dimmed_guide else ''),
            (f'补充替换要求：{rules.strip()}。在上述替换范围内执行。' if rules.strip() else ''),
        )))
    return ' '.join(filter(None, (
        f'Edit this instant in <Picture 1> in place. Preserve its canvas{f" at {size}" if size else ""}, borders, shot scale and perspective.',
        direction['replacementDirection'],
        'Integrate new faces and fabric into the original single exposure. Match the local light-to-shade boundary, shadow density, lens texture and edge softness. Keep backlit contours at the source brightness and detail. Retain contact shadows and floor reflections.',
        'Keep each person at the original camera distance, apparent height and head scale, with the head seated at the original neck and shoulder position.',
        'Keep heads, elbows, hands, knees, feet and props at their original positions, visibility and overlap.',
        boundary or 'Fit each card’s face, hair, clothes and physique to the original posture and support points.',
        'Use the boxes in <Picture 2> to check people from left to right. Apply each card only to its assigned body. For an unmarked person, retain the original visible face, hair, clothing and overlap edges from <Picture 1>, including where they overlap a box.',
        *edits,
        ('The background of <Picture 2> is at 50% of the source brightness and serves only to locate people.' if dimmed_guide else ''),
        (f'Additional replacement rules: {rules.strip()} Apply within the stated edit region.' if rules.strip() else ''),
    )))


def keyframe_prompt(mapping, definitions, boundary, rules, language, guide=None, pose=(), *, dimmed_guide=False):
    appearance = boundary or _KEYFRAME_WHOLE_APPEARANCE[language]
    explicit_edits = ''
    if rules.strip():
        if language == 'zh':
            explicit_edits = ('补充替换要求：' + rules.strip() + ' '
                              '对本帧中适用且可见的部位执行上述改动。替换范围仍然优先。其余区域与构图保持原样。')
        else:
            explicit_edits = ('Additional replacement rules: ' + rules.strip() + ' '
                              'Apply these edits where applicable and visible in this frame. The replacement boundary takes priority. Preserve the rest of the image and its framing.')
    if guide is not None:
        if language == 'zh':
            changed_surfaces = '替换范围内的表面' if boundary else '换入的脸、手和服装'
            light_source = (f'<Picture {guide}> 的背景亮度为原帧的 50%，仅用于定位。成图的曝光、色温、打光、阴影与反光以 <Picture 1> 的原始画面为准。'
                            if dimmed_guide else '')
            return ' '.join(part.strip() for part in (
                f'<Picture 1> 是本次编辑的完整原片底图，决定画幅、人物姿势和现场光线。<Picture {guide}> 是同坐标定位图，框线标出要替换的身体。如标签带数字，数字指对应角色图。成图只保留底图的画面内容。',
                light_source,
                *definitions,
                f'目标图是 <Picture 1> 同一瞬间的完整画面，{mapping}。',
                appearance,
                '以底图像素为准保留头部角度、视线和表情、手指握姿、各人前后遮挡、道具的位置和归属。保留未选人物、背景、原有文字、画面边界和景深。',
                f'角色卡只提供替换范围内的外观和材质。{changed_surfaces}承接 <Picture 1> 在各自位置的现场光，沿用原有入射方向、色温、亮暗反差、边缘虚实和遮挡投影。角色卡的拍摄曝光、背景和补光无需迁移。',
                '全画面沿用底图的一次摄影曝光。新材质按原位置的明暗和投影呈现，保留人物之间及同一张脸上亮面与暗面的差别。保留底图的黑位、色彩、虚实和可见纹理，避免额外提亮阴影、磨皮或锐化。',
                *pose, explicit_edits,
            ) if part)
        changed_surfaces = 'Each edited surface' if boundary else 'Every replacement face, hand and garment'
        light_source = (f'The background of <Picture {guide}> is at 50% of the source brightness and serves only to locate people. '
                        'Use the unmodified <Picture 1> for exposure, color temperature, lighting, shadows and reflections.'
                        if dimmed_guide else '')
        return ' '.join(part.strip() for part in (
            f'<Picture 1> is the complete base frame and sets the canvas, posture, and on-set lighting. <Picture {guide}> is a selection diagram aligned to the base. Its boxes locate the selected bodies. Any numbers in its labels identify the assigned pictures. Keep only base scene content in the edited result.',
            light_source,
            *definitions,
            f'The target image is the complete frame at the same instant as <Picture 1>: {mapping}.',
            appearance,
            'Preserve the head angles, gaze and expressions, finger grips, the order of overlapping bodies, and the position and ownership of each prop in the base pixels. Preserve unselected people, the surroundings, existing text, frame boundaries and depth of field.',
            f'The role cards supply appearance and materials within the edit region only. {changed_surfaces} reads under the same on-set light as <Picture 1> at its original position, with the source light direction, color temperature, highlight-to-shadow balance, edge softness and cast shadows. Leave each card’s exposure, backdrop and fill lighting in the card.',
            'Use the base frame’s single camera exposure throughout. Render new materials under the existing lit areas and cast shadows, keeping the differences between people and across each face. Preserve source black levels, color rendition, focus and visible texture, with no extra shadow lift, skin smoothing or sharpening.',
            *pose, explicit_edits,
        ) if part)
    if language == 'zh':
        return '\n'.join(filter(None, [
            f'以 <Picture 1> 为底图编辑标记帧：{mapping}。', *definitions,
            '其余参考图仅提供目标人物外观。保留底图的构图、姿势、表情、朝向、遮挡、光照、背景和未选人物。输出一张编辑后的完整底图。',
            appearance, explicit_edits,
        ])).replace('<Video 1>', '<Picture 1>')
    return '\n'.join(filter(None, [
        f'Edit the marked keyframe in <Picture 1>: {mapping}.', *definitions,
        'The other pictures provide target appearance only. Keep the source composition, pose, expression, facing direction, occlusion, lighting, background and unselected people. Return one edited version of the full source image.',
        appearance, explicit_edits,
    ])).replace('<Video 1>', '<Picture 1>')


def guided_keyframe(objects, mappings, scope, rules, language, guide, pose, *, dimmed_guide=False):
    by_object = {obj['sourceObjectId']: obj for obj in objects}
    definitions = []
    for i, mapping in enumerate(mappings, 1):
        obj = by_object[mapping['sourceObjectId']]
        label = mapping['label']
        refs = [f'<Picture {n}>' for n in mapping['targetImageNumbers']]
        appearance = obj['targetDescription'].rstrip('。.!？?！')
        center = mapping.get('frameCenter')
        if language == 'zh':
            pictures = '、'.join(refs)
            position = f'（框中心距左 {center[0]}%、距上 {center[1]}%）' if center else ''
            definitions.append(f'用 {pictures} 的目标形象替换 <Picture 1> 中位于 <Picture {guide}> {label} 框{position}的身体 <Subject {i}>，'
                               f'在这具身体可见的替换范围内呈现目标外观：{appearance}。 {mapping.get("frameDirection", "")}')
        else:
            pictures = ', '.join(refs)
            position = f' (box center {center[0]}% from left, {center[1]}% from top)' if center else ''
            definitions.append(f'Apply the appearance from {pictures} to <Subject {i}>, the body in <Picture 1> at box {label} of <Picture {guide}>'
                               f'{position}. Target appearance within this body’s edit region: {appearance}. {mapping.get("frameDirection", "")}')
    mapping = ('严格按上述对应关系替换选中的人物，角色图仅应用于它绑定的身体，未绑定人物沿用底图原像素'
               if language == 'zh' else
               'apply each listed appearance in place only to bodies assigned that picture, preserving the base pixels of all unbound people')
    return keyframe_prompt(mapping, definitions, replacement_boundary(scope, language), rules, language, guide, pose,
                           dimmed_guide=dimmed_guide)


def compile_prompt(objects, mappings, *, start, end, seconds, rules='', h3=False, frame=False, language='en',
                   preview=None, scope='whole', frame_guide=None, dimmed_guide=False, pose=(), reference_times=False,
                   scene_continuity='', scene_milestones=(), motion_onsets=(), dialogue=(),
                   shot_cuts=(), group_blocking=(), wide_shot_summary='', diffuse_figures=False,
                   compact_track=False):
    diffuse_figures = diffuse_figures and scope == 'head' and not rules.strip()
    compact_track = (compact_track and h3 and not frame and scope == 'whole' and len(mappings) == 1
                     and not shot_cuts and not rules.strip())
    if frame or not h3 or scope == 'face' or not any(obj.get('fullBodyScale') for obj in objects):
        wide_shot_summary = ''
    if frame and frame_guide is not None:
        return guided_keyframe(objects, mappings, scope, rules, language, frame_guide, pose, dimmed_guide=dimmed_guide)
    scene_cues = []
    onset_cues = []
    speech = []
    if not frame and motion_onsets:
        scene_continuity = untimed_motion_prose(scene_continuity)
        prose_fields = ('actionContinuity', 'replacementDirection', 'visibilityDirection', 'openingView')
        objects = [{**obj, **{key: untimed_motion_prose(obj[key]) for key in prose_fields if obj.get(key)}}
                   for obj in objects]
    if not frame and (scene_continuity or scene_milestones or motion_onsets or dialogue or shot_cuts or group_blocking
                      or any(obj.get('temporalObservations') for obj in objects)):
        target_counts = Counter(obj['targetCharacterId'] for obj in objects)
        target_numbers = {key: number for number, key in enumerate(target_counts, 1)}
        tracks = {}
        for source, obj in enumerate(objects, len(target_numbers) + 1):
            target = obj['targetCharacterId']
            if h3 and target_counts[target] == 1:
                tracks[obj['sourceObjectId']] = f'<Subject {target_numbers[target]}>'
            elif h3:
                cast = f'<Subject {target_numbers[target]}>'
                tracks[obj['sourceObjectId']] = (f'以 {cast} 替换后的 <Subject {source}>' if language == 'zh'
                                                 else f'{cast} in place of <Subject {source}>')
            else:
                tracks[obj['sourceObjectId']] = f'<Subject {source}>'
        subjects = {label: tracks[mapping['sourceObjectId']]
                    for mapping in mappings for label in mapping.get('sourceLabels', [mapping['label']])}
        label_pattern = r'\[([^\[\]]+)\]'
        if h3 and group_blocking:
            source_numbers = {obj['sourceObjectId']: number for number, obj in enumerate(objects, len(target_numbers) + 1)}
            locators = {label: f'<Subject {source_numbers[mapping["sourceObjectId"]]}>' for mapping in mappings
                        for label in mapping.get('sourceLabels', [mapping['label']])}
            objects = [{**obj, 'sourceDescription': re.sub(label_pattern,
                        lambda match: locators.get(match[1], match[0]), obj['sourceDescription'])} for obj in objects]

        def replace_labels(description):
            def collapse_parenthetical_alias(match):
                label, alias = match.groups()
                subject = subjects.get(label)
                return f'[{label}]' if subject is not None and subject == subjects.get(alias) else match[0]

            def render_aliases(match):
                labels = re.findall(label_pattern, match[0])
                return '/'.join(dict.fromkeys(subjects.get(label, f'[{label}]') for label in labels))

            description = re.sub(fr'{label_pattern}\s*[（(]\s*{label_pattern}\s*[）)]',
                                 collapse_parenthetical_alias, description)
            return re.sub(fr'{label_pattern}(?:\s*[/／]\s*{label_pattern})*', render_aliases, description)

        def input_time(time):
            return time if reference_times else (time - start) * seconds / (end - start)

        scene_continuity = replace_labels(scene_continuity)
        objects = [{**obj, **{
            field: [{**cue, 'description': replace_labels(cue['description'])} for cue in obj.get(field, ())]
            for field in ('temporalObservations', 'anchorObservations')
        }} for obj in objects]
        if h3:
            shared_actions = {action_key(input_time(cue['time']), replace_labels(cue['description']))
                              for cue in (*scene_milestones, *motion_onsets)}
            for obj in objects:
                role = tracks[obj['sourceObjectId']]
                observations = []
                for cue in obj['temporalObservations']:
                    description = cue['description']
                    action = description if description.startswith(role) else f'{role} {description}'
                    if action_key(input_time(cue['time']), action) not in shared_actions:
                        observations.append(cue)
                obj['temporalObservations'] = observations
        for shot, cut in enumerate(shot_cuts, 2):
            time = input_time(cut['time'])
            minutes, remaining = divmod(round(time * 1000), 60_000)
            seconds_field, millis = divmod(remaining, 1000)
            description = replace_labels(cut['description'])
            line = (f'[Shot {shot}] At {minutes:02d}:{seconds_field:02d}.{millis:03d}, {description}' if h3 else
                    (f'输入片段约 {time:.3f} 秒，按原片切换镜头：{description}' if language == 'zh'
                     else f'At about {time:.3f}s in the input clip, follow the source cut: {description}'))
            scene_cues.append((time, line))
        for blocking in group_blocking:
            time = input_time(blocking['time'])
            separator = '、' if language == 'zh' else ', '
            description = replace_labels(re.sub(r'(?<=\])(?=\[)', separator, blocking['description']))
            if h3:
                for mapping in mappings:
                    role = tracks[mapping['sourceObjectId']]
                    if numbers := mapping['targetImageNumbers']:
                        description = description.replace(role, f'{role} (<Picture {numbers[0]}>)', 1)
            line = (f'输入片段约 {time:.3f} 秒，同框人物的相对站位：{description}' if language == 'zh'
                    else f'At about {time:.3f}s in the input clip, preserve this group blocking: {description}')
            scene_cues.append((time, line))
        if h3 and group_blocking:
            group_times = [input_time(blocking['time']) for blocking in group_blocking]
            objects = [{**obj, 'anchorObservations': [
                cue for cue in obj['anchorObservations']
                if all(abs(input_time(cue['time']) - time) > 0.025 for time in group_times)
            ]} for obj in objects]
        for milestone in scene_milestones:
            time = input_time(milestone['time'])
            description = replace_labels(milestone['description'])
            line = (f'输入片段约 {time:.3f} 秒，按原片复现这一变化：{description}' if language == 'zh'
                    else f'At about {time:.3f}s in the input clip, match this source transition: {description}')
            scene_cues.append((time, line))
        for onset in motion_onsets:
            time = input_time(onset['time'])
            description = replace_labels(untimed_motion_prose(onset['description']))
            if hold := onset.get('hold'):
                first = input_time(onset['holdStart'])
                state = replace_labels(untimed_motion_prose(hold))
                hold_line = (
                    f'输入片段 {first:.3f}–{time:.3f} 秒，保持原片此时的站位、朝向和可见小动作：{state}'
                    if language == 'zh' else
                    f'From {first:.3f}s until {time:.3f}s of the input clip, keep the preceding source blocking and small movements: {state}')
                if h3 and first == 0 and time <= .35:
                    hold_line = (f'输入片段 {first:.3f}–{time:.3f} 秒，起势一闪而过，随即进入动作。'
                                 if language == 'zh' else
                                 f'From {first:.3f}s until {time:.3f}s, a fleeting opening pose leads straight into movement.')
                onset_cues.append((first, hold_line))
            if onset.get('kind') == 'handoff':
                onset_line = (f'输入片段约 {time:.3f} 秒，按原片连续衔接这两个动作：{description}' if language == 'zh' else
                              f'At about {time:.3f}s in the input clip, follow this continuous handoff: {description}')
            else:
                onset_line = (
                    f'到输入片段约 {time:.3f} 秒才开始这一变化：{description}' if language == 'zh' else
                    f'Begin this change only at about {time:.3f}s of the input clip: {description}')
            onset_cues.append((time, onset_line))
        speaker_ids = {}
        has_speaker = False
        dialogue_cues = []
        for window in dialogue:
            previous = dialogue_cues[-1] if dialogue_cues else None
            if (previous and window.get('status') in {'offscreen', 'quiet_on_screen'}
                    and previous.get('status') == window['status'] and previous['end'] == window['start']):
                previous['end'] = window['end']
            else:
                dialogue_cues.append(dict(window))
        captioned = h3 and any(cue.get('subtitle') for cue in dialogue_cues)
        for window in dialogue_cues:
            source_id = window['sourceObjectId']
            first, last = window['start'], window['end']
            status = window.get('status')
            if status in {'offscreen', 'quiet_on_screen', 'preserve_source'}:
                if language == 'zh':
                    action = {
                        'offscreen': '保留原片的画外对白，画内人物保持原片的安静反应。',
                        'quiet_on_screen': '沿用画内人物安静的原片表情和视线，保留原音轨。',
                        'preserve_source': '保留原音，人物口型和反应跟随原片。',
                    }[status]
                    line = f'输入片段 {first:.2f}–{last:.2f} 秒，{action}'
                else:
                    action = {
                        'offscreen': 'preserve the off-screen speech and the visible people’s original quiet reactions.',
                        'quiet_on_screen': 'keep the visible people’s original quiet expressions and gaze, and preserve the source soundtrack.',
                        'preserve_source': 'preserve the source audio and follow the original lip movements and reactions.',
                    }[status]
                    line = f'From {first:.2f}s until {last:.2f}s, {action}'
                if captioned and status == 'preserve_source':
                    line = (f'输入片段 {first:.2f}–{last:.2f} 秒，保留原声与画面反应，不另编对白。'
                            if language == 'zh' else
                            f'From {first:.2f}s until {last:.2f}s, retain source sound and reactions without adding lines.')
                if h3:
                    scene_cues.append((first, line))
                else:
                    speech.append(line)
                continue
            if status is not None and status != 'onscreen':
                continue
            if source_id not in tracks:
                continue
            has_speaker = True
            speaker = tracks[source_id]
            if h3:
                speaker += f' (S{speaker_ids.setdefault(source_id, len(speaker_ids) + 1)})'
            line = (f'约 {first:.2f}–{last:.2f} 秒，仅 {speaker} 跟随原音轨说出这一段对白。'
                    if language == 'zh' else
                    f'At about {first:.2f}–{last:.2f}s, only {speaker} speaks this line in sync with the source audio.')
            if h3:
                listeners = [track for key, track in tracks.items() if key != source_id]
                if listeners:
                    names = ('、' if language == 'zh' else ', ').join(listeners)
                    line += (f'这一时段，若 {names} 在画面中可见，保持原片的无声听者反应，不做说话口型。' if language == 'zh' else
                             f' Throughout this interval, keep {names} silent whenever visible, with the original listening reactions and no speech lip movement.')
                if caption := window.get('subtitle'):
                    line = (f'约 {first:.2f}–{last:.2f} 秒，仅 {speaker} 边做原片动作边说，'
                            '唇形随原声连续变化，在这段时间内说完即收口，不重复：'
                            if language == 'zh' else
                            f'At about {first:.2f}–{last:.2f}s, only {speaker} speaks once during the source action, '
                            'finishing and settling the lips within this interval: ')
                    line += f"<d>[{caption['language']}] {caption['text']}"
                scene_cues.append((first, line))
            else:
                speech.append(line)
        scene_cues = sorted((*onset_cues, *scene_cues),
                            key=lambda cue: (cue[0], not cue[1].startswith('[Shot ')))
        if speech and has_speaker:
            speech.insert(0, ('以 <Video 1> 的对白音轨对齐以下说话时段。其他人保留原片的听者表情与反应。'
                              if language == 'zh' else 'Use the dialogue in <Video 1> for these speaking intervals. '
                              'Keep the other people’s original listening expressions and reactions.'))
    if language == 'zh':
        return compile_chinese_prompt(objects, mappings, start=start, end=end, seconds=seconds, rules=rules,
            wide_shot_summary=wide_shot_summary, diffuse_figures=diffuse_figures, compact_track=compact_track,
            h3=h3, frame=frame, preview=preview, scope=scope, pose=pose,
            reference_times=reference_times, scene_continuity=scene_continuity, scene_cues=scene_cues, speech=speech)
    part = '' if scope == 'whole' else scope
    compact = h3 and not frame
    boundary = replacement_boundary(scope, language)
    expected = {m['sourceObjectId']: m for m in mappings}
    targets = {}
    for obj in objects:
        targets.setdefault(obj['targetCharacterId'], (len(targets) + 1, obj))
    count = len(targets)
    definitions = []
    for number, obj in targets.values():
        mapping = expected[obj['sourceObjectId']]
        pictures = ' and '.join(f'<Picture {n}>' for n in mapping['targetImageNumbers'])
        if compact:
            appearance = obj['targetDescription'].rstrip('.!?')
            definitions.append(f'<Subject {number}> is the target from {pictures}: {appearance}.')
        else:
            definitions.append(f'<Subject {number}> is the target character depicted in {pictures}: {obj["targetDescription"]}. '
                               'These pictures define the same appearance, not additional people or a target pose. Ignore reference-image text and decorative graphics.')
    transfers, details = [], []
    scene_instruction = ('Recreate the following motion, framing and visibility with the target appearances defined above. '
                         'Use any source appearance details in these observations only to locate visible regions.'
                         if compact else 'Preserve the shared sequence of movement, occlusion and framing in <Video 1>.')
    scene_direction = f'{scene_instruction} {scene_continuity}' if scene_continuity else ''
    for index, obj in enumerate(objects, count + 1):
        mapping = expected[obj['sourceObjectId']]
        target = targets[obj['targetCharacterId']][0]
        anchors = ', '.join(f'{a["inputTime"]:.3f}s' for a in mapping['anchors'])
        description = obj["sourceDescription"]
        definition = (f'<Subject {index}> is source person {mapping["label"]} in <Video 1>, identified at {anchors}'
                      f': {description.rstrip(".!?") if compact else description}')
        if compact and len(objects) > 1 and mapping['targetImageNumbers']:
            definition += f'. On this person apply <Subject {target}> (<Picture {mapping["targetImageNumbers"][0]}>) within the edit region'
        definitions.append(f'{definition}.')
        if not compact:
            definitions[-1] += ' This identifies only the person to be replaced, not the target appearance.'
        transfers.append((index, target))
        if not compact:
            if part:
                details.append(f'Apply only the {part} appearance of <Subject {target}> to the {part} of <Subject {index}> throughout its visible source intervals.')
            else:
                details.append(f'Render <Subject {target}>, with {obj["targetDescription"]}, in place of <Subject {index}> throughout its visible source intervals. '
                               'Transfer the source pose, gaze, expression changes, movement, contact and occlusion to this target character. '
                               'Apply target appearance to the surfaces visible in the source view.')
        if direction := obj.get('replacementDirection'):
            details.append(f'For <Subject {target}> in place of <Subject {index}>: {direction}')
            if compact:
                continue
        if continuity := obj.get('actionContinuity'):
            details.append(f'Preserve the continuous source action of <Subject {index}> for <Subject {target}>: {continuity}')
        for observation in (() if compact else obj.get('temporalObservations', [])):
            t = observation['time'] if reference_times else (observation['time'] - start) * seconds / (end - start)
            details.append(f'At input time {t:.3f}s, <Subject {target}> follows this observed source action: {observation["description"]}')
        for description in obj.get('endingObservations', []):
            details.append(f'Near the end of <Video 1>, <Subject {target}> follows this source observation wherever visible: {description}')
        for anchor in obj.get('anchorObservations', []):
            t = anchor['time'] if reference_times else (anchor['time'] - start) * seconds / (end - start)
            details.append(f'At input time {t:.3f}s preserve the source posture and support for <Subject {target}>: {anchor["description"]}')
    mapping_text = '; '.join(f'replace only the {part} of <Subject {source}> with the {part} of <Subject {target}>' if part
                             else f'replace <Subject {source}> with <Subject {target}>' for source, target in transfers)
    preservation = ((boundary + ' ' if part else 'Pictures supply complete target appearance; ')
                    + '<Video 1> supplies the original action sequence, camera, lighting, scene and timing. '
                    f'<Video 1> contains ONLY the selected source interval [{start:.9f}, {end:.9f}) seconds, with local time starting at zero. '
                    'Use no context from preceding or following segments. Reproduce only movement visible in this segment, including stillness. '
                    'Do not add a turn, gesture, pose change, camera move or continuation absent from the reference. '
                    'A cut or changed camera viewpoint is not a body turn; do not invent motion to bridge a cut. '
                    + source_view_rule('en', rules) + ' '
                    'Preserve every unselected person. '
                    + ('' if part else 'Do not transfer the source face, hair or clothing to a target character. ')
                    + 'Render only people present in the source, without duplication or helper labels. Follow the supplied reference speed for the complete sequence. ')
    preservation += preview_instruction(preview, 'en')
    if frame:
        return keyframe_prompt(mapping_text, definitions, boundary, rules, 'en', pose=pose)
    if not h3:
        return '\n'.join(filter(None, [f'Edit source video <Video 1>: {mapping_text}.', source_view_rule('en', rules),
            opening_instruction(objects, transfers, 'en', rules), *definitions, scene_direction,
            *view_appearance_directions(objects, transfers, scope, 'en'),
            *(line for _, line in scene_cues), *details, preservation,
            LIP_MOTION_INSTRUCTIONS['en'], *speech]))
    return '\n'.join(filter(None, [
        'subject_definitions:', '<Video 1> is the source clip to edit.', *definitions,
        'summary:', f'[video editing + reference generation] In <Video 1>, {mapping_text}.',
        wide_shot_summary,
        h3_replacement_coverage(scope, 'en', diffuse_figures=diffuse_figures, compact_track=compact_track),
        'retention_analysis:',
        *[f'<Subject {number}>: partially_preserved - use only the target {part} appearance from the assigned pictures.' if part
          else f'<Subject {number}>: partially_preserved - target identity and visible appearance only. Pose, view and framing follow the source.' for number, _ in targets.values()],
        *[f'<Subject {source}>: partially_preserved - keep source appearance outside the {part}, as well as motion, pose, gaze, expression and visibility.' if part
          else f'<Subject {source}>: attribute_transfer - motion, pose, gaze, expression and visibility transfer to <Subject {target}>; source appearance is replaced.' for source, target in transfers],
        '<Video 1>: partially_preserved - the selected appearances change; environment, other people, camera, action order and full temporal structure remain.',
        'detailed_description:',
        h3_preservation(boundary, rules, preview, 'en', diffuse_figures=diffuse_figures, compact_track=compact_track),
        *h3_appearance_directions(objects, transfers, scope, 'en'),
        *view_appearance_directions(objects, transfers, scope, 'en'),
        '[Shot 1] ' + '\n'.join(filter(None, (
            opening_instruction(objects, transfers, 'en', rules) if not scene_continuity or
                any(not obj.get('replacementDirection') for obj in objects) else '',
            h3_timed_actions(objects, transfers, start=start, end=end, seconds=seconds,
                reference_times=reference_times, language='en', scene_cues=scene_cues),
            *details, scene_direction,
            *speech,
            *h3_visibility_directions(objects, transfers, scope, 'en'),
        ))),
        'overall_soundscape:', 'Preserve the source dialogue and sound events. The final cut uses the original soundtrack.',
        'non_diegetic_music:', 'Original music will be restored locally. Do not introduce new music.',
    ]))


def compile_chinese_prompt(objects, mappings, *, start, end, seconds, rules, h3, frame, preview=None,
                           scope='whole', pose=(), reference_times=False,
                           scene_continuity='', scene_cues=(), speech=(), wide_shot_summary='', diffuse_figures=False,
                           compact_track=False):
    part = {'head': '头部', 'face': '脸部'}.get(scope)
    compact = h3 and not frame
    boundary = replacement_boundary(scope, 'zh')
    expected = {m['sourceObjectId']: m for m in mappings}
    targets = {}
    for obj in objects:
        targets.setdefault(obj['targetCharacterId'], (len(targets)+1, obj))
    definitions, details, transfers = [], [], []
    scene_instruction = ('以下观察用于复现原片的动作、构图和可见性，全程使用上面定义的目标外观。观察中的原外貌只用于定位可见部位' if compact
                         else '保留 <Video 1> 中人物相对走位、遮挡和构图的变化顺序')
    scene_direction = f'{scene_instruction}：{scene_continuity}' if scene_continuity else ''
    for number,obj in targets.values():
        pictures = '、'.join(f'<Picture {n}>' for n in expected[obj['sourceObjectId']]['targetImageNumbers'])
        if compact:
            appearance = obj['targetDescription'].rstrip('。！？.!?')
            definitions.append(f'<Subject {number}> 是 {pictures} 中的目标角色：{appearance}。')
        else:
            definitions.append(f'<Subject {number}> 是 {pictures} 中的目标角色：{obj["targetDescription"]}。参考图只定义同一角色的外观，不增加人物或指定动作；忽略图片中的文字和装饰。')
    for index,obj in enumerate(objects,len(targets)+1):
        mapping=expected[obj['sourceObjectId']]
        target=targets[obj['targetCharacterId']][0]
        anchors='、'.join(f'{a["inputTime"]:.3f}秒' for a in mapping['anchors'])
        description = obj["sourceDescription"]
        definition = (f'<Subject {index}> 是 <Video 1> 中在 {anchors} 标定的原人物 {mapping["label"]}'
                      f'：{description.rstrip("。！？.!?") if compact else description}')
        if compact and len(objects) > 1 and mapping['targetImageNumbers']:
            definition += f'。此人的替换区域对应 <Subject {target}>（<Picture {mapping["targetImageNumbers"][0]}>）'
        definitions.append(f'{definition}。')
        if not compact:
            definitions[-1] += '该描述仅用于识别待替换人物，不定义目标外观。'
        transfers.append((index,target))
        if not compact:
            if part:
                details.append(f'在原人物可见的区间内，仅将 <Subject {target}> 的{part}外观应用于 <Subject {index}> 的{part}。')
            else:
                details.append(f'在原人物可见的区间内，以 <Subject {target}> 替换 <Subject {index}>。目标外观：{obj["targetDescription"]}。继承原人物的姿势、视线、表情、动作、接触和遮挡关系，将目标外观应用于原视角下可见的部位。')
        if direction := obj.get('replacementDirection'):
            details.append(f'<Subject {target}> 替换 <Subject {index}> 时：{direction}')
            if compact:
                continue
        if continuity := obj.get('actionContinuity'):
            details.append(f'<Subject {target}> 沿用 <Subject {index}> 的连续动作：{continuity}')
        for observation in (() if compact else obj.get('temporalObservations', [])):
            time=observation['time'] if reference_times else (observation['time'] - start) * seconds / (end - start)
            details.append(f'输入片段 {time:.3f}秒时，<Subject {target}> 对齐原片的这一动作变化：{observation["description"]}')
        for description in obj.get('endingObservations', []):
            details.append(f'<Video 1> 片尾，<Subject {target}> 在可见时遵循原片观察：{description}')
        for anchor in obj.get('anchorObservations', []):
            time = anchor['time'] if reference_times else (anchor['time'] - start) * seconds / (end - start)
            details.append(f'输入片段 {time:.3f}秒时，<Subject {target}> 保留原人物的姿态和支撑点：{anchor["description"]}')
    replacement='；'.join(f'仅用 <Subject {target}> 的{part}替换 <Subject {source}> 的{part}' if part
                        else f'用 <Subject {target}> 替换 <Subject {source}>' for source,target in transfers)
    preservation=((boundary if part else '参考图片提供目标外观，')
        + f'<Video 1> 提供动作、镜头、光照、场景与节奏。<Video 1> 仅包含当前原片区间 [{start:.9f}, {end:.9f}) 秒，输入局部时间从零开始。'
        '不得参考前后片段或推断后续动作。只复现当前片段可见的动作，包括静止；不得添加参考中没有的转身、手势、姿势变化、运镜或延续动作。切镜或视角变化不代表人物转身，不要补造衔接动作。'
        + source_view_rule('zh', rules)
        + ('保留所有未选人物、场景和完整时间结构。' if part else '保留所有未选人物、场景和完整时间结构；不要将原人物的脸、头发和衣服转移给目标角色。')
        + '只呈现原片存在的人物，不复制人物，不加入辅助标记，遵循参考片段的完整速度。')
    preservation += preview_instruction(preview, 'zh')
    if frame:
        return keyframe_prompt(replacement, definitions, boundary, rules, 'zh', pose=pose)
    if not h3:
        return '\n'.join(filter(None, ['编辑原片段 <Video 1>：'+replacement+'。', source_view_rule('zh', rules),
            opening_instruction(objects, transfers, 'zh', rules), *definitions, scene_direction,
            *view_appearance_directions(objects, transfers, scope, 'zh'),
            *(line for _, line in scene_cues), *details, preservation,
            LIP_MOTION_INSTRUCTIONS['zh'], *speech]))
    return '\n'.join(filter(None, ['subject_definitions:','<Video 1> 是当前待编辑的原片段。',*definitions,
        'summary:','[视频编辑 + 参考生成] '+replacement+'。',
        wide_shot_summary,
        h3_replacement_coverage(scope, 'zh', diffuse_figures=diffuse_figures, compact_track=compact_track),
        'retention_analysis:',
        *[f'<Subject {n}>: partially_preserved - 只参考目标图片中的{part}外观。' if part
          else f'<Subject {n}>: partially_preserved - 仅参考目标身份和可见外观，姿势、视角和构图遵循原片。' for n,_ in targets.values()],
        *[f'<Subject {s}>: partially_preserved - 保留{part}以外的原外观，以及原动作、姿势、视线、表情和可见性。' if part
          else f'<Subject {s}>: attribute_transfer - 动作、姿势、视线、表情和可见性转移给 <Subject {t}>；替换原外观。' for s,t in transfers],
        '<Video 1>: partially_preserved - 仅改变指定人物外观，保留环境、其他人物、镜头与动作顺序。',
        'detailed_description:',
        h3_preservation(boundary, rules, preview, 'zh', diffuse_figures=diffuse_figures, compact_track=compact_track),
        *h3_appearance_directions(objects, transfers, scope, 'zh'),
        *view_appearance_directions(objects, transfers, scope, 'zh'),
        '[Shot 1] '+'\n'.join(filter(None, (
            opening_instruction(objects, transfers, 'zh', rules) if not scene_continuity or
                any(not obj.get('replacementDirection') for obj in objects) else '',
            h3_timed_actions(objects, transfers, start=start, end=end, seconds=seconds,
                reference_times=reference_times, language='zh', scene_cues=scene_cues),
            *details, scene_direction,
            *speech,
            *h3_visibility_directions(objects, transfers, scope, 'zh'),
        ))),
        'overall_soundscape:', '保留原片对白和声音事件，成片沿用原音轨。',
        'non_diegetic_music:','本地恢复原音乐，不新增音乐。']))
