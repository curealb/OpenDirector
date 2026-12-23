import { getNodeGenerationSettings } from "../../../apps/web/src/features/canvas/generationSettings.ts";
import assert from "node:assert/strict";
import test from "node:test";
import {
  PROVIDER_PRESETS,
  discoveredModelSelection,
  matchingConnections,
  presetProtocol,
  protocolServiceUrl,
  providerLabel,
  providerOptions,
  providerPresetFor,
  randomModelChoice,
  servicePreset,
  needsObjectStorage,
} from "../../../apps/web/src/features/providers/providerPresets.ts";
import { PROTOCOL_OPTIONS, protocolLabel } from "../../../apps/web/src/features/canvas/modelProtocols.ts";
import {
  klingResolution,
  type ModelConfig,
  type ServiceModelConfig,
  backendBlocker,
  backendDurations,
  backendResolutions,
  serviceAudioSettings,
  serviceGenerationSettings,
  serviceVoice,
  backendAspectRatios,
} from "../../../apps/web/src/backend/rules.ts";
import { bailianBaseUrl, bailianCanonicalBase, bailianCanonicalRegion, bailianCompatibleUrl, bailianUrlRegion, bailianWorkspace, connectionUrlsMatch } from "../../../apps/web/src/features/canvas/bailianWorkspace.ts";
import { modelDescription } from "../../../apps/web/src/features/providers/modelDescriptions.ts";
import { getActiveLocale, setActiveLocale, translate } from "../../../apps/web/src/i18n/messages.ts";
import {
  checkBrandAssets,
  reviewedArtwork,
  validateBrands,
  validateAvatars,
} from "../../../apps/web/brandAssets.ts";
import approved from "../../../apps/web/src/assets/provider-logos/approved.json" with { type: "json" };
import sources from "../../../apps/web/src/features/providers/modelBrands.json" with { type: "json" };
import { modelBrand } from "../../../apps/web/src/features/providers/modelBrands.ts";
import { generationDefaults } from "../../../apps/web/src/features/canvas/generationCatalog.ts";
import { createNode } from "../../../apps/web/src/features/providers/model.ts";
import {
  applyModelResolution,
  newNodeGenerationSettings,
  resolveGenerationModel,
} from "../../../apps/web/src/features/providers/modelResolution.ts";
import { hasFirstCanvasModel } from "../../../apps/web/src/features/providers/firstRunModels.ts";
import { mergeLoadedStorage } from "../../../apps/web/src/features/providers/modelStorage.ts";
import type { ModelAvailability } from "../../../apps/web/src/contracts/generated.ts";
import type { Translate } from "../../../apps/web/src/i18n/I18nProvider";
import { rowMark, rowOutcome } from "../../../apps/web/src/features/providers/rowOutcome.ts";

// Provider Presets
test("Provider Presets — BigModel video uses its native endpoint and preserves its identity in both locales", () => {
  // BigModel video uses its native endpoint and preserves its identity in both locales
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "bigmodel-video")!;
    assert.ok(preset);
    assert.deepEqual(preset.kinds, ["video"]);
    assert.deepEqual(preset.modelsByKind, { video: ["cogvideox-3"] });
    assert.equal(preset.protocol, "bigmodel_video");
    assert.equal(preset.url, "https://open.bigmodel.cn/api/paas/v4");
    assert.equal(preset.authMode, "bearer");
    const previous = getActiveLocale();
    try {
      for (const [locale, name] of [["zh-CN", "智谱 BigModel 视频"], ["en-US", "Zhipu BigModel video"]] as const) {
        setActiveLocale(locale);
        assert.equal(providerOptions("video").find((item) => item.id === preset.id)?.name, name);
        assert.ok(!providerOptions("image").some((item) => item.id === preset.id));
        const model: ModelConfig = { ...preset, id: "saved-video", kind: "video", modelId: "cogvideox-3", url: `${preset.url}/`,
          inputRules: { profile: "bigmodel-cogvideox-3", allowedKinds: ["text", "image"], maxImages: 2,
            maxVideos: 0, maxAudios: 0, videoModes: ["first_frame"] } };
        assert.equal(providerPresetFor(model), preset.id);
        assert.equal(providerPresetFor({ ...model, kind: "image" }), "custom");
      }
    } finally { setActiveLocale(previous); }
  }
  // OpenAI compatible remains first in the image provider dropdown
  {
    assert.equal(providerOptions("image")[0]?.id, "custom");
  }
  // OpenDev video presets preserve MAGI-2, Seedance, and native Ark connections
  {
    const original = getActiveLocale();
    try {
      for (const [locale, group] of [["zh-CN", "OpenDev 视频"], ["en-US", "OpenDev video"]] as const) {
        setActiveLocale(locale);
        const options = providerOptions("video");
        assert.deepEqual(options.filter((item) => item.group === group).map((item) => item.optionLabel),
          ["MAGI-2", "Seedance"]);
      }
    } finally {
      setActiveLocale(original);
    }
    for (const [id, protocol, modelId, url] of [
      ["sandai-magi-2", "sandai_magi", "magi-2", "https://api.sandai.cn"],
      ["opendev-magi-2", "opendev_magi", "magi-2", "https://api.openai-next.com"],
      ["opendev-seedance", "volcengine", "doubao-seedance-2-0-260128", "https://api.openai-next.com/seedance/api/v3"],
      ["ark", "volcengine", "doubao-seedance-2.0", "https://ark.cn-beijing.volces.com/api/plan/v3"],
    ] as const) {
      const model: ModelConfig = { id: "saved-model", kind: "video", modelId, url: url + "/", protocol,
        connectionType: "api", authMode: "bearer",
        inputRules: { profile: "", allowedKinds: [], maxImages: 0, maxVideos: 0, maxAudios: 0, videoModes: [] } };
      assert.equal(providerPresetFor(model), id);
      assert.equal(PROVIDER_PRESETS.find((item) => item.id === id)?.url, url);
    }
  }
  // BigModel offers GLM-Image with a localized label and a persistent provider identity
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "bigmodel")!;
    assert.equal(preset.url, "https://open.bigmodel.cn/api/paas/v4");
    assert.equal(preset.protocol, "openai");
    assert.equal(preset.authMode, "bearer");
    assert.deepEqual(preset.modelsByKind, { image: ["glm-image"] });
    const previous = getActiveLocale();
    try {
      for (const [locale, name] of [["zh-CN", "智谱 BigModel"], ["en-US", "Zhipu BigModel"]] as const) {
        setActiveLocale(locale);
        assert.equal(providerOptions("image").find((item) => item.id === "bigmodel")?.name, name);
        assert.ok(!providerOptions("agent").some((item) => item.id === "bigmodel"));
      }
    } finally {
      setActiveLocale(previous);
    }
    const model: ModelConfig = { ...preset, id: "saved-bigmodel", kind: "image", modelId: "glm-image",
      url: `${preset.url}/`, inputRules: { profile: "bigmodel-glm-image", allowedKinds: ["text"],
        maxImages: 0, maxVideos: 0, maxAudios: 0, videoModes: [] } };
    assert.equal(providerPresetFor(model), "bigmodel");
    assert.equal(providerPresetFor({ ...model, url: "https://other.test/v1" }), "custom");
  }
  // provider presets separate official protocol from self-hosted model names
  {
    const official = PROVIDER_PRESETS.find((item) => item.id === "minimax-video")!;
    assert.equal(official.url, "https://api.minimax.cn/v2");
    assert.equal(official.protocol, "minimax_video_v2");
    assert.equal(official.authMode, "bearer");
    assert.deepEqual(official.modelsByKind?.video, ["MiniMax-H3", "MiniMax-H3-Highspeed", "MiniMax-H3-Lite", "MiniMax-H3-Max"]);
    const model: ServiceModelConfig = { ...official, id: "one", kind: "video", modelId: "MiniMax-H3", inputRules: { profile: "", allowedKinds: [], maxImages: 0, maxVideos: 0, maxAudios: 0, videoModes: [] } };
    assert.equal(providerPresetFor(model), "minimax-video");
    assert.equal(providerPresetFor({ ...model, connectionType: "self_hosted", protocol: "vllm_omni" }), "vllm-omni-video");
    assert.deepEqual(matchingConnections([{ ...model, providerId: "shared" }, { ...model, id: "two", providerId: "shared" }, { ...model, id: "three", providerId: "other" }], "video", { ...model, protocol: "minimax_video_v2", authMode: "bearer", apiKey: "" }).map((item) => item.id), ["one", "three"]);
  }
});

