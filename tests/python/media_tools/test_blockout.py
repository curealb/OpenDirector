import numpy as np
import pytest

from opendirector.media import blockout
from opendirector.media.blockout import (Camera, component_box, decode_mask, depth_ratio, frame_poses, held_objects,
                                         keyframes_of, render_frame, scene_proxy, smooth_series, square_intrinsics)
from opendirector.media.rasterizer import face_normals, project, rasterize

pytestmark = pytest.mark.cpu

K = np.array([[40.0, 0, 20], [0, 40.0, 15], [0, 0, 1]])


def reference(vertices, faces, intrinsics, width, height):
    depth = np.full((height, width), np.inf)
    owner = np.full((height, width), -1)
    ambiguous = np.zeros((height, width), dtype=bool)
    for index, face in enumerate(faces):
        corners = vertices[face]
        (x0, y0), (x1, y1), (x2, y2) = project(corners, intrinsics) - 0.5
        area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
        for v in range(height):
            for u in range(width):
                w0 = ((x1 - u) * (y2 - v) - (x2 - u) * (y1 - v)) / area
                w1 = ((x2 - u) * (y0 - v) - (x0 - u) * (y2 - v)) / area
                w2 = 1 - w0 - w1
                if min(w0, w1, w2) < -1e-6:
                    continue
                if min(w0, w1, w2) < 1e-6:
                    ambiguous[v, u] = True
                z = 1 / (w0 / corners[0, 2] + w1 / corners[1, 2] + w2 / corners[2, 2])
                if z < depth[v, u]:
                    depth[v, u], owner[v, u] = z, index
    return depth, owner, ambiguous


def test_rasterizer_matches_a_per_pixel_reference_on_random_triangles():
    rng = np.random.default_rng(7)
    centers = rng.uniform([-0.6, -0.45, 1.0], [0.6, 0.45, 3.0], (40, 3))
    vertices = (centers[:, None, :] + rng.normal(0, 0.25, (40, 3, 3))).reshape(-1, 3)
    vertices[:, 2] = np.abs(vertices[:, 2]) + 0.3
    faces = np.arange(120).reshape(40, 3)
    raster = rasterize(vertices, faces, K, 40, 30)
    depth, owner, ambiguous = reference(vertices, faces, K, 40, 30)
    clear = ~ambiguous
    assert (raster.triangle[clear] >= 0).sum() > 300
    assert np.array_equal(raster.triangle[clear] >= 0, owner[clear] >= 0)
    covered = clear & (owner >= 0)
    assert np.allclose(raster.depth[covered], depth[covered], rtol=1e-4)
    assert np.array_equal(raster.triangle[covered], owner[covered])


def test_rasterizer_interpolates_depth_in_perspective_and_keeps_the_nearest_surface():
    plane = np.array([[-2.0, -2, 2], [2, -2, 6], [-2, 2, 2], [2, 2, 6]])
    near_card = np.array([[-0.2, -0.2, 1.5], [0.2, -0.2, 1.5], [0, 0.2, 1.5]])
    vertices = np.concatenate([plane, near_card])
    faces = np.array([[4, 5, 6], [0, 1, 2], [1, 3, 2]])
    raster = rasterize(vertices, faces, K, 40, 30)
    assert raster.triangle[15, 20] == 0 and raster.depth[15, 20] == pytest.approx(1.5, rel=1e-5)
    u = 30
    ray = (u + 0.5 - 20) / 40
    assert raster.triangle[15, u] in (1, 2)
    plane_depth = 4 / (1 - ray)
    assert raster.depth[15, u] == pytest.approx(plane_depth, rel=1e-4)


def test_rasterizer_drops_triangles_reaching_behind_the_camera_and_accepts_no_triangles():
    vertices = np.array([[-1.0, -1, 2], [1, -1, 2], [0, 1, -1]])
    assert (rasterize(vertices, np.array([[0, 1, 2]]), K, 40, 30).triangle < 0).all()
    empty = rasterize(np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64), K, 40, 30)
    assert empty.depth.shape == (30, 40) and np.isinf(empty.depth).all()


def test_face_normals_face_the_camera():
    vertices = np.array([[0.0, 0, 2], [1, 0, 2], [0, 1, 2]])
    assert face_normals(vertices, np.array([[0, 1, 2]]))[0] == pytest.approx([0, 0, -1])
    assert face_normals(vertices, np.array([[0, 2, 1]]))[0] == pytest.approx([0, 0, -1])


def yaw(degrees):
    angle = np.radians(degrees)
    return np.array([[np.cos(angle), 0, np.sin(angle)], [0, 1, 0], [-np.sin(angle), 0, np.cos(angle)]])


def test_frame_poses_interpolate_rotation_and_camera_center_between_estimates():
    first = np.concatenate([np.eye(3), np.zeros((3, 1))], 1)
    rotation = yaw(90)
    center = np.array([2.0, 0, 0])
    second = np.concatenate([rotation, (-rotation @ center)[:, None]], 1)
    poses = frame_poses([1, 5], [first, second], 7)
    assert np.allclose(poses[0][0], np.eye(3)) and np.allclose(poses[1][0], np.eye(3))
    middle_rotation, middle_translation = poses[3]
    assert np.allclose(middle_rotation, yaw(45))
    assert np.allclose(-middle_rotation.T @ middle_translation, [1, 0, 0])
    assert np.allclose(poses[6][0], rotation) and np.allclose(poses[5][1], second[:, 3])


