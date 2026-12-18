"""Manage a Linux CUDA runtime under the local model supervisor."""
import asyncio
import json
import os
from pathlib import Path
import platform
import secrets
import socket
import subprocess
from tempfile import TemporaryDirectory

from opendirector import local_hardware
from opendirector.domain.providers.local_models import (
    ModelCatalog, ModelRecipe, ProgressEvent, RuntimeSpec, WeightSpec, load_catalog, local_error,
)
from opendirector.local_download_sources import ORIGINS
from opendirector.infrastructure.local_inference import GIB, LocalInferenceBackend, Progress, _atomic_json

CUDA_PROJECT = Path(__file__).parents[1] / 'domain' / 'local-cuda-runtime'
MERGE_WORKER = Path(__file__).with_name('merge_moss_cuda.py')
BREEZE_COLD_START_SECONDS = 30 * 60
LEGACY_SFT_BYTES = 27229060886
MODEL = 'OpenMOSS-Team/MOSS-Image-SFT'
SOURCE_CATALOG = load_catalog()
IMAGES = {
    'moss-image-sft': 27219868504,
    'moss-image-base': 27229060863,
}


def build_cuda_recipe(source: ModelRecipe) -> ModelRecipe:
    recipe = source.copy()
    recipe.pop('metalDeploy', None)
    recipe.update(backend='cuda', setup='cuda', requirement='Linux x86_64 · NVIDIA CUDA · 24 GiB')
    if source['id'] == 'breeze-tts-2':
        recipe['startupTimeoutSeconds'] = BREEZE_COLD_START_SECONDS
    if source['id'] in IMAGES:
        revision = source['optionalAdapter']['revision']
        size = IMAGES[source['id']]
        recipe.update(id=source['id'] + '-cuda-4step', revision=revision, mergedBytes=size,
                      downloadBytes=source['downloadBytes'] + source['optionalAdapter']['bytes'],
                      sourceRevision=source['revision'], mergedAdapter=recipe.pop('optionalAdapter'))
    else:
        recipe['id'] += '-cuda'
        args = list(source['args'])
        if source['operation'] != 'music' and source['id'] != 'breeze-tts-2':
            args.extend(['--gpu-memory-utilization', '0.30'])
        if source['id'] == 'qwen3-asr-0.6b':
            args.extend(['--max-model-len', '16384', '--kv-cache-memory-bytes', '2147483648'])
        recipe['args'] = args
    return recipe


CATALOG: ModelCatalog = {
    'runtime': json.loads((CUDA_PROJECT / 'runtime.json').read_text()),
    'models': [build_cuda_recipe(item) for item in SOURCE_CATALOG['models'] if item['id'] in IMAGES or
               item['id'] in {'moss-tts-nano', 'moss-transcribe-diarize', 'qwen3-asr-0.6b', 'yue2-3b', 'breeze-tts-2'}],
}
OFFLOAD = {'mode': 'layer', 'components': ['dit', 'text_encoder'],
           'layer_options': {'dit': {'weight_transfer': 'rank-local', 'resident_layers': 12}}}


class MetalInferenceBackend(LocalInferenceBackend):
    other_platform_recipes = CATALOG['models']


def inference_backend(repository: Path) -> LocalInferenceBackend:
    if platform.system() == 'Linux':
        return CudaInferenceBackend(repository)
    return MetalInferenceBackend(repository)


