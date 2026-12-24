"""Ark Seedream/Seedance and Agent Plan HTTP TTS. Never change billing base URLs."""

import asyncio
from contextlib import AsyncExitStack
import logging
import base64
import json
import os
import tempfile
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx

from opendirector.integrations.downloads import PendingDownload, download_client, download_sink
from opendirector.integrations.ark_parameters import normalize_ark_parameters
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, public_target, trust_environment

from opendirector.domain.input_rules import input_rules
from opendirector.domain.creation.models import storage_ready
from opendirector.domain.library.assets import MAX_ASSET_BYTES
from opendirector.domain.projects import ProjectError
from opendirector.domain.generation import GenerationError
from opendirector.integrations.chat_completions import ChatCompletions, chat_payload
from opendirector.integrations.reference_inputs import generation_references, request_size
from opendirector.integrations.generation_errors import checked, protocol_failure, provider_failure, transport_failure
from opendirector.integrations.seed_audio import (audio_artifacts as seed_audio_artifacts, is_seed_audio,
    dubbing_artifacts as seed_audio_dubbing_artifacts, dubbing_body as seed_audio_dubbing_body,
    quoted_speech, request_body as seed_audio_body, video_type as seed_audio_video_type)
from opendirector.integrations import tos_transfer, video_ingest
from opendirector.media import processing as media
from opendirector.media.probe import require_ffprobe
from opendirector.ports.execution import report_generation_activity


def endpoint(base, suffix):
    return base.rstrip("/") if base.rstrip("/").endswith(suffix) else base.rstrip("/") + suffix


async def _download_chunks(response):
    if response.status_code == 206 or 'content-range' in response.headers:
        raise protocol_failure('download')
    length = response.headers.get('content-length')
    size = 0
    async for chunk in response.aiter_bytes(chunk_size=128 * 1024):
        size += len(chunk)
        yield chunk
    if length is not None and response.headers.get('content-encoding', 'identity').lower() == 'identity':
        if not length.isdecimal() or size != int(length):
            raise protocol_failure('download')


async def bounded(response, *, stage, secrets=(), limit=MAX_ASSET_BYTES):
    await checked(response, stage=stage, secrets=secrets)
    if stage == 'download' and (sink := download_sink()) is not None:
        return await sink(_download_chunks(response), limit)
    data = bytearray()
    async for chunk in response.aiter_bytes():
        data.extend(chunk)
        if len(data) > limit:
            raise ProjectError("生成结果超过 50 MB，无法保存到项目。", 413)
    return bytes(data)


async def _public_result_url(url):
    """Pin an unconfigured download to checked public DNS answers, retaining TLS identity."""
    return await public_target(url,
        unsafe=lambda: protocol_failure('download',
            message='生成结果地址无效或指向非公网地址，下载已停止。',
            suggestion='请检查服务返回的地址或本机域名解析设置，再恢复原任务的下载。'),
        unresolved=lambda: transport_failure('download'))


DEFAULT_POLL_RETRY_DELAYS = (0.5, 1.0)


async def retry_poll(operation, retry_delays=DEFAULT_POLL_RETRY_DELAYS):
    for attempt in range(len(retry_delays) + 1):
        try:
            return await operation()
        except GenerationError as failure:
            if failure.details.category not in {'temporary', 'rate_limit'} or attempt == len(retry_delays):
                raise
        except httpx.HTTPError:
            if attempt == len(retry_delays):
                raise
        await asyncio.sleep(retry_delays[attempt])


