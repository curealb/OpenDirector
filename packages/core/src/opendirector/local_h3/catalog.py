"""Pinned sources for the managed local H3 runtime.

Everything here comes from public projects: ComfyUI (GPL-3.0) as the execution
engine and the Comfy-Org MiniMax H3 redistribution on ModelScope for weights.
The lite tier targets an 8-12 GB NVIDIA GPU: W6A8 diffusion, NVFP4 text encoder
and INT8 video VAE.
"""
from __future__ import annotations

from dataclasses import dataclass

from opendirector.domain.providers.local_catalog import Recipe

COMFYUI_VERSION = '0.47.0'
COMFYUI_COMMIT = '8624999ebff41d7977b60bdb40a8726f36f24aab'
COMFYUI_MIRRORS = (
    'https://gitcode.com/gh_mirrors/co/ComfyUI.git',
    'https://gitee.com/mirrors/ComfyUI.git',
    'https://github.com/comfyanonymous/ComfyUI.git',
)

MODELSCOPE_REPO = 'Comfy-Org/minimax-H3'
MODELSCOPE_REVISION = 'master'
MODELSCOPE_ENDPOINT = 'https://modelscope.cn'


@dataclass(frozen=True)
class Artifact:
    path: str
    size: int
    sha256: str

    @property
    def filename(self) -> str:
        return self.path.rsplit('/', 1)[-1]


TEXT_ENCODER = Artifact('text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors',
                        15_687_142_551, '35a88d51044231fe332301d7a62aa81e3f2cba62febeb446e2c1e3e0ef76f2c6')
VIDEO_VAE = Artifact('vae/minimax_h3_video_vae_int8_convrot.safetensors',
                     2_811_065_184, '52a2c8c73583c86e4f41cdcce3a6ad0ea562987bc0bf3d60a0cef5f5c8e60c0e')
AUDIO_VAE = Artifact('vae/minimax_h3_audio_vae_fp32.safetensors',
                     605_254_808, '8e505d95dd1561d47abd43d4238fd40d9bb1ae9e147ed0a4cba778d76ae4db48')
FRAME_MODEL = Artifact('diffusion_models/minimax_h3_fl2va_pruned_w6a8.safetensors',
                       15_983_746_636, 'ac746a2e41628ab25afd44d2b22a7fab8d7e66cd07a01bf89ed9d74b0d3f0c35')
FRAME_LORA = Artifact('loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors',
                      1_956_193_000, '2339acdf19bfe123f46b971ea35d367a84adb85de43627e1eceafa5a5b2b111e')
REFERENCE_MODEL = Artifact('diffusion_models/minimax_h3_ref2va_pruned_w6a8.safetensors',
                           15_983_746_636, 'ece96bbbce76670ec782de84acc888fd9d9b210bd2ab97c1957b39896734f9f1')
REFERENCE_LORA = Artifact('loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors',
                          1_956_193_000, '5b9ab5ade15d0775676d01a907268a69a1468dc6033b3b0d3ded5502f3ebb84c')

COMMON_ARTIFACTS = (TEXT_ENCODER, VIDEO_VAE, AUDIO_VAE)


@dataclass(frozen=True)
class Capability:
    id: str
    artifacts: tuple[Artifact, ...]


CAPABILITIES = (
    Capability('t2v', (FRAME_MODEL, FRAME_LORA)),
    Capability('i2v', (FRAME_MODEL, FRAME_LORA)),
    Capability('flf2v', (FRAME_MODEL, FRAME_LORA)),
    Capability('r2v', (REFERENCE_MODEL, REFERENCE_LORA)),
)
CAPABILITY_IDS = tuple(capability.id for capability in CAPABILITIES)

LITE_ARTIFACTS = (*COMMON_ARTIFACTS, FRAME_MODEL, FRAME_LORA)
REFERENCE_ARTIFACT = REFERENCE_MODEL

MODEL_NAMES = {
    'diffusion': FRAME_MODEL.filename,
    'reference_diffusion': REFERENCE_MODEL.filename,
    'text_encoder': TEXT_ENCODER.filename,
    'video_vae': VIDEO_VAE.filename,
    'audio_vae': AUDIO_VAE.filename,
    'turbo_lora': FRAME_LORA.filename,
    'reference_lora': REFERENCE_LORA.filename,
}

MODEL_FOLDERS = ('diffusion_models', 'text_encoders', 'vae', 'loras')

EXTRA_BYTES = 12 * 1024 ** 3


def artifacts_for(capabilities=None) -> tuple[Artifact, ...]:
    """Union of common artifacts and every selected capability, order preserved."""
    selected = tuple(capabilities) if capabilities else ('t2v', 'i2v', 'flf2v')
    chosen = {capability.id: capability for capability in CAPABILITIES}
    ordered = list(COMMON_ARTIFACTS)
    for capability_id in selected:
        capability = chosen.get(capability_id)
        if capability is None:
            raise ValueError(f'unknown local H3 capability: {capability_id}')
        ordered.extend(capability.artifacts)
    seen, unique = set(), []
    for artifact in ordered:
        if artifact.path not in seen:
            seen.add(artifact.path)
            unique.append(artifact)
    return tuple(unique)


def artifact_bytes(artifacts=None) -> int:
    return sum(artifact.size for artifact in (artifacts if artifacts is not None else LITE_ARTIFACTS))


def install_bytes(capabilities=None) -> int:
    return artifact_bytes(artifacts_for(capabilities)) + EXTRA_BYTES


MODEL_ID = 'minimax-h3-lite'
LICENSE = 'GPL-3.0 (ComfyUI) + MiniMax H3 Community License'


def supported_host(system: str, arch: str) -> bool:
    return system == 'Windows' and arch.lower() in ('amd64', 'x86_64', 'x64')


def library_recipe(*, system: str, arch: str) -> Recipe:
    return Recipe(id='comfyui-h3-lite', model_id=MODEL_ID, name='MiniMax H3 Lite', kind='video',
                  engine='comfyui', backend='cuda', capabilities=CAPABILITY_IDS,
                  setup='h3', requirement='Windows x64 · NVIDIA CUDA',
                  platform_supported=supported_host(system, arch),
                  download_bytes=artifact_bytes(artifacts_for(CAPABILITY_IDS)),
                  license=LICENSE)


def catalog() -> dict:
    """Descriptor consumed by the settings UI."""
    common = artifact_bytes(COMMON_ARTIFACTS)
    return {
        'models': [{
            'id': MODEL_ID,
            'tier': 'lite',
            'kind': 'video',
            'version': COMFYUI_VERSION,
            'license': LICENSE,
            'capabilities': [{
                'id': capability.id,
                'bytes': artifact_bytes(capability.artifacts),
                'totalBytes': common + artifact_bytes(capability.artifacts),
                'artifacts': [artifact.path for artifact in capability.artifacts],
            } for capability in CAPABILITIES],
            'commonArtifacts': [artifact.path for artifact in COMMON_ARTIFACTS],
            'totalBytes': install_bytes(CAPABILITY_IDS),
        }],
    }
