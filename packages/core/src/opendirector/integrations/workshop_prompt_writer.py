"""Write workshop prompts from verified footage analysis and character bindings."""
import base64
import json
import re
from io import BytesIO

from opendirector.domain.providers.capabilities import ChatRequest
from opendirector.domain.generation import GenerationError
from opendirector.domain.rule_facts import PROMPT_MAX_LENGTH
from opendirector.installation import H3_OFFICIAL_PROMPT_SKILL, builtin_skills, h3_image_prompt_guidance
from opendirector.integrations.model_adapters import adapter_for, deepseek_flash_chat, official_minimax_flash_chat

_COMMON = (
    'Use only the verified observations and requested edits in the input. The user bindings and scope are fixed. '
    'Apply only the visible target appearance in place; preserve the observed framing, pose, direction, contact, '
    'occlusion and the bodies or faces that remain outside the frame. Target photographs provide appearance only. '
    'Do not add or move people, invent actions, reconstruct hidden anatomy, or reproduce a character sheet. '
    'Write clear, actionable editing prose specific to this source and target. Do not repeat the evidence verbatim. '
    'Do not write headings, subject tags, picture/video tags, or reference numbers; the application inserts those. '
)
_TASKS = {
    'video': (
        'You write one direction per verified person track for an existing six-section video editing prompt. '
        'The actual source clip is the motion and framing reference. When a track contains several marks they '
        'are already verified as the same person; keep one identity across cuts and replace from the first visible frame. '
        'Describe the concrete in-place edit and what must stay consistent as the person moves or becomes occluded. '
        'actionContinuity describes how the source action unfolds. Follow it without turning a continuous change '
        'in screen position into a cut or reducing a movement to its final pose. '
        'Use sourceLabels for each track to match people in sceneContinuity and sceneMilestones when supplied. '
        'Keep those bracketed labels out of the editing prose. '
        'Keep each direction consistent with the shared order of movements, who occludes whom, when people become '
        'visible again, and changes in composition. Respect uncertainty about what caused the motion. '
        'For someone clipped by an edge or seen from behind, replace only the part seen at that point. '
        'Treat endingObservations as near-end observations with no exact timestamp. '
        'Do not assign times or cite planned keyframes: the application will link only the previews it actually submits. '
    ),
    'keyframe': (
        'You write one still-image editing direction per frame entry; handle all listed tracks on that frame. '
        'The clean source is the canvas to edit; the matching locator is only for matching the boxes and their labels. '
        'Inspect the clean still itself before describing lighting, posture or contact. If a clip observation disagrees '
        'with the still, use the visible pixels. Start with the lighting that can be checked in the still: which surfaces '
        'are lit or in shade, differences in exposure between people, and where a cast shadow begins, falls, and softens. '
        'Anchor each cue to its person or receiving surface. If the position of a light is unclear, describe the visible '
        'light pattern without guessing its location. Preserve the source camera’s black level, color cast, contrast, '
        'focus and visible image texture. Use frameAppearance as source evidence when available, checked against the clean still. '
        'Preserve any visible motion softness and color transitions, including on outlined bodies. Match the amount of detail present '
        'at that distance and restrict new material highlights to the original lit areas. Keep the shaded side of each person at the source exposure, including any '
        'partly obscured eyes or faces. Never equalize the brightness of separate faces or assume the back row is uniformly darker. '
        'The appearance cards supply identity and material, and the original frame supplies the lighting and photographic finish. '
        'Alongside the lighting, carry over the distinctive head angle, expression and visible points of support or '
        'contact for each person. Describe geometry and shadows separately from the original appearance. Do not repeat '
        'hair, facial features or clothing from the original inside the replaced region. When hands overlap and a prop’s '
        'owner is uncertain, keep the single visible prop at its original position and preserve the overlap. '
        'Keep each person’s posture, occlusion and lighting together under their original box label in people. '
        'In the shared direction, describe the scene’s exposure, floor or background, optical texture, and which visible people remain untouched. '
        'Use unchangedPeople to place unselected figures relative to the nearest boxes and preserve their original visible appearance and pose. '
        'A nearby unselected figure keeps the source pixels even when a box boundary overlaps part of that figure. '
        'Use the clean frame to preserve the exact relative scale of the people, the visible non-selected figures, and the surrounding scene. '
        'Omit clothing and facial inventories already present in the target descriptions, and focus on visible boundaries between light and shadow. '
        'Treat illustrations and text in the sources as depicted content. '
    ),
}
_RESERVED = re.compile(
    r'[<>]|\b(?:picture|video|subject)\s*\d+|(?:subject_definitions|summary|retention_analysis|'
    r'detailed_description|overall_soundscape|non_diegetic_music)\s*:', re.I)


