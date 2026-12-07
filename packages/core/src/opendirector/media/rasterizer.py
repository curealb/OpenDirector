from dataclasses import dataclass

import numpy as np

NEAR = 1e-3
CANDIDATES_PER_PASS = 1 << 20


@dataclass(frozen=True)
class Raster:
    depth: np.ndarray
    triangle: np.ndarray


def project(points: np.ndarray, intrinsics: np.ndarray) -> np.ndarray:
    z = points[:, 2]
    return np.stack([intrinsics[0, 0] * points[:, 0] / z + intrinsics[0, 2],
                     intrinsics[1, 1] * points[:, 1] / z + intrinsics[1, 2]], axis=1)


def rasterize(vertices: np.ndarray, faces: np.ndarray, intrinsics: np.ndarray, width: int, height: int) -> Raster:
    vertices = np.asarray(vertices, dtype=np.float64)
    faces = np.asarray(faces, dtype=np.int64)
    depth = np.full(height * width, np.inf, dtype=np.float32)
    triangle = np.full(height * width, -1, dtype=np.int64)
    if not len(faces):
        return Raster(depth.reshape(height, width), triangle.reshape(height, width))
    corners = vertices[faces]
    front = (corners[:, :, 2] > NEAR).all(axis=1)
    ids = np.nonzero(front)[0]
    corners = corners[front]
    pixels = project(corners.reshape(-1, 3), intrinsics).reshape(-1, 3, 2) - 0.5
    x, y, z = pixels[:, :, 0], pixels[:, :, 1], corners[:, :, 2]
    area = (x[:, 1] - x[:, 0]) * (y[:, 2] - y[:, 0]) - (x[:, 2] - x[:, 0]) * (y[:, 1] - y[:, 0])
    x0 = np.maximum(np.ceil(x.min(axis=1)), 0)
    x1 = np.minimum(np.floor(x.max(axis=1)), width - 1)
    y0 = np.maximum(np.ceil(y.min(axis=1)), 0)
    y1 = np.minimum(np.floor(y.max(axis=1)), height - 1)
    keep = (np.abs(area) > 1e-12) & (x1 >= x0) & (y1 >= y0)
    ids, x, y, z, area = ids[keep], x[keep], y[keep], z[keep], area[keep]
    x0, y0, x1, y1 = x0[keep], y0[keep], x1[keep], y1[keep]
    coefficients = _plane_coefficients(x, y, z, area, x0, y0)
    columns = _bucket(x1 - x0 + 1)
    rows = _bucket(y1 - y0 + 1)
    left, top = x0.astype(np.int64), y0.astype(np.int64)
    found_pixel, found_depth, found_triangle = [], [], []
    stride = 2 * (width + height) + 8
    shapes, groups = np.unique(columns * stride + rows, return_inverse=True)
    order = np.argsort(groups, kind='stable')
    bounds = np.concatenate([[0], np.cumsum(np.bincount(groups, minlength=len(shapes)))])
    for shape_index, shape in enumerate(shapes):
        size_x, size_y = divmod(int(shape), stride)
        members = order[bounds[shape_index]:bounds[shape_index + 1]]
        offsets = np.arange(size_x * size_y)
        dx, dy = (offsets % size_x).astype(np.float32), (offsets // size_x).astype(np.float32)
        step = max(1, CANDIDATES_PER_PASS // (size_x * size_y))
        for start in range(0, len(members), step):
            group = members[start:start + step]
            a, b, c = coefficients[group, :, 0, None], coefficients[group, :, 1, None], coefficients[group, :, 2, None]
            values = a * dx + b * dy + c
            inside = (values[:, 0] >= 0) & (values[:, 1] >= 0) & (values[:, 2] >= 0)
            hit_rows, hit_cols = np.nonzero(inside)
            if not len(hit_rows):
                continue
            px = left[group[hit_rows]] + (hit_cols % size_x)
            py = top[group[hit_rows]] + (hit_cols // size_x)
            on_image = (px < width) & (py < height)
            hit_rows, px, py = hit_rows[on_image], px[on_image], py[on_image]
            found_pixel.append(py * width + px)
            found_depth.append(1 / values[hit_rows, 3, hit_cols[on_image]])
            found_triangle.append(ids[group[hit_rows]])
    if found_pixel:
        pixel, near, owner = np.concatenate(found_pixel), np.concatenate(found_depth), np.concatenate(found_triangle)
        np.minimum.at(depth, pixel, near)
        nearest = near == depth[pixel]
        triangle[pixel[nearest]] = owner[nearest]
    return Raster(depth.reshape(height, width), triangle.reshape(height, width))


def _plane_coefficients(x, y, z, area, left, top):
    result = np.empty((len(x), 4, 3))
    for weight, (first, second) in enumerate(((1, 2), (2, 0), (0, 1))):
        ex, ey = x[:, second] - x[:, first], y[:, second] - y[:, first]
        result[:, weight, 0] = -ey / area
        result[:, weight, 1] = ex / area
        result[:, weight, 2] = (ey * (x[:, first] - left) - ex * (y[:, first] - top)) / area
    result[:, 3] = np.einsum('nk,nkc->nc', 1 / z, result[:, :3])
    return result.astype(np.float32)


def _bucket(span: np.ndarray) -> np.ndarray:
    span = span.astype(np.int64)
    exponent = np.floor(np.log2(np.maximum(span, 1))).astype(np.int64)
    unit = np.maximum(1, (1 << exponent) // 4)
    return -(-span // unit) * unit


def face_normals(vertices: np.ndarray, faces: np.ndarray) -> np.ndarray:
    corners = np.asarray(vertices, dtype=np.float64)[faces]
    normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normal /= np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-12)
    facing = np.einsum('ij,ij->i', normal, corners.mean(axis=1)) > 0
    normal[facing] *= -1
    return normal
