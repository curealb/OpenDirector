"""Measure the agent's per-turn polling, discovery and project-read cost.

The agent waits for generation through the CLI. Without ``--scenario`` this
compares the per-job wait loop with the batched ``job.status`` query, the full
project read with ``project show --summary``, and per-command ``--help``
discovery with the single ``capabilities`` digest. The synthetic project has the
same shape as the trace in issue #449 (many canvas items, a long commit history,
several unfinished jobs):

    python scripts/bench_agent_polling.py
    python scripts/bench_agent_polling.py --jobs 14 --ticks 60 --commits 600 --nodes 200 --json

The other scenarios write one JSON line per sample to ``--out`` so a revision
can be compared with another under the same inputs. ``--source`` selects the
source tree that is measured (for example a ``git worktree`` of the base
commit); this script and its fixtures stay the same on both sides:

    python scripts/bench_agent_polling.py --scenario wait --matrix --out after.jsonl
    python scripts/bench_agent_polling.py --scenario wait --matrix --source ../od-base --out before.jsonl
    python scripts/bench_agent_polling.py --scenario show --out after.jsonl
    python scripts/bench_agent_polling.py --scenario events --out after.jsonl
    python scripts/bench_agent_polling.py --summarize before.jsonl after.jsonl

``wait`` covers five cases: an idle window (S1), a window with unrelated saves
(S2), a job settling during the window (S3), a job settled by another process
(S4) and a job that has already settled (S5). ``show`` measures ``job show`` for
a succeeded job through the agent gateway and over HTTP. ``events`` measures how
the API folds many tool events of one turn. ``contention`` (S6) measures lease
renewal, browser heartbeat, change polling, a save and a browser snapshot read
while 1, 5 or 10 waits share the catalog lock; ``--no-contention-saves``
leaves the head unchanged during the window. Fixtures are built once per
configuration under ``--fixture-dir`` and copied for every run, so both
revisions read identical projects. No model or provider is called.
"""

import argparse
import asyncio
import gc
import hashlib
import json
import math
import os
import platform
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

HERE = Path(__file__).resolve().parents[1]


def _source_argument():
    for index, value in enumerate(sys.argv):
        if value == "--source" and index + 1 < len(sys.argv):
            return Path(sys.argv[index + 1]).resolve()
        if value.startswith("--source="):
            return Path(value.split("=", 1)[1]).resolve()
    return HERE


SOURCE = _source_argument()
sys.path[:0] = [str(SOURCE / "packages/core/src"), str(SOURCE / "apps/api/src")]

from opendirector.application.creation.creation_canvas import CreationCanvas, asset_ref  # noqa: E402
from pydantic import TypeAdapter  # noqa: E402
from opendirector.domain.creation.commands import Query, parse_command  # noqa: E402
from opendirector.domain.creation.generation import (  # noqa: E402
    ImageGenerationSpec, InputSnapshot, Job, ResultVersion, TextGenerationSpec)
from opendirector.domain.creation.models import ModelSnapshot  # noqa: E402
from opendirector.domain.creation.project import ProjectSnapshot  # noqa: E402
from opendirector.domain.generation import GenerationFailure  # noqa: E402
from opendirector.domain.projects import ProjectError  # noqa: E402
from opendirector.infrastructure.creation_projects import CreationProjects  # noqa: E402
from opendirector.infrastructure.local_projects import LocalProjects  # noqa: E402
from opendirector.wiring import configure_runtime  # noqa: E402

FIXTURE_FORMAT = 1
TERMINAL = ("failed", "cancelled", "interrupted")


def command(kind, project_id, payload, versions=()):
    return parse_command({"type": kind, "projectId": project_id, "commandId": uuid4(),
                          "payload": payload, "expectedVersions": list(versions)})



def seed_jobs(projects, project_id, session, count):
    snapshot = projects.snapshot(project_id)
    model_id, spec_id = uuid4(), uuid4()
    spec = ImageGenerationSpec(id=spec_id, projectId=project_id, kind="image", purpose="generation",
                               modelConfigId=model_id, prompt="A mountain")
    model = ModelSnapshot(modelConfigId=model_id, kind="image", modelId="demo", url="https://model.test/v1",
                          protocol="openai", connectionType="api")
    inputs = InputSnapshot(spec=spec, model=model)
    jobs = [Job(id=uuid4(), projectId=project_id, inputSnapshot=inputs, inputFingerprint=inputs.fingerprint(),
                execution=dict(kind="image", size="2K")) for _ in range(count)]
    seed = command("generationSpec.create", project_id, {"spec": spec})

    def transform(before):
        data = before.model_dump()
        data["generationSpecs"] = [spec]
        data["jobs"] = jobs
        return ProjectSnapshot.model_validate(data)
    projects.commit(seed, transform, session=session)
    del snapshot
    return [job.id for job in jobs]


def timed(operation):
    start = time.perf_counter()
    value = operation()
    return (time.perf_counter() - start) * 1000, value


def measure_polling(projects, canvas, project_id, job_ids, ticks):
    reads = [0]
    snapshot = projects.snapshot

    def counted(identity):
        reads[0] += 1
        return snapshot(identity)
    projects.snapshot = counted

    loop = asyncio.new_event_loop()
    adapter = TypeAdapter(Query)

    def per_job():
        for identity in job_ids:
            loop.run_until_complete(canvas.query(adapter.validate_python(
                dict(type="job.get", projectId=project_id, queryId=uuid4(), objectId=str(identity)))))
        return None

    per_job_ms, _ = timed(per_job)
    per_job_reads = reads[0] / len(job_ids)
    reads[0] = 0
    batch_ms, _ = timed(lambda: asyncio.run(canvas.wait_jobs(project_id, tuple(job_ids), 0, "all")))
    batch_reads = reads[0]
    projects.snapshot = snapshot
    return {"ticks": ticks, "jobs": len(job_ids),
            "perJobQueryMs": round(per_job_ms / len(job_ids), 3),
            "perJobSnapshotReads": per_job_reads,
            "batchedQueryMs": round(batch_ms, 3), "batchedSnapshotReads": batch_reads,
            "baselineTickMs": round(per_job_ms, 3), "batchedTickMs": round(batch_ms, 3),
            "baselineQueriesPerWait": len(job_ids) * ticks, "batchedQueriesPerWait": ticks}


