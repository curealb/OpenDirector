from contextlib import contextmanager
from pathlib import Path
import shutil
import threading
from uuid import uuid4

import pytest

from opendirector.agent import timing as agent_timing
from opendirector.agent.tools import AgentTools
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.project import ViewState
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure import creation_projects, recycle
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.creation_uploads import CreationUploads
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector_api.agent import Conversations


def _make_projects(tmp_path: Path) -> CreationProjects:
    return CreationProjects(LocalProjects(tmp_path))


def _create_project(projects: CreationProjects, name: str = "Lock Test"):
    project_id = uuid4()
    command = parse_command({
        "type": "project.create",
        "projectId": str(project_id),
        "commandId": str(uuid4()),
        "payload": {"name": name},
    })
    return projects.execute(command)


def _spy_catalog_lock(monkeypatch, projects: CreationProjects) -> list[int]:
    calls: list[int] = []
    original_transaction = projects.local.transaction

    @contextmanager
    def tracked_transaction():
        calls.append(1)
        with original_transaction() as db:
            yield db

    monkeypatch.setattr(projects.local, "transaction", tracked_transaction)
    return calls


def _spy_history(monkeypatch, projects: CreationProjects) -> list[int]:
    calls: list[int] = []
    original_history = projects._history

    def tracked_history(*args, **kwargs):
        calls.append(1)
        return original_history(*args, **kwargs)

    monkeypatch.setattr(projects, "_history", tracked_history)
    return calls


def test_head_verify_session_and_uploads_avoid_catalog_lock_and_history_replay(tmp_path, monkeypatch):
    projects = _make_projects(tmp_path)
    created = _create_project(projects)
    project_id = created.projectId
    session = str(uuid4())
    projects.open_canvas(project_id, session, allow_preview=True)

    uploads = CreationUploads(projects)
    tx_calls = _spy_catalog_lock(monkeypatch, projects)
    history_calls = _spy_history(monkeypatch, projects)

    assert projects.head(project_id) == created.commandId
    path, manifest = projects.verify_session(project_id, session)
    assert manifest.id == project_id
    assert path.is_dir()

    assert projects.editing_state(project_id, session) == {"mode": "edit"}
    other_session = str(uuid4())
    assert projects.take_edit_ownership(project_id, other_session) == {"mode": "edit"}
    assert projects.take_edit_ownership(project_id, session) == {"mode": "edit"}

    snapshot, state = projects.open_canvas(project_id, session, allow_preview=True)
    assert snapshot.project.id == project_id
    assert state == {"mode": "edit"}

    client_id = uuid4()
    saved_view = projects.view(
        project_id,
        client_id,
        ViewState(projectId=project_id, clientId=client_id),
        session=session,
    )
    assert saved_view.clientId == client_id

    handle = uuid4()
    writer = uploads.begin(project_id, handle, session, "notes.txt")
    try:
        writer.write(b"hello world")
        info = writer.finish()
    finally:
        writer.abort()
    assert info.status == "ready"
    assert uploads.owner(project_id, handle, session) is not None
    assert uploads.info(project_id, handle, session).status == "ready"
    assert uploads.cancel(project_id, handle, session).status == "cancelled"

    assert tx_calls == []
    assert history_calls == []


