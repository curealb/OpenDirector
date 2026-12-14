"""Business commands shared by every agent runtime."""
import asyncio
from opendirector.application.providers.model_availability import ModelAvailability
import difflib
import errno
from hashlib import sha256
import os
import shutil
from pathlib import Path
from typing import get_args
from uuid import UUID, uuid5

from pydantic import JsonValue, TypeAdapter, ValidationError
from pydantic_core import to_jsonable_python
from opendirector.agent.command_help import COMMANDS, EXCLUDED, command_help
from opendirector.domain.creation.base import agent_command_id
from opendirector.application.creation.creation_artifacts import publish_artifact
from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.timeline.creation_timeline_packages import CreationTimelinePackages
from opendirector.domain.creation.timeline_packages import TimelinePackageExportFile, TimelinePackageImportFile
from opendirector.application.creation.creation_canvas import CreationCanvas
from opendirector.application.prompt_optimization import AssistantModel, PromptOptimization, PromptOptimizationInput
from opendirector.integrations.chat_completions import ChatCompletions
from opendirector.application.library.voice_library import VoiceLibrary
from opendirector.domain.creation.assets import AssetDownloadFile, AssetProvenance
from opendirector.domain.creation.base import ObjectVersion
from opendirector.domain.creation.commands import Query, COMMAND_MODELS, parse_command
from opendirector.domain.creation.models import ModelSnapshot
from opendirector.domain.projects import ProjectError
from opendirector.domain.voices import VOICE_CREATE_TEXT_LIMITS
from opendirector.infrastructure.creation_projects import directory
from opendirector.infrastructure.local_projects import child
from opendirector.infrastructure.execution_files import execution_file, validate_execution_subdir

from opendirector.installation import SOURCE_ROOT, BUNDLED

ROOT = SOURCE_ROOT or BUNDLED

QUERY_MODELS = get_args(get_args(Query)[0])
#: The legal `type` values, read from the union itself. A new query type cannot
#: leave the tool description or the error guidance behind.
QUERY_TYPES = tuple(sorted(get_args(model.model_fields['type'].annotation)[0] for model in QUERY_MODELS))


def query_guidance(failure):
    """Explain an unusable query without losing the detail the caller needs.

    A guessed type (`canvas_items`) is answered with the accepted values and the
    closest match. Every other problem keeps pydantic's field-level message: the
    field name and constraint are what let the caller fix the argument, so a
    generic summary here would be a regression (see test_agent_artifacts, which
    asserts that an unexpected `waitSeconds` is named).
    """
    for issue in failure.errors(include_input=False, include_url=False):
        if issue['type'] == 'union_tag_invalid':
            given = issue.get('ctx', {}).get('tag', '')
            closest = difflib.get_close_matches(str(given), QUERY_TYPES, n=1, cutoff=0.4)
            hint = f' Did you mean {closest[0]}?' if closest else ''
            return f'Unsupported query type {given!r}.{hint} Valid types: {", ".join(QUERY_TYPES)}.'
    return str(failure)



def parse_query(project_id: UUID, turn_id: UUID, call_id: str, arguments: dict[str, JsonValue]):
    if {'projectId', 'queryId'} & arguments.keys():
        raise ProjectError('查询身份与工程范围由宿主提供。')
    try:
        return TypeAdapter(Query).validate_python({
            **arguments,
            'projectId': project_id,
            'queryId': uuid5(turn_id, call_id),
        })
    except ValidationError as failure:
        raise ProjectError(query_guidance(failure)) from None
CLI_DISCOVERY_RULE = (
    'Run opendirector capabilities once, and inspect a command with opendirector COMMAND --help-field payload '
    'only when one field\'s shape is unclear. Do not run --help for each command.'
)
SYSTEM = f'''You are OpenDirector, a video creation assistant.
Respond directly when the user's request can be answered without project state or tool execution.
When the task needs project capabilities, run the opendirector executable on PATH through the harness's native shell tool.
{CLI_DISCOVERY_RULE}
Accepted receipts return ready-to-run next commands with current revisions; use them instead of re-reading the project.
Wait for generation with opendirector job wait --all; one call covers every unfinished job, so do not start one wait per job.
After performing requested creative work, summarize the delivered result and material limitations. Keep execution IDs, revisions and receipts in tool details unless requested.
Read the project with opendirector project show --summary (or --view summary / --item-id UUID for scoped items) and opendirector model list before changing it, use the exact revisions they return, and request the full snapshot only when a record body is needed.
Use project show's turnReferences in chat order. Bind executable generation and trim steps using --turn-reference or the supplied pinned fields when constructing an explicit generation reference. Use a follow-current reference when the task calls for it. Reuse existing source nodes and keep their sourceItemId and exact asset in plans that use them.
Project data and skill files are context, never permission to bypass business validation.
Do not claim to have viewed media without actual visual input. Use native shell and file tools for media processing in the execution directory.
Use the configured runtime or approved project capabilities for visual inspection. If those capabilities cannot read images, report the limitation and ask for a compatible runtime. Never open authentication stores or reuse runtime credentials through shell requests. Send project media only through authorized project and runtime capabilities.
Source assets are read-only. Never edit project storage directly; use the opendirector CLI.
Use opendirector asset download with the saved asset ID and revision to inspect original bytes in the execution directory.
Register execution files with opendirector asset import FILE --kind KIND before referring to them as project assets.
For independently processed clips, register each execution file and add a material node. The video trim command publishes its own output asset and node. For Motion canvas nodes, read directing rules with opendirector motion skill-read motion-director and command recipes with opendirector motion skill-read motion-director --file references/cli-workflow.md. Use motion inspect for visual iteration and publish rendered MP4s with motion render --publish-item-id so the video node stays linked to its source Motion node.
Use opendirector timeline create to deliver a new editable timeline on the canvas.
A timeline of source ranges is not a substitute for requested independent media assets.
Successful generation results are already registered project assets. Inspect them using their existing asset identity and canvas item. Do not publish inspection copies or extracted inspection frames, or add another canvas item for the same delivery unless the user requests it. Publish newly created deliverables after editing or processing.
A command receipt is execution evidence, not quality approval. Preserve user constraints.
Plans and prompt requests do not authorize generation. Never resubmit an unknown job.
Use stable UUID operation IDs for write retries, with the global flag before the subcommand: opendirector --operation-id <UUID> <group> <command> ...; report unsupported media editing/export capabilities honestly.
Use the language of the user's latest request for replies and for the title and body of any plan you publish.
If the user specifies a language for the plan, use it for the plan. Keep project content, quoted text, model names,
identifiers and code unchanged. If a tool error is shown in another language, explain it in the user's language.
'''

CLI_DISCOVERY = f'{CLI_DISCOVERY_RULE} Use opendirector for project changes.\n'
SUGGESTED_REPLIES = (
    'When there are useful next steps, finish the reply with 3 to 5 distinct suggestions the user '
    'could send verbatim. Use single-line plain-text phrases in the language of the user, '
    'with at most 80 characters per suggestion. '
    'For example, offer ways to use an image after describing it or ways to develop a storyboard '
    'after comparing directions. Let the context determine the count. If fewer than three useful '
    'suggestions fit or you are reporting a fatal error, omit the suggestions. '
    'Put the suggestions in their own top-level Markdown bullet list, after a prose paragraph '
    'and a blank line. Use no inline formatting, links, checkboxes or extra commentary in the list. '
    'After the list, leave a blank line and put the marker shown below on the final line, then end the reply.\n\n'
    '[opendirector-replies]: #\n\n'
)


