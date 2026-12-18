from dataclasses import dataclass, replace
from typing import Literal

from opendirector.domain.providers.capabilities import Capability


@dataclass(frozen=True)
class ToolModel:
    kind: Literal['image', 'video']
    protocol: str
    model_id: str
    name: str

    def source_protocols(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(item.protocol for item in TOOL_MODELS.values() if item.kind == self.kind))


_SAM = ToolModel('video', 'vllm_omni_segmentation', 'facebook/sam3', 'SAM 3')
_DEPTH = 'vllm_omni_depth'
_QWEN = ToolModel('image', 'openai', 'Qwen/Qwen-Image-2.1', 'Qwen Image 2.1')
_H3 = ToolModel('video', 'vllm_omni', 'MiniMaxAI/MiniMax-H3', 'MiniMax H3')
TOOL_MODELS: dict[Capability, ToolModel] = {
    'video.matting': _SAM,
    'video.motion_capture': ToolModel('video', _DEPTH, 'depth-anything/Video-Depth-Anything-Small', 'Video Depth Anything Small'),
    'video.camera': ToolModel('video', _DEPTH, 'depth-anything/DA3-LARGE-1.1', 'Depth Anything 3'),
    'video.body_capture': ToolModel('video', 'vllm_omni_bodies', 'jetjodh/sam-3d-body-dinov3', 'SAM 3D Body'),
    'video.edit': _H3,
    'video.first_frame': _H3,
    'video.generate': _H3,
    'image.edit': _QWEN,
    'image.generate': _QWEN,
    'image.segment': replace(_SAM, kind='image'),
}


def tool_model_setup(served: dict[str, list[dict]]) -> list[dict]:
    return [
        {'capability': capability, 'kind': preset.kind, 'protocol': preset.protocol,
         'modelId': preset.model_id, 'name': preset.name, 'available': bool(served.get(capability)),
         'allowedSources': [{'kind': preset.kind, 'protocol': protocol} for protocol in preset.source_protocols()]}
        for capability, preset in TOOL_MODELS.items()
    ]
