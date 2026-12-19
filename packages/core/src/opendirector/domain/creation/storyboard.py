from uuid import UUID, uuid5

from pydantic import Field

from ..projects import ProjectError
from .base import Contract, Identifier, digest
from .canvas import GroupCanvasItem, TextCanvasItem
from .commands import MAX_BATCH_OPERATIONS, BatchPayload
from .contract_messages import contract_text
from .project import ProjectSnapshot
from .run_layout import layout_storyboard, storyboard_parts
from .validation import BatchPreview, ContractError


class Citation(Contract):
    assetId: UUID = Field(description='Registered source document.')
    locator: Identifier = Field(description='Paragraph, sheet cell or line range.')


class Shot(Contract):
    number: Identifier = Field(description='Original label, including leading zeros and repeats.')
    durationMs: int = Field(strict=True, gt=0, le=2**31 - 1, description='Estimated duration in milliseconds.')
    text: str = Field(pattern=r'\S', description="Picture, dialogue and sound in the user's language.")
    sources: tuple[Citation, ...] = Field(min_length=1, description='Ordered supporting passages.')


class Scene(Contract):
    title: Identifier = Field(description='Scene heading.')
    shots: tuple[Shot, ...] = Field(min_length=1, description='Shots in playback order.')


class Storyboard(Contract):
    title: Identifier = Field(description='Title for the overview card.')
    overview: str = Field(pattern=r'\S', description='Story and assumptions.')
    scenes: tuple[Scene, ...] = Field(min_length=1, description='Scenes in playback order.')


def storyboard_error(code):
    return ProjectError(contract_text(code), code=code)


def timed(title, ms):
    return f'{title} · {ms / 1000:.3f}'.rstrip('0').rstrip('.') + ' s'


def confirmed_storyboard(raw: str, version: UUID):
    batch = BatchPreview.model_validate_json(raw)
    fingerprint = digest(batch)
    if uuid5(batch.projectId, fingerprint) != version:
        raise storyboard_error('storyboard_draft')
    operations = batch.payload.operations
    if any(op.type != 'canvas.show' for op in operations):
        raise storyboard_error('storyboard_draft')
    items = [op.payload.item for op in operations]
    storyboard_parts(items)
    for item in items:
        if item.projectId != batch.projectId or isinstance(item, TextCanvasItem) and (
            item.binding.role != 'empty' or not item.binding.manualText or item.binding.draftSpec
        ):
            raise storyboard_error('storyboard_draft')
    return batch.payload, fingerprint


class ShotChange(Contract):
    itemId: UUID = Field(description='Placed shot ID in the confirmed storyboard.')
    text: str = Field(pattern=r'\S', description='Full proposed Markdown, including source notes.')
    resolvedRevision: int | None = Field(default=None, strict=True, gt=0,
        description='Current shot revision whose text conflict the user clarified.')


class StoryboardRevision(Contract):
    changes: tuple[ShotChange, ...] = Field(min_length=1, max_length=12, description='Text changes in this review.')


def storyboard_diff(project: ProjectSnapshot, payload: BatchPayload, revision: StoryboardRevision, read_text):
    shots = {op.payload.item.id: op.payload.item for op in payload.operations if op.payload.item.parentId}
    if not shots or any(item.projectId != project.project.id for item in shots.values()):
        raise storyboard_error('storyboard_draft')
    proposals = {change.itemId: change for change in revision.changes}
    if len(proposals) != len(revision.changes) or not proposals.keys() <= shots.keys():
        raise storyboard_error('storyboard_revision')
    items = {item.id: item for item in project.canvasItems}
    changes = []
    for key, original in shots.items():
        if key not in proposals or proposals[key].text == original.binding.manualText:
            continue
        row = _compare_shot(original, proposals[key], items, read_text)
        if row is not None:
            changes.append(row)
    return dict(projectId=str(project.project.id), eventCursor=project.eventCursor, changes=changes)


