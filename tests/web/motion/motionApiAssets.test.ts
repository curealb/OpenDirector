import assert from "node:assert/strict";
import test from "node:test";
import {
  MAX_INLINE_IMAGE_DATA_URI_BYTES,
  PENDING_ASSET_DATA_URI,
  blobToSandboxSafeEntry,
  extractMotionApiAssetUrls,
  rewriteMotionBindingsApiUrls,
  rewriteMotionWebApiUrls,
} from "../../../apps/web/src/features/motion/motionWebApiAssets.ts";
import type { MotionWebDoc, MotionWebMediaBinding } from "../../../apps/web/src/features/motion/motionWebDoc.ts";

test("extractMotionApiAssetUrls discovers deduplicated sandbox-blocked asset URLs across html, css, script, and bindings", () => {
  const projUrl =
    "/api/creation/projects/eee8a766-1c2b-438e-a998-f8c67738a632/assets/d5d27d8f-2867-579b-9116-22aa87b6037c/content";
  const projBrowserImgUrl =
    "/api/creation/projects/eee8a766-1c2b-438e-a998-f8c67738a632/assets/22222222-3333-4444-5555-666666666666/browser-image";
  const libUrl = "/api/library/items/11111111-2222-3333-4444-555555555555/content";
  const parentBlobUrl = "blob:http://127.0.0.1:18000/abc-123";

  const web: MotionWebDoc = {
    version: 1,
    baseWidth: 1920,
    baseHeight: 1080,
    theme: { background: "#0B1120", accentColor: "#4C7DF5", textColor: "#FFFFFF" },
    html: `<div data-clip-id="c1"><img src="${projUrl}" /><img src="${projUrl}" /><img src="data:image/png;base64,AAAA" /></div>`,
    css: `.bg { background-image: url("${projBrowserImgUrl}"); }`,
    script: `const src = '${libUrl}';`,
  };
  const bindings: MotionWebMediaBinding[] = [
    { id: "b1", kind: "image", title: "Ref", src: projUrl },
    { id: "b2", kind: "image", title: "Parent Blob", src: parentBlobUrl },
    { id: "b3", kind: "video", title: "Iframe Null Blob", src: "blob:null/f8066d7e-4e8a-4afb-95c0-e971e6755f67" },
  ];

  const urls = extractMotionApiAssetUrls(web, bindings);
  assert.deepEqual(urls, [projUrl, projBrowserImgUrl, libUrl, parentBlobUrl]);
});

test("rewriteMotionWebApiUrls and rewriteMotionBindingsApiUrls substitute resolved sandbox-safe URLs and pending placeholders without mutating persisted doc", () => {
  const projUrl =
    "/api/creation/projects/eee8a766-1c2b-438e-a998-f8c67738a632/assets/d5d27d8f-2867-579b-9116-22aa87b6037c/content";
  const libUrl = "/api/library/items/11111111-2222-3333-4444-555555555555/content";
  const parentBlobUrl = "blob:http://127.0.0.1:18000/existing";
  const original: MotionWebDoc = {
    version: 1,
    baseWidth: 1920,
    baseHeight: 1080,
    theme: { background: "#0B1120", accentColor: "#4C7DF5", textColor: "#FFFFFF" },
    html: `<div data-clip-id="c1"><img src="${projUrl}" /></div>`,
    css: `.bg { background-image: url('${libUrl}'); }`,
    script: `const s = "${projUrl}";`,
  };

  const pending = rewriteMotionWebApiUrls(original, {});
  assert.ok(pending.html.includes(PENDING_ASSET_DATA_URI));
  assert.ok(!pending.html.includes("/api/creation/"));
  assert.ok(pending.css.includes(PENDING_ASSET_DATA_URI));
  assert.ok(original.html.includes(projUrl));
  assert.ok(original.css.includes(libUrl));

  const resolved = rewriteMotionWebApiUrls(original, {
    [projUrl]: "data:image/png;base64,TE9HTw==",
    [libUrl]: "data:image/webp;base64,Qkc=",
  });
  assert.equal(resolved.html, '<div data-clip-id="c1"><img src="data:image/png;base64,TE9HTw==" /></div>');
  assert.equal(resolved.css, ".bg { background-image: url('data:image/webp;base64,Qkc='); }");
  assert.equal(resolved.script, 'const s = "data:image/png;base64,TE9HTw==";');

  const bindings: MotionWebMediaBinding[] = [
    { id: "m1", kind: "image", title: "Brand", src: projUrl },
    { id: "m2", kind: "image", title: "Pending Parent Blob", src: parentBlobUrl },
  ];
  const rewrittenBindings = rewriteMotionBindingsApiUrls(
    bindings,
    { [projUrl]: "data:image/png;base64,TE9HTw==" },
    "",
  );
  assert.equal(rewrittenBindings[0].src, "data:image/png;base64,TE9HTw==");
  assert.equal(rewrittenBindings[1].src, "");
  assert.equal(bindings[0].src, projUrl);
  assert.equal(bindings[1].src, parentBlobUrl);
});

