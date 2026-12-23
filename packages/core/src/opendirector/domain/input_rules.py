"""Explicit adapter profiles, not model-name guesses or online capability probes."""
from urllib.parse import urlsplit
from typing import Literal
from opendirector.domain.rule_facts import (AGENT_IMAGE_BYTES, DEFAULT_VIDEO_BYTES,
    REFERENCE_CONTENT_PARTS, SEED_AUDIO_MODEL_PREFIX)
from opendirector.domain.providers.video_capabilities import capability_fields, seedance_20_variant, seedance_25_variant
from .providers import bailian, happywan, openrouter
from .providers.moss_image import MOSS_IMAGE_PROMPT_CHARACTERS, is_moss_image
from .providers.moss_speech import is_moss_speech
from .providers.minimax_speech import MINIMAX_SPEECH_MODELS, MINIMAX_SPEECH_TEXT_CHARACTERS, is_minimax_speech
from .projects import ProjectError
from .providers.higgsfield import AUDIO_BYTES, IMAGE_BYTES, VIDEO_BYTES, PROFILE, RATIOS, validate_model
from .providers import higgsfield, opendev_magi, runninghub_models
from .providers.kling_models import KLING_MODELS, KLING_RATIOS, PREVIEW, PREVIEW_RATIOS, kling_capabilities
from .providers.bigmodel_image import is_bigmodel_image
from .providers.zhipu_speech import ZHIPU_DEFAULT_VOICE, ZHIPU_SPEECH_CHARACTERS, is_zhipu_speech
from .creation.harness_sources import HARNESS_PROTOCOL

VideoMode = Literal['first_frame', 'reference', 'continuation', 'edit', 'extend']
H3_KEYFRAMES = 8
H3_REFERENCE_IMAGE_EDGES = {'min': 256, 'max': 5760}
H3_IMAGE_PROFILES = frozenset({'minimax-h3-image', 'vllm-omni-minimax-h3-image'})


