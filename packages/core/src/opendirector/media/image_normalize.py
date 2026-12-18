"""Scale a reference image into the edge range a service accepts."""
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from opendirector.domain.projects import ProjectError

CACHE_SIZE = 8
JPEG_QUALITIES = (90, 82)
SHRINK = 0.8
MAX_SHRINK_STEPS = 4
RESIZABLE_MIME = frozenset({'image/png', 'image/jpeg', 'image/webp'})
SWAPPED_ORIENTATIONS = frozenset({5, 6, 7, 8})


@dataclass(frozen=True)
class NormalizedReference:
    """Reference bytes ready to send."""
    data: bytes
    mime: str
    width: int
    height: int


def _even(value):
    """Nearest even pixel count."""
    return max(2, 2 * round(value / 2))


def plan_resize(width, height, edges):
    """Target size for an image outside `edges`, or None when it already fits.

    Only scales down: enlarging cannot add detail and would report a resolution
    the provider never received.
    """
    low, high = int(edges['min']), int(edges['max'])
    if min(width, height) < low:
        raise ProjectError(
            f'参考图尺寸 {width}×{height} 小于服务要求的 {low} 像素下限，请更换更清晰的图片。',
            422, code='reference_image_too_small')
    if max(width, height) <= high:
        return None
    scale = high / max(width, height)
    target = (min(_even(width * scale), high), min(_even(height * scale), high))
    if min(target) < low:
        raise ProjectError(
            f'参考图比例过于狭长（{width}×{height}），缩放到 {high} 像素后短边只有 {min(target)} 像素，'
            f'低于 {low} 像素下限；请先裁切再使用。',
            422, code='reference_image_ratio')
    return target


def _oriented_size(data, width, height):
    """Stored pixel size after EXIF rotation, read without decoding pixels."""
    try:
        with Image.open(BytesIO(data)) as image:
            orientation = image.getexif().get(0x0112)
    except (UnidentifiedImageError, OSError, ValueError):
        raise ProjectError('参考图无法读取，已停止缩放；请检查图片文件是否完整。',
                           code='reference_image_unreadable') from None
    return (height, width) if orientation in SWAPPED_ORIENTATIONS else (width, height)


def normalize_reference_image(data, mime, width, height, edges, *, max_bytes):
    """Return a normalised copy, or None when the stored bytes can be sent as is."""
    if edges is None or not width or not height:
        return None
    oriented_width, oriented_height = _oriented_size(data, width, height)
    target = plan_resize(oriented_width, oriented_height, edges)
    if target is None and len(data) <= max_bytes:
        return None
    if mime not in RESIZABLE_MIME:
        raise ProjectError(
            f'参考图 {oriented_width}×{oriented_height} 需要缩放后才能发送，但 {mime.rsplit("/", 1)[-1].upper()} '
            f'格式无法缩放；请转换为 PNG、JPEG 或 WEBP 后重新添加。',
            422, code='reference_image_format')
    encoded_mime, encoded, size = _transmit(data, mime, target, max_bytes, int(edges['min']))
    return NormalizedReference(data=encoded, mime=encoded_mime, width=size[0], height=size[1])


@lru_cache(maxsize=CACHE_SIZE)
def _transmit(data, mime, target, max_bytes, floor):
    try:
        with Image.open(BytesIO(data)) as opened:
            image = ImageOps.exif_transpose(opened)
            size = target or image.size
            for _ in range(MAX_SHRINK_STEPS):
                scaled = image.resize(size, Image.Resampling.LANCZOS) if size != image.size else image
                encoded = _encode(scaled, mime, max_bytes)
                if encoded is not None:
                    return encoded[0], encoded[1], size
                smaller = (_even(size[0] * SHRINK), _even(size[1] * SHRINK))
                if min(smaller) < floor or smaller == size:
                    break
                size = smaller
    except (UnidentifiedImageError, OSError, ValueError):
        raise ProjectError('参考图无法读取，已停止缩放；请检查图片文件是否完整。',
                           code='reference_image_unreadable') from None
    raise ProjectError(f'参考图压缩后仍超过 {max_bytes // (1024 * 1024)} MB 限制，请更换更小的图片。',
                       413, code='reference_image_bytes')


def _encode(image, source_mime, max_bytes):
    """Smallest encoding within the budget, preferring alpha-preserving PNG."""
    transparent = image.mode in {'RGBA', 'LA'} or (image.mode == 'P' and 'transparency' in image.info)
    candidates = []
    if transparent or source_mime == 'image/png':
        buffer = BytesIO()
        image.save(buffer, 'PNG', optimize=True)
        candidates.append(('image/png', buffer.getvalue()))
    if not transparent:
        for quality in JPEG_QUALITIES:
            buffer = BytesIO()
            image.convert('RGB').save(buffer, 'JPEG', quality=quality, optimize=True, progressive=True)
            candidates.append(('image/jpeg', buffer.getvalue()))
    fitting = [candidate for candidate in candidates if len(candidate[1]) <= max_bytes]
    if not fitting:
        return None
    return min(fitting, key=lambda candidate: len(candidate[1]))
