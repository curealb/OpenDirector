"""Isolated browser fixture API; never points at the user's projects or models.

PYTHONPATH=packages/core/src:apps/api/src python tests/browser/creation_server.py
"""
import argparse
import asyncio
from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
import tempfile
import subprocess
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException, Request
import httpx
from PIL import Image
import uvicorn

from opendirector.application.creation.creation_generation import CreationGeneration
from opendirector.domain.projects import ProjectError, identifier
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.ports.execution import report_generation_activity
from opendirector_api.main import create_app
from opendirector.application.media_tools.tool_operations import TOOLS, Output
from opendirector.domain.providers.capabilities import Segment, MediaResult
from opendirector.integrations.model_adapters import OpenAIImages, VllmOmniSegmentation
from opendirector.integrations.providers import GenerationProviders


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--port', type=int, default=8019)
parser.add_argument('--root', type=Path)
parser.add_argument('--empty-models', action='store_true', help='Start a fresh local-editing fixture without model configurations')
parser.add_argument('--assistant-fixture', action='store_true', help='Use a gated assistant response without a real model')
parser.add_argument('--http-generation-fixture', action='store_true',
                    help='Use real generation adapters against loopback HTTP test servers only')
parser.add_argument('--workshop-fixture', action='store_true', help='Mock workshop analysis and generation while processing real media')
args = parser.parse_args()
root = (args.root or Path(tempfile.mkdtemp(prefix='opendirector-creation-'))).resolve()
if root.parent != Path(tempfile.gettempdir()).resolve() or not root.name.startswith('opendirector-creation-'):
    parser.error('Browser fixtures require an opendirector-creation-* directory directly under the system temp directory')
store = LocalProjects(root)
configs = ModelConfigs(root)
# These configurations use the in-process adapters below and have no HTTP
# capability service. Keep their checks explicit so they do not occupy the
# bounded query workers used by a browser test's real capability fixture.
if not args.empty_models:
    if not configs.list():
        for kind in ('agent', 'image'):
            configs.save(kind, 'http://127.0.0.1:12345/v1', f'fixture-{kind}', '',
                         connection_type='self_hosted', protocol='openai', auth_mode='none', capability_auto_check=False)

    # Test-only adapters let the real preview and tool services exercise owned
    # assets, model selection and cancellation without contacting a GPU endpoint.
    if not any(model['kind'] == 'vision' for model in configs.list()):
        configs.save('vision', 'http://127.0.0.1:12345/v1', 'facebook/sam3', '',
                     connection_type='self_hosted', protocol='vllm_omni', auth_mode='none', capability_auto_check=False)
    if not any(model['modelId'] == 'Qwen/Qwen-Image-2.1' for model in configs.list()):
        configs.save('image', 'http://127.0.0.1:12345/v1', 'Qwen/Qwen-Image-2.1', '',
                     connection_type='self_hosted', protocol='openai', auth_mode='none', capability_auto_check=False)

