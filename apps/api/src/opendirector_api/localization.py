"""Localized user-facing errors for the local HTTP boundary.

Domain code keeps its Chinese copy for CLI and Agent traces. The HTTP boundary
chooses an English message from the stable error code when the caller asks for
English, so a missing translation never leaks Chinese into an English UI.
"""
import re

from fastapi import Request


from opendirector.domain.memory_errors import observation_error_message
from opendirector.domain.timeline_errors import timeline_error_message
from opendirector.domain.library.url_import import url_import_message

from opendirector.domain.creation.commands import CommandReceipt
from opendirector.domain.creation.replacement_prompts import PICTURE_MISMATCH
from opendirector.domain.creation.contract_messages import contract_message
from opendirector.domain.providers.capabilities import Capability
from opendirector.domain.providers.capability_messages import english_capability_message, missing_tool_model_message

from opendirector.domain.creation.plan_guides import GUIDE_MISMATCH
from opendirector.domain.creation.assets import ASSET_DOWNLOAD_ENGLISH
from opendirector.agent.skill_resources import SKILL_ENGLISH
from opendirector.domain.providers.local_models import ERRORS as LOCAL_MODEL_ERRORS

ENGLISH_BY_CODE = {
    'folder_changed': 'Folder selection changed. Restart and try again.',
    'folder_switching': 'The folder changed or is switching. Refresh the page and try again.',
    'folder_busy': 'Finish active tasks, stop local models and close other editing windows before switching folders.',
    'folder_unavailable': 'Choose an existing writable folder.',
    'folder_browse_failed': 'Cannot open this folder. Check read permissions or choose another folder.',
    "context_budget_exceeded": "This turn's context is over the request budget. Shorten the current message or remove some attachments or references; alternatively, start a new conversation or clear archived conversations, then retry.",
    "canvas_position_space_required": "Specify canvas or parent positionSpace when creating an item inside a group.",
    "h3_timeline_guides_single_model": "Configure native timeline guides for one FastH3 model at a time.",
    "h3_timeline_guides_mixed": "Use either generated-video guides or standalone keyframes for this segment.",
    "workflow_assembly_busy": "This assembly run is already processing. Wait for its result.",
    "workflow_media_invalid": "The source frames, geometry, or soundtrack do not match the assembly.",
    "workflow_media_failed": "Media processing failed. Check FFmpeg and the source videos.",
    "pipeline_assembly_changed": "The group assembly recipe changed during execution.",
    "pipeline_assembly_invalid": "The group, timeline, or upstream job required for assembly is unavailable.",
    "h3_timeline_guides_unsupported": "This deployment or video mode does not support H3 segment timeline guides.",
    "h3_timeline_guides_deployment": "Native timeline guide settings require a compatible self-hosted FastH3 endpoint.",
    "h3_timeline_guides_source_limit": "Use exactly one source video for an H3 segment.",

    'local_moss_generation': 'Local MOSS image generation failed.',
    'local_moss_output': 'ComfyUI did not return the requested PNG image.',
    'local_moss_mode': 'The MOSS memory profile or acceleration mode changed. Review the task before retrying.',
    'harness_settings': 'Could not read the Harness capability settings.',
    'harness_unsupported': 'The selected Harness has no integration for this capability.',
    'harness_not_ready': 'Install and sign in to the selected Harness first.',
    'harness_selection_pending': 'Wait for the assistant model to load, then try again.',
    'history_model_restore_required': 'Applying the full version would change the model. Confirm the historical model or adopt the result on its own.',
    'pipeline_submission_unknown': 'The previous submission may still have completed. Check the original job before generating again.',
    'generation_submission_unknown': 'The previous submission may still have completed. Check the original job before generating again.',
    'pipeline_source_changed': 'The generation source changed. Restore the original source before retrying, or start a new pipeline with the new source.',
    'harness_model_unavailable': 'The selected Harness model is unavailable. Choose a model in the assistant and try again.',
    'harness_save_first': 'Save this Harness capability before verifying it.',
    'harness_settings_changed': 'The Harness settings or runtime changed. Verify the capability again in Settings → Model connections → External Harness.',
    'harness_catalog_timeout': 'The Harness model list timed out. No generation request was sent. Try again shortly.',
    'harness_pipeline_result_unadopted': 'Adopt the saved Harness result, then retry the pipeline.',
    'harness_image_selection_changed': 'The image source differs from the node or assistant selection. Confirm an existing node’s source on the canvas. When using the assistant, choose the same source under Multimodal and try again.',
    'harness_text_selection_changed': 'The text source differs from the node selection. Keep the original source or select the new text source on the canvas node and try again.',
    'harness_text_test': 'The Harness returned no usable test text. Check its sign-in and model.',
    'harness_authentication': 'Sign in to the selected Harness again.',
    'harness_quota': 'Check the remaining quota for the Harness account.',
    'harness_text_invalid': 'The Harness returned empty or invalid text, or more than 1 MiB. Check the original result before retrying.',
    'harness_image_invalid': 'The Harness returned a damaged or oversized image. Check the original result before retrying.',
    'harness_image_missing': 'The Harness returned no image. Check that its image tool is available.',
    'harness_timeout': 'The Harness request timed out. Check the original request before retrying.',
    'harness_generation_failed': 'The Harness returned no usable result. Check the original request before retrying.',
    'harness_request_failed': 'The Harness could not complete this request. Check its sign-in and tool settings.',
    'harness_reference_image_unsupported': 'The current Codex model cannot read images. Select a model that supports image input.',
    'harness_connection_lost': 'The Harness connection was lost. Check the original request before retrying.',
    'harness_image_test': 'The Harness returned no importable test image. Check its image generation capability.',
    'local_h3_not_installed': 'The local H3 runtime is not installed. Open Settings, Local model, and install it first.',
    'local_h3_not_running': 'The local H3 runtime is not running. Start it before generating.',
    'local_h3_installing': 'The local H3 runtime is already being installed.',
    'local_h3_license': 'Installing downloads and runs ComfyUI (GPL-3.0) and the MiniMax H3 weights. Confirm the license first.',
    'local_h3_platform': 'The local H3 runtime only supports Windows x64.',
    'local_h3_space': 'Not enough free disk space for the local H3 runtime.',
    'local_h3_start': 'The local H3 runtime failed to start. Check the runtime log.',
    'local_h3_timeout': 'The local H3 runtime did not become ready in time.',
    'local_h3_kind': 'The local H3 runtime only generates videos.',
    'local_h3_resume': 'Local results stay on this machine and cannot be resumed from a remote URL.',
    'local_h3_download': 'A model file could not be downloaded. Check the connection and retry.',
    'local_h3_integrity': 'A downloaded model file failed verification and was removed.',
    'local_h3_source': 'The ComfyUI source could not be obtained. Check the connection and retry.',
    'local_h3_python': 'The local Python environment could not be prepared.',
    'local_h3_prompt': 'ComfyUI rejected the generation request.',
    'local_h3_generation': 'Local H3 generation failed.',
    'local_h3_capabilities': 'The selected local H3 capabilities are invalid.',
    'local_h3_uninstall_empty': 'Select at least one local model item to remove.',
    'local_h3_path': 'That install path cannot be used. Choose an empty absolute folder.',
    'local_h3_folder_picker': 'The folder picker could not be opened.',
    'transcription_source': 'Provide one audio or video recording.',
    'transcription_generation': 'Speech recognition models serve the transcription tool. Choose a speech synthesis model for generation.',
    **{code: text[1] for code, text in LOCAL_MODEL_ERRORS.items()},
    'model_storage_invalid': 'The object storage settings are not valid. Check the access key, secret key, bucket and region.',
    'model_storage_incomplete': 'Object storage needs an access key, secret key, bucket and region. Fill in all four or leave them empty.',
    'video_compression_preset': 'Choose a valid compression preset.',
    'video_compression_source': 'Select one video to compress.',
    **ASSET_DOWNLOAD_ENGLISH,
    **SKILL_ENGLISH,
    'keyframe_unsupported': 'This model or mode does not support keyframes. Clear the keyframe times or choose another model.',
    'keyframe_mode': 'Keyframes work in Universal reference mode only, not with first/last frames, continuation or structure control.',
    'keyframe_kind': 'A keyframe must be an image.',
    'keyframe_count': 'There are more keyframes than this model accepts.',
    'keyframe_needs_reference': 'Keyframes also need at least one ordinary reference image or video.',
    'keyframe_time': 'Each keyframe needs its own time, earlier than the end of the video and at least 1/24 second from the others.',
    'keyframe_image': 'A keyframe must be a PNG, JPEG or WebP image within the size limit.',
    'agent_cli_login': 'The Agent CLI is not signed in, or its credential was rejected. Sign in with that CLI, or choose another runtime in the Agent panel.',
    'agent_cli_cleanup_failed': 'The Agent CLI process tree may still be running. Check system processes before retrying.',
    'agent_cli_exit': 'The Agent CLI exited before this turn finished. Check its sign-in and configuration; this turn\'s trace keeps its output.',
    'agent_cli_output_invalid': 'The Agent CLI produced no usable output. Check its sign-in and configuration; this turn\'s trace keeps its output.',
    'h3_duration': 'Choose an H3 video duration from 4 to 15 seconds.',
    'fasth3_duration': 'Choose a duration from 4 to 30 seconds that the FastH3 model supports.',
    'higgsfield_model': 'Choose a supported video model with the official Higgsfield Open API address.',
    'higgsfield_key': 'Enter your Higgsfield Open KEY_ID:KEY_SECRET.',
    'higgsfield_output': 'MAGI-2 supports 1080p and whole-second durations from 4 to 30 seconds.',
    'higgsfield_parameters': 'Choose an aspect ratio and audio option supported by MAGI-2.',
    'higgsfield_mode': 'MAGI-2 supports first/last frames and reference media.',
    'higgsfield_image': 'Use valid JPEG, PNG, WebP, or GIF images, each smaller than 30 MB.',
    'higgsfield_format': 'Use MP4 video and WAV audio references. Convert MOV to MP4 and MP3 to WAV before uploading.',
    'higgsfield_media_size': 'Each reference video must be at most 200 MB; each audio file at most 15 MB.',
    'higgsfield_duration': 'Each reference video or audio clip must be 2–30 seconds. The total for each media type cannot exceed 30 seconds.',
    'higgsfield_reference_count': 'MAGI-2 accepts up to 10 images, 5 videos, and 5 audio references.',
    'higgsfield_reference_changed': 'A reference asset changed. Review the inputs before submitting again.',
    'higgsfield_frames': 'Each frame slot accepts one image. A last frame requires a first frame.',
    'higgsfield_references': 'Reference mode requires at least one image, video, or audio clip. Check the reference roles.',
    'higgsfield_muse_duration': 'Each Muse reference clip must be at least 4 seconds. Videos including the source may total up to 30 seconds. Audio may total up to 30 seconds.',
    'higgsfield_muse_media': 'Use Muse reference mode for up to 20 images, 5 videos and 5 audio clips. The extension source video is separate.',
    'higgsfield_muse_edit': 'Muse editing requires one source video and accepts optional images. Remove audio references.',
    'higgsfield_muse_extend': 'Muse extension requires a source video. The first video in reference order is the source.',
    'higgsfield_muse': 'Muse Video 2.0 requires a prompt (1–32,000 characters), a supported aspect ratio, 720p and 4–30 whole seconds. Audio controls are unavailable.',
    'higgsfield_kling_output': 'Kling 4.5 Preview supports 480p drafts, 1080p finals and whole seconds from 3 to 45.',
    'higgsfield_kling_mode': 'Kling 4.5 Preview supports text or first/last frames only.',
    'higgsfield_kling_parameters': 'Choose a supported aspect ratio. Kling 4.5 Preview has no audio switch.',
    'higgsfield_kling_prompt': 'Kling 4.5 Preview allows up to 52,000 characters. Text-to-video requires a prompt.',
    'higgsfield_prompt': 'MAGI-2 prompts allow up to 15,000 characters. Text-to-video requires a prompt.',
    'nextlabs_token': 'The NextLabs upload token is invalid.',
    'sandai_model': 'Choose Sand AI MAGI-2 with the official API address.',
    'sandai_key': 'Enter your Sand AI API key.',
    'sandai_mode': 'Provide a first frame and optionally a last frame. Remove ordinary references and links in frame mode.',
    'sandai_media': 'Check the Sand AI reference format and dimensions. Use JPEG, PNG, WebP, GIF, MP4, MOV, WAV or MP3.',
    'opendev_magi_model': 'Choose OpenDev MAGI-2 with the official API address.',
    'opendev_magi_key': 'Enter your OpenDev API key.',
    'opendev_magi_prompt': 'Enter a MAGI-2 prompt of up to 15,000 characters.',
    'opendev_magi_url': 'Enter a public HTTPS media URL readable without signing in.',
    'opendev_magi_reference_count': 'MAGI-2 accepts up to 10 images (local images and links combined), 5 video links, and 5 audio links.',
    'opendev_magi_local_reference': 'Configure a NextLabs upload token in the model service for local images. Use public links for video and audio references.',
    'opendev_magi_reference_model': 'This video model does not support media links.',
    'prompt_optimization_empty': 'Enter a prompt to optimize.',
    'prompt_optimization_refs': 'Prompt references changed. Try again.',
    'prompt_optimization_node': 'Select an image or video node.',
    'prompt_optimization_model': 'Choose an available chat model in the Agent panel.',
    'prompt_optimization_vision': 'The selected chat model cannot use these visual references. Choose an Agent model with image or video input.',
    'prompt_optimization_cli': 'The selected Agent CLI could not optimize the prompt. Check its installation, login, and model.',
    'prompt_optimization_cli_unsupported': 'The selected Agent CLI does not support standalone prompt optimization. Switch the Agent or model in the Agent panel.',
    'prompt_optimization_media': 'The video reference duration is invalid.',
    'prompt_optimization_too_large': 'The references are too large for prompt optimization. Reduce their size or number and try again.',
    'prompt_optimization_result': 'The model did not return a usable prompt. Your original text was kept.',
    'prompt_optimization_provider': 'The text model could not optimize the prompt. Check its settings and try again. Your original text was kept.',
    'prompt_optimization_timeout': 'Prompt optimization timed out. Your original prompt was kept. Try again later.',
    'image_quality_unsupported': 'This model does not support the selected image quality. Choose Auto or select another model.',
    'audio_music_unsupported': 'Seed Audio creates narration and dialogue only. Use a music model for instrumental music.',
    'reference_image_too_small': 'A reference image is smaller than the service minimum. Use a larger image.',
    'reference_image_ratio': 'A reference image is too elongated: scaling it to the service maximum would leave its short edge below the minimum. Crop it first.',
    'reference_image_unreadable': 'A reference image could not be read, so it was not scaled. Check that the file is intact.',
    'reference_image_bytes': 'A reference image is still over the size limit after scaling. Use a smaller image.',
    'reference_image_format': 'A reference image needs scaling before it can be sent, but its format cannot be scaled. Convert it to PNG, JPEG or WEBP.',
    'audio_mode_required': 'Seed Audio needs the all-purpose dubbing mode.',
    'audio_task_unsupported': 'This Seed Audio adapter does not implement that audio task yet.',
    'seed_audio_base_url': 'Seed Audio 1.5 needs the Ark content-generation base URL ending in /api/v3. Add the Seed Audio preset instead.',
    'audio_reference_image': 'That reference cannot be sent: Seed Audio takes PNG, JPEG or WEBP images within the size limit.',
    'audio_reference_audio': 'Voice references must be WAV or MP3 and 2 to 30 seconds long.',
    'audio_reference_count': 'Seed Audio takes at most one image, one video, or six voice references up to 180 seconds in total.',
    'audio_reference_mix': 'Seed Audio cannot combine these inputs: send one image alone (describe the voice in the prompt), one video with optional voice clips, or voice clips alone.',
    'audio_reference_video': 'A video reference must be MP4 or MOV, 4 seconds to 6 minutes.',
    'audio_dubbing_video': 'A dubbing source must be an MP4 clip of 4 seconds to 6 minutes.',
    'audio_dubbing_source': 'Dubbing needs a connected video or a public video link Ark can fetch.',
    'audio_separation_video': 'Track separation takes one audio input and no video.',
    'audio_subtitle_scope': 'A subtitle file is used only when dubbing a referenced video.',
    'audio_subtitle_asset': 'The subtitle must be an SRT file within the size limit.',
    'audio_subtitle_encoding': 'The subtitle file must use UTF-8 encoding.',
    'audio_subtitle_format': 'The subtitle must be valid SRT: each cue needs a start --> end timing line.',
    'audio_subtitle_order': 'Subtitle cue start times must increase in file order.',
    'audio_subtitle_range': 'The subtitle timeline must fall within the referenced video duration.',
    'audio_subtitle_source': 'The generated source transcript cannot be used as a dubbing subtitle. Choose a target subtitle or an imported file.',
    'audio_subtitle_transport': 'A subtitle file needs a fetchable address: configure object storage before dubbing with subtitles.',
    'seed_audio_storage': 'This task needs media the provider can fetch. Configure the model account object storage first.',
    'seed_audio_storage_rejected': 'Object storage rejected the upload. Check the bucket, region and access keys.',
    'seed_audio_storage_timeout': 'The object storage upload timed out. Check the network and try again.',
    'seed_audio_storage_unreachable': 'Object storage could not be reached. Check the endpoint, network and proxy settings.',
    'audio_voice_scope': 'Voice selection applies to speech or voice-reference generation only. Dubbing keeps the source voice and separation has no voice.',
    'audio_video_source': 'A public video link is only supported by Seed Audio.',
    'audio_video_link_url': 'The video link must be a public http(s) address that does not point at a private network.',
    'audio_video_link_download': 'The video could not be downloaded. Check that the page is public and playable, then try again.',
    'audio_video_link_unsupported': 'This page cannot be converted into a video file. Use a direct video link or upload the video.',
    'audio_video_link_duration': 'The video link must point to a 4-second to 6-minute video.',
    'audio_video_link_size': 'The downloaded video is over 50 MB. Use a shorter clip or upload the video.',
    'audio_video_link_storage': 'Converting a web-page link needs object storage. Configure it, or use a direct video link or an uploaded video.',
    'audio_output_video_scope': 'A playable re-voiced video needs a referenced video with speech or voice-reference generation.',
    'bigmodel_video_model': 'The BigModel video protocol supports CogVideoX-3 only.',
    'bigmodel_video_output': 'Choose a supported CogVideoX-3 pixel size and a 5- or 10-second duration. The size determines the aspect ratio.',
    'bigmodel_video_image': 'CogVideoX-3 frame images must be valid PNG or JPEG files, up to 5 MB each.',
    'bigmodel_video_frames': 'Use text, one first-frame image, or an explicit first/last pair. Each frame slot accepts one image; a last frame requires a first frame. Reference and continuation modes are not supported.',
    'bigmodel_video_prompt': 'CogVideoX-3 prompts allow up to 512 characters. Provide a prompt or frame image.',
    'bigmodel_video_cancel': 'Remote BigModel video cancellation is not connected. The task may continue running and incur charges.',
    'openrouter_model': 'Choose a valid OpenRouter image or video model with API key authentication.',
    'openrouter_output': 'Choose an output resolution, aspect ratio, or integer duration supported by the OpenRouter model. OpenRouter image models use automatic sizing with aspect ratio only.',
    'openrouter_parameters': 'Choose a video mode, aspect ratio, and audio option supported by the OpenRouter model.',
    'openrouter_image': 'OpenRouter reference images must be valid PNG, JPEG, WebP, or GIF files, up to 20 MB each.',
    'openrouter_frames': 'Check frame slots for this OpenRouter video model. Models without frame slots require reference mode; each frame slot takes one image and a last frame requires a first frame.',
    'openrouter_media': 'Check the reference file format, size, and count limits for OpenRouter.',
    'openrouter_prompt': 'Enter an OpenRouter prompt of up to 20,000 characters.',
    'openrouter_video_cancel': 'OpenRouter does not provide a unified remote video cancellation endpoint. The task may continue running and incur charges.',
    'execution_file_link': 'Execution files must not have hard links.',
    'runninghub_model': 'Choose Kling 4.5 Preview and the official RunningHub API endpoint.',
    'runninghub_prompt': 'Enter a prompt for text-to-video. The limit is 52,000 English or 22,000 other characters, weighted proportionally for mixed text.',
    'runninghub_aspect': 'Choose a supported ratio. Frame inputs determine the output ratio.',
    'runninghub_output': 'Choose 480P or 1080P and an integer duration from 3 to 45 seconds.',
    'runninghub_frames': 'Use one first frame, one last frame, or both.',
    'runninghub_cancel': 'RunningHub remote cancellation is unavailable. The task may continue and incur charges.',
    'runninghub_draft': 'Select a successful 480p Kling 4.5 Preview draft from this node.',
    'draft_expired': 'The provider reports this draft has expired. The saved video remains available.',
    'submission_unknown': 'Finalization acceptance is unknown. Check with the provider and confirm before another paid submission.',
    'draft_final_exists': 'This draft already has a finalization job. Check generation history or recover the existing job.',
    'higgsfield_draft_account': 'Restore the original Higgsfield Open connection and API Key ID for this draft.',
    'runninghub_expired': 'Draft conversion is available for 14 days after successful generation.',
    'runninghub_account': 'Restore the original RunningHub connection and API key for this draft.',
    'kling_preview_mode': 'Kling 4.5 Preview supports text or first/last frames only.',
    'kling_preview_prompt': 'Enter a Kling 4.5 prompt. English allows 52,000 characters and other text 22,000. Mixed text shares the limits proportionally.',
    'kling_draft_account': 'Restore the original Kling Open Platform connection and API key for this draft.',
    'kling_model': 'This Kling protocol does not support the selected model.',
    'kling_mode': 'Kling currently supports first/last frames and image-reference generation.',
    'kling_image': 'Kling requires valid PNG or JPEG images up to 30 MB, at least 300 pixels on each edge, with an aspect ratio of 0.4–2.5. Video and audio references are not supported here.',
    'kling_frames': 'Choose frame inputs supported by the selected Kling model. Each slot accepts one image, and a last frame requires a first frame. Flash accepts only a first frame.',
    'kling_prompt': 'Enter a Kling prompt. English allows 26,000 characters and other text 11,000 characters; mixed text shares these limits proportionally.',
    'kling_aspect': 'Kling keyframe generation follows the image framing. Choose Auto for frames, or a supported ratio for text and image references.',
    'kling_output': 'Choose an output resolution and integer duration supported by the selected Kling model.',
    'happywan_connection': 'Enter a valid Model Studio Base URL and use an API key from the same workspace.',
    'happywan_model': 'Choose HappyWan Standard or HappyWan Prime.',
    'bailian_connection': 'Use the Model Studio compatible-mode Base URL with API Key authentication.',
    'bailian_model': 'Choose a Model Studio model that supports this modality.',
    'bailian_image_prompt': 'Enter a Model Studio image prompt of at most 8,000 characters.',
    'bailian_image_reference': 'Model Studio image generation accepts text prompts only. Remove reference images.',
    'bailian_speech_text': 'Enter Model Studio speech text of at most 600 characters.',
    'bailian_speech_voice': 'Enter a valid Model Studio voice name.',
    'bailian_speech_reference': 'Model Studio speech synthesis does not accept references. Enter speech text and select a voice.',
    'seedance_frames': 'Use frame mode with one first frame and an optional last frame.',
    'seedance_count': 'Local and Ark references together allow up to 30 images, 10 videos and 10 audio clips.',
    'seedance_model': 'These options require Volcano Ark Seedance 2.6.',
    'seedance_ratio': 'Choose an aspect ratio supported by Seedance 2.6.',
    'seedance_reference': 'Switch to reference mode and add reference media.',
    'seedance_video': 'Editing requires a 4–30 second video. Extension requires a 2–30 second video.',
    'seedance_dimensions': 'Check reference dimensions, pixel count and frame rate against Seedance 2.6 limits.',
    'happywan_options': 'The selected duration, aspect ratio or output options are unavailable for this model and mode.',
    'happywan_source': 'Video editing and extension require a single source video.',
    'happywan_duration': 'Each HappyWan reference video or audio clip must be 2–45 seconds. Each media type is limited to 45 seconds in total.',
    'happywan_media': 'Check the reference file format, dimensions, length and the model reference limits.',
    'happywan_prompt': 'Enter a HappyWan prompt or reference. Editing and extension require an instruction of up to 25,000 characters.',
    'kling_cancel': 'Remote Kling cancellation is not connected. The task may continue running and incur charges.',
    'image_input_ready': 'The selected model and runtime accept structured image input.',
    'image_input_policy_off': 'Image attachments are turned off; no image bytes will be sent.',
    'image_input_model_unsupported': 'The selected model does not declare image input; no image bytes will be sent.',
    'image_input_transport_unsupported': 'The selected runtime or transport does not support structured image input.',
    'image_input_runtime_unknown': 'Unknown runtime; treated as not supporting image input.',
    'capability_unavailable': 'This request is not supported.',
    'capability_paused': 'Service paused. Resume it and try again.',
    'image_input_count': 'Too many input images.',
    'image_input_bytes': 'The input images exceed the size limit.',
    'image_input_mask': 'Check the image selection.',
    'tool_source_count': 'Check the number and order of source assets required for this tool.',
    'tool_source_type': 'Source assets must be images.',
    'tool_source_kind': 'Each source asset must be a supported video for this tool.',
    'capability_connection_changed': 'The model connection changed during the capability check. Submit again.',
    'tool_concept_translation': 'Use a short English subject description, or add a chat model in Models to translate it automatically.',
    'tool_depth_unreachable': 'Could not connect to the depth model. No depth request was sent. Check the service and port forwarding, then try again.',
    'tool_no_video_match': 'The requested subject was not found in the video. Try a different description.',
    'tool_structure_reference_duration': 'Structure reference needs a clip no longer than 30 seconds. Trim the video first.',
    'tool_structure_reference_frames': 'Structure reference processes at most 2048 frames at a time. Trim the video or lower its frame rate first.',
    'tool_structure_reference_misaligned': 'Tracking or depth returned a different number of frames than the video, so the frames cannot be aligned. Try again.',
    'tool_blockout_duration': 'Video blockout needs a clip no longer than 30 seconds. Trim the video first.',
    'tool_blockout_frames': 'Video blockout processes at most 2048 frames at a time. Trim the video or lower its frame rate first.',
    'tool_blockout_people': 'Video blockout handles at most 8,192 person-frames (each person on each frame counts once) at a time. Trim the video or use a shot with fewer people.',
    'tool_blockout_misaligned': 'Tracking and the video differ in frame count or picture size, so they cannot be aligned frame by frame. Re-export the video as a constant-frame-rate H.264 MP4 and process that.',
    'voice_upload_type': 'Upload the voice recording using multipart/form-data.',
    'voice_upload_form': 'Check the recording, form fields and text lengths, then try the upload again.',
    'voice_model_unsupported': 'This checkpoint does not accept uploaded voices. Choose a Base model for voice cloning or a compatible built-in voice.',
    'voice_library_unsupported': 'This model does not have a confirmed voice library. Select a supported speech model.',
    'voice_connection_changed': 'The voice service or account changed. Reopen the library and select a voice again.',
    'voice_reference_required': 'This model needs a registered reference recording. Upload and select a voice; default cannot replace a recording.',
    'voice_transcript_required': 'This model needs an accurate recording transcript. Enter the transcript and create the voice again.',
    'voice_transcript_too_long': 'The recording transcript must be at most 100,000 characters.',
    'voice_description_too_long': 'The speaker description must be at most 4,000 characters.',
    'voice_not_found': 'The selected voice no longer exists. Refresh the library and select another voice.',
    'voice_delete_unsupported': 'This voice cannot be deleted. Only supported uploaded voices can be deleted.',
    'voice_consent_required': 'Enter the consent recording ID for this voice.',
    'voice_name_invalid': 'Enter a valid voice name without path separators or control characters.',
    'voice_audio_invalid': 'The recording could not be decoded. Check the actual audio format and file integrity.',
    'voice_format': 'This recording format is unsupported. Choose a listed format.',
    'voice_size': 'The recording exceeds the service file size limit.',
    'voice_duration': 'The recording duration is outside the service limits. Trim it and try again.',
    'voice_provider_protocol': 'The voice service returned an invalid response or pagination did not finish. Check its API version.',
    'voice_provider_error': 'The voice service request failed. Check the connection and account permissions.',
    'voice_provider_timeout': 'The voice service timed out. Check its status and try again.',
    'voice_name_taken': 'This account already has a voice with that name. Choose another name.',
    'voice_provider_quota': 'The voice service account has insufficient balance or resource packages. Top up and try again.',
    "workshop_short": "The effective video is shorter than 0.5 seconds.",
    "workshop_media": "Media processing failed. Check FFmpeg and the video file.",
    "workshop_duration": "Unexpected generated duration. The raw result is retained for inspection and recovery.",
    "workshop_binding": "Select a person and bind character references.",
    "workshop_binding_conflict": "Selections of the same person are bound to different replacements. Choose the same replacement and retry.",
    "workshop_anchor_limit": "Each segment supports up to 26 source characters, with up to 20 selections per character.",
    "workshop_model": "Configure an image understanding model and a video model supporting joint video and image references with declared output specifications.",
    "workshop_budget": "References or segment duration exceed model limits. Adjust the inputs.",
    "workshop_image_model": "Select an image editing model that accepts reference images and a multimodal analysis model.",
    "workshop_image_geometry": "The model returned an unexpected aspect ratio. The original result is retained. Retry or choose another image model.",
    "workshop_image_generation": "The replacement image could not be generated. Check the image editing model or retry.",
    "workshop_image_reference": "The image model rejected its inputs. Check the source keyframe and character reference images.",
    "workshop_keyframe_failed": "Some keyframe previews failed. Retry the missing previews or continue with the previews that are ready.",
    "workshop_image_moderation": "The image service rejected an input during content review. Check the keyframe and character reference images, then retry with images that meet the service’s requirements.",
    "workshop_discard_confirmation": "The candidate list changed. Review the candidates to remove and try again.",
    "workshop_analysis_connect": "Could not connect to the analysis model. Test the connection in model settings. If the endpoint uses a local tunnel, restore it, or select another connected model and generate again.",
    "workshop_analysis_timeout": "The analysis model did not respond in time. Retry later or select another analysis model and generate again.",
    "workshop_analysis_auth": "The analysis service denied access. Check the model API key, account, or permissions and retry.",
    "workshop_analysis_incomplete": "The analysis model did not return a complete response. Resume this task or select another analysis model and generate again.",
    "workshop_analysis_response": "The analysis service returned an error or dropped the connection. Test the model in settings and retry.",
    "workshop_analysis_budget": "Character analysis exceeds the model server’s multimodal encoder budget. Check the server configuration or adjust the references.",
    "workshop_harness_selection": "Select an image-capable model in the Agent panel or choose a configured multimodal model in the workshop.",
    "workshop_harness_unsupported": "This harness does not support standalone image analysis in the workshop. Select Codex or Claude Code in the Agent panel, or choose a configured multimodal model.",
    "workshop_harness_unavailable": "The selected harness model is unavailable. Check that the CLI is installed and select a model in the Agent panel.",
    "workshop_analysis_harness": "The harness could not complete character analysis. Check its CLI login and confirm the selected model accepts images.",
    "workshop_analysis_harness_model": "The current Codex sign-in does not support the selected model. Switch to an available Codex model in the Agent panel, then resume this task.",
    "workshop_prompt_harness": "The harness could not write the prompt. Check its CLI login and model selection, then resume this task.",
    "workshop_prompt_write": "The multimodal model did not return usable editing directions. Try again.",
    "workshop_prompt_missing": "The prompt is locked for this segment. Enter a video generation prompt or unlock it before generating.",
    "workshop_keyframe_prompt_write": "Could not write the keyframe prompts. Retry the missing images or continue with available previews.",
    "workshop_prompt_too_long": "The prompt is too long after adding the replacement boundary. Shorten the prompt and try again.",
    "workshop_analysis": "Person analysis could not be verified. Add an anchor and retry.",
    "workshop_incomplete": "The current clips could not be read. Check that the source and result media are still available.",
    "workshop_no_segments": "There are no clips to export. Import and segment the source video first.",
    "workshop_edit_range": "Split inside a segment or select adjacent segments to merge.",
    "workshop_replace_confirmation": "The result track already contains a clip. Confirm replacement first.",
    "workshop_conflict": "The workshop changed. Refresh and retry.",
    "workshop_run_missing": "This candidate no longer exists. Refresh and retry.",
    "workshop_service": "The model service could not be connected or is unavailable (it may not be running, the address may be wrong, or the network may be down). Check the model service and retry.",
    "workshop_submission_unknown": "The video model did not return a task ID. The original submission could not be confirmed.",
    "workshop_active": "This segment has an active task. Inspect or resume the existing task.",
    "workshop_generation": "Generation did not complete. Inspect shared job records and resume the original task.",
    "workshop_video_not_sent": "Could not connect to the video service. The request was not sent. Resume the original task when the connection is available.",
    "workshop_video_image_moderation": "Ark flagged a reference image for possible copyright restrictions and did not identify which image. Enter the registered asset IDs under Authorized Ark assets, then generate the segment again.",
    "workshop_ark_source_required": "Seedance requires this segment’s registered Ark asset ID. Download the prepared reference clip under Authorized Ark assets, register it, and enter its ID.",
    "ark_video_reference_asset_required": "Seedance requires a registered Ark asset ID for the reference video. Configure the Ark asset for this segment first.",
    "workshop_interrupted": "Local processing was interrupted. The remote task may still be running; resume the original task.",

    "moss_speech_text": "Enter the text to read aloud.",
    "moss_speech_voice": "Enter a Voice ID available to your MOSS account.",
    "moss_speech_reference": "MOSS speech generation does not accept references. Enter speech text and a Voice ID.",
    "zhipu_speech_text": "Enter the text to read aloud, at most 1,024 characters per GLM-TTS request.",
    "zhipu_speech_voice": "Select a voice available to your Zhipu account.",
    "zhipu_speech_reference": "GLM-TTS does not accept references. Enter speech text and select a voice.",
    "moss_prompt_limit": "MOSS requires a nonempty prompt of at most 4,000 characters, including text references.",
    "image_decode": "The image could not be decoded. Check its actual format and file integrity.",
    "video_decode": "The video could not be decoded. Check its actual format and file integrity.",
    "video_thumbnail_runtime_unavailable": "The local runtime lacks the FFmpeg or image encoding capability required to generate video thumbnails. Install a full FFmpeg build and retry.",
    "video_thumbnail_timeout": "Video thumbnail generation timed out. Retry later.",
    "asset_preview_unsupported": "This asset type does not support this preview format.",
    "video_compat_ffmpeg_missing": "Compatible video conversion requires FFmpeg. Install FFmpeg, ensure ffmpeg and ffprobe are in PATH, and restart the server.",
    "video_compat_missing_item": "This video node no longer exists.",
    "video_compat_missing_asset": "This video node has no video asset to convert.",
    "video_compat_task_missing": "This video conversion task does not exist.",
    "video_compat_unsupported_video_codec": "This video codec cannot be remuxed into MP4 without re-encoding. Convert it to H.264 or HEVC first.",
    "video_compat_interrupted": "Video conversion was interrupted. Try again.",
    "video_compat_timeout": "Video conversion timed out. Retry later or convert the file locally before importing.",
    "video_compat_failed": "Could not convert the video into a browser-compatible version. Check the source file format and integrity.",
    "asset_text_api_unavailable": "canvas text show requires a running API to read the complete Markdown source. Start the API and check OPENDIRECTOR_API_URL.",
    "image_pixel_limit": "Images must contain no more than 25 million pixels.",
    "minimax_image_reference": "MiniMax H3 references must be PNG, JPEG, WebP, HEIC, or HEIF, with edges of 128–8192 pixels and a long-to-short edge ratio of at most 4:1.",
    "minimax_image_count": "MiniMax H3 image editing accepts up to 16 reference images.",
    "minimax_image_bytes": "MiniMax H3 image reference requests cannot exceed 64 MiB.",
    "minimax_speech_text": "Enter the text to read aloud, up to 3,000 characters.",
    "minimax_speech_model": "Unsupported MiniMax speech model. Choose a model from the preset.",
    "minimax_speech_voice": "Choose a voice available to your MiniMax account from the voice library.",
    "minimax_speech_reference": "MiniMax speech synthesis does not accept references. Enter the text to read aloud and choose a voice.",
    "moss_image_size": "MOSS image dimensions must be 256–2048, multiples of 16, and no more than 2,097,152 pixels in total.",
    "moss_image_reference": "MOSS image generation does not accept image references or editing inputs.",
    "bigmodel_image_reference": "GLM-Image accepts text-to-image requests only. Remove image references or editing inputs.",
    "bigmodel_image_prompt": "Enter a GLM-Image prompt.",
    "bigmodel_image_size": "GLM-Image requires a preset size, or dimensions of 1024–2048 in multiples of 32.",
    "moss_layout_reference": "MOSS layout JSON does not accept additional text references. Put the requirements in the JSON or remove the text references.",
    "dsh_workspace_denied": "Workspace access was denied. DeepSeek Harness did not start and no generation was submitted. Check read and write access for this account on this folder only, then choose Edit and resend.",
    "dsh_launch_denied": "The system blocked dsh before any generation was submitted. Check whether this account can run dsh in this folder, then choose Edit and resend.",
    "dsh_sandbox_denied": "A DeepSeek Harness tool could not use the workspace. Check sandbox availability and read/write access to this folder, and review existing jobs before choosing Edit and resend to avoid duplicates.",
    "deepseek_login": "Sign in to DeepSeek Harness, then try again.",
    "antigravity_login": "Antigravity CLI is not signed in or its sign-in expired. Run agy in a terminal to sign in, then try again.",
    "antigravity_models": "Could not read the Antigravity model list. Check the local agy installation.",
    "antigravity_failed": "Antigravity did not finish this turn. Check its sign-in, the selected model, or the native trace.",
    "antigravity_denied": "Antigravity requested a tool outside OpenDirector's allowed scope. It was denied and this turn has no reply.",
    "antigravity_empty": "Antigravity returned no reply for this turn. Check the native trace.",
    "pi_context_limit": "Pi reached the context or output token limit without generating a reply. Start a new conversation or switch to a model with a larger context window.",
    "pi_compaction_failed": "Pi failed to compact the conversation context repeatedly, so this turn was stopped. Start a new conversation or switch to a model with larger context and output limits, then try again.",
    "agent_dependency_unavailable": "Bundled Agent is unavailable. Reinstall with pip install --force-reinstall opendirector; for a source checkout, use pip install -e .",
    "motion_model_missing": "No chat/agent model is configured. Add an Agent model in Model Settings first.",
    "motion_media_missing": "One or more connected media assets referenced by this composition are missing or unreadable. Reconnect the media node and try again.",
    "motion_chrome_not_found": "Chrome or Chromium is required for Web Motion MP4 export. Install Google Chrome or set OPENDIRECTOR_CHROME_BIN.",
    "motion_ffmpeg_not_found": "FFmpeg is required for Web Motion MP4 export. Install ffmpeg and ensure it is on PATH.",
    "motion_render_not_found": "Render job not found.",
    "motion_render_not_ready": "Render job is not finished yet.",
    "motion_render_missing": "Rendered video file is missing.",
    "motion_render_failed": "Web Motion MP4 render failed.",
    "motion_render_cancelled": "Web Motion MP4 render was cancelled.",
    "motion_frame_format": "Motion PNG frame dimensions or color format mismatch.",
    "motion_render_project_mismatch": "Render job does not belong to the target project.",
    "motion_inspect_failed": "Frame inspection failed. Please try again.",
    "motion_inspect_cancelled": "Frame inspection was cancelled.",
    "motion_inspect_timeout": "Frame inspection timed out. Please try again.",
    "motion_skill_not_found": "The requested Motion Director skill or reference file was not found.",
    "motion_skill_invalid": "The Motion Director skill file request is invalid.",
    "motion_edit_failed": "The Motion edit did not pass validation. Check the clip, stylesheet, or script input.",
    "motion_contract_violation": "The Motion composition failed structural contract checks. Fix the reported diagnostics and retry.",
    "motion_repair_no_progress": "Motion repair made no progress; stopped retrying and preserved the last clean checkpoint.",
    "motion_budget_exhausted": "Motion repair or inspection budget exhausted for this turn.",
    "motion_chat_failed": "Motion Director chat failed. Please try again.",
    "motion_api_unavailable": "Motion commands require a running API. Start the API and check OPENDIRECTOR_API_URL.",
    "motion_provider_input": "The model service rejected the input or parameters. Check your request and model capabilities.",
    "motion_provider_reference": "The model service rejected the reference media. Replace the reference asset and try again.",
    "motion_provider_authentication": "Model service authentication failed. Check the API key in Model Settings.",
    "motion_provider_permission": "The model service denied access. Check your API key, model permissions, and safety policy.",
    "motion_provider_quota": "Model account balance or quota is insufficient. Check your account quota and try again.",
    "motion_provider_rate_limit": "The model service is busy or rate-limited. Wait a moment and try again.",
    "motion_provider_temporary": "The model service is temporarily unavailable. Please try again later.",
    "motion_provider_protocol": "The model service returned an invalid response. Check the model configuration and try again.",
    "motion_provider_error": "The model service could not complete the request. Please try again.",
    "motion_empty_message": "Enter a motion instruction before sending.",
    "motion_output_length_limit": "The generated motion code exceeded the model's single-turn output limit and was truncated. Try lowering Thinking effort (or turning it off), or break the request into smaller steps.",
    "motion_thinking_length_limit": "Model reasoning exhausted the single-turn output limit before producing motion code. Lower Thinking effort to Off or Low and try again.",
    "chat_thinking_length_limit": "The model's reasoning exhausted the maximum output token limit before producing a reply. Increase the max output tokens or lower the thinking effort and try again.",
    "chat_output_length_limit": "The model response reached the maximum output token limit and was truncated. Increase the max output tokens and try again.",
    "chat_content_filtered": "The model response was blocked by the provider's content safety rules. Adjust the prompt and try again.",
    "chat_incomplete_response": "The model response did not finish normally (it may have hit a length limit or content filter). Any generated content has been preserved.",
    "invalid_input": "The request is invalid. Check the required fields and their formats.",
    "invalid_project": "The project or asset identifier is invalid.",
    "command_conflict": "This operation ID was already used with different input. Use a new operation ID for changed input, or inspect the original receipt.",
    "missing_receipt": "No committed receipt was found for this command or operation ID.",
    "missing_object": "The requested item no longer exists.",
    "not_found": "The requested item no longer exists.",
    "revision_conflict": "This item changed since it was loaded. Reload it and try again.",
    "ask_mode_runtime_unsupported": "This Agent runtime does not support Ask mode. Choose a runtime that supports Ask mode.",
    "task_conversation_changed": "Switch back to the conversation that owns this task before continuing.",
    "conversation_corrupt": "The conversation messages or draft are malformed. Reload the conversation and try again.",
    "conversation_append_only": "Conversation history is append-only. Send a new message instead of rewriting or deleting earlier messages.",
    "conversation_storage_corrupt": "The conversation storage is damaged or incomplete. Restore the project files and try again.",
    "conversation_migration_failed": "The legacy conversation file could not be converted. Its original file was kept; repair it and try again.",
    "task_waiting_input": "This task already has an unanswered question. Wait for the answer before continuing.",
    "decision_answer_invalid": (
        "Answer every required question and submit at most one answer per current question. "
        "Choose from the available options or enter nonblank custom text."
    ),
    "decision_answer_conflict": "A different answer was already submitted for this question. Review the saved answer before continuing.",
    "decision_version_invalidated": "This question is no longer valid. Check the current task status before continuing.",
    "decision_not_answered": "Submit an answer to this question before resuming the task.",
    "plan_missing": "The task has no plan to confirm. Save the plan first.",
    "plan_revision_stale": "This turn or plan revision is no longer current. Check the current task status before continuing.",
    "plan_confirmation_required": "Check the current plan status and complete any required confirmation before continuing.",
    "plan_step_reexecution_required": "This revision may repeat a write. Confirm which executed steps to keep or run again before revising the plan.",
    "plan_step_kind_mismatch": "Only inspection steps can record an inspection result.",
    "continuation_status_unknown": "Verify the status of the previous operation before running a revised plan.",
    "continuation_resume_failed": "The assistant could not start the continuation. Retry using the saved answer.",
    "plan_execution_already_claimed": "Plan execution has already been accepted. Check the original execution segment.",
    "plan_execution_start_failed": "The assistant could not start plan execution. Retry by confirming the plan again.",
    "continuation_plan_missing": "The assistant did not save an updated plan. Retry using the saved answer.",
    "preview_expired": "The preview expired. Generate it again.",
    "reference_invalid": "A reference is no longer valid. Select it again and retry.",
    "role_restricted": "This item does not allow that operation.",
    "result_not_adoptable": "A side artifact such as an audio track or subtitle cannot replace the adopted result. Generate again or adopt the primary output.",
    "result_not_rejectable": "A side artifact (audio track or subtitle) cannot be rejected on its own.",
    "canvas_run_layout_extent": "Canvas positions or dimensions are too large to arrange. Resize the affected items.",
    "canvas_run_layout_group": "Run layout is only available for top-level groups.",
    "canvas_run_layout_conflict": "Locked Run areas overlap. Unlock one of the groups and try again.",
    "canvas_run_layout_shared_object": "Two Runs use the same editable object. Copy the configuration or editor document and try again.",
    "storage_unavailable": "A stored file is missing or has changed. Restore the file and try again.",
    "source_unauthorized": "Access to the original was denied. Select the file again to grant access.",
    "source_offline": "The original is offline. Reconnect the drive or relink the file.",
    "source_unbound": "Relink the original file on this device.",
    "render_unpinned": "This drive cannot guarantee stable input during rendering. Consolidate the media first.",
    "media_verifying": "Verifying the original. Submit again when verification finishes.",
    "media_too_large": "This original exceeds the memory limit for this operation. Trim it first or use a streaming tool.",
    "source_ambiguous": "Multiple originals match. Select a file to relink this asset.",
    "source_format": "Choose an image, audio or video file that matches the target.",
    "content_changed": "The original has changed. Confirm replacement before using the new content.",
    "import_closed": "This action is no longer available for this import. Check its current status.",
    "catalog_storage_error": "Project catalog database error. Check directory permissions, disk space, and file locks; existing project data will not be removed.",
    "capability_unsupported": "This capability is not supported yet.",
    "tool_adapter_conflict": "The saved model adapter does not support this capability. Check the adapter in Settings.",
    "tool_connection_invalid": "Choose a compatible saved service or enter a new service URL.",
    "model_key_required": "Enter an API key for this service. Saved keys can only be used at the original URL.",
    "model_append_conflict": "This action can only add models. Change the service connection in Settings.",
    "connection_request_conflict": "The submission content changed. Submit the updated connection again.",
    "tool_model_incompatible": "This model and protocol do not support the requested tool. Check the model ID.",
    "tool_model_not_listed": "The service did not list this model. Check the model ID and service URL.",
    "tool_connection_changed": "The saved connection changed during the check. Refresh and try again.",
    "tool_model_probe_failed": "Could not read the model list. Check the service URL, API key and /models endpoint.",
    "model_list_http_error": "Could not load the model list from the service.",
    "operation_rejected": "The operation was rejected. Reload the item and try again.",
    "storage_busy": "Project storage is busy. Try again shortly.",
    "model_busy": "The model is busy. Try again shortly.",
    "project_open_elsewhere": "This project is open in another window. Close it there and try again.",
    "session_expired": "This project was closed or its session expired. Reopen it and save again.",
    "local_only": "Only this computer can access the project service.",
    "cross_origin": "File access from another site is not allowed.",
    "invalid_local_request": "This is not a valid local app request.",
    "task_model_unavailable": "The original Agent model configuration could not be resolved.",
    "project_assistant_busy": "Another reply is currently running in this project. Wait for it to finish and then continue.",
}

