import assert from "node:assert/strict";
import test from "node:test";
import { parseScreenplay } from "../../../apps/web/src/features/canvas/screenplay.ts";
import { catalogs, setActiveLocale, translate } from "../../../apps/web/src/i18n/messages.ts";
import {
  applyCommand,
  createDocument,
  createNode,
  TEXT_NODE_MIN_SIZE,
} from "../../../apps/web/src/features/providers/model.ts";
import {
  beginTransaction,
  commitTransaction,
  createHistory,
  executeCommand,
  undo,
  recordChange,
} from "../../../apps/web/src/features/canvas/history.ts";
import { authorFlowChanges } from "../../../apps/web/src/features/canvas/workspaceInteraction.ts";
import {
  anchorInViewport,
  composerPopoverPlacement,
} from "../../../apps/web/src/features/canvas/composerPopoverGeometry.ts";
import type { GenerationFailure } from "../../../apps/web/src/contracts/generated.ts";
import { generationFailureMessage } from "../../../apps/web/src/features/canvas/generationFailureText.ts";
import { promptOptimizationNoticeKeys } from "../../../apps/web/src/features/canvas/promptOptimization.ts";
import { maskSecrets } from "../../../apps/web/src/features/canvas/secretText.ts";
import { linkHost, linkTitle } from "../../../apps/web/src/features/canvas/videoLinkLabel.ts";
import {
  parseBannerSnapshot,
  parseBannerSnapshotText,
  serializeBannerSnapshot,
} from "../../../apps/web/src/domain/bannerSnapshot.ts";
import { composerReferenceVisibility } from "../../../apps/web/src/features/canvas/composerReferenceVisibility.ts";
import {
  agentNodeSettings,
  agentGenerationBlocker,
  applyTextGenerationResult,
  resolveTextSource,
} from "../../../apps/web/src/features/canvas/textGeneration.ts";
import { parseDocument, serializeDocument } from "../../../apps/web/src/features/canvas/storage.ts";
import {
  parseGenerationJob,
  applyRecoveredGenerationResults,
} from "../../../apps/web/src/features/canvas/generationHistory.ts";
import {
  referencePresentation,
  referenceSnapshot,
} from "../../../apps/web/src/features/canvas/referenceEvidence.ts";
import { generationDefaults } from "../../../apps/web/src/features/canvas/generationCatalog.ts";
import type { ModelConfig } from "../../../apps/web/src/backend/rules.ts";
import type { ChatMessage } from "../../../apps/web/src/backend/chat.ts";
import { headingCatalogRuntimes, replyModelLine } from "../../../apps/web/src/features/canvas/replyHeading.ts";
import type { Translate } from "../../../apps/web/src/i18n/I18nProvider.tsx";
import { cueAt, parseSrt } from "../../../apps/web/src/features/canvas/subtitles.ts";

// Canvas Text
test("Canvas Text — text resize clamps each axis, preserves Markdown, and commits one undo step", () => {
  // text resize clamps each axis, preserves Markdown, and commits one undo step
  {
    const text = createNode(
      "text",
      { x: 12, y: 24 },
      { text: "# Heading\n\n```js\nconst x = `原文`;\n```" },
    );
    const doc = { ...createDocument(), nodes: [text] };
    let history = beginTransaction(createHistory(doc));
    for (const dimensions of [
      { width: 600, height: 60 },
      { width: 10, height: 400 },
    ]) {
      const command = authorFlowChanges(
        [{ type: "dimensions", id: text.id, dimensions, setAttributes: true }],
        { cancelled: false, dragging: false, moved: true },
      );
      history = executeCommand(history, command!);
      assert.equal(history.past.length, 0);
    }
    history = commitTransaction(history);
    assert.equal(history.past.length, 1);
    assert.equal(history.present.nodes[0]!.width, TEXT_NODE_MIN_SIZE.width);
    assert.equal(history.present.nodes[0]!.height, 400);
    assert.equal(history.present.nodes[0]!.data, text.data);
    assert.deepEqual(undo(history).present, doc);
    const short = applyCommand(doc, {
      type: "resize-node",
      id: text.id,
      width: 550,
      height: 10,
    });
    assert.equal(short.nodes[0]!.height, TEXT_NODE_MIN_SIZE.height);
    assert.equal(short.nodes[0]!.width, 550);
  }
  // text locks, including a locked parent, reject resize and source edits
  {
    const parent = { ...createNode("group"), locked: true };
    for (const text of [
      { ...createNode("text"), locked: true },
      { ...createNode("text"), parentId: parent.id },
    ]) {
      const doc = { ...createDocument(), nodes: [parent, text] };
      assert.equal(
        applyCommand(doc, {
          type: "resize-node",
          id: text.id,
          width: 600,
          height: 400,
        }),
        doc,
      );
      assert.equal(
        applyCommand(doc, {
          type: "update-node",
          id: text.id,
          patch: { data: { text: "overwritten" } },
        }),
        doc,
      );
    }
  }
  // screenplay scenes retain source ranges, cast, silent action and mixed-language speech
  {
    const intro = "# 归途 🌙\r\n";
    const first = "## 场1 夜 内 车站\r\n出场：阿云、老乔\r\n△ 钟响。\r\n阿云（OS）：三二一。\r\n【字幕：次日】\r\n";
    const second = "## Scene 02 EXT. PLATFORM – DAY\nCast: Jo, Ann\nJo (VO): Here we go!\nAnn: Wait.";
    const text = intro + first + second;
    const script = parseScreenplay(text);
    assert.equal(script.preface, "# 归途 🌙\n");
    assert.deepEqual([...script.cast], ["阿云", "老乔", "Jo", "Ann"]);
    assert.equal(script.dialogueCount, 3);
    assert.equal(Math.ceil(script.seconds), 3);
    const scene = script.scenes[1]!;
    assert.equal(scene.number, 2);
    assert.equal(text.replaceAll("\r\n", "\n").slice(scene.start, scene.end), second);
    assert.deepEqual(script.scenes[0]!.lines.map(line => line.kind), ["action", "dialogue", "direction"]);
    assert.equal(parseScreenplay("## 场2 日 外\n△ 门关上了。").seconds, 0);
  }
  // public address cues stay in the scene without becoming cast or dialogue
  {
    const script = parseScreenplay([
      "## 场1 夜 外 站台", "出场：林夏、广播、陈舟", "广播（VO）：开往南川的车即将发车。",
      "林夏（VO）：是明天。", "陈舟：对。", "系统提示：请扫码。",
      "## Scene 2 EXT. PLATFORM", "Cast: Station announcement, Jo", "PA system (V.O.): Stand back.",
      "Jo (OS): Wait.", "Announcer: I heard you.", "广播员：请稍等。",
    ].join("\n"));
    assert.deepEqual([...script.cast], ["林夏", "陈舟", "Jo", "Announcer", "广播员"]);
    assert.deepEqual(script.scenes[0]?.cast, ["林夏", "陈舟"]);
    assert.deepEqual(script.scenes[1]?.cast, ["Jo"]);
    assert.equal(script.dialogueCount, 5);
    assert.deepEqual(script.scenes[0]?.lines[0], { kind: "direction", text: "广播（VO）：开往南川的车即将发车。" });
    assert.deepEqual([...script.scenes[0]!.speakers.keys()], ["林夏", "陈舟"]);
  }
  // script examples work in both locales, ordinary notes and fenced examples stay Markdown
  {
    for (const catalog of Object.values(catalogs)) {
      const example = String(catalog["script.example"]).replace("{number}", "4");
      assert.equal(parseScreenplay(example).scenes[0]?.number, 4);
      assert.equal(parseScreenplay(example).dialogueCount, 1);
      assert.equal(parseScreenplay("## Scene planning\n~~~md\n" + example + "\n~~~").scenes.length, 0);
      assert.equal(parseScreenplay("    " + example).scenes.length, 0);
    }
  }
});

