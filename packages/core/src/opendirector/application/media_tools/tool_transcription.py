import json
from pathlib import Path

from opendirector.application.media_tools.tool_context import Output
from opendirector.domain.providers.capabilities import TranscriptionRequest
from opendirector.domain.projects import ProjectError
from opendirector.media import processing as media
from opendirector.media.async_work import blocking


async def transcribe(ctx):
    if len(ctx.sources) != 1 or ctx.sources[0].kind not in {'audio', 'video'}:
        raise ProjectError('请提供一段音频或视频。', 422, code='transcription_source')
    source = ctx.sources[0]
    await ctx.progress('transcription.running')
    audio, filename = source.data, source.name
    if source.kind == 'video':
        with media.Workspace() as work:
            path = work.write('source' + (Path(filename).suffix or '.mp4'), source.data)
            audio = await blocking(media.audio_track, path, work.path / 'speech.mp3')
            filename = 'speech.mp3'
    result = await ctx.transcribe(TranscriptionRequest(audio=audio, filename=filename))
    stem = Path(source.name).stem
    outputs = [Output('text', result['text'].encode('utf-8'), 'txt', stem + ' — transcript')]
    if 'segments' in result:
        data = json.dumps(result, ensure_ascii=False, indent=2).encode('utf-8')
        outputs.append(Output('text', data, 'json', stem + ' — segments'))
    return outputs
