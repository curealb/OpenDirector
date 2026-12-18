import assert from "node:assert/strict";
import test from "node:test";
import {
  DARK_NEUTRAL_BACKDROP,
  LIGHT_NEUTRAL_BACKDROP,
  MAX_SVG_SOURCE_CHARS,
  REF_IMAGE_MAX_EDGE,
  analyzeRgbaTransparency,
  captureReferenceMediaAsJpeg,
  extractSvgSourceIfApplicable,
  isAllowedReferenceUrl,
  isSvgReferenceSource,
  parseSvgIntrinsicSize,
  pickTransparentBackdropColor,
  renderDrawableToReferenceBundle,
  sourceMayHaveTransparency,
  type CanvasLike,
  type CanvasLikeContext2D,
} from "../../../apps/web/src/features/motion/referenceMedia.ts";

type CanvasEvent =
  | { kind: "fillRect"; fillStyle: string; x: number; y: number; w: number; h: number }
  | { kind: "drawImage"; dw: number; dh: number }
  | { kind: "toDataURL"; type: string; quality?: number };

interface RecordedCanvas {
  width: number;
  height: number;
  ops: Array<
    | { kind: "fillRect"; fillStyle: string; x: number; y: number; w: number; h: number }
    | { kind: "drawImage"; dw: number; dh: number }
  >;
  encodedCalls: Array<{ type: string; quality?: number }>;
  events: CanvasEvent[];
}

function makeFakeCanvasFactory(options: {
  rgba: number[];
  throwOnGetImageData?: boolean;
  pngUrlLength?: number | ((width: number, height: number) => number);
}) {
  const created: RecordedCanvas[] = [];

  const createCanvas = (): CanvasLike => {
    const rec: RecordedCanvas = { width: 0, height: 0, ops: [], encodedCalls: [], events: [] };
    created.push(rec);

    const ctx: CanvasLikeContext2D = {
      fillStyle: "#000000",
      fillRect(x, y, w, h) {
        const op = { kind: "fillRect" as const, fillStyle: this.fillStyle, x, y, w, h };
        rec.ops.push(op);
        rec.events.push(op);
      },
      drawImage(_image, _dx, _dy, dw, dh) {
        const op = { kind: "drawImage" as const, dw, dh };
        rec.ops.push(op);
        rec.events.push(op);
      },
      getImageData() {
        if (options.throwOnGetImageData) {
          throw new Error("SecurityError: tainted canvas");
        }
        return { data: new Uint8ClampedArray(options.rgba) };
      },
    };

    return {
      get width() {
        return rec.width;
      },
      set width(v: number) {
        rec.width = v;
      },
      get height() {
        return rec.height;
      },
      set height(v: number) {
        rec.height = v;
      },
      getContext() {
        return ctx;
      },
      toDataURL(type = "image/png", quality?: number) {
        rec.encodedCalls.push({ type, quality });
        rec.events.push({ kind: "toDataURL", type, quality });
        if (type === "image/png") {
          const prefix = "data:image/png;base64,";
          const targetLen =
            typeof options.pngUrlLength === "function"
              ? options.pngUrlLength(rec.width, rec.height)
              : (options.pngUrlLength ?? 64);
          const padLen = Math.max(8, targetLen - prefix.length);
          return prefix + "A".repeat(padLen);
        }
        return "data:image/jpeg;base64,JJJJJJJJ";
      },
    };
  };

  return { createCanvas, created };
}

