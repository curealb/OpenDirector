"""Shared C04 asset registration for uploads, text and trusted media outputs."""
from collections import OrderedDict
import contextlib
from io import BytesIO
import os
import subprocess
import shutil
from tempfile import TemporaryDirectory
from pathlib import Path
from threading import Lock
from time import monotonic
from uuid import UUID, uuid5

from opendirector.media.csv_reader import read_csv
from opendirector.media.docx import read_docx
from opendirector.media.xlsx import read_xlsx
from opendirector.domain.creation.assets import Asset, AssetDownloadFile, AssetDownloadReceipt, AssetInputError, AssetProvenance
from opendirector.domain.creation.contract_messages import contract_text
from opendirector.domain.creation.project import ProjectSnapshot
from opendirector.domain.creation.validation import ContractError
from opendirector.domain.projects import ProjectError
from opendirector.domain.library.url_import import url_import_error
from opendirector.media.downloads import download_video, validate_url, video_filename
from opendirector.media.processing import open_image, png
from opendirector.ports.files import (
    AssetFileWrite, CHUNK_BYTES, MAX_CREATION_TEXT_BYTES, copy_verified_asset, file_signature, stream_identity,
)
from opendirector.ports.gateway import gateway


VIDEO_THUMBNAIL_TIMEOUT = 30
VIDEO_THUMBNAIL_COPY_LIMIT = 16 * 1024 * 1024
MAX_IN_MEMORY_INPUT_BYTES = 512 * 1024 * 1024
VIDEO_THUMBNAIL_RUNTIME_ERROR = (
    '当前运行环境缺少生成视频缩略图所需的 FFmpeg 或图像编码能力，请安装完整版 FFmpeg 后重试。'
)
VIDEO_THUMBNAIL_ENCODERS = (
    ('libwebp', ('-c:v', 'libwebp', '-quality', '80', '-f', 'image2pipe', 'pipe:1'), True),
    ('png', ('-c:v', 'png', '-f', 'image2pipe', 'pipe:1'), False),
    ('ppm', ('-c:v', 'ppm', '-f', 'image2pipe', 'pipe:1'), False),
)


def _is_missing_ffmpeg_encoder(stderr: bytes | str | None, encoder: str) -> bool:
    if not stderr:
        return False
    text = (stderr.decode('utf-8', errors='replace') if isinstance(stderr, bytes) else stderr).lower()
    name = encoder.lower()
    return (
        f"unknown encoder '{name}'" in text
        or f"invalid encoder type '{name}'" in text
        or ('encoder' in text and 'not found' in text and (name in text or (name == 'libwebp' and 'webp' in text)))
    )


class _MissingMedia(ProjectError):
    """Only absence, never a failed integrity check, permits original resolution."""