test("Canvas Text — parseScreenplay", () => {
  // inline backticks do not hide scenes and fence info respects the marker
  {
    const { scenes } = parseScreenplay([
      "```INT. NIGHT```", "", "## Scene 1 INT. STATION",
      "   ````md`example`", "## 场2 日 外 站台",
      "~~~md`example`", "## Scene 8 SAMPLE", "~~~",
      "````markdown", "## Scene 9 SAMPLE", "````", "## Scene 3 EXT. ROAD",
    ].join("\n"));
    assert.deepEqual(scenes.map(scene => scene.number), [1, 2, 3]);
  }
  // indented code cannot open or close a screenplay fence
  {
    for (const marker of ["```", "~~~"]) {
      for (const indent of ["    ", "\t", " \t", "  \t", "   \t"]) {
        const source = [
          "Notes", "", indent + marker, indent + "## Scene 8 SAMPLE",
          indent + marker, "", "## Scene 1 INT. STATION",
          "   " + marker + "md", indent + marker, "## Scene 9 EXAMPLE",
          "  " + marker, "## 场2 夜 外 站台",
        ].join("\n");
        const { scenes } = parseScreenplay(source);
        assert.deepEqual(scenes.map(scene => scene.number), [1, 2]);
        assert.equal(source.slice(scenes[1]!.start), "## 场2 夜 外 站台");
      }
    }
  }
});