def measure_reads(projects, project_id):
    from opendirector.cli import summarize
    full = projects.snapshot(project_id).model_dump(mode="json")
    full_bytes = len(json.dumps(full, ensure_ascii=False).encode())
    summary = summarize(full)
    summary_bytes = len(json.dumps(summary, ensure_ascii=False).encode())
    return {"fullBytes": full_bytes, "summaryBytes": summary_bytes,
            "ratio": round(summary_bytes / full_bytes, 3), "truncated": full_bytes > 65536}


def measure_discovery():
    from typer.testing import CliRunner
    from opendirector import cli
    runner = CliRunner()
    per_command = 0
    kinds = sorted(cli.COMMANDS)
    for kind in kinds:
        namespace, action = kind.split(".", 1)
        result = runner.invoke(cli.app, [cli.kebab(namespace), cli.kebab(action), "--help"])
        per_command += len(result.output.encode())
    root = len(runner.invoke(cli.app, ["--help"]).output.encode())
    digest = len(runner.invoke(cli.app, ["capabilities", "--compact"]).output.encode())
    verbose = len(runner.invoke(cli.app, ["capabilities"]).output.encode())
    return {"commands": len(kinds), "rootHelpBytes": root, "perCommandHelpBytes": per_command,
            "naiveDiscoveryBytes": root + per_command, "capabilitiesBytes": digest,
            "capabilitiesVerboseBytes": verbose}


def run_summary(options):
    if SOURCE != HERE:
        raise SystemExit("The summary scenario measures this checkout only; use --scenario for --source.")
    sys.path.insert(0, str(HERE / "scripts"))
    from bench_creation_projects import add_saves, create_project
    root = Path(tempfile.mkdtemp(prefix="bench-agent-polling-"))
    result = {"jobs": options.jobs, "ticks": options.ticks}
    try:
        projects = CreationProjects(LocalProjects(root))
        project_id, session = create_project(projects, "polling", options.nodes)
        add_saves(projects, project_id, session, options.commits, options.nodes)
        canvas = CreationCanvas(projects)
        job_ids = seed_jobs(projects, project_id, session, options.jobs)
        result["polling"] = measure_polling(projects, canvas, project_id, job_ids, options.ticks)
        result["projectRead"] = measure_reads(projects, project_id)
        result["discovery"] = measure_discovery()
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print(json.dumps(result, ensure_ascii=False, indent=2) if not options.json else json.dumps(result, ensure_ascii=False))



CENTER = {"nodes": 200, "commits": 600, "jobs": 14, "finished": 0, "projects": 1, "verifyBytes": False}
MATRIX = [dict(CENTER)] + [dict(CENTER, **change) for change in (
    {"nodes": 50}, {"nodes": 1000}, {"commits": 1}, {"commits": 2000}, {"jobs": 1}, {"jobs": 50},
    {"finished": 200}, {"projects": 20}, {"projects": 100}, {"verifyBytes": True})]


def fixture_key(config, spare):
    data = {key: config[key] for key in ("nodes", "commits", "jobs", "finished", "projects")}
    data.update(format=FIXTURE_FORMAT, spare=spare)
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


class Renewal:
    """Keep the fixture's edit lease alive while seeding; never inside a measurement."""

    def __init__(self, projects, project_id, session):
        self.projects, self.project_id, self.session = projects, project_id, session
        self.interval = getattr(projects.local, "LEASE_SECONDS", 60) * 0.5
        self.last = time.monotonic()

    def __call__(self):
        if time.monotonic() - self.last >= self.interval:
            self.projects.heartbeat(self.session, self.project_id)
            self.last = time.monotonic()


