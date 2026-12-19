"""Compile shot descriptions in local H3 picture order and check explicit picture slots."""
from collections import defaultdict
import re
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from .base import Contract, PositiveInt


PICTURE_MISMATCH = '提示词中的肖像编号与该片段的图片引用不匹配。'
PictureText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400,
                                               pattern=r'^[^<>\r\n]+$')]


class Person(Contract):
    source: PictureText = Field(description='Unique source performer description.')
    portrait: UUID = Field(description='Portrait asset ID in local picture order.')
    appearance: PictureText = Field(description='Verified target appearance.')


class Shot(Contract):
    visible: list[PositiveInt] = Field(description='Local one-based picture indices visible in this shot.')
    framing: PictureText = Field(description='Camera framing in the source.')
    background: PictureText = Field(description='Background in the source.')
    action: PictureText = Field(description='Original action and movement.')
    speaker: PositiveInt | None = Field(default=None, description='Visible speaker for this shot.')


class ReplacementPrompt(Contract):
    people: list[Person] = Field(min_length=1, description='Ordered source and target pairs.')
    shots: list[Shot] = Field(min_length=1, description='Inspected shots in playback order.')
    scope: Literal['face_only', 'head', 'appearance'] = Field(default='head', description='Appearance transfer boundary.')
    sourceAudio: bool = Field(default=True, strict=True, description='Keep synchronized speech and action timing.')


def pictures_match(text, count):
    return all(slot.isascii() and slot.isdigit() and len(slot) <= 4 and 1 <= int(slot) <= count
               for slot in re.findall(r'<Picture\s+([^>]*)>', text, re.I))


def segment_prompt(value, portrait_ids):
    if isinstance(value, str):
        if not value.strip() or not pictures_match(value, len(portrait_ids)):
            raise ValueError('Provide a nonempty prompt with valid local <Picture N> references.')
        return value
    data = ReplacementPrompt.model_validate(value)
    if [str(p.portrait) for p in data.people] != portrait_ids:
        raise ValueError('Each portrait must match its segment picture in the same order.')
    count = len(data.people)
    if len({' '.join(p.source.casefold().split()) for p in data.people}) != count:
        raise ValueError('Distinguish each source performer.')
    scope = {'face_only': 'face', 'head': 'face, hair and eyewear',
             'appearance': 'face, hair, eyewear, clothing and accessories'}[data.scope]
    people = dict(enumerate(data.people, 1))
    definitions = [f'<Subject {i}>: <Picture {i}>, {p.appearance}.' for i, p in people.items()]
    definitions.extend(f'<Subject {count+i}>: {p.source} in <Video 1>.' for i, p in people.items())
    summary = [f'Replace the {scope} of <Subject {count+i}> with that of <Subject {i}>.' for i in people]
    shots = []
    audio = (['Use the synchronized source audio in <Video 1> for speech timing and action rhythm.']
             if data.sourceAudio else ['No additional dialogue or sound effects.'])
    seen = set()
    for number, shot in enumerate(data.shots, 1):
        visible = shot.visible
        if len(set(visible)) != len(visible) or not set(visible) <= people.keys():
            raise ValueError(f'Shot {number} needs unique visible subject numbers in local picture order.')
        seen.update(visible)
        on = ', '.join(f'<Subject {count+i}> as <Subject {i}> ({people[i].appearance})' for i in visible)
        off = ', '.join(f'<Subject {count+i}>' for i in people if i not in visible)
        line = (f'[Shot {number}] Visible: {on or "none"}. Off-screen: {off or "none"}. '
                f'Source framing: {shot.framing}. Background: {shot.background}. Action: {shot.action}.')
        if shot.speaker is not None:
            if not data.sourceAudio or shot.speaker not in visible:
                raise ValueError(f'Shot {number} needs a visible speaker and synchronized source audio.')
            cue = f'Only <Subject {shot.speaker}> speaks in sync with the source.'
            for i in visible:
                if i != shot.speaker:
                    cue += f' <Subject {i}> listens and keeps their mouth still.'
            line += ' ' + cue
            audio.append(f'Shot {number}: {cue}')
        shots.append(line)
    if seen != people.keys():
        raise ValueError('Show every bound person in at least one shot.')
    return '\n\n'.join(['subject_definitions:\n' + '\n'.join(definitions), 'summary:\n' + '\n'.join(summary),
                        'retention_analysis:\nPreserve the source performance, cuts and all unassigned details.',
                        'detailed_description:\n' + '\n'.join(shots), 'overall_soundscape:\n' + '\n'.join(audio),
                        'non_diegetic_music:\nNo additional music.'])


def invalid_pictures(snapshot):
    members = {key for g in snapshot.canvasItems if g.kind == 'group' and g.runPlan for key in g.runPlan.by_item()}
    if not members:
        return {}
    items = {item.id: item for item in snapshot.canvasItems}
    pictures = defaultdict(list)
    for ref in snapshot.references:
        if not ref.active or ref.role != 'reference':
            continue
        source = ref.source if ref.binding == 'pinned' else items.get(ref.source.id)
        if source and source.kind == 'image':
            pictures[ref.targetSpecId].append((ref.order, ref.id, ref.source))
    specs = {spec.id: spec for spec in snapshot.generationSpecs}
    errors = {}
    for key in members:
        item = items.get(key)
        if not item or item.binding.role != 'generation':
            continue
        spec = specs[item.binding.objectRef.id]
        text = ''.join(p.text for p in spec.promptContent or () if p.type == 'text')
        refs = sorted(pictures[spec.id])
        if not all(pictures_match(value, len(refs)) for value in (spec.prompt, text)):
            errors[key] = (spec.prompt, text, refs)
    return errors