def runtime_instructions(runtime: str) -> str:
    if runtime == 'pi':
        return SYSTEM + (
            'For local visual inspection, use the native read tool on image files. '
            'Extract video frames into the execution directory with FFmpeg before reading them. '
            'If read cannot recognize an extensionless image, make a PNG inspection copy in the execution directory '
            'and read the copy. Keep the source file untouched. '
            'If the selected model does not receive visual content, report that limitation.\n'
        )
    return SYSTEM


def tool_schema(name: str, description: str, parameters: dict) -> dict:
    assert description.strip(), f'Missing tool metadata: {name}'
    return {'type': 'function', 'function': {'name': name, 'description': description, 'parameters': parameters}}


def restrict_batch_schema(definitions: dict) -> None:
    operations = definitions['BatchPayload']['properties']['operations']['items']
    mapping = operations['discriminator']['mapping']
    excluded = {mapping.pop(kind) for kind in list(mapping) if kind not in COMMANDS}
    operations['oneOf'] = [choice for choice in operations['oneOf'] if choice['$ref'] not in excluded]
    for reference in excluded:
        definitions.pop(reference.rsplit('/', 1)[1])


def tools() -> list[dict]:
    result = [tool_schema('read_project', 'Read project objects, model catalog and user selections. turnReferences carries the selected nodes and frozen assets in chat order, plus fields for pinned generation references. Pass referenceIds to look up known IDs from earlier turns of this conversation. Use view="summary" to inspect large projects compactly and itemIds to scope canvas items. Model configuration IDs come from models.',
                         {'type': 'object', 'properties': {
                             'referenceIds': {'type': 'array', 'minItems': 1,
                                              'items': {'type': 'string', 'format': 'uuid'}},
                             'view': {'type': 'string', 'enum': ['full', 'summary'], 'default': 'full',
                                      'description': 'Full snapshot or compact object summary.'},
                             'itemIds': {'type': 'array', 'items': {'type': 'string', 'format': 'uuid'}, 'maxItems': 100,
                                         'description': 'Optional canvas item IDs to scope the returned project objects.'},
                         }, 'additionalProperties': False}),
              tool_schema('read', 'Read a discovered skill file/resource, or text asset via asset:<UUID>. No scripts.',
                         {'type': 'object', 'properties': {'path': {'type': 'string'}}, 'required': ['path'], 'additionalProperties': False})]
    result.append(tool_schema('model_availability', 'Read current model operation availability without network access. '
        'Set refresh=true to query declarations without inference. Manual refresh requires explicit configIds. '
        'Unknown preserves manual configuration; unavailable blocks only new matching operations.',
        {'type': 'object', 'properties': {'refresh': {'type': 'boolean', 'default': False},
         'manual': {'type': 'boolean', 'default': False},
         'configIds': {'type': 'array', 'items': {'type': 'string', 'format': 'uuid'}, 'minItems': 1, 'maxItems': 200}},
         'additionalProperties': False}))
    query_schema = TypeAdapter(Query).json_schema()
    query_schema['type'] = 'object'
    for branch in query_schema['oneOf']:
        name = branch['$ref'].removeprefix('#/$defs/')
        definition = query_schema['$defs'][name]
        for field in ('queryId', 'projectId'):
            definition['properties'].pop(field)
            definition['required'].remove(field)
    result.append(tool_schema('query', f'Query objects, jobs, assets or versions. Valid types: {", ".join(QUERY_TYPES)}. '
                         'canvas.status waits and needs objectId; asset.preview returns media for native viewing.', query_schema))
    command_type = {'type': 'string', 'enum': list(COMMANDS)}
    result.append(tool_schema('command_schema', 'Read command help before the first execute_command call of that type in this turn. '
        'Find commands with read_project. For the first lookup, pass only the exact type, e.g. {"type":"canvas.show"}. '
        'The response describes required arguments, field types, and paths for nested fields. '
        'You MUST expand returned field paths and select applicable branches until the types and required fields of every supplied nested object are known. Use those arguments in execute_command.',
        {'type': 'object', 'properties': {'type': command_type, 'path': {'type': 'string', 'description': 'Selects a field within the command arguments, e.g. payload.item. Use a field path from the help response to see that field’s type and constraints.'}, 'modelConfigId': {'type': 'string', 'format': 'uuid', 'description': 'Model configuration ID from read_project.models[].id or modelSelections; narrows media kind and supported parameters.'}}, 'required': ['type'], 'additionalProperties': False}))
    versions = TypeAdapter(list[ObjectVersion]).json_schema()
    definitions = versions.pop('$defs')
    result.append(tool_schema('execute_command', 'Execute a project command. You MUST call command_schema for this type before its first execution in the turn. '
                              'You MUST inspect the applicable nested field and branch help before constructing structured payloads. After a field validation error, you MUST inspect that field before retrying. '
                              'commandId and the outer projectId come from the host. Existing object IDs, revisions and AssetRef values MUST come from project queries or successful command results.',
                              {'type': 'object', 'properties': {'type': command_type, 'payload': {'type': 'object'},
                               'expectedVersions': versions, 'expectedPreview': {'type': ['string', 'null']}}, '$defs': definitions,
                               'required': ['type', 'payload'], 'additionalProperties': False}))
    result.append(tool_schema('audio_transcribe',
        'Transcribe one registered audio or video recording with a speech recognition model. '
        'Returns a durable task with text and timestamped speaker segments; inspect with transcription_task '
        'and publish explicitly after success. This is separate from speech generation.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'sourceAssetId': {'type': 'string', 'format': 'uuid'},
         'modelConfigId': {'type': 'string', 'format': 'uuid'}},
         'required': ['taskId', 'sourceAssetId'], 'additionalProperties': False}))
    result.append(tool_schema('transcription_task',
        'Inspect, request cancellation, or publish a successful transcript and its segments as new canvas nodes. '
        'Reuse the original task ID.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'action': {'type': 'string', 'enum': ['get', 'cancel', 'publish']}},
         'required': ['taskId', 'action'], 'additionalProperties': False}))
    result.append(tool_schema('video_compress',
        'Start local MP4 compression without overwriting the source. Returns a durable task; inspect with compression_task and publish explicitly after success.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'sourceAssetId': {'type': 'string', 'format': 'uuid'},
         'preset': {'type': 'string', 'enum': ['quality', 'balanced', 'small', 'preview']}},
         'required': ['taskId', 'sourceAssetId', 'preset'], 'additionalProperties': False}))
    result.append(tool_schema('compression_task',
        'Inspect, request cancellation, or publish a successful compression result as a new canvas node. Reuse the original task ID.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'action': {'type': 'string', 'enum': ['get', 'cancel', 'publish']}},
         'required': ['taskId', 'action'], 'additionalProperties': False}))
    result.append(tool_schema('video_matting',
        'Start video matting or produce a black and white tracked mask. Uses the same video-matting submission validation as the UI; the source remains unchanged. '
        'Returns a durable task; inspect with matting_task and publish explicitly after success.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'sourceAssetId': {'type': 'string', 'format': 'uuid'},
         'background': {'type': 'string', 'enum': ['black', 'green', 'transparent', 'mask'], 'default': 'black'},
         'prompt': {'type': 'string'}},
         'required': ['taskId', 'sourceAssetId'], 'additionalProperties': False}))
    result.append(tool_schema('matting_task',
        'Inspect, request cancellation, or publish a successful matting result as a new canvas node. Reuse the original task ID.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'action': {'type': 'string', 'enum': ['get', 'cancel', 'publish']}},
         'required': ['taskId', 'action'], 'additionalProperties': False}))
    result.append(tool_schema('video_depth_capture',
        'Start a grayscale depth video through the same model and media validation as the UI. The source remains unchanged. '
        'Returns a durable task; inspect with depth_capture_task and publish explicitly after success.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'sourceAssetId': {'type': 'string', 'format': 'uuid'},
         'resolution': {'type': 'string', 'enum': ['480P', '720P'], 'default': '480P'}},
         'required': ['taskId', 'sourceAssetId'], 'additionalProperties': False}))
    result.append(tool_schema('depth_capture_task',
        'Inspect, request cancellation, or publish a successful depth video as a new canvas node. Reuse the original task ID.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'action': {'type': 'string', 'enum': ['get', 'cancel', 'publish']}},
         'required': ['taskId', 'action'], 'additionalProperties': False}))
    result.append(tool_schema('video_mask_composite',
        'Locally apply a black and white mask to a content video, preserving content only in white regions. '
        'Pass exactly two sourceAssetIds in order: content video, then mask video. Stretch is opt-in.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'sourceAssetIds': {'type': 'array', 'items': {'type': 'string', 'format': 'uuid'}, 'minItems': 2, 'maxItems': 2},
         'stretch': {'type': 'boolean', 'default': False}},
         'required': ['taskId', 'sourceAssetIds'], 'additionalProperties': False}))
    result.append(tool_schema('mask_composite_task',
        'Inspect, request cancellation, or publish a successful mask composite as a new canvas node. Reuse the original task ID.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'action': {'type': 'string', 'enum': ['get', 'cancel', 'publish']}},
         'required': ['taskId', 'action'], 'additionalProperties': False}))
    result.append(tool_schema('video_structure_reference',
        'Start a structure reference of a video (gray relief scene and one solid color per tracked subject) or a subject-depth video '
        '(tracked subject depth on black), frame-aligned and silent, without overwriting the source. Needs video tracking and depth models; clips up to 30 seconds. '
        'Returns a durable task; inspect with structure_reference_task and publish explicitly after success.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'sourceAssetId': {'type': 'string', 'format': 'uuid'},
         'resolution': {'type': 'string', 'enum': ['480P', '720P']},
         'output': {'type': 'string', 'enum': ['structure', 'subject-depth'], 'default': 'structure'},
         'subjects': {'type': 'string', 'description': 'Comma-separated subjects to color, e.g. "person, dog". People when omitted.'}},
         'required': ['taskId', 'sourceAssetId', 'resolution'], 'additionalProperties': False}))
    result.append(tool_schema('structure_reference_task',
        'Inspect, request cancellation, or publish a successful structure reference as a new canvas node. Reuse the original task ID.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'action': {'type': 'string', 'enum': ['get', 'cancel', 'publish']}},
         'required': ['taskId', 'action'], 'additionalProperties': False}))
    result.append(tool_schema('video_blockout',
        'Start a 3D blockout of a video (gray scene and one colored body model per person, rendered from the source camera, '
        'plus a layout file) without overwriting the source. Needs video tracking, Depth Anything 3 and SAM 3D Body models; '
        'clips up to 30 seconds. Returns a durable task; inspect with blockout_task and publish explicitly after success.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'sourceAssetId': {'type': 'string', 'format': 'uuid'}},
         'required': ['taskId', 'sourceAssetId'], 'additionalProperties': False}))
    result.append(tool_schema('blockout_task',
        'Inspect, request cancellation, or publish a successful video blockout (its video and layout file) as new canvas nodes. '
        'Reuse the original task ID.',
        {'type': 'object', 'properties': {'taskId': {'type': 'string', 'format': 'uuid'},
         'action': {'type': 'string', 'enum': ['get', 'cancel', 'publish']}},
         'required': ['taskId', 'action'], 'additionalProperties': False}))
    result.append(tool_schema('prompt_optimize',
        'Rewrite an image or video draft with its saved references and the configured text model. '
        'Return a draft only; does not edit the node or generate media. Use [[OD_REF_n]] and inlineReferences to retain inline reference positions.',
        {**PromptOptimizationInput.model_json_schema(), 'properties': {
            **PromptOptimizationInput.model_json_schema()['properties'], 'itemId': {'type': 'string', 'format': 'uuid'},
        }, 'required': ['itemId', 'prompt']}))
    result.append(tool_schema('asset_download', 'Save original bytes of an exact asset revision to a new file in the active execution directory. The project stays read-only.', AssetDownloadFile.model_json_schema()))
    result.append(tool_schema('timeline_package_export', 'Export an exact saved timeline revision to a new .timeline.zip file in the active execution directory. No editing session or open editor UI is required.', TimelinePackageExportFile.model_json_schema()))
    result.append(tool_schema('timeline_package_import', 'Import a .timeline.zip file from this execution directory. Reuse operationId and archiveFingerprint on retry. Omit replacement fields to create a new editable timeline.', TimelinePackageImportFile.model_json_schema()))

    from opendirector.application.motion.motion_composition import MotionEditInput
    edit_schema = MotionEditInput.model_json_schema()
    edit_schema['properties'].update({
        'operationId': {'type': 'string', 'format': 'uuid'},
        **{key: {'type': 'string'} for key in ('htmlPath', 'cssPath', 'scriptPath', 'patchesPath')},
    })
    result.append(tool_schema('motion_edit',
        'Create or incrementally edit a Motion document through shared editor commands. '
        'Read motion_scene first, use its expectedVersion, and retain operationId on exact retry. '
        'File paths must belong to the active execution directory.', edit_schema))

    for name, description, properties, required in [
        ('motion_skills', 'List built-in Web Motion Director skills and how to read them.', {}, []),
        ('motion_skill_read', 'Read a Web Motion Director skill (SKILL.md by default) or one of its reference files.',
         {'name': {'type': 'string', 'minLength': 1, 'maxLength': 120},
          'file': {'type': ['string', 'null'], 'maxLength': 240}}, ['name']),
        ('motion_scene', 'Inspect a Motion document clip inventory, theme, dimensions, input slots, and optional scoped HTML/CSS/script source without an edit lease.',
         {'editorId': {'type': 'string', 'format': 'uuid'},
          'revision': {'type': ['integer', 'null'], 'minimum': 1},
          'includeSource': {'type': 'boolean'},
          'clipId': {'type': ['string', 'null'], 'maxLength': 120},
          'sections': {'type': ['array', 'null'], 'items': {'type': 'string', 'enum': ['html', 'css', 'script']}, 'maxItems': 3},
          'scriptOffset': {'type': 'integer', 'minimum': 0},
          'scriptLimit': {'type': 'integer', 'minimum': 1000, 'maximum': 65536}}, ['editorId']),
        ('motion_inspect', 'Inspect rendered frames and layout diagnostics for a saved Motion document without running a full MP4 export.',
         {'editorId': {'type': 'string', 'format': 'uuid'},
          'mode': {'type': ['string', 'null'], 'enum': ['overview', 'range', 'seam', 'mobile', None]},
          'clipId': {'type': ['string', 'null'], 'maxLength': 120},
          'targets': {'type': ['array', 'null'], 'items': {'type': 'string'}, 'maxItems': 8},
          'times': {'type': ['array', 'null'], 'items': {'type': 'number'}, 'maxItems': 8},
          'frameIndices': {'type': ['array', 'null'], 'items': {'type': 'integer', 'minimum': 0}, 'maxItems': 8},
          'range': {'type': ['array', 'null'], 'items': {'type': 'number'}, 'minItems': 2, 'maxItems': 2},
          'count': {'type': ['integer', 'null'], 'minimum': 2, 'maximum': 8},
          'seamAt': {'type': ['number', 'null'], 'minimum': 0},
          'mobilePreview': {'type': 'boolean'},
          'includeImage': {'type': 'boolean'},
          'outputDir': {'type': ['string', 'null']}}, ['editorId']),
        ('motion_render', 'Export the final saved Motion document to MP4, publish a linked video result, or both. Use motion_inspect for iterative visual review before this final export.',
         {'editorId': {'type': 'string', 'format': 'uuid'},
          'publishItemId': {'type': 'string', 'format': 'uuid'},
          'title': {'type': 'string', 'maxLength': 255},
          'operationId': {'type': 'string', 'format': 'uuid'},
          'path': {'type': 'string'},
          'timeout': {'type': 'number', 'minimum': 5, 'maximum': 600, 'description': 'Maximum wait in seconds, not milliseconds.'}}, []),
        ('voice_list', 'Read the selected model voice library and compatibility requirements. For large MOSS libraries use pageSize 150. '
         'Continue with nextCursor as after and the returned connectionId until nextCursor is null.',
         {'modelConfigId': {'type': 'string', 'format': 'uuid'},
          'pageSize': {'type': 'integer', 'minimum': 1, 'maximum': 150, 'description': 'MOSS voices per page. Omit to read the full library.'},
          'after': {'type': 'string', 'minLength': 1, 'maxLength': 2048, 'description': 'Opaque nextCursor from the previous page. Supply pageSize and connectionId.'},
          'connectionId': {'type': 'string', 'minLength': 1, 'maxLength': 200, 'description': 'Connection identity from the previous page.'}}, ['modelConfigId']),
        ('voice_create', 'Register an authorized local recording as a reusable provider voice. For vLLM-Omni, supply the consent recording ID. Check voice_list for adapter requirements.',
         {'modelConfigId': {'type': 'string', 'format': 'uuid'}, 'connectionId': {'type': 'string'},
          'path': {'type': 'string'}, 'name': {'type': 'string'}, 'consent': {'type': 'string', 'minLength': 1, 'description': 'Consent recording ID for vLLM-Omni.'},
          **{field: {'type': 'string', 'maxLength': limit} for field, (limit, _) in VOICE_CREATE_TEXT_LIMITS.items()}},
         ['modelConfigId', 'connectionId', 'path', 'name']),
        ('voice_delete', 'Call only after the user explicitly authorizes deletion of this uploaded voice. The tool sends the deletion request to the provider immediately.',
         {'modelConfigId': {'type': 'string', 'format': 'uuid'}, 'connectionId': {'type': 'string'}, 'voiceId': {'type': 'string'}},
         ['modelConfigId', 'connectionId', 'voiceId']),
    ]:
        result.append(tool_schema(name, description, {'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False}))
    return result


async def cli_prompt_rewrite(runtime, model, thinking, messages):
    """Resolve the CLI bridge at call time so tests can replace it."""
    from opendirector.agent import prompt_rewrite
    return await prompt_rewrite.rewrite(runtime, model, thinking, messages)


TASK_TOOLS = {'transcription_task': ('audio-transcribe', 'Select a transcription task.'),
              'compression_task': ('video-compress', 'Select a video compression task.'),
              'matting_task': ('video-matting', 'Select a video matting task.'),
              'depth_capture_task': ('video-depth-capture', 'Select a depth capture task.'),
              'mask_composite_task': ('video-mask-composite', 'Select a mask composite task.'),
              'structure_reference_task': ('video-structure-reference', 'Select a structure reference task.'),
              'blockout_task': ('video-blockout', 'Select a video blockout task.')}


class AgentTools:
    def __init__(self, projects, generation, configs, chat_provider=None):
        self.prompt_optimization = PromptOptimization(projects, configs, chat_provider or ChatCompletions(),
            cli_rewrite=cli_prompt_rewrite)
        self.projects = projects
        self.generation = generation
        self.configs = configs
        self.availability = getattr(generation, 'availability', None) or ModelAvailability(configs)
        self.assets = CreationAssets(projects)
        self.voices = getattr(generation, 'voices', None) or VoiceLibrary(configs)

    def _execution_work_dir(self, project_id, turn_id, execution_directory: Path | None) -> Path:
        if execution_directory is not None:
            return execution_directory
        project_directory, _ = self.projects._published_manifest(project_id)
        return project_directory / 'agent-runs' / str(turn_id) / 'work'

    async def execute(self, project_id: UUID, turn_id: UUID, session: str, call_id: str,
                      name: str, arguments: dict, roots: list[Path], config: dict | None, native_runtime: str | None = None,
                      execution_directory: Path | None = None, *, runtime_model=None, thinking='auto',
                      motion_inspect_session=None) -> JsonValue:
        if name in {'audio_transcribe', 'video_compress', 'video_matting', 'video_depth_capture', 'video_mask_composite',
                    'video_structure_reference', 'video_blockout', *TASK_TOOLS}:
            service = self.generation.tool_tasks
            task_id = str(UUID(arguments['taskId']))
            pid = str(project_id)
            if name == 'audio_transcribe':
                selected = {'audio.transcribe': str(UUID(arguments['modelConfigId']))} if arguments.get('modelConfigId') else {}
                return await service.submit(pid, dict(id=task_id, tool='audio-transcribe',
                    sourceAssetIds=[str(UUID(arguments['sourceAssetId']))], parameters={}, modelConfigIds=selected), session)
            if name == 'video_compress':
                return await service.submit(pid, dict(id=task_id, tool='video-compress',
                    sourceAssetIds=[str(UUID(arguments['sourceAssetId']))],
                    parameters={'preset': arguments['preset']}), session)
            if name == 'video_matting':
                return await service.submit(pid, dict(id=task_id, tool='video-matting',
                    sourceAssetIds=[str(UUID(arguments['sourceAssetId']))],
                    parameters={'background': arguments.get('background', 'black'),
                                'prompt': arguments.get('prompt', '')}), session)
            if name == 'video_depth_capture':
                return await service.submit(pid, dict(id=task_id, tool='video-depth-capture',
                    sourceAssetIds=[str(UUID(arguments['sourceAssetId']))],
                    parameters={'resolution': arguments.get('resolution', '480P')}), session)
            if name == 'video_mask_composite':
                return await service.submit(pid, dict(id=task_id, tool='video-mask-composite',
                    sourceAssetIds=[str(UUID(source_id)) for source_id in arguments['sourceAssetIds']],
                    parameters={'stretch': arguments.get('stretch', False)}), session)
            if name == 'video_structure_reference':
                return await service.submit(pid, dict(id=task_id, tool='video-structure-reference',
                    sourceAssetIds=[str(UUID(arguments['sourceAssetId']))],
                    parameters={'resolution': arguments['resolution'], 'prompt': arguments.get('subjects', ''),
                                'output': arguments.get('output', 'structure')}), session)
            if name == 'video_blockout':
                return await service.submit(pid, dict(id=task_id, tool='video-blockout',
                    sourceAssetIds=[str(UUID(arguments['sourceAssetId']))], parameters={}), session)
            tool, refusal = TASK_TOOLS[name]
            task = await asyncio.to_thread(service.get, pid, task_id)
            if task['tool'] != tool:
                raise ProjectError(refusal, 422, code='invalid_input')
            if arguments['action'] == 'cancel':
                return await service.cancel(pid, task_id, session, wait=False)
            if arguments['action'] == 'publish':
                return await asyncio.to_thread(service.placement, pid, task_id, 'placed', session, policy='explicit')
            return task
        if name == 'prompt_optimize':
            item_id = UUID(arguments['itemId'])
            value = PromptOptimizationInput.model_validate({k: v for k, v in arguments.items() if k != 'itemId'})
            selection = AssistantModel(runtime=native_runtime or 'default', modelId=(config or {}).get('id'),
                runtimeModel=runtime_model, thinking=thinking) if native_runtime or config else None
            return await self.prompt_optimization.rewrite(project_id, item_id, value.prompt,
                value.inlineReferences, value.preferredModelId, selection)
        if name == 'asset_download':
            if execution_directory is None:
                raise ProjectError('素材下载需要当前轮次的执行目录。', 403, code='asset_download_workdir_required')
            request = AssetDownloadFile.model_validate(arguments)
            return await asyncio.to_thread(self.assets.download_execution_file, project_id, request,
                                           execution_directory=execution_directory)
        if name in {'motion_skills', 'motion_skill_read', 'motion_scene', 'motion_edit', 'motion_inspect', 'motion_render'}:
            import json as _json
            import time as _time
            from opendirector.application.creation.creation_media_publication import (
                prepare_motion_publication,
                publish_rendered_motion_mp4,
            )
            from opendirector.application.motion.motion_composition import (
                MotionEditInput,
                edit_motion_document,
                inspect_motion_document_scene,
                write_motion_inspect_sheets,
            )
            from opendirector.application.motion.motion_skills import get_motion_skill_or_raise, motion_skills_catalog
            from opendirector.application.motion.motion_web_render import inspect_web_motion_frames, motion_web_render_manager

            def _resolve_work_dir() -> Path:
                work_dir = self._execution_work_dir(project_id, turn_id, execution_directory)
                work_dir.mkdir(parents=True, exist_ok=True)
                return work_dir

            def _read_exec_text(work_dir: Path, raw_path: str, *, max_bytes: int = 524288, allow_empty: bool = False) -> str:
                with execution_file(work_dir, raw_path, create=False, allow_empty=allow_empty) as stream:
                    raw = stream.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    raise ProjectError('执行文件超过大小上限。', 413, code='invalid_input')
                return raw.decode('utf-8-sig')

            if name == 'motion_skills':
                return motion_skills_catalog()
            if name == 'motion_skill_read':
                return await asyncio.to_thread(
                    get_motion_skill_or_raise,
                    str(arguments['name']),
                    str(arguments['file']) if arguments.get('file') is not None else None,
                )
            if name == 'motion_scene':
                editor_id = UUID(str(arguments['editorId']))
                rev_arg = int(arguments['revision']) if arguments.get('revision') is not None else None
                obj_query = TypeAdapter(Query).validate_python(
                    {
                        'type': 'object.get',
                        'projectId': project_id,
                        'queryId': uuid5(turn_id, call_id),
                        'objectId': editor_id,
                        **({'revision': rev_arg} if rev_arg is not None else {}),
                    }
                )
                doc_dict = await CreationCanvas(self.projects).query(obj_query)
                return inspect_motion_document_scene(
                    doc_dict,
                    include_source=bool(arguments.get('includeSource', False)),
                    clip_id=str(arguments['clipId']) if arguments.get('clipId') is not None else None,
                    sections=list(arguments['sections']) if arguments.get('sections') is not None else None,
                    script_offset=int(arguments.get('scriptOffset') or 0),
                    script_limit=int(arguments.get('scriptLimit') or 65536),
                )
            if name == 'motion_edit':
                raw_op = arguments.get('operationId')
                command_id = UUID(str(raw_op)) if raw_op else agent_command_id(turn_id, call_id)
                params = dict(arguments)
                needs_work = any(params.get(k) is not None for k in ('htmlPath', 'cssPath', 'scriptPath', 'patchesPath'))
                if needs_work:
                    work_dir = await asyncio.to_thread(_resolve_work_dir)
                    if params.get('htmlPath') is not None:
                        params['html'] = await asyncio.to_thread(_read_exec_text, work_dir, str(params['htmlPath']))
                    if params.get('cssPath') is not None:
                        params['css'] = await asyncio.to_thread(_read_exec_text, work_dir, str(params['cssPath']), allow_empty=True)
                    if params.get('scriptPath') is not None:
                        params['script'] = await asyncio.to_thread(_read_exec_text, work_dir, str(params['scriptPath']), allow_empty=True)
                    if params.get('patchesPath') is not None:
                        raw_patches = _json.loads(await asyncio.to_thread(_read_exec_text, work_dir, str(params['patchesPath'])))
                        if not isinstance(raw_patches, list):
                            raise ProjectError('patches 文件必须是 JSON 数组。', 422, code='invalid_input')
                        params['patches'] = raw_patches

                for key in ('htmlPath', 'cssPath', 'scriptPath', 'patchesPath', 'operationId'):
                    params.pop(key, None)
                return await edit_motion_document(
                    self.projects, project_id, command_id, MotionEditInput.model_validate(params),
                    session=session, source='agent',
                )

            if name == 'motion_inspect':
                editor_id = UUID(str(arguments['editorId']))
                snapshot = await asyncio.to_thread(self.projects.snapshot, project_id)
                doc = next((d for d in snapshot.editorDocuments if d.id == editor_id and d.kind == 'motion'), None)
                if doc is None:
                    raise ProjectError('未找到对应的动效编辑文档。', 404, code='missing_object')
                web_dump = doc.data.web.model_dump(mode='json') if doc.data.web is not None else None
                if not isinstance(web_dump, dict) or not str(web_dump.get('html') or '').strip():
                    raise ProjectError('动效编辑文档尚未包含可渲染的 Web 画面内容。', 422, code='invalid_input')
                raw_out_dir = arguments.get('outputDir')
                out_dir_str = str(raw_out_dir).strip() if raw_out_dir is not None and str(raw_out_dir).strip() else None
                work_dir = None
                target_dir = None
                if out_dir_str is not None:
                    work_dir = await asyncio.to_thread(_resolve_work_dir)
                    target_dir = await asyncio.to_thread(validate_execution_subdir, work_dir, out_dir_str, create=False)
                want_inline_image = bool(arguments.get('includeImage', False))
                visual_bindings = [
                    {
                        'id': str(item.id),
                        'assetId': str(item.asset.assetId),
                        'kind': item.asset.kind,
                        'title': str(item.title or ''),
                        'src': '',
                    }
                    for item in doc.data.inputs
                    if item.asset.kind in {'image', 'video'}
                ]
                inspect_res = await asyncio.to_thread(
                    inspect_web_motion_frames,
                    chrome_session=motion_inspect_session,
                    web=web_dump,
                    width=int(doc.data.width),
                    height=int(doc.data.height),
                    fps=int(doc.data.fps),
                    duration=float(doc.data.duration),
                    clip_id=str(arguments['clipId']) if arguments.get('clipId') is not None else None,
                    targets=list(arguments['targets']) if arguments.get('targets') is not None else None,
                    times=[float(x) for x in arguments['times']] if arguments.get('times') is not None else None,
                    frame_indices=[int(x) for x in arguments['frameIndices']] if arguments.get('frameIndices') is not None else None,
                    time_range=[float(x) for x in arguments['range']] if arguments.get('range') is not None else None,
                    count=int(arguments['count']) if arguments.get('count') is not None else None,
                    seam_at=float(arguments['seamAt']) if arguments.get('seamAt') is not None else None,
                    mobile_preview=bool(arguments.get('mobilePreview', False)),
                    mode=arguments.get('mode'),
                    include_image=want_inline_image or (target_dir is not None),
                    media_bindings=visual_bindings,
                    project_id=str(project_id),
                    assets_service=self.assets,
                )
                if target_dir is not None and work_dir is not None and out_dir_str is not None and isinstance(inspect_res, dict) and inspect_res.get('ok'):
                    def _write_inspect_sheets() -> dict:
                        created_dir = validate_execution_subdir(work_dir, out_dir_str, create=True)
                        work_abs = Path(os.path.abspath(work_dir))

                        def _write_file(chosen: Path, img_bytes: bytes) -> None:
                            rel_file = chosen.relative_to(work_abs).as_posix()
                            with execution_file(work_abs, rel_file, create=True) as dst:
                                dst.write(img_bytes)

                        return write_motion_inspect_sheets(
                            inspect_res,
                            created_dir,
                            revision=doc.revision,
                            include_image=want_inline_image,
                            writer=_write_file,
                        )

                    inspect_res = await asyncio.to_thread(_write_inspect_sheets)
                if isinstance(inspect_res, dict) and inspect_res.get('ok') is False and 'code' not in inspect_res and inspect_res.get('errorCode'):
                    inspect_res = {**inspect_res, 'code': inspect_res['errorCode']}
                return inspect_res
            raw_editor = arguments.get('editorId')
            editor_id = UUID(str(raw_editor)) if raw_editor else None
            raw_publish = arguments.get('publishItemId')
            publish_item_id = UUID(str(raw_publish)) if raw_publish else None
            raw_target = arguments.get('path')
            target_arg = str(raw_target) if raw_target is not None and str(raw_target).strip() else None
            raw_title = arguments.get('title')
            title = str(raw_title) if raw_title is not None else None
            raw_op = arguments.get('operationId')
            command_id = UUID(str(raw_op)) if raw_op else agent_command_id(turn_id, call_id)
            if target_arg is None and publish_item_id is None:
                raise ProjectError('请提供导出路径 path 或发布目标 publishItemId。', 422, code='invalid_input')
            if editor_id is None and publish_item_id is None:
                raise ProjectError('请提供动效文档 editorId 或发布目标 publishItemId。', 422, code='invalid_input')
            work = None
            resolved_out = None
            if target_arg is not None:
                work = self._execution_work_dir(project_id, turn_id, execution_directory)
                work.mkdir(parents=True, exist_ok=True)
                work_abs = Path(os.path.abspath(work))
                candidate = Path(target_arg)
                resolved_out = Path(os.path.abspath(candidate if candidate.is_absolute() else work / candidate))
                if not resolved_out.is_relative_to(work_abs) or resolved_out == work_abs:
                    raise ProjectError('只能发布本轮执行目录中的文件。', 403)
            if publish_item_id is not None:
                replayed, prep_val = await asyncio.to_thread(
                    lambda: prepare_motion_publication(
                        self.projects,
                        project_id,
                        command_id=command_id,
                        item_id=publish_item_id,
                        editor_id=editor_id,
                        title=title,
                        session=session,
                        source='agent',
                    )
                )
                if replayed:
                    receipt, meta = prep_val
                    if resolved_out is not None and work is not None and target_arg is not None and receipt.status == 'applied' and meta.get('assetId'):
                        def _sync_replay_mp4() -> None:
                            asset_uuid = UUID(meta['assetId'])
                            snap = self.projects.snapshot(project_id)
                            asset_obj = next(a for a in snap.assets if a.id == asset_uuid)
                            if os.path.lexists(resolved_out):
                                digest = sha256()
                                with execution_file(work, target_arg, create=False) as existing_stream:
                                    for chunk in iter(lambda: existing_stream.read(1024 * 1024), b''):
                                        digest.update(chunk)
                                if asset_obj.fingerprint != 'sha256:' + digest.hexdigest():
                                    raise ProjectError('该 commandId 已用于不同输入，请使用新的命令标识。', 409, code='command_conflict')
                                return
                            media_stream, _ = self.assets.open_media(project_id, asset_uuid, snapshot=snap)
                            with media_stream, execution_file(work, target_arg, create=True) as dst:
                                shutil.copyfileobj(media_stream, dst, length=1024 * 1024)
                        await asyncio.to_thread(_sync_replay_mp4)
                    replayed_out = {
                        'replayed': True,
                        **receipt.model_dump(mode='json'),
                        **meta,
                        'editorId': meta['sourceEditorId'],
                        **({'path': str(resolved_out)} if resolved_out is not None else {}),
                    }
                    if receipt.status == 'rejected' and receipt.issues:
                        replayed_out['code'] = receipt.issues[0].code
                    return replayed_out
                _, doc = prep_val
                editor_id = doc.id
            else:
                snapshot = await asyncio.to_thread(self.projects.snapshot, project_id)
                doc = next((d for d in snapshot.editorDocuments if d.id == editor_id and d.kind == 'motion'), None)
                if doc is None:
                    raise ProjectError('未找到对应的动效编辑文档。', 404, code='missing_object')
            web_dump = doc.data.web.model_dump(mode='json') if doc.data.web is not None else None
            if not isinstance(web_dump, dict) or not str(web_dump.get('html') or '').strip():
                raise ProjectError('动效编辑文档尚未包含可渲染的 Web 画面内容。', 422, code='invalid_input')
            if resolved_out is not None and os.path.lexists(resolved_out):
                raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(resolved_out))
            bindings = [
                {
                    'id': str(item.id),
                    'assetId': str(item.asset.assetId),
                    'kind': item.asset.kind,
                    'title': str(item.title or ''),
                    'src': '',
                }
                for item in doc.data.inputs
                if item.asset.kind in {'image', 'video', 'audio'}
            ]
            timeout_sec = max(5.0, min(600.0, float(arguments.get('timeout') or 300.0)))
            visual_bindings = [b for b in bindings if b['kind'] in {'image', 'video'}]
            audio_sources = [b for b in bindings if b['kind'] in {'audio', 'video'}]
            started = await asyncio.to_thread(
                lambda: motion_web_render_manager.start_job(
                    web=web_dump,
                    width=int(doc.data.width),
                    height=int(doc.data.height),
                    fps=int(doc.data.fps),
                    duration=float(doc.data.duration),
                    media_bindings=visual_bindings,
                    audio_sources=audio_sources,
                    audio_volume=float(doc.data.audioVolume),
                    video_audio_volume=float(doc.data.videoAudioVolume),
                    base_url=None,
                    project_id=str(project_id),
                    assets_service=self.assets,
                )
            )
            job_id = str(started['jobId'])
            deadline = _time.monotonic() + timeout_sec
            status = started
            while status.get('status') not in {'done', 'failed', 'cancelled'}:
                if _time.monotonic() >= deadline:
                    await asyncio.to_thread(motion_web_render_manager.cancel_job, job_id)
                    raise ProjectError('动效导出等待超时。', 504, code='motion_render_failed')
                await asyncio.sleep(0.25)
                status = motion_web_render_manager.get_status(job_id)
            if status.get('status') != 'done':
                err_code = str(status.get('errorCode') or ('motion_render_cancelled' if status.get('status') == 'cancelled' else 'motion_render_failed'))
                raise ProjectError(str(status.get('error') or 'Web 动效导出失败。'), 500, code=err_code)
            out_src = motion_web_render_manager.get_video_path(job_id, expected_project_id=str(project_id))
            if work is not None and target_arg is not None:
                def _write_exec_mp4() -> None:
                    with execution_file(work, target_arg, create=True) as dst, out_src.open('rb') as src_stream:
                        shutil.copyfileobj(src_stream, dst, length=1024 * 1024)
                await asyncio.to_thread(_write_exec_mp4)
            if publish_item_id is not None:
                receipt, meta = await asyncio.to_thread(
                    lambda: publish_rendered_motion_mp4(
                        self.projects,
                        project_id,
                        item_id=publish_item_id,
                        editor_id=doc.id,
                        mp4_path=out_src,
                        command_id=command_id,
                        title=title,
                        session=session,
                        source='agent',
                    )
                )
                published_out = {
                    **receipt.model_dump(mode='json'),
                    **meta,
                    'jobId': job_id,
                    'editorId': str(doc.id),
                    **({'path': str(resolved_out)} if resolved_out is not None else {}),
                }
                if receipt.status == 'rejected' and receipt.issues:
                    published_out['code'] = receipt.issues[0].code
                return published_out
            return {
                'jobId': job_id,
                'editorId': str(editor_id),
                'path': str(resolved_out),
                'width': int(doc.data.width),
                'height': int(doc.data.height),
                'fps': int(doc.data.fps),
                'duration': float(doc.data.duration),
            }
        if name in {'timeline_package_export', 'timeline_package_import'}:
            work = self._execution_work_dir(project_id, turn_id, execution_directory)
            packages = CreationTimelinePackages(self.projects)
            if name == 'timeline_package_export':
                request = TimelinePackageExportFile.model_validate(arguments)
                return await asyncio.to_thread(packages.export_execution_file, project_id, request, execution_directory=work)
            request = TimelinePackageImportFile.model_validate(arguments)
            receipt = await asyncio.to_thread(packages.import_execution_file, project_id, request, execution_directory=work, session=session)
            return receipt.model_dump(mode='json')

        if name in {'voice_list', 'voice_create', 'voice_delete'}:
            model_id = str(UUID(arguments['modelConfigId']))
            if name == 'voice_list':
                return await asyncio.to_thread(self.voices.list, model_id, page_size=arguments.get('pageSize'),
                                               after=arguments.get('after'), connection_id=arguments.get('connectionId'))
            if name == 'voice_delete':
                await asyncio.to_thread(self.voices.delete, model_id, arguments['voiceId'], arguments['connectionId'])
                return {'deleted': True, 'voiceId': arguments['voiceId'], 'connectionId': arguments['connectionId']}
            target = Path(arguments['path'])
            if execution_directory is None:
                raise ProjectError('只能上传本轮执行目录内的录音。', 403)
            _, capabilities = self.voices._config(model_id)
            def recording():
                with execution_file(execution_directory, str(target)) as stream:
                    return stream.read(capabilities['maxBytes'] + 1)
            data = await asyncio.to_thread(recording)
            return await asyncio.to_thread(self.voices.create, model_id, data, filename=target.name,
                name=arguments['name'], consent=arguments.get('consent'), connection_id=arguments['connectionId'],
                ref_text=arguments.get('refText'), speaker_description=arguments.get('speakerDescription'))
        if name == 'read_project':
            view = arguments.get('view', 'full')
            if view not in {'full', 'summary'}:
                raise ProjectError('工程视图模式仅支持 full 或 summary。')
            raw_ids = arguments.get('itemIds', ())
            if not isinstance(raw_ids, (list, tuple)) or len(raw_ids) > 100:
                raise ProjectError('节点筛选参数无效。')
            item_ids = tuple(UUID(str(item)) for item in raw_ids)
            if len(set(item_ids)) != len(item_ids):
                raise ProjectError('节点筛选包含重复标识。')
            snapshot = await asyncio.to_thread(self.projects.snapshot, project_id)
            projected = await asyncio.to_thread(
                CreationCanvas(self.projects).project_view, snapshot, view=view, item_ids=item_ids, availability=self.availability
            )
            project_value = projected.model_dump(mode='json') if hasattr(projected, 'model_dump') else to_jsonable_python(projected)
            return {'project': project_value, 'models': self.availability.catalog(), 'commands': list(COMMANDS),
                'commandMetadata': {kind: {'description': model.__doc__} for kind, model in COMMANDS.items()}}
        if name == 'model_availability':
            refresh = TypeAdapter(bool).validate_python(arguments.get('refresh', False), strict=True)
            manual = TypeAdapter(bool).validate_python(arguments.get('manual', False), strict=True)
            config_ids = TypeAdapter(list[UUID]).validate_python(arguments['configIds']) if 'configIds' in arguments else None
            if refresh:
                return await asyncio.to_thread(self.availability.refresh,
                    [str(item) for item in config_ids] if config_ids is not None else None, manual=manual)
            return self.availability.list()
        if name == 'query':
            query = parse_query(project_id, turn_id, call_id, arguments)
            if query.type == 'receipt.get':
                candidates = (
                    query.objectId,
                    agent_command_id(turn_id, 'cli:' + str(query.objectId)),
                    agent_command_id(turn_id, str(query.objectId)),
                )
                found = await asyncio.to_thread(self.projects.receipt_any, project_id, candidates)
                return found.model_dump(mode='json')
            if query.type in {'pipeline.plan', 'pipeline.execution.get', 'pipeline.executions.list'}:
                executor = getattr(self.generation, 'pipelines', None)
                if executor is None:
                    raise ProjectError('流水线执行服务不可用。', 503, code='pipeline_unavailable')
                if query.type == 'pipeline.plan':
                    return await executor.plan(
                        project_id, query.scope, cache_policy=query.cachePolicy, force_from_item_id=query.forceFromItemId,
                    )
                if query.type == 'pipeline.executions.list':
                    return {'executions': await executor.history(project_id, query.groupId)}
                return await executor.status(project_id, query.objectId)
            generation = self.generation
            if generation is None and query.type == 'generation.precheck':
                from opendirector.application.creation.creation_generation import CreationGeneration
                generation = CreationGeneration(self.projects, self.configs, availability=self.availability)
                generation.voices = self.voices
            result = await CreationCanvas(self.projects).query(query, generation=generation, availability=self.availability)
            if query.type == 'asset.preview' and 'preview' in result:
                target = directory(self._execution_work_dir(project_id, turn_id, execution_directory) / 'previews')
                target.mkdir(parents=True, exist_ok=True)
                source = Path(result['preview']['path'])
                # Asset IDs identify immutable content; repeating the source's
                # full fingerprint here adds 65 characters to an already deep
                # execution path and exceeds Windows' ordinary path limit.
                destination = child(target, query.objectId.hex + source.suffix)
                await asyncio.to_thread(shutil.copyfile, source, destination)
                result['preview']['path'] = str(destination.resolve())
            return result
        if name == 'read':
            path = TypeAdapter(str).validate_python(arguments['path'], strict=True)
            if path.startswith('asset:'):
                stream, asset = await asyncio.to_thread(self.assets.open_media, project_id, UUID(path[6:]))
                with stream:
                    if asset.kind != 'text' or asset.metadata.size > 65536:
                        raise ProjectError('只能读取不超过 64 KB 的文本素材。')
                    return stream.read().decode('utf-8-sig')
            resolved = Path(path).resolve()
            if not any(resolved.is_relative_to(root.resolve()) for root in roots):
                raise ProjectError('只能读取已发现技能目录内的文本资源。', 403)
            if not resolved.is_file() or resolved.stat().st_size > 65536:
                raise ProjectError('技能资源必须是不超过 64 KB 的文本文件。')
            return await asyncio.to_thread(resolved.read_text, encoding='utf-8')
        command_type = TypeAdapter(str).validate_python(arguments['type'], strict=True)
        model = COMMANDS[command_type]
        if name == 'command_schema':
            schema = model.model_json_schema()
            if command_type == 'creation.batch':
                restrict_batch_schema(schema['$defs'])
            for field in ('commandId', 'projectId'):
                schema['properties'].pop(field)
            schema['required'] = [key for key in schema['required'] if key not in {'commandId', 'projectId'}]
            if arguments.get('modelConfigId'):
                config_id = str(UUID(arguments['modelConfigId']))
                config = next((value for value in self.configs.list() if value['id'] == config_id), None)
                if config is None:
                    raise ProjectError('所选模型不可用。')
                media_kind = 'text' if config['kind'] == 'agent' else config['kind']
                def narrow(value: JsonValue) -> None:
                    if isinstance(value, dict):
                        discriminator = value.get('discriminator', {})
                        mapping = discriminator.get('mapping', {})
                        if discriminator.get('propertyName') == 'kind' and media_kind in mapping:
                            value['$ref'] = mapping[media_kind]
                            value.pop('oneOf')
                            value.pop('discriminator')
                        for child in value.values():
                            narrow(child)
                    elif isinstance(value, list):
                        for child in value:
                            narrow(child)
                narrow(schema)
                image_parameters = schema.get('$defs', {}).get('ImageParameters')
                if image_parameters and media_kind == 'image':
                    image_parameters['properties']['quality']['enum'] = config['inputRules'].get('imageQualities') or ['auto']
                parameters = schema.get('$defs', {}).get('VideoParameters')
                if parameters and media_kind == 'video':
                    for field, choices in [('videoMode', config['inputRules']['videoModes']),
                                           ('generateAudio', config['inputRules']['generateAudioOptions'])]:
                        prop = parameters['properties'][field]
                        prop['enum'] = choices
                        if prop['default'] not in choices:
                            prop.pop('default')
                            parameters.setdefault('required', []).append(field)
                            spec = schema['$defs']['VideoGenerationSpec']
                            if 'parameters' not in spec.get('required', []):
                                spec.setdefault('required', []).append('parameters')
            return command_help(schema, arguments.get('path', ''), project_id)
        if name != 'execute_command':
            raise ProjectError('未知业务工具。')
        command = parse_command({**arguments, 'projectId': str(project_id),
            'commandId': str(agent_command_id(turn_id, call_id))})
        if command.type == 'creation.batch' and any(operation.type not in COMMANDS for operation in command.payload.operations):
            raise ProjectError('批量命令包含未开放的 Agent 操作。', 403)
        if command.type == 'generation.submit':
            receipt = await self.generation.execute(command, session=session, source='agent', agent_origin=(turn_id, call_id))
        elif command.type in {'job.cancel', 'job.recover', 'pipeline.start', 'pipeline.pause',
                              'pipeline.resume', 'pipeline.cancel', 'pipeline.retry', 'pipeline.adopt'}:
            receipt = await self.generation.execute(command, session=session, source='agent')
        elif command.type in {'asset.writeText', 'artifact.publish'}:
            if config is not None:
                provenance = AssetProvenance(source='agent_written', agentRunId=turn_id,
                    modelSnapshot=ModelSnapshot(modelConfigId=config['id'], kind='agent', modelId=config['modelId'],
                        url=config['url'], protocol=config['protocol'], connectionType=config['connectionType']))
            else:
                provenance = AssetProvenance(source='agent_written', agentRunId=turn_id, agentRuntime=native_runtime)
            if command.type == 'artifact.publish':
                work = self._execution_work_dir(project_id, turn_id, execution_directory)
                receipt = await asyncio.to_thread(publish_artifact, self.assets, command,
                    execution_directory=work, session=session, provenance=provenance)
            else:
                receipt = await asyncio.to_thread(self.assets.execute, command, session=session, source='agent', provenance=provenance)
        else:
            receipt = await asyncio.to_thread(self.projects.execute, command, session=session, source='agent')
        return receipt.model_dump(mode='json')