test("Provider Presets — MiniMax chat presets offer M4 and M3.1 Flash on both regional endpoints", () => {
  // MiniMax chat presets offer M4 and M3.1 Flash on both regional endpoints
  {
    const presets = [
      { id: "minimax-agent", url: "https://api.minimax.cn/v1", zh: "MiniMax（中国站）", en: "MiniMax (China)" },
      { id: "minimax-agent-global", url: "https://api.minimax.io/v1", zh: "MiniMax（国际站）", en: "MiniMax (Global)" },
    ];
    const previous = getActiveLocale();
    try {
      for (const { id, url, zh, en } of presets) {
        const preset = PROVIDER_PRESETS.find((item) => item.id === id);
        assert.ok(preset);
        assert.equal(preset.url, url);
        assert.deepEqual(preset.kinds, ["agent"]);
        assert.deepEqual(preset.modelsByKind, { agent: ["MiniMax-M4", "MiniMax-M3.1-Flash"] });
        assert.equal(preset.protocol, "openai");
        assert.equal(preset.authMode, "bearer");
        setActiveLocale("zh-CN");
        assert.equal(providerOptions("agent").find((item) => item.id === id)?.name, zh);
        setActiveLocale("en-US");
        assert.equal(providerOptions("agent").find((item) => item.id === id)?.name, en);
      }
    } finally {
      setActiveLocale(previous);
    }
  }
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "bailian-beijing");
    assert.ok(preset);
    assert.deepEqual(preset.kinds, ["agent", "image", "video", "audio"]);
    assert.deepEqual(preset.modelsByKind, {
      agent: ["qwen3.8-max"],
      image: ["qwen-image-3.0-pro", "qwen-image-3.0", "qwen-image-2.1-pro", "qwen-image-2.1-turbo"],
      video: ["happywan", "happywan-prime"],
      audio: ["qwen3-tts-flash"],
    });
    assert.equal(preset.url, "https://dashscope.aliyuncs.com/compatible-mode/v1");
    assert.equal(preset.connectionType, "api");
    assert.equal(preset.protocol, "openai");
    assert.equal(preset.authMode, "bearer");
    assert.equal(presetProtocol(preset, "agent"), "openai");
    assert.equal(presetProtocol(preset, "image"), "bailian_image");
    assert.equal(presetProtocol(preset, "video"), "happywan_video");
    assert.equal(presetProtocol(preset, "audio"), "bailian_audio");
    assert.equal(PROVIDER_PRESETS.some((item) => item.id === "bailian-video"), false);
    const previous = getActiveLocale();
    try {
      for (const [locale, label] of [["zh-CN", "阿里云百炼（北京）"], ["en-US", "Alibaba Cloud Model Studio (Beijing)"]] as const) {
        setActiveLocale(locale);
        for (const kind of ["agent", "image", "video", "audio"] as const) {
          assert.equal(providerOptions(kind).find((item) => item.id === preset.id)?.name, label);
        }
      }
    } finally {
      setActiveLocale(previous);
    }
  }
  {
    for (const path of ["", "/", "/compatible-mode/v1", "/apps/anthropic", "/api/v1"]) {
      assert.deepEqual(bailianWorkspace(`https://llm-example.cn-beijing.maas.aliyuncs.com${path}`), {
        id: "llm-example",
        region: "cn-beijing",
        url: "https://llm-example.cn-beijing.maas.aliyuncs.com/api/v1",
      });
    }
    const workspace = {
      id: "ws-example",
      region: "ap-southeast-1",
      url: "https://ws-example.ap-southeast-1.maas.aliyuncs.com/api/v1",
    };
    assert.deepEqual(bailianWorkspace("  HTTPS://WS-Example.AP-SOUTHEAST-1.maas.aliyuncs.com:443/compatible-mode/v1/  "), workspace);
    assert.deepEqual(bailianWorkspace(workspace.url), workspace);
    for (const [input, compatible, native] of [
      ["https://dashscope.aliyuncs.com/compatible-mode/v1", "https://dashscope.aliyuncs.com/compatible-mode/v1", "https://dashscope.aliyuncs.com/api/v1"],
      ["https://dashscope.aliyuncs.com/api/v1/", "https://dashscope.aliyuncs.com/compatible-mode/v1", "https://dashscope.aliyuncs.com/api/v1"],
      ["https://DASHSCOPE-INTL.aliyuncs.com:443", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "https://dashscope-intl.aliyuncs.com/api/v1"],
      ["https://dashscope-intl.aliyuncs.com/compatible-mode/v1//", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "https://dashscope-intl.aliyuncs.com/api/v1"],
    ] as const) {
      assert.equal(bailianCanonicalBase(input), compatible, input);
      assert.equal(bailianBaseUrl(input)?.workspace, null, input);
      assert.equal(bailianBaseUrl(input)?.url, native, input);
    }
    assert.deepEqual(bailianBaseUrl(workspace.url), { workspace, url: workspace.url });
    assert.equal(bailianCanonicalRegion("https://dashscope.aliyuncs.com/compatible-mode/v1"), "cn-beijing");
    assert.equal(bailianCanonicalRegion("https://dashscope-intl.aliyuncs.com/api/v1"), "ap-southeast-1");
    assert.equal(bailianCanonicalRegion(workspace.url), null);
    assert.equal(bailianCanonicalRegion("https://example.org/v1"), null);
    assert.equal(bailianUrlRegion(workspace.url), "ap-southeast-1");
    assert.equal(bailianUrlRegion("https://dashscope-intl.aliyuncs.com/compatible-mode/v1"), "ap-southeast-1");
    assert.equal(bailianUrlRegion("https://example.org/v1"), null);
    assert.equal(bailianCompatibleUrl(workspace.url),
      "https://ws-example.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1");
    assert.equal(bailianCompatibleUrl("https://dashscope-intl.aliyuncs.com"),
      "https://dashscope-intl.aliyuncs.com/compatible-mode/v1");
    for (const [saved, input, matches] of [
      ["https://dashscope.aliyuncs.com/compatible-mode/v1", "https://dashscope.aliyuncs.com/api/v1/", true],
      ["https://ws-example.cn-beijing.maas.aliyuncs.com/api/v1", "https://ws-example.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", true],
      ["https://ws-example.cn-beijing.maas.aliyuncs.com/api/v1", "https://ws-other.cn-beijing.maas.aliyuncs.com/api/v1", false],
      ["https://dashscope.aliyuncs.com/compatible-mode/v1", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", false],
      ["http://127.0.0.1:12345/v1", "http://127.0.0.1:12345/v2", false],
    ] as const) {
      assert.equal(connectionUrlsMatch(saved, input), matches, `${saved} vs ${input}`);
    }
  }
  // Model Studio rejects untrusted or unsupported workspace URLs
  {
    const host = "ws-example.cn-beijing.maas.aliyuncs.com";
    for (const input of [
      "", "ws-example", `http://${host}`, `https://${host}:8443`,
      `https://${host}.example.org`, `https://user:pass@${host}`,
      "https://llm-example.unknown.maas.aliyuncs.com",
      "https://workspace-id.cn-beijing.maas.aliyuncs.com",
      `https://${host}/api/v1?token=x`, `https://${host}/api/v1#fragment`,
      `https://${host}/other/../api/v1`, `https://${host}/v1`,
    ]) {
      assert.equal(bailianWorkspace(input), null, input);
    }
    for (const input of [
      "http://dashscope.aliyuncs.com/compatible-mode/v1",
      "https://dashscope.aliyuncs.com/apps/anthropic",
      "https://dashscope.aliyuncs.com/v1",
      "https://dashscope.aliyuncs.com/compatible-mode/v1?x=1",
      "https://user:pass@dashscope.aliyuncs.com/compatible-mode/v1",
    ]) {
      assert.equal(bailianCanonicalBase(input), null, input);
    }
  }
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "bailian-beijing");
    assert.ok(preset);
    const saved: ModelConfig = {
      id: "saved-happywan", kind: "video", modelId: "happywan-prime",
      connectionType: "api", protocol: "happywan_video", authMode: "bearer",
      url: "https://ws-example.ap-southeast-1.maas.aliyuncs.com/api/v1",
      inputRules: { profile: "happywan", allowedKinds: [], maxImages: 50, maxVideos: 10, maxAudios: 10, videoModes: [] },
    };
    assert.equal(providerPresetFor(saved), preset.id);
    const savedImage: ModelConfig = {
      ...saved, id: "saved-image", kind: "image", modelId: "qwen-image-3.0", protocol: "bailian_image",
      url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    };
    assert.equal(providerPresetFor(savedImage), preset.id);
    const savedAudio: ModelConfig = {
      ...saved, id: "saved-audio", kind: "audio", modelId: "qwen3-tts-flash", protocol: "bailian_audio",
      url: "https://dashscope.aliyuncs.com/compatible-mode/v1/",
    };
    assert.equal(providerPresetFor(savedAudio), preset.id);
    const previous = getActiveLocale();
    try {
      for (const [locale, label, savedLabel] of [
        ["zh-CN", "阿里云百炼（北京）", "阿里云百炼（新加坡）"],
        ["en-US", "Alibaba Cloud Model Studio (Beijing)", "Alibaba Cloud Model Studio (Singapore)"],
      ] as const) {
        setActiveLocale(locale);
        assert.equal(providerLabel(saved), savedLabel);
        for (const kind of ["agent", "image", "video", "audio"] as const) {
          const options = providerOptions(kind);
          assert.equal(options.find((item) => item.id === preset.id)?.name, label);
          assert.equal(options.some((option) => option.name === "HappyWan"), false);
        }
      }
    } finally {
      setActiveLocale(previous);
    }
  }
});