class CreationAssets:
    def __init__(self, projects):
        self.projects = projects
        self.uploads = gateway().uploads(projects)
        self._verified = OrderedDict()
        self._verification_lock = Lock()
        self._thumbnails = OrderedDict()
        self._prepared = {}

    def stage_copy(self, project_id, handle, session, source_project_id, source_asset_id, fingerprint=None):
        """Stage another project's verified asset as an upload; its bytes never leave the server.

        Registration still goes through asset.import, so the copy is an ordinary
        upload in the target project and keeps none of the source's provenance.
        A caller that already holds the bytes passes their fingerprint, so a
        changed source is refused instead of copied.
        """
        stream, asset = self.open_media(source_project_id, source_asset_id, purpose='copy')
        with stream:
            if fingerprint is not None and fingerprint != asset.fingerprint:
                raise ProjectError('来源素材已变化。', 409)
            writer = self.uploads.begin(project_id, handle, session, asset.name, expected_kind=asset.kind)
            try:
                while chunk := stream.read(CHUNK_BYTES):
                    writer.write(chunk)
                return writer.finish(expected_asset=asset)
            finally:
                writer.abort()

    def stage_url(self, project_id, handle, session, url, *, cancelled=None):
        url = validate_url(url)
        owner = self.uploads.owner(project_id, handle, session)
        if owner is not None:
            if owner.sourceUrl != url or owner.cancelled:
                raise url_import_error('url_import_handle_conflict')
            staged = self.uploads.info(project_id, handle, session)
            if staged.status in {'ready', 'registered'}:
                return staged
        stopped = cancelled or (lambda: False)
        with TemporaryDirectory(prefix='opendirector-url-') as folder:
            video = download_video(url, Path(folder), cancelled=cancelled)
            if stopped():
                raise url_import_error('url_import_cancelled')
            writer = self.uploads.begin(project_id, handle, session, video_filename(video.title, video.path.suffix or '.mp4'),
                                        expected_kind='video', source_url=url)
            try:
                with video.path.open('rb') as stream:
                    while (chunk := stream.read(CHUNK_BYTES)) and not stopped():
                        writer.write(chunk)
                staged = None if stopped() else writer.finish()
            finally:
                writer.abort()
        if stopped():
            self.uploads.cancel(project_id, handle, session)
            raise url_import_error('url_import_cancelled')
        return staged

    def prepare_references(self, snapshot, asset_ids):
        """Only used on a command-local service, before acquiring the publication lock."""
        bindings = self.projects.media_bindings
        path, _ = self.projects._published_manifest(snapshot.project.id)
        for asset in snapshot.assets:
            if asset.id not in asset_ids or os.path.lexists(path / asset.path):
                continue
            try:
                command_id = self.projects.linked_command_id(asset)
                if not command_id:
                    continue
                if not bindings:
                    raise ProjectError('请在本机重新关联原件。', 409, code='source_unbound')
                with bindings.open_media(asset, command_id, purpose='display') as stream:
                    self._prepared[asset.id] = (asset, command_id, stream.binding_version)
            except ProjectError as error:
                self._prepared[asset.id] = error
            except OSError:
                self._prepared[asset.id] = ProjectError('无法读取原件，请检查存储设备或重试。', 409, code='storage_unavailable')

    def read_input(self, project_id, asset_id, *, snapshot=None, max_bytes=MAX_IN_MEMORY_INPUT_BYTES):
        """For local consumers whose existing interface requires bytes."""
        current = self._asset(snapshot, asset_id) if snapshot is not None else self.get(project_id, asset_id)
        if max_bytes is not None and current.metadata.size > max_bytes:
            raise ProjectError('原件体积超过当前操作内存上限，请先裁切或使用流式工具。', 413, code='media_too_large')
        stream, asset = self.open_media(project_id, asset_id, snapshot=snapshot, purpose='copy')
        with stream:
            if not hasattr(stream, 'binding_version'):
                if max_bytes is not None:
                    data = stream.read(max_bytes + 1)
                    if len(data) > max_bytes:
                        raise ProjectError('原件体积超过当前操作内存上限，请先裁切或使用流式工具。', 413, code='media_too_large')
                    return data
                return stream.read()
            if max_bytes is not None and asset.metadata.size > max_bytes:
                raise ProjectError('原件体积超过当前操作内存上限，请先裁切或使用流式工具。', 413, code='media_too_large')
            output = BytesIO()
            self.copy_stream(stream, asset, output)
            return output.getvalue()

    @staticmethod
    def copy_stream(stream, asset, destination):
        if not hasattr(stream, 'binding_version'):
            shutil.copyfileobj(stream, destination, length=CHUNK_BYTES)
            return
        copy_verified_asset(iter(lambda: stream.read(CHUNK_BYTES), b''), destination,
                            size=asset.metadata.size, fingerprint=asset.fingerprint)

    def copy_input(self, snapshot, asset, path, *, for_publication=False):
        """Freeze an input into an existing tool workspace, checking the exact bytes used."""
        stream, _ = self.open_media(asset.projectId, asset.id, snapshot=snapshot, purpose='copy')
        with stream, path.open('wb') as destination:
            self.copy_stream(stream, asset, destination)
            if for_publication and hasattr(stream, 'binding_version'):
                destination.flush()
                os.fsync(destination.fileno())
                self._prepared[asset.id] = (asset, stream.command_id, stream.binding_version)

    def check_prepared(self, snapshot):
        for asset_id in self._prepared:
            self.reference_available(snapshot.project.id, asset_id, snapshot=snapshot)

    def require_managed_output(self, snapshot, asset):
        stream, _ = self.open_media(asset.projectId, asset.id, snapshot=snapshot)
        stream.close()

    def reference_available(self, project_id, asset_id, *, snapshot=None):
        prepared = self._prepared.get(asset_id)
        if prepared is not None:
            if isinstance(prepared, Exception):
                raise prepared
            verified, command_id, version = prepared
            current = self._asset(snapshot, asset_id) if snapshot is not None else self.get(project_id, asset_id)
            if (verified != current or self.projects.linked_command_id(current) != command_id
                    or not self.projects.media_bindings.matches(current, command_id, version)):
                raise ProjectError('素材绑定已变化，请重新读取。', 409, code='source_unbound')
            return current
        stream, asset = self.open_media(project_id, asset_id, snapshot=snapshot)
        return self.check_reference_media(stream, asset)

    @staticmethod
    def check_reference_media(stream, asset):
        with stream:
            if asset.kind == 'text' and not stream.read().decode('utf-8-sig').strip():
                raise ContractError('reference_invalid', '空白文本不能作为参考。', asset.id)
        return asset

    def execute(self, command, *, session=None, source='ui', provenance=None, imported_from=None):
        replay = self.projects.replay(command)
        if replay is not None:
            return replay
        if command.type == 'asset.import':
            if provenance is None and imported_from is not None:
                # A canvas archive carried this media in with its own recorded
                # source. Mark it as imported rather than fabricating a job.
                provenance = AssetProvenance(source='imported', importedFrom=imported_from)
            return self.register(command, session=session, source=source, provenance=provenance)
        if imported_from is not None:
            raise ProjectError('只有素材导入可以声明归档来源。', 400, code='invalid_input')
        if command.type == 'asset.writeText':
            return self.write_text(command, session=session, source=source, provenance=provenance)
        if command.type == 'asset.updateMetadata':
            def update(before):
                asset = self._asset(before, command.payload.assetId)
                name = gateway().asset_name(command.payload.name)
                if name == asset.name:
                    return before
                data = before.model_dump()
                data['assets'] = [({**item.model_dump(), 'name': name, 'revision': item.revision + 1})
                                  if item.id == asset.id else item for item in before.assets]
                return ProjectSnapshot.model_validate(data)
            return self.projects.commit(command, update, session=session, source=source)
        raise ProjectError('该素材命令尚未实现。', 501, code='capability_unsupported')

    @staticmethod
    def _asset(snapshot, asset_id):
        asset = next((asset for asset in snapshot.assets if asset.id == UUID(str(asset_id))), None)
        if asset is None:
            raise ContractError('missing_object', 'Asset does not exist in this project', UUID(str(asset_id)))
        return asset

    @classmethod
    def _reference(cls, snapshot, reference):
        asset = cls._asset(snapshot, reference.assetId)
        if (asset.kind != reference.kind or asset.fingerprint != reference.fingerprint
                or asset.revision < reference.revision):
            raise ContractError('reference_invalid', 'Asset reference differs from its content', asset.id)
        return asset

    def register(self, command, *, session=None, source='ui', provenance=None, apply=None, upload_handle=None, trusted_upload=False, staged=()):
        """Trusted services may supply provenance and atomically update jobs/editors.

        HTTP never accepts these extra arguments. trusted_upload selects a server-owned
        staged file while commit still validates the caller's editing session. Generated/edited outputs
        must have real job/document evidence validated by ProjectSnapshot.
        """
        replay = self.projects.replay(command)
        if replay is not None:
            return replay
        payload = command.payload
        if command.type != 'asset.import' and not (command.type == 'artifact.publish' and upload_handle is not None):
            raise ProjectError('文件登记需要素材导入命令。')
        handle = payload.uploadHandle if command.type == 'asset.import' else upload_handle
        with contextlib.ExitStack() as locks:
            locks.enter_context(self.uploads.lock(command.projectId, handle))
            for extra_handle, _, _ in staged:
                locks.enter_context(self.uploads.lock(command.projectId, extra_handle))
            _, owner, record = self.uploads.ready(command.projectId, handle, None if trusted_upload else session)
            asset = self._import_asset(command, handle, record, provenance)
            extra_assets, writes = [], []
            for extra_handle, extra_name, extra_kind in staged:
                _, _, extra_record = self.uploads.ready(command.projectId, extra_handle, None if trusted_upload else session)
                if extra_record.kind != extra_kind:
                    raise ContractError('invalid_input', 'Produced media kind differs from the declared artifact')
                extra_id = gateway().upload_asset_id(command.projectId, extra_handle)
                extra_assets.append(Asset(id=extra_id, projectId=command.projectId, kind=extra_record.kind,
                    name=gateway().asset_name(extra_name), fingerprint=extra_record.fingerprint,
                    path=f'assets/{extra_id}', metadata=extra_record.metadata,
                    provenance=provenance or AssetProvenance(source='upload')))
                writes.append(AssetFileWrite(assetId=extra_id, uploadHandle=extra_handle,
                    fingerprint=extra_record.fingerprint, size=extra_record.metadata.size))
            write = AssetFileWrite(assetId=asset.id, uploadHandle=handle, fingerprint=asset.fingerprint, size=asset.metadata.size)
            register = self._registration(payload, asset, apply, extra_assets)
            return self.projects.commit(command, register, session=session, source=source, files=(write, *writes))

    def register_linked(self, command, record, *, session, source='ui'):
        """Register an inspected input supplied by the desktop import service."""
        if command.type != 'asset.import' or record.kind not in {'image', 'audio', 'video'}:
            raise ProjectError('原位引用仅支持图片、音频和视频。', 409)
        asset = self._import_asset(command, command.payload.uploadHandle, record)
        return self.projects.commit_linked(command, asset, self._registration(command.payload, asset),
                                           session=session, source=source)

    @staticmethod
    def _import_asset(command, handle, record, provenance=None):
        aid = gateway().upload_asset_id(command.projectId, handle)
        return Asset(id=aid, projectId=command.projectId, kind=record.kind,
                     name=gateway().asset_name(command.payload.name), fingerprint=record.fingerprint,
                     path=f'assets/{aid}', metadata=record.metadata,
                     provenance=provenance or AssetProvenance(source='upload'))

    @staticmethod
    def _registration(payload, asset, apply=None, extra_assets=()):
        def register(before):
            if payload.expectedKind is not None and payload.expectedKind != asset.kind:
                raise ContractError('invalid_input', 'Uploaded media kind differs from the command')
            existing = next((item for item in before.assets if item.id == asset.id), None)
            if existing:
                if (existing.fingerprint, existing.kind, existing.provenance) != (asset.fingerprint, asset.kind, asset.provenance):
                    raise ContractError('invalid_input', 'Upload identity is already used by another asset', asset.id)
                return before
            data = before.model_dump()
            data['assets'] = [*before.assets, asset]
            base = (before.model_copy(update={'assets': (*before.assets, *extra_assets)})
                    if extra_assets else before)
            after = ProjectSnapshot.model_validate(data) if apply is None else apply(base, asset)
            if not any(item == asset for item in after.assets):
                raise ContractError('invalid_input', 'Output registration must include its inspected asset', asset.id)
            return after
        return register

    def write_text(self, command, *, session=None, source='ui', provenance=None):
        replay = self.projects.replay(command)
        if replay is not None:
            return replay
        payload = command.payload
        name = gateway().asset_name(payload.name)
        if Path(name).suffix.lower() not in {'.txt', '.md'}:
            raise AssetInputError('文本素材名称需以 .txt 或 .md 结尾。')
        content = payload.text.encode('utf-8')
        if len(content) > MAX_CREATION_TEXT_BYTES:
            raise AssetInputError('文本素材应不超过 1 MiB（按 UTF-8 字节计算）。', 413)
        handle = uuid5(command.commandId, 'text-upload')
        writer = self.uploads.begin(command.projectId, handle, session, name, expected_kind='text',
                                    trusted=source in {'background', 'external'})
        try:
            writer.write(content)
            writer.finish()
        finally:
            writer.abort()
        # Text and imported bytes share the same stable file registration path.
        with self.uploads.lock(command.projectId, handle):
            _, _, record = self.uploads.ready(command.projectId, handle, session)
            previous = payload.previousAsset
            actual_provenance = provenance or AssetProvenance(source='manual', sources=(previous,) if previous else ())
            if previous and previous not in actual_provenance.sources:
                actual_provenance = AssetProvenance.model_validate({**actual_provenance.model_dump(),
                    'sources': (*actual_provenance.sources, previous)})
            asset_id = gateway().upload_asset_id(command.projectId, handle)
            asset = Asset(id=asset_id, projectId=command.projectId, name=name, kind='text', metadata=record.metadata,
                          fingerprint=record.fingerprint, path=f'assets/{asset_id}', provenance=actual_provenance)
            def save(before):
                if previous and self._reference(before, previous).kind != 'text':
                    raise ContractError('invalid_input', 'Only text assets can be revised as text', previous.assetId)
                return ProjectSnapshot.model_validate({**before.model_dump(), 'assets': [*before.assets, asset]})
            write = AssetFileWrite(assetId=asset.id, uploadHandle=handle, fingerprint=asset.fingerprint, size=asset.metadata.size)
            receipt = self.projects.commit(command, save, session=session, source=source, files=(write,))
        if receipt.status == 'rejected':
            try:
                self.uploads.cancel(command.projectId, handle, session)
            except (OSError, ProjectError):
                pass
        return receipt

    def stage_output(self, project_id, handle, name, source_path, *, expected_kind):
        """Local path is supplied by trusted Python code, never an HTTP payload."""
        path = Path(source_path)
        if path.is_symlink() or not path.is_file():
            raise ProjectError('输出文件必须是实际本地文件。', 409)
        writer = self.uploads.begin(project_id, handle, None, name, expected_kind=expected_kind, trusted=True)
        try:
            with path.open('rb') as stream:
                while chunk := stream.read(CHUNK_BYTES):
                    writer.write(chunk)
            return writer.finish()
        finally:
            writer.abort()

    def list(self, project_id):
        return self.projects.snapshot(project_id).assets

    def get(self, project_id, asset_id):
        try:
            return self._asset(self.projects.snapshot(project_id), asset_id)
        except ContractError:
            raise ProjectError('素材不在当前工程中。', 404) from None

    def read_text(self, project_id, asset_id):
        stream, asset = self.open_media(project_id, asset_id)
        with stream:
            if asset.kind in ('file', 'text') and asset.name.lower().endswith('.csv'):
                return read_csv(stream, asset.metadata.size)
            if asset.kind == 'file' and asset.name.lower().endswith('.docx'):
                return read_docx(stream, asset.metadata.size)
            if asset.kind == 'file' and asset.name.lower().endswith('.xlsx'):
                return read_xlsx(stream, asset.metadata.size)
            if asset.kind != 'text' or asset.metadata.size > 65536:
                raise ProjectError(contract_text('asset_not_readable'), code='asset_not_readable')
            return stream.read().decode('utf-8-sig')

    def open_media(self, project_id, asset_id, *, snapshot=None, revision=None, purpose='managed'):
        """Pin and verify bytes against a checked, immutable snapshot.

        Trusted queries may reuse a snapshot verified earlier in the same read.
        """
        if snapshot is not None and revision is not None:
            raise ValueError("An exact revision and a trusted snapshot cannot be combined.")
        if snapshot is not None:
            if snapshot.project.id != UUID(str(project_id)):
                raise ProjectError('素材读取快照不属于当前工程。', 409)
            return self.snapshot_media_reader(snapshot, purpose=purpose)(asset_id)
        path, manifest = self.projects._published_manifest(project_id)
        record, validated = self.projects._current_record(None, project_id, path, manifest)
        if not validated:
            record = self.projects._read_history(project_id, path, manifest)[0]
        asset = self._display_asset(record.snapshot, asset_id)
        if revision is not None and asset.revision != revision:
            historic = next((item for entry in self.projects._read_history(project_id, path, manifest)
                             for item in entry.snapshot.assets if item.id == asset.id and item.revision == revision), None)
            if historic is None:
                raise ProjectError(f'找不到素材 {asset.id} 的版本 {revision}。', 404,
                                   code='asset_revision_unavailable')
            asset = historic
        return self._open_verified(project_id, path, asset, purpose=purpose)

    @classmethod
    def _display_asset(cls, snapshot, asset_id):
        try:
            return cls._asset(snapshot, asset_id)
        except ContractError:
            raise ProjectError('素材不在当前工程中。', 404) from None

    def _original(self, asset, missing, purpose):
        if purpose == 'managed':
            raise missing
        command_id = self.projects.linked_command_id(asset)
        if not command_id:
            raise missing
        bindings = self.projects.media_bindings
        if not bindings:
            raise ProjectError('请在本机重新关联原件。', 409, code='source_unbound')
        return bindings.open_media(asset, command_id, purpose=purpose), asset

    def _open_verified(self, project_id, path, asset, *, purpose='display'):
        # A rename can move the project while its immutable history is read.
        # Retry path resolution only if the file has actually moved.
        try:
            stream = self._pin_asset_file(path, asset)
        except (OSError, ProjectError) as error:
            current_path, _ = self.projects._published_manifest(project_id)
            if current_path == path:
                if isinstance(error, _MissingMedia):
                    return self._original(asset, error, purpose)
                raise
            try:
                stream = self._pin_asset_file(current_path, asset)
            except _MissingMedia as missing:
                return self._original(asset, missing, purpose)
        return self._verify_media(stream, asset)

    def snapshot_media_reader(self, snapshot, *, resolved_path=None, purpose='managed'):
        """Resolve the project directory once for a batch of display reads."""
        path = resolved_path
        if path is None:
            path, _ = self.projects._published_manifest(snapshot.project.id)
        folder = gateway().directory(gateway().child(path, 'assets'))
        assets = {asset.id: asset for asset in snapshot.assets}

        def read(asset_id):
            asset = assets.get(UUID(str(asset_id)))
            if asset is None:
                raise ProjectError('素材不在当前工程中。', 404)
            try:
                stream = self._open_asset_file(folder, asset)
            except _MissingMedia as missing:
                return self._original(asset, missing, purpose)
            return self._verify_media(stream, asset)

        return read

    def snapshot_availability(self, snapshot, *, resolved_path=None, reference=False):
        """Keep managed verification, but never start an external hash from a listing."""
        read = self.snapshot_media_reader(snapshot, resolved_path=resolved_path)

        def check(asset):
            try:
                stream, checked = read(asset.id)
            except _MissingMedia:
                bindings = self.projects.media_bindings
                command_id = self.projects.linked_command_id(asset)
                if bindings and command_id and bindings.present(asset, command_id):
                    return asset
                raise
            if reference:
                return self.check_reference_media(stream, checked)
            stream.close()
            return checked

        return check

    def media_file_present(self, path, asset):
        """Cheap advisory availability for the video comparison listing."""
        try:
            with self._pin_asset_file(path, asset) as stream:
                return os.fstat(stream.fileno()).st_size == asset.metadata.size
        except _MissingMedia:
            bindings = self.projects.media_bindings
            command_id = self.projects.linked_command_id(asset)
            return bool(bindings and command_id and bindings.present(asset, command_id))

    def _verify_media(self, stream, asset):
        try:
            before = file_signature(stream)
            key = (asset.projectId, asset.id, asset.fingerprint, before)
            with self._verification_lock:
                verified = key in self._verified
            if not verified and (stream_identity(stream) != (asset.fingerprint, asset.metadata.size) or file_signature(stream) != before):
                raise ProjectError('素材文件内容已变化，已阻止返回错误媒体。', 409, code='storage_unavailable')
            with self._verification_lock:
                self._verified[key] = True
                self._verified.move_to_end(key)
                while len(self._verified) > 128:
                    self._verified.popitem(last=False)
            stream.seek(0)
            return stream, asset
        except BaseException:
            stream.close()
            raise

    @staticmethod
    def _pin_asset_file(path, asset):
        folder = gateway().directory(gateway().child(path, 'assets'))
        return CreationAssets._open_asset_file(folder, asset)

    @staticmethod
    def _open_asset_file(folder, asset):
        file = gateway().child(folder, str(asset.id))
        try:
            return os.fdopen(os.open(file, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)), 'rb')
        except FileNotFoundError:
            raise _MissingMedia('素材文件缺失，元信息与历史已保留，请恢复文件。', 409, code='storage_unavailable') from None

    def download_execution_file(self, project_id, request: AssetDownloadFile, *, execution_directory):
        stream, asset = self.open_media(project_id, request.assetId, revision=request.revision, purpose='copy')
        message = f'输出文件已存在，请选择新路径：{request.path}'
        try:
            with stream, contextlib.ExitStack() as destination:
                try:
                    output = destination.enter_context(gateway().execution_file(execution_directory, request.path, create=True))
                except FileExistsError:
                    raise AssetInputError(message, 409, code='asset_download_destination_exists') from None
                copy_verified_asset(iter(lambda: stream.read(CHUNK_BYTES), b''), output,
                                    size=asset.metadata.size, fingerprint=asset.fingerprint)
        except FileExistsError:
            raise ProjectError(message, 409, code='asset_download_destination_exists') from None
        return AssetDownloadReceipt(assetId=asset.id, revision=asset.revision, fingerprint=asset.fingerprint,
                                    mimeType=asset.metadata.mimeType, size=asset.metadata.size,
                                    path=request.path).model_dump(mode='json')

    def preview(self, project_id: UUID, asset_id: UUID, target: Path) -> dict:
        stream, asset = self.open_media(project_id, asset_id, purpose='display')
        with stream:
            target = gateway().directory(target)
            target.mkdir(parents=True, exist_ok=True)
            # open_media verifies immutable bytes before every preview. The
            # stable asset ID is sufficient to name this disposable projection;
            # repeating its fingerprint pushes Windows paths over MAX_PATH.
            stem = asset.id.hex
            if asset.kind == 'image':
                content, _ = self.thumbnail(project_id, asset_id)
                output, mime = gateway().child(target, stem + '.webp'), 'image/webp'
                output.write_bytes(content)
            elif asset.kind in {'video', 'audio'}:
                output = gateway().child(target, stem + ('.jpg' if asset.kind == 'video' else '.wav'))
                command = ['ffmpeg', '-nostdin', '-v', 'error', '-y']
                if asset.kind == 'video':
                    command += ['-vf', "scale='min(960,iw)':-2", '-frames:v', '1', '-q:v', '3']
                    mime = 'image/jpeg'
                else:
                    command += ['-t', '30', '-vn', '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le']
                    mime = 'audio/wav'
                try:
                    with TemporaryDirectory(prefix='source-', dir=target) as temporary:
                        if hasattr(stream, 'binding_version'):
                            rendered = Path(temporary) / output.name
                            protocol, source = self._ffmpeg_input()
                            stream.check()
                            subprocess.run([*command[:5], '-protocol_whitelist', protocol, '-i', source,
                                            *command[5:], str(rendered)], stdin=stream,
                                           capture_output=True, check=True, timeout=30)
                            stream.check()
                            rendered.replace(output)
                        else:
                            source = Path(temporary) / 'media'
                            with source.open('wb') as destination:
                                shutil.copyfileobj(stream, destination, length=CHUNK_BYTES)
                            subprocess.run([*command[:5], '-i', str(source), *command[5:], str(output)],
                                capture_output=True, check=True, timeout=30)
                except (OSError, subprocess.SubprocessError) as error:
                    raise ProjectError('无法生成素材预览。', 422) from error
            elif asset.kind == 'text':
                return {'assetId': str(asset.id), 'kind': asset.kind,
                    'text': stream.read(65536).decode('utf-8', errors='replace'), 'truncated': asset.metadata.size > 65536}
            else:
                raise ProjectError('该素材类型不支持预览。', 422)
        return {'assetId': str(asset.id), 'kind': asset.kind, 'metadata': asset.metadata.model_dump(mode='json'),
            'preview': {'path': str(output.resolve()), 'mimeType': mime,
                'scope': 'first_frame' if asset.kind == 'video' else 'first_30_seconds' if asset.kind == 'audio' else 'thumbnail'}}

    def browser_image(self, project_id, asset_id, *, known_fingerprint=None):
        """Original-sized display bytes, or None when the verified source is unchanged."""
        stream, asset = self.open_media(project_id, asset_id, purpose='display')
        with stream:
            if asset.metadata.mimeType not in {'image/heic', 'image/heif'}:
                raise ProjectError('该素材类型不支持预览。', 422, code='asset_preview_unsupported')
            if asset.fingerprint == known_fingerprint:
                return None, asset
            return png(open_image(stream.read())), asset

    def thumbnail(self, project_id, asset_id):
        """A bounded, disposable image or video preview of verified bytes."""
        return self._thumbnail(*self.open_media(project_id, asset_id, purpose='display'))

    def canvas_thumbnail(self, project_id, asset_id):
        """Display the verified current poster without waiting for ancestor replay."""
        snapshot, path = self.projects.canvas_read_basis(project_id)
        asset = self._display_asset(snapshot, asset_id)
        return self._thumbnail(*self._open_verified(project_id, path, asset))

    def _thumbnail(self, stream, asset):
        from PIL import Image, ImageOps
        with stream:
            if asset.kind not in {'image', 'video'}:
                raise ProjectError('只有图片和视频素材支持缩略图。', 400, code='invalid_input')
            key = (asset.kind, asset.fingerprint)
            with self._verification_lock:
                cached = self._thumbnails.get(key)
                if cached is not None:
                    self._thumbnails.move_to_end(key)
                    return cached, asset
            if asset.kind == 'video':
                value = self._video_thumbnail(stream)
            else:
                try:
                    with Image.open(stream) as source:
                        source.thumbnail((480, 480))
                        image = ImageOps.exif_transpose(source).convert('RGBA')
                        output = BytesIO()
                        image.save(output, format='WEBP', quality=80,
                            icc_profile=source.info.get('icc_profile') if source.mode in {'RGB', 'RGBA', 'P', 'PA'} else None)
                        value = output.getvalue()
                except (OSError, ValueError, EOFError, Image.DecompressionBombError):
                    raise ProjectError('无法读取图片素材。', 422, code='image_decode') from None
            with self._verification_lock:
                self._thumbnails[key] = value
                while len(self._thumbnails) > 64:
                    self._thumbnails.popitem(last=False)
            return value, asset

    @staticmethod
    def _ffmpeg_input():
        return ('fd', 'fd:') if os.name == 'nt' else ('file', '/dev/fd/0')

    @staticmethod
    def _encode_thumbnail_webp(frame: bytes) -> bytes:
        from PIL import Image, features
        if not features.check('webp'):
            raise ProjectError(VIDEO_THUMBNAIL_RUNTIME_ERROR, 503, code='video_thumbnail_runtime_unavailable')
        try:
            with Image.open(BytesIO(frame)) as image:
                converted = image.convert('RGBA' if 'A' in image.getbands() else 'RGB')
                output = BytesIO()
                converted.save(output, format='WEBP', quality=80)
                return output.getvalue()
        except KeyError:
            raise ProjectError(VIDEO_THUMBNAIL_RUNTIME_ERROR, 503, code='video_thumbnail_runtime_unavailable') from None
        except (OSError, ValueError, EOFError, Image.DecompressionBombError):
            raise ProjectError('无法读取视频素材，请检查实际格式及完整性。', 422, code='video_decode') from None

    @classmethod
    def _video_thumbnail(cls, stream):
        deadline = monotonic() + VIDEO_THUMBNAIL_TIMEOUT
        input_options = ['ffmpeg', '-nostdin', '-v', 'error']
        scale_options = [
            '-map', '0:v:0', '-an', '-filter_threads', '1',
            '-vf', "scale='min(640,iw)':'min(640,ih)':force_original_aspect_ratio=decrease",
            '-frames:v', '1',
        ]

        def render(protocol, source, encoder_options, stdin=None):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            return subprocess.run(
                [*input_options, '-protocol_whitelist', protocol, '-threads', '1',
                 '-i', source, *scale_options, *encoder_options],
                stdin=stdin, capture_output=True, check=True, timeout=remaining,
            ).stdout

        def extract(encoder_name, encoder_options):
            stream.seek(0)
            if hasattr(stream, 'binding_version'):
                stream.check()
                content = render(*cls._ffmpeg_input(), encoder_options, stream)
                stream.check()
                return content
            if os.name != 'nt':
                return render('file', '/dev/fd/0', encoder_options, stream)
            try:
                return render('fd', 'fd:', encoder_options, stream)
            except subprocess.CalledProcessError as error:
                if _is_missing_ffmpeg_encoder(error.stderr, encoder_name):
                    raise
                if monotonic() >= deadline:
                    raise TimeoutError from None
                if os.fstat(stream.fileno()).st_size > VIDEO_THUMBNAIL_COPY_LIMIT:
                    raise
                stream.seek(0)
                remaining = VIDEO_THUMBNAIL_COPY_LIMIT
                with TemporaryDirectory(prefix='opendirector-video-thumb-') as temporary:
                    source = Path(temporary) / 'media'
                    with source.open('wb') as destination:
                        while chunk := stream.read(min(CHUNK_BYTES, remaining + 1)):
                            if monotonic() >= deadline:
                                raise TimeoutError
                            if len(chunk) > remaining:
                                raise OSError
                            destination.write(chunk)
                            remaining -= len(chunk)
                    return render('file', str(source), encoder_options)

        missing_encoder = False
        try:
            for encoder_name, encoder_options, direct_webp in VIDEO_THUMBNAIL_ENCODERS:
                try:
                    content = extract(encoder_name, encoder_options)
                except subprocess.CalledProcessError as error:
                    if _is_missing_ffmpeg_encoder(error.stderr, encoder_name):
                        missing_encoder = True
                        continue
                    raise ProjectError('无法读取视频素材，请检查实际格式及完整性。', 422, code='video_decode') from None
                if content:
                    return content if direct_webp else cls._encode_thumbnail_webp(content)
                raise ProjectError('无法读取视频素材，请检查实际格式及完整性。', 422, code='video_decode')
        except (TimeoutError, subprocess.TimeoutExpired):
            raise ProjectError('生成视频缩略图超时，请稍后重试。', 504, code='video_thumbnail_timeout') from None
        except (FileNotFoundError, PermissionError):
            raise ProjectError(VIDEO_THUMBNAIL_RUNTIME_ERROR, 503, code='video_thumbnail_runtime_unavailable') from None
        except (OSError, subprocess.SubprocessError):
            raise ProjectError('无法读取视频素材，请检查实际格式及完整性。', 422, code='video_decode') from None

        if missing_encoder:
            raise ProjectError(VIDEO_THUMBNAIL_RUNTIME_ERROR, 503, code='video_thumbnail_runtime_unavailable')
        raise ProjectError('无法读取视频素材，请检查实际格式及完整性。', 422, code='video_decode')
