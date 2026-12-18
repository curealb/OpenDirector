"""Explicit one-click video compatibility conversion to a new node version.

Keeps the original asset immutable in project storage and version history,
remuxes compatible video streams without re-encoding (-c:v copy), transcodes
incompatible audio tracks to AAC, and adopts the resulting MP4 on the target
video node when the node is still unlocked and bound to the same source asset.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock, Semaphore, Thread
import time
from typing import Literal
from uuid import UUID, uuid4, uuid5

from pydantic import Field

from opendirector.application.library.creation_assets import CreationAssets
from opendirector.application.creation.creation_canvas import CreationCanvas, asset_ref, current_asset
from opendirector.domain.creation.assets import AssetProvenance
from opendirector.domain.creation.base import Contract
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.media.probe import require_ffprobe
from opendirector.ports.gateway import gateway

ACTIVE_STATUSES = frozenset({'queued', 'running'})
MP4_COPY_VIDEO_CODECS = frozenset({'h264', 'hevc', 'av1', 'mpeg4', 'vp9', 'mjpeg'})
COMPATIBLE_AUDIO_CODECS = frozenset({'aac'})
CONVERSION_TIMEOUT_SECONDS = 600


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _compatible_output_name(source_name: str) -> str:
    stem = Path(source_name).stem or 'video'
    suffix = '.compatible.mp4'
    max_stem = 255 - len(suffix)
    return stem[:max_stem] + suffix


class VideoConversionTask(Contract):
    id: UUID = Field(description='Stable conversion task ID.')
    projectId: UUID = Field(description='Owning project ID.')
    itemId: UUID = Field(description='Target video canvas item ID.')
    sourceAssetId: UUID = Field(description='Source video asset ID that triggered conversion.')
    status: Literal['queued', 'running', 'succeeded', 'failed'] = Field(description='Current conversion lifecycle state.')
    assetId: UUID | None = Field(default=None, description='Registered compatible MP4 asset ID once created.')
    adopted: bool = Field(default=False, description='Whether the target canvas item adopted the new asset version.')
    error: str | None = Field(default=None, description='Human-readable failure reason.')
    errorCode: str | None = Field(default=None, description='Stable localization error code on failure.')
    createdAt: str = Field(description='ISO-8601 UTC creation timestamp.')
    updatedAt: str = Field(description='ISO-8601 UTC last update timestamp.')


class CreationVideoCompatibility:
    def __init__(self, projects, *, concurrency: int = 2):
        self.projects = projects
        self.assets = CreationAssets(projects)
        self.canvas = CreationCanvas(projects)
        self._lock = Lock()
        self._limit = Semaphore(concurrency)

    def _task_dir(self, project_id: UUID) -> Path:
        ports = gateway()
        root = ports.directory(ports.child(self.projects.state_dir, 'video-conversions'))
        root.mkdir(mode=0o700, exist_ok=True)
        folder = ports.directory(ports.child(root, str(project_id)))
        folder.mkdir(mode=0o700, exist_ok=True)
        return folder

    def _task_path(self, project_id: UUID, task_id: UUID) -> Path:
        return gateway().child(self._task_dir(project_id), f'{task_id}.json')

    def _write_task(self, task: VideoConversionTask) -> VideoConversionTask:
        gateway().write_json(self._task_path(task.projectId, task.id), task.model_dump(mode='json'))
        return task

    def _read_task(self, path: Path) -> VideoConversionTask | None:
        try:
            task = VideoConversionTask.model_validate(gateway().read_json(path))
            if task.status in ACTIVE_STATUSES and not self.projects.conversion_is_live(path):
                task = VideoConversionTask.model_validate(gateway().read_json(path))
                if task.status in ACTIVE_STATUSES:
                    return task.model_copy(update=dict(status='failed', errorCode='video_compat_interrupted',
                                                       error='视频转换已中断，请重试。'))
            return task
        except (OSError, ValueError, TypeError):
            return None

    def list(self, project_id: UUID, *, item_id: UUID | None = None) -> list[VideoConversionTask]:
        project_id = UUID(str(project_id))
        target_item = UUID(str(item_id)) if item_id is not None else None
        # Ensure project exists.
        self.projects.snapshot(project_id)
        folder = self._task_dir(project_id)
        tasks = []
        for entry in folder.glob('*.json'):
            task = self._read_task(entry)
            if task is None:
                continue
            if target_item is not None and task.itemId != target_item:
                continue
            tasks.append(task)
        tasks.sort(key=lambda item: item.createdAt, reverse=True)
        return tasks

    def get(self, project_id: UUID, task_id: UUID) -> VideoConversionTask:
        project_id, task_id = UUID(str(project_id)), UUID(str(task_id))
        self.projects.snapshot(project_id)
        task = self._read_task(self._task_path(project_id, task_id))
        if task is None:
            raise ProjectError('视频转换任务不存在。', 404, code='video_compat_task_missing')
        return task

    def start(self, project_id: UUID, item_id: UUID, *, session: str | None = None, source: str = 'ui') -> VideoConversionTask:
        project_id, item_id = UUID(str(project_id)), UUID(str(item_id))
        require_ffprobe()
        if not shutil.which('ffmpeg'):
            raise ProjectError('视频兼容转换需要 FFmpeg：请安装并确保 ffmpeg 在 PATH 中，然后重启服务。', 409,
                               code='video_compat_ffmpeg_missing')
        if source == 'ui':
            if not session:
                raise ProjectError('需要有效的编辑会话才能转换视频。', 409)
            self.projects.heartbeat(session, project_id)

        snapshot = self.projects.snapshot(project_id)
        item = next((entry for entry in snapshot.canvasItems if entry.id == item_id), None)
        if item is None or item.kind != 'video':
            raise ProjectError('该视频节点不存在。', 404, code='video_compat_missing_item')
        if item.locked:
            raise ProjectError('视频节点已锁定，请先解锁后再转换为兼容版本。', 409, code='locked')
        if item.binding.role != 'material':
            raise ProjectError('仅素材视频节点支持一键转换为兼容版本。', 409, code='role_restricted')
        asset = current_asset(snapshot, item)
        if asset is None or asset.kind != 'video':
            raise ProjectError('当前视频节点没有可转换的视频素材。', 409, code='video_compat_missing_asset')

        with self.projects._tool_lock(project_id):
            for existing in self.list(project_id, item_id=item_id):
                if existing.sourceAssetId == asset.id and existing.status in ACTIVE_STATUSES:
                    return existing
            now = _now()
            task = VideoConversionTask(
                id=uuid4(),
                projectId=project_id,
                itemId=item_id,
                sourceAssetId=asset.id,
                status='queued',
                createdAt=now,
                updatedAt=now,
            )
            owner = self.projects.conversion_owner(self._task_path(project_id, task.id))
            owner.acquire()
            try:
                self._write_task(task)
                worker = Thread(
                    target=self._run_task,
                    args=(task.id, project_id, item_id, asset.id, owner),
                    name=f'video-compat-{task.id.hex[:8]}',
                    daemon=True,
                )
                worker.start()
            except BaseException:
                owner.release()
                raise
        return task

    def wait(self, project_id: UUID, task_id: UUID, *, timeout_seconds: float = 600.0, poll_interval: float = 0.25) -> VideoConversionTask:
        deadline = time.monotonic() + timeout_seconds
        while True:
            task = self.get(project_id, task_id)
            if task.status not in ACTIVE_STATUSES:
                return task
            if time.monotonic() >= deadline:
                raise ProjectError('等待视频转换完成超时。', 504, code='video_compat_timeout')
            time.sleep(poll_interval)

    def _update_task(self, project_id: UUID, task_id: UUID, **changes) -> VideoConversionTask:
        with self._lock:
            current = self._read_task(self._task_path(project_id, task_id))
            if current is None:
                raise ProjectError('视频转换任务不存在。', 404, code='video_compat_task_missing')
            updated = current.model_copy(update={**changes, 'updatedAt': _now()})
            return self._write_task(updated)

    def _run_task(self, task_id: UUID, project_id: UUID, item_id: UUID, source_asset_id: UUID, owner) -> None:
        try:
            with self._limit:
                self._update_task(project_id, task_id, status='running')
                asset_id, adopted = self._convert_and_adopt(task_id, project_id, item_id, source_asset_id)
                self._update_task(project_id, task_id, status='succeeded', assetId=asset_id, adopted=adopted,
                                  error=None, errorCode=None)
        except ProjectError as error:
            self._update_task(project_id, task_id, status='failed', error=str(error),
                              errorCode=error.code or 'video_compat_failed')
        except Exception:
            self._update_task(project_id, task_id, status='failed',
                              error='无法将视频转换为浏览器兼容版本，请检查原文件格式及完整性。',
                              errorCode='video_compat_failed')
        finally:
            owner.release()

    def _convert_and_adopt(self, task_id: UUID, project_id: UUID, item_id: UUID, source_asset_id: UUID) -> tuple[UUID, bool]:
        stream, source_asset = self.assets.open_media(project_id, source_asset_id)
        work_root = self._task_dir(project_id)
        with TemporaryDirectory(prefix='convert-', dir=work_root) as temporary:
            temp_dir = Path(temporary)
            source_file = temp_dir / ('source' + (Path(source_asset.name).suffix or '.mkv'))
            with stream, source_file.open('wb') as destination:
                shutil.copyfileobj(stream, destination, length=1024 * 1024)

            video_codec, audio_codecs = self._probe_streams(source_file)
            if video_codec not in MP4_COPY_VIDEO_CODECS:
                raise ProjectError('当前视频编码不支持无损封装为 MP4，请先转为 H.264/HEVC 后再导入。', 422,
                                   code='video_compat_unsupported_video_codec')

            output_file = temp_dir / 'compatible.mp4'
            command = [
                'ffmpeg', '-nostdin', '-v', 'error', '-y',
                '-protocol_whitelist', 'file,pipe',
                '-i', str(source_file),
                '-map', '0:v:0',
                '-map', '0:a?',
                '-c:v', 'copy',
            ]
            if video_codec == 'hevc':
                command += ['-tag:v', 'hvc1']
            for index, codec in enumerate(audio_codecs):
                if codec in COMPATIBLE_AUDIO_CODECS:
                    command += [f'-c:a:{index}', 'copy']
                else:
                    command += [f'-c:a:{index}', 'aac', f'-ac:a:{index}', '2', f'-b:a:{index}', '192k']
            command += ['-movflags', '+faststart', str(output_file)]

            try:
                subprocess.run(command, capture_output=True, check=True, timeout=CONVERSION_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                raise ProjectError('视频转换超时，请稍后重试或先在本地转码后导入。', 422,
                                   code='video_compat_timeout') from None
            except (OSError, subprocess.SubprocessError):
                raise ProjectError('无法将视频转换为浏览器兼容版本，请检查原文件格式及完整性。', 422,
                                   code='video_compat_failed') from None

            handle = uuid5(task_id, 'compatible-video-upload')
            output_name = _compatible_output_name(source_asset.name)
            self.assets.stage_output(project_id, handle, output_name, output_file, expected_kind='video')

        source_ref = asset_ref(source_asset)
        provenance = AssetProvenance(
            source='manual',
            sources=(source_ref,),
            sourceItemId=item_id,
        )
        import_command = parse_command(dict(
            commandId=uuid5(task_id, 'compatible-video-import'),
            projectId=project_id,
            type='asset.import',
            payload=dict(uploadHandle=handle, name=output_name, expectedKind='video'),
        ))
        import_receipt = self.assets.execute(import_command, source='background', provenance=provenance)
        if import_receipt.status != 'applied':
            raise ProjectError('兼容视频素材登记失败。', 409, code='video_compat_failed')

        new_asset_id = gateway().upload_asset_id(project_id, handle)
        new_asset = self.assets.get(project_id, new_asset_id)

        latest = self.projects.snapshot(project_id)
        latest_item = next((entry for entry in latest.canvasItems if entry.id == item_id), None)
        if (latest_item is None or latest_item.locked or latest_item.binding.role != 'material'
                or (current_asset(latest, latest_item) is None)
                or current_asset(latest, latest_item).id != source_asset_id):
            return new_asset.id, False

        materialize_command = parse_command(dict(
            commandId=uuid5(task_id, 'compatible-video-adopt'),
            projectId=project_id,
            type='canvas.materialize',
            expectedVersions=[dict(objectType='canvas_item', id=latest_item.id, revision=latest_item.revision)],
            payload=dict(itemId=item_id, asset=asset_ref(new_asset).model_dump(mode='json')),
        ))
        adopt_receipt = self.canvas.execute(materialize_command, source='background')
        return new_asset.id, adopt_receipt.status == 'applied'

    @staticmethod
    def _probe_streams(path: Path) -> tuple[str, list[str]]:
        try:
            result = subprocess.run(
                ['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe', '-show_streams', '-of', 'json', str(path)],
                capture_output=True, check=True, timeout=15,
            )
            payload = json.loads(result.stdout)
            streams = payload.get('streams', [])
            video_stream = next(item for item in streams if item.get('codec_type') == 'video')
            video_codec = str(video_stream.get('codec_name') or '').lower()
            audio_codecs = [str(item.get('codec_name') or '').lower() for item in streams if item.get('codec_type') == 'audio']
            if not video_codec:
                raise ValueError('Missing video codec')
            return video_codec, audio_codecs
        except (OSError, subprocess.SubprocessError, ValueError, StopIteration, KeyError):
            raise ProjectError('无法读取视频流编码信息，请检查文件完整性。', 422, code='video_compat_failed') from None
