import test from "node:test";
import assert from "node:assert/strict";
import type { GenerationFailure } from "../../../apps/web/src/contracts/generated.ts";
import { generationFailureMessage } from "../../../apps/web/src/features/canvas/generationFailureText.ts";
import { setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";

function failure(patch: Partial<GenerationFailure>): GenerationFailure {
  return {
    category: "input",
    stage: "submit",
    message: "生成服务拒绝了输入内容或参数。",
    suggestion: "请检查生成要求、参数和模型支持范围。",
    providerCode: null,
    requestId: null,
    httpStatus: 400,
    providerStatus: null,
    ...patch,
  };
}

test("unknown 429 includes service load without diagnosing account quota", () => {
  for (const message of [
    "模型调用频率或配额受限。",
    "模型服务繁忙或请求受限。",
  ]) {
    const value = failure({ category: "rate_limit", httpStatus: 429, message });
    setActiveLocale("en-US");
    assert.match(generationFailureMessage(value), /busy|overload/i);
    assert.doesNotMatch(generationFailureMessage(value), /quota|balance/i);
    setActiveLocale("zh-CN");
    assert.match(generationFailureMessage(value), /服务繁忙/);
    assert.doesNotMatch(generationFailureMessage(value), /额度|余额/);
  }
});

test("an account change explains why an unknown MAGI-2 submission cannot be replayed", () => {
  const value = failure({ category: "protocol", stage: "prepare",
    message: "原请求的 Higgsfield API Key ID 已变化，请恢复原连接后再恢复任务。" });
  setActiveLocale("en-US");
  assert.match(generationFailureMessage(value), /Restore the original connection/);
  setActiveLocale("zh-CN");
  assert.match(generationFailureMessage(value), /恢复原连接/);
});

test("non-public download DNS explains the cause in both languages", () => {
  const value = failure({
    category: "protocol",
    stage: "download",
    httpStatus: null,
    message: "生成结果地址解析为非公网地址，下载已停止。",
  });
  setActiveLocale("en-US");
  assert.match(generationFailureMessage(value), /non-public address/);
  assert.match(generationFailureMessage(value), /DNS/);
  setActiveLocale("zh-CN");
  assert.match(generationFailureMessage(value), /域名解析/);
});

test("public-link failures explain the link problem in both languages", () => {
  for (const [message, english, chinese] of [
    ["视频链接不能指向内网或本机地址。", /public http\(s\) address/, /http\(s\) 地址/],
    ["视频链接需为 4 秒至 6 分钟的视频。", /4-second to 6-minute/, /4 秒至 6 分钟/],
    ["视频超过 50 MB，请改用较短的视频或直接上传视频。", /over 50 MB/, /50 MB/],
    ["这个网页视频不支持服务端转存，请改用视频直链或上传视频。", /Use a direct video link/, /视频直链/],
    ["网页视频需要先配置对象存储转存，或改用视频直链/上传视频。", /needs object storage/, /对象存储/],
  ] as const) {
    const value = failure({ category: "input", stage: "prepare", message });
    setActiveLocale("en-US");
    assert.match(generationFailureMessage(value), english);
    setActiveLocale("zh-CN");
    assert.match(generationFailureMessage(value), chinese);
  }
});

test("known persisted failures are translated without showing backend Chinese", () => {
  setActiveLocale("en-US");
  assert.equal(
    generationFailureMessage(failure({})),
    "The generation service rejected the input or parameters.",
  );
  assert.equal(
    generationFailureMessage(failure({ message: "供应商任务已取消。" })),
    "The provider task was cancelled.",
  );
  setActiveLocale("zh-CN");
  assert.equal(
    generationFailureMessage(failure({})),
    "生成服务拒绝了输入内容或参数。",
  );
});

test("new provider messages fall back to category, stage and status", () => {
  setActiveLocale("en-US");
  assert.equal(
    generationFailureMessage(
      failure({ category: "authentication", message: "provider-defined text" }),
    ),
    "Generation service authentication failed. Check the API key in settings.",
  );
  assert.equal(
    generationFailureMessage(
      failure({
        category: "temporary",
        stage: "download",
        message: "new provider text",
      }),
    ),
    "The generated result could not be downloaded.",
  );
  assert.equal(
    generationFailureMessage(
      failure({
        category: "provider",
        stage: "cancel",
        httpStatus: 404,
        message: "new provider text",
      }),
    ),
    "The provider could not find this task.",
  );
  setActiveLocale("zh-CN");
});

test("Kling content-policy rejection remains explicit in both languages", () => {
  const value = failure({
    providerCode: "1301",
    message: "供应商判定提示词或参考图片违反内容政策，已拒绝生成。",
  });
  setActiveLocale("en-US");
  assert.match(generationFailureMessage(value), /content policy/);
  setActiveLocale("zh-CN");
  assert.match(generationFailureMessage(value), /内容政策/);
});

test("local subtitle refusals keep their specific guidance in both languages", () => {
  const value = failure({
    category: "input",
    message: "字幕时间轴超出视频时长，请改用与该视频对应的 SRT。",
  });
  setActiveLocale("en-US");
  assert.match(generationFailureMessage(value), /subtitle timeline/i);
  assert.match(generationFailureMessage(value), /referenced video/i);
  setActiveLocale("zh-CN");
  assert.match(generationFailureMessage(value), /字幕时间轴/);
  assert.match(generationFailureMessage(value), /对应的 SRT/);
});

test("a stored object-storage failure keeps its storage guidance in both languages", () => {
  for (const message of [
    "该任务需要先配置对象存储，方舟只能拉取可访问的地址。",
    "素材上传失败，请检查对象存储配置后重试。",
    "字幕上传失败，请检查对象存储配置后重试。",
    "视频上传失败，请检查对象存储配置后重试。",
  ]) {
    const value = failure({ category: "input", httpStatus: 422, message });
    setActiveLocale("en-US");
    assert.match(generationFailureMessage(value), /object storage/i);
    assert.doesNotMatch(generationFailureMessage(value), /[㐀-鿿]/);
    setActiveLocale("zh-CN");
    assert.match(generationFailureMessage(value), /对象存储/);
  }
});

test("submission unknown failures remain explicit", () => {
  setActiveLocale("en-US");
  assert.equal(
    generationFailureMessage(
      failure({
        category: "submission_unknown",
        stage: "submit",
        httpStatus: null,
        message: "生成请求的提交结果不明。",
      }),
    ),
    "The submission result is unknown. Check with the provider before retrying.",
  );
  setActiveLocale("zh-CN");
});

for (const message of [
  "当前账户没有调用该模型的权限。",
  "生成服务拒绝了访问请求。",
]) {
  test(`403 access checks are useful in both languages for ${message}`, () => {
    try {
      const details = failure({
        category: "permission",
        httpStatus: 403,
        providerCode: "permission_error",
        message,
      });
      setActiveLocale("en-US");
      const english = generationFailureMessage(details);
      assert.match(english, /denied access/i);
      assert.match(english, /API key/i);
      assert.match(english, /permissions/i);
      assert.match(english, /security polic/i);
      assert.doesNotMatch(english, /[\u3400-\u9fff]/);
      setActiveLocale("zh-CN");
      const chinese = generationFailureMessage(details);
      assert.match(chinese, /拒绝了访问请求/);
      assert.match(chinese, /API Key/);
      assert.match(chinese, /权限/);
      assert.match(chinese, /安全策略/);
    } finally {
      setActiveLocale("zh-CN");
    }
  });
}

test("voice_not_found identifies the voice before generic 404 or input failures", () => {
  try {
    setActiveLocale("en-US");
    const english = "The voice was not found or is unavailable to this account. Select an available voice in the voice library.";
    const chinese = "该音色不存在或当前账户无权使用，请在音色库重新选择可用音色。";
    // MOSS reports a voice_not_found code; Zhipu reports code 1214 with this backend message.
    const zhipu = failure({ providerCode: "1214", httpStatus: 400, category: "input", message: "所选音色不存在或不可用。" });
    assert.equal(generationFailureMessage(failure({ providerCode: "voice_not_found", httpStatus: 404 })), english);
    assert.equal(generationFailureMessage(zhipu), english);
    setActiveLocale("zh-CN");
    assert.equal(generationFailureMessage(failure({ providerCode: "voice_not_found", httpStatus: 404 })), chinese);
    assert.equal(generationFailureMessage(zhipu), chinese);
  } finally {
    setActiveLocale("zh-CN");
  }
});

test("provider moderation verdicts are explained in both languages", () => {
  const moderated = (message: string) =>
    failure({
      stage: "poll",
      httpStatus: 200,
      providerStatus: "failed",
      providerCode: "1027",
      message,
    });
  setActiveLocale("en-US");
  assert.match(
    generationFailureMessage(
      moderated("供应商判定输入内容涉及敏感信息，已拒绝生成。"),
    ),
    /flagged the input as sensitive/,
  );
  assert.match(
    generationFailureMessage(
      moderated("供应商判定生成内容涉及敏感信息，已拒绝交付。"),
    ),
    /flagged the generated content as sensitive/,
  );
  setActiveLocale("zh-CN");
  assert.match(
    generationFailureMessage(
      moderated("供应商判定生成内容涉及敏感信息，已拒绝交付。"),
    ),
    /生成内容涉及敏感信息/,
  );
});

test("MiniMax missing voices use the shared localized message", () => {
  const value = failure({ providerCode: "2054", httpStatus: 200, message: "所选音色不存在或不可用。" });
  try {
    setActiveLocale("en-US");
    assert.match(generationFailureMessage(value), /voice library/);
    assert.doesNotMatch(generationFailureMessage(value), /MOSS|[\u3400-\u9fff]/);
    setActiveLocale("zh-CN");
    assert.match(generationFailureMessage(value), /音色库/);
    assert.doesNotMatch(generationFailureMessage(value), /MOSS/);
  } finally { setActiveLocale("zh-CN"); }
});

test("generated video save-limit errors distinguish known totals, received bytes, and legacy records", () => {
  const limitBytes = 1024 * 1024;
  const oversized = (videoSaveLimit?: GenerationFailure["videoSaveLimit"]) => failure({
    category: "local",
    stage: "download",
    httpStatus: 413,
    message: "生成视频超限 / Generated video exceeds the limit (1 MiB; 2097152 bytes).",
    videoSaveLimit,
  });
  const received = oversized({ limitBytes, bytes: limitBytes + 1, sizeKind: "received" });
  const total = oversized({ limitBytes, bytes: 2 * limitBytes, sizeKind: "total" });
  const legacy = oversized();
  const count = new Intl.NumberFormat().format(limitBytes + 1);
  const totalCount = new Intl.NumberFormat().format(2 * limitBytes);

  try {
    for (const [locale, receivedText, totalText, legacyText, resumeText] of [
      ["en-US", `Received at least ${count} bytes, above the 1 MiB save limit. The total size is unknown.`,
        `The result is about 2 MiB (${totalCount} bytes), above the 1 MiB save limit.`,
        "The generated video is above the 1 MiB save limit.", "without generating again"],
      ["zh-CN", `已接收至少 ${count} 字节，超过 1 MiB 的保存上限；成片总大小未知。`,
        `已知成片大小约 2 MiB（${totalCount} 字节），超过 1 MiB 的保存上限。`,
        "生成视频超过 1 MiB 的保存上限。", "无需重新生成"],
    ] as const) {
      setActiveLocale(locale);
      for (const [value, prefix] of [[received, receivedText], [total, totalText], [legacy, legacyText]] as const) {
        const message = generationFailureMessage(value);
        assert.ok(message.startsWith(prefix), message);
        assert.ok(message.includes(resumeText), message);
      }
      const legacyMessage = generationFailureMessage(legacy);
      assert.ok(!legacyMessage.includes("2097152") && !legacyMessage.includes(totalCount), legacyMessage);
    }
  } finally {
    setActiveLocale("zh-CN");
  }
});