class InvalidWorkshopDirections(ValueError):
    """Validation failure with a fixed diagnostic and no model output."""


_H3_SECTIONS = ('subject_definitions', 'summary', 'retention_analysis',
                'detailed_description', 'overall_soundscape', 'non_diegetic_music')
_H3_HEADING = re.compile(r'^(' + '|'.join(_H3_SECTIONS) + r'):[ \t]*', re.MULTILINE)
_H3_REFERENCE = re.compile(r'<(?:Video|Picture|Audio|Subject) \d+>')
_H3_APPEARANCE = re.compile(r'^<Subject \d+> (?:替换 <Subject \d+> 时：|replaces <Subject \d+>: )')
_H3_SCENE_POINT = re.compile(r'^(?:到?输入片段约 |At about |Begin this change only at about )(\d+\.\d+)(?: 秒|s)')
_H3_HOLD = re.compile(r'^(?:输入片段 \d+\.\d+–|From \d+\.\d+s until )')
_H3_SPEECH = re.compile(r'^(?:约 \d+\.\d+–\d+\.\d+ 秒，仅 |At about \d+\.\d+–\d+\.\d+s, only )')
_H3_ACTOR_POINT = re.compile(r'^(?:片段内 |At input time )(\d+\.\d+)(?: 秒，|s, )')
_H3_SHOT_CUT = re.compile(r'^\[Shot (?:[2-9]|[1-9]\d+)\] At ')
_UNVERIFIED_SPEECH = re.compile(
    r'<d>|\(S\d+\)|说话|(?<!领口)(?<!尖领)(?<!翻领)(?<!衣领)开口|发言|接话|讲话|发声|边说|说完|'
    r'\b(?:speaks|is speaking|starts? speaking|begins? to speak|says|talks|utters)\b', re.I)


def h3_sections(prompt):
    headings = list(_H3_HEADING.finditer(prompt))
    if tuple(match[1] for match in headings) != _H3_SECTIONS or headings[0].start() != 0:
        raise InvalidWorkshopDirections('Use the six H3 Ref2VA sections in order')
    ends = [match.start() for match in headings[1:]] + [len(prompt)]
    return {match[1]: prompt[match.end():end].strip() for match, end in zip(headings, ends, strict=True)}


def h3_required_times(details):
    return list(dict.fromkeys(line for line in details.splitlines() if (
        _H3_SCENE_POINT.match(line) or _H3_HOLD.match(line) or _H3_SPEECH.match(line)
        or _H3_ACTOR_POINT.match(line) or _H3_SHOT_CUT.match(line))))