if args.workshop_fixture:
    configs.save('agent', 'http://127.0.0.1:12345/v1', 'workshop-multimodal', '', connection_type='self_hosted', protocol='openai', auth_mode='none', input_modalities=['text', 'image'], capability_auto_check=False)
    configs.save('video', 'http://127.0.0.1:12345/v1', 'FastH3-workshop-fixture', '', connection_type='self_hosted', protocol='vllm_omni', auth_mode='none', video_adapter='fasth3_dual', capability_auto_check=False)
    from opendirector.integrations.model_adapters import OpenAIChat
    async def workshop_chat(self, config, request):
        import json
        instruction = request.messages[0]['content'][0]['text']
        if '\nWorkshop prompt writer: ' in instruction:
            payload = json.loads(instruction.split('\nVerified input:\n', 1)[1])
            if 'beatOrder' in payload:
                if 'proposal' in payload:
                    return json.dumps(dict(issues=[], conflict=False))
                return json.dumps(dict(traits=['Short hair'] * payload['targetCount'],
                    composition='Keep the original shot.',
                    beats=[' '.join(entry.get('required', [])) + ' Keep the original action.' for entry in payload['beatOrder']]))
            if '\nWorkshop prompt writer: h3\n' in instruction:
                return payload['draft']
            direction = '原位替换可见外观，保留原动作和镜头。' if 'Simplified Chinese' in instruction else 'Replace visible appearance in place and preserve the source action and camera.'
            keyframe = '\nWorkshop prompt writer: keyframe\n' in instruction
            return json.dumps(dict(directions=[dict(id=entry['id'], direction=direction,
                **({'people': {track['label']: direction for track in entry['tracks']}} if keyframe else {}))
                for entry in payload['entries']]))
        mappings = json.loads(instruction.split('User mapping: ', 1)[1])
        chinese = 'values in Chinese' in instruction
        groups = [[m['sourceObjectId'] for m in mappings]] if len({m['targetCharacterId'] for m in mappings}) > 1 else []
        draft = next((part['text'] for part in request.messages[0]['content'] if part.get('text', '').startswith('User video prompt draft:')), '')
        edits = 'Keep the source action and camera.' if 'Keep the source action and camera.' in draft else ''
        return json.dumps(dict(objects=[dict(sourceObjectId=m['sourceObjectId'], targetCharacterId=m['targetCharacterId'], anchorIds=[a['id'] for a in m['anchors']], sourceDescription='选框中的原人物' if chinese else 'Selected person in the anchor rectangle', targetDescription='参考图中的目标人物' if chinese else 'Target character in the reference image', temporalObservations=[]) for m in mappings], samePersonGroups=groups, preservationRules=[], unresolvedIssues=[], draftEdits=edits))
    OpenAIChat.chat = workshop_chat
selection_gate = asyncio.Event()
selection_gate.set()
selection_calls, image_edit_calls = [], []
selection_active = 0


async def fixture_segment(self, config, request):
    global selection_active
    selection_calls.append(dict(concept=request.concept, boxes=request.boxes))
    selection_active += 1
    try:
        await selection_gate.wait()
        await asyncio.sleep(.01)
        with Image.open(BytesIO(request.image)) as image:
            width, height = image.size
        boxes = request.boxes or ((width * .05, height * .1, width * .45, height * .9),
                                  (width * .55, height * .1, width * .95, height * .9))
        results = []
        for box in boxes:
            box = tuple(round(value) for value in box)
            mask = Image.new('L', (width, height), 0)
            mask.paste(255, box)
            out = BytesIO()
            mask.save(out, 'PNG')
            results.append(Segment(out.getvalue(), box, .9))
        return results
    finally:
        selection_active -= 1


async def fixture_image_edit(self, config, request, **kwargs):
    image_edit_calls.append(dict(modelId=config['modelId'], references=len(request.references), prompt=request.prompt))
    out = BytesIO()
    Image.new('RGB', (request.width, request.height), 'red').save(out, 'PNG')
    return MediaResult(out.getvalue(), 'png')


VllmOmniSegmentation.segment = fixture_segment
OpenAIImages.image = fixture_image_edit


async def happywan_video(config, task, submitted):
    remote = str(uuid4())
    result = 'https://93.184.216.34/video.mp4'

    async def respond(request):
        if request.url.host == '93.184.216.34':
            assert 'authorization' not in request.headers
            clip = await asyncio.to_thread(subprocess.check_output, [
                'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=24',
                '-t', '4', '-c:v', 'libx264', '-threads', '1', '-movflags', 'frag_keyframe+empty_moov',
                '-f', 'mp4', 'pipe:1'])
            return httpx.Response(200, content=clip)
        if request.method == 'POST':
            body = json.loads(request.content)
            assert body['model'] == 'happywan-prime'
            params = body['parameters']
            assert (params['resolution'], params['dynamic_range'], params['ratio']) == ('4K', 'hdr', 'DCI')
            return httpx.Response(200, json=dict(output=dict(task_id=remote)))
        assert request.url.path.endswith('/' + remote)
        return httpx.Response(200, json=dict(output=dict(task_id=remote, task_status='SUCCEEDED', video_url=result)))

    return await GenerationProviders(None, httpx.MockTransport(respond)).generate(config, task, submitted)


