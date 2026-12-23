"""Resolve local references once per request and encode only defined inputs."""
import base64
import hashlib
from io import BytesIO
import json
import re

from PIL import Image, ImageOps

from opendirector.domain.input_rules import input_rules
from opendirector.domain.rule_facts import (
    CONTROL_VIDEO_SECONDS, FASTH3_MEDIA_REFERENCE_LIMIT, REFERENCE_MEDIA_SECONDS, SEED_AUDIO_DUBBING_MS, SEED_AUDIO_SEPARATION_MS, SEED_AUDIO_SEPARATION_TOTAL_MS, SEED_AUDIO_REFERENCE_BYTES, SEED_AUDIO_SUBTITLE_BYTES, SEED_AUDIO_REFERENCE_MS,
    SEED_AUDIO_REFERENCE_TOTAL_MS, TEXT_REFERENCE_BYTES, keyframe_frame,
)
from opendirector.domain.projects import ProjectError
from opendirector.domain.providers.video_capabilities import supports_h3_segments, unsupported_h3_segment
from opendirector.domain.providers.minimax_image import validate_minimax_image_reference
from opendirector.domain.references import project_content
from opendirector.media import heif_type
from opendirector.media.image_normalize import normalize_reference_image


def reference_text(data):
    if len(data) > TEXT_REFERENCE_BYTES:
        raise ProjectError('文本参考文件应不超过 64 KB，请缩短文件后重新添加。')
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise ProjectError('文本参考文件需使用 UTF-8 编码。') from None


def image_type(data):
    return ('image/png' if data.startswith(b'\x89PNG\r\n\x1a\n') else
            'image/jpeg' if data.startswith(b'\xff\xd8\xff') else
            'image/gif' if data.startswith((b'GIF87a', b'GIF89a')) else
            'image/webp' if data[:4] == b'RIFF' and data[8:12] == b'WEBP' else None)


