from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import statistics
import subprocess
import sys
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4, uuid5
import zipfile

import httpx


_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parent
sys.path[:] = [entry for entry in sys.path if Path(entry or ".").resolve() != _SCRIPT_DIR]
_CORE_SRC = str(_REPO_ROOT / "packages" / "core" / "src")
if _CORE_SRC not in sys.path:
    sys.path.insert(0, _CORE_SRC)


DEFAULT_PROMPT = "做个OpenDirector 30s的动效动画"
STAGE_KEYS = (
    "model",
    "cliDiscoveryAndExec",
    "inspectFrames",
    "renderAndPublish",
    "unattributed",
)
STAGE_PRECEDENCE = (
    "renderAndPublish",
    "inspectFrames",
    "cliDiscoveryAndExec",
    "model",
)

_CMD_RENDER_RE = re.compile(
    r"(?:^|[;&|\n]\s*)(?:\S*/)?opendirector(?:\s+(?:--project|--operation-id)\s+\S+)*\s+motion\s+render\b"
)
_CMD_INSPECT_RE = re.compile(
    r"(?:^|[;&|\n]\s*)(?:\S*/)?opendirector(?:\s+(?:--project|--operation-id)\s+\S+)*\s+motion\s+inspect\b"
)
_HELP_FLAG_RE = re.compile(r"(?:^|\s)(?:--help|--help-field|-h)(?:\s|$)")
_DATA_URL_RE = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+")
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._\-+/=]+", re.I)
_SK_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b")
_TMP_AGENT_RE = re.compile(r"(?:/private)?/tmp/od-agent-[A-Za-z0-9_\-]+")
_VAR_FOLDERS_RE = re.compile(r"(?:/private)?/var/folders/[A-Za-z0-9_/.\-]+")
_CLIP_ID_RE = re.compile(r"""data-clip-id\s*=\s*(?:"([^"]+)"|'([^']+)')""")


def default_empty_web_doc(width: int = 1920, height: int = 1080) -> dict[str, Any]:
    return {
        "version": 1,
        "baseWidth": width,
        "baseHeight": height,
        "theme": {
            "background": "#0B1120",
            "backgroundGradientTo": "#131C33",
            "accentColor": "#D6A85A",
            "textColor": "#F2F5FA",
            "surfaceColor": "#151E35",
            "borderColor": "#263352",
        },
        "html": "",
        "css": "",
        "script": "",
        "overrides": {},
    }


def merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    cleaned = [(float(a), float(b)) for a, b in intervals if b > a]
    if not cleaned:
        return []
    ordered = sorted(cleaned)
    merged: list[list[float]] = [[ordered[0][0], ordered[0][1]]]
    for start, end in ordered[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(item[0], item[1]) for item in merged]


def sum_intervals(intervals: list[tuple[float, float]]) -> float:
    return sum(end - start for start, end in merge_intervals(intervals))


def clip_intervals(
    intervals: list[tuple[float, float]],
    lower: float,
    upper: float,
) -> list[tuple[float, float]]:
    if upper <= lower:
        return []
    out: list[tuple[float, float]] = []
    for start, end in intervals:
        clipped_start = max(lower, float(start))
        clipped_end = min(upper, float(end))
        if clipped_end > clipped_start:
            out.append((clipped_start, clipped_end))
    return merge_intervals(out)


def partition_stage_intervals(
    total_start: float,
    total_end: float,
    stage_intervals: dict[str, list[tuple[float, float]]],
) -> dict[str, Any]:
    duration = max(0.0, float(total_end) - float(total_start))
    clipped = {
        stage: clip_intervals(stage_intervals.get(stage, []), float(total_start), float(total_end))
        for stage in STAGE_PRECEDENCE
    }
    raw_sums = {
        stage: round(sum(end - start for start, end in stage_intervals.get(stage, []) if end > start), 3)
        for stage in STAGE_PRECEDENCE
    }
    boundaries = {float(total_start), float(total_end)}
    for spans in clipped.values():
        for start, end in spans:
            boundaries.add(start)
            boundaries.add(end)
    points = sorted(boundaries)
    totals = {key: 0.0 for key in STAGE_KEYS}
    for left, right in zip(points, points[1:]):
        if right <= left:
            continue
        midpoint = (left + right) * 0.5
        assigned = "unattributed"
        for stage in STAGE_PRECEDENCE:
            if any(start <= midpoint <= end for start, end in clipped[stage]):
                assigned = stage
                break
        totals[assigned] += right - left
    rounded = {key: round(totals[key], 3) for key in STAGE_KEYS}
    drift = round(duration - sum(rounded.values()), 3)
    if drift != 0.0:
        rounded["unattributed"] = round(max(0.0, rounded["unattributed"] + drift), 3)
    shares = {
        key: round(totals[key] / duration, 4) if duration > 0 else 0.0
        for key in STAGE_KEYS
    }
    return {
        "endToEndSeconds": round(duration, 3),
        "stages": rounded,
        "stageShares": shares,
        "rawStageSums": raw_sums,
    }


def classify_cli_command(tool_name: str, command_text: str = "") -> str:
    clean_tool = (tool_name or "").strip()
    clean_cmd = (command_text or "").strip()
    if clean_tool == "opendirector motion render":
        return "renderAndPublish"
    if clean_tool == "opendirector motion inspect":
        return "inspectFrames"
    if clean_tool.startswith("opendirector "):
        return "cliDiscoveryAndExec"
    if clean_tool == "bash" and clean_cmd:
        has_help = bool(_HELP_FLAG_RE.search(clean_cmd))
        if not has_help and _CMD_RENDER_RE.search(clean_cmd):
            return "renderAndPublish"
        if not has_help and _CMD_INSPECT_RE.search(clean_cmd):
            return "inspectFrames"
    if clean_tool == "read" and clean_cmd:
        lower_path = clean_cmd.lower()
        if lower_path.endswith((".png", ".jpg", ".jpeg", ".webp")) and "frame" in lower_path:
            return "inspectFrames"
    return "cliDiscoveryAndExec"


def is_help_probe(tool_name: str, command_text: str = "") -> bool:
    if (tool_name or "").strip() != "bash":
        return False
    clean_cmd = (command_text or "").strip()
    return "opendirector" in clean_cmd and bool(_HELP_FLAG_RE.search(clean_cmd))


def is_followup_enrichment_rpc(tool_name: str, arguments: Any) -> bool:
    clean_tool = (tool_name or "").strip()
    if not isinstance(arguments, dict):
        return False
    if clean_tool in {"opendirector motion render", "opendirector motion inspect"}:
        return arguments.get("type") == "object.get"
    return False


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
    return records


def extract_model_gateway_intervals(
    model_events: list[dict[str, Any]],
) -> tuple[list[tuple[float, float]], list[tuple[float, float]], dict[str, Any]]:
    requests_by_id: dict[str, dict[str, Any]] = {}
    foreground_intervals: list[tuple[float, float]] = []
    background_intervals: list[tuple[float, float]] = []
    ttfb_ms_values: list[float] = []
    completed_count = 0
    error_count = 0
    forwarded_bytes = 0
    effective_payload_meta: dict[str, Any] = {}

    for event in model_events:
        kind = event.get("event")
        req_id = str(event.get("requestId") or "")
        if not req_id:
            continue
        if kind == "model.request":
            payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
            has_tools = bool(payload.get("tools"))
            requests_by_id[req_id] = {
                "timestamp": event.get("timestamp"),
                "hasTools": has_tools,
            }
            if has_tools and not effective_payload_meta:
                effective_payload_meta = {
                    "model": payload.get("model"),
                    "thinking": payload.get("thinking"),
                    "reasoningEffort": payload.get("reasoning_effort"),
                    "maxTokens": payload.get("max_tokens") or payload.get("max_completion_tokens"),
                }
        elif kind == "model.response":
            elapsed_ms = event.get("elapsedMs")
            if isinstance(elapsed_ms, (int, float)):
                ttfb_ms_values.append(float(elapsed_ms))
        elif kind in {"model.completed", "model.error", "model.cancelled"}:
            if kind == "model.completed":
                completed_count += 1
            else:
                error_count += 1
            fb = event.get("forwardedBytes")
            if isinstance(fb, int):
                forwarded_bytes += fb
            end_ts = event.get("timestamp")
            req_meta = requests_by_id.get(req_id, {})
            start_ts = req_meta.get("timestamp")
            elapsed_ms = event.get("elapsedMs")
            span: tuple[float, float] | None = None
            if isinstance(end_ts, (int, float)) and isinstance(elapsed_ms, (int, float)) and elapsed_ms > 0:
                span = (float(end_ts) - float(elapsed_ms) / 1000.0, float(end_ts))
            elif isinstance(start_ts, (int, float)) and isinstance(end_ts, (int, float)) and end_ts > start_ts:
                span = (float(start_ts), float(end_ts))
            if span is not None:
                if req_meta.get("hasTools", True):
                    foreground_intervals.append(span)
                else:
                    background_intervals.append(span)

    meta = {
        "requestCount": len(requests_by_id),
        "foregroundRequestCount": sum(1 for item in requests_by_id.values() if item.get("hasTools")),
        "backgroundRequestCount": sum(1 for item in requests_by_id.values() if not item.get("hasTools")),
        "completedCount": completed_count,
        "errorCount": error_count,
        "forwardedBytes": forwarded_bytes,
        "medianTtfbMs": round(statistics.median(ttfb_ms_values), 1) if ttfb_ms_values else None,
        "effectiveWireConfig": effective_payload_meta,
    }
    return foreground_intervals, background_intervals, meta


