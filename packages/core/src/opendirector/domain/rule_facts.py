"""Shared creation-rule facts and the menu derivations the browser evaluates.

`scripts/generate_contracts.py` writes `src/contracts/ruleFacts.generated.ts`
from this module. Edit the facts and the Python functions here, keep the
TypeScript twins in `typescript_module` aligned, then regenerate. The checked-in
vectors are produced by these functions; the generated TypeScript is rejected
when it disagrees with them.

Browser-only checks are described in `docs/architecture/unified-project.md`.
"""
import json
from urllib.parse import urlsplit

SEED_AUDIO_MODEL_PREFIX = 'doubao-seed-audio-1-5'
SEED_AUDIO_REFERENCE_BYTES = 15 * 1024 * 1024
SEED_AUDIO_REFERENCE_MS = (2000, 30000)
SEED_AUDIO_REFERENCE_TOTAL_MS = 180000
SEED_AUDIO_DUBBING_MS = (4000, 360000)
SEED_AUDIO_SUBTITLE_BYTES = 2 * 1024 * 1024
SEED_AUDIO_SEPARATION_MS = (1000, 360000)
SEED_AUDIO_SEPARATION_TOTAL_MS = 2160000

TEXT_REFERENCE_BYTES = 64 * 1024
# Chat and agent image references, and the browser fallback when a payload
# omits imageBytes. Adapter profiles publish their own imageBytes.
AGENT_IMAGE_BYTES = 32 * 1024 * 1024
DEFAULT_VIDEO_BYTES = 50 * 1024 * 1024
TIMELINE_FONT_LIMIT = 16
TIMELINE_OVERLAY_LIMIT = 2000
TIMELINE_TEXT_MAX_LENGTH = 4096
TIMELINE_TEXT_TOTAL_LENGTH = 200000
TIMELINE_FONT_BYTES = 32 * 1024 * 1024
TIMELINE_FONT_TOTAL_BYTES = 64 * 1024 * 1024
# A clip's out point is seeded from the duration a probe reported, so comparing
# it against a later measurement must tolerate re-probing noise. Durations also
# travel through millisecond-rounded fields (`durationMs`), so a stored value can
# sit up to half a millisecond past the measured one: a 121-frame clip at 24 fps
# is 5.041667s and is announced as 5042ms, which is 5.042s. Rounding to the
# nearest millisecond is the widest error a caller can introduce, so half a
# millisecond is the tolerance every boundary shares.
TIMELINE_DURATION_EPSILON = 0.0005
FRAME_IMAGE_LIMIT = 2
PROMPT_MAX_LENGTH = 20000
VIDEO_PROMPT_MAX_LENGTH = 52000
REFERENCE_CONTENT_PARTS = 2000
TEXT_MAX_TOKENS = 32768
TEXT_DEFAULT_MAX_TOKENS = 8192
LYRICS_MAX_LENGTH = 5000
# Music models count audio frames at 25 per second, between 200 and 9000 frames.
MUSIC_SECONDS_MIN = 8
MUSIC_SECONDS_MAX = 360
MUSIC_SECONDS_INITIAL = 30
REFERENCE_MEDIA_SECONDS = 15
FASTH3_MEDIA_REFERENCE_LIMIT = 12
KEYFRAME_FPS = 24
# FastH3 structure control: the control video sets the output length (long_video_mode=full up to 30 s).
CONTROL_VIDEO_SECONDS = (4, 30)
# Identifiers sent to a speech adapter. Stored specs may also keep a Unicode
# display name; that contract pattern is STORED_VOICE_PATTERN and is not a
# JavaScript \\w check.
SERVICE_VOICE_PATTERN = r'^[A-Za-z0-9_.-]{1,64}$'
STORED_VOICE_PATTERN = r'^[\w.-]{1,64}$'
VIDEO_ASPECT_RATIOS = (
    '21:9', '16:9', '3:2', '4:3', '1:1', '3:4', '2:3', '9:16', '5:4', '4:5', '2:1',
)
BAILIAN_REGIONS = ('cn-beijing', 'ap-southeast-1', 'ap-northeast-1', 'eu-central-1', 'us-east-1', 'cn-hongkong')
BAILIAN_CANONICAL_HOSTS = ('dashscope.aliyuncs.com', 'dashscope-intl.aliyuncs.com')
BAILIAN_CANONICAL_PATHS = ('', '/compatible-mode/v1', '/api/v1')
BAILIAN_WORKSPACE_PATHS = (*BAILIAN_CANONICAL_PATHS, '/apps/anthropic')
_BAILIAN_CANONICAL_HOST_ATOM = '|'.join(host.replace('.', r'\.') for host in BAILIAN_CANONICAL_HOSTS)
_BAILIAN_REGION_ATOM = '|'.join(BAILIAN_REGIONS)
BAILIAN_CANONICAL_URL_PATTERN = (
    rf'^https://(?:{_BAILIAN_CANONICAL_HOST_ATOM})(?::443)?(?:/(?:compatible-mode/v1|api/v1))?/*$'
)
BAILIAN_WORKSPACE_URL_PATTERN = (
    rf'^https://(?:llm|ws)-[a-z0-9]{{1,59}}\.(?:{_BAILIAN_REGION_ATOM})\.maas\.aliyuncs\.com'
    rf'(?::443)?(?:/(?:compatible-mode/v1|apps/anthropic|api/v1))?/*$'
)


