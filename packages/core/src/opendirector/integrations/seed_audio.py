"""Volcengine Ark Seed Audio 1.5 content generation."""

import re
from urllib.parse import urlsplit

from opendirector.domain.rule_facts import SEED_AUDIO_MODEL_PREFIX as MODEL_PREFIX

AUDIO_SUFFIXES = frozenset({'mp3', 'wav', 'm4a', 'ogg', 'flac'})
TEXT_SUFFIXES = frozenset({'srt', 'jsonl'})
SPEECH_QUOTES = re.compile(r'[“"]([^“”"\n]+)[”"]')

def is_seed_audio(model_id):
    return isinstance(model_id, str) and model_id.startswith(MODEL_PREFIX)


def quoted_speech(prompt):
    if not isinstance(prompt, str):
        return None
    lines = [match.group(1).strip() for match in SPEECH_QUOTES.finditer(prompt)]
    lines = [line for line in lines if line]
    return '\n'.join(lines) if lines else None


def voice_uri(voice):
    """Ark selects a preset with speaker:// and a Files-registered voice with file://."""
    if voice.startswith(('speaker://', 'file://')):
        return voice
    return f'file://{voice}' if voice.startswith('file-') else f'speaker://{voice}'


def request_body(config, prompt, parameters, images=(), audios=(), audio_role='reference_audio', videos=(), voice=None):
    content = [{'type': 'text', 'text': prompt}]
    content.extend({'type': 'image_url', 'role': 'reference_image', 'image_url': {'url': image}} for image in images)
    if voice:
        content.append({'type': 'audio_url', 'role': audio_role, 'audio_url': {'url': voice_uri(voice)}})
    content.extend({'type': 'audio_url', 'role': audio_role, 'audio_url': {'url': audio}} for audio in audios)
    content.extend({'type': 'video_url', 'role': 'reference_video', 'video_url': {'url': video}} for video in videos)
    body = {'model': config['modelId'], 'content': content,
            'output_format': parameters.get('output_format') or 'mp3'}
    audio = {key: parameters[key] for key in
             ('sample_rate', 'speech_rate', 'loudness_rate', 'pitch_rate')
             if parameters.get(key) is not None}
    if audio:
        body['audio_config'] = audio
    return body


def dubbing_body(config, video_url, parameters, subtitle_url=None):
    config_body = {'target_language': parameters['target_language']}
    if parameters.get('source_language'):
        config_body['source_language'] = parameters['source_language']
    if subtitle_url:
        config_body['custom_subtitle'] = {'url': subtitle_url, 'format': 'srt'}
    include = ['video_url']
    if parameters.get('generate_subtitles', True):
        include += ['subtitles.srt', 'subtitles.jsonl']
    body = {'model': config['modelId'],
            'content': [{'type': 'video_url', 'role': 'dubbing_video',
                         'video_url': {'url': video_url}}],
            'dubbing_config': config_body,
            'include': include}
    return body


def video_type(data):
    brand = data[8:12] if data[4:8] == b'ftyp' else b''
    return 'video/quicktime' if brand in {b'qt  ', b'qt'} else 'video/mp4'


def artifact_suffix(url, allowed, default):
    suffix = urlsplit(url).path.rsplit('.', 1)[-1].lower()
    return suffix if suffix in allowed else default


def _tracks(entries, artifacts, counts=None):
    counts = {} if counts is None else counts
    for entry in entries or []:
        url = entry.get('url') if isinstance(entry, dict) else None
        if not isinstance(url, str) or not url:
            raise ValueError('Seed Audio artifact has no URL')
        track = entry.get('type') if isinstance(entry.get('type'), str) and entry['type'] else 'composite'
        index = counts.get(track, 0)
        counts[track] = index + 1
        artifacts.append(('audio_track', url, artifact_suffix(url, AUDIO_SUFFIXES, 'mp3'), None,
                          f'{track}:{index}'))


def dubbing_artifacts(value):
    content = value.get('content') or {}
    video = content.get('video_url')
    if not isinstance(video, str) or not video:
        raise ValueError('Seed Audio returned no dubbed video')
    artifacts = [('primary', video, artifact_suffix(video, {'mp4', 'mov', 'webm'}, 'mp4'), None, None)]
    _tracks(content.get('audios'), artifacts)
    for key, default_scope in (('subtitles', 'target'), ('subtitles_source', 'source')):
        for entry in content.get(key) or []:
            url = entry.get('url') if isinstance(entry, dict) else None
            if not isinstance(url, str) or not url:
                raise ValueError('Seed Audio subtitle has no URL')
            scope = default_scope
            if key == 'subtitles' and str(entry.get('source') or entry.get('type') or '').lower() == 'source':
                scope = 'source'
            suffix = str(entry.get('format') or '').lower() or artifact_suffix(url, TEXT_SUFFIXES, 'srt')
            artifacts.append(('subtitle', url, suffix, f'{scope}_{suffix}', None))
    return tuple(artifacts)


def audio_artifacts(value, *, separation=False):
    audios = (value.get('content') or {}).get('audios')
    if not isinstance(audios, list) or not audios:
        raise ValueError('Seed Audio returned no audio artifact')
    first = audios[0]
    url = first.get('url') if isinstance(first, dict) else None
    if not isinstance(url, str) or not url:
        raise ValueError('Seed Audio artifact has no URL')
    stem = first.get('type') if separation and isinstance(first.get('type'), str) and first['type'] else None
    primary_track = f'{stem}:0' if stem else None
    artifacts = [('primary', url, artifact_suffix(url, AUDIO_SUFFIXES, 'mp3'), None, primary_track)]
    _tracks(audios[1:], artifacts, {stem: 1} if stem else None)
    return tuple(artifacts)
