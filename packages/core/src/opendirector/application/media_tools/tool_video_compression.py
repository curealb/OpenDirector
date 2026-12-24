"""Model-free compression presets shared by tool admission and execution."""
from dataclasses import dataclass
from pathlib import PurePath

from opendirector.application.media_tools.tool_context import Output
from opendirector.domain.projects import ProjectError
from opendirector.media import processing as media
from opendirector.media.async_work import blocking


@dataclass(frozen=True)
class CompressionPreset:
    label: str
    short_edge: int | None
    crf: int
    maxrate: int
    audio_rate: int


PRESETS = {
    'quality': CompressionPreset('原分辨率 · 高画质', None, 20, 12000, 192),
    'balanced': CompressionPreset('1080p · 均衡（推荐）', 1080, 24, 4000, 128),
    'small': CompressionPreset('720p · 小文件', 720, 27, 1500, 96),
    'preview': CompressionPreset('480p · 预览', 480, 30, 600, 64),
}


def compression_preset(parameters):
    key = parameters.get('preset', 'balanced')
    if not isinstance(key, str) or key not in PRESETS:
        raise ProjectError('请选择有效的压缩档位。', 422, code='video_compression_preset')
    return PRESETS[key]


def _run_ffmpeg(original, output, preset):
    factor = f'min(1,{preset.short_edge}/min(iw*sar,ih))' if preset.short_edge else '1'
    size = f"scale=w='max(2,trunc(iw*sar*{factor}/2)*2)':h='max(2,trunc(ih*{factor}/2)*2)':flags=lanczos,setsar=1"
    media._run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(original),
                '-map', '0:V:0', '-map', '0:a:0?', '-sn', '-dn',
                '-vf', size,
                '-c:v', 'libx264', '-preset', 'medium', '-crf', str(preset.crf),
                '-maxrate', f'{preset.maxrate}k', '-bufsize', f'{preset.maxrate * 2}k',
                '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', f'{preset.audio_rate}k',
                '-movflags', '+faststart', str(output)], timeout=3600)


def _compress(source, preset):
    if source.path is not None:
        _run_ffmpeg(source.path, source.path.parent / 'compressed.mp4', preset)
        return None
    with media.Workspace() as work:
        original = work.write('source', source.data)
        output = work.path / 'compressed.mp4'
        _run_ffmpeg(original, output, preset)
        return output.read_bytes()


async def video_compress(ctx):
    preset = compression_preset(ctx.parameters)
    await ctx.progress('正在压缩视频')
    source = ctx.sources[0]
    title = f'{PurePath(source.name).stem}-H264'
    data = await blocking(_compress, source, preset)
    if source.path is not None:
        return [Output('video', b'', 'mp4', title, path=source.path.parent / 'compressed.mp4')]
    return [Output('video', data, 'mp4', title)]
