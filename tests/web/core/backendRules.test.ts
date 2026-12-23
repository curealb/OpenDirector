import assert from "node:assert/strict";
import test from "node:test";
import {
  createDocument,
  createNode,
  type CanvasNode,
  DEFAULT_SETTINGS,
  type GenerationSettings,
} from "../../../apps/web/src/features/providers/model.ts";
import { generationDefaults, GENERATION_RATIOS } from "../../../apps/web/src/features/canvas/generationCatalog.ts";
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
  serviceVideoSettings,
  type ModelConfig,
  canvasReferenceRole,
  MUSIC_SECONDS,
  backendAspectRatios,
  backendModel,
  isMusicModel,
  isScoreModel,
  modelLabel,
  serviceAudioSettings,
  serviceVoice,
} from "../../../apps/web/src/backend/rules.ts";
import { failedAvailability } from "../../../apps/web/src/backend/availability.ts";
import { setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";
import { CONTENT_LIMIT, validContent } from "../../../apps/web/src/features/assistant/chatReferenceContent.ts";
import { FRAME_IMAGE_LIMIT } from "../../../apps/web/src/features/canvas/frameReferences.ts";
import {
  RULE_DERIVATION_VECTORS,
  RULE_FACTS,
  durationMatches,
  aspectRatioChoices,
  bailianUrlParts,
  effectiveVideoMode,
  generateAudioOptions,
  referenceByteLimit,
  promptOptionalWithMedia,
  resolutionChoices,
} from "../../../apps/web/src/contracts/ruleFacts.generated.ts";
import { assistant as enAssistant } from "../../../apps/web/src/i18n/messages/en-US/assistant.ts";
import { errors as enErrors } from "../../../apps/web/src/i18n/messages/en-US/errors.ts";
import { assistant as zhAssistant } from "../../../apps/web/src/i18n/messages/zh-CN/assistant.ts";
import { errors as zhErrors } from "../../../apps/web/src/i18n/messages/zh-CN/errors.ts";
import { readFileSync } from "node:fs";
import type {
  CanvasItem,
  CanvasItemBase,
  CommandInput,
  ImageCanvasItemInput,
  ProjectSnapshot,
  TimelineDocument,
} from "../../../apps/web/src/contracts/index.ts";
import { sameJsonValue } from "../../../apps/web/src/backend/sameJsonValue.ts";

// Backend Rules
{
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

  test("Muse clears frame selections and checks source videos and guides by mode", () => {
    const muse = { ...config("video", {
      profile: "higgsfield-muse-video-2.0", allowedKinds: ["text", "video", "image", "audio"],
      maxImages: 20, maxAudios: 5, maxVideos: 6, aspectRatios: ["16:9", "3:4"],
      videoModes: ["reference", "edit", "extend", "first_frame"], frameRoles: [], generateAudioOptions: [true],
      videoCapabilities: { outputs: [{ resolution: "720P", durations: [4, 10, 30] }], defaultResolution: "720P", defaultDuration: 10, dimensionStep: 2 },
      outputResolutions: ["720P"],
    }), protocol: "higgsfield_open" as const, modelId: "meta/muse-video-2.0" };
    assert.equal(newNodeGenerationSettings("video", [muse]).durationSeconds, 10);
    const next = serviceGenerationSettings(video({
      modelConfigId: muse.id, videoMode: "first-last", firstFrameNodeId: "old", audioEnabled: false, resolution: "1080P",
    }), muse, [], true);
    assert.equal(next.firstFrameNodeId, undefined);
    assert.equal(next.resolution, "720P");
    assert.equal(next.audioEnabled, true);
    assert.equal(backendBlocker(next, [], [muse]), null);
    assert.equal(next.videoMode, "reference");
    const image = media("image"), audio = media("audio");
    const videos = Array.from({ length: 6 }, () => media("video"));
    const source = videos[0]!;
    assert.equal(backendBlocker(next, [image, audio, source], [muse]), null);
    assert.ok(backendBlocker(next, videos, [muse]));
    const edit = serviceGenerationSettings({ ...next, videoMode: "edit", aspectRatio: "3:4" }, muse);
    assert.equal(edit.aspectRatio, "3:4");
    assert.equal(backendBlocker(edit, [source, image], [muse]), null);
    assert.ok(backendBlocker(edit, [image], [muse]));
    assert.ok(backendBlocker(edit, [source, audio], [muse]));
    assert.ok(backendBlocker(edit, videos.slice(0, 2), [muse]));
    const extend = serviceGenerationSettings({ ...edit, videoMode: "extend" }, muse);
    assert.equal(extend.aspectRatio, "auto");
    assert.equal(backendBlocker(extend, [...videos, image, audio], [muse]), null);
    assert.ok(backendBlocker(extend, [image, audio], [muse]));
    assert.ok(backendBlocker(extend, [...videos, media("video")], [muse]));
  });

  test("Backend Rules — MAGI-2 keeps ordinary image references, optional media prompts and native clip budgets", () => {
    // MAGI-2 keeps ordinary image references, optional media prompts and native clip budgets
    {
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
    }
    // keyframe pictures share the request byte budget but not the reference counts
    {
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
    }
    // SAM stays tool-only in both media categories and legacy vision configurations
    {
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
    }
    // depth models serve depth capture only, never generation
    {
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
    }
    // text-only reference requests become text-to-video
    {
      const settings = video({ videoMode: "reference" });
      assert.equal(backendVideoMode(settings, []), "first_frame");
      const image = media("image");
      const references = backendReferences(settings, [image], h3);
      assert.equal(backendVideoMode(settings, references), "reference");
      assert.equal(backendBlocker(settings, [image], [h3]), null);
    }
  });

  test("Backend Rules — video / backendBlocker", () => {
    // a connected text reference implicitly supplies a blank image or video prompt
    {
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
    }
    // subjects supply compatible real resources and retain source identity for evidence
    {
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
    }
    // continuation needs exactly one previous clip and keeps it out of video references
    {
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
    }
    // first-frame mode submits only the chosen frame and rejects a last frame
    {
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
    }
  });

  test("Backend Rules — input rules bound references, duration and model availability", () => {
    // input rules bound references, duration and model availability
    {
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
    }
    // service settings survive the persistence boundary
    {
      assert.equal(
        isGenerationSettings(video({ videoMode: "continuation" })),
        true,
      );
      assert.equal(isGenerationSettings(video({ modelConfigId: "" })), false);
    }
    // service results without a canvas source are placed right of the content
    {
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
    }
    // FastH3 preserves supported reference mode for text-only generation
    {
      const fast = {
        ...h3,
        inputRules: { ...h3.inputRules, videoModes: ["reference" as const] },
      };
      const settings = video({ videoMode: "reference" });
      assert.equal(backendVideoMode(settings, [], fast), "reference");
      assert.equal(backendBlocker(settings, [], [fast]), null);
    }
    // reading service keeps unsupported kinds distinct from unused allowed references
    {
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
    }
  });

  test("Backend Rules — config / backendBlocker", () => {
    // structure control sends exactly one video as the control and keeps it out of video references
    {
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
    }
    {
      const model = { ...config("video", {
        profile: "sandai-magi-2", allowedKinds: ["text", "image", "video", "audio"], maxImages: 10,
        maxVideos: 5, maxAudios: 5, videoModes: ["first_frame", "reference"], frameRoles: ["first_frame", "last_frame"],
      }), protocol: "sandai_magi" as const };
      const image = media("image");
      const settings = video({ videoMode: "first-last", prompt: "", modelConfigId: model.id, firstFrameNodeId: image.id });
      assert.equal(serviceVideoSettings(settings, model, [image]).videoMode, "first-last");
      assert.equal(backendBlocker(settings, [image], [model]), null);
      const reference = { ...settings, videoMode: "reference" as const, firstFrameNodeId: undefined };
      assert.equal(backendBlocker(reference, [image], [model]), null);
      assert.equal(backendBlocker({ ...reference, referenceMediaUrls: [
        { kind: "audio", url: "https://example.org/music.mp3" },
      ] }, [], [model]), null);
      assert.ok(backendBlocker(reference, [], [model]));
      assert.ok(backendBlocker({ ...settings, firstFrameNodeId: undefined, lastFrameNodeId: image.id }, [image], [model]));
      assert.ok(backendBlocker({ ...settings, referenceMediaUrls: [{ kind: "image", url: "https://example.org/a.png" }] }, [image], [model]));
    }
    // OpenDev local images require upload credentials and share the linked-image budget
    {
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
    }
    // a unified speech model defaults to the unified mode and keeps it
    {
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
    }
  });

  test("Backend Rules — config / generationDefaults", () => {
    // Seed Audio keeps a reusable voice and clears fields that do not apply
    {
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
    }
    // Seed Audio dubbing accepts a public link instead of a connected video
    {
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
    }
    // first-frame local model maps a single image to first-last mode
    {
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
    }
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
}

// Rule Facts
{
  const derivations = {
    aspectRatioChoices,
    resolutionChoices,
    bailianUrlParts,
    effectiveVideoMode,
    generateAudioOptions,
    referenceByteLimit,
    promptOptionalWithMedia,
  };

  function mentions(text: string, value: number) {
    const digits = String(value);
    const grouped = digits.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    return text.includes(digits) || text.includes(grouped);
  }

  for (const vector of RULE_DERIVATION_VECTORS) {
    test(`generated derivation matches ${vector.name}`, () => {
      const derive = derivations[vector.fn] as (input: never) => unknown;
      assert.deepEqual(derive(vector.input as never), vector.expected);
    });
  }

  test("Rule Facts — frontend modules read shared limits instead of declaring them", () => {
    // frontend modules read shared limits instead of declaring them
    {
      assert.equal(MUSIC_SECONDS.min, RULE_FACTS.musicSecondsMin);
      assert.equal(MUSIC_SECONDS.max, RULE_FACTS.musicSecondsMax);
      assert.equal(MUSIC_SECONDS.initial, RULE_FACTS.musicSecondsInitial);
      assert.equal(FRAME_IMAGE_LIMIT, RULE_FACTS.frameImageLimit);
      assert.deepEqual([...GENERATION_RATIOS], [...RULE_FACTS.videoAspectRatios]);
      assert.equal(CONTENT_LIMIT, RULE_FACTS.promptMaxLength);
      assert.equal(new RegExp(RULE_FACTS.serviceVoicePattern).test("Voice.1"), true);
      assert.equal(new RegExp(RULE_FACTS.serviceVoicePattern).test("动漫海绵"), false);
    }
    // structured chat content preserves more than 64 references
    {
      const refs = Array.from({ length: 70 }, (_, index) => ({
        type: "reference" as const, assetId: `asset-${index}`, name: `Asset ${index}`,
      }));
      assert.equal(validContent([{ type: "text", text: "Generate a video" }, ...refs]), true);
    }
    // visible copy mentions the shared limits
    {
      for (const text of [
        zhAssistant["assistant.reference.limit"],
        enAssistant["assistant.reference.limit"],
      ]) {
        assert.equal(mentions(text, RULE_FACTS.promptMaxLength), true);
      }
      assert.equal(
        mentions(zhErrors["errors.rules.lyricsLimit"], RULE_FACTS.lyricsMaxLength),
        true,
      );
      assert.equal(
        mentions(enErrors["errors.rules.lyricsLimit"], RULE_FACTS.lyricsMaxLength),
        true,
      );
      assert.equal(
        mentions(
          zhErrors["errors.connection.frameCapacity"],
          RULE_FACTS.frameImageLimit,
        ),
        true,
      );
      assert.equal(
        mentions(
          enErrors["errors.connection.frameCapacity"],
          RULE_FACTS.frameImageLimit,
        ),
        true,
      );
    }
    // one function assigns persisted reference roles from canvas slots
    {
      const settings = {
        videoMode: "first-last" as const,
        firstFrameNodeId: "first",
        lastFrameNodeId: "last",
      };
      assert.equal(
        canvasReferenceRole(
          { videoMode: "continuation" },
          "video",
          { binding: "follow_current", source: { id: "clip" } },
        ),
        "continuation",
      );
      assert.equal(
        canvasReferenceRole(
          { videoMode: "continuation" },
          "image",
          { binding: "follow_current", source: { id: "still" } },
        ),
        "reference",
      );
      assert.equal(
        canvasReferenceRole(settings, "image", {
          binding: "follow_current",
          source: { id: "first" },
        }),
        "first_frame",
      );
      assert.equal(
        canvasReferenceRole(
          { videoMode: "first-last" },
          "image",
          { binding: "pinned", role: "last_frame", source: { assetId: "asset" } },
        ),
        "last_frame",
      );
      assert.equal(
        canvasReferenceRole(settings, "text", {
          binding: "follow_current",
          source: { id: "note" },
        }),
        "reference",
      );
    }
    // fractional video duration follows the published capability
    {
      assert.equal(durationMatches(6.583333, [4, 15], true), true);
      assert.equal(durationMatches(6.583333, [4, 15]), false);
      assert.equal(durationMatches(15.001, [4, 15], true), false);
      assert.deepEqual(resolutionChoices({
        kind: "video", videoMode: "reference", hasImageReference: false,
        imageOutputs: [], outputResolutions: ["480P"], referenceImageResolutions: null,
        durationSeconds: 6.583333, fractionalDuration: true,
        capabilityOutputs: [{ resolution: "480P", durations: [4, 15] }],
      }), ["auto", "480P"]);
    }
  });

  test("Rule Facts — HappyWan controls round-trip through saved canvas settings", () => {
    // HappyWan controls round-trip through saved canvas settings
    {
      const settings = {
        ...DEFAULT_SETTINGS, mode: "video" as const, videoMode: "extend" as const,
        videoAutoDuration: true, videoOutputFormat: "mov" as const, returnLastFrame: true,
      };
      assert.equal(isGenerationSettings(settings), true);
      assert.deepEqual(copyGenerationSettings(settings), settings);
    }
    // extended video prompt limits do not change the default chat limit
    {
      const text = "x".repeat(52_000);
      assert.equal(validContent([{ type: "text", text }]), false);
      assert.equal(validContent([{ type: "text", text }], RULE_FACTS.videoPromptMaxLength), true);
      assert.equal(validContent([{ type: "text", text: text + "x" }], RULE_FACTS.videoPromptMaxLength), false);
    }
  });
}

// Rules Derivation
{
  setActiveLocale("zh-CN");

  const model = (
    kind: ModelConfig["kind"],
    patch: Partial<ModelConfig> = {},
    rules: Partial<ModelConfig["inputRules"]> = {},
  ): ModelConfig => {
    const { inputRules: rulePatch, id, ...rest } = patch;
    return {
      id: id ?? `${kind}-config`,
      kind,
      url: "http://127.0.0.1:8010/v1",
      modelId: "org/fixture-model",
      connectionType: "self_hosted",
      protocol: "openai",
      authMode: "none",
      ...rest,
      inputRules: {
        profile: "fixture",
        allowedKinds: ["text", "image", "video", "audio"],
        maxImages: 2,
        maxVideos: 1,
        maxAudios: 1,
        videoModes: ["first_frame", "reference"],
        ...rules,
        ...rulePatch,
      },
    };
  };

  const media = (kind: "image" | "video" | "audio" | "text"): CanvasNode =>
    createNode(
      kind,
      { x: 0, y: 0 },
      kind === "text"
        ? { text: "旁白" }
        : { src: `data:${kind}/x;base64,AA==`, assetState: "ready" },
    );

  const settings = (
    mode: GenerationSettings["mode"],
    patch: Partial<GenerationSettings> = {},
  ): GenerationSettings => ({
    ...generationDefaults(mode),
    modelConfigId: `${mode}-config`,
    prompt: "灯塔",
    resolution: "auto",
    aspectRatio: "auto",
    ...patch,
  });

  test("Rules Derivation — model / settings", () => {
    // model identity, voice ids, and audio role follow the published configuration
    {
      const music = model("audio", {
        id: "music",
        modelId: "m-a-p/YuE2-3B",
        protocol: "vllm_omni_music",
      });
      const speech = model("audio", { id: "speech", modelId: "tts" });
      assert.equal(modelLabel(music), "YuE2-3B");
      assert.equal(modelLabel({ modelId: "bare" }), "bare");
      assert.equal(modelLabel({ modelId: "org/" }), "org/");
      assert.equal(backendModel(settings("audio", { modelConfigId: "" }), [music]), undefined);
      assert.equal(backendModel(settings("audio", { modelConfigId: "missing" }), [music]), undefined);
      assert.equal(backendModel(settings("audio", { modelConfigId: "music" }), [speech, music]), music);
      assert.equal(serviceVoice({ voiceName: "Voice.1" }), "Voice.1");
      assert.equal(serviceVoice({ voiceName: "a".repeat(64) }), "a".repeat(64));
      assert.equal(serviceVoice({ voiceName: "a".repeat(65) }), undefined);
      assert.equal(serviceVoice({ voiceName: "动漫海绵" }), undefined);
      assert.equal(serviceVoice({ voiceName: "has space" }), undefined);
      assert.equal(serviceVoice({}), undefined);

      const image = settings("image");
      assert.equal(serviceAudioSettings(image, music), image);
      const short = settings("audio", { modelConfigId: "music", durationSeconds: 5 });
      assert.equal(serviceAudioSettings(short, music).audioCreationType, "music");
      assert.equal(serviceAudioSettings(short, music).durationSeconds, MUSIC_SECONDS.initial);
      const kept = settings("audio", { modelConfigId: "music", durationSeconds: 40 });
      assert.equal(serviceAudioSettings(kept, music).durationSeconds, 40);
      assert.equal(serviceAudioSettings(short, speech).audioCreationType, "audio");
      assert.equal(serviceAudioSettings(short, speech).durationSeconds, 5);
      assert.equal(isMusicModel(music), true);
      assert.equal(isMusicModel(speech), false);
      assert.equal(isScoreModel({ kind: "audio", protocol: "vllm_omni_score" }), true);
      assert.equal(isScoreModel(music), false);
    }
    // changing models clears choices the new adapter does not publish
    {
      const image = model("image", { id: "image" }, {
        imageOutputs: [{ aspectRatio: "1:1", size: "1024x1024" }],
        videoModes: [],
        allowedKinds: ["text"],
        maxImages: 0,
      });
      const changed = serviceGenerationSettings(
        settings("image", {
          modelConfigId: image.id,
          imagePreset: "product-views",
          voiceName: "音色",
          aspectRatio: "16:9",
          resolution: "2K",
        }),
        image,
        [],
        true,
      );
      assert.equal(changed.imagePreset, "none");
      assert.equal(changed.voiceName, undefined);
      assert.equal(changed.aspectRatio, "auto");
      assert.equal(changed.resolution, "auto");
      const kept = serviceGenerationSettings(
        settings("image", { modelConfigId: image.id, voiceName: "Voice.1" }),
        image,
        [],
        true,
      );
      assert.equal(kept.voiceName, "Voice.1");
    }
    // reference checks reject empty, missing, and frame-incompatible sources
    {
      const video = model("video", { id: "video" });
      const videoSettings = settings("video", { modelConfigId: video.id });
      const empty = createNode("text");
      assert.match(backendReferenceIssue(empty, videoSettings, video)!, /文本节点为空/);
      const foreign = model("video", { id: "video" }, { allowedKinds: ["image"] });
      assert.match(
        backendReferenceIssue(media("text"), videoSettings, foreign)!,
        /不接收文本/,
      );
      const lost = createNode("image", undefined, { src: "data:image/png;base64,AA==", assetState: "missing" });
      assert.match(backendReferenceIssue(lost, videoSettings, video)!, /丢失/);
      assert.match(backendReferenceIssue(createNode("group"), videoSettings, video)!, /不接收此类/);
      const frames = settings("video", { modelConfigId: video.id, videoMode: "first-last" });
      assert.match(backendReferenceIssue(media("video"), frames, video)!, /视频或音频/);
      assert.match(backendReferenceIssue(media("audio"), frames, video)!, /视频或音频/);
    }
    // derived video mode and ratios follow the adapter, not the requested label
    {
      const referenceOnly = model("video", { id: "video" }, { videoModes: ["reference"] });
      const requested = settings("video", { modelConfigId: referenceOnly.id, videoMode: "reference" });
      assert.equal(backendVideoMode(requested, [], referenceOnly), "reference");
      assert.equal(
        backendVideoMode(
          settings("video", { videoMode: "continuation" }),
          [],
          referenceOnly,
        ),
        "continuation",
      );
      assert.equal(
        backendVideoMode(settings("video", { videoMode: "first-last" }), [], referenceOnly),
        "first_frame",
      );
      const volcengine = model("video", {
        id: "video",
        protocol: "volcengine",
        inputRules: {
          profile: "volcengine",
          allowedKinds: ["text", "image"],
          maxImages: 1,
          maxVideos: 0,
          maxAudios: 0,
          videoModes: ["reference"],
        },
      });
      assert.deepEqual(
        backendAspectRatios(settings("video", { videoMode: "continuation" }), volcengine),
        ["auto"],
      );
      assert.ok(
        backendAspectRatios(settings("video", { videoMode: "reference" }), volcengine).includes(
          "16:9",
        ),
      );
    }
  });

  test("Rules Derivation — submission blockers name the rule that fails before a request is sent", () => {
    // submission blockers name the rule that fails before a request is sent
    {
      const image = model("image", { id: "image" }, { videoModes: [] });
      const video = model("video", { id: "video" });
      assert.match(
        backendBlocker(settings("image", { modelConfigId: video.id }), [], [video])!,
        /类型与节点不符/,
      );
      assert.match(
        backendBlocker(
          settings("image", { modelConfigId: image.id, imagePreset: "product-views" }),
          [],
          [image],
        )!,
        /三视图/,
      );
      const music = model("audio", {
        id: "music",
        protocol: "vllm_omni_music",
        inputRules: {
          profile: "music",
          allowedKinds: ["text"],
          maxImages: 0,
          maxVideos: 0,
          maxAudios: 0,
          videoModes: [],
        },
      });
      const composing = serviceGenerationSettings(
        settings("audio", { modelConfigId: music.id, prompt: "钢琴" }),
        music,
        [],
        true,
      );
      assert.match(
        backendBlocker({ ...composing, lyrics: "词".repeat(5001) }, [], [music])!,
        /5000/,
      );
      const speech = model("audio", { id: "speech" });
      assert.match(
        backendBlocker(
          settings("audio", { modelConfigId: speech.id, audioCreationType: "music" }),
          [],
          [speech],
        )!,
        /文本朗读/,
      );
      assert.match(
        backendBlocker(
          settings("audio", {
            modelConfigId: speech.id,
            audioMode: "tts",
            voiceName: "bad voice",
          }),
          [],
          [speech],
        )!,
        /音色标识/,
      );
      const first = media("image");
      assert.match(
        backendBlocker(
          settings("video", {
            modelConfigId: video.id,
            videoMode: "first-last",
            firstFrameNodeId: first.id,
          }),
          [],
          [video],
        )!,
        /首帧素材/,
      );
    }
    // reference budgets count each source once and skip continuation clips
    {
      const image = model("image", { id: "image" }, {
        imageBytes: 20,
        requestBytes: 12,
        maxImages: 4,
        videoModes: [],
      });
      const photo = createNode("image", undefined, { src: "picture", byteSize: 8 });
      assert.equal(referenceBudgetIssue([photo, photo], image), null);
      const other = createNode("image", undefined, { src: "other", byteSize: 8 });
      assert.match(referenceBudgetIssue([photo, other], image)!, /预算/);
      photo.data.byteSize = 1;
      other.data.byteSize = 1;
      const limited = model("image", { id: "limited" }, {
        imageBytes: 20,
        requestBytes: 12,
        maxImages: 1,
        videoModes: [],
      });
      assert.match(referenceBudgetIssue([photo, other], limited)!, /数量/);

      const agent = model("agent", { id: "agent" }, { maxImages: 0, maxVideos: 0 });
      const clip = createNode("video", undefined, { src: "clip", byteSize: 4 });
      assert.equal(referenceBudgetIssue([clip], agent), null);
      assert.match(referenceBudgetIssue([photo], agent)!, /数量/);

      const video = model("video", { id: "video" }, {
        videoBytes: 1,
        videoModes: ["continuation"],
        maxVideos: 1,
      });
      const previous = createNode("video", undefined, {
        src: "data:video/mp4;base64,AA==",
        assetState: "ready",
        byteSize: 20,
      });
      assert.match(referenceBudgetIssue([previous], video)!, /大小限制/);
      assert.equal(
        referenceBudgetIssue(
          [previous],
          video,
          settings("video", { modelConfigId: video.id, videoMode: "continuation" }),
        ),
        null,
      );

      const novel = createNode("text", undefined, { text: "字".repeat(70_000) });
      const textModel = model("image", { id: "image" }, { maxImages: 0 });
      assert.match(referenceBudgetIssue([novel], textModel)!, /大小限制/);
    }
  });
}

// Creation Contracts
{
  // Compile-time checks exercise the generated inheritance and both discriminators.
  const emptyImage: ImageCanvasItemInput = {
    id: "00000000-0000-0000-0000-000000000053",
    projectId: "00000000-0000-0000-0000-000000000001",
    kind: "image",
    binding: { role: "empty" },
  };
  const invalidImage: ImageCanvasItemInput = {
    ...emptyImage,
    // @ts-expect-error Image nodes cannot directly bind an editor document.
    binding: { role: "editor", objectRef: { id: "editor", kind: "timeline" } },
  };
  const invalidCommand: CommandInput = {
    commandId: "command",
    projectId: "project",
    type: "canvas.update",
    // @ts-expect-error Role changes are not presentation updates.
    payload: { itemId: "item", role: "generation" },
  };
  void invalidImage;
  void invalidCommand;

  function label(item: CanvasItem): string {
    const base: CanvasItemBase = item;
    if (item.kind === "timeline") {
      return `${base.title}:${item.binding.objectRef.kind}`;
    }
    if (item.kind === "image" && item.binding.role === "material") {
      return item.binding.objectRef.assetId;
    }
    return base.kind;
  }

  test("Creation Contracts — Python-normalized project retains typed editor and media relationships", () => {
    // Python-normalized project retains typed editor and media relationships
    {
      // This fixture is parsed and compared to its Python source in test_creation_contracts.py.
      // TypeScript alone does not validate untrusted JSON; the Python boundary does.
      const project = JSON.parse(
        readFileSync(
          new URL("../../fixtures/creation-project.json", import.meta.url),
          "utf8",
        ),
      ) as ProjectSnapshot;
      assert.equal(new Set(project.canvasItems.map((item) => item.kind)).size, 11);
      const timeline = project.editorDocuments.find(
        (doc): doc is TimelineDocument => doc.kind === "timeline",
      );
      assert.ok(timeline);
      assert.equal(timeline.data.tracks[1].clips[0].start, 1);
      assert.equal(timeline.data.tracks[1].clips[0].outPoint, 4);
      assert.ok(project.canvasItems.map(label).includes(":timeline"));
      assert.equal(project.jobs[0].inputSnapshot.spec.currentResultId, null);
      assert.equal(
        project.generationSpecs[0].currentResultId,
        project.results[0].id,
      );
    }
    // schema publishes the same command for HTTP and Agent adapters
    {
      const schema = JSON.parse(
        readFileSync(
          new URL("../../../apps/web/src/contracts/creation.schema.json", import.meta.url),
          "utf8",
        ),
      );
      const input = schema.input.$defs;
      assert.equal(
        input.GenerationSubmitCommand.properties.type.const,
        "generation.submit",
      );
      assert.equal(input.GenerationSubmit.properties.specId.format, "uuid");
      assert.equal(
        input.CanvasShow.properties.item.discriminator.propertyName,
        "kind",
      );
      assert.equal(
        input.ImageCanvasItem.properties.binding.discriminator.propertyName,
        "role",
      );
      assert.equal(input.ModelSnapshot.additionalProperties, false);
      assert.equal(input.ModelSnapshot.properties.apiKey, undefined);
      assert.equal(
        input.ModelConfigWrite.properties.apiKey.anyOf[0].writeOnly,
        true,
      );
    }
    // text output fields stay optional for pre-text commits and reference immutable file assets
    {
      const schema = JSON.parse(
        readFileSync(
          new URL("../../../apps/web/src/contracts/creation.schema.json", import.meta.url),
          "utf8",
        ),
      );
      for (const mode of ["input", "output"]) {
        const defs = schema[mode].$defs;
        assert.ok(!defs.TimelineData.required.includes("fonts"));
        assert.ok(!defs.TimelineData.required.includes("overlays"));
        assert.equal(
          defs.TimelineTextOverlay.properties.sourceAsset.anyOf[0].$ref,
          "#/$defs/AssetRef",
        );
        assert.equal(
          defs.TimelineFontResource.properties.asset.$ref,
          "#/$defs/AssetRef",
        );
        assert.equal(defs.TimelineTextOverlay.properties.src, undefined);
      }
    }
  });
}

// Same Json Value
{
  /** What the previous implementation compared: the serialized text. */
  function serialized(value: unknown): string {
    try {
      return `text:${String(JSON.stringify(value))}`;
    } catch (error) {
      return `threw:${(error as Error).name}`;
    }
  }

  /** Deterministic PRNG so a failure is reproducible from its seed. */
  function random(seed: number) {
    let state = seed >>> 0;
    return () => {
      state = (state * 1664525 + 1013904223) >>> 0;
      return state / 0x100000000;
    };
  }

  const scalars = [
    null,
    0,
    -0,
    1,
    -1,
    1.5,
    1e21,
    Number.NaN,
    Number.POSITIVE_INFINITY,
    true,
    false,
    "",
    "a",
    "图片",
    'quote" and \\ backslash',
    "\n\t\u0000",
    "\ud800",
    // Strings that spell another type: a comparator that reads "1" as 1, or
    // "null" as null, silently treats a real change as no change.
    "1",
    "0",
    "-0",
    "1.5",
    "1e+21",
    "true",
    "false",
    "null",
    "undefined",
    undefined,
  ];

  /** Random JSON-ish value; `hole` inserts a sparse array slot. */
  function value(next: () => number, depth: number): unknown {
    const roll = next();
    if (depth <= 0 || roll < 0.55)
      return scalars[Math.floor(next() * scalars.length)];
    if (roll < 0.8) {
      const length = Math.floor(next() * 4);
      const items: unknown[] = [];
      for (let index = 0; index < length; index++)
        items.push(next() < 0.1 ? undefined : value(next, depth - 1));
      return items;
    }
    const record: Record<string, unknown> = {};
    const count = Math.floor(next() * 4);
    for (let index = 0; index < count; index++)
      record[`key${Math.floor(next() * 5)}`] = value(next, depth - 1);
    return record;
  }

  /** A copy that differs in at most one property, order or omitted member. */
  function variant(next: () => number, input: unknown): unknown {
    if (input === null || typeof input !== "object") {
      return next() < 0.5 ? input : scalars[Math.floor(next() * scalars.length)];
    }
    if (Array.isArray(input)) {
      const copy = input.slice();
      if (next() < 0.3) copy.push(value(next, 0));
      if (next() < 0.3 && copy.length) copy[0] = value(next, 0);
      if (next() < 0.2) copy.length = Math.max(0, copy.length - 1);
      return copy;
    }
    const entries = Object.entries(input as Record<string, unknown>);
    if (next() < 0.25 && entries.length > 1) {
      const reordered = entries.slice().reverse();
      return Object.fromEntries(reordered);
    }
    if (next() < 0.25) {
      return Object.fromEntries(entries.filter((_, index) => index > 0));
    }
    const mutated = Object.fromEntries(entries);
    if (entries.length && next() < 0.5) {
      const key = entries[Math.floor(next() * entries.length)]![0];
      mutated[key] = value(next, 0);
    }
    return mutated;
  }

  test("Same Json Value — sameJsonValue", () => {
    // matches JSON.stringify on randomized structures
    {
      const next = random(20261107);
      let equal = 0;
      for (let round = 0; round < 4000; round++) {
        const subject = value(next, 2);
        const other = next() < 0.5 ? variant(next, subject) : value(next, 2);
        assert.equal(
          sameJsonValue(subject, other),
          serialized(subject) === serialized(other),
          `round ${round}: ${JSON.stringify(subject)} vs ${JSON.stringify(other)}`,
        );
        if (serialized(subject) === serialized(other)) equal++;
      }
      // Not vacuous: the sample must contain both outcomes.
      assert.ok(equal > 200, `only ${equal} equal pairs`);
    }
    // key order and omitted members read exactly like JSON.stringify
    {
      assert.equal(sameJsonValue({ a: 1, b: 2 }, { a: 1, b: 2 }), true);
      assert.equal(sameJsonValue({ a: 1, b: 2 }, { b: 2, a: 1 }), false);
      assert.equal(sameJsonValue({ a: 1 }, { a: 1, b: undefined }), true);
      assert.equal(sameJsonValue({ a: 1 }, { a: 1, b: () => 0 }), true);
      assert.equal(sameJsonValue({ a: 1 }, { a: 1, b: null }), false);
      assert.equal(sameJsonValue([1, undefined], [1, null]), true);
      assert.equal(sameJsonValue([, 1], [null, 1]), true);
      assert.equal(sameJsonValue([undefined], {}), false);
      assert.equal(sameJsonValue(NaN, null), true);
      assert.equal(sameJsonValue(0, -0), true);
      assert.equal(sameJsonValue(undefined, "undefined"), false);
      assert.equal(sameJsonValue("undefined", "undefined"), true);
    }
    // no value reads the same as another type that spells it
    {
      // Node and layer data mix numbers, strings and nulls under the same keys, so
      // conflating them would drop a real edit instead of persisting it.
      assert.equal(sameJsonValue(1, "1"), false);
      assert.equal(sameJsonValue(0, "0"), false);
      assert.equal(sameJsonValue(1.5, "1.5"), false);
      assert.equal(sameJsonValue(true, "true"), false);
      assert.equal(sameJsonValue(false, "false"), false);
      assert.equal(sameJsonValue(null, "null"), false);
      assert.equal(sameJsonValue({ opacity: 100 }, { opacity: "100" }), false);
      assert.equal(sameJsonValue({ text: null }, { text: "null" }), false);
      assert.equal(sameJsonValue({ fontSize: 24 }, { fontSize: 24 }), true);
    }
    // media-heavy documents compare without serializing them
    {
      const src = `data:image/png;base64,${"A".repeat(200_000)}`;
      const node = (title: string) => ({
        id: "node-1",
        data: { title, src, media: { width: 1, height: 2 } },
      });
      assert.equal(sameJsonValue(node("图片"), node("图片")), true);
      assert.equal(sameJsonValue(node("图片"), node("图片 2")), false);
    }
    // a toJSON hook or a cycle keeps the previous stringify behaviour
    {
      const dated = { at: new Date(0) };
      assert.equal(sameJsonValue(dated, { at: new Date(0) }), true);
      assert.equal(sameJsonValue(dated, { at: new Date(1) }), false);
      const cycle: Record<string, unknown> = {};
      cycle.self = cycle;
      const other: Record<string, unknown> = {};
      other.self = other;
      // Two distinct self-references cannot be compared without serializing.
      assert.throws(() => sameJsonValue(cycle, other), /circular|Converting/i);
    }
  });
}