ENGLISH_BY_STATUS = {
    400: "The request is invalid. Check the values and try again.",
    401: "Authentication is required. Sign in again and retry.",
    403: "This operation is not allowed.",
    404: "The requested item no longer exists.",
    409: "The item changed or is busy. Reload it and try again.",
    413: "The file or request is too large.",
    422: "The request could not be applied to the current project state.",
    500: "The local service hit an unexpected error. Check the terminal for details.",
    501: "This capability is not supported yet.",
    502: "The upstream service failed. Check its configuration and try again.",
    503: "The local service is unavailable. Check the terminal and try again.",
    504: "The upstream service timed out. Check the service and try again.",
}


def wants_english_language(value: str | None) -> bool:
    """Use the primary Accept-Language tag, matching the browser decision."""
    value = (value or "").strip()
    if not value:
        return False
    primary = value.split(",", 1)[0].split(";", 1)[0].strip().lower()
    return not primary.startswith("zh")


def wants_english(request: Request) -> bool:
    return wants_english_language(request.headers.get("accept-language"))


MODEL_LIST_HINTS = {
    401: "the key is invalid, expired, or not allowed for this address",
    403: "this key may not access the address, or the endpoint is closed for the account",
    404: "the address has no /models endpoint; check the Base URL, which usually ends with /v1",
    405: "the address does not accept GET /models; check the Base URL",
    429: "the service is rate limiting or out of quota",
}


