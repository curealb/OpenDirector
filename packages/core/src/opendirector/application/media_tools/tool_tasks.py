"""Durable canvas AI tool tasks: catalog, submission, progress, cancellation.

Tasks resolve each capability a recipe needs to a configured model through the
adapter registry; recipes and this service never branch on model or protocol.
Results are stored as project assets; the canvas places them as linked nodes.
"""

import asyncio
from contextlib import AsyncExitStack, ExitStack
from opendirector.ports.execution import provider_slot
import base64
from dataclasses import replace
from datetime import datetime, timezone
from uuid import UUID, uuid5

from PIL import Image

from opendirector.application.media_tools.tool_operations import TOOLS, Source, ToolContext, select_image_objects
from opendirector.application.providers.tool_models import tool_model_setup
from opendirector.application.providers.model_availability import ModelAvailability, tool_request
from opendirector.application.media_tools.tool_image_inputs import image_execution, image_request_parameters, local_image_resize, validate_image_sources
from opendirector.domain.providers.capabilities import LABELS
from opendirector.domain.providers.capability_messages import MissingToolModelError
from opendirector.domain.media.image_inputs import image_input_policy
from opendirector.domain.generation import GenerationError
from opendirector.domain.projects import ProjectError, identifier
from opendirector.ports.gateway import gateway
from opendirector.integrations.http_settings import MODEL_JOB_CONTEXT
from opendirector.integrations.model_adapters import adapter_for, capabilities_of
from opendirector.media import processing as media
from opendirector.media.filenames import with_extension
from opendirector.media.async_work import blocking
from .tool_task_lifecycle import ToolTaskLifecycle, ToolTaskWriteRejected
from .tool_video_inputs import video_execution

ACTIVE = {'queued', 'running'}
MAX_SOURCES = 20


class _MissingToolModelRejected(MissingToolModelError, ToolTaskWriteRejected):
    pass


def _now():
    return datetime.now(timezone.utc).isoformat()


def _model_label(config):
    return config['modelId'].rsplit('/', 1)[-1] or config['modelId']


def output_item_id(task, index, kind):
    canvas = task.get('canvas') or {}
    if task.get('tool') == 'audio-transcribe' and canvas.get('targetKind') == 'text' and index > 0:
        return None
    outputs = task.get('outputs', [])
    if index < len(outputs) and outputs[index].get('canvasItemId'):
        return outputs[index]['canvasItemId']
    if index == 0 and canvas.get('targetNodeId') and canvas.get('targetKind') == kind:
        return canvas['targetNodeId']
    return str(uuid5(UUID(task['id']), f'canvas-output-{index}'))


def matches_tool_task_submission(task: dict, request: dict) -> bool:
    return (
        task['tool'] == request['tool']
        and task['sourceAssetIds'] == [str(item) for item in request.get('sourceAssetIds') or []]
        and task['parameters'] == (request.get('parameters') or {})
        and task.get('maskAssetId') == (str(request['maskAssetId']) if request.get('maskAssetId') else None)
        and task.get('annotationAssetId') == (str(request['annotationAssetId']) if request.get('annotationAssetId') else None)
        and task.get('boxes', []) == (request.get('boxes') or [])
        and task.get('canvas') == request.get('canvas')
        and task.get('draftBinding') == request.get('draft')
        and task.get('requestedModelConfigIds', task.get('modelConfigIds', {})) == (request.get('modelConfigIds') or {})
    )


def reconcile_tool_task_publication(projects, task, operation_id):
    publication = task.get('publicationOperations', {}).get(str(operation_id))
    if publication is None:
        return None
    if command_id := publication['commandId']:
        try:
            receipt = projects.receipt(task['projectId'], UUID(command_id))
        except ProjectError as error:
            if error.status != 404:
                raise
            return 'rejected', task
        if receipt.status not in {'applied', 'noop'}:
            return 'rejected', task
    outputs = [
        {**output, 'canvasItemId': item_id}
        for output, item_id in zip(task['outputs'], publication['canvasItemIds'], strict=True)
    ]
    return 'placed', {**task, 'placement': 'placed', 'outputs': outputs}