test("detects alpha transparency and foreground luminance accurately", () => {
  const darkLogoRgba = [
    0, 0, 0, 0,
    0, 0, 0, 0,
    17, 17, 17, 255,
    20, 20, 20, 255,
  ];
  const darkAnalysis = analyzeRgbaTransparency(darkLogoRgba);
  assert.equal(darkAnalysis.hasTransparency, true);
  assert.ok(darkAnalysis.avgForegroundLuminance !== null && darkAnalysis.avgForegroundLuminance < 30);
  assert.equal(pickTransparentBackdropColor(darkAnalysis.avgForegroundLuminance), LIGHT_NEUTRAL_BACKDROP);

  const whiteLogoRgba = [
    0, 0, 0, 0,
    0, 0, 0, 0,
    250, 250, 250, 255,
    245, 245, 245, 255,
  ];
  const whiteAnalysis = analyzeRgbaTransparency(whiteLogoRgba);
  assert.equal(whiteAnalysis.hasTransparency, true);
  assert.ok(whiteAnalysis.avgForegroundLuminance !== null && whiteAnalysis.avgForegroundLuminance > 240);
  assert.equal(pickTransparentBackdropColor(whiteAnalysis.avgForegroundLuminance), DARK_NEUTRAL_BACKDROP);

  const opaqueRgba = [
    12, 34, 56, 255,
    200, 180, 160, 255,
  ];
  const opaqueAnalysis = analyzeRgbaTransparency(opaqueRgba);
  assert.equal(opaqueAnalysis.hasTransparency, false);
});

test("sourceMayHaveTransparency recognizes alpha-capable formats and ignores videos/JPEGs", () => {
  assert.equal(sourceMayHaveTransparency({ type: "image/png", name: "logo.png" }, false), true);
  assert.equal(sourceMayHaveTransparency({ type: "image/webp", name: "mark.webp" }, false), true);
  assert.equal(sourceMayHaveTransparency("https://example.com/brand.png?v=1", false), true);
  assert.equal(sourceMayHaveTransparency("data:image/png;base64,AAAA", false), true);
  assert.equal(sourceMayHaveTransparency({ type: "image/jpeg", name: "photo.jpg" }, false), false);
  assert.equal(sourceMayHaveTransparency({ type: "image/png", name: "clip.png" }, true), false);
});

test("dark logo on transparent PNG preserves true RGBA alpha on refImageDataUrl (1024px max edge) and composites thumbDataUrl onto light neutral backdrop", () => {
  const { createCanvas, created } = makeFakeCanvasFactory({
    rgba: [
      0, 0, 0, 0,
      15, 18, 22, 255,
    ],
  });

  const bundle = renderDrawableToReferenceBundle({}, 1200, 640, {
    sourceHintHasAlpha: true,
    createCanvas,
  });

  assert.equal(REF_IMAGE_MAX_EDGE, 1024);
  assert.ok(bundle.refImageDataUrl.startsWith("data:image/png;base64,"));
  assert.ok(bundle.thumbDataUrl.startsWith("data:image/png;base64,"));

  assert.equal(created.length, 3);

  const refCanvas = created[1];
  assert.equal(refCanvas.width, 1024);
  assert.equal(refCanvas.height, 546);
  assert.equal(
    refCanvas.ops.some((op) => op.kind === "fillRect"),
    false,
    "refImageDataUrl must not paint a backdrop fill when transparent PNG fits within budget",
  );
  assert.deepEqual(refCanvas.ops, [{ kind: "drawImage", dw: 1024, dh: 546 }]);
  assert.deepEqual(refCanvas.encodedCalls, [{ type: "image/png", quality: undefined }]);

  const thumbCanvas = created[2];
  assert.equal(thumbCanvas.width, 96);
  assert.equal(thumbCanvas.height, 51);
  assert.deepEqual(thumbCanvas.ops, [
    { kind: "fillRect", fillStyle: LIGHT_NEUTRAL_BACKDROP, x: 0, y: 0, w: 96, h: 51 },
    { kind: "drawImage", dw: 96, dh: 51 },
  ]);
  assert.deepEqual(thumbCanvas.encodedCalls, [{ type: "image/png", quality: undefined }]);
});