def model_list_message(chinese: str) -> str | None:
    upstream_status = re.search(r'HTTP ([0-9]{3})', chinese)
    if not upstream_status:
        return None
    status = int(upstream_status[1])
    queried = re.search(r'GET (\S+?)[）)]', chinese)
    where = f", GET {queried[1]}" if queried else ""
    endpoint_path = "/models"
    if queried:
        for candidate in ("/images/models", "/videos/models"):
            if queried[1].endswith(candidate):
                endpoint_path = candidate
                break
    if status >= 500:
        hint = "the service is temporarily unavailable"
    elif status == 404:
        hint = f"the address has no {endpoint_path} endpoint; check the Base URL, which usually ends with /v1"
    elif status == 405:
        hint = f"the address does not accept GET {endpoint_path}; check the Base URL"
    else:
        hint = MODEL_LIST_HINTS.get(status, "the service returned an unexpected status")
    return (
        f"Could not load the model list (HTTP {status}{where}): {hint}. "
        "Nothing was changed."
    )


_UNAVAILABLE_MODEL = '所选模型不存在或类别不符，请在设置中配置并重新选择。'


def localized_pipeline_issue(language, issue):
    if not issue or not (issue['code'].startswith(('harness_', 'image_input_')) or issue['code'] in {
                         'reference_invalid', 'revision_conflict', 'pipeline_submission_unknown',
                         'generation_submission_unknown', 'pipeline_source_changed'}
                         or issue['message'] == _UNAVAILABLE_MODEL):
        return issue
    messages = {locale: localized_error_for_language(locale, chinese=issue['message'], status=422, code=issue['code'])
                for locale in ('zh-CN', 'en-US')}
    locale = 'en-US' if wants_english_language(language) else 'zh-CN'
    return {**issue, 'message': messages[locale], 'localizedMessages': messages}