def test_l5_sqlite_sections_perform_zero_disk_scans(tmp_path, monkeypatch):
    projects = _make_projects(tmp_path)
    created = _create_project(projects)
    project_id = created.projectId
    session = str(uuid4())
    projects.open_canvas(project_id, session, allow_preview=True)
    project_dir, _ = projects._published_manifest(project_id)

    in_l5 = threading.local()
    in_l5.depth = 0
    l5_disk_calls: list[str] = []

    original_read = projects.local.lease_db_read
    original_write = projects.local.lease_db_write

    @contextmanager
    def wrapped_read(*args, **kwargs):
        in_l5.depth = getattr(in_l5, "depth", 0) + 1
        try:
            with original_read(*args, **kwargs) as db:
                yield db
        finally:
            in_l5.depth -= 1

    @contextmanager
    def wrapped_write(*args, **kwargs):
        in_l5.depth = getattr(in_l5, "depth", 0) + 1
        try:
            with original_write(*args, **kwargs) as db:
                yield db
        finally:
            in_l5.depth -= 1

    for method_name in ("_scan", "_manifest", "_current_record", "_directory_version"):
        original = getattr(projects, method_name)

        def make_spy(fn, label):
            def spy(*args, **kwargs):
                if getattr(in_l5, "depth", 0) > 0:
                    l5_disk_calls.append(label)
                return fn(*args, **kwargs)
            return spy

        monkeypatch.setattr(projects, method_name, make_spy(original, method_name))

    monkeypatch.setattr(projects.local, "lease_db_read", wrapped_read)
    monkeypatch.setattr(projects.local, "lease_db_write", wrapped_write)

    projects.open_canvas(project_id, session, allow_preview=True)
    client_id = uuid4()
    projects.view(
        project_id,
        client_id,
        ViewState(projectId=project_id, clientId=client_id),
        session=session,
    )
    projects.verify_session(project_id, session)
    projects.take_edit_ownership(project_id, session)
    assert projects.renew_agent_turn_lease(project_id, session, project_dir) is True

    assert l5_disk_calls == []


def test_project_fence_retries_open_canvas_on_concurrent_bump(tmp_path, monkeypatch):
    projects = _make_projects(tmp_path)
    created = _create_project(projects, "Before Rename")
    project_id = created.projectId
    session = str(uuid4())

    with projects.local.lease_db_read() as db:
        initial_fence = projects.local.project_fence(db, project_id)
    assert initial_fence == 1

    original_nav = projects._navigation_basis
    bumped = {"done": False}
    nav_calls = []

    def bumping_nav(pid):
        nav_calls.append(pid)
        result = original_nav(pid)
        if not bumped["done"]:
            bumped["done"] = True
            with projects.local.lease_db_write() as db:
                projects.local.bump_project_fence(db, pid, result[0][0])
        return result

    monkeypatch.setattr(projects, "_navigation_basis", bumping_nav)

    snapshot, state = projects.open_canvas(project_id, session, allow_preview=True)
    assert snapshot.project.id == project_id
    assert state == {"mode": "edit"}
    assert len(nav_calls) == 2

    projects.local.release(session)
    rename_cmd = parse_command({
        "type": "project.rename",
        "projectId": str(project_id),
        "commandId": str(uuid4()),
        "expectedVersions": [{"objectType": "project", "id": str(project_id), "revision": 1}],
        "payload": {"name": "After Rename"},
    })
    projects.execute(rename_cmd)
    with projects.local.lease_db_read() as db:
        assert projects.local.project_fence(db, project_id) == 3

    trash_cmd = parse_command({
        "type": "project.trash",
        "projectId": str(project_id),
        "commandId": str(uuid4()),
        "expectedVersions": [{"objectType": "project", "id": str(project_id), "revision": 2}],
        "payload": {},
    })
    projects.execute(trash_cmd)
    with projects.local.lease_db_read() as db:
        fence, state = projects.local.project_fence_state(db, project_id)
        assert fence == 5
        assert state == "active"


def test_recover_atomically_swaps_blocked_state_under_concurrency(tmp_path, monkeypatch):
    projects = _make_projects(tmp_path)
    created = _create_project(projects)
    project_id = str(created.projectId)

    bad_journal = projects.intents / f"{project_id}.json"
    bad_journal.write_text("{not-json", encoding="utf-8")
    with projects.local.transaction():
        projects._recover()
    assert projects._is_blocked(project_id) is True

    entered = threading.Event()
    release = threading.Event()
    original_lock = projects._publication_lock

    def gated_lock(pid):
        if str(pid) == project_id:
            entered.set()
            release.wait(timeout=5)
        return original_lock(pid)

    monkeypatch.setattr(projects, "_publication_lock", gated_lock)

    worker = threading.Thread(target=projects._recover)
    worker.start()
    assert entered.wait(timeout=5)
    try:
        assert projects._is_blocked(project_id) is True
    finally:
        release.set()
        worker.join(timeout=5)
    assert projects._is_blocked(project_id) is True