def bailian_url_parts(url):
    if not isinstance(url, str):
        return None
    text = url.strip()
    if not text or any(character.isspace() or ord(character) < 0x20 or ord(character) == 0x7f for character in text):
        return None
    try:
        parsed = urlsplit(text)
    except ValueError:
        return None
    if (parsed.scheme.lower() != 'https' or not parsed.netloc or '@' in parsed.netloc
            or parsed.query or parsed.fragment):
        return None
    authority = parsed.netloc
    if ':' in authority:
        host, _, port = authority.rpartition(':')
        if port != '443' or '[' in host or ']' in host:
            return None
    else:
        host = authority
        if '[' in host or ']' in host:
            return None
    hostname = host.lower()
    path = parsed.path.rstrip('/')
    if hostname in BAILIAN_CANONICAL_HOSTS and path in BAILIAN_CANONICAL_PATHS:
        region = 'cn-beijing' if hostname == BAILIAN_CANONICAL_HOSTS[0] else 'ap-southeast-1'
        return {'kind': 'canonical', 'host': hostname, 'region': region}
    if path in BAILIAN_WORKSPACE_PATHS:
        prefix, _, rest = hostname.partition('.')
        region, dot, suffix = rest.partition('.')
        if dot and suffix == 'maas.aliyuncs.com' and region in BAILIAN_REGIONS:
            kind, dash, workspace_id = prefix.partition('-')
            if (kind in {'llm', 'ws'} and dash and 1 <= len(workspace_id) <= 59
                    and workspace_id.isascii() and workspace_id.isalnum() and workspace_id == workspace_id.lower()):
                return {'kind': 'workspace', 'id': prefix, 'host': hostname, 'region': region}
    return None


def facts_payload():
    return {
        'timelineFontLimit': TIMELINE_FONT_LIMIT,
        'timelineOverlayLimit': TIMELINE_OVERLAY_LIMIT,
        'timelineTextMaxLength': TIMELINE_TEXT_MAX_LENGTH,
        'timelineTextTotalLength': TIMELINE_TEXT_TOTAL_LENGTH,
        'timelineFontBytes': TIMELINE_FONT_BYTES,
        'timelineFontTotalBytes': TIMELINE_FONT_TOTAL_BYTES,
        'timelineDurationEpsilon': TIMELINE_DURATION_EPSILON,
        'textReferenceBytes': TEXT_REFERENCE_BYTES,
        'agentImageBytes': AGENT_IMAGE_BYTES,
        'defaultVideoBytes': DEFAULT_VIDEO_BYTES,
        'frameImageLimit': FRAME_IMAGE_LIMIT,
        'promptMaxLength': PROMPT_MAX_LENGTH,
        'videoPromptMaxLength': VIDEO_PROMPT_MAX_LENGTH,
        'referenceContentParts': REFERENCE_CONTENT_PARTS,
        'textMaxTokens': TEXT_MAX_TOKENS,
        'textDefaultMaxTokens': TEXT_DEFAULT_MAX_TOKENS,
        'lyricsMaxLength': LYRICS_MAX_LENGTH,
        'musicSecondsMin': MUSIC_SECONDS_MIN,
        'musicSecondsMax': MUSIC_SECONDS_MAX,
        'musicSecondsInitial': MUSIC_SECONDS_INITIAL,
        'referenceMediaSeconds': REFERENCE_MEDIA_SECONDS,
        'fasth3MediaReferenceLimit': FASTH3_MEDIA_REFERENCE_LIMIT,
        'keyframeFps': KEYFRAME_FPS,
        'controlVideoSeconds': list(CONTROL_VIDEO_SECONDS),
        'serviceVoicePattern': SERVICE_VOICE_PATTERN,
        'storedVoicePattern': STORED_VOICE_PATTERN,
        'videoAspectRatios': list(VIDEO_ASPECT_RATIOS),
        'bailianRegions': list(BAILIAN_REGIONS),
        'bailianCanonicalHosts': list(BAILIAN_CANONICAL_HOSTS),
        'bailianCanonicalPaths': list(BAILIAN_CANONICAL_PATHS),
        'bailianWorkspacePaths': list(BAILIAN_WORKSPACE_PATHS),
        'bailianCanonicalPattern': BAILIAN_CANONICAL_URL_PATTERN,
        'bailianWorkspacePattern': BAILIAN_WORKSPACE_URL_PATTERN,
    }