def localized_error_for_language(
    language: str | None,
    *,
    chinese: str,
    status: int,
    code: str = "operation_rejected",
    required_capability: Capability | None = None,
) -> str:
    if code == 'reference_invalid' and chinese == PICTURE_MISMATCH and wants_english_language(language):
        return 'The picture numbers in the prompt do not match this segment’s image references.'
    if code == 'agent_dependency_unavailable' and 'git' in chinese.lower():
        return (chinese if not wants_english_language(language) else
                'Bundled Agent requires Git. Install Git and ensure git is on PATH, then restart the service.')
    specific = (timeline_error_message(code, language) or observation_error_message(code, language)
                or url_import_message(code, language, chinese)
                or contract_message(code, language, chinese))
    if specific is not None:
        return specific
    if not wants_english_language(language):
        return chinese
    if code == 'tool_model_missing':
        return missing_tool_model_message(required_capability, english=True)
    if code == 'model_list_http_error':
        translated = model_list_message(chinese)
        if translated:
            return translated
    size_limit = re.fullmatch(r'模型声明超过 (\d+) MB，未修改配置。', chinese)
    if size_limit:
        return f'The model declaration exceeds {size_limit[1]} MB. Nothing was changed.'
    if code.startswith(('capability_', 'image_input_', 'tool_source_')):
        translated = english_capability_message(chinese)
        if translated:
            return translated
    if code == 'reference_invalid' and chinese == GUIDE_MISMATCH:
        return 'Restore the anchor, guide source and frame order from the published plan.'
    if code == 'reference_invalid':
        if chinese == '文本参考文件应不超过 64 KB，请缩短文件后重新添加。':
            return 'Text references must be 64 KiB or smaller. Shorten the file and add it again.'
        if chinese == '此 Harness 不支持该参考图格式，请改用 PNG、JPEG、WebP 或 GIF。':
            return 'This Harness cannot use that image format. Choose a PNG, JPEG, WebP or GIF reference.'
        segment = re.fullmatch(r'组装片段「(.+)」的生成任务缺少来源画布节点（originItemId）。', chinese, re.DOTALL)
        if segment:
            return f'The generation job for assembly segment “{segment[1]}” is missing its source canvas node (originItemId).'
    if code == 'command_conflict' and chinese == '该工程标识已经使用。':
        return 'This project ID is already in use.'
    if code == 'invalid_input' and chinese == _UNAVAILABLE_MODEL:
        return 'The selected model is unavailable or does not match this task. Choose an available model and try again.'
    if code == 'invalid_input' and chinese == '对象标识已存在。':
        return 'This object ID is already in use.'
    if code == 'invalid_input' and chinese == '聊天引用超过数量上限，请移除部分引用。':
        return 'The chat reference limit was exceeded. Remove some references and retry.'
    if code == 'invalid_input' and chinese == '视频裁切需要视频来源节点。':
        return 'Select a video canvas node as the source for this trim.'
    if code == 'invalid_input' and chinese == '裁切结束时间超出来源视频时长。':
        return 'The trim ends after the source video. Choose an end time within the source duration.'
    if status == 409 and chinese == '此视频裁切正在进行，请等待结果。':
        return 'This trim is already running. Wait for its result.'
    if status == 409 and chinese == '此动效发布正在进行，请等待结果。':
        return 'This motion publication is already running. Wait for its result.'
    if status == 409 and chinese == '这条对话正在删除，请稍后重试。':
        return 'This conversation is being deleted. Try again in a moment.'
    if status == 409 and chinese == '对话正在生成，请稍后重试。':
        return 'This conversation is still generating. Try again after it stops.'
    if code == 'reference_invalid':
        chat = re.fullmatch(r'聊天引用 ([0-9a-f-]+) 的来源或素材版本已失效，请重新选择此引用。', chinese)
        if chat:
            return f'Chat reference {chat[1]} has a stale source or asset version. Select it again and retry.'
        unknown = re.fullmatch(r'聊天引用 ([0-9a-f-]+) 不属于当前对话。', chinese)
        if unknown:
            return f'Chat reference {unknown[1]} does not belong to the current conversation.'
    # A generic operation code must not hide a more specific HTTP status.
    generic = code in {"operation_rejected", "invalid_input"}
    if generic and status in {413, 502, 504}:
        return ENGLISH_BY_STATUS[status]
    specific = None if code == "operation_rejected" else ENGLISH_BY_CODE.get(code)
    if code.startswith('agent_cli_'):
        detail = chinese.split('CLI 输出：', 1)[-1].strip() if 'CLI 输出：' in chinese else ''
        return specific + (' CLI output: ' + detail if detail else '')
    if code == 'voice_provider_error':
        from opendirector.domain.voices import VOICE_MESSAGES
        detail = chinese.removeprefix(VOICE_MESSAGES[code]).strip()
        return specific + (' ' + detail if detail else '')
    return (
        specific
        or ENGLISH_BY_STATUS.get(status)
        or ENGLISH_BY_CODE["operation_rejected"]
    )


