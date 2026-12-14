"""MiniMax H3 text/image-to-video graph for stock ComfyUI nodes."""
from __future__ import annotations

FPS = 24


def align_frames(seconds: float, fps: int = FPS) -> int:
    frames = max(5, round(seconds * fps))
    while frames % 17 != 5:
        frames += 1
    return frames


def build_h3_reference_workflow(*, prompt: str, width: int, height: int, frames: int, seed: int, steps: int,
                                unet: str, clip: str, video_vae: str, audio_vae: str, lora: str | None,
                                reference_images: list[str], sampler: str = 'res_multistep',
                                scheduler: str = 'simple', fps: int = FPS,
                                prefix: str = 'opendirector/h3') -> dict:
    """ref2va graph: up to nine reference images condition every sampling step."""
    nodes: dict[str, dict] = {
        '1': {'class_type': 'UNETLoader', 'inputs': {'unet_name': unet, 'weight_dtype': 'default'}},
        '3': {'class_type': 'CLIPLoader', 'inputs': {'clip_name': clip, 'type': 'minimax'}},
        '4': {'class_type': 'VAELoader', 'inputs': {'vae_name': video_vae}},
        '5': {'class_type': 'VAELoader', 'inputs': {'vae_name': audio_vae}},
        '8': {'class_type': 'BasicScheduler', 'inputs': {'model': ['2' if lora else '1', 0],
                                                         'scheduler': scheduler, 'steps': steps, 'denoise': 1.0}},
        '9': {'class_type': 'KSamplerSelect', 'inputs': {'sampler_name': sampler}},
        '10': {'class_type': 'RandomNoise', 'inputs': {'noise_seed': seed}},
        '12': {'class_type': 'VAEDecode', 'inputs': {'samples': ['11', 0], 'vae': ['4', 0]}},
        '13': {'class_type': 'VAEDecodeAudio', 'inputs': {'samples': ['11', 0], 'vae': ['5', 0]}},
        '14': {'class_type': 'CreateVideo', 'inputs': {'images': ['12', 0], 'fps': fps, 'audio': ['13', 0]}},
        '15': {'class_type': 'SaveVideo', 'inputs': {'video': ['14', 0], 'filename_prefix': prefix,
                                                     'format': 'mp4', 'codec': 'h264'}},
    }
    if lora:
        nodes['2'] = {'class_type': 'LoraLoaderModelOnly',
                      'inputs': {'model': ['1', 0], 'lora_name': lora, 'strength_model': 1.0}}
    h3_inputs = {'clip': ['3', 0], 'vae': ['4', 0], 'audio_vae': ['5', 0], 'prompt': prompt,
                 'width': width, 'height': height, 'length': frames, 'ref_image_size': 'match'}
    for index, image in enumerate(reference_images[:9]):
        node_id = str(30 + index)
        nodes[node_id] = {'class_type': 'LoadImage', 'inputs': {'image': image}}
        h3_inputs[f'ref_images.ref_image_{index}'] = [node_id, 0]
    nodes['6'] = {'class_type': 'MiniMaxH3ReferenceToVideo', 'inputs': h3_inputs}
    nodes['7'] = {'class_type': 'BasicGuider', 'inputs': {'model': ['2' if lora else '1', 0],
                                                          'conditioning': ['6', 0]}}
    nodes['11'] = {'class_type': 'SamplerCustomAdvanced',
                   'inputs': {'noise': ['10', 0], 'guider': ['7', 0], 'sampler': ['9', 0],
                              'sigmas': ['8', 0], 'latent_image': ['6', 1]}}
    return nodes


def build_h3_workflow(*, prompt: str, width: int, height: int, frames: int, seed: int, steps: int,
                      unet: str, clip: str, video_vae: str, audio_vae: str, lora: str | None = None,
                      first_frame: str | None = None, last_frame: str | None = None,
                      sampler: str = 'res_multistep', scheduler: str = 'simple',
                      fps: int = FPS, prefix: str = 'opendirector/h3') -> dict:
    nodes: dict[str, dict] = {
        '1': {'class_type': 'UNETLoader', 'inputs': {'unet_name': unet, 'weight_dtype': 'default'}},
        '3': {'class_type': 'CLIPLoader', 'inputs': {'clip_name': clip, 'type': 'minimax'}},
        '4': {'class_type': 'VAELoader', 'inputs': {'vae_name': video_vae}},
        '5': {'class_type': 'VAELoader', 'inputs': {'vae_name': audio_vae}},
        '8': {'class_type': 'BasicScheduler', 'inputs': {'model': ['2' if lora else '1', 0],
                                                         'scheduler': scheduler, 'steps': steps, 'denoise': 1.0}},
        '9': {'class_type': 'KSamplerSelect', 'inputs': {'sampler_name': sampler}},
        '10': {'class_type': 'RandomNoise', 'inputs': {'noise_seed': seed}},
        '12': {'class_type': 'VAEDecode', 'inputs': {'samples': ['11', 0], 'vae': ['4', 0]}},
        '13': {'class_type': 'VAEDecodeAudio', 'inputs': {'samples': ['11', 0], 'vae': ['5', 0]}},
        '14': {'class_type': 'CreateVideo', 'inputs': {'images': ['12', 0], 'fps': fps, 'audio': ['13', 0]}},
        '15': {'class_type': 'SaveVideo', 'inputs': {'video': ['14', 0], 'filename_prefix': prefix,
                                                     'format': 'mp4', 'codec': 'h264'}},
    }
    if lora:
        nodes['2'] = {'class_type': 'LoraLoaderModelOnly',
                      'inputs': {'model': ['1', 0], 'lora_name': lora, 'strength_model': 1.0}}
    h3_inputs = {'clip': ['3', 0], 'vae': ['4', 0], 'prompt': prompt,
                 'width': width, 'height': height, 'length': frames}
    if first_frame:
        nodes['20'] = {'class_type': 'LoadImage', 'inputs': {'image': first_frame}}
        h3_inputs['first_frame'] = ['20', 0]
    if last_frame:
        nodes['21'] = {'class_type': 'LoadImage', 'inputs': {'image': last_frame}}
        h3_inputs['last_frame'] = ['21', 0]
    nodes['6'] = {'class_type': 'MiniMaxH3ImageToVideo', 'inputs': h3_inputs}
    nodes['7'] = {'class_type': 'BasicGuider', 'inputs': {'model': ['2' if lora else '1', 0],
                                                          'conditioning': ['6', 0]}}
    nodes['11'] = {'class_type': 'SamplerCustomAdvanced',
                   'inputs': {'noise': ['10', 0], 'guider': ['7', 0], 'sampler': ['9', 0],
                              'sigmas': ['8', 0], 'latent_image': ['6', 1]}}
    return nodes