test("Provider Presets — saved Beijing workspace connections retain their preset", () => {
  {
    const model: ModelConfig = {
      id: "saved-qwen", kind: "agent", modelId: "qwen3.8-max", connectionType: "api",
      protocol: "openai", authMode: "bearer", url: "https://dashscope.aliyuncs.com/compatible-mode/v1/",
      inputRules: { profile: "agent", allowedKinds: [], maxImages: 0, maxVideos: 0, maxAudios: 0, videoModes: [] },
    };
    assert.equal(providerPresetFor(model), "bailian-beijing");
    const workspace = "https://ws-example.cn-beijing.maas.aliyuncs.com/compatible-mode/v1";
    assert.equal(providerPresetFor({ ...model, url: workspace + "/" }), "bailian-beijing");
    assert.equal(providerPresetFor({ ...model, url: workspace.replace("cn-beijing", "ap-southeast-1") }),
      "bailian-beijing");
    for (const url of [
      workspace.replace("aliyuncs.com", "aliyuncs.com.example.org"),
      workspace.replace("/compatible-mode/v1", "/v1"),
      "https://proxy.example.org/v1",
    ]) {
      assert.equal(providerPresetFor({ ...model, url }), "custom");
    }
    assert.equal(providerPresetFor({ ...model, kind: "image", url: workspace }), "custom");
    assert.equal(providerPresetFor({ ...model, kind: "image", protocol: "bailian_image", url: workspace }),
      "bailian-beijing");
    assert.equal(providerPresetFor({ ...model, kind: "audio", protocol: "bailian_audio", url: workspace }),
      "bailian-beijing");
    assert.deepEqual(servicePreset([], "image", model.url), { protocol: "bailian_image", url: model.url });
    assert.deepEqual(servicePreset([], "video", model.url), { protocol: "happywan_video", url: model.url });
    assert.deepEqual(servicePreset([], "audio", model.url), { protocol: "bailian_audio", url: model.url });
    assert.deepEqual(servicePreset([], "agent", workspace), { protocol: "openai", url: workspace });
  }
  // both Kimi billing routes are offered as separate chat presets
  {
    // Token billing and the Kimi Code subscription use different base URLs and
    // different keys, so one row cannot serve both.
    const rows = [
      ["kimi", "https://api.moonshot.cn/v1", "月之暗面 Kimi 开放平台", "Moonshot Kimi Open Platform"],
      ["kimi-coding", "https://api.kimi.com/coding/v1", "月之暗面 Kimi Code 订阅", "Moonshot Kimi Code subscription"],
    ] as const;
    for (const [id, url, zh, en] of rows) {
      const preset = PROVIDER_PRESETS.find((item) => item.id === id);
      assert.ok(preset, id);
      assert.deepEqual(preset.kinds, ["agent"]);
      assert.equal(preset.url, url);
      assert.equal(preset.connectionType, "api");
      assert.equal(preset.protocol, "openai");
      assert.equal(preset.authMode, "bearer");
      assert.equal(preset.logoOrganization, "moonshotai");
      // Omitting modelsByKind keeps live /models discovery, so the picker lists the
      // models the entered key can actually reach instead of a hardcoded snapshot.
      assert.equal(preset.modelsByKind, undefined);
      const previous = getActiveLocale();
      try {
        for (const [locale, label] of [["zh-CN", zh], ["en-US", en]] as const) {
          setActiveLocale(locale);
          assert.equal(providerOptions("agent").find((item) => item.id === id)?.name, label);
        }
      } finally {
        setActiveLocale(previous);
      }
      for (const kind of ["image", "video", "audio"] as const)
        assert.equal(providerOptions(kind).some((item) => item.id === id), false);
    }
    // Distinct names keep the two routes distinguishable in the picker.
    assert.notEqual(
      PROVIDER_PRESETS.find((item) => item.id === "kimi")?.name,
      PROVIDER_PRESETS.find((item) => item.id === "kimi-coding")?.name,
    );
  }
  // saved Moonshot connections retain their preset on the mainland endpoint only
  {
    const model: ModelConfig = {
      id: "saved-kimi", kind: "agent", modelId: "kimi-k3", connectionType: "api",
      protocol: "openai", authMode: "bearer", url: "https://api.moonshot.cn/v1",
      inputRules: { profile: "agent", allowedKinds: [], maxImages: 0, maxVideos: 0, maxAudios: 0, videoModes: [] },
    };
    assert.equal(providerPresetFor(model), "kimi");
    assert.equal(providerPresetFor({ ...model, url: "https://api.moonshot.cn/v1/" }), "kimi");
    // A saved Kimi Code connection must not fall back to the open-platform row.
    assert.equal(providerPresetFor({ ...model, url: "https://api.kimi.com/coding/v1" }), "kimi-coding");
    assert.equal(providerPresetFor({ ...model, url: "https://api.kimi.com/coding/v1/" }), "kimi-coding");
    for (const url of [
      // Kimi Code is matched on its own base URL only.
      "https://api.kimi.com/v1",
      "https://api.kimi.com/coding/v1/chat/completions",
      // The international endpoint is a separately tracked row in #240.
      "https://api.moonshot.ai/v1",
      "https://api.moonshot.cn/v1/chat/completions",
      "https://proxy.example.org/v1",
    ]) {
      assert.equal(providerPresetFor({ ...model, url }), "custom");
    }
    assert.equal(providerPresetFor({ ...model, kind: "image", url: "https://api.moonshot.cn/v1" }), "custom");
  }
  // MOSS presets offer the supported image and speech models by kind
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "moss");
    assert.ok(preset);
    assert.equal(preset.url, "https://api.mosi.cn/v1");
    assert.equal(preset.protocol, "openai");
    assert.equal(preset.connectionType, "api");
    assert.equal(preset.authMode, "bearer");
    assert.equal(preset.logoOrganization, "OpenMOSS-Team");
    assert.deepEqual(preset.kinds, ["image", "audio"]);
    assert.deepEqual(preset.modelsByKind, {
      image: ["moss-image-sft-1.0", "moss-image-base-1.0"],
      audio: ["moss-tts-1.5-flash", "moss-tts-1.0-pro", "moss-tts-1.5-flash-2026-06-26", "moss-tts-1.0-pro-2026-02-07"],
    });
    assert.ok(providerOptions("image").some((item) => item.id === "moss"));
    assert.ok(providerOptions("audio").some((item) => item.id === "moss"));
    for (const kind of ["agent", "video", "vision"] as const)
      assert.ok(!providerOptions(kind).some((item) => item.id === "moss"));
  }
});

test("Provider Presets — Model Studio international and regional workspaces keep one identity and local labels", () => {
  const entries = [
    ["agent", "openai"],
    ["image", "bailian_image"],
    ["video", "happywan_video"],
    ["audio", "bailian_audio"],
  ] as const;
  const rows = [
    ["cn-beijing", "北京", "Beijing"],
    ["ap-southeast-1", "新加坡", "Singapore"],
    ["ap-northeast-1", "东京", "Tokyo"],
    ["eu-central-1", "法兰克福", "Frankfurt"],
    ["us-east-1", "弗吉尼亚", "Virginia"],
    ["cn-hongkong", "中国香港", "Hong Kong (China)"],
  ] as const;
  const inputRules = { profile: "agent", allowedKinds: [], maxImages: 0, maxVideos: 0, maxAudios: 0, videoModes: [] };
  const previous = getActiveLocale();
  try {
    for (const [region, zh, en] of rows) {
      const urls = [`https://ws-demo.${region}.maas.aliyuncs.com/compatible-mode/v1`];
      if (region === "ap-southeast-1") urls.push("https://dashscope-intl.aliyuncs.com/compatible-mode/v1");
      for (const url of urls) {
        assert.equal(bailianUrlRegion(url), region);
        for (const [kind, protocol] of entries) {
          const model: ModelConfig = { id: "saved", kind, modelId: "qwen", connectionType: "api",
            protocol, authMode: "bearer", url, inputRules };
          assert.equal(providerPresetFor(model), "bailian-beijing", `${kind} ${url}`);
          assert.deepEqual(servicePreset([], kind, url), { protocol, url });
          assert.equal(protocolServiceUrl(kind, protocol, url), url);
        }
        for (const [locale, expected] of [["zh-CN", `阿里云百炼（${zh}）`], ["en-US", `Alibaba Cloud Model Studio (${en})`]] as const) {
          setActiveLocale(locale);
          for (const [kind, protocol] of entries) {
            const model: ModelConfig = { id: "saved", kind, modelId: "qwen", connectionType: "api",
              protocol, authMode: "bearer", url, inputRules };
            assert.equal(providerLabel(model), expected, `${kind} ${locale} ${url}`);
          }
        }
      }
    }
  } finally {
    setActiveLocale(previous);
  }
});

test("Provider Presets — Model Studio default model choice picks one model and handles boundaries", () => {
  assert.equal(randomModelChoice([], () => 0), undefined);
  assert.equal(randomModelChoice(["a"], () => 0.99), "a");
  assert.equal(randomModelChoice(["a", "b", "c"], () => 0), "a");
  assert.equal(randomModelChoice(["a", "b", "c"], () => 0.5), "b");
  assert.equal(randomModelChoice(["a", "b", "c"], () => 0.999), "c");
  assert.equal(randomModelChoice(["a", "b"], () => -1), "a");
});

test("Provider Presets — Kling is an optional official video service with a stable connection region", () => {
  // Kling is an optional official video service with a stable connection region
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "kling-video");
    assert.ok(preset);
    assert.deepEqual(preset.kinds, ["video"]);
    assert.deepEqual(preset.modelsByKind, { video: ["kling-4.0", "kling-4.0-flash", "kling-4.5-preview"] });
    assert.equal(preset.protocol, "kling_video");
    assert.equal(preset.url, "https://api-beijing.klingai.com");
    assert.equal(preset.authMode, "bearer");
    const previous = getActiveLocale();
    try {
      for (const [locale, label] of [["zh-CN", "可灵官方视频"], ["en-US", "Kling official video"]] as const) {
        setActiveLocale(locale);
        assert.equal(providerOptions("video").find((item) => item.id === preset.id)?.name, label);
        assert.equal(preset.url, "https://api-beijing.klingai.com");
      }
      const model: ModelConfig = { ...preset, id: "kling", kind: "video", modelId: "kling-4.0",
        inputRules: { profile: "kling-official", allowedKinds: ["text", "image"], maxImages: 10, maxVideos: 0, maxAudios: 0, videoModes: ["first_frame", "reference"] } };
      assert.equal(providerPresetFor({ ...model, url: "https://api-singapore.klingai.com" }), preset.id);
    } finally { setActiveLocale(previous); }
  }
  // MOSS provider labels follow the display language
  {
    const previous = getActiveLocale();
    try {
      setActiveLocale("zh-CN");
      assert.equal(providerOptions("image").find((item) => item.id === "moss")?.name, "MOSS 开放平台");
      assert.equal(providerOptions("audio").find((item) => item.id === "moss")?.name, "MOSS 开放平台");
      setActiveLocale("en-US");
      assert.equal(providerOptions("image").find((item) => item.id === "moss")?.name, "MOSS Open Platform");
      assert.equal(providerOptions("audio").find((item) => item.id === "moss")?.name, "MOSS Open Platform");
    } finally {
      setActiveLocale(previous);
    }
  }
  // Zhipu BigModel preset offers chat and GLM-TTS models by kind
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "zhipu");
    assert.ok(preset);
    assert.equal(preset.url, "https://open.bigmodel.cn/api/paas/v4");
    assert.equal(preset.protocol, "openai");
    assert.equal(preset.connectionType, "api");
    assert.equal(preset.authMode, "bearer");
    assert.equal(preset.logoOrganization, "zai-org");
    // One connection serves both categories; the category picks the model list.
    assert.deepEqual(preset.kinds, ["agent", "audio"]);
    assert.deepEqual(preset.modelsByKind, {
      agent: ["glm-5.3", "glm-5.3-flash", "glm-5.2"],
      audio: ["glm-tts"],
    });
    assert.ok(providerOptions("agent").some((item) => item.id === "zhipu"));
    assert.ok(providerOptions("audio").some((item) => item.id === "zhipu"));
    for (const kind of ["image", "video", "vision"] as const)
      assert.ok(!providerOptions(kind).some((item) => item.id === "zhipu"));
  }
  // Zhipu provider labels follow the display language
  {
    const previous = getActiveLocale();
    try {
      setActiveLocale("zh-CN");
      for (const kind of ["agent", "audio"] as const)
        assert.equal(providerOptions(kind).find((item) => item.id === "zhipu")?.name, "智谱 BigModel");
      setActiveLocale("en-US");
      for (const kind of ["agent", "audio"] as const)
        assert.equal(providerOptions(kind).find((item) => item.id === "zhipu")?.name, "Zhipu BigModel");
    } finally {
      setActiveLocale(previous);
    }
  }
  // a saved Zhipu agent connection reopens with its provider identity
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "zhipu")!;
    for (const modelId of preset.modelsByKind?.agent ?? []) {
      const model: ModelConfig = {
        ...preset, id: "saved-zhipu", kind: "agent", modelId,
        url: `${preset.url}/`,
        inputRules: { profile: "agent", allowedKinds: [], maxImages: 0, maxVideos: 0, maxAudios: 0, videoModes: [] },
      };
      assert.equal(providerPresetFor(model), "zhipu");
      assert.equal(providerPresetFor({ ...model, url: "https://other.test/v1" }), "custom");
    }
  }
});