test("white logo on transparent PNG preserves true RGBA alpha at 1024px on refImageDataUrl while compositing thumbDataUrl onto dark neutral backdrop", () => {
  const { createCanvas, created } = makeFakeCanvasFactory({
    rgba: [
      0, 0, 0, 0,
      250, 250, 250, 255,
    ],
  });

  const bundle = renderDrawableToReferenceBundle({}, 1024, 1024, {
    sourceHintHasAlpha: true,
    createCanvas,
  });

  assert.ok(bundle.refImageDataUrl.startsWith("data:image/png;base64,"));
  assert.ok(bundle.thumbDataUrl.startsWith("data:image/png;base64,"));
  assert.equal(created.length, 3);

  const refCanvas = created[1];
  assert.equal(refCanvas.width, 1024);
  assert.equal(refCanvas.height, 1024);
  assert.deepEqual(refCanvas.ops, [{ kind: "drawImage", dw: 1024, dh: 1024 }]);
  assert.deepEqual(refCanvas.encodedCalls, [{ type: "image/png", quality: undefined }]);

  const thumbCanvas = created[2];
  assert.equal(thumbCanvas.width, 96);
  assert.equal(thumbCanvas.height, 96);
  assert.deepEqual(thumbCanvas.ops, [
    { kind: "fillRect", fillStyle: DARK_NEUTRAL_BACKDROP, x: 0, y: 0, w: 96, h: 96 },
    { kind: "drawImage", dw: 96, dh: 96 },
  ]);
});

test("oversized transparent PNG falls back to JPEG composited onto contrasting neutral backdrop (never black)", () => {
  const whiteFactory = makeFakeCanvasFactory({
    rgba: [
      0, 0, 0, 0,
      250, 250, 250, 255,
    ],
    pngUrlLength: 2_000_000,
  });

  const whiteBundle = renderDrawableToReferenceBundle({}, 800, 400, {
    sourceHintHasAlpha: true,
    createCanvas: whiteFactory.createCanvas,
    maxPngRefLen: 1_000_000,
    maxPngThumbLen: 100_000,
  });

  assert.ok(whiteBundle.refImageDataUrl.startsWith("data:image/jpeg;base64,"));
  assert.ok(whiteBundle.thumbDataUrl.startsWith("data:image/jpeg;base64,"));

  const whiteRef = whiteFactory.created[1];
  assert.equal(whiteRef.width, 800);
  assert.equal(whiteRef.height, 400);
  assert.deepEqual(whiteRef.events, [
    { kind: "drawImage", dw: 800, dh: 400 },
    { kind: "toDataURL", type: "image/png", quality: undefined },
    { kind: "fillRect", fillStyle: DARK_NEUTRAL_BACKDROP, x: 0, y: 0, w: 800, h: 400 },
    { kind: "drawImage", dw: 800, dh: 400 },
    { kind: "toDataURL", type: "image/jpeg", quality: 0.9 },
  ]);

  const whiteThumb = whiteFactory.created[2];
  assert.deepEqual(whiteThumb.events, [
    { kind: "fillRect", fillStyle: DARK_NEUTRAL_BACKDROP, x: 0, y: 0, w: 96, h: 48 },
    { kind: "drawImage", dw: 96, dh: 48 },
    { kind: "toDataURL", type: "image/png", quality: undefined },
    { kind: "toDataURL", type: "image/jpeg", quality: 0.72 },
  ]);

  const darkFactory = makeFakeCanvasFactory({
    rgba: [
      0, 0, 0, 0,
      24, 28, 36, 255,
    ],
    pngUrlLength: (width) => (width > 96 ? 1_500_000 : 8_000),
  });

  const darkBundle = renderDrawableToReferenceBundle({}, 2048, 1024, {
    sourceHintHasAlpha: true,
    createCanvas: darkFactory.createCanvas,
  });

  assert.ok(darkBundle.refImageDataUrl.startsWith("data:image/jpeg;base64,"));
  assert.ok(darkBundle.thumbDataUrl.startsWith("data:image/png;base64,"));

  const darkRef = darkFactory.created[1];
  assert.equal(darkRef.width, 1024);
  assert.equal(darkRef.height, 512);
  assert.deepEqual(darkRef.events, [
    { kind: "drawImage", dw: 1024, dh: 512 },
    { kind: "toDataURL", type: "image/png", quality: undefined },
    { kind: "fillRect", fillStyle: LIGHT_NEUTRAL_BACKDROP, x: 0, y: 0, w: 1024, h: 512 },
    { kind: "drawImage", dw: 1024, dh: 512 },
    { kind: "toDataURL", type: "image/jpeg", quality: 0.9 },
  ]);

  const darkThumb = darkFactory.created[2];
  assert.deepEqual(darkThumb.ops, [
    { kind: "fillRect", fillStyle: LIGHT_NEUTRAL_BACKDROP, x: 0, y: 0, w: 96, h: 48 },
    { kind: "drawImage", dw: 96, dh: 48 },
  ]);
});