def _unique(values):
    return list(dict.fromkeys(values))


def aspect_ratio_choices(spec):
    """Menus offered before submit. Published ratios win; the catalog is the fallback."""
    kind = spec['kind']
    video_mode = spec.get('videoMode')
    published = spec.get('publishedRatios')
    if kind == 'image':
        return ['auto', *_unique(ratio for ratio in spec.get('imageOutputRatios') or [] if ratio != 'auto')]
    if kind == 'video' and published is not None:
        if video_mode in {'control', 'extend'} or (video_mode == 'edit' and spec.get('protocol') != 'higgsfield_open') or (video_mode == 'first-last' and spec.get('modelId') != 'kling-4.5-preview' and spec.get('protocol') not in {'openrouter', 'higgsfield_open', 'sandai_magi', 'happywan_video', 'runninghub', 'comfyui'}):
            return ['auto']
        return ['auto', *list(published)]
    framed = spec.get('protocol') == 'volcengine' or bool(spec.get('dimensioned'))
    if kind == 'video' and video_mode not in {'continuation', 'control'} and framed:
        return ['auto', *VIDEO_ASPECT_RATIOS]
    return ['auto']


def duration_matches(seconds: float, durations: list[int] | tuple[int, ...], fractional: bool = False) -> bool:
    if fractional:
        return bool(durations) and min(durations) <= seconds <= max(durations)
    return seconds in durations


def resolution_choices(spec):
    """Sizes offered before submit. Callers report whether an image reference is connected."""
    kind = spec['kind']
    video_mode = spec.get('videoMode')
    if kind == 'image':
        aspect = spec.get('aspectRatio')
        sizes = [item['size'] for item in spec.get('imageOutputs') or []
                 if (not aspect or aspect == 'auto' or item['aspectRatio'] == aspect) and item['size'] != 'auto']
        return ['auto', *_unique(sizes)]
    if kind != 'video' or video_mode == 'continuation':
        return ['auto']
    reference_resolutions = spec.get('referenceImageResolutions')
    if video_mode == 'reference' and spec.get('hasImageReference') and reference_resolutions is not None:
        choices = list(reference_resolutions)
    else:
        choices = list(spec.get('outputResolutions') or [])
    outputs = spec.get('capabilityOutputs')
    duration = spec.get('durationSeconds')
    if outputs is not None and duration is not None:
        choices = [label for label in choices
                   if any(item['resolution'] == label and duration_matches(duration, item['durations'], spec.get('fractionalDuration', False)) for item in outputs)]
    return ['auto', *choices]


def effective_video_mode(spec):
    """Backend video mode for a canvas mode and the media that would actually be sent.

    Reference layout with no non-text media is text-to-video (`first_frame`) when
    the model allows it. The same function freezes a job and fills the menu.
    """
    mode = spec.get('mode')
    if mode in {'continuation', 'control', 'edit', 'extend'}:
        return mode
    if mode in {'first-last', 'first_frame'}:
        return 'first_frame'
    if spec.get('configured') and 'first_frame' not in (spec.get('allowedModes') or []):
        return 'reference'
    return 'reference' if spec.get('hasNonTextMedia') else 'first_frame'


def generate_audio_options(spec):
    """Allowed generateAudio values. A published list wins, including an empty one."""
    published = spec.get('published')
    if published is not None:
        return list(published)
    return [True, False] if spec.get('protocol') == 'volcengine' else [True]


def reference_byte_limit(spec):
    """Per-file budget. Text uses the shared cap; image and video fall back when omitted."""
    kind = spec['kind']
    if kind == 'text':
        return TEXT_REFERENCE_BYTES
    if kind == 'image':
        return AGENT_IMAGE_BYTES if spec.get('imageBytes') is None else spec['imageBytes']
    if kind == 'video':
        return DEFAULT_VIDEO_BYTES if spec.get('videoBytes') is None else spec['videoBytes']
    if kind == 'audio' and spec.get('audioBytes') is not None:
        return spec['audioBytes']
    return DEFAULT_VIDEO_BYTES


def prompt_optional_with_media(spec):
    """These profiles can generate with media alone."""
    profile = spec.get('profile')
    return bool(spec.get('hasMedia')) and (profile in {'higgsfield-magi-2', 'higgsfield-kling-4.5-preview', 'runninghub'}
        or profile == 'sandai-magi-2'
        or profile == 'happywan' and spec.get('mode') not in {'edit', 'extend'})