test("extractMotionApiAssetUrls and rewriters support opendirector-asset:// virtual asset sources", () => {
  const virtualSrc =
    "opendirector-asset://eee8a766-1c2b-438e-a998-f8c67738a632/d5d27d8f-2867-579b-9116-22aa87b6037c";
  const web: MotionWebDoc = {
    version: 1,
    baseWidth: 1920,
    baseHeight: 1080,
    theme: { background: "#0B1120", accentColor: "#4C7DF5", textColor: "#FFFFFF" },
    html: `<div data-clip-id="v1"><img src="${virtualSrc}" /></div>`,
    css: "",
    script: "",
  };
  const bindings: MotionWebMediaBinding[] = [
    { id: "m1", kind: "video", title: "Clip", src: virtualSrc },
  ];
  assert.deepEqual(extractMotionApiAssetUrls(web, bindings), [virtualSrc]);
  const token = `${PENDING_ASSET_DATA_URI}#od-blob=1`;
  const rewrittenWeb = rewriteMotionWebApiUrls(web, { [virtualSrc]: "data:image/png;base64,QUJD" });
  assert.equal(rewrittenWeb.html, '<div data-clip-id="v1"><img src="data:image/png;base64,QUJD" /></div>');
  const rewrittenBindings = rewriteMotionBindingsApiUrls(bindings, { [virtualSrc]: token });
  assert.equal(rewrittenBindings[0].src, token);
});

test("blobToSandboxSafeEntry encodes inlineable images as data URIs and keeps videos and oversized images as raw Blobs", async () => {
  assert.equal(MAX_INLINE_IMAGE_DATA_URI_BYTES, 4 * 1024 * 1024);
  assert.equal(await blobToSandboxSafeEntry(new Blob([], { type: "image/png" })), null);

  const imgBytes = new Uint8Array([137, 80, 78, 71, 13, 10, 26, 10]);
  const imgEntry = await blobToSandboxSafeEntry(new Blob([imgBytes], { type: "image/png" }));
  assert.ok(imgEntry);
  assert.equal(imgEntry.blob, undefined);
  assert.equal(imgEntry.url, `data:image/png;base64,${Buffer.from(imgBytes).toString("base64")}`);

  const largeImgBlob = new Blob([new Uint8Array(64)], { type: "image/png" });
  const largeImgEntry = await blobToSandboxSafeEntry(largeImgBlob, 16);
  assert.ok(largeImgEntry);
  assert.equal(largeImgEntry.blob, largeImgBlob);
  assert.ok(largeImgEntry.url.startsWith(`${PENDING_ASSET_DATA_URI}#od-blob=`));

  const videoBlob = new Blob([new Uint8Array([0, 0, 0, 24, 102, 116, 121, 112])], {
    type: "video/mp4",
  });
  const videoEntry = await blobToSandboxSafeEntry(videoBlob);
  assert.ok(videoEntry);
  assert.equal(videoEntry.blob, videoBlob);
  assert.ok(videoEntry.url.startsWith(`${PENDING_ASSET_DATA_URI}#od-blob=`));
  assert.notEqual(videoEntry.url, largeImgEntry.url);
});
