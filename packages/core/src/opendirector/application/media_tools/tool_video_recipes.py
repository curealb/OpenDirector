"""Video recipes over local media steps and video-model capabilities."""
import math
from pathlib import PurePath

from PIL import Image, ImageChops, ImageFilter

from opendirector.application.media_tools.tool_context import Output, Source, ToolContext, ToolInputError
from opendirector.domain.providers.capabilities import EditMask, Tracks
from opendirector.domain.projects import ProjectError
from opendirector.media import blockout
from opendirector.media import processing as media
from opendirector.media.async_work import blocking
from opendirector.media.structure_reference import write_structure_reference


def _source_video(ctx: ToolContext) -> Source:
    if not ctx.sources or ctx.sources[0].kind != 'video':
        raise ProjectError('请提供视频素材。', 422)
    return ctx.sources[0]


def redraw_intervals(duration, low, high, window=None):
    """Plan every model call before acceptance; execution uses the same intervals."""
    if duration < low:
        raise ProjectError(f'视频至少需要 {low:g} 秒。', 422)
    if window:
        start, end = window
        if end - start > high:
            raise ProjectError(f'一次最多重绘 {high:g} 秒，请缩短区间。', 422)
        length = min(duration, max(low, min(high, end - start + 2)))
        first = min(max(0.0, (start + end - length) / 2), duration - length)
        return [(first, first + length)]
    count = math.ceil(duration / high)
    return [(duration * index / count, duration * (index + 1) / count) for index in range(count)]


def reshoot_window(parameters):
    values = []
    for key in ('startMs', 'endMs'):
        value = parameters.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ProjectError(f'参数 {key} 无效。', 422)
        if value < 0:
            raise ProjectError(f'参数 {key} 超出范围。', 422)
        values.append(value / 1000)
    if values[1] - values[0] < 0.5:
        raise ProjectError('重拍区间至少 0.5 秒。', 422)
    return tuple(values)

async def _redraw_pieces(ctx: ToolContext, source: Source, prompt: str, picture, sound, *, window=None):
    """Redraw a clip within the model's per-request length: the whole clip in even pieces, or only
    the stretch around `window` (seconds), spliced back. Output keeps the source size and rate."""
    low, high = ctx.edit_seconds
    with media.Workspace() as work:
        path = work.write('source.mp4', source.data)
        info = await blocking(media.video_info, path)
        duration = info['duration']
        pieces = (ctx.video_execution['pieces'] if ctx.video_execution is not None
                  else redraw_intervals(duration, low, high, window))
        done = []
        for index, (first, last) in enumerate(pieces):
            await ctx.progress(f'正在重绘（{index + 1}/{len(pieces)}）' if len(pieces) > 1 else '正在重绘')
            clip = await blocking(media.conform, path, work.path / f'in-{index}.mp4', width=info['width'], height=info['height'],
                                           fps=info['fps'], start=first, end=last)
            local = (lambda mask: mask and EditMask(mask.level, mask.region, None if mask.start is None else mask.start - first,
                                                    None if mask.end is None else mask.end - first))
            drawn = await ctx.redraw(clip.read_bytes(), last - first, info['width'], info['height'], prompt, local(picture), local(sound))
            done.append(await blocking(media.conform, work.write(f'drawn-{index}.mp4', drawn), work.path / f'out-{index}.mp4',
                                                width=info['width'], height=info['height'], fps=info['fps'], end=last - first))
        await ctx.progress('正在合成结果')
        if window:
            return await blocking(media.splice, work, path, pieces[0][0], pieces[0][1], done[0])
        return await blocking(media.concat, work, done)

def _box_region(ctx: ToolContext, width, height, rows=36, columns=64):
    """Selection boxes (source pixels) as a 0/1 grid over the frame, or None without boxes."""
    if not ctx.boxes:
        return None
    grid = [[0.0] * columns for _ in range(rows)]
    for box in ctx.boxes:
        x0, y0 = box['x'] / width, box['y'] / height
        x1, y1 = (box['x'] + box['width']) / width, (box['y'] + box['height']) / height
        for row in range(rows):
            for column in range(columns):
                if x0 <= (column + 0.5) / columns <= x1 and y0 <= (row + 0.5) / rows <= y1:
                    grid[row][column] = 1.0
    return tuple(tuple(row) for row in grid)

