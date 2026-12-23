"""Stable generation sources backed by supported native Harness capabilities."""

from uuid import NAMESPACE_URL, uuid5


HARNESS_PROTOCOL = 'harness_cli'
HARNESS_TURN_TIMEOUT_SECONDS = 240
HARNESS_REQUESTABLE = ('agent', 'image', 'video', 'audio')
HARNESS_CAPABILITIES = {
    'codex': ('agent', 'image'), 'claude': ('agent',), 'opencode': (), 'deepseek': (),
    'jiuwenswarm': (), 'pi': (), 'antigravity': (), 'workbuddy': (),
}


def capability_fingerprint(environment: dict, kind: str) -> str | None:
    if kind == 'image' and 'imageVerificationFingerprint' in environment:
        return environment['imageVerificationFingerprint']
    return environment.get('verificationFingerprint')


def codex_accepts_images(model: dict) -> bool:
    return 'image' in (model.get('inputModalities') or ())


def harness_config_id(runtime: str, kind: str) -> str:
    return str(uuid5(NAMESPACE_URL, f'opendirector:harness://{runtime}:{kind}'))


HARNESS_CONFIG_KINDS = {harness_config_id(runtime, kind): kind
                        for runtime, kinds in HARNESS_CAPABILITIES.items() for kind in kinds}


def pipeline_harness_source_changed(source, spec_id, model_config_id) -> bool:
    if not source:
        return False
    saved_model = source['modelConfigId']
    current_model = str(model_config_id)
    return ((saved_model in HARNESS_CONFIG_KINDS or current_model in HARNESS_CONFIG_KINDS)
            and (saved_model != current_model or source['specId'] != str(spec_id)))


def harness_config(runtime: str, kind: str, *, codex_images: bool = False) -> dict:
    return dict(
        id=harness_config_id(runtime, kind),
        kind=kind, modelId=f'{runtime}-{kind}', url=f'harness://{runtime}', protocol=HARNESS_PROTOCOL,
        connectionType='harness', authMode='none', apiKey='', proxyMode='system',
        videoAdapter='auto', videoCapabilities=None,
        inputModalities=['text', 'image'] if runtime == 'codex' and codex_images else ['text'],
    )


def harness_runtime(url: str) -> str:
    return url.removeprefix('harness://') if url.startswith('harness://') else ''
