"""Errors and English copy for the managed local H3 runtime."""
from __future__ import annotations

from opendirector.domain.providers.local_models import ERRORS

LOCAL_H3_MESSAGES_ZH = {
    'local_moss_generation': '本地 MOSS 图片生成失败。',
    'local_moss_output': 'ComfyUI 未返回符合要求的 PNG 图片。',
    'local_moss_mode': 'MOSS 显存配置或加速模式已变化，请复核任务后重试。',
    'local_model_busy': ERRORS['local_model_busy'][0],
    'local_h3_platform': '本地 H3 运行时目前只支持 Windows x64。',
    'local_h3_space': '磁盘剩余空间不足，需要约 {needed} GiB。',
    'local_h3_license': '安装会下载并运行 ComfyUI（GPL-3.0）与 MiniMax H3 权重，请先确认许可。',
    'local_h3_download': '模型文件下载失败：{path}',
    'local_h3_integrity': '模型文件校验失败：{path}',
    'local_h3_source': 'ComfyUI 源码获取失败：{detail}',
    'local_h3_python': 'Python 运行环境安装失败：{detail}',
    'local_h3_not_installed': '本地 H3 运行时尚未安装。',
    'local_h3_not_running': '本地 H3 运行时未启动。',
    'local_h3_start': '本地 H3 运行时启动失败：{detail}',
    'local_h3_timeout': '本地 H3 运行时在 {seconds} 秒内没有就绪。',
    'local_h3_prompt': 'ComfyUI 拒绝了这次生成请求：{detail}',
    'local_h3_generation': '本地 H3 生成失败：{detail}',
}

LOCAL_H3_MESSAGES_EN = {
    'local_moss_generation': 'Local MOSS image generation failed.',
    'local_moss_output': 'ComfyUI did not return the requested PNG image.',
    'local_moss_mode': 'The MOSS memory profile or acceleration mode changed. Review the task before retrying.',
    'local_model_busy': ERRORS['local_model_busy'][1],
    'local_h3_platform': 'The local H3 runtime only supports Windows x64.',
    'local_h3_space': 'Not enough free disk space; about {needed} GiB is required.',
    'local_h3_license': 'Installing downloads and runs ComfyUI (GPL-3.0) and the MiniMax H3 weights. Confirm the license first.',
    'local_h3_download': 'Model download failed: {path}',
    'local_h3_integrity': 'Model file verification failed: {path}',
    'local_h3_source': 'Could not obtain the ComfyUI source: {detail}',
    'local_h3_python': 'Could not install the Python environment: {detail}',
    'local_h3_not_installed': 'The local H3 runtime is not installed.',
    'local_h3_not_running': 'The local H3 runtime is not running.',
    'local_h3_start': 'The local H3 runtime failed to start: {detail}',
    'local_h3_timeout': 'The local H3 runtime did not become ready within {seconds} seconds.',
    'local_h3_prompt': 'ComfyUI rejected the generation request: {detail}',
    'local_h3_generation': 'Local H3 generation failed: {detail}',
    'local_h3_capabilities': 'The selected local H3 capabilities are invalid.',
    'local_h3_uninstall_empty': 'Select at least one local model item to remove.',
    'local_h3_path': 'That install path cannot be used: {detail}',
    'local_h3_folder_picker': 'The folder picker could not be opened: {detail}',
}


class LocalH3Error(RuntimeError):
    """Stable error code plus a Chinese message for CLI and agent traces."""

    def __init__(self, code: str, *, status: int = 409, **params):
        self.code = code
        self.status = status
        self.params = params
        template = LOCAL_H3_MESSAGES_ZH.get(code, code)
        super().__init__(template.format(**params) if params else template)


def english_message(code: str, params=None) -> str:
    template = LOCAL_H3_MESSAGES_EN.get(code, code)
    return template.format(**(params or {}))
