"""Facade over installation, process lifecycle and one-shot generation."""
from __future__ import annotations

import asyncio
import shutil
import time
import uuid
from pathlib import Path

from opendirector.local_h3 import catalog, hardware
from opendirector.local_h3.client import ComfyUIClient, video_outputs
from opendirector.local_h3.errors import LocalH3Error
from opendirector.local_h3.installer import Installer, InstallStatus, save_root
from opendirector.local_h3.supervisor import Running, Supervisor
from opendirector.local_h3.workflow import align_frames, build_h3_reference_workflow, build_h3_workflow


class LocalH3Manager:
    def __init__(self, root: Path | None = None, *, installer: Installer | None = None,
                 supervisor: Supervisor | None = None):
        self.installer = installer or Installer(root)
        self.supervisor = supervisor or Supervisor(self.installer)

    @property
    def root(self) -> Path:
        return self.installer.layout.root

    def status(self, capabilities=None) -> dict:
        running = self.supervisor.running()
        healthy = bool(running and self.supervisor.healthy(running.port))
        status: InstallStatus = self.installer.status(
            capabilities=capabilities, running=healthy,
            port=running.port if healthy else None, pid=running.pid if healthy else None)
        value = status.as_dict()
        value.update({'tier': 'lite', 'license': catalog.LICENSE,
                      'totalBytes': catalog.install_bytes(catalog.CAPABILITY_IDS),
                      'modelsBytes': catalog.artifact_bytes(catalog.artifacts_for(catalog.CAPABILITY_IDS)),
                      'configuredPort': self.supervisor.port,
                      'artifacts': self.installer.artifact_state()})
        return value

    def catalog(self) -> dict:
        return catalog.catalog()

    def hardware(self, capabilities: list[str] | tuple[str, ...] | None = None) -> dict[str, object]:
        installed = [capability for capability, ready
                     in self.installer.status().capabilities.items() if ready]
        return hardware.checks(capabilities, self.layout.root, self.layout.models,
                               runtime_ready=self.installer.runtime_ready(), installed=installed,
                               verify=self.installer.verify_space_cache)

    @property
    def layout(self):
        return self.installer.layout

    def start(self) -> Running:
        return self.supervisor.start()

    def stop(self) -> bool:
        return self.supervisor.stop()

    def shutdown(self) -> int:
        """Stop every local deployment; called when OpenDirector exits."""
        return self.supervisor.stop_all()

    def uninstall(self, capabilities=None, *, models: bool = False,
                  framework: bool = False) -> InstallStatus:
        """Stop the runtime before deleting files it may have open."""
        self.supervisor.stop()
        self.supervisor.require_stopped()
        return self.installer.uninstall(capabilities=capabilities, models=models,
                                        framework=framework)

    def relocate(self, path: str, *, move: bool = True) -> dict:
        """Move the managed root (or switch to an empty one) and persist it."""
        target = Path(path).expanduser()
        if not target.is_absolute():
            raise ValueError('安装路径必须是绝对路径。')
        target = target.resolve()
        current = self.root.resolve()
        if target == current:
            return self.status()
        if current == target or current in target.parents:
            raise ValueError('安装路径不能位于当前安装目录内部。')
        self.supervisor.stop_all()
        self.supervisor.require_stopped()
        if move and current.exists() and any(current.iterdir()):
            if target.exists() and any(target.iterdir()):
                raise LocalH3Error('local_h3_path', detail='目标目录不为空，请选择空目录。')
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(current), str(target))
        target.mkdir(parents=True, exist_ok=True)
        save_root(target)
        self.installer = Installer(target)
        self.supervisor = Supervisor(self.installer)
        return self.status()

    def client(self) -> ComfyUIClient:
        running = self.supervisor.running()
        if running is None:
            raise LookupError('local H3 runtime is not running')
        return ComfyUIClient(f'http://127.0.0.1:{running.port}', token=running.token)

    def connection(self, capabilities=None, *, require_running: bool = True) -> dict:
        """A video model connection pointing at this machine's runtime."""
        running = self.supervisor.running()
        healthy = bool(running and self.supervisor.healthy(running.port))
        if require_running and not healthy:
            raise LookupError('local H3 runtime is not running')
        installed = self.installer.status().capabilities
        selected = [capability for capability in (capabilities or catalog.CAPABILITY_IDS)
                    if installed.get(capability)]
        port = running.port if healthy else self.supervisor.port
        return {'kind': 'video', 'url': f'http://127.0.0.1:{port}',
                'modelId': catalog.MODEL_ID, 'connectionType': 'self_hosted', 'protocol': 'comfyui',
                'authMode': 'none', 'localCapabilities': selected}

    async def generate(self, prompt: str, *, width: int = 864, height: int = 480, seconds: float = 5.0,
                       seed: int | None = None, turbo: bool = True, steps: int | None = None,
                       first_frame: tuple[str, bytes] | None = None,
                       last_frame: tuple[str, bytes] | None = None,
                       reference_images: list[tuple[str, bytes]] | None = None,
                       mode: str = 'first_frame',
                       on_submitted=None, poll: float = 2.0, timeout: float = 3600.0,
                       client: ComfyUIClient | None = None,
                       resume_prompt_id: str | None = None) -> dict:
        await asyncio.to_thread(self.start)
        client = client or self.client()
        if resume_prompt_id:
            started = time.monotonic()
            entry = await client.history(resume_prompt_id)
            if entry is None:
                raise LocalH3Error('local_h3_generation', detail='previous ComfyUI prompt is no longer available')
            if not (entry.get('status') or {}).get('completed'):
                entry = await client.wait(resume_prompt_id, poll=poll, timeout=timeout)
            if entry.get('status', {}).get('status_str') == 'error':
                raise LocalH3Error('local_h3_generation', detail='previous ComfyUI prompt failed')
            outputs = video_outputs(entry)
            if not outputs:
                raise LocalH3Error('local_h3_generation', detail='previous prompt produced no video')
            output = outputs[0]
            data = await client.view(output['filename'], output.get('subfolder') or '',
                                     output.get('type') or 'output')
            return {'promptId': resume_prompt_id, 'filename': output['filename'], 'data': data,
                    'seconds': round(time.monotonic() - started, 1), 'frames': 0}

        frames = align_frames(seconds)
        reference = mode == 'reference'
        uploaded = []
        for index, (name, data) in enumerate(reference_images or [], 1):
            uploaded.append(await client.upload_image(f'ref_{index}_{name}', data))
        workflow = (build_h3_reference_workflow if reference else build_h3_workflow)(
            prompt=prompt, width=width, height=height, frames=frames,
            seed=seed if seed is not None else uuid.uuid4().int % (2 ** 31),
            steps=steps or ((4 if reference else 8) if turbo else 20),
            unet=catalog.MODEL_NAMES['reference_diffusion' if reference else 'diffusion'],
            clip=catalog.MODEL_NAMES['text_encoder'],
            video_vae=catalog.MODEL_NAMES['video_vae'],
            audio_vae=catalog.MODEL_NAMES['audio_vae'],
            lora=catalog.MODEL_NAMES['reference_lora' if reference else 'turbo_lora'] if turbo else None,
            **({'reference_images': uploaded} if reference else
               {'first_frame': (await client.upload_image(*first_frame)) if first_frame else None,
                'last_frame': (await client.upload_image(*last_frame)) if last_frame else None}))
        started = time.monotonic()
        prompt_id = await client.queue_prompt(workflow, str(uuid.uuid4()))
        if on_submitted:
            await on_submitted(prompt_id)
        entry = await client.wait(prompt_id, poll=poll, timeout=timeout)
        outputs = video_outputs(entry)
        if not outputs:
            raise RuntimeError('ComfyUI finished without a saved video output')
        output = outputs[0]
        data = await client.view(output['filename'], output.get('subfolder') or '', output.get('type') or 'output')
        return {'promptId': prompt_id, 'filename': output['filename'], 'data': data,
                'seconds': round(time.monotonic() - started, 1), 'frames': frames}


def run(coroutine):
    return asyncio.run(coroutine)