def build_fixture(root, config, spare):
    """One project with ``nodes`` items, ``commits`` saves and seeded jobs.

    Items are added in one commit: the per-node path of bench_creation_projects
    is quadratic and takes over ten minutes at 1,000 nodes. ``commits`` full
    snapshot saves follow, the same shape as an autosaving canvas.
    """
    projects = CreationProjects(LocalProjects(root))
    project_id = uuid4()
    projects.execute(command("project.create", project_id, {"name": "polling"}))
    session = str(uuid4())
    projects.open(project_id, session)
    for name, text in (("notes.md", "hello"), ("result.md", "generated text")):
        projects.execute(command("asset.writeText", project_id, {"name": name, "text": text}), session=session)
    assets = {asset.name: asset for asset in projects.snapshot(project_id).assets}
    notes, output = assets["notes.md"], assets["result.md"]
    projects.execute(command("canvas.show", project_id, {"item": {
        "id": str(uuid4()), "projectId": str(project_id), "kind": "text", "title": "node 0",
        "position": {"x": 0, "y": 0},
        "binding": {"role": "material", "objectRef": asset_ref(notes).model_dump(mode="json")}}}), session=session)
    template = projects.snapshot(project_id).canvasItems[0].model_dump(mode="json")

    image_model, text_model = uuid4(), uuid4()
    image_spec = ImageGenerationSpec(id=uuid4(), projectId=project_id, kind="image", purpose="generation",
                                     modelConfigId=image_model, prompt="A mountain")
    image_inputs = InputSnapshot(spec=image_spec, model=ModelSnapshot(
        modelConfigId=image_model, kind="image", modelId="demo", url="https://model.test/v1",
        protocol="openai", connectionType="api"))
    text_spec = TextGenerationSpec(id=uuid4(), projectId=project_id, kind="text", purpose="generation",
                                   modelConfigId=text_model, prompt="Write a line")
    text_inputs = InputSnapshot(spec=text_spec, model=ModelSnapshot(
        modelConfigId=text_model, kind="agent", modelId="demo", url="https://model.test/v1",
        protocol="openai", connectionType="api"))

    def image_job(status="queued"):
        return Job(id=uuid4(), projectId=project_id, inputSnapshot=image_inputs,
                   inputFingerprint=image_inputs.fingerprint(), execution=dict(kind="image", size="2K"), status=status)
    waiting = [image_job() for _ in range(config["jobs"])]
    spares = [image_job() for _ in range(spare)]
    finished = [image_job("cancelled") for _ in range(config["finished"])]
    probe = image_job("cancelled")
    succeeded = Job(id=uuid4(), projectId=project_id, inputSnapshot=text_inputs,
                    inputFingerprint=text_inputs.fingerprint(), execution=dict(kind="text"),
                    status="succeeded", phase="complete", recovery="done", asset=asset_ref(output), adopted=True)
    result = ResultVersion(id=uuid4(), projectId=project_id, specId=text_spec.id, jobId=succeeded.id,
                           asset=succeeded.asset, inputFingerprint=succeeded.inputFingerprint)
    generated_item = dict(template, id=str(uuid4()), title="generated", position={"x": 0, "y": 600},
                          binding={"role": "generation", "objectRef": {"id": str(text_spec.id)}})

    def transform(before):
        data = before.model_dump(mode="json")
        data["canvasItems"] = [template] + [dict(template, id=str(uuid4()), title=f"node {index}",
            position={"x": index * 360, "y": 0}) for index in range(1, config["nodes"])] + [generated_item]
        data["generationSpecs"] = [image_spec.model_dump(mode="json"),
            text_spec.model_copy(update={"currentResultId": result.id}).model_dump(mode="json")]
        data["jobs"] = [job.model_dump(mode="json") for job in [*waiting, *spares, *finished, probe, succeeded]]
        data["results"] = [result.model_dump(mode="json")]
        return ProjectSnapshot.model_validate(data)
    projects.commit(command("generationSpec.create", project_id, {"spec": image_spec}), transform, session=session)

    snapshot = projects.snapshot(project_id)
    movable = [item for item in snapshot.canvasItems if item.binding.role == "material"]
    revisions = {item.id: item.revision for item in movable}
    renew = Renewal(projects, project_id, session)
    for index in range(config["commits"]):
        renew()
        item = movable[index % len(movable)]
        projects.execute(command("canvas.move", project_id,
            {"items": [{"itemId": str(item.id), "position": {"x": index + 1, "y": index}}]},
            [{"objectType": "canvas_item", "id": str(item.id), "revision": revisions[item.id]}]), session=session)
        revisions[item.id] += 1
    for index in range(config["projects"] - 1):
        projects.execute(command("project.create", uuid4(), {"name": f"other {index:03d}"}))
    projects.local.release(session)
    return {"projectId": str(project_id), "waiting": [str(job.id) for job in waiting],
            "spares": [str(job.id) for job in spares], "probe": str(probe.id), "succeeded": str(succeeded.id),
            "movable": [str(item.id) for item in movable[:20]],
            "snapshotBytes": len(projects.snapshot(project_id).model_dump_json())}


def fixture(directory, config, spare=0):
    """Idle and settled windows use projects without spare jobs; visibility
    samples need one unfinished job each, so they get their own fixture."""
    target = Path(directory) / fixture_key(config, spare)
    meta_file = target / "fixture.json"
    if meta_file.is_file():
        return target, json.loads(meta_file.read_text())
    staging = Path(tempfile.mkdtemp(prefix=".building-", dir=directory))
    started = time.perf_counter()
    meta = build_fixture(staging / "repository", config, spare)
    meta["config"] = {key: config[key] for key in ("nodes", "commits", "jobs", "finished", "projects")}
    meta["config"]["spareJobs"] = spare
    meta["buildSeconds"] = round(time.perf_counter() - started, 1)
    (staging / "fixture.json").write_text(json.dumps(meta))
    staging.rename(target)
    return target, meta


@contextmanager
def working_copy(fixture_dir):
    """A private copy per run; APFS clones make large fixtures cheap on macOS."""
    root = Path(tempfile.mkdtemp(prefix="bench-agent-run-"))
    target = root / "repository"
    try:
        if sys.platform == "darwin":
            subprocess.run(["cp", "-cR", str(Path(fixture_dir) / "repository"), str(target)], check=True)
        else:
            shutil.copytree(Path(fixture_dir) / "repository", target, symlinks=True)
        yield target
    finally:
        shutil.rmtree(root, ignore_errors=True)



class Probe:
    def __init__(self, projects, canvas=None):
        self.projects = projects
        self.excluded = set()
        self.reset()
        gc.callbacks[:] = [cb for cb in gc.callbacks if getattr(cb, "__self__", None).__class__ is not Probe]
        gc.callbacks.append(self._gc)
        self.originals = {}
        for name in ("snapshot", "head", "snapshot_if_changed"):
            original = getattr(projects, name, None)
            if original is not None:
                self.originals[name] = original
                setattr(projects, name, self._timed(name, original))
        transaction = projects.local.transaction
        probe = self

        @contextmanager
        def held():
            with transaction() as db:
                start = time.perf_counter()
                try:
                    yield db
                finally:
                    if threading.get_ident() not in probe.excluded:
                        probe.lock.append(time.perf_counter() - start)
        projects.local.transaction = held
        if canvas is not None:
            canvas.job_states = self._timed("job_states", canvas.job_states)

    def reset(self):
        self.calls = {"snapshot": [], "head": [], "job_states": [], "snapshot_if_changed": []}
        self.copies = 0
        self.lock = []
        self.gc = []

    def _gc(self, phase, info):
        if info.get("generation") != 2:
            return
        if phase == "start":
            self._gc_started = time.perf_counter()
        elif getattr(self, "_gc_started", None) is not None:
            self.gc.append(time.perf_counter() - self._gc_started)
            self._gc_started = None

    def _timed(self, name, function):
        def wrapper(*args, **kwargs):
            start = time.perf_counter()
            value = None
            try:
                value = function(*args, **kwargs)
                return value
            finally:
                if threading.get_ident() not in self.excluded:
                    self.calls[name].append(time.perf_counter() - start)
                    if name == "snapshot_if_changed" and isinstance(value, tuple) and value[1] is not None:
                        self.copies += 1
        return wrapper

    def metrics(self):
        def ms(values):
            return round(sum(values) * 1000, 3)
        gated = self.calls["snapshot_if_changed"]
        return {"snapshotReads": len(self.calls["snapshot"]) + self.copies,
                "snapshotMs": ms(self.calls["snapshot"]),
                "gatedReads": len(gated), "gatedMs": ms(gated),
                "headReads": len(self.calls["head"]), "headMs": ms(self.calls["head"]),
                "jobStatesReads": len(self.calls["job_states"]), "jobStatesMs": ms(self.calls["job_states"]),
                "jobStatesEachMs": [round(value * 1000, 3) for value in self.calls["job_states"]],
                "lockHolds": len(self.lock), "lockHoldMs": ms(self.lock),
                "gcFullCollections": len(self.gc), "gcFullMs": ms(self.gc)}


