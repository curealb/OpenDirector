import assert from "node:assert/strict";
import test from "node:test";
import {
  canEditElementText,
  stripScriptElements,
  type MotionWebClipInfo,
  type TextEditableElementChildLike,
  type TextEditableElementLike,
} from "../../../apps/web/src/features/motion/motionWebDoc.ts";
import {
  buildMotionSummarySegments,
  pickPrimaryUnlockedClipForSegment,
  toPackedClip,
} from "../../../apps/web/src/features/motion/motionTimelineLayout.ts";

function makeChild(tagName: string, classes: string[] = []): TextEditableElementChildLike {
  const set = new Set(classes);
  return {
    tagName,
    classList: {
      contains: (token: string) => set.has(token),
    },
  };
}

function makeTextEl(opts: {
  editable?: string | null;
  hasRichVisual?: boolean;
  hasNestedClips?: boolean;
  children?: TextEditableElementChildLike[];
  textContent?: string | null;
}): TextEditableElementLike {
  return {
    getAttribute(name: string) {
      if (name === "data-editable") return opts.editable ?? null;
      return null;
    },
    querySelector(selector: string) {
      if (selector.includes("svg") && opts.hasRichVisual) return {};
      if (selector.includes("data-clip-id") && opts.hasNestedClips) return {};
      return null;
    },
    children: opts.children ?? [],
    textContent: opts.textContent ?? "",
  };
}

function makeClip(
  id: string,
  start: number,
  end: number,
  overrides: Partial<MotionWebClipInfo> = {},
): MotionWebClipInfo {
  return {
    id,
    name: overrides.name ?? id,
    track: overrides.track ?? "motion",
    tag: "div",
    start,
    end,
    hasExplicitEnd: true,
    enterEffect: "fade",
    enterDuration: 0.3,
    exitEffect: "fade",
    exitDuration: 0.2,
    loopEffect: "none",
    text: "",
    isTextEditable: false,
    isMedia: false,
    mediaStartOffset: 0,
    sourceOffset: 0,
    fit: "cover",
    dx: 0,
    dy: 0,
    scale: 1,
    rotation: 0,
    opacity: 1,
    hidden: false,
    locked: false,
    zIndex: 1,
    orderIndex: overrides.orderIndex ?? 0,
    ...overrides,
  };
}

test("canEditElementText allows leaf text, <br>, and .od-word-token spans while rejecting compound structural wrappers", () => {
  assert.equal(
    canEditElementText(makeTextEl({ editable: "text", textContent: "OpenDirector" }), "text"),
    true,
  );
  assert.equal(
    canEditElementText(
      makeTextEl({
        editable: "text",
        children: [makeChild("BR"), makeChild("br")],
        textContent: "Line 1 Line 2",
      }),
      "text",
    ),
    true,
  );
  assert.equal(
    canEditElementText(
      makeTextEl({
        children: [
          makeChild("SPAN", ["od-word-token"]),
          makeChild("SPAN", ["od-word-token", "is-accent"]),
        ],
        textContent: "Fast Motion",
      }),
      "text",
    ),
    true,
  );
  assert.equal(
    canEditElementText(
      makeTextEl({
        editable: "text",
        children: [makeChild("DIV", ["rail"])],
        textContent: "Headline Subtitle",
      }),
      "text",
    ),
    false,
  );
  assert.equal(
    canEditElementText(
      makeTextEl({
        children: [makeChild("H2"), makeChild("P")],
        textContent: "Title Body",
      }),
      "text",
    ),
    false,
  );
  assert.equal(
    canEditElementText(
      makeTextEl({
        editable: "text",
        children: [makeChild("SPAN", ["badge"])],
        textContent: "Badge",
      }),
      "text",
    ),
    false,
  );
  assert.equal(
    canEditElementText(
      makeTextEl({ editable: "text", hasRichVisual: true, textContent: "Logo" }),
      "text",
    ),
    false,
  );
  assert.equal(
    canEditElementText(
      makeTextEl({ editable: "text", hasNestedClips: true, textContent: "Group" }),
      "text",
    ),
    false,
  );
  assert.equal(
    canEditElementText(makeTextEl({ editable: "none", textContent: "Fixed" }), "text"),
    false,
  );
  assert.equal(
    canEditElementText(makeTextEl({ editable: "false", textContent: "Fixed" }), "text"),
    false,
  );
  assert.equal(
    canEditElementText(makeTextEl({ textContent: "Pill Label" }), "motion"),
    true,
  );
  assert.equal(
    canEditElementText(makeTextEl({ textContent: "   " }), "motion"),
    false,
  );
  assert.equal(
    canEditElementText(makeTextEl({ editable: "text", textContent: "Clip" }), "video"),
    false,
  );
});