class CudaInferenceBackend(LocalInferenceBackend):
    catalog = CATALOG
    other_platform_recipes = SOURCE_CATALOG['models']

    def __init__(self, repository: Path) -> None:
        super().__init__(repository)
        self.sampling_config = self.runtime / 'sampling-4.yaml'
        devices = local_hardware.visible_gpus(local_hardware.nvidia_gpus() or ())
        self.gpu = max(devices, key=lambda gpu: gpu.vram_mb, default=None)

    def open(self):
        records = super().open()
        recipes = {item['id']: item for item in self.catalog['models']}
        try:
            for record in records:
                recipe = recipes.get(record['recipeId'])
                if not recipe or not record.get('installed'):
                    continue
                path = str(self.snapshot_directory(recipe))
                if record.get('snapshot') == path:
                    continue
                if record.get('revision') == recipe['revision'] and self.weights_complete(recipe):
                    record['snapshot'] = path
                else:
                    record.update(snapshot=None, installed=False, totalBytes=None)
            return records
        except Exception:
            self.lock.release()
            raise

    def device(self):
        facts = super().device()
        gpu = self.gpu
        if gpu:
            facts.update(gpuName=gpu.name, vramBytes=gpu.vram_mb << 20, driver=gpu.driver)
        facts['supported'] = bool(facts['platform'] == 'Linux' and facts['arch'] == 'x86_64'
                                  and gpu and gpu.vram_mb >= 24 * 1024)
        return facts

    def environment(self):
        env = {key: os.environ[key] for key in ('PATH', 'HOME', 'LANG', 'LD_LIBRARY_PATH', 'TMPDIR')
               if key in os.environ}
        for key in ('HTTPS_PROXY', 'HTTP_PROXY', 'NO_PROXY', 'SSL_CERT_FILE', 'REQUESTS_CA_BUNDLE',
                    'HF_ENDPOINT', 'HF_HUB_DISABLE_IMPLICIT_TOKEN', 'HF_HUB_OFFLINE'):
            if key in os.environ:
                env[key] = os.environ[key]
        if env.get('HF_ENDPOINT', ORIGINS['huggingface']).rstrip('/') != ORIGINS['huggingface']:
            env['HF_HUB_DISABLE_IMPLICIT_TOKEN'] = '1'
        env.update(PATH=f"{self.runtime}/bin:{os.defpath}:{env.get('PATH', '')}",
                   HF_HOME=str(self.hf_home), HF_HUB_CACHE=str(self.cache),
                   HF_MODULES_CACHE=str(self.root / 'cache' / 'hf-modules'),
                   XDG_CACHE_HOME=str(self.root / 'cache'), USE_HUB_KERNELS='NO',
                   VLLM_NO_USAGE_STATS='1', PYTHONUNBUFFERED='1', PYTHONDONTWRITEBYTECODE='1')
        if self.gpu:
            env['CUDA_VISIBLE_DEVICES'] = self.gpu.uuid
        return env

    async def prepare(self, spec: RuntimeSpec, *, on_progress: Progress = lambda value: None) -> None:
        if not self.device()['supported']:
            raise local_error('local_model_platform')
        await self.prepare_runtime(spec, CUDA_PROJECT, on_progress, managed_python=True)
        sampling = next(r['mergedAdapter']['sampling'] for r in self.catalog['models'] if 'mergedAdapter' in r)
        expected = {'stages': [{'stage_id': 0, 'default_sampling_params': {
            'num_inference_steps': sampling['num_inference_steps'], 'guidance_scale': sampling['guidance_scale'],
            'extra_args': {'flow_shift': sampling['flow_shift']}}}]}
        _atomic_json(self.sampling_config, expected)

    def snapshot_directory(self, artifact):
        if 'mergedAdapter' in artifact:
            return self.cache / artifact['id'].replace('-cuda-4step', '-4step')
        return super().snapshot_directory(artifact)

    def inspect_weights(self, item: WeightSpec, path: Path | None = None) -> tuple[int, bool]:
        if path is None:
            path = self.snapshot_directory(item)
        try:
            size = sum(file.stat().st_size for file in path.rglob('*') if file.is_file())
            if 'requiredFiles' in item:
                return size, all((path / name).is_file() and (path / name).stat().st_size > 0
                                 for name in item['requiredFiles'])
        except OSError:
            return 0, False
        if 'mergedAdapter' not in item:
            expected = item['downloadBytes'] - sum(dep['downloadBytes'] for dep in item.get('dependencies', []))
            return size, size == expected and (path / 'config.json').is_file()

        manifest = path / 'ready.json'
        try:
            metadata = json.loads(manifest.read_text())
            if not isinstance(metadata, dict):
                return size, False
            if 'payloadBytes' in metadata:
                folder = path / 'transformer'
                index = json.loads((folder / 'diffusion_pytorch_model.safetensors.index.json').read_text())
                if not isinstance(index, dict) or not isinstance(index.get('weight_map'), dict):
                    return size, False
                filenames = index['weight_map'].values()
                if not filenames or not all(isinstance(name, str) for name in filenames):
                    return size, False
                for name in set(filenames):
                    shard = folder / name
                    if Path(name).name != name or not shard.is_file() or not shard.stat().st_size:
                        return size, False
                if not isinstance(metadata['payloadBytes'], int):
                    return size, False
                expected = metadata['payloadBytes'] + manifest.stat().st_size
            elif item['modelId'] == MODEL and 'source' in metadata:
                expected = LEGACY_SFT_BYTES + manifest.stat().st_size
            else:
                expected = item['mergedBytes']
        except (OSError, ValueError):
            return size, False
        source = metadata.get('source') or (metadata.get('sft') if item['modelId'] == MODEL else None)
        adapter = item['mergedAdapter']
        return size, (size == expected and (path / 'model_index.json').is_file()
                      and source == item['sourceRevision'] and metadata.get('lora') == item['revision']
                      and metadata.get('sha256') == adapter['sha256']
                      and metadata.get('modules') == adapter['projectionCount'])

    def weights_complete(self, recipe: ModelRecipe) -> bool:
        return all(self.inspect_weights(item)[1] for item in (recipe, *recipe.get('dependencies', [])))

    def verify_weights(self, recipe: ModelRecipe) -> None:
        if not self.weights_complete(recipe):
            raise local_error('local_cuda_weights')

    @property
    def cleanup_python(self):
        return None

    def cached_weights(self, artifacts):
        requested = set(artifacts)
        result = {}
        for recipe in self.catalog['models']:
            for item in (recipe, *recipe.get('dependencies', [])):
                key = item['modelId'], item['revision']
                if key in requested:
                    result[key] = (str(self.snapshot_directory(item)), *self.inspect_weights(item))
        return result

    async def remove_weights(self, model_id, revision):
        raise local_error('local_weights_changed')

    def check_merge_inputs(self, recipe: ModelRecipe, source: ModelRecipe) -> bool:
        snapshot = self.snapshot_directory(source)
        cached = sum(file.stat().st_size for file in snapshot.rglob('*') if file.is_file())
        missing = max(0, source['downloadBytes'] - cached)
        if self.acceleration(source) == 'missing':
            missing += source['optionalAdapter']['bytes']
        if local_hardware.disk_free_bytes(self.cache) < recipe['mergedBytes'] + missing + GIB:
            raise local_error('local_model_disk')
        return cached == source['downloadBytes'] and (snapshot / 'model_index.json').is_file()

    async def download(self, recipe: ModelRecipe, revision: str | None, on_progress: Progress, *,
                       log_id: str | None = None) -> tuple[str, str]:
        if revision not in (None, recipe['revision']):
            raise local_error('local_cuda_weights')
        target = self.snapshot_directory(recipe)
        if not await asyncio.to_thread(self.weights_complete, recipe):
            deployment_log = log_id or recipe['id']
            needs_merge = 'mergedAdapter' in recipe
            if needs_merge and (target.exists() or target.is_symlink()):
                raise local_error('local_cuda_weights')
            source = next(item for item in SOURCE_CATALOG['models'] if item['modelId'] == recipe['modelId'])

            def progress(event: ProgressEvent) -> None:
                if needs_merge and 'revision' in event:
                    event = {**event, 'revision': recipe['revision']}
                on_progress(event)

            if not needs_merge or not await asyncio.to_thread(self.check_merge_inputs, recipe, source):
                path, actual = await super().download(source, source['revision'], progress, log_id=deployment_log)
                if actual != source['revision'] or Path(path) != self.snapshot_directory(source).resolve():
                    raise local_error('local_cuda_weights')
            if needs_merge:
                if self.acceleration(source) == 'missing':
                    await self.download_adapter(source, on_progress, log_id=deployment_log)
                if local_hardware.disk_free_bytes(target.parent) < recipe['mergedBytes'] + GIB:
                    raise local_error('local_model_disk')
                await asyncio.to_thread(self.check_gpu_memory)
                on_progress(dict(phase='merging_adapter', artifact=recipe['modelId'],
                                 completed=0, total=recipe['mergedAdapter']['projectionCount']))
                with TemporaryDirectory(dir=target.parent) as staging:
                    output = Path(staging) / 'merged'
                    await self._run([self.python, '-I', '-B', MERGE_WORKER, '--model', source['id'],
                                     self.snapshot_directory(source), self.adapter_path(source), output],
                                    log_id=deployment_log, on_progress=on_progress)
                    if not (await asyncio.to_thread(self.inspect_weights, recipe, output))[1]:
                        raise local_error('local_cuda_weights')
                    if not target.exists() and not target.is_symlink():
                        output.rename(target)
            await asyncio.to_thread(self.verify_weights, recipe)
        on_progress(dict(phase='finalizing_download', revision=recipe['revision'], totalBytes=recipe['downloadBytes']))
        return str(target), recipe['revision']

    def check_gpu_memory(self, minimum=16):
        if not self.gpu:
            raise local_error('local_cuda_probe')
        try:
            free = int(subprocess.check_output(['nvidia-smi', '-i', self.gpu.uuid,
                       '--query-gpu=memory.free', '--format=csv,noheader,nounits'], timeout=10))
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise local_error('local_cuda_probe') from exc
        if free < minimum * 1024:
            raise local_error('local_cuda_memory')

    async def launch(self, recipe, snapshot):
        if snapshot != str(self.snapshot_directory(recipe)):
            raise local_error('local_cuda_weights')
        await asyncio.to_thread(self.verify_weights, recipe)
        if recipe['kind'] == 'audio':
            await asyncio.to_thread(self.check_gpu_memory, 8)
            return await super().launch(recipe, snapshot)
        adapter = recipe['mergedAdapter']
        await asyncio.to_thread(self.check_gpu_memory)
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        token = secrets.token_hex(32)
        env = self.environment()
        env.update(VLLM_API_KEY=token, HF_HUB_OFFLINE='1')
        args = [str(self.python), '-I', '-B', str(self.runtime / 'bin/vllm'), 'serve', snapshot,
                '--omni', '--host', '127.0.0.1', '--port', str(port), '--served-model-name', recipe['modelId'],
                '--deploy-config', str(self.sampling_config), '--dtype', 'bfloat16',
                '--max-num-seqs', '1', '--enforce-eager', '--diffusion-attention-backend', 'TORCH_SDPA',
                '--diffusion-offload-config', json.dumps(OFFLOAD)]
        return await self.spawn_worker(recipe, args, env, port, token,
                                       image_adapter={'id': adapter['id'], 'sampling': adapter['sampling']})
