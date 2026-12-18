from functools import partial
import gc
import hashlib
from pathlib import Path

from safetensors.torch import load
import torch
from torch.nn.functional import linear
from vllm.logger import init_logger
from vllm_omni.diffusion.models.mossimage import pipeline_mossimage as moss
from vllm_omni.diffusion.models.mossimage.pipeline_mossimage import (
    get_mossimage_post_process_func,
    get_mossimage_pre_process_func,
)


__all__ = ['DistilledPipeline', 'get_mossimage_post_process_func', 'get_mossimage_pre_process_func']
logger = init_logger('vllm.opendirector_moss_image')


def residual(parts, module, args, output):
    value = output[0] if isinstance(output, tuple) else output
    updates = [linear(linear(args[0], down), up) for down, up in parts]
    value = value + (torch.cat(updates, dim=-1) if len(updates) > 1 else updates[0])
    return (value, *output[1:]) if isinstance(output, tuple) else value


def install_adapter(transformer, path: Path, expected_sha256: str) -> None:
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError('MOSS-Image LoRA SHA-256 mismatch')
    state = load(data)
    del data
    pending = []
    for index, layer in enumerate(transformer.layers):
        for key in ('qkv', 'o', 'ffn_up_gate', 'ffn_down'):
            module = layer.proj[key]
            weight = module.weight
            parts = []
            for name in ('q', 'k', 'v') if key == 'qkv' else (key,):
                stem = f'diffusion_model.layers.{index}.proj.{name}'
                down = state.pop(stem + '.lora_down.weight')
                up = state.pop(stem + '.lora_up.weight')
                alpha = state.pop(stem + '.alpha').item()
                if down.shape != (64, weight.shape[1]) or up.shape[1] != 64 or alpha != 64:
                    raise ValueError(f'Unexpected MOSS LoRA projection at {stem}')
                parts.append((down.to(weight), up.to(weight)))
            if sum(up.shape[0] for _, up in parts) != weight.shape[0]:
                raise ValueError(f'Output mismatch in {index}.{key}')
            pending.append((module, parts))
    if state or len(pending) != 168:
        raise ValueError('Incomplete MOSS-Image adapter mapping')
    for module, parts in pending:
        module.register_forward_hook(partial(residual, parts))
    logger.info('MOSS-Image rank-64 LoRA active on 252 projections')


class PromptEncoder(torch.nn.Module):
    def __init__(self, factory):
        super().__init__()
        self.factory = factory

    def forward(self, **inputs):
        device = inputs['input_ids'].device
        with torch.device('cpu'):
            encoder = self.factory().to('cpu').eval()
        cpu_inputs = {key: value.cpu() if torch.is_tensor(value) else value for key, value in inputs.items()}
        result = encoder(**cpu_inputs)
        result.last_hidden_state = result.last_hidden_state.to(device)
        return result


class DistilledPipeline(moss.MOSSImagePipeline):
    adapter_path: Path
    adapter_sha256: str

    def __init__(self, *, od_config, prefix=''):
        load_component = moss.from_pretrained_with_prefetch

        def component(*args, **kwargs):
            if kwargs.get('subfolder') == 'text_encoder':
                return PromptEncoder(partial(load_component, *args, **kwargs))
            return load_component(*args, **kwargs)

        moss.from_pretrained_with_prefetch = component
        try:
            super().__init__(od_config=od_config, prefix=prefix)
        finally:
            moss.from_pretrained_with_prefetch = load_component
        if self.device.type != 'mps' or not isinstance(self.text_encoder, PromptEncoder):
            raise RuntimeError('MOSS-Image LoRA requires the managed Metal pipeline')

    def load_weights(self, weights):
        loaded = super().load_weights(weights)
        install_adapter(self.transformer, self.adapter_path, self.adapter_sha256)
        return loaded

    def encode_prompt(self, *args, **kwargs):
        try:
            return super().encode_prompt(*args, **kwargs)
        finally:
            gc.collect()
            logger.info('MOSS-Image CPU prompt encoder released')