test("pickPrimaryUnlockedClipForSegment selects single/unambiguous unlocked clips while preserving multi-clip segment selection", () => {
  const singleBeatClips = [
    makeClip("s-build", 0.0, 2.55, { orderIndex: 0 }),
    makeClip("s-palette", 2.45, 3.8, { orderIndex: 1 }),
    makeClip("s-phone", 3.7, 4.62, { orderIndex: 2 }),
  ];
  const singleSegments = buildMotionSummarySegments(
    singleBeatClips.map(toPackedClip),
    singleBeatClips,
    6.0,
    "Motion Scene",
  );
  assert.equal(singleSegments.length, 3);
  assert.equal(pickPrimaryUnlockedClipForSegment(singleSegments[0], 6.0)?.id, "s-build");
  assert.equal(pickPrimaryUnlockedClipForSegment(singleSegments[1], 6.0)?.id, "s-palette");
  assert.equal(pickPrimaryUnlockedClipForSegment(singleSegments[2], 6.0)?.id, "s-phone");

  const lockedPlusUnlocked = {
    clips: [
      toPackedClip(makeClip("bg-ground", 0, 4.0, { locked: true })),
      toPackedClip(makeClip("hero-card", 0.2, 3.8, { locked: false })),
    ],
  };
  assert.equal(pickPrimaryUnlockedClipForSegment(lockedPlusUnlocked, 8.0)?.id, "hero-card");

  const beatPlusPersistent = {
    clips: [
      toPackedClip(makeClip("hero-beat", 0.4, 3.6)),
      toPackedClip(makeClip("ambient-bg", 0, 10.0)),
    ],
  };
  assert.equal(pickPrimaryUnlockedClipForSegment(beatPlusPersistent, 10.0)?.id, "hero-beat");

  const multiClipBeat = {
    clips: [
      toPackedClip(makeClip("card-left", 0.2, 3.0)),
      toPackedClip(makeClip("card-right", 0.4, 3.2)),
    ],
  };
  assert.equal(pickPrimaryUnlockedClipForSegment(multiClipBeat, 10.0), null);

  const allLocked = {
    clips: [toPackedClip(makeClip("bg-only", 0, 6.0, { locked: true }))],
  };
  assert.equal(pickPrimaryUnlockedClipForSegment(allLocked, 6.0), null);
});