DERIVATIONS = {
    'aspectRatioChoices': aspect_ratio_choices,
    'resolutionChoices': resolution_choices,
    'effectiveVideoMode': effective_video_mode,
    'generateAudioOptions': generate_audio_options,
    'referenceByteLimit': reference_byte_limit,
    'promptOptionalWithMedia': prompt_optional_with_media,
    'bailianUrlParts': bailian_url_parts,
}

_CASES = (
    ('openrouter-video-ratios', 'aspectRatioChoices', {
        'kind': 'video', 'videoMode': 'first-last', 'publishedRatios': ['16:9', '9:16', '1:1'],
        'protocol': 'openrouter', 'dimensioned': False, 'imageOutputRatios': []}),
    ('magi2-image-ratios', 'aspectRatioChoices', {
        'kind': 'video', 'videoMode': 'first-last', 'publishedRatios': ['16:9', '9:16'],
        'protocol': 'higgsfield_open', 'dimensioned': False, 'imageOutputRatios': []}),
    ('magi2-audio-bytes', 'referenceByteLimit', {'kind': 'audio', 'audioBytes': 15 * 1024 * 1024}),
    ('sand-frames-no-text', 'promptOptionalWithMedia', {'profile': 'sandai-magi-2', 'mode': 'first-last', 'hasMedia': True}),
    ('sand-reference-no-text', 'promptOptionalWithMedia', {'profile': 'sandai-magi-2', 'mode': 'reference', 'hasMedia': True}),
    ('magi2-media-prompt-optional', 'promptOptionalWithMedia', {'profile': 'higgsfield-magi-2', 'hasMedia': True}),
    ('magi2-text-prompt-required', 'promptOptionalWithMedia', {'profile': 'higgsfield-magi-2', 'hasMedia': False}),
    ('other-model-prompt-required', 'promptOptionalWithMedia', {'profile': 'minimax-h3-official', 'hasMedia': True}),
    ('runninghub-frame-prompt-optional', 'promptOptionalWithMedia', {'profile': 'runninghub', 'hasMedia': True}),
    ('runninghub-text-ratios', 'aspectRatioChoices', {'kind': 'video', 'protocol': 'runninghub', 'videoMode': 'first-last', 'publishedRatios': ['4:3']}),
    ('happywan-frame-prompt-optional', 'promptOptionalWithMedia', {'profile': 'happywan', 'mode': 'first_frame', 'hasMedia': True}),
    ('happywan-edit-prompt-required', 'promptOptionalWithMedia', {'profile': 'happywan', 'mode': 'edit', 'hasMedia': True}),
    ('image-ratios-drop-auto-and-duplicates', 'aspectRatioChoices', {
        'kind': 'image', 'videoMode': None, 'publishedRatios': None, 'protocol': None,
        'dimensioned': False, 'imageOutputRatios': ['16:9', 'auto', '16:9', '1:1']}),
    ('video-published-first-last-is-auto-only', 'aspectRatioChoices', {
        'kind': 'video', 'videoMode': 'first-last', 'publishedRatios': ['9:16', '16:9'],
        'protocol': 'minimax_video_v2', 'dimensioned': False, 'imageOutputRatios': []}),
    ('video-first-last-comfyui-keeps-ratios', 'aspectRatioChoices', {
        'kind': 'video', 'videoMode': 'first-last', 'publishedRatios': ['16:9', '9:16'],
        'protocol': 'comfyui', 'dimensioned': True, 'imageOutputRatios': []}),
    ('video-published-ratios-keep-order', 'aspectRatioChoices', {
        'kind': 'video', 'videoMode': 'reference', 'publishedRatios': ['9:16', '9:16'],
        'protocol': None, 'dimensioned': False, 'imageOutputRatios': []}),
    ('video-empty-published-ratios-are-present', 'aspectRatioChoices', {
        'kind': 'video', 'videoMode': 'reference', 'publishedRatios': [],
        'protocol': 'volcengine', 'dimensioned': True, 'imageOutputRatios': []}),
    ('volcengine-uses-catalog', 'aspectRatioChoices', {
        'kind': 'video', 'videoMode': 'reference', 'publishedRatios': None,
        'protocol': 'volcengine', 'dimensioned': False, 'imageOutputRatios': []}),
    ('dimensioned-outputs-use-catalog', 'aspectRatioChoices', {
        'kind': 'video', 'videoMode': 'reference', 'publishedRatios': None,
        'protocol': 'openai', 'dimensioned': True, 'imageOutputRatios': []}),
    ('continuation-without-published-ratios-is-auto', 'aspectRatioChoices', {
        'kind': 'video', 'videoMode': 'continuation', 'publishedRatios': None,
        'protocol': 'openai', 'dimensioned': True, 'imageOutputRatios': []}),
    ('unframed-video-is-auto', 'aspectRatioChoices', {
        'kind': 'video', 'videoMode': 'reference', 'publishedRatios': None,
        'protocol': 'openai', 'dimensioned': False, 'imageOutputRatios': []}),
    ('audio-ratios-are-auto', 'aspectRatioChoices', {
        'kind': 'audio', 'videoMode': None, 'publishedRatios': None, 'protocol': None,
        'dimensioned': False, 'imageOutputRatios': []}),
    ('image-sizes-follow-aspect-and-dedupe', 'resolutionChoices', {
        'kind': 'image', 'videoMode': None, 'aspectRatio': '1:1',
        'imageOutputs': [
            {'aspectRatio': '1:1', 'size': '1024x1024'},
            {'aspectRatio': '1:1', 'size': '1024x1024'},
            {'aspectRatio': '3:2', 'size': '1536x1024'}],
        'hasImageReference': False, 'outputResolutions': None, 'referenceImageResolutions': None,
        'durationSeconds': None, 'capabilityOutputs': None}),
    ('image-sizes-keep-every-size-for-auto', 'resolutionChoices', {
        'kind': 'image', 'videoMode': None, 'aspectRatio': None,
        'imageOutputs': [
            {'aspectRatio': '1:1', 'size': '1024x1024'},
            {'aspectRatio': '3:2', 'size': '1536x1024'}],
        'hasImageReference': False, 'outputResolutions': None, 'referenceImageResolutions': None,
        'durationSeconds': None, 'capabilityOutputs': None}),
    ('image-auto-size-only-dedupes-auto', 'resolutionChoices', {
        'kind': 'image', 'videoMode': None, 'aspectRatio': '16:9',
        'imageOutputs': [
            {'aspectRatio': '1:1', 'size': 'auto'},
            {'aspectRatio': '16:9', 'size': 'auto'}],
        'hasImageReference': False, 'outputResolutions': None, 'referenceImageResolutions': None,
        'durationSeconds': None, 'capabilityOutputs': None}),
    ('continuation-resolution-is-auto', 'resolutionChoices', {
        'kind': 'video', 'videoMode': 'continuation', 'aspectRatio': '16:9', 'imageOutputs': [],
        'hasImageReference': True, 'outputResolutions': ['720P'], 'referenceImageResolutions': ['480P'],
        'durationSeconds': 5, 'capabilityOutputs': None}),
    ('audio-resolution-is-auto', 'resolutionChoices', {
        'kind': 'audio', 'videoMode': None, 'aspectRatio': None, 'imageOutputs': [],
        'hasImageReference': False, 'outputResolutions': ['720P'], 'referenceImageResolutions': None,
        'durationSeconds': None, 'capabilityOutputs': None}),
    ('reference-image-uses-reference-resolutions', 'resolutionChoices', {
        'kind': 'video', 'videoMode': 'reference', 'aspectRatio': 'auto', 'imageOutputs': [],
        'hasImageReference': True, 'outputResolutions': ['720P'], 'referenceImageResolutions': ['480P'],
        'durationSeconds': None, 'capabilityOutputs': None}),
    ('missing-reference-resolutions-fall-back', 'resolutionChoices', {
        'kind': 'video', 'videoMode': 'reference', 'aspectRatio': 'auto', 'imageOutputs': [],
        'hasImageReference': True, 'outputResolutions': ['720P', '1080P'], 'referenceImageResolutions': None,
        'durationSeconds': None, 'capabilityOutputs': None}),
    ('output-resolutions-when-no-image-reference', 'resolutionChoices', {
        'kind': 'video', 'videoMode': 'reference', 'aspectRatio': 'auto', 'imageOutputs': [],
        'hasImageReference': False, 'outputResolutions': ['720P'], 'referenceImageResolutions': ['480P'],
        'durationSeconds': None, 'capabilityOutputs': None}),
    ('duration-filters-labels', 'resolutionChoices', {
        'kind': 'video', 'videoMode': 'first-last', 'aspectRatio': 'auto', 'imageOutputs': [],
        'hasImageReference': False, 'outputResolutions': ['720P', '1080P'], 'referenceImageResolutions': None,
        'durationSeconds': 5, 'capabilityOutputs': [
            {'resolution': '720P', 'durations': [4, 5]},
            {'resolution': '1080P', 'durations': [4]}]}),
    ('unset-duration-keeps-labels', 'resolutionChoices', {
        'kind': 'video', 'videoMode': 'first-last', 'aspectRatio': 'auto', 'imageOutputs': [],
        'hasImageReference': False, 'outputResolutions': ['720P', '1080P'], 'referenceImageResolutions': None,
        'durationSeconds': None, 'capabilityOutputs': [
            {'resolution': '720P', 'durations': [4, 5]},
            {'resolution': '1080P', 'durations': [4]}]}),
    ('missing-capabilities-keep-labels', 'resolutionChoices', {
        'kind': 'video', 'videoMode': 'reference', 'aspectRatio': 'auto', 'imageOutputs': [],
        'hasImageReference': False, 'outputResolutions': ['720P'], 'referenceImageResolutions': None,
        'durationSeconds': 5, 'capabilityOutputs': None}),
    ('empty-capabilities-drop-labels', 'resolutionChoices', {
        'kind': 'video', 'videoMode': 'reference', 'aspectRatio': 'auto', 'imageOutputs': [],
        'hasImageReference': False, 'outputResolutions': ['720P'], 'referenceImageResolutions': None,
        'durationSeconds': 5, 'capabilityOutputs': []}),
    ('continuation-mode', 'effectiveVideoMode', {
        'mode': 'continuation', 'allowedModes': ['first_frame'], 'hasNonTextMedia': False, 'configured': True}),
    ('control-mode', 'effectiveVideoMode', {
        'mode': 'control', 'allowedModes': ['reference', 'control'], 'hasNonTextMedia': True, 'configured': True}),
    ('first-last-mode', 'effectiveVideoMode', {
        'mode': 'first-last', 'allowedModes': ['reference'], 'hasNonTextMedia': True, 'configured': True}),
    ('stored-first-frame-mode', 'effectiveVideoMode', {
        'mode': 'first_frame', 'allowedModes': ['first_frame', 'reference'], 'hasNonTextMedia': False, 'configured': True}),
    ('reference-without-first-frame-support', 'effectiveVideoMode', {
        'mode': 'reference', 'allowedModes': ['reference'], 'hasNonTextMedia': False, 'configured': True}),
    ('text-only-reference-becomes-first-frame', 'effectiveVideoMode', {
        'mode': 'reference', 'allowedModes': ['first_frame', 'reference'], 'hasNonTextMedia': False, 'configured': True}),
    ('media-reference-stays-reference', 'effectiveVideoMode', {
        'mode': 'reference', 'allowedModes': ['first_frame', 'reference'], 'hasNonTextMedia': True, 'configured': True}),
    ('unconfigured-text-only-becomes-first-frame', 'effectiveVideoMode', {
        'mode': 'reference', 'allowedModes': [], 'hasNonTextMedia': False, 'configured': False}),
    ('published-audio-options-win', 'generateAudioOptions', {
        'published': [True], 'protocol': 'volcengine'}),
    ('volcengine-audio-fallback', 'generateAudioOptions', {
        'published': None, 'protocol': 'volcengine'}),
    ('default-audio-is-on-only', 'generateAudioOptions', {
        'published': None, 'protocol': 'openai'}),
    ('empty-published-audio-options-stay-empty', 'generateAudioOptions', {
        'published': [], 'protocol': 'volcengine'}),
    ('text-byte-limit', 'referenceByteLimit', {
        'kind': 'text', 'imageBytes': 1, 'videoBytes': 1}),
    ('image-byte-fallback', 'referenceByteLimit', {
        'kind': 'image', 'imageBytes': None, 'videoBytes': None}),
    ('explicit-image-bytes', 'referenceByteLimit', {
        'kind': 'image', 'imageBytes': 10, 'videoBytes': None}),
    ('video-byte-fallback', 'referenceByteLimit', {
        'kind': 'video', 'imageBytes': None, 'videoBytes': None}),
    ('other-kinds-use-video-fallback', 'referenceByteLimit', {
        'kind': 'audio', 'imageBytes': None, 'videoBytes': 3}),
    ('bailian-canonical-url', 'bailianUrlParts', 'https://dashscope.aliyuncs.com/compatible-mode/v1'),
    ('bailian-intl-trailing-slashes', 'bailianUrlParts', '  HTTPS://DASHSCOPE-INTL.aliyuncs.com:443//  '),
    ('bailian-workspace-url', 'bailianUrlParts', 'https://ws-demo.ap-southeast-1.maas.aliyuncs.com/apps/anthropic/'),
    ('bailian-llm-workspace-url', 'bailianUrlParts', 'https://llm-demo.cn-beijing.maas.aliyuncs.com/api/v1//'),
    ('bailian-rejects-canonical-anthropic', 'bailianUrlParts', 'https://dashscope.aliyuncs.com/apps/anthropic'),
    ('bailian-rejects-unsupported-region', 'bailianUrlParts', 'https://ws-demo.cn-shanghai.maas.aliyuncs.com/api/v1'),
    ('bailian-rejects-credentials', 'bailianUrlParts', 'https://user:pass@dashscope.aliyuncs.com/compatible-mode/v1'),
    ('bailian-rejects-query', 'bailianUrlParts', 'https://ws-demo.cn-beijing.maas.aliyuncs.com/api/v1?token=x'),
    ('bailian-rejects-lookalike', 'bailianUrlParts', 'https://dashscope.aliyuncs.com.evil.test/compatible-mode/v1'),
    ('bailian-rejects-http', 'bailianUrlParts', 'http://dashscope.aliyuncs.com/compatible-mode/v1'),
)