test("Provider Presets — Atlas Cloud preset offers agent chat through the OpenAI-compatible gateway", () => {
  // Atlas Cloud preset offers agent chat through the OpenAI-compatible gateway
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "atlascloud");
    assert.ok(preset);
    assert.equal(preset.name, "Atlas Cloud");
    assert.equal(preset.url, "https://api.atlascloud.ai/v1");
    assert.equal(preset.protocol, "openai");
    assert.equal(preset.connectionType, "api");
    assert.equal(preset.authMode, "bearer");
    assert.deepEqual(preset.kinds, ["agent"]);
    assert.equal(preset.modelsByKind, undefined);
    assert.ok(providerOptions("agent").some((item) => item.id === "atlascloud"));
    for (const kind of ["image", "video", "audio", "vision"] as const)
      assert.ok(!providerOptions(kind).some((item) => item.id === "atlascloud"));
  }
  // Atlas Cloud provider label is the same in both display languages
  {
    const previous = getActiveLocale();
    try {
      for (const locale of ["zh-CN", "en-US"] as const) {
        setActiveLocale(locale);
        assert.equal(providerOptions("agent").find((item) => item.id === "atlascloud")?.name, "Atlas Cloud");
      }
    } finally {
      setActiveLocale(previous);
    }
  }
  // a saved Atlas Cloud agent connection reopens with its provider identity
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "atlascloud")!;
    const model: ModelConfig = {
      ...preset, id: "saved-atlascloud", kind: "agent", modelId: "deepseek-ai/deepseek-v4-flash",
      url: `${preset.url}/`,
      inputRules: { profile: "agent", allowedKinds: [], maxImages: 0, maxVideos: 0, maxAudios: 0, videoModes: [] },
    };
    assert.equal(providerPresetFor(model), "atlascloud");
    assert.equal(providerPresetFor({ ...model, url: "https://other.test/v1" }), "custom");
  }
  // a saved MOSS image connection reopens with its provider identity
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "moss");
    assert.ok(preset);
    for (const modelId of ["moss-image-sft-1.0", "moss-image-base-1.0"]) {
      const model: ModelConfig = {
        ...preset, id: "saved-moss", kind: "image", modelId,
        url: `${preset.url}/`,
        inputRules: { profile: "moss-image", allowedKinds: ["text"], maxImages: 0,
          maxVideos: 0, maxAudios: 0, videoModes: [], maxPromptCharacters: 4000 },
      };
      assert.equal(providerPresetFor(model), "moss");
      assert.equal(providerPresetFor({ ...model, kind: "agent" }), "custom");
      assert.equal(providerPresetFor({ ...model, url: "https://other.test/v1" }), "custom");
    }
  }
  // saved MOSS image and audio connections share one provider brand
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "moss");
    assert.ok(preset);
    for (const kind of ["image", "audio"] as const) {
      for (const modelId of preset.modelsByKind?.[kind] ?? []) {
        const model: ModelConfig = {
          ...preset, id: `saved-moss-${kind}`, kind, modelId,
          inputRules: { profile: kind === "audio" ? "moss-speech" : "moss-image", allowedKinds: [], maxImages: 0,
            maxVideos: 0, maxAudios: 0, videoModes: [] },
        };
        assert.equal(providerPresetFor(model), "moss");
        assert.equal(providerOptions(kind).find((item) => item.id === "moss")?.logoOrganization, "OpenMOSS-Team");
      }
    }
  }
});


test("Provider Presets — HappyWan descriptions distinguish Standard from Prime in both languages", () => {
  // HappyWan descriptions distinguish Standard from Prime in both languages
  {
    const previous = getActiveLocale();
    const describe = (modelId: string) => modelDescription({ protocol: "happywan_video", modelId });
    try {
      for (const locale of ["zh-CN", "en-US"] as const) {
        setActiveLocale(locale);
        const standard = describe("happywan")!;
        const prime = describe("happywan-prime")!;
        assert.match(standard, locale === "zh-CN" ? /标准版.*1080P.*2–45 秒/ : /Standard.*1080p.*2–45 s/);
        assert.doesNotMatch(standard, /4K|HDR/);
        assert.match(prime, locale === "zh-CN" ? /优速版.*4K.*HDR.*2–45 秒/ : /Prime.*4K.*HDR.*2–45 s/);
      }
      assert.equal(describe("happywan-unknown"), undefined);
      assert.equal(modelDescription({ protocol: "runninghub", modelId: "happywan-prime" }), undefined);
    } finally {
      setActiveLocale(previous);
    }
  }
  // Kling Flash descriptions distinguish first-frame capabilities in both languages
  {
    const previous = getActiveLocale();
    try {
      const model = { protocol: "kling_video", modelId: "kling-4.0-flash" };
      setActiveLocale("en-US");
      assert.match(modelDescription(model)!, /720P.*first-frame.*3–20/);
      assert.doesNotMatch(modelDescription(model)!, /last/);
      setActiveLocale("zh-CN");
      assert.match(modelDescription(model)!, /720P.*首帧.*3–20/);
      assert.doesNotMatch(modelDescription(model)!, /尾帧/);
    } finally { setActiveLocale(previous); }
  }
  // MiniMax H3 image preset exposes both models in both display languages
  {
    const previous = getActiveLocale();
    try {
      const preset = PROVIDER_PRESETS.find((item) => item.id === "minimax-image")!;
      assert.equal(preset.url, "https://api.minimax.cn/v1");
      assert.deepEqual(preset.modelsByKind?.image, ["MiniMax-H3-Image", "MiniMax-H3-Image-Highspeed"]);
      for (const [locale, name] of [
        ["zh-CN", "MiniMax 官方图片"], ["en-US", "MiniMax Official Images"],
      ] as const) {
        setActiveLocale(locale);
        assert.equal(providerOptions("image").find((item) => item.id === preset.id)?.name, name);
      }
    } finally {
      setActiveLocale(previous);
    }
  }
  // MiniMax speech preset and saved identity follow the display language
  {
    const previous = getActiveLocale();
    try {
      const preset = PROVIDER_PRESETS.find(item => item.id === "minimax-speech")!;
      assert.equal(preset.url, "https://api.minimax.cn/v1");
      assert.deepEqual(preset.kinds, ["audio"]);
      assert.deepEqual(preset.modelsByKind?.audio, ["speech-2.8-hd", "speech-2.8-turbo"]);
      for (const [locale, name] of [["zh-CN", "MiniMax 官方语音"], ["en-US", "MiniMax Official Speech"]] as const) {
        setActiveLocale(locale);
        assert.equal(providerOptions("audio").find(item => item.id === preset.id)?.name, name);
        const model: ModelConfig = { ...preset, id: "saved-minimax", kind: "audio", modelId: "speech-2.8-hd",
          inputRules: { profile: "minimax-speech", allowedKinds: [], maxImages: 0, maxVideos: 0, maxAudios: 0, videoModes: [] } };
        assert.equal(providerPresetFor(model), preset.id);
        assert.equal(providerPresetFor({ ...model, url: "https://api.minimax.io/v1" }), "custom");
      }
    } finally { setActiveLocale(previous); }
  }
  // a saved Zhipu GLM-TTS connection reopens with its provider identity
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "zhipu")!;
    const model: ModelConfig = { ...preset, id: "saved", kind: "audio", modelId: "glm-tts", url: `${preset.url}/`,
      inputRules: { profile: "zhipu-speech", allowedKinds: [], maxImages: 0, maxVideos: 0, maxAudios: 0, videoModes: [] } };
    assert.equal(providerPresetFor(model), "zhipu");
    assert.equal(providerPresetFor({ ...model, url: "https://other.test/v1" }), "custom");
  }
});