async def runninghub_video(config, task, submitted):
    """Exercise the RunningHub adapter without sending requests outside this process."""
    remote_id = str(uuid4())
    size = None

    async def respond(request):
        nonlocal size
        if request.method == 'GET':
            assert request.url.host == '93.184.216.34' and 'authorization' not in request.headers
            video = await asyncio.to_thread(subprocess.check_output, [
                'ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc2=s={size}:r=10',
                '-t', '3', '-c:v', 'libx264', '-preset', 'ultrafast', '-threads', '1',
                '-movflags', 'frag_keyframe+empty_moov', '-f', 'mp4', 'pipe:1'])
            return httpx.Response(200, content=video, headers={'Content-Type': 'video/mp4'})
        body = json.loads(request.content)
        if request.url.path == '/openapi/v2/query':
            assert body['taskId'] == remote_id
            return httpx.Response(200, json=dict(taskId=remote_id, status='SUCCESS',
                results=[dict(url='https://93.184.216.34/video.mp4', outputType='mp4')]))
        if request.url.path == '/openapi/v2/kling-v4.5-preview/text-to-video':
            assert body['duration'] == '3' and body['resolution'] == '480p'
            size = '854x480'
        else:
            assert request.url.path == '/openapi/v2/kling-v4.5-preview/draft-to-video'
            assert body['taskId'] and not {'prompt', 'duration', 'resolution'} & body.keys()
            size = '1920x1080'
        return httpx.Response(200, json=dict(taskId=remote_id, status='RUNNING'))

    adapter = GenerationProviders(None, httpx.MockTransport(respond), poll_interval=0)
    return await adapter.generate(config, task, submitted)


class FixtureProvider:
    def __init__(self):
        self.gate = asyncio.Event()
        self.gate.set()
        self.gate_video_only = False
        self.fail_next_video_submit = None
        self.fail_next_image = False
        self.next_image_color = None
        self.calls = []

    def validate(self, kind, config):
        if kind not in {'text', 'image', 'video', 'audio'}:
            raise ProjectError('Unsupported fixture generation kind')

    async def generate(self, config, task, submitted, *, result_ready=None):
        self.calls.append(dict(id=task['id'], kind=task['kind'], referenceIds=task['referenceIds'], parameters=task['parameters']))
        if task['kind'] == 'video' and self.fail_next_video_submit:
            from opendirector.integrations.generation_errors import provider_failure, transport_failure
            failure = self.fail_next_video_submit
            self.fail_next_video_submit = None
            if failure == 'referenceImage':
                raise provider_failure({'error': {'code': 'InputImageSensitiveContentDetected.PolicyViolation'}},
                                       stage='submit', http_status=400)
            raise transport_failure('submit', timeout=True)
        if args.workshop_fixture:
            await submitted('workshop-fixture-'+task['id'])
            report_generation_activity()
        elif config.get('protocol') not in {'happywan_video', 'runninghub'}:
            await submitted('fixture-'+task['id'])
            report_generation_activity()
        if not self.gate_video_only or task['kind'] == 'video':
            await self.gate.wait()
        await asyncio.sleep(.2)
        if task['kind'] == 'image' and self.fail_next_image:
            self.fail_next_image = False
            raise ProjectError('Fixture image failure')
        if config.get('protocol') == 'happywan_video':
            return await happywan_video(config, task, submitted)
        if config.get('protocol') == 'runninghub':
            return await runninghub_video(config, task, submitted)
        if task['kind'] == 'text':
            return 'md', ('Fixture generated: ' + task['prompt']).encode('utf-8')
        if task['kind'] == 'video':
            data = await asyncio.to_thread(lambda: subprocess.run(
                ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=96x64:r=10',
                 '-t', str(task['parameters'].get('duration', 4)) if args.workshop_fixture else '1', '-c:v', 'libx264', '-threads', '1', '-pix_fmt', 'yuv420p',
                 '-movflags', 'frag_keyframe+empty_moov', '-f', 'mp4', 'pipe:1'], capture_output=True, check=True).stdout)
            return 'mp4', data
        if task['kind'] == 'audio':
            data = await asyncio.to_thread(lambda: subprocess.run(
                ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=8000',
                 '-t', '0.3', '-threads', '1', '-c:a', 'pcm_s16le', '-f', 'wav', 'pipe:1'], capture_output=True, check=True).stdout)
            return 'wav', data
        image = BytesIO()
        size = tuple(map(int, task['parameters']['size'].split('x'))) if config['modelId'] == 'parameters-image' or args.workshop_fixture else (320, 240)
        color = self.next_image_color or 'purple'
        self.next_image_color = None
        Image.new('RGB', size, color).save(image, 'PNG')
        return 'png', image.getvalue()

    async def cancel(self, config, external_task_id):
        return None