async def rewrite_h3_prompt(config, draft, language, rules, protected, request_bytes, *, complete=None, checked_dialogue=False):
    """Let the model author the Ref2VA prompt while keeping verified facts intact."""
    original = h3_sections(draft)
    summary_lines = original['summary'].splitlines()
    details = original['detailed_description']
    facts = h3_required_times(details)
    appearance = [line for line in details.splitlines() if _H3_APPEARANCE.match(line)]
    exact_text = [*summary_lines, *filter(None, protected), *[line for line in rules.splitlines() if line.strip()]]
    skill = (builtin_skills() / H3_OFFICIAL_PROMPT_SKILL / 'SKILL.md').read_text(encoding='utf-8')
    instructions = (
        f'{skill}\n\nWrite the complete H3 Ref2VA character-replacement prompt in '
        f'{"Simplified Chinese" if language == "zh" else "English"}. '
        'Use the six draft headers exactly once and in the same order. Keep the subject_definitions content verbatim. '
        'Keep the verified replacement pairs and their scope from the draft summary verbatim inside the summary section. '
        'Include exactText verbatim and keep the timedFacts verbatim and in order in detailed_description. '
        'Keep each appearanceEdits line verbatim in detailed_description before the motion sequence. '
        'Apply a supplied facial close-up edit only in the source view it describes. Preserve its concrete edge, '
        'accessory and occlusion instructions without repeating them in the chronology or adding close-up edits elsewhere. '
        'Keep a supplied wide-shot composition once in the summary, scoped to its scene. In that view describe '
        'identity at the observed distance without adding portrait detail. Keep close-up detail in its own view. '
        'Treat full-body scale and optical matching as independent view-specific instructions. Keep scale cues '
        'only for distant full-length views. Preserve the supplied same-depth sharpness comparison, light transitions '
        'and motion-dependent blur only where observed. Do not extend them to another shot, change proportions, '
        'sharpen a face separately, or add blanket blur. Do not repeat these directions in the chronology. '
        'Organize motion as one chronological sequence from the opening through the final pose. Integrate the timed facts '
        'into that sequence without repeating the actions, advancing the onset, or adding any numeric cue. '
        'Keep each observed shot change as its own timed shot heading. Place it before actions at the same time. '
        'In a group cue, keep unselected neighbors in their observed place between the named subjects. '
        'For a crossing, describe which body stays in front with its own appearance and where the same selected '
        'body emerges. Apply the card to that selected body across the overlap. When several selected people are '
        'visible, keep the cast descriptions in their definitions and appearanceEdits. In the chronology, identify '
        'people by their subject tags; mention an appearance feature again only to disambiguate a particular reveal. '
        'Connect each visually confusable subject to its own visible target feature on that body. '
        'For coordinated movement, keep simultaneous poses on the same cue and preserve the source phase of '
        'each person, including reversals and recoveries. Use these specific poses in place of generic group motion. '
        'Treat a verified peak or landing as a state reached by the preceding motion. Keep people moving between '
        'observed cues as in the source video. A point cue does not establish a hold or a complete time range. '
        'Keep one short paragraph per phase. A timed fact already states the action: add only a missing simultaneous '
        'pose or visible target detail needed at that instant. Keep each shot at the source scale until its observed '
        'framing change. Keep continuous motion across the opening join on the same source clock. '
        'When one action changes into another, distinguish the end of the first action, the first visible movement of the next, '
        'and the resulting state where the evidence supports each. Write the release and next action as parts of one transition, '
        'with the same hands, objects and body tracks moving forward. A changed pose is the result of the action, not a reason to perform it again. '
        'Leave out only optional samples that restate a listed event. If an optional sample adds a necessary detail, fold that detail into '
        'the corresponding event without another timestamp. Do not append a second summary of the action sequence. '
        'Distinguish actual body movement, screen displacement and camera motion. Use the supplied clip clock. '
        'Keep the intensity and onset of expressions and eye movements from the source. Do not transfer expressions or gaze from pose sheets. '
        'When a verified source observation is a silent reaction, keep it silent and preserve the visible reaction. '
        'In the motion sequence, briefly link each newly visible region to the same target appearance from its first visible frame. '
        'Preserve the requested edit scope while visibility changes. Use the supplied appearanceEdits for the full visual inventory. '
        'At a reveal, name one distinctive target feature visible at that moment inside the edit region, such as the target hair silhouette '
        'on a turn or a target cuff when an arm passes in front. Use source appearance only for the locator in subject_definitions. '
        'Keep the timing cues prominent and omit redundant restatements. '
        'When the verified dialogue switches speakers, keep the outgoing speaker in the source listening role '
        'throughout the incoming speaker’s interval. Keep each supplied speaker ID bound to the same person and place the dialogue '
        'with the timed action it accompanies. Only quote words supplied by the input. '
        'The source selection time only identifies the person. Use pose evidence where it helps without restating the selection time. '
        'Use the draft as evidence. Preserve explicit user requests, the replacement region, reference roles, '
        'speaker assignments, original soundtrack and requested subtitle treatment. Return the full prompt only. '
    )
    if checked_dialogue:
        instructions += ('Keep speaker actions and lines only as supplied in timedFacts or in the explicit user edits. '
                         'Do not infer new speech, add speaker IDs, or repeat a turn elsewhere. ')
    if complete is None:
        instructions += 'For transport return a JSON object with one string field named prompt containing the full prompt. '
    instructions += '\nWorkshop prompt writer: h3\nVerified input:\n'
    payload = json.dumps(dict(draft=draft, rules=rules, exactText=exact_text, appearanceEdits=appearance,
                              timedFacts=facts), ensure_ascii=False)
    refs = set(_H3_REFERENCE.findall(draft))
    adapter = adapter_for(config) if complete is None else None
    budget = 12288 if deepseek_flash_chat(config) else 8192 if config and official_minimax_flash_chat(config) else 4096
    correction = ''
    for attempt in range(2):
        text = dict(type='text', text=correction + instructions + payload)
        if len(json.dumps([text], ensure_ascii=False).encode('utf-8')) > request_bytes:
            raise InvalidWorkshopDirections('H3 rewrite exceeds byte limit')
        try:
            request = ChatRequest(messages=({'role': 'user', 'content': [text]},),
                                  max_tokens=budget, json_object=complete is None, thinking=False)
            result = (await complete(request) if complete else await adapter.chat(config, request)).strip()
        except GenerationError as failure:
            if attempt or failure.details.providerCode != 'chat_output_length':
                raise
            budget *= 2
            continue
        try:
            if result.startswith('{'):
                value = json.loads(result)
                if not isinstance(value, dict) or not isinstance(value.get('prompt'), str):
                    raise InvalidWorkshopDirections('Return the complete H3 prompt in the prompt field')
                result = value['prompt'].strip()
            sections = h3_sections(result)
            if any(line not in sections['summary'] for line in summary_lines):
                raise InvalidWorkshopDirections('Keep the verified replacement pairs and scope in the H3 summary')
            if (len(result) > PROMPT_MAX_LENGTH or not all(sections.values())
                    or sections['subject_definitions'] != original['subject_definitions']
                    or set(_H3_REFERENCE.findall(result)) != refs
                    or any(line not in result for line in exact_text)):
                raise InvalidWorkshopDirections('Preserve the supplied subject definitions, references, and explicit edits')
            offset = 0
            details = sections['detailed_description']
            first_timed = details.find(facts[0]) if facts else len(details)
            if any(line not in details[:first_timed] for line in appearance):
                raise InvalidWorkshopDirections('Keep each person’s supplied appearance change before the motion sequence')
            for fact in facts:
                found = details.find(fact, offset)
                if found < 0 or details.count(fact) != 1:
                    raise InvalidWorkshopDirections('Keep each verified action and speech cue once, in the supplied order')
                offset = found + len(fact)
            if checked_dialogue:
                allowed = set(draft.splitlines()) | set(exact_text)
                if any(line not in allowed and _UNVERIFIED_SPEECH.search(line)
                       for line in result.splitlines()):
                    raise InvalidWorkshopDirections('Keep speech actions only in the supplied verified lines')
            return result
        except json.JSONDecodeError:
            if attempt:
                raise InvalidWorkshopDirections('Return complete JSON with the prompt body') from None
            correction = 'Return complete JSON with the prompt body.\n'
        except InvalidWorkshopDirections as failure:
            if attempt:
                raise
            correction = f'The previous prompt failed validation. {failure}.\n'