test("Provider Presets — RunningHub has an independent video preset in both locales", () => {
  // RunningHub has an independent video preset in both locales
  {
    const preset = PROVIDER_PRESETS.find((item) => item.id === "runninghub")!;
    assert.deepEqual(preset.kinds, ["video"]);
    assert.deepEqual(preset.modelsByKind?.video, ["kling-v4.5-preview"]);
    assert.equal(preset.protocol, "runninghub");
    assert.equal(preset.logoOrganization, "RunningHub");
    assert.equal(preset.url, "https://www.runninghub.cn/openapi/v2");
    assert.equal(preset.authMode, "bearer");
    const previous = getActiveLocale();
    try {
      for (const locale of ["en-US", "zh-CN"] as const) {
        setActiveLocale(locale);
        assert.equal(providerOptions("video").find((option) => option.id === preset.id)?.name, "RunningHub");
        const description = modelDescription({ protocol: preset.protocol, modelId: "kling-v4.5-preview" });
        assert.match(description!, locale === "en-US" ? /480p drafts/ : /480p 样片/);
      }
    } finally { setActiveLocale(previous); }
  }
  // Kling Auto follows the provider default, eligible tiers and explicit overrides
  {
    const caps = {
      defaultResolution: "480P", defaultDuration: 4, dimensionStep: 2 as const,
      outputs: [{ resolution: "480P", durations: [4] }, { resolution: "1080P", durations: [4, 6] }],
    };
    const both = ["auto", "480P", "1080P"];
    assert.equal(klingResolution("auto", "higgsfield_open", caps, both), "480P");
    assert.equal(klingResolution("1080P", "higgsfield_open", caps, both), "1080P");
    assert.equal(klingResolution("auto", "runninghub", caps, both), "1080P");
    assert.equal(klingResolution("auto", "kling_video", caps, ["auto", "1080P"]), "1080P");
    assert.equal(klingResolution("auto", "higgsfield_open", caps, ["auto", "1080P"]), "1080P");
    const automatic = { ...caps, defaultResolution: "auto" };
    assert.equal(klingResolution("auto", "higgsfield_open", automatic, both), "1080P");
    assert.equal(klingResolution("auto", "higgsfield_open", { ...automatic, outputs: caps.outputs.slice(0, 1) }, ["auto", "480P"]), "480P");
  }
  // a known provider host matches a modality at its own address
  {
    assert.deepEqual(servicePreset([], "video", "https://api.minimax.cn/v1"),
      { protocol: "minimax_video_v2", url: "https://api.minimax.cn/v2" });
    assert.deepEqual(servicePreset([], "image", "https://api.minimax.cn/v1/"),
      { protocol: "openai", url: "https://api.minimax.cn/v1/" });
    assert.deepEqual(servicePreset([], "video", "https://open.bigmodel.cn/api/paas/v4/"),
      { protocol: "bigmodel_video", url: "https://open.bigmodel.cn/api/paas/v4/" });
    assert.equal(servicePreset([], "video", "http://127.0.0.1:8188"), undefined);
  }
  // ambiguous hosts and saved connections keep their actual address
  {
    assert.equal(servicePreset([], "video", "https://api.openai-next.com/custom"), undefined);
    const saved: ModelConfig = { id: "saved", kind: "video", modelId: "MiniMax-H3", protocol: "minimax_video_v2",
      url: "https://api.minimax.cn/v1", connectionType: "api", authMode: "bearer",
      inputRules: { profile: "minimax-h3-official", allowedKinds: [], maxImages: 0, maxVideos: 0, maxAudios: 0, videoModes: [] } };
    assert.deepEqual(servicePreset([saved], "video", "https://api.minimax.cn/v1/"),
      { protocol: "minimax_video_v2", url: "https://api.minimax.cn/v1/" });
    assert.equal(protocolServiceUrl("video", "minimax_video_v2", "https://api.minimax.cn/v1"),
      "https://api.minimax.cn/v2");
    assert.equal(protocolServiceUrl("video", "kling_video", "http://127.0.0.1:8188"), undefined);
    assert.equal(protocolServiceUrl("image", "openai", "http://127.0.0.1:8188/v1"), undefined);
    assert.equal(protocolServiceUrl("video", "vllm_omni", "http://127.0.0.1:8188/v1"), undefined);
  }
});

test("Provider Presets — OpenRouter exposes image, video, and chat presets with Muse 2 defaults in both locales", () => {
  // OpenRouter exposes image, video, and chat presets with Muse 2 defaults in both locales
  {
    const media = PROVIDER_PRESETS.find((item) => item.id === "openrouter")!;
    const agent = PROVIDER_PRESETS.find((item) => item.id === "openrouter-agent")!;
    assert.ok(media && agent);
    assert.deepEqual(media.kinds, ["image", "video"]);
    assert.equal(media.protocol, "openrouter");
    assert.equal(media.url, "https://openrouter.ai/api/v1");
    assert.equal(media.authMode, "bearer");
    assert.deepEqual(media.modelsByKind, {
      image: ["meta/muse-image-2"],
      video: ["meta/muse-video-2"],
    });
    assert.deepEqual(agent.kinds, ["agent"]);
    assert.equal(agent.protocol, "openai");
    assert.equal(agent.url, "https://openrouter.ai/api/v1");
    const previous = getActiveLocale();
    try {
      for (const locale of ["en-US", "zh-CN"] as const) {
        setActiveLocale(locale);
        assert.equal(providerOptions("image").find((item) => item.id === "openrouter")?.name, "OpenRouter");
        assert.equal(providerOptions("video").find((item) => item.id === "openrouter")?.name, "OpenRouter");
        assert.equal(providerOptions("agent").find((item) => item.id === "openrouter-agent")?.name, "OpenRouter");
        assert.match(
          modelDescription({ protocol: "openrouter", modelId: "meta/muse-image-2" })!,
          locale === "en-US" ? /Muse Image 2/ : /Muse Image 2/,
        );
        assert.match(
          modelDescription({ protocol: "openrouter", modelId: "meta/muse-video-2" })!,
          locale === "en-US" ? /720p, 4–30 s/ : /720p，4–30 秒/,
        );
      }
    } finally {
      setActiveLocale(previous);
    }
    const savedVideo: ModelConfig = {
      ...media,
      id: "saved-or-video",
      kind: "video",
      modelId: "meta/muse-video-2",
      url: "https://us.openrouter.ai/api/v1/",
      inputRules: {
        profile: "openrouter-video",
        allowedKinds: ["text", "image", "video", "audio"],
        maxImages: 20,
        maxVideos: 5,
        maxAudios: 5,
        videoModes: ["first_frame", "reference"],
        frameRoles: [],
      },
    };
    assert.equal(providerPresetFor(savedVideo), "openrouter");
    const savedAgent: ModelConfig = {
      ...agent,
      id: "saved-or-agent",
      kind: "agent",
      modelId: "openai/gpt-5",
      url: "https://eu.openrouter.ai/api/v1",
      inputRules: {
        profile: "compatible",
        allowedKinds: ["text", "image"],
        maxImages: 8,
        maxVideos: 0,
        maxAudios: 0,
        videoModes: [],
      },
    };
    assert.equal(providerPresetFor(savedAgent), "openrouter-agent");
  }
  // model discovery replaces stale bundled selections except matching OpenRouter presets
  {
    assert.deepEqual(
      discoveredModelSelection("openai", ["glm-5.3", "glm-5.2"], ["glm-4.5", "glm-5"]),
      ["glm-4.5", "glm-5"],
    );
    assert.deepEqual(
      discoveredModelSelection(
        "openrouter",
        ["meta/muse-video-2"],
        ["meta/muse-video-2", "google/veo-3.1"],
      ),
      ["meta/muse-video-2"],
    );
    assert.deepEqual(
      discoveredModelSelection(
        "openrouter",
        ["meta/muse-video-2"],
        ["google/veo-3.1", "alibaba/wan-2.6"],
      ),
      ["google/veo-3.1", "alibaba/wan-2.6"],
    );
  }
  // OpenRouter is registered in multi-modal protocol options and matches regional URLs
  {
    assert.ok(PROTOCOL_OPTIONS.image.some(([protocol]) => protocol === "openrouter"));
    assert.ok(PROTOCOL_OPTIONS.video.some(([protocol]) => protocol === "openrouter"));
    assert.equal(protocolLabel("image", "openrouter"), "models.protocolOption.openrouterImage");
    assert.equal(protocolLabel("video", "openrouter"), "models.protocolOption.openrouterVideo");
    for (const url of [
      "https://openrouter.ai/api/v1",
      "https://us.openrouter.ai/api/v1",
      "https://eu.openrouter.ai/api/v1/",
    ]) {
      assert.deepEqual(servicePreset([], "agent", url), { protocol: "openai", url });
      assert.deepEqual(servicePreset([], "image", url), { protocol: "openrouter", url });
      assert.deepEqual(servicePreset([], "video", url), { protocol: "openrouter", url });
      assert.equal(protocolServiceUrl("image", "openrouter", url), url === "https://openrouter.ai/api/v1" ? "https://openrouter.ai/api/v1" : url);
      assert.equal(protocolServiceUrl("video", "openrouter", url), url === "https://openrouter.ai/api/v1" ? "https://openrouter.ai/api/v1" : url);
    }
  }
});

// Ark Provider Preset
const ark = PROVIDER_PRESETS.find((preset) => preset.id === "ark")!;

test("Ark Provider Preset — the Ark preset covers all three media kinds", () => {
  // the Ark preset covers all three media kinds
  {
    assert.deepEqual(ark.kinds, ["image", "video", "audio"]);
    assert.equal(ark.protocol, "volcengine");
    assert.equal(ark.url, "https://ark.cn-beijing.volces.com/api/plan/v3");
  }
  // picking Ark preselects the documented image models
  {
    assert.deepEqual(ark.modelsByKind?.image, [
      "doubao-seedream-5.5",
      "doubao-seedream-5.0-pro",
      "doubao-seedream-5.0-flash",
    ]);
  }
  // picking Ark preselects both Seedance families
  {
    assert.deepEqual(ark.modelsByKind?.video, [
      "doubao-seedance-2.5",
      "doubao-seedance-2.5-flash",
      "doubao-seedance-2.0",
      "doubao-seedance-2.0-fast",
      "doubao-seedance-2.0-mini",
    ]);
  }
  // picking Ark preselects the voice resource id
  {
    assert.deepEqual(ark.modelsByKind?.audio, ["seed-tts-2.0"]);
  }
  // Seed Audio 1.5 has its own content-generation preset
  {
    const content = PROVIDER_PRESETS.find((preset) => preset.id === "ark-content")!;
    assert.equal(content.url, "https://ark.cn-beijing.volces.com/api/v3");
    assert.equal(content.protocol, "volcengine");
    assert.deepEqual(content.kinds, ["audio"]);
    assert.deepEqual(content.modelsByKind?.audio, ["doubao-seed-audio-1-5-261128"]);
    assert.notEqual(content.url, ark.url);
  }
});