def derivation_vectors():
    return [
        {'name': name, 'fn': fn, 'input': payload, 'expected': DERIVATIONS[fn](payload)}
        for name, fn, payload in _CASES
    ]


_TYPESCRIPT = """// Generated by scripts/generate_contracts.py. Do not edit.
// Source of truth: opendirector.domain.rule_facts.
// Shared limits and menu derivations. Do not copy them into frontend modules.
// storedVoicePattern is the Python contract (\\\\w is Unicode there). The speech
// pre-check uses serviceVoicePattern and must not compile storedVoicePattern.

export const RULE_FACTS = __FACTS__ as const;

function unique(values: readonly string[]): string[] {
  return [...new Set(values)];
}

export function aspectRatioChoices(input: {
  readonly kind: string;
  readonly videoMode?: string | null;
  readonly modelId?: string;
  readonly publishedRatios: readonly string[] | null;
  readonly protocol?: string | null;
  readonly dimensioned: boolean;
  readonly imageOutputRatios: readonly string[];
}): string[] {
  if (input.kind === "image") {
    return [
      "auto",
      ...unique(input.imageOutputRatios.filter((ratio) => ratio !== "auto")),
    ];
  }
  if (input.kind === "video" && input.publishedRatios != null) {
    if (input.videoMode === "control" || (input.videoMode === "edit" && input.protocol !== "higgsfield_open") || input.videoMode === "extend" || (input.videoMode === "first-last" && input.modelId !== "kling-4.5-preview" && input.protocol !== "openrouter" && input.protocol !== "higgsfield_open" && input.protocol !== "sandai_magi" && input.protocol !== "happywan_video" && input.protocol !== "runninghub" && input.protocol !== "comfyui")) return ["auto"];
    return ["auto", ...input.publishedRatios];
  }
  const framed = input.protocol === "volcengine" || input.dimensioned;
  if (
    input.kind === "video" &&
    input.videoMode !== "continuation" &&
    input.videoMode !== "control" &&
    framed
  ) {
    return ["auto", ...RULE_FACTS.videoAspectRatios];
  }
  return ["auto"];
}

export function durationMatches(seconds: number, durations: readonly number[], fractional = false): boolean {
  return fractional
    ? durations.length > 0 && seconds >= Math.min(...durations) && seconds <= Math.max(...durations)
    : durations.includes(seconds);
}

export function resolutionChoices(input: {
  readonly fractionalDuration?: boolean;
  readonly kind: string;
  readonly videoMode?: string | null;
  readonly aspectRatio?: string | null;
  readonly imageOutputs: readonly {
    readonly aspectRatio: string;
    readonly size: string;
  }[];
  readonly hasImageReference: boolean;
  readonly outputResolutions: readonly string[] | null;
  readonly referenceImageResolutions: readonly string[] | null;
  readonly durationSeconds?: number | null;
  readonly capabilityOutputs: readonly {
    readonly resolution: string;
    readonly durations: readonly number[];
  }[] | null;
}): string[] {
  if (input.kind === "image") {
    const sizes = input.imageOutputs
      .filter(
        (item) =>
          (!input.aspectRatio ||
            input.aspectRatio === "auto" ||
            item.aspectRatio === input.aspectRatio) &&
          item.size !== "auto",
      )
      .map((item) => item.size);
    return ["auto", ...unique(sizes)];
  }
  if (input.kind !== "video" || input.videoMode === "continuation") {
    return ["auto"];
  }
  const choices =
    input.videoMode === "reference" &&
    input.hasImageReference &&
    input.referenceImageResolutions != null
      ? [...input.referenceImageResolutions]
      : [...(input.outputResolutions ?? [])];
  const outputs = input.capabilityOutputs;
  const duration = input.durationSeconds;
  const filtered =
    outputs != null && duration != null
      ? choices.filter((label) =>
          outputs.some(
            (item) =>
              item.resolution === label && durationMatches(duration, item.durations, input.fractionalDuration),
          ),
        )
      : choices;
  return ["auto", ...filtered];
}

export function effectiveVideoMode(input: {
  readonly mode?: string | null;
  readonly allowedModes: readonly string[];
  readonly hasNonTextMedia: boolean;
  readonly configured: boolean;
}): "continuation" | "control" | "first_frame" | "reference" | "edit" | "extend" {
  if (input.mode === "continuation" || input.mode === "control" || input.mode === "edit" || input.mode === "extend") return input.mode;
  if (input.mode === "first-last" || input.mode === "first_frame") {
    return "first_frame";
  }
  if (input.configured && !input.allowedModes.includes("first_frame")) {
    return "reference";
  }
  return input.hasNonTextMedia ? "reference" : "first_frame";
}

export function generateAudioOptions(input: {
  readonly published: readonly boolean[] | null;
  readonly protocol?: string | null;
}): boolean[] {
  if (input.published != null) return [...input.published];
  return input.protocol === "volcengine" ? [true, false] : [true];
}

export function referenceByteLimit(input: {
  readonly kind: string;
  readonly imageBytes?: number | null;
  readonly videoBytes?: number | null;
  readonly audioBytes?: number | null;
}): number {
  if (input.kind === "text") return RULE_FACTS.textReferenceBytes;
  if (input.kind === "image") {
    return input.imageBytes ?? RULE_FACTS.agentImageBytes;
  }
  if (input.kind === "video") {
    return input.videoBytes ?? RULE_FACTS.defaultVideoBytes;
  }
  if (input.kind === "audio" && input.audioBytes != null) return input.audioBytes;
  return RULE_FACTS.defaultVideoBytes;
}

export function promptOptionalWithMedia(input: {
  readonly profile?: string;
  readonly mode?: string;
  readonly hasMedia: boolean;
}): boolean {
  return input.hasMedia && (input.profile === "higgsfield-magi-2" || input.profile === "higgsfield-kling-4.5-preview" || input.profile === "runninghub" ||
    input.profile === "sandai-magi-2" ||
    (input.profile === "happywan" && input.mode !== "edit" && input.mode !== "extend"));
}

export function bailianUrlParts(input: string): {
  readonly kind: "canonical" | "workspace";
  readonly host: string;
  readonly region: string;
  readonly id?: string;
} | null {
  const text = input.trim();
  if (!text || /[\\s\\x00-\\x1f\\x7f]/.test(text)) return null;
  const match = /^https:\\/\\/([^/?#]*)([^?#]*)(?:\\?([^#]*))?(?:#(.*))?$/i.exec(text);
  if (!match) return null;
  const [, authority, rawPath, query, fragment] = match;
  if (!authority || authority.includes("@") || (query ?? "") !== "" || (fragment ?? "") !== "") return null;
  let host = authority;
  if (authority.includes(":")) {
    const split = authority.lastIndexOf(":");
    host = authority.slice(0, split);
    if (authority.slice(split + 1) !== "443" || host.includes("[") || host.includes("]")) return null;
  } else if (authority.includes("[") || authority.includes("]")) {
    return null;
  }
  const hostname = host.toLowerCase();
  const path = rawPath.replace(/\\/+$/, "");
  const canonicalHosts = RULE_FACTS.bailianCanonicalHosts as readonly string[];
  const canonicalPaths = RULE_FACTS.bailianCanonicalPaths as readonly string[];
  if (canonicalHosts.includes(hostname) && canonicalPaths.includes(path)) {
    return {
      kind: "canonical",
      host: hostname,
      region: hostname === canonicalHosts[0] ? "cn-beijing" : "ap-southeast-1",
    };
  }
  const workspacePaths = RULE_FACTS.bailianWorkspacePaths as readonly string[];
  if (workspacePaths.includes(path)) {
    const workspace = new RegExp(
      "^(llm|ws)-([a-z0-9]{1,59})[.](" + RULE_FACTS.bailianRegions.join("|") + ")[.]maas[.]aliyuncs[.]com$",
    ).exec(hostname);
    if (workspace) {
      return { kind: "workspace", id: workspace[1] + "-" + workspace[2], host: hostname, region: workspace[3] };
    }
  }
  return null;
}

export const RULE_DERIVATION_VECTORS = __VECTORS__ as const;
"""


def typescript_module():
    facts = json.dumps(facts_payload(), ensure_ascii=False, indent=2)
    vectors = json.dumps(derivation_vectors(), ensure_ascii=False, indent=2)
    return _TYPESCRIPT.replace('__FACTS__', facts).replace('__VECTORS__', vectors)


def keyframe_frame(milliseconds: int) -> int:
    return round(milliseconds * KEYFRAME_FPS / 1000)