def test_square_intrinsics_use_the_longer_side_focal_length_at_the_target_size():
    matrix = np.array([[300.0, 0, 50], [0, 240, 25], [0, 0, 1]])
    assert square_intrinsics(matrix, (100, 50), (200, 100)).tolist() == [[600, 0, 100], [0, 600, 50], [0, 0, 1]]
    assert square_intrinsics(matrix, (50, 100), (50, 100))[0, 0] == 240


def test_keyframes_spread_over_the_estimated_frames():
    assert keyframes_of(5) == [0, 1, 2, 3, 4]
    assert keyframes_of(100, 4) == [0, 33, 66, 99]


def rle(mask):
    flat = mask.T.ravel()
    changes = np.flatnonzero(np.diff(flat.astype(np.int8))) + 1
    edges = np.concatenate([[0], changes, [flat.size]])
    counts = np.diff(edges).tolist()
    return counts if not flat[0] else [0, *counts]


def test_masks_decode_column_major_and_boxes_ignore_stray_parts():
    mask = np.zeros((20, 30), dtype=bool)
    mask[3:15, 5:12] = True
    mask[18, 27] = True
    counts = rle(mask)
    assert np.array_equal(decode_mask(counts, 30, 20), mask)
    assert component_box(counts, 30, 20) == (5.0, 3.0, 11.0, 14.0)
    column = np.zeros((20, 30), dtype=bool)
    column[17:20, 3] = True
    column[0:4, 4] = True
    assert component_box(rle(column), 30, 20) == (4.0, 0.0, 4.0, 3.0)
    assert component_box([600], 30, 20) is None


def test_scene_proxy_cuts_out_people_low_confidence_pixels_and_depth_steps():
    width, height = 64, 48
    camera = Camera(np.array([[50.0, 0, 32], [0, 50, 24], [0, 0, 1]]), np.eye(3), np.zeros(3))
    depth = np.full((height, width), 4.0)
    depth[:, 40:] = 2.0
    confidence = np.full((height, width), 3.0)
    confidence[:8] = 1.0
    people = np.zeros((height, width), dtype=bool)
    people[20:40, 10:20] = True
    scene = scene_proxy([depth], [people], [camera], [0], [confidence])
    raster = rasterize(scene.vertices, scene.faces, camera.intrinsics, width, height)
    covered = raster.triangle >= 0
    assert covered[30, 30] and covered[30, 50]
    assert not covered[2, 30] and not covered[30, 15]
    assert not covered[30, 38:42].all()
    assert raster.depth[30, 30] == pytest.approx(4.0, rel=0.02) and raster.depth[30, 50] == pytest.approx(2.0, rel=0.02)
    assert (scene.keyframes == 0).all() and np.allclose(np.linalg.norm(scene.normals, axis=1), 1)


def test_held_objects_are_what_is_near_a_person_and_not_behind_them():
    depth = np.full((40, 40), 5.0)
    mask = np.zeros((40, 40), dtype=bool)
    mask[10:30, 15:25] = True
    depth[mask] = 2.0
    depth[18:22, 25:27] = 1.5
    depth[18:22, 2:5] = 1.5
    held = held_objects(depth, mask)
    assert held[20, 26] and held[20, 20]
    assert not held[20, 3] and not held[5, 20] and not held[20, 30]
    assert not held_objects(depth, np.zeros((40, 40), dtype=bool)).any()


def test_depth_ratio_reads_the_person_pixels_the_body_covers():
    depth = np.full((10, 10), 3.0)
    mask = np.zeros((10, 10), dtype=bool)
    mask[1:9, 1:9] = True
    body = np.full((10, 10), np.inf)
    body[2:8, 2:8] = 1.5
    assert depth_ratio(depth, mask, body) == (2.0, 36)
    body[:] = np.inf
    body[4, 4] = 1.0
    assert depth_ratio(depth, mask, body) is None


def test_smooth_series_drops_a_lone_outlier_and_interpolates_between_measurements():
    series = smooth_series([0, 2, 4, 6, 8], [1.0, 1.0, 5.0, 1.0, 1.0], 10)
    assert np.allclose(series, 1.0)
    assert np.allclose(smooth_series([2, 6], [1.0, 3.0], 9, window=0), [1, 1, 1, 1.5, 2, 2.5, 3, 3, 3])
    assert np.isnan(smooth_series([], [], 3)).all()


def box(center, half):
    corners = np.array([[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], dtype=float) * half + center
    faces = np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1],
                      [2, 3, 7], [2, 7, 6], [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3]])
    return corners, faces


def test_render_frame_shades_the_scene_gray_and_tests_body_depth_against_it():
    width, height = 64, 48
    camera = Camera(np.array([[50.0, 0, 32], [0, 50, 24], [0, 0, 1]]), np.eye(3), np.zeros(3))
    wall = np.full((height, width), 3.0)
    scene = scene_proxy([wall], [np.zeros((height, width), dtype=bool)], [camera], [0])
    front, faces = box(np.array([-0.6, 0, 2.0]), np.array([0.3, 0.3, 0.1]))
    behind, _ = box(np.array([0.6, 0, 4.0]), np.array([0.3, 0.3, 0.1]))
    image = render_frame(scene, [(front, blockout.PEOPLE[0]), (behind, blockout.PEOPLE[1])], faces, camera, width, height)
    red, green, blue = image[24, 22].astype(int)
    assert red > 150 and green < 80 and blue < 80
    gray = image[24, 47].astype(int)
    assert gray.max() - gray.min() < 12 and gray.min() > 100
    empty = render_frame(scene, [], faces, Camera(camera.intrinsics, yaw(180), np.zeros(3)), width, height)
    assert (np.abs(empty.astype(int) - np.round(blockout.BACKGROUND * 255)).max(axis=2) <= 1).all()