def open_store(root, verify_bytes):
    projects = CreationProjects(LocalProjects(root))
    if verify_bytes:
        projects._verify_record_bytes = True
    return projects


def warm_writes(projects, project_id):
    """Validate the commit chain before a writer is timed.

    The first commit in a process replays the whole history (seconds at 600
    commits), and opening a project starts that replay on a background thread.
    Neither belongs to the cost of a wait, so both finish before sampling.
    """
    awaiting = getattr(projects, "_await_current_warm", None)
    if awaiting is not None:
        awaiting(project_id)
    projects.history(project_id)
    gc.collect()


def settle(projects, project_id, job_id, status):
    """Commit a terminal state through the same boundary as a generation checkpoint."""
    before = projects.snapshot(project_id)
    job = next(item for item in before.jobs if str(item.id) == str(job_id))
    changes = {"status": status, "phase": "complete" if status != "interrupted" else job.phase}
    if status == "failed":
        changes["errorDetails"] = GenerationFailure(category="provider", stage="poll", message="bench failure",
                                                    suggestion="bench only").model_dump(mode="json")
        changes["recovery"] = "retry"
    if status == "interrupted":
        changes["recovery"] = "review"
    updated = Job.model_validate({**job.model_dump(), **changes, "revision": job.revision + 1})
    checkpoint = parse_command(dict(commandId=uuid4(), projectId=project_id, type="job.checkpoint",
        expectedVersions=[{"objectType": "job", "id": str(job.id), "revision": job.revision}],
        payload=dict(job=updated)))

    def apply(current):
        return current.model_copy(update={"jobs": tuple(updated if item.id == job.id else item for item in current.jobs)})
    receipt = projects.commit(checkpoint, apply, source="background")
    if receipt.status == "rejected":
        raise RuntimeError(f"settle rejected: {receipt.issues}")


def source_identity():
    def git(*args):
        try:
            return subprocess.run(["git", "-C", str(SOURCE), *args], capture_output=True, text=True,
                                  check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    import opendirector
    module = Path(opendirector.__file__).resolve()
    if SOURCE not in module.parents:
        raise SystemExit(f"opendirector was imported from {module}, not from --source {SOURCE}")
    status = git("status", "--porcelain", "--", "packages", "apps")
    return {"sourcePath": str(SOURCE), "sourceSha": git("rev-parse", "HEAD"), "sourceDirty": bool(status),
            "os": platform.platform(), "python": platform.python_version(), "cpu": platform.machine()}


class Output:
    def __init__(self, path, meta):
        self.path = Path(path) if path else None
        self.meta = meta

    def write(self, record):
        line = json.dumps({**record, "meta": self.meta}, ensure_ascii=False)
        if self.path:
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line + "\n")
        else:
            print(line)



def window(projects, canvas, probe, project_id, ids, seconds):
    probe.reset()
    cpu, start = time.process_time(), time.perf_counter()
    state = asyncio.run(canvas.wait_jobs(UUID(project_id), tuple(UUID(i) for i in ids), seconds, "all"))
    return state, {"wallMs": round((time.perf_counter() - start) * 1000, 3),
                   "cpuMs": round((time.process_time() - cpu) * 1000, 3), **probe.metrics()}


def run_wait_cold_child(options):
    """One idle window in a fresh process: empty caches, warm OS page cache."""
    meta = json.loads(options.child_meta)
    projects = open_store(Path(options.work_dir), options.verify_bytes)
    canvas = CreationCanvas(projects)
    probe = Probe(projects, canvas)
    _, metrics = window(projects, canvas, probe, meta["projectId"], meta["waiting"], options.window)
    print(json.dumps(metrics))


def run_settle_child(options):
    """Another process settles a job; prints the wall clock after the commit returns."""
    configure_runtime()
    projects = CreationProjects(LocalProjects(Path(options.work_dir)))
    warm_writes(projects, UUID(options.project))
    print("ready", flush=True)
    time.sleep(options.delay)
    begin = time.perf_counter()
    settle(projects, UUID(options.project), options.job, options.status)
    print(json.dumps({"committedAt": time.time(), "commitMs": round((time.perf_counter() - begin) * 1000, 3)}), flush=True)