def _compare_shot(original: TextCanvasItem, change: ShotChange, items, read_text):
    proposed = change.text
    row = dict(itemId=str(original.id), title=original.title, base=original.binding.manualText,
               proposed=proposed, status='unavailable')
    item = items.get(original.id)
    if not isinstance(item, TextCanvasItem):
        return row
    chain = [item]
    while chain[-1].parentId:
        chain.append(items[chain[-1].parentId])
    if not all(node.visible for node in chain):
        return row
    binding = item.binding
    if binding.role == 'empty' and not binding.draftSpec:
        current = binding.manualText or ''
    elif binding.role == 'material' and binding.objectRef.kind == 'text':
        current = read_text(binding.objectRef.assetId)
        if current is None:
            return row
    else:
        return row
    if current == proposed:
        return None
    row.update(current=current, position=item.position.model_dump(),
               parentId=str(item.parentId) if item.parentId else None)
    if any(node.locked for node in chain):
        row['status'] = 'locked'
    elif item.title != original.title or item.parentId != original.parentId:
        row['status'] = 'conflict'
    elif (binding != original.binding or change.resolvedRevision is not None) and (
        change.resolvedRevision != item.revision
    ):
        row.update(status='conflict', currentRevision=item.revision)
    else:
        row.update(status='review', expectedVersion=f'canvas_item:{item.id}:{item.revision}')
    return row


def prepare_storyboard(project: ProjectSnapshot, plan: Storyboard, shot: int | None = None):
    shots = [row for scene in plan.scenes for row in scene.shots]
    if len(shots) + len(plan.scenes) + 2 > MAX_BATCH_OPERATIONS:
        raise storyboard_error('storyboard_limit')
    if shot is not None and not 1 <= shot <= len(shots):
        raise storyboard_error('storyboard_range')
    assets = {a.id: a for a in project.assets if a.kind in ('file', 'text')}
    ids = dict.fromkeys(ref.assetId for row in shots for ref in row.sources)
    if not ids.keys() <= assets.keys():
        raise storyboard_error('storyboard_source')
    labels = {key: index for index, key in enumerate(ids, 1)}
    sources = [dict(assetId=str(key), name=assets[key].name, revision=assets[key].revision,
                    fingerprint=assets[key].fingerprint) for key in ids]
    pid = project.project.id
    seed = uuid5(pid, f'storyboard:{project.eventCursor}:{digest(plan)}')
    draft = []

    def node():
        return dict(projectId=pid, id=uuid5(seed, str(len(draft))))

    def card(title, text, parent=None):
        draft.append(TextCanvasItem(**node(), kind='text', title=title, parentId=parent,
                                    binding=dict(role='empty', manualText=text)))

    total = sum(row.durationMs for row in shots)
    card(sources[0]['name'], '\n\n'.join(f"{i}. {s['name']} · {s['assetId']}" for i, s in enumerate(sources, 1)))
    card(timed(plan.title, total), plan.overview)
    scenes = []
    for scene in plan.scenes:
        duration = sum(row.durationMs for row in scene.shots)
        group = GroupCanvasItem(**node(), kind='group', width=1600, title=timed(scene.title, duration))
        draft.append(group)
        scenes.append(dict(id=str(group.id), title=scene.title, shotCount=len(scene.shots),
                           durationMs=duration, firstShot=scene.shots[0].model_dump(mode='json')))
        for row in scene.shots:
            notes = [f'[{labels[ref.assetId]}] {ref.locator}' for ref in row.sources]
            card(timed(row.number, row.durationMs), '\n\n'.join([row.text, *notes]), group.id)

    try:
        placed = layout_storyboard(project, tuple(draft))
    except ContractError as error:
        raise storyboard_error(error.issue.code) from error
    batch = BatchPreview(projectId=pid, eventCursor=project.eventCursor, payload=dict(operations=[
        dict(type='canvas.show', payload=dict(item=item, positionSpace='parent' if item.parentId else 'canvas'))
        for item in placed]))
    result = dict(version=str(uuid5(pid, digest(batch))), projectId=str(pid), eventCursor=project.eventCursor)
    if shot is not None:
        item = [item for item in placed if item.parentId][shot - 1]
        return batch, dict(result, index=shot, shot=shots[shot - 1].model_dump(mode='json'),
                    **item.model_dump(mode='json', include={'id', 'parentId', 'position'}))
    for summary, item in zip(scenes, (item for item in placed if item.kind == 'group'), strict=True):
        summary['position'] = item.position.model_dump()
    return batch, dict(result, title=plan.title, overview=plan.overview, sources=sources,
                shotCount=len(shots), durationMs=total, scenes=scenes)