test("Ark Provider Preset — Seed Audio and Ark video connections expose optional object storage", () => {
  // Seed Audio and Ark video connections expose optional object storage
  {
    assert.equal(needsObjectStorage("volcengine", ["doubao-seed-audio-1-5-261128"]), true);
    assert.equal(needsObjectStorage("volcengine", ["seed-tts-2.0"]), false);
    assert.equal(needsObjectStorage("openai", ["doubao-seed-audio-1-5-261128"]), false);
    assert.equal(needsObjectStorage("volcengine", []), false);
    assert.equal(needsObjectStorage("volcengine", ["doubao-seedance-2.5"], "video"), true);
    assert.equal(needsObjectStorage("volcengine", ["custom-video"], "video"), true);
    assert.equal(needsObjectStorage("volcengine", [], "video"), false);
    assert.equal(needsObjectStorage("volcengine", ["doubao-seedream-5.0-pro"], "image"), false);
    assert.equal(needsObjectStorage("vllm_omni", ["MiniMax-H3"], "video"), false);
  }
  // the base URL decides which Ark preset a connection belongs to
  {
    const model = (url: string) =>
      ({
        id: "m1",
        projectId: null,
        kind: "audio",
        protocol: "volcengine",
        connectionType: "api",
        authMode: "bearer",
        url,
        modelId: "seed-tts-2.0",
        inputRules: {},
      }) as unknown as Parameters<typeof providerPresetFor>[0];
    assert.equal(
      providerPresetFor(model("https://ark.cn-beijing.volces.com/api/v3")),
      "ark-content",
    );
    assert.equal(
      providerPresetFor(model("https://ark.cn-beijing.volces.com/api/plan/v3")),
      "ark",
    );
  }
});

// Model Brands
test("Model Brands — every provider preset resolves an explicit logo without a model fallback", () => {
  // every provider preset resolves an explicit logo without a model fallback
  {
    const missing = PROVIDER_PRESETS.filter(
      ({ logoOrganization }) =>
        !logoOrganization?.trim() || !modelBrand("", logoOrganization)?.badge,
    );
    assert.deepEqual(
      missing.map(({ id }) => id),
      [],
    );
  }
  // model brands recognize organizations and known bare names without assigning unknown aliases
  {
    assert.equal(modelBrand("MiniMaxAI/MiniMax-H3")?.org, "MiniMaxAI");
    assert.equal(modelBrand("MiniMax-H3")?.org, "MiniMaxAI");
    assert.equal(modelBrand("speech-2.8-hd")?.org, "MiniMaxAI");
    assert.equal(modelBrand("speech-02-turbo")?.org, "MiniMaxAI");
    assert.equal(modelBrand("speech-custom"), undefined);
    assert.equal(modelBrand("happywan")?.org, "Wan-AI");
    assert.equal(modelBrand("happywan-prime")?.org, "Wan-AI");
    assert.equal(modelBrand("happywanderer"), undefined);
    assert.equal(modelBrand("kling-4.0")?.badge, "KL");
    assert.equal(modelBrand("kling-4.0-flash")?.badge, "KL");
    assert.equal(modelBrand("deepseek-ai/DeepSeek-V3")?.name, "DeepSeek");
    assert.equal(modelBrand("Qwen3-Omni")?.name, "Qwen");
    assert.equal(modelBrand("Phi-4")?.name, "Microsoft");
    assert.equal(modelBrand("gpt-4.1")?.badge, "OA");
    assert.equal(modelBrand("kimi-k2")?.badge, "KM");
    assert.equal(modelBrand("my-private-model"), undefined);
    assert.equal(modelBrand("", "MiniMaxAI")?.name, "MiniMax");
  }
  // only project badges are accepted without reviewed artwork
  {
    validateBrands(sources);
    for (const change of [
      { file: "icon.svg" },
      { badge: "" },
      { badge: "KL" },
      { badge: "https://example.org" },
      { brandLogoApproved: true },
    ]) {
      const copy = structuredClone(sources);
      Object.assign(copy.logos[1]!, change);
      assert.throws(() => validateBrands(copy));
    }
    const copy = structuredClone(sources);
    copy.policy.brandLogoApproved = true;
    assert.throws(() => validateBrands(copy));
  }
  // reviewed Web artwork is complete
  {
    checkBrandAssets(process.cwd());
  }
  // provider logos require unique registered organizations, files and complete provenance
  {
    const organizations = validateBrands(sources);
    const [first, second] = approved;
    for (const change of [
      { org: "unknown" },
      { org: second!.org.toUpperCase() },
      { file: second!.file, source: second!.source },
      { file: "../logo.svg" },
      { sha256: "bad" },
      { source: "https://example.org/logo.svg" },
      { license: "unlicensed" },
      { licenseUrl: "" },
      { usage: "  " },
    ]) {
      assert.throws(
        () => reviewedArtwork(organizations, [{ ...first!, ...change }, second!]),
        /Invalid or duplicate provider logo/,
      );
    }
  }
});

test("Hugging Face sources require a pinned CDN upload and digest", () => {
  const sha256 = "a".repeat(64);
  const source = "https://cdn-avatars.huggingface.co/v1/production/uploads/abc/avatar.png";
  validateAvatars({ Qwen: { source, sha256 } });
  for (const entry of [
    { source, sha256: "" },
    { source: source.replace(".co/", ".co.example.org/"), sha256 },
    { source: source.replace("https:", "http:"), sha256 },
  ]) {
    assert.throws(() => validateAvatars({ Qwen: entry }), /Invalid Hugging Face/);
  }
});

// Model Resolution
const config = (
  kind: ModelConfig["kind"],
  modelId: string,
  overrides: Partial<ModelConfig> = {},
): ModelConfig => ({
  id: `${kind}:${modelId}`,
  kind,
  url: "http://127.0.0.1:8010/v1",
  modelId,
  connectionType: "self_hosted",
  protocol: kind === "video" ? "vllm_omni" : "openai",
  authMode: "none",
  inputRules: {
    profile: "test",
    allowedKinds: ["text", "image", "video", "audio"],
    maxImages: 4,
    maxVideos: 0,
    maxAudios: 0,
    videoModes: kind === "video" ? ["first_frame", "reference"] : [],
  },
  ...overrides,
});

const zeta = config("video", "zeta-video");
const alpha = config("video", "alpha-video");
const image = config("image", "alpha-image");
const vision: ModelConfig = config("vision", "sam", { protocol: "openai" });

test("a new image node uses an available source when its preference is unavailable", () => {
  const codex = { ...image, id: "codex-image", connectionType: "harness" as const };
  for (const [models, expected] of [[[image], image], [[codex], codex], [[image, codex], image]] as const) {
    const settings = newNodeGenerationSettings("image", models, { image: "deleted-api" });
    assert.equal(settings.modelConfigId, expected.id);
    assert.equal(resolveGenerationModel(settings, "image", models).status, "current");
    assert.equal(backendBlocker({ ...settings, prompt: "Rainy station" }, [], [...models]), null);
  }
  assert.equal(newNodeGenerationSettings("image", [image], { image: codex.id }).modelConfigId, image.id);
  assert.equal(newNodeGenerationSettings("image", [image, codex], { image: codex.id }).modelConfigId, codex.id);
  assert.equal(resolveGenerationModel({ modelConfigId: "deleted-api" }, "image", [image]).status, "orphaned");
  assert.equal(newNodeGenerationSettings("image", [image]).modelConfigId, image.id);
  assert.equal(newNodeGenerationSettings("video", [alpha], { video: "deleted" }).modelConfigId, alpha.id);
});

test("late image capabilities resolve catalog defaults without overriding other draft settings", () => {
  const model = config("image", "codex-image", {
    connectionType: "harness", protocol: "harness_cli",
    inputRules: { ...image.inputRules, imageOutputs: [{ aspectRatio: "auto", size: "auto" }] },
  });
  for (const source of [undefined, model.id]) {
    const settings = newNodeGenerationSettings("image", [], { image: source });
    const node = createNode("image", undefined, { settings, prompt: "Rainy station" });
    const resolved = getNodeGenerationSettings(node, [model]);
    assert.equal(resolved.modelConfigId, model.id);
    assert.equal(resolved.aspectRatio, "auto");
    assert.equal(resolved.resolution, "auto");
    assert.equal(backendBlocker({ ...resolved, prompt: "Rainy station" }, [], [model]), null);
    assert.equal(settings.resolution, "2K");
    const manual = createNode("image", undefined, { settings: { ...settings, aspectRatio: "16:9" } });
    assert.equal(getNodeGenerationSettings(manual, [model]).aspectRatio, "16:9");
  }
});

test("Model Resolution — first canvas entry requires an image or supported video generator", () => {
  // first canvas entry requires an image or supported video generator
  {
    assert.equal(hasFirstCanvasModel([config("agent", "chat"), config("audio", "speech"), vision]), false);
    assert.equal(hasFirstCanvasModel([image]), true);
    assert.equal(hasFirstCanvasModel([alpha]), true);
  }
  // a configured model that still exists is kept
  {
    const resolution = resolveGenerationModel(
      { modelConfigId: zeta.id },
      "video",
      [alpha, zeta],
    );
    assert.deepEqual(resolution, {
      status: "current",
      model: "zeta-video",
      modelConfigId: zeta.id,
    });
  }
  // a node without a model falls back to the deterministic default
  {
    const resolution = resolveGenerationModel({}, "video", [zeta, alpha]);
    assert.deepEqual(resolution, {
      status: "default",
      model: "alpha-video",
      modelConfigId: alpha.id,
    });
  }
  // the default does not depend on the order the API returns
  {
    const first = resolveGenerationModel({}, "video", [zeta, alpha]);
    const second = resolveGenerationModel({}, "video", [alpha, zeta]);
    assert.deepEqual(first, second);
  }
  // a node without a model follows the assistant picker
  {
    const resolution = resolveGenerationModel({}, "video", [alpha, zeta], {
      video: zeta.id,
    });
    assert.deepEqual(resolution, {
      status: "default",
      model: "zeta-video",
      modelConfigId: zeta.id,
    });
  }
});

