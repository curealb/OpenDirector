import assert from "node:assert/strict";
import test from "node:test";
import type { MessageKey } from "../../../apps/web/src/i18n/types.ts";
import {
  adoptableVersion,
  artifactDetail,
  artifactDetailKey,
  artifactNote,
  artifactRoleKey,
  isSeparationTrack,
} from "../../../apps/web/src/features/canvas/artifactLabel.ts";

test("a side artifact of one job is named, and only the primary is adopted", () => {
  assert.equal(adoptableVersion({}), true);
  assert.equal(adoptableVersion({ role: "primary" }), true);
  assert.equal(adoptableVersion({ role: "audio_track" }), false);
  assert.equal(adoptableVersion({ role: "dubbed_video" }), false);

  assert.equal(artifactRoleKey({}), null);
  assert.equal(artifactRoleKey({ role: "primary" }), null);
  assert.equal(
    artifactRoleKey({ role: "audio_track" }),
    "canvasNodes.version.artifact.audio_track",
  );
  assert.equal(
    artifactRoleKey({ role: "subtitle" }),
    "canvasNodes.version.artifact.subtitle",
  );
  assert.equal(artifactRoleKey({ role: "unrecorded" }), null);

  assert.equal(artifactDetail({ role: "audio_track", track: "speaker:0" }), "speaker:0");
  assert.equal(artifactDetail({ role: "subtitle", variant: "target_srt" }), "target_srt");
  assert.equal(artifactDetail({ role: "subtitle" }), "");

  assert.equal(
    artifactDetailKey({ role: "audio_track", track: "speaker:0" }),
    "canvasNodes.version.artifact.speaker",
  );
  assert.equal(
    artifactDetailKey({ role: "audio_track", track: "sfx:1" }),
    "canvasNodes.version.artifact.sfx",
  );
  assert.equal(
    artifactDetailKey({ role: "audio_track", track: "composite:0" }),
    "canvasNodes.version.artifact.composite",
  );
  assert.equal(
    artifactDetailKey({ role: "subtitle", variant: "target_srt" }),
    "canvasNodes.version.artifact.target_subtitle",
  );
  assert.equal(
    artifactDetailKey({ role: "subtitle", variant: "source_jsonl" }),
    "canvasNodes.version.artifact.source_jsonl",
  );
  assert.equal(
    artifactDetailKey({ role: "audio_track", track: "unknown:0" }),
    null,
  );
});

test("separation stems are recognized by their job, not their track name", () => {
  const separation = (taskType?: string, kind = "audio") => ({
    role: "audio_track",
    track: "bgm:0",
    inputSnapshot: { spec: { kind, parameters: { taskType } } },
  });
  assert.equal(isSeparationTrack(separation("separation")), true);
  assert.equal(isSeparationTrack(separation(undefined)), false);
  assert.equal(isSeparationTrack(separation("text2audio")), false);
  assert.equal(isSeparationTrack(separation("separation", "video")), false);
  assert.equal(isSeparationTrack({ role: "audio_track", track: "bgm:0" }), false);
});

test("a source subtitle is not labeled with the target language", () => {
  const labels: Partial<Record<MessageKey, string>> = {
    "canvasNodes.version.artifact.source_subtitle": "源字幕",
    "canvasNodes.version.artifact.source_jsonl": "源字幕 JSONL",
    "canvasNodes.version.artifact.target_subtitle": "目标字幕",
    "generation.language.en": "英语",
  };
  const translate = (key: MessageKey) => labels[key] ?? key;

  assert.equal(
    artifactNote(
      { role: "subtitle", variant: "source_srt", targetLanguage: "en" },
      translate,
    ),
    "源字幕",
  );
  assert.equal(
    artifactNote(
      { role: "subtitle", variant: "source_jsonl", targetLanguage: "en" },
      translate,
    ),
    "源字幕 JSONL",
  );
  assert.equal(
    artifactNote(
      { role: "subtitle", variant: "target_srt", targetLanguage: "en" },
      translate,
    ),
    "目标字幕 · 英语",
  );
});
