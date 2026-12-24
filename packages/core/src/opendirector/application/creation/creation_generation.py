"""Unified jobs, fixed provider inputs and atomic result publication.

ProviderMedia reads immutable assets for the protocol adapters. Execution uses
GenerationRuntime; every business write publishes a creation commit.
"""
import asyncio
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from functools import cache, partial
from hashlib import sha256
import hmac
import logging
import re
import secrets
from uuid import uuid4, uuid5

from filelock import FileLock, Timeout

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.creation.creation_canvas import CreationCanvas, asset_ref, current_generation_inputs, visible_item_ids
from opendirector.application.library.voice_library import VoiceLibrary
from opendirector.application.providers.model_availability import ModelAvailability, generation_request
from opendirector.application.creation.generation_runtime import GenerationRuntime, SubmissionCancelled, retry_storage_lock
from opendirector.application.providers.harness_login import guard_harness_login
from opendirector.domain.creation.assets import AssetProvenance
from opendirector.domain.creation.canvas import TextCanvasItem, ImageCanvasItem, VideoCanvasItem, AudioCanvasItem
from opendirector.domain.creation.base import ObjectVersion
from opendirector.domain.creation.commands import CommandReceipt, command_fingerprint
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.generation import (
    resolve_h3_timeline_guide, DEFAULT_MUSIC_SECONDS, InputSnapshot, Job, ResultVersion, execution_spec,
    is_kling_draft, reference_music_seconds, validate_generation)
from opendirector.domain.creation.models import ModelConfigPublic, ModelSnapshot
from opendirector.domain.creation.harness_sources import (
    HARNESS_CAPABILITIES, HARNESS_CONFIG_KINDS, HARNESS_PROTOCOL, capability_fingerprint, harness_config_id, harness_runtime,
    pipeline_harness_source_changed,
)
from opendirector.domain.creation.project import ProjectSnapshot
from opendirector.domain.creation.plan_guides import GUIDE_MISMATCH, submission_matches
from opendirector.domain.creation.validation import ContractError
from opendirector.domain.generation import GenerationError, GenerationFailure
from opendirector.domain.media.image_presets import preset_prompt
from opendirector.domain.input_rules import input_rules
from opendirector.domain.providers.minimax_speech import is_minimax_speech
from opendirector.domain.providers import bailian, higgsfield, kling_models
from opendirector.domain.providers.runninghub_models import runninghub_parameters
from opendirector.domain.generation import GenerationFailure
from opendirector.domain.projects import ProjectError
from opendirector.domain.rule_facts import duration_matches
from opendirector.domain.providers.video_capabilities import H3_STANDARD_VIDEO_SECONDS
from opendirector.domain.media.video_output import apply_video_resolution
from opendirector.domain.voices import voice_library_capabilities
from opendirector.ports.gateway import gateway
from opendirector.integrations.http_settings import MODEL_JOB_CONTEXT
from opendirector.integrations.fasth3 import control_parameters, video_parameters
from opendirector.integrations.vllm_omni import FPS, video_frame_parameters
from opendirector.integrations.model_adapters import capabilities_of
from opendirector.integrations.providers import GenerationProviders, artifact_kind
from opendirector.integrations.reference_inputs import reference_content
from opendirector.media.filenames import with_extension

logger = logging.getLogger(__name__)
_INPUTS = ContextVar('creation_generation_inputs', default=None)
_HARNESS_REVERIFY = 'Harness 环境已变化，请在设置中重新验证。'
_HARNESS_EXPIRED = GenerationFailure(category='input', stage='submit',
    providerCode='harness_settings_changed', providerStatus='failed', message=_HARNESS_REVERIFY,
    suggestion='请在设置中重新验证 Harness，然后发起新的生成。')
# Connection facts a job freezes for a helper model; credentials stay in the model settings.
SNAPSHOT_KEYS = ('kind', 'modelId', 'url', 'protocol', 'connectionType')


def draft_connection(config):
    scope = f"{config['protocol']}:{config['id']}".encode()
    key = config['apiKey'].partition(':')[0] if config['protocol'] == 'higgsfield_open' else config['apiKey']
    return hmac.digest(key.encode(), scope, 'sha256').hex()


def draft_connection_matches(config, job):
    saved = job.adapterParameters.get('connectionId')
    return isinstance(saved, str) and saved.isascii() and hmac.compare_digest(saved, draft_connection(config))


def version(kind, obj):
    return ObjectVersion(objectType=kind, id=obj.id, revision=obj.revision)


def media_record(asset):
    meta = asset.metadata
    return dict(id=str(asset.id), name=asset.name, kind=asset.kind, type=meta.mimeType, size=meta.size,
        fingerprint=asset.fingerprint, width=meta.width, height=meta.height,
        durationMs=round(meta.durationSeconds * 1000) if meta.durationSeconds is not None else None,
        frameRate=meta.frameRate, hasAudio=meta.hasAudio, sampleRate=meta.sampleRate, channels=meta.channels,
        generationTaskId=str(asset.provenance.jobId) if asset.provenance.jobId else None)


class ProviderMedia:
    def __init__(self, runtime):
        self.runtime = runtime

    def asset(self, project_id, asset_id):
        stream, asset = self.runtime.assets.open_media(project_id, asset_id)
        with stream:
            metadata = media_record(asset)
            job = _INPUTS.get()
            if job and str(job.projectId) == str(project_id):
                frozen = next((r for r in job.inputSnapshot.references if str(r.asset.assetId) == str(asset_id)), None)
                if frozen and frozen.name:
                    metadata['name'] = frozen.name
            return stream.read(), metadata

    def generation_task(self, project_id, job_id):
        return self.runtime.task(self.runtime.get_job(project_id, job_id))

    def frozen_model(self, frozen):
        """Credentials for a helper model an accepted job froze, while its connection is unchanged."""
        config = self.runtime.configs.resolve(frozen['id'], frozen['kind'], require_running=True)
        if any(config.get(key) != frozen.get(key) for key in SNAPSHOT_KEYS):
            raise ProjectError('已接受任务的扒谱模型配置已变化，请新建尝试。', 409)
        return config


def new_seed():
    """A sampling seed for one job, drawn when it is accepted and kept with it.

    Without one, a self-hosted model can fall back to a fixed seed and return
    the same take whenever the same request is generated again.
    """
    return secrets.randbelow(2**31)


def transmitted_assets(references):
    """Keep the first transmitted binding for each asset, in request order."""
    assets = {}
    for reference in references:
        if reference.transmission != 'context_only':
            assets.setdefault(reference.asset.assetId, reference)
    return assets


def reject_source_subtitle(snapshot, spec):
    subtitle_id = spec.parameters.subtitleAssetId
    if subtitle_id is None:
        return
    if any(result.asset.assetId == subtitle_id and result.role == 'subtitle' and result.variant == 'source_srt'
           for result in snapshot.results):
        raise ContractError(
            'audio_subtitle_source',
            '生成的原文字幕不能作为配音字幕，请选择目标字幕或导入的字幕。',
            spec.id,
        )


