from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageMath

from opendirector.domain.projects import ProjectError
from opendirector.media.processing import rle_mask

SCENE = (206, 208, 212)
SUBJECTS = ((226, 52, 44), (40, 110, 214), (236, 176, 32), (46, 160, 84),
            (150, 80, 200), (230, 120, 40), (32, 170, 180), (220, 90, 160))
RELIEF_CELL = 4
RELIEF_GAIN = 7.0
WORKERS = 4


def subject_colors(identities) -> dict:
    colors = {}
    for frame in identities:
        for identity in frame:
            colors.setdefault(identity, SUBJECTS[len(colors) % len(SUBJECTS)])
    return colors


def _relief(depth: Image.Image):
    width, height = depth.size
    cells = depth.convert('F').resize((max(3, width // RELIEF_CELL), max(3, height // RELIEF_CELL)), Image.Resampling.BOX)
    lit = cells.resize(depth.size, Image.Resampling.BICUBIC, box=(1, 1, cells.width, cells.height))
    shaded = cells.resize(depth.size, Image.Resampling.BICUBIC, box=(0, 0, cells.width - 1, cells.height - 1))
    slope = ImageMath.lambda_eval(
        lambda args: args['convert'](args['min'](args['max']((args['lit'] - args['shaded']) * RELIEF_GAIN + 128, 64), 192), 'L'),
        lit=lit, shaded=shaded)
    fog = cells.resize(depth.size, Image.Resampling.BICUBIC).point(lambda value: value * 0.38 + 140).convert('L')
    return fog, slope


def _contours(depth: Image.Image) -> Image.Image:
    half = depth.resize((max(1, depth.width // 2), max(1, depth.height // 2)), Image.Resampling.BILINEAR)
    step = ImageChops.subtract(half.filter(ImageFilter.MaxFilter(3)), half.filter(ImageFilter.MinFilter(3)))
    return step.point(lambda value: min(96, max(0, (value - 12) * 3))).resize(depth.size, Image.Resampling.BILINEAR)


def structure_frame(depth: Image.Image, subjects) -> Image.Image:
    fog, slope = _relief(depth)
    light = ImageChops.subtract(ImageChops.add(fog, slope, 1, -128), _contours(depth))
    albedo = Image.new('RGB', depth.size, SCENE)
    for color, mask in subjects:
        if mask.size != depth.size:
            mask = mask.resize(depth.size, Image.Resampling.BILINEAR)
        albedo.paste(color, mask=mask.filter(ImageFilter.GaussianBlur(0.8)))
        rim = ImageChops.subtract(mask.filter(ImageFilter.MaxFilter(3)), mask.filter(ImageFilter.MinFilter(3)))
        light = ImageChops.subtract(light, rim.point(lambda value: value // 3))
    return ImageChops.multiply(albedo, Image.merge('RGB', (light, light, light)))


def write_structure_reference(depth_frames: list[Path], tracks, folder: Path) -> None:
    if not depth_frames:
        raise ProjectError('视频中没有可处理的画面。', 422)
    identities = tracks.identities or tuple(tuple(range(len(frame))) for frame in tracks.frames)
    colors = subject_colors(identities)
    folder.mkdir()

    def render(index):
        subjects = []
        if index < len(tracks.frames):
            subjects = [(colors[identity], rle_mask(counts, tracks.width, tracks.height))
                        for identity, counts in zip(identities[index], tracks.frames[index])]
        structure_frame(Image.open(depth_frames[index]).convert('L'), subjects).save(folder / f'{index:05d}.png', compress_level=1)

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(render, range(len(depth_frames))))