test("motion-runtime-core enforces data-user-edited and overrides.text precedence over unguarded frame script counters", async () => {
  const fs = await import("node:fs");
  const path = await import("node:path");
  const vm = await import("node:vm");
  const runtimeSrc = fs.readFileSync(
    path.resolve("packages/core/src/opendirector/application/motion/motion_runtime/motion-runtime-core.js"),
    "utf8",
  );

  const makeEl = (tag: string, attrs: Record<string, string>, text: string, children: any[] = []) => {
    const styleObj: Record<string, any> = { setProperty() {} };
    const el: any = {
      tagName: tag.toUpperCase(),
      textContent: text,
      style: styleObj,
      children,
      classList: { contains: () => false },
      getAttribute(k: string) {
        return k in attrs ? attrs[k] : null;
      },
      hasAttribute(k: string) {
        return k in attrs;
      },
      setAttribute(k: string, v: string) {
        attrs[k] = String(v);
      },
      querySelector(sel: string) {
        if (sel === ".b2-num") return children.find((c) => c.getAttribute("class") === "b2-num") || null;
        return null;
      },
      querySelectorAll() {
        return [];
      },
      closest() {
        return null;
      },
      getBoundingClientRect() {
        return { left: 0, top: 0, width: 100, height: 50, right: 100, bottom: 50 };
      },
    };
    return el;
  };

  const editedNumSpan = makeEl("span", { class: "b2-num", "data-user-edited": "true" }, "12.5");
  const metricClip = makeEl(
    "div",
    { "data-clip-id": "b2-metric", "data-track": "motion", "data-start": "3.1", "data-end": "7.0", "data-enter": "none", "data-exit": "none" },
    "¥12.5亿",
    [editedNumSpan],
  );
  const titleClip = makeEl(
    "h1",
    { "data-clip-id": "b2-title", "data-track": "text", "data-editable": "text", "data-start": "3.0", "data-end": "7.0", "data-enter": "none", "data-exit": "none" },
    "Original",
  );
  const stageEl: any = {
    style: { setProperty() {} },
    querySelector(sel: string) {
      if (sel === ".b2-num") return editedNumSpan;
      if (sel === '[data-clip-id="b2-title"]') return titleClip;
      return null;
    },
    querySelectorAll(sel: string) {
      if (sel === "[data-clip-id]") return [metricClip, titleClip];
      if (sel === '[data-user-edited="true"]') return [editedNumSpan];
      return [];
    },
    getAnimations() {
      return [];
    },
  };

  const sandbox: any = {
    window: null,
    document: {
      documentElement: { style: { setProperty() {} }, setAttribute() {} },
      getElementById(id: string) {
        return id === "stage" ? stageEl : null;
      },
      querySelectorAll() {
        return [];
      },
      fonts: { ready: Promise.resolve() },
    },
    getComputedStyle() {
      return { transform: "none" };
    },
    addEventListener() {},
    console,
    Math,
    Number,
    String,
    Array,
    Map,
    Set,
    Promise,
    setTimeout,
    clearTimeout,
    requestAnimationFrame() {
      return 0;
    },
    cancelAnimationFrame() {},
  };
  sandbox.window = sandbox;
  sandbox.__OD_BOOT__ = {
    baseWidth: 1920,
    baseHeight: 1080,
    duration: 16,
    fps: 30,
    initialTime: 5.56,
    interactive: false,
    exportMode: false,
    theme: {},
    overrides: { "b2-title": { text: "Custom Patched Title" } },
    mediaBindings: [],
    script: `
      const m = ctx.clip('b2-metric');
      if (m) {
        const n = m.querySelector('.b2-num');
        if (n) n.textContent = (8.6 * ctx.clamp(ctx.clipT('b2-metric'), 0, 1)).toFixed(1);
      }
      const t = ctx.clip('b2-title');
      if (t) t.textContent = 'Stomped By Script';
    `,
  };

  vm.runInNewContext(runtimeSrc, sandbox);
  sandbox.__OD_MOTION__.seek(5.56, false);
  assert.equal(editedNumSpan.textContent, "12.5");
  assert.equal(titleClip.textContent, "Custom Patched Title");
});

test("stripScriptElements removes spaced end tags, nested reassembly, and unclosed script tags while preserving SVG", () => {
  let deepNested = "alert(deep)";
  for (let i = 0; i < 20; i += 1) {
    deepNested = `<scr<script></script>ipt>${deepNested}</script>`;
  }
  const input = [
    '<svg viewBox="0 0 100 100"><defs><linearGradient id="g"></linearGradient></defs></svg>',
    "<script>alert(1)</script >",
    '<SCRIPT type="text/javascript">alert(2)</script\tfoo>',
    "<<script></script>script>alert(3)<</script>/script>",
    "<scr<script></script>ipt>alert(4)</scr<script></script>ipt>",
    deepNested,
    "<script>unclosed()",
  ].join("");
  const out = stripScriptElements(input);
  assert.ok(out.includes("<linearGradient"));
  assert.ok(!out.toLowerCase().includes("<script"));
  assert.ok(!out.toLowerCase().includes("</script"));
  assert.ok(!out.includes("alert(1)"));
  assert.ok(!out.includes("alert(2)"));
  assert.ok(!out.includes("alert(3)"));
  assert.ok(!out.includes("alert(4)"));
  assert.ok(!out.includes("alert(deep)"));
  assert.ok(!out.includes("unclosed()"));
  assert.equal(stripScriptElements("\u0130<script>alert(1)</script>"), "\u0130");
  assert.equal(
    stripScriptElements('<script>var s = "\u0130";</script><div id="a">Hello</div>'),
    '<div id="a">Hello</div>',
  );
});

