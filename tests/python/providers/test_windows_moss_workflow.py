import re

import pytest

from opendirector.local_h3 import moss


def test_moss_weight_sources_pin_revisions_and_use_comfyui_adapter():
    for artifact in (*moss.ARTIFACTS, moss.INT8):
        assert re.fullmatch('[0-9a-f]{64}', artifact.sha256)
        assert re.search(r'/resolve/[0-9a-f]{40}/', moss.url(artifact))
        assert artifact.size > 0
    for artifact in moss.ARTIFACTS[:-1]:
        assert moss.url(artifact).endswith('/' + artifact.path)
    assert moss.url(moss.ARTIFACTS[-1]).endswith('/moss_sft_4step_rank_64_lora_comfyui.safetensors')


@pytest.mark.parametrize('accelerated', [False, True])
@pytest.mark.parametrize('profile', moss.PROFILES)
def test_moss_api_workflow_routes_selected_sampling_to_image(accelerated, profile):
    nodes = moss.workflow('一只 cat', 1024, 768, 0, accelerated, profile)
    params = moss.sampling(accelerated, profile)
    assert params['memoryProfile'] == profile

    def inputs(link, expected):
        key, slot = link
        assert slot == 0
        assert nodes[key]['class_type'] == expected
        return nodes[key]['inputs']

    decode = inputs(inputs(['40', 0], 'SaveImage')['images'], 'VAEDecode')
    assert inputs(decode['vae'], 'VAELoader')['vae_name'] == 'flux2-vae_small.safetensors'
    sampler = inputs(decode['samples'], 'SamplerCustomAdvanced')
    assert inputs(sampler['noise'], 'RandomNoise')['noise_seed'] == 0
    assert inputs(sampler['sampler'], 'KSamplerSelect')['sampler_name'] == params['sampler'] == 'euler'
    assert inputs(sampler['latent_image'], 'EmptyFlux2LatentImage') == {
        'width': 1024, 'height': 768, 'batch_size': 1,
    }
    if accelerated:
        guider = inputs(sampler['guider'], 'BasicGuider')
        assert params['guidance_scale'] == 1
        adapter = inputs(guider['model'], 'LoraLoaderModelOnly')
        assert adapter['strength_model'] == params['lora_strength'] == 1
        assert adapter['lora_name'] == 'moss_sft_4step_rank_64_lora_comfyui.safetensors'
        model = adapter['model']
        positive = guider['conditioning']
        sigmas = inputs(sampler['sigmas'], 'ManualSigmas')['sigmas']
        assert list(map(float, sigmas.split(','))) == params['sigmas'] == [1, 0.91, 0.717, 0.024, 0]
        assert len(params['sigmas']) - 1 == params['num_inference_steps'] == 4
    else:
        assert all('Lora' not in node['class_type'] for node in nodes.values())
        guider = inputs(sampler['guider'], 'CFGGuider')
        assert guider['cfg'] == params['guidance_scale'] == 3
        assert inputs(guider['negative'], 'CLIPTextEncode')['text'] == ''
        model = guider['model']
        positive = guider['positive']
        schedule = inputs(sampler['sigmas'], 'BasicScheduler')
        assert schedule['model'] == model
        assert schedule['steps'] == params['num_inference_steps'] == 50
    suffix = 'bf16' if profile == 'bf16' else 'int8_convrot'
    assert inputs(model, 'UNETLoader')['unet_name'] == f'moss_image_sft_{suffix}.safetensors'
    encode = inputs(positive, 'CLIPTextEncode')
    assert encode['text'] == '一只 cat'
    assert inputs(encode['clip'], 'CLIPLoader')['type'] == 'moss_image'
