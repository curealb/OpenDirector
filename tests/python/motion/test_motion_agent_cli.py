from __future__ import annotations

import asyncio
import base64
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from typer.testing import CliRunner

from opendirector import cli
from opendirector.agent import cli_transport
from opendirector.agent.context import RunContext
from opendirector.agent.gateway import ToolGateway
from opendirector.agent.tools import AgentTools
from opendirector.application.motion import motion_skills, motion_web_render
from opendirector.application.motion.motion_web_render import _compute_legibility_report
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.creation_projects import CreationProjects
from opendirector.infrastructure.local_projects import LocalProjects
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector_api.localization import localized_error_for_language
from opendirector_api.main import create_app

pytestmark = pytest.mark.cpu


def _make_jpeg_data_url(color: tuple[int, int, int] = (24, 48, 96)) -> str:
    buf = BytesIO()
    Image.new("RGB", (64, 36), color=color).save(buf, format="JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _create_project(projects: CreationProjects, name: str = "MotionTest") -> tuple[UUID, Path, str]:
    pid = uuid4()
    projects.execute(
        parse_command({"commandId": uuid4(), "projectId": pid, "type": "project.create", "payload": {"name": name}})
    )
    session = str(uuid4())
    projects.open(pid, session)
    with projects.local.transaction() as db:
        project_dir, _, _ = projects._load(db, pid)
    return pid, project_dir, session


def test_motion_skills_catalog_omits_nonexistent_dir_and_reads_skills(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENDIRECTOR_API_URL", "http://testserver")
    monkeypatch.setattr(motion_skills, "data_root", lambda: tmp_path / "empty-user")
    monkeypatch.setattr(motion_skills, "SOURCE_ROOT", Path(__file__).resolve().parents[3])

    store = LocalProjects(tmp_path / "repo")
    app = create_app(store)
    monkeypatch.setattr(
        cli.httpx,
        "Client",
        lambda **kwargs: TestClient(app, headers=kwargs.get("headers") or {"X-OpenDirector-Request": "1"}),
    )
    monkeypatch.delenv("OPENDIRECTOR_AGENT_SOCKET", raising=False)
    monkeypatch.delenv("OPENDIRECTOR_AGENT_HOST", raising=False)
    api = TestClient(app, headers={"X-OpenDirector-Request": "1"})

    res = CliRunner().invoke(cli.app, ["motion", "skills"])
    assert res.exit_code == 0, res.output
    catalog = json.loads(res.output)
    assert "skillsDir" not in catalog
    assert catalog["readCommand"] == "opendirector motion skill-read <name> [--file <relative-path>]"
    assert any(item["name"] == "motion-director" for item in catalog["skills"])

    override_dir = tmp_path / "empty-user" / ".opendirector" / "motion-skills" / "custom-style"
    override_dir.mkdir(parents=True)
    (override_dir / "SKILL.md").write_text(
        "---\nname: custom-style\ndescription: Custom brand style\n---\n# Custom Style\nUse #112233.\n",
        encoding="utf-8",
    )
    res_with_dir = CliRunner().invoke(cli.app, ["motion", "skills"])
    assert res_with_dir.exit_code == 0, res_with_dir.output
    catalog_with_dir = json.loads(res_with_dir.output)
    assert Path(catalog_with_dir["skillsDir"]).is_dir()

    read_main = CliRunner().invoke(cli.app, ["motion", "skill-read", "motion-director"])
    assert read_main.exit_code == 0, read_main.output
    main_doc = json.loads(read_main.output)
    assert main_doc["ok"] is True
    assert main_doc["name"] == "motion-director"
    assert main_doc["file"] == "SKILL.md"
    assert "data-clip-id" in main_doc["content"] or "CONSULT vs EXECUTE" in main_doc["content"]

    read_ref = CliRunner().invoke(
        cli.app,
        ["motion", "skill-read", "motion-director", "--file", "references/web-motion-cookbook.md"],
    )
    assert read_ref.exit_code == 0, read_ref.output
    ref_doc = json.loads(read_ref.output)
    assert ref_doc["ok"] is True
    assert ref_doc["file"] == "references/web-motion-cookbook.md"
    assert "data-clip-id" in ref_doc["content"]

    missing_en = api.get("/api/creation/motion/skills/does-not-exist", headers={"Accept-Language": "en-US"})
    assert missing_en.status_code == 404
    assert missing_en.json()["code"] == "motion_skill_not_found"
    assert "Motion Director skill" in missing_en.json()["detail"]

    traversal_en = api.get(
        "/api/creation/motion/skills/motion-director",
        params={"file": "../../etc/passwd"},
        headers={"Accept-Language": "en-US"},
    )
    assert traversal_en.status_code == 422
    assert traversal_en.json()["code"] == "motion_skill_invalid"

    for code, status in (("motion_skill_not_found", 404), ("motion_skill_invalid", 422)):
        zh = "中文错误提示"
        assert localized_error_for_language("zh-CN", chinese=zh, status=status, code=code) == zh
        en = localized_error_for_language("en-US", chinese=zh, status=status, code=code)
        assert zh not in en and "Motion Director" in en


def test_http_cli_motion_save_files_scene_incremental_edits_cas_and_locks(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("OPENDIRECTOR_API_URL", "http://testserver")
    def invoke(_app, arguments):
        monkeypatch.setattr(sys, "argv", ["opendirector", *arguments])
        with pytest.raises(SystemExit) as exited:
            cli.main()
        captured = capsys.readouterr()
        return SimpleNamespace(exit_code=exited.value.code, output=captured.out)

    store = LocalProjects(tmp_path / "repo")
    app = create_app(store)
    monkeypatch.setattr(
        cli.httpx,
        "Client",
        lambda **kwargs: TestClient(app, headers=kwargs.get("headers") or {"X-OpenDirector-Request": "1"}),
    )
    monkeypatch.delenv("OPENDIRECTOR_AGENT_SOCKET", raising=False)
    monkeypatch.delenv("OPENDIRECTOR_AGENT_HOST", raising=False)

    pid = str(uuid4())
    create_proj = invoke(cli.app, ["--project", pid, "project", "create", "--name", "HttpMotion"])
    assert create_proj.exit_code == 0, create_proj.output

    work = tmp_path / "work"
    work.mkdir()
    html_path = work / "stage.html"
    css_path = work / "stage.css"
    js_path = work / "stage.js"
    html_path.write_text(
        '<div data-clip-id="bg" data-track="shape" data-start="0" data-end="8" data-locked="true" class="bg"></div>\n'
        '<h1 data-clip-id="hero" data-track="text" data-editable="text" data-start="0.2" data-end="6.0" class="hero">Hello Motion</h1>',
        encoding="utf-8",
    )
    css_path.write_text(
        '.bg { position: absolute; inset: 0; background: var(--bg); }\n'
        '.hero { position: absolute; left: 160px; top: 200px; font-size: 96px; color: var(--text); }',
        encoding="utf-8",
    )
    js_path.write_text(
        'const el = ctx.stage.querySelector(\'[data-clip-id="hero"]\');\n'
        'if (el) el.style.opacity = String(Math.min(1, ctx.progress + 0.5));',
        encoding="utf-8",
    )

    op_create = str(uuid4())
    create_args = [
        "--project", pid, "--operation-id", op_create,
        "motion", "save-files", "--create",
        "--x", "120", "--y", "80", "--title", "Opening",
        "--html-file", str(html_path),
        "--css-file", str(css_path),
        "--script-file", str(js_path),
        "--duration", "8",
    ]
    r1 = invoke(cli.app, create_args)
    assert r1.exit_code == 0, r1.output
    created = json.loads(r1.output)
    editor_id = created["editorId"]
    item_id = created["itemId"]
    assert created["revision"] == 1
    assert created["expectedVersion"] == f"editor_document:{editor_id}:1"

    r1_replay = invoke(cli.app, create_args)
    assert r1_replay.exit_code == 0, r1_replay.output
    assert json.loads(r1_replay.output)["editorId"] == editor_id

    r1_conflict = invoke(cli.app, [*create_args[:-1], "10"])
    assert r1_conflict.exit_code != 0
    assert json.loads(r1_conflict.output)["code"] == "command_conflict"

    scene_compact = json.loads(
        invoke(cli.app, ["--project", pid, "motion", "scene", "--editor-id", editor_id]).output
    )
    assert scene_compact["clipCount"] == 2
    assert "html" not in scene_compact and "css" not in scene_compact
    assert scene_compact["expectedVersion"] == f"editor_document:{editor_id}:1"

    scene_scoped = json.loads(
        invoke(
            cli.app,
            [
                "--project", pid, "motion", "scene", "--editor-id", editor_id,
                "--include-source", "--clip-id", "hero", "--section", "html",
            ],
        ).output
    )
    assert scene_scoped["htmlScope"] == "clip:hero"
    assert "Hello Motion" in scene_scoped["html"]
    assert 'data-clip-id="bg"' not in scene_scoped["html"]

    missing_ver = invoke(
        cli.app,
        ["--project", pid, "motion", "set-theme", "--editor-id", editor_id, "--accent-color", "#FF6B4A"],
    )
    assert missing_ver.exit_code != 0
    assert json.loads(missing_ver.output)["code"] == "version_required"

    op_theme = str(uuid4())
    theme_args = [
        "--project", pid, "--operation-id", op_theme,
        "motion", "set-theme", "--editor-id", editor_id,
        "--expected-revision", "1", "--accent-color", "#FF6B4A", "--duration", "9.5",
    ]
    r_theme = invoke(cli.app, theme_args)
    assert r_theme.exit_code == 0, r_theme.output
    theme_out = json.loads(r_theme.output)
    assert theme_out["revision"] == 2

    r_theme_replay = invoke(cli.app, theme_args)
    assert r_theme_replay.exit_code == 0, r_theme_replay.output
    assert json.loads(r_theme_replay.output)["revision"] == 2

    stale = invoke(
        cli.app,
        [
            "--project", pid, "motion", "set-theme", "--editor-id", editor_id,
            "--expected-revision", "1", "--accent-color", "#00AA88",
        ],
    )
    assert stale.exit_code != 0
    assert json.loads(stale.output)["status"] == "rejected"

    locked_fail = invoke(
        cli.app,
        [
            "--project", pid, "motion", "upsert-clip", "--editor-id", editor_id,
            "--expected-revision", "2", "--clip-id", "bg",
            "--html", '<div data-clip-id="bg" data-track="shape" class="bg"></div>',
        ],
    )
    assert locked_fail.exit_code != 0
    assert json.loads(locked_fail.output)["code"] == "role_restricted"

    r_upsert = invoke(
        cli.app,
        [
            "--project", pid, "motion", "upsert-clip", "--editor-id", editor_id,
            "--expected-revision", "2", "--clip-id", "badge",
            "--html", '<div data-clip-id="badge" data-track="text" data-editable="text" data-start="1" data-end="5">NEW</div>',
            "--css", '[data-clip-id="badge"] { left: 160px; top: 120px; font-size: 36px; }',
        ],
    )
    assert r_upsert.exit_code == 0, r_upsert.output
    assert json.loads(r_upsert.output)["revision"] == 3

    r_patch = invoke(
        cli.app,
        [
            "--project", pid, "motion", "patch-clips", "--editor-id", editor_id,
            "--expected-revision", "3",
            "--patches", '[{"id":"hero","text":"Updated Motion","dy":-20}]',
        ],
    )
    assert r_patch.exit_code == 0, r_patch.output
    assert json.loads(r_patch.output)["revision"] == 4

    r_css = invoke(
        cli.app,
        [
            "--project", pid, "motion", "patch-css", "--editor-id", editor_id,
            "--expected-revision", "4",
            "--find", "font-size: 96px;", "--replace", "font-size: 76px;",
        ],
    )
    assert r_css.exit_code == 0, r_css.output
    assert json.loads(r_css.output)["revision"] == 5

    r_js = invoke(
        cli.app,
        [
            "--project", pid, "motion", "patch-script", "--editor-id", editor_id,
            "--expected-revision", "5",
            "--find", "0.5", "--replace", "0.65",
        ],
    )
    assert r_js.exit_code == 0, r_js.output
    assert json.loads(r_js.output)["revision"] == 6

    r_rm = invoke(
        cli.app,
        [
            "--project", pid, "motion", "remove-clips", "--editor-id", editor_id,
            "--expected-revision", "6", "--clip-id", "badge",
        ],
    )
    assert r_rm.exit_code == 0, r_rm.output
    assert json.loads(r_rm.output)["revision"] == 7

    lock_node = invoke(
        cli.app,
        [
            "--project", pid, "canvas", "update",
            "--item-id", item_id, "--locked", "true",
            "--expected-version", f"canvas_item:{item_id}:1",
        ],
    )
    assert lock_node.exit_code == 0, lock_node.output

    blocked_by_node_lock = invoke(
        cli.app,
        [
            "--project", pid, "motion", "set-theme", "--editor-id", editor_id,
            "--expected-revision", "7", "--accent-color", "#22CC88",
        ],
    )
    assert blocked_by_node_lock.exit_code != 0
    assert json.loads(blocked_by_node_lock.output)["status"] == "rejected"

    reopened = CreationProjects(LocalProjects(tmp_path / "repo")).snapshot(UUID(pid))
    saved_doc = next(d for d in reopened.editorDocuments if str(d.id) == editor_id)
    assert saved_doc.revision == 7
    assert saved_doc.data.duration == 9.5
    assert saved_doc.data.web.theme.accentColor == "#FF6B4A"
    assert "font-size: 76px;" in saved_doc.data.web.css
    assert "0.65" in saved_doc.data.web.script
    assert saved_doc.data.web.overrides["hero"].text == "Updated Motion"
    assert 'data-clip-id="badge"' not in saved_doc.data.web.html


def test_live_agent_cli_execution_bounds_inspect_sheets_and_legibility(tmp_path: Path, monkeypatch) -> None:
    frame_typos = [
        (
            1.2,
            [
                {
                    "clipId": "subtitle",
                    "text": "Overflowing long subtitle copy",
                    "stageFontPx": 42.0,
                    "fontPxAt360": 7.88,
                    "shortSidePct": 3.89,
                    "overflowing": True,
                    "safeZoneBleed": True,
                }
            ],
            [],
        ),
        (
            2.4,
            [
                {
                    "clipId": "subtitle",
                    "text": "Overflowing long subtitle copy",
                    "stageFontPx": 42.0,
                    "fontPxAt360": 7.88,
                    "shortSidePct": 3.89,
                    "overflowing": True,
                    "safeZoneBleed": False,
                }
            ],
            [],
        ),
    ]
    leg = _compute_legibility_report(frame_typos, width=1920, height=1080)
    assert leg["textOverflowCount"] == 1
    assert leg["overflowingClips"] == [
        {
            "clipId": "subtitle",
            "text": "Overflowing long subtitle copy",
            "frames": 2,
            "times": [1.2, 2.4],
            "stageFontPx": 42.0,
        }
    ]
    assert leg["safeZoneBleedCount"] == 1
    assert leg["safeZoneBleedClips"][0]["clipId"] == "subtitle"

    seen_inspect_kwargs: list[dict] = []
    sheet_url = _make_jpeg_data_url((40, 80, 140))
    mobile_url = _make_jpeg_data_url((90, 40, 120))

    def _fake_inspect(**kwargs):
        seen_inspect_kwargs.append(kwargs)
        out = {
            "ok": True,
            "mode": kwargs.get("mode") or ("seam" if kwargs.get("seam_at") is not None else "overview"),
            "frameCount": 2,
            "frames": [{"time": 0.4, "activeClips": []}, {"time": 2.8, "activeClips": []}],
            "legibility": leg,
        }
        if kwargs.get("include_image"):
            out["filmstripDataUrl"] = sheet_url
            if kwargs.get("mobile_preview"):
                out["mobileFilmstripDataUrl"] = mobile_url
        return out

    monkeypatch.setattr(motion_web_render, "inspect_web_motion_frames", _fake_inspect)

    store = LocalProjects(tmp_path / "repo")
    projects = CreationProjects(store)
    configs = ModelConfigs(store.repository)
    pid, project_dir, _ = _create_project(projects, "LiveAgentMotion")
    agent_session = str(uuid4())
    with store.transaction() as db:
        store.start_agent_session(db, pid, project_dir, agent_session)

    work = tmp_path / "exec-work"
    work.mkdir()
    outside = tmp_path / "outside.html"
    outside.write_text('<h1 data-clip-id="x">Escape</h1>', encoding="utf-8")
    (work / "stage.html").write_text(
        '<h1 data-clip-id="hero" data-track="text" data-editable="text" data-start="0" data-end="6">Live Stage</h1>',
        encoding="utf-8",
    )

    turn_id = uuid4()
    run_ctx = RunContext(
        runtime="antigravity",
        project_id=pid,
        turn_id=turn_id,
        session=agent_session,
        directory=project_dir,
        config=None,
        messages=[{"role": "user", "content": "Create motion"}],
        selected_skills=[],
    )
    gateway = ToolGateway(AgentTools(projects, None, configs), run_ctx)
    gateway.execution_directory = work

    async def _exercise_live_cli() -> None:
        queue: asyncio.Queue = asyncio.Queue()
        with TemporaryDirectory(dir="/tmp", prefix="od-sock-") as sock_dir:
            async with cli_transport.turn_environment(work, gateway, queue, sock_dir) as env:
                def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
                    return subprocess.run(
                        [sys.executable, "-m", "opendirector.cli", *args],
                        cwd=work,
                        env=env,
                        text=True,
                        capture_output=True,
                        timeout=20,
                    )

                escaped = await asyncio.to_thread(
                    _run_cli, "motion", "save-files", "--create", "--html-file", str(outside)
                )
                assert escaped.returncode != 0

                op1 = str(uuid4())
                created_proc = await asyncio.to_thread(
                    _run_cli,
                    "--operation-id", op1,
                    "motion", "save-files", "--create",
                    "--x", "40", "--y", "60", "--html-file", "stage.html", "--duration", "6",
                )
                assert created_proc.returncode == 0, created_proc.stderr + created_proc.stdout
                created = json.loads(created_proc.stdout)
                editor_id = created["editorId"]
                assert gateway.run.edited_documents[editor_id] == 1

                insp1_proc = await asyncio.to_thread(
                    _run_cli,
                    "motion", "inspect",
                    "--editor-id", editor_id,
                    "--times", "0.4,2.8",
                    "--seam-at", "2.0",
                    "--mobile-preview",
                    "--output-dir", "sheets",
                )
                assert insp1_proc.returncode == 0, insp1_proc.stderr + insp1_proc.stdout
                insp1 = json.loads(insp1_proc.stdout)
                assert "filmstripDataUrl" not in insp1
                assert "mobileFilmstripDataUrl" not in insp1
                assert Path(insp1["filmstripPath"]).is_file()
                assert Path(insp1["mobileFilmstripPath"]).is_file()
                with Image.open(insp1["filmstripPath"]) as sheet:
                    assert sheet.format == "JPEG"
                assert insp1["legibility"]["overflowingClips"][0]["clipId"] == "subtitle"

                insp2_proc = await asyncio.to_thread(
                    _run_cli,
                    "motion", "inspect",
                    "--editor-id", editor_id,
                    "--range", "1.0,3.0", "--count", "2", "--clip-id", "hero",
                    "--targets", '[data-clip-id="hero"]',
                    "--output-dir", "sheets",
                )
                assert insp2_proc.returncode == 0, insp2_proc.stderr + insp2_proc.stdout
                insp2 = json.loads(insp2_proc.stdout)
                assert insp2["filmstripPath"] != insp1["filmstripPath"]
                assert Path(insp2["filmstripPath"]).is_file()

                bad_out = await asyncio.to_thread(
                    _run_cli,
                    "motion", "inspect",
                    "--editor-id", editor_id,
                    "--output-dir", str(tmp_path / "escaped-sheets"),
                )
                assert bad_out.returncode != 0
                if sys.platform != "win32":
                    (work / "linked-sheets").symlink_to(tmp_path, target_is_directory=True)
                    bad_link = await asyncio.to_thread(
                        _run_cli, "motion", "inspect", "--editor-id", editor_id,
                        "--output-dir", "linked-sheets",
                    )
                    assert bad_link.returncode != 0
                    assert not list(tmp_path.glob("filmstrip*.jpg"))
                assert gateway.motion_inspect_session is not None
                session = gateway.motion_inspect_session
        assert seen_inspect_kwargs[0]["chrome_session"] is seen_inspect_kwargs[1]["chrome_session"]
        assert session._closed
        assert gateway.motion_inspect_session is None
        await gateway.close()

    asyncio.run(_exercise_live_cli())
    assert seen_inspect_kwargs[0]["times"] == [0.4, 2.8]
    assert seen_inspect_kwargs[0]["seam_at"] == 2.0
    assert seen_inspect_kwargs[0]["mobile_preview"] is True
    assert seen_inspect_kwargs[0]["mode"] is None
    assert seen_inspect_kwargs[1]["time_range"] == [1.0, 3.0]
    assert seen_inspect_kwargs[1]["count"] == 2
    assert seen_inspect_kwargs[1]["clip_id"] == "hero"
    assert seen_inspect_kwargs[1]["targets"] == ['[data-clip-id="hero"]']


@pytest.mark.parametrize("corrected_name", ["stage.html", "draft.html"], ids=["correct-path", "supply-missing-file"])
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
@pytest.mark.anyio
async def test_live_motion_save_retries_missing_input_with_original_id(tmp_path: Path, corrected_name: str) -> None:
    store = LocalProjects(tmp_path / "repo")
    projects = CreationProjects(store)
    pid, project_dir, session = _create_project(projects)
    run = RunContext(runtime="codex", project_id=pid, turn_id=uuid4(), session=session,
                     directory=project_dir, config=None, messages=[], selected_skills=[])
    gateway = ToolGateway(AgentTools(projects, None, ModelConfigs(store.repository)), run)
    work = tmp_path / "work"
    work.mkdir()
    gateway.execution_directory = work
    operation_id = str(uuid4())
    with TemporaryDirectory(prefix="od-cli-") as sock_dir:
        async with cli_transport.turn_environment(work, gateway, asyncio.Queue(), sock_dir) as env:
            async def save(name: str, *options: str, expected_exit: int = 0) -> dict:
                proc = await asyncio.to_thread(
                    subprocess.run, [sys.executable, "-m", "opendirector.cli", "--operation-id", operation_id,
                                     "motion", "save-files", "--html-file", str(work / name), *options],
                    env=env, capture_output=True, text=True, timeout=20,
                )
                assert proc.returncode == expected_exit, proc.stdout + proc.stderr
                return json.loads(proc.stdout)

            missing = await save("draft.html", expected_exit=1)
            assert missing["code"] == "invalid_input"
            assert not projects.snapshot(pid).editorDocuments

            (work / corrected_name).write_text('<div data-clip-id="hero" data-track="text">Retry</div>', encoding="utf-8")
            receipt = await save(corrected_name)
            assert receipt["status"] == "applied" and receipt["commandId"] == operation_id
            assert await save(corrected_name) == receipt
            conflict = await save(corrected_name, "--duration", "10", expected_exit=1)
            assert conflict["code"] == "command_conflict"

    reopened = CreationProjects(LocalProjects(store.repository)).open(pid, session)
    assert [str(doc.id) for doc in reopened.editorDocuments] == [receipt["editorId"]]


@pytest.mark.parametrize("lease_state", ["expired", "swept"])
@pytest.mark.parametrize("project_change", ["rename", "trash"])
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
@pytest.mark.anyio
async def test_motion_edit_recovers_expired_agent_lease_unless_project_moved_or_trashed(tmp_path: Path, lease_state, project_change) -> None:
    store = LocalProjects(tmp_path / "repo")
    projects = CreationProjects(store)
    configs = ModelConfigs(store.repository)
    pid, project_dir, browser_session = _create_project(projects, "SleepRecovery")
    agent_session = str(uuid4())
    with store.transaction() as db:
        store.start_agent_session(db, pid, project_dir, agent_session)
    store.release(browser_session)

    work = tmp_path / "work"
    work.mkdir()
    run_ctx = RunContext(
        runtime="antigravity",
        project_id=pid,
        turn_id=uuid4(),
        session=agent_session,
        directory=project_dir,
        config=None,
        messages=[{"role": "user", "content": "Long turn"}],
        selected_skills=[],
    )
    gateway = ToolGateway(AgentTools(projects, None, configs), run_ctx)
    gateway.execution_directory = work

    with store.transaction() as db:
        statement = "UPDATE sessions SET expires=0 WHERE id=?" if lease_state == "expired" else "DELETE FROM sessions WHERE id=?"
        db.execute(statement, (store.agent_session_key(agent_session),))

    res = await gateway.call(
            "c-save",
            "motion_edit",
            {
                "action": "save_files",
                "create": True,
                "html": '<h1 data-clip-id="t1" data-track="text" data-editable="text">Recovered</h1>',
                "duration": 5.0,
            },
    )
    assert res.error is None, res.value
    assert res.value["status"] == "applied"
    saved = await gateway.call("update-after-sleep", "motion_edit", {
        "action": "set_theme", "editorId": res.value["editorId"], "expectedRevision": 1, "accentColor": "#112233",
    })
    assert saved.error is None and saved.value["revision"] == 2

    with store.transaction() as db:
        db.execute("DELETE FROM sessions WHERE id=?", (store.agent_session_key(agent_session),))
    proj_rev = projects.snapshot(pid).project.revision
    projects.execute(
        parse_command(
            {
                "commandId": uuid4(),
                "projectId": pid,
                "type": f"project.{project_change}",
                "expectedVersions": [{"objectType": "project", "id": str(pid), "revision": proj_rev}],
                "payload": {"name": "RenamedProject"} if project_change == "rename" else {},
            }
        )
    )
    if project_change == "rename":
        assert projects.renew_agent_turn_lease(pid, agent_session, project_dir) is True
        res_after_rename = await gateway.call(
            "c-after-rename",
            "motion_edit",
            {
                "action": "set_theme",
                "editorId": res.value["editorId"],
                "expectedRevision": 2,
                "accentColor": "#FF8844",
            },
        )
        assert res_after_rename.error is None and res_after_rename.value["revision"] == 3
        with store.transaction() as db:
            db.execute("DELETE FROM sessions WHERE id=?", (store.agent_session_key(agent_session),))
    else:
        assert projects.renew_agent_turn_lease(pid, agent_session, project_dir) is False
        res_after_move = await gateway.call(
            "c-after-move",
            "motion_edit",
            {
                "action": "set_theme",
                "editorId": res.value["editorId"],
                "expectedRevision": 2,
                "accentColor": "#FF8844",
            },
        )
        assert res_after_move.error is not None
        assert res_after_move.value.get("code") == "not_found"
    await gateway.close()
    assert (await gateway.call("closed-turn", "motion_edit", {"action": "save_files", "html": ""})).error
    with store.transaction() as db:
        assert db.execute("SELECT id FROM sessions WHERE id=?", (store.agent_session_key(agent_session),)).fetchone() is None


def test_skill_override_priority_and_portable_path_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(motion_skills, "data_root", lambda: tmp_path / "user")
    monkeypatch.setattr(motion_skills, "SOURCE_ROOT", tmp_path / "workspace")
    roots = motion_skills.motion_skills_roots()
    for source, root in roots:
        folder = root / "motion-director"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(f"---\nname: motion-director\n---\n{source}")
    assert motion_skills.get_motion_skill_or_raise("motion-director")["source"] == "user"
    (roots[0][1] / "motion-director" / "SKILL.md").unlink()
    assert motion_skills.get_motion_skill_or_raise("motion-director")["source"] == "workspace"
    (roots[1][1] / "motion-director" / "SKILL.md").unlink()
    assert motion_skills.get_motion_skill_or_raise("motion-director")["source"] == "builtin"
    for file in ("../secret.md", "..\\secret.md", "/secret.md", "C:\\secret.md"):
        with pytest.raises(ProjectError) as failure:
            motion_skills.get_motion_skill_or_raise("motion-director", file)
        assert failure.value.code == "motion_skill_invalid"


@pytest.mark.parametrize("entry", ["http", "agent"])
def test_motion_shared_edits_replay_after_later_save_and_reject_atomic_patch(tmp_path, entry):
    store = LocalProjects(tmp_path)
    projects = CreationProjects(store)
    pid, _, session = _create_project(projects)
    business = AgentTools(projects, None, ModelConfigs(tmp_path))
    api = TestClient(create_app(store), headers={"X-OpenDirector-Request": "1", "X-OpenDirector-Session": session})

    def edit(args, operation=None):
        operation = operation or uuid4()
        if entry == "http":
            response = api.post("/api/creation/motion/edit", json={
                "projectId": str(pid), "commandId": str(operation), "edit": args,
            })
            assert response.status_code == 200, response.text
            return response.json()
        return asyncio.run(business.execute(pid, uuid4(), session, str(uuid4()), "motion_edit",
            {**args, "operationId": str(operation)}, [], None))

    created = edit({"action": "save_files", "html": '<h1 data-clip-id="title" data-track="text">Title</h1><div data-clip-id="bg" data-locked="true"></div>',
                    "width": 720, "height": 1280, "duration": 0.5})
    eid = created["editorId"]
    if entry == "http":
        for language, message in (("zh-CN", "主题颜色"), ("en-US", "Invalid theme color")):
            invalid = api.post("/api/creation/motion/edit", headers={"Accept-Language": language}, json={
                "projectId": str(pid), "commandId": str(uuid4()),
                "edit": {"action": "set_theme", "editorId": eid, "expectedRevision": 1, "accentColor": "invalid"},
            })
            assert invalid.status_code == 422
            assert invalid.json()["code"] == "motion_theme_color"
            assert message in invalid.json()["detail"]
    op = uuid4()
    patch = {"action": "patch_clips", "editorId": eid, "expectedRevision": 1,
             "patches": [{"id": "title", "text": "中文 title"}]}
    first = edit(patch, op)
    edit({"action": "set_theme", "editorId": eid, "expectedRevision": 2, "accentColor": "#123456"})
    assert edit(patch, op) == first
    before = projects.snapshot(pid)
    args = {"action": "patch_clips", "editorId": eid, "expectedRevision": 3,
            "patches": [{"id": "title", "text": "Should not save"}, {"id": "bg", "opacity": 0.5}]}
    if entry == "http":
        denied = api.post("/api/creation/motion/edit", json={"projectId": str(pid), "commandId": str(uuid4()), "edit": args})
        assert denied.status_code == 422 and denied.json()["code"] == "role_restricted"
    else:
        with pytest.raises(ProjectError, match="locked"):
            edit(args)
    assert projects.snapshot(pid) == before
    assert not before.jobs
    reopened = CreationProjects(LocalProjects(tmp_path)).snapshot(pid)
    assert reopened.editorDocuments[0].data.web.overrides["title"].text == "中文 title"
    assert reopened.editorDocuments[0].data.duration == 0.5


def test_motion_theme_clear_scoped_scene_bilingual_errors_and_future_revision(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("OPENDIRECTOR_API_URL", "http://testserver")
    def invoke(arguments):
        monkeypatch.setattr(sys, "argv", ["opendirector", *arguments])
        with pytest.raises(SystemExit) as exited:
            cli.main()
        captured = capsys.readouterr()
        return SimpleNamespace(exit_code=exited.value.code, output=captured.out)

    store = LocalProjects(tmp_path / "repo")
    app = create_app(store)
    monkeypatch.setattr(
        cli.httpx,
        "Client",
        lambda **kwargs: TestClient(app, headers=kwargs.get("headers") or {"X-OpenDirector-Request": "1"}),
    )
    monkeypatch.delenv("OPENDIRECTOR_AGENT_SOCKET", raising=False)
    monkeypatch.delenv("OPENDIRECTOR_AGENT_HOST", raising=False)
    api = TestClient(app, headers={"X-OpenDirector-Request": "1"})

    pid = str(uuid4())
    assert invoke(["--project", pid, "project", "create", "--name", "ThemeAndErrors"]).exit_code == 0

    created = json.loads(
        invoke([
            "--project", pid, "motion", "save-files", "--create",
            "--html", '<div data-clip-id="bg" data-locked="true"></div><h1 data-clip-id="hero" data-track="text">Hello</h1>',
            "--css", '[data-clip-id="hero"] { color: var(--text); }',
            "--theme", '{"background":"#101820","accentColor":"#FEE715","textColor":"#FFFFFF","surfaceColor":null,"borderColor":"none","backgroundGradientTo":"none"}',
        ]).output
    )
    eid = created["editorId"]
    scene1 = json.loads(invoke(["--project", pid, "motion", "scene", "--editor-id", eid]).output)
    assert scene1["theme"] == {"background": "#101820", "accentColor": "#FEE715", "textColor": "#FFFFFF"}

    r_set = invoke([
        "--project", pid, "motion", "set-theme", "--editor-id", eid, "--expected-revision", "1",
        "--surface-color", "#202830", "--border-color", "#303840", "--background-gradient-to", "#182028",
    ])
    assert r_set.exit_code == 0, r_set.output
    r_clear = invoke([
        "--project", pid, "motion", "set-theme", "--editor-id", eid, "--expected-revision", "2",
        "--surface-color", "none", "--border-color", "none", "--background-gradient-to", "none",
    ])
    assert r_clear.exit_code == 0, r_clear.output
    r_clear_out = json.loads(r_clear.output)
    assert "surfaceColor" not in r_clear_out["edit"]["theme"]
    assert "borderColor" not in r_clear_out["edit"]["theme"]
    assert "backgroundGradientTo" not in r_clear_out["edit"]["theme"]

    r_css = invoke([
        "--project", pid, "motion", "patch-css", "--editor-id", eid, "--expected-revision", "3",
        "--find", "var(--text)", "--replace", "#FFFFFF",
    ])
    assert r_css.exit_code == 0, r_css.output
    reopened = CreationProjects(LocalProjects(tmp_path / "repo")).snapshot(UUID(pid))
    saved_theme = reopened.editorDocuments[0].data.web.theme.model_dump(exclude_none=True)
    assert saved_theme == {"background": "#101820", "accentColor": "#FEE715", "textColor": "#FFFFFF"}

    scoped = json.loads(
        invoke([
            "--project", pid, "motion", "scene", "--editor-id", eid,
            "--clip-id", "hero", "--sections", "html", "--sections", "css",
        ]).output
    )
    assert scoped["htmlScope"] == "clip:hero"
    assert "Hello" in scoped["html"]
    assert "#FFFFFF" in scoped["css"]

    session = str(uuid4())
    assert api.post(f"/api/creation/projects/{pid}/open", headers={"X-OpenDirector-Session": session}).status_code == 200
    stale_rev = api.post(
        "/api/creation/motion/edit",
        headers={"X-OpenDirector-Session": session, "Accept-Language": "en-US"},
        json={
            "projectId": pid, "commandId": str(uuid4()),
            "edit": {"action": "set_theme", "editorId": eid, "expectedRevision": 1, "accentColor": "#112233"},
        },
    )
    assert stale_rev.status_code == 200
    assert stale_rev.json()["status"] == "rejected"
    assert stale_rev.json()["issues"][0]["code"] == "revision_conflict"

    future_rev = api.post(
        "/api/creation/motion/edit",
        headers={"X-OpenDirector-Session": session, "Accept-Language": "en-US"},
        json={
            "projectId": pid, "commandId": str(uuid4()),
            "edit": {"action": "set_theme", "editorId": eid, "expectedRevision": 99, "accentColor": "#112233"},
        },
    )
    assert future_rev.status_code == 409
    assert future_rev.json()["code"] == "revision_conflict"
    assert "revision 4, expected 99" in future_rev.json()["detail"]

    small_stage = api.post(
        "/api/creation/motion/edit",
        headers={"X-OpenDirector-Session": session, "Accept-Language": "en-US"},
        json={
            "projectId": pid, "commandId": str(uuid4()),
            "edit": {"action": "save_files", "editorId": eid, "expectedRevision": 4, "width": 128, "height": 128, "html": '<div data-clip-id="a">a</div>'},
        },
    )
    assert small_stage.status_code == 422

    nul_skill = api.get("/api/creation/motion/skills/motion-director", params={"file": "SKILL.md\x00.txt"}, headers={"Accept-Language": "en-US"})
    assert nul_skill.status_code == 422
    assert nul_skill.json()["code"] == "motion_skill_invalid"

    for lang, expected_sub, forbidden_sub in (
        ("en-US", "Target find snippet was not found in current css.", "inspect_scene"),
        ("zh-CN", "在当前 css 中未找到目标查找片段", "not found"),
    ):
        miss = api.post(
            "/api/creation/motion/edit",
            headers={"X-OpenDirector-Session": session, "Accept-Language": lang},
            json={
                "projectId": pid, "commandId": str(uuid4()),
                "edit": {"action": "patch_css", "editorId": eid, "expectedRevision": 4, "find": ".does-not-exist", "replace": ".x"},
            },
        )
        assert miss.status_code == 422
        assert miss.json()["code"] == "motion_find_not_found"
        assert expected_sub in miss.json()["detail"]
        assert forbidden_sub not in miss.json()["detail"]

    for lang, expected_sub, forbidden_sub in (
        ("en-US", "Motion edit did not pass validation.", "动效"),
        ("zh-CN", "动效编辑未通过校验", "must be a boolean"),
    ):
        bad_locked_type = api.post(
            "/api/creation/motion/edit",
            headers={"X-OpenDirector-Session": session, "Accept-Language": lang},
            json={
                "projectId": pid, "commandId": str(uuid4()),
                "edit": {"action": "patch_clips", "editorId": eid, "expectedRevision": 4, "patches": [{"id": "hero", "locked": "yes"}]},
            },
        )
        assert bad_locked_type.status_code == 422
        assert bad_locked_type.json()["code"] == "motion_edit_failed"
        assert expected_sub in bad_locked_type.json()["detail"]
        assert forbidden_sub not in bad_locked_type.json()["detail"]

    for lang, expected_prefix, forbidden_sub in (
        ("en-US", "Locked motion clip(s) cannot be modified, reordered, or removed: bg.", "动效"),
        ("zh-CN", "动效片段已锁定，无法修改、重排或删除：bg。", "Locked clip"),
    ):
        locked = api.post(
            "/api/creation/motion/edit",
            headers={"X-OpenDirector-Session": session, "Accept-Language": lang},
            json={
                "projectId": pid, "commandId": str(uuid4()),
                "edit": {"action": "patch_clips", "editorId": eid, "expectedRevision": 4, "patches": [{"id": "bg", "opacity": 0.4}]},
            },
        )
        assert locked.status_code == 422
        assert locked.json()["code"] == "role_restricted"
        assert locked.json()["detail"].startswith(expected_prefix)
        assert forbidden_sub not in locked.json()["detail"]

    unlocked_http = api.post(
        "/api/creation/motion/edit",
        headers={"X-OpenDirector-Session": session, "Accept-Language": "en-US"},
        json={
            "projectId": pid, "commandId": str(uuid4()),
            "edit": {"action": "patch_clips", "editorId": eid, "expectedRevision": 4, "unlock": True, "patches": [{"id": "bg", "opacity": 0.4}]},
        },
    )
    assert unlocked_http.status_code == 200, unlocked_http.text
    assert unlocked_http.json()["status"] == "applied"
    assert unlocked_http.json()["revision"] == 5
    assert unlocked_http.json()["edit"]["patchedIds"] == ["bg"]

    assert api.delete(f"/api/creation/sessions/{session}").status_code in {200, 204}

    patch_locked_cli = invoke([
        "--project", pid, "--operation-id", str(uuid4()),
        "motion", "patch-clips", "--editor-id", eid, "--expected-revision", "5",
        "--patches", '[{"id":"bg","opacity":0.5}]',
    ])
    assert patch_locked_cli.exit_code != 0
    assert "role_restricted" in patch_locked_cli.output

    patch_unlocked_cli = invoke([
        "--project", pid, "--operation-id", str(uuid4()),
        "motion", "patch-clips", "--editor-id", eid, "--expected-revision", "5",
        "--patches", '[{"id":"bg","opacity":0.5}]', "--unlock",
    ])
    assert patch_unlocked_cli.exit_code == 0, patch_unlocked_cli.output
    patch_unlocked_body = json.loads(patch_unlocked_cli.output)
    assert patch_unlocked_body["status"] == "applied"
    assert patch_unlocked_body["revision"] == 6
    assert patch_unlocked_body["edit"]["patchedIds"] == ["bg"]

    reorder_locked = invoke([
        "--project", pid, "--operation-id", str(uuid4()),
        "motion", "reorder-clip", "--editor-id", eid, "--expected-revision", "6",
        "--clip-id", "bg", "--position", "front",
    ])
    assert reorder_locked.exit_code != 0

    reorder_ok = invoke([
        "--project", pid, "--operation-id", str(uuid4()),
        "motion", "reorder-clip", "--editor-id", eid, "--expected-revision", "6",
        "--clip-id", "hero", "--position", "front",
    ])
    assert reorder_ok.exit_code == 0, reorder_ok.output
    reorder_body = json.loads(reorder_ok.output)
    assert reorder_body["status"] == "applied"
    assert reorder_body["revision"] == 7
    assert reorder_body["edit"]["id"] == "hero"
    reopened_after = CreationProjects(LocalProjects(tmp_path / "repo")).snapshot(UUID(pid))
    assert reopened_after.editorDocuments[0].data.web.overrides["bg"].opacity == pytest.approx(0.5)

    def unreachable_client(**_kwargs):
        class Broken:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def close(self): pass
            def request(self, method, url, **_kw):
                import httpx as _httpx
                raise _httpx.ConnectError("down", request=_httpx.Request(method, f"http://127.0.0.1:9{url}"))
        return Broken()

    monkeypatch.setattr(cli.httpx, "Client", unreachable_client)
    offline_skills = invoke(["motion", "skills"])
    assert offline_skills.exit_code == 0, offline_skills.output
    assert any(item["name"] == "motion-director" for item in json.loads(offline_skills.output)["skills"])


def test_motion_live_empty_files_lease_scope_and_symlink_precheck(tmp_path: Path, monkeypatch) -> None:
    with TemporaryDirectory(prefix="od-motion-live-checks-") as raw_root:
        root = Path(raw_root).resolve()
        projects = CreationProjects(LocalProjects(root / "repo"))
        pid, project_dir, session = _create_project(projects, "LiveChecks")
        business = AgentTools(projects, None, ModelConfigs(root / "repo"))
        turn_id = uuid4()
        run = RunContext(
            runtime="default", project_id=pid, turn_id=turn_id, session=session, directory=project_dir,
            config=None, messages=[], selected_skills=[],
        )
        gateway = ToolGateway(business, run)
        work_dir = project_dir / "agent-runs" / str(turn_id) / "work"
        work_dir.mkdir(parents=True, exist_ok=True)
        gateway.execution_directory = work_dir

        (work_dir / "stage.html").write_text('<h1 data-clip-id="hero" data-track="text">Empty CSS/JS OK</h1>', encoding="utf-8")
        (work_dir / "empty.css").write_text("", encoding="utf-8")
        (work_dir / "empty.js").write_text("", encoding="utf-8")

        renew_calls: list[tuple] = []
        orig_renew = projects.renew_agent_turn_lease

        def spy_renew(*args, **kwargs):
            renew_calls.append(args)
            return orig_renew(*args, **kwargs)

        monkeypatch.setattr(projects, "renew_agent_turn_lease", spy_renew)

        inspect_invoked = []

        def fake_inspect(**kwargs):
            inspect_invoked.append(kwargs)
            return {"ok": True, "mode": "overview", "filmstripDataUrl": _make_jpeg_data_url()}

        monkeypatch.setattr(motion_web_render, "inspect_web_motion_frames", fake_inspect)

        async def scenario():
            r_proj = await gateway.call(str(uuid4()), "read_project", {})
            assert r_proj.error is None
            r_skills = await gateway.call(str(uuid4()), "motion_skills", {})
            assert r_skills.error is None
            assert len(renew_calls) == 0

            r_create = await gateway.call(str(uuid4()), "motion_edit", {
                "action": "save_files", "create": True,
                "htmlPath": "stage.html", "cssPath": "empty.css", "scriptPath": "empty.js",
            })
            assert r_create.error is None, r_create.value
            eid = r_create.value["editorId"]
            assert len(renew_calls) == 1

            r_scene = await gateway.call(str(uuid4()), "motion_scene", {
                "editorId": eid, "clipId": "hero", "sections": ["html"],
            })
            assert r_scene.error is None
            assert "Empty CSS/JS OK" in r_scene.value["html"]
            assert len(renew_calls) == 1

            outside = root / "outside"
            outside.mkdir()
            (work_dir / "escape").symlink_to(outside, target_is_directory=True)
            r_escape = await gateway.call(str(uuid4()), "motion_inspect", {
                "editorId": eid, "outputDir": "escape",
            })
            assert r_escape.error is not None
            assert inspect_invoked == []
            assert len(renew_calls) == 1

            (work_dir / "not-a-dir").write_text("file", encoding="utf-8")
            r_file = await gateway.call(str(uuid4()), "motion_inspect", {
                "editorId": eid, "outputDir": "not-a-dir",
            })
            assert r_file.error is not None
            assert inspect_invoked == []

            junc_dir = work_dir / "ntfs-junc"
            junc_dir.mkdir()
            orig_is_junction = getattr(Path, "is_junction", None)
            monkeypatch.setattr(Path, "is_junction", lambda self: self.name == "ntfs-junc", raising=False)
            try:
                r_junc = await gateway.call(str(uuid4()), "motion_inspect", {
                    "editorId": eid, "outputDir": "ntfs-junc/sub",
                })
                assert r_junc.error is not None
                assert inspect_invoked == []
                assert not (junc_dir / "sub").exists()
            finally:
                if orig_is_junction is not None:
                    monkeypatch.setattr(Path, "is_junction", orig_is_junction)

            alias_parent = root / "alias-parent"
            alias_parent.symlink_to(work_dir.parent, target_is_directory=True)
            gateway.execution_directory = alias_parent / work_dir.name
            r_ancestor = await gateway.call(str(uuid4()), "motion_inspect", {
                "editorId": eid, "outputDir": "sheets",
            })
            assert r_ancestor.error is not None
            assert inspect_invoked == []
            gateway.execution_directory = work_dir

            r_ok = await gateway.call(str(uuid4()), "motion_inspect", {
                "editorId": eid, "outputDir": "sheets",
            })
            assert r_ok.error is None, r_ok.value
            assert len(inspect_invoked) == 1
            assert len(renew_calls) == 1

            await gateway.close()

        asyncio.run(scenario())


def test_motion_sanitizers_and_linters_stay_linear_on_adversarial_inputs() -> None:
    import time
    from opendirector.application.motion.motion_generation import _normalize_hex_color
    from opendirector.application.motion.motion_web_edit import (
        _detect_css_unitless_time_mismatches,
        _detect_full_stage_inset_selectors,
        _extract_css_z_index_for_clip,
        _extract_snippet_leaf_text,
        _filter_css_for_clip,
        _has_visible_copy_tags,
        _remove_scoped_clip_css,
        _sanitize_html_fragment,
        _strip_js_comments_and_strings,
    )

    assert _normalize_hex_color("rgb(255, 128, 0)", "") == "#FF8000"
    assert _normalize_hex_color("rgba(10, 20, 30, 0.5)", "") == "#0A141E"
    assert _normalize_hex_color("rgba(10, 20, 30, 0)", "#112233") == "#112233"
    assert _normalize_hex_color("rgb(10, 20, 30, )", "#112233") == "#112233"
    assert "onclick" not in _sanitize_html_fragment('<div data-clip-id="a" onclick="x()" onmouseover=y>ok</div>').lower()
    assert "<script" not in _sanitize_html_fragment("<script>bad()</script><div data-clip-id='a'>ok</div>").lower()
    assert _sanitize_html_fragment('İstanbul <div onclick="alert(1)">hi</div>') == "İstanbul <div>hi</div>"
    assert _sanitize_html_fragment("\u0130" * 30 + "<script>alert(1)</script>") == "\u0130" * 30
    assert _sanitize_html_fragment('<p data-clip-id="t1">Turn on中文=1</p>') == '<p data-clip-id="t1">Turn on中文=1</p>'
    assert _sanitize_html_fragment('<img src=x onerror="alert(1)>') == "<img src=x>"
    assert _extract_css_z_index_for_clip('/* c */ [data-clip-id="hero"] { z-index: 42; }', {}, "hero") == 42
    assert _detect_full_stage_inset_selectors("[data-clip-id] { inset: 0; }")[0] is True
    assert _detect_full_stage_inset_selectors("div[data-clip-id] { inset: 0; }")[0] is True
    assert _detect_full_stage_inset_selectors(".card[data-clip-id] { inset: 0; }")[0] is False
    assert _detect_full_stage_inset_selectors("-" * 10000 + " { inset: 0; }")[0] is False
    assert _detect_css_unitless_time_mismatches(":root { --d: 0.5s; } .x { transform: translateX(calc(var(--clip-t) - var(--d))); }")
    assert not _detect_css_unitless_time_mismatches(":root { --d: 0.5s; } .x { transition-delay: calc(var(--clip-t) * var(--d)); }")
    assert not _detect_css_unitless_time_mismatches(":root { --d: 0.5s; } .x { transform: translateX(calc(var(--clip-t) * var(--d, 0.2s))); }")
    assert _detect_css_unitless_time_mismatches(".x { opacity: calc(var(--clip-t) + 2s); }")
    assert not _detect_css_unitless_time_mismatches(".x { transition-delay: calc(var(--clip-t) * 1s); }")
    assert _extract_snippet_leaf_text("<!-- hi --><h1><span>Title</span> Text</h1>") == "Title Text"
    assert _has_visible_copy_tags("<!-- <p>hidden</p> --><h2>Visible</h2>") is True
    assert _has_visible_copy_tags("<!-- <h2>comment</h2> --><div>box</div>") is False
    assert "Math.random" not in _strip_js_comments_and_strings("// Math.random()\nconst s = 'Math.random()';")
    assert "Math.random" in _strip_js_comments_and_strings("'unclosed Math.random()")
    scoped_css = "/* clip:a:start */\n.a{color:red;}\n/* clip:a:end */\n\n/* clip:b:start */\n.b{color:blue;}\n/* clip:b:end */"
    assert ".a{color:red;}" not in _remove_scoped_clip_css(scoped_css, "a")
    assert ".b{color:blue;}" in _remove_scoped_clip_css(scoped_css, "a")
    filtered_a = _filter_css_for_clip(scoped_css, "a")
    assert ".a{color:red;}" in filtered_a and ".b{color:blue;}" not in filtered_a and "sibling clips: b" in filtered_a

    t0 = time.perf_counter()
    assert _normalize_hex_color("rgb(0,0,0" + " " * 10000, "#000000") == "#000000"
    _sanitize_html_fragment("<script>" * 3000 + " " * 10000 + ' onx="a' * 2000)
    _extract_css_z_index_for_clip("/*" + "a/*" * 3000 + "?" * 10000, {}, "hero")
    _extract_css_z_index_for_clip("{" * 30000 + "a" * 50000 + "}", {}, "hero")
    _detect_full_stage_inset_selectors("/*" + "a/*" * 3000 + "?" * 10000)
    _detect_css_unitless_time_mismatches(
        "/*" + "a/*" * 2000 + "--" * 3000 + "---:0" + "00" * 3000
        + " calc(var(--clip-t) + " + "*var(---," * 1500 + "0" * 5000 + ")"
    )
    _strip_js_comments_and_strings("/*" + "a/*" * 2000 + "'" + "\\'" * 2000 + '"' + '\\"' * 2000 + "`" + "\\`" * 2000)
    _extract_snippet_leaf_text("<!--" * 3000 + "<" * 10000)
    assert _has_visible_copy_tags("<p " * 15000) is False
    assert _has_visible_copy_tags("<!--" * 15000) is False
    _remove_scoped_clip_css("\n" * 20000 + "x", "hero")
    _filter_css_for_clip("\n" * 20000 + "x", "hero")
    assert time.perf_counter() - t0 < 1.0