def image_part(image, *, max_edge=512, quality=82):
    image = image.convert('RGB')
    image.thumbnail((max_edge, max_edge))
    with BytesIO() as buffer:
        image.save(buffer, 'JPEG', quality=quality)
        data = base64.b64encode(buffer.getvalue()).decode('ascii')
    return dict(type='image_url', image_url=dict(url='data:image/jpeg;base64,' + data))


async def write_directions(config, task, payload, language, request_bytes, media_parts=(), *, complete=None, h3_image=False):
    ids = {entry['id'] for entry in payload['entries']}
    keyframe_labels = ({entry['id']: {track['label'] for track in entry['tracks']} for entry in payload['entries']}
                       if task == 'keyframe' else None)
    size = 360 if task == 'video' else 600
    task_instructions = _TASKS[task]
    if task == 'video':
        if payload.get('sceneMilestones'):
            task_instructions += ('The app preserves sceneMilestones in the final prompt. Keep your edits consistent with '
                                  'the preceding hold and onset, stop, occlusion order and reappearance described there. '
                                  'Do not paraphrase the cues or add motion during an observed hold. '
                                  'The verified input is evidence. Return only the directions field in your response. ')
        task_instructions += 'The app adds the lip-motion instruction. Omit mouth movements and dialogue timing from the directions. '
    elif task == 'keyframe' and h3_image:
        task_instructions = (
            h3_image_prompt_guidance(editing=True) + '\n\n' + task_instructions
            + 'For this integration the compiler supplies the source definitions, picture roles and fixed edit scope. '
              'Return the shared frame edit in direction and the per-person edits in people. '
              'Write a short edit brief for this exact photograph. In direction lead with source-specific framing and '
              'exposure cues, including picture borders or inset content when visible. Describe how the people and their '
              'surroundings share the photographed illumination: highlight rolloff, shadow density, reflected light and '
              'lens or motion softness. Relate the detail on selected people to nearby unselected people at the same depth. '
              'State only conditions visible in the still. '
              'In each people note prioritize what would change this instant if straightened or made symmetric: '
              'head tilt and expression, relative joints, which foot leads or supports weight, and the visible edge of a '
              'partly hidden hand, face or limb. Distinguish head tilt from gaze and feet that overlap in the image from '
              'feet standing side by side. Keep covered portions covered. Tie local brightness and edge sharpness to what '
              'is visible on the corresponding body in the original still. Preserve dark or soft faces as photographed. '
              'When visible, give the head size and its position relative to the neck and shoulder line in this camera view. '
              'Keep the same height and depth relationships between bodies. For an inserted face name what must stay '
              'low contrast, dark or soft at that position, as well as any original lit edge that identifies its orientation. '
              'Favor these local cues over adding general lighting adjectives. For shoes retain the original foot contact '
              'and shadow. Prioritize differences that would make an edited face look like a sharper or brighter photograph. '
              'The compiler presents this source pose before applying the target card. Supply appearance as a short '
              'noun phrase with one or two visible identity cues and, for a full-body edit, the dominant clothing cue. '
              'Favor distinguishing silhouettes or materials over inventories of garments, accessories and colors. '
              'When people have similar costumes, retain the visible feature that distinguishes each assigned card, '
              'such as an open neckline, a tied collar, a contrasting outer layer or shoes. State meaningful absences '
              'in the assigned card when a nearby person wears that feature and it could transfer to this body. '
              'Leave out incidental card details, alternative variants and features hidden at this angle. '
        )
    if task == 'keyframe' and payload.get('scope') == 'whole':
        task_instructions += (
            'The compiler already requires the full target physique from the assigned card. Mention any visible adjustment to '
            'shoulder width, torso volume, waist or limb thickness only where it affects the fit to the source posture or contact. '
        )
    fields = '"id":"<input id>","direction":"<text>"'
    if keyframe_labels is not None:
        fields += ',"people":{"<box label>":"<short edit note>"}'
        task_instructions += ('The people object must use every label in tracks exactly once and no other labels. '
                              'Use at most 280 characters per person. The compiler joins each note directly to that person’s card binding. ')
        if h3_image:
            fields += (',"appearance":{"<box label>":"<brief target appearance>"},'
                       '"preserve":[{"after":null,"note":"<unselected person to preserve>"}]')
            task_instructions += ('Use every supplied label in appearance. Keep each appearance under 100 characters, '
                                  'each people note under 150 characters, and the shared direction under 240 characters. '
                                  'List only visible unselected people that overlap or could be confused with selected bodies in preserve. '
                                  'Follow their screen order. Set after to the nearest marked box to their left, or null if none. '
                                  'Each note uses at most 100 characters to locate the person and keep their original pose, clothing, '
                                  'focus and occlusion where relevant. Start the note with that person’s visual locator. '
                                  'Include the original head or face landmark and the edge that separates that body from the adjacent box. '
                                  'For unselected people preserve their original identity, hair, clothes and softness as visible in the clean still. '
                                  'Use an empty array if no unselected person needs a cue. '
                                  'Do not repeat the unselected people in direction. ')
    instructions = (task_instructions + _COMMON +
        f'Write in {"Simplified Chinese" if language == "zh" else "English"}. '
        f'Return JSON only: {{"directions":[{{{fields}}}]}}. '
        f'Return each id exactly once. Each direction field must be a short paragraph of at most {size} characters.')
    instructions += f'\nWorkshop prompt writer: {task}\nVerified input:\n'
    text = dict(type='text', text=instructions + json.dumps(payload, ensure_ascii=False))
    parts = [text, *media_parts]
    if media_parts and len(json.dumps(parts, ensure_ascii=False).encode('utf-8')) > request_bytes:
        parts = [text]
    if len(json.dumps(parts, ensure_ascii=False).encode('utf-8')) > request_bytes:
        raise ValueError('Workshop writer request exceeds byte limit')
    minimum = 8192 if deepseek_flash_chat(config) else 4096 if config and official_minimax_flash_chat(config) else 1024
    keyframe_budget = sum(256 + 200 * len(labels) for labels in keyframe_labels.values()) if keyframe_labels is not None else 0
    budget = min(8192, max(minimum, len(ids) * 420, keyframe_budget))
    adapter = adapter_for(config) if complete is None else None
    for attempt in range(2):
        try:
            request = ChatRequest(messages=({'role': 'user', 'content': parts},), max_tokens=budget,
                                  json_object=True, thinking=False)
            result = await complete(request) if complete else await adapter.chat(config, request)
        except GenerationError as failure:
            if attempt or failure.details.providerCode != 'chat_output_length':
                raise
            budget *= 2
            continue
        result = result.strip()
        fence = re.fullmatch(r'```(?:json)?\s*(.*?)\s*```', result, re.IGNORECASE | re.DOTALL)
        try:
            parsed = json.loads(fence[1] if fence else result)
        except json.JSONDecodeError:
            if attempt:
                raise
            continue
        try:
            return validate_directions(parsed, ids, size, keyframe_labels=keyframe_labels, compact_keyframe=h3_image)
        except InvalidWorkshopDirections as failure:
            if attempt:
                raise
            retry_text = dict(type='text', text=(
                f'The previous response failed validation: {failure}. Return a corrected JSON object. '
                + text['text']
            ))
            retry_parts = [retry_text, *parts[1:]]
            if len(json.dumps(retry_parts, ensure_ascii=False).encode('utf-8')) <= request_bytes:
                parts = retry_parts