def test_view_and_agent_timing_do_not_recreate_deleted_project_root(tmp_path, monkeypatch):
    projects = _make_projects(tmp_path)
    created = _create_project(projects)
    project_id = created.projectId
    session = str(uuid4())
    projects.open_canvas(project_id, session, allow_preview=True)
    project_dir, _ = projects._published_manifest(project_id)

    original_lease = projects._lease

    def delete_root_after_lease(db, pid, path, sess, *, browser_only=False):
        original_lease(db, pid, path, sess, browser_only=browser_only)
        shutil.rmtree(path)

    monkeypatch.setattr(projects, "_lease", delete_root_after_lease)

    client_id = uuid4()
    with pytest.raises(ProjectError) as exc_info:
        projects.view(
            project_id,
            client_id,
            ViewState(projectId=project_id, clientId=client_id),
            session=session,
        )
    assert exc_info.value.status == 404
    assert not project_dir.exists()

    written = agent_timing.write(project_dir, uuid4(), {"call-1": {"startedAt": 0.0, "endedAt": 0.5}}, 0.5)
    assert written is None
    assert not project_dir.exists()


def test_conversations_queue_dispatch_cancel_and_agent_tools_workdir_skip_history_replay(tmp_path, monkeypatch):
    projects = _make_projects(tmp_path)
    created = _create_project(projects)
    project_id = created.projectId
    session = str(uuid4())
    projects.open_canvas(project_id, session, allow_preview=True)

    history_calls = _spy_history(monkeypatch, projects)
    conversations = Conversations(projects)

    first_id = str(uuid4())
    queued = conversations.queue(project_id, session, {"id": first_id, "role": "user", "text": "hello"})
    assert queued["status"] == "queued"

    dispatched = conversations.dispatch(project_id, session=session)
    assert dispatched is not None
    assert dispatched["message"]["id"] == first_id

    second_id = str(uuid4())
    conversations.queue(project_id, session, {"id": second_id, "role": "user", "text": "cancel me"})
    cancelled = conversations.cancel_queued(project_id, session=session)
    assert [item["id"] for item in cancelled] == [second_id]

    tx_calls = _spy_catalog_lock(monkeypatch, projects)
    tools = AgentTools.__new__(AgentTools)
    tools.projects = projects
    turn_id = uuid4()
    work_dir = tools._execution_work_dir(project_id, turn_id, None)
    assert work_dir.name == "work"
    explicit = tmp_path / "custom-work"
    assert tools._execution_work_dir(project_id, turn_id, explicit) == explicit

    assert tx_calls == []
    assert history_calls == []


