"""EXIF-rotated references must be planned from their displayed orientation."""
from io import BytesIO

from PIL import Image
import pytest

from opendirector.media.image_normalize import normalize_reference_image

pytestmark = pytest.mark.cpu

EDGES = {'min': 256, 'max': 5760}


def rotated_jpeg(width, height):
    """A JPEG whose stored pixels are landscape but display upright after EXIF 6."""
    image = Image.new('RGB', (width, height), (120, 90, 60))
    for x in range(0, width, 200):
        for y in range(0, height, 200):
            image.paste((230, 230, 230), (x, y, min(x + 100, width), min(y + 100, height)))
    exif = Image.Exif()
    exif[0x0112] = 6
    buffer = BytesIO()
    image.save(buffer, 'JPEG', quality=92, exif=exif)
    return buffer.getvalue()


def test_the_plan_uses_the_displayed_orientation():
    data = rotated_jpeg(6000, 4000)
    normalised = normalize_reference_image(data, 'image/jpeg', 6000, 4000, EDGES, max_bytes=30 << 20)
    assert normalised is not None
    assert (normalised.width, normalised.height) == (3840, 5760)
    with Image.open(BytesIO(normalised.data)) as image:
        assert image.size == (3840, 5760)


def test_a_rotated_image_inside_the_range_is_sent_untouched():
    data = rotated_jpeg(1200, 800)
    assert normalize_reference_image(data, 'image/jpeg', 1200, 800, EDGES, max_bytes=30 << 20) is None


def test_an_unrotated_image_keeps_its_orientation_in_the_plan():
    image = Image.new('RGB', (6336, 2688), (120, 90, 60))
    buffer = BytesIO()
    image.save(buffer, 'PNG')
    normalised = normalize_reference_image(buffer.getvalue(), 'image/png', 6336, 2688, EDGES, max_bytes=30 << 20)
    assert (normalised.width, normalised.height) == (5760, 2444)