def validate_directions(parsed, ids, size, *, keyframe_labels=None, compact_keyframe=False):
    if not isinstance(parsed, dict) or not isinstance(parsed.get('directions'), list):
        raise InvalidWorkshopDirections('Expected an object with a directions array')
    directions = {}
    for item in parsed['directions']:
        if not isinstance(item, dict):
            raise InvalidWorkshopDirections('Each direction must be an object')
        key = item.get('id')
        direction = item.get('direction')
        if not isinstance(key, str) or key not in ids or key in directions or not isinstance(direction, str):
            raise InvalidWorkshopDirections('Use each supplied ID once and provide a text direction')
        direction = ' '.join(direction.split())
        if not direction or len(direction) > size or _RESERVED.search(direction):
            raise InvalidWorkshopDirections(f'Each direction needs 1–{size} characters of prose without reference tags or section labels')
        entry = {'replacementDirection': direction}
        if keyframe_labels is not None:
            people = item.get('people')
            if not isinstance(people, dict) or people.keys() != keyframe_labels[key]:
                raise InvalidWorkshopDirections('Provide one edit note per supplied box label in people')
            if any(not isinstance(note, str) or not note.strip() or len(note) > 280 or _RESERVED.search(note)
                   for note in people.values()):
                raise InvalidWorkshopDirections('Box edit notes must contain 1–280 characters of prose without reference tags')
            entry['people'] = {label: ' '.join(note.split()) for label, note in people.items()}
            if compact_keyframe and (appearance := item.get('appearance')) is not None:
                if (not isinstance(appearance, dict) or appearance.keys() != keyframe_labels[key]
                        or any(not isinstance(note, str) or not note.strip() or len(note) > 100 or _RESERVED.search(note)
                               for note in appearance.values())):
                    raise InvalidWorkshopDirections('Provide one brief target appearance per box label, without reference tags')
                entry['appearance'] = {label: ' '.join(note.split()) for label, note in appearance.items()}
                preserved = item.get('preserve', [])
                if not isinstance(preserved, list) or len(preserved) > 12:
                    raise InvalidWorkshopDirections('Use a short array of unselected-person cues in preserve')
                entry['preserve'] = []
                for person in preserved:
                    after = person.get('after') if isinstance(person, dict) else None
                    note = person.get('note') if isinstance(person, dict) else None
                    if ((after is not None and (not isinstance(after, str) or after not in keyframe_labels[key]))
                            or not isinstance(note, str) or not note.strip() or len(note) > 100 or _RESERVED.search(note)):
                        raise InvalidWorkshopDirections('Use a known label or null and a brief note for each unselected person')
                    entry['preserve'].append({'after': after, 'note': ' '.join(note.split())})
        directions[key] = entry
    if directions.keys() != ids:
        raise InvalidWorkshopDirections('Provide directions for all supplied IDs')
    return directions