test("motion runtime stores base media src in WeakMap without writing data-base-media-src DOM attributes", async () => {
  const fs = await import("node:fs");
  const path = await import("node:path");
  const vm = await import("node:vm");
  const runtimeSrc = fs.readFileSync(
    path.resolve("packages/core/src/opendirector/application/motion/motion_runtime/motion-runtime-core.js"),
    "utf8",
  );
  assert.ok(!runtimeSrc.includes("data-base-media-src"));

  const makeEl = (tag: string, attrs: Record<string, string>, children: any[] = []) => {
    const attrMap = new Map<string, string>(Object.entries(attrs));
    const el: any = {
      tagName: tag.toUpperCase(),
      src: "",
      style: { setProperty() {}, removeProperty() {} },
      classList: { contains: () => false, add() {}, remove() {} },
      children,
      childElementCount: children.length,
      getAttribute(k: string) { return attrMap.get(k) ?? null; },
      hasAttribute(k: string) { return attrMap.has(k); },
      setAttribute(k: string, v: string) { attrMap.set(k, String(v)); },
      removeAttribute(k: string) { attrMap.delete(k); },
      closest() { return null; },
      querySelector(sel: string) {
        if (sel.includes("img")) return children.find((c) => c.tagName === "IMG") ?? null;
        return null;
      },
      querySelectorAll() { return []; },
      getBoundingClientRect() { return { left: 0, top: 0, width: 100, height: 100, right: 100, bottom: 100 }; },
    };
    return el;
  };

  const imgEl = makeEl("img", { "data-media-index": "0" });
  const clipEl = makeEl(
    "div",
    { "data-clip-id": "m1", "data-track": "video", "data-media-kind": "image", "data-start": "0", "data-end": "4" },
    [imgEl],
  );
  const stageEl: any = {
    style: { setProperty() {} },
    querySelectorAll(sel: string) {
      if (sel === "[data-clip-id]") return [clipEl];
      if (sel.includes("img[data-media-slot]")) return [imgEl];
      return [];
    },
    querySelector() { return null; },
  };
  const sandbox: any = {
    console,
    Math,
    Number,
    String,
    Array,
    Object,
    Map,
    Set,
    WeakMap,
    Promise,
    parseFloat,
    parseInt,
    isFinite,
    isNaN,
    requestAnimationFrame: () => 0,
    cancelAnimationFrame: () => {},
    addEventListener: () => {},
    getComputedStyle: () => ({ opacity: "1", transform: "none" }),
    document: {
      documentElement: { style: { setProperty() {} } },
      body: { style: {} },
      getElementById: (id: string) => (id === "stage" ? stageEl : null),
      querySelector: () => null,
      querySelectorAll: () => [],
    },
  };
  sandbox.window = sandbox;
  sandbox.__OD_BOOT__ = {
    baseWidth: 640,
    baseHeight: 360,
    duration: 4,
    fps: 30,
    initialTime: 0.5,
    interactive: false,
    exportMode: false,
    theme: {},
    overrides: {},
    mediaBindings: [
      { id: "img-0", kind: "image", src: "https://example.com/base.png" },
      { id: "img-1", kind: "image", src: "https://example.com/alt.png" },
    ],
    script: "",
  };
  vm.runInNewContext(runtimeSrc, sandbox);
  assert.equal(imgEl.src, "https://example.com/base.png");
  assert.equal(imgEl.getAttribute("data-base-media-src"), null);

  sandbox.__OD_MOTION__.setOverrides({ m1: { mediaIndex: 1 } });
  assert.equal(imgEl.src, "https://example.com/alt.png");
  assert.equal(imgEl.getAttribute("data-base-media-src"), null);

  sandbox.__OD_MOTION__.setOverrides({});
  assert.equal(imgEl.src, "https://example.com/base.png");
  assert.equal(imgEl.getAttribute("data-base-media-src"), null);
});