async def _video_size(source: Source):
    with media.Workspace() as work:
        info = await blocking(media.video_info, work.write('probe.mp4', source.data))
    return info['width'], info['height']

async def partial_reshoot(ctx: ToolContext):
    source = _source_video(ctx)
    prompt = ctx.text('prompt')
    if not prompt:
        raise ProjectError('请描述重拍片段的内容。', 422)
    start, end = reshoot_window(ctx.parameters)
    # Only the chosen stretch is redrawn, picture and sound; the rest of the clip stays the source.
    window = EditMask(1.0, None, start, end)
    prompt = await ctx.video_prompt(prompt, 'Keep the people, setting, lighting and camera continuous with the surrounding footage.')
    data = await _redraw_pieces(ctx, source, prompt, window, window, window=(start, end))
    return [Output('video', data, 'mp4', '局部重拍')]

MATTE_MAX_FRAMES = 2048

def _write_mattes(tracks: Tracks, folder):
    folder.mkdir()
    for index, frame in enumerate(tracks.frames):
        matte = Image.new('L', (tracks.width, tracks.height), 0)
        for counts in frame:
            matte = ImageChops.lighter(matte, media.rle_mask(counts, tracks.width, tracks.height))
        # A one-pixel blur anti-aliases the hard mask edge.
        matte.filter(ImageFilter.GaussianBlur(0.8)).save(folder / f'{index:05d}.png', compress_level=1)

async def video_matting(ctx: ToolContext):
    source = _source_video(ctx)
    background = ctx.choice('background', ('black', 'green', 'transparent', 'mask'), 'black')
    pairs = await ctx.concepts(ctx.text('prompt'), ('人物',))
    with media.Workspace() as work:
        raw = work.write('source', source.data)
        info = await blocking(media.video_info, raw)
        if info['duration'] * info['fps'] > MATTE_MAX_FRAMES:
            raise ProjectError(f'视频抠像单次最多处理 {MATTE_MAX_FRAMES} 帧（约 {MATTE_MAX_FRAMES / info["fps"]:.0f} 秒），请先裁剪视频。', 422)
        await ctx.progress('正在整理视频')
        width, height = info['width'] // 2 * 2, info['height'] // 2 * 2
        if background == 'mask':
            clip = await blocking(media.picture, raw, work.path / 'clip.mp4', width=width, height=height)
        else:
            clip = await blocking(media.conform, raw, work.path / 'clip.mp4', width=width, height=height, fps=info['fps'])
        await ctx.progress(f"正在识别并跟踪「{'、'.join(label for _, label in pairs)}」")
        tracks = await ctx.track(clip.read_bytes(), tuple(concept for concept, _ in pairs))
        if not any(tracks.frames):
            label = '、'.join(label for _, label in pairs)
            raise ToolInputError(f'视频中没有识别到「{label}」，请换一种描述后重试。',
                                 code='tool_no_video_match', label=label)
        await ctx.progress('正在合成抠像视频')
        await blocking(_write_mattes, tracks, work.path / 'mattes')
        if background == 'mask':
            # White where the tracked objects are, black elsewhere: an input for 遮罩合成 and other masked steps.
            data = await blocking(media.encode_frames, str(work.path / 'mattes' / '%05d.png'), info['fps'], work.path / 'mask.mp4')
            return [Output('video', data, 'mp4', '视频遮罩')]
        data, suffix = await blocking(media.matte, clip, str(work.path / 'mattes' / '%05d.png'), info['fps'],
                                               work.path / 'matted', background=background)
    return [Output('video', data, suffix, '视频抠像')]

COMPOSITE_MAX_FRAMES = 2048

def _grow(mask: Image.Image) -> Image.Image:
    """The mask thresholded and grown by about four pixels, so hair and loose clothing edges stay inside."""
    return mask.point(lambda value: 255 if value > 127 else 0).filter(ImageFilter.GaussianBlur(3)).point(
        lambda value: 255 if value > 16 else 0)