test("opaque JPEG/video frames encode directly as image/jpeg without extra backdrop fill at 1024px max edge", () => {
  const { createCanvas, created } = makeFakeCanvasFactory({
    rgba: [
      24, 30, 40, 255,
      120, 140, 160, 255,
    ],
  });

  const bundle = renderDrawableToReferenceBundle({}, 1920, 1080, {
    sourceHintHasAlpha: false,
    createCanvas,
  });

  assert.ok(bundle.refImageDataUrl.startsWith("data:image/jpeg;base64,"));
  assert.ok(bundle.thumbDataUrl.startsWith("data:image/jpeg;base64,"));
  assert.equal(created.length, 3);

  const refCanvas = created[1];
  assert.equal(refCanvas.width, 1024);
  assert.equal(refCanvas.height, 576);
  assert.deepEqual(refCanvas.ops, [{ kind: "drawImage", dw: 1024, dh: 576 }]);
  assert.deepEqual(refCanvas.encodedCalls, [{ type: "image/jpeg", quality: 0.9 }]);

  const thumbCanvas = created[2];
  assert.equal(thumbCanvas.width, 96);
  assert.equal(thumbCanvas.height, 54);
  assert.deepEqual(thumbCanvas.ops, [{ kind: "drawImage", dw: 96, dh: 54 }]);
  assert.deepEqual(thumbCanvas.encodedCalls, [{ type: "image/jpeg", quality: 0.72 }]);
});

test("tainted canvas readback error falls back to source alpha hint: transparent PNG ref and light neutral backdrop on thumb/JPEG fallback", () => {
  const withinBudget = makeFakeCanvasFactory({
    rgba: [],
    throwOnGetImageData: true,
  });

  const bundle = renderDrawableToReferenceBundle({}, 640, 360, {
    sourceHintHasAlpha: true,
    createCanvas: withinBudget.createCanvas,
  });

  assert.ok(bundle.refImageDataUrl.startsWith("data:image/png;base64,"));
  assert.ok(bundle.thumbDataUrl.startsWith("data:image/png;base64,"));
  assert.deepEqual(withinBudget.created[1].ops, [{ kind: "drawImage", dw: 640, dh: 360 }]);
  assert.deepEqual(withinBudget.created[2].ops, [
    { kind: "fillRect", fillStyle: LIGHT_NEUTRAL_BACKDROP, x: 0, y: 0, w: 96, h: 54 },
    { kind: "drawImage", dw: 96, dh: 54 },
  ]);

  const oversized = makeFakeCanvasFactory({
    rgba: [],
    throwOnGetImageData: true,
    pngUrlLength: 1_500_000,
  });

  const fallbackBundle = renderDrawableToReferenceBundle({}, 640, 360, {
    sourceHintHasAlpha: true,
    createCanvas: oversized.createCanvas,
  });

  assert.ok(fallbackBundle.refImageDataUrl.startsWith("data:image/jpeg;base64,"));
  assert.deepEqual(oversized.created[1].events, [
    { kind: "drawImage", dw: 640, dh: 360 },
    { kind: "toDataURL", type: "image/png", quality: undefined },
    { kind: "fillRect", fillStyle: LIGHT_NEUTRAL_BACKDROP, x: 0, y: 0, w: 640, h: 360 },
    { kind: "drawImage", dw: 640, dh: 360 },
    { kind: "toDataURL", type: "image/jpeg", quality: 0.9 },
  ]);
});