test("motion runtime mints iframe-local object URLs on od:blobs from parent and revokes them on pagehide", async () => {
  const fs = await import("node:fs");
  const path = await import("node:path");
  const vm = await import("node:vm");
  const runtimeSrc = fs.readFileSync(
    path.resolve("packages/core/src/opendirector/application/motion/motion_runtime/motion-runtime-core.js"),
    "utf8",
  );

  const makeEl = (tag: string, attrs: Record<string, string>, children: any[] = []) => {
    const attrMap = new Map<string, string>(Object.entries(attrs));
    const el: any = {
      tagName: tag.toUpperCase(),
      style: { setProperty() {}, removeProperty() {} },
      classList: { contains: () => false, add() {}, remove() {} },
      children,
      childElementCount: children.length,
      readyState: 0,
      paused: true,
      loadCalls: 0,
      get src() {
        return attrMap.get("src") ?? "";
      },
      set src(v: string) {
        attrMap.set("src", String(v));
      },
      load() {
        el.loadCalls += 1;
      },
      pause() {
        el.paused = true;
      },
      getAttribute(k: string) {
        return attrMap.get(k) ?? null;
      },
      hasAttribute(k: string) {
        return attrMap.has(k);
      },
      setAttribute(k: string, v: string) {
        attrMap.set(k, String(v));
      },
      removeAttribute(k: string) {
        attrMap.delete(k);
      },
      closest() {
        return null;
      },
      querySelector(sel: string) {
        if (sel.includes("video")) return children.find((c) => c.tagName === "VIDEO") ?? null;
        if (sel.includes("img")) return children.find((c) => c.tagName === "IMG") ?? null;
        return null;
      },
      querySelectorAll() {
        return [];
      },
      getBoundingClientRect() {
        return { left: 0, top: 0, width: 100, height: 100, right: 100, bottom: 100 };
      },
    };
    return el;
  };

  const tokenVid = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7#od-blob=1";
  const tokenCss = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7#od-blob=2";
  const vidEl = makeEl("video", { "data-media-index": "0" });
  const directImgEl = makeEl("img", { src: tokenCss });
  const clipEl = makeEl(
    "div",
    { "data-clip-id": "v1", "data-track": "video", "data-start": "0", "data-end": "4" },
    [vidEl],
  );
  const userCssEl: any = {
    textContent: `.hero { background-image: url("${tokenCss}"); }`,
  };
  const stageEl: any = {
    style: { setProperty() {} },
    querySelectorAll(sel: string) {
      if (sel === "[data-clip-id]") return [clipEl];
      if (sel.includes("video[data-media-slot]")) return [vidEl];
      if (sel === "[src]") return [directImgEl];
      return [];
    },
    querySelector() {
      return null;
    },
  };

  const listeners = new Map<string, Array<(ev: any) => void>>();
  const createdUrls: string[] = [];
  const revokedUrls: string[] = [];
  const parentWin = {};

  const sandbox: any = {
    console,
    Math,
    Number,
    String,
    Array,
    Object,
    Map,
    Set,
    WeakMap,
    Promise,
    Blob,
    URL: {
      createObjectURL: () => {
        const u = `blob:null/mock-${createdUrls.length + 1}`;
        createdUrls.push(u);
        return u;
      },
      revokeObjectURL: (u: string) => {
        revokedUrls.push(u);
      },
    },
    parseFloat,
    parseInt,
    isFinite,
    isNaN,
    requestAnimationFrame: () => 0,
    cancelAnimationFrame: () => {},
    addEventListener: (name: string, fn: (ev: any) => void) => {
      const list = listeners.get(name) ?? [];
      list.push(fn);
      listeners.set(name, list);
    },
    getComputedStyle: () => ({ opacity: "1", transform: "none" }),
    parent: parentWin,
    document: {
      documentElement: { style: { setProperty() {} } },
      body: { style: {} },
      getElementById: (id: string) => {
        if (id === "stage") return stageEl;
        if (id === "od-user-css") return userCssEl;
        return null;
      },
      querySelector: () => null,
      querySelectorAll: () => [],
    },
  };
  sandbox.window = sandbox;
  sandbox.__OD_BOOT__ = {
    baseWidth: 640,
    baseHeight: 360,
    duration: 4,
    fps: 30,
    initialTime: 0.5,
    interactive: false,
    exportMode: false,
    theme: {},
    overrides: {},
    mediaBindings: [{ id: "vid-0", kind: "video", src: tokenVid }],
    script: "",
  };
  vm.runInNewContext(runtimeSrc, sandbox);

  assert.equal(vidEl.src, "");
  assert.equal(directImgEl.src, tokenCss);

  const msgHandlers = listeners.get("message") ?? [];
  assert.equal(msgHandlers.length, 1);

  const blob1 = new Blob([new Uint8Array([1, 2, 3])], { type: "video/mp4" });
  const blob2 = new Blob([new Uint8Array([4, 5, 6])], { type: "image/png" });

  msgHandlers[0]({
    source: {},
    data: { type: "od:blobs", blobs: { [tokenVid]: blob1 } },
  });
  assert.equal(createdUrls.length, 0);
  assert.equal(vidEl.src, "");

  msgHandlers[0]({
    source: parentWin,
    data: { type: "od:blobs", blobs: { [tokenVid]: blob1, [tokenCss]: blob2 } },
  });
  assert.deepEqual(createdUrls, ["blob:null/mock-1", "blob:null/mock-2"]);
  assert.equal(vidEl.src, "blob:null/mock-1");
  assert.equal(vidEl.loadCalls, 1);
  assert.equal(directImgEl.src, "blob:null/mock-2");
  assert.equal(userCssEl.textContent, '.hero { background-image: url("blob:null/mock-2"); }');

  msgHandlers[0]({
    source: parentWin,
    data: { type: "od:blobs", blobs: { [tokenVid]: blob1, [tokenCss]: blob2 } },
  });
  assert.equal(createdUrls.length, 2);

  for (const fn of listeners.get("pagehide") ?? []) fn({});
  assert.deepEqual(revokedUrls, ["blob:null/mock-1", "blob:null/mock-2"]);
});