provider = FixtureProvider()
http_generation_calls = []
if args.http_generation_fixture:
    from opendirector.application.creation import creation_generation

    class HttpFixtureProvider(GenerationProviders):
        """Exercise request preparation and saved remote IDs with a local test service."""
        def __init__(self, media):
            super().__init__(media, poll_interval=.05)

        def validate(self, kind, config):
            target = urlsplit(config['url'])
            if target.scheme != 'http' or target.hostname != '127.0.0.1':
                raise ProjectError('HTTP browser fixtures require a loopback test service')
            super().validate(kind, config)

        async def generate(self, config, task, submitted, *, result_ready=None, recovery_cache=None,
                           extra_ready=None):
            self.validate(task['kind'], config)
            http_generation_calls.append(dict(id=task['id'], kind=task['kind']))
            return await super().generate(config, task, submitted, result_ready=result_ready,
                                          recovery_cache=recovery_cache, extra_ready=extra_ready)

    # Preserve the runtime's ProviderMedia wiring for frozen continuation inputs.
    creation_generation.GenerationProviders = HttpFixtureProvider
assistant_gate = asyncio.Event()
assistant_gate.set()
assistant_contexts = []
if args.assistant_fixture:
    from opendirector.agent.gateway import ToolGateway
    from opendirector_api import agent

    async def fixture_agent(self, run):
        assistant_contexts.append(run.messages)
        if run.runtime == 'codex' and not run.runtime_model:
            yield {'type': 'model', 'model': 'gpt-fixture'}
        prompt = run.messages[-1]['content'].partition('\n')[0]
        if run.mode == 'ask' or prompt in {'自动询问时长', '自动分步验收'} or run.task_stage in {'resuming', 'executing'}:
            gateway = ToolGateway(self.business, run)
            try:
                plan = run.current_plan
                if (run.task_stage == 'planning' and prompt.startswith('分步验收')) or (
                    run.task_stage == 'running' and prompt == '自动分步验收'
                ):
                    saved = await gateway.call('plan', 'update_plan', {
                        'summary': '分步验收', 'steps': ['写入分镜', {'content': '检查结尾', 'kind': 'inspection'}],
                    })
                    assert saved.error is None, saved.error
                    plan = saved.value['task']['plan']
                    yield {'type': 'task', 'task': saved.value['task']}
                    if run.task_stage == 'planning':
                        return
                if run.task_stage == 'planning' and prompt == '请改版计划':
                    await assistant_gate.wait()
                    result = await gateway.call('plan', 'update_plan', {
                        'summary': '已保留自定义结尾并改版计划。', 'steps': ['写入结尾'],
                    })
                    assert result.error is None
                elif run.task_stage in {'planning', 'running'} or (
                    run.task_stage == 'executing' and plan['summary'] == '分步验收'
                ):
                    if run.task_stage == 'executing' or prompt == '自动分步验收':
                        await assistant_gate.wait()
                        step = plan['steps'][0]
                        result = await gateway.call(f"cli:{step['operationId']}", 'execute_command', {
                            'type': 'asset.writeText', 'payload': {'name': 'story.md', 'text': 'Storyboard'},
                        })
                        assert result.error is None, result.error
                        yield {'type': 'delta', 'text': f"执行模型 {run.model_selections['image']}"}
                    multi = prompt.startswith('多选时长')
                    result = await gateway.call('question', 'ask_user', {'questions': [{
                        'id': 'duration', 'question': '请选择时长', 'multiSelect': multi,
                        'options': [
                            {'id': str(i), 'label': f'{i} 秒', 'impact': f'方案 {i} 的时长'} for i in range(1, 9)
                        ] if multi else [
                            {'id': '8', 'label': '8 秒', 'impact': '节奏紧凑'},
                            {'id': '15', 'label': '15 秒', 'impact': '节奏舒缓'},
                        ],
                    }]})
                    assert result.error is None
                    yield {'type': 'decision', 'decision': result.value['decision'], 'task': result.value['task']}
                    await assistant_gate.wait()
                elif run.task_stage == 'resuming' and run.current_plan and run.current_plan['summary'] == '分步验收':
                    yield {'type': 'delta', 'text': f"续跑模型 {run.model_selections['image']}"}
                    await assistant_gate.wait()
                    result = await gateway.call('revision', 'update_plan', {'summary': '重新写入分镜'})
                    assert result.error is not None
                elif run.task_stage == 'resuming':
                    assert '12 秒，自定义结尾' in run.messages[-1]['content']
                    result = await gateway.call('plan', 'update_plan', {'summary': '按 12 秒，自定义结尾制定计划。'})
                    assert result.error is None
                    yield {'type': 'delta', 'text': '按 12 秒，自定义结尾制定计划。'}
                elif run.task_stage == 'executing' and plan['summary'] == '已保留自定义结尾并改版计划。':
                    await assistant_gate.wait()
                    step = run.current_plan['steps'][0]
                    result = await gateway.call(f"cli:{step['operationId']}", 'execute_command', {
                        'type': 'asset.writeText', 'payload': {'name': 'ending.md', 'text': 'Ending'},
                    })
                    assert result.error is None, result.error
                    yield {'type': 'delta', 'text': '已写入结尾。'}
                elif run.task_stage == 'executing':
                    yield {'type': 'delta', 'text': '已开始按确认计划执行。'}
                    await assistant_gate.wait()
                    step = run.current_plan['steps'][0]
                    result = await gateway.call(f"cli:{step['operationId']}", 'execute_command', {
                        'type': 'artifact.publish',
                        'payload': {'path': 'missing.txt', 'name': 'missing.txt', 'expectedKind': 'text'},
                    })
                    assert result.error is not None and result.retryable, result
            finally:
                await gateway.close()
            return
        if prompt == '工作区拒绝测试':
            from opendirector.agent.deepseek import access_failure
            raise access_failure(run.work_directory(), 'dsh_workspace_denied')
        if '读取本轮附件' in run.messages[-1]['content']:
            gateway = ToolGateway(self.business, run)
            try:
                documents = []
                for ref in run.turn_references:
                    if ref.asset.kind != 'file':
                        continue
                    result = await gateway.call(str(ref.id), 'read', {'path': f"asset:{ref.asset.assetId}"})
                    text = result.error or result.value.get('text')
                    if not result.error and (not text or result.value.keys() & {'tables', 'imageAnchors', 'headings'}):
                        text = json.dumps(result.value, ensure_ascii=False)
                    documents.append(f'{ref.name}: {text}')
                yield {'type': 'delta', 'text': '\n'.join(documents)}
            finally:
                await gateway.close()
            return
        if prompt.startswith('Canvas link: '):
            target = prompt.partition('Canvas link: ')[2].strip()
            yield {'type': 'delta', 'text': f'Here it is: [Linked item]({target})'}
            await assistant_gate.wait()
            return
        if prompt == 'Result card: timeline':
            # A timeline-only delivery uses the same command and run ledger as an Agent turn.
            editor_id, item_id = str(uuid4()), str(uuid4())
            project_id = str(run.project_id)
            gateway = ToolGateway(self.business, run)
            try:
                submitted = await gateway.call('result-card-timeline', 'execute_command', {
                    'type': 'creation.batch', 'expectedVersions': [],
                    'payload': {'operations': [
                        {'type': 'editor.create', 'payload': {'document': {
                            'id': editor_id, 'projectId': project_id, 'kind': 'timeline',
                            'data': {'fps': 24, 'width': 128, 'height': 96, 'tracks': [
                                {'id': 'visual', 'kind': 'visual', 'title': 'Agent cut track', 'clips': []},
                            ]},
                        }}},
                        {'type': 'canvas.show', 'payload': {'item': {
                            'id': item_id, 'projectId': project_id, 'kind': 'timeline', 'title': 'Agent cut',
                            'binding': {'role': 'editor', 'objectRef': {'id': editor_id, 'kind': 'timeline'}},
                        }}},
                    ]},
                })
                if submitted.error:
                    raise ProjectError(submitted.error)
                yield {'type': 'delta', 'text': 'Timeline created.'}
            finally:
                await gateway.close()
            return
        if prompt in {'Result card: if_current', 'Result card: candidate_only'}:
            # The model response is scripted. The job, provenance, persisted result
            # and adoption all go through the normal Agent command gateway.
            snapshot = self.business.projects.snapshot(run.project_id)
            [spec] = snapshot.generationSpecs
            [item] = snapshot.canvasItems
            gateway = ToolGateway(self.business, run)
            try:
                submitted = await gateway.call('result-card-image', 'execute_command', {
                    'type': 'generation.submit',
                    'expectedVersions': [
                        {'objectType': 'generation_spec', 'id': str(spec.id), 'revision': spec.revision},
                        {'objectType': 'canvas_item', 'id': str(item.id), 'revision': item.revision},
                    ],
                    'payload': {'specId': str(spec.id), 'expectedSpecRevision': spec.revision,
                                'originItemId': str(item.id), 'adoptionPolicy': prompt.split(': ')[1]},
                })
                if submitted.error:
                    raise ProjectError(submitted.error)
                yield {'type': 'delta', 'text': 'Image requested.'}
            finally:
                await gateway.close()
            return
        if prompt == '测试停止后的进程清理':
            from opendirector.agent.process import ProcessCleanupError
            yield {'type': 'delta', 'text': '已收到创作要求。'}
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise ProcessCleanupError() from None
        if prompt == '建议回复验收':
            yield {'type': 'delta', 'text': (
                '- 展开海边重逢的完整分镜\n'
                '- 换一个安静克制的结尾\n'
                '- 补一版黄昏海边的视觉参考\n'
                f'- {"补充整份分镜的镜头和对白" * 8}\n\n'
                '[opendirector-replies]: #'
            )}
            await assistant_gate.wait()
            return
        yield {'type': 'delta', 'text': '已收到创作要求。'}
        await assistant_gate.wait()
        yield {'type': 'delta', 'text': '这是隔离测试回复。'}

    agent.AgentRuntimes.stream = fixture_agent
    agent.runtime_available = lambda runtime: runtime in {'default', 'codex'}