def test_view_write_serializes_with_concurrent_rename_and_never_writes_into_reused_name(tmp_path, monkeypatch):
    projects = _make_projects(tmp_path)
    created_a = _create_project(projects, "Shared Name")
    project_a = created_a.projectId
    session = str(uuid4())
    projects.open_canvas(project_a, session, allow_preview=True)
    client_id = uuid4()

    lease_checked = threading.Event()
    allow_write = threading.Event()
    rename_started = threading.Event()
    rename_finished = threading.Event()
    errors: list[BaseException] = []

    original_lease = projects._lease

    def paused_lease(db, pid, path, sess, *, browser_only=False):
        original_lease(db, pid, path, sess, browser_only=browser_only)
        if str(pid) == str(project_a):
            lease_checked.set()
            allow_write.wait(timeout=5)

    monkeypatch.setattr(projects, "_lease", paused_lease)

    def run_view():
        try:
            projects.view(
                project_a,
                client_id,
                ViewState(projectId=project_a, clientId=client_id),
                session=session,
            )
        except BaseException as exc:
            errors.append(exc)

    def run_rename_and_reuse():
        try:
            assert lease_checked.wait(timeout=5)
            projects.local.release(session)
            rename_started.set()
            rename_cmd = parse_command({
                "type": "project.rename",
                "projectId": str(project_a),
                "commandId": str(uuid4()),
                "expectedVersions": [{"objectType": "project", "id": str(project_a), "revision": 1}],
                "payload": {"name": "Renamed A"},
            })
            projects.execute(rename_cmd)
            rename_finished.set()
        except BaseException as exc:
            errors.append(exc)

    view_thread = threading.Thread(target=run_view)
    rename_thread = threading.Thread(target=run_rename_and_reuse)
    view_thread.start()
    rename_thread.start()

    assert rename_started.wait(timeout=5)
    assert not rename_finished.wait(timeout=0.15)
    allow_write.set()

    view_thread.join(timeout=5)
    rename_thread.join(timeout=5)
    assert errors == []
    assert rename_finished.is_set()

    created_b = _create_project(projects, "Shared Name")
    project_b = created_b.projectId

    saved_a = projects.view(project_a, client_id, missing_ok=True)
    assert saved_a is not None
    assert saved_a.projectId == project_a
    assert projects.view(project_b, client_id, missing_ok=True) is None
    assert not (projects.root / str(project_b) / "views" / f"{client_id}.json").exists()


def test_view_write_serializes_with_concurrent_take_edit_ownership(tmp_path, monkeypatch):
    projects = _make_projects(tmp_path)
    created = _create_project(projects, "Takeover View")
    project_id = created.projectId
    session_a = str(uuid4())
    session_b = str(uuid4())
    projects.open_canvas(project_id, session_a, allow_preview=True)
    client_id = uuid4()

    lease_checked = threading.Event()
    allow_write = threading.Event()
    takeover_started = threading.Event()
    takeover_finished = threading.Event()
    errors: list[BaseException] = []

    original_lease = projects._lease

    def paused_lease(db, pid, path, sess, *, browser_only=False):
        original_lease(db, pid, path, sess, browser_only=browser_only)
        if str(pid) == str(project_id) and sess == session_a and not lease_checked.is_set():
            lease_checked.set()
            allow_write.wait(timeout=5)

    monkeypatch.setattr(projects, "_lease", paused_lease)

    def run_view():
        try:
            projects.view(
                project_id,
                client_id,
                ViewState(projectId=project_id, clientId=client_id, viewport={"x": 10, "y": 20, "zoom": 1.0}),
                session=session_a,
            )
        except BaseException as exc:
            errors.append(exc)

    def run_takeover():
        try:
            assert lease_checked.wait(timeout=5)
            takeover_started.set()
            state = projects.take_edit_ownership(project_id, session_b)
            assert state == {"mode": "edit"}
            takeover_finished.set()
        except BaseException as exc:
            errors.append(exc)

    view_thread = threading.Thread(target=run_view)
    takeover_thread = threading.Thread(target=run_takeover)
    view_thread.start()
    takeover_thread.start()

    assert takeover_started.wait(timeout=5)
    assert not takeover_finished.wait(timeout=0.15)
    allow_write.set()

    view_thread.join(timeout=5)
    takeover_thread.join(timeout=5)
    assert errors == []
    assert takeover_finished.is_set()
    assert projects.editing_state(project_id, session_b) == {"mode": "edit"}

    with pytest.raises(ProjectError) as exc_info:
        projects.view(
            project_id,
            client_id,
            ViewState(projectId=project_id, clientId=client_id, viewport={"x": 99, "y": 99, "zoom": 2.0}),
            session=session_a,
        )
    assert exc_info.value.status == 409
    assert exc_info.value.code == "session_expired"
    saved = projects.view(project_id, client_id, missing_ok=True)
    assert saved is not None
    assert saved.viewport.x == 10


