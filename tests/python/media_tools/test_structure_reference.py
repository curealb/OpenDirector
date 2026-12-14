import pytest
from PIL import Image

from opendirector.domain.providers.capabilities import Tracks
from opendirector.domain.projects import ProjectError
from opendirector.media.structure_reference import SCENE, SUBJECTS, structure_frame, subject_colors, write_structure_reference

pytestmark = [pytest.mark.cpu, pytest.mark.ready]

WIDTH, HEIGHT = 32, 16
LEFT = (0, 8 * HEIGHT, 24 * HEIGHT)
RIGHT = (24 * HEIGHT, 8 * HEIGHT)


def depth_frames(folder, count, shade=96):
    folder.mkdir()
    paths = []
    for index in range(count):
        paths.append(folder / f'{index:05d}.png')
        Image.new('L', (WIDTH, HEIGHT), shade).save(paths[-1])
    return paths


def tint(pixel):
    return max(range(len(SUBJECTS)), key=lambda index: -sum((a - b) ** 2 for a, b in zip(pixel, SUBJECTS[index])))


def is_gray(pixel):
    return max(pixel) - min(pixel) < 8


def test_colours_follow_identities_in_order_of_first_appearance():
    colors = subject_colors(((7,), (7, 3), (3, 11)))
    assert list(colors) == [7, 3, 11] and [colors[key] for key in (7, 3, 11)] == list(SUBJECTS[:3])
    assert subject_colors((tuple(range(len(SUBJECTS) + 1)),))[len(SUBJECTS)] == SUBJECTS[0]


def test_one_identity_keeps_its_colour_when_its_position_among_instances_changes(tmp_path):
    tracks = Tracks(WIDTH, HEIGHT, 24.0, ((LEFT, RIGHT), (RIGHT, LEFT)), ((5, 9), (9, 5)))
    write_structure_reference(depth_frames(tmp_path / 'depth', 2), tracks, tmp_path / 'out')
    first, second = (Image.open(tmp_path / 'out' / f'{index:05d}.png').convert('RGB') for index in range(2))
    assert tint(first.getpixel((3, 8))) == tint(second.getpixel((3, 8))) == 0
    assert tint(first.getpixel((28, 8))) == tint(second.getpixel((28, 8))) == 1
    assert is_gray(first.getpixel((16, 8)))


def test_every_depth_frame_is_rendered_and_untracked_frames_keep_the_scene(tmp_path):
    tracks = Tracks(WIDTH, HEIGHT, 24.0, ((LEFT,), ()))
    write_structure_reference(depth_frames(tmp_path / 'depth', 3), tracks, tmp_path / 'out')
    frames = [Image.open(path).convert('RGB') for path in sorted((tmp_path / 'out').glob('*.png'))]
    assert len(frames) == 3 and all(frame.size == (WIDTH, HEIGHT) for frame in frames)
    assert tint(frames[0].getpixel((3, 8))) == 0 and not is_gray(frames[0].getpixel((3, 8)))
    assert all(is_gray(frame.getpixel((3, 8))) for frame in frames[1:])
    with pytest.raises(ProjectError):
        write_structure_reference([], tracks, tmp_path / 'empty')


def test_relief_is_neutral_with_nearer_surfaces_lighter_and_depth_steps_outlined():
    step = Image.new('L', (64, 32), 40)
    step.paste(200, (32, 0, 64, 32))
    frame = structure_frame(step, [])
    far, near, edge = frame.getpixel((8, 16)), frame.getpixel((56, 16)), frame.getpixel((31, 16))
    assert is_gray(far) and is_gray(near) and near[0] > far[0] + 30
    assert edge[0] < far[0]
    assert all(value <= limit for value, limit in zip(near, SCENE))


def test_a_mask_of_another_size_is_fitted_to_the_depth_frame():
    mask = Image.new('L', (16, 8), 0)
    mask.paste(255, (0, 0, 8, 8))
    frame = structure_frame(Image.new('L', (64, 32), 96), [(SUBJECTS[1], mask)])
    assert tint(frame.getpixel((12, 16))) == 1 and is_gray(frame.getpixel((52, 16)))
