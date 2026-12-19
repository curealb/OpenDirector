import assert from "node:assert/strict";
import test from "node:test";
import {
  createDocument,
  createNode,
  type CanvasNode,
} from "../../../apps/web/src/features/providers/model.ts";
import { generationDefaults } from "../../../apps/web/src/features/canvas/generationCatalog.ts";
import { newNodeGenerationSettings } from "../../../apps/web/src/features/providers/modelResolution.ts";
import { appendServiceResults } from "../../../apps/web/src/features/canvas/linkedResults.ts";
import {
  copyGenerationSettings,
  isGenerationSettings,
} from "../../../apps/web/src/features/canvas/dataBoundary.ts";
import {
  backendBlocker,
  backendReferenceIssue,
  backendReferences,
  backendVideoMode,
  referenceBudgetIssue,
  hasImplicitTextPrompt,
  isGenerationModel,
  serviceGenerationSettings,
  type ModelConfig,
} from "../../../apps/web/src/backend/rules.ts";
import { failedAvailability } from "../../../apps/web/src/backend/availability.ts";
import { setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";

test("fresh service counts validate transmitted images without rewriting saved rules", () => {
  const configured = config("image", {
    profile: "openai-image", allowedKinds: ["text", "image"], maxImages: 4,
    imageOutputs: [{ aspectRatio: "1:1", size: "768x768" }],
  });
  const now = Date.now();
  configured.availability = {
    configId: configured.id, modelId: configured.modelId, identity: "fresh-count",
    autoCheck: false, status: "available", reasonCode: "supported", checkedAt: now,
    expiresAt: now + 30000, revision: "test", operations: [{
      operation: "image_edit", profile: "images_to_image", method: "POST", path: "/v1/images/edits", output: "image",
      status: "available", reasonCode: "supported", checkedAt: now, expiresAt: now + 30000,
      declaration: { status: "available", reasonCode: "supported", checkedAt: now, expiresAt: now + 30000 },
      inputDetails: [{ name: "image", source: "service", support: "supported", minCount: 1, maxCount: 2,
        min: null, max: null, multipleOf: null, values: null }],
    }],
  };
  const settings = serviceGenerationSettings({ ...generationDefaults("image"), modelConfigId: configured.id, prompt: "Keep the draft" }, configured);
  const references = [media("image"), media("image"), media("image")];
  setActiveLocale("zh-CN");
  assert.equal(backendBlocker(settings, references, [configured]), "最多支持 2 张图片，当前为 3 张。");
  setActiveLocale("en-US");
  assert.equal(backendBlocker(settings, references, [configured]), "Up to 2 images; 3 added.");
  configured.availability = failedAvailability(configured.availability);
  assert.equal(backendBlocker(settings, references, [configured]), null);
  assert.equal(configured.inputRules.maxImages, 4);
  setActiveLocale("zh-CN");
});

const config = (
  kind: ModelConfig["kind"],
  rules: Partial<ModelConfig["inputRules"]>,
): ModelConfig => ({
  id: crypto.randomUUID(),
  kind,
  url: "http://127.0.0.1:8010/v1",
  modelId: "MiniMaxAI/MiniMax-H3",
  connectionType: "self_hosted",
  protocol: "vllm_omni",
  authMode: "none",
  inputRules: {
    profile: "vllm-omni-h3",
    allowedKinds: ["text", "image", "video", "audio"],
    maxImages: 9,
    maxVideos: 0,
    maxAudios: 3,
    videoModes: ["first_frame", "reference", "continuation"],
    ...rules,
  },
});
const h3 = config("video", {});
const zimage = config("image", {
  profile: "vllm-omni-image",
  imageOutputs: [{ aspectRatio: "1:1", size: "768x768" }],
  allowedKinds: ["text"],
  maxImages: 0,
  videoModes: [],
});
const media = (kind: "image" | "video" | "audio"): CanvasNode =>
  createNode(
    kind,
    { x: 0, y: 0 },
    { src: `data:${kind}/x;base64,AA==`, assetState: "ready" },
  );
const video = (patch: object) => ({
  ...generationDefaults("video"),
  modelConfigId: h3.id,
  prompt: "雨夜街头",
  durationSeconds: 5,
  ...patch,
});

test("MAGI-2 keeps ordinary image references, optional media prompts and native clip budgets", () => {
  const magi = { ...config("video", {
    profile: "higgsfield-magi-2", maxImages: 10, maxVideos: 5, maxAudios: 5,
    videoModes: ["first_frame", "reference"], frameRoles: ["first_frame", "last_frame"],
    audioReferenceStandalone: true, generateAudioOptions: [true, false],
    referenceMediaMinSeconds: 2, referenceMediaSeconds: 30, audioBytes: 15 * 1024 * 1024,
    videoCapabilities: { outputs: [{ resolution: "1080P", durations: [4, 5, 30] }], defaultResolution: "1080P", defaultDuration: 5, dimensionStep: 2 },
    outputResolutions: ["1080P"],
  }), protocol: "higgsfield_open" as const };
  const settings = { ...video({ videoMode: "reference", prompt: "", audioEnabled: false, resolution: "1080P" }), modelConfigId: magi.id };
  assert.equal(newNodeGenerationSettings("video", [magi]).durationSeconds, 5);
  assert.equal(serviceGenerationSettings({ ...settings, durationSeconds: 4 }, magi).durationSeconds, 4);
  const image = media("image");
  assert.equal(backendBlocker(settings, [image], [magi]), null);
  assert.equal(backendVideoMode(settings, backendReferences(settings, [image], magi), magi), "reference");
  assert.ok(backendBlocker(settings, [], [magi]));
  const clip = media("video"), sound = media("audio");
  clip.data.media = { durationSeconds: 30 };
  sound.data.media = { durationSeconds: 30 };
  assert.equal(referenceBudgetIssue([clip, sound], magi, settings), null);
  sound.data.media.durationSeconds = 1.9;
  setActiveLocale("en-US");
  assert.match(referenceBudgetIssue([clip, sound], magi, settings)!, /2–30 seconds/);
  setActiveLocale("zh-CN");
  assert.match(referenceBudgetIssue([clip, sound], magi, settings)!, /2–30 秒/);
  sound.data.media.durationSeconds = 30.01;
  assert.ok(referenceBudgetIssue([sound], magi, settings));
});

test("keyframe pictures share the request byte budget but not the reference counts", () => {
  const megabyte = 1024 * 1024;
  const guided = config("video", {
    maxImages: 1, maxKeyframes: 8, imageBytes: 30 * megabyte, requestBytes: 64 * megabyte,
    videoModes: ["first_frame", "reference", "continuation"],
  });
  const sized = (bytes: number) => {
    const node = media("image");
    node.data.byteSize = bytes;
    return node;
  };
  const costume = sized(20 * megabyte), left = sized(25 * megabyte), right = sized(25 * megabyte);
  const pin = (...nodes: CanvasNode[]) => ({
    ...video({ videoMode: "reference" }),
    modelConfigId: guided.id,
    pinnedFrames: nodes.map((node, index) => ({ nodeId: node.id, seconds: index + 1 })),
  });
  assert.equal(referenceBudgetIssue([costume, left], guided, pin(left)), null);
  setActiveLocale("zh-CN");
  assert.ok(referenceBudgetIssue([costume, left, right], guided, pin(left, right)));
});

test("SAM stays tool-only in both media categories and legacy vision configurations", () => {
  for (const kind of ["image", "video"] as const) {
    const sam = {
      ...config(kind, {}),
      protocol: "vllm_omni_segmentation" as const,
    };
    const settings = {
      ...generationDefaults(kind),
      modelConfigId: sam.id,
      prompt: "test",
    };
    assert.equal(isGenerationModel(sam), false);
    assert.match(backendBlocker(settings, [], [sam])!, /视觉分割模型/);
  }
  assert.equal(
    isGenerationModel({ kind: "vision", protocol: "vllm_omni" }),
    false,
  );
  assert.equal(isGenerationModel({ kind: "image", protocol: "openai" }), true);
  assert.equal(isGenerationModel(h3), true);
});

test("depth models serve depth capture only, never generation", () => {
  const depth = {
    ...config("video", {}),
    protocol: "vllm_omni_depth" as const,
  };
  const settings = {
    ...generationDefaults("video"),
    modelConfigId: depth.id,
    prompt: "test",
  };
  assert.equal(isGenerationModel(depth), false);
  assert.match(backendBlocker(settings, [], [depth])!, /视频深度模型/);
});

test("text-only reference requests become text-to-video", () => {
  const settings = video({ videoMode: "reference" });
  assert.equal(backendVideoMode(settings, []), "first_frame");
  const image = media("image");
  const references = backendReferences(settings, [image], h3);
  assert.equal(backendVideoMode(settings, references), "reference");
  assert.equal(backendBlocker(settings, [image], [h3]), null);
});

test("a connected text reference implicitly supplies a blank image or video prompt", () => {
  const brief = createNode("text", undefined, { title: "用例", text: "雨夜街头" });
  const blank = createNode("text", undefined, { title: "空白", text: "  " });
  const textImage = { ...zimage, id: crypto.randomUUID() };
  const image = { ...generationDefaults("image"), modelConfigId: textImage.id, resolution: "auto", prompt: "" };
  for (const [settings, model] of [
    [image, textImage],
    [video({ prompt: "" }), h3],
    [video({ prompt: "", videoMode: "reference" }), h3],
  ] as const) {
    assert.equal(hasImplicitTextPrompt(settings, [brief], model), true);
    assert.equal(backendBlocker(settings, [brief], [model]), null);
    assert.equal(backendBlocker(settings, [brief], [model], []), null);
    assert.equal(backendBlocker(settings, [], [model], [brief]), null);
    // Without usable text the prompt is still required.
    assert.equal(hasImplicitTextPrompt(settings, [blank], model), false);
    assert.match(backendBlocker(settings, [], [model])!, /请输入生成要求/);
  }
  // A media-only reference never stands in for the prompt.
  assert.match(backendBlocker(video({ prompt: "" }), [media("image")], [h3])!, /请输入生成要求/);
  // A model that cannot take text references keeps requiring a prompt.
  const imageOnly = config("image", { profile: "vllm-omni-image", allowedKinds: ["image"], maxImages: 4, videoModes: [] });
  const imageOnlySettings = { ...image, modelConfigId: imageOnly.id };
  assert.equal(hasImplicitTextPrompt(imageOnlySettings, [brief], imageOnly), false);
  // Speech and music never read text references.
  const speech = config("audio", { profile: "compatible", allowedKinds: ["text"], maxImages: 0, maxAudios: 0, videoModes: [] });
  const audio = { ...generationDefaults("audio"), modelConfigId: speech.id, prompt: "" };
  assert.equal(hasImplicitTextPrompt(audio, [brief], speech), false);
  assert.match(backendBlocker(audio, [brief], [speech])!, /请输入要合成的文字/);
});

test("subjects supply compatible real resources and retain source identity for evidence", () => {
  const subject = createNode("subject", undefined, {
    title: "角色",
    subject: {
      description: "人物描述",
      category: "person",
      auxiliaries: [],
      main: {
        id: "portrait",
        kind: "image",
        title: "肖像",
        src: "data:image/png;base64,AA==",
      },
      voice: {
        id: "voice",
        kind: "audio",
        title: "声音",
        src: "data:audio/wav;base64,AA==",
      },
    },
  });
  const settings = video({ videoMode: "reference" });
  assert.equal(backendReferenceIssue(subject, settings, h3), null);
  const references = backendReferences(settings, [subject], h3);
  assert.deepEqual(
    references.map((item) => item.node.type),
    ["image", "audio"],
  );
  assert.ok(references.every((item) => item.node.id === subject.id));
  assert.deepEqual(
    references.map((item) => item.node.data.src),
    [subject.data.subject!.main!.src, subject.data.subject!.voice!.src],
  );
  assert.match(backendReferenceIssue(subject, settings, zimage)!, /不接收主体/);
  assert.match(
    backendReferenceIssue(subject, video({ videoMode: "first-last" }), h3)!,
    /图片节点/,
  );
  assert.equal(
    backendReferences(
      settings,
      [{ ...subject, data: { ...subject.data, assetState: "missing" } }],
      h3,
    ).length,
    0,
  );
  const onlyImages = {
    ...h3,
    inputRules: { ...h3.inputRules, allowedKinds: ["image"], maxImages: 1 },
  };
  assert.deepEqual(
    backendReferences(settings, [subject], onlyImages).map(
      (item) => item.node.type,
    ),
    ["image"],
  );
  assert.match(
    backendBlocker(settings, [subject, media("image")], [onlyImages])!,
    /上限/,
  );
  assert.equal(subject.type, "subject");
});

test("continuation needs exactly one previous clip and keeps it out of video references", () => {
  const settings = video({ videoMode: "continuation" });
  assert.match(backendBlocker(settings, [], [h3])!, /接续需要/);
  const clip = media("video");
  assert.equal(backendBlocker(settings, [clip], [h3]), null);
  assert.deepEqual(
    backendReferences(settings, [clip], h3).map((item) => item.role),
    ["continuation"],
  );
  assert.match(
    backendBlocker(settings, [clip, media("video")], [h3])!,
    /接续需要/,
  );
  // Outside continuation H3 receives no video references.
  assert.match(
    backendReferenceIssue(clip, video({ videoMode: "reference" }), h3)!,
    /接续/,
  );
});

test("first-frame mode submits only the chosen frame and rejects a last frame", () => {
  const first = media("image");
  const other = media("image");
  const settings = video({
    videoMode: "first-last",
    firstFrameNodeId: first.id,
  });
  assert.match(
    backendBlocker(settings, [first, other, media("image")], [h3])!,
    /最多连接 2/,
  );
  assert.deepEqual(
    backendReferences(settings, [first, other], h3).map((item) => item.node),
    [first],
  );
  assert.equal(backendVideoMode(settings, []), "first_frame");
  assert.match(
    backendBlocker(
      { ...settings, lastFrameNodeId: other.id },
      [first, other],
      [h3],
    )!,
    /尾帧/,
  );
});

test("input rules bound references, duration and model availability", () => {
  const image = {
    ...generationDefaults("image"),
    modelConfigId: zimage.id,
    resolution: "auto",
    prompt: "灯塔",
  };
  assert.match(
    backendReferenceIssue(media("image"), image, zimage)!,
    /不接收图片/,
  );
  assert.equal(backendBlocker(image, [media("image")], [zimage]), null);
  assert.match(backendBlocker(image, [], [])!, /配置已删除/);
  assert.match(
    backendBlocker({ ...image, prompt: " " }, [], [zimage])!,
    /生成要求/,
  );
  const declared = {
    ...h3,
    inputRules: {
      ...h3.inputRules,
      videoCapabilities: {
        outputs: [
          {
            resolution: "480P",
            durations: Array.from({ length: 12 }, (_, index) => index + 4),
          },
        ],
        defaultResolution: "auto",
        defaultDuration: 5,
        dimensionStep: 32 as const,
      },
    },
  };
  assert.match(
    backendBlocker(video({ durationSeconds: 20 }), [], [declared])!,
    /时长/,
  );
  const images = Array.from({ length: 10 }, () => media("image"));
  assert.match(
    backendBlocker(video({ videoMode: "reference" }), images, [h3])!,
    /上限（9/,
  );
});

test("service settings survive the persistence boundary", () => {
  assert.equal(
    isGenerationSettings(video({ videoMode: "continuation" })),
    true,
  );
  assert.equal(isGenerationSettings(video({ modelConfigId: "" })), false);
});

test("service results without a canvas source are placed right of the content", () => {
  const document = createDocument();
  const existing = createNode("image", { x: 100, y: 50 });
  const result = appendServiceResults({ ...document, nodes: [existing] }, [
    { kind: "text", title: "剧本", text: "第一幕" },
    {
      kind: "image",
      title: "关键帧",
      src: "data:image/png;base64,AA==",
      mimeType: "image/png",
    },
  ]);
  const added = result.document.nodes.filter((node) =>
    result.ids.includes(node.id),
  );
  assert.equal(added.length, 2);
  assert.equal(added[0]!.data.text, "第一幕");
  assert.ok(added.every((node) => node.position.x >= 100 + existing.width));
  assert.equal(result.document.edges.length, 0);
});

test("FastH3 preserves supported reference mode for text-only generation", () => {
  const fast = {
    ...h3,
    inputRules: { ...h3.inputRules, videoModes: ["reference" as const] },
  };
  const settings = video({ videoMode: "reference" });
  assert.equal(backendVideoMode(settings, [], fast), "reference");
  assert.equal(backendBlocker(settings, [], [fast]), null);
});

test("reading service keeps unsupported kinds distinct from unused allowed references", () => {
  const speech = {
    ...config("audio", {
      profile: "openai-speech",
      allowedKinds: [],
      maxImages: 0,
      maxVideos: 0,
      maxAudios: 0,
      videoModes: [],
    }),
    protocol: "openai" as const,
    modelId: "seed-tts-2.0",
  };
  const settings = {
    ...generationDefaults("audio"),
    modelConfigId: speech.id,
    audioMode: "tts" as const,
    prompt: "朗读这段文字",
  };
  const image = media("image");
  const video = media("video");
  assert.match(backendReferenceIssue(image, settings, speech)!, /不接收/);
  assert.doesNotMatch(backendReferenceIssue(image, settings, speech)!, /不使用该参考/);
  assert.match(backendReferenceIssue(video, settings, speech)!, /视频参考/);
  assert.doesNotMatch(backendReferenceIssue(video, settings, speech)!, /不使用该参考/);
  assert.deepEqual(backendReferences(settings, [image, video], speech), []);

  const speechWithImage = {
    ...speech,
    inputRules: { ...speech.inputRules, allowedKinds: ["image" as const], maxImages: 1 },
  };
  assert.match(backendReferenceIssue(image, settings, speechWithImage)!, /不使用该参考/);
  assert.match(backendReferenceIssue(video, settings, speechWithImage)!, /视频参考/);
  assert.doesNotMatch(backendReferenceIssue(video, settings, speechWithImage)!, /不使用该参考/);
  assert.deepEqual(backendReferences(settings, [image], speechWithImage), []);
});

test("structure control sends exactly one video as the control and keeps it out of video references", () => {
  const fasth3 = config("video", {
    profile: "fasth3-omni",
    allowedKinds: ["text", "image", "video", "audio"],
    maxImages: 9,
    maxVideos: 3,
    maxAudios: 3,
    videoModes: ["reference", "control"],
    outputResolutions: ["480P", "768P"],
    videoCapabilities: {
      outputs: [{ resolution: "480P", durations: [5] }],
      defaultResolution: "480P",
      defaultDuration: 5,
      dimensionStep: 32,
    },
  });
  const settings = { ...video({ videoMode: "control", resolution: "auto" }), modelConfigId: fasth3.id };
  const depth = media("video");
  const costume = media("image");
  assert.match(backendBlocker(settings, [costume], [fasth3])!, /控制视频/);
  assert.equal(backendBlocker(settings, [depth, costume], [fasth3]), null);
  assert.equal(
    backendBlocker({ ...settings, durationSeconds: 8 }, [depth, costume], [fasth3]),
    null,
  );
  assert.deepEqual(
    backendReferences(settings, [depth, costume], fasth3).map((item) => item.role),
    ["control", "reference"],
  );
  assert.match(backendBlocker(settings, [depth, media("video")], [fasth3])!, /控制视频/);
  assert.match(backendReferenceIssue(media("audio"), settings, fasth3)!, /音频/);
  assert.equal(backendVideoMode(settings, backendReferences(settings, [depth], fasth3), fasth3), "control");
  assert.equal(isGenerationSettings(settings), true);
  // A model without the mode falls back to reference mode references.
  assert.deepEqual(
    backendReferences(video({ videoMode: "reference" }), [depth], fasth3).map((item) => item.role),
    ["reference"],
  );
});

test("OpenDev local images require upload credentials and share the linked-image budget", () => {
  const model = { ...config("video", {
    profile: "opendev-magi-2", allowedKinds: ["text", "image"], maxImages: 10,
    maxVideos: 0, maxAudios: 0, videoModes: ["first_frame", "reference"], frameRoles: [],
  }), protocol: "opendev_magi" as const };
  const settings = { ...video({ videoMode: "reference" }), modelConfigId: model.id };
  for (const locale of ["zh-CN", "en-US"] as const) {
    setActiveLocale(locale);
    const image = media("image");
    assert.equal(backendBlocker(settings, [image], [model]), null);
    assert.match(backendBlocker(settings, [media("video")], [model])!, /NextLabs/);
    const disabled = { ...model, inputRules: { ...model.inputRules, maxImages: 0, allowedKinds: ["text"] as const } };
    assert.match(backendBlocker(settings, [image], [disabled as unknown as ModelConfig])!, /NextLabs/);
    const links = Array.from({ length: 10 }, () => ({ kind: "image" as const, url: "https://assets.example.org/image.png" }));
    assert.match(backendBlocker({ ...settings, referenceMediaUrls: links }, [image], [model])!, /10/);
  }
  setActiveLocale("zh-CN");
});

test("a unified speech model defaults to the unified mode and keeps it", () => {
  const unified = {
    ...config("audio", {
      profile: "seed-audio",
      allowedKinds: [],
      maxImages: 0,
      maxVideos: 0,
      maxAudios: 0,
      videoModes: [],
      audioTasks: ["text2audio"],
      outputFormats: ["mp3", "wav"],
    }),
    protocol: "volcengine" as const,
    modelId: "doubao-seed-audio-1-5-261128",
  };
  const settings = {
    ...generationDefaults("audio"),
    modelConfigId: unified.id,
    prompt: "“你好，这里是 Seed Audio 的试音。”",
    audioMode: "tts" as const,
  };
  const normalized = serviceGenerationSettings(settings, unified);
  assert.equal(normalized.audioMode, "unified");
  assert.equal(normalized.voiceName, undefined);
  assert.equal(backendBlocker(normalized, [], [unified]), null);
  const reading = {
    ...unified,
    inputRules: { ...unified.inputRules, profile: "tts", audioTasks: [] },
  };
  assert.match(
    backendBlocker({ ...settings, audioMode: "unified" }, [], [reading])!,
    /文本朗读/,
  );
});

test("Seed Audio keeps a reusable voice and clears fields that do not apply", () => {
  const model = {
    ...config("audio", {
      profile: "seed-audio",
      allowedKinds: ["image", "audio", "video"],
      maxImages: 1,
      maxVideos: 1,
      maxAudios: 6,
      videoModes: [],
      audioTasks: ["text2audio", "dubbing", "separation"],
      outputFormats: ["mp3", "wav"],
    }),
    url: "https://ark.cn-beijing.volces.com/api/v3",
    protocol: "volcengine" as const,
    modelId: "doubao-seed-audio-1-5-261128",
  };
  const base = {
    ...generationDefaults("audio"),
    modelConfigId: model.id,
    prompt: "“你好。”",
    audioMode: "unified" as const,
    voiceName: "zh_female_vv_uranus_bigtts",
    outputVideo: true,
    videoUrl: "https://cdn.example/clip.mp4",
    generateSubtitles: false,
  };
  const speech = serviceGenerationSettings(
    { ...base, audioTask: "text2audio" as const },
    model,
  );
  assert.equal(speech.voiceName, "zh_female_vv_uranus_bigtts");
  assert.equal(speech.outputVideo, true);
  assert.equal(speech.videoUrl, "https://cdn.example/clip.mp4");
  assert.equal(copyGenerationSettings(speech).videoUrl, "https://cdn.example/clip.mp4");
  assert.equal(speech.generateSubtitles, undefined);
  assert.equal(isGenerationSettings({ ...speech, videoUrl: "" }), false);
  const dubbed = serviceGenerationSettings(
    { ...base, audioTask: "dubbing" as const, targetLanguage: "en" },
    model,
  );
  assert.equal(dubbed.voiceName, undefined);
  assert.equal(dubbed.outputVideo, undefined);
  assert.equal(dubbed.targetLanguage, "en");
  assert.equal(dubbed.videoUrl, "https://cdn.example/clip.mp4");
  assert.equal(dubbed.generateSubtitles, false);
  assert.equal(copyGenerationSettings(dubbed).generateSubtitles, false);
  const separated = serviceGenerationSettings(
    { ...base, audioTask: "separation" as const },
    model,
  );
  assert.equal(separated.voiceName, undefined);
  assert.equal(separated.outputVideo, undefined);
  assert.equal(separated.videoUrl, undefined);
  assert.equal(separated.generateSubtitles, undefined);
  const plain = config("audio", {
    profile: "tts",
    allowedKinds: ["text"],
    maxImages: 0,
    maxVideos: 0,
    maxAudios: 0,
    videoModes: [],
  });
  assert.equal(
    serviceGenerationSettings({ ...base, audioTask: "text2audio" as const }, plain)
      .videoUrl,
    undefined,
  );
});

test("Seed Audio dubbing accepts a public link instead of a connected video", () => {
  const model = {
    ...config("audio", {
      profile: "seed-audio",
      allowedKinds: ["image", "audio", "video"],
      maxImages: 1,
      maxVideos: 1,
      maxAudios: 6,
      videoModes: [],
      audioTasks: ["text2audio", "dubbing", "separation"],
      outputFormats: ["mp3", "wav"],
      referencesAllowed: true,
      voiceLibrary: {
        provider: "seed" as const,
        connectionId: "seed",
        requiresTranscript: false,
        acceptsTranscript: true,
        requiresReferenceAudio: false,
        canDelete: true,
        supportsUploadedVoices: false,
        referenceEmbeddingDimension: null,
        maxBytes: 1000000,
        formats: ["wav"],
        minSeconds: null,
        maxSeconds: null,
      },
    }),
    url: "https://ark.cn-beijing.volces.com/api/v3",
    protocol: "volcengine" as const,
    modelId: "doubao-seed-audio-1-5-261128",
  };
  const dubbing = {
    ...generationDefaults("audio"),
    modelConfigId: model.id,
    prompt: "",
    audioMode: "unified" as const,
    audioTask: "dubbing" as const,
    targetLanguage: "en",
    voiceName: undefined,
    voiceSelection: {
      connectionId: "seed",
      voiceId: "zh_female_vv_uranus_bigtts",
      source: "builtin" as const,
      name: "Vivi（中文女声）",
      hasReferenceAudio: false,
      embeddingDim: null,
      refText: null,
    },
  };
  assert.match(backendBlocker(dubbing, [], [model])!, /翻配需要连接一段视频/);
  assert.equal(
    backendBlocker(
      { ...dubbing, videoUrl: "https://cdn.example/clip.mp4" },
      [],
      [model],
    ),
    null,
  );
  assert.match(
    backendBlocker({ ...dubbing, videoUrl: "ftp://cdn.example/clip.mp4" }, [], [model])!,
    /公开视频链接需为 http/,
  );
  assert.equal(
    backendBlocker(
      { ...dubbing, videoUrl: "https://cdn.example/clip.mp4" },
      [media("video")],
      [model],
    ),
    null,
  );
  assert.equal(
    backendBlocker(
      {
        ...dubbing,
        videoUrl: undefined,
        prompt: "“你好。”",
        audioTask: "text2audio",
        voiceName: "zh_female_vv_uranus_bigtts",
      },
      [],
      [model],
    ),
    null,
  );
});


test("first-frame local model maps a single image to first-last mode", () => {
  const local = config("video", {
    profile: "comfyui-h3", allowedKinds: ["text", "image"], maxImages: 2,
    videoModes: ["first_frame"], frameRoles: ["first_frame", "last_frame"],
  });
  local.protocol = "comfyui";
  local.modelId = "minimax-h3-lite";
  local.localCapabilities = ["t2v", "i2v", "flf2v"];
  const settings = serviceGenerationSettings({
    ...generationDefaults("video"), modelConfigId: local.id, videoMode: "reference", prompt: "fox",
  }, local);
  assert.equal(settings.videoMode, "first-last");
  assert.equal(backendBlocker(settings, [media("image")], [local]), null);
});

test("HappyWan accepts image and audio guides during edits only, not extensions", () => {
  const model = { ...config("video", {
    profile: "happywan", maxVideos: 10, videoModes: ["edit", "extend"],
  }), protocol: "happywan_video" as const, modelId: "happywan" };
  for (const guide of [media("image"), media("audio")]) {
    assert.equal(backendReferenceIssue(guide, video({ videoMode: "edit" }), model), null);
    assert.ok(backendReferenceIssue(guide, video({ videoMode: "extend" }), model));
  }
});