class ToolTasks(ToolTaskLifecycle):
    def __init__(self, store, configs, assets, *, transport=None, poll_interval=3, concurrency=2, projects, availability=None):
        self.store, self.configs, self.assets = store, configs, assets
        self.transport, self.poll_interval = transport, poll_interval
        self.jobs: dict[tuple[str, str], asyncio.Task] = {}
        self.model_jobs = {}
        self.limit = asyncio.Semaphore(concurrency)
        self.previews = asyncio.Semaphore(2)
        self.media = asyncio.Semaphore(concurrency)
        self.projects = projects
        self.availability = availability or ModelAvailability(configs)
        self.accepting = set()
        self._init_lifecycle()

    # Capabilities -------------------------------------------------------------

    def providers(self) -> dict[str, list[dict]]:
        """Configured models per capability, in settings order."""
        served: dict[str, list[dict]] = {}
        for config in self.configs.list():
            for capability in sorted(capabilities_of(config)):
                served.setdefault(capability, []).append(config)
        return served

    def _transcription_candidates(self, configs):
        candidates = []
        for config in configs:
            try:
                managed = self.configs.running_check(config['id']) is not None
            except ProjectError as error:
                if error.code != 'local_model_stopped':
                    raise
                continue
            private = self.configs.resolve(config['id'], config['kind'])
            decision = self.availability.decision(private, tool_request(private, 'audio.transcribe'))
            if decision['status'] != 'unavailable':
                candidates.append(dict(config, availability=decision, ready=managed or decision['status'] == 'available'))
        return sorted(candidates, key=lambda item: not item['ready'])

    def catalog(self):
        served = self.providers()
        transcription = self._transcription_candidates(served.pop('audio.transcribe', []))
        if transcription:
            served['audio.transcribe'] = transcription
        tools = []
        for spec in TOOLS.values():
            needs = spec.requires({})
            missing = [item for item in needs if item not in served]
            # The panel must open before its chosen dimensions determine
            # whether multi-size needs an image editor or only local resizing.
            local_path = spec.id == 'multi-size'
            entry = {'id': spec.id, 'requires': [{'capability': item, 'label': LABELS[item]} for item in needs],
                     'available': spec.recipe is not None and (local_path or not missing), 'parametersConfirmed': spec.recipe is not None,
                     'fields': list(spec.fields), 'note': spec.note,
                     'models': {item: [{'id': config['id'], 'label': _model_label(config)} for config in served.get(item, [])] for item in needs}}
            for capability, choices in entry['models'].items():
                for choice in choices:
                    config = next(item for item in served[capability] if item['id'] == choice['id'])
                    if capability == 'audio.transcribe':
                        choice.update(ready=config['ready'], availability=config['availability'])
                        continue
                    private = self.configs.resolve(config['id'], config['kind'])
                    request = tool_request(private, capability)
                    if request:
                        choice['availability'] = self.availability.decision(private, request)
                if not local_path and choices and all(item.get('availability', {}).get('status') == 'unavailable' for item in choices):
                    selected = next(item for item in served[capability] if item['id'] == choices[0]['id'])
                    private = self.configs.resolve(selected['id'], selected['kind'])
                    try:
                        self.availability.require(private, tool_request(private, capability))
                    except ProjectError as error:
                        entry.update(available=False, reason=str(error), reasonCode=choices[0]['availability']['reasonCode'])
            if spec.recipe is None or (missing and not local_path):
                entry['reason'] = f"需要接入具备「{'、'.join(LABELS[item] for item in missing or needs)}」能力的模型。"
                entry.pop('reasonCode', None)
            tools.append(entry)
        selection = {'available': 'image.segment' in served}
        if not selection['available']:
            selection['reason'] = '接入图像分割模型后可自动识别选区；仍可手动画选区。'
        return {'modelSetup': tool_model_setup(served),
                'capabilities': {item: [{'id': config['id'], 'label': _model_label(config)} for config in configs]
                                 for item, configs in served.items()}, 'tools': tools, 'selectionPreview': selection,
                'availabilityRevision': self.availability.list()['revision']}

    def _model(self, capability, chosen):
        candidates = self.providers().get(capability, [])
        if capability == 'audio.transcribe' and not chosen:
            candidates = self._transcription_candidates(candidates)
        public = next((item for item in candidates if item['id'] == chosen), None) if chosen else (candidates[0] if candidates else None)
        if public is None:
            raise MissingToolModelError(capability)
        config = self.configs.resolve(public['id'], public['kind'], require_running=True)
        return config, adapter_for(config, self.transport, self.poll_interval)

    async def _preview_call(self, config, call):
        async with AsyncExitStack() as slots:
            try:
                async with asyncio.timeout(3):
                    await slots.enter_async_context(provider_slot(self.projects.execution, config))
            except TimeoutError:
                raise ProjectError('模型正在处理其他请求，请稍后重试。', 409, code='model_busy') from None
            return await call()

    async def selection_preview(self, project_id, value, session):
        try:
            await asyncio.wait_for(self.previews.acquire(), timeout=3)
        except TimeoutError:
            raise ProjectError('模型正在处理其他请求，请稍后重试。', 409, code='model_busy') from None
        try:
            return await self._selection_preview(project_id, value, session)
        finally:
            self.previews.release()

    async def _selection_preview(self, project_id, value, session):
        """Transient masks for one owned source asset; never creates tasks or output assets."""
        source_id = identifier(str(value['sourceAssetId']))

        def read():
            directory = self._directory(project_id, session)
            records = self.assets._records(directory, project_id)
            if source_id not in records or records[source_id]['kind'] != 'image':
                raise ProjectError('来源图片不存在，请重新上传。', 409)
            return media.open_image(self.assets.read_bytes(project_id, source_id, local=False))

        image = await asyncio.to_thread(read)
        config, adapter = self._model('image.segment', value.get('modelConfigId'))

        async def segment(request):
            return await self._preview_call(config, lambda: adapter.segment(config, request))

        async def progress(_):
            pass

        chat = None
        if self.providers().get('text.chat'):
            async def chat(request):
                chat_config, chat_adapter = self._model('text.chat', None)
                prepared = await asyncio.to_thread(self.availability.prepare, chat_config)
                current, _ = self._model('text.chat', chat_config['id'])
                self.availability.require(current, tool_request(current, 'text.chat', actual=True), prepared)
                return await self._preview_call(chat_config, lambda: chat_adapter.chat(chat_config, request))

        context = ToolContext(sources=[], mask=None, boxes=[], parameters={}, image_model=None, video_model=None,
                              progress=progress, segment_model=segment, chat_model=chat)
        instances = await select_image_objects(context, image, value.get('prompt', ''), value.get('boxes') or [])

        def encode():
            result = []
            for index, (mask, score, label, box) in enumerate(instances):
                # White paint on transparency matches editor masks; grayscale PNGs
                # would otherwise cover the whole image when drawn into an RGBA canvas.
                rgba = Image.new('RGBA', image.size, (255, 255, 255, 0))
                rgba.putalpha(mask)
                result.append({'id': str(index), 'label': label, 'score': score,
                               'box': {'x': box[0], 'y': box[1], 'width': box[2] - box[0], 'height': box[3] - box[1]},
                               'maskDataUrl': 'data:image/png;base64,' + base64.b64encode(media.png(rgba)).decode()})
            return {'sourceAssetId': source_id, 'width': image.width, 'height': image.height, 'instances': result}
        return await asyncio.to_thread(encode)

    # Storage -------------------------------------------------------------------

    def _folder(self, directory, *, create=True):
        folder = gateway().child(directory, 'tool-tasks')
        if create:
            folder.mkdir(exist_ok=True)
        return folder

    def _directory(self, project_id, session=None):
        path, manifest = self.projects._published_manifest(project_id)
        self.projects._current(None, project_id, path, manifest)
        if session is not None:
            with self.store.lease_db_read() as db:
                self.projects._lease(db, project_id, path, session)
        return path

    def _read_directory(self, project_id):
        path, manifest = self.projects._published_manifest(project_id)
        self.projects._current(None, project_id, path, manifest)
        return path

    def list(self, project_id):
        folder = self._folder(self._read_directory(project_id), create=False)
        tasks = [self._read_task(project_id, gateway().child(folder, path.name)) for path in folder.glob('*.json')]
        return sorted(tasks, key=lambda task: (task['createdAt'], task['id']), reverse=True)

    def placement(self, project_id, task_id, state, session, *, policy="if_current", operation_id=None):
        # Serialize acknowledgement with task writes/project moves. This never
        # adopts a GenerationSpec result or changes a terminal execution state.
        with self.projects._tool_lock(project_id):
            try:
                self._directory(project_id, session)
                task = self.get(project_id, task_id)
            except ProjectError as error:
                raise ToolTaskWriteRejected(str(error), error.status, code=error.code) from error
            if task['status'] in {'failed', 'cancelled', 'interrupted'} and state == 'unplaced':
                return self._settle_terminal(project_id, task_id, session)
            explicit_retained = (state == 'placed' and policy == 'explicit' and task.get('outputs')
                                 and task['status'] in {'failed', 'cancelled', 'interrupted'} and task.get('localState') == 'stopped')
            if task['status'] != 'succeeded' and not explicit_retained:
                raise ToolTaskWriteRejected('工具任务尚未完成。', 409)
            if task.get('placement') == 'placed' and policy != 'explicit':
                return task
            if state == 'placed':
                from .creation_tool_drafts import publish_outputs
                recovered = reconcile_tool_task_publication(self.projects, task, operation_id) if operation_id else None
                if recovered is not None and recovered[0] == 'placed':
                    _, task = recovered
                else:
                    state = publish_outputs(self, task, session, policy, operation_id=operation_id)
                return self._change(project_id, task_id, {'placement': state, 'outputs': task['outputs']})
            return self._change(project_id, task_id, {'placement': state, 'outputs': task['outputs']}, session=session)

    def _settle_terminal(self, project_id, task_id, session=None):
        # An accepted tool's canvas target remains visible as the place where
        # the attempt failed. Only settle result placement in the ledger.
        with self.projects._tool_lock(project_id):
            directory = self._directory(project_id, session)
            task = gateway().read_json(gateway().child(self._folder(directory), task_id + '.json'))
            if task['status'] in {'failed', 'cancelled', 'interrupted'} and task.get('placement') == 'pending':
                task = self._change(project_id, task_id, {'placement': 'unplaced'}, session=session)
            return task

    def _write(self, directory, task):
        gateway().write_json(gateway().child(self._folder(directory), task['id'] + '.json'), task)

    def _write_with_lease(self, directory, task, session=None):
        if session is not None:
            with self.store.lease_db_write() as db:
                self.projects._lease(db, task['projectId'], directory, session)
                self._write(directory, task)
            return
        self._write(directory, task)

    def get(self, project_id, task_id, session=None):
        identifier(project_id)
        identifier(task_id)
        directory = (self._read_directory(project_id) if session is None
                     else self._directory(project_id, session))
        path = gateway().child(self._folder(directory, create=False), task_id + '.json')
        return self._read_task(project_id, path, session)

    def _read_task(self, project_id, path, session=None):
        identifier(path.stem)
        if not path.is_file():
            raise ProjectError('工具任务不存在。', 404)
        task = gateway().read_json(path)
        for index, output in enumerate(task.get('outputs', [])):
            # Canvas items and assets occupy different project identities.
            output.setdefault('canvasItemId', output_item_id(task, index, output['kind']))
        if task['status'] == 'succeeded' and task.get('tool') in {
                'video-matting', 'video-depth-capture', 'video-structure-reference', 'video-mask-composite', 'video-blockout'}:
            task['videoRole'] = 'other'
            if task['tool'] == 'video-matting' and task['parameters'].get('background') == 'mask':
                task['videoRole'] = 'mask'
            elif task['tool'] == 'video-depth-capture':
                task['videoRole'] = 'depth'
        if 'sourceFingerprint' not in task and task.get('sourceAssetIds'):
            records = self.assets._records(path.parent.parent, project_id)
            source = records.get(task['sourceAssetIds'][0], {})
            task.update(sourceFingerprint=source.get('fingerprint'), sourceKind=source.get('kind'))
        return task

    # Submission ----------------------------------------------------------------

    def _prepare(self, project_id, value, session):
        # Snapshot validation and accepted ledger publication share the project
        # lock. A source cannot be replaced between checking and acceptance.
        with self.projects._tool_lock(project_id):
            try:
                initial = self._prepare_locked(project_id, value, session, inspect=True)
            except MissingToolModelError as error:
                raise _MissingToolModelRejected(error.capability) from error
            except ProjectError as error:
                raise ToolTaskWriteRejected(str(error), error.status, code=error.code) from error
        if isinstance(initial, tuple):
            return initial  # A replay does not query or reaccept its frozen job.
        uses_mask = (value.get('tool') == 'inpainting-remove' or
                     value.get('tool') == 'smart-edit' and (value.get('parameters') or {}).get('editMode', 'combined') != 'annotation')
        if uses_mask and value.get('maskAssetId'):
            source = self.assets.assets.get(project_id, value['sourceAssetIds'][0])
            # Decode outside the storage transaction; freeze_inputs rechecks the
            # immutable asset identities and matching dimensions before acceptance.
            media.mask_from(self.assets.read_bytes(project_id, value['maskAssetId']),
                            (source.metadata.width, source.metadata.height))
        selected = {capability: config for capability, config in initial.items()
                    if tool_request(config, capability) is not None}
        prepared = dict(zip(selected, self.availability.prepare_many(selected.values()), strict=True))
        inputs = None
        if not initial and self.projects.media_bindings is not None:
            from opendirector.application.library.creation_assets import CreationAssets
            inputs = CreationAssets(self.projects)
            ids = [*value['sourceAssetIds'], value.get('maskAssetId'), value.get('annotationAssetId')]
            inputs.prepare_references(self.projects.snapshot(project_id), {UUID(str(item)) for item in ids if item})
        extra = {'inputs': inputs} if inputs is not None else {}
        with self.projects._tool_lock(project_id), self.projects._publication_lock(project_id):
            return self._prepare_locked(project_id, value, session, prepared=prepared, **extra)

    def _prepare_locked(self, project_id, value, session, *, inspect=False, prepared=None, inputs=None):
        if self.closing:
            raise ProjectError('工具服务正在关闭，请稍后查询原任务。', 503)
        self._ensure_owner()
        identifier(project_id)
        task_id = identifier(str(value['id']))
        spec = TOOLS.get(value.get('tool'))
        if spec is None:
            raise ProjectError('未知工具。', 422)
        if spec.recipe is None:
            raise ProjectError(f"该工具需要接入具备「{'、'.join(LABELS[item] for item in spec.requires({}))}」能力的模型。", 409)
        parameters = value.get('parameters') or {}
        if spec.id == 'video-compress':
            from .tool_video_compression import compression_preset
            compression_preset(parameters)
            if len(value.get('sourceAssetIds') or []) != 1:
                raise ProjectError('压缩时请选择一个视频。', 422, code='video_compression_source')
        mask_id = identifier(str(value['maskAssetId'])) if value.get('maskAssetId') else None
        annotation_id = identifier(str(value['annotationAssetId'])) if value.get('annotationAssetId') else None
        needs = spec.requires(parameters)
        if spec.id == 'cutout' and not mask_id:
            needs = ('image.segment',) if 'image.segment' in self.providers() else ('image.cutout',)
        chosen = value.get('modelConfigIds') or {}
        source_ids = [identifier(str(item)) for item in value.get('sourceAssetIds') or []]
        if not source_ids or len(source_ids) > MAX_SOURCES or len(set(source_ids)) != len(source_ids):
            raise ProjectError('请提供 1–20 个不重复的来源素材。', 422)
        if spec.source_count is not None and len(source_ids) != spec.source_count:
            message = ('遮罩合成需要按顺序提供内容视频和遮罩视频。' if spec.id == 'video-mask-composite'
                       else f'「{spec.id}」需要且只需要一个来源视频。')
            raise ProjectError(message, 422, code='tool_source_count')
        directory = self._directory(project_id, session)
        path = gateway().child(self._folder(directory), task_id + '.json')
        if path.is_file():
            existing = gateway().read_json(path)
            if not matches_tool_task_submission(existing, value):
                raise ToolTaskWriteRejected('工具任务标识已使用。', 409)
            return existing, directory, None
        records = self.assets._records(directory, project_id)
        for asset_id in [*source_ids, *([mask_id] if mask_id else []), *([annotation_id] if annotation_id else [])]:
            if asset_id not in records:
                raise ProjectError('来源素材不存在，请重新上传后提交。', 409)
        if spec.sources == ('image',):
            validate_image_sources(spec.id, [records[asset_id] for asset_id in source_ids])
        if records[source_ids[0]]['kind'] not in spec.sources:
            if spec.source_count is not None:
                raise ProjectError('来源素材类型与工具不匹配。', 422, code='tool_source_kind')
            raise ProjectError('来源素材类型与工具不匹配。', 422)
        if spec.source_count is not None and any(records[asset_id]['kind'] not in spec.sources for asset_id in source_ids):
            raise ProjectError('来源素材类型与工具不匹配。', 422, code='tool_source_kind')
        if mask_id and records[mask_id]['kind'] != 'image':
            raise ProjectError('选区必须是图片。', 422)
        if annotation_id and records[annotation_id]['kind'] != 'image':
            raise ProjectError('标注必须是图片。', 422)
        if local_image_resize(spec.id, parameters, records[source_ids[0]]):
            needs = ()
        canvas = value.get('canvas')
        if canvas and (len(canvas['sourceNodeIds']) != len(source_ids) or canvas['sourceNodeIds'][0] != canvas['nodeId']):
            raise ProjectError('工具任务的画布来源不匹配。', 422)
        models = {capability: self._model(capability, chosen.get(capability))[0] for capability in needs}
        if spec.id == 'layer-decompose' and self.providers().get('image.edit'):
            models['image.edit'] = self._model('image.edit', chosen.get('image.edit'))[0]
        if needs and self.providers().get('text.chat'):
            models['text.chat'] = self._model('text.chat', chosen.get('text.chat'))[0]
        if inspect:
            return models
        from opendirector.application.library.creation_assets import MAX_IN_MEMORY_INPUT_BYTES
        from .creation_tool_drafts import freeze_inputs
        frozen = freeze_inputs(
            self, project_id, value,
            inputs=None if models else inputs,
            max_input_bytes=None if (models or spec.id == 'video-compress') else MAX_IN_MEMORY_INPUT_BYTES,
        )
        image_policy, image_plan, video_plan = None, None, None
        image_capability = next((name for name in ('image.edit', 'image.cutout', 'image.generate') if name in models), None)
        if image_capability is not None:
            image_policy = (image_input_policy(models[image_capability]) if image_capability == 'image.generate'
                            else self.availability.image_execution_policy(models[image_capability]))
            if image_capability != 'image.edit':
                image_policy = {**image_policy, 'nativeMask': None}
            image_plan = image_execution(spec.id, parameters, records[source_ids[0]], has_mask=bool(mask_id),
                                         has_annotation=bool(annotation_id), policy=image_policy)
            if image_capability == 'image.generate':
                image_plan['roles'] = []
        for capability, config in list(models.items()):
            request = tool_request(config, capability, actual=True)
            if request is None:
                continue
            parameters_to_check = [{}]
            if capability in {'video.first_frame', 'video.edit'}:
                video_plan = video_execution(spec.id, parameters, records[source_ids[0]],
                                             adapter=adapter_for(config), capability=capability)
                if video_plan is not None:
                    parameters_to_check = video_plan['requests']
            if capability == image_capability:
                counts = {'text': 1, 'image': sum(role in {'image', 'annotation'} for role in image_plan['roles'])}
                if image_plan['mode'] == 'native_mask':
                    counts['mask_image'] = 1
                    if 'reference' in image_plan['roles']:
                        counts['reference_image'] = 1
                request = replace(request, inputs=frozenset(counts), input_counts=tuple(counts.items()))
                painter = adapter_for(config, image_policy=image_policy)
                parameters_to_check = image_request_parameters(spec.id, parameters, [records[item] for item in source_ids],
                    image_plan, adapter=painter, capability=capability, policy=image_policy) or [{}]
                contract = self.availability.request_constraints(config, request)
                if contract is not None:
                    image_policy['requestConstraints'] = contract.model_dump(mode='json', exclude_none=True)
            if capability not in (prepared or {}):
                raise ProjectError('能力检查期间模型服务已变化，请重新提交。', 409, code='capability_connection_changed')
            self.availability.assert_identity(config, prepared[capability])
            for actual in parameters_to_check:
                actual_request = replace(request, parameters=tuple(actual.items())) if actual else request
                if capability in {'text.chat', 'image.edit'} and capability not in needs:
                    if self.availability.decision(config, actual_request)['status'] == 'unavailable':
                        del models[capability]
                        break
                else:
                    self.availability.require(config, actual_request)
        task = {'schemaVersion': 1, 'id': task_id, 'projectId': project_id, 'tool': spec.id, 'status': 'queued', 'phase': '排队中',
                'sourceAssetIds': source_ids, 'maskAssetId': mask_id, 'annotationAssetId': annotation_id,
                'boxes': value.get('boxes') or [], 'parameters': parameters,
                'modelConfigIds': {item: config['id'] for item, config in models.items()},
                'modelSnapshots': {item: {key: val for key, val in config.items() if key not in {'apiKey', 'nextLabsToken', 'capabilityAutoCheck', 'availability'}} for item, config in models.items()}, 'requestedModelConfigIds': chosen, 'requires': list(needs),
                'outputs': [], 'error': None, 'createdAt': _now(), 'finishedAt': None,
                'revision': 1, 'workerId': self.worker_id, 'localState': 'active',
                'cancelRequested': False, 'modelCalls': [],
                'canvas': canvas, 'sourceFingerprint': records[source_ids[0]]['fingerprint'],
                'sourceKind': records[source_ids[0]]['kind'], 'placement': 'pending'}
        task.update(frozen)
        if spec.id == 'layer-decompose':
            task['backgroundCompletion'] = 'model' if 'image.edit' in models else 'transparent'
        if image_policy is not None and image_capability in models:
            task.update(imageExecutionPolicy=image_policy, imageExecution=image_plan)
        if video_plan is not None:
            task['videoExecution'] = video_plan
        self._write_with_lease(directory, task, session=session)
        return task, directory, records

    async def submit(self, project_id, value, session):
        key = (project_id, identifier(str(value['id'])))
        self.accepting.add(key)
        async def accept():
            try:
                task, directory, records = await blocking(self._prepare, project_id, value, session)
                if records is not None and key not in self.jobs:
                    job = asyncio.create_task(self._run(task, directory, records))
                    self.jobs[key] = job
                    self.model_jobs[key] = set(task['modelConfigIds'].values())
                    def finished(done):
                        if self.jobs.get(key) is done:
                            self.jobs.pop(key, None)
                            self.model_jobs.pop(key, None)
                    job.add_done_callback(finished)
                return task
            finally:
                self.accepting.discard(key)
        pending = asyncio.create_task(accept())
        self.admissions.add(pending)
        def accepted(done):
            self.admissions.discard(done)
            if not done.cancelled():
                done.exception()
        pending.add_done_callback(accepted)
        return await asyncio.shield(pending)

    async def _update(self, directory, task, **changes):
        def save():
            with self.projects._tool_lock(task['projectId']):
                current = self.get(task['projectId'], task['id'])
                if current['status'] in {'succeeded', 'failed', 'cancelled', 'interrupted'} and changes.get('status') in ACTIVE:
                    return current
                if changes.get('status') == 'succeeded' and current.get('cancelRequested'):
                    return current
                return self._change(task['projectId'], task['id'], changes)
        current = await blocking(save)
        task.clear()
        task.update(current)
        if task['status'] in {'failed', 'cancelled', 'interrupted'}:
            task.update(await blocking(self._settle_terminal, task['projectId'], task['id']))

    async def _run(self, task, directory, records):
        spec = TOOLS[task['tool']]
        trace_token = MODEL_JOB_CONTEXT.set((str(task['projectId']), str(task['id'])))
        try:
            async with self.limit if task['modelConfigIds'] else self.media:
                current = self.get(task['projectId'], task['id'])
                if self.closing or current.get('cancelRequested') or current['status'] not in ACTIVE:
                    raise asyncio.CancelledError()
                await self._update(directory, task, status='running', phase='准备素材')

                def read(asset_id):
                    record = records[asset_id]
                    data = self.assets.read_bytes(task['projectId'], asset_id, local=not task['modelConfigIds'])
                    return Source(record['kind'], data, record['name'])
                with ExitStack() as workspace_stack:
                    if task['tool'] == 'video-compress' and not task['modelConfigIds']:
                        work = workspace_stack.enter_context(media.Workspace())
                        snapshot = self.projects.snapshot(task['projectId'])

                        def stage(index, asset_id):
                            record = records[asset_id]
                            asset = self.assets.assets._asset(snapshot, asset_id)
                            target = work.path / f'source-{index}'
                            self.assets.assets.copy_input(snapshot, asset, target)
                            return Source(record['kind'], b'', record['name'], path=target)

                        sources = await blocking(lambda: [stage(index, item) for index, item in enumerate(task['sourceAssetIds'])])
                    else:
                        sources = await blocking(lambda: [read(item) for item in task['sourceAssetIds']])
                    mask = (await blocking(read, task['maskAssetId'])).data if task['maskAssetId'] else None
                    annotation = (await blocking(read, task['annotationAssetId'])).data if task.get('annotationAssetId') else None

                    async def progress(message):
                        await self._update(directory, task, phase=message)

                    def frozen_model(capability):
                        if capability == 'image.edit' and task.get('backgroundCompletion') == 'transparent':
                            raise ProjectError('本次拆分保留透明背景。', 409)
                        config, adapter = self._model(capability, task['modelConfigIds'].get(capability))
                        frozen = task.get('modelSnapshots', {}).get(capability)
                        if frozen and any(config.get(key) != frozen.get(key) for key in ('id', 'modelId', 'url', 'protocol', 'connectionType', 'videoAdapter')):
                            raise ProjectError('已接受工具任务的模型配置已变化，请新建尝试。', 409)
                        config = {**frozen, 'apiKey': config.get('apiKey', '')} if frozen else config
                        if capability in {'image.edit', 'image.generate', 'image.cutout'}:
                            adapter = adapter_for(config, self.transport, self.poll_interval,
                                                  image_policy=task.get('imageExecutionPolicy'),
                                                  legacy_image_policy=task.get('imageExecutionPolicy') is None)
                        return config, adapter

                    async def image_model(request):
                        config, adapter = frozen_model('image.edit' if request.image is not None else 'image.generate')
                        return await self._model_call(task, 'image.edit' if request.image is not None else 'image.generate',
                            lambda _: adapter.image(config, request))

                    async def video_model(request, submitted):
                        capability = 'video.first_frame' if request.first_frame is not None else 'video.generate'
                        config, adapter = frozen_model(capability)

                        async def invoke(remember):
                            async def accepted(external_id):
                                await remember(external_id)
                                if submitted:
                                    await submitted(external_id)
                            return await adapter.video(config, request, submitted=accepted)
                        return await self._model_call(task, capability, invoke)

                    async def cutout_model(request):
                        config, adapter = frozen_model('image.cutout')
                        return await self._model_call(task, 'image.cutout', lambda _: adapter.cutout(config, request))

                    async def edit_model(request, submitted):
                        config, adapter = frozen_model('video.edit')

                        return await adapter.edit_video(config, request,
                            remote_job=lambda run: self._model_call(task, 'video.edit', run))

                    async def segment_model(request):
                        config, adapter = frozen_model('image.segment')
                        return await self._model_call(task, 'image.segment', lambda _: adapter.segment(config, request))

                    async def track_model(request):
                        config, adapter = frozen_model('video.matting')
                        return await self._model_call(task, 'video.matting', lambda _: adapter.track(config, request))

                    async def depth_model(request):
                        config, adapter = frozen_model('video.motion_capture')
                        return await self._model_call(task, 'video.motion_capture', lambda _: adapter.depth(config, request))

                    async def camera_model(request):
                        config, adapter = frozen_model('video.camera')
                        return await self._model_call(task, 'video.camera', lambda _: adapter.camera(config, request))

                    async def body_model(request):
                        config, adapter = frozen_model('video.body_capture')
                        return await self._model_call(task, 'video.body_capture', lambda _: adapter.bodies(config, request))

                    async def transcription_model(request):
                        config, adapter = frozen_model('audio.transcribe')
                        return await self._model_call(task, 'audio.transcribe', lambda _: adapter.transcribe(config, request))

                    keeps_layout, edit_max_images = True, 1
                    if 'image.edit' in task['requires']:
                        _, painter = frozen_model('image.edit')
                        keeps_layout = bool(getattr(painter, 'strength', False))
                        edit_max_images = int(getattr(painter, 'max_images', 1))
                    limits = (4.0, 15.0)
                    if 'video.edit' in task['requires']:
                        _, editor = frozen_model('video.edit')
                        limits = (4.0, float(getattr(editor, 'MAX_SECONDS', 15)))
                    chat_model = None
                    if 'text.chat' in task['modelConfigIds']:
                        async def chat_model(request):
                            config, adapter = frozen_model('text.chat')
                            return await self._model_call(task, 'text.chat', lambda _: adapter.chat(config, request))

                    context = ToolContext(sources=sources, mask=mask, boxes=task['boxes'], parameters=task['parameters'],
                                          image_model=image_model, video_model=video_model, progress=progress, cutout_model=cutout_model,
                                          edit_model=edit_model, edit_seconds=limits, chat_model=chat_model,
                                          video_execution=task.get('videoExecution'),
                                          segment_model=segment_model, track_model=track_model, edit_keeps_layout=keeps_layout,
                                          annotation=annotation, edit_max_images=edit_max_images,
                                          native_mask=task.get('imageExecutionPolicy') is not None and task.get('imageExecution', {}).get('mode') == 'native_mask',
                                          segment_available='image.segment' in task['requires'], depth_model=depth_model,
                                          camera_model=camera_model, body_model=body_model, transcription_model=transcription_model)
                    outputs = await spec.recipe(context)

                    async def preserve():
                        await self._update(directory, task, phase='正在保存结果')
                        saved = list(self.get(task['projectId'], task['id'])['outputs'])
                        for index, output in enumerate(outputs):
                            asset_id = str(uuid5(UUID(task['id']), f'output-{index}'))
                            extra = {'path': output.path} if output.path is not None else {}
                            asset = await blocking(
                                self.assets.import_output, task, asset_id,
                                with_extension(output.title, output.suffix), output.data, **extra,
                            )
                            saved.append({name: asset.get(name) for name in ('id', 'kind', 'name', 'type', 'width', 'height', 'durationMs')}
                                         | {'title': output.title, 'canvasItemId': output_item_id(task, index, output.kind)})
                            await self._update(directory, task, outputs=list(saved))
                    saving = asyncio.create_task(preserve())
                    try:
                        await asyncio.shield(saving)
                    except asyncio.CancelledError:
                        await saving
                        raise
                    await self._update(directory, task, status='succeeded', localState='stopped', phase=None, finishedAt=_now())
                    if task.get('cancelRequested'):
                        await self._stopped(task['projectId'], task['id'])
        except asyncio.CancelledError:
            await self._stopped(task['projectId'], task['id'])
            raise
        except ProjectError as failure:
            current = self.get(task['projectId'], task['id'])
            if current.get('cancelRequested'):
                await self._stopped(task['projectId'], task['id'])
            else:
                await self._update(directory, task, status='failed', localState='stopped', phase=None,
                                   error=str(failure), errorDetails={'code': failure.code, 'params': getattr(failure, 'params', {})},
                                   finishedAt=_now())
        except Exception:  # noqa: BLE001 — a recipe bug must still end the task visibly.
            current = self.get(task['projectId'], task['id'])
            if current.get('cancelRequested') or self.closing:
                await self._stopped(task['projectId'], task['id'])
            else:
                await self._update(directory, task, status='failed', localState='stopped', phase=None, error='工具执行出错，请检查素材和参数后重试。', finishedAt=_now())
            raise
        finally:
            MODEL_JOB_CONTEXT.reset(trace_token)