def localized_error(
    request: Request,
    *,
    chinese: str,
    status: int,
    code: str = "operation_rejected",
    required_capability: Capability | None = None,
) -> str:
    return localized_error_for_language(
        request.headers.get("accept-language"),
        chinese=chinese,
        status=status,
        code=code,
        required_capability=required_capability,
    )


DECISION_ERRORS = {
    "continuation_resume_failed": "接续启动失败，请使用已保存的答案重试。",
    "plan_execution_start_failed": "计划执行启动失败，请重新确认计划后重试。",
    "continuation_status_unknown": "请先核对上次操作的状态，再继续执行。",
    "continuation_plan_missing": "助手未保存新版计划，请使用已保存的答案重试。",
}


def localized_decision_record(record: dict, language: str | None) -> dict:
    code = record.get("errorCode")
    if code not in DECISION_ERRORS:
        return record
    return {**record, "error": ENGLISH_BY_CODE[code] if wants_english_language(language) else DECISION_ERRORS[code]}


def localized_receipt(request: Request, receipt: CommandReceipt) -> CommandReceipt:
    return receipt.model_copy(update={'issues': tuple(
        issue.model_copy(update={'message': localized_error(request, chinese=issue.message, status=422, code=issue.code)})
        for issue in receipt.issues
    )})