def run_wait(options, out):
    configs = MATRIX if options.matrix else [dict(CENTER, **{key: value for key, value in (
        ("nodes", options.nodes), ("commits", options.commits), ("jobs", options.jobs),
        ("finished", options.finished), ("projects", options.projects)) if value is not None},
        verifyBytes=options.verify_bytes)]
    rng = random.Random(options.seed)
    for index, config in enumerate(configs):
        directory, meta = fixture(options.fixture_dir, config)
        label = {**meta["config"], "verifyBytes": config["verifyBytes"]}
        label["snapshotBytes"] = meta["snapshotBytes"]
        print(f"[{index + 1}/{len(configs)}] {label} (fixture built in {meta['buildSeconds']} s)", file=sys.stderr)
        center = options.matrix is False or config == CENTER
        parts = set(options.parts.split(","))
        with working_copy(directory) as root:
            for sample in range(options.cold if "idle" in parts else 0):
                child = subprocess.run([sys.executable, __file__, "--source", str(SOURCE), "--scenario", "_wait-cold",
                    "--work-dir", str(root), "--child-meta", json.dumps(meta), "--window", str(options.window)]
                    + (["--verify-bytes"] if config["verifyBytes"] else []), capture_output=True, text=True)
                if child.returncode:
                    out.write({"scenario": "wait.idle", "phase": "cold", "config": label, "sample": sample,
                               "error": child.stderr[-2000:]})
                    continue
                out.write({"scenario": "wait.idle", "phase": "cold", "config": label, "sample": sample,
                           "windowSeconds": options.window, **json.loads(child.stdout.strip().splitlines()[-1])})
            projects = open_store(root, config["verifyBytes"])
            canvas = CreationCanvas(projects)
            probe = Probe(projects, canvas)
            window(projects, canvas, probe, meta["projectId"], meta["waiting"], 0)
            for sample in range(options.warm if "idle" in parts else 0):
                _, metrics = window(projects, canvas, probe, meta["projectId"], meta["waiting"], options.window)
                out.write({"scenario": "wait.idle", "phase": "warm", "config": label, "sample": sample,
                           "windowSeconds": options.window, **metrics})
            for sample in range(options.warm * 3 if "settled" in parts else 0):
                _, metrics = window(projects, canvas, probe, meta["projectId"], [meta["probe"]], 0)
                out.write({"scenario": "wait.settled", "phase": "warm", "config": label, "sample": sample, **metrics})
            if center and "busy" in parts:
                run_busy(options, out, projects, canvas, probe, meta, label)
        if not center or "visibility" not in parts:
            continue
        spare = options.visibility + options.cross_process
        directory, meta = fixture(options.fixture_dir, config, spare)
        label = {**meta["config"], "verifyBytes": config["verifyBytes"], "snapshotBytes": meta["snapshotBytes"]}
        with working_copy(directory) as root:
            projects = open_store(root, config["verifyBytes"])
            canvas = CreationCanvas(projects)
            probe = Probe(projects, canvas)
            run_visibility(options, out, projects, canvas, probe, meta, label, rng, root)


def run_busy(options, out, projects, canvas, probe, meta, label):
    """S2: unrelated saves at a fixed rate move the head during the window."""
    session = str(uuid4())
    project_id = UUID(meta["projectId"])
    projects.open(project_id, session)
    warm_writes(projects, project_id)
    for sample in range(options.busy):
        revisions = {item.id: item.revision for item in projects.snapshot(project_id).canvasItems}
        stop, latencies, cpu = threading.Event(), [], [0.0]

        def writer():
            probe.excluded.add(threading.get_ident())
            try:
                write()
            finally:
                probe.excluded.discard(threading.get_ident())

        def write():
            started = time.thread_time()
            index = 0
            while not stop.is_set():
                item = UUID(meta["movable"][index % len(meta["movable"])])
                begin = time.perf_counter()
                projects.execute(command("canvas.move", project_id,
                    {"items": [{"itemId": str(item), "position": {"x": index, "y": sample}}]},
                    [{"objectType": "canvas_item", "id": str(item), "revision": revisions[item]}]), session=session)
                latencies.append((time.perf_counter() - begin) * 1000)
                revisions[item] += 1
                index += 1
                stop.wait(1 / options.write_rate)
            cpu[0] = (time.thread_time() - started) * 1000
        thread = threading.Thread(target=writer)
        thread.start()
        _, metrics = window(projects, canvas, probe, meta["projectId"], meta["waiting"], options.window)
        stop.set()
        thread.join()
        out.write({"scenario": "wait.busy", "phase": "warm", "config": label, "sample": sample,
                   "windowSeconds": options.window, "writeRate": options.write_rate, **metrics,
                   "writerCpuMs": round(cpu[0], 3), "waitCpuMs": round(metrics["cpuMs"] - cpu[0], 3),
                   "writes": len(latencies), "writeMs": [round(value, 3) for value in latencies]})
    projects.local.release(session)


