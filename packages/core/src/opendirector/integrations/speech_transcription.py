import json
import math

from opendirector.domain.providers.capabilities import TranscriptionRequest
from opendirector.integrations.http_settings import auth_headers
from opendirector.integrations.model_adapters import ModelAdapter, _call, _client
from opendirector.integrations.volcengine import bounded, endpoint


def transcription_result(value):
    if not isinstance(value, dict) or not isinstance(value.get('text'), str) or not value['text'].strip():
        raise ValueError('Missing transcript')
    segments = value.get('segments')
    if not isinstance(segments, list) or not segments or len(segments) > 100000:
        raise ValueError('Missing timestamped segments')
    for segment in segments:
        if not isinstance(segment, dict) or not isinstance(segment.get('text'), str):
            raise ValueError('Invalid segment')
        start, end = segment.get('start'), segment.get('end')
        if any(isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) for item in (start, end)) or not 0 <= start <= end:
            raise ValueError('Invalid segment timestamps')
        if segment.get('speaker') is not None and not isinstance(segment['speaker'], (str, int)):
            raise ValueError('Invalid speaker')
    return value


class SpeechTranscription(ModelAdapter):
    capabilities = frozenset({'audio.transcribe'})

    async def transcribe(self, config, request: TranscriptionRequest):
        async def work():
            async with _client(self, config, timeout=1800) as client:
                async with client.stream('POST', endpoint(config['url'], '/audio/transcriptions'),
                        headers=auth_headers(config), data={'model': config['modelId'], 'response_format': 'diarized_json'},
                        files={'file': (request.filename, request.audio, 'application/octet-stream')}) as response:
                    value = json.loads(await bounded(response, stage='submit', secrets=(config.get('apiKey', ''),), limit=16 * 1024 * 1024))
            return transcription_result(value)
        return await _call('submit', work)