tool_gate = asyncio.Event()
tool_gate.set()
tool_calls = []
tool_outcome = 'succeeded'


async def fixture_outpaint(context):
    outcome = tool_outcome
    tool_calls.append(len(tool_calls) + 1)
    await context.progress('Fixture tool waiting')
    await tool_gate.wait()
    if outcome == 'failed':
        raise ProjectError('Fixture tool failed')
    outputs = []
    for color in (['purple', 'orange'] if outcome == 'multiple' else ['purple']):
        out = BytesIO()
        Image.new('RGB', (96, 64), color).save(out, 'PNG')
        outputs.append(Output('image', out.getvalue(), 'png', 'Fixture tool result ' + color))
    return outputs


# Only this isolated executable substitutes a recipe; no model endpoint is used.
TOOLS['outpaint'] = replace(TOOLS['outpaint'], requires=lambda _: (), recipe=fixture_outpaint)
batch_dispatch_gates = {}
recover_generation = CreationGeneration.recover


async def recover_with_dispatch_gate(self, project_id, job_id, *args, **kwargs):
    hold = batch_dispatch_gates.get(str(project_id))
    if hold is not None:
        await asyncio.wait_for(hold.wait(), 20)
        batch_dispatch_gates.pop(str(project_id), None)
        raise ProjectError('fixture: first dispatch failed before launch', 503)
    return await recover_generation(self, project_id, job_id, *args, **kwargs)


