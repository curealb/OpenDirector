import assert from "node:assert/strict";
import test from "node:test";
import { fingerprint } from "../../../apps/web/src/backend/generation.ts";
import { uploadReferenceFile } from "../../../apps/web/src/backend/referenceUploads.ts";
import type { ReferenceAsset } from "../../../apps/web/src/features/assistant/chatReferenceContent.ts";
import {
  contentText,
  referenceIds,
} from "../../../apps/web/src/features/assistant/chatReferenceContent.ts";
import {
  CHAT_REFERENCE_RULES,
  referenceInsertion,
} from "../../../apps/web/src/features/assistant/chatReferenceInsertion.ts";
import { editContent } from "../../../apps/web/src/features/assistant/chatReferenceDOM.ts";
import {
  CHAT_DOCUMENT_MAX_BYTES,
  chatDocumentFormat,
} from "../../../apps/web/src/features/library/chatDocuments.ts";
import { classifyImportFile } from "../../../apps/web/src/features/media-tools/editorMedia.ts";
import { uploadIssue } from "../../../apps/web/src/features/library/uploadPolicy.ts";
import { assetDisplayName } from "../../../apps/web/src/features/library/assetNames.ts";
import { assistantToolText } from "../../../apps/web/src/features/assistant/assistantToolText.ts";
import { setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";
import { ApiError, setRequestLocale } from "../../../apps/web/src/backend/api.ts";

const DOCX_MIME =
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document";

test("chat documents recognize DOCX, XLSX and CSV case-insensitively as file assets without opening other files", () => {
  assert.equal(chatDocumentFormat("留灯.DOCX"), "docx");
  assert.equal(chatDocumentFormat("留灯.docx"), "docx");
  assert.equal(chatDocumentFormat("留灯.doc"), undefined);
  assert.equal(chatDocumentFormat("留灯.docx.bak"), undefined);
  assert.equal(chatDocumentFormat("分镜.XLSX"), "xlsx");
  assert.equal(chatDocumentFormat("声音.CSV"), "csv");
  assert.equal(chatDocumentFormat("分镜.xls"), undefined);
  assert.equal(chatDocumentFormat(".xlsx"), undefined);
  assert.equal(chatDocumentFormat("分镜.xlsx.exe"), undefined);
  assert.deepEqual(
    classifyImportFile({ name: "留灯.DOCX", type: DOCX_MIME }),
    { kind: "file", mimeType: DOCX_MIME },
  );
  assert.ok(uploadIssue("file", "reference"));
  assert.ok(uploadIssue("file", "timeline"));
});

test("only chat sends DOCX bytes to the server and preserves localized errors", async (t) => {
  const upload = (file: File, allowChatDocuments = true) =>
    uploadReferenceFile("project", file, new AbortController().signal, async () => {
      throw new Error("unexpected choice");
    }, { allowChatDocuments });
  const file = new File(["not a zip"], "留灯.docx", { type: DOCX_MIME });
  const requests = t.mock.method(globalThis, "fetch", async (input: string, init: RequestInit) => {
    if (input.endsWith("/reference-catalog")) return Response.json([]);
    assert.equal(init.method, "PUT");
    assert.equal(init.body, file);
    const headers = new Headers(init.headers);
    assert.equal(headers.get("X-Asset-Kind"), "file");
    const detail = headers.get("Accept-Language") === "en-US" ? "Invalid DOCX" : "无效文档";
    return Response.json({ code: "docx_invalid", detail }, { status: 422 });
  });
  t.after(() => {
    setActiveLocale("zh-CN");
    setRequestLocale("zh-CN");
  });
  await assert.rejects(upload(file, false), /不支持/);
  await assert.rejects(upload(new File(["sheet"], "分镜.xlsx"), false), /不支持/);
  await assert.rejects(upload(new File(["legacy"], "留灯.doc")), /不支持/);
  const huge = new File([new Uint8Array(CHAT_DOCUMENT_MAX_BYTES + 1)], "huge.docx");
  await assert.rejects(upload(huge), /8 MiB/);
  await assert.rejects(upload(new File([huge], "huge.xlsx")), /拆分工作表/);
  await assert.rejects(upload(new File([new Uint8Array(65537)], "large.csv")), /65,536/);
  await assert.rejects(upload(new File(["07"], "sound.csv", { type: "text/csv" }), false), /不支持/);
  assert.equal(requests.mock.callCount(), 0);
  for (const locale of ["zh-CN", "en-US"] as const) {
    setActiveLocale(locale);
    setRequestLocale(locale);
    await assert.rejects(upload(huge), locale === "zh-CN" ? /8 MiB.*拆分/ : /8 MiB.*split/);
    await assert.rejects(upload(file), (error) => {
      assert.ok(error instanceof ApiError);
      assert.equal(error.status, 422);
      assert.equal(error.code, "docx_invalid");
      assert.equal(error.message, locale === "en-US" ? "Invalid DOCX" : "无效文档");
      return true;
    });
  }
  assert.equal(requests.mock.callCount(), 4);
});

for (const format of ["xlsx", "csv"]) {
  test("re-uploading an unverified " + format + " still goes through server validation", async (t) => {
    const file = new File(['07,"broken'], "legacy." + format);
    const asset = {
      id: "old", name: file.name, kind: "file", type: "application/octet-stream",
      fingerprint: await fingerprint(file), available: true,
    };
    t.mock.method(globalThis, "fetch", async (path: string, init: RequestInit) => {
      if (path.endsWith("/reference-catalog")) return Response.json([asset]);
      assert.equal(init.method, "PUT");
      assert.equal(init.body, file);
      assert.equal(new Headers(init.headers).get("X-Asset-Kind"), "file");
      assert.equal(new Headers(init.headers).get("X-Chat-Document"), "true");
      return Response.json({ code: format + "_invalid", detail: "Invalid document" }, { status: 422 });
    });
    await assert.rejects(
      uploadReferenceFile("project", file, new AbortController().signal, async () => assert.fail(), { allowChatDocuments: true }),
      (error) => error instanceof ApiError && error.code === format + "_invalid",
    );
  });
}

test("only chat accepts document references and removing one clears its ID", () => {
  const docx: ReferenceAsset = {
    id: "docx-asset",
    name: "留灯.docx",
    kind: "file",
    type: DOCX_MIME,
    size: CHAT_DOCUMENT_MAX_BYTES,
    fingerprint: "sha256:script",
    available: true,
  };
  const insert = (asset: ReferenceAsset, rules = CHAT_REFERENCE_RULES) =>
    referenceInsertion([], { start: 0, end: 0 }, [asset], [], rules).content;
  const sheet = { ...docx, name: "分镜.XLSX", type: "", id: "sheet" };
  assert.deepEqual(referenceIds(insert(sheet)), [sheet.id]);
  assert.throws(() => insert(sheet, { ...CHAT_REFERENCE_RULES, allowChatDocuments: false }), /类型不支持引用/);
  assert.throws(() => insert({ ...sheet, size: sheet.size + 1 }), /拆分工作表/);
  const csv = { ...sheet, kind: undefined, name: "声音.csv", type: "text/csv", size: 65536 };
  assert.deepEqual(referenceIds(insert(csv)), [csv.id]);
  assert.throws(() => insert({ ...csv, size: 65537 }), /65,536/);
  assert.throws(() => insert(csv, { ...CHAT_REFERENCE_RULES, allowChatDocuments: false }), /类型不支持引用/);
  const content = insert(docx);
  assert.deepEqual(referenceIds(content), [docx.id]);
  assert.match(contentText(content), /留灯\.docx/);
  assert.equal(assetDisplayName(docx.name), docx.name);
  assert.deepEqual(referenceIds(editContent(content, { start: 0, end: 1 }, [])), []);
  assert.throws(() => insert(docx, { ...CHAT_REFERENCE_RULES, allowChatDocuments: false }), /类型不支持引用/);
  assert.throws(() => insert({ ...docx, name: "other.bin" }), /类型不支持引用/);
  assert.throws(() => insert({ ...docx, size: CHAT_DOCUMENT_MAX_BYTES + 1 }), /8 MiB/);
  for (const kind of ["image", "audio", "video", "text"]) {
    const asset = { ...docx, id: kind, kind, name: kind, type: kind, size: 10 };
    assert.deepEqual(referenceIds(insert(asset)), [kind]);
  }
});

test("agent DOCX read error codes show concrete Chinese and English guidance", () => {
  setActiveLocale("zh-CN");
  assert.match(
    assistantToolText("Cannot parse this file.", undefined, "docx_invalid"),
    /无法解析此 DOCX 文件.*另存为未加密的副本后重试/,
  );
  assert.match(
    assistantToolText("The DOCX file or its internal XML exceeds the read limit.", undefined, "docx_size_limit"),
    /8 MiB.*拆分/,
  );
  setActiveLocale("en-US");
  assert.match(
    assistantToolText("无法解析此文件。", undefined, "docx_invalid"),
    /Cannot parse this DOCX file.*unencrypted copy/,
  );
  assert.match(
    assistantToolText("文档读取结果超过 65,536 字节。", undefined, "docx_text_limit"),
    /64 KiB.*Split the script by scene/,
  );
  assert.match(
    assistantToolText("未找到可读的正文段落或普通表格。", undefined, "docx_empty"),
    /No readable body paragraphs or simple tables.*Convert text/,
  );
  setActiveLocale("zh-CN");
});
