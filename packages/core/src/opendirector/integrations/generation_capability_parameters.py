"""Project prepared generation values onto the fields sent by each adapter.

Preparation includes UI and recovery fields. Only values actually transmitted
may be checked against a service's request contract.
"""
from opendirector.domain.input_rules import input_rules
from opendirector.domain.rule_facts import MUSIC_SECONDS_INITIAL
from opendirector.domain.voices import effective_speech_voice
from opendirector.integrations.ark_parameters import normalize_ark_parameters


def generation_capability_parameters(config, kind, parameters, *, has_images=False,
                                     video_mode='first_frame', has_audio=False, continue_size=None, frame_indices=None,
                                     guide_frames=()):
    profile = input_rules(config)['profile']
    if kind == 'image':
        size = parameters.get('size', '')
        if profile == 'minimax-h3-image':
            from opendirector.integrations.model_adapters import MinimaxH3Images
            result = MinimaxH3Images.generation_parameters(size)
        elif profile in {'vllm-omni-image', 'vllm-omni-qwen-image'}:
            from opendirector.integrations.model_adapters import adapter_for
            from opendirector.integrations.vllm_omni_image import WIDTH, HEIGHT
            width, height = map(int, size.split('x')) if 'x' in size else (WIDTH, HEIGHT)
            width, height = adapter_for(config).size(width, height)
            result = dict(size=f'{width}x{height}', response_format='b64_json', output_format='png')
            if profile == 'vllm-omni-image':
                from opendirector.integrations.vllm_omni_image import SAMPLING_FIELDS
                result.update({key: parameters[key] for key in SAMPLING_FIELDS if key in parameters})
        else:
            # The generic OpenAI generation provider does not transmit its
            # internal response_format/output_format preparation defaults.
            result = dict(size=size if 'x' in size else '1024x1024')
            if profile == 'openai-gpt-image' and parameters.get('quality', 'auto') != 'auto':
                result['quality'] = parameters['quality']
            if profile == 'moss-image':
                result.update(response_format='url', prompt_enhance=False)
        if not has_images:
            result['n'] = 1
    elif kind == 'audio':
        result = dict(response_format='mp3')
        if config.get('protocol') == 'vllm_omni_music':
            from opendirector.integrations.model_adapters import VllmOmniMusic
            result['max_new_tokens'] = round(parameters.get('duration', MUSIC_SECONDS_INITIAL) * VllmOmniMusic.FRAMES_PER_SECOND)
            if parameters.get('seed') is not None:
                result['seed'] = parameters['seed']
        elif profile == 'moss-speech':
            result.update(voice_id=parameters.get('voice'), delivery_method='url', stream=False)
        else:
            result['voice'] = effective_speech_voice(config, parameters.get('voice'))
    elif kind == 'video':
        if config.get('protocol') == 'volcengine':
            result = normalize_ark_parameters(parameters)
        elif profile == 'vllm-omni-h3':
            from opendirector.integrations.vllm_omni import capability_parameters, generation_fields, timeline_guide_fields
            result = capability_parameters(*generation_fields(parameters, video_mode, has_images=has_images,
                has_audio=has_audio, continue_size=continue_size))
            result.update(timeline_guide_fields(guide_frames))
        elif profile == 'fasth3-omni':
            from opendirector.integrations.fasth3 import generation_fields
            from opendirector.integrations.vllm_omni import timeline_guide_fields
            fields, extra = generation_fields(parameters, frame_indices=frame_indices, continue_size=continue_size)
            result = {**fields, **extra, **timeline_guide_fields(guide_frames)}
        else:
            result = {key: parameters[key] for key in ('size',) if key in parameters}
            if 'duration' in parameters:
                result['seconds'] = parameters['duration']
    else:
        result = {key: parameters[key] for key in ('max_tokens',) if key in parameters}
    size = result.get('size')
    if isinstance(size, str) and 'x' in size:
        try:
            result['width'], result['height'] = map(int, size.split('x'))
        except ValueError:
            pass
    # Keep frame-index presence so an explicit refusal applies to that upload
    # mode too. The remote declaration's parameter schema remains scalar-only.
    return {key: value for key, value in result.items() if type(value) in {str, int, float, bool} or key == 'frame_indices'}
