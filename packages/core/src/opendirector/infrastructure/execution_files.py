"""Open ordinary execution files without following untrusted path components."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import stat

from opendirector.domain.projects import ProjectError


class ExecutionFileInputError(ProjectError):
    pass


@contextmanager
def _posix_file(work, parts, create, allow_empty=False):
    if os.open not in os.supports_dir_fd or not hasattr(os, 'O_NOFOLLOW'):
        raise ProjectError('当前平台不支持安全的执行产物文件读取。', 501)
    with ExitStack() as stack:
        # The filesystem root is the anchor. Opening an absolute work path
        # directly would still follow links in its ancestors. Retain every
        # descriptor so replacing a directory cannot retarget later lookups.
        parent = os.open(work.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, parent)
        for part in work.parts[1:]:
            parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL) if create else (os.O_RDONLY | os.O_NONBLOCK)
        try:
            for part in parts[:-1]:
                parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                stack.callback(os.close, parent)
            fd = os.open(parts[-1], flags | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        except FileNotFoundError as failure:
            failure.missing_execution_path = True
            raise
        stack.callback(os.close, fd)
        facts = os.fstat(fd)
        if not stat.S_ISREG(facts.st_mode) or (not create and not allow_empty and facts.st_size == 0):
            raise ExecutionFileInputError('发布产物必须是非空普通文件。')
        duplicate = os.dup(fd)
        try:
            stream = os.fdopen(duplicate, 'wb' if create else 'rb')
        except BaseException:
            # fdopen does not take ownership when construction fails.
            os.close(duplicate)
            raise
        # POSIX permits renaming an open output. Its pathname may now name
        # another writer's file; even stat-then-unlink cannot atomically prove
        # ownership. Preserve possible partial output on failure and never
        # delete by that name. Exclusive creation also protects later retries.
        with stream:
            yield stream


@contextmanager
def execution_file(execution_directory: Path, path: str, *, create=False, allow_empty=False):
    """The host supplies the root; callers may only open descendants of it.

    Pin the execution root and user directory components for the operation.
    Only a failed lookup below the pinned root marks a FileNotFoundError
    with `missing_execution_path`.
    Both implementations open its ancestry without links; after binding the
    root Windows releases lookup-only ancestors to permit project commits.
    Outputs are created exclusively. Failed POSIX writes may leave a partial
    file; inspect it and use a new output name rather than overwriting on retry.
    """
    # Do not resolve the execution root: it is a lexical authorization boundary,
    # not permission to follow a replacement symlink/junction. Both backends
    # open its entire directory chain from the filesystem anchor without links.
    # Host-created project paths are canonical already (LocalProjects); aliases
    # supplied later are rejected instead of silently changing the boundary.
    work = Path(os.path.abspath(execution_directory))
    candidate = Path(path)
    if os.name == 'nt':
        from opendirector.infrastructure.windows_execution_files import validate_path
        validate_path(execution_directory)
        validate_path(work)
        validate_path(candidate)
    candidate = candidate if candidate.is_absolute() else work / candidate
    candidate = Path(os.path.abspath(candidate))
    if not candidate.is_relative_to(work) or candidate == work:
        raise ProjectError('只能发布本轮执行目录中的文件。', 403)
    parts = candidate.relative_to(work).parts
    if os.name == 'nt':
        from opendirector.infrastructure.windows_execution_files import open_file
        opener = open_file(work, parts, create)
    else:
        opener = _posix_file(work, parts, create, allow_empty=allow_empty)
    with opener as stream:
        facts = os.fstat(stream.fileno())
        if not stat.S_ISREG(facts.st_mode) or (not create and not allow_empty and facts.st_size == 0):
            raise ExecutionFileInputError('发布产物必须是非空普通文件。')
        if facts.st_nlink != 1:
            raise ProjectError('执行文件不能包含硬链接。', 403, code='execution_file_link')
        yield stream
        if create:
            stream.flush()
            os.fsync(stream.fileno())


def is_reparse_or_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, 'is_junction', None)
    if callable(is_junction) and is_junction():
        return True
    if os.name == 'nt' and os.path.lexists(path):
        try:
            attrs = getattr(os.lstat(path), 'st_file_attributes', 0)
            if attrs & 0x400:
                return True
        except OSError:
            return True
    return False


def validate_execution_subdir(execution_directory: Path, path: str, *, create: bool = False) -> Path:
    work = Path(os.path.abspath(execution_directory))
    candidate = Path(path)
    if os.name == 'nt':
        from opendirector.infrastructure.windows_execution_files import validate_path
        try:
            validate_path(execution_directory)
            validate_path(work)
            validate_path(candidate)
        except OSError:
            raise ProjectError('只能发布本轮执行目录中的文件。', 403) from None
    target = Path(os.path.abspath(candidate if candidate.is_absolute() else work / candidate))
    if not target.is_relative_to(work):
        raise ProjectError('只能发布本轮执行目录中的文件。', 403)
    ancestor = Path(work.anchor)
    for part in work.parts[1:]:
        ancestor = ancestor / part
        if is_reparse_or_link(ancestor):
            raise ProjectError('执行文件目录不能包含符号链接。', 403)
    cur = work
    for seg in target.relative_to(work).parts:
        cur = cur / seg
        if is_reparse_or_link(cur):
            raise ProjectError('执行文件目录不能包含符号链接。', 403)
        try:
            if not stat.S_ISDIR(cur.stat().st_mode):
                raise ProjectError('执行输出路径必须是目录。', 422, code='invalid_input')
        except FileNotFoundError:
            pass
        if create:
            cur.mkdir(exist_ok=True)
    return target