test("Model Resolution — adding Kling preserves the selected provider for existing and newly created video nodes", () => {
  // adding Kling preserves the selected provider for existing and newly created video nodes
  {
    const kling = config("video", "kling-4.0", { protocol: "kling_video", connectionType: "api", authMode: "bearer" });
    const available = [zeta, kling];
    const preferred = { video: zeta.id };
    const existing = resolveGenerationModel({ modelConfigId: zeta.id }, "video", available, preferred);
    assert.ok(existing.status !== "unconfigured");
    assert.equal(existing.modelConfigId, zeta.id);
    assert.equal(newNodeGenerationSettings("video", available, preferred).modelConfigId, zeta.id);
    assert.equal(newNodeGenerationSettings("video", [kling, zeta], preferred).modelConfigId, zeta.id);
  }
  // Kling published capabilities drive duration, resolution, audio and frame ratio controls
  {
    const kling = config("video", "kling-4.0", {
      protocol: "kling_video", connectionType: "api", authMode: "bearer",
      inputRules: { profile: "kling-official", allowedKinds: ["text", "image"], maxImages: 10,
        maxVideos: 0, maxAudios: 0, videoModes: ["first_frame", "reference"], frameRoles: ["first_frame", "last_frame"],
        generateAudioOptions: [true], aspectRatios: ["21:9", "16:9", "9:16", "1:1"], outputResolutions: ["720P", "1080P"],
        videoCapabilities: { outputs: ["720P", "1080P"].map(resolution => ({ resolution, durations: Array.from({ length: 28 }, (_, index) => index + 3) })),
          defaultResolution: "1080P", defaultDuration: 5, dimensionStep: 2 } },
    });
    const next = serviceGenerationSettings({ ...generationDefaults("video"), durationSeconds: 60, resolution: "4K", audioEnabled: false }, kling, [], true);
    assert.equal(next.durationSeconds, 5);
    assert.equal(next.resolution, "1080P");
    assert.equal(next.audioEnabled, true);
    const frames = serviceGenerationSettings({ ...next, videoMode: "first-last", aspectRatio: "16:9" }, kling);
    assert.equal(frames.aspectRatio, "auto");
    assert.deepEqual(backendAspectRatios({ mode: "video", videoMode: "first-last" }, kling), ["auto"]);
    assert.ok(backendAspectRatios({ mode: "video", videoMode: "reference" }, kling).includes("21:9"));
  }
  // the picker preference never overrides an explicit node model
  {
    const resolution = resolveGenerationModel(
      { modelConfigId: alpha.id },
      "video",
      [alpha, zeta],
      { video: zeta.id },
    );
    assert.equal(resolution.status, "current");
    assert.equal(resolution.modelConfigId, alpha.id);
  }
  // a preference for another kind or a stale id falls back to the default
  {
    const picked = (resolution: ReturnType<typeof resolveGenerationModel>) =>
      resolution.status === "unconfigured" ? null : resolution.modelConfigId;
    const wrongKind = resolveGenerationModel({}, "video", [alpha, zeta], {
      image: zeta.id,
    });
    assert.equal(picked(wrongKind), alpha.id);
    const stale = resolveGenerationModel({}, "video", [alpha, zeta], {
      video: "video:gone",
    });
    assert.equal(picked(stale), alpha.id);
  }
  // a deleted configuration is reported instead of silently replaced
  {
    const resolution = resolveGenerationModel(
      { modelConfigId: "video:gone" },
      "video",
      [alpha],
    );
    assert.deepEqual(resolution, {
      status: "orphaned",
      modelConfigId: "video:gone",
    });
  }
});

test("Model Resolution — resolveGenerationModel", () => {
  // a configuration of the wrong kind counts as orphaned
  {
    const resolution = resolveGenerationModel(
      { modelConfigId: image.id },
      "video",
      [image, alpha],
    );
    assert.equal(resolution.status, "orphaned");
  }
  // segmentation configurations are never offered for generation
  {
    const resolution = resolveGenerationModel({}, "image", [vision]);
    assert.equal(resolution.status, "unconfigured");
  }
  // no configured model of this kind reports unconfigured
  {
    assert.equal(
      resolveGenerationModel({}, "audio", [alpha, image]).status,
      "unconfigured",
    );
  }
  // applying a resolution writes the model and the configuration id
  {
    const settings = { model: "本地交互演示", modelConfigId: undefined };
    const next = applyModelResolution(
      settings,
      resolveGenerationModel({}, "video", [alpha]),
    );
    assert.equal(next.model, "alpha-video");
    assert.equal(next.modelConfigId, alpha.id);
  }
  // orphaned and unconfigured keep the stored values untouched
  {
    const orphaned = { model: "旧模型", modelConfigId: "video:gone" };
    assert.deepEqual(
      applyModelResolution(
        orphaned,
        resolveGenerationModel(orphaned, "video", [alpha]),
      ),
      orphaned,
    );
    const unconfigured = { model: "旧模型", modelConfigId: undefined };
    assert.deepEqual(
      applyModelResolution(
        unconfigured,
        resolveGenerationModel(unconfigured, "audio", []),
      ),
      unconfigured,
    );
  }
});

test("Model Resolution — newNodeGenerationSettings", () => {
  // a new image node takes the selected adapter's ratio and size instead of the catalog 1:1
  {
    const seedream = config("image", "doubao-seedream-5.0-flash", {
      protocol: "volcengine",
      inputRules: {
        ...image.inputRules,
        imageOutputs: [{ aspectRatio: "auto", size: "2K" }],
      },
    });
    const settings = newNodeGenerationSettings("image", [seedream]);
    assert.equal(settings.modelConfigId, seedream.id);
    assert.equal(settings.aspectRatio, "auto");
    assert.ok(["auto", "2K"].includes(settings.resolution));
  }
  // a new image node keeps a ratio the adapter declares
  {
    const fixed = config("image", "fixed-sizes", {
      inputRules: {
        ...image.inputRules,
        imageOutputs: [
          { aspectRatio: "1:1", size: "1024x1024" },
          { aspectRatio: "3:2", size: "1536x1024" },
        ],
      },
    });
    const settings = newNodeGenerationSettings("image", [fixed]);
    assert.equal(settings.aspectRatio, "1:1");
    assert.ok(["auto", "1024x1024"].includes(settings.resolution));
  }
  // without a configured model a new node keeps the catalog defaults
  {
    const settings = newNodeGenerationSettings("image", []);
    assert.equal(settings.modelConfigId, undefined);
    assert.equal(settings.aspectRatio, "1:1");
    assert.equal(settings.resolution, "2K");
  }
  // new image nodes replace unsupported catalog sizing with adapter defaults
  {
    const model = config("image", "moss-image-sft-1.0", {
      inputRules: { profile: "moss-image", allowedKinds: ["text"], maxImages: 0,
        maxVideos: 0, maxAudios: 0, videoModes: [],
        imageOutputs: [{ aspectRatio: "1:1", size: "1024x1024" }] },
    });
    const settings = newNodeGenerationSettings("image", [model], { image: model.id });
    assert.equal(settings.modelConfigId, model.id);
    assert.equal(settings.resolution, "auto");
    assert.equal(settings.aspectRatio, "1:1");
    assert.equal(backendBlocker({ ...settings, prompt: "Cloud cinema" }, [], [model]), null);
  }
  // prompt length precheck follows the model's published limit and counts Unicode characters
  {
    const model = config("image", "moss-image-sft-1.0", {
      inputRules: { ...image.inputRules, allowedKinds: ["text"], maxImages: 0,
        maxPromptCharacters: 4000,
        imageOutputs: [{ aspectRatio: "1:1", size: "1024x1024" }] },
    });
    const settings = newNodeGenerationSettings("image", [model]);
    assert.equal(backendBlocker({ ...settings, prompt: "🎬".repeat(4000) }, [], [model]), null);
    const previous = getActiveLocale();
    try {
      for (const locale of ["zh-CN", "en-US"] as const) {
        setActiveLocale(locale);
        assert.equal(
          backendBlocker({ ...settings, prompt: "🎬".repeat(4001) }, [], [model]),
          translate(locale, "errors.rules.promptTooLong", { limit: 4000 }),
        );
      }
    } finally {
      setActiveLocale(previous);
    }
    const stricter = { ...model, inputRules: { ...model.inputRules, maxPromptCharacters: 5 } };
    assert.ok(backendBlocker({ ...settings, prompt: "123456" }, [], [stricter]));
    const unlimited = { ...model, inputRules: { ...model.inputRules, maxPromptCharacters: null } };
    assert.equal(backendBlocker({ ...settings, prompt: "🎬".repeat(4001) }, [], [unlimited]), null);
  }
});

