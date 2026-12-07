import assert from "node:assert/strict";
import test from "node:test";
import {
  PENDING_ASSET_DATA_URI,
  extractMotionApiAssetUrls,
  rewriteMotionBindingsApiUrls,
  rewriteMotionWebApiUrls,
} from "../src/canvas/motion/motionWebApiAssets.ts";
import type { MotionWebDoc, MotionWebMediaBinding } from "../src/canvas/motion/motionWebDoc.ts";

test("extractMotionApiAssetUrls discovers deduplicated local API asset URLs across html, css, script, and bindings", () => {
  const projUrl =
    "/api/creation/projects/eee8a766-1c2b-438e-a998-f8c67738a632/assets/d5d27d8f-2867-579b-9116-22aa87b6037c/content";
  const projUrl2 =
    "/api/creation/projects/eee8a766-1c2b-438e-a998-f8c67738a632/assets/22222222-3333-4444-5555-666666666666/content";
  const libUrl = "/api/library/items/11111111-2222-3333-4444-555555555555/content";

  const web: MotionWebDoc = {
    version: 1,
    baseWidth: 1920,
    baseHeight: 1080,
    theme: { background: "#0B1120", accentColor: "#4C7DF5", textColor: "#FFFFFF" },
    html: `<div data-clip-id="c1"><img src="${projUrl}" /><img src="${projUrl}" /></div>`,
    css: `.bg { background-image: url("${projUrl2}"); }`,
    script: `const src = '${libUrl}';`,
  };
  const bindings: MotionWebMediaBinding[] = [
    { id: "b1", kind: "image", title: "Ref", src: projUrl },
    { id: "b2", kind: "image", title: "Already Blob", src: "blob:http://127.0.0.1:18000/abc" },
  ];

  const urls = extractMotionApiAssetUrls(web, bindings);
  assert.deepEqual(urls, [projUrl, projUrl2, libUrl]);
});

test("rewriteMotionWebApiUrls substitutes resolved blob URLs and pending placeholders without mutating persisted doc", () => {
  const projUrl =
    "/api/creation/projects/eee8a766-1c2b-438e-a998-f8c67738a632/assets/d5d27d8f-2867-579b-9116-22aa87b6037c/content";
  const libUrl = "/api/library/items/11111111-2222-3333-4444-555555555555/content";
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
    [projUrl]: "blob:http://127.0.0.1:18000/logo-blob",
    [libUrl]: "blob:http://127.0.0.1:18000/bg-blob",
  });
  assert.equal(resolved.html, '<div data-clip-id="c1"><img src="blob:http://127.0.0.1:18000/logo-blob" /></div>');
  assert.equal(resolved.css, ".bg { background-image: url('blob:http://127.0.0.1:18000/bg-blob'); }");
  assert.equal(resolved.script, 'const s = "blob:http://127.0.0.1:18000/logo-blob";');

  const bindings: MotionWebMediaBinding[] = [
    { id: "m1", kind: "image", title: "Brand", src: projUrl },
    { id: "m2", kind: "image", title: "Local", src: "blob:http://127.0.0.1:18000/existing" },
  ];
  const rewrittenBindings = rewriteMotionBindingsApiUrls(bindings, {
    [projUrl]: "blob:http://127.0.0.1:18000/logo-blob",
  });
  assert.equal(rewrittenBindings[0].src, "blob:http://127.0.0.1:18000/logo-blob");
  assert.equal(rewrittenBindings[1].src, "blob:http://127.0.0.1:18000/existing");
  assert.equal(bindings[0].src, projUrl);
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
  const rewrittenWeb = rewriteMotionWebApiUrls(web, { [virtualSrc]: "blob:http://127.0.0.1:18000/v-blob" });
  assert.equal(rewrittenWeb.html, '<div data-clip-id="v1"><img src="blob:http://127.0.0.1:18000/v-blob" /></div>');
  const rewrittenBindings = rewriteMotionBindingsApiUrls(bindings, {
    [virtualSrc]: "blob:http://127.0.0.1:18000/v-blob",
  });
  assert.equal(rewrittenBindings[0].src, "blob:http://127.0.0.1:18000/v-blob");
});
