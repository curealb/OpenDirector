from itertools import combinations
from uuid import uuid4

import pytest

from opendirector.domain.creation.canvas import GroupCanvasItem, TextCanvasItem
from opendirector.domain.creation.project import Project, ProjectSnapshot
from opendirector.domain.creation.run_layout import layout_storyboard


pytestmark = pytest.mark.cpu
PROJECT = Project(id=uuid4(), name='Storyboard')


def group(title, **kwargs):
    return GroupCanvasItem(id=uuid4(), projectId=PROJECT.id, kind='group', title=title, **kwargs)


def card(title, parent=None, **kwargs):
    return TextCanvasItem(id=uuid4(), projectId=PROJECT.id, kind='text', title=title,
                          binding={'role': 'empty', 'manualText': title}, parentId=parent, **kwargs)


def test_scene_columns_avoid_locked_descendant_overflow_without_mutating_inputs():
    locked = group('Existing', locked=True, position={'x': 120, 'y': 30})
    nested = group('Nested', parentId=locked.id, position={'x': 380, 'y': 10})
    overflow = card('Outside', nested.id, position={'x': 500, 'y': 0})
    project = ProjectSnapshot(project=PROJECT, canvasItems=(locked, nested, overflow))
    draft = [card('来源'), card('概览', width=480)]
    for index, seconds in enumerate((16, 24, 20)):
        scene = group(f'场 {index + 1} · {seconds} 秒', width=1600)
        draft.append(scene)
        draft.extend(card(f'{index * 4 + i:02}', scene.id) for i in range(1, 5))
    draft = tuple(draft)
    before = project.model_dump(), [item.model_dump() for item in draft]

    result = layout_storyboard(project, draft)
    assert result == layout_storyboard(project, draft)
    assert before == (project.model_dump(), [item.model_dump() for item in draft])
    assert [(n.id, n.title, n.binding, n.parentId) for n in result] == [
        (n.id, n.title, n.binding, n.parentId) for n in draft]
    source, overview, *scenes = [n for n in result if n.parentId is None]
    assert source.position.x == overview.position.x >= 120 + 380 + 500 + overflow.width
    assert overview.position.y >= source.position.y + source.height
    assert len(scenes) == 3
    for scene in scenes:
        assert scene.autoLayout is None
        assert scene.position.x >= overview.position.x + overview.width
        shots = [n for n in result if n.parentId == scene.id]
        assert len(shots) == 4 and len({s.position.y for s in shots}) == 1
        assert shots[-1].position.x + shots[-1].width <= scene.width
        assert all(s.position.y + s.height <= scene.height for s in shots)
        for a, b in zip(shots, shots[1:]):
            assert a.position.x + a.width <= b.position.x
    for a, b in zip(scenes, scenes[1:]):
        assert a.position.y + a.height <= b.position.y


def test_wrapped_rows_keep_both_037_shots_and_clear_the_tallest_card():
    scene = group('粗剪', width=830)
    cards = tuple(card(f'{37 if i == 38 else i:03}', scene.id, height=420 if i == 1 else 180)
                  for i in range(1, 61))
    draft = (card('来源'), card('概览'), scene, *cards)
    _, _, packed, *shots = layout_storyboard(ProjectSnapshot(project=PROJECT), draft)
    assert [s.id for s in shots] == [c.id for c in cards]
    assert [s.title for s in shots[36:38]] == ['037', '037']
    assert shots[0].position.y == shots[1].position.y < shots[2].position.y
    positions = [(s.position.y, s.position.x) for s in shots]
    assert positions == sorted(positions)
    assert all(0 <= s.position.x <= packed.width - s.width for s in shots)
    for a, b in combinations(shots, 2):
        assert a.position.y + a.height <= b.position.y or a.position.x + a.width <= b.position.x
    assert shots[-1].position.y + shots[-1].height <= packed.height


def test_rejects_conflicting_ids_and_membership_in_an_existing_group():
    existing = group('Existing')
    project = ProjectSnapshot(project=PROJECT, canvasItems=(existing,))
    scene = group('New')
    draft = (card('Source'), card('Summary'), scene, card('01', scene.id))
    for invalid in (existing, draft[-1], card('02', existing.id), group('Nested', parentId=scene.id),
                    card('Hidden', visible=False), card('Locked', locked=True), group('Run', autoLayout='run')):
        with pytest.raises(ValueError):
            layout_storyboard(project, (*draft, invalid))