test("opaque PNG logo uploads preserve lossless PNG on refImageDataUrl within budget (avoiding JPEG ringing)", () => {
  const { createCanvas, created } = makeFakeCanvasFactory({
    rgba: [
      11, 19, 48, 255,
      75, 124, 244, 255,
    ],
  });

  const bundle = renderDrawableToReferenceBundle({}, 559, 313, {
    sourceHintHasAlpha: true,
    createCanvas,
  });

  assert.ok(bundle.refImageDataUrl.startsWith("data:image/png;base64,"));
  assert.ok(bundle.thumbDataUrl.startsWith("data:image/jpeg;base64,"));
  assert.deepEqual(created[1].ops, [{ kind: "drawImage", dw: 559, dh: 313 }]);
});

test("native SVG uploads extract lossless SVG source and intrinsic viewBox size cleanly", async () => {
  const rawSvg = '<svg viewBox="0 0 559 313" xmlns="http://www.w3.org/2000/svg"><circle cx="160" cy="120" r="42" fill="#165DFF"/></svg>';

  assert.equal(isSvgReferenceSource({ type: "image/svg+xml", name: "brand.svg" }, false), true);
  assert.equal(isSvgReferenceSource({ type: "", name: "BRAND.SVG" }, false), true);
  assert.equal(isSvgReferenceSource({ type: "image/png", name: "brand.png" }, false), false);
  assert.equal(isSvgReferenceSource({ type: "image/svg+xml", name: "brand.svg" }, true), false);

  assert.deepEqual(parseSvgIntrinsicSize(rawSvg), { width: 559, height: 313 });
  assert.deepEqual(
    parseSvgIntrinsicSize('<svg width="320px" height="180px"><rect width="320" height="180"/></svg>'),
    { width: 320, height: 180 },
  );

  const svgBlob = new Blob([rawSvg], { type: "image/svg+xml" });
  const extractedBlob = await extractSvgSourceIfApplicable(svgBlob, false);
  assert.equal(extractedBlob, rawSvg);

  const b64Url = `data:image/svg+xml;base64,${Buffer.from(rawSvg, "utf8").toString("base64")}`;
  assert.equal(await extractSvgSourceIfApplicable(b64Url, false), rawSvg);

  const uriUrl = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(rawSvg)}`;
  assert.equal(await extractSvgSourceIfApplicable(uriUrl, false), rawSvg);

  const pngBlob = new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" });
  assert.equal(await extractSvgSourceIfApplicable(pngBlob, false), undefined);

  const hugeSvg = `<svg viewBox="0 0 100 100">${"a".repeat(MAX_SVG_SOURCE_CHARS + 50)}</svg>`;
  assert.equal(await extractSvgSourceIfApplicable(new Blob([hugeSvg], { type: "image/svg+xml" }), false), undefined);
});

test("reference media URL guard rejects unsafe schemes and HTML metacharacters while permitting blob, http(s), and image data URLs", async () => {
  assert.equal(isAllowedReferenceUrl("blob:http://127.0.0.1:5179/a1b2c3", false), true);
  assert.equal(isAllowedReferenceUrl("blob:http://127.0.0.1:5179/a1b2c3", true), true);
  assert.equal(isAllowedReferenceUrl("https://example.com/poster.png", false), true);
  assert.equal(isAllowedReferenceUrl("data:image/png;base64,iVBORw0KGgo=", true), true);
  assert.equal(isAllowedReferenceUrl("data:image/png;base64,iVBORw0KGgo=", false), false);

  assert.equal(isAllowedReferenceUrl("javascript:alert(1)", true), false);
  assert.equal(isAllowedReferenceUrl("data:text/html,<script>alert(1)</script>", true), false);
  assert.equal(isAllowedReferenceUrl('https://example.com/x"onerror=1', true), false);
  assert.equal(isAllowedReferenceUrl("https://example.com/x<script>", false), false);
  assert.equal(isAllowedReferenceUrl("https://example.com/a?x=1&y=2", true), false);

  await assert.rejects(
    () => captureReferenceMediaAsJpeg("javascript:alert(1)", false),
    /Unsupported reference image URL|Invalid reference image URL/,
  );
  await assert.rejects(
    () => captureReferenceMediaAsJpeg("https://example.com/v<script>.mp4", true),
    /Invalid reference video URL/,
  );
});
