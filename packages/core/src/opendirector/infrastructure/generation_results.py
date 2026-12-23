"""Private recovery cache. Locators never appear in public task receipts."""
import anyio
import hashlib
from opendirector.infrastructure.rename import replace_file_atomic
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

from opendirector.domain.generation import GeneratedVideoTooLarge
from opendirector.domain.library.assets import MAX_ASSET_BYTES
from opendirector.domain.projects import ProjectError, identifier
from opendirector.infrastructure.app_settings import default_video_limit_mib
from opendirector.infrastructure.creation_uploads import inspect_file
from opendirector.infrastructure.local_projects import child, read_json, write_json
from opendirector.media.async_work import blocking
from opendirector.media.probe import probe_file


def _submission_digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


ARTIFACT_SUFFIXES = frozenset({'mp3', 'wav', 'm4a', 'ogg', 'flac', 'mp4', 'mov', 'webm', 'srt', 'jsonl', 'jpg'})


def _artifact_key(role, variant, track):
    parts = [role, variant or '', track or '']
    for part in parts:
        if not isinstance(part, str) or not re.fullmatch(r'[a-z0-9_:]*', part):
            raise ValueError('Artifact identity is invalid.')
    return '-'.join(parts)


def _locator_url(url):
    if not isinstance(url, str):
        raise ValueError('Locator is not a URL.')
    parts = urlsplit(url)
    if (parts.scheme not in {'http', 'https'} or not parts.hostname
            or parts.username or parts.password or len(url) > 16384):
        raise ValueError('Locator is not a URL.')
    return url