CreationGeneration.recover = recover_with_dispatch_gate
creation_projects_instances = []
creation_projects_init = CreationProjects.__init__

def capture_creation_projects(self, *args, **kwargs):
    creation_projects_init(self, *args, **kwargs)
    creation_projects_instances.append(self)

CreationProjects.__init__ = capture_creation_projects
app = create_app(store, generation_provider=None if args.http_generation_fixture else provider)


@app.get('/api/creation-test-health')
def health():
    return dict(isolated=True, provider='fixture', root=str(root),
                calls=http_generation_calls if args.http_generation_fixture else provider.calls, toolCalls=tool_calls,
                selectionCalls=selection_calls, selectionActive=selection_active, imageEditCalls=image_edit_calls,
                assistantFixture=args.assistant_fixture, assistantContexts=assistant_contexts,
                httpGenerationFixture=args.http_generation_fixture)


@app.post('/api/creation-test-assistant-gate')
async def gate_assistant(request: Request):
    options = await request.json()
    if options.get('open') is True:
        assistant_gate.set()
        if options.get('once'):
            assistant_gate.clear()
    else:
        assistant_gate.clear()
    return dict(open=assistant_gate.is_set())


@app.post('/api/creation-test-legacy-projects')
async def legacy_fixture(request: Request):
    import json
    import os
    from opendirector.domain.projects import project_name
    value = await request.json()
    project_id, name = identifier(value['id']), project_name(value['name'])
    projects_root = os.path.realpath(str(root / 'projects'))
    target = os.path.normpath(os.path.join(projects_root, name))
    if not target.startswith(projects_root + os.sep):
        raise HTTPException(status_code=400, detail='Invalid project name')
    directory = Path(target)
    directory.mkdir(parents=True, exist_ok=False)
    (directory / 'project.json').write_text(json.dumps(dict(formatVersion=1, id=project_id, name=name)))
    (directory / 'conversation.json').write_text('{"version":1,"messages":[],"draft":"preserve"}')
    return dict(id=project_id, name=name, path=str(directory))