def _adapter_rules(config):
    url = urlsplit(config['url'])
    host, path = url.hostname, url.path.rstrip('/')
    kind, model = config['kind'], config['modelId']
    rules = {'profile': 'compatible', 'allowedKinds': ['text', 'image'], 'maxImages': 8,
             'maxAudios': 0, 'imageBytes': 8 * 1024 * 1024, 'requestBytes': 48 * 1024 * 1024,
             'videoModes': ['first_frame'] if kind == 'video' else []}
    rules.update(maxVideos=0, videoBytes=DEFAULT_VIDEO_BYTES)
    if config.get('protocol') == HARNESS_PROTOCOL:
        if 'image' not in (config.get('inputModalities') or ()):
            return {**rules, 'profile': 'harness', 'allowedKinds': ['text'], 'maxImages': 0}
        return {**rules, 'profile': 'harness'}
    if config.get('protocol') == openrouter.PROTOCOL:
        openrouter.validate_model(config)
        if kind == 'image':
            rules.update(profile=openrouter.IMAGE_PROFILE, allowedKinds=['text', 'image'], maxImages=10,
                         imageBytes=openrouter.IMAGE_BYTES, requestBytes=openrouter.REQUEST_BYTES,
                         maxPromptCharacters=openrouter.PROMPT_LIMIT)
            return rules
        rules.update(profile=openrouter.VIDEO_PROFILE, allowedKinds=['text', 'image', 'video', 'audio'],
                     maxImages=20, maxVideos=5, maxAudios=5, imageBytes=openrouter.IMAGE_BYTES,
                     videoBytes=openrouter.VIDEO_BYTES, audioBytes=openrouter.AUDIO_BYTES,
                     requestBytes=openrouter.REQUEST_BYTES, maxPromptCharacters=openrouter.PROMPT_LIMIT,
                     videoModes=['first_frame', 'reference'],
                     frameRoles=['first_frame', 'last_frame'] if openrouter.supports_frame_images(model) else [],
                     audioReferenceStandalone=True, generateAudioOptions=[True, False],
                     aspectRatios=list(openrouter.video_ratios(model)))
        return rules
    if config.get('protocol') == 'higgsfield_open':
        validate_model(config)
        if model == higgsfield.MUSE:
            rules.update(profile=higgsfield.MUSE_PROFILE, allowedKinds=['text', 'image', 'video', 'audio'],
                         maxImages=20, maxVideos=6, maxAudios=5, imageBytes=IMAGE_BYTES,
                         videoBytes=VIDEO_BYTES, audioBytes=AUDIO_BYTES,
                         requestBytes=20 * IMAGE_BYTES + 6 * VIDEO_BYTES + 5 * AUDIO_BYTES + 2 * 1024 * 1024,
                         referenceMediaMinSeconds=4, referenceMediaSeconds=30, maxPromptCharacters=32000,
                         videoModes=['reference', 'edit', 'extend', 'first_frame'], frameRoles=[],
                         aspectRatios=list(RATIOS), audioReferenceStandalone=True, generateAudioOptions=[True])
            return rules
        if model == higgsfield.KLING:
            rules.update(profile=higgsfield.KLING_PROFILE, maxImages=2, imageBytes=IMAGE_BYTES,
                         requestBytes=2 * IMAGE_BYTES + 2 * 1024 * 1024, maxPromptCharacters=52000,
                         frameRoles=['first_frame', 'last_frame'], aspectRatios=list(RATIOS),
                         generateAudioOptions=[True])
            return rules
        rules.update(profile=PROFILE, allowedKinds=['text', 'image', 'video', 'audio'],
                     maxImages=10, maxVideos=5, maxAudios=5, imageBytes=IMAGE_BYTES,
                     videoBytes=VIDEO_BYTES, audioBytes=AUDIO_BYTES,
                     requestBytes=10 * IMAGE_BYTES + 5 * VIDEO_BYTES + 5 * AUDIO_BYTES + 2 * 1024 * 1024,
                     referenceMediaMinSeconds=2, referenceMediaSeconds=30, maxPromptCharacters=15000,
                     videoModes=['first_frame', 'reference'], frameRoles=['first_frame', 'last_frame'],
                     audioReferenceStandalone=True, aspectRatios=list(RATIOS))
        return rules
    if config.get('protocol') == opendev_magi.SAND_PROTOCOL:
        opendev_magi.validate_model(config)
        rules.update(profile=opendev_magi.SAND_PROFILE, allowedKinds=['text', 'image', 'video', 'audio'],
                     maxImages=10, maxVideos=5, maxAudios=5, imageBytes=29_999_999,
                     videoBytes=200_000_000, audioBytes=15_000_000, requestBytes=1_375_000_000,
                     referenceMediaMinSeconds=2, referenceMediaSeconds=30, audioReferenceStandalone=True,
                     maxPromptCharacters=opendev_magi.PROMPT_LIMIT, videoModes=['first_frame', 'reference'],
                     frameRoles=['first_frame', 'last_frame'], aspectRatios=list(RATIOS), generateAudioOptions=[True, False])
        return rules
    if config.get('protocol') == opendev_magi.PROTOCOL:
        opendev_magi.validate_model(config)
        rules.update(profile=opendev_magi.PROFILE, allowedKinds=['text', 'image'] if config.get('nextLabsToken') else ['text'],
                     maxImages=10 if config.get('nextLabsToken') else 0, imageBytes=30_000_000, requestBytes=410_000_000, maxPromptCharacters=opendev_magi.PROMPT_LIMIT,
                     videoModes=['first_frame', 'reference'], frameRoles=[],
                     aspectRatios=list(RATIOS), generateAudioOptions=[True, False])
        return rules
    if kind == 'image' and config.get('protocol') == 'bailian_image':
        bailian.validate_connection(kind, config)
        rules.update(profile='bailian-image', allowedKinds=['text'], maxImages=0,
                     maxPromptCharacters=bailian.IMAGE_PROMPT_LIMIT)
        return rules
    if is_bigmodel_image(config):
        rules.update(profile='bigmodel-glm-image', allowedKinds=['text'], maxImages=0)
        return rules
    if (kind == 'image' and config.get('protocol') == 'openai'
            and url.scheme == 'https' and host == 'api.minimax.cn' and url.port in {None, 443}
            and path == '/v1' and model in {'MiniMax-H3-Image', 'MiniMax-H3-Image-Highspeed'}):
        rules.update(profile='minimax-h3-image', maxImages=16,
                     imageBytes=64 * 1024 * 1024, requestBytes=64 * 1024 * 1024)
        return rules
    if (kind == 'image' and config.get('protocol') == 'openai'
            and config.get('connectionType') == 'self_hosted'
            and model.rsplit('/', 1)[-1].lower() == 'minimax-h3-image'):
        rules.update(profile='vllm-omni-minimax-h3-image')
        return rules
    if (kind == 'image' and config.get('protocol') == 'openai'
            and config.get('connectionType') == 'self_hosted'
            and model in {'OpenMOSS-Team/MOSS-Image-Base', 'OpenMOSS-Team/MOSS-Image-SFT', 'moss-image-sft-8step'}):
        rules.update(profile='vllm-omni-moss-image', allowedKinds=['text'], maxImages=0)
        return rules
    if kind == 'image' and config.get('protocol') == 'comfyui':
        if model != 'OpenMOSS-Team/MOSS-Image-SFT' or host != '127.0.0.1' or config.get('connectionType') != 'self_hosted':
            from .providers.local_models import local_error
            raise local_error('local_model_recipe')
        rules.update(profile='comfyui-moss-image', allowedKinds=['text'], maxImages=0,
                     maxPromptCharacters=MOSS_IMAGE_PROMPT_CHARACTERS)
        return rules
    if is_moss_image(config):
        rules.update(profile='moss-image', allowedKinds=['text'], maxImages=0,
                     maxPromptCharacters=MOSS_IMAGE_PROMPT_CHARACTERS)
        return rules
    if is_moss_speech(config):
        rules.update(profile='moss-speech', allowedKinds=[], maxImages=0,
                     voiceRequired=True, referencesAllowed=False)
        return rules
    if is_minimax_speech(config):
        if config['modelId'] not in MINIMAX_SPEECH_MODELS:
            raise ProjectError('不支持该 MiniMax 语音型号，请选择预设中的型号。', 422, code='minimax_speech_model')
        rules.update(profile='minimax-speech', allowedKinds=[], maxImages=0, voiceRequired=True,
                     referencesAllowed=False, maxPromptCharacters=MINIMAX_SPEECH_TEXT_CHARACTERS)
        return rules
    if is_zhipu_speech(config):
        rules.update(profile='zhipu-speech', allowedKinds=[], maxImages=0, voiceRequired=True,
                     referencesAllowed=False, maxPromptCharacters=ZHIPU_SPEECH_CHARACTERS,
              defaultVoice=ZHIPU_DEFAULT_VOICE)
        return rules
    if kind == 'vision' or config.get('protocol') == 'vllm_omni_segmentation':
        # Shared image segmentation / video tracking service, never a generator.
        rules.update(profile='vllm-omni-segmentation', allowedKinds=[], maxImages=0, videoModes=[])
        return rules
    if config.get('protocol') == 'vllm_omni_depth':
        # Video depth estimation service (Video Depth Anything), never a generator.
        rules.update(profile='vllm-omni-depth', allowedKinds=[], maxImages=0, videoModes=[])
        return rules
    if config.get('protocol') == 'vllm_omni_bodies':
        rules.update(profile='vllm-omni-bodies', allowedKinds=[], maxImages=0, videoModes=[])
        return rules
    if config.get('protocol') == 'vllm_omni_asr':
        rules.update(profile='vllm-omni-asr', allowedKinds=[], maxImages=0)
        return rules
    if config.get('protocol') == 'vllm_omni_score':
        # SheetSage2 transcription service: it turns a reference recording into
        # a score for music generation and never generates audio itself.
        rules.update(profile='vllm-omni-score', allowedKinds=[], maxImages=0)
        return rules
    if kind == 'video' and config.get('protocol') == 'bigmodel_video':
        from .providers.bigmodel_video import cogvideo_capabilities
        cogvideo_capabilities(model)
        rules.update(profile='bigmodel-cogvideox-3', allowedKinds=['text', 'image'], maxImages=2,
                     imageBytes=5 * 1024 * 1024, requestBytes=16 * 1024 * 1024, maxPromptCharacters=512,
                     videoModes=['first_frame'], frameRoles=['first_frame', 'last_frame'], aspectRatios=[])
        return rules
    if kind == 'video' and config.get('protocol') == 'happywan_video':
        rules.update(profile='happywan', allowedKinds=['text', 'image', 'video', 'audio'],
                     maxImages=50, maxVideos=10, maxAudios=10, imageBytes=happywan.IMAGE_BYTES,
                     videoBytes=happywan.VIDEO_BYTES, audioBytes=happywan.AUDIO_BYTES,
                     requestBytes=50 * happywan.IMAGE_BYTES + 10 * happywan.VIDEO_BYTES + 10 * happywan.AUDIO_BYTES,
                     referenceMediaMinSeconds=2, referenceMediaSeconds=45, maxPromptCharacters=25000,
                     videoModes=['first_frame', 'reference', 'edit', 'extend'], frameRoles=['first_frame', 'last_frame'],
                     audioReferenceStandalone=True, generateAudioOptions=[True, False], aspectRatios=list(happywan.RATIOS))
        if config['modelId'] == 'happywan-prime':
            rules['aspectRatiosByResolution'] = {'4K': list(happywan.PRIME_4K_RATIOS)}
            rules['frameAspectRatiosByResolution'] = {'4K': list(happywan.FRAME_4K_RATIOS)}
        return rules
    if config.get('protocol') == 'runninghub':
        runninghub_models.validate_model(config)
        rules.update(profile='runninghub', allowedKinds=['text', 'image'], maxImages=2,
                     imageBytes=runninghub_models.IMAGE_BYTES, requestBytes=runninghub_models.REQUEST_BYTES,
                     maxPromptCharacters=runninghub_models.ENGLISH_LIMIT,
                     videoModes=['first_frame'], frameRoles=['first_frame', 'last_frame'],
                     aspectRatios=list(runninghub_models.RATIOS))
        return rules
    if kind == 'video' and config.get('protocol') == 'kling_video':
        kling_capabilities(model)
        rules.update(profile='kling-official', allowedKinds=['text', 'image'], maxImages=10,
                     imageBytes=30 * 1024 * 1024, requestBytes=64 * 1024 * 1024,
                     videoModes=['first_frame', 'reference'], frameRoles=list(KLING_MODELS[model]['frameRoles']),
                     aspectRatios=list(KLING_RATIOS))
        if model == PREVIEW:
            rules.update(maxImages=2, videoModes=['first_frame'], aspectRatios=list(PREVIEW_RATIOS),
                         maxPromptCharacters=52000, generateAudioOptions=[True], requestBytes=82 * 1024 * 1024)
        return rules
    if kind == 'video' and config.get('protocol') == 'minimax_video_v2':
        rules.update(profile='minimax-h3-official', allowedKinds=['text', 'image', 'video', 'audio'],
                     maxImages=9, maxVideos=3, maxAudios=3, imageBytes=30 * 1024 * 1024,
                     requestBytes=64 * 1024 * 1024, videoModes=['first_frame', 'reference'],
                     frameRoles=['first_frame', 'last_frame'], audioReferenceStandalone=True,
                     aspectRatios=['21:9', '16:9', '4:3', '1:1', '3:4', '9:16'])
        return rules
    if kind == 'video' and config.get('protocol') == 'comfyui':
        local = config.get('localCapabilities') or ['t2v', 'i2v', 'flf2v']
        modes = ['first_frame']
        if 'r2v' in local:
            modes.append('reference')
        rules.update(profile='comfyui-h3', allowedKinds=['text', 'image'], maxImages=9 if 'r2v' in local else 2,
                     imageBytes=30 * 1024 * 1024, requestBytes=64 * 1024 * 1024,
                     videoModes=modes, frameRoles=['first_frame', 'last_frame'],
                     outputResolutions=['480P', '768P'],
                     aspectRatios=['21:9', '16:9', '4:3', '1:1', '3:4', '9:16'])
        return rules
    adapter = config.get('videoAdapter', 'auto')
    name = model.rsplit('/', 1)[-1].lower()
    if adapter == 'auto':
        adapter = ('minimax_h3' if name in {'minimax-h3', 'minimax-h3-ref2va'} else
                   'fasth3' if name in {'fasth3', 'fasth3-omni'} or name.startswith('fasth3-omni-') else 'standard')
    if kind == 'video' and config.get('protocol') == 'vllm_omni' and adapter == 'minimax_h3':
        # Self-hosted vLLM-Omni has no fixed host; the served model name selects it.
        # continuation continues one earlier H3 clip of the same server from its
        # cached latents: the source video is never uploaded, so maxVideos (video
        # references) stays zero.
        rules.update(profile='vllm-omni-h3', allowedKinds=['text', 'image', 'video', 'audio'], maxImages=9, maxAudios=3,
                     imageBytes=30 * 1024 * 1024, requestBytes=64 * 1024 * 1024, videoModes=['first_frame', 'reference', 'continuation'],
                     outputResolutions=['480P', '768P'], maxKeyframes=H3_KEYFRAMES,
                     referenceImageEdges=H3_REFERENCE_IMAGE_EDGES)
        return rules
    if kind == 'video' and config.get('protocol') == 'vllm_omni' and adapter in {'fasth3', 'fasth3_dual'}:
        rules.update(profile='fasth3-omni', allowedKinds=['text', 'image', 'video', 'audio'],
                     maxImages=9, maxVideos=3, maxAudios=3, imageBytes=30 * 1024 * 1024,
                     requestBytes=160 * 1024 * 1024, videoModes=['reference', 'control', 'continuation'],
                     outputResolutions=['480P', '768P'], maxKeyframes=H3_KEYFRAMES,
                     referenceImageEdges=H3_REFERENCE_IMAGE_EDGES)
        if adapter == 'fasth3_dual':
            rules.update(videoModes=['reference', 'first_frame', 'control', 'continuation'], frameRoles=['first_frame', 'last_frame'])
        return rules
    if kind == 'video' and config.get('protocol') == 'vllm_omni':
        rules.update(profile='standard-video', maxImages=1, videoModes=['first_frame'])
        return rules
    if kind == 'agent':
        rules.update(allowedKinds=['text', 'image', 'video', 'audio'], maxImages=REFERENCE_CONTENT_PARTS, imageBytes=AGENT_IMAGE_BYTES)
        if host == 'api.deepseek.com' and path in {'', '/v1'} and model == 'deepseek-flash':
            rules['profile'] = 'deepseek-flash'
    elif (host == 'ark.cn-beijing.volces.com' and path == '/api/v3' and kind == 'video'
          and config.get('protocol') == 'volcengine' and model == 'doubao-seedance-2-6-261215'):
        rules.update(profile='seedance-2.6', allowedKinds=['text', 'image', 'video', 'audio'],
                     generateAudioOptions=[True, False], maxImages=30, maxVideos=10, maxAudios=10, audioReferenceStandalone=True,
                     imageBytes=30 * 1024**2, videoBytes=200 * 1024**2, audioBytes=15 * 1024**2,
                     requestBytes=64 * 1024**2, referenceMediaMinSeconds=2, referenceMediaSeconds=30,
                     videoModes=['first_frame', 'reference'], frameRoles=['first_frame', 'last_frame'],
                     aspectRatios=['21:9', '16:9', '4:3', '1:1', '3:4', '9:16'])
    elif ((host == 'ark.cn-beijing.volces.com' and path == '/api/plan/v3')
          or (kind == 'video' and config.get('protocol') == 'volcengine'
              and (seedance_20_variant(model) or seedance_25_variant(model)))):
        seedance = seedance_20_variant(model) if kind == 'video' else None
        seedance25 = seedance_25_variant(model) if kind == 'video' else None
        if kind == 'image' and model in {'doubao-seedream-5.5', 'doubao-seedream-5.0-pro', 'doubao-seedream-5-0-pro',
                                         'doubao-seedream-5.0-flash', 'doubao-seedream-5-5'}:
            # The 5.x family shares one contract: up to ten reference images and
            # 1K / 1.5K / 2K output tiers.
            rules.update(profile='seedream-5.0-pro', maxImages=10, imageBytes=30 * 1024 * 1024, requestBytes=64 * 1024 * 1024)
        elif seedance25:
            # 2.5 reaches 30 s and takes many more references than 2.0: the full
            # model 30 images + 10 videos + 10 audios, flash 10 + 5 + 5.
            flash = seedance25 == 'flash'
            rules.update(profile='seedance-2.5', allowedKinds=['text', 'image', 'video', 'audio'],
                         maxImages=10 if flash else 30, maxVideos=5 if flash else 10, maxAudios=5 if flash else 10,
                         imageBytes=30 * 1024 * 1024, videoBytes=200 * 1024 * 1024,
                         requestBytes=64 * 1024 * 1024, videoModes=['first_frame', 'reference'],
                         frameRoles=['first_frame', 'last_frame'])
        elif seedance:
            # The 2.0 family shares one adapter: mini and fast serve 480P/720P,
            # the full model adds 1080P and 4K. All accept 4–15 seconds.
            # Omni reference takes up to 9 images, 3 videos and 3 audios; the
            # videos are capped at 15 s in total, which reference_inputs enforces.
            lite = seedance != 'full'
            # Ark's first_frame mode takes a first and a last keyframe, each a
            # single image, so both slots are declared here. Reference mode is
            # the only way to feed more than two images.
            rules.update(profile='seedance-2.0', allowedKinds=['text', 'image', 'video', 'audio'], maxImages=9, maxVideos=3, maxAudios=3, imageBytes=30 * 1024 * 1024,
                         videoBytes=200 * 1024 * 1024,
                         requestBytes=64 * 1024 * 1024, videoModes=['first_frame', 'reference'],
                         frameRoles=['first_frame', 'last_frame'],
                         outputResolutions=['480P', '720P'] if lite else ['480P', '720P', '1080P', '4K'],
                         referenceImageResolutions=['480P', '720P'] if lite else ['480P', '720P', '4K'])
    if kind == 'image' and model.rsplit('/', 1)[-1].lower() in {'qwen-image-2.1', 'qwen-image-2.1-turbo'}:
        # Self-hosted vLLM-Omni Qwen-Image-2.1: text-to-image and instruction
        # editing in one model, conditioned on up to four reference images.
        rules.update(profile='vllm-omni-qwen-image', allowedKinds=['text', 'image'], maxImages=4,
                     imageBytes=30 * 1024 * 1024, requestBytes=64 * 1024 * 1024)
    if kind == 'image' and model.rsplit('/', 1)[-1].lower() == 'z-image-turbo':
        # The Omni edits endpoint accepts one source image and strength.
        rules.update(profile='vllm-omni-image', allowedKinds=['text', 'image'], maxImages=1)
    if kind == 'image' and config.get('protocol') in {None, 'openai'} and name.startswith(('gpt-image', 'chatgpt-image')):
        # OpenAI gpt-image (and the chatgpt-image-* aliases on the same Images API):
        # documented text-to-image plus reference editing with at
        # most 16 images, each under 25 MB and under 50 MB for the whole request.
        rules.update(profile='openai-gpt-image', allowedKinds=['text', 'image'], maxImages=16,
                     imageBytes=25 * 1024 * 1024, requestBytes=50 * 1024 * 1024,
                     imageQualities=['auto', 'low', 'medium', 'high'])
    if kind == 'audio' and config.get('protocol') == 'volcengine' and str(config.get('modelId') or '').startswith(SEED_AUDIO_MODEL_PREFIX):
        rules.update(profile='seed-audio', allowedKinds=['image', 'audio', 'video'], maxImages=1, maxAudios=6,
                     maxVideos=1, referencesAllowed=True, maxPromptCharacters=10000,
                     audioTasks=['text2audio', 'dubbing', 'separation'],
                     outputFormats=['mp3', 'wav'], sampleRates=[8000, 16000, 24000, 32000, 44100, 48000])
        return rules
    if kind == 'audio' and config.get('protocol') == 'bailian_audio':
        bailian.validate_connection(kind, config)
        rules.update(profile='bailian-speech', allowedKinds=[], maxImages=0, voiceRequired=True,
                     referencesAllowed=False, maxPromptCharacters=bailian.AUDIO_TEXT_LIMIT,
                     defaultVoice=bailian.DEFAULT_VOICE)
        return rules
    if kind == 'audio':
        # vLLM-Omni music models (MiniMax Music 3, YuE2) share /audio/speech with
        # TTS but read a style caption and lyrics, so the protocol names the role.
        music = config.get('protocol') == 'vllm_omni_music'
        rules.update(profile='vllm-omni-music' if music else 'tts', allowedKinds=[], maxImages=0)
        if music and name.startswith('yue2'):
            # YuE2 can follow one reference recording, transcribed into a score first.
            rules.update(allowedKinds=['audio'], maxAudios=1)
    return rules


def model_input_rules(config):
    rules = _adapter_rules(config)
    if config['kind'] == 'video':
        rules.setdefault('generateAudioOptions', [True, False] if config.get('protocol') in {'volcengine', 'bigmodel_video', 'higgsfield_open'} else [True])
    if config['kind'] == 'image' and rules['profile'] != 'vllm-omni-segmentation':
        from .media.image_output import image_outputs
        rules['imageOutputs'] = image_outputs(config, rules['profile'])
    return capability_fields(config, rules) if config['kind'] == 'video' else rules


def input_rules(config):
    rules = model_input_rules(config)
    if config['kind'] == 'audio':
        from .voices import voice_library_capabilities
        library = voice_library_capabilities(config)
        if library is not None:
            rules['voiceLibrary'] = library
    return rules