def run_visibility(options, out, projects, canvas, probe, meta, label, rng, root):
    """S3 in process and S4 from another process: a job settles mid-window."""
    spares = list(meta["spares"])
    project_id = meta["projectId"]
    warm_writes(projects, UUID(project_id))

    def check(state, job_id, status):
        fresh = canvas.job_states(UUID(project_id), (UUID(job_id),))
        returned = state["jobs"][0] if state["jobs"] else None
        return {"status": returned and returned["status"], "expected": status,
                "missed": not state["terminal"], "matchesFreshRead": state == fresh}

    for sample in range(options.visibility):
        job_id, status = spares.pop(), TERMINAL[sample % len(TERMINAL)]
        delay = rng.uniform(0.3, min(2.5, options.window / 2))
        done = {}

        def writer():
            probe.excluded.add(threading.get_ident())
            try:
                time.sleep(delay)
                begin = time.perf_counter()
                settle(projects, UUID(project_id), job_id, status)
                done["at"] = time.perf_counter()
                done["commitMs"] = round((done["at"] - begin) * 1000, 3)
            finally:
                probe.excluded.discard(threading.get_ident())
        thread = threading.Thread(target=writer)
        thread.start()
        state, metrics = window(projects, canvas, probe, project_id, [job_id], options.window)
        returned = time.perf_counter()
        thread.join()
        out.write({"scenario": "wait.settle", "phase": "warm", "config": label, "sample": sample,
                   "windowSeconds": options.window, "delaySeconds": round(delay, 3),
                   "detectMs": round((returned - done["at"]) * 1000, 3), "commitMs": done["commitMs"],
                   **metrics, **check(state, job_id, status)})

    for sample in range(options.cross_process):
        job_id, status = spares.pop(), TERMINAL[sample % len(TERMINAL)]
        delay = rng.uniform(0.3, min(2.5, options.window / 2))
        child = subprocess.Popen([sys.executable, __file__, "--source", str(SOURCE), "--scenario", "_settle",
            "--work-dir", str(root), "--project", project_id, "--job", job_id, "--status", status,
            "--delay", str(delay)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if child.stdout.readline().strip() != "ready":
            child.wait()
            out.write({"scenario": "wait.crossProcess", "config": label, "sample": sample, "error": child.stderr.read()[-2000:]})
            continue
        state, metrics = window(projects, canvas, probe, project_id, [job_id], options.window)
        returned = time.time()
        line, error = child.communicate()
        report = json.loads(line.strip().splitlines()[-1]) if child.returncode == 0 else {}
        committed = report.get("committedAt")
        out.write({"scenario": "wait.crossProcess", "phase": "warm", "config": label, "sample": sample,
                   "windowSeconds": options.window, "delaySeconds": round(delay, 3),
                   "detectMs": round((returned - committed) * 1000, 3) if committed else None,
                   "commitMs": report.get("commitMs"),
                   **({"error": error[-2000:]} if committed is None else {}), **metrics, **check(state, job_id, status)})



def run_contention(options, out):
    """Latency of lease renewal, browser heartbeat, change polling, a save and a
    browser snapshot read while K waits share the catalog lock."""
    from filelock import Timeout
    for nodes in options.contention_nodes:
        config = dict(CENTER, nodes=nodes)
        directory, meta = fixture(options.fixture_dir, config)
        label = {**meta["config"], "verifyBytes": False, "snapshotBytes": meta["snapshotBytes"]}
        project_id = UUID(meta["projectId"])
        with working_copy(directory) as root:
            projects = open_store(root, False)
            canvas = CreationCanvas(projects)
            probe = Probe(projects, canvas)
            session, agent_session = str(uuid4()), str(uuid4())
            projects.open(project_id, session)
            warm_writes(projects, project_id)
            with projects.local.transaction() as db:
                project_dir, _ = projects._find(db, project_id)
                projects.local.start_agent_session(db, project_id, project_dir, agent_session)
            current = probe.originals["snapshot"](project_id)
            revisions = {item.id: item.revision for item in current.canvasItems}
            cursor = [current.eventCursor]
            moves = [0]

            def move():
                item = UUID(meta["movable"][moves[0] % len(meta["movable"])])
                projects.execute(command("canvas.move", project_id,
                    {"items": [{"itemId": str(item), "position": {"x": moves[0], "y": 1}}]},
                    [{"objectType": "canvas_item", "id": str(item), "revision": revisions[item]}]), session=session)
                revisions[item] += 1
                moves[0] += 1

            def changes():
                value = projects.changes(project_id, after=cursor[0])
                cursor[0] = value["nextCursor"]

            operations = {
                "renewAgentSession": lambda: projects.renew_agent_turn_lease(project_id, agent_session, project_dir),
                "browserHeartbeat": lambda: projects.heartbeat(session, project_id),
                "changes": changes,
                "save": move,
                "browserSnapshot": lambda: probe.originals["snapshot"](project_id),
            }
            if not options.contention_saves:
                operations.pop("save")
            for waiters in options.contention_waiters:
                for sample in range(options.contention_samples):
                    latencies = {name: [] for name in operations}
                    timeouts, stop = [0], threading.Event()

                    def operate():
                        probe.excluded.add(threading.get_ident())
                        try:
                            while not stop.is_set():
                                for name, operation in operations.items():
                                    begin = time.perf_counter()
                                    try:
                                        operation()
                                    except Timeout:
                                        timeouts[0] += 1
                                        continue
                                    latencies[name].append(round((time.perf_counter() - begin) * 1000, 3))
                                stop.wait(0.1)
                        finally:
                            probe.excluded.discard(threading.get_ident())

                    async def waits():
                        if not waiters:
                            return await asyncio.sleep(options.window)
                        return await asyncio.gather(*(canvas.wait_jobs(
                            project_id, tuple(UUID(i) for i in meta["waiting"]), options.window, "all")
                            for _ in range(waiters)))
                    thread = threading.Thread(target=operate)
                    burner = (subprocess.Popen([sys.executable, "-c", "while True: pass"])
                              if options.contention_burner else None)
                    probe.reset()
                    cpu = time.process_time()
                    thread.start()
                    asyncio.run(waits())
                    stop.set()
                    thread.join()
                    if burner is not None:
                        burner.kill()
                        burner.wait()
                    metrics = probe.metrics()
                    out.write({"scenario": "contention", "phase": "warm",
                               "config": {**label, "waiters": waiters, "saves": options.contention_saves,
                                          "burner": options.contention_burner},
                               "sample": sample,
                               "windowSeconds": options.window, "timeouts": timeouts[0],
                               "processCpuMs": round((time.process_time() - cpu) * 1000, 3),
                               "waitLockHoldMs": metrics["lockHoldMs"], "waitSnapshotReads": metrics["snapshotReads"],
                               "gcFullMs": metrics["gcFullMs"], **{f"{name}Ms": values for name, values in latencies.items()}})
            projects.local.release_agent_session(agent_session)
            projects.local.release(session)



def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def run_show(options, out):
    from fastapi.testclient import TestClient
    from opendirector import cli
    from opendirector.agent.gateway import ToolGateway
    from opendirector.agent.context import RunContext
    from opendirector.agent.tools import AgentTools
    from opendirector.infrastructure.model_configs import ModelConfigs
    from opendirector_api.main import create_app

    for nodes in options.show_nodes:
        config = dict(CENTER, nodes=nodes)
        directory, meta = fixture(options.fixture_dir, config)
        label = {**meta["config"], "verifyBytes": False, "snapshotBytes": meta["snapshotBytes"]}
        project_id = UUID(meta["projectId"])
        with working_copy(directory) as root:
            projects = CreationProjects(LocalProjects(root))
            probe = Probe(projects)
            business = AgentTools(projects, None, ModelConfigs(root))
            gateway = ToolGateway(business, RunContext(runtime="codex", project_id=project_id, turn_id=uuid4(),
                session=str(uuid4()), directory=root, config=None, messages=[], selected_skills=[]))
            loop = asyncio.new_event_loop()
            os.environ["OPENDIRECTOR_AGENT_SOCKET"] = "/bench-only.sock"
            client = cli.Client(project_id, "http://bench.invalid", None, None)
            calls = []

            def call(name, arguments, *, identity=None):
                result = loop.run_until_complete(gateway.call(str(identity or uuid4()), name, arguments))
                encoded = json.dumps(result.value, ensure_ascii=False)
                calls.append({"name": name, "type": arguments.get("type"), "bytes": len(encoded.encode())})
                if result.error:
                    raise ProjectError(result.error, code=result.value.get("code"))
                return json.loads(encoded)
            client.call = call

            def agent_show(lock_seconds=0.0):
                calls.clear()
                probe.reset()
                if lock_seconds:
                    loop.run_until_complete(gateway.execution_lock.acquire())
                    loop.call_later(lock_seconds, gateway.execution_lock.release)
                start = time.perf_counter()
                value = client.query("job.get", objectId=meta["succeeded"])
                return value, (time.perf_counter() - start) * 1000

            agent_show()
            for phase, lock in (("warm", 0.0), ("writeLockHeld", options.lock_seconds)):
                for sample in range(options.show_samples if not lock else max(3, options.show_samples // 5)):
                    value, elapsed = agent_show(lock)
                    metrics = probe.metrics()
                    out.write({"scenario": "show.agent", "phase": phase, "config": label, "sample": sample,
                               "lockSeconds": lock, "wallMs": round(elapsed, 3), "calls": list(calls),
                               "callCount": len(calls), "responseBytes": sum(item["bytes"] for item in calls),
                               "snapshotReads": metrics["snapshotReads"], "snapshotMs": metrics["snapshotMs"],
                               "hasDelivery": "delivery" in value, "outputDigest": canonical(value),
                               "deliveryDigest": canonical(value.get("delivery"))})
            del os.environ["OPENDIRECTOR_AGENT_SOCKET"]
            loop.close()

            requests = []

            def record(response):
                response.read()
                requests.append({"method": response.request.method, "path": response.request.url.path,
                                 "bytes": len(response.content)})
            with TestClient(create_app(LocalProjects(root))) as http:
                http.event_hooks = {"request": [], "response": [record]}
                client = cli.Client(project_id, "http://testserver", None, None)
                client.http.close()
                http.headers.update(client.http.headers)
                client.http = http
                client.query("job.get", objectId=meta["succeeded"])
                for sample in range(options.show_samples):
                    requests.clear()
                    start = time.perf_counter()
                    value = client.query("job.get", objectId=meta["succeeded"])
                    elapsed = (time.perf_counter() - start) * 1000
                    out.write({"scenario": "show.http", "phase": "warm", "config": label, "sample": sample,
                               "wallMs": round(elapsed, 3), "requests": list(requests),
                               "requestCount": len(requests), "responseBytes": sum(item["bytes"] for item in requests),
                               "hasDelivery": "delivery" in value, "outputDigest": canonical(value),
                               "deliveryDigest": canonical(value.get("delivery"))})



def run_events(options, out):
    from fastapi.testclient import TestClient
    from opendirector.infrastructure.model_configs import ModelConfigs
    from opendirector_api import agent
    from opendirector_api.main import create_app

    count = [0]

    async def stream(self, run):
        n = count[0]
        for index in range(n):
            identity = f"cli:{index:032x}"
            yield {"type": "tool", "id": identity, "name": "opendirector job wait", "status": "running"}
            if index % 10 == 0:
                yield {"type": "delta", "text": f"step {index}. "}
            yield {"type": "tool", "id": identity, "name": "opendirector job wait", "status": "complete",
                   "result": '{"status":"running"}'}
        yield {"type": "delta", "text": "done"}

    async def no_skills(*args):
        return []
    agent.AgentRuntimes.stream = stream
    agent.runtime_available = lambda _: True
    agent.skills = no_skills
    model = {"id": str(uuid4()), "modelId": "bench-model", "kind": "agent", "url": "http://models.test/v1",
             "connectionType": "api", "protocol": "openai", "authMode": "none", "apiKey": ""}
    ModelConfigs.resolve = lambda *args: dict(model)
    root = Path(tempfile.mkdtemp(prefix="bench-agent-events-"))
    try:
        with TestClient(create_app(LocalProjects(root)), headers={
                "X-OpenDirector-Request": "1", "X-OpenDirector-Session": str(uuid4())}) as client:
            pid = str(uuid4())
            base = f"/api/creation/projects/{pid}"
            client.post(base + "/commands", json={"type": "project.create", "projectId": pid,
                        "commandId": str(uuid4()), "payload": {"name": "events"}}).raise_for_status()
            client.post(base + "/open").raise_for_status()
            path = base + "/assistant"
            for calls in [0, *options.event_calls]:
                count[0] = calls
                for sample in range(options.event_samples + 1):
                    conversation = client.post(path + "/conversations", json={"id": str(uuid4())}).json()
                    cpu, start = time.process_time(), time.perf_counter()
                    response = client.post(path + "/turns", json={"id": str(uuid4()), "runtime": "default",
                        "conversationId": conversation["conversationId"], "text": "bench"})
                    elapsed = (time.perf_counter() - start) * 1000
                    response.raise_for_status()
                    frames = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                    saved = frames[-1]["conversation"]["messages"][-1]
                    if sample == 0:
                        continue
                    out.write({"scenario": "events.turn", "phase": "warm",
                               "config": {"toolCalls": calls, "events": calls * 2 + calls // 10 + 1},
                               "sample": sample - 1, "wallMs": round(elapsed, 3),
                               "cpuMs": round((time.process_time() - cpu) * 1000, 3),
                               "tools": len(saved["tools"]), "toolsDigest": canonical(saved["tools"])})
    finally:
        shutil.rmtree(root, ignore_errors=True)



def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


SUMMARY_METRICS = {
    "wait.idle": ("snapshotReads", "headReads", "cpuMs", "lockHoldMs"),
    "wait.settled": ("wallMs", "snapshotReads", "headReads"),
    "wait.busy": ("snapshotReads", "waitCpuMs", "lockHoldMs", "writeMs"),
    "wait.settle": ("detectMs", "commitMs", "snapshotReads"),
    "wait.crossProcess": ("detectMs", "commitMs", "snapshotReads"),
    "show.agent": ("wallMs", "callCount", "responseBytes", "snapshotReads"),
    "show.http": ("wallMs", "requestCount", "responseBytes"),
    "events.turn": ("wallMs", "cpuMs"),
    "contention": ("renewAgentSessionMs", "browserHeartbeatMs", "changesMs", "saveMs", "browserSnapshotMs",
                   "waitLockHoldMs", "waitSnapshotReads", "timeouts"),
}


def summarize(paths):
    groups = {}
    for side, path in enumerate(paths):
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            key = (record["scenario"], record.get("phase"), json.dumps(record.get("config"), sort_keys=True))
            groups.setdefault(key, [[] for _ in paths])[side].append(record)
    for (scenario, phase, config), sides in sorted(groups.items()):
        print(f"\n{scenario} [{phase}] {config}")
        for metric in SUMMARY_METRICS.get(scenario, ("wallMs",)):
            cells = []
            for records in sides:
                values = []
                for record in records:
                    value = record.get(metric)
                    if isinstance(value, list):
                        values.extend(value)
                    elif isinstance(value, (int, float)):
                        values.append(value)
                errors = sum(1 for record in records if "error" in record)
                if values:
                    cells.append(f"n={len(records)} P50={percentile(values, .5):g} P90={percentile(values, .9):g}"
                                 + (f" errors={errors}" if errors else ""))
                else:
                    cells.append(f"n={len(records)} -" + (f" errors={errors}" if errors else ""))
            print(f"  {metric:>14}: " + "  |  ".join(cells))
        for records in sides:
            checks = [record for record in records if "matchesFreshRead" in record]
            if checks:
                print(f"  {'correctness':>14}: missed={sum(r['missed'] for r in checks)} "
                      f"mismatched={sum(not r['matchesFreshRead'] for r in checks)} "
                      f"wrongStatus={sum(r['status'] != r['expected'] for r in checks)} of {len(checks)}")
            digests = {record.get("outputDigest") or record.get("toolsDigest") for record in records} - {None}
            if digests:
                print(f"  {'digests':>14}: {sorted(digests)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenario", choices=["summary", "wait", "contention", "show", "events", "_wait-cold", "_settle"],
                        default="summary")
    parser.add_argument("--source", default=str(HERE), help="Source tree to measure.")
    parser.add_argument("--out", help="Append JSON lines here; stdout when omitted.")
    parser.add_argument("--fixture-dir", default=str(Path(tempfile.gettempdir()) / "opendirector-bench-fixtures"))
    parser.add_argument("--summarize", nargs="+", metavar="JSONL")
    parser.add_argument("--jobs", type=int, default=None)
    parser.add_argument("--ticks", type=int, default=60)
    parser.add_argument("--nodes", type=int, default=None)
    parser.add_argument("--commits", type=int, default=None)
    parser.add_argument("--finished", type=int, default=None)
    parser.add_argument("--projects", type=int, default=None)
    parser.add_argument("--verify-bytes", action="store_true", help="Simulate the Windows head-file hash.")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--matrix", action="store_true", help="Center configuration plus one change per dimension.")
    parser.add_argument("--parts", default="idle,settled,busy,visibility",
                        help="Comma-separated wait cases to run: idle, settled, busy, visibility.")
    parser.add_argument("--window", type=float, default=5.0, help="Seconds per measured wait window.")
    parser.add_argument("--warm", type=int, default=10)
    parser.add_argument("--cold", type=int, default=5)
    parser.add_argument("--busy", type=int, default=5)
    parser.add_argument("--write-rate", type=float, default=2.0)
    parser.add_argument("--visibility", type=int, default=15)
    parser.add_argument("--cross-process", type=int, default=6)
    parser.add_argument("--seed", type=int, default=449)
    parser.add_argument("--show-nodes", type=int, nargs="+", default=[50, 200, 1000])
    parser.add_argument("--show-samples", type=int, default=30)
    parser.add_argument("--lock-seconds", type=float, default=2.0)
    parser.add_argument("--event-calls", type=int, nargs="+", default=[100, 1000, 2500, 5000])
    parser.add_argument("--event-samples", type=int, default=10)
    parser.add_argument("--contention-nodes", type=int, nargs="+", default=[200, 1000])
    parser.add_argument("--contention-waiters", type=int, nargs="+", default=[1, 5, 10])
    parser.add_argument("--contention-samples", type=int, default=3)
    parser.add_argument("--contention-saves", action=argparse.BooleanOptionalAction, default=True,
                        help="Include a save in every operation cycle (the head then moves almost every tick).")
    parser.add_argument("--contention-burner", action="store_true",
                        help="Control for CPU frequency: keep another process busy during each window.")
    parser.add_argument("--work-dir")
    parser.add_argument("--child-meta")
    parser.add_argument("--project")
    parser.add_argument("--job")
    parser.add_argument("--status")
    parser.add_argument("--delay", type=float, default=0.0)
    options = parser.parse_args()
    if options.summarize:
        summarize(options.summarize)
        return
    configure_runtime()
    if options.scenario == "_wait-cold":
        return run_wait_cold_child(options)
    if options.scenario == "_settle":
        return run_settle_child(options)
    if options.scenario == "summary":
        options.jobs, options.nodes, options.commits = options.jobs or 14, options.nodes or 200, options.commits or 600
        return run_summary(options)
    Path(options.fixture_dir).mkdir(parents=True, exist_ok=True)
    out = Output(options.out, source_identity())
    {"wait": run_wait, "contention": run_contention, "show": run_show,
     "events": run_events}[options.scenario](options, out)


if __name__ == "__main__":
    main()
