import assert from "node:assert/strict";
import test from "node:test";
import {
  creationJobs,
  creationJobPreview,
  applyCreationPreview,
  generationProjectionNeedsRefresh,
} from "../../../apps/web/src/backend/creationJobs.ts";
import { creationClient } from "../../../apps/web/src/backend/creationClient.ts";
import type { ProjectSnapshot } from "../../../apps/web/src/contracts/generated.ts";
import projectFixture from "../../fixtures/creation-project.json" with { type: "json" };
import { recoverGeneration } from "../../../apps/web/src/backend/generation.ts";
import { getActiveLocale, setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";
import {
  generationTaskActions,
  parseGenerationJob,
  reconcileGenerationJobs,
  type GenerationJob,
} from "../../../apps/web/src/features/canvas/generationHistory.ts";
import {
  JobFailureNotifications,
} from "../../../apps/web/src/features/canvas/workspace/jobFailureNotifications.ts";

test("generation projection refreshes on live revision changes at the same cursor", () => {
  assert.equal(generationProjectionNeedsRefresh(5, 5, "zh-CN", "zh-CN", 2, 2), false);
  assert.equal(generationProjectionNeedsRefresh(5, 5, "zh-CN", "zh-CN", 3, 2), true);
  assert.equal(generationProjectionNeedsRefresh(5, 5, "en-US", "zh-CN", 2, 2), true);
  assert.equal(generationProjectionNeedsRefresh(5, 4, "zh-CN", "zh-CN", 2, 2), true);
});

// Creation Jobs
{
  function fixture() {
    const snapshot = structuredClone(projectFixture) as ProjectSnapshot;

    const active = {
      ...structuredClone(snapshot.jobs[0]!),
      id: crypto.randomUUID(),
      status: "running" as const,
      phase: "prepare" as const,
    };
    return {
      snapshot: {
        ...snapshot,
        project: { ...snapshot.project, id: crypto.randomUUID() },
        jobs: [...snapshot.jobs, active],
      },
      active,
    };
  }

  test("history distinguishes the recorded Harness execution model from its selection", () => {
    const { snapshot, active } = fixture();
    const job = {
      ...active,
      inputSnapshot: {
        ...active.inputSnapshot,
        model: {
          ...active.inputSnapshot.model,
          connectionType: "harness" as const,
          modelId: "codex-agent",
          harnessModelId: "selected-a",
          harnessModelExplicit: true,
        },
      },
    };
    const rows = creationJobs({ ...snapshot, jobs: [job, { ...job, id: "finished", harnessExecutionModelId: "reported-b" }] });
    assert.match(rows[0]!.generationSource!.label, /Codex/);
    assert.equal(rows[0]!.generationSource!.executionModel, "reported-b");
    assert.equal(rows[1]!.generationSource!.executionModel, undefined);
    assert.equal(rows[1]!.generationSource!.selectedModel, "selected-a");
    assert.equal(creationJobs(snapshot)[0]!.generationSource!.label, active.inputSnapshot.model.modelId);
  });

  test("the Chinese canvas notification keeps Harness recovery instructions", () => {
    const { snapshot, active } = fixture();
    const model = { ...active.inputSnapshot.model, protocol: "harness_cli" as const };
    for (const [category, providerCode, expected] of [
      ["submission_unknown", "harness_connection_lost", /先核对/],
      ["submission_unknown", "harness_timeout", /先核对/],
      ["protocol", "harness_text_invalid", /检查原结果/],
    ] as const) {
      const job = {
        ...active, status: "failed" as const, inputSnapshot: { ...active.inputSnapshot, model },
        errorDetails: { category, providerCode, stage: "submit" as const, message: "生成失败。", suggestion: "" },
      };
      const [row] = creationJobs({ ...snapshot, jobs: [job] });
      assert.match(row!.failure!, expected);
    }
  });

  test("catalogue timeouts say the generation was not sent in both locales", () => {
    const { snapshot, active } = fixture();
    const job = {
      ...active, status: "failed" as const,
      errorDetails: {
        category: "temporary" as const, stage: "submit" as const, providerCode: "harness_catalog_timeout",
        message: "读取 Harness 模型列表超时。未提交生成请求，请稍后重试。", suggestion: "可以保留当前能力验证。",
      },
    };
    const previous = getActiveLocale();
    try {
      for (const [locale, expected] of [["en-US", /No generation request was sent\. Try again shortly/],
        ["zh-CN", /未提交生成请求，请稍后重试/]] as const) {
        setActiveLocale(locale);
        const [row] = creationJobs({ ...snapshot, jobs: [job] });
        assert.match(row!.message!, expected);
        assert.match(row!.failure!, expected);
      }
    } finally {
      setActiveLocale(previous);
    }
  });

  test("Creation Jobs — fixture / creationJobs", async () => {
    // the history projection retains the execution revision used by confirmed recovery
    {
      const { snapshot, active } = fixture();
      const job = { ...active, status: "failed" as const, revision: 17 };
      const projected = creationJobs({ ...snapshot, jobs: [job] })[0]!;
      assert.equal(projected.revision, 17);
      assert.equal(projected.status, "failed");
    }
    // a slow old preview cannot delay preparation or cancellation metadata
    {
      const { snapshot, active } = fixture();
      const asset = snapshot.assets.find(
        (a) => a.id === snapshot.results[0]!.asset.assetId,
      )!;
      let release!: (src: string) => void;
      creationClient(snapshot.project.id).mediaUrl = () =>
        new Promise((resolve) => {
          release = resolve;
        });
      const pending = creationJobPreview(snapshot.project.id, asset);
      let rows = creationJobs(snapshot);
      assert.equal(
        rows.find((j) => j.id === active.id)!.activityPhase,
        "preparing",
      );
      rows = creationJobs(
        { ...snapshot, jobs: [snapshot.jobs[0]!, { ...active, phase: "submit" }] },
        rows,
      );
      assert.equal(
        rows.find((j) => j.id === active.id)!.activityPhase,
        "submitting",
      );
      rows = creationJobs(
        {
          ...snapshot,
          jobs: [snapshot.jobs[0]!, { ...active, status: "cancelled" }],
        },
        rows,
      );
      assert.equal(rows.find((j) => j.id === active.id)!.status, "cancelled");
      assert.equal(rows.find((j) => j.id === active.id)!.activityPhase, undefined);
      const [running] = creationJobs({
        ...snapshot,
        jobs: [{
          ...active,
          phase: "poll",
          liveStage: "running",
          liveConfirmedAt: 1234,
        }],
      });
      assert.equal(running!.activityPhase, "generating");
      assert.equal(running!.liveStage, "running");
      assert.equal(running!.liveConfirmedAt, 1234);
      const [queued] = creationJobs({
        ...snapshot,
        jobs: [{
          ...active,
          phase: "poll",
          liveStage: "queued",
          liveConfirmedAt: 5678,
        }],
      });
      assert.equal(queued!.activityPhase, "queued");
      assert.equal(queued!.liveStage, "queued");
      assert.equal(queued!.liveConfirmedAt, 5678);
      release("blob:history");
      const preview = await pending;
      const historical = rows.find((j) => j.id !== active.id)!;
      const changed = {
        ...historical,
        message: "结果已保留为候选",
        serviceTask: { cancelRequested: true },
      };
      const hydrated = applyCreationPreview(changed, preview);
      assert.equal(hydrated.message, changed.message);
      assert.equal(hydrated.serviceTask?.cancelRequested, true);
      assert.equal(hydrated.outputs?.[0]?.kind, "image");
      assert.equal(
        hydrated.outputs?.[0] && "src" in hydrated.outputs[0]
          ? hydrated.outputs[0].src
          : undefined,
        "blob:history",
      );
      assert.equal(
        applyCreationPreview(
          { ...changed, preview: { assetId: "replacement", state: "pending" } },
          preview,
        ).outputs,
        undefined,
      );
    }
    // a missing preview preserves the successful execution and available previews survive newer snapshots
    {
      const { snapshot } = fixture();
      const asset = snapshot.assets.find(
        (a) => a.id === snapshot.results[0]!.asset.assetId,
      )!;
      creationClient(snapshot.project.id).mediaUrl = async () => {
        throw Error("missing media");
      };
      const rows = creationJobs(snapshot);
      const history = rows.find((row) => row.status === "succeeded")!;
      const hydrated = applyCreationPreview(
        history,
        await creationJobPreview(snapshot.project.id, asset),
      );
      assert.equal(hydrated.status, "succeeded");
      assert.equal(hydrated.preview?.state, "unavailable");
      assert.match(hydrated.message!, /文件缺失/);
      assert.equal(
        creationJobs({ ...snapshot, eventCursor: snapshot.eventCursor + 1 }, [
          hydrated,
        ]).find((j) => j.id === hydrated.id)?.preview?.state,
        "pending",
      );
      const ready = {
        ...hydrated,
        preview: { assetId: asset.id, state: "ready" as const },
        outputs: [
          {
            kind: "image" as const,
            src: "blob:cached",
            title: "result",
            mimeType: "image/png",
          },
        ],
      };
      const refreshed = creationJobs(snapshot, [ready]).find(
        (j) => j.id === ready.id,
      )!;
      assert.equal(refreshed.outputs, ready.outputs);
    }
    // a failed job carries its service reason so the toast can show it
    {
      const { snapshot, active } = fixture();
      const failure = {
        code: "provider_error",
        message: "远端模型返回 500，请稍后重试。",
        category: "provider" as const,
        suggestion: "稍后重试或更换模型。",
        stage: "submit" as const,
      };
      const failed = {
        ...active,
        status: "failed" as const,
        errorDetails: failure,
      };
      const row = creationJobs({ ...snapshot, jobs: [failed] }).find(
        (j) => j.id === active.id,
      )!;
      assert.equal(row.status, "failed");
      assert.equal(row.failure, failure.message);
      // A succeeded job has no failure text, so nothing announces a phantom error.
      const done = creationJobs({
        ...snapshot,
        jobs: [{ ...active, status: "succeeded" as const }],
      }).find((j) => j.id === active.id)!;
      assert.equal(done.failure, undefined);
    }
  });

  test("Creation Jobs — video history shows measured duration separately before the preview loads", () => {
    // video history shows measured duration separately before the preview loads
    {
      const { snapshot } = fixture();
      const job = snapshot.jobs[0]!;
      const assetId = snapshot.results[0]!.asset.assetId;
      const completed = {
        ...snapshot,
        jobs: [{
          ...job,
          inputSnapshot: {
            ...job.inputSnapshot,
            spec: {
              ...job.inputSnapshot.spec,
              kind: "video" as const,
              parameters: {
                generateAudio: true, videoMode: "first_frame" as const,
                durationSeconds: 4, aspectRatio: "16:9", resolution: "480P",
              },
            },
          },
          execution: {
            kind: "video" as const, durationSeconds: 4,
            size: "832x480", resolution: "480P", fps: 24, numFrames: 107,
            numInferenceSteps: 20, guidanceScale: null, seed: null,
            watermark: null, generateAudio: null,
          },
        }],
        assets: snapshot.assets.map((asset) => asset.id === assetId ? {
          ...asset,
          kind: "video" as const,
          metadata: { ...asset.metadata, mimeType: "video/mp4", durationSeconds: 107 / 24 },
        } : asset),
      };
      const [row] = creationJobs(completed);
      assert.equal(row?.preview?.state, "pending");
      assert.deepEqual(row?.videoDuration, { requestedSeconds: 4, resultSeconds: 107 / 24 });
      const [withoutResult] = creationJobs({ ...completed, results: [] });
      assert.deepEqual(withoutResult?.videoDuration, { requestedSeconds: 4, resultSeconds: undefined });
    }
    // a succeeded job names the result its origin node now shows
    {
      const { snapshot } = fixture();
      const job = { ...snapshot.jobs[0]!, originItemId: "00000000-0000-0000-0000-000000000033" };
      const delivered = (value: ProjectSnapshot) =>
        creationJobs({ ...value, jobs: [job] })[0]!.deliveredAssetId;
      assert.equal(delivered(snapshot), "00000000-0000-0000-0000-00000000000f");
      // Another current result, or a running job, has nothing delivered yet.
      assert.equal(
        delivered({
          ...snapshot,
          generationSpecs: snapshot.generationSpecs.map((spec) => ({ ...spec, currentResultId: null })),
        }),
        undefined,
      );
      assert.equal(
        creationJobs({ ...snapshot, jobs: [{ ...job, status: "running" as const }] })[0]!.deliveredAssetId,
        undefined,
      );
    }
  });

  test("only 480p RunningHub drafts expose a 14-day deadline based on remote success", () => {
    const { snapshot, active } = fixture();
    const job = {
      ...active,
      status: "succeeded" as const,
      externalTaskId: "draft",
      runningHubSucceededAt: "2026-12-02T12:00:00Z",
      inputSnapshot: {
        ...active.inputSnapshot,
        model: { ...active.inputSnapshot.model, protocol: "runninghub" as const },
      },
      execution: {
        kind: "video" as const, durationSeconds: 3, size: null, resolution: "480P",
        fps: null, numFrames: null, numInferenceSteps: null, guidanceScale: null,
        seed: null, watermark: false, generateAudio: null,
      },
    };
    const eligibility = (entry: ProjectSnapshot["jobs"][number]) =>
      creationJobs({ ...snapshot, jobs: [entry] })[0]!.serviceTask?.draftExpiresAt;
    assert.equal(eligibility(job), Date.parse("2026-12-16T12:00:00Z"));
    assert.equal(eligibility({ ...job, externalTaskId: null }), undefined);
    assert.equal(eligibility({ ...job, status: "failed" }), undefined);
    assert.equal(eligibility({ ...job, execution: { ...job.execution, resolution: "1080P" } }), undefined);
    assert.equal(eligibility({ ...job, inputSnapshot: active.inputSnapshot }), undefined);
    const draft = {
      ...job, runningHubSucceededAt: undefined, adapterParameters: { draft: true },
      inputSnapshot: { ...active.inputSnapshot, model: { ...active.inputSnapshot.model,
        protocol: "higgsfield_open" as const, modelId: "kling-video/v4.5-preview" } },
    };
    const official = {
      ...draft, klingDraftOutput: { id: "output", expiresAt: 1796781696000 },
      inputSnapshot: { ...draft.inputSnapshot, model: { ...draft.inputSnapshot.model,
        protocol: "kling_video" as const, modelId: "kling-4.5-preview" } },
    };
    assert.equal(eligibility(official), 1796781696000);
    assert.equal(eligibility({ ...official, klingDraftOutput: undefined }), undefined);
    assert.equal(eligibility({ ...official, status: "failed" }), undefined);
    assert.equal(eligibility(draft), undefined);
    assert.equal(creationJobs({ ...snapshot, jobs: [draft] })[0]!.serviceTask?.draftState, "available");
    const unknown = {
      ...active, id: crypto.randomUUID(), status: "interrupted" as const, recovery: "review" as const,
      externalTaskId: null, inputSnapshot: { ...official.inputSnapshot, sourceDraftJobId: official.id },
      errorDetails: { category: "submission_unknown" as const, stage: "submit" as const, message: "", suggestion: "" },
    };
    const resumable = { ...unknown, recovery: "submit" as const, resumeAllowed: true,
      inputSnapshot: { ...draft.inputSnapshot, sourceDraftJobId: draft.id } };
    const projected = creationJobs({ ...snapshot, jobs: [draft, resumable] });
    assert.equal(projected[0]!.serviceTask?.resumeAllowed, true);
    assert.equal(projected[1]!.serviceTask?.draftState, "recover");
    assert.equal(projected[1]!.serviceTask?.unknownFinalJobId, undefined);
    const latest = { ...unknown, id: crypto.randomUUID() };
    const history = creationJobs({ ...snapshot, jobs: [official, unknown, latest] });
    const source = history.find((row) => row.id === official.id)?.serviceTask;
    assert.equal(source?.draftState, "unknown");
    assert.equal(source?.unknownFinalJobId, latest.id);
    for (const [status, expected] of [
      ["running", "pending"], ["succeeded", "completed"], ["interrupted", "recover"],
    ] as const) {
      const final = { ...active, id: crypto.randomUUID(), status, recovery: "remote" as const,
        inputSnapshot: { ...draft.inputSnapshot, sourceDraftJobId: draft.id } };
      const rows = creationJobs({ ...snapshot, jobs: [draft, final] });
      assert.equal(rows.find((row) => row.id === draft.id)?.serviceTask?.draftState, expected);
    }
  });
}

// Generation Recovery
{
  const job: GenerationJob = {
    id: "history",
    nodeId: "node",
    title: "video",
    time: "12:00",
    status: "interrupted",
    taskId: "original-task",
  };
  const remote = {
    protocol: "vllm_omni",
    externalTaskId: "original-remote",
    recovery: "remote",
    resumeAllowed: true,
  };

  test("Generation Recovery — tool tasks cancel through their own history and never offer a paid resubmission", async () => {
    // tool tasks cancel through their own history and never offer a paid resubmission
    {
      const tool = {
        version: 1 as const,
        tool: "outpaint" as const,
        sourceNodeIds: [job.nodeId],
        parameters: {},
      };
      assert.deepEqual(generationTaskActions({ ...job, tool, status: "running" }), {
        recover: false,
        cancel: true,
      });
      for (const status of [
        "interrupted",
        "failed",
        "cancelled",
        "succeeded",
      ] as const)
        assert.deepEqual(generationTaskActions({ ...job, tool, status }), {
          recover: false,
          cancel: false,
        });
    }
    // history retains original task identity and offers explicit recovery/cancellation
    {
      const [next] = reconcileGenerationJobs(
        [job],
        [
          {
            id: "original-task",
            status: "interrupted",
            error: "query timed out",
            ...remote,
          },
        ],
      );
      assert.equal(next!.taskId, "original-task");
      assert.equal(next!.message, "query timed out");
      const saved = parseGenerationJob(next);
      assert.deepEqual(saved.serviceTask, remote);
      assert.deepEqual(generationTaskActions(saved), {
        recover: true,
        cancel: true,
      });
      assert.equal(saved.outputs, undefined);
      assert.deepEqual(generationTaskActions({ ...saved, status: "failed" }), {
        recover: true,
        cancel: true,
      });
    }
    // uncertain submissions and completed/failed jobs cannot be resubmitted through recovery actions
    {
      for (const value of [
        job,
        {
          ...job,
          serviceTask: {
            ...remote,
            externalTaskId: null,
            recovery: "review",
            resumeAllowed: false,
          },
        },
        {
          ...job,
          status: "failed" as const,
          serviceTask: { ...remote, recovery: "retry", resumeAllowed: false },
        },
        { ...job, status: "succeeded" as const, serviceTask: remote },
      ])
        assert.deepEqual(generationTaskActions(value), {
          recover: false,
          cancel: false,
        });
      assert.deepEqual(
        generationTaskActions({
          ...job,
          serviceTask: { ...remote, recovery: "download" },
        }),
        { recover: true, cancel: false },
      );
      assert.throws(() =>
        parseGenerationJob({
          ...job,
          serviceTask: { ...remote, resumeAllowed: "yes" },
        }),
      );
    }
    // a resumed task rejoins the queue and successful local results are not downgraded
    {
      const [queued] = reconcileGenerationJobs(
        [job],
        [
          {
            id: "original-task",
            status: "queued",
            error: null,
            ...remote,
          },
        ],
      );
      assert.equal(queued!.status, "running");
      assert.match(queued!.message!, /前序任务/);
      assert.deepEqual(generationTaskActions(queued!), {
        recover: false,
        cancel: false,
      });
      const [done] = reconcileGenerationJobs(
        [{ ...job, status: "succeeded" }],
        [
          {
            id: "original-task",
            status: "queued",
            error: null,
            ...remote,
          },
        ],
      );
      assert.equal(done!.status, "succeeded");
    }
    // continue querying calls only the existing task's recovery endpoint
    {
      const fetch = globalThis.fetch;
      const calls: { url: string; options?: RequestInit }[] = [];
      globalThis.fetch = async (url, options) => {
        calls.push({ url: String(url), options });
        const snapshot = {
          project: { id: "project" },
          eventCursor: 1,
          jobs: [
            {
              id: "original-task",
              revision: 2,
              inputFingerprint: "frozen",
              status: "queued",
              inputSnapshot: { spec: { id: "spec", kind: "image" } },
            },
          ],
        };
        if (String(url).endsWith("/commands"))
          return Response.json({
            status: "accepted",
            issues: [],
            jobIds: ["original-task"],
          });
        return Response.json({ snapshot, edges: [] });
      };
      try {
        await recoverGeneration("project", "original-task");
        const commands = calls.filter((call) => call.url.endsWith("/commands"));
        assert.equal(commands.length, 1);
        assert.equal(commands[0]!.url, "/api/creation/projects/project/commands");
        const body = JSON.parse(String(commands[0]!.options?.body));
        assert.equal(body.type, "job.recover");
        assert.deepEqual(body.payload, { jobId: "original-task" });
        assert.deepEqual(body.expectedVersions, [
          { objectType: "job", id: "original-task", revision: 2 },
        ]);
        assert.ok(calls.every((call) => call.url.startsWith("/api/creation/")));
      } finally {
        globalThis.fetch = fetch;
      }
    }
  });
}

// Job Failure Notifications
{
  const failure = (id = "task", createdAt = 101) => ({
    id,
    status: "failed" as const,
    createdAt,
  });

  test("Job Failure Notifications — failure", () => {
    // a synchronous rejection and its failed job projection notify once in either order
    {
      for (const first of ["submission", "observer"]) {
        const watch = new JobFailureNotifications(100);
        watch.observe({ ...failure(), status: "running" });
        const notices =
          first === "submission"
            ? [watch.claim("task"), watch.observe(failure())]
            : [watch.observe(failure()), watch.claim("task")];
        assert.deepEqual(notices, [true, false]);
        assert.equal(watch.observe(failure()), false);
      }
    }
    // an accepted job's background failure is reported once across repeated snapshots
    {
      const watch = new JobFailureNotifications(100);
      assert.equal(watch.observe({ ...failure(), status: "running" }), false);
      assert.equal(watch.observe(failure()), true);
      assert.equal(watch.observe(failure()), false);
      assert.equal(watch.observe({ ...failure(), status: "interrupted" }), false);
    }
    // a render of the prior running snapshot cannot reopen a claimed failure
    {
      const watch = new JobFailureNotifications(100);
      watch.observe({ ...failure(), status: "running" });
      assert.equal(watch.claim("task"), true);
      assert.equal(watch.observe({ ...failure(), status: "running" }), false);
      assert.equal(watch.observe(failure()), false);
      // Only running after the failed projection establishes another attempt.
      assert.equal(watch.observe({ ...failure(), status: "running" }), false);
      assert.equal(watch.observe(failure()), true);
    }
    // distinct tasks with the same failure each own a notification
    {
      const watch = new JobFailureNotifications(100);
      assert.equal(watch.observe(failure("first")), true);
      assert.equal(watch.observe(failure("second")), true);
      assert.equal(watch.claim("first"), false);
      assert.equal(watch.claim("second"), false);
    }
    // a resumed job can fail again under the same task ID
    {
      const watch = new JobFailureNotifications(100);
      assert.equal(watch.observe(failure()), true);
      assert.equal(watch.observe({ ...failure(), status: "running" }), false);
      assert.equal(watch.observe({ ...failure(), status: "running" }), false);
      assert.equal(watch.observe(failure()), true);
      assert.equal(watch.claim("task"), false);
    }
  });

  test("Job Failure Notifications — reopening does not repeat a recent historical failure", () => {
    // reopening does not repeat a recent historical failure
    {
      const previous = new JobFailureNotifications(100);
      assert.equal(previous.observe(failure()), true);
      const reopened = new JobFailureNotifications(102);
      assert.equal(reopened.observe(failure()), false);
      assert.equal(reopened.observe(failure()), false);
      assert.equal(reopened.observe(failure("new-task", 103)), true);
    }
    // an older job observed running still reports its later failure
    {
      const watch = new JobFailureNotifications(100);
      assert.equal(
        watch.observe({ ...failure("old-task", 90), status: "running" }),
        false,
      );
      assert.equal(watch.observe(failure("old-task", 90)), true);
    }
    // an unconfirmed submission does not consume a later execution failure
    {
      const watch = new JobFailureNotifications(100);
      // An uncertain delivery remains running; only a definitive rejection claims failure.
      assert.equal(watch.observe({ ...failure(), status: "running" }), false);
      assert.equal(watch.observe({ ...failure(), status: "running" }), false);
      assert.equal(watch.observe(failure()), true);
    }
    // confirmed recovery reports a second failure without an intermediate running snapshot
    {
      const watch = new JobFailureNotifications(100);
      const original = { ...failure(), revision: 4 };
      assert.equal(watch.observe(original), true);
      watch.recovered("task", 4);
      assert.equal(watch.observe(original), false);
      assert.equal(watch.observe({ ...original, revision: 6 }), true);
      assert.equal(watch.observe({ ...original, revision: 6 }), false);
      assert.equal(
        watch.observe({ ...original, status: "running", revision: 5 }),
        false,
      );
      assert.equal(watch.observe({ ...original, revision: 6 }), false);
    }
    // a recovery receipt cannot repeat a new failure already reported by the observer
    {
      const watch = new JobFailureNotifications(100);
      watch.observe({ ...failure(), revision: 4 });
      watch.observe({ ...failure(), status: "running", revision: 5 });
      assert.equal(watch.observe({ ...failure(), revision: 6 }), true);
      watch.recovered("task", 4);
      assert.equal(watch.observe({ ...failure(), revision: 6 }), false);
    }
  });

  test("Job Failure Notifications — a fast failure observed before its recovery receipt is still reported after confirmation", () => {
    // a fast failure observed before its recovery receipt is still reported after confirmation
    {
      const watch = new JobFailureNotifications(100);
      assert.equal(watch.observe({ ...failure(), revision: 4 }), true);
      assert.equal(watch.observe({ ...failure(), revision: 6 }), false);
      watch.recovered("task", 4);
      assert.equal(watch.observe({ ...failure(), revision: 6 }), true);
      assert.equal(watch.observe({ ...failure(), revision: 6 }), false);
    }
    // revision changes alone do not announce another failure without successful recovery
    {
      const watch = new JobFailureNotifications(100);
      assert.equal(watch.observe({ ...failure(), revision: 4 }), true);
      assert.equal(watch.observe({ ...failure(), revision: 5 }), false);
    }
    // a confirmed recovery of historical failure can report new failure after reopening
    {
      const watch = new JobFailureNotifications(200);
      assert.equal(watch.observe({ ...failure(), revision: 4 }), false);
      watch.recovered("task", 4);
      assert.equal(watch.observe({ ...failure(), revision: 6 }), true);
    }
  });
}
