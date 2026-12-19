"""Skill snapshots retain real resources without following external aliases."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from opendirector.agent.skill_snapshot import prepare_skills, copy_skill_tree, _copy_path
from opendirector.agent.tools import runtime_instructions
from opendirector.domain.projects import ProjectError
from opendirector.installation import builtin_skills
from process_helpers import directory_link


pytestmark = pytest.mark.cpu


@pytest.mark.parametrize('component', ['.agents', '.agents/skills'])
def test_reused_snapshot_rejects_reparse_directories_before_removal(tmp_path, monkeypatch, component):
    work = tmp_path / 'work'
    root = work / '.agents/skills'
    root.mkdir(parents=True)
    retained = root / 'retained.txt'
    retained.write_text('retained')
    original = Path.lstat
    def reparse_info(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path == work / component:
            return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
        return info
    monkeypatch.setattr(Path, 'lstat', reparse_info)
    with pytest.raises(ProjectError, match='技能快照目录'):
        prepare_skills(work, [])
    assert retained.read_text() == 'retained'


def test_long_skill_resources_are_copied_but_external_directory_aliases_are_not(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    entry = source / 'SKILL.md'
    entry.write_text('---\nname: example\ndescription: Fixture\n---\nRead the resource')
    (source / 'assets').mkdir()
    resource = 'r' * 100 + '.txt'
    (source / 'assets' / resource).write_bytes(b'actual resource')
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'private.txt').write_text('private')
    directory_link(source / 'escape', outside)
    work = tmp_path / ('w' * max(1, 195 - len(str(tmp_path))))
    roots = prepare_skills(work, [{'name': 'example', 'filePath': str(entry)}])
    copied = roots[0] / 'assets' / resource
    assert len(str(copied)) > 260
    assert Path(_copy_path(copied)).read_bytes() == b'actual resource'
    assert not (roots[0] / 'escape').exists()
    assert (outside / 'private.txt').read_text() == 'private'


def test_secondary_native_skill_copy_keeps_long_resources_and_rejects_aliases(tmp_path):
    source = tmp_path / ('s' * max(1, 190 - len(str(tmp_path))))
    source.mkdir()
    resource = source / ('r' * 100 + '.json')
    Path(_copy_path(resource)).write_bytes(b'{"resource":"actual bytes"}')
    outside = tmp_path / 'outside'; outside.mkdir()
    (outside / 'private.txt').write_bytes(b'private')
    directory_link(source / 'escape', outside)
    private = tmp_path / ('d' * max(1, 190 - len(str(tmp_path))))
    copy_skill_tree(source, private)
    assert len(str(resource)) > 260 and len(str(private / resource.name)) > 260
    assert Path(_copy_path(private / resource.name)).read_bytes() == Path(_copy_path(resource)).read_bytes()
    assert not (private / 'escape').exists()
    assert (outside / 'private.txt').read_bytes() == b'private'


def test_storyboard_prompt_routes_shot_lists_to_screenplay():
    prompt = ' '.join(runtime_instructions('default').split())
    assert 'XLSX/CSV shot list, use the screenplay skill' in prompt


def test_screenplay_snapshot_keeps_shot_list_checks_and_preview_boundary(tmp_path):
    source = builtin_skills() / 'screenplay' / 'SKILL.md'
    snapshot, = prepare_skills(tmp_path, [{'name': 'screenplay', 'filePath': str(source)}])
    rules = ' '.join((snapshot / 'SKILL.md').read_text(encoding='utf-8').split())

    assert 'If a shot list exists, follow its order' in rules
    assert 'Skip totals and unrelated sheets' in rules
    assert 'original shot IDs, leading zeros and repeated rows' in rules
    assert 'Map sound cues across their start and end shots' in rules
    assert '3.5 Chinese characters or 2.5 English words per second' in rules
    assert 'Group only unresolved choices' in rules
    assert 'one clarification with sources' in rules
    assert 'opendirector canvas storyboard-preview --file plan.json' in rules
    assert 'counting from 1 across all scenes' in rules
    assert 'Wait for explicit placement approval for that version' in rules
    assert 'canvas storyboard-place --file draft.json --confirmed-version VERSION' in rules
    assert 'preview again and request fresh approval' in rules
    assert '[opendirector-canvas]: #PROJECT_ID/SCENE_ID/SHOT_ID' in rules
    assert 'canvas storyboard-diff --draft draft.json --version VERSION --file changes.json' in rules
    assert 'currentRevision as resolvedRevision' in rules
    assert 'After explicit approval recheck the diff and stop on changes' in rules
    assert 'Never move, unlock or recreate nodes' in rules
    assert 'An answer revises the preview only' in rules
    assert 'separate confirmation of this version before placing text on the canvas' in rules