def analyze_main_chat_traces(
    *,
    wall_started_at: float,
    wall_ended_at: float,
    sse_records: list[dict[str, Any]],
    opencode_records: list[dict[str, Any]],
    model_records: list[dict[str, Any]],
    timing_ledger: dict[str, Any] | None,
) -> dict[str, Any]:
    fg_model, bg_model, model_meta = extract_model_gateway_intervals(model_records)
    timing_by_id: dict[str, dict[str, Any]] = {}
    if isinstance(timing_ledger, dict):
        for entry in timing_ledger.get("calls", []):
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                timing_by_id[entry["id"]] = entry

    sse_tool_starts: dict[str, float] = {}
    sse_tool_ends: dict[str, tuple[float, str, str, Any]] = {}
    ttfa_epoch: float | None = None
    ttc_epoch: float | None = None
    turn_error: str | None = None

    for row in sse_records:
        ts = row.get("epoch")
        payload = row.get("event")
        if not isinstance(ts, (int, float)) or not isinstance(payload, dict):
            continue
        etype = payload.get("type")
        if etype == "tool":
            call_id = str(payload.get("id") or "")
            name = str(payload.get("name") or "")
            status = str(payload.get("status") or "")
            args = payload.get("arguments")
            if call_id and call_id not in sse_tool_starts:
                sse_tool_starts[call_id] = float(ts)
            if call_id and status in {"complete", "failed", "interrupted"}:
                sse_tool_ends[call_id] = (float(ts), name, status, args)
                if status == "complete":
                    if ttfa_epoch is None and name in {
                        "opendirector canvas show",
                        "opendirector editor create",
                        "opendirector editor save",
                        "opendirector creation batch",
                    }:
                        ttfa_epoch = float(ts)
                    if name == "opendirector motion render" and not is_followup_enrichment_rpc(name, args):
                        if not isinstance(args, dict) or "publishItemId" in args or ttc_epoch is None:
                            ttc_epoch = float(ts)
        elif etype == "end" and payload.get("error"):
            err_obj = payload["error"]
            turn_error = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)

    stage_intervals: dict[str, list[tuple[float, float]]] = {key: [] for key in STAGE_PRECEDENCE}
    stage_intervals["model"].extend(fg_model)
    stage_intervals["model"].extend(bg_model)

    cli_call_count = 0
    inspect_call_count = 0
    render_call_count = 0
    failed_tool_count = 0
    help_probe_count = 0
    native_tool_count = 0

    for call_id, (end_ts, name, status, args) in sse_tool_ends.items():
        cli_call_count += 1
        if status != "complete":
            failed_tool_count += 1
        ledger_entry = timing_by_id.get(call_id, {})
        spawn = ledger_entry.get("spawn") if isinstance(ledger_entry.get("spawn"), (int, float)) else 0.0
        work = ledger_entry.get("work") if isinstance(ledger_entry.get("work"), (int, float)) else 0.0
        observed_start = sse_tool_starts.get(call_id, end_ts)
        duration = max(end_ts - observed_start, float(spawn) + float(work))
        span = (end_ts - duration, end_ts)
        stage = classify_cli_command(name)
        if not is_followup_enrichment_rpc(name, args):
            if stage == "inspectFrames":
                inspect_call_count += 1
            elif stage == "renderAndPublish":
                render_call_count += 1
        stage_intervals[stage].append(span)

    for row in opencode_records:
        native = row.get("native")
        if not isinstance(native, dict) or native.get("type") != "tool_use":
            continue
        part = native.get("part")
        if not isinstance(part, dict):
            continue
        native_tool_count += 1
        tool_name = str(part.get("tool") or "")
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        status = str(state.get("status") or "")
        if status == "error":
            failed_tool_count += 1
        inp = state.get("input") if isinstance(state.get("input"), dict) else {}
        cmd_text = str(inp.get("command") or inp.get("filePath") or inp.get("pattern") or "")
        if is_help_probe(tool_name, cmd_text):
            help_probe_count += 1
        time_info = state.get("time") if isinstance(state.get("time"), dict) else {}
        start_ms = time_info.get("start")
        end_ms = time_info.get("end")
        if isinstance(start_ms, (int, float)) and isinstance(end_ms, (int, float)) and end_ms > start_ms:
            span = (float(start_ms) / 1000.0, float(end_ms) / 1000.0)
            stage = classify_cli_command(tool_name, cmd_text)
            stage_intervals[stage].append(span)

    partition = partition_stage_intervals(wall_started_at, wall_ended_at, stage_intervals)
    return {
        **partition,
        "ttfaSeconds": round(ttfa_epoch - wall_started_at, 3) if ttfa_epoch is not None else None,
        "ttcSeconds": round(ttc_epoch - wall_started_at, 3) if ttc_epoch is not None else None,
        "counts": {
            "modelRequests": model_meta["requestCount"],
            "foregroundModelRequests": model_meta["foregroundRequestCount"],
            "backgroundModelRequests": model_meta["backgroundRequestCount"],
            "nativeToolCalls": native_tool_count,
            "cliTransportCalls": cli_call_count,
            "helpProbes": help_probe_count,
            "inspectCalls": inspect_call_count,
            "renderCalls": render_call_count,
            "failedToolCalls": failed_tool_count,
        },
        "modelMeta": model_meta,
        "turnError": turn_error,
    }


def analyze_motion_director_traces(
    *,
    wall_started_at: float,
    wall_ended_at: float,
    setup_span: tuple[float, float] | None,
    chat_started_at: float,
    chat_ended_at: float,
    sse_records: list[dict[str, Any]],
    save_span: tuple[float, float] | None,
    publish_span: tuple[float, float] | None,
) -> dict[str, Any]:
    stage_intervals: dict[str, list[tuple[float, float]]] = {key: [] for key in STAGE_PRECEDENCE}
    if setup_span is not None:
        stage_intervals["cliDiscoveryAndExec"].append(setup_span)
    if save_span is not None:
        stage_intervals["cliDiscoveryAndExec"].append(save_span)
    if publish_span is not None:
        stage_intervals["renderAndPublish"].append(publish_span)

    phase = "model"
    cursor = float(chat_started_at)
    active_tool_name: str | None = None
    active_tool_start: float | None = None
    model_step_count = 0
    tool_call_count = 0
    inspect_call_count = 0
    failed_tool_count = 0
    stream_error: str | None = None

    for row in sse_records:
        ts = row.get("epoch")
        event = row.get("event")
        if not isinstance(ts, (int, float)) or not isinstance(event, dict):
            continue
        now = float(ts)
        etype = event.get("type")

        if etype == "tool_start":
            args = event.get("arguments")
            has_real_args = isinstance(args, dict) and len(args) > 0
            if has_real_args:
                if phase == "model":
                    if now > cursor:
                        stage_intervals["model"].append((cursor, now))
                    model_step_count += 1
                elif phase == "post_tool" and now > cursor:
                    stage_intervals["cliDiscoveryAndExec"].append((cursor, now))
                if phase != "tool":
                    active_tool_start = now
                phase = "tool"
                active_tool_name = str(event.get("name") or "")
            elif phase == "post_tool":
                phase = "model"
        elif etype == "tool_progress":
            if "arguments" in event:
                if phase == "model":
                    if now > cursor:
                        stage_intervals["model"].append((cursor, now))
                    model_step_count += 1
                elif phase == "post_tool" and now > cursor:
                    stage_intervals["cliDiscoveryAndExec"].append((cursor, now))
                if phase != "tool":
                    active_tool_start = now
                phase = "tool"
                active_tool_name = str(event.get("name") or "")
            elif phase == "post_tool":
                phase = "model"
        elif etype == "tool_end":
            t_name = str(event.get("name") or active_tool_name or "")
            status = str(event.get("status") or "complete")
            tool_call_count += 1
            if status != "complete":
                failed_tool_count += 1
            if phase == "model":
                if now > cursor:
                    stage_intervals["model"].append((cursor, now))
                model_step_count += 1
                t_start = now
            else:
                t_start = active_tool_start if active_tool_start is not None else cursor
            if now > t_start:
                target_stage = "inspectFrames" if t_name == "inspect_frames" else "cliDiscoveryAndExec"
                stage_intervals[target_stage].append((t_start, now))
            if t_name == "inspect_frames":
                inspect_call_count += 1
            active_tool_name = None
            active_tool_start = None
            phase = "post_tool"
            cursor = now
        elif etype == "web_update":
            if phase == "post_tool" and now > cursor:
                stage_intervals["cliDiscoveryAndExec"].append((cursor, now))
                cursor = now
        elif etype in {"thinking", "delta", "tool_call_delta"}:
            if phase == "post_tool":
                phase = "model"
        elif etype == "done":
            if phase == "model":
                if now > cursor:
                    stage_intervals["model"].append((cursor, now))
                model_step_count += 1
            elif phase == "post_tool" and now > cursor:
                stage_intervals["cliDiscoveryAndExec"].append((cursor, now))
            phase = "done"
            cursor = now
        elif etype == "error":
            stream_error = str(event.get("message") or "motion_chat_error")
            if phase == "model":
                if now > cursor:
                    stage_intervals["model"].append((cursor, now))
                model_step_count += 1
            elif phase == "post_tool" and now > cursor:
                stage_intervals["cliDiscoveryAndExec"].append((cursor, now))
            phase = "done"
            cursor = now

    if chat_ended_at > cursor:
        if phase == "model":
            stage_intervals["model"].append((cursor, float(chat_ended_at)))
            model_step_count += 1
        elif phase == "post_tool":
            stage_intervals["cliDiscoveryAndExec"].append((cursor, float(chat_ended_at)))

    partition = partition_stage_intervals(wall_started_at, wall_ended_at, stage_intervals)
    ttfa_seconds = round(save_span[1] - wall_started_at, 3) if save_span is not None else None
    ttc_seconds = round(publish_span[1] - wall_started_at, 3) if publish_span is not None else None
    return {
        **partition,
        "ttfaSeconds": ttfa_seconds,
        "ttcSeconds": ttc_seconds,
        "counts": {
            "modelRequests": model_step_count,
            "foregroundModelRequests": model_step_count,
            "backgroundModelRequests": 0,
            "nativeToolCalls": tool_call_count,
            "cliTransportCalls": (1 if setup_span else 0) + (1 if save_span else 0) + (1 if publish_span else 0),
            "helpProbes": 0,
            "inspectCalls": inspect_call_count,
            "renderCalls": 1 if publish_span is not None else 0,
            "failedToolCalls": failed_tool_count,
        },
        "streamError": stream_error,
    }


def probe_video_file(video_path: Path) -> dict[str, Any]:
    if not video_path.is_file() or video_path.stat().st_size == 0:
        return {"ok": False, "reason": "missing_or_empty_file"}
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin:
        return {"ok": False, "reason": "ffprobe_not_found"}
    proc = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration,size:stream=index,codec_type,codec_name,width,height,r_frame_rate",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        return {"ok": False, "reason": f"ffprobe_exit_{proc.returncode}"}
    try:
        info = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"ok": False, "reason": "ffprobe_invalid_json"}
    streams = info.get("streams") or []
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video_stream is None:
        return {"ok": False, "reason": "missing_video_stream"}
    fmt = info.get("format") or {}
    duration_raw = fmt.get("duration")
    duration_sec = float(duration_raw) if duration_raw is not None else None
    fps_raw = str(video_stream.get("r_frame_rate") or "0/1")
    num, _, den = fps_raw.partition("/")
    fps_val = round(float(num) / float(den), 3) if den and float(den) != 0 else None
    return {
        "ok": True,
        "probed": True,
        "bytes": video_path.stat().st_size,
        "codec": video_stream.get("codec_name"),
        "width": video_stream.get("width"),
        "height": video_stream.get("height"),
        "fps": fps_val,
        "durationSeconds": round(duration_sec, 3) if duration_sec is not None else None,
        "hasAudio": audio_stream is not None,
    }