@app.post('/api/creation-test-gate')
async def gate(request: Request):
    value = await request.json()
    provider.gate_video_only = value.get('videoOnly') is True
    if value.get('failNextImage') is True:
        provider.fail_next_image = True
    if value.get('imageColor') in {'purple', 'orange', 'blue', 'green'}:
        provider.next_image_color = value['imageColor']
    if args.workshop_fixture and value.get('failVideoSubmit'):
        provider.fail_next_video_submit = value['failVideoSubmit']
    if value.get('open') is True:
        provider.gate.set()
    else:
        provider.gate.clear()
    return dict(open=provider.gate.is_set())


@app.post('/api/creation-test-activity')
async def test_activity(request: Request):
    value = await request.json()
    project_id, job_id = str(value['projectId']), str(value['jobId'])
    activity = {}
    if value.get('stage') in {'queued', 'running'}:
        activity['stage'] = value['stage']
    if isinstance(value.get('confirmedAt'), int):
        activity['confirmedAt'] = value['confirmedAt']
    activity_store = creation_projects_instances[-1].execution.activity
    if activity:
        activity_store[(project_id, job_id)] = activity
    else:
        activity_store.pop((project_id, job_id), None)
    app.state.event_hub.publish_job_activity(project_id, job_id, activity or None)
    return {'ok': True}


@app.post('/api/creation-test-dispatch-gate')
async def gate_dispatch(request: Request):
    value = await request.json()
    project_id = identifier(value['projectId'])
    if value.get('release') is True:
        if project_id in batch_dispatch_gates:
            batch_dispatch_gates[project_id].set()
    else:
        batch_dispatch_gates[project_id] = asyncio.Event()
    return {'ok': True}


@app.post('/api/creation-test-selection-gate')
async def gate_selection(request: Request):
    if (await request.json()).get('open') is True:
        selection_gate.set()
    else:
        selection_gate.clear()
    return dict(open=selection_gate.is_set())


@app.post('/api/creation-test-tool-gate')
async def gate_tool(request: Request):
    global tool_outcome
    value = await request.json()
    if value.get('outcome') in {'succeeded', 'failed', 'multiple'}:
        tool_outcome = value['outcome']
    if value.get('open') is True:
        tool_gate.set()
    else:
        tool_gate.clear()
    return dict(open=tool_gate.is_set())


print('Isolated browser fixture root:', root, flush=True)
uvicorn.run(app, host='127.0.0.1', port=args.port)