def composite_frames(content: list, masks: list, folder, *, stretch: bool) -> int:
    """content inside the mask (white in masks), black elsewhere; returns the frame count.

    With stretch, brightness inside the mask is spread over 50..255 from its own 1st..99.5th percentile,
    so a person's depth uses the full control range and stays distinct from the black background.
    """
    count = min(len(content), len(masks))
    if not count:
        raise ProjectError('视频中没有可合成的画面。', 422)
    curve = list(range(256))
    if stretch:
        histogram = [0] * 256
        for index in range(0, count, max(1, count // 48)):
            picture = Image.open(content[index]).convert('L')
            mask = _grow(Image.open(masks[index]).convert('L').resize(picture.size))
            histogram = [a + b for a, b in zip(histogram, picture.histogram(mask))]
        total = sum(histogram)
        if not total:
            raise ProjectError('遮罩视频中没有白色区域，请检查遮罩。', 422)
        def percentile(share):
            running = 0
            for value, number in enumerate(histogram):
                running += number
                if running >= share * total:
                    return value
            return 255
        low, high = percentile(0.01), percentile(0.995)
        span = max(high - low, 1)
        curve = [round(50 + 205 * min(max((value - low) / span, 0.0), 1.0)) for value in range(256)]
    folder.mkdir()
    for index in range(count):
        picture = Image.open(content[index]).convert('RGB')
        frame = Image.new('RGB', picture.size, 0)
        frame.paste(picture.point(curve * 3), mask=_grow(Image.open(masks[index]).convert('L').resize(picture.size)))
        frame.save(folder / f'{index:05d}.png', compress_level=1)
    return count

async def mask_composite(ctx: ToolContext):
    if len(ctx.sources) != 2 or any(source.kind != 'video' for source in ctx.sources):
        raise ProjectError('遮罩合成需要两个视频：先选内容视频（例如深度视频），再选遮罩视频。', 422)
    stretch = ctx.parameters.get('stretch', False)
    if not isinstance(stretch, bool):
        raise ProjectError('参数 stretch 无效。', 422)
    content, mask = ctx.sources
    with media.Workspace() as work:
        raw = work.write('content', content.data)
        info = await blocking(media.video_info, raw)
        if info['duration'] * info['fps'] > COMPOSITE_MAX_FRAMES:
            raise ProjectError(f'遮罩合成单次最多处理 {COMPOSITE_MAX_FRAMES} 帧，请先裁剪视频。', 422)
        mask_raw = work.write('mask', mask.data)
        mask_info = await blocking(media.video_info, mask_raw)
        # Frames are paired by index, so the mask must share the content's timeline
        # (e.g. both made from the same source clip); otherwise the mask drifts silently.
        if abs(mask_info['fps'] - info['fps']) > 0.01:
            raise ProjectError('遮罩视频与内容视频的帧率不一致，请使用由同一段视频生成的遮罩。', 422)
        await ctx.progress('正在读取画面和遮罩')
        frames = await blocking(media.frames_of, raw, work.path / 'content-frames')
        mattes = await blocking(media.frames_of, mask_raw, work.path / 'mask-frames', gray=True)
        if len(frames) != len(mattes):
            raise ProjectError('遮罩视频与内容视频的帧数不一致，请使用由同一段视频生成的遮罩。', 422)
        await ctx.progress('正在合成')
        await blocking(composite_frames, frames, mattes, work.path / 'composite', stretch=stretch)
        data = await blocking(media.encode_frames, str(work.path / 'composite' / '%05d.png'), info['fps'], work.path / 'composite.mp4')
    return [Output('video', data, 'mp4', '遮罩合成')]

DEPTH_MAX_SECONDS = 30

DEPTH_MAX_FRAMES = 2048

DEPTH_SHORT_EDGES = {'480P': 480, '720P': 720}

def _depth_size(width, height, short_edge):
    """The source size scaled down so its short side is at most short_edge, on even pixels."""
    scale = min(1.0, short_edge / min(width, height))
    return max(2, round(width * scale / 2) * 2), max(2, round(height * scale / 2) * 2)

async def depth_capture(ctx: ToolContext):
    source = _source_video(ctx)
    resolution = ctx.choice('resolution', tuple(DEPTH_SHORT_EDGES), '480P')
    with media.Workspace() as work:
        raw = work.write('source', source.data)
        info = await blocking(media.video_info, raw)
        if not 0 < info['duration'] <= DEPTH_MAX_SECONDS + 0.05:
            raise ProjectError(f'深度动作捕捉需要不超过 {DEPTH_MAX_SECONDS} 秒的素材，请先裁剪视频。', 422)
        if info['duration'] * info['fps'] > DEPTH_MAX_FRAMES:
            raise ProjectError(f'深度动作捕捉单次最多处理 {DEPTH_MAX_FRAMES} 帧，请先裁剪视频或降低帧率。', 422)
        await ctx.progress('正在整理视频')
        # The depth service returns the size it receives, so the clip is sized here; every
        # source frame is kept so depth frame i lines up with source frame i.
        width, height = _depth_size(info['width'], info['height'], DEPTH_SHORT_EDGES[resolution])
        clip = await blocking(media.picture, raw, work.path / 'clip.mp4', width=width, height=height)
        await ctx.progress('正在估计每一帧的深度')
        data = await ctx.depth(clip.read_bytes())
    return [Output('video', data, 'mp4', f'深度动作捕捉 {resolution}')]

STRUCTURE_REFERENCE_CRF = 20

STRUCTURE_REFERENCE_MAX_MEGABITS = 8

STRUCTURE_REFERENCE_FRAMES = f'结构参考单次最多处理 {DEPTH_MAX_FRAMES} 帧，请先裁剪视频或降低帧率。'

STRUCTURE_REFERENCE_MISALIGNED = '跟踪或深度结果的帧数与视频不一致，无法逐帧对齐，请重试。'

async def structure_reference(ctx: ToolContext):
    source = _source_video(ctx)
    resolution = ctx.choice('resolution', tuple(DEPTH_SHORT_EDGES), '480P')
    output = ctx.choice('output', ('structure', 'subject-depth'), 'structure')
    with media.Workspace() as work:
        raw = work.write('source', source.data)
        info = await blocking(media.video_info, raw)
        if not 0 < info['duration'] <= DEPTH_MAX_SECONDS + 0.05:
            raise ProjectError(f'结构参考需要不超过 {DEPTH_MAX_SECONDS} 秒的素材，请先裁剪视频。', 422, code='tool_structure_reference_duration')
        if info['duration'] * info['fps'] > DEPTH_MAX_FRAMES:
            raise ProjectError(STRUCTURE_REFERENCE_FRAMES, 422, code='tool_structure_reference_frames')
        await ctx.progress('正在整理视频')
        width, height = _depth_size(info['width'], info['height'], DEPTH_SHORT_EDGES[resolution])
        clip = await blocking(media.constant_rate_picture, raw, work.path / 'clip.mp4', width=width, height=height, fps=info['fps'])
        count = await blocking(media.frame_count, clip)
        if count > DEPTH_MAX_FRAMES:
            raise ProjectError(STRUCTURE_REFERENCE_FRAMES, 422, code='tool_structure_reference_frames')
        named = await ctx.concepts(ctx.text('prompt'), ())
        pairs = named or await ctx.concepts('', ('人物',))
        label = '、'.join(label for _, label in pairs)
        await ctx.progress(f'正在识别并跟踪「{label}」')
        tracks = await ctx.track(clip.read_bytes(), tuple(concept for concept, _ in pairs))
        if len(tracks.frames) != count:
            raise ProjectError(STRUCTURE_REFERENCE_MISALIGNED, 502, code='tool_structure_reference_misaligned')
        if (named or output == 'subject-depth') and not any(tracks.frames):
            raise ToolInputError(f'视频中没有识别到「{label}」，请换一种描述后重试。', code='tool_no_video_match', label=label)
        await ctx.progress('正在估计每一帧的深度')
        depth = work.write('depth.mp4', await ctx.depth(clip.read_bytes()))
        frames = await blocking(media.frames_of, depth, work.path / 'depth-frames', gray=True)
        if len(frames) != count:
            raise ProjectError(STRUCTURE_REFERENCE_MISALIGNED, 502, code='tool_structure_reference_misaligned')
        if output == 'subject-depth':
            await ctx.progress('正在渲染主体深度')
            await blocking(_write_mattes, tracks, work.path / 'mattes')
            mattes = [work.path / 'mattes' / f'{index:05d}.png' for index in range(count)]
            await blocking(composite_frames, frames, mattes, work.path / 'reference', stretch=False)
            output_label = f'主体深度 {resolution}'
        else:
            await ctx.progress('正在渲染结构参考')
            await blocking(write_structure_reference, frames, tracks, work.path / 'reference')
            output_label = f'结构参考 {resolution}'
        data = await blocking(media.encode_frames, str(work.path / 'reference' / '%05d.png'), info['fps'], work.path / 'reference.mp4',
                              crf=STRUCTURE_REFERENCE_CRF, max_megabits=STRUCTURE_REFERENCE_MAX_MEGABITS)
    return [Output('video', data, 'mp4', output_label)]

BLOCKOUT_SHORT_EDGE = 720

BLOCKOUT_CRF = 20

BLOCKOUT_MAX_MEGABITS = 8

BLOCKOUT_MAX_PEOPLE_FRAMES = 8192

BLOCKOUT_BODIES_PER_REQUEST = 256

BLOCKOUT_FRAMES = f'视频脱模单次最多处理 {DEPTH_MAX_FRAMES} 帧，请先裁剪视频或降低帧率。'

BLOCKOUT_MISALIGNED = '跟踪结果与视频的帧数或画面尺寸不一致，无法逐帧对齐。请将视频重新导出为恒定帧率的 H.264 MP4 后再处理。'

async def video_blockout(ctx: ToolContext):
    source = _source_video(ctx)
    with media.Workspace() as work:
        raw = work.write('source', source.data)
        info = await blocking(media.video_info, raw)
        if not 0 < info['duration'] <= DEPTH_MAX_SECONDS + 0.05:
            raise ProjectError(f'视频脱模需要不超过 {DEPTH_MAX_SECONDS} 秒的素材，请先裁剪视频。', 422, code='tool_blockout_duration')
        times = await blocking(media.frame_times, raw)
        rate, regular = media.nominal_rate(times, info['fps'])
        if info['duration'] * rate > DEPTH_MAX_FRAMES:
            raise ProjectError(BLOCKOUT_FRAMES, 422, code='tool_blockout_frames')
        await ctx.progress('正在整理视频')
        width, height = _depth_size(info['width'], info['height'], BLOCKOUT_SHORT_EDGE)
        path = await blocking(media.constant_rate_picture, raw, work.path / 'clip.mp4', width=width, height=height, fps=rate,
                              regular=regular)
        clip, frames = path.read_bytes(), await blocking(media.frame_count, path)
        if frames > DEPTH_MAX_FRAMES:
            raise ProjectError(BLOCKOUT_FRAMES, 422, code='tool_blockout_frames')
        source_frames = len(times)
        shown = list(range(source_frames)) if regular else await blocking(media.source_frame_map, raw, fps=rate)
        if len(shown) != frames:
            raise ProjectError(BLOCKOUT_MISALIGNED, 502, code='tool_blockout_misaligned')
        await ctx.progress('正在跟踪人物')
        tracks = await blocking(blockout.people_tracks, await ctx.track(clip, ('person',)))
        if sum(len(people) for people in tracks.frames) > BLOCKOUT_MAX_PEOPLE_FRAMES:
            raise ProjectError(f'视频脱模单次最多处理 {BLOCKOUT_MAX_PEOPLE_FRAMES} 个人物帧（每帧每人计一次），请缩短视频或换用人物更少的镜头。',
                               422, code='tool_blockout_people')
        if (tracks.width, tracks.height) != (width, height) or len(tracks.frames) != frames:
            raise ProjectError(BLOCKOUT_MISALIGNED, 502, code='tool_blockout_misaligned')
        await ctx.progress('正在估计相机和场景')
        camera = await ctx.camera(clip, frames)
        render = await blocking(blockout.BlockoutRender, tracks, camera, work.path / 'frames', fps=rate, source_frames=source_frames,
                                shown=shown)
        camera, intrinsics = render.capture, render.intrinsics
        await ctx.progress('正在重建三维人体')
        for part in blockout.body_chunks(tracks, camera.frame_indices, BLOCKOUT_BODIES_PER_REQUEST):
            if any(tracks.frames[frame] for frame in part):
                await blocking(render.measure, await ctx.bodies(clip, blockout.only_frames(tracks, part), intrinsics))
        await blocking(render.settle)
        await ctx.progress('正在渲染白模')
        for part in blockout.body_chunks(tracks, range(frames), BLOCKOUT_BODIES_PER_REQUEST):
            bodies = (await ctx.bodies(clip, blockout.only_frames(tracks, part), intrinsics)
                      if any(tracks.frames[frame] for frame in part) else None)
            await blocking(render.draw, bodies, part)
            del bodies
        layout = await blocking(render.layout)
        size = (info['width'] - info['width'] % 2, info['height'] - info['height'] % 2)
        data = await blocking(media.encode_frames, str(work.path / 'frames' / '%05d.png'), rate, work.path / 'blockout.mp4',
                              crf=BLOCKOUT_CRF, max_megabits=BLOCKOUT_MAX_MEGABITS, size=size)
    stem = PurePath(source.name).stem
    return [Output('video', data, 'mp4', f'{stem}-blockout'), Output('file', layout, 'json', f'{stem}-blockout-layout')]

async def video_edit(ctx: ToolContext):
    source = _source_video(ctx)
    prompt = ctx.text('prompt')
    if not prompt:
        raise ProjectError('请描述要如何修改视频。', 422)
    width, height = await _video_size(source)
    region = _box_region(ctx, width, height)
    # Masked redraw regenerates a region; a whole-frame restyle would discard the source entirely.
    if region is None:
        raise ProjectError('请先框选要重绘的区域。', 422)
    prompt = await ctx.video_prompt(prompt, 'The rest of the picture, its light and motion stay as they are.')
    data = await _redraw_pieces(ctx, source, prompt, EditMask(1.0, region), None)
    return [Output('video', data, 'mp4', '视频编辑')]

SUBTITLE_BAND = tuple((1.0,) if row >= 39 else (0.0,) for row in range(50))  # Bottom 22% of the frame.

async def subtitle_erasure(ctx: ToolContext):
    source = _source_video(ctx)
    width, height = await _video_size(source)
    picture = EditMask(1.0, _box_region(ctx, width, height) or SUBTITLE_BAND)
    prompt = await ctx.video_prompt(ctx.text('prompt'), 'This part of the frame continues the surrounding scene naturally, '
                                                         'matching its texture, light and motion.')
    data = await _redraw_pieces(ctx, source, prompt, picture, None)
    return [Output('video', data, 'mp4', '字幕擦除')]

AUDIO_MODES = {'all': '完整音轨', 'voice': '人声（近似）', 'backgroundSound': '背景声（近似）'}

async def audio_separation(ctx: ToolContext):
    if not ctx.sources or ctx.sources[0].kind not in {'video', 'audio'}:
        raise ProjectError('请提供视频或音频素材。', 422)
    source = ctx.sources[0]
    mode = ctx.choice('mode', AUDIO_MODES, 'all')
    outputs = []
    with media.Workspace() as work:
        suffix = source.name.rsplit('.', 1)[-1].lower() if '.' in source.name else ('mp4' if source.kind == 'video' else 'mp3')
        path = work.write(f'source.{suffix}', source.data)
        if mode == 'backgroundSound' and not await blocking(media.is_stereo_with_side, path):
            raise ProjectError('单声道音频无法在本地估计背景声，需要接入具备音轨分离能力的模型。', 422)
        await ctx.progress('正在分离音轨')
        audio = await blocking(media.audio_track, path, work.path / 'track.mp3',
                                        mode={'all': 'all', 'voice': 'voice', 'backgroundSound': 'background'}[mode])
        outputs.append(Output('audio', audio, 'mp3', AUDIO_MODES[mode]))
        if mode == 'all' and source.kind == 'video':
            # Splitting a clip yields both halves: its soundtrack and the silent picture.
            outputs.append(Output('video', await blocking(media.without_audio, path, work.path / 'silent.mp4'), 'mp4', '无声视频'))
    return outputs

async def video_upscale(ctx: ToolContext):
    source = _source_video(ctx)
    edge = {'2K': 2560, '4K': 3840}[ctx.choice('resolution', ('2K', '4K'), '4K')]
    await ctx.progress('正在放大视频')
    with media.Workspace() as work:
        data = await blocking(media.upscale, work.write('source.mp4', source.data), edge, work.path / 'out.mp4')
    return [Output('video', data, 'mp4', f'超清 {ctx.parameters.get("resolution", "4K")}')]

async def frame_interpolation(ctx: ToolContext):
    source = _source_video(ctx)
    fps = int(ctx.choice('fps', (30, 60, '30', '60'), 60))
    await ctx.progress(f'正在补帧到 {fps} fps')
    with media.Workspace() as work:
        data = await blocking(media.interpolate, work.write('source.mp4', source.data), fps, work.path / 'out.mp4')
    return [Output('video', data, 'mp4', f'补帧 {fps}fps')]
