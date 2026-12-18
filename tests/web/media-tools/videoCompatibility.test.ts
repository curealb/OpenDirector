import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { Asset } from "../../../apps/web/src/contracts/generated.ts";
import { inspectVideoPlaybackCompatibility } from "../../../apps/web/src/features/providers/videoCompatibility.ts";

function makeVideoAsset(
  overrides: Partial<Asset["metadata"]> & { name?: string } = {},
): Asset {
  const { name = "clip.mkv", ...meta } = overrides;
  return {
    id: "00000000-0000-4000-8000-000000000001",
    projectId: "00000000-0000-4000-8000-000000000002",
    revision: 1,
    kind: "video",
    name,
    fingerprint: "sha256:" + "a".repeat(64),
    path: "assets/00000000-0000-4000-8000-000000000001",
    metadata: {
      mimeType: "video/x-matroska",
      size: 1024,
      width: 1920,
      height: 1080,
      durationSeconds: 10,
      frameRate: 24,
      hasAudio: true,
      sampleRate: null,
      channels: null,
      videoCodec: "hevc",
      audioCodecs: ["ac3", "ac3"],
      ...meta,
    },
    provenance: {
      source: "upload",
      jobId: null,
      toolTaskId: null,
      sourceItemId: null,
      editorDocumentId: null,
      editorRevision: null,
      sources: [],
      inputFingerprint: null,
      agentRunId: null,
      agentRuntime: null,
      modelSnapshot: null,
      prompt: null,
      importedFrom: null,
    },
  };
}

describe("inspectVideoPlaybackCompatibility", () => {
  it("flags MKV with AC-3 audio tracks and deduplicates codec labels", () => {
    const issue = inspectVideoPlaybackCompatibility(makeVideoAsset());
    assert.deepEqual(issue, {
      reason: "unsupportedAudio",
      audioCodecs: ["AC-3"],
    });
  });

  it("flags MP4 with DTS audio tracks too", () => {
    const issue = inspectVideoPlaybackCompatibility(
      makeVideoAsset({
        name: "movie.mp4",
        mimeType: "video/mp4",
        audioCodecs: ["dts"],
      }),
    );
    assert.deepEqual(issue, {
      reason: "unsupportedAudio",
      audioCodecs: ["DTS"],
    });
  });

  it("returns null for MKV with browser-compatible AAC or Opus audio", () => {
    assert.equal(
      inspectVideoPlaybackCompatibility(makeVideoAsset({ audioCodecs: ["aac"] })),
      null,
    );
    assert.equal(
      inspectVideoPlaybackCompatibility(makeVideoAsset({ audioCodecs: ["opus"] })),
      null,
    );
  });

  it("gives a legacy MKV tip when audioCodecs is absent on older projects", () => {
    const issue = inspectVideoPlaybackCompatibility(
      makeVideoAsset({ audioCodecs: null, hasAudio: true }),
    );
    assert.deepEqual(issue, {
      reason: "mkvUnverifiedAudio",
      audioCodecs: [],
    });
  });

  it("flags playbackError when the browser video element fails to decode", () => {
    const issue = inspectVideoPlaybackCompatibility(
      makeVideoAsset({
        name: "clip.mp4",
        mimeType: "video/mp4",
        audioCodecs: ["aac"],
      }),
      { playbackError: true },
    );
    assert.deepEqual(issue, {
      reason: "playbackError",
      audioCodecs: [],
    });
  });
});