class CreationGeneration(GenerationRuntime):
    def __init__(self, projects, configs, provider=None, *, availability=None):
        super().__init__()
        self.projects, self.configs = projects, configs
        self.live_phases = projects.execution.phases
        self.live_activity = projects.execution.activity
        self.local_engines = None
        self.assets = CreationAssets(projects)
        self.store = ProviderMedia(self)
        self.settings = gateway().settings(projects.local.repository)
        self.provider = provider or GenerationProviders(self.store)
        self.voices = VoiceLibrary(configs)
        self.availability = availability or ModelAvailability(configs)
        self.dispatch_cleanup: set[asyncio.Task] = set()

    def directory(self, project_id):
        return self.projects._published_manifest(project_id)[0]

    @staticmethod
    def _job_fingerprint(config):
        return sha256(f"{config['verificationFingerprint']}:{config['capabilityRevision']}".encode()).hexdigest()

    def pipeline_harness_proofs(self, active_harness, specs):
        sources = {harness_config_id(active_harness, kind) for kind in HARNESS_CAPABILITIES.get(active_harness, ())}
        if not sources or not any(str(spec.modelConfigId) in sources for spec in specs):
            return {}
        return {config['id']: self._job_fingerprint(config)
                for config in self.configs.verified_harness_configs(active_harness)}

    def _pipeline_cancelled(self, project_id, batch_id):
        pipelines = getattr(self, 'pipelines', None)
        return bool(batch_id and pipelines and pipelines.cancellation_requested(project_id, batch_id))

    def _check_job_before_dispatch(self, task):
        job = self.get_job(task['projectId'], task['id'])
        if (job is None or job.cancelRequested or job.status == 'cancelled'
                or self._pipeline_cancelled(job.projectId, job.batchId)):
            raise SubmissionCancelled('queued')

    async def _check_harness_dispatch(self, task, model):
        def dispatch_config():
            with self.projects._publication_lock(task['projectId']):
                self._check_job_before_dispatch(task)
                return self.configs.resolve(str(model.modelConfigId), model.kind)

        expected = model.harnessVerificationFingerprint
        try:
            if expected is None:
                raise ProjectError(_HARNESS_REVERIFY, 409)
            selected = {'model_id': model.harnessModelId} if model.harnessModelExplicit else {}
            environment = await asyncio.to_thread(
                gateway().harness_generation_environment, self.configs, harness_runtime(model.url), **selected)
            current = await retry_storage_lock(dispatch_config)
            observed = self._checked_harness_model(current, environment)
            if model.harnessModelExplicit:
                if model.harnessModelId != observed['harnessModelId']:
                    raise ProjectError('所选 Harness 模型不可用，请在助手中重新选择模型。', 409, code='harness_model_unavailable')
                observed['harnessModelExplicit'] = True
            if self._job_fingerprint(current) != expected:
                raise ProjectError(_HARNESS_REVERIFY, 409)
        except ProjectError as error:
            await retry_storage_lock(self._check_job_before_dispatch, task)
            if error.code == 'harness_catalog_timeout':
                raise GenerationError(GenerationFailure(category='temporary', stage='submit',
                    providerCode=error.code, providerStatus='failed', message=str(error),
                    suggestion='可以保留当前能力验证。')) from error
            if error.code == 'harness_model_unavailable':
                raise GenerationError(GenerationFailure(category='provider', stage='submit',
                    providerCode=error.code, providerStatus='failed', message=str(error),
                    suggestion='请选择可用的 Harness 模型后重试。'), 409) from error
            raise GenerationError(_HARNESS_EXPIRED, 409) from error
        return observed

    async def _produce(self, config, task, submitted, result_ready, cache):
        if task['protocol'] != HARNESS_PROTOCOL:
            return await super()._produce(config, task, submitted, result_ready, cache)
        assets = [{'id': ident} for ident in task['referenceIds']]
        prompt = await asyncio.to_thread(reference_content, self.store, task['projectId'],
            {'text': task['prompt'], 'content': task['promptContent'], 'assets': assets}, enforce_http_budget=False)
        parameters = task['parameters']
        model = _INPUTS.get().inputSnapshot.model
        observed = await self._check_harness_dispatch(task, model)

        def record_model(value):
            if value and len(value) <= 200 and value.strip() and value.isprintable():
                task['harnessExecutionModelId'] = value

        async def before_dispatch(*, reported_model=None):
            current = await self._check_harness_dispatch(task, model)
            record_model(reported_model)
            task['harnessDispatchAdmitted'] = True
            return current

        async with guard_harness_login(self.configs, harness_runtime(model.url)):
            result = await gateway().generate_with_harness(
                {**config, **observed}, prompt, thinking=parameters.get('thinking', 'auto'),
                max_tokens=parameters.get('max_tokens', 8192), before_dispatch=before_dispatch, on_model=record_model)
        return (result,)

    def get_job(self, project_id, job_id):
        return self.projects.generation_job(project_id, job_id)

    async def wait_for_job(self, project_id, job_id):
        worker = self.jobs.get(str(job_id))
        if worker is not None and worker.project_id == str(project_id):
            await asyncio.wait((worker.future,))
        return await retry_storage_lock(self.get_job, project_id, job_id)

    def task(self, job):
        spec, model = job.inputSnapshot.spec, job.inputSnapshot.model
        config = model.model_dump()
        # Project accepted jobs without revalidating the current speech catalog.
        profile = 'minimax-speech' if is_minimax_speech(config) else input_rules(config)['profile']
        assets = {a.id: a for a in self.projects.snapshot(job.projectId).assets}
        segment = spec.parameters.h3Segment if spec.kind == 'video' else None
        guide = resolve_h3_timeline_guide(spec, job.inputSnapshot.references)
        guide_inputs = {'h3Segment': True} if segment is not None else {}
        if guide is not None:
            guide_inputs['h3Guide'] = dict(assetId=str(guide.asset.assetId), frames=segment.sourceFrames)
        references = tuple(item for item in job.inputSnapshot.references
                           if guide is None or item.referenceId != guide.referenceId)
        reference_ids = [str(asset_id) for asset_id in transmitted_assets(references)]
        content = None
        binding_content = None
        if spec.promptContent is not None:
            content = []
            if model.protocol in {'kling_video', 'happywan_video'}:
                binding_content = []
            for part in spec.promptContent:
                if part.type == 'text':
                    content.append(dict(type='text', text=part.text))
                    if binding_content is not None:
                        binding_content.append(dict(type='text', text=part.text))
                else:
                    for ref in job.inputSnapshot.references:
                        if ref.referenceId == part.referenceId and ref.transmission != 'context_only':
                            asset = assets[ref.asset.assetId]
                            rendered = dict(type='reference', assetId=str(asset.id), name=ref.sourceTitle or ref.name or asset.name)
                            content.append(rendered)
                            if binding_content is not None:
                                binding_content.append({**rendered, 'referenceId': str(ref.referenceId), 'subjectRole': ref.subjectRole})
        prompt = spec.prompt
        if job.inputSnapshot.presetPrompt:
            prefix = job.inputSnapshot.presetPrompt
            prompt = f'{prefix}\n\n{prompt}' if prompt.strip() else prefix
            if content is not None:
                content.insert(0, dict(type='text', text=prefix + ('\n\n' if content else '')))
        adapter_content = {}
        if spec.kind == 'video' and spec.parameters.seedance:
            adapter_content['arkMedia'] = [item.model_dump() for item in spec.parameters.seedance.arkMedia]
        if job.runningHubSucceededAt:
            adapter_content['runningHubSucceededAt'] = job.runningHubSucceededAt.isoformat()
        if spec.kind == 'video' and spec.arkReferenceAssetIds:
            adapter_content['arkReferenceAssetIds'] = {str(key): value for key, value in spec.arkReferenceAssetIds.items()}
        if model.protocol in {'kling_video', 'happywan_video'}:
            prefix = 'kling' if model.protocol == 'kling_video' else 'happywan'
            adapter_content = {
                prefix + 'PromptContent': binding_content,
                prefix + 'References': [dict(assetId=str(r.asset.assetId), role=r.role, referenceId=str(r.referenceId),
                                             subjectRole=r.subjectRole) for r in job.inputSnapshot.references
                                        if r.transmission != 'context_only'],
            }
        return dict(schemaVersion=1, id=str(job.id), projectId=str(job.projectId), nodeId=str(job.originItemId or spec.id),
            kind=spec.kind, status=job.status, phase=job.phase, recovery=job.recovery, resumeAllowed=job.resumeAllowed,
            modelConfigId=str(model.modelConfigId), model=model.modelId, baseURL=model.url, protocol=model.protocol,
            title=spec.prompt[:80] or spec.kind, prompt=prompt, promptContent=content, referenceIds=reference_ids,
            referenceRoles=[{'assetId': str(r.asset.assetId), 'role': r.role} | ({'frameTimeMs': r.frameTimeMs} if r.frameTimeMs is not None else {})
                            for r in job.inputSnapshot.references if r.transmission != 'context_only'],
            referenceInputs={'profile': profile},
            videoMode=spec.parameters.videoMode if spec.kind == 'video' else 'first_frame', parameters=job.adapterParameters,
            externalTaskId=job.externalTaskId, providerRequestId=job.providerRequestId, assetId=str(job.asset.assetId) if job.asset else None,
            adopted=job.adopted, error=None, errorDetails=job.errorDetails.model_dump(mode='json') if job.errorDetails else None,
            inputSnapshot={'references': {str(r.asset.assetId): r.asset.fingerprint for r in job.inputSnapshot.references}},
            technicalCheck=job.technicalCheck.model_dump(mode='json') if job.technicalCheck else None, **adapter_content, **guide_inputs)

    def _parameters(self, spec, config, node, records):
        if spec.kind == 'image' and config['protocol'] == HARNESS_PROTOCOL:
            return {}
        params = {'text': {'thinking': 'auto', 'max_tokens': 8192},
            'image': {'size': '2K', 'response_format': 'url', 'output_format': 'png'},
            'video': {'duration': 5, 'ratio': 'adaptive', 'generate_audio': True},
            'audio': {'speaker': 'zh_female_vv_uranus_bigtts', 'audio_params': {'format': 'mp3', 'sample_rate': 24000}}}[spec.kind]
        intent = spec.parameters.model_dump(exclude_none=True)
        if config['protocol'] == 'openrouter':
            from opendirector.domain.providers import openrouter
            if spec.kind == 'image':
                return openrouter.image_parameters(config, intent)
            if spec.kind == 'video':
                return openrouter.video_parameters(config, intent)
        if spec.kind == 'video' and config['protocol'] in {'opendev_magi', 'sandai_magi'}:
            from opendirector.domain.providers import opendev_magi
            params = opendev_magi.parameters(config, intent)
            if config['protocol'] == opendev_magi.SAND_PROTOCOL:
                frames = opendev_magi.sand_frames(node['videoMode'], [
                    (r['assetId'], records[r['assetId']]['kind'], r['role']) for r in node['referenceRoles']
                ], params['referenceMediaUrls'])
                params['sandApi'] = 'ark'
                if frames:
                    params['arkFrames'] = frames
            return params
        if spec.kind == 'video' and config['protocol'] == 'higgsfield_open':
            has_images = any(records[key]['kind'] == 'image' for key in node['referenceIds'])
            params = higgsfield.parameters(config, intent, node['videoMode'], has_images)
            if params.get('draft'):
                params['connectionId'] = draft_connection(config)
            return params
        if spec.kind == 'video' and config['protocol'] == 'bigmodel_video':
            from opendirector.domain.providers.bigmodel_video import cogvideo_parameters
            return {**cogvideo_parameters(config, intent), 'watermark': not self.settings.get()['removeWatermark']}
        if spec.kind == 'video' and config['protocol'] == 'happywan_video':
            from opendirector.domain.providers.happywan import parameters
            return parameters(config, intent, watermark=not self.settings.get()['removeWatermark'])
        if spec.kind == 'video' and config['protocol'] == 'runninghub':
            has_images = any(records[key]['kind'] == 'image' for key in node['referenceIds'])
            return {**runninghub_parameters(config, intent, has_images),
                    'watermark': not self.settings.get()['removeWatermark'], 'connectionId': draft_connection(config)}
        if spec.kind == 'video' and config['protocol'] == 'kling_video':
            params = kling_models.kling_parameters(config, intent, any(records[key]['kind'] == 'image' for key in node['referenceIds']))
            if params['resolution'] == '480P':
                params['connectionId'] = draft_connection(config)
            return params
        if spec.kind == 'text':
            params.update(thinking=intent['thinking'], max_tokens=intent['maxTokens'])
        if spec.kind == 'image':
            from opendirector.domain.media.image_output import resolve_image_output
            params['size'] = resolve_image_output(config, input_rules(config), intent)
            if config['protocol'] == 'comfyui':
                from opendirector.integrations.comfyui import moss_sampling
                params = dict(size=params['size'], seed=new_seed(), **moss_sampling(config))
            if input_rules(config)['profile'] == 'vllm-omni-moss-image':
                if adapter := config.get('imageAdapter'):
                    params.update(adapter['sampling'], imageAdapterId=adapter['id'])
                elif config['modelId'] == 'moss-image-sft-8step':
                    params.update(num_inference_steps=8, guidance_scale=1.0, flow_shift=5.0)
                else:
                    params.update(num_inference_steps=50, guidance_scale=3.0, flow_shift=5.0)
            if input_rules(config)['profile'] == 'openai-gpt-image' and spec.parameters.quality != 'auto':
                params['quality'] = spec.parameters.quality
            if (input_rules(config)['profile'] == 'vllm-omni-image'
                    and not any(records[key]['kind'] == 'image' for key in node['referenceIds'])):
                from opendirector.integrations.vllm_omni_image import SAMPLING
                params.update(SAMPLING)
        if spec.kind == 'audio' and intent['creationType'] == 'music':
            # The adapter snapshot fixes what is sent: style (prompt), lyrics, length cap
            # and seed. MiniMax Music 3 uses seed 0 when none is sent, so every job
            # would otherwise return the same song for the same request.
            params = {'creation_type': 'music', 'lyrics': intent.get('lyrics', ''),
                      'duration': intent.get('durationSeconds') or DEFAULT_MUSIC_SECONDS, 'seed': new_seed()}
            if node['referenceIds']:
                # The reference recording is transcribed into a score first, by
                # the transcription model chosen now, not one configured later.
                score = self._score_model()
                params.update(score_mode=intent.get('scoreMode', 'melody'),
                              score_model={'id': score['id'], **{key: score.get(key) for key in SNAPSHOT_KEYS}})
                recording = next(records[asset_id] for asset_id in node['referenceIds'] if records[asset_id]['kind'] == 'audio')
                if intent.get('durationFromReference', True) and recording['durationMs']:
                    params['duration'] = reference_music_seconds(recording['durationMs'] / 1000)
        elif spec.kind == 'audio' and input_rules(config)['profile'] == 'seed-audio':
            params = {'taskType': intent.get('taskType', 'text2audio'),
                      'output_format': intent.get('outputFormat', 'mp3')}
            for key, name in (('speech_rate', 'speechRate'), ('loudness_rate', 'loudnessRate'),
                              ('pitch_rate', 'pitchRate')):
                if intent.get(name):
                    params[key] = intent[name]
            if intent.get('sampleRate'):
                params['sample_rate'] = intent['sampleRate']
            if intent.get('targetLanguage'):
                params['target_language'] = intent['targetLanguage']
            if intent.get('sourceLanguage'):
                params['source_language'] = intent['sourceLanguage']
            if intent.get('subtitleAssetId'):
                params['subtitleAssetId'] = str(intent['subtitleAssetId'])
            if intent.get('generateSubtitles') is False:
                params['generate_subtitles'] = False
            if intent.get('videoUrl'):
                params['video_url'] = intent['videoUrl']
            if intent.get('voice'):
                params['voice'] = intent['voice']
            if intent.get('outputVideo'):
                params['output_video'] = True
        elif spec.kind == 'audio' and input_rules(config)['profile'] == 'bailian-speech':
            params = dict(voice=intent.get('voice') or bailian.DEFAULT_VOICE)
        elif spec.kind == 'audio' and intent.get('voice'):
            params['voice' if config['protocol'] == 'openai' else 'speaker'] = intent['voice']
        if spec.kind == 'video':
            rules = input_rules(config)
            if config['protocol'] == 'volcengine':
                params['generate_audio'] = intent['generateAudio']
            else:
                params.pop('generate_audio', None)
            seconds = intent.get('durationSeconds')
            control = rules['profile'] == 'fasth3-omni' and node.get('videoMode') == 'control'
            if control:
                params = control_parameters(node, records, resolution=str(intent.get('resolution', 'auto')).upper())
                params['seed'] = spec.parameters.seed if spec.parameters.seed is not None else new_seed()
                seconds = None  # The control video sets the length.
            elif rules['profile'] == 'fasth3-omni':
                maximum = H3_STANDARD_VIDEO_SECONDS[1]
                if config.get('videoAdapter') == 'fasth3':
                    outputs = rules['videoCapabilities']['outputs']
                    maximum = max(maximum, max(max(output['durations']) for output in outputs))
                params = video_parameters(node, records, duration_seconds=seconds, max_duration=maximum)
                if config.get('videoAdapter') == 'fasth3_dual' and node.get('videoMode') == 'first_frame':
                    params['num_inference_steps'] = 20
                params['seed'] = spec.parameters.seed if spec.parameters.seed is not None else new_seed()
                if spec.parameters.h3Segment is None:
                    params.pop('num_frames', None)
            elif rules['profile'] == 'standard-video':
                params = {}
            if seconds is None and config.get('videoCapabilities') and not control:
                seconds = rules['videoCapabilities']['defaultDuration']
            if seconds is not None:
                params['duration'] = seconds
            if intent.get('aspectRatio'):
                params['ratio'] = intent['aspectRatio']
            if rules['profile'] == 'seedance-2.5' and node.get('videoMode') == 'first_frame':
                # 2.5 rejects an explicit ratio on first/last frames: the keyframe
                # image decides the output ratio, so the request must say adaptive.
                params['ratio'] = 'adaptive'
            if rules['profile'] == 'seedance-2.6':
                options = spec.parameters.seedance
                params.update(output_format=spec.parameters.outputFormat or 'mp4',
                              return_last_frame=spec.parameters.returnLastFrame)
                if spec.parameters.autoDuration:
                    params['duration'] = -1
                if node['videoMode'] == 'first_frame' and any(records[key]['kind'] == 'image' for key in node['referenceIds']):
                    params['ratio'] = 'adaptive'
                if options:
                    if options.arkMedia and node['videoMode'] == 'first_frame':
                        params['ratio'] = 'adaptive'
                    if options.priority:
                        params['priority'] = options.priority
                    if options.taskType != 'auto':
                        params['omni_reference_task_type'] = options.taskType
                    if options.taskType in {'edit', 'extend'}:
                        params['ratio'] = 'adaptive'
                    if options.taskType == 'edit':
                        params['duration'] = -1
                    if options.webSearch:
                        params['tools'] = [{'type': 'web_search'}]
                    params['execution_expires_after'] = options.expiresAfter
            output = dict(intent)
            if output.get('resolution') == 'auto' and output.get('aspectRatio') and rules['profile'] in {'standard-video', 'fasth3-omni', 'vllm-omni-h3'}:
                if node.get('videoMode') == 'continuation':
                    raise ProjectError('接续沿用上一段视频的画幅，请将比例设为自动。', 422)
                caps = rules.get('videoCapabilities') or {}
                choices = [item for item in caps.get('outputs', []) if seconds is None or duration_matches(seconds, item['durations'], rules.get('fractionalDuration', False))]
                if not choices:
                    raise ProjectError('指定视频比例前，请在模型接入中配置输出规格。', 422)
                preferred = next((item for item in choices if item['resolution'] == caps.get('defaultResolution')), choices[0])
                output['resolution'] = preferred['resolution']
            if control:
                pass  # Size and frames already follow the control video.
            elif config['protocol'] == 'minimax_video_v2':
                params['resolution'] = (intent.get('resolution') if intent.get('resolution') != 'auto' else None) or rules['videoCapabilities']['defaultResolution']
                has_frames = node['videoMode'] == 'first_frame' and any(records[key]['kind'] == 'image' for key in node['referenceIds'])
                if has_frames:
                    params['ratio'] = 'adaptive'
                elif params['ratio'] == 'adaptive' and not any(records[key]['kind'] in {'image', 'video', 'audio'} for key in node['referenceIds']):
                    params['ratio'] = '16:9'
            else:
                apply_video_resolution(params, node, records, config, output)
            if rules['profile'] in {'vllm-omni-h3', 'fasth3-omni'} and 'duration' in params:
                segment_frames = params.get('num_frames') if rules['profile'] == 'fasth3-omni' and spec.parameters.h3Segment is not None else None
                params.update(video_frame_parameters(params['duration'], params.get('fps', FPS), segment_frames))
        if spec.kind in {'image', 'video'} and config['protocol'] == 'volcengine':
            params['watermark'] = not self.settings.get()['removeWatermark']
        if spec.kind == 'image' and input_rules(config)['profile'] == 'moss-image':
            params.update(prompt_enhance=False, watermark=not self.settings.get()['removeWatermark'])
        if spec.kind == 'image' and input_rules(config)['profile'] == 'bigmodel-glm-image':
            params = dict(size=params['size'], watermark_enabled=not self.settings.get()['removeWatermark'])
        if spec.kind == 'audio' and input_rules(config)['profile'] == 'moss-speech':
            params = dict(voice=intent['voice'], response_format='mp3', delivery_method='url', stream=False)
        if spec.kind == 'audio' and input_rules(config)['profile'] == 'minimax-speech':
            params = dict(voice=intent['voice'], format='mp3', output_format='url', stream=False)
        if spec.kind == 'audio' and input_rules(config)['profile'] == 'zhipu-speech':
            params = dict(voice=intent['voice'], response_format='wav', stream=False,
                          watermark_enabled=not self.settings.get()['removeWatermark'])
        return params

    @staticmethod
    def _execution(kind, parameters, config, resolved=()):
        if kind == 'text':
            return dict(kind=kind, thinking=parameters['thinking'], maxTokens=parameters['max_tokens'],
                        **({'lengthMode': 'prompt_target'} if config['protocol'] == HARNESS_PROTOCOL else {}))
        if kind == 'image':
            if config['protocol'] == HARNESS_PROTOCOL:
                return dict(kind=kind, size='auto', outputFormat='auto')
            profile = input_rules(config)['profile']
            return dict(kind=kind, size=parameters['size'],
                quality=parameters.get('quality', 'auto'),
                responseFormat='b64_json' if profile in {'vllm-omni-image', 'vllm-omni-qwen-image'} else 'url' if config['protocol'] == 'volcengine' or profile in {'moss-image', 'minimax-h3-image', 'bigmodel-glm-image', 'openrouter-image', 'bailian-image'} else None,
                outputFormat='png', watermark=parameters.get('watermark_enabled', parameters.get('watermark')),
                numInferenceSteps=parameters.get('num_inference_steps'), guidanceScale=parameters.get('guidance_scale'))
        if kind == 'audio' and parameters.get('creation_type') == 'music':
            return dict(kind=kind, creationType='music', format='mp3', maxDurationSeconds=parameters['duration'],
                        scoreMode=parameters.get('score_mode'), seed=parameters.get('seed'))
        if kind == 'audio' and input_rules(config)['profile'] == 'seed-audio':
            connected_video = any(
                reference.asset.kind == 'video' and reference.transmission != 'context_only'
                for reference in resolved)
            return dict(kind=kind, taskType=parameters['taskType'],
                        outputKind='video' if parameters['taskType'] == 'dubbing' or parameters.get('output_video') else None,
                        outputVideo=bool(parameters.get('output_video')), voice=parameters.get('voice'),
                        format=parameters.get('output_format', 'mp3'), sampleRate=parameters.get('sample_rate'),
                        speechRate=parameters.get('speech_rate'), loudnessRate=parameters.get('loudness_rate'),
                        pitchRate=parameters.get('pitch_rate'),
                        targetLanguage=parameters.get('target_language'),
                        sourceLanguage=parameters.get('source_language'),
                        videoUrl=None if connected_video else parameters.get('video_url'),
                        subtitleAssetId=parameters.get('subtitleAssetId'),
                        generateSubtitles=parameters.get('generate_subtitles', True))
        if kind == 'audio':
            if input_rules(config)['profile'] == 'bailian-speech':
                return dict(kind=kind, voice=parameters['voice'], format='wav', sampleRate=24000)
            if input_rules(config)['profile'] in {'moss-speech', 'minimax-speech'}:
                return dict(kind=kind, voice=parameters['voice'], format='mp3')
            if input_rules(config)['profile'] == 'zhipu-speech':
                return dict(kind=kind, voice=parameters['voice'], format='wav', sampleRate=24000)
            return dict(kind=kind, voice=parameters.get('voice') or ('default' if config['connectionType'] == 'self_hosted' else 'alloy') if config['protocol'] == 'openai' else None,
                speaker=parameters.get('speaker') if config['protocol'] != 'openai' else None,
                format='mp3', sampleRate=24000 if config['protocol'] != 'openai' else None)
        if config['protocol'] == 'happywan_video':
            return dict(kind=kind, durationSeconds=None if parameters['duration'] == -1 else parameters['duration'],
                        resolution=parameters['resolution'], watermark=parameters['watermark'],
                        generateAudio=parameters['audio'])
        if parameters.get('duration') == -1:
            parameters = {k: v for k, v in parameters.items() if k != 'duration'}
        mapping = {'durationSeconds': 'duration', 'size': 'size', 'resolution': 'resolution', 'fps': 'fps',
            'numFrames': 'num_frames', 'numInferenceSteps': 'num_inference_steps', 'guidanceScale': 'guidance_scale',
            'seed': 'seed', 'watermark': 'watermark', 'generateAudio': 'generate_audio'}
        return dict(kind=kind, **{key: parameters[source] for key, source in mapping.items() if source in parameters})

    def _score_model(self):
        """The first configured transcription model, in settings order."""
        config = next((item for item in self.configs.list() if 'audio.score' in capabilities_of(item)), None)
        if config is None:
            raise ProjectError('参照音乐需要先把参照扒成乐谱，请在“模型接入”中添加扒谱模型（vLLM-Omni 扒谱接口）。', 409)
        return config

    @classmethod
    def prepare_harness_model(cls, config, read_environment, model_id=None):
        if config['protocol'] != HARNESS_PROTOCOL:
            return None
        explicit = bool(model_id and model_id != 'default')
        selection = {'model_id': model_id} if explicit else {}
        model = cls._checked_harness_model(config, read_environment(harness_runtime(config['url']), **selection))
        model['harnessModelExplicit'] = explicit
        return model

    @classmethod
    def with_harness_inputs(cls, config, read_environment):
        model = cls.prepare_harness_model(config, read_environment)
        return {**config, **model} if model is not None else config

    @staticmethod
    def _checked_harness_model(config, environment):
        fingerprint = capability_fingerprint(environment, config['kind'])
        if not config.get('capabilityRevision') or config.get('verificationFingerprint') != fingerprint:
            raise ProjectError(_HARNESS_REVERIFY, 409, code='harness_settings_changed')
        return {'id': config['id'], 'harnessModelId': environment['harnessModelId'],
                'inputModalities': environment['inputModalities'], 'verificationFingerprint': fingerprint,
                'capabilityRevision': config['capabilityRevision']}

    def _dispatch_path(self, project_id, job_id, suffix):
        folder = gateway().directory(gateway().child(self.projects.state_dir, 'creation-job-locks'))
        folder.mkdir(exist_ok=True)
        return gateway().child(folder, f'{project_id}-{job_id}.{suffix}')

    def _dispatch_claim(self, project_id, job_id):
        # A durable job can be discovered by more than one API process. OS locks
        # prevent both workers from treating the same queued checkpoint as a
        # fresh paid submission; process death releases the claim automatically.
        return FileLock(self._dispatch_path(project_id, job_id, 'lock'), timeout=0, thread_local=False)

    def _reserve_first_dispatch(self, project_id, job_id):
        lock = FileLock(self._dispatch_path(project_id, job_id, 'dispatch-reserve.lock'),
                        timeout=0, thread_local=False)
        try:
            lock.acquire()
        except Timeout:
            return None
        try:
            marker = self._dispatch_path(project_id, job_id, 'dispatch-pending')
            if not self._undispatched(self.get_job(project_id, job_id)):
                lock.release()
                return None
            fresh = not marker.exists()
            if fresh:
                gateway().write_json(marker, {'version': 1})
            return lock, marker, fresh
        except BaseException:
            lock.release()
            raise

    async def _settle_first_dispatch(self, project_id, job_id, worker, lock, marker):
        try:
            await asyncio.wait((worker.future,))
            latest = await retry_storage_lock(self.get_job, project_id, job_id)
            if not self._undispatched(latest):
                await retry_storage_lock(marker.unlink, missing_ok=True)
        except Exception as error:
            logger.warning('generation.dispatch_marker_cleanup_failed project_id=%s job_id=%s error_type=%s',
                           project_id, job_id, type(error).__name__)
        finally:
            lock.release()

    def _dispatch_requires_explicit_recovery(self, job):
        failure = job.errorDetails
        if job.status == 'interrupted' and job.phase == 'queued' and failure is not None:
            if failure.category == 'local' and failure.stage == 'prepare':
                return True
        return self._dispatch_path(job.projectId, job.id, 'dispatch-pending').exists()

    async def _run(self, task, pinned, config, mode='submit'):
        claim = self._dispatch_claim(task['projectId'], task['id'])
        try:
            claim.acquire()
        except Timeout:
            return
        token = None
        try:
            latest = await retry_storage_lock(self.get_job, task['projectId'], task['id'])
            if latest is None or latest.status == 'succeeded':
                return
            requested_mode = mode
            task = await retry_storage_lock(self.task, latest)
            mode = await retry_storage_lock(self.recovery, task, pinned)
            if mode == 'submit':
                if requested_mode == 'submit-queued':
                    if not self._undispatched(latest):
                        return
                elif requested_mode != 'submit-explicit':
                    if requested_mode != 'submit' or await retry_storage_lock(self._dispatch_requires_explicit_recovery, latest):
                        return
            if requested_mode == 'download' and mode == 'remote':
                fallback = await self._openrouter_signed_download(task, latest, pinned, mode)
                if fallback is None:
                    return
                mode = 'download'
                config = {**fallback, 'proxyMode': latest.inputSnapshot.model.proxyMode}
            if mode not in {'submit', 'remote', 'download', 'local'} or latest.cancelRequested and (latest.remoteCancellation == 'confirmed' or mode == 'submit'):
                return
            if mode in {'submit', 'remote'} and config is None:
                config = self.configs.resolve(task['modelConfigId'], 'agent' if task['kind'] == 'text' else task['kind'], require_running=True)
            if config is None:
                config = {**latest.inputSnapshot.model.model_dump(mode='json'), 'apiKey': '', 'authMode': 'none'}
            token = _INPUTS.set(latest)
            await super()._run(task, pinned, config, mode)
        finally:
            if token is not None:
                _INPUTS.reset(token)
            claim.release()

    def _validate_spec_submission(
        self,
        snapshot: ProjectSnapshot,
        spec,
        *,
        records: dict,
        job_id,
        origin_item_id=None,
        previous_job_id=None,
        agent_origin=None,
        adoption_policy: str = 'if_current',
        adoption_result_id=None,
        adoption_material=None,
        batch_id=None,
        show_additional_result: bool = False,
        prechecked_voice=None,
        capability_identity=None,
        capability_failure=None,
        harness_model=None,
        check_availability: bool = True,
        wrap_provider_validate: bool = False,
        resolved_inputs=None,
    ):
        if resolved_inputs is None:
            config = self.configs.resolve(str(spec.modelConfigId), 'agent' if spec.kind == 'text' else spec.kind, require_running=True)
            if harness_model is not None and (config['id'] != harness_model['id']
                    or config.get('capabilityRevision') != harness_model['capabilityRevision']
                    or config.get('verificationFingerprint') != harness_model['verificationFingerprint']):
                raise ContractError('revision_conflict', '生成来源已变化，请重新提交。', spec.id)
            if config['protocol'] == HARNESS_PROTOCOL and capability_failure is not None:
                raise ContractError.from_error(capability_failure, spec.id) from capability_failure
            if harness_model is not None:
                config = {**config, **harness_model}
            elif config['protocol'] == HARNESS_PROTOCOL:
                raise ContractError('revision_conflict', '生成来源已变化，请重新提交。', spec.id)
            public = ModelConfigPublic.from_service(config, self.availability.effective_input_rules(config))
            effective_spec, resolved = current_generation_inputs(snapshot, spec, public.inputRules)
            effective_spec = execution_spec(effective_spec, resolved, public.inputRules)
        else:
            config, public, effective_spec, resolved = resolved_inputs
        if not submission_matches(snapshot, effective_spec, resolved, origin_item_id):
            raise ContractError('reference_invalid', GUIDE_MISMATCH, origin_item_id or spec.id)
        try:
            validate_generation(effective_spec, public, resolved, submitting=True)
            if effective_spec.kind == 'audio':
                reject_source_subtitle(snapshot, effective_spec)
            if effective_spec.kind == 'audio' and effective_spec.parameters.creationType == 'audio':
                if prechecked_voice is not None:
                    old_spec, voice_spec, voice_config, voice_failure = prechecked_voice
                    if old_spec != voice_spec or config != voice_config:
                        raise ContractError('revision_conflict', '音色验证期间生成配置或模型服务已变化，请重新提交。', effective_spec.id)
                    if voice_failure is not None:
                        raise voice_failure
                else:
                    self.voices.validate_selection(config, effective_spec.parameters.voice, effective_spec.parameters.voiceSelection)
            if capability_failure is not None:
                raise capability_failure
            if check_availability:
                self.availability.require(config, generation_request(config, effective_spec, resolved), capability_identity)
        except (ValueError, ProjectError) as error:
            raise ContractError.from_error(error, effective_spec.id, model_protocol=public.protocol) from error
        for reference in resolved:
            if reference.transmission != 'context_only':
                self.assets.reference_available(snapshot.project.id, reference.asset.assetId)
        try:
            self.provider.validate(effective_spec.kind, config)
        except ProjectError as error:
            if wrap_provider_validate:
                raise ContractError.from_error(error, effective_spec.id) from error
            raise
        preset = preset_prompt(
            effective_spec.parameters.preset, effective_spec.parameters.faceEmphasis,
            tuple(reference.sourceTitle or reference.name for reference in transmitted_assets(resolved).values()
                  if reference.asset.kind == 'image'),
        ) if effective_spec.kind == 'image' else None
        input_snapshot = InputSnapshot(
            spec=effective_spec.model_copy(update={'purpose': 'generation', 'currentResultId': None}),
            model=ModelSnapshot(
                modelConfigId=public.id,
                **(self.local_engines.job_metadata(config) if self.local_engines else {}),
                inputRules=public.inputRules,
                **({'harnessModelId': config['harnessModelId'], 'inputModalities': config['inputModalities'],
                    'harnessModelExplicit': config.get('harnessModelExplicit', False),
                    'harnessVerificationFingerprint': self._job_fingerprint(config)}
                   if config['protocol'] == HARNESS_PROTOCOL else {}),
                **{k: getattr(public, k) for k in ('kind', 'modelId', 'url', 'protocol', 'connectionType', 'proxyMode', 'videoAdapter')},
            ),
            references=resolved,
            presetPrompt=preset,
        )
        stub = Job(
            id=job_id,
            projectId=snapshot.project.id,
            inputSnapshot=input_snapshot,
            createdAt=datetime.now(timezone.utc),
            inputFingerprint=input_snapshot.fingerprint(),
            execution={'kind': effective_spec.kind, **({'size': '2K'} if effective_spec.kind == 'image' else {'format': 'mp3', 'sampleRate': 24000} if effective_spec.kind == 'audio' else {})},
            originItemId=origin_item_id,
            previousJobId=previous_job_id,
            **({'agentRunId': agent_origin[0], 'agentCallId': agent_origin[1]} if agent_origin else {}),
            adoptionPolicy=adoption_policy,
            adoptionResultId=adoption_result_id,
            adoptionMaterial=adoption_material,
            batchId=batch_id,
            showAdditionalResult=show_additional_result,
        )
        task = self.task(stub)
        try:
            if config['protocol'] != HARNESS_PROTOCOL and hasattr(self.provider, 'prepare_inputs'):
                if config['protocol'] == 'sandai_magi':
                    task['parameters'] = {'referenceMediaUrls': [
                        link.model_dump() for link in effective_spec.parameters.referenceMediaUrls]}
                self.provider.prepare_inputs(str(snapshot.project.id), task, config)
            parameters = self._parameters(effective_spec, config, task, records)
            request_with_params = generation_request(config, effective_spec, resolved, parameters=parameters)
            if check_availability:
                self.availability.require(config, request_with_params, capability_identity)
        except ProjectError as error:
            raise ContractError.from_error(error, effective_spec.id) from error
        return config, public, effective_spec, resolved, stub, parameters, request_with_params

    def precheck(self, snapshot: ProjectSnapshot, spec_ids: tuple, *, active_harness=None, harness_model=None) -> dict:
        specs_by_id = {spec.id: spec for spec in snapshot.generationSpecs}
        for spec_id in spec_ids:
            if spec_id not in specs_by_id:
                raise ContractError('missing_object', '业务对象不存在。', spec_id)
        assets_by_id = {asset.id: asset for asset in snapshot.assets}
        records = {str(asset.id): media_record(asset) for asset in snapshot.assets}
        presentation = snapshot.model_dump(mode='json')
        selection = {'model_id': harness_model} if harness_model and harness_model != 'default' else {}
        read_environment = cache(partial(gateway().harness_generation_environment, self.configs, **selection))

        items = []
        by_kind: dict[str, int] = {}
        by_connection: dict[str, int] = {}
        by_protocol: dict[str, int] = {}
        estimated_video_seconds = 0.0
        estimated_audio_seconds = 0.0
        total_reference_bytes = 0
        unchecked_total = 0

        for spec_id in spec_ids:
            spec = specs_by_id[spec_id]
            by_kind[spec.kind] = by_kind.get(spec.kind, 0) + 1
            issues: list[dict] = []
            unchecked: list[dict] = []

            owners = [
                item for item in snapshot.canvasItems
                if (item.binding.role == 'generation' and item.binding.objectRef.id == spec.id)
                or (item.binding.role == 'empty' and item.binding.draftSpec and item.binding.draftSpec.id == spec.id)
            ]
            for owner in owners:
                try:
                    CreationCanvas._editable(presentation, owner.id)
                except ContractError as error:
                    issue = error.issue.model_dump(mode='json')
                    issue['objectId'] = issue.get('objectId') or str(owner.id)
                    issues.append(issue)

            active_for_spec = sum(
                job.inputSnapshot.spec.id == spec.id and job.status in {'queued', 'running'}
                for job in snapshot.jobs
            )
            if active_for_spec >= 8:
                issues.append({
                    'code': 'revision_conflict',
                    'message': '该配置的排队任务已达上限，请等待或取消原任务。',
                    'objectId': str(spec.id),
                })

            config = None
            rules_dict = None
            public = None
            resolved = ()
            effective_spec = spec
            parameters = None
            request_with_params = None
            inputs_ready = False

            if spec.modelConfigId is None:
                issues.append({'code': 'invalid_input', 'message': '请选择生成模型。', 'objectId': str(spec.id)})
            else:
                try:
                    config = self.configs.resolve(
                        str(spec.modelConfigId), 'agent' if spec.kind == 'text' else spec.kind,
                        require_running=True, active_harness=active_harness)
                    config = self.with_harness_inputs(config, read_environment)
                    rules_dict = self.availability.effective_input_rules(config)
                    public = ModelConfigPublic.from_service(config, rules_dict)
                    by_connection[public.connectionType] = by_connection.get(public.connectionType, 0) + 1
                    by_protocol[public.protocol] = by_protocol.get(public.protocol, 0) + 1
                    promoted = spec.model_copy(update={'purpose': 'generation'}) if spec.purpose == 'draft' else spec
                    projected, resolved = current_generation_inputs(snapshot, promoted, public.inputRules)
                    effective_spec = execution_spec(projected, resolved, public.inputRules)
                    inputs_ready = True
                except (ContractError, ProjectError, ValueError) as error:
                    converted = ContractError.from_error(error, spec.id).issue.model_dump(mode='json')
                    converted['objectId'] = converted.get('objectId') or str(spec.id)
                    issues.append(converted)

            if inputs_ready:
                try:
                    _, _, effective_spec, resolved, _, parameters, request_with_params = self._validate_spec_submission(
                        snapshot,
                        effective_spec,
                        records=records,
                        job_id=uuid5(spec.id, 'precheck'),
                        origin_item_id=owners[0].id if owners else None,
                        prechecked_voice=None,
                        capability_identity=None,
                        capability_failure=None,
                        check_availability=True,
                        wrap_provider_validate=True,
                        resolved_inputs=(config, public, effective_spec, resolved),
                    )
                except (ContractError, ProjectError, ValueError) as error:
                    converted = ContractError.from_error(error, spec.id).issue.model_dump(mode='json')
                    converted['objectId'] = converted.get('objectId') or str(spec.id)
                    issues.append(converted)

            if config is not None and public is not None:
                availability_req = request_with_params or generation_request(config, effective_spec, resolved)
                if availability_req is not None:
                    decision = self.availability.decision(config, availability_req)
                    if decision['status'] == 'unknown':
                        unchecked.append({
                            'check': 'model_availability',
                            'reasonCode': decision['reasonCode'],
                        })
                if (effective_spec.kind == 'audio'
                        and effective_spec.parameters.creationType == 'audio'
                        and voice_library_capabilities(config) is None
                        and effective_spec.parameters.voice):
                    unchecked.append({
                        'check': 'voice_selection',
                        'reasonCode': 'voice_library_unsupported',
                    })

            ref_bytes = 0
            ref_count = 0
            for ref in resolved:
                if ref.transmission == 'context_only':
                    continue
                ref_count += 1
                asset = assets_by_id.get(ref.asset.assetId)
                if asset is not None:
                    ref_bytes += asset.metadata.size
            total_reference_bytes += ref_bytes

            duration_estimate = None
            if parameters is not None and parameters.get('duration') is not None:
                duration_estimate = float(parameters['duration'])
            elif effective_spec.kind == 'video':
                default_dur = (
                    rules_dict['videoCapabilities']['defaultDuration']
                    if rules_dict and (rules_dict.get('videoCapabilities') or {}).get('defaultDuration') is not None
                    else 5.0
                )
                duration_estimate = float(effective_spec.parameters.durationSeconds or default_dur)
            elif effective_spec.kind == 'audio' and effective_spec.parameters.creationType == 'music':
                duration_estimate = float(effective_spec.parameters.durationSeconds or DEFAULT_MUSIC_SECONDS)

            if duration_estimate is not None:
                if effective_spec.kind == 'video':
                    estimated_video_seconds += duration_estimate
                elif effective_spec.kind == 'audio':
                    estimated_audio_seconds += duration_estimate
            unchecked_total += len(unchecked)

            items.append({
                'specId': str(spec.id),
                'specRevision': spec.revision,
                'originItemId': str(owners[0].id) if owners else None,
                'kind': spec.kind,
                'ready': not issues,
                'modelConfigId': str(spec.modelConfigId) if spec.modelConfigId else None,
                'modelId': public.modelId if public else None,
                'protocol': public.protocol if public else None,
                'connectionType': public.connectionType if public else None,
                'videoMode': effective_spec.parameters.videoMode if effective_spec.kind == 'video' else None,
                'creationType': effective_spec.parameters.creationType if effective_spec.kind == 'audio' else None,
                'estimatedDurationSeconds': duration_estimate,
                'referenceCount': ref_count,
                'referenceBytes': ref_bytes,
                'activeJobs': active_for_spec,
                'uncheckedRequirements': unchecked,
                'issues': issues,
            })

        ready_count = sum(1 for entry in items if entry['ready'])
        return {
            'totalSpecs': len(items),
            'readySpecs': ready_count,
            'blockedSpecs': len(items) - ready_count,
            'allReady': ready_count == len(items),
            'byKind': by_kind,
            'byConnectionType': by_connection,
            'byProtocol': by_protocol,
            'serviceTypes': sorted(by_connection),
            'estimatedVideoSeconds': round(estimated_video_seconds, 3),
            'estimatedAudioSeconds': round(estimated_audio_seconds, 3),
            'estimatedTotalDurationSeconds': round(estimated_video_seconds + estimated_audio_seconds, 3),
            'totalReferenceBytes': total_reference_bytes,
            'activeJobsInProject': sum(1 for job in snapshot.jobs if job.status in {'queued', 'running'}),
            'uncheckedRequirementsCount': unchecked_total,
            'items': items,
        }

    def _finalize_draft(self, snapshot, command, agent_origin, consent_job_id):
        payload = command.payload
        draft = next((job for job in snapshot.jobs if job.id == payload.sourceDraftJobId), None)
        if not draft or not is_kling_draft(draft) or draft.inputSnapshot.spec.id != payload.specId:
            raise ContractError('runninghub_draft', '请选择该节点已成功生成的 Kling 4.5 Preview 480P 样片。', payload.sourceDraftJobId)
        now = datetime.now(timezone.utc)
        unknown = None
        for existing in snapshot.jobs:
            if existing.inputSnapshot.sourceDraftJobId != draft.id:
                continue
            if (existing.errorDetails and existing.errorDetails.stage == 'submit'
                    and (existing.errorDetails.providerCode or '').lower() == 'draft_expired'):
                raise ContractError('draft_expired', '供应商已确认样片过期，已保存的视频仍可使用。', draft.id)
            if (existing.recovery == 'review' and not existing.resumeAllowed and not existing.externalTaskId
                    and existing.errorDetails and existing.errorDetails.category == 'submission_unknown'):
                unknown = existing.id
                continue
            if existing.status in {'queued', 'running', 'succeeded'} or existing.recovery != 'retry':
                raise ContractError('draft_final_exists', '此样片已有转正任务，请查看生成历史或恢复原任务。', existing.id)
            unknown = None
        if unknown != payload.confirmedUnknownJobId or unknown != consent_job_id:
            raise ContractError('submission_unknown', '转正提交结果未知。请先向供应商核实，并明确确认是否再次付费提交。', unknown or draft.id)
        runninghub = draft.inputSnapshot.model.protocol == 'runninghub'
        official = draft.inputSnapshot.model.protocol == 'kling_video'
        if official and now.timestamp() * 1000 >= draft.klingDraftOutput.expiresAt:
            raise ContractError('draft_expired', '样片已过期，已保存的视频仍可使用。', draft.id)
        if runninghub and not timedelta() <= now - draft.runningHubSucceededAt < timedelta(days=14):
            raise ContractError('runninghub_expired', '样片转正仅在生成成功后的 14 天内有效。', draft.id)
        model = draft.inputSnapshot.model
        try:
            config = self.configs.resolve(str(model.modelConfigId), 'video', require_running=True)
        except ProjectError:
            config = None
        if (not config or config['protocol'] != model.protocol or config['modelId'] != model.modelId
                or config['url'] != model.url or not draft_connection_matches(config, draft)):
            if official:
                raise ContractError('kling_draft_account', '请恢复生成样片时的可灵开放平台连接和 API Key。', draft.id)
            if not runninghub:
                raise ContractError('higgsfield_draft_account', '请恢复生成样片时的 Higgsfield Open 连接和 API Key ID。', draft.id)
            raise ContractError('runninghub_account', '请恢复生成样片时的 RunningHub 服务和 API Key。', draft.id)
        self.provider.validate('video', config)
        spec = draft.inputSnapshot.spec
        final_spec = spec.model_copy(update={'parameters': spec.parameters.model_copy(update={'resolution': '1080P'})})
        inputs = draft.inputSnapshot.model_copy(update={'spec': final_spec, 'sourceDraftJobId': draft.id})
        parameters = {**draft.adapterParameters, 'sourceTaskId': draft.externalTaskId, 'resolution': '1080P'}
        if official:
            parameters.update(operation='draft-to-video', route=kling_models.DRAFT_ROUTE, draftId=draft.klingDraftOutput.id)
        elif runninghub:
            parameters.update(operation='draft', watermark=not self.settings.get()['removeWatermark'])
        else:
            parameters.update(operation='finalize-draft', draft=False)
        return Job(id=uuid5(command.commandId, 'job'), projectId=snapshot.project.id, createdAt=now,
                   inputSnapshot=inputs, inputFingerprint=inputs.fingerprint(), adapterParameters=parameters,
                   execution=self._execution('video', parameters, config), adoptionPolicy='candidate_only',
                   originItemId=payload.originItemId, previousJobId=unknown or payload.previousJobId,
                   **({'agentRunId': agent_origin[0], 'agentCallId': agent_origin[1]} if agent_origin else {}))

    def prepare(self, command, *, session=None, source='ui', agent_origin=None, consent_job_id=None,
                active_harness=None, pipeline_source=None):
        replay = self.projects.replay(command)
        if replay is not None:
            return replay
        # Voice registries are remote services. Probe outside the catalog/file
        # transaction, then compare the exact spec and private configuration
        # again under commit so a slow/offline provider cannot freeze editing.
        initial = self.projects.snapshot(command.projectId)
        voice_spec = next((spec for spec in initial.generationSpecs if spec.id == command.payload.specId), None)
        if voice_spec is not None and pipeline_harness_source_changed(pipeline_source, voice_spec.id, voice_spec.modelConfigId):
            raise ProjectError('生成来源已变化，请重新提交。', 409, code='revision_conflict')
        capability_identity = None
        capability_failure = None
        harness_model = None
        if not command.payload.sourceDraftJobId and voice_spec is not None and voice_spec.modelConfigId:
            try:
                capability_config = self.configs.resolve(
                    str(voice_spec.modelConfigId), 'agent' if voice_spec.kind == 'text' else voice_spec.kind,
                    require_running=True, active_harness=active_harness)
                if (pipeline_source is not None and capability_config['protocol'] == HARNESS_PROTOCOL
                        and self._job_fingerprint(capability_config) != pipeline_source.get('harnessVerificationFingerprint')):
                    raise ProjectError(_HARNESS_REVERIFY, 409, code='harness_settings_changed')
                harness_model = self.prepare_harness_model(
                    capability_config, partial(gateway().harness_generation_environment, self.configs),
                    command.payload.harnessModelId)
                if capability_config['protocol'] != HARNESS_PROTOCOL:
                    capability_identity = self.availability.prepare(capability_config)
            except ProjectError as error:
                capability_failure = error
        voice_config, voice_failure = None, None
        if voice_spec is not None and voice_spec.kind == 'audio' and voice_spec.parameters.creationType == 'audio':
            try:
                voice_config = self.configs.resolve(str(voice_spec.modelConfigId), 'audio', require_running=True)
                public = ModelConfigPublic.from_service(voice_config, input_rules(voice_config))
                prepared_spec, references = current_generation_inputs(initial, voice_spec, public.inputRules)
                validate_generation(prepared_spec, public, references)
                self.voices.validate_selection(voice_config, prepared_spec.parameters.voice, prepared_spec.parameters.voiceSelection)
            except (ValueError, ProjectError) as error:
                voice_failure = error
        def accept(before):
            if (pipeline_source and pipeline_source['modelConfigId'] in HARNESS_CONFIG_KINDS
                    and self._pipeline_cancelled(command.projectId, command.payload.batchId)):
                raise ContractError('role_restricted', '流水线已取消。', command.payload.specId)
            data = before.model_dump(mode='json')
            spec_data = CreationCanvas._get(data, 'generation_spec', command.payload.specId)
            count = command.payload.batchCount or 1
            active = sum(j.inputSnapshot.spec.id == command.payload.specId and j.status in {'queued', 'running'} for j in before.jobs)
            if active + count > 8:
                raise ContractError('revision_conflict', '该配置的排队任务已达上限，请等待或取消原任务。', command.payload.specId)
            if command.payload.previousJobId:
                previous = next((j for j in before.jobs if j.id == command.payload.previousJobId), None)
                if previous is None or previous.inputSnapshot.spec.id != command.payload.specId:
                    raise ContractError('invalid_input', '新尝试必须关联同一生成配置的原任务。', command.payload.previousJobId)
                if previous.harness_submission_unconfirmed:
                    raise ContractError('generation_submission_unknown', '原任务是否已提交尚不明确，请先核对该任务。', previous.id)
            origin = command.payload.originItemId
            if command.payload.sourceDraftJobId:
                owners = {item.id for item in before.canvasItems if item.binding.role == 'generation'
                          and item.binding.objectRef.id == command.payload.specId}
                if origin and origin not in owners:
                    raise ContractError('runninghub_draft', '请选择该节点已成功生成的 Kling 4.5 Preview 480P 样片。', origin)
                for owner_id in owners:
                    CreationCanvas._editable(data, owner_id)
                consent = consent_job_id if source == 'ui' and session and not agent_origin else None
                job = self._finalize_draft(before, command, agent_origin, consent)
                return ProjectSnapshot.model_validate({**data, 'jobs': [*data['jobs'], job]})
            material = None
            if origin:
                item = CreationCanvas._editable(data, origin)
                material = item['binding'].get('materialOverride')
                spec_data['purpose'] = 'generation'
                item['binding'] = dict(role='generation', objectRef=dict(objectType='generation_spec', id=spec_data['id']), materialOverride=material)
                if item != next(i.model_dump(mode='json') for i in before.canvasItems if i.id == origin):
                    item['revision'] += 1
            elif spec_data['purpose'] == 'draft':
                spec_data['purpose'] = 'generation'
            # Promote every owner of this draft together, including hidden ones.
            for item in data['canvasItems']:
                # An empty binding serialises draftSpec as null, not absent.
                if (item['binding'].get('draftSpec') or {}).get('id') == spec_data['id']:
                    item['binding'] = dict(role='generation', objectRef=dict(objectType='generation_spec', id=spec_data['id']))
                    item['revision'] += 1
            old = next(s for s in before.generationSpecs if s.id == command.payload.specId)
            if spec_data['purpose'] != old.purpose:
                spec_data['revision'] += 1
            intermediate = ProjectSnapshot.model_validate(data)
            spec = next(s for s in intermediate.generationSpecs if s.id == old.id)
            records = {str(a.id): media_record(a) for a in before.assets}
            for slot in range(count):
                config, _, effective_spec, resolved, stub, parameters, _ = self._validate_spec_submission(
                    intermediate,
                    spec,
                    records=records,
                    job_id=uuid5(command.commandId, 'job' if slot == 0 else f'job:{slot}'),
                    origin_item_id=origin,
                    previous_job_id=command.payload.previousJobId,
                    agent_origin=agent_origin,
                    adoption_policy='candidate_only' if slot else command.payload.adoptionPolicy,
                    adoption_result_id=old.currentResultId,
                    adoption_material=material,
                    batch_id=command.payload.batchId,
                    show_additional_result=command.payload.showAdditionalResult or (
                        slot > 0 and command.payload.adoptionPolicy == 'if_current'
                        and spec.kind != 'video' and origin is not None
                    ),
                    prechecked_voice=(old, voice_spec, voice_config, voice_failure),
                    capability_identity=capability_identity,
                    capability_failure=capability_failure,
                    harness_model=harness_model,
                    check_availability=capability_identity is not None,
                    wrap_provider_validate=False,
                )
                job = Job.model_validate({**stub.model_dump(), 'adapterParameters': parameters, 'execution': self._execution(effective_spec.kind, parameters, config, resolved)})
                if job.inputSnapshot.model.protocol == HARNESS_PROTOCOL:
                    unresolved = next((past for past in reversed(before.jobs)
                        if past.harness_submission_unconfirmed
                        and past.inputSnapshot.spec.id == spec.id
                        and past.inputSnapshot.model.modelConfigId == job.inputSnapshot.model.modelConfigId
                        and past.inputSnapshot.model_copy(update={'model': job.inputSnapshot.model}).fingerprint()
                        == job.inputFingerprint), None)
                    if unresolved:
                        raise ContractError('generation_submission_unknown', '原任务是否已提交尚不明确，请先核对该任务。', unresolved.id)
                data['jobs'].append(job.model_dump(mode='json'))
            return ProjectSnapshot.model_validate(data)
        return self.projects.commit(command, accept, session=session, source=source)

    async def execute(self, command, *, session=None, source='ui', agent_origin=None, consent_job_id=None,
                      active_harness=None, pipeline_source=None):
        if command.type in {'pipeline.start', 'pipeline.pause', 'pipeline.resume',
                            'pipeline.cancel', 'pipeline.retry', 'pipeline.adopt'}:
            executor = getattr(self, 'pipelines', None)
            if executor is None:
                raise ProjectError('流水线执行服务不可用。', 503, code='pipeline_unavailable')
            fingerprint = command_fingerprint(command)
            if command.type == 'pipeline.start':
                execution = await executor.submit(
                    command.projectId, command.payload, command.commandId, session, input_fingerprint=fingerprint,
                    active_harness=active_harness,
                )
            else:
                method = {
                    'pipeline.pause': 'pause',
                    'pipeline.resume': 'resume',
                    'pipeline.cancel': 'cancel',
                    'pipeline.retry': 'retry',
                    'pipeline.adopt': 'adopt',
                }[command.type]
                execution = await getattr(executor, method)(
                    command.projectId, command.payload, session,
                    operation_id=command.commandId, input_fingerprint=fingerprint,
                    **({'active_harness': active_harness} if command.type == 'pipeline.retry' else {}),
                )
            return CommandReceipt(commandId=command.commandId, projectId=command.projectId,
                                  inputFingerprint=fingerprint, status='applied',
                                  pipelineExecutionId=execution['executionId'])
        if command.type == 'generation.submit':
            key = (str(command.projectId), str(command.commandId))
            fingerprint = command_fingerprint(command)
            active = self.accepting.get(key)
            if active is not None and not active[1].done():
                if active[0] != fingerprint:
                    raise ProjectError('该 commandId 已用于不同输入，请使用新的命令标识。', 409, code='command_conflict')
                return await asyncio.shield(active[1])
            while previous := self.accepting.get(key):
                await asyncio.gather(asyncio.shield(previous[1]), return_exceptions=True)
            pending = asyncio.create_task(retry_storage_lock(
                self.prepare, command, session=session, source=source, agent_origin=agent_origin,
                consent_job_id=consent_job_id, active_harness=active_harness,
                pipeline_source=pipeline_source))

            async def finish():
                try:
                    receipt = await pending
                    if receipt.status == 'accepted':
                        for job_id in receipt.jobIds:
                            try:
                                await self._resume_accepted_job(key[0], str(job_id))
                            except Exception as error:
                                logger.warning('generation.dispatch_failed project_id=%s job_id=%s error_type=%s',
                                               key[0], job_id, type(error).__name__)
                                try:
                                    await retry_storage_lock(self._record_dispatch_failure, key[0], str(job_id))
                                except Exception as checkpoint_error:
                                    logger.warning('generation.dispatch_checkpoint_failed project_id=%s job_id=%s error_type=%s',
                                                   key[0], job_id, type(checkpoint_error).__name__)
                    return receipt
                finally:
                    self.accepting.pop(key, None)
            # The continuation outlives a disconnected HTTP request.
            continuation = asyncio.create_task(finish())
            continuation.add_done_callback(lambda future: future.exception() if not future.cancelled() else None)
            self.accepting[key] = (fingerprint, continuation)
            return await asyncio.shield(continuation)
        if command.type not in {'job.cancel', 'job.recover'}:
            raise ProjectError('无效的任务命令。')
        # Persist control intent/receipt before any remote action. Replays do not
        # reissue cancellation or start a new paid attempt.
        def control(before):
            job = self.get_job(command.projectId, command.payload.jobId)
            if job is None:
                raise ContractError('missing_object', '任务不存在。', command.payload.jobId)
            if (command.type == 'job.cancel' and not job.cancelRequested and job.status != 'succeeded'
                    and (job.status != 'cancelled' or job.resumeAllowed or job.recovery == 'review')):
                job = job.model_copy(update={'cancelRequested': True, 'revision': job.revision + 1})
                return before.model_copy(update={'jobs': tuple(job if j.id == job.id else j for j in before.jobs)})
            return before
        replay = self.projects.replay(command)
        if replay:
            return replay
        receipt = await asyncio.to_thread(self.projects.commit, command, control, session=session, source=source)
        if receipt.status != 'rejected':
            if command.type == 'job.cancel':
                await self.cancel(str(command.projectId), str(command.payload.jobId), session)
            else:
                await self.recover(str(command.projectId), str(command.payload.jobId), explicit=True)
        return receipt

    @staticmethod
    def _undispatched(job):
        return (job is not None and job.status == job.phase == 'queued'
                and job.recovery == 'submit' and not job.cancelRequested
                and job.externalTaskId is None and job.providerRequestId is None
                and job.errorDetails is None)

    async def _resume_accepted_job(self, project_id, job_id):
        worker = self.jobs.get(job_id)
        if worker is not None and not worker.future.done():
            return
        job = await retry_storage_lock(self.get_job, project_id, job_id)
        if self._undispatched(job):
            reservation = await retry_storage_lock(self._reserve_first_dispatch, project_id, job_id)
            if reservation is None:
                return
            lock, marker, fresh = reservation
            try:
                if not fresh:
                    try:
                        await retry_storage_lock(self._record_dispatch_failure, project_id, job_id)
                    except Exception as error:
                        logger.warning('generation.dispatch_reconciliation_deferred project_id=%s job_id=%s error_type=%s',
                                       project_id, job_id, type(error).__name__)
                    return
                await self.recover(project_id, job_id, queued_only=True)
                worker = self.jobs.get(job_id)
                if worker is not None:
                    cleanup = asyncio.create_task(self._settle_first_dispatch(project_id, job_id, worker, lock, marker))
                    self.dispatch_cleanup.add(cleanup)
                    cleanup.add_done_callback(self.dispatch_cleanup.discard)
                    lock = None
                else:
                    await retry_storage_lock(marker.unlink, missing_ok=True)
            finally:
                if lock is not None:
                    lock.release()
        elif (job and not job.cancelRequested and job.resumeAllowed
              and job.recovery in {'remote', 'download', 'local'}):
            await self.recover(project_id, job_id, allow_submit=False)

    def _record_dispatch_failure(self, project_id, job_id):
        claim = self._dispatch_claim(project_id, job_id)
        try:
            claim.acquire()
        except Timeout:
            return
        try:
            job = self.get_job(project_id, job_id)
            if not self._undispatched(job):
                return
            failure = GenerationFailure(category='local', stage='prepare',
                message='本地生成准备失败。', suggestion='请检查本地工程和磁盘，再恢复原任务。')
            updated = job.model_copy(update={'status': 'interrupted', 'resumeAllowed': True,
                                             'errorDetails': failure, 'revision': job.revision + 1})
            command = parse_command(dict(commandId=uuid4(), projectId=project_id, type='job.checkpoint',
                expectedVersions=[version('job', job)], payload=dict(job=updated)))
            self.projects.commit(command, lambda before: before.model_copy(
                update={'jobs': tuple(updated if current.id == job.id else current for current in before.jobs)}),
                source='background')
        finally:
            claim.release()


    def checkpoint(self, project_id, task, pinned):
        before = self.projects.snapshot(project_id)
        job = next(j for j in before.jobs if str(j.id) == task['id'])
        if job.status == 'succeeded':
            return
        submitting = task['status'] == 'running' and task['phase'] in {'queued', 'submit'} and not task.get('externalTaskId')
        initial = _INPUTS.get()
        if submitting and job.cancelRequested and not (initial and initial.cancelRequested):
            raise SubmissionCancelled(job.phase)
        changes = {key: task[key] for key in ('status', 'phase', 'recovery', 'resumeAllowed', 'externalTaskId', 'klingDraftOutput', 'runningHubSucceededAt', 'providerRequestId', 'harnessExecutionModelId', 'errorDetails', 'technicalCheck') if key in task}
        changes['adopted'] = task.get('adopted', job.adopted)
        changes['cancelRequested'] = job.cancelRequested or bool(task.get('cancelRequested'))
        if changes['status'] == 'cancelled' and changes['cancelRequested']:
            changes['remoteCancellation'] = ('unknown' if task.get('errorDetails') else 'requested') if task.get('externalTaskId') else 'not_requested'
            if changes['recovery'] == 'submit':
                changes['resumeAllowed'] = False
        if changes['cancelRequested'] and (task.get('remoteCancellation') == 'confirmed'
                or (task.get('errorDetails') or {}).get('providerStatus') == 'cancelled'):
            changes.update(status='cancelled', remoteCancellation='confirmed', resumeAllowed=False, recovery='retry')
        updated = Job.model_validate({**job.model_dump(), **changes, 'revision': job.revision + 1})
        if updated.model_copy(update={'revision': job.revision}) == job:
            return
        command = parse_command(dict(commandId=uuid4(), projectId=project_id, type='job.checkpoint',
            expectedVersions=[version('job', job)], payload=dict(job=updated)))
        def apply(current):
            return current.model_copy(update={'jobs': tuple(updated if j.id == job.id else j for j in current.jobs)})
        receipt = self.projects.commit(command, apply, source='background')
        if receipt.status == 'rejected':
            code = 'revision_conflict' if receipt.issues and all(
                issue.code == 'revision_conflict' for issue in receipt.issues) else None
            if submitting and code == 'revision_conflict':
                current = self.get_job(project_id, job.id)
                if current and current.cancelRequested:
                    raise SubmissionCancelled(current.phase)
            raise ProjectError('任务状态发生并发修改，请重新读取原任务。', 409, code=code)

    def _result_asset(self, task, directory):
        job = self.get_job(task['projectId'], task['id'])
        if job and job.asset:
            stream, asset = self.assets.open_media(job.projectId, job.asset.assetId)
            stream.close()
            return media_record(asset)
        return None

    def _harness_output_verification(self, model):
        if model.protocol != HARNESS_PROTOCOL:
            return None
        try:
            config = self.configs.resolve(str(model.modelConfigId), model.kind)
            proof = self._job_fingerprint(config)
            if proof != model.harnessVerificationFingerprint:
                return None
            selected = {'model_id': model.harnessModelId} if model.harnessModelExplicit else {}
            environment = gateway().harness_generation_environment(self.configs, harness_runtime(model.url), **selected)
            self._checked_harness_model(config, environment)
            return proof
        except (ProjectError, OSError, TimeoutError):
            return None

    def _commit_output(self, task, pinned, suffix, data):
        cache = gateway().results(pinned, task['id'])
        existing = self._result_asset(task, pinned)
        if existing and not cache.artifacts():
            return existing
        job = self.get_job(task['projectId'], task['id'])
        handle = uuid5(job.id, 'output-upload')
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', task['title']).strip(' .')[:180] or job.execution.kind
        primary_kind = getattr(job.execution, 'outputKind', None) or artifact_kind(suffix) or job.execution.kind
        if not existing:
            self.assets.stage_output(job.projectId, handle, with_extension(name, suffix),
                cache.directory / 'output', expected_kind=primary_kind)
        staged = [(uuid5(job.id, f"output-upload:{record['role']}:{record.get('variant') or ''}:{record.get('track') or ''}"),
                   with_extension(self._artifact_name(name, record), record['suffix']),
                   artifact_kind(record['suffix']), record)
                  for record in cache.artifacts()]
        for extra_handle, extra_name, extra_kind, record in staged:
            self.assets.stage_output(job.projectId, extra_handle, extra_name,
                cache.artifact_file(record), expected_kind=extra_kind)
        adoption_proof = self._harness_output_verification(job.inputSnapshot.model)
        # Sibling results or user edits may advance the same spec between our
        # read and commit. Retry only registration of these already saved bytes;
        # eligibility is recalculated from each new snapshot, never by resending
        # the provider request or reusing an obsolete adoption decision.
        for attempt in range(16):
            try:
                with self.projects.execution.registration((str(job.projectId), str(job.inputSnapshot.spec.id))):
                    return self._register_output(task, pinned, suffix, handle, name, staged, primary_kind,
                                                 adoption_proof=adoption_proof)
            except ProjectError as error:
                if error.code != 'revision_conflict' or attempt == 15:
                    raise

    @staticmethod
    def _artifact_name(name, record):
        parts = [part for part in (record['role'], record.get('variant'), (record.get('track') or '').replace(':', '-'))
                 if part and part != 'primary']
        return f"{name}-{'-'.join(parts)}" if parts else name

    def _register_output(self, task, pinned, suffix, handle, name, staged=(), kind=None, *, adoption_proof=None):
        before = self.projects.snapshot(task['projectId'])
        job = next(j for j in before.jobs if str(j.id) == task['id'])
        if job.status == 'succeeded':
            known = {asset.id for asset in before.assets}
            if any(gateway().upload_asset_id(job.projectId, handle) not in known
                   for handle, _, _, _ in staged):
                raise ProjectError('任务已完成，但附加产物未登记；请核对生成恢复缓存。', 409, code='operation_rejected')
            return self._result_asset(task, pinned)
        spec = next(s for s in before.generationSpecs if s.id == job.inputSnapshot.spec.id)
        origin = next((i for i in before.canvasItems if i.id == job.originItemId), None)
        command = parse_command(dict(commandId=uuid5(job.id, f'register-result:{job.revision}:{spec.revision}:{origin.revision if origin else 0}'), projectId=job.projectId, type='asset.import',
            expectedVersions=[version('job', job), version('generation_spec', spec), *([version('canvas_item', origin)] if origin else [])],
            payload=dict(uploadHandle=handle, name=with_extension(name, suffix), expectedKind=kind or job.execution.kind)))
        extras = [(gateway().upload_asset_id(job.projectId, extra_handle), record) for extra_handle, _, _, record in staged]
        def apply(current, asset):
            current_job = next(j for j in current.jobs if j.id == job.id)
            current_spec = next(s for s in current.generationSpecs if s.id == spec.id)
            eligible = not current_job.cancelRequested and (
                current_job.inputSnapshot.model.protocol != HARNESS_PROTOCOL
                or not self._pipeline_cancelled(current_job.projectId, current_job.batchId))
            same_selection = current_spec.currentResultId == current_job.adoptionResultId
            try:
                projected_spec, references = current_generation_inputs(current, current_spec, current_job.inputSnapshot.model.inputRules)
                effective = execution_spec(projected_spec, references, current_job.inputSnapshot.model.inputRules)
                now = InputSnapshot(spec=effective.model_copy(update={'purpose': 'generation', 'currentResultId': None}),
                    model=current_job.inputSnapshot.model, references=references,
                    presetPrompt=current_job.inputSnapshot.presetPrompt)
                eligible = eligible and now.fingerprint() == current_job.inputFingerprint
            except (ValueError, ContractError):
                eligible = False
            if current_job.originItemId:
                try:
                    CreationCanvas._editable(current.model_dump(mode='json'), current_job.originItemId)
                except ContractError:
                    eligible = False
            try:
                selected = self.configs.resolve(str(current_spec.modelConfigId), current_job.inputSnapshot.model.kind, require_running=True)
                model = current_job.inputSnapshot.model
                eligible = eligible and (selected['url'], selected['modelId'], selected['protocol'], selected.get('videoAdapter', 'auto')) == (model.url, model.modelId, model.protocol, model.videoAdapter)
                if eligible and model.protocol == HARNESS_PROTOCOL:
                    eligible = adoption_proof is not None and adoption_proof == self._job_fingerprint(selected)
            except ProjectError:
                eligible = False
            item = next((i for i in current.canvasItems if i.id == current_job.originItemId), None)
            if item and item.binding.role == 'generation':
                eligible = eligible and item.binding.materialOverride == current_job.adoptionMaterial
            adopt = eligible and same_selection and current_job.adoptionPolicy == 'if_current'
            additional = None
            if asset.kind != 'video' and eligible and current_job.showAdditionalResult and item and item.id in visible_item_ids(current):
                selected_result = next((r for r in current.results if r.id == current_spec.currentResultId), None)
                selected_job = next((j for j in current.jobs if selected_result and j.id == selected_result.jobId), None)
                own_batch = current_job.batchId is not None and selected_job is not None and selected_job.batchId == current_job.batchId
                if same_selection or own_batch:
                    additional = self._additional_item(current, item, asset, current_job)
            result = ResultVersion(id=uuid5(job.id, 'result'), projectId=job.projectId, specId=spec.id, jobId=job.id,
                asset=asset_ref(asset), inputFingerprint=job.inputFingerprint, track=task.get('primaryTrack'))
            extra_results = tuple(ResultVersion(id=uuid5(job.id, f"result:{record['role']}:{record.get('variant') or ''}:{record.get('track') or ''}"),
                projectId=job.projectId, specId=spec.id, jobId=job.id, inputFingerprint=job.inputFingerprint,
                role=record['role'], variant=record.get('variant'), track=record.get('track'),
                asset=asset_ref(next(item for item in current.assets if item.id == asset_id))) for asset_id, record in extras)
            check = self._technical_check(media_record(asset))
            completed = Job.model_validate({**current_job.model_dump(), 'status': 'succeeded', 'phase': 'complete',
                'recovery': 'done', 'resumeAllowed': False, 'asset': asset_ref(asset), 'adopted': adopt,
                'harnessExecutionModelId': task.get('harnessExecutionModelId', current_job.harnessExecutionModelId),
                'technicalCheck': check, 'errorDetails': None, 'revision': current_job.revision + 1})
            adopted_spec = current_spec.model_copy(update={'currentResultId': result.id, 'revision': current_spec.revision + 1}) if adopt else current_spec
            adopted_item = item
            if adopt and item:
                width, height = self._media_size(item, asset)
                binding = item.binding.model_copy(update={'materialOverride': None}) if item.binding.role == 'generation' else item.binding
                editors = tuple(ref for ref in item.editors if ref.kind not in {'layers', 'image_crop'})
                if (width, height, binding, editors) != (item.width, item.height, item.binding, item.editors):
                    adopted_item = item.model_copy(update={'binding': binding, 'editors': editors, 'width': width, 'height': height, 'revision': item.revision + 1})
            return current.model_copy(update={'assets': (*current.assets, asset), 'results': (*current.results, result, *extra_results),
                'jobs': tuple(completed if j.id == job.id else j for j in current.jobs),
                'canvasItems': (*tuple(adopted_item if item and i.id == item.id else i for i in current.canvasItems), *([additional] if additional else [])),
                'generationSpecs': tuple(adopted_spec if s.id == spec.id else s for s in current.generationSpecs)})
        provenance = AssetProvenance(source='generated', jobId=job.id, inputFingerprint=job.inputFingerprint,
            sources=tuple({r.asset.assetId: r.asset for r in job.inputSnapshot.references}.values()))
        receipt = self.assets.register(command, source='background', provenance=provenance, apply=apply,
            staged=tuple((extra_handle, extra_name, extra_kind) for extra_handle, extra_name, extra_kind, _ in staged))
        if receipt.status == 'rejected':
            # The bytes and original job survive; recovery retries local commit,
            # never the provider submission. A fresh CAS is safe on recovery.
            conflict = all(issue.code == 'revision_conflict' for issue in receipt.issues)
            raise ProjectError('结果登记未完成，原结果已保留。', 409,
                code='revision_conflict' if conflict else 'operation_rejected')
        result = self._result_asset(task, pinned)
        task['adopted'] = self.get_job(job.projectId, job.id).adopted
        return result

    @staticmethod
    def _media_size(origin, asset):
        width, height = origin.width, origin.height
        if asset.kind in {'image', 'video'} and asset.metadata.width and asset.metadata.height:
            edge, ratio = max(width, height), asset.metadata.width / asset.metadata.height
            width, height = (edge, edge / ratio) if ratio >= 1 else (edge * ratio, edge)
            width, height = max(160, width), max(120, height)
        return width, height

    @classmethod
    def _additional_item(cls, snapshot, origin, asset, job):
        models = {'text': TextCanvasItem, 'image': ImageCanvasItem, 'video': VideoCanvasItem, 'audio': AudioCanvasItem}
        width, height = cls._media_size(origin, asset)
        siblings = [i for i in snapshot.canvasItems if i.parentId == origin.parentId]
        x, y = origin.position.x + origin.width + 64, origin.position.y
        for index in range(1024):
            x = origin.position.x + (max(width, origin.width) + 64) * (1 + index % 8)
            y = origin.position.y + (max(height, origin.height) + 64) * (index // 8)
            if not any(x < i.position.x + i.width + 16 and x + width + 16 > i.position.x
                       and y < i.position.y + i.height + 16 and y + height + 16 > i.position.y for i in siblings):
                break
        return models[asset.kind](id=uuid5(job.id, 'display-item'), projectId=job.projectId, kind=asset.kind, title=origin.title,
            position={'x': x, 'y': y}, width=width, height=height, parentId=origin.parentId,
            binding={'role': 'material', 'objectRef': asset_ref(asset)})

    @staticmethod
    async def _openrouter_signed_download(task, job, pinned, mode):
        if task.get('protocol') != 'openrouter' or mode != 'remote':
            return None
        from opendirector.integrations.openrouter import is_credential_free_result_url
        snapshot_config = {**job.inputSnapshot.model.model_dump(mode='json'), 'apiKey': '', 'authMode': 'none'}
        try:
            metadata = await asyncio.to_thread(gateway().results(pinned, task['id']).metadata)
        except ProjectError:
            return None
        if metadata and is_credential_free_result_url(metadata.get('url'), snapshot_config):
            return snapshot_config
        return None

    async def recover(self, project_id, job_id, session=None, *, explicit=False, wait=False, allow_submit=True, queued_only=False):
        job = await retry_storage_lock(self.get_job, project_id, job_id)
        if job is None or job.status == 'succeeded':
            return job
        worker = self.jobs.get(str(job_id))
        if worker and not worker.future.done():
            if not wait:
                return job
            await asyncio.wait((worker.future,))
            job = await retry_storage_lock(self.get_job, project_id, job_id)
            if job is None or job.status == 'succeeded':
                return job
        if not explicit and job.errorDetails and job.errorDetails.category == 'submission_unknown' and job.resumeAllowed:
            return job
        if job.cancelRequested and not explicit:
            return job
        task = await retry_storage_lock(self.task, job)
        pinned = str(await retry_storage_lock(self.directory, project_id))
        mode = await retry_storage_lock(self.recovery, task, pinned)
        if mode == 'submit':
            if not allow_submit or queued_only and not self._undispatched(job):
                return job
            if not explicit and not queued_only and await retry_storage_lock(self._dispatch_requires_explicit_recovery, job):
                return job
        if job.cancelRequested and (job.remoteCancellation == 'confirmed' or mode not in {'remote', 'download', 'local'}):
            return job  # Stop intent can be reconciled, never turned into a fresh submission.
        if mode not in {'submit', 'remote', 'download', 'local'}:
            task.update(status='interrupted', recovery=mode, resumeAllowed=False)
            await asyncio.to_thread(self.checkpoint, project_id, task, pinned)
            return job
        if mode == 'submit' and job.inputSnapshot.spec.kind == 'video':
            snapshot = await retry_storage_lock(self.projects.snapshot, project_id)
            if not submission_matches(snapshot, job.inputSnapshot.spec, job.inputSnapshot.references, job.originItemId):
                task.update(status='interrupted', recovery='review', resumeAllowed=False)
                await asyncio.to_thread(self.checkpoint, project_id, task, pinned)
                return job
        config = None
        if mode != 'local':
            try:
                config = self.configs.resolve(task['modelConfigId'], 'agent' if task['kind'] == 'text' else task['kind'], require_running=True)
                valid = (config['url'], config['modelId'], config['protocol'], config.get('videoAdapter', 'auto')) == (task['baseURL'], task['model'], task['protocol'], job.inputSnapshot.model.videoAdapter)
                if valid and (config['protocol'] == 'runninghub' or
                              (config['protocol'] == 'kling_video' and job.inputSnapshot.model.modelId == kling_models.PREVIEW
                               and (job.inputSnapshot.sourceDraftJobId or job.execution.resolution == '480P')) or
                              (config['protocol'] == 'higgsfield_open' and
                               (job.inputSnapshot.sourceDraftJobId or job.adapterParameters.get('draft')))):
                    valid = draft_connection_matches(config, job)
                if valid and job.inputSnapshot.spec.kind == 'image':
                    if config['protocol'] == 'comfyui':
                        from opendirector.integrations.comfyui import moss_sampling_matches
                        valid = moss_sampling_matches(config, job.adapterParameters)
                    else:
                        valid = config.get('imageAdapter', {}).get('id') == job.adapterParameters.get('imageAdapterId')
                if valid and job.inputSnapshot.spec.kind == 'audio' and job.inputSnapshot.spec.parameters.voiceSelection is not None:
                    from opendirector.domain.voices import connection_matches, voice_library_capabilities
                    capabilities = voice_library_capabilities(config)
                    valid = capabilities is not None and connection_matches(
                        capabilities, job.inputSnapshot.spec.parameters.voiceSelection.connectionId, config)
            except ProjectError:
                valid = False
            if not valid:
                if mode == 'download':
                    # Keep the accepted adapter and download policy without current credentials.
                    config = {**job.inputSnapshot.model.model_dump(mode='json'), 'apiKey': '', 'authMode': 'none'}
                else:
                    fallback = await self._openrouter_signed_download(task, job, pinned, mode)
                    if fallback is not None:
                        mode, config = 'download', fallback
                    else:
                        if mode == 'submit' and task['protocol'] == HARNESS_PROTOCOL:
                            task.update(status='failed', phase='submit', recovery='retry', resumeAllowed=False,
                                        errorDetails=_HARNESS_EXPIRED.model_dump(mode='json'))
                        else:
                            task.update(status='interrupted', recovery='review', resumeAllowed=False)
                        await asyncio.to_thread(self.checkpoint, project_id, task, pinned)
                        return job
        if config is not None:
            config = {**config, 'proxyMode': job.inputSnapshot.model.proxyMode}
        launch_mode = mode
        if mode == 'submit':
            launch_mode = 'submit-explicit' if explicit else 'submit-queued' if queued_only else mode
        self._launch(task, pinned, config, launch_mode)
        if wait:
            await asyncio.wait((self.jobs[str(job_id)].future,))
        return job

    async def settle_submission(self, project_id, command_id):
        """Wait for an already accepted submission continuation before control."""
        pending = self.accepting.get((str(project_id),str(command_id)))
        if pending:
            await asyncio.shield(pending[1])

    async def cancel(self, project_id, job_id, session):
        self.cancelled.add(job_id)
        worker = self.jobs.get(job_id)
        if worker and job_id not in self.committing:
            worker.future.cancel()
            await asyncio.gather(worker.future, return_exceptions=True)
        job = self.get_job(project_id, job_id)
        if job and job.externalTaskId and (worker is None or worker.future.cancelled()) and job.status not in {'succeeded', 'cancelled'}:
            task = self.task(job)
            try:
                config = self.configs.resolve(task['modelConfigId'], 'agent' if task['kind'] == 'text' else task['kind'], require_running=True)
                if (config['url'], config['modelId'], config['protocol']) != (task['baseURL'], task['model'], task['protocol']):
                    raise ProjectError('原模型配置已变化，供应商取消未确认。', 409)
                trace_token = MODEL_JOB_CONTEXT.set((str(project_id), str(job_id)))
                try:
                    result = await self.provider.cancel(config, job.externalTaskId)
                    if result == 'confirmed':
                        task['remoteCancellation'] = 'confirmed'
                finally:
                    MODEL_JOB_CONTEXT.reset(trace_token)
                task.update(status='cancelled', recovery='remote', resumeAllowed=True, errorDetails=None)
            except (ProjectError, OSError):
                from opendirector.domain.generation import GenerationFailure
                task.update(status='cancelled', recovery='remote', resumeAllowed=True, errorDetails=GenerationFailure(
                    category='temporary', stage='cancel', message='供应商取消未确认。', suggestion='请在服务控制台核对原任务和费用。').model_dump(mode='json'))
            self.checkpoint(project_id, task, str(self.directory(project_id)))
            job = self.get_job(project_id, job_id)
        stopped_before_dispatch = job and job.status == 'interrupted' and job.phase == 'queued' and not job.externalTaskId
        if job and (job.status in {'queued', 'running'} or stopped_before_dispatch) and job_id not in self.committing:
            task = self.task(job)
            if stopped_before_dispatch:
                task['errorDetails'] = None
            task.update(status='cancelled', recovery=self._persisted_recovery(task, str(self.directory(project_id))), resumeAllowed=False)
            self.checkpoint(project_id, task, str(self.directory(project_id)))
        self.cancelled.discard(job_id)

    async def start(self, *, workshop=None):
        for project in self.projects.list_projects()['projects']:
            snapshot = self.projects.snapshot(project['id'])
            if workshop and snapshot.editorDocuments:
                await asyncio.to_thread(workshop.recover_interrupted_runs, snapshot.editorDocuments)
            for job in snapshot.jobs:
                if job.status in {'queued', 'running', 'interrupted'} or job.status == 'failed' and job.resumeAllowed:
                    if job.cancelRequested:
                        await self.cancel(project['id'], str(job.id), None)
                    elif self._undispatched(job):
                        await self._resume_accepted_job(project['id'], str(job.id))
                    else:
                        await self.recover(project['id'], str(job.id))

    async def close(self):
        await asyncio.gather(*(task for _, task in self.accepting.values()), return_exceptions=True)
        workers = list(self.jobs.values())
        for worker in workers:
            if not any(key in self.committing and value is worker for key, value in self.jobs.items()):
                worker.future.cancel()
        await asyncio.gather(*(w.future for w in workers), return_exceptions=True)
        await asyncio.gather(*list(self.dispatch_cleanup), return_exceptions=True)
        await self.downloads.close()
