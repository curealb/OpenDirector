"""Commit-file contracts shared by services and storage.

These values describe bytes a command will install or remove. They do not
open project directories or choose where files live.
"""
from collections.abc import Iterable
import hashlib
import os
from typing import BinaryIO
from uuid import UUID

from pydantic import Field

from opendirector.domain.creation.base import Contract, Fingerprint
from opendirector.domain.projects import ProjectError

CHUNK_BYTES = 1024 * 1024
MAX_CREATION_TEXT_BYTES = 1024 * 1024


def decode_creation_text(content: bytes) -> str:
    if len(content) > MAX_CREATION_TEXT_BYTES:
        raise ProjectError('文本素材应不超过 1 MiB。', 413)
    try:
        text = content.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise ProjectError('文本素材需使用 UTF-8 编码。') from None
    if any(ord(char) < 32 and char not in '\t\r\n' for char in text):
        raise ProjectError('文件包含非文本内容，请导入 UTF-8 文本。')
    return text


class AssetFileWrite(Contract):
    assetId: UUID = Field(description='Asset ID.')
    uploadHandle: UUID = Field(description='Server-issued staged upload ID.')
    fingerprint: Fingerprint = Field(description='Immutable content fingerprint.')
    size: int = Field(strict=True, ge=0, description='Content size in bytes.')


class AssetFileDelete(Contract):
    assetId: UUID = Field(description='Asset ID.')
    fingerprint: Fingerprint = Field(description='Immutable content fingerprint.')
    size: int = Field(strict=True, ge=0, description='Content size in bytes.')


def file_signature(stream):
    stat = os.fstat(stream.fileno())
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def stream_identity(stream, *, check=None):
    digest, size = hashlib.sha256(), 0
    while True:
        if check:
            check()
        chunk = stream.read(CHUNK_BYTES)
        if not chunk:
            break
        digest.update(chunk)
        size += len(chunk)
    return 'sha256:' + digest.hexdigest(), size


def copy_verified_asset(chunks: Iterable[bytes], output: BinaryIO, *, size: int, fingerprint: str) -> None:
    """Copy original bytes with a size bound and verify them before reporting success."""
    digest = hashlib.sha256()
    written = 0
    for chunk in chunks:
        written += len(chunk)
        if written > size:
            break
        output.write(chunk)
        digest.update(chunk)
    if written != size or 'sha256:' + digest.hexdigest() != fingerprint:
        raise ProjectError('下载内容与素材指纹或大小不一致。请检查来源并使用新文件名重试。',
                           409, code='asset_download_integrity')