// Canvas Composer Popover
test("Canvas Composer Popover — popovers dismiss once panning carries the trigger off screen", () => {
  // popovers dismiss once panning carries the trigger off screen
  {
    const viewport = { left: 0, top: 0, right: 1200, bottom: 800 };
    const inside = { left: 500, top: 300, right: 600, bottom: 340 };
    assert.equal(anchorInViewport(inside, viewport), true);
    assert.equal(
      anchorInViewport({ ...inside, top: -20, bottom: 20 }, viewport),
      true,
    );
    assert.equal(
      anchorInViewport({ ...inside, top: -417, bottom: -389 }, viewport),
      false,
    );
    assert.equal(
      anchorInViewport({ ...inside, top: 850, bottom: 890 }, viewport),
      false,
    );
    assert.equal(
      anchorInViewport({ ...inside, left: -200, right: -100 }, viewport),
      false,
    );
    assert.equal(
      anchorInViewport({ ...inside, left: 1250, right: 1350 }, viewport),
      false,
    );
  }
  // composer popovers follow the trigger and choose usable space above or below the card
  {
    const viewport = { left: 0, top: 0, right: 1200, bottom: 800 };
    const size = { width: 366, height: 260 };
    const above = composerPopoverPlacement(
      { left: 950, top: 700, right: 1050, bottom: 740 },
      { left: 500, top: 480, right: 1180, bottom: 780 },
      size,
      viewport,
    );
    assert.equal(above.left, 822);
    assert.equal(above.top, 212);
    const below = composerPopoverPlacement(
      { left: 50, top: 180, right: 150, bottom: 220 },
      { left: 10, top: 30, right: 690, bottom: 330 },
      size,
      viewport,
    );
    assert.equal(below.left, 50);
    assert.equal(below.top, 338);
  }
  // tall option lists scroll inside available space and remain usable on a short narrow viewport
  {
    const scrolled = composerPopoverPlacement(
      { left: 500, top: 600, right: 600, bottom: 640 },
      { left: 200, top: 280, right: 880, bottom: 690 },
      { width: 366, height: 600 },
      { left: 0, top: 0, right: 1000, bottom: 720 },
    );
    assert.equal(scrolled.top, 12);
    assert.equal(scrolled.maxHeight, 260);

    const short = composerPopoverPlacement(
      { left: 300, top: 300, right: 340, bottom: 330 },
      { left: 0, top: 100, right: 380, bottom: 340 },
      { width: 440, height: 600 },
      { left: 10, top: 20, right: 390, bottom: 380 },
    );
    assert.deepEqual(short, { left: 22, top: 32, maxWidth: 356, maxHeight: 336 });
  }
  // duration overlays the composer directly above its trigger and stays on screen
  {
    const anchor = { left: 800, top: 700, right: 860, bottom: 728 };
    const composer = { left: 360, top: 350, right: 1040, bottom: 740 };
    const viewport = { left: 0, top: 0, right: 1200, bottom: 800 };
    const placed = composerPopoverPlacement(
      anchor,
      composer,
      { width: 340, height: 64 },
      viewport,
      "above-anchor",
    );
    assert.equal(placed.left, 660);
    assert.equal(placed.top, 628);
    assert.equal(placed.top + 64, anchor.top - 8);
    const edge = composerPopoverPlacement(
      { ...anchor, left: 1150, right: 1190 },
      composer,
      { width: 340, height: 64 },
      viewport,
      "above-anchor",
    );
    assert.equal(edge.left + 340, 1188);
  }
  // video settings fit beside the preview inside the available canvas
  {
    const composer = { left: 203, top: 524, right: 883, bottom: 822 };
    const anchor = { left: 359, top: 783, right: 448, bottom: 811 };
    const viewport = { left: 0, top: 0, right: 1440, bottom: 900 };
    const size = { width: 366, height: 358 };
    const space = {
      left: -69,
      right: 737,
      top: -400,
      mediaLeft: 240,
      mediaRight: 440,
    };
    const left = composerPopoverPlacement(
      anchor,
      composer,
      size,
      viewport,
      "outside-composer",
      space,
    );
    assert.equal(left.left, 134);
    assert.equal(left.left + left.maxWidth, 443 - 12);
    assert.equal(left.top + size.height, composer.top - 8);

    const right = composerPopoverPlacement(
      anchor,
      composer,
      size,
      viewport,
      "outside-composer",
      { ...space, mediaLeft: 50, mediaRight: 250, top: -230 },
    );
    assert.equal(right.left, composer.left + 250 + 12);
    assert.ok(right.left + size.width <= composer.left + space.right);
    assert.ok(right.top >= composer.top - 230 + 8);
    assert.equal(right.top + right.maxHeight, composer.top - 8);
  }
});

test("wide videos keep settings over the prompt and clear of the trigger", () => {
  const composer = { left: 160, top: 398, right: 733, bottom: 722 };
  const anchor = { left: 320, top: 655, right: 405, bottom: 683 };
  const viewport = { left: 0, top: 0, right: 1130, bottom: 800 };
  const size = { width: 366, height: 358 };
  const space = {
    left: 0,
    right: 573,
    top: -300,
    mediaLeft: 20,
    mediaRight: 550,
  };
  const panel = composerPopoverPlacement(
    anchor,
    composer,
    size,
    viewport,
    "outside-composer",
    space,
  );
  assert.equal(panel.top, composer.top);
  assert.equal(panel.top + panel.maxHeight, anchor.top - 8);
  assert.ok(
    panel.left >= composer.left && panel.left + size.width <= composer.right,
  );
});

// Generation Failure Text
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

test("Generation Failure Text — failure / setActiveLocale", () => {
  // unknown 429 includes service load without diagnosing account quota
  {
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
  }
  // an account change explains why an unknown MAGI-2 submission cannot be replayed
  {
    const value = failure({ category: "protocol", stage: "prepare",
      message: "原请求的 Higgsfield API Key ID 已变化，请恢复原连接后再恢复任务。" });
    setActiveLocale("en-US");
    assert.match(generationFailureMessage(value), /Restore the original connection/);
    setActiveLocale("zh-CN");
    assert.match(generationFailureMessage(value), /恢复原连接/);
  }
  // non-public download DNS explains the cause in both languages
  {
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
  }
  // public-link failures explain the link problem in both languages
  {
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
  }
  // known persisted failures are translated without showing backend Chinese
  {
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
  }
});

