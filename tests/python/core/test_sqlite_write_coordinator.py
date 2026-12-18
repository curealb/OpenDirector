from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from opendirector.infrastructure.local_projects import LocalProjects, is_transient_sqlite_error
from opendirector_api.main import create_app


def _api_headers(session: str, language: str = "en-US") -> dict[str, str]:
    return {
        "X-OpenDirector-Request": "1",
        "X-OpenDirector-Session": session,
        "Accept-Language": language,
    }


def _create_and_open_project(client: TestClient, session: str) -> str:
    pid = str(uuid4())
    created = client.post(
        f"/api/creation/projects/{pid}/commands",
        headers=_api_headers(session),
        json={
            "type": "project.create",
            "projectId": pid,
            "commandId": str(uuid4()),
            "payload": {"name": f"Coord-{pid[:8]}"},
        },
    )
    assert created.status_code == 200, created.text
    opened = client.post(
        f"/api/creation/projects/{pid}/open",
        headers=_api_headers(session),
    )
    assert opened.status_code == 200, opened.text
    return pid


def test_reentrant_savepoint_commits_and_rolls_back_inner_only(tmp_path):
    store = LocalProjects(tmp_path)
    outer_sid = str(uuid4())
    inner_ok_sid = str(uuid4())
    inner_fail_sid = str(uuid4())
    pid = str(uuid4())

    with store.lease_db_write() as outer_db:
        outer_db.execute(
            "INSERT INTO sessions(id, project_id, expires, path) VALUES (?, ?, ?, ?)",
            (outer_sid, pid, 9_999_999_999.0, ""),
        )
        with store.lease_db_write() as inner_db:
            assert inner_db is outer_db
            inner_db.execute(
                "INSERT INTO sessions(id, project_id, expires, path) VALUES (?, ?, ?, ?)",
                (inner_ok_sid, pid, 9_999_999_999.0, ""),
            )
        with pytest.raises(RuntimeError, match="inner boom"):
            with store.lease_db_write() as inner_db:
                inner_db.execute(
                    "INSERT INTO sessions(id, project_id, expires, path) VALUES (?, ?, ?, ?)",
                    (inner_fail_sid, pid, 9_999_999_999.0, ""),
                )
                raise RuntimeError("inner boom")

    with store.lease_db_read() as db:
        ids = {row["id"] for row in db.execute("SELECT id FROM sessions").fetchall()}
    assert outer_sid in ids
    assert inner_ok_sid in ids
    assert inner_fail_sid not in ids


def test_concurrent_multithreaded_writes_serialize_without_database_locked(tmp_path):
    store = LocalProjects(tmp_path)
    pid = str(uuid4())
    barrier = threading.Barrier(8)
    errors: list[Exception] = []

    def writer(idx: int):
        barrier.wait()
        try:
            for step in range(10):
                with store.lease_db_write() as db:
                    db.execute(
                        "INSERT INTO sessions(id, project_id, expires, path) VALUES (?, ?, ?, ?)",
                        (f"{idx}-{step}", pid, 9_999_999_999.0, ""),
                    )
        except Exception as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(writer, i) for i in range(8)]
        for f in futs:
            f.result()

    assert errors == []
    with store.lease_db_read() as db:
        count = db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    assert count == 80


def test_coordinator_lock_wait_is_bounded_by_timeout(tmp_path):
    store = LocalProjects(tmp_path)
    entered = threading.Event()
    release = threading.Event()

    def holder():
        with store.lease_db_write():
            entered.set()
            release.wait(timeout=5.0)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert entered.wait(timeout=2.0)
    try:
        t0 = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            with store.lease_db_write(timeout=0.3):
                pass
        assert time.monotonic() - t0 < 1.5
    finally:
        release.set()
        thread.join(timeout=2.0)


def test_lease_db_read_enforces_query_only(tmp_path):
    store = LocalProjects(tmp_path)
    with store.lease_db_read() as db:
        with pytest.raises(sqlite3.OperationalError):
            db.execute(
                "INSERT INTO sessions(id, project_id, expires, path) VALUES (?, ?, ?, ?)",
                (str(uuid4()), str(uuid4()), 9_999_999_999.0, ""),
            )