class GenerationResults:
    def __init__(self, directory, task_id, *, video_limit_mib=default_video_limit_mib):
        self.video_limit_mib = video_limit_mib
        self.root = child(Path(directory), '.generation-results')
        self.directory = child(self.root, identifier(task_id))

    def _prepare(self):
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.directory.mkdir(mode=0o700, exist_ok=True)
        if os.name == 'posix':
            self.root.chmod(0o700)
            self.directory.chmod(0o700)

    def metadata(self):
        path = child(self.directory, 'result.json')
        if not path.exists():
            return None
        try:
            value = read_json(path)
            if value['suffix'] not in {'png', 'jpg', 'jpeg', 'webp', 'gif', 'mp4', 'mov', 'webm', 'mp3', 'wav', 'md', 'txt'}:
                raise ValueError()
            if value.get('url'):
                parts = urlsplit(value['url'])
                if parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username or parts.password:
                    raise ValueError()
            return value
        except (KeyError, ValueError, TypeError):
            raise ProjectError('生成恢复缓存无效，请保留原文件并核对任务。', 409) from None

    def locator(self, suffix, url):
        self._prepare()
        parts = urlsplit(url)
        if parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username or parts.password or len(url) > 16384:
            raise ProjectError('生成结果地址无效，未重新提交生成。', 409)
        write_json(child(self.directory, 'result.json'), {'suffix': suffix, 'url': url})

    def submission(self):
        """Exact idempotent request and provider locators; never public receipts."""
        path = child(self.directory, 'submission.json')
        if not path.exists():
            return None
        try:
            record = read_json(path)
            value = record['submission']
            if not isinstance(value, dict) or record['sha256'] != _submission_digest(value):
                raise ValueError()
            return value
        except (KeyError, ValueError, TypeError):
            raise ProjectError('生成恢复缓存无效，请保留原文件并核对任务。', 409) from None

    def save_submission(self, value):
        self._prepare()
        write_json(child(self.directory, 'submission.json'), {'submission': value, 'sha256': _submission_digest(value)})

    async def stream(self, suffix, chunks, limit=MAX_ASSET_BYTES, *, artifact=None):
        await anyio.to_thread.run_sync(self._prepare)
        target = self.artifact_file(artifact) if artifact else child(self.directory, 'output')
        if not artifact:
            metadata = self.metadata()
            if metadata and metadata['suffix'] != suffix:
                raise ProjectError('生成结果格式与恢复记录不一致。', 409)
            if not metadata:
                write_json(child(self.directory, 'result.json'), {'suffix': suffix})
        fd, temporary = tempfile.mkstemp(prefix=f'{target.name}.staging-', dir=self.directory)
        size = 0
        try:
            with os.fdopen(fd, 'wb') as stream:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > min(limit, MAX_ASSET_BYTES):
                        raise ProjectError('生成结果超过 50 MB，无法保存到项目。', 413)
                    await anyio.to_thread.run_sync(stream.write, chunk)
                await anyio.to_thread.run_sync(stream.flush)
                await anyio.to_thread.run_sync(os.fsync, stream.fileno())
            staged = Path(temporary)
            if not size:
                raise ProjectError('生成服务返回了无法识别或不完整的结果。')
            expected = 'image' if suffix == 'jpg' else 'video'
            kind, _ = await anyio.to_thread.run_sync(
                lambda: inspect_file(staged, f'result.{suffix}', expected_kind=expected, verify_packets=True))
            if kind != expected:
                raise ProjectError('文件实际类型与声明类型不一致。')
            await anyio.to_thread.run_sync(replace_file_atomic, staged, target)
            if not artifact:
                write_json(child(self.directory, 'result.json'), {'suffix': suffix})
        finally:
            Path(temporary).unlink(missing_ok=True)

    def data(self, *, load=True):
        metadata = self.metadata()
        path = child(self.directory, 'output')
        if not metadata or not path.exists():
            return None
        size = path.stat().st_size
        if metadata['suffix'] in {'mp4', 'mov'} and metadata.get('fileBacked') is True:
            limit = self.video_limit_mib() * 1024 * 1024
            if size > limit:
                raise GeneratedVideoTooLarge(limit, size, 'total')
            return metadata['suffix'], path
        if size > MAX_ASSET_BYTES:
            raise ProjectError('生成恢复缓存超过大小限制。', 409)
        return metadata['suffix'], path.read_bytes() if load else None

    async def stream_video(self, chunks, declared_size=None, *, suffix='mp4'):
        limit = await blocking(self.video_limit_mib) * 1024 * 1024
        if declared_size is not None and declared_size > limit:
            raise GeneratedVideoTooLarge(limit, declared_size, 'total')
        self._prepare()
        metadata = self.metadata() or {}
        if suffix not in {'mov', 'mp4'} or metadata.get('suffix', suffix) != suffix:
            raise ProjectError('生成结果格式与恢复记录不一致。', 409)
        output = child(self.directory, 'output')
        fd, temporary = tempfile.mkstemp(prefix='.output-', dir=self.directory)
        try:
            size = 0
            with os.fdopen(fd, 'wb') as stream:
                async for chunk in chunks:
                    size += len(chunk)
                    if size > limit:
                        raise GeneratedVideoTooLarge(limit, size, 'received')
                    await blocking(stream.write, chunk)
                if not size or (declared_size is not None and size != declared_size):
                    raise ProjectError('成片下载不完整，请恢复原任务。', 502)

                def sync():
                    stream.flush()
                    os.fsync(stream.fileno())

                await blocking(sync)
            try:
                media = await blocking(probe_file, Path(temporary), 'video',
                                       include_container=True, verify_packets=True)
                if suffix not in media['container'].split(',') or (media['majorBrand'] == 'qt') != (suffix == 'mov'):
                    raise ValueError()
            except (ProjectError, ValueError):
                raise ProjectError('无法读取生成的 MP4，请恢复原任务。', 502, code='invalid_generated_video') from None
            write_json(child(self.directory, 'result.json'),
                       {**metadata, 'suffix': suffix, 'fileBacked': True})
            await blocking(replace_file_atomic, Path(temporary), output)
            return output
        finally:
            Path(temporary).unlink(missing_ok=True)

    def artifact_file(self, record):
        return child(self.directory, f"artifact-{_artifact_key(record['role'], record.get('variant'), record.get('track'))}")

    def artifacts(self):
        path = child(self.directory, 'artifacts.json')
        if not path.exists():
            return ()
        try:
            records = read_json(path)['artifacts']
            if not isinstance(records, list):
                raise TypeError()
            for record in records:
                if not isinstance(record, dict) or not isinstance(record.get('role'), str) or not record['role']:
                    raise TypeError()
                _artifact_key(record['role'], record.get('variant'), record.get('track'))
                if record.get('suffix') not in ARTIFACT_SUFFIXES:
                    raise ValueError()
            return tuple(records)
        except (KeyError, TypeError, ValueError):
            raise ProjectError('生成恢复缓存无效，请保留原文件并核对任务。', 409) from None

    def save_artifacts(self, records):
        prepared = []
        for record in records:
            data = record['data']
            if data is not None and len(data) > MAX_ASSET_BYTES:
                raise ProjectError('生成结果超过 50 MB，无法保存到项目。', 413)
            identity = {'role': record['role'], 'variant': record.get('variant'), 'track': record.get('track'),
                        'suffix': record['suffix']}
            if identity['suffix'] not in ARTIFACT_SUFFIXES:
                raise ProjectError('生成产物的文件类型无法保存到项目。', 415)
            try:
                self._prepare()
                target = self.artifact_file(identity)
            except (KeyError, ValueError):
                raise ProjectError('生成产物的标识无效，无法保存到项目。', 409) from None
            if data is None:
                if not target.is_file():
                    raise ProjectError('生成恢复缓存无效，请保留原文件并核对任务。', 409)
                prepared.append({key: value for key, value in identity.items() if value is not None})
                continue
            fd, temporary = tempfile.mkstemp(prefix='.artifact-', dir=self.directory)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                replace_file_atomic(Path(temporary), target)
            finally:
                Path(temporary).unlink(missing_ok=True)
            prepared.append({key: value for key, value in identity.items() if value is not None})
        self._prepare()
        write_json(child(self.directory, 'artifacts.json'), {'artifacts': prepared})

    def artifact_locators(self):
        path = child(self.directory, 'artifact-locators.json')
        if not path.exists():
            return ()
        try:
            records = read_json(path)['artifacts']
            if not isinstance(records, list):
                raise TypeError()
            for record in records:
                if not isinstance(record, dict) or not isinstance(record.get('role'), str) or not record['role']:
                    raise TypeError()
                _artifact_key(record['role'], record.get('variant'), record.get('track'))
                if record.get('suffix') not in ARTIFACT_SUFFIXES:
                    raise ValueError()
                _locator_url(record.get('url'))
            return tuple(records)
        except (KeyError, TypeError, ValueError):
            raise ProjectError('生成恢复缓存无效，请保留原文件并核对任务。', 409) from None

    def save_artifact_locators(self, records):
        prepared = []
        for record in records:
            identity = {'role': record.get('role'), 'variant': record.get('variant'), 'track': record.get('track'),
                        'suffix': record.get('suffix'), 'url': record.get('url')}
            if identity['suffix'] not in ARTIFACT_SUFFIXES:
                raise ProjectError('生成产物的文件类型无法保存到项目。', 415)
            try:
                _artifact_key(identity['role'], identity['variant'], identity['track'])
                _locator_url(identity['url'])
            except ValueError:
                raise ProjectError('生成产物的标识无效，无法保存到项目。', 409) from None
            prepared.append({key: value for key, value in identity.items() if value is not None})
        self._prepare()
        write_json(child(self.directory, 'artifact-locators.json'), {'artifacts': prepared})

    def save(self, suffix, data, *, harness_execution_model_id=None):
        if len(data) > MAX_ASSET_BYTES:
            raise ProjectError('生成结果超过 50 MB，无法保存到项目。', 413)
        self._prepare()
        # Metadata precedes the atomic complete-file replacement. A crash can
        # leave a locator or no output, but never a partial file named output.
        metadata = self.metadata()
        if metadata and metadata['suffix'] != suffix:
            raise ProjectError('生成结果格式与恢复记录不一致。', 409)
        execution = ({'harnessExecutionModelId': harness_execution_model_id} if harness_execution_model_id else {})
        if not metadata or execution:
            write_json(child(self.directory, 'result.json'), {**(metadata or {'suffix': suffix}), **execution})
        fd, temporary = tempfile.mkstemp(prefix='.output-', dir=self.directory)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            replace_file_atomic(Path(temporary), child(self.directory, 'output'))
            write_json(child(self.directory, 'result.json'), {'suffix': suffix, **execution})
        finally:
            Path(temporary).unlink(missing_ok=True)

    def clear(self):
        # Remove only this task's cache after the durable success receipt.
        for record in self.artifacts():
            self.artifact_file(record).unlink(missing_ok=True)
        for name in ('output', 'result.json', 'submission.json', 'artifacts.json', 'artifact-locators.json'):
            child(self.directory, name).unlink(missing_ok=True)
        for directory in (self.directory, self.root):
            try:
                directory.rmdir()
            except OSError:
                pass  # Other tasks or incomplete temporary files may remain.