def load_reopened_disk_snapshot(project_dir: Path, project_id: str | None) -> dict[str, Any] | None:
    reopened_pair = load_reopened_disk_project(project_dir, project_id)
    return reopened_pair[0] if reopened_pair is not None else None


def motion_data_digest(data: Any) -> str:
    normalized = data if isinstance(data, dict) else {}
    return hashlib.sha256(json.dumps(normalized, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def file_sha256_fingerprint(file_path: Path) -> str:
    hasher = hashlib.sha256()
    with file_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
    return f"sha256:{hasher.hexdigest()}"


def extract_main_chat_publish_receipt(sse_records: list[dict[str, Any]]) -> dict[str, Any] | None:
    found: dict[str, Any] | None = None
    for row in sse_records:
        ev = row.get("event")
        if not isinstance(ev, dict):
            continue
        etype = ev.get("type")
        if etype == "tool" and ev.get("status") == "complete" and ev.get("name") == "opendirector motion render":
            args = ev.get("arguments")
            if isinstance(args, dict) and "publishItemId" in args and not is_followup_enrichment_rpc("opendirector motion render", args):
                raw_res = ev.get("result")
                parsed = json.loads(raw_res) if isinstance(raw_res, str) and raw_res.strip().startswith("{") else raw_res
                if isinstance(parsed, dict) and parsed.get("commandId"):
                    found = parsed
        elif etype == "end":
            conv = ev.get("conversation") if isinstance(ev.get("conversation"), dict) else {}
            for msg in conv.get("messages") or []:
                if not isinstance(msg, dict):
                    continue
                for tool_item in msg.get("tools") or []:
                    if not isinstance(tool_item, dict):
                        continue
                    args = tool_item.get("arguments")
                    if (
                        tool_item.get("name") == "opendirector motion render"
                        and tool_item.get("status") == "complete"
                        and isinstance(args, dict)
                        and "publishItemId" in args
                        and not is_followup_enrichment_rpc("opendirector motion render", args)
                    ):
                        raw_res = tool_item.get("result")
                        try:
                            parsed = json.loads(raw_res) if isinstance(raw_res, str) else raw_res
                        except ValueError:
                            parsed = None
                        if isinstance(parsed, dict) and parsed.get("commandId"):
                            found = parsed
    return found


def load_reopened_disk_project(
    project_dir: Path,
    project_id: str | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    if not (project_dir / "project.json").is_file():
        return None
    resolved_id = str(project_id or "").strip()
    if not resolved_id:
        try:
            resolved_id = str(json.loads((project_dir / "project.json").read_text(encoding="utf-8")).get("id") or "")
        except (OSError, ValueError):
            return None
    if not resolved_id:
        return None
    if project_dir.parent.name != "projects":
        return None
    repo_root = project_dir.parent.parent
    if not (project_dir.parent / ".opendirector").is_dir() and not (repo_root / ".opendirector").is_dir():
        return None
    from uuid import UUID

    from opendirector.infrastructure.creation_projects import CreationProjects
    from opendirector.infrastructure.local_projects import LocalProjects

    try:
        uid = UUID(resolved_id)
        store = CreationProjects(LocalProjects(repo_root))
        reopened = store.snapshot(uid).model_dump(mode="json")
        history_records = [rec.model_dump(mode="json") for rec in store.history(uid)]
    except Exception:
        return None
    return reopened, history_records


def verify_project_deliverables(
    snapshot: dict[str, Any] | None,
    project_dir: Path,
    *,
    publish_receipt: dict[str, Any] | None = None,
    require_publish_receipt: bool = True,
    expected_editor_id: str | None = None,
    expected_item_id: str | None = None,
    expected_duration: float = 30.0,
    duration_tolerance: float = 0.5,
    expected_width: int = 1920,
    expected_height: int = 1080,
    expected_fps: float = 30.0,
    expected_codec: str = "h264",
) -> dict[str, Any]:
    project_meta = snapshot.get("project") if isinstance(snapshot, dict) and isinstance(snapshot.get("project"), dict) else {}
    reopened_pair = load_reopened_disk_project(project_dir, project_meta.get("id"))
    if reopened_pair is None:
        return {
            "passed": False,
            "failures": ["disk_reopen_failed"],
            "motion": {},
            "video": {},
            "publishBinding": {},
        }

    failures: list[str] = []
    effective_snapshot, commit_records = reopened_pair
    canvas_items = effective_snapshot.get("canvasItems") or []
    editor_docs = effective_snapshot.get("editorDocuments") or []
    assets = effective_snapshot.get("assets") or []

    items_by_id = {str(item.get("id")): item for item in canvas_items if isinstance(item, dict)}
    editors_by_id = {str(doc.get("id")): doc for doc in editor_docs if isinstance(doc, dict)}
    assets_by_id = {str(asset.get("id")): asset for asset in assets if isinstance(asset, dict)}

    applied_publishes = [
        rec
        for rec in commit_records
        if isinstance(rec, dict)
        and isinstance(rec.get("command"), dict)
        and rec["command"].get("type") == "canvas.publishMedia"
        and isinstance(rec.get("receipt"), dict)
        and rec["receipt"].get("status") == "applied"
    ]

    pub_record: dict[str, Any] | None = None
    if publish_receipt is not None:
        req_cmd_id = str(publish_receipt.get("commandId") or "").strip()
        if not req_cmd_id or publish_receipt.get("status") not in {None, "applied"}:
            failures.append("invalid_publish_receipt")
        else:
            pub_record = next(
                (rec for rec in applied_publishes if str(rec["command"].get("commandId") or "") == req_cmd_id),
                None,
            )
            if pub_record is None:
                failures.append("publish_receipt_not_in_disk_history")
    else:
        if require_publish_receipt:
            failures.append("missing_publish_receipt")
        pub_record = applied_publishes[-1] if applied_publishes else None
        if pub_record is None:
            failures.append("missing_applied_publish_receipt")

    motion_facts: dict[str, Any] = {}
    video_facts: dict[str, Any] = {}
    binding_facts: dict[str, Any] = {}

    if pub_record is None:
        has_visible_motion = any(
            isinstance(item, dict)
            and item.get("kind") == "motion"
            and item.get("visible", True)
            and isinstance(item.get("binding"), dict)
            and item["binding"].get("role") == "editor"
            for item in canvas_items
        )
        has_visible_video = any(
            isinstance(item, dict)
            and item.get("kind") == "video"
            and item.get("visible", True)
            and isinstance(item.get("binding"), dict)
            and item["binding"].get("role") == "material"
            for item in canvas_items
        )
        if not has_visible_motion:
            failures.append("missing_editable_motion_node_or_document")
        if not has_visible_video:
            failures.append("missing_published_video_node_or_asset")
        return {
            "passed": False,
            "failures": failures,
            "motion": motion_facts,
            "video": video_facts,
            "publishBinding": binding_facts,
        }

    cmd = pub_record["command"]
    payload = cmd.get("payload") if isinstance(cmd.get("payload"), dict) else {}
    rec_receipt = pub_record["receipt"]
    changed_map = {
        (str(entry.get("objectType") or ""), str(entry.get("id") or "")): entry.get("revision")
        for entry in (rec_receipt.get("changed") or [])
        if isinstance(entry, dict)
    }

    source_item_id = str(payload.get("itemId") or "")
    source_editor_id = str(payload.get("sourceEditorId") or "")
    frozen_cmd_doc = payload.get("document") if isinstance(payload.get("document"), dict) else {}
    frozen_editor_id = str(frozen_cmd_doc.get("id") or "")
    frozen_editor_rev = frozen_cmd_doc.get("revision")
    outputs = [out for out in (payload.get("outputs") or []) if isinstance(out, dict)]
    video_out = next(
        (out for out in outputs if isinstance(out.get("asset"), dict) and out["asset"].get("kind") == "video"),
        outputs[0] if outputs else None,
    )
    output_item_id = str(video_out.get("itemId") or "") if video_out else ""
    out_asset_ref = (video_out.get("asset") or {}) if video_out and isinstance(video_out.get("asset"), dict) else {}
    published_asset_id = str(out_asset_ref.get("assetId") or "")
    published_fingerprint = str(out_asset_ref.get("fingerprint") or "")
    expected_source_rev = next(
        (
            ver.get("revision")
            for ver in (cmd.get("expectedVersions") or [])
            if isinstance(ver, dict)
            and ver.get("objectType") == "editor_document"
            and str(ver.get("id") or "") == source_editor_id
        ),
        None,
    )

    if publish_receipt is not None:
        for receipt_key, committed_val in (
            ("sourceItemId", source_item_id),
            ("sourceEditorId", source_editor_id),
            ("editorId", source_editor_id),
            ("executionDocumentId", frozen_editor_id),
            ("outputItemId", output_item_id),
            ("assetId", published_asset_id),
        ):
            if publish_receipt.get(receipt_key) is not None and str(publish_receipt.get(receipt_key)) != committed_val:
                failures.append(f"publish_receipt_field_mismatch:{receipt_key}")

    if expected_editor_id and source_editor_id != str(expected_editor_id):
        failures.append(f"published_editor_mismatch:{source_editor_id}!={expected_editor_id}")
    if expected_item_id and source_item_id != str(expected_item_id):
        failures.append(f"published_motion_item_mismatch:{source_item_id}!={expected_item_id}")

    if (
        ("editor_document", frozen_editor_id) not in changed_map
        or ("canvas_item", output_item_id) not in changed_map
        or ("asset", published_asset_id) not in changed_map
    ):
        failures.append("publish_receipt_changed_objects_incomplete")

    selected_motion_item = items_by_id.get(source_item_id)
    selected_motion_doc = editors_by_id.get(source_editor_id)
    frozen_doc = editors_by_id.get(frozen_editor_id)

    motion_item_bound = (
        selected_motion_item is not None
        and selected_motion_item.get("kind") == "motion"
        and selected_motion_item.get("visible", True)
        and isinstance(selected_motion_item.get("binding"), dict)
        and selected_motion_item["binding"].get("role") == "editor"
        and str((selected_motion_item["binding"].get("objectRef") or {}).get("id") or "") == source_editor_id
    )
    if not motion_item_bound or selected_motion_doc is None or selected_motion_doc.get("kind") != "motion":
        failures.append("missing_editable_motion_node_or_document")
    else:
        data = selected_motion_doc.get("data") or {}
        web = data.get("web") or {}
        html = str(web.get("html") or "")
        css = str(web.get("css") or "")
        script = str(web.get("script") or "")
        duration = float(data.get("duration") or 0.0)
        clip_ids = [m[0] or m[1] for m in _CLIP_ID_RE.findall(html)]
        live_rev = selected_motion_doc.get("revision")
        if not isinstance(expected_source_rev, int) or not isinstance(live_rev, int) or live_rev < expected_source_rev:
            failures.append(f"source_editor_revision_mismatch:{live_rev}<{expected_source_rev}")
        live_digest = motion_data_digest(data)
        motion_facts = {
            "itemId": selected_motion_item.get("id"),
            "editorId": selected_motion_doc.get("id"),
            "revision": live_rev,
            "publishedSourceRevision": expected_source_rev,
            "dataDigest": live_digest,
            "duration": duration,
            "width": data.get("width"),
            "height": data.get("height"),
            "fps": data.get("fps"),
            "clipCount": len(clip_ids),
            "htmlChars": len(html),
            "cssChars": len(css),
            "scriptChars": len(script),
        }
        if not html.strip():
            failures.append("empty_motion_web_html")
        if abs(duration - expected_duration) > duration_tolerance:
            failures.append(f"motion_duration_mismatch:{duration}")

        if frozen_doc is None or frozen_doc.get("kind") != "motion" or frozen_doc.get("revision") != frozen_editor_rev:
            failures.append("missing_frozen_execution_document")
        else:
            frozen_digest = motion_data_digest(frozen_doc.get("data"))
            cmd_doc_digest = motion_data_digest(frozen_cmd_doc.get("data"))
            binding_facts = {
                "commandId": str(cmd.get("commandId") or ""),
                "eventCursor": rec_receipt.get("eventCursor"),
                "sourceItemId": source_item_id,
                "sourceEditorId": source_editor_id,
                "publishedSourceRevision": expected_source_rev,
                "frozenEditorId": frozen_editor_id,
                "frozenEditorRevision": frozen_editor_rev,
                "frozenDataDigest": frozen_digest,
                "outputItemId": output_item_id,
                "assetId": published_asset_id,
                "assetFingerprint": published_fingerprint,
            }
            if frozen_digest != cmd_doc_digest:
                failures.append("frozen_document_digest_mismatch")
            if live_digest != frozen_digest:
                failures.append("editable_motion_diverged_from_published_snapshot")

    selected_video_item = items_by_id.get(output_item_id)
    selected_video_asset = assets_by_id.get(published_asset_id)
    video_item_bound = (
        selected_video_item is not None
        and selected_video_item.get("kind") == "video"
        and selected_video_item.get("visible", True)
        and isinstance(selected_video_item.get("binding"), dict)
        and selected_video_item["binding"].get("role") == "material"
        and str((selected_video_item["binding"].get("objectRef") or {}).get("assetId") or "") == published_asset_id
        and str((selected_video_item["binding"].get("objectRef") or {}).get("fingerprint") or "") == published_fingerprint
    )
    if not video_item_bound or selected_video_asset is None or selected_video_asset.get("kind") != "video":
        failures.append("missing_published_video_node_or_asset")
    else:
        provenance = selected_video_asset.get("provenance") if isinstance(selected_video_asset.get("provenance"), dict) else {}
        if (
            provenance.get("source") != "rendered"
            or str(provenance.get("sourceItemId") or "") != source_item_id
            or str(provenance.get("editorDocumentId") or "") != frozen_editor_id
            or provenance.get("editorRevision") != frozen_editor_rev
        ):
            failures.append("video_provenance_binding_mismatch")
        if str(selected_video_asset.get("fingerprint") or "") != published_fingerprint:
            failures.append("video_asset_fingerprint_mismatch")
        rel_path = str(selected_video_asset.get("path") or "")
        file_path = (project_dir / rel_path).resolve() if rel_path else Path()
        if not rel_path or not file_path.is_file():
            probe = {"ok": False, "reason": "missing_or_empty_file"}
            failures.append("video_file_missing")
        else:
            disk_fp = file_sha256_fingerprint(file_path)
            if disk_fp != published_fingerprint:
                failures.append(f"video_disk_bytes_fingerprint_mismatch:{disk_fp}!={published_fingerprint}")
            probe = probe_video_file(file_path)
        meta = selected_video_asset.get("metadata") or {}
        video_facts = {
            "itemId": selected_video_item.get("id"),
            "assetId": selected_video_asset.get("id"),
            "fingerprint": selected_video_asset.get("fingerprint"),
            "provenanceSource": provenance.get("source"),
            "provenanceEditorId": provenance.get("editorDocumentId"),
            "provenanceEditorRevision": provenance.get("editorRevision"),
            "metadataDurationSeconds": meta.get("durationSeconds"),
            "probe": probe,
        }
        if not probe.get("ok") or not probe.get("probed"):
            failures.append(f"video_probe_failed:{probe.get('reason')}")
        else:
            if probe.get("codec") != expected_codec:
                failures.append(f"video_codec_mismatch:{probe.get('codec')}")
            if probe.get("width") != expected_width or probe.get("height") != expected_height:
                failures.append(f"video_dimensions_mismatch:{probe.get('width')}x{probe.get('height')}")
            probed_fps = probe.get("fps")
            if not isinstance(probed_fps, (int, float)) or abs(float(probed_fps) - expected_fps) > 0.5:
                failures.append(f"video_fps_mismatch:{probed_fps}")
            probed_dur = probe.get("durationSeconds")
            if not isinstance(probed_dur, (int, float)) or abs(float(probed_dur) - expected_duration) > duration_tolerance:
                failures.append(f"video_duration_mismatch:{probed_dur}")

    return {
        "passed": len(failures) == 0,
        "failures": failures,
        "motion": motion_facts,
        "video": video_facts,
        "publishBinding": binding_facts,
    }


def discover_parent_git_root(workspace_root: Path) -> Path | None:
    dot_git = workspace_root.resolve() / ".git"
    if not dot_git.is_file():
        return None
    try:
        raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if not raw.startswith("gitdir:"):
        return None
    gitdir = Path(raw.split(":", 1)[1].strip())
    if not gitdir.is_absolute():
        gitdir = Path(os.path.normpath(workspace_root.resolve() / gitdir))
    for ancestor in gitdir.parents:
        if ancestor.name == ".git":
            return ancestor.parent
    return None


def scrub_root_variants(text: str, root: Path, placeholder: str, home_path: Path) -> str:
    resolved = root.resolve()
    text = text.replace(str(resolved), placeholder)
    text = text.replace(str(root), placeholder)
    try:
        rel_home = resolved.relative_to(home_path).as_posix()
    except ValueError:
        rel_home = ""
    if rel_home:
        escaped_rel = re.escape(rel_home)
        text = re.sub(rf"(?:\.\./)+{escaped_rel}\b", placeholder, text)
        text = text.replace(f"<home>/{rel_home}", placeholder)
        text = text.replace(rel_home, placeholder)
        for ancestor in resolved.parents:
            if ancestor == home_path or home_path not in ancestor.parents:
                break
            anc_rel = ancestor.relative_to(home_path).as_posix()
            text = text.replace(str(ancestor), "<workspace_parent>")
            text = re.sub(rf"(?:\.\./)+{re.escape(anc_rel)}(?=[/\"'\s]|$)", "<workspace_parent>", text)
            text = re.sub(rf"<home>/{re.escape(anc_rel)}(?=[/\"'\s]|$)", "<workspace_parent>", text)
    return text


def sanitize_text(
    raw: str,
    *,
    secrets_to_scrub: tuple[str, ...] = (),
    workspace_root: Path | None = None,
    bench_root: Path | None = None,
) -> str:
    text = raw
    for secret in secrets_to_scrub:
        if secret and len(secret) >= 6:
            text = text.replace(secret, "[REDACTED]")
    text = _BEARER_RE.sub("Bearer [REDACTED]", text)
    text = _SK_TOKEN_RE.sub("[REDACTED_KEY]", text)
    text = _DATA_URL_RE.sub("data:image/[omitted]", text)
    text = _TMP_AGENT_RE.sub("<tmp_agent>", text)
    text = _VAR_FOLDERS_RE.sub("<tmp_var>", text)
    home_path = Path.home().resolve()
    if bench_root is not None:
        text = scrub_root_variants(text, bench_root, "<bench_root>", home_path)
    if workspace_root is not None:
        text = scrub_root_variants(text, workspace_root, "<workspace>", home_path)
        parent_repo = discover_parent_git_root(workspace_root)
        if parent_repo is not None:
            text = scrub_root_variants(text, parent_repo, "<repo_root>", home_path)
    home = str(home_path)
    if home and home != "/":
        text = text.replace(home, "<home>")
    raw_home = str(Path.home())
    if raw_home and raw_home != "/":
        text = text.replace(raw_home, "<home>")
    user = os.environ.get("USER") or os.environ.get("USERNAME") or ""
    if user and len(user) >= 2:
        text = text.replace(f"/Users/{user}", "<home>")
        text = text.replace(f"/home/{user}", "<home>")
        text = re.sub(rf"\b{re.escape(user)}\b", "<user>", text)
    return text


def sanitize_model_jsonl_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sanitized: list[dict[str, Any]] = []
    for item in records:
        event = item.get("event")
        if event == "model.reasoning":
            continue
        base: dict[str, Any] = {
            "event": event,
            "turnId": item.get("turnId"),
            "requestId": item.get("requestId"),
            "timestamp": item.get("timestamp"),
        }
        if event == "model.request":
            payload = item.get("payload") if isinstance(item.get("payload"), dict) else {}
            messages = payload.get("messages") if isinstance(payload.get("messages"), list) else []
            base.update(
                {
                    "model": payload.get("model"),
                    "thinking": payload.get("thinking"),
                    "reasoningEffort": payload.get("reasoning_effort"),
                    "maxTokens": payload.get("max_tokens") or payload.get("max_completion_tokens"),
                    "hasTools": bool(payload.get("tools")),
                    "messageCount": len(messages),
                    "payloadBytes": len(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
                }
            )
        else:
            for key in ("status", "elapsedMs", "forwardedBytes", "error"):
                if key in item:
                    base[key] = item[key]
        sanitized.append(base)
    return sanitized


def build_sanitized_archive(
    output_dir: Path,
    zip_path: Path,
    *,
    secrets_to_scrub: tuple[str, ...] = (),
    workspace_root: Path | None = None,
) -> Path:
    summary_path = output_dir / "summary.json"
    experiment_path = output_dir / "experiment.json"
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for root_doc in (experiment_path, summary_path):
            if root_doc.is_file():
                archive.writestr(
                    root_doc.name,
                    sanitize_text(
                        root_doc.read_text(encoding="utf-8"),
                        secrets_to_scrub=secrets_to_scrub,
                        workspace_root=workspace_root,
                        bench_root=output_dir,
                    ),
                )
        runs_dir = output_dir / "runs"
        if runs_dir.is_dir():
            for trial_dir in sorted(p for p in runs_dir.iterdir() if p.is_dir()):
                prefix = f"runs/{trial_dir.name}"
                for fname in ("trial_result.json", "assistant.sse.jsonl", "motion_director.sse.jsonl", "timing.json"):
                    fpath = trial_dir / fname
                    if fpath.is_file():
                        cleaned = sanitize_text(
                            fpath.read_text(encoding="utf-8", errors="replace"),
                            secrets_to_scrub=secrets_to_scrub,
                            workspace_root=workspace_root,
                            bench_root=output_dir,
                        )
                        archive.writestr(f"{prefix}/{fname}", cleaned)
                model_path = trial_dir / "model.jsonl"
                if model_path.is_file():
                    redacted_lines = sanitize_model_jsonl_records(load_jsonl(model_path))
                    archive.writestr(
                        f"{prefix}/model.redacted.jsonl",
                        "\n".join(json.dumps(r, ensure_ascii=False) for r in redacted_lines) + ("\n" if redacted_lines else ""),
                    )
                opencode_path = trial_dir / "opencode.jsonl"
                if opencode_path.is_file():
                    cleaned_oc = sanitize_text(
                        opencode_path.read_text(encoding="utf-8", errors="replace"),
                        secrets_to_scrub=secrets_to_scrub,
                        workspace_root=workspace_root,
                        bench_root=output_dir,
                    )
                    archive.writestr(f"{prefix}/opencode.sanitized.jsonl", cleaned_oc)
    return zip_path


def normalize_endpoint(raw_url: str | None) -> str | None:
    text = str(raw_url or "").strip()
    if not text:
        return None
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if not scheme or not host:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    host_display = f"[{host}]" if ":" in host else host
    port_part = "" if port is None or default_port else f":{port}"
    path = parts.path.rstrip("/") or "/"
    return f"{scheme}://{host_display}{port_part}{path}"


def resolve_selected_model_config(
    source_root: Path,
    model_selector: str | None,
) -> tuple[dict[str, Any], dict[str, Any], tuple[str, ...]]:
    src_models_path = source_root.resolve() / ".opendirector" / "models.json"
    raw = json.loads(src_models_path.read_text(encoding="utf-8"))
    models = raw.get("models") or []
    services = raw.get("services") or {}
    agent_models = [m for m in models if isinstance(m, dict) and m.get("kind") == "agent"]
    selected: dict[str, Any] | None = None
    if model_selector:
        selected = next(
            (
                m
                for m in agent_models
                if m.get("id") == model_selector or m.get("modelId") == model_selector
            ),
            None,
        )
    else:
        selected = agent_models[0] if agent_models else None
    if selected is None:
        raise RuntimeError(f"Agent model '{model_selector}' not found in {src_models_path}")

    kept_services: dict[str, Any] = {}
    secrets_found: list[str] = []
    provider_id = selected.get("providerId")
    if isinstance(provider_id, str) and provider_id in services:
        kept_services[provider_id] = services[provider_id]
        svc_key = services[provider_id].get("apiKey")
        if isinstance(svc_key, str) and svc_key:
            secrets_found.append(svc_key)
    direct_key = selected.get("apiKey")
    if isinstance(direct_key, str) and direct_key:
        secrets_found.append(direct_key)

    out_models = {
        "version": 1,
        "services": kept_services,
        "models": [selected],
    }
    resolved_url = selected.get("url") or (kept_services.get(provider_id, {}).get("url") if provider_id else None)
    public_meta = {
        "id": selected["id"],
        "modelId": selected["modelId"],
        "host": urlsplit(str(resolved_url or "")).hostname,
        "endpoint": normalize_endpoint(str(resolved_url or "")),
        "inputModalities": selected.get("inputModalities") or ["text"],
    }
    return public_meta, out_models, tuple(secrets_found)


def write_isolated_models_config(isolated_root: Path, out_models: dict[str, Any]) -> None:
    cfg_dir = isolated_root / ".opendirector"
    cfg_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    models_file = cfg_dir / "models.json"
    models_file.write_text(json.dumps(out_models, ensure_ascii=False, indent=2), encoding="utf-8")
    if os.name == "posix":
        cfg_dir.chmod(0o700)
        models_file.chmod(0o600)


def prepare_isolated_root(
    source_root: Path,
    isolated_root: Path,
    model_selector: str | None,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    public_meta, out_models, secrets_found = resolve_selected_model_config(source_root, model_selector)
    write_isolated_models_config(isolated_root, out_models)
    return public_meta, secrets_found


def pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def collect_environment_metadata(source_root: Path) -> dict[str, Any]:
    git_sha = "unknown"
    git_proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=source_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if git_proc.returncode == 0:
        git_sha = git_proc.stdout.strip()

    opencode_pkg = source_root / "node_modules" / "opencode-ai" / "package.json"
    opencode_version = None
    if opencode_pkg.is_file():
        try:
            opencode_version = json.loads(opencode_pkg.read_text(encoding="utf-8")).get("version")
        except (OSError, ValueError):
            opencode_version = None

    ffmpeg_version = None
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        ff_proc = subprocess.run([ffmpeg_bin, "-version"], capture_output=True, text=True, check=False)
        if ff_proc.returncode == 0 and ff_proc.stdout:
            ffmpeg_version = ff_proc.stdout.splitlines()[0].strip()

    node_version = None
    node_bin = shutil.which("node")
    if node_bin:
        node_proc = subprocess.run([node_bin, "--version"], capture_output=True, text=True, check=False)
        if node_proc.returncode == 0:
            node_version = node_proc.stdout.strip()

    return {
        "commitSha": git_sha,
        "pythonVersion": platform.python_version(),
        "nodeVersion": node_version,
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "bundledOpenCodeVersion": opencode_version,
        "motionDirectorHarness": "built-in stream_motion_director_chat (MAX_AGENT_STEPS=12)",
        "ffmpeg": ffmpeg_version,
    }


def stream_sse_json_events(response: httpx.Response, log_path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    data_lines: list[str] = []
    with log_path.open("w", encoding="utf-8") as handle:
        for raw_line in response.iter_lines():
            line = raw_line.rstrip("\r")
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip(" "))
                continue
            if not line and data_lines:
                joined = "\n".join(data_lines).strip()
                data_lines.clear()
                if not joined or joined == "[DONE]":
                    continue
                try:
                    parsed = json.loads(joined)
                except json.JSONDecodeError:
                    continue
                entry = {
                    "epoch": time.time(),
                    "monotonic": time.monotonic(),
                    "event": parsed,
                }
                records.append(entry)
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
                handle.flush()
    return records


def resolve_project_dir(projects_root: Path, project_id: str, fallback_name: str = "") -> Path:
    direct = projects_root / project_id
    if (direct / "project.json").is_file():
        return direct
    if fallback_name:
        named = projects_root / fallback_name
        if (named / "project.json").is_file():
            return named
    if projects_root.is_dir():
        for entry in projects_root.iterdir():
            proj_file = entry / "project.json"
            if entry.is_dir() and proj_file.is_file():
                try:
                    meta = json.loads(proj_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if str(meta.get("id") or "") == project_id:
                    return entry
    return direct


def create_and_open_project(
    client: httpx.Client,
    name: str,
    session_id: str,
) -> tuple[str, dict[str, str]]:
    project_id = str(uuid4())
    headers = {
        "X-OpenDirector-Request": "1",
        "X-OpenDirector-Session": session_id,
    }
    execute_project_command(
        client,
        project_id,
        headers,
        "project.create",
        {"name": name},
    )
    opened = client.post(
        f"/api/creation/projects/{project_id}/open",
        headers={**headers, "X-OpenDirector-Persistent": "true"},
    )
    opened.raise_for_status()
    return project_id, headers


def execute_project_command(
    client: httpx.Client,
    project_id: str,
    headers: dict[str, str],
    command_type: str,
    payload: dict[str, Any],
    *,
    expected_versions: list[dict[str, Any]] | None = None,
    command_id: str | None = None,
) -> dict[str, Any]:
    body = {
        "commandId": command_id or str(uuid4()),
        "projectId": project_id,
        "type": command_type,
        "expectedVersions": expected_versions or [],
        "payload": payload,
    }
    resp = client.post(f"/api/creation/projects/{project_id}/commands", json=body, headers=headers)
    resp.raise_for_status()
    data = resp.json()
    receipt = data.get("receipt") or data
    if receipt.get("status") not in {None, "applied"}:
        raise RuntimeError(f"Command {command_type} rejected: {receipt}")
    return data


def build_experiment_spec(
    *,
    commit_sha: str,
    model_meta: dict[str, Any],
    thinking: str,
    runtime: str,
    prompt: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "commitSha": str(commit_sha),
        "prompt": str(prompt),
        "thinking": str(thinking),
        "runtime": str(runtime),
        "model": {
            "id": str(model_meta.get("id") or ""),
            "modelId": str(model_meta.get("modelId") or ""),
            "host": model_meta.get("host"),
            "endpoint": model_meta.get("endpoint"),
            "inputModalities": list(model_meta.get("inputModalities") or []),
        },
        "canvas": {
            "width": 1920,
            "height": 1080,
            "fps": 30,
            "expectedDurationSeconds": 30.0,
        },
    }


def compute_experiment_fingerprint(spec: dict[str, Any]) -> str:
    canonical = json.dumps(spec, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def prepare_experiment_manifest(
    output_dir: Path,
    spec: dict[str, Any],
    *,
    resume: bool,
) -> str:
    fingerprint = compute_experiment_fingerprint(spec)
    manifest_path = output_dir / "experiment.json"
    runs_dir = output_dir / "runs"
    existing_trial_files = sorted(runs_dir.glob("*/trial_result.json")) if runs_dir.is_dir() else []

    if resume:
        if manifest_path.is_file():
            saved = json.loads(manifest_path.read_text(encoding="utf-8"))
            if saved.get("fingerprint") != fingerprint or saved.get("spec") != spec:
                raise ValueError(
                    f"Cannot --resume: experiment configuration mismatch ({saved.get('fingerprint')} != {fingerprint})"
                )
        elif existing_trial_files:
            raise ValueError("Cannot --resume: existing trial_result.json files lack experiment.json manifest")
        for trial_file in existing_trial_files:
            cached = json.loads(trial_file.read_text(encoding="utf-8"))
            cached_fp = cached.get("experimentFingerprint")
            if cached_fp != fingerprint:
                raise ValueError(
                    f"Cannot --resume: cached {trial_file.parent.name} fingerprint mismatch ({cached_fp} != {fingerprint})"
                )
    elif existing_trial_files:
        if manifest_path.is_file():
            saved = json.loads(manifest_path.read_text(encoding="utf-8"))
            if saved.get("fingerprint") != fingerprint:
                raise ValueError(
                    "Output directory already contains trials from a different experiment configuration; choose a fresh --output-dir"
                )
        else:
            raise ValueError("Output directory already contains trial results without experiment.json; choose a fresh --output-dir")

    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps({"fingerprint": fingerprint, "spec": spec}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return fingerprint


def run_main_chat_trial(
    *,
    base_url: str,
    projects_root: Path,
    trial_dir: Path,
    trial_index: int,
    model_config_id: str,
    thinking: str,
    prompt: str,
    runtime: str = "default",
    experiment_fingerprint: str | None = None,
    timeout_seconds: float = 1500.0,
) -> dict[str, Any]:
    trial_dir.mkdir(parents=True, exist_ok=True)
    session_id = str(uuid4())
    turn_id = str(uuid4())
    project_name = f"bench-main-chat-{trial_index}"
    with httpx.Client(base_url=base_url, timeout=httpx.Timeout(timeout_seconds, connect=15.0)) as client:
        project_id, headers = create_and_open_project(client, project_name, session_id)
        sse_log = trial_dir / "assistant.sse.jsonl"
        wall_started_at = time.time()
        mono_started = time.monotonic()
        http_error: str | None = None
        sse_records: list[dict[str, Any]] = []
        try:
            with client.stream(
                "POST",
                f"/api/creation/projects/{project_id}/assistant/turns",
                headers={**headers, "Accept": "text/event-stream"},
                json={
                    "id": turn_id,
                    "text": prompt,
                    "runtime": runtime,
                    "modelId": model_config_id,
                    "thinking": thinking,
                    "skills": [],
                },
            ) as response:
                response.raise_for_status()
                sse_records = stream_sse_json_events(response, sse_log)
        except Exception as exc:
            http_error = f"{type(exc).__name__}: {exc}"
        mono_ended = time.monotonic()
        wall_ended_at = wall_started_at + (mono_ended - mono_started)

        snap_resp = client.get(f"/api/creation/projects/{project_id}", headers=headers)
        snap_resp.raise_for_status()
        snapshot = snap_resp.json()

    project_dir = resolve_project_dir(projects_root, project_id, project_name)
    agent_runs_dir = project_dir / "agent-runs"
    opencode_src = agent_runs_dir / f"{turn_id}.opencode.jsonl"
    model_src = agent_runs_dir / f"{turn_id}.model.jsonl"
    timing_src = agent_runs_dir / "timing" / f"{turn_id}.json"

    if opencode_src.is_file():
        shutil.copy2(opencode_src, trial_dir / "opencode.jsonl")
    if model_src.is_file():
        shutil.copy2(model_src, trial_dir / "model.jsonl")
    timing_ledger: dict[str, Any] | None = None
    if timing_src.is_file():
        shutil.copy2(timing_src, trial_dir / "timing.json")
        timing_ledger = json.loads(timing_src.read_text(encoding="utf-8"))

    analysis = analyze_main_chat_traces(
        wall_started_at=wall_started_at,
        wall_ended_at=wall_ended_at,
        sse_records=sse_records,
        opencode_records=load_jsonl(opencode_src),
        model_records=load_jsonl(model_src),
        timing_ledger=timing_ledger,
    )
    publish_receipt = extract_main_chat_publish_receipt(sse_records)
    deliverables = verify_project_deliverables(
        snapshot,
        project_dir,
        publish_receipt=publish_receipt,
    )
    if deliverables["passed"] and deliverables["video"].get("assetId"):
        asset_id = deliverables["video"]["assetId"]
        asset_entry = next((a for a in snapshot.get("assets", []) if a.get("id") == asset_id), None)
        if asset_entry and asset_entry.get("path"):
            src_mp4 = project_dir / asset_entry["path"]
            if src_mp4.is_file():
                shutil.copy2(src_mp4, trial_dir / "published.mp4")

    succeeded = http_error is None and analysis.get("turnError") is None and deliverables["passed"]
    result = {
        "path": "main_chat",
        "trial": trial_index,
        "experimentFingerprint": experiment_fingerprint,
        "projectId": project_id,
        "turnId": turn_id,
        "runtime": runtime,
        "thinking": thinking,
        "prompt": prompt,
        "succeeded": succeeded,
        "httpError": http_error,
        "rawSpans": {
            "wallStartedAt": wall_started_at,
            "wallEndedAt": wall_ended_at,
        },
        "deliverables": deliverables,
        "timing": analysis,
    }
    (trial_dir / "trial_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def run_motion_director_trial(
    *,
    base_url: str,
    projects_root: Path,
    trial_dir: Path,
    trial_index: int,
    model_config_id: str,
    thinking: str,
    prompt: str,
    experiment_fingerprint: str | None = None,
    timeout_seconds: float = 900.0,
) -> dict[str, Any]:
    trial_dir.mkdir(parents=True, exist_ok=True)
    session_id = str(uuid4())
    editor_id = str(uuid4())
    item_id = str(uuid4())
    initial_web = default_empty_web_doc(1920, 1080)

    project_name = f"bench-motion-director-{trial_index}"
    with httpx.Client(base_url=base_url, timeout=httpx.Timeout(timeout_seconds, connect=15.0)) as client:
        project_id, headers = create_and_open_project(client, project_name, session_id)
        wall_started_at = time.time()
        mono_started = time.monotonic()

        def now_epoch() -> float:
            return wall_started_at + (time.monotonic() - mono_started)

        setup_start = now_epoch()
        http_error: str | None = None
        sse_records: list[dict[str, Any]] = []
        setup_span: tuple[float, float] | None = None
        save_span: tuple[float, float] | None = None
        publish_span: tuple[float, float] | None = None
        publish_receipt: dict[str, Any] | None = None
        chat_started = setup_start
        chat_ended = setup_start
        latest_web = initial_web
        latest_duration = 8.0

        try:
            execute_project_command(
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
                    ],
                },
            )
            setup_span = (setup_start, now_epoch())

            chat_started = now_epoch()
            sse_log = trial_dir / "motion_director.sse.jsonl"
            with client.stream(
                "POST",
                "/api/creation/motion/chat",
                headers={**headers, "Accept": "text/event-stream"},
                json={
                    "projectId": project_id,
                    "messages": [{"role": "user", "content": prompt}],
                    "modelId": model_config_id,
                    "thinking": thinking,
                    "language": "zh-CN",
                    "width": 1920,
                    "height": 1080,
                    "fps": 30,
                    "duration": 8.0,
                    "currentWeb": initial_web,
                },
            ) as response:
                response.raise_for_status()
                sse_records = stream_sse_json_events(response, sse_log)
            chat_ended = now_epoch()

            for rec in sse_records:
                ev = rec.get("event")
                if isinstance(ev, dict) and ev.get("type") == "web_update":
                    if isinstance(ev.get("web"), dict):
                        latest_web = ev["web"]
                    if isinstance(ev.get("duration"), (int, float)):
                        latest_duration = float(ev["duration"])

            if str(latest_web.get("html") or "").strip():
                save_start = now_epoch()
                execute_project_command(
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
                                "duration": latest_duration,
                                "web": latest_web,
                            },
                        }
                    },
                    expected_versions=[
                        {
                            "objectType": "editor_document",
                            "id": editor_id,
                            "revision": 1,
                        }
                    ],
                )
                save_span = (save_start, now_epoch())

                pub_start = now_epoch()
                publish_cmd_id = str(uuid5(uuid4(), "motion-publish"))
                prep_resp = client.post(
                    "/api/creation/motion/publish-prepare",
                    headers=headers,
                    json={
                        "projectId": project_id,
                        "itemId": item_id,
                        "editorId": editor_id,
                        "commandId": publish_cmd_id,
                        "title": "OpenDirector 30s Motion.mp4",
                    },
                )
                prep_resp.raise_for_status()

                start_job = client.post(
                    "/api/creation/motion/render-jobs",
                    headers=headers,
                    json={
                        "projectId": project_id,
                        "web": latest_web,
                        "width": 1920,
                        "height": 1080,
                        "fps": 30,
                        "duration": latest_duration,
                        "mediaBindings": [],
                        "audioVolume": 1.0,
                        "videoAudioVolume": 1.0,
                    },
                )
                start_job.raise_for_status()
                job_id = str(start_job.json()["jobId"])

                deadline = time.monotonic() + 360.0
                job_status = start_job.json()
                while job_status.get("status") not in {"done", "failed", "cancelled"}:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Timed out polling motion render job")
                    time.sleep(0.25)
                    poll_resp = client.get(f"/api/creation/motion/render-jobs/{job_id}", headers=headers)
                    poll_resp.raise_for_status()
                    job_status = poll_resp.json()

                if job_status.get("status") != "done":
                    raise RuntimeError(f"Motion render job ended with status={job_status.get('status')}: {job_status}")

                pub_resp = client.post(
                    f"/api/creation/motion/render-jobs/{job_id}/publish",
                    headers=headers,
                    json={
                        "projectId": project_id,
                        "itemId": item_id,
                        "editorId": editor_id,
                        "commandId": publish_cmd_id,
                        "title": "OpenDirector 30s Motion.mp4",
                    },
                )
                pub_resp.raise_for_status()
                pub_json = pub_resp.json()
                if isinstance(pub_json, dict):
                    publish_receipt = pub_json
                publish_span = (pub_start, now_epoch())
        except Exception as exc:
            http_error = f"{type(exc).__name__}: {exc}"

        wall_ended_at = now_epoch()
        snap_resp = client.get(f"/api/creation/projects/{project_id}", headers=headers)
        snap_resp.raise_for_status()
        snapshot = snap_resp.json()

    project_dir = resolve_project_dir(projects_root, project_id, project_name)
    analysis = analyze_motion_director_traces(
        wall_started_at=wall_started_at,
        wall_ended_at=wall_ended_at,
        setup_span=setup_span,
        chat_started_at=chat_started,
        chat_ended_at=chat_ended,
        sse_records=sse_records,
        save_span=save_span,
        publish_span=publish_span,
    )
    deliverables = verify_project_deliverables(
        snapshot,
        project_dir,
        publish_receipt=publish_receipt,
        expected_editor_id=editor_id,
        expected_item_id=item_id,
    )
    if deliverables["passed"] and deliverables["video"].get("assetId"):
        asset_id = deliverables["video"]["assetId"]
        asset_entry = next((a for a in snapshot.get("assets", []) if a.get("id") == asset_id), None)
        if asset_entry and asset_entry.get("path"):
            src_mp4 = project_dir / asset_entry["path"]
            if src_mp4.is_file():
                shutil.copy2(src_mp4, trial_dir / "published.mp4")

    succeeded = http_error is None and analysis.get("streamError") is None and deliverables["passed"]
    result = {
        "path": "motion_director",
        "trial": trial_index,
        "experimentFingerprint": experiment_fingerprint,
        "projectId": project_id,
        "editorId": editor_id,
        "itemId": item_id,
        "thinking": thinking,
        "prompt": prompt,
        "succeeded": succeeded,
        "httpError": http_error,
        "publishReceipt": publish_receipt,
        "rawSpans": {
            "wallStartedAt": wall_started_at,
            "wallEndedAt": wall_ended_at,
            "setupSpan": list(setup_span) if setup_span is not None else None,
            "chatStartedAt": chat_started,
            "chatEndedAt": chat_ended,
            "saveSpan": list(save_span) if save_span is not None else None,
            "publishSpan": list(publish_span) if publish_span is not None else None,
        },
        "deliverables": deliverables,
        "timing": analysis,
    }
    (trial_dir / "trial_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def summarize_path_results(trials: list[dict[str, Any]]) -> dict[str, Any]:
    all_durations = [float(t["timing"]["endToEndSeconds"]) for t in trials]
    passed = [t for t in trials if t.get("succeeded")]
    passed_durations = [float(t["timing"]["endToEndSeconds"]) for t in passed]
    stage_medians: dict[str, float | None] = {}
    stage_means: dict[str, float | None] = {}
    source_trials = passed if passed else trials
    for key in STAGE_KEYS:
        vals = [float(t["timing"]["stages"][key]) for t in source_trials]
        stage_medians[key] = round(statistics.median(vals), 3) if vals else None
        stage_means[key] = round(statistics.mean(vals), 3) if vals else None
    dominant = None
    if source_trials:
        ranked = sorted(
            ((stage_medians[k] or 0.0, k) for k in STAGE_KEYS),
            reverse=True,
        )
        dominant = ranked[0][1]
    return {
        "totalRuns": len(trials),
        "succeededRuns": len(passed),
        "failedRuns": len(trials) - len(passed),
        "allEndToEndSeconds": all_durations,
        "medianEndToEndSeconds": round(statistics.median(passed_durations), 3) if passed_durations else None,
        "meanEndToEndSeconds": round(statistics.mean(passed_durations), 3) if passed_durations else None,
        "minEndToEndSeconds": round(min(passed_durations), 3) if passed_durations else None,
        "maxEndToEndSeconds": round(max(passed_durations), 3) if passed_durations else None,
        "stageMedianSeconds": stage_medians,
        "stageMeanSeconds": stage_means,
        "dominantStage": dominant,
    }


def wait_for_server(base_url: str, proc: subprocess.Popen[str], timeout_seconds: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    headers = {"X-OpenDirector-Request": "1"}
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Isolated API server exited early with code {proc.returncode}")
        try:
            resp = httpx.get(f"{base_url}/api/model-configs", headers=headers, timeout=2.0)
            if resp.status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise TimeoutError(f"Timed out waiting for isolated API server at {base_url}")


def command_run(options: argparse.Namespace) -> int:
    source_root = Path(options.source_root).expanduser().resolve()
    output_dir = Path(options.output_dir).expanduser().resolve()

    selected_paths = [p.strip() for p in options.paths.split(",") if p.strip()]
    for name in selected_paths:
        if name not in {"main_chat", "motion_director"}:
            raise ValueError(f"Unsupported benchmark path: {name}")

    model_meta, out_models, secrets_found = resolve_selected_model_config(source_root, options.model)
    env_meta = collect_environment_metadata(source_root)

    experiment_spec = build_experiment_spec(
        commit_sha=env_meta["commitSha"],
        model_meta=model_meta,
        thinking=options.thinking,
        runtime=options.runtime,
        prompt=options.prompt,
    )
    experiment_fp = prepare_experiment_manifest(
        output_dir,
        experiment_spec,
        resume=bool(options.resume),
    )
    isolated_root = output_dir / "isolated-root"
    write_isolated_models_config(isolated_root, out_models)

    server_proc: subprocess.Popen[str] | None = None
    server_log_handle = None
    base_url = options.base_url
    projects_root = (
        Path(options.projects_root).expanduser().resolve()
        if options.projects_root
        else isolated_root / "projects"
    )
    runs_dir = output_dir / "runs"
    pending_dispatches = [
        (trial_idx, path_name)
        for trial_idx in range(1, options.runs + 1)
        for path_name in selected_paths
        if not (options.resume and (runs_dir / f"{path_name}-run-{trial_idx:02d}" / "trial_result.json").is_file())
    ]

    try:
        if not base_url and pending_dispatches:
            port = pick_free_port()
            base_url = f"http://127.0.0.1:{port}"
            env = dict(os.environ)
            env["OPENDIRECTOR_ROOT"] = str(isolated_root)
            server_log_path = output_dir / "server.log"
            server_log_handle = server_log_path.open("w", encoding="utf-8")
            server_proc = subprocess.Popen(
                [sys.executable, "-m", "opendirector_api.server", "--port", str(port), "--log-level", "info"],
                cwd=source_root,
                env=env,
                stdout=server_log_handle,
                stderr=subprocess.STDOUT,
                text=True,
            )
            wait_for_server(base_url, server_proc)

        all_trials: list[dict[str, Any]] = []
        for trial_idx in range(1, options.runs + 1):
            for path_name in selected_paths:
                trial_dir = runs_dir / f"{path_name}-run-{trial_idx:02d}"
                existing_result = trial_dir / "trial_result.json"
                if options.resume and existing_result.is_file():
                    cached = json.loads(existing_result.read_text(encoding="utf-8"))
                    all_trials.append(cached)
                    print(
                        f"[bench] loaded cached {path_name} run {trial_idx}: "
                        f"succeeded={cached['succeeded']} e2e={cached['timing']['endToEndSeconds']}s",
                        flush=True,
                    )
                    continue
                assert base_url is not None
                print(f"[bench] starting {path_name} run {trial_idx}/{options.runs} ...", flush=True)
                if path_name == "motion_director":
                    res = run_motion_director_trial(
                        base_url=base_url,
                        projects_root=projects_root,
                        trial_dir=trial_dir,
                        trial_index=trial_idx,
                        model_config_id=model_meta["id"],
                        thinking=options.thinking,
                        prompt=options.prompt,
                        experiment_fingerprint=experiment_fp,
                    )
                else:
                    res = run_main_chat_trial(
                        base_url=base_url,
                        projects_root=projects_root,
                        trial_dir=trial_dir,
                        trial_index=trial_idx,
                        model_config_id=model_meta["id"],
                        thinking=options.thinking,
                        prompt=options.prompt,
                        runtime=options.runtime,
                        experiment_fingerprint=experiment_fp,
                    )
                all_trials.append(res)
                print(
                    f"[bench] finished {path_name} run {trial_idx}: "
                    f"succeeded={res['succeeded']} e2e={res['timing']['endToEndSeconds']}s "
                    f"stages={res['timing']['stages']}",
                    flush=True,
                )

                partial_summary = {
                    "experimentFingerprint": experiment_fp,
                    "environment": env_meta,
                    "model": model_meta,
                    "thinking": options.thinking,
                    "prompt": options.prompt,
                    "runtime": options.runtime,
                    "runsPerPath": options.runs,
                    "byPath": {
                        p: summarize_path_results([t for t in all_trials if t["path"] == p])
                        for p in selected_paths
                    },
                    "trials": all_trials,
                }
                (output_dir / "summary.json").write_text(
                    json.dumps(partial_summary, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )

        final_summary = {
            "experimentFingerprint": experiment_fp,
            "environment": env_meta,
            "model": model_meta,
            "thinking": options.thinking,
            "prompt": options.prompt,
            "runtime": options.runtime,
            "runsPerPath": options.runs,
            "byPath": {
                p: summarize_path_results([t for t in all_trials if t["path"] == p])
                for p in selected_paths
            },
            "trials": all_trials,
        }
        (output_dir / "summary.json").write_text(
            json.dumps(final_summary, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        if options.archive_path:
            build_sanitized_archive(
                output_dir,
                Path(options.archive_path).expanduser().resolve(),
                secrets_to_scrub=secrets_found,
                workspace_root=source_root,
            )
    finally:
        if server_proc is not None and server_proc.poll() is None:
            server_proc.terminate()
            try:
                server_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server_proc.kill()
                server_proc.wait(timeout=5)
        if server_log_handle is not None:
            server_log_handle.close()

    return 0


def reanalyze_trial_dir(
    trial_dir: Path,
    projects_root: Path,
    *,
    experiment_fingerprint: str | None = None,
) -> dict[str, Any]:
    result_path = trial_dir / "trial_result.json"
    trial = json.loads(result_path.read_text(encoding="utf-8"))
    path_name = trial["path"]
    trial_idx = int(trial["trial"])
    raw_spans = trial.get("rawSpans") if isinstance(trial.get("rawSpans"), dict) else {}
    old_timing = trial.get("timing") if isinstance(trial.get("timing"), dict) else {}
    publish_receipt: dict[str, Any] | None = None
    expected_editor_id: str | None = None
    expected_item_id: str | None = None

    if path_name == "main_chat":
        sse_records = load_jsonl(trial_dir / "assistant.sse.jsonl")
        publish_receipt = extract_main_chat_publish_receipt(sse_records)
        opencode_records = load_jsonl(trial_dir / "opencode.jsonl")
        model_records = load_jsonl(trial_dir / "model.jsonl")
        timing_path = trial_dir / "timing.json"
        timing_ledger = json.loads(timing_path.read_text(encoding="utf-8")) if timing_path.is_file() else None
        if isinstance(raw_spans.get("wallStartedAt"), (int, float)) and isinstance(raw_spans.get("wallEndedAt"), (int, float)):
            wall_started_at = float(raw_spans["wallStartedAt"])
            wall_ended_at = float(raw_spans["wallEndedAt"])
        else:
            ttfa_sec = old_timing.get("ttfaSeconds")
            e2e_sec = float(old_timing.get("endToEndSeconds") or 0.0)
            ttfa_anchor: float | None = None
            if isinstance(ttfa_sec, (int, float)):
                for row in sse_records:
                    ev = row.get("event") if isinstance(row.get("event"), dict) else {}
                    if (
                        ev.get("type") == "tool"
                        and ev.get("status") == "complete"
                        and ev.get("name") in {
                            "opendirector canvas show",
                            "opendirector editor create",
                            "opendirector editor save",
                            "opendirector creation batch",
                        }
                        and isinstance(row.get("epoch"), (int, float))
                    ):
                        ttfa_anchor = float(row["epoch"])
                        break
            if ttfa_anchor is not None and isinstance(ttfa_sec, (int, float)):
                wall_started_at = ttfa_anchor - float(ttfa_sec)
            elif sse_records and isinstance(sse_records[-1].get("epoch"), (int, float)):
                wall_started_at = float(sse_records[-1]["epoch"]) - e2e_sec
            else:
                wall_started_at = 0.0
            wall_ended_at = wall_started_at + e2e_sec
        trial["timing"] = analyze_main_chat_traces(
            wall_started_at=wall_started_at,
            wall_ended_at=wall_ended_at,
            sse_records=sse_records,
            opencode_records=opencode_records,
            model_records=model_records,
            timing_ledger=timing_ledger,
        )
        project_dir = resolve_project_dir(projects_root, str(trial.get("projectId") or ""), f"bench-main-chat-{trial_idx}")
    else:
        sse_records = load_jsonl(trial_dir / "motion_director.sse.jsonl")
        project_dir = resolve_project_dir(projects_root, str(trial.get("projectId") or ""), f"bench-motion-director-{trial_idx}")
        if isinstance(trial.get("publishReceipt"), dict):
            publish_receipt = trial["publishReceipt"]
        expected_editor_id = str(trial.get("editorId") or "") or None
        expected_item_id = str(trial.get("itemId") or "") or None
        if isinstance(raw_spans.get("wallStartedAt"), (int, float)) and isinstance(raw_spans.get("wallEndedAt"), (int, float)):
            wall_started_at = float(raw_spans["wallStartedAt"])
            wall_ended_at = float(raw_spans["wallEndedAt"])
            s_raw = raw_spans.get("setupSpan")
            setup_span = (float(s_raw[0]), float(s_raw[1])) if isinstance(s_raw, list) and len(s_raw) == 2 else None
            chat_started = float(raw_spans.get("chatStartedAt") or wall_started_at)
            chat_ended = float(raw_spans.get("chatEndedAt") or wall_ended_at)
            sv_raw = raw_spans.get("saveSpan")
            save_span = (float(sv_raw[0]), float(sv_raw[1])) if isinstance(sv_raw, list) and len(sv_raw) == 2 else None
            pb_raw = raw_spans.get("publishSpan")
            publish_span = (float(pb_raw[0]), float(pb_raw[1])) if isinstance(pb_raw, list) and len(pb_raw) == 2 else None
        else:
            commit_mtimes: dict[str, float] = {}
            commits_dir = project_dir / "commits"
            if commits_dir.is_dir():
                for cfile in commits_dir.iterdir():
                    if cfile.is_file() and cfile.suffix == ".json":
                        try:
                            cdata = json.loads(cfile.read_text(encoding="utf-8"))
                            ctype = str((cdata.get("command") or {}).get("type") or "")
                            if ctype:
                                commit_mtimes[ctype] = cfile.stat().st_mtime
                        except (OSError, ValueError):
                            continue
            e2e_sec = float(old_timing.get("endToEndSeconds") or 0.0)
            ttfa_sec = old_timing.get("ttfaSeconds")
            first_sse = float(sse_records[0]["epoch"]) if sse_records else 0.0
            last_sse = float(sse_records[-1]["epoch"]) if sse_records else first_sse
            t_save = commit_mtimes.get("editor.save")
            if t_save is not None and isinstance(ttfa_sec, (int, float)):
                wall_started_at = t_save - float(ttfa_sec)
            else:
                wall_started_at = first_sse
            wall_ended_at = wall_started_at + e2e_sec
            t_batch = commit_mtimes.get("creation.batch", first_sse)
            setup_span = (wall_started_at, t_batch) if t_batch > wall_started_at else None
            chat_started = t_batch
            chat_ended = last_sse
            if t_save is not None:
                save_span = (last_sse, t_save) if t_save > last_sse else (t_save, t_save)
                old_render = float((old_timing.get("stages") or {}).get("renderAndPublish") or 0.0)
                pub_start = max(t_save, wall_ended_at - old_render) if old_render > 0 else t_save
                publish_span = (pub_start, wall_ended_at) if wall_ended_at > pub_start else None
            else:
                save_span = None
                publish_span = None
        trial["timing"] = analyze_motion_director_traces(
            wall_started_at=wall_started_at,
            wall_ended_at=wall_ended_at,
            setup_span=setup_span,
            chat_started_at=chat_started,
            chat_ended_at=chat_ended,
            sse_records=sse_records,
            save_span=save_span,
            publish_span=publish_span,
        )

    if experiment_fingerprint is not None:
        trial["experimentFingerprint"] = experiment_fingerprint
    must_have_receipt = path_name == "main_chat" or isinstance(trial.get("publishReceipt"), dict)
    trial["deliverables"] = verify_project_deliverables(
        {"project": {"id": trial.get("projectId")}},
        project_dir,
        publish_receipt=publish_receipt,
        require_publish_receipt=must_have_receipt,
        expected_editor_id=expected_editor_id,
        expected_item_id=expected_item_id,
    )
    err_field = trial["timing"].get("turnError") if path_name == "main_chat" else trial["timing"].get("streamError")
    trial["succeeded"] = trial.get("httpError") is None and err_field is None and bool(trial["deliverables"].get("passed"))
    result_path.write_text(json.dumps(trial, ensure_ascii=False, indent=2), encoding="utf-8")
    return trial


def command_reanalyze(options: argparse.Namespace) -> int:
    output_dir = Path(options.output_dir).expanduser().resolve()
    projects_root = (
        Path(options.projects_root).expanduser().resolve()
        if options.projects_root
        else output_dir / "isolated-root" / "projects"
    )
    summary_path = output_dir / "summary.json"
    existing_summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    experiment_fp: str | None = None
    if isinstance(existing_summary.get("environment"), dict) and isinstance(existing_summary.get("model"), dict):
        spec = build_experiment_spec(
            commit_sha=str(existing_summary["environment"].get("commitSha") or "unknown"),
            model_meta=existing_summary["model"],
            thinking=str(existing_summary.get("thinking") or "low"),
            runtime=str(existing_summary.get("runtime") or "default"),
            prompt=str(existing_summary.get("prompt") or DEFAULT_PROMPT),
        )
        experiment_fp = compute_experiment_fingerprint(spec)
        (output_dir / "experiment.json").write_text(
            json.dumps({"fingerprint": experiment_fp, "spec": spec}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    runs_dir = output_dir / "runs"
    trials: list[dict[str, Any]] = []
    if runs_dir.is_dir():
        for trial_dir in sorted(p for p in runs_dir.iterdir() if p.is_dir() and (p / "trial_result.json").is_file()):
            trials.append(reanalyze_trial_dir(trial_dir, projects_root, experiment_fingerprint=experiment_fp))
    trials.sort(key=lambda item: (int(item.get("trial") or 0), 0 if item.get("path") == "motion_director" else 1))
    seen_paths: list[str] = []
    for item in trials:
        pname = str(item.get("path") or "")
        if pname and pname not in seen_paths:
            seen_paths.append(pname)
    updated_summary = {
        **existing_summary,
        **({"experimentFingerprint": experiment_fp} if experiment_fp is not None else {}),
        "byPath": {
            pname: summarize_path_results([t for t in trials if t.get("path") == pname])
            for pname in seen_paths
        },
        "trials": trials,
    }
    summary_path.write_text(json.dumps(updated_summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def command_archive(options: argparse.Namespace) -> int:
    source_root = Path(options.source_root).expanduser().resolve()
    output_dir = Path(options.output_dir).expanduser().resolve()
    secrets_found: tuple[str, ...] = ()
    isolated_models = output_dir / "isolated-root" / ".opendirector" / "models.json"
    if isolated_models.is_file():
        raw = json.loads(isolated_models.read_text(encoding="utf-8"))
        found: list[str] = []
        for svc in (raw.get("services") or {}).values():
            if isinstance(svc, dict) and isinstance(svc.get("apiKey"), str) and svc["apiKey"]:
                found.append(svc["apiKey"])
        for mdl in raw.get("models") or []:
            if isinstance(mdl, dict) and isinstance(mdl.get("apiKey"), str) and mdl["apiKey"]:
                found.append(mdl["apiKey"])
        secrets_found = tuple(found)
    zip_out = build_sanitized_archive(
        output_dir,
        Path(options.zip_path).expanduser().resolve(),
        secrets_to_scrub=secrets_found,
        workspace_root=source_root,
    )
    print(str(zip_out))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bench_motion_paths.py")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    run_p = sub.add_parser("run")
    run_p.add_argument("--output-dir", required=True)
    run_p.add_argument("--source-root", default=".")
    run_p.add_argument("--runs", type=int, default=3)
    run_p.add_argument("--paths", default="motion_director,main_chat")
    run_p.add_argument("--model", default="deepseek-flash")
    run_p.add_argument("--thinking", choices=("auto", "low", "medium", "high"), default="low")
    run_p.add_argument("--runtime", default="default")
    run_p.add_argument("--prompt", default=DEFAULT_PROMPT)
    run_p.add_argument("--base-url", default=None)
    run_p.add_argument("--projects-root", default=None)
    run_p.add_argument("--archive-path", default=None)
    run_p.add_argument("--resume", action="store_true")

    arch_p = sub.add_parser("archive")
    arch_p.add_argument("--output-dir", required=True)
    arch_p.add_argument("--zip-path", required=True)
    arch_p.add_argument("--source-root", default=".")

    re_p = sub.add_parser("reanalyze")
    re_p.add_argument("--output-dir", required=True)
    re_p.add_argument("--projects-root", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    options = parser.parse_args(argv)
    if options.subcommand == "run":
        return command_run(options)
    if options.subcommand == "archive":
        return command_archive(options)
    if options.subcommand == "reanalyze":
        return command_reanalyze(options)
    return 1


if __name__ == "__main__":
    sys.exit(main())
