import assert from "node:assert/strict";
import test from "node:test";
import {
  availabilityCardDetails,
  availabilityNotice,
  availabilityRow,
  availabilitySummary,
} from "../../../apps/web/src/features/providers/availabilityPresentation.ts";
import { assistantToolText } from "../../../apps/web/src/features/assistant/assistantToolText.ts";
import { toolTaskError } from "../../../apps/web/src/features/media-tools/toolTaskText.ts";
import { toolReasonText } from "../../../apps/web/src/features/media-tools/toolReasonText.ts";
import { setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";
import {
  availabilityProfile,
  availabilityReason,
} from "../../../apps/web/src/backend/availability.ts";
import type {
  ModelAvailability,
  OperationAvailability,
} from "../../../apps/web/src/contracts/generated.ts";

const operation = (
  profile: string,
  reasonCode = "supported",
): OperationAvailability => ({
  operation: "image_edit",
  profile,
  path: "/v1/images/edits",
  method: "POST",
  output: "image",
  status: reasonCode === "supported" ? "available" : "unknown",
  reasonCode,
  checkedAt: null,
  expiresAt: null,
  inputDetails: [],
});
const availability = (
  operations: OperationAvailability[],
): ModelAvailability => ({
  configId: "one",
  modelId: "served",
  identity: "one",
  autoCheck: false,
  status: "unknown",
  reasonCode: "mixed_operations",
  checkedAt: null,
  expiresAt: null,
  revision: "test",
  operations,
});

test("transcription has its own request label in both languages", () => {
  setActiveLocale("zh-CN");
  assert.equal(availabilityProfile("audio_to_text"), "语音转录");
  setActiveLocale("en-US");
  assert.equal(availabilityProfile("audio_to_text"), "Speech transcription");
});

test("normal cards have no aggregate summary; shared expiry is presented once", () => {
  setActiveLocale("en-US");
  assert.equal(
    availabilityNotice(availability([operation("text_to_image")])),
    null,
  );
  const stale = operation("image_to_image", "observation_expired");
  const notice = availabilityNotice(
    availability([stale, { ...stale, profile: "images_to_image" }]),
  );
  assert.equal(notice, "observation_expired");
  assert.deepEqual(availabilityRow(stale, notice), {
    status: "unknown",
    muted: true,
    text: "—",
  });
  assert.equal(
    availabilityRow(operation("image_to_image", "input_count_unknown"), null)
      .text,
    "Image count not confirmed",
  );
});

test("a shared failed check covers secondary unknown projections", () => {
  for (const reason of [
    "not_checked",
    "connection_failed",
    "authentication_failed",
    "protocol_unavailable",
    "query_failed",
    "observation_expired",
  ]) {
    const multi = operation("images_to_image", "input_count_unknown");
    const value = {
      ...availability([
        operation("text_to_image", reason),
        operation("image_to_image", reason),
        multi,
      ]),
      reasonCode: reason,
    };
    const notice = availabilityNotice(value);
    assert.equal(notice, reason);
    assert.deepEqual(availabilityRow(multi, notice), {
      status: "unknown",
      muted: true,
      text: "—",
    });
  }
  for (const [locale, expected] of [
    [
      "zh-CN",
      [
        "检查结果已过期，请刷新",
        "无法连接服务，请检查地址",
        "认证失败，请检查密钥",
        "不支持",
        "待确认",
      ],
    ],
    [
      "en-US",
      [
        "Results expired. Refresh to check again.",
        "Cannot connect. Check the service URL.",
        "Authentication failed. Check the API key.",
        "Not supported",
        "Unknown",
      ],
    ],
  ] as const) {
    setActiveLocale(locale);
    assert.deepEqual(
      [
        "observation_expired",
        "connection_failed",
        "authentication_failed",
        "profile_unsupported",
        "mixed_operations",
      ].map(availabilityReason),
      expected,
    );
  }
});

test("a failed query keeps its reason instead of expiring with the retry window", () => {
  setActiveLocale("en-US");
  const now = Date.now();
  const failed = {
    ...operation("text_to_image", "protocol_unavailable"),
    checkedAt: now - 10_000,
    expiresAt: now - 8_000,
  };
  assert.equal(
    availabilitySummary(availability([failed])),
    availabilityReason("protocol_unavailable"),
  );

  const expired = {
    ...operation("text_to_image"),
    checkedAt: now - 60_000,
    expiresAt: now - 30_000,
  };
  assert.equal(
    availabilitySummary(availability([expired])),
    availabilityReason("observation_expired"),
  );
});

test("shared input requirements appear once, differing route limits keep their scope", () => {
  const detail = {
    name: "image",
    source: "service" as const,
    support: "supported" as const,
    minCount: 1,
    maxCount: 3,
    min: null,
    max: null,
    multipleOf: null,
    values: null,
  };
  const first = {
    ...operation("image_to_image"),
    inputDetails: [detail, { ...detail, name: "private_unknown_field" }],
  };
  const second = { ...operation("images_to_image"), inputDetails: [detail] };
  assert.equal(availabilityCardDetails([first, second]).length, 1);
  assert.equal(availabilityCardDetails([first, second])[0].scope, undefined);
  assert.equal(
    availabilityCardDetails([
      first,
      { ...second, inputDetails: [{ ...detail, maxCount: 4 }] },
    ]).length,
    2,
  );
  assert.match(
    availabilityCardDetails([
      first,
      { ...second, inputDetails: [{ ...detail, maxCount: 4 }] },
    ])[0].scope!,
    /Single-image/,
  );
  setActiveLocale("zh-CN");
  assert.equal(availabilityCardDetails([first])[0].label, "图片");
  assert.equal(availabilityCardDetails([first])[0].source, "服务声明");
});

test("tools and assistant retain concrete capability and selection failures in either language", () => {
  const cases = [
    ["该模型不支持文字回复。", "This model does not support text replies."],
    ["服务未开放图片编辑。", "The service has not enabled image editing."],
    ["最多支持 2 张图片，当前为 3 张。", "Up to 2 images; 3 added."],
    ["该工具需要 2 张来源图片。", "This tool requires 2 source images."],
    [
      "图片宽度不符合服务要求。",
      "Image width does not meet the service requirements.",
    ],
    [
      "选区与图片的尺寸不一致。",
      "The selection and image dimensions must match.",
    ],
    ["请提供图片或音频。", "Provide images or audio."],
    [
      "首帧图片输入数量不足：至少需要 2，当前请求提供 1。",
      "Not enough inputs (a first-frame image): at least 2 required; this request provides 1.",
    ],
    [
      "图片输入数量不足：至少需要 2，当前请求提供 0。",
      "Not enough inputs (images): at least 2 required; this request provides 0.",
    ],
    [
      "该模型不支持首帧图片输入。",
      "This model does not accept a first-frame image.",
    ],
    [
      "该模型不支持参考视频输入。",
      "This model does not accept a reference video.",
    ],
    [
      "该模型不支持编辑源视频输入。",
      "This model does not accept a source video for editing.",
    ],
    [
      "该模型不支持视频编辑蒙版输入。",
      "This model does not accept a video editing mask.",
    ],
    [
      "该模型不支持音频编辑蒙版输入。",
      "This model does not accept an audio editing mask.",
    ],
    [
      "视频生成模式不符合服务要求。",
      "Video task mode does not meet the service requirements.",
    ],
  ];
  for (const [zh, en] of cases) {
    setActiveLocale("en-US");
    assert.equal(
      assistantToolText(zh, undefined, "capability_unavailable"),
      en,
    );
    assert.equal(toolReasonText(zh), en);
    assert.equal(toolTaskError(zh), en);
    setActiveLocale("zh-CN");
    assert.equal(
      assistantToolText(zh, undefined, "capability_unavailable"),
      zh,
    );
    assert.equal(toolTaskError(zh), zh);
  }
});