test("Generation Failure Text — setActiveLocale / generationFailureMessage", () => {
  // new provider messages fall back to category, stage and status
  {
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
  }
  // Kling content-policy rejection remains explicit in both languages
  {
    const value = failure({
      providerCode: "1301",
      message: "供应商判定提示词或参考图片违反内容政策，已拒绝生成。",
    });
    setActiveLocale("en-US");
    assert.match(generationFailureMessage(value), /content policy/);
    setActiveLocale("zh-CN");
    assert.match(generationFailureMessage(value), /内容政策/);
  }
  // local subtitle refusals keep their specific guidance in both languages
  {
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
  }
  // a stored object-storage failure keeps its storage guidance in both languages
  {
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
  }
  // submission unknown failures remain explicit
  {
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
  }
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

test("Generation Failure Text — voice_not_found identifies the voice before generic 404 or input failures", () => {
  // voice_not_found identifies the voice before generic 404 or input failures
  {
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
  }
  // provider moderation verdicts are explained in both languages
  {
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
  }
  // MiniMax missing voices use the shared localized message
  {
    const value = failure({ providerCode: "2054", httpStatus: 200, message: "所选音色不存在或不可用。" });
    try {
      setActiveLocale("en-US");
      assert.match(generationFailureMessage(value), /voice library/);
      assert.doesNotMatch(generationFailureMessage(value), /MOSS|[\u3400-\u9fff]/);
      setActiveLocale("zh-CN");
      assert.match(generationFailureMessage(value), /音色库/);
      assert.doesNotMatch(generationFailureMessage(value), /MOSS/);
    } finally { setActiveLocale("zh-CN"); }
  }
  // generated video save-limit errors distinguish known totals, received bytes, and legacy records
  {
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
  }
});

// Prompt Optimization
test("Prompt Optimization — promptOptimizationNoticeKeys", () => {
  // video frame fallback surfaces localized video and audio notices
  {
    const keys = promptOptimizationNoticeKeys({
      audioOmitted: true,
      videoOmitted: true,
    });
    assert.deepEqual(keys, [
      "generation.optimize.doneVideoOmitted",
      "generation.optimize.doneAudioOmitted",
    ]);
    assert.match(translate("en-US", keys[0]), /sampled frames/i);
    assert.match(translate("zh-CN", keys[0]), /抽样帧/);
    assert.match(translate("en-US", keys[1]), /audio/i);
    assert.match(translate("zh-CN", keys[1]), /音频/);
  }
  // full video leaves only an audio omission notice
  {
    assert.deepEqual(
      promptOptimizationNoticeKeys({ audioOmitted: true, videoOmitted: false }),
      ["generation.optimize.doneAudioOmitted"],
    );
    assert.deepEqual(
      promptOptimizationNoticeKeys({ audioOmitted: false, videoOmitted: false }),
      [],
    );
  }
});

// Secret Text
const masked = (text: string, secret: string) => {
  const shown = maskSecrets(text);
  assert.ok(!shown.includes(secret), `${secret} still visible in: ${shown}`);
  return shown;
};

test("Secret Text — vendor-style prefixes are masked without a vendor list", () => {
  // vendor-style prefixes are masked without a vendor list
  {
    assert.equal(
      masked("地址 https://api.imagegen-demo.com/v1 ，key 是 sk-ODLEAK7f3a9c2e1b4d8f6a0c5e9b2d7f1a3c8e",
        "ODLEAK7f3a9c2e1b4d8f6a0c5e9b2d7f1a3c8e"),
      "地址 https://api.imagegen-demo.com/v1 ，key 是 sk-O…3c8e");
    assert.equal(masked("用这个 ak-9Xq2Lm7Pz4Rt8Vw1Yb6Nc3Kd5", "9Xq2Lm7Pz4Rt8Vw1Yb6Nc3Kd5"), "用这个 ak-9…3Kd5");
    masked("AK-7Hq2Lm9Pz4Rt8Vw1Yb6Nc3Kd", "7Hq2Lm9Pz4Rt8Vw1Yb6Nc3Kd");
    masked("token r8_Qm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5 works", "Qm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5");
    masked("sk-ant-api03-Qm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5Fh0Gs-xyz_AA", "Qm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5Fh0Gs");
  }
  // long mixed-case keys are masked even with the prefix glued on
  {
    masked("AKLTx7Qm2Pz9Lr4Vt8Wy1Bn6Ck3Dj5Fh", "x7Qm2Pz9Lr4Vt8Wy1Bn6Ck3Dj5");
    masked("LTAI5tQm2Pz7Lr4Vt8Wy1Bn6Ck", "5tQm2Pz7Lr4Vt8Wy1Bn6");
    masked("AIzaSyQm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5Fh0GsAbc", "SyQm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5");
  }
  // a key named in the sentence is masked whatever its shape
  {
    assert.equal(masked("方舟的 key 是 3f2a9c1e-7b4d-4e8a-9c5b-1d2e3f4a5b6c", "7b4d-4e8a-9c5b"),
      "方舟的 key 是 3f2a…5b6c");
    masked("SK: 9f8e7d6c5b4a39281706f5e4d3c2b1a0", "7d6c5b4a39281706f5e4d3c2b1a0");
    masked("密钥：abcdef0123456789.QWERTY", "0123456789");
    masked("Authorization: Bearer abcdefghijklmnop1234", "abcdefghijklmnop1234");
    assert.equal(
      maskSecrets("AK: AKLTx7Qm2Pz9Lr4Vt8Wy1Bn6Ck3Dj5Fh SK: Tk9Qm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5Fh0Gs"),
      "AK: AKLT…j5Fh SK: Tk9Q…h0Gs");
    assert.equal(maskSecrets("the key is 3f2a9c1e-7b4d-4e8a-9c5b-1d2e3f4a5b6c"), "the key is 3f2a…5b6c");
    assert.equal(maskSecrets("SK: wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"), "SK: wJal…EKEY");
    assert.equal(maskSecrets("https://api.test/v1?api_key=Qm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5"), "https://api.test/v1?api_key=Qm2P…3Dj5");
  }
  // a key glued to a URL is still masked
  {
    assert.equal(
      maskSecrets("地址https://api.imagegen-demo.com/v1，sk-ODLEAK7f3a9c2e1b4d8f6a0c5e9b2d7f1a3c8e"),
      "地址https://api.imagegen-demo.com/v1，sk-O…3c8e");
    for (const url of ["https://api.x.com/v1,", "(https://api.x.com/v1)", "api.x.com/v1/", "https://api.x.com/v1;"])
      assert.equal(maskSecrets(`${url}sk-ODLEAK7f3a9c2e1b4d8f6a0c5e9b2d7f1a3c8e`), `${url}sk-O…3c8e`);
  }
  // IDs, hashes, paths and ordinary words stay readable
  {
    for (const text of [
      "把资产 3f2a9c1e-7b4d-4e8a-9c5b-1d2e3f4a5b6c 放到画布上",
      "deadbeef-1234-4e8a-9c5b-1d2e3f4a5b6c",
      "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      "https://cdn.example.com/projects/demo/IMG_20240101_123456.jpg",
      "/Users/me/Documents/OpenDirector/agent-runs/conversation.json",
      "用 image-generation-pipeline 跑一下 cgt-20250331175019-68d9t",
      "sk-abc 太短了，monkey: bananas",
      "Please summarize the storyboard for scene twelve.",
      "9f8e7d6c5b4a39281706f5e4d3c2b1a0",
      "https://drive.google.com/file/d/1A2bC3dE4fG5hI6jK7lM8nO9pQrStUv/view",
      "youtube.com/playlist?list=PLx0sYbCqOb8TBPRdmBHs5Iftvv9TPboYG",
      "https://cdn.test/a.png?sig=Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXyZ&v=2",
      "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2",
      "the key issue is image-generation-pipeline-version",
      "the key is image-generation-pipeline-version",
      "key: /Users/me/Documents/OpenDirector/2024",
    ]) assert.equal(maskSecrets(text), text);
  }
});

test("Secret Text — maskSecrets", () => {
  // a megabyte of hyphenated text renders without overflowing the stack
  {
    const text = "ab-" + "a-".repeat(500_000);
    assert.equal(maskSecrets(text), text);
  }
  // long dotted runs are scanned in linear time
  {
    const start = performance.now();
    for (const text of ["a.".repeat(50_000), "v1.2.3-rc.4".repeat(3_000), "abc.def-".repeat(125_000)])
      assert.equal(maskSecrets(text), text);
    assert.ok(performance.now() - start < 1_000);
  }
  // a key cut short by the 48-character conversation title is still masked
  {
    const title = "key 是 sk-ODLEAK7f3a9c2e1b4d8f6a0c5e9b2d7f1a3c8e。帮我试一下".slice(0, 48).split("\n")[0];
    assert.ok(!maskSecrets(title).includes("ODLEAK7f3a9c"));
  }
});

// Video Link Label
test("Video Link Label — linkTitle", () => {
  // a link chip names its host without exposing the signed query
  {
    const signed = "https://bucket.example.com/clip.mp4?token=private";
    assert.equal(linkHost(signed), "bucket.example.com");
    assert.equal(linkTitle(signed, "视频链接"), "bucket.example.com");
  }
  // an unset or unreadable link falls back to the localized label
  {
    assert.equal(linkTitle(undefined, "视频链接"), "视频链接");
    assert.equal(linkTitle("not a URL", "视频链接"), "视频链接");
  }
});

// Banner Snapshot
const snapshot = (action: Record<string, unknown>) => ({
  version: 1,
  items: [{ id: "one", title: "A card", action }],
});

test("SSR snapshot round trip preserves source text, extra item fields and optional omission", () => {
  const input = {
    items: [
      {
        id: " one ",
        title: "</script>\u2028\u2029",
        extra: 42,
        action: { type: "tool", toolKey: "image" },
      },
    ],
    source: "",
  };
  const serialized = serializeBannerSnapshot(input);
  assert.equal(serialized.includes("<"), false);
  assert.equal(serialized.includes("\u2028"), false);
  assert.equal(serialized.includes("\u2029"), false);
  const result = parseBannerSnapshotText(serialized);
  assert.equal(result.ok, true);
  if (!result.ok) return;
  assert.deepEqual(result.value.items, input.items);
  assert.equal(result.value.source, "");
  assert.equal("panelKeys" in result.value, false);
});

test("Banner Snapshot — snapshot / parseBannerSnapshot", () => {
  // untrusted boundary rejects malformed JSON, wrong versions, duplicate IDs and null optional text
  {
    const valid = snapshot({ type: "link", url: "/create", target: "same_tab" });
    assert.equal(parseBannerSnapshotText("{").ok, false);
    assert.equal(parseBannerSnapshot({ ...valid, version: 2 }).ok, false);
    assert.equal(
      parseBannerSnapshot({ ...valid, items: [...valid.items, ...valid.items] })
        .ok,
      false,
    );
    assert.equal(parseBannerSnapshot({ ...valid, source: null }).ok, false);
    assert.equal(parseBannerSnapshot({ ...valid, panelKeys: [""] }).ok, false);
  }
  // canvas rules respect range defaults, integral dimensions and finite sizes
  {
    const action = {
      type: "canvas_tool",
      url: "/canvas",
      capability: "edit",
      mediaType: "image",
    };
    assert.equal(parseBannerSnapshot(snapshot(action)).ok, true);
    assert.equal(
      parseBannerSnapshot(snapshot({ ...action, inputRules: { minCount: 2 } }))
        .ok,
      false,
    );
    assert.equal(
      parseBannerSnapshot(
        snapshot({ ...action, inputRules: { minCount: 2, maxCount: 3 } }),
      ).ok,
      true,
    );
    for (const inputRules of [
      { maxCount: 0 },
      { minWidth: 1.5 },
      { minWidth: 200, maxWidth: 100 },
      { minSizeMB: Infinity },
    ]) {
      assert.equal(
        parseBannerSnapshot(snapshot({ ...action, inputRules })).ok,
        false,
      );
    }
  }
  // generation variants preserve the observed digitalHuman special case and reference requirements
  {
    const action = { type: "generation", generateType: "image" };
    assert.equal(
      parseBannerSnapshot(
        snapshot({
          ...action,
          referenceImages: [{ imageUri: "img:1", imageUrl: "" }],
        }),
      ).ok,
      true,
    );
    assert.equal(
      parseBannerSnapshot(
        snapshot({ ...action, referenceImages: [{ imageUri: "  " }] }),
      ).ok,
      false,
    );
    assert.equal(
      parseBannerSnapshot(snapshot({ ...action, durationSeconds: 0 })).ok,
      false,
    );
    assert.equal(
      parseBannerSnapshot(snapshot({ ...action, generateCount: 0.5 })).ok,
      false,
    );
    assert.equal(
      parseBannerSnapshot(
        snapshot({ ...action, generateType: "digitalHuman", durationSeconds: 0 }),
      ).ok,
      true,
    );
  }
  // action validation is shape checking and does not pretend to sanitize or execute URLs
  {
    assert.equal(
      parseBannerSnapshot(
        snapshot({ type: "link", url: "custom:opaque", target: "new_tab" }),
      ).ok,
      true,
    );
    assert.equal(
      parseBannerSnapshot(snapshot({ type: "unrecognized" })).ok,
      false,
    );
  }
});

// Composer Reference Visibility
test("Composer Reference Visibility — composerReferenceVisibility", () => {
  // reading mode shows connected references and hides the empty add control
  {
    const withRef = composerReferenceVisibility({
      firstLast: false,
      reading: true,
      music: false,
      musicReferences: false,
      incomingCount: 1,
      mode: "audio",
    });
    assert.deepEqual(withRef, {
      showStrip: true,
      showEmptyAdd: false,
      showMention: false,
      showReadingContextNote: true,
    });

    const empty = composerReferenceVisibility({
      firstLast: false,
      reading: true,
      music: false,
      musicReferences: false,
      incomingCount: 0,
      mode: "audio",
    });
    assert.deepEqual(empty, {
      showStrip: false,
      showEmptyAdd: false,
      showMention: false,
      showReadingContextNote: false,
    });
  }
  // music and first-last visibility stay unchanged, and mentions stay off in reading and music
  {
    assert.deepEqual(
      composerReferenceVisibility({
        firstLast: false,
        reading: false,
        music: true,
        musicReferences: false,
        incomingCount: 1,
        mode: "audio",
      }),
      {
        showStrip: false,
        showEmptyAdd: false,
        showMention: false,
        showReadingContextNote: false,
      },
    );
    const music = composerReferenceVisibility({
      firstLast: false,
      reading: false,
      music: true,
      musicReferences: true,
      incomingCount: 1,
      mode: "audio",
    });
    assert.equal(music.showStrip, true);
    assert.equal(music.showEmptyAdd, false);
    assert.equal(music.showMention, false);
    assert.equal(music.showReadingContextNote, false);

    const frames = composerReferenceVisibility({
      firstLast: true,
      reading: false,
      music: false,
      musicReferences: false,
      incomingCount: 2,
      mode: "video",
    });
    assert.equal(frames.showStrip, false);
    assert.equal(frames.showEmptyAdd, false);
    assert.equal(frames.showMention, true);
    assert.equal(frames.showReadingContextNote, false);
  }
  // image and video panels show the manager, and mentions only with connections
  {
    const image = composerReferenceVisibility({
      firstLast: false,
      reading: false,
      music: false,
      musicReferences: false,
      incomingCount: 1,
      mode: "image",
    });
    assert.deepEqual(image, {
      showStrip: true,
      showEmptyAdd: false,
      showMention: true,
      showReadingContextNote: false,
    });
    const video = composerReferenceVisibility({
      firstLast: false,
      reading: false,
      music: false,
      musicReferences: false,
      incomingCount: 0,
      mode: "video",
    });
    assert.equal(video.showStrip, true);
    assert.equal(video.showEmptyAdd, true);
    assert.equal(video.showMention, false);
  }
});

test("Harness errors identify the failed step in both languages", () => {
  for (const [providerCode, english, chinese] of [
    ["harness_authentication", /sign in/i, /登录/],
    ["harness_connection_lost", /before submitting again/i, /先核对/],
    ["harness_timeout", /before submitting again/i, /先核对/],
    ["harness_text_invalid", /text/i, /正文/],
    ["harness_image_invalid", /damaged/i, /损坏/],
    ["harness_image_missing", /image tool/i, /生图工具/],
    ["harness_settings_changed", /verification/i, /重新验证/],
  ] as const) {
    const value = failure({ providerCode, category: "provider", message: "" });
    setActiveLocale("en-US");
    assert.match(generationFailureMessage(value), english);
    setActiveLocale("zh-CN");
    assert.match(generationFailureMessage(value), chinese);
  }
});

// Text Generation
const agent: ModelConfig = {
  id: "agent",
  kind: "agent",
  modelId: "test-agent",
  url: "http://test.invalid",
  connectionType: "api",
  protocol: "openai",
  authMode: "none",
  inputRules: {
    profile: "openai",
    allowedKinds: ["text", "image"],
    maxImages: 2,
    maxVideos: 0,
    maxAudios: 0,
    videoModes: [],
  },
};

test("text generation preserves an explicit source and falls back to a single enabled Harness", () => {
  const codex = { ...agent, id: "codex", connectionType: "harness", protocol: "harness_cli" } as const;
  const claude = { ...codex, id: "claude" };
  assert.equal(resolveTextSource([codex]), codex);
  assert.equal(resolveTextSource([codex, claude]), undefined);
  assert.equal(resolveTextSource([codex, agent]), agent);
  assert.equal(resolveTextSource([agent, codex], codex.id), codex);
  assert.equal(resolveTextSource([agent, claude], codex.id), undefined);
});

test("Text Generation — Agent settings and references validate before submitting text generation", () => {
  // Agent settings and references validate before submitting text generation
  {
    const node = createNode("text", undefined, { prompt: "write a story" });
    assert.deepEqual(agentNodeSettings(node), {
      thinking: "auto",
      maxTokens: 8192,
    });
    assert.match(agentGenerationBlocker(node, [])!, /Agent/);
    assert.equal(agentGenerationBlocker(node, [], agent), null);
    const source = createNode("text", undefined, { text: "reference" });
    assert.equal(agentGenerationBlocker(node, [source], agent), null);
    source.data.text = "";
    assert.match(agentGenerationBlocker(node, [source], agent)!, /不可用/);
    node.data.agentSettings = {
      modelConfigId: "agent",
      thinking: "high",
      maxTokens: 0,
    };
    assert.match(agentGenerationBlocker(node, [], agent)!, /输出/);
  }
  // text results replace the same node, preserve its prompt, save evidence and recover through history
  {
    const source = createNode("text", undefined, { text: "reference" }),
      target = createNode("text", undefined, {
        text: "old body",
        prompt: "new instructions",
        agentSettings: {
          modelConfigId: "agent",
          thinking: "high",
          maxTokens: 1024,
        },
      });
    const edge = { id: "ref", source: source.id, target: target.id };
    const document = {
      ...createDocument(),
      nodes: [source, target],
      edges: [edge],
    };
    const origin = {
      documentId: document.id,
      nodeId: target.id,
      kind: "text" as const,
      text: target.data.text,
      referenceInputs: referenceSnapshot([source]),
    };
    const output = {
      kind: "text" as const,
      title: "result.md",
      text: "new body",
    };
    const result = applyTextGenerationResult(document, origin, output);
    assert.deepEqual(result.ids, [target.id]);
    assert.equal(result.document.nodes.length, 2);
    assert.equal(result.document.nodes[1]!.data.text, "new body");
    assert.equal(result.document.nodes[1]!.data.prompt, "new instructions");
    assert.equal(referencePresentation(result.document, edge).state, "current");
    assert.deepEqual(
      undo(recordChange(createHistory(document), result.document)).present,
      document,
    );
    const serialized = serializeDocument(result.document);
    assert.equal(serialized.ok, true);
    if (serialized.ok) {
      const read = parseDocument(JSON.parse(serialized.value));
      assert.equal(read.ok, true);
      if (read.ok)
        assert.deepEqual(
          read.value.nodes[1]!.data.agentSettings,
          target.data.agentSettings,
        );
    }
    const job = parseGenerationJob({
      id: "job",
      nodeId: target.id,
      title: "text",
      status: "succeeded",
      time: "now",
      taskId: "task",
      resultSource: origin,
      outputs: [output],
    });
    const recovered = applyRecoveredGenerationResults(
      document,
      [{ taskId: "task", output }],
      [job],
    );
    assert.equal(recovered.document.nodes[1]!.data.text, "new body");
    const edited = applyCommand(document, {
      type: "update-node",
      id: target.id,
      patch: { data: { text: "manual edit" } },
    });
    assert.equal(
      applyTextGenerationResult(edited, origin, output).document,
      edited,
    );
    assert.equal(
      applyTextGenerationResult({ ...document, id: "other" }, origin, output).ids
        .length,
      0,
    );
    assert.equal(
      applyTextGenerationResult(
        { ...document, nodes: [source, { ...target, locked: true }] },
        origin,
        output,
      ).ids.length,
      0,
    );
  }
  // retired camera palette and style settings no longer enter saved creation settings
  {
    const defaults = generationDefaults("image");
    assert.equal("camera" in defaults, false);
    assert.equal("palette" in defaults, false);
    assert.equal("style" in defaults, false);
    const document = createDocument();
    const parsed = parseDocument({
      ...document,
      settings: {
        ...document.settings,
        camera: "close-up",
        palette: "warm",
        style: "watercolor",
      },
    });
    assert.equal(parsed.ok, true);
    if (parsed.ok) {
      assert.equal("camera" in parsed.value.settings, false);
      assert.equal("palette" in parsed.value.settings, false);
      assert.equal("style" in parsed.value.settings, false);
    }
  }
});

// Reply Heading
const zh = ((key, params) => translate("zh-CN", key, params)) as Translate;
const en = ((key, params) => translate("en-US", key, params)) as Translate;
const runtimes = [
  { id: "default", label: "Default" }, { id: "codex", label: "Codex" }, { id: "antigravity", label: "Antigravity" },
  { id: "deepseek", label: "DeepSeek Harness" }, { id: "claude", label: "Claude Code" },
] as const;
const reply = (fields: Partial<ChatMessage>) => ({ runtime: undefined, model: undefined, ...fields }) as ChatMessage;

test("Reply Heading — replyModelLine / reply", () => {
  // a CLI-default turn names the model the CLI reported, never the catalog default
  {
    const catalogs = { claude: [{ id: "sonnet", label: "Sonnet 5.5", efforts: [], isDefault: true }, { id: "opus", label: "Opus 5.5", efforts: [] }] };
    const turn = { runtime: "claude", modelIsCliDefault: true } as const;
    assert.equal(replyModelLine(reply({ ...turn, reportedModel: "opus" }), runtimes, catalogs, en), "Opus 5.5 - Claude Code");
    assert.equal(replyModelLine(reply({ ...turn, reportedModel: "claude-x" }), runtimes, {}, en), "claude-x - Claude Code");
    const deepseek = { runtime: "deepseek", modelIsCliDefault: true, reportedModel: "DeepSeek-V4.1-Flash" } as const;
    const changed = { deepseek: [{ id: '["a","pro"]', label: "DeepSeek-V4-Pro", efforts: [], isDefault: true }] };
    for (const catalog of [{}, changed]) {
      assert.equal(replyModelLine(reply(deepseek), runtimes, catalog, en), "DeepSeek-V4.1-Flash - DeepSeek Harness");
    }
  }
  // until the CLI reports a model, running or finished, it says CLI default model
  {
    const catalogs = { claude: [{ id: "sonnet", label: "Sonnet 5.5", efforts: [], isDefault: true }] };
    for (const status of ["streaming", "complete"] as const) {
      assert.equal(replyModelLine(reply({ runtime: "claude", modelIsCliDefault: true, status }), runtimes, catalogs, zh), "CLI 默认模型 - Claude Code");
    }
    assert.equal(replyModelLine(reply({ runtime: "antigravity", modelIsCliDefault: true }), runtimes, {}, en), "CLI default model - Antigravity");
  }
  // an explicit model uses its catalog label when loaded, else the recorded id
  {
    const catalogs = { claude: [{ id: "sonnet", label: "Sonnet 5.5", efforts: [] }] };
    assert.equal(replyModelLine(reply({ runtime: "claude", model: "sonnet" }), runtimes, catalogs, en), "Sonnet 5.5 - Claude Code");
    assert.equal(replyModelLine(reply({ runtime: "claude", model: "opus" }), runtimes, catalogs, en), "opus - Claude Code");
  }
  // DeepSeek keeps its harness name without a catalog and is not repeated
  {
    assert.equal(replyModelLine(reply({ runtime: "deepseek", model: "ds-internal" }), runtimes, {}, en), "DeepSeek Harness");
    const catalogs = { deepseek: [{ id: "ds-internal", label: "DeepSeek V4", efforts: [] }] };
    assert.equal(replyModelLine(reply({ runtime: "deepseek", model: "ds-internal" }), runtimes, catalogs, en), "DeepSeek V4 - DeepSeek Harness");
  }
  // the built-in runtime, unknown runtimes and turns without a model add no CLI suffix or nothing
  {
    assert.equal(replyModelLine(reply({ runtime: "default", model: "Qwen" }), runtimes, {}, en), "Qwen");
    assert.equal(replyModelLine(reply({ runtime: "codex", model: "gpt-x" }), [], {}, en), "gpt-x");
    assert.equal(replyModelLine(reply({ runtime: "codex" }), runtimes, {}, en), null);
  }
});

test("headings fetch catalogs only for reported CLI-default turns and DeepSeek", () => {
  const messages = [
    { role: "assistant", runtime: "codex", modelIsCliDefault: true, status: "streaming" },
    { role: "assistant", runtime: "pi", modelIsCliDefault: true, status: "complete" },
    { role: "assistant", runtime: "claude", modelIsCliDefault: true, reportedModel: "opus" },
    { role: "assistant", runtime: "claude", model: "sonnet" },
    { role: "assistant", runtime: "deepseek", model: "ds" },
    { role: "assistant", runtime: "default", modelIsCliDefault: true },
    { role: "user", runtime: "pi", modelIsCliDefault: true },
  ] as ChatMessage[];
  assert.deepEqual(headingCatalogRuntimes(messages), ["claude", "deepseek"]);
});

// Subtitles
test("Subtitles — parseSrt", () => {
  // an SRT file becomes ordered, timed cues
  {
    const cues = parseSrt(
      [
        "2",
        "00:00:03,500 --> 00:00:05,000",
        "Second line",
        "",
        "1",
        "00:00:00,500 --> 00:00:02,000",
        "Hello, I'm Whale Girl!",
        "",
      ].join("\n"),
    );
    assert.deepEqual(cues, [
      { start: 0.5, end: 2, text: "Hello, I'm Whale Girl!" },
      { start: 3.5, end: 5, text: "Second line" },
    ]);
  }
  // a BOM, CRLF, millisecond dots and multi-line text are accepted
  {
    const cues = parseSrt(
      "﻿1\r\n00:01:02.25 --> 00:01:04.008\r\n第一行\r\nsecond line\r\n",
    );
    assert.deepEqual(cues, [
      { start: 62.25, end: 64.008, text: "第一行\nsecond line" },
    ]);
  }
  // a malformed block is skipped without dropping the rest
  {
    const cues = parseSrt(
      [
        "1",
        "not a timing line",
        "orphan text",
        "",
        "2",
        "00:00:01,000 --> 00:00:02,000",
        "Kept",
        "",
        "3",
        "00:00:05,000 --> 00:00:05,000",
        "Empty duration",
      ].join("\n"),
    );
    assert.deepEqual(cues, [{ start: 1, end: 2, text: "Kept" }]);
  }
  // cueAt follows playback time and picks the newest overlap
  {
    const cues = parseSrt(
      [
        "1",
        "00:00:00,000 --> 00:00:04,000",
        "Long cue",
        "",
        "2",
        "00:00:02,000 --> 00:00:03,000",
        "Overlapping cue",
      ].join("\n"),
    );
    assert.equal(cueAt(cues, 0.5)?.text, "Long cue");
    assert.equal(cueAt(cues, 2.5)?.text, "Overlapping cue");
    assert.equal(cueAt(cues, 3)?.text, "Long cue");
    assert.equal(cueAt(cues, 3.9)?.text, "Long cue");
    assert.equal(cueAt(cues, 4), undefined);
    assert.equal(cueAt([], 1), undefined);
    assert.equal(cueAt(cues, -1), undefined);
  }
});
