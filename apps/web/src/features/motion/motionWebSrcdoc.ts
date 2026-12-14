import motionRuntimeBaseCss from "../../../../../packages/core/src/opendirector/application/motion/motion_runtime/motion-runtime-base.css?raw";
import motionRuntimeCoreJs from "../../../../../packages/core/src/opendirector/application/motion/motion_runtime/motion-runtime-core.js?raw";
import {
  copyMotionWebDoc,
  stripOuterStageWrapper,
  stripScriptElements,
  type MotionWebDoc,
  type MotionWebMediaBinding,
} from "./motionWebDoc.ts";

function escapeScriptClose(str: string): string {
  return str.replace(/<\/script/gi, "<\\/script");
}

function escapeStyleClose(str: string): string {
  return str.replace(/<\/style/gi, "<\\/style");
}

export function buildWebMotionSrcdoc(options: {
  web: MotionWebDoc;
  duration: number;
  fps: number;
  initialTime?: number;
  mediaBindings?: readonly MotionWebMediaBinding[];
  interactive?: boolean;
  exportMode?: boolean;
  locale?: string;
}): string {
  const web = copyMotionWebDoc(options.web);
  const duration = Number.isFinite(options.duration) && options.duration > 0 ? options.duration : 6;
  const fps = Number.isFinite(options.fps) && options.fps > 0 ? options.fps : 30;
  const initialTime = Number.isFinite(options.initialTime)
    ? Math.max(0, Math.min(duration, options.initialTime!))
    : 0;
  const mediaBindings = options.mediaBindings ?? [];
  const interactive = options.interactive !== false;
  const exportMode = Boolean(options.exportMode);
  const lang = options.locale === "en-US" ? "en-US" : "zh-CN";

  const origin =
    typeof window !== "undefined" &&
    window.location &&
    /^https?:$/i.test(window.location.protocol)
      ? window.location.origin
      : "";
  const baseHref = origin ? `${origin}/` : "";
  const bootPayload = escapeScriptClose(
    JSON.stringify({
      baseWidth: web.baseWidth,
      baseHeight: web.baseHeight,
      duration,
      fps,
      initialTime,
      theme: web.theme,
      overrides: web.overrides ?? {},
      script: web.script ?? "",
      mediaBindings,
      interactive,
      exportMode,
      parentOrigin: origin || undefined,
    }),
  );

  const safeHtml = stripOuterStageWrapper(stripScriptElements(web.html));
  const safeCss = escapeStyleClose(web.css);
  const baseTag = baseHref ? `<base href="${baseHref}" />\n` : "";
  const originAllowance = origin ? ` ${origin}` : "";
  const cspTag = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'${originAllowance}; style-src 'unsafe-inline'; img-src blob: data:${originAllowance}; media-src blob: data:${originAllowance}; font-src data:${originAllowance}; connect-src blob: data:;" />\n`;
  const needsThree = /\bTHREE\b/.test(web.script ?? "");
  const threeTag = needsThree
    ? `<script src="/assets/motion-templates/three.min.js"></script>\n`
    : "";

  const baseCss = escapeStyleClose(
    motionRuntimeBaseCss
      .replace(/__PIXEL_FONT_URL__/g, "/fonts/fusion-pixel-12px-proportional-zh_hans.woff2")
      .replace(/__BASE_WIDTH__/g, String(web.baseWidth))
      .replace(/__BASE_HEIGHT__/g, String(web.baseHeight)),
  );
  const runtimeJs = escapeScriptClose(motionRuntimeCoreJs);

  return `<!doctype html>
<html lang="${lang}"${exportMode ? ' data-export-mode="true"' : ""}>
<head>
<meta charset="utf-8" />
${cspTag}${baseTag}<meta name="viewport" content="width=device-width,initial-scale=1" />
${threeTag}<style id="od-base-css">
${baseCss}
</style>
<style id="od-user-css">
${safeCss}
</style>
</head>
<body>
<div id="od-viewport">
  <div id="stage">${safeHtml}</div>
</div>
<script>window.__OD_BOOT__ = ${bootPayload};</script>
<script>
${runtimeJs}
</script>
</body>
</html>`;
}
