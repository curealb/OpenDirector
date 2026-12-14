"""Local catalog lock and edit leases; project facts live in creation commits."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time

from filelock import FileLock
from opendirector.domain.projects import ProjectError, identifier

class _DatabaseCoordinator:
    def __init__(self):
        self.lock = threading.RLock()
        self.local = threading.local()


_DB_COORDINATORS_GUARD = threading.Lock()
_DB_COORDINATORS: dict[str, _DatabaseCoordinator] = {}


def _db_coordinator_for(path: Path) -> _DatabaseCoordinator:
    key = os.path.abspath(path)
    with _DB_COORDINATORS_GUARD:
        coordinator = _DB_COORDINATORS.get(key)
        if coordinator is None:
            coordinator = _DatabaseCoordinator()
            _DB_COORDINATORS[key] = coordinator
        return coordinator


def is_transient_sqlite_error(error: sqlite3.Error) -> bool:
    if not isinstance(error, sqlite3.OperationalError):
        return False
    code = getattr(error, "sqlite_errorcode", None)
    if isinstance(code, int) and (code & 0xFF) in {5, 6, 10}:
        return True
    message = str(error).lower()
    return any(token in message for token in ("locked", "busy", "disk i/o error"))


SQLITE_WAIT_TIMEOUT_SECONDS = 2.0


def _retry_sqlite(operation, *, timeout: float = SQLITE_WAIT_TIMEOUT_SECONDS, db: sqlite3.Connection | None = None):
    deadline = time.monotonic() + timeout
    delay = 0.01
    while True:
        remaining = deadline - time.monotonic()
        if db is not None:
            wait_ms = max(1, min(250, int(max(remaining, 0.001) * 1000)))
            db.execute(f"PRAGMA busy_timeout = {wait_ms}")
        try:
            return operation()
        except sqlite3.Error as error:
            remaining = deadline - time.monotonic()
            if not is_transient_sqlite_error(error) or remaining <= 0:
                raise
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 0.05)

def child(directory: Path, name: str) -> Path:
    # The name often comes from a request, so the join is checked in three steps:
    # reduce it to a base name, normalize the joined path, then confirm the
    # normalized path keeps the directory as its parent. Every path handed back
    # has passed all three, and callers only ever see the normalized form.
    base = os.path.basename(name)
    if base != name or base in ('', '.', '..'):
        raise ProjectError("项目内部文件必须位于项目目录内。", 409)
    root = Path(os.path.abspath(directory))
    target = os.path.abspath(root / base)
    if target.startswith(os.path.join(str(root), '')):
        path = Path(target)
        if path.is_symlink():
            raise ProjectError("项目内部文件不能是符号链接。", 409)
        return path
    raise ProjectError("项目内部文件必须位于项目目录内。", 409)


def read_json(path: Path):
    path = Path(_json_path(path))
    if path.is_symlink():
        raise ProjectError("不能读取符号链接项目文件。", 409)
    return json.loads(path.read_text(encoding="utf-8"))


def _json_path(path: str | Path) -> str:
    # Win32 metadata APIs still apply MAX_PATH on some native installations.
    # This is lexical spelling only; never resolve a link to a different object.
    value = os.path.abspath(path)
    if sys.platform != 'win32' or value.startswith('\\\\?\\'):
        return value
    return '\\\\?\\UNC\\' + value[2:] if value.startswith('\\\\') else '\\\\?\\' + value


def _replace_json(temporary: str, path: Path) -> None:
    # Windows readers/scanners can briefly deny an atomic replacement. Retry
    # only these native errors, using the same already-flushed temporary file.
    # Never unlink the destination or fall back to an in-place write. Persistent
    # permission errors still propagate, and every attempt rechecks the link rule.
    deadline = time.monotonic() + 0.5
    while True:
        if Path(_json_path(path)).is_symlink():
            raise ProjectError("不能覆盖符号链接项目文件。", 409)
        try:
            os.replace(_json_path(temporary), _json_path(path))
            return
        except OSError as error:
            remaining = deadline - time.monotonic()
            if os.name != 'nt' or getattr(error, 'winerror', None) not in {5, 32, 33} or remaining <= 0:
                raise
            time.sleep(min(0.01, remaining))


def write_json(path: Path, value) -> None:
    if Path(_json_path(path)).is_symlink():
        raise ProjectError("不能覆盖符号链接项目文件。", 409)
    fd, temporary = tempfile.mkstemp(prefix=".opendirector-", suffix=".tmp", dir=_json_path(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        _replace_json(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class LocalProjects:
    """Coordination only; never reads, migrates or repairs old project data."""
    LEASE_SECONDS = 60
    # A run blocks project moves and deletion like a browser lease. Its
    # separate key lets browsers open or release their own editing session.
    _AGENT_SESSION_PREFIX = "agent:"

    def __init__(self, repository: Path):
        self.repository = repository.resolve()
        self.root = self.repository / "projects"
        self.state_dir = self.repository / ".opendirector"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.lock = FileLock(self.state_dir / "catalog.lock", timeout=15)
        self.database = self.state_dir / "catalog.sqlite3"
        self._db_coordinator = _db_coordinator_for(self.database)
        self._db_write_lock = self._db_coordinator.lock
        with self.transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, expires REAL NOT NULL,
                    path TEXT NOT NULL DEFAULT ''
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS sessions_project ON sessions(project_id)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS project_fences (
                    project_id TEXT PRIMARY KEY,
                    fence INTEGER NOT NULL DEFAULT 0,
                    path TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'active'
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(project_fences)").fetchall()}
            if "state" not in columns:
                db.execute("ALTER TABLE project_fences ADD COLUMN state TEXT NOT NULL DEFAULT 'active'")
            db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))

    def _connect_db(self, *, readonly: bool = False, timeout: float = SQLITE_WAIT_TIMEOUT_SECONDS) -> sqlite3.Connection:
        step_timeout = max(0.01, min(timeout, 0.25))
        step_ms = max(1, int(step_timeout * 1000))

        def open_connection():
            db = sqlite3.connect(self.database, timeout=step_timeout, isolation_level=None)
            try:
                db.row_factory = sqlite3.Row
                db.execute(f"PRAGMA busy_timeout = {step_ms}")
                if readonly:
                    db.execute("PRAGMA query_only = ON")
                return db
            except BaseException:
                db.close()
                raise

        return _retry_sqlite(open_connection, timeout=timeout)

    @contextmanager
    def lease_db_read(self, *, timeout: float = SQLITE_WAIT_TIMEOUT_SECONDS):
        db = self._connect_db(readonly=True, timeout=timeout)
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def lease_db_write(self, *, timeout: float = SQLITE_WAIT_TIMEOUT_SECONDS):
        coordinator = self._db_coordinator
        deadline = time.monotonic() + timeout
        if not coordinator.lock.acquire(timeout=timeout):
            raise sqlite3.OperationalError("database is locked")
        try:
            existing = getattr(coordinator.local, "conn", None)
            if existing is not None:
                depth = getattr(coordinator.local, "depth", 1)
                savepoint = f"od_sp_{depth}"
                coordinator.local.depth = depth + 1
                existing.execute(f"SAVEPOINT {savepoint}")
                try:
                    yield existing
                    existing.execute(f"RELEASE SAVEPOINT {savepoint}")
                except BaseException:
                    try:
                        existing.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                        existing.execute(f"RELEASE SAVEPOINT {savepoint}")
                    except sqlite3.Error:
                        pass
                    raise
                finally:
                    coordinator.local.depth = depth
                return

            remaining = max(0.01, deadline - time.monotonic())
            db = self._connect_db(readonly=False, timeout=remaining)
            try:
                remaining = max(0.01, deadline - time.monotonic())
                _retry_sqlite(lambda: db.execute("BEGIN IMMEDIATE"), timeout=remaining, db=db)
                coordinator.local.conn = db
                coordinator.local.depth = 1
                yield db
                if db.in_transaction:
                    remaining = max(0.01, deadline - time.monotonic())
                    _retry_sqlite(lambda: db.execute("COMMIT"), timeout=remaining, db=db)
            except BaseException:
                if db.in_transaction:
                    try:
                        db.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                raise
            finally:
                coordinator.local.conn = None
                coordinator.local.depth = 0
                db.close()
        finally:
            coordinator.lock.release()

    @contextmanager
    def transaction(self):
        with self.lock:
            with self.lease_db_write() as db:
                yield db


    def _check_root(self):
        if self.root.is_symlink() or self.root.resolve() != self.root:
            raise ProjectError("projects 不能是符号链接，请使用仓库内的项目文件夹。", 409)
        if self.root.exists() and not self.root.is_dir():
            raise ProjectError("仓库下的 projects 不是文件夹，请检查后重试。", 409)


    @staticmethod
    def _conflict(parent: Path, name: str, source: Path | None = None):
        for entry in parent.iterdir():
            if entry.name.casefold() == name.casefold() and entry != source:
                raise ProjectError("该位置已有同名文件或文件夹，请使用其他名称。", 409)


    def acquire_edit_lease(self, db: sqlite3.Connection, project: dict[str, str], session: str, *,
                           persistent=False, allow_preview=False) -> bool:
        identifier(session)
        now = time.time()
        editor = self.editor(db, project["id"], now=now)
        if editor and editor["id"] != session:
            if not allow_preview:
                raise ProjectError("该项目正在其他窗口中打开，请先关闭后再试。", 409, code="project_open_elsewhere")
            db.execute("DELETE FROM sessions WHERE id=?", (session,))
            return False
        if editor:
            if editor["path"] != project["path"]:
                raise ProjectError("项目目录已在应用外改名或移动，请复制未保存内容并刷新页面。", 409)
            if editor["expires"] == float("inf"):
                return True
        expires = float("inf") if persistent else now + self.LEASE_SECONDS
        db.execute(
            "INSERT INTO sessions(id,project_id,expires,path) VALUES (?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET project_id=excluded.project_id,expires=excluded.expires,path=excluded.path",
            (session, project["id"], expires, project["path"]),
        )
        return True

    def editor(self, db, project_id, *, now=None):
        return db.execute(
            "SELECT id, path, expires FROM sessions WHERE project_id=? AND id NOT LIKE ? AND expires>? LIMIT 1",
            (project_id, self._AGENT_SESSION_PREFIX + "%", time.time() if now is None else now),
        ).fetchone()

    def editing_state(self, db, project_id, session):
        editor = self.editor(db, project_id)
        return {'mode': 'edit' if editor and editor['id'] == session else 'preview'}

    def take_edit_ownership(self, db, project, session, *, persistent=True):
        editor = self.editor(db, project['id'])
        if editor and editor['id'] != session:
            db.execute("DELETE FROM sessions WHERE id=?", (editor['id'],))
        self.acquire_edit_lease(db, project, session, persistent=persistent)
        return self.editing_state(db, project['id'], session)

    def agent_session_key(self, session: str) -> str:
        return self._AGENT_SESSION_PREFIX + identifier(session)

    def start_agent_session(self, db, project_id, path: Path, session: str):
        """Called in the transaction that validates the browser lease and accepts the turn."""
        now = time.time()
        db.execute("DELETE FROM sessions WHERE expires<=? AND id LIKE ?",
                   (now, self._AGENT_SESSION_PREFIX + "%"))
        db.execute("INSERT INTO sessions(id,project_id,expires,path) VALUES (?,?,?,?)",
                   (self.agent_session_key(session), str(project_id), now + self.LEASE_SECONDS, str(path)))

    def release_agent_session(self, session: str):
        self.release(self.agent_session_key(session))

    def release(self, session: str):
        with self.lease_db_write() as db:
            db.execute("DELETE FROM sessions WHERE id=?", (session,))

    def project_fence(self, db: sqlite3.Connection, project_id) -> int:
        return self.project_fence_state(db, project_id)[0]

    def project_fence_state(self, db: sqlite3.Connection, project_id) -> tuple[int, str]:
        row = db.execute("SELECT fence, state FROM project_fences WHERE project_id=?", (str(project_id),)).fetchone()
        if row is None:
            return 0, "active"
        return int(row["fence"]), str(row["state"] or "active")

    def bump_project_fence(self, db: sqlite3.Connection, project_id, path: str | Path = "", *, state: str = "active") -> int:
        key = str(project_id)
        db.execute(
            "INSERT INTO project_fences(project_id, fence, path, state) VALUES (?, 1, ?, ?) "
            "ON CONFLICT(project_id) DO UPDATE SET fence = project_fences.fence + 1, path = excluded.path, state = excluded.state",
            (key, str(path), state),
        )
        row = db.execute("SELECT fence FROM project_fences WHERE project_id=?", (key,)).fetchone()
        return int(row["fence"]) if row else 1

    def remove_project_fence(self, db: sqlite3.Connection, project_id) -> None:
        db.execute("DELETE FROM project_fences WHERE project_id=?", (str(project_id),))

    def trashing_project_fences(self, db: sqlite3.Connection) -> tuple[str, ...]:
        rows = db.execute("SELECT project_id FROM project_fences WHERE state='trashing'").fetchall()
        return tuple(str(row["project_id"]) for row in rows)
