"""Local catalog lock and edit leases; project facts live in creation commits."""

from contextlib import contextmanager, nullcontext
from functools import partial
import json
import logging
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading
import time
from uuid import uuid4

from filelock import FileLock
from opendirector.domain.projects import ProjectError, identifier
from opendirector.infrastructure.process import pid_alive
from opendirector.installation import folders
from opendirector.workspace_directories import WorkspaceDirectories, ensure_private

class _DatabaseCoordinator:
    def __init__(self):
        self.lock = threading.RLock()
        self.local = threading.local()
        self.detach_lock = threading.Lock()
        self.pending_detaches: set[str] = set()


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


def read_json(path: Path, *, object_pairs_hook=None):
    path = Path(_json_path(path))
    if path.is_symlink():
        raise ProjectError("不能读取符号链接项目文件。", 409)
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=object_pairs_hook)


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


@contextmanager
def staged_json(path: Path, value):
    if Path(_json_path(path)).is_symlink():
        raise ProjectError("不能覆盖符号链接项目文件。", 409)
    fd, temporary = tempfile.mkstemp(prefix=".opendirector-", suffix=".tmp", dir=_json_path(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        yield partial(_replace_json, temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_json(path: Path, value) -> None:
    with staged_json(path, value) as publish:
        publish()


def append_jsonl(path: Path, value, *, sync: bool = True) -> None:
    target = Path(_json_path(path))
    try:
        existing = os.lstat(target)
    except FileNotFoundError:
        existing = None
    if existing is not None:
        if stat.S_ISLNK(existing.st_mode) or target.is_symlink():
            raise ProjectError("不能写入符号链接项目文件。", 409)
        if not stat.S_ISREG(existing.st_mode):
            raise ProjectError("项目内部文件必须是常规文件。", 409)
    flags = os.O_APPEND | os.O_CREAT | os.O_RDWR
    if hasattr(os, 'O_NOFOLLOW'):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(target, flags, 0o600)
    except OSError as error:
        if target.is_symlink():
            raise ProjectError("不能写入符号链接项目文件。", 409) from error
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or target.is_symlink():
            raise ProjectError("项目内部文件必须是常规文件。", 409)
        prefix = ""
        if info.st_size > 0:
            os.lseek(fd, -1, os.SEEK_END)
            if os.read(fd, 1) != b"\n":
                prefix = "\n"
        payload = (prefix + json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8")
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short write")
            view = view[written:]
        if sync:
            os.fsync(fd)
    finally:
        os.close(fd)


def write_jsonl(path: Path, values) -> None:
    target = Path(_json_path(path))
    if target.is_symlink():
        raise ProjectError("不能覆盖符号链接项目文件。", 409)
    fd, temporary = tempfile.mkstemp(prefix=".opendirector-", suffix=".tmp", dir=_json_path(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            for value in values:
                stream.write(json.dumps(value, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        _replace_json(temporary, target)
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
        startup = folders()
        home = startup.active.workspace.path if self.repository == startup.repository else self.repository
        self.root = home / "projects"
        self.state_dir = ensure_private(WorkspaceDirectories(home).state, preserve_posix_mode=True)
        self.lock = FileLock(self.state_dir / "catalog.lock", timeout=15)
        self._project_locks: dict[str, FileLock] = {}
        self._project_locks_guard = threading.Lock()
        self.database = self.state_dir / "catalog.sqlite3"
        self._db_coordinator = _db_coordinator_for(self.database)
        self._db_write_lock = self._db_coordinator.lock
        with self.transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, expires REAL NOT NULL,
                    path TEXT NOT NULL DEFAULT '',
                    client_partition TEXT NOT NULL DEFAULT '',
                    conn_count INTEGER NOT NULL DEFAULT 0,
                    detached_at REAL,
                    kind TEXT NOT NULL DEFAULT 'browser'
                )
            """)
            existing_cols = {row["name"] for row in db.execute("PRAGMA table_info(sessions)").fetchall()}
            if "client_partition" not in existing_cols:
                db.execute("ALTER TABLE sessions ADD COLUMN client_partition TEXT NOT NULL DEFAULT ''")
            if "conn_count" not in existing_cols:
                db.execute("ALTER TABLE sessions ADD COLUMN conn_count INTEGER NOT NULL DEFAULT 0")
            if "detached_at" not in existing_cols:
                db.execute("ALTER TABLE sessions ADD COLUMN detached_at REAL")
            if "kind" not in existing_cols:
                db.execute("ALTER TABLE sessions ADD COLUMN kind TEXT NOT NULL DEFAULT 'browser'")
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
            db.execute("""CREATE TABLE IF NOT EXISTS session_pages (
                session_id TEXT PRIMARY KEY, page_id TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS session_streams (
                conn_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, project_id TEXT NOT NULL, pid INTEGER NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS stream_session ON session_streams(session_id, project_id)")
            db.execute("""CREATE TRIGGER IF NOT EXISTS clear_session AFTER DELETE ON sessions BEGIN
                DELETE FROM session_streams WHERE session_id=OLD.id;
                DELETE FROM session_pages WHERE session_id=OLD.id;
            END""")
            now = time.time()
            db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            db.execute("""UPDATE sessions SET detached_at=?
                WHERE conn_count=0 AND detached_at IS NULL AND id NOT LIKE ?""",
                (now, self._AGENT_SESSION_PREFIX + "%"))

        self.reap_streams()

    def _connect_db(self, *, readonly: bool = False, timeout: float = SQLITE_WAIT_TIMEOUT_SECONDS) -> sqlite3.Connection:
        step_timeout = max(0.01, timeout if readonly else min(timeout, 0.25))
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

    def project_write_lock(self, project_id):
        key = identifier(str(project_id))
        with self._project_locks_guard:
            lock = self._project_locks.get(key)
            if lock is None:
                folder = self.state_dir / "locks"
                folder.mkdir(parents=True, exist_ok=True)
                lock = FileLock(folder / f"project-{key}.lock", timeout=15)
                self._project_locks[key] = lock
            return lock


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


    @staticmethod
    def session_page(db, session):
        row = db.execute("SELECT page_id FROM session_pages WHERE session_id=?", (session,)).fetchone()
        return row["page_id"] if row else None

    def acquire_edit_lease(self, db: sqlite3.Connection, project: dict[str, str], session: str, *,
                           persistent=False, allow_preview=False, client_partition: str = "", page_id: str = "", kind: str = "browser") -> bool:
        identifier(session)
        now = time.time()
        previous = db.execute("SELECT kind FROM sessions WHERE id=? AND expires>?", (session, now)).fetchone()
        if previous and previous['kind'] != kind:
            raise ProjectError('工程已关闭或会话已过期，请重新打开后保存。', 409, code='session_expired')
        if kind == 'cli':
            db.execute("DELETE FROM sessions WHERE kind='cli' AND expires<=?", (now,))
            db.execute("INSERT INTO sessions(id,project_id,expires,path,kind) VALUES (?,?,?,?,'cli') "
                       "ON CONFLICT(id) DO UPDATE SET project_id=excluded.project_id,expires=excluded.expires,"
                       "path=excluded.path,kind='cli'", (session, project['id'], now + self.LEASE_SECONDS, project['path']))
            return True
        editor = self.editor(db, project["id"], now=now)
        if editor and editor["id"] != session:
            can_self_heal = (
                bool(client_partition)
                and editor["client_partition"] == client_partition
                and int(editor["conn_count"] or 0) == 0
                and editor["detached_at"] is not None
                and (now - float(editor["detached_at"])) >= 2.0
            )
            if can_self_heal:
                db.execute("DELETE FROM sessions WHERE id=?", (editor["id"],))
                editor = None
            else:
                if not allow_preview:
                    raise ProjectError("该项目正在其他窗口中打开，请先关闭后再试。", 409, code="project_open_elsewhere")
                db.execute("DELETE FROM sessions WHERE id=?", (session,))
                return False
        if editor:
            if editor["path"] != project["path"]:
                raise ProjectError("项目目录已在应用外改名或移动，请复制未保存内容并刷新页面。", 409)
            persistent |= editor["expires"] == float("inf")
            client_partition = client_partition or editor["client_partition"]
        expires = float("inf") if persistent else now + self.LEASE_SECONDS
        same_page = self.session_page(db, session) == page_id
        if (editor and editor["expires"] == float("inf") and (not page_id or same_page)
                and client_partition == editor["client_partition"]):
            return True
        if not editor or (page_id and not same_page):
            db.execute("DELETE FROM session_streams WHERE session_id=?", (session,))
            db.execute("DELETE FROM session_pages WHERE session_id=?", (session,))
        if page_id:
            db.execute("INSERT OR REPLACE INTO session_pages VALUES (?,?)", (session, page_id))
        count = db.execute("SELECT count(*) FROM session_streams WHERE session_id=? AND project_id=?",
                           (session, project["id"])).fetchone()[0]
        db.execute(
            "INSERT INTO sessions(id,project_id,expires,path,client_partition,conn_count,detached_at) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET project_id=excluded.project_id,"
            "expires=excluded.expires,path=excluded.path,client_partition=excluded.client_partition,"
            "conn_count=excluded.conn_count,detached_at=excluded.detached_at,kind='browser'",
            (session, project["id"], expires, project["path"], client_partition, count, None if count else now),
        )
        return True

    def editor(self, db, project_id, *, now=None):
        return db.execute(
            "SELECT id, path, expires, client_partition, conn_count, detached_at FROM sessions "
            "WHERE project_id=? AND id NOT LIKE ? AND kind='browser' AND expires>? LIMIT 1",
            (project_id, self._AGENT_SESSION_PREFIX + "%", time.time() if now is None else now),
        ).fetchone()

    def reap_streams(self, project_id=None, partition=None):
        with self.lease_db_read() as db:
            if project_id is None:
                streams = db.execute("SELECT conn_id,pid FROM session_streams").fetchall()
            else:
                streams = db.execute(
                    "SELECT conn_id,pid FROM session_streams JOIN sessions ON sessions.id=session_streams.session_id "
                    "WHERE sessions.project_id=? AND sessions.client_partition=?", (str(project_id), partition),
                ).fetchall()
        dead = {pid for pid in {row["pid"] for row in streams} if not pid_alive(pid)}
        if dead:
            with self.lease_db_write() as db:
                for row in streams:
                    if row["pid"] in dead:
                        self._detach(db, row["conn_id"])

    def attach_stream(self, session: str, project_id, page_id: str = "") -> str | None:
        with self.lease_db_write() as db:
            if page_id and self.session_page(db, session) != page_id:
                return None
            updated = db.execute("UPDATE sessions SET conn_count=conn_count+1, detached_at=NULL "
                                 "WHERE id=? AND project_id=?", (session, str(project_id)))
            if not updated.rowcount:
                return None
            conn_id = str(uuid4())
            db.execute("INSERT INTO session_streams VALUES (?,?,?,?)", (conn_id, session, str(project_id), os.getpid()))
            return conn_id

    @staticmethod
    def _detach(db, conn_id):
        stream = db.execute("SELECT * FROM session_streams WHERE conn_id=?", (conn_id,)).fetchone()
        if stream is None:
            return
        db.execute("DELETE FROM session_streams WHERE conn_id=?", (conn_id,))
        db.execute("UPDATE sessions SET conn_count=max(0,conn_count-1), "
                   "detached_at=CASE WHEN conn_count<=1 THEN ? ELSE NULL END WHERE id=? AND project_id=?",
                   (time.time(), stream["session_id"], stream["project_id"]))

    def detach_stream(self, conn_id: str):
        try:
            with self.lease_db_write() as db:
                self._detach(db, conn_id)
        except sqlite3.Error as error:
            if not is_transient_sqlite_error(error):
                raise
            coordinator = self._db_coordinator
            with coordinator.detach_lock:
                start = not coordinator.pending_detaches
                coordinator.pending_detaches.add(conn_id)
                if start:
                    threading.Thread(target=self._retry_detaches, name="session-detach", daemon=True).start()

    def _retry_detaches(self):
        coordinator = self._db_coordinator
        delay = 0.05
        while True:
            with coordinator.detach_lock:
                pending = coordinator.pending_detaches.copy()
            try:
                with self.lease_db_write() as db:
                    for conn_id in pending:
                        self._detach(db, conn_id)
            except sqlite3.Error as error:
                if is_transient_sqlite_error(error):
                    time.sleep(delay)
                    delay = min(delay * 2, 2.0)
                    continue
                logging.getLogger(__name__).exception("Failed to detach session streams")
            with coordinator.detach_lock:
                coordinator.pending_detaches.difference_update(pending)
                if not coordinator.pending_detaches:
                    return

    def editing_state(self, db, project_id, session):
        editor = self.editor(db, project_id)
        return {'mode': 'edit' if editor and editor['id'] == session else 'preview'}

    def take_edit_ownership(self, db, project, session, *, persistent=True, client_partition: str = "", page_id: str = ""):
        db.execute("DELETE FROM sessions WHERE id=? AND kind='cli'", (session,))
        editor = self.editor(db, project['id'])
        if editor and editor['id'] != session:
            db.execute("DELETE FROM sessions WHERE id=?", (editor['id'],))
        self.acquire_edit_lease(db, project, session, persistent=persistent, client_partition=client_partition, page_id=page_id)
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

    def release(self, session: str, *, page_id: str = ""):
        with self.lease_db_read() as db:
            row = db.execute("SELECT project_id FROM sessions WHERE id=?", (session,)).fetchone()
            if row is None:
                return None
            project_id = row["project_id"]
        lock = self.project_write_lock(project_id) if project_id else nullcontext()
        with lock:
            with self.lease_db_write() as db:
                if page_id and self.session_page(db, session) != page_id:
                    return None
                row = db.execute("SELECT project_id FROM sessions WHERE id=?", (session,)).fetchone()
                if row is None:
                    return None
                db.execute("DELETE FROM sessions WHERE id=?", (session,))
                return row["project_id"]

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
