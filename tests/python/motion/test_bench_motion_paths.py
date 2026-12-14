from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import UUID, uuid4
import zipfile

import pytest


pytestmark = [pytest.mark.cpu, pytest.mark.ready]

SCRIPT_PATH = Path(__file__).resolve().parents[3] / "scripts" / "bench_motion_paths.py"
SPEC = importlib.util.spec_from_file_location("bench_motion_paths", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
bench = importlib.util.module_from_spec(SPEC)
sys.modules["bench_motion_paths"] = bench
SPEC.loader.exec_module(bench)


def test_classify_cli_command_distinguishes_help_probes_and_slide_copy():
    assert bench.classify_cli_command("opendirector motion render") == "renderAndPublish"
    assert bench.classify_cli_command("opendirector motion inspect") == "inspectFrames"
    assert bench.classify_cli_command("opendirector editor create") == "cliDiscoveryAndExec"

    assert (
        bench.classify_cli_command(
            "bash",
            "opendirector --project 123 motion render --publish-item-id 456",
        )
        == "renderAndPublish"
    )
    assert (
        bench.classify_cli_command(
            "bash",
            "opendirector motion render --help",
        )
        == "cliDiscoveryAndExec"
    )
    assert bench.is_help_probe("bash", "opendirector motion render --help") is True
    assert bench.is_help_probe("bash", "opendirector editor create --help-field document") is True
    assert bench.is_help_probe("bash", "opendirector motion render --publish-item-id 456") is False

    assert (
        bench.classify_cli_command(
            "bash",
            "python3 -c \"open('doc.json','w').write('feature: opendirector motion render')\"",
        )
        == "cliDiscoveryAndExec"
    )
    assert bench.classify_cli_command("read", "/tmp/work/frame_02.png") == "inspectFrames"
    assert bench.classify_cli_command("read", "/tmp/work/SKILL.md") == "cliDiscoveryAndExec"


def test_partition_stage_intervals_prevents_nested_double_counting():
    result = bench.partition_stage_intervals(
        100.0,
        200.0,
        {
            "model": [(102.0, 122.0), (125.0, 132.0)],
            "cliDiscoveryAndExec": [(122.0, 175.0)],
            "inspectFrames": [(135.0, 140.0)],
            "renderAndPublish": [(150.0, 174.0)],
        },
    )
    stages = result["stages"]
    assert result["endToEndSeconds"] == 100.0
    assert round(sum(stages.values()), 3) == 100.0
    assert stages["renderAndPublish"] == 24.0
    assert stages["inspectFrames"] == 5.0
    assert stages["cliDiscoveryAndExec"] == 24.0
    assert stages["model"] == 20.0
    assert stages["unattributed"] == 27.0


def test_analyze_main_chat_traces_attributes_model_cli_inspect_and_render():
    model_records = [
        {
            "event": "model.request",
            "turnId": "t1",
            "requestId": "r1",
            "timestamp": 1001.0,
            "payload": {
                "model": "deepseek-flash",
                "thinking": {"type": "disabled"},
                "max_tokens": 8192,
                "tools": [{"type": "function"}],
                "messages": [{"role": "user", "content": "prompt"}],
            },
        },
        {"event": "model.response", "turnId": "t1", "requestId": "r1", "timestamp": 1002.0, "elapsedMs": 1000},
        {
            "event": "model.completed",
            "turnId": "t1",
            "requestId": "r1",
            "timestamp": 1011.0,
            "elapsedMs": 10000,
            "forwardedBytes": 4096,
        },
        {
            "event": "model.request",
            "turnId": "t1",
            "requestId": "r2",
            "timestamp": 1011.5,
            "payload": {"model": "deepseek-flash", "messages": [{"role": "user", "content": "title"}]},
        },
        {
            "event": "model.completed",
            "turnId": "t1",
            "requestId": "r2",
            "timestamp": 1013.5,
            "elapsedMs": 2000,
            "forwardedBytes": 256,
        },
    ]
    opencode_records = [
        {
            "native": {
                "type": "tool_use",
                "part": {
                    "tool": "bash",
                    "state": {
                        "status": "completed",
                        "input": {"command": "opendirector --help"},
                        "time": {"start": 1011500, "end": 1013000},
                    },
                },
            }
        },
        {
            "native": {
                "type": "tool_use",
                "part": {
                    "tool": "bash",
                    "state": {
                        "status": "completed",
                        "input": {"command": "opendirector --project p1 editor create --file doc.json"},
                        "time": {"start": 1014000, "end": 1016000},
                    },
                },
            }
        },
        {
            "native": {
                "type": "tool_use",
                "part": {
                    "tool": "bash",
                    "state": {
                        "status": "completed",
                        "input": {"command": "opendirector --project p1 motion inspect --editor-id e1"},
                        "time": {"start": 1017000, "end": 1020000},
                    },
                },
            }
        },
        {
            "native": {
                "type": "tool_use",
                "part": {
                    "tool": "bash",
                    "state": {
                        "status": "completed",
                        "input": {"command": "opendirector --project p1 motion render --publish-item-id i1"},
                        "time": {"start": 1021000, "end": 1045000},
                    },
                },
            }
        },
    ]
    sse_records = [
        {"epoch": 1014.3, "event": {"type": "tool", "id": "c1", "name": "opendirector editor create", "status": "running"}},
        {"epoch": 1015.9, "event": {"type": "tool", "id": "c1", "name": "opendirector editor create", "status": "complete"}},
        {"epoch": 1017.2, "event": {"type": "tool", "id": "c2", "name": "opendirector motion inspect", "status": "running"}},
        {"epoch": 1019.9, "event": {"type": "tool", "id": "c2", "name": "opendirector motion inspect", "status": "complete"}},
        {
            "epoch": 1021.3,
            "event": {
                "type": "tool",
                "id": "c3",
                "name": "opendirector motion render",
                "status": "running",
                "arguments": {"editorId": "e1", "publishItemId": "i1", "timeout": 300.0},
            },
        },
        {
            "epoch": 1044.8,
            "event": {
                "type": "tool",
                "id": "c3",
                "name": "opendirector motion render",
                "status": "complete",
                "arguments": {"editorId": "e1", "publishItemId": "i1", "timeout": 300.0},
            },
        },
        {
            "epoch": 1044.805,
            "event": {
                "type": "tool",
                "id": "c4",
                "name": "opendirector motion render",
                "status": "complete",
                "arguments": {"type": "object.get", "objectId": "obj-1", "revision": 1},
            },
        },
        {"epoch": 1046.0, "event": {"type": "end", "turnId": "t1", "error": None}},
    ]
    timing_ledger = {
        "calls": [
            {"id": "c1", "name": "opendirector editor create", "spawn": 0.2, "work": 1.4},
            {"id": "c2", "name": "opendirector motion inspect", "spawn": 0.2, "work": 2.5},
            {"id": "c3", "name": "opendirector motion render", "spawn": 0.2, "work": 23.3},
            {"id": "c4", "name": "opendirector motion render", "spawn": 0.0, "work": 0.005},
        ]
    }
    report = bench.analyze_main_chat_traces(
        wall_started_at=1000.0,
        wall_ended_at=1046.0,
        sse_records=sse_records,
        opencode_records=opencode_records,
        model_records=model_records,
        timing_ledger=timing_ledger,
    )
    assert report["endToEndSeconds"] == 46.0
    assert round(sum(report["stages"].values()), 3) == 46.0
    assert report["stages"]["renderAndPublish"] == 24.0
    assert report["stages"]["inspectFrames"] == 3.0
    assert report["stages"]["cliDiscoveryAndExec"] == 3.5
    assert report["stages"]["model"] == 10.5
    assert report["ttfaSeconds"] == 15.9
    assert report["ttcSeconds"] == 44.8
    assert report["counts"]["cliTransportCalls"] == 4
    assert report["counts"]["helpProbes"] == 1
    assert report["counts"]["inspectCalls"] == 1
    assert report["counts"]["renderCalls"] == 1
    assert report["modelMeta"]["effectiveWireConfig"]["maxTokens"] == 8192


def test_analyze_motion_director_traces_keeps_streaming_tool_deltas_in_model_stage():
    sse_records = [
        {"epoch": 2001.0, "event": {"type": "tool_start", "id": "call-1", "name": "replace_composition", "arguments": {}}},
        {"epoch": 2008.0, "event": {"type": "tool_progress", "id": "call-1", "name": "replace_composition", "summary": "9.8 KB"}},
        {
            "epoch": 2021.0,
            "event": {
                "type": "tool_progress",
                "id": "call-1",
                "name": "replace_composition",
                "arguments": {"duration": 30, "htmlChars": 6200},
            },
        },
        {"epoch": 2021.1, "event": {"type": "tool_end", "id": "call-1", "name": "replace_composition", "status": "complete"}},
        {"epoch": 2021.12, "event": {"type": "web_update", "duration": 30, "web": {"html": "<div data-clip-id='hero'></div>"}}},
        {"epoch": 2022.0, "event": {"type": "tool_start", "id": "call-2", "name": "inspect_frames", "arguments": {}}},
        {
            "epoch": 2023.0,
            "event": {"type": "tool_progress", "id": "call-2", "name": "inspect_frames", "arguments": {"times": [1, 8, 16, 26]}},
        },
        {"epoch": 2024.6, "event": {"type": "tool_end", "id": "call-2", "name": "inspect_frames", "status": "complete"}},
        {"epoch": 2026.0, "event": {"type": "delta", "text": "Done"}},
        {"epoch": 2027.0, "event": {"type": "done", "toolCount": 2, "webUpdated": True}},
    ]
    report = bench.analyze_motion_director_traces(
        wall_started_at=2000.0,
        wall_ended_at=2048.0,
        setup_span=(2000.0, 2000.4),
        chat_started_at=2000.5,
        chat_ended_at=2027.1,
        sse_records=sse_records,
        save_span=(2027.1, 2027.3),
        publish_span=(2027.3, 2048.0),
    )
    assert report["endToEndSeconds"] == 48.0
    assert round(sum(report["stages"].values()), 3) == 48.0
    assert report["stages"]["model"] == 24.78
    assert report["stages"]["inspectFrames"] == 1.6
    assert report["stages"]["renderAndPublish"] == 20.7
    assert report["stages"]["cliDiscoveryAndExec"] == 0.72
    assert report["ttfaSeconds"] == 27.3
    assert report["ttcSeconds"] == 48.0
    assert report["counts"]["modelRequests"] == 3
    assert report["counts"]["inspectCalls"] == 1


def test_analyze_motion_director_traces_counts_one_model_step_per_multi_tool_batch():
    sse_records = [
        {"epoch": 3001.0, "event": {"type": "thinking"}},
        {"epoch": 3001.5, "event": {"type": "tool_start", "id": "s1", "name": "read_motion_skill", "arguments": {}}},
        {"epoch": 3001.6, "event": {"type": "tool_start", "id": "s2", "name": "read_motion_skill", "arguments": {}}},
        {"epoch": 3002.0, "event": {"type": "tool_progress", "id": "s1", "name": "read_motion_skill", "arguments": {"name": "a"}}},
        {"epoch": 3002.01, "event": {"type": "tool_progress", "id": "s2", "name": "read_motion_skill", "arguments": {"name": "b"}}},
        {"epoch": 3002.05, "event": {"type": "tool_end", "id": "s1", "name": "read_motion_skill", "status": "complete"}},
        {"epoch": 3002.06, "event": {"type": "tool_end", "id": "s2", "name": "read_motion_skill", "status": "complete"}},
        {"epoch": 3004.0, "event": {"type": "tool_start", "id": "m1", "name": "patch_css", "arguments": {}}},
        {"epoch": 3004.5, "event": {"type": "tool_start", "id": "m2", "name": "patch_script", "arguments": {}}},
        {"epoch": 3006.0, "event": {"type": "tool_progress", "id": "m1", "name": "patch_css", "arguments": {"cssChars": 200}}},
        {"epoch": 3006.1, "event": {"type": "tool_end", "id": "m1", "name": "patch_css", "status": "complete"}},
        {"epoch": 3006.12, "event": {"type": "web_update", "duration": 30, "web": {"html": "<div data-clip-id='c'></div>"}}},
        {"epoch": 3006.3, "event": {"type": "tool_progress", "id": "m2", "name": "patch_script", "arguments": {"scriptChars": 120}}},
        {"epoch": 3006.4, "event": {"type": "tool_end", "id": "m2", "name": "patch_script", "status": "complete"}},
        {"epoch": 3006.42, "event": {"type": "web_update", "duration": 30, "web": {"html": "<div data-clip-id='c'></div>"}}},
        {"epoch": 3007.5, "event": {"type": "delta", "text": "Finished"}},
        {"epoch": 3008.0, "event": {"type": "done", "toolCount": 4, "webUpdated": True}},
    ]
    report = bench.analyze_motion_director_traces(
        wall_started_at=3000.0,
        wall_ended_at=3020.0,
        setup_span=(3000.0, 3000.2),
        chat_started_at=3000.2,
        chat_ended_at=3008.0,
        sse_records=sse_records,
        save_span=(3008.0, 3008.1),
        publish_span=(3008.1, 3020.0),
    )
    assert report["counts"]["modelRequests"] == 3
    assert report["counts"]["nativeToolCalls"] == 4
    assert report["stages"]["model"] == 7.32
    assert report["stages"]["cliDiscoveryAndExec"] == 0.78
    assert report["stages"]["renderAndPublish"] == 11.9
    assert report["stages"]["unattributed"] == 0.0


def _write_test_mp4(target: Path, color: str = "0x0B1120") -> Path:
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        subprocess.run(
            [
                ffmpeg_bin,
                "-nostdin",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s=1920x1080:r=30:d=30",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                str(target),
            ],
            check=True,
        )
    else:
        target.write_bytes(b"\x00\x00\x00\x18ftypmp42" + color.encode("ascii"))
    return target


def _create_motion_node(projects, project_id: UUID, session: str, editor_id: UUID, item_id: UUID, html: str, duration: float = 30.0):
    from opendirector.domain.creation.commands import parse_command

    web = {**bench.default_empty_web_doc(1920, 1080), "html": html}
    cmd = parse_command(
        {
            "commandId": uuid4(),
            "projectId": project_id,
            "type": "creation.batch",
            "payload": {
                "operations": [
                    {
                        "type": "editor.create",
                        "payload": {
                            "document": {
                                "id": editor_id,
                                "projectId": project_id,
                                "kind": "motion",
                                "data": {
                                    "width": 1920,
                                    "height": 1080,
                                    "fps": 30,
                                    "duration": duration,
                                    "web": web,
                                },
                            }
                        },
                    },
                    {
                        "type": "canvas.show",
                        "payload": {
                            "item": {
                                "id": item_id,
                                "projectId": project_id,
                                "kind": "motion",
                                "title": "Motion Node",
                                "position": {"x": 120.0, "y": 120.0},
                                "width": 352.0,
                                "height": 198.0,
                                "binding": {
                                    "role": "editor",
                                    "objectRef": {
                                        "objectType": "editor_document",
                                        "id": editor_id,
                                        "kind": "motion",
                                    },
                                },
                            }
                        },
                    },
                ]
            },
        }
    )
    receipt = projects.execute(cmd, session=session, source="ui")
    assert receipt.status == "applied"


def test_verify_project_deliverables_checks_motion_document_and_published_video(tmp_path, monkeypatch):
    from opendirector.application.creation.creation_media_publication import publish_rendered_motion_mp4
    from opendirector.domain.creation.commands import parse_command
    from opendirector.infrastructure.creation_projects import CreationProjects
    from opendirector.infrastructure.local_projects import LocalProjects

    orphan_dir = tmp_path / "orphan-project"
    (orphan_dir / "assets").mkdir(parents=True)
    (orphan_dir / "project.json").write_text("{}", encoding="utf-8")
    (orphan_dir / "assets" / "out.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
    unpersisted_snapshot = {
        "project": {"id": str(uuid4())},
        "canvasItems": [
            {
                "id": "item-motion",
                "kind": "motion",
                "visible": True,
                "binding": {"role": "editor", "objectRef": {"id": "ed-motion", "kind": "motion"}},
            },
            {
                "id": "item-video",
                "kind": "video",
                "visible": True,
                "binding": {"role": "material", "objectRef": {"assetId": "asset-video", "kind": "video"}},
            },
        ],
        "editorDocuments": [
            {
                "id": "ed-motion",
                "kind": "motion",
                "revision": 1,
                "data": {
                    "width": 1920,
                    "height": 1080,
                    "fps": 30,
                    "duration": 30.0,
                    "web": {"html": '<div data-clip-id="act-1">OpenDirector</div>', "css": "", "script": ""},
                },
            }
        ],
        "assets": [
            {
                "id": "asset-video",
                "kind": "video",
                "path": "assets/out.mp4",
                "provenance": {"source": "rendered"},
                "metadata": {"durationSeconds": 30.0},
            }
        ],
    }
    no_reopen_res = bench.verify_project_deliverables(unpersisted_snapshot, orphan_dir, require_publish_receipt=False)
    assert no_reopen_res["passed"] is False
    assert "disk_reopen_failed" in no_reopen_res["failures"]

    mp4_a = _write_test_mp4(tmp_path / "render-a.mp4", "0x0B1120")
    mp4_b = _write_test_mp4(tmp_path / "render-b.mp4", "0x1E3A8A")
    if not shutil.which("ffmpeg"):
        monkeypatch.setattr(
            bench,
            "probe_video_file",
            lambda path: {
                "ok": True,
                "probed": True,
                "bytes": path.stat().st_size,
                "codec": "h264",
                "width": 1920,
                "height": 1080,
                "fps": 30.0,
                "durationSeconds": 30.0,
                "hasAudio": False,
            },
        )

    repo_root = tmp_path / "repo"
    projects = CreationProjects(LocalProjects(repo_root))

    pid_ok = uuid4()
    session_ok = str(uuid4())
    editor_a = uuid4()
    item_a = uuid4()
    projects.execute(
        parse_command({"type": "project.create", "projectId": pid_ok, "commandId": uuid4(), "payload": {"name": "proj-ok"}})
    )
    projects.open(pid_ok, session_ok)
    dir_ok = bench.resolve_project_dir(projects.root, str(pid_ok), "proj-ok")
    _create_motion_node(projects, pid_ok, session_ok, editor_a, item_a, '<div data-clip-id="act-1">OpenDirector A</div>')
    rcpt_a, meta_a = publish_rendered_motion_mp4(
        projects,
        pid_ok,
        item_id=item_a,
        editor_id=editor_a,
        mp4_path=mp4_a,
        command_id=uuid4(),
        title="Motion A.mp4",
        session=session_ok,
        source="ui",
    )
    pub_receipt_a = {**rcpt_a.model_dump(mode="json"), **meta_a}
    snap_ok = projects.snapshot(pid_ok).model_dump(mode="json")

    ok_res = bench.verify_project_deliverables(
        snap_ok,
        dir_ok,
        publish_receipt=pub_receipt_a,
        expected_editor_id=str(editor_a),
        expected_item_id=str(item_a),
    )
    assert ok_res["passed"] is True, ok_res["failures"]
    assert ok_res["motion"]["clipCount"] == 1
    assert ok_res["publishBinding"]["sourceEditorId"] == str(editor_a)
    assert ok_res["publishBinding"]["assetId"] == pub_receipt_a["assetId"]
    assert ok_res["video"]["provenanceEditorId"] == ok_res["publishBinding"]["frozenEditorId"]

    missing_rcpt = bench.verify_project_deliverables(snap_ok, dir_ok, publish_receipt=None)
    assert missing_rcpt["passed"] is False
    assert "missing_publish_receipt" in missing_rcpt["failures"]

    pid_cross = uuid4()
    session_cross = str(uuid4())
    ed_target = uuid4()
    item_target = uuid4()
    ed_foreign = uuid4()
    item_foreign = uuid4()
    projects.execute(
        parse_command(
            {"type": "project.create", "projectId": pid_cross, "commandId": uuid4(), "payload": {"name": "proj-cross"}}
        )
    )
    projects.open(pid_cross, session_cross)
    dir_cross = bench.resolve_project_dir(projects.root, str(pid_cross), "proj-cross")
    _create_motion_node(projects, pid_cross, session_cross, ed_target, item_target, '<div data-clip-id="t1">Target 30s</div>')
    _create_motion_node(projects, pid_cross, session_cross, ed_foreign, item_foreign, '<div data-clip-id="f1">Foreign 30s</div>')
    rcpt_foreign, meta_foreign = publish_rendered_motion_mp4(
        projects,
        pid_cross,
        item_id=item_foreign,
        editor_id=ed_foreign,
        mp4_path=mp4_b,
        command_id=uuid4(),
        title="Foreign 30s.mp4",
        session=session_cross,
        source="ui",
    )
    pub_receipt_foreign = {**rcpt_foreign.model_dump(mode="json"), **meta_foreign}
    snap_cross = projects.snapshot(pid_cross).model_dump(mode="json")

    wrong_editor = bench.verify_project_deliverables(
        snap_cross,
        dir_cross,
        publish_receipt=pub_receipt_foreign,
        expected_editor_id=str(ed_target),
        expected_item_id=str(item_target),
    )
    assert wrong_editor["passed"] is False
    assert any(r.startswith("published_editor_mismatch:") for r in wrong_editor["failures"])

    tampered_receipt = {**pub_receipt_foreign, "sourceEditorId": str(ed_target), "editorId": str(ed_target)}
    tampered_res = bench.verify_project_deliverables(snap_cross, dir_cross, publish_receipt=tampered_receipt)
    assert tampered_res["passed"] is False
    assert "publish_receipt_field_mismatch:sourceEditorId" in tampered_res["failures"]

    hide_cmd = parse_command(
        {
            "commandId": uuid4(),
            "projectId": pid_cross,
            "type": "canvas.hide",
            "expectedVersions": [{"objectType": "canvas_item", "id": item_foreign, "revision": 1}],
            "payload": {"itemId": item_foreign},
        }
    )
    assert projects.execute(hide_cmd, session=session_cross, source="ui").status == "applied"
    snap_hidden_foreign = projects.snapshot(pid_cross).model_dump(mode="json")
    hidden_source_res = bench.verify_project_deliverables(
        snap_hidden_foreign,
        dir_cross,
        publish_receipt=pub_receipt_foreign,
    )
    assert hidden_source_res["passed"] is False
    assert "missing_editable_motion_node_or_document" in hidden_source_res["failures"]

    save_diverge = parse_command(
        {
            "commandId": uuid4(),
            "projectId": pid_ok,
            "type": "editor.save",
            "expectedVersions": [{"objectType": "editor_document", "id": editor_a, "revision": 1}],
            "payload": {
                "document": {
                    "id": editor_a,
                    "projectId": pid_ok,
                    "kind": "motion",
                    "revision": 1,
                    "data": {
                        "width": 1920,
                        "height": 1080,
                        "fps": 30,
                        "duration": 8.0,
                        "web": {**bench.default_empty_web_doc(1920, 1080), "html": '<div data-clip-id="act-2">Edited</div>'},
                    },
                }
            },
        }
    )
    assert projects.execute(save_diverge, session=session_ok, source="ui").status == "applied"
    snap_diverged = projects.snapshot(pid_ok).model_dump(mode="json")
    diverged_res = bench.verify_project_deliverables(snap_diverged, dir_ok, publish_receipt=pub_receipt_a)
    assert diverged_res["passed"] is False
    assert "editable_motion_diverged_from_published_snapshot" in diverged_res["failures"]
    assert any(r.startswith("motion_duration_mismatch:") for r in diverged_res["failures"])

    pid_codec = uuid4()
    session_codec = str(uuid4())
    ed_codec = uuid4()
    item_codec = uuid4()
    projects.execute(
        parse_command(
            {"type": "project.create", "projectId": pid_codec, "commandId": uuid4(), "payload": {"name": "proj-codec"}}
        )
    )
    projects.open(pid_codec, session_codec)
    dir_codec = bench.resolve_project_dir(projects.root, str(pid_codec), "proj-codec")
    _create_motion_node(projects, pid_codec, session_codec, ed_codec, item_codec, '<div data-clip-id="c1">Codec</div>')
    rcpt_codec, meta_codec = publish_rendered_motion_mp4(
        projects,
        pid_codec,
        item_id=item_codec,
        editor_id=ed_codec,
        mp4_path=mp4_a,
        command_id=uuid4(),
        title="Codec.mp4",
        session=session_codec,
        source="ui",
    )
    pub_receipt_codec = {**rcpt_codec.model_dump(mode="json"), **meta_codec}
    monkeypatch.setattr(
        bench,
        "probe_video_file",
        lambda path: {
            "ok": True,
            "probed": True,
            "bytes": path.stat().st_size,
            "codec": "vp9",
            "width": 1280,
            "height": 720,
            "fps": 24.0,
            "durationSeconds": 30.0,
            "hasAudio": False,
        },
    )
    bad_spec = bench.verify_project_deliverables(
        projects.snapshot(pid_codec).model_dump(mode="json"),
        dir_codec,
        publish_receipt=pub_receipt_codec,
    )
    assert bad_spec["passed"] is False
    assert "video_codec_mismatch:vp9" in bad_spec["failures"]
    assert "video_dimensions_mismatch:1280x720" in bad_spec["failures"]
    assert "video_fps_mismatch:24.0" in bad_spec["failures"]


def test_command_run_resume_rejects_config_changes_before_provider_dispatch(tmp_path, monkeypatch):
    source_root = tmp_path / "src-repo"
    cfg_dir = source_root / ".opendirector"
    cfg_dir.mkdir(parents=True)
    secret = "sk-resume-secret-token-987654321"
    (cfg_dir / "models.json").write_text(
        json.dumps(
            {
                "version": 1,
                "services": {"svc-1": {"url": "https://api.deepseek.com/v1", "apiKey": secret}},
                "models": [
                    {
                        "id": "cfg-flash",
                        "kind": "agent",
                        "providerId": "svc-1",
                        "modelId": "deepseek-flash",
                        "inputModalities": ["text", "image"],
                    },
                    {
                        "id": "cfg-chat",
                        "kind": "agent",
                        "providerId": "svc-1",
                        "modelId": "deepseek-chat",
                        "inputModalities": ["text"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    current_sha = {"value": "commit-111111"}
    monkeypatch.setattr(
        bench,
        "collect_environment_metadata",
        lambda root: {"commitSha": current_sha["value"], "pythonVersion": "3.12"},
    )

    out_dir = tmp_path / "bench-resume"
    dispatched = {"count": 0}

    def fake_motion_trial(**kwargs):
        assert (out_dir / "experiment.json").is_file()
        dispatched["count"] += 1
        result = {
            "path": "motion_director",
            "trial": kwargs["trial_index"],
            "experimentFingerprint": kwargs["experiment_fingerprint"],
            "succeeded": True,
            "deliverables": {"passed": True, "failures": []},
            "timing": {"endToEndSeconds": 12.0, "stages": {k: 2.4 for k in bench.STAGE_KEYS}, "counts": {}},
        }
        kwargs["trial_dir"].mkdir(parents=True, exist_ok=True)
        (kwargs["trial_dir"] / "trial_result.json").write_text(json.dumps(result), encoding="utf-8")
        return result

    monkeypatch.setattr(bench, "run_motion_director_trial", fake_motion_trial)

    def make_opts(**overrides):
        defaults = {
            "output_dir": str(out_dir),
            "source_root": str(source_root),
            "runs": 1,
            "paths": "motion_director",
            "model": "deepseek-flash",
            "thinking": "low",
            "runtime": "default",
            "prompt": bench.DEFAULT_PROMPT,
            "base_url": "http://127.0.0.1:9",
            "projects_root": None,
            "archive_path": None,
            "resume": False,
        }
        defaults.update(overrides)
        return argparse.Namespace(**defaults)

    assert bench.command_run(make_opts()) == 0
    assert dispatched["count"] == 1
    manifest_raw = (out_dir / "experiment.json").read_text(encoding="utf-8")
    assert secret not in manifest_raw
    manifest_data = json.loads(manifest_raw)
    assert manifest_data["spec"]["model"]["endpoint"] == "https://api.deepseek.com/v1"
    isolated_models_path = out_dir / "isolated-root" / ".opendirector" / "models.json"
    original_isolated_models = isolated_models_path.read_text(encoding="utf-8")

    def forbid_dispatch(*args, **kwargs):
        raise AssertionError("provider or server must not be invoked on rejected or satisfied --resume")

    monkeypatch.setattr(bench.subprocess, "Popen", forbid_dispatch)
    monkeypatch.setattr(bench, "wait_for_server", forbid_dispatch)
    monkeypatch.setattr(bench, "run_motion_director_trial", forbid_dispatch)
    monkeypatch.setattr(bench, "run_main_chat_trial", forbid_dispatch)

    assert bench.command_run(make_opts(resume=True, base_url=None)) == 0

    for bad_override in (
        {"prompt": "做个15s的动效动画"},
        {"thinking": "high"},
        {"model": "deepseek-chat"},
        {"runtime": "codex"},
    ):
        with pytest.raises(ValueError, match="experiment configuration mismatch"):
            bench.command_run(make_opts(resume=True, runs=2, base_url=None, **bad_override))
        assert isolated_models_path.read_text(encoding="utf-8") == original_isolated_models

    current_sha["value"] = "commit-222222"
    with pytest.raises(ValueError, match="experiment configuration mismatch"):
        bench.command_run(make_opts(resume=True, runs=2, base_url=None))
    current_sha["value"] = "commit-111111"

    models_cfg_path = cfg_dir / "models.json"
    orig_models_cfg = models_cfg_path.read_text(encoding="utf-8")
    for changed_url in (
        "https://api.deepseek.com/v2",
        "https://api.deepseek.com:8443/v1",
        "http://api.deepseek.com/v1",
    ):
        updated = json.loads(orig_models_cfg)
        updated["services"]["svc-1"]["url"] = changed_url
        models_cfg_path.write_text(json.dumps(updated), encoding="utf-8")
        with pytest.raises(ValueError, match="experiment configuration mismatch"):
            bench.command_run(make_opts(resume=True, runs=2, base_url=None))
        assert isolated_models_path.read_text(encoding="utf-8") == original_isolated_models

    cred_url_cfg = json.loads(orig_models_cfg)
    cred_url_cfg["services"]["svc-1"]["url"] = "https://user:secret-pass@api.deepseek.com:443/v1/?api_key=leak#frag"
    models_cfg_path.write_text(json.dumps(cred_url_cfg), encoding="utf-8")
    assert bench.command_run(make_opts(resume=True, base_url=None)) == 0
    assert "secret-pass" not in (out_dir / "experiment.json").read_text(encoding="utf-8")
    assert "leak" not in (out_dir / "experiment.json").read_text(encoding="utf-8")
    models_cfg_path.write_text(orig_models_cfg, encoding="utf-8")

    (out_dir / "experiment.json").unlink()
    with pytest.raises(ValueError, match="experiment.json"):
        bench.command_run(make_opts(resume=True, runs=2, base_url=None))


def test_probe_video_file_requires_ffprobe(tmp_path, monkeypatch):
    mp4_file = tmp_path / "out.mp4"
    mp4_file.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    monkeypatch.setattr(bench.shutil, "which", lambda name: None)
    assert bench.probe_video_file(mp4_file) == {"ok": False, "reason": "ffprobe_not_found"}


def test_build_sanitized_archive_redacts_secrets_paths_and_raw_model_payloads(tmp_path, monkeypatch):
    out_dir = tmp_path / "bench-out"
    trial_dir = out_dir / "runs" / "main_chat-run-01"
    trial_dir.mkdir(parents=True)
    secret_key = "sk-live-super-secret-token-999999"
    fake_home = tmp_path / "fake-home"
    parent_repo = fake_home / "orca" / "OpenDirector"
    (parent_repo / ".git" / "worktrees" / "pr").mkdir(parents=True)
    workspace = fake_home / "orca" / "workspaces" / "OpenDirector" / "pr"
    workspace.mkdir(parents=True)
    (workspace / ".git").write_text(f"gitdir: {parent_repo / '.git' / 'worktrees' / 'pr'}\n", encoding="utf-8")
    monkeypatch.setattr(bench.Path, "home", classmethod(lambda cls: fake_home))

    (out_dir / "experiment.json").write_text(
        json.dumps({"fingerprint": "fp-1", "spec": {"commitSha": "abc", "prompt": bench.DEFAULT_PROMPT}}),
        encoding="utf-8",
    )
    (out_dir / "summary.json").write_text(
        json.dumps({"workspace": str(workspace), "note": f"Bearer {secret_key}"}),
        encoding="utf-8",
    )
    (trial_dir / "model.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "event": "model.request",
                        "turnId": "t1",
                        "requestId": "r1",
                        "timestamp": 100.0,
                        "payload": {
                            "model": "deepseek-flash",
                            "thinking": {"type": "disabled"},
                            "max_tokens": 8192,
                            "tools": [{"type": "function"}],
                            "messages": [{"role": "system", "content": f"secret={secret_key} path={workspace}"}],
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "model.reasoning",
                        "turnId": "t1",
                        "requestId": "r1",
                        "timestamp": 101.0,
                        "text": "internal chain of thought",
                    }
                ),
                json.dumps(
                    {
                        "event": "model.completed",
                        "turnId": "t1",
                        "requestId": "r1",
                        "timestamp": 105.0,
                        "elapsedMs": 5000,
                        "forwardedBytes": 2048,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (trial_dir / "opencode.jsonl").write_text(
        json.dumps(
            {
                "native": {
                    "workdir": str(workspace),
                    "relRead": "../../../../../../orca/workspaces/OpenDirector/pr/packages/agent/motion-skills/SKILL.md",
                    "parentRef": f"{fake_home}/orca/OpenDirector/packages/agent/motion-skills",
                    "ancFind": f"find {fake_home}/orca -name SKILL.md",
                    "lsOutput": f"drwxr-xr-x 5 {bench.os.environ.get('USER', 'alice')} staff /private/tmp/od-agent-xyz123",
                },
                "preview": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAUA",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    zip_file = tmp_path / "traces.zip"
    bench.build_sanitized_archive(
        out_dir,
        zip_file,
        secrets_to_scrub=(secret_key,),
        workspace_root=workspace,
    )

    with zipfile.ZipFile(zip_file, "r") as zf:
        names = set(zf.namelist())
        assert "experiment.json" in names
        assert "summary.json" in names
        assert "runs/main_chat-run-01/model.redacted.jsonl" in names
        assert "runs/main_chat-run-01/opencode.sanitized.jsonl" in names
        for name in names:
            content = zf.read(name).decode("utf-8")
            assert secret_key not in content
            assert str(workspace) not in content
            assert "internal chain of thought" not in content
            assert "iVBORw0KGgo" not in content
            assert "/private/tmp/od-agent-xyz123" not in content
            assert "orca" not in content


def test_project_setup_and_motion_save_against_fastapi_app(tmp_path):
    from fastapi.testclient import TestClient

    from opendirector.infrastructure.local_projects import LocalProjects
    from opendirector_api.main import create_app

    store = LocalProjects(tmp_path / "repo")
    app = create_app(store=store)
    with TestClient(app) as client:
        session_id = "00000000-0000-4000-8000-000000000001"
        editor_id = "00000000-0000-4000-8000-000000000002"
        item_id = "00000000-0000-4000-8000-000000000003"
        project_id, headers = bench.create_and_open_project(client, "bench-test", session_id)
        initial_web = bench.default_empty_web_doc(1920, 1080)
        bench.execute_project_command(
            client,
            project_id,
            headers,
            "creation.batch",
            {
                "operations": [
                    {
                        "type": "editor.create",
                        "payload": {
                            "document": {
                                "id": editor_id,
                                "projectId": project_id,
                                "kind": "motion",
                                "data": {
                                    "width": 1920,
                                    "height": 1080,
                                    "fps": 30,
                                    "duration": 8.0,
                                    "web": initial_web,
                                },
                            }
                        },
                    },
                    {
                        "type": "canvas.show",
                        "payload": {
                            "item": {
                                "id": item_id,
                                "projectId": project_id,
                                "kind": "motion",
                                "title": "OpenDirector 30s Motion",
                                "position": {"x": 120.0, "y": 120.0},
                                "width": 352.0,
                                "height": 198.0,
                                "binding": {
                                    "role": "editor",
                                    "objectRef": {
                                        "objectType": "editor_document",
                                        "id": editor_id,
                                        "kind": "motion",
                                    },
                                },
                            }
                        },
                    },
                ]
            },
        )
        updated_web = {**initial_web, "html": '<div data-clip-id="hero">OpenDirector</div>'}
        bench.execute_project_command(
            client,
            project_id,
            headers,
            "editor.save",
            {
                "document": {
                    "id": editor_id,
                    "projectId": project_id,
                    "kind": "motion",
                    "revision": 1,
                    "data": {
                        "width": 1920,
                        "height": 1080,
                        "fps": 30,
                        "duration": 30.0,
                        "web": updated_web,
                    },
                }
            },
            expected_versions=[{"objectType": "editor_document", "id": editor_id, "revision": 1}],
        )
        prep = client.post(
            "/api/creation/motion/publish-prepare",
            headers=headers,
            json={
                "projectId": project_id,
                "itemId": item_id,
                "editorId": editor_id,
                "commandId": "00000000-0000-4000-8000-000000000004",
                "title": "OpenDirector 30s Motion.mp4",
            },
        )
        assert prep.status_code == 200
        assert prep.json()["duration"] == 30.0
        resolved_dir = bench.resolve_project_dir(store.root, project_id)
        assert (resolved_dir / "project.json").is_file()
        assert resolved_dir.name == "bench-test"
        reopened = bench.load_reopened_disk_snapshot(resolved_dir, project_id)
        assert reopened is not None
        assert reopened["editorDocuments"][0]["data"]["duration"] == 30.0

        from opendirector_api.agent import Turn

        validated_turn = Turn.model_validate(
            {
                "id": "00000000-0000-4000-8000-000000000005",
                "text": bench.DEFAULT_PROMPT,
                "runtime": "default",
                "modelId": "00000000-0000-4000-8000-000000000006",
                "thinking": "low",
                "skills": [],
            }
        )
        assert validated_turn.thinking == "low"

        out_dir = tmp_path / "bench-cli"
        run_dir = out_dir / "runs" / "motion_director-run-01"
        run_dir.mkdir(parents=True)
        (run_dir / "motion_director.sse.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"epoch": 100.5, "event": {"type": "thinking"}}),
                    json.dumps({"epoch": 101.0, "event": {"type": "tool_start", "id": "c1", "name": "patch_css", "arguments": {}}}),
                    json.dumps({"epoch": 101.1, "event": {"type": "tool_start", "id": "c2", "name": "patch_css", "arguments": {}}}),
                    json.dumps({"epoch": 102.0, "event": {"type": "tool_progress", "id": "c1", "name": "patch_css", "arguments": {"cssChars": 10}}}),
                    json.dumps({"epoch": 102.1, "event": {"type": "tool_end", "id": "c1", "name": "patch_css", "status": "complete"}}),
                    json.dumps({"epoch": 102.2, "event": {"type": "tool_progress", "id": "c2", "name": "patch_css", "arguments": {"cssChars": 20}}}),
                    json.dumps({"epoch": 102.3, "event": {"type": "tool_end", "id": "c2", "name": "patch_css", "status": "complete"}}),
                    json.dumps({"epoch": 103.0, "event": {"type": "delta", "text": "ok"}}),
                    json.dumps({"epoch": 103.5, "event": {"type": "done", "toolCount": 2, "webUpdated": True}}),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (run_dir / "trial_result.json").write_text(
            json.dumps(
                {
                    "path": "motion_director",
                    "trial": 1,
                    "projectId": project_id,
                    "editorId": editor_id,
                    "itemId": item_id,
                    "thinking": "low",
                    "prompt": bench.DEFAULT_PROMPT,
                    "succeeded": False,
                    "httpError": None,
                    "rawSpans": {
                        "wallStartedAt": 100.0,
                        "wallEndedAt": 110.0,
                        "setupSpan": [100.0, 100.2],
                        "chatStartedAt": 100.2,
                        "chatEndedAt": 103.5,
                        "saveSpan": [103.5, 103.6],
                        "publishSpan": [103.6, 110.0],
                    },
                    "deliverables": {"passed": False, "failures": ["missing_published_video_node_or_asset"], "motion": {}, "video": {}},
                    "timing": {"endToEndSeconds": 10.0, "stages": {k: 0.0 for k in bench.STAGE_KEYS}, "counts": {}},
                }
            ),
            encoding="utf-8",
        )
        cli_proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_PATH),
                "reanalyze",
                "--output-dir",
                str(out_dir),
                "--projects-root",
                str(store.root),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert cli_proc.returncode == 0, cli_proc.stderr
        reanalyzed = json.loads((run_dir / "trial_result.json").read_text(encoding="utf-8"))
        assert reanalyzed["timing"]["counts"]["modelRequests"] == 2
        assert "missing_applied_publish_receipt" in reanalyzed["deliverables"]["failures"]
        assert "missing_published_video_node_or_asset" in reanalyzed["deliverables"]["failures"]