def test_open_canvas_blocked_while_trash_removes_directory(tmp_path, monkeypatch):
    projects = _make_projects(tmp_path)
    created = _create_project(projects, "Departing Project")
    project_id = created.projectId

    remove_entered = threading.Event()
    allow_remove = threading.Event()
    errors: list[BaseException] = []
    monkeypatch.setattr(recycle, "recyclable", lambda path: False)
    original_remove = recycle.remove

    def paused_remove(path, *, recoverable):
        assert path.parent == projects.root
        assert path.name.startswith(".opendirector-trash-")
        assert not (projects.root / str(project_id)).exists()
        remove_entered.set()
        assert allow_remove.wait(timeout=5)
        return original_remove(path, recoverable=recoverable)

    monkeypatch.setattr(recycle, "remove", paused_remove)

    def run_trash():
        try:
            trash_cmd = parse_command({
                "type": "project.trash",
                "projectId": str(project_id),
                "commandId": str(uuid4()),
                "expectedVersions": [{"objectType": "project", "id": str(project_id), "revision": 1}],
                "payload": {},
            })
            projects.execute(trash_cmd)
        except BaseException as exc:
            errors.append(exc)

    trash_thread = threading.Thread(target=run_trash)
    trash_thread.start()
    assert remove_entered.wait(timeout=5)

    try:
        with pytest.raises(ProjectError) as busy_exc:
            projects.open_canvas(project_id, str(uuid4()), allow_preview=True)
        assert busy_exc.value.status == 409
        assert busy_exc.value.code == "storage_busy"
        with projects.local.lease_db_read() as db:
            rows = db.execute("SELECT id FROM sessions WHERE project_id=?", (str(project_id),)).fetchall()
            assert rows == []
    finally:
        allow_remove.set()
        trash_thread.join(timeout=5)

    assert errors == []
    with pytest.raises(ProjectError) as missing_exc:
        projects.open_canvas(project_id, str(uuid4()), allow_preview=True)
    assert missing_exc.value.status == 404


def test_startup_recovery_settles_stale_trashing_fence_after_crash(tmp_path, monkeypatch):
    projects = _make_projects(tmp_path)
    surviving = _create_project(projects, "Surviving Project")
    removed = _create_project(projects, "Removed Project")

    def crash_before_move(path, target):
        raise RuntimeError("simulated process exit before removal")

    monkeypatch.setattr(recycle, "recyclable", lambda path: False)
    monkeypatch.setattr(creation_projects, "rename_path", crash_before_move)
    trash_surviving = parse_command({
        "type": "project.trash",
        "projectId": str(surviving.projectId),
        "commandId": str(uuid4()),
        "expectedVersions": [{"objectType": "project", "id": str(surviving.projectId), "revision": 1}],
        "payload": {},
    })
    with pytest.raises(RuntimeError, match="simulated process exit"):
        projects.execute(trash_surviving)

    with projects.local.lease_db_read() as db:
        _, state = projects.local.project_fence_state(db, surviving.projectId)
        assert state == "trashing"

    removed_dir, _ = projects._published_manifest(removed.projectId)
    shutil.rmtree(removed_dir)
    with projects.local.lease_db_write() as db:
        projects.local.bump_project_fence(db, removed.projectId, "", state="trashing")

    restarted = _make_projects(tmp_path)
    with restarted.local.lease_db_read() as db:
        assert restarted.local.project_fence_state(db, surviving.projectId)[1] == "active"
        assert restarted.local.project_fence_state(db, removed.projectId)[1] == "active"

    session = str(uuid4())
    snapshot, edit_state = restarted.open_canvas(surviving.projectId, session, allow_preview=True)
    assert snapshot.project.id == surviving.projectId
    assert edit_state == {"mode": "edit"}

    client_id = uuid4()
    saved = restarted.view(
        surviving.projectId,
        client_id,
        ViewState(projectId=surviving.projectId, clientId=client_id),
        session=session,
    )
    assert saved.projectId == surviving.projectId

    with pytest.raises(ProjectError) as missing_exc:
        restarted.open_canvas(removed.projectId, str(uuid4()), allow_preview=True)
    assert missing_exc.value.status == 404