class VolcengineGeneration:
    def __init__(self, store, transport=None, poll_interval=3, retry_delays=DEFAULT_POLL_RETRY_DELAYS):
        self.store, self.transport, self.poll_interval = store, transport, poll_interval
        self.retry_delays = retry_delays

    async def _retry_read(self, operation):
        return await retry_poll(operation, self.retry_delays)

    async def resume_result(self, config, suffix, url, *, public_only=False):
        ark_video = bool(config and config.get('kind') == 'video' and input_rules(config)['profile'] == 'seedance-2.6')
        public_only = public_only or ark_video
        secrets = (config['apiKey'],) if config else ()
        try:
            async with download_client(pinned=public_only, event_hooks=MODEL_HTTP_HOOKS, transport=self.transport, trust_env=not ark_video and trust_environment(url, config=config), timeout=httpx.Timeout(240, connect=15)) as client:
                return suffix, await self._download(client, url, secrets=secrets, public_only=public_only)
        except httpx.TimeoutException:
            raise transport_failure('download', timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure('download') from None
        except (httpx.InvalidURL, ValueError, TypeError):
            raise protocol_failure('download') from None

    def validate(self, kind, config):
        if kind in {"video", "audio"}:
            require_ffprobe()
        if kind == "audio" and is_seed_audio(config["modelId"]):
            if "/api/plan/" in urlsplit(config["url"]).path:
                raise ProjectError("Seed Audio 1.5 需要方舟内容生成接口地址（…/api/v3），请使用对应的模型预设。",
                                   422, code="seed_audio_base_url")
            return
        if kind == "audio" and config["modelId"] not in {"doubao-seed-tts-2.0", "seed-tts-2.0"}:
            raise ProjectError("当前音频生成支持火山 Agent Plan 的 doubao-seed-tts-2.0。", 409)

    def prepare_inputs(self, project_id, node, config, *, complete=True):
        prepared = generation_references(self.store, {**node, 'projectId': project_id}, config, complete=complete)
        if (config.get('protocol') in {None, 'volcengine'}
                and node['kind'] == 'video' and any(not v.startswith('asset://') for v in prepared['videos'])):
            self._require_storage(config)
        return {'profile': prepared['rules']['profile'], 'references': prepared['manifest']}

    async def _text(self, config, task):
        prepared = await asyncio.to_thread(generation_references, self.store, task, config)
        content = prepared['content']
        messages = [{"role": "system", "content": "你是 OpenDirector 创作助手。根据要求输出可直接保存的文本正文；不要声称调用了媒体工具。"},
                    {"role": "user", "content": content}]
        payload = chat_payload(
            config,
            messages,
            task["parameters"]["thinking"],
            max_tokens=task["parameters"]["max_tokens"],
            reserve_reasoning=True,
        )
        parts, size = [], 0
        async for chunk in ChatCompletions(self.transport).stream(config, payload):
            if chunk["type"] == "delta":
                size += len(chunk["text"].encode("utf-8"))
                if size > 1024 * 1024:
                    raise ProjectError("生成文本超过 1 MB。")
                parts.append(chunk["text"])
        text = "".join(parts)
        if not text.strip():
            raise ProjectError("模型未生成文本。", 502)
        return "md", text.encode("utf-8")

    async def generate_image(self, config, prompt, parameters, refs, *, request_bytes, result_ready=None):
        payload = {"model": config["modelId"], "prompt": prompt, **parameters}
        if refs:
            payload["image"] = refs if len(refs) > 1 else refs[0]
        request_size(payload, request_bytes)
        secrets = (config['apiKey'],)
        stage = 'submit'
        try:
            async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport, trust_env=trust_environment(config['url'], config=config), timeout=httpx.Timeout(240, connect=15), follow_redirects=False) as client:
                async with client.stream("POST", endpoint(config["url"], "/images/generations"),
                                         headers={"Authorization": f"Bearer {config['apiKey']}"}, json=payload) as response:
                    value = json.loads(await bounded(response, stage=stage, secrets=secrets))
                result = value["data"][0]
                if result.get("b64_json"):
                    data = base64.b64decode(result["b64_json"], validate=True)
                    if len(data) > MAX_ASSET_BYTES:
                        raise ProjectError("生成图片超过 50 MB。", 413)
                    return data
                stage = 'download'
                if result_ready:
                    await result_ready('png', result['url'])
                return await self._download(client, result["url"], secrets=secrets)
        except httpx.TimeoutException:
            raise transport_failure(stage, timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure(stage) from None
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise protocol_failure(stage) from None

    async def generate_all(self, config, task, submitted, *, result_ready=None, recovery_cache=None):
        from opendirector.integrations.providers import GeneratedArtifact

        extras = []

        async def extra_ready(role, variant, track, suffix, url):
            extras.append({'role': role, 'variant': variant, 'track': track, 'suffix': suffix, 'url': url})
            if recovery_cache is not None:
                await asyncio.to_thread(recovery_cache.save_artifact_locators, list(extras))

        suffix, data = await self.generate(config, task, submitted, result_ready=result_ready,
                                          extra_ready=extra_ready)
        if not extras or isinstance(data, PendingDownload):
            return (GeneratedArtifact(suffix, data, track=task.get('primaryTrack')),)
        produced = [GeneratedArtifact(suffix, data, track=task.get('primaryTrack'))]
        produced.extend(await self._download_artifacts(config, extras))
        if (is_seed_audio(config['modelId']) and task.get('parameters', {}).get('taskType') == 'separation'
                and not any((item.track or '').startswith('composite:') for item in produced)):
            stems = [(item.data, item.suffix) for item in produced]
            if len(stems) > 1:
                produced.append(GeneratedArtifact(
                    'mp3', await asyncio.to_thread(media.mix_audio, stems),
                    role='audio_track', track='composite:0'))
        return tuple(produced)

    async def _download_artifacts(self, config, records):
        from opendirector.integrations.providers import GeneratedArtifact

        if config.get('protocol') == 'happywan_video' or (config.get('kind') == 'video' and input_rules(config)['profile'] == 'seedance-2.6'):
            return [GeneratedArtifact(suffix, data, role=record['role'])
                    for record in records for suffix, data in
                    [await self.resume_result(config, record['suffix'], record['url'])]]
        produced = []
        try:
            async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport,
                                         timeout=httpx.Timeout(240, connect=15), follow_redirects=False) as client:
                for record in records:
                    produced.append(GeneratedArtifact(
                        record['suffix'], await self._download(client, record['url'], secrets=(config['apiKey'],)),
                        role=record['role'], variant=record.get('variant'), track=record.get('track')))
        except httpx.TimeoutException:
            raise transport_failure('download', timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure('download') from None
        except (httpx.InvalidURL, ValueError, TypeError, KeyError, AttributeError):
            raise protocol_failure('download') from None
        return produced

    async def resume_artifacts(self, config, task, records, *, primary=None):
        from opendirector.integrations.providers import GeneratedArtifact

        if not records:
            return ()
        produced = await self._download_artifacts(config, records)
        if (primary is not None and is_seed_audio(config['modelId'])
                and task.get('parameters', {}).get('taskType') == 'separation'
                and not any((item.track or '').startswith('composite:') for item in produced)):
            stems = [(primary.data, primary.suffix)] + [(item.data, item.suffix) for item in produced]
            if len(stems) > 1:
                produced.append(GeneratedArtifact(
                    'mp3', await asyncio.to_thread(media.mix_audio, stems),
                    role='audio_track', track='composite:0'))
        return tuple(produced)

    async def generate(self, config, task, submitted, *, result_ready=None, extra_ready=None):
        kind = task["kind"]
        if kind == "text":
            return await self._text(config, task)
        # Querying an accepted task must not depend on references still being
        # present locally; no input is sent again when externalTaskId exists.
        prepared = None if kind == 'video' and task.get('externalTaskId') else await asyncio.to_thread(generation_references, self.store, task, config)
        prompt, refs = (task['prompt'], []) if prepared is None else (prepared['prompt'], prepared['images'])
        if kind == "image":
            data = await self.generate_image(config, prompt, task["parameters"], refs,
                                             request_bytes=prepared["rules"]["requestBytes"], result_ready=result_ready)
            return "png", data
        headers = {"Authorization": f"Bearer {config['apiKey']}"}
        secrets = (config['apiKey'],)
        stage = 'submit'
        try:
            async with AsyncExitStack() as staged, httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport, trust_env=trust_environment(config['url'], config=config), timeout=httpx.Timeout(240, connect=15), follow_redirects=False) as client:
                if kind == "video":
                    url = endpoint(config["url"], "/contents/generations/tasks")
                    external_id = task.get("externalTaskId")
                    if not external_id:
                        content = [{"type": "text", "text": prompt}]
                        if task.get('videoMode') == 'reference':
                            for image in refs:
                                content.append({'type': 'image_url', 'image_url': {'url': image}, 'role': 'reference_image'})
                        else:
                            # Ark keys each keyframe slot by its role, so the
                            # prepared role decides first_frame versus last_frame.
                            for image, role in zip(refs, prepared['imageRoles']):
                                content.append({'type': 'image_url', 'image_url': {'url': image}, 'role': role})
                        content.extend({'type': 'audio_url', 'audio_url': {'url': audio}, 'role': 'reference_audio'} for audio in prepared['audios'])
                        video_urls = {}
                        for video in prepared.get('videos', []):
                            if video.startswith('asset://'):
                                video_urls[video] = video
                            elif video not in video_urls:
                                header, encoded = video.split(';base64,', 1)
                                mime = header.removeprefix('data:')
                                suffix = {'video/mp4': 'mp4', 'video/quicktime': 'mov'}[mime]
                                video_urls[video] = await self._publish_media(config, task['id'],
                                    base64.b64decode(encoded, validate=True), suffix, mime, noun='视频',
                                    cleanup=staged if prepared['rules'].get('profile') == 'seedance-2.6' else None)
                            content.append({'type': 'video_url', 'video_url': {'url': video_urls[video]},
                                            'role': 'reference_video'})
                        for ark_ref in task.get('arkMedia', ()):
                            role = ark_ref['role']
                            key = {'reference_audio': 'audio_url', 'reference_video': 'video_url'}.get(role, 'image_url')
                            content.append({'type': key, key: {'url': ark_ref['uri']}, 'role': role})
                        parameters = normalize_ark_parameters(task['parameters'])
                        payload = {'model': config['modelId'], 'content': content, **parameters}
                        request_size(payload, prepared['rules']['requestBytes'])
                        async with client.stream("POST", url, headers=headers, json=payload) as response:
                            external_id = json.loads(await bounded(response, stage=stage, secrets=secrets))["id"]
                        if not isinstance(external_id, str) or not external_id or len(external_id) > 200:
                            raise protocol_failure(stage)
                        await submitted(external_id)
                    stage = 'poll'
                    while True:
                        async def query():
                            async with client.stream("GET", url + "/" + quote(external_id, safe=""), headers=headers) as response:
                                return json.loads(await bounded(response, stage='poll', secrets=secrets)), response.headers, response.status_code
                        value, response_headers, response_status = await self._retry_read(query)
                        if value.get("status") == "succeeded":
                            stage = 'download'
                            suffix = task.get('parameters', {}).get('output_format', 'mp4')
                            video_url = value['content']['video_url']
                            tail = value['content']['last_frame_url'] if task.get('parameters', {}).get('return_last_frame') else None
                            pending = await result_ready(suffix, video_url) if result_ready else None
                            if tail and extra_ready:
                                await extra_ready('last_frame', None, None, 'jpg', tail)
                            if isinstance(pending, PendingDownload):
                                return suffix, pending
                            if input_rules(config)['profile'] == 'seedance-2.6':
                                return await self.resume_result(config, suffix, video_url)
                            return suffix, await self._download(client, video_url, secrets=secrets)
                        if value.get("status") in {"failed", "cancelled", "expired"}:
                            raise provider_failure(value, stage=stage, headers=response_headers,
                                http_status=response_status, secrets=secrets)
                        if value.get("status") not in {"queued", "running", "submitted"}:
                            raise protocol_failure(stage)
                        report_generation_activity(stage='queued' if value['status'] in {'queued', 'submitted'} else 'running')
                        await asyncio.sleep(self.poll_interval)
                if kind == "audio" and is_seed_audio(config["modelId"]) and task["parameters"].get("taskType") == "dubbing":
                    video_urls = prepared.get("videoUrls") or []
                    if not (prepared["videos"] or video_urls):
                        raise ProjectError("翻配需要引用一段视频，或粘贴方舟可访问的公开视频链接。", 422,
                                           code="audio_dubbing_source")
                    subtitle_url = None
                    if prepared.get("subtitle"):
                        if not storage_ready(config.get("storage")):
                            raise ProjectError("字幕文件需要可拉取的地址，请先配置对象存储后再提交翻配。", 422,
                                               code="audio_subtitle_transport")
                        subtitle_url = await self._publish_media(config, task["id"], prepared["subtitle"], "srt",
                                                                 "application/x-subrip", noun="字幕")
                    if video_urls:
                        source = await self._host_video_source(
                            config, task["id"],
                            await video_ingest.ark_video_source(client, video_urls[0], secrets=secrets))
                    else:
                        source = await self._publish_media(config, task["id"], prepared["videos"][0], "mp4",
                                                           "video/mp4", noun="视频")
                    payload = seed_audio_dubbing_body(config, source, task["parameters"], subtitle_url)
                    stage = 'submit'
                    async with client.stream("POST", endpoint(config["url"], "/contents/generations"),
                                             headers=headers, json=payload) as response:
                        value = json.loads(await bounded(response, stage=stage, secrets=secrets))
                    stage = 'download'
                    artifacts = seed_audio_dubbing_artifacts(value)
                    if result_ready:
                        await result_ready(artifacts[0][2], artifacts[0][1])
                    if extra_ready:
                        for role, url, extra_suffix, variant, track in artifacts[1:]:
                            await extra_ready(role, variant, track, extra_suffix, url)
                    return artifacts[0][2], await self._download(client, artifacts[0][1], secrets=secrets)
                if kind == "audio" and is_seed_audio(config["modelId"]):
                    scripted = (task["parameters"].get("taskType") == "text2audio"
                                and quoted_speech(prompt) is not None)
                    video_urls = prepared.get('videoUrls') or []
                    hosted = {}
                    videos = []
                    for video_url in (() if scripted else video_urls):
                        source = await video_ingest.ark_video_source(client, video_url, secrets=secrets)
                        hosted[video_url] = source
                        videos.append(await self._host_video_source(config, task["id"], source))
                    for data in (() if scripted else prepared['videos']):
                        content_type = seed_audio_video_type(data)
                        videos.append(await self._publish_media(
                            config, task["id"], data, "mov" if content_type == "video/quicktime" else "mp4",
                            content_type, noun="视频"))
                    payload = seed_audio_body(config, prompt, task["parameters"],
                                              prepared['images'], prepared['audios'],
                                              audio_role=prepared.get('audio_role', 'reference_audio'),
                                              videos=videos, voice=task["parameters"].get('voice'))
                    request_size(payload, prepared['rules']['requestBytes'])
                    async with client.stream("POST", endpoint(config["url"], "/contents/generations"),
                                             headers=headers, json=payload) as response:
                        value = json.loads(await bounded(response, stage=stage, secrets=secrets))
                    stage = 'download'
                    separating = task["parameters"].get("taskType") == "separation"
                    artifacts = seed_audio_artifacts(value, separation=separating)
                    if separating:
                        task['primaryTrack'] = artifacts[0][4]
                    audio_suffix = payload['output_format']
                    output_video = bool(task["parameters"].get('output_video'))
                    if output_video and not (prepared['videos'] or video_urls):
                        raise ProjectError("可播放配音成片需要引用一段视频。", 422, code="audio_output_video_scope")
                    if output_video:
                        if extra_ready:
                            await extra_ready('audio_track', None, 'composite:0', audio_suffix, artifacts[0][1])
                        audio = await self._download(client, artifacts[0][1], secrets=secrets)
                        if prepared['videos']:
                            picture = prepared['videos'][0]
                        else:
                            source = hosted.get(video_urls[0])
                            if source is None:
                                source = await video_ingest.ark_video_source(
                                    client, video_urls[0], secrets=secrets)
                            picture = source.data if source.data is not None else await self._download(
                                client, video_urls[0], secrets=secrets, public_only=True)
                        muxed = await asyncio.to_thread(media.replace_audio, picture, audio,
                                                        audio_suffix=audio_suffix)
                        url = await self._publish_media(config, task["id"], muxed, "mp4", "video/mp4", noun="视频")
                        if result_ready:
                            await result_ready('mp4', url)
                        return "mp4", muxed
                    if result_ready:
                        await result_ready(audio_suffix, artifacts[0][1])
                    if extra_ready:
                        for role, url, extra_suffix, variant, track in artifacts[1:]:
                            await extra_ready(role, variant, track, extra_suffix, url)
                    return audio_suffix, await self._download(client, artifacts[0][1], secrets=secrets)
                if kind == "audio":
                    url = endpoint(config["url"], "/tts/unidirectional")
                    headers = {"X-Api-Key": config["apiKey"], "X-Api-Resource-Id": "seed-tts-2.0", "X-Api-Request-Id": str(uuid4())}
                    payload = {"req_params": {"text": prompt, **task["parameters"]}}
                    data, finished = bytearray(), False
                    async with client.stream("POST", url, headers=headers, json=payload) as response:
                        await checked(response, stage=stage, secrets=secrets)
                        async for line in response.aiter_lines():
                            if not line.strip():
                                continue
                            value = json.loads(line)
                            if value.get("code") == 20000000:
                                finished = True
                                break
                            if value.get("code", 0) != 0:
                                raise provider_failure(value, stage=stage, headers=response.headers,
                                    http_status=response.status_code, secrets=secrets)
                            if value.get("data"):
                                data.extend(base64.b64decode(value["data"], validate=True))
                            if len(data) > MAX_ASSET_BYTES:
                                raise ProjectError("合成音频超过 50 MB。", 413)
                    if not finished or not data:
                        raise protocol_failure(stage, message='语音结果未完整返回，未保存不完整音频。')
                    return "mp3", bytes(data)
        except httpx.TimeoutException:
            raise transport_failure(stage, timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure(stage) from None
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise protocol_failure(stage) from None

    async def _host_video_source(self, config, task_id, source):
        if source.url:
            return source.url
        if not storage_ready(config.get("storage")):
            raise ProjectError("网页视频需要先配置对象存储转存，或改用视频直链/上传视频。", 422,
                               code="audio_video_link_storage")
        return await self._publish_media(config, task_id, source.data, source.suffix,
                                         source.content_type, noun="视频")

    def _require_storage(self, config):
        if not storage_ready(config.get("storage")):
            raise ProjectError("该任务需要先配置对象存储，方舟只能拉取可访问的地址。", 422,
                               code="seed_audio_storage")

    async def _publish_media(self, config, task_id, data, suffix, content_type, *, noun="素材", cleanup=None):
        self._require_storage(config)
        storage = config["storage"]
        key = f"od/{task_id}/{uuid4()}.{suffix}"
        path = os.path.join(tempfile.gettempdir(), f"{uuid4()}.{suffix}")
        with open(path, "wb") as handle:
            handle.write(data)
        if cleanup is not None:
            cleanup.push_async_callback(self._remove_reference, config, key)
        try:
            upload = asyncio.create_task(asyncio.to_thread(
                tos_transfer.put, config, storage["bucket"], storage["region"], key, path,
                storage["accessKey"], storage["secretKey"], content_type=content_type, transport=self.transport))
            try:
                await asyncio.shield(upload)
            except asyncio.CancelledError:
                await asyncio.gather(upload, return_exceptions=True)
                raise
        except tos_transfer.TransferError as error:
            raise ProjectError(f"{noun}上传失败，请检查对象存储配置后重试。", 502,
                               code=f"seed_audio_{error.code}") from error
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        return tos_transfer.presign(storage["bucket"], storage["region"], key,
                                    storage["accessKey"], storage["secretKey"], expires=3600)

    async def _remove_reference(self, config, key):
        storage = config['storage']
        url = tos_transfer.presign(storage['bucket'], storage['region'], key,
                                   storage['accessKey'], storage['secretKey'], expires=60, method='DELETE')
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=15,
                                         trust_env=trust_environment(url, config=config)) as client:
                response = await client.delete(url)
                if response.is_success or response.status_code == 404:
                    return
        except httpx.HTTPError:
            pass
        logging.getLogger(__name__).warning('Could not remove temporary TOS reference %s', key)

    async def _download(self, client, url, *, secrets=(), public_only=False, video_cache=None, suffix=None):
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
            raise protocol_failure('download')
        # CDN downloads never receive provider credentials.
        async def download():
            if public_only:
                current = httpx.URL(url)
                for _ in range(6):
                    pinned, headers, extensions = await _public_result_url(current)
                    extensions['model_secrets'] = secrets
                    async with client.stream('GET', pinned, headers=headers, extensions=extensions,
                                             follow_redirects=False) as response:
                        if response.is_redirect:
                            location = response.headers.get('location')
                            if not location:
                                raise protocol_failure('download')
                            try:
                                current = current.join(location)
                            except httpx.InvalidURL:
                                raise protocol_failure('download') from None
                            continue
                        if video_cache is not None:
                            await checked(response, stage='download', secrets=secrets)
                            return await video_cache.stream_video(_download_chunks(response), suffix=suffix)
                        return await bounded(response, stage='download', secrets=secrets)
                raise protocol_failure('download')
            async with client.stream("GET", url, follow_redirects=True) as response:
                return await bounded(response, stage='download', secrets=secrets)
        return await self._retry_read(download)

    async def cancel(self, config, external_id):
        try:
            async with httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport, trust_env=trust_environment(config['url'], config=config), timeout=15) as client:
                url = endpoint(config["url"], "/contents/generations/tasks") + "/" + quote(external_id, safe="")
                headers = {"Authorization": f"Bearer {config['apiKey']}"}
                ark = input_rules({**config, 'kind': 'video'})['profile'] == 'seedance-2.6'

                async def status():
                    async with client.stream('GET', url, headers=headers) as response:
                        data = await bounded(response, stage='cancel', secrets=(config['apiKey'],))
                        try:
                            return json.loads(data)['status']
                        except (ValueError, TypeError, KeyError):
                            raise protocol_failure('cancel') from None

                if ark:
                    state = await status()
                    if state == 'cancelled':
                        return 'confirmed'
                    if state != 'queued':
                        raise ProjectError('供应商取消未确认。', 409)
                async with client.stream('DELETE', url, headers=headers) as response:
                    await checked(response, stage='cancel', secrets=(config['apiKey'],))
                if ark and await status() == 'cancelled':
                    return 'confirmed'
        except httpx.TimeoutException:
            raise transport_failure('cancel', timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure('cancel') from None