def test_is_transient_sqlite_error_classification():
    assert is_transient_sqlite_error(sqlite3.OperationalError("database is locked")) is True
    assert is_transient_sqlite_error(sqlite3.OperationalError("database table is busy")) is True
    assert is_transient_sqlite_error(sqlite3.OperationalError("disk I/O error")) is True
    assert is_transient_sqlite_error(sqlite3.OperationalError("no such table: foo")) is False
    assert is_transient_sqlite_error(sqlite3.IntegrityError("UNIQUE constraint failed")) is False


def test_real_edit_session_get_succeeds_during_external_write_reservation(tmp_path):
    store = LocalProjects(tmp_path)
    app = create_app(store=store)
    session = str(uuid4())

    with TestClient(app, raise_server_exceptions=False) as client:
        pid = _create_and_open_project(client, session)
        blocker = sqlite3.connect(store.database, isolation_level=None)
        blocker.execute("BEGIN IMMEDIATE")
        try:
            response = client.get(
                f"/api/creation/projects/{pid}/edit-session",
                headers=_api_headers(session, "en-US"),
            )
            assert response.status_code == 200
            assert response.json()["mode"] == "edit"
        finally:
            blocker.execute("ROLLBACK")
            blocker.close()


def test_real_session_release_returns_bilingual_409_under_lock_and_releases_on_retry(tmp_path):
    store = LocalProjects(tmp_path)
    app = create_app(store=store)
    session = str(uuid4())

    with TestClient(app, raise_server_exceptions=False) as client:
        _create_and_open_project(client, session)
        blocker = sqlite3.connect(store.database, isolation_level=None)
        blocker.execute("BEGIN EXCLUSIVE")
        try:
            t0 = time.monotonic()
            r_en = client.delete(
                f"/api/creation/sessions/{session}",
                headers=_api_headers(session, "en-US"),
            )
            elapsed_en = time.monotonic() - t0
            assert elapsed_en < 4.0
            assert r_en.status_code == 409
            assert r_en.headers.get("retry-after") == "1"
            assert r_en.json() == {
                "detail": "Project storage is busy. Try again shortly.",
                "code": "storage_busy",
            }

            r_zh = client.delete(
                f"/api/creation/sessions/{session}",
                headers=_api_headers(session, "zh-CN"),
            )
            assert r_zh.status_code == 409
            assert r_zh.json() == {
                "detail": "项目存储正忙，请稍后重试。",
                "code": "storage_busy",
            }
        finally:
            blocker.execute("ROLLBACK")
            blocker.close()

        with store.lease_db_read() as db:
            still_held = db.execute("SELECT id FROM sessions WHERE id=?", (session,)).fetchone()
        assert still_held is not None

        retried = client.delete(
            f"/api/creation/sessions/{session}",
            headers=_api_headers(session, "en-US"),
        )
        assert retried.status_code == 200
        assert retried.json() == {"ok": True}

        with store.lease_db_read() as db:
            after_retry = db.execute("SELECT id FROM sessions WHERE id=?", (session,)).fetchone()
        assert after_retry is None


def test_fastapi_sqlite_fatal_error_returns_bilingual_503(tmp_path):
    store = LocalProjects(tmp_path)
    app = create_app(store=store)

    @app.get("/_test_sqlite_fatal")
    def _fatal():
        raise sqlite3.DatabaseError("database disk image is malformed")

    with TestClient(app, raise_server_exceptions=False) as client:
        r_en = client.get("/_test_sqlite_fatal", headers={"Accept-Language": "en-US"})
        assert r_en.status_code == 503
        assert r_en.json()["code"] == "catalog_storage_error"
        assert "catalog database" in r_en.json()["detail"].lower()
        assert "restore the file" not in r_en.json()["detail"].lower()

        r_zh = client.get("/_test_sqlite_fatal", headers={"Accept-Language": "zh-CN"})
        assert r_zh.status_code == 503
        assert r_zh.json()["code"] == "catalog_storage_error"
        assert "项目目录数据库操作失败" in r_zh.json()["detail"]