test("Model Resolution — config", () => {
  // MOSS layout JSON rejects text references with a localized explanation
  {
    const model = config("image", "moss-image-sft-1.0", {
      inputRules: { ...image.inputRules, profile: "moss-image", allowedKinds: ["text"], maxImages: 0,
        imageOutputs: [{ aspectRatio: "1:1", size: "1024x1024" }] },
    });
    const settings = { ...newNodeGenerationSettings("image", [model]),
      prompt: '{"summary":{"caption":"A lake"},"items":[]}' };
    const note = createNode("text", undefined, { text: "Blue water" });
    const previous = getActiveLocale();
    try {
      for (const locale of ["zh-CN", "en-US"] as const) {
        setActiveLocale(locale);
        const issue = backendBlocker(settings, [note], [model]);
        assert.ok(issue);
        assert.match(issue, /JSON/);
        if (locale === "en-US") assert.doesNotMatch(issue, /[\u3400-\u9fff]/);
        assert.equal(backendBlocker(settings, [], [model]), null);
        assert.equal(backendBlocker({ ...settings, prompt: "A lake" }, [note], [model]), null);
      }
    } finally {
      setActiveLocale(previous);
    }
  }
  // a published default voice prefills a required selection without naming the provider
  {
    const model = config("audio", "glm-tts", {
      inputRules: { profile: "zhipu-speech", allowedKinds: [], maxImages: 0, maxVideos: 0, maxAudios: 0,
        videoModes: [], voiceRequired: true, referencesAllowed: false, defaultVoice: "tongtong" },
    });
    const settings = { ...newNodeGenerationSettings("audio", [model]), prompt: "Read this text." };
    assert.equal(settings.voiceName, "tongtong");
    // A library selection always wins over the published default.
    const chosen = { ...settings, voiceName: "b7f05169-b935-522f-9b0a-b49336783d42" };
    assert.equal(serviceAudioSettings(chosen, model).voiceName, "b7f05169-b935-522f-9b0a-b49336783d42");
    // The same profile without a published default must not invent one.
    const { defaultVoice, ...withoutDefault } = model.inputRules;
    assert.equal(newNodeGenerationSettings("audio", [{ ...model, inputRules: withoutDefault }]).voiceName, undefined);
  }
  // MOSS speech prefills a valid Voice ID and preserves selected or cleared voices
  {
    const model = config("audio", "moss-tts-1.5-flash", {
      inputRules: { profile: "moss-speech", allowedKinds: [], maxImages: 0,
        maxVideos: 0, maxAudios: 0, videoModes: [], voiceRequired: true, referencesAllowed: false },
    });
    const settings = { ...newNodeGenerationSettings("audio", [model]), prompt: "Read this text." };
    assert.equal(settings.voiceName, "2890a3a4-0012-4997-a545-8b045fe83bbe");
    assert.equal(backendBlocker(settings, [], [model]), null);
    const voiceName = "7b6d1cef-9d2b-431d-b963-345678901234";
    assert.equal(serviceGenerationSettings({ ...settings, voiceName }, model, [], true).voiceName, voiceName);
    const cleared = { ...settings, voiceName: undefined };
    assert.equal(serviceGenerationSettings(cleared, model).voiceName, undefined);
    assert.equal(serviceAudioSettings(cleared, model).voiceName, undefined);
    const otherSpeech = { ...model, inputRules: { ...model.inputRules, profile: "other-speech" } };
    assert.equal(newNodeGenerationSettings("audio", [otherSpeech]).voiceName, undefined);
    const previous = getActiveLocale();
    try {
      for (const locale of ["zh-CN", "en-US"] as const) {
        setActiveLocale(locale);
        for (const invalid of [undefined, "", " ", "invalid voice"]) {
          assert.equal(backendBlocker({ ...settings, voiceName: invalid }, [], [model]),
            translate(locale, "errors.rules.voiceRequired"));
        }
        assert.equal(backendBlocker({ ...settings, voiceName }, [], [model]), null);
        assert.equal(serviceVoice({ voiceName }), voiceName);
        for (const source of [createNode("text", undefined, { text: "Unsent context" }), createNode("image")]) {
          assert.equal(backendBlocker({ ...settings, voiceName }, [source], [model]),
            translate(locale, "errors.rules.referencesUnsupported"));
        }
      }
      const optional = { ...model, inputRules: { ...model.inputRules, voiceRequired: undefined, referencesAllowed: undefined } };
      assert.equal(backendBlocker(settings, [], [optional]), null);
    } finally {
      setActiveLocale(previous);
    }
  }
  // Flash publishes only 720P, 3–20 seconds and rejects a last frame
  {
    const flash = config("video", "kling-4.0-flash", {
      protocol: "kling_video", connectionType: "api", authMode: "bearer",
      inputRules: { profile: "kling-official", allowedKinds: ["text", "image"], maxImages: 10,
        maxVideos: 0, maxAudios: 0, videoModes: ["first_frame", "reference"], frameRoles: ["first_frame"],
        generateAudioOptions: [true], aspectRatios: ["21:9", "16:9", "9:16", "1:1"], outputResolutions: ["720P"],
        videoCapabilities: { outputs: [{ resolution: "720P", durations: Array.from({ length: 18 }, (_, index) => index + 3) }],
          defaultResolution: "720P", defaultDuration: 5, dimensionStep: 2 } },
    });
    const settings = serviceGenerationSettings({ ...generationDefaults("video"), modelConfigId: flash.id,
      prompt: "Flash test", resolution: "1080P", durationSeconds: 30 }, flash);
    assert.equal(settings.resolution, "720P");
    assert.equal(settings.durationSeconds, 5);
    assert.deepEqual(backendDurations(flash), Array.from({ length: 18 }, (_, index) => index + 3));
    assert.deepEqual(backendResolutions(settings, flash), ["auto", "720P"]);
    assert.ok(backendBlocker({ ...settings, videoMode: "first-last", lastFrameNodeId: "tail" }, [], [flash]));
  }
});

test("Kling preview keeps text ratios in its only video mode", () => {
  const model = config("video", "kling-4.5-preview", {
    protocol: "kling_video", connectionType: "api", authMode: "bearer",
    inputRules: { profile: "kling-official", allowedKinds: ["text", "image"], maxImages: 2,
      maxVideos: 0, maxAudios: 0, videoModes: ["first_frame"], aspectRatios: ["16:9", "3:4"] },
  });
  const settings = serviceGenerationSettings({ ...generationDefaults("video"), modelConfigId: model.id,
    videoMode: "first-last", aspectRatio: "3:4" }, model);
  assert.deepEqual(backendAspectRatios(settings, model), ["auto", "16:9", "3:4"]);
  assert.equal(settings.aspectRatio, "3:4");
});

// Model Storage
test("Model Storage — mergeLoadedStorage", () => {
  // a late storage read does not overwrite values the user already typed
  {
    const typed = {
      accessKey: "typed-access",
      secretKey: "typed-secret",
      bucket: "typed-bucket",
      region: "typed-region",
    };
    assert.deepEqual(
      mergeLoadedStorage(typed, { bucket: "stored-bucket", region: "stored-region" }),
      typed,
    );
  }
  // a late storage read fills only the fields the user left blank
  {
    const empty = { accessKey: "", secretKey: "", bucket: "", region: "" };
    assert.deepEqual(
      mergeLoadedStorage(empty, { bucket: "stored-bucket", region: "stored-region" }),
      { ...empty, bucket: "stored-bucket", region: "stored-region" },
    );
  }
});

// Row Outcome
const t = ((key: string) => key) as unknown as Translate;
const value = (operations: { status: string; reasonCode: string }[]) =>
  ({ operations }) as unknown as ModelAvailability;

test("Row Outcome — rowOutcome / value", () => {
  // input reasons stay unknown instead of claiming the model is unsupported
  {
    for (const notice of [
      "input_unsupported",
      "input_count_unsupported",
      "required_inputs_missing",
    ]) {
      const outcome = rowOutcome(value([]), notice, t);
      assert.equal(outcome.kind, "unknown", notice);
      assert.equal(rowMark[outcome.kind], "");
    }
    assert.equal(
      rowOutcome(value([]), "required_inputs_missing", t).text,
      "availability.rowOutcome.inputsMissing",
    );
  }
  // query failures stay unknown and expiry keeps its own mark
  {
    const failed = rowOutcome(value([]), "protocol_unavailable", t);
    assert.equal(failed.kind, "unknown");
    assert.equal(failed.text, "availability.rowOutcome.protocolUnavailable");
    const expired = rowOutcome(value([]), "observation_expired", t);
    assert.equal(expired.kind, "expired");
    assert.equal(rowMark.expired, "");
  }
  // operation states decide the row when no notice applies
  {
    const passed = value([{ status: "available", reasonCode: "supported" }]);
    assert.equal(rowOutcome(passed, null, t).kind, "passed");
    assert.equal(rowMark.passed, "✓");

    const unsupported = value([
      { status: "unavailable", reasonCode: "route_disabled" },
    ]);
    assert.equal(rowOutcome(unsupported, null, t).kind, "unsupported");

    const unknown = value([
      { status: "unknown", reasonCode: "model_not_declared" },
    ]);
    assert.equal(rowOutcome(unknown, null, t).kind, "unknown");
    assert.equal(rowMark.unknown, "");

    const mixed = value([
      { status: "available", reasonCode: "supported" },
      { status: "unavailable", reasonCode: "output_unsupported" },
    ]);
    assert.equal(rowOutcome(mixed, null, t).kind, "unsupported");
  }
});

test("Seedance 2.6 uses standard Ark and checks the edit source before submission", () => {
  const preset = PROVIDER_PRESETS.find((item) => item.id === "ark-video")!;
  assert.equal(preset.url, "https://ark.cn-beijing.volces.com/api/v3");
  assert.deepEqual(preset.modelsByKind?.video, ["doubao-seedance-2-6-261215"]);
  const ark = config("video", "doubao-seedance-2-6-261215", {
    protocol: "volcengine", connectionType: "api", authMode: "bearer",
    inputRules: {
      profile: "seedance-2.6", allowedKinds: ["text", "image", "audio", "video"],
      maxImages: 30, maxVideos: 10, maxAudios: 10,
      videoModes: ["first_frame", "reference"], frameRoles: ["first_frame", "last_frame"],
      aspectRatios: ["16:9", "9:16"], outputResolutions: ["720P", "1080P", "4K"],
    },
  });
  const settings = serviceGenerationSettings({
    ...generationDefaults("video"), modelConfigId: ark.id, prompt: "Change the sky",
    videoMode: "reference", aspectRatio: "16:9",
    seedance: {
      taskType: "edit", priority: 0, expiresAfter: 3600,
      webSearch: false, arkMedia: [],
    },
  }, ark);
  assert.equal(settings.aspectRatio, "auto");
  assert.ok(backendBlocker(settings, [], [ark]));
  const seedance = { ...settings.seedance!, arkMedia: [{ role: "reference_video" as const, uri: "asset://asset-sample" }] };
  assert.equal(backendBlocker({ ...settings, seedance }, [], [ark]), null);
  const other = config("video", "other");
  assert.equal(serviceGenerationSettings(settings, other, [], true).seedance, undefined);
});