def letterbox_fasth3_reference(data, width, height):
    """Keep each panel of a reference sheet inside the H3 encoder's aspect limits."""
    if not width or not height or 2 * max(width, height) <= 5 * min(width, height):
        return None
    with Image.open(BytesIO(data)) as original:
        image = ImageOps.exif_transpose(original)
        image = image.convert('RGBA' if 'A' in image.getbands() or 'transparency' in image.info else 'RGB')
        width, height = image.size
        extra_width = max(0, (2 * height + 4) // 5 - width)
        extra_height = max(0, (2 * width + 4) // 5 - height)
        left, top = extra_width // 2, extra_height // 2
        border = (left, top, extra_width - left, extra_height - top)
        padded = ImageOps.expand(image, border=border, fill=image.getpixel((0, 0)))
        with BytesIO() as result:
            padded.save(result, format='PNG')
            return result.getvalue()


def references(store, owner, ids, overrides=None):
    ids = list(dict.fromkeys(map(str, ids)))
    for asset_id in ids:
        data, meta = (overrides or {}).get(asset_id) or store.asset(owner, asset_id)
        fingerprint = meta.get('fingerprint', '')
        if fingerprint.startswith('sha256:') and fingerprint != 'sha256:' + hashlib.sha256(data).hexdigest():
            raise ProjectError(f'“{meta["name"]}”内容已变化，请重新核对参考。', 409)
        mime = meta['type']
        kind = meta.get('kind') or ('text' if mime.startswith('text/') or meta['name'].lower().endswith(('.txt', '.md')) else mime.split('/')[0])
        yield data, meta, kind


def data_uri(data, mime):
    return f'data:{mime};base64,' + base64.b64encode(data).decode('ascii')


def request_size(payload, maximum):
    if len(json.dumps(payload, ensure_ascii=False).encode()) > maximum:
        raise ProjectError('正文和参考编码后的请求过大，请减少参考或缩小文件；当前输入已保留。', 413)


def reference_content(store, owner, message, *, manifest=None, overrides=None, enforce_http_budget=True):
    agent_rules = input_rules({'kind': 'agent', 'url': '', 'modelId': ''})
    structured = message.get('content') is not None
    text = project_content(message['content'])[0] if structured else message['text']
    blocks = [{'type': 'text', 'text': text}] if text else []
    limit = agent_rules['requestBytes']
    encoded_size = len(json.dumps(blocks, ensure_ascii=False).encode()) if enforce_http_budget else 0
    for index, (data, meta, kind) in enumerate(references(store, owner, [asset['id'] for asset in message['assets']], overrides), 1):
        previous = len(blocks)
        entry = {'assetId': meta['id'], 'fingerprint': meta['fingerprint'], 'kind': kind,
                 'transmission': 'metadata' if kind in {'video', 'audio'} else 'content'}
        if manifest is not None:
            manifest.append(entry)
        if structured:
            blocks.append({'type': 'text', 'text': f'参考{index}：{meta["name"]}（资产 ID：{meta["id"]}）'})
        if kind == 'text':
            blocks.append({'type': 'text', 'text': f'参考文件：{meta["name"]}\n{reference_text(data)}'})
        elif kind in {'video', 'audio'}:
            info = {key: meta[key] for key in ('id', 'name', 'kind', 'durationMs', 'width', 'height', 'sampleRate', 'channels') if meta.get(key) is not None}
            info.setdefault('kind', kind)
            blocks.append({'type': 'text', 'text': '素材信息（未提供音画内容，不得推测或声称已观看/听取；是否可作生成参考由所选生成模型决定）：' + json.dumps(info, ensure_ascii=False)})
        else:
            mime = image_type(data)
            if kind != 'image' or mime is None:
                raise ProjectError('当前对话支持图片及文本内容，视频和音频仅传素材信息；此文件格式不支持引用。')
            if len(data) > agent_rules['imageBytes']:
                raise ProjectError('单张对话参考图片应不超过 32 MB。', 413)
            if enforce_http_budget and encoded_size + 4 * ((len(data) + 2) // 3) > limit:
                raise ProjectError('正文和参考编码后的请求过大，请减少参考或缩小文件；当前输入已保留。', 413)
            blocks.append({'type': 'image_url', 'image_url': {'url': data_uri(data, mime)}})
        if enforce_http_budget:
            encoded_size += sum(len(json.dumps(block, ensure_ascii=False).encode()) + (2 if index else 0)
                                for index, block in enumerate(blocks[previous:], previous))
            if encoded_size > limit:
                raise ProjectError('正文和参考编码后的请求过大，请减少参考或缩小文件；当前输入已保留。', 413)
    content = blocks if message['assets'] else text
    if enforce_http_budget:
        request_size(content, limit)
    return content


_SRT_TIMING = re.compile(
    r'^\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*'
    r'(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})')


def subtitle_cues(data, duration_ms):
    """Parse an SRT file so the provider never has to reject a range it cannot reach."""
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise ProjectError('字幕文件需使用 UTF-8 编码。', 422, code='audio_subtitle_encoding') from None
    cues = []
    for line in text.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        match = _SRT_TIMING.match(line)
        if not match:
            continue
        start = (int(match.group(1)) * 3_600_000 + int(match.group(2)) * 60_000
                 + int(match.group(3)) * 1_000 + int(match.group(4).ljust(3, '0')[:3]))
        end = (int(match.group(5)) * 3_600_000 + int(match.group(6)) * 60_000
               + int(match.group(7)) * 1_000 + int(match.group(8).ljust(3, '0')[:3]))
        cues.append((start, end))
    if not cues:
        raise ProjectError('字幕文件需为有效的 SRT，每条字幕需包含“开始 --> 结束”时间行。', 422,
                           code='audio_subtitle_format')
    if any(end < start for start, end in cues):
        raise ProjectError('字幕条目的结束时间不能早于开始时间。', 422, code='audio_subtitle_range')
    if any(later[0] <= earlier[0] for earlier, later in zip(cues, cues[1:])):
        raise ProjectError('字幕条目的开始时间必须按顺序递增。', 422, code='audio_subtitle_order')
    if duration_ms is not None and max(end for _, end in cues) > duration_ms + 500:
        raise ProjectError('字幕时间轴超出视频时长，请改用与该视频对应的 SRT。', 422, code='audio_subtitle_range')
    return cues


def seed_audio_references(store, task, rules, result, overrides):
    total_ms = 0
    parameters = task.get('parameters') or {}
    operation = parameters.get('taskType')
    dubbing = operation == 'dubbing'
    separating = operation == 'separation'
    voice = parameters.get('voice')
    if voice and operation not in {'text2audio', 'reference'}:
        raise ProjectError('音色选择只用于文生音频或参考生音频；翻配沿用原片音色，分轨不选择音色。', 422,
                           code='audio_voice_scope')
    video_url = parameters.get('video_url')
    output_video = bool(parameters.get('output_video'))
    low_ms, high_ms = SEED_AUDIO_SEPARATION_MS if separating else SEED_AUDIO_REFERENCE_MS
    budget_ms = SEED_AUDIO_SEPARATION_TOTAL_MS if separating else SEED_AUDIO_REFERENCE_TOTAL_MS
    result['audio_role'] = 'separate_audio' if separating else 'reference_audio'
    for data, meta, source_kind in references(store, task['projectId'], task['referenceIds'], overrides):
        entry = {'assetId': meta['id'], 'fingerprint': meta['fingerprint'], 'kind': source_kind, 'transmission': 'content'}
        if source_kind == 'image':
            mime = image_type(data)
            if mime not in {'image/png', 'image/jpeg', 'image/webp'} or len(data) > rules['imageBytes']:
                raise ProjectError(f'“{meta["name"]}”不能作为参考图片：需为 PNG、JPEG 或 WEBP，且不超过大小限制。', 422, code='audio_reference_image')
            if len(result['images']) >= rules['maxImages']:
                raise ProjectError(f'Seed Audio 1.5 最多引用 {rules["maxImages"]} 张图片。', 422, code='audio_reference_count')
            result['images'].append(data_uri(data, mime))
            result['imageRoles'].append('reference_image')
            result['manifest'].append({**entry, 'role': 'reference_image'})
        elif source_kind == 'audio':
            if meta['type'] not in {'audio/wav', 'audio/x-wav', 'audio/mpeg'} or len(data) > SEED_AUDIO_REFERENCE_BYTES:
                raise ProjectError('参考音频需为不超过 15 MB 的 WAV 或 MP3。', 422, code='audio_reference_audio')
            duration = meta.get('durationMs')
            low, high = low_ms, high_ms
            if duration is None or not low <= duration <= high:
                raise ProjectError(f'参考音频需为 {low // 1000}—{high // 1000} 秒。', 422, code='audio_reference_audio')
            total_ms += duration
            if len(result['audios']) >= rules['maxAudios'] or total_ms > budget_ms:
                raise ProjectError(f'参考音频最多 {rules["maxAudios"]} 段、合计不超过 {budget_ms // 1000} 秒。', 422, code='audio_reference_count')
            mime = {'audio/x-wav': 'audio/wav', 'audio/mpeg': 'audio/mp3'}.get(meta['type'], meta['type'])
            result['audios'].append(data_uri(data, mime))
            result['manifest'].append({**entry, 'role': result['audio_role']})
        elif source_kind == 'video':
            if separating:
                raise ProjectError('分轨只接收一段音频，不支持视频。', 422, code='audio_separation_video')
            duration = meta.get('durationMs')
            low, high = SEED_AUDIO_DUBBING_MS
            accepted = {'video/mp4'} if dubbing else {'video/mp4', 'video/quicktime'}
            if meta.get('type') not in accepted or duration is None or not low <= duration <= high:
                if dubbing:
                    raise ProjectError('翻配视频需为 MP4，时长 4 秒至 6 分钟。', 422, code='audio_dubbing_video')
                raise ProjectError('参考视频需为 MP4 或 MOV，时长 4 秒至 6 分钟。', 422, code='audio_reference_video')
            if len(result['videos']) >= rules['maxVideos']:
                raise ProjectError('Seed Audio 1.5 一次只能引用一段视频。', 422, code='audio_reference_count')
            result['videos'].append(data)
            result['videoDurationMs'] = duration
            result['manifest'].append({**entry, 'role': 'dubbing_video' if dubbing else 'reference_video'})
        else:
            raise ProjectError(f'“{meta["name"]}”：Seed Audio 1.5 不接受这个素材。', 422, code='audio_reference_mix')
    if video_url:
        if separating:
            raise ProjectError('分轨只接收一段音频，不支持视频链接。', 422, code='audio_separation_video')
        if not result['videos']:
            result['videoUrls'].append(video_url)
            result['manifest'].append({'kind': 'video', 'transmission': 'url', 'url': video_url,
                                       'role': 'dubbing_video' if dubbing else 'reference_video'})
    subtitle_id = (task.get('parameters') or {}).get('subtitleAssetId')
    if subtitle_id:
        if not dubbing or not (result['videos'] or result['videoUrls']):
            raise ProjectError('字幕文件只在翻配视频时使用。', 422, code='audio_subtitle_scope')
        data, meta = store.asset(task['projectId'], str(subtitle_id))
        if meta.get('type') not in {'text/plain', 'application/x-subrip'} or len(data) > SEED_AUDIO_SUBTITLE_BYTES:
            raise ProjectError('字幕文件需为不超过 2 MB 的 SRT。', 422, code='audio_subtitle_asset')
        subtitle_cues(data, result.get('videoDurationMs') or SEED_AUDIO_DUBBING_MS[1])
        result['subtitle'] = data
        result['manifest'].append({'assetId': meta['id'], 'fingerprint': meta['fingerprint'], 'kind': 'text',
                                   'transmission': 'content', 'role': 'custom_subtitle'})
    if voice and len(result['audios']) >= rules['maxAudios']:
        raise ProjectError(f'音色与参考音频合计最多 {rules["maxAudios"]} 段。', 422, code='audio_reference_count')
    if output_video and not ((result['videos'] or result['videoUrls']) and operation in {'text2audio', 'reference'}):
        raise ProjectError('可播放配音成片需要引用一段视频，并选择文生音频或参考生音频。', 422,
                           code='audio_output_video_scope')
    if (result['videos'] or result['videoUrls']) and result['images']:
        raise ProjectError('Seed Audio 1.5 的视频参考与图片参考不能同时使用。', 422, code='audio_reference_mix')
    if dubbing and result['audios']:
        raise ProjectError('翻配视频不能再搭配音频参考，请改用普通音频参考生成。', 422, code='audio_reference_mix')
    if result['images'] and result['audios']:
        raise ProjectError('Seed Audio 1.5 的图片参考与音频参考不能同时使用。', 422, code='audio_reference_mix')
    if result['images'] and voice:
        raise ProjectError('图片参考不能与预置音色同时使用；请在生成要求中描述音色，或移除图片参考。', 422,
                           code='audio_reference_mix')
    return result


def continuation_source(store, project_id, meta, config):
    """Remote job ID of an earlier clip this same H3 service generated; its latents stay server-side."""
    message = f'“{meta["name"]}”不能接续：需引用由当前 vLLM-Omni H3 服务生成并已完成的视频，上传或其他模型生成的视频不能接续。'
    if not meta.get('generationTaskId'):
        raise ProjectError(message, 409)
    try:
        source = store.generation_task(project_id, meta['generationTaskId'])
    except (OSError, ValueError, KeyError, ProjectError):
        raise ProjectError(message, 409) from None
    if (source['kind'] != 'video' or source['status'] != 'succeeded' or not source.get('externalTaskId')
            or source['baseURL'].rstrip('/') != config['url'].rstrip('/') or source['model'] != config['modelId']):
        raise ProjectError(message, 409)
    return source['externalTaskId']


def generation_references(store, task, config, *, complete=True, overrides=None):
    kind = task['kind']
    rules = input_rules({**config, 'kind': 'agent' if kind == 'text' else kind})
    mode = task.get('videoMode', 'first_frame')
    h3_image = rules['profile'] == 'vllm-omni-minimax-h3-image'
    content = task.get('promptContent')
    prompt = project_content(content, speech=kind == 'audio')[0] if content is not None and not h3_image else task['prompt']
    result = {'prompt': prompt, 'images': [], 'imageRoles': [], 'audios': [], 'videos': [], 'videoUrls': [], 'manifest': [], 'subtitle': None, 'rules': rules, 'adjustments': [], 'uploads': [], 'continueFrom': None, 'continueSize': None, 'control': None, 'guides': [], 'videoDurationMs': None}
    media_seconds = rules.get('referenceMediaSeconds') or REFERENCE_MEDIA_SECONDS
    ark_video = kind == 'video' and rules['profile'] in {'seedance-2.0', 'seedance-2.5', 'seedance-2.6'}
    ark_assets = task.get('arkReferenceAssetIds', {}) if ark_video else {}
    if kind == 'text':
        result['content'] = reference_content(store, task['projectId'], {'text': task['prompt'], 'content': task.get('promptContent'), 'assets': [{'id': asset_id} for asset_id in task['referenceIds']]}, manifest=result['manifest'], overrides=overrides)
        request_size(result['content'], rules['requestBytes'])
        return result
    if kind == 'audio':
        if rules.get('referencesAllowed') is False and task['referenceIds']:
            if rules['profile'] == 'minimax-speech':
                raise ProjectError('MiniMax 语音合成不支持参考素材，请直接填写朗读文本并选择音色。', 422, code='minimax_speech_reference')
            if rules['profile'] == 'zhipu-speech':
                raise ProjectError('GLM-TTS 不支持参考素材，请直接填写朗读文本并选择音色。', 422, code='zhipu_speech_reference')
            if rules['profile'] == 'bailian-speech':
                raise ProjectError('阿里云百炼语音合成不支持参考素材，请直接填写朗读文本并选择音色。', 422,
                                   code='bailian_speech_reference')
            raise ProjectError('MOSS 语音生成不支持参考素材，请直接填写朗读文本和音色 ID。', 422, code='moss_speech_reference')
        if rules.get('referencesAllowed'):
            return seed_audio_references(store, task, rules, result, overrides)
        # Historical context remains recorded; it is never appended to speech.
        result['manifest'] = [{'assetId': meta['id'], 'fingerprint': meta['fingerprint'], 'kind': source_kind, 'transmission': 'context_only'}
                              for _, meta, source_kind in references(store, task['projectId'], task['referenceIds'], overrides)]
        return result
    if kind == 'video' and mode not in rules['videoModes']:
        raise ProjectError('当前模型不支持接续生成，请选择支持接续的 MiniMax-H3 模型。' if mode == 'continuation'
                           else '当前模型接口尚未接通素材参考模式，请选择该模型支持的生成方式。')
    segment = task.get('h3Segment') or task.get('h3Guide')
    if segment and (kind != 'video' or mode != 'reference' or not supports_h3_segments(
            rules['profile'], (rules.get('videoCapabilities') or {}).get('timelineGuides'))):
        raise unsupported_h3_segment()
    segment_video_limit = 1 if segment else rules.get('maxVideos', 0)
    dual_frames = kind == 'video' and mode == 'first_frame' and config.get('videoAdapter') == 'fasth3_dual'
    total_audio_ms, total_video_ms, media_bytes = 0, 0, 0
    source_metadata, text_context = [], []
    image_labels = {}
    mentioned = {str(part['assetId']) for part in content or () if part['type'] == 'reference'}
    roles_by_asset: dict[str, list[str]] = {}
    for value in task.get('referenceRoles') or []:
        roles_by_asset.setdefault(str(value['assetId']), []).append(value['role'])
    padded_reference = None
    slot_roles = set()
    for index, (data, meta, source_kind) in enumerate(references(store, task['projectId'], task['referenceIds'], overrides), 1):
        entry = {'assetId': meta['id'], 'fingerprint': meta['fingerprint'], 'kind': source_kind, 'transmission': 'content'}
        ark_id = ark_assets.get(str(meta['id']))
        if source_kind == 'video' and kind == 'video' and mode == 'continuation':
            if result['continueFrom']:
                raise ProjectError('接续生成只能引用一段上一段视频。')
            result['continueFrom'] = continuation_source(store, task['projectId'], meta, config)
            result['continueSize'] = (meta.get('width'), meta.get('height'))
            # The service continues from its cached latents; the file is not uploaded.
            entry.update(role='continuation_source', transmission='latent')
            result['manifest'].append(entry)
            continue
        media_bytes += len(data)
        if source_kind == 'video' and kind == 'video' and mode == 'control':
            # The structure video travels as control_reference: no <Video N> tag, and its length is the output's.
            if result['control']:
                raise ProjectError('结构控制只能连接一个控制视频。')
            duration = meta.get('durationMs')
            low, high = CONTROL_VIDEO_SECONDS
            if meta['type'] not in {'video/mp4', 'video/quicktime'} or len(data) > rules['videoBytes']:
                raise ProjectError(f'控制视频需为不超过 {rules["videoBytes"] // (1024 * 1024)} MB 的 MP4 或 MOV。')
            if duration is None or not low * 1000 <= duration <= high * 1000 + 50:
                raise ProjectError(f'控制视频需为 {low}–{high} 秒的有效视频。')
            result['control'] = meta['id']
            entry['role'] = 'control_video'
            result['manifest'].append(entry)
            result['uploads'].append({'assetId': str(meta['id']), 'name': meta['name'], 'kind': 'video',
                                      'mime': meta['type'], 'data': data})
            continue
        source_metadata.append((meta, source_kind))
        if source_kind == 'video' and not (kind == 'video' and mode == 'reference' and segment_video_limit):
            raise ProjectError(f'“{meta["name"]}”：当前模型不支持视频参考，请尝试使用其他模型的素材参考模式。')
        if source_kind == 'text':
            if rules['profile'] == 'moss-image':
                try:
                    layout = json.loads(prompt)
                except ValueError:
                    layout = None
                if isinstance(layout, dict):
                    raise ProjectError('MOSS 布局 JSON 不支持附加文本参考，请将要求写入 JSON 或移除文本参考。', 422, code='moss_layout_reference')
            # Only an @-mentioned text keeps its label, so the inline mention
            # still points at its body; a connected text joins the prompt as is.
            body = reference_text(data)
            context = f'\n\n参考{index}：{meta["name"]}\n{body}' if str(meta['id']) in mentioned else f'\n\n{body}'
            result['prompt'] += context
            text_context.append(context)
            entry['role'] = 'text'
        elif source_kind == 'image':
            asset_roles = [value for value in task.get('referenceRoles') or [] if str(value['assetId']) == str(meta['id'])]
            pinned = [value['frameTimeMs'] for value in asset_roles if value['role'] == 'keyframe']
            if pinned:
                if not (kind == 'video' and mode == 'reference' and rules.get('maxKeyframes')):
                    raise ProjectError('当前模型或生成模式不支持指定帧生成，请移除关键帧。', 422, code='keyframe_unsupported')
                guide_mime = image_type(data)
                if guide_mime not in {'image/png', 'image/jpeg', 'image/webp'} or len(data) > rules['imageBytes']:
                    raise ProjectError(f'“{meta["name"]}”不能作为关键帧：需为不超过大小限制的 PNG、JPEG 或 WEBP 图片。', 422, code='keyframe_image')
                guide = normalize_reference_image(
                    data, guide_mime, meta.get('width'), meta.get('height'),
                    rules.get('referenceImageEdges'), max_bytes=rules['imageBytes'])
                if guide is not None:
                    media_bytes += len(guide.data) - len(data)
                    data, guide_mime = guide.data, guide.mime
                    result['adjustments'].append({
                        'assetId': meta['id'], 'name': meta['name'],
                        'from': f'{meta.get("width")}×{meta.get("height")}',
                        'to': f'{guide.width}×{guide.height}', 'reason': 'reference_image_edges'})
                for milliseconds in pinned:
                    result['guides'].append({'assetId': str(meta['id']), 'name': meta['name'], 'data': data, 'mime': guide_mime,
                                             'frame': keyframe_frame(milliseconds)})
                    result['manifest'].append({**entry, 'role': 'keyframe', 'frameTimeMs': milliseconds})
                if all(value['role'] == 'keyframe' for value in asset_roles):
                    media_bytes += len(data) * (len(pinned) - 1)
                    source_metadata.pop()
                    continue
                media_bytes += len(data) * len(pinned)
            mime = image_type(data)
            if rules['profile'] == 'minimax-h3-image':
                mime = mime or heif_type(data)
            if mime is None:
                raise ProjectError(f'“{meta["name"]}”不是已支持的参考图片格式。')
            width, height = meta.get('width'), meta.get('height')
            normalised = normalize_reference_image(
                data, mime, width, height, rules.get('referenceImageEdges'), max_bytes=rules['imageBytes'])
            if normalised is not None:
                media_bytes += len(normalised.data) - len(data)
                result['adjustments'].append({
                    'assetId': meta['id'], 'name': meta['name'],
                    'from': f'{width}×{height}', 'to': f'{normalised.width}×{normalised.height}',
                    'reason': 'reference_image_edges'})
                entry['adjustment'] = f'{width}×{height} → {normalised.width}×{normalised.height}'
                data, mime, width, height = normalised.data, normalised.mime, normalised.width, normalised.height
            if len(data) > rules['imageBytes']:
                raise ProjectError(f'“{meta["name"]}”超过当前接口参考图片大小限制。', 413)
            output_name = meta['name']
            if rules['profile'] == 'fasth3-omni' and mode == 'reference':
                try:
                    padded = letterbox_fasth3_reference(data, width, height)
                except (OSError, ValueError, Image.DecompressionBombError):
                    raise ProjectError(f'“{meta["name"]}”无法转换为接口支持的参考图。', 422, code='reference_invalid') from None
                if padded is not None:
                    padded_reference = meta['name']
                    media_bytes += len(padded) - len(data)
                    if len(padded) > rules['imageBytes']:
                        raise ProjectError(f'“{meta["name"]}”调整为接口支持的画幅后超过参考图片大小限制。', 413)
                    data, mime = padded, 'image/png'
                    output_name = meta['name'].rsplit('.', 1)[0] + '.png'
            if rules['profile'] in {'seedance-2.0', 'seedance-2.6'} and (width is None or height is None or not 300 <= width <= 6000 or not 300 <= height <= 6000 or not .4 <= width / height <= 2.5):
                raise ProjectError(f'“{meta["name"]}”不符合视频参考图片尺寸要求：边长 300—6000 像素，宽高比 0.4—2.5。')
            if rules['profile'] == 'seedream-5.0-pro' and (width is None or height is None or min(width, height) <= 14 or not 196 <= width * height <= 36000000 or not 1 / 16 <= width / height <= 16):
                raise ProjectError(f'“{meta["name"]}”不符合当前图片模型的参考尺寸要求。')
            if rules['profile'] == 'minimax-h3-image':
                validate_minimax_image_reference(mime, width, height)
            roles = ['reference_image']
            if kind == 'video' and mode == 'first_frame':
                # Frame slots are per-slot: one image each, and the slot the
                # caller asked for is kept so Ark receives last_frame as such.
                # A plain 'reference' role is a first frame, matching what a
                # single image meant before last_frame existed; it never turns
                # into a last frame implicitly. One asset may fill both slots,
                # so every requested role is emitted as its own anchor.
                requested = [role for role in roles_by_asset.get(str(meta['id']), ())
                             if role in {'first_frame', 'last_frame'}]
                roles = requested or ['first_frame']
            result['uploads'].append({'assetId': str(meta['id']), 'name': output_name, 'kind': 'image',
                                      'mime': mime, 'data': data})
            uri = f'asset://{ark_id}' if ark_id else data_uri(data, mime)
            for role in roles:
                if kind == 'video' and mode == 'first_frame':
                    if role in slot_roles:
                        raise ProjectError('首尾帧每个槽位只能使用一张图片，请在画布上明确指定首帧和尾帧。')
                    slot_roles.add(role)
                result['images'].append(uri)
                result['imageRoles'].append(role)
                number = len(result['images'])
                if h3_image:
                    image_labels[str(meta['id'])] = f'第{number}张参考图'
                elif not dual_frames:
                    result['prompt'] += f'\n参考{index}：{meta["name"]}，对应第{number}张参考图片（图片{number}，<Picture {number}>）。'
                result['manifest'].append({**entry, 'role': role, 'number': number})
            continue
        elif source_kind == 'video':
            duration = meta.get('durationMs')
            if meta['type'] not in {'video/mp4', 'video/quicktime'} or len(data) > rules['videoBytes']:
                raise ProjectError(f'参考视频需为不超过 {rules["videoBytes"] // (1024 * 1024)} MB 的 MP4 或 MOV。')
            if duration is None or not 0 < duration <= media_seconds * 1000:
                raise ProjectError(f'参考视频需为不超过 {media_seconds} 秒的有效视频。')
            if rules['profile'] == 'seedance-2.6':
                w, h = meta.get('width'), meta.get('height')
                fps = meta.get('frameRate')
                if (duration < 2000 or not w or not h or not 300 <= min(w, h) <= max(w, h) <= 6000
                        or not .4 <= w / h <= 2.5 or not 407696 <= w * h <= 8847360
                        or fps is not None and not 24 <= fps <= 60):
                    raise ProjectError('请核对 Seedance 2.6 参考视频尺寸、像素数和帧率。', 422, code='seedance_dimensions')
            total_video_ms += duration
            if ark_assets and not ark_id:
                raise ProjectError('Seedance 的参考视频需要方舟已入库的 Asset ID。请先设置此片段的方舟素材。', 422,
                                   code='ark_video_reference_asset_required')
            result['videos'].append(f'asset://{ark_id}' if ark_id else data_uri(data, meta['type']))
            result['uploads'].append({'assetId': str(meta['id']), 'name': meta['name'], 'kind': 'video',
                                      'mime': meta['type'], 'data': data})
            number = len(result['videos'])
            result['prompt'] += f'\n参考{index}：{meta["name"]}，对应 <Video {number}>。'
            entry.update(role='reference_video', number=number)
        elif source_kind == 'audio' and kind == 'video' and mode in {'reference', 'continuation'} and rules['maxAudios']:
            if meta['type'] not in {'audio/wav', 'audio/x-wav', 'audio/mpeg'} or len(data) > 15 * 1024 * 1024:
                raise ProjectError('参考音频需为不超过 15 MB 的 WAV 或 MP3。')
            duration = meta.get('durationMs')
            if duration is None or not 2000 <= duration <= media_seconds * 1000:
                raise ProjectError(f'参考音频需为 2—{media_seconds} 秒，请先检查文件时长。')
            total_audio_ms += duration
            result['audios'].append(data_uri(data, 'audio/wav' if meta['type'] == 'audio/x-wav' else meta['type']))
            result['uploads'].append({'assetId': str(meta['id']), 'name': meta['name'], 'kind': 'audio',
                                      'mime': meta['type'], 'data': data})
            number = len(result['audios'])
            result['prompt'] += f'\n参考{index}：{meta["name"]}，对应音频{number}（<Audio {number}>）。'
            entry.update(role='reference_audio', number=number)
        else:
            raise ProjectError(f'“{meta["name"]}”：当前模型和生成模式暂不支持此类参考，当前输入已保留。')
        result['manifest'].append(entry)
    # A first/last keyframe pair is two images; models that only take a
    # first frame stay at one.
    frame_limit = 2 if 'last_frame' in (rules.get('frameRoles') or ()) else 1
    maximum = frame_limit if kind == 'video' and mode == 'first_frame' else rules['maxImages']
    if dual_frames:
        # The service takes the anchors in first/last order whatever order the
        # canvas listed them, and records which upload is the tail anchor.
        order = [i for i, role in enumerate(result['imageRoles']) if role == 'first_frame']
        order += [i for i, role in enumerate(result['imageRoles']) if role != 'first_frame']
        result['images'] = [result['images'][i] for i in order]
        result['imageRoles'] = [result['imageRoles'][i] for i in order]
        result['frameIndices'] = [0 if role == 'first_frame' else -1 for role in result['imageRoles']]
    if result['images'] and not maximum:
        raise ProjectError('当前模型只按文字生成，不支持参考图片；请移除图片参考，或把外观要求写进提示词。当前输入已保留。')
    if len(result['images']) > maximum:
        raise ProjectError(f'当前生成模式最多使用 {maximum} 张参考图片；多图视频请使用素材参考模式。')
    if len(result['audios']) > rules['maxAudios'] or total_audio_ms > media_seconds * 1000:
        raise ProjectError(f'参考音频最多 {rules["maxAudios"]} 段，总时长不超过 {media_seconds} 秒。')
    if padded_reference is not None and not result['videos']:
        raise ProjectError(f'FastH3 参考图“{padded_reference}”的两边须为 256–5760 像素，宽高比须为 0.4–2.5。',
                           code='reference_invalid')
    if complete and kind == 'video' and mode == 'control' and not result['control']:
        raise ProjectError('结构控制需要连接一个控制视频（例如人物深度视频）。')
    if complete and mode == 'continuation' and not result['continueFrom']:
        raise ProjectError('接续生成需要引用上一段由 vLLM-Omni H3 生成的视频。')
    result['guides'].sort(key=lambda guide: guide['frame'])
    if len(result['guides']) > rules.get('maxKeyframes', 0):
        raise ProjectError(f'最多指定 {rules.get("maxKeyframes", 0)} 个关键帧。', 422, code='keyframe_count')
    if segment and (len(result['videos']) > segment_video_limit or complete and not result['videos']):
        raise ProjectError('H3 分段生成必须且只能引用一段源视频。', 422, code='h3_timeline_guides_source_limit')
    if len(result['videos']) > segment_video_limit or total_video_ms > media_seconds * 1000:
        raise ProjectError(f'视频参考最多 {segment_video_limit} 段，总时长不超过 {media_seconds} 秒。')
    if rules['profile'] == 'fasth3-omni' and len(result['images']) + len(result['videos']) + len(result['audios']) > FASTH3_MEDIA_REFERENCE_LIMIT:
        raise ProjectError(f'FastH3-Omni 的图片、视频和音频参考合计最多 {FASTH3_MEDIA_REFERENCE_LIMIT} 项。')
    if media_bytes > 100 * 1024 * 1024:
        raise ProjectError('参考素材合计超过 100 MB，请缩小文件。', 413)
    if complete and not rules.get('audioReferenceStandalone') and result['audios'] and not (result['images'] or result['videos']) and mode != 'continuation':
        raise ProjectError('音频参考须搭配至少一张参考图片或一段参考视频。')
    if rules['profile'] == 'fasth3-omni' and not dual_frames:
        from opendirector.integrations.fasth3 import native_prompt
        result['prompt'] = native_prompt(task, source_metadata) + ''.join(text_context)
    if h3_image and content is not None:
        prompt = project_content(content, reference_labels=image_labels)[0]
        result['prompt'] = prompt + ''.join(text_context)
    if not prompt.strip():
        # A blank prompt is implicitly the connected text reference itself.
        result['prompt'] = result['prompt'].lstrip()
    if rules['profile'] in {'moss-image', 'comfyui-moss-image'}:
        from opendirector.domain.providers.moss_image import validate_moss_image_prompt
        validate_moss_image_prompt(result['prompt'])
    if len(result['prompt']) > 20000:
        raise ProjectError('正文及文本参考超过当前生成长度限制，请缩短后重试。')
    guide_bytes = sum(4 * ((len(guide['data']) + 2) // 3) for guide in result['guides'])
    request_size({key: result[key] for key in ('prompt', 'images', 'audios', 'videos')}, rules['requestBytes'] - 4096 - guide_bytes)
    return result
