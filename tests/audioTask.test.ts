import assert from "node:assert/strict";
import test from "node:test";
import {
  audioTaskParameters,
  chosenAudioTask,
  declaredAudioTasks,
  subtitleChoices,
} from "../src/canvas/audioTask.ts";
import { serviceAudioSettings, backendBlocker, type ModelConfig } from "../src/backend/rules.ts";
import { setActiveLocale } from "../src/i18n/messages.ts";

const seedAudio = (
  tasks: (
    | "text2audio"
    | "separation"
    | "dubbing"
  )[],
): ModelConfig => ({
  id: crypto.randomUUID(),
  kind: "audio",
  url: "http://127.0.0.1:8010/v1",
  modelId: "doubao-seed-audio-1-5-261128",
  connectionType: "self_hosted",
  protocol: "volcengine",
  authMode: "none",
  inputRules: {
    profile: "seed-audio",
    allowedKinds: ["image", "audio", "video"],
    maxImages: 1,
    maxVideos: 1,
    maxAudios: 6,
    videoModes: [],
    audioTasks: tasks,
    outputFormats: ["mp3", "wav"],
  },
});

const dubbing = {
  mode: "audio" as const,
  model: "",
  aspectRatio: "auto",
  durationSeconds: 0,
  resolution: "auto",
  prompt: "Dub the speech into the target language.",
  audioCreationType: "audio" as const,
  audioMode: "unified" as const,
  audioTask: "dubbing" as const,
};

test("a model only offers the operations it publishes, in its own order", () => {
  assert.deepEqual(declaredAudioTasks(["dubbing", "text2audio", "unknown"]), [
    "dubbing",
    "text2audio",
  ]);
  assert.deepEqual(declaredAudioTasks(undefined), []);
  assert.equal(chosenAudioTask({}, ["separation", "dubbing"]), "separation");
  assert.equal(chosenAudioTask({ audioTask: "dubbing" }, ["separation"]), "separation");
  assert.equal(chosenAudioTask({ audioTask: "dubbing" }, []), "text2audio");
  assert.equal(chosenAudioTask({ audioTask: "dubbing" }), "dubbing");
});

test("a persisted operation the model does not publish falls back to speech", () => {
  assert.equal(
    chosenAudioTask({ audioTask: "reference" } as never),
    "text2audio",
  );
});

test("only dubbing asks the provider for a language and a subtitle", () => {
  assert.deepEqual(
    audioTaskParameters({ audioTask: "text2audio", targetLanguage: "en" }),
    {},
  );
  assert.deepEqual(
    audioTaskParameters({ audioTask: "separation", subtitleAssetId: "a" }),
    { taskType: "separation" },
  );
  assert.deepEqual(
    audioTaskParameters({
      audioTask: "dubbing",
      targetLanguage: "en",
      sourceLanguage: "zh",
      subtitleAssetId: "subtitle",
    }),
    {
      taskType: "dubbing",
      targetLanguage: "en",
      sourceLanguage: "zh",
      subtitleAssetId: "subtitle",
    },
  );
  assert.deepEqual(audioTaskParameters({ audioTask: "dubbing", targetLanguage: "xx" }), {
    taskType: "dubbing",
  });
});

test("a playable re-voice is requested only for speech", () => {
  assert.deepEqual(
    audioTaskParameters({ audioTask: "text2audio", outputVideo: true }),
    { outputVideo: true },
  );
  assert.deepEqual(
    audioTaskParameters({ audioTask: "dubbing", outputVideo: true }),
    { taskType: "dubbing" },
  );
  assert.deepEqual(
    audioTaskParameters({ audioTask: "text2audio" }),
    {},
  );
});

test("a project offers only its subtitle files for dubbing", () => {
  assert.deepEqual(
    subtitleChoices([
      { id: "1", name: "lines.srt", kind: "text", mimeType: "application/x-subrip" },
      { id: "2", name: "notes.txt", kind: "text", mimeType: "text/plain" },
      { id: "3", name: "clip.mp4", kind: "video", mimeType: "video/mp4" },
    ]),
    [{ id: "1", name: "lines.srt" }],
  );
});

test("switching to a model without dubbing drops the language it collected", () => {
  const settings = { ...dubbing, targetLanguage: "en", subtitleAssetId: "subtitle" };
  const kept = serviceAudioSettings(settings, seedAudio(["text2audio", "dubbing"]));
  assert.equal(kept.audioTask, "dubbing");
  assert.equal(kept.targetLanguage, "en");
  assert.equal(kept.subtitleAssetId, "subtitle");
  const dropped = serviceAudioSettings(settings, seedAudio(["text2audio"]));
  assert.equal(dropped.audioTask, "text2audio");
  assert.equal(dropped.targetLanguage, undefined);
  assert.equal(dropped.subtitleAssetId, undefined);
});

test("dubbing waits for the language it has to translate into", () => {
  setActiveLocale("zh-CN");
  const model = seedAudio(["text2audio", "dubbing"]);
  const settings = serviceAudioSettings(
    { ...dubbing, modelConfigId: model.id },
    model,
  );
  assert.match(backendBlocker(settings, [], [model])!, /配音语言/);
  assert.equal(
    backendBlocker({ ...settings, targetLanguage: "en" }, [], [model]),
    null,
  );
  setActiveLocale("en-US");
  assert.match(backendBlocker(settings, [], [model])!, /dubbing language/);
  setActiveLocale("zh-CN");
});
