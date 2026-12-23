(() => {
  const BOOT = window.__OD_BOOT__ || {};
  const stage = document.getElementById("stage");
  const rootEl = document.documentElement;
  if (!stage) return;

  if (BOOT.exportMode) {
    rootEl.setAttribute("data-export-mode", "true");
  }

  const clamp = (v, lo, hi) => {
    const n = Number(v);
    if (!Number.isFinite(n)) return lo;
    return n < lo ? lo : n > hi ? hi : n;
  };
  const lerp = (a, b, k) => a + (b - a) * k;
  const ease = (u) => {
    const x = clamp(u, 0, 1);
    return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
  };
  const easeOut = (u) => 1 - Math.pow(1 - clamp(u, 0, 1), 4);
  const easeOutBack = (u) => {
    const x = clamp(u, 0, 1);
    const c1 = 1.70158;
    const c3 = c1 + 1;
    return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2);
  };
  const spring = (tVal, delay = 0, damping = 12) => {
    const dt = Math.max(0, Number(tVal || 0) - Number(delay || 0));
    if (dt <= 0) return 0;
    const d = Math.max(2, Number(damping) || 12);
    return clamp(1 - (1 + d * dt) * Math.exp(-d * dt), 0, 1);
  };
  const interpolate = (v, inMin, inMax, outMin, outMax, easeFn) => {
    const span = inMax - inMin;
    const raw = Math.abs(span) < 1e-9 ? (v >= inMax ? 1 : 0) : clamp((v - inMin) / span, 0, 1);
    const k = typeof easeFn === "function" ? clamp(easeFn(raw), 0, 1) : raw;
    return outMin + (outMax - outMin) * k;
  };
  const rng = (seed) => {
    let s = (Number(seed) >>> 0) || 1;
    return () => {
      s = (s + 0x6D2B79F5) >>> 0;
      let t = Math.imul(s ^ (s >>> 15), 1 | s);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  };

  let curTheme = BOOT.theme || {};
  let curOverrides = BOOT.overrides || {};
  let curTime = Number(BOOT.initialTime || 0) || 0;
  let curPlaying = false;
  let curDuration = Number(BOOT.duration || 6) || 6;
  let curFps = Number(BOOT.fps || 30) || 30;
  let compiledScript = null;
  let scriptCompileError = null;
  let reportedScriptErr = "";
  let lastSeekErrors = [];
  let lastMediaWarnings = [];
  const parentTargetOrigin =
    typeof BOOT.parentOrigin === "string" && /^https?:\/\//i.test(BOOT.parentOrigin)
      ? BOOT.parentOrigin
      : "*";
  let editHiddenEl = null;
  let editHiddenPrevVisibility = "";

  function reportScriptError(stageName, err) {
    const msg = String((err && err.message) || err || "Unknown script error").slice(0, 320);
    const key = stageName + ":" + msg;
    if (reportedScriptErr === key) return;
    reportedScriptErr = key;
    if (BOOT.interactive && window.parent && window.parent !== window) {
      window.parent.postMessage({ type: "od:script-error", stage: stageName, message: msg }, parentTargetOrigin);
    }
  }

  if (BOOT.script && typeof BOOT.script === "string" && BOOT.script.trim()) {
    try {
      compiledScript = new Function("ctx", BOOT.script);
    } catch (err) {
      scriptCompileError = String((err && err.message) || err || "Script compile error").slice(0, 320);
      console.error("[OD WebMotion] script compile error:", err);
      reportScriptError("compile", err);
    }
  }

  function applyTheme(theme) {
    curTheme = theme || {};
    const bg = curTheme.background || "#0B1120";
    const bg2 = curTheme.backgroundGradientTo || "";
    const accent = curTheme.accentColor || "#D6A85A";
    const ink = curTheme.textColor || "#F2F5FA";
    const surface = curTheme.surfaceColor || "rgba(255,255,255,0.06)";
    const border = curTheme.borderColor || "rgba(255,255,255,0.14)";
    rootEl.style.setProperty("--bg", bg);
    rootEl.style.setProperty("--bg-2", bg2 || bg);
    rootEl.style.setProperty(
      "--bg-fill",
      bg2 && bg2 !== bg ? `linear-gradient(145deg, ${bg} 0%, ${bg2} 100%)` : bg,
    );
    rootEl.style.setProperty("--accent", accent);
    rootEl.style.setProperty("--ink", ink);
    rootEl.style.setProperty("--surface", surface);
    rootEl.style.setProperty("--border", border);
  }

  function fitStage() {
    const vw = window.innerWidth || BOOT.baseWidth || 1920;
    const vh = window.innerHeight || BOOT.baseHeight || 1080;
    const bw = BOOT.baseWidth || 1920;
    const bh = BOOT.baseHeight || 1080;
    const scale = Math.min(vw / bw, vh / bh);
    stage.style.transform = `translate(-50%, -50%) scale(${scale})`;
  }
  window.addEventListener("resize", fitStage);
  fitStage();

  const videosList = (BOOT.mediaBindings || []).filter((m) => m && m.kind === "video");
  const imagesList = (BOOT.mediaBindings || []).filter((m) => m && m.kind === "image");
  const mediaSlotMap = new Map(
    (BOOT.mediaBindings || []).filter((m) => m && m.id).map((m) => [String(m.id), m]),
  );

  function pickMediaTarget(mediaEl, kind, overrideIdx) {
    const list = kind === "image" ? imagesList : videosList;
    if (overrideIdx !== undefined && overrideIdx !== null && Number.isFinite(Number(overrideIdx))) {
      const item = list[Math.max(0, Math.floor(Number(overrideIdx)))];
      return item && item.available !== false && item.src ? item : null;
    }
    const slot = (
      mediaEl.getAttribute("data-media-slot") ||
      mediaEl.closest("[data-media-slot]")?.getAttribute("data-media-slot") ||
      ""
    ).trim();
    if (slot) {
      const bySlot = mediaSlotMap.get(slot);
      return bySlot && bySlot.kind === kind && bySlot.available !== false && bySlot.src ? bySlot : null;
    }
    const rawIdx = mediaEl.getAttribute("data-media-index");
    if (rawIdx !== null && rawIdx !== "") {
      const item = list[Math.max(0, Math.floor(Number(rawIdx) || 0))];
      return item && item.available !== false && item.src ? item : null;
    }
    return null;
  }

  function findClipMediaEl(el) {
    if (el.tagName === "VIDEO" || el.tagName === "IMG") return el;
    return (
      el.querySelector("video[data-media-slot], video[data-media-index]") ||
      el.querySelector("img[data-media-slot], img[data-media-index]") ||
      el.querySelector("video") ||
      el.querySelector("img")
    );
  }

  const baseMediaSrcMap = new WeakMap();
  const iframeBlobUrls = new Map();
  const isPendingBlobToken = (src) =>
    typeof src === "string" && src.includes("#od-blob=");

  function resolveMediaSrc(rawSrc) {
    if (typeof rawSrc !== "string" || !rawSrc) return "";
    if (isPendingBlobToken(rawSrc)) {
      return iframeBlobUrls.get(rawSrc) || "";
    }
    return rawSrc;
  }

  function onMediaReady() {
    try {
      seek(curTime, curPlaying);
      if (BOOT.interactive) postLayout();
    } catch {}
  }

  function listenMediaOnce(el, eventName) {
    if (el && typeof el.addEventListener === "function") {
      el.addEventListener(eventName, onMediaReady, { once: true });
    }
  }

  window.addEventListener("pagehide", () => {
    for (const objUrl of iframeBlobUrls.values()) {
      try {
        URL.revokeObjectURL(objUrl);
      } catch {}
    }
    iframeBlobUrls.clear();
  });

  function bindMediaElements() {
    stage.querySelectorAll("video[data-media-slot], video[data-media-index]").forEach((vEl) => {
      const item = pickMediaTarget(vEl, "video", undefined);
      vEl.muted = true;
      vEl.playsInline = true;
      vEl.preload = "auto";
      const resolvedSrc = item && item.src ? resolveMediaSrc(item.src) : "";
      if (resolvedSrc) {
        baseMediaSrcMap.set(vEl, resolvedSrc);
        if (vEl.getAttribute("src") !== resolvedSrc) {
          vEl.style.background = "";
          listenMediaOnce(vEl, "loadeddata");
          vEl.src = resolvedSrc;
          if (typeof vEl.load === "function") vEl.load();
        }
      } else if (BOOT.interactive && (!item || !isPendingBlobToken(item.src))) {
        vEl.style.background =
          "radial-gradient(circle at 50% 42%, rgba(255,255,255,0.08), rgba(10,14,26,0.92))";
      }
    });
    stage.querySelectorAll("img[data-media-slot], img[data-media-index]").forEach((imgEl) => {
      const item = pickMediaTarget(imgEl, "image", undefined);
      const resolvedSrc = item && item.src ? resolveMediaSrc(item.src) : "";
      if (resolvedSrc) {
        baseMediaSrcMap.set(imgEl, resolvedSrc);
        if (imgEl.getAttribute("src") !== resolvedSrc) {
          imgEl.style.background = "";
          imgEl.src = resolvedSrc;
          if (!imgEl.complete) {
            listenMediaOnce(imgEl, "load");
          }
        }
      } else if (BOOT.interactive && (!item || !isPendingBlobToken(item.src))) {
        imgEl.style.background =
          "radial-gradient(circle at 50% 42%, rgba(255,255,255,0.08), rgba(10,14,26,0.92))";
      }
    });
  }
  bindMediaElements();

  stage.querySelectorAll("img").forEach((imgEl) => {
    if (!imgEl.complete) {
      listenMediaOnce(imgEl, "load");
    }
  });
  stage.querySelectorAll("video").forEach((vEl) => {
    if (vEl.readyState < 2) {
      listenMediaOnce(vEl, "loadeddata");
    }
  });

  const OWNED_INLINE_PROPS = [
    "width",
    "height",
    "right",
    "bottom",
    "zIndex",
    "color",
    "backgroundColor",
    "backgroundImage",
    "fontSize",
    "fontWeight",
    "fontFamily",
    "textAlign",
    "lineHeight",
    "clipPath",
    "filter",
    "transform",
  ];

  const clipRecords = [];
  const clipMap = new Map();
  const userEditedNodes = Array.from(stage.querySelectorAll('[data-user-edited="true"]')).map(
    (node) => [node, node.textContent || ""],
  );
  stage.querySelectorAll("[data-clip-id]").forEach((el, idx) => {
    const id = (el.getAttribute("data-clip-id") || "").trim();
    if (!id || clipMap.has(id)) return;
    const rawText = el.getAttribute("data-raw-text") ?? (el.textContent || "");
    const hasNestedClips = Boolean(el.querySelector("[data-clip-id]"));
    const hasRichVisual = Boolean(el.querySelector("svg, video, img, canvas"));
    const hasStructuralChildren = Array.from(el.children).some(
      (child) => child.tagName !== "BR" && !child.classList.contains("od-word-token"),
    );
    const isSimpleText = !hasNestedClips && !hasRichVisual && !hasStructuralChildren;
    if (isSimpleText && !el.hasAttribute("data-raw-text")) {
      el.setAttribute("data-raw-text", rawText);
    }
    const baseInline = {};
    for (const p of OWNED_INLINE_PROPS) {
      baseInline[p] = el.style[p] || "";
    }
    const mediaEl = findClipMediaEl(el);
    const baseMediaFit =
      (mediaEl && (mediaEl.getAttribute("data-fit") || mediaEl.style.objectFit)) ||
      el.getAttribute("data-fit") ||
      "";
    const computedBaseTf = (() => {
      try {
        const tVal = getComputedStyle(el).transform;
        return tVal && tVal !== "none" ? tVal : "";
      } catch {
        return "";
      }
    })();
    const rec = {
      id,
      el,
      orderIndex: idx,
      baseRawText: rawText,
      isSimpleText,
      baseInline,
      baseMediaFit: baseMediaFit === "contain" || baseMediaFit === "cover" ? baseMediaFit : "",
      baseMediaInlineFit: mediaEl ? mediaEl.style.objectFit || "" : "",
      baseTransform: computedBaseTf,
      has3dTransform: false,
      baseStart: Number(el.getAttribute("data-start") || 0) || 0,
      baseEnd:
        el.hasAttribute("data-end") && el.getAttribute("data-end") !== ""
          ? Number(el.getAttribute("data-end"))
          : null,
      baseEnter: el.getAttribute("data-enter") || "fade",
      baseEnterDur: Number(el.getAttribute("data-enter-dur") || 0.65) || 0.65,
      baseExit: el.getAttribute("data-exit") || null,
      baseExitDur: Number(el.getAttribute("data-exit-dur") || 0.45) || 0.45,
      baseLoop: el.getAttribute("data-loop") || "none",
      baseMediaOffset: Number(el.getAttribute("data-media-offset") || 0) || 0,
      baseSourceOffset: Number(el.getAttribute("data-source-offset") || 0) || 0,
      renderedWordText: null,
      wordSpans: [],
      lastState: { start: 0, end: curDuration, active: false, localT: 0, sourceT: 0, progress: 0 },
    };
    clipRecords.push(rec);
    clipMap.set(id, rec);
  });

  function splitWordsForAnim(text) {
    const out = [];
    const re = /[\u4e00-\u9fff]|[^\s\u4e00-\u9fff]+|\s+/g;
    let m;
    while ((m = re.exec(text)) !== null) {
      out.push(m[0]);
    }
    return out;
  }

  function resolveFontStack(family) {
    if (!family || family === "inherit") return "";
    if (family === "pixel") return '"Fusion Pixel", "Zpix", ui-monospace, Menlo, monospace';
    if (family === "serif") return '"Songti SC", "Noto Serif CJK SC", Georgia, "Times New Roman", serif';
    if (family === "mono") return '"SF Mono", ui-monospace, Menlo, Monaco, Consolas, monospace';
    if (family === "sans") return '"PingFang SC", "SF Pro Display", "Helvetica Neue", system-ui, sans-serif';
    return `"${family}", "PingFang SC", system-ui, sans-serif`;
  }

  function restoreOrSet(styleObj, prop, hasOverride, value, baseVal) {
    styleObj[prop] = hasOverride ? value : baseVal;
  }

  function applyClipFrame(rec, t) {
    const el = rec.el;
    const ov = curOverrides[rec.id] || {};
    const bi = rec.baseInline;
    const mediaEl = findClipMediaEl(el);

    if (ov.hidden) {
      el.style.visibility = "hidden";
      el.style.opacity = "0";
      if (mediaEl && mediaEl.tagName === "VIDEO" && !mediaEl.paused) {
        try {
          mediaEl.pause();
        } catch {}
      }
      rec.lastState = {
        start: ov.start !== undefined ? Number(ov.start) : rec.baseStart,
        end: ov.end !== undefined ? Number(ov.end) : (rec.baseEnd ?? curDuration),
        active: false,
        localT: 0,
        sourceT: 0,
        progress: 0,
      };
      return { active: false };
    }

    const start = ov.start !== undefined ? Number(ov.start) : rec.baseStart;
    const explicitEnd = ov.end !== undefined ? Number(ov.end) : rec.baseEnd;
    const hasExplicitEnd =
      explicitEnd !== null && Number.isFinite(explicitEnd) && explicitEnd < curDuration - 0.005;
    const end = explicitEnd !== null && Number.isFinite(explicitEnd) ? explicitEnd : curDuration;
    const sourceOffset =
      ov.sourceOffset !== undefined ? Number(ov.sourceOffset) : rec.baseSourceOffset;

    const enterEffect = ov.enterEffect || rec.baseEnter || "fade";
    const enterDur = Math.max(
      0.05,
      ov.enterDuration !== undefined ? Number(ov.enterDuration) : rec.baseEnterDur,
    );
    const exitEffect = ov.exitEffect || rec.baseExit || (hasExplicitEnd ? "fade" : "none");
    const exitDur = Math.max(
      0.05,
      ov.exitDuration !== undefined ? Number(ov.exitDuration) : rec.baseExitDur,
    );
    const loopEffect = ov.loopEffect || rec.baseLoop || "none";

    restoreOrSet(el.style, "width", ov.width !== undefined, `${ov.width}px`, bi.width);
    restoreOrSet(el.style, "height", ov.height !== undefined, `${ov.height}px`, bi.height);
    restoreOrSet(el.style, "zIndex", ov.zIndex !== undefined, String(ov.zIndex), bi.zIndex);

    restoreOrSet(el.style, "color", Boolean(ov.color), ov.color, bi.color);
    if (ov.bgColor) {
      el.style.backgroundColor = ov.bgColor;
      el.style.backgroundImage = "none";
    } else {
      el.style.backgroundColor = bi.backgroundColor;
      el.style.backgroundImage = bi.backgroundImage;
    }
    restoreOrSet(el.style, "fontSize", ov.fontSize !== undefined, `${ov.fontSize}px`, bi.fontSize);
    restoreOrSet(
      el.style,
      "fontWeight",
      ov.fontWeight !== undefined,
      String(ov.fontWeight),
      bi.fontWeight,
    );
    restoreOrSet(
      el.style,
      "fontFamily",
      Boolean(ov.fontFamily && ov.fontFamily !== "inherit"),
      resolveFontStack(ov.fontFamily),
      bi.fontFamily,
    );
    restoreOrSet(el.style, "textAlign", Boolean(ov.align), ov.align, bi.textAlign);
    restoreOrSet(
      el.style,
      "lineHeight",
      ov.lineHeight !== undefined,
      String(ov.lineHeight),
      bi.lineHeight,
    );

    if (mediaEl) {
      const effectiveFit = ov.fit || rec.baseMediaFit;
      if (effectiveFit) {
        mediaEl.style.objectFit = effectiveFit;
      } else {
        mediaEl.style.objectFit = rec.baseMediaInlineFit;
      }
      const kind = mediaEl.tagName === "IMG" ? "image" : "video";
      if (ov.mediaIndex !== undefined) {
        const target = pickMediaTarget(mediaEl, kind, ov.mediaIndex);
        const nextSrc = target && target.src ? resolveMediaSrc(target.src) : "";
        if (nextSrc && mediaEl.getAttribute("src") !== nextSrc) {
          if (mediaEl.tagName === "VIDEO") {
            listenMediaOnce(mediaEl, "loadeddata");
          } else if (!mediaEl.complete) {
            listenMediaOnce(mediaEl, "load");
          }
          mediaEl.src = nextSrc;
          if (mediaEl.tagName === "VIDEO" && typeof mediaEl.load === "function") mediaEl.load();
        }
      } else {
        const baseSrc = baseMediaSrcMap.get(mediaEl);
        if (baseSrc && mediaEl.getAttribute("src") !== baseSrc) {
          if (mediaEl.tagName === "VIDEO") {
            listenMediaOnce(mediaEl, "loadeddata");
          } else if (!mediaEl.complete) {
            listenMediaOnce(mediaEl, "load");
          }
          mediaEl.src = baseSrc;
          if (mediaEl.tagName === "VIDEO" && typeof mediaEl.load === "function") mediaEl.load();
        }
      }
    }

    const localT = t - start;
    const sourceT = localT + sourceOffset;
    const span = Math.max(0.05, end - start);
    const endsAtCompEnd = !hasExplicitEnd || end >= curDuration - 1e-4;
    const active =
      t >= start - 1e-4 && (endsAtCompEnd ? t <= end + 1e-4 : t < end - 1e-4);
    const clipProg = clamp(localT / span, 0, 1);

    el.style.setProperty("--clip-t", localT.toFixed(4));
    el.style.setProperty("--clip-source-t", sourceT.toFixed(4));
    el.style.setProperty("--clip-p", clipProg.toFixed(4));

    rec.lastState = {
      start,
      end,
      active,
      localT,
      sourceT,
      progress: clipProg,
    };

    if (!active) {
      el.style.visibility = "hidden";
      el.style.opacity = "0";
      if (mediaEl && mediaEl.tagName === "VIDEO" && !mediaEl.paused) {
        try {
          mediaEl.pause();
        } catch {}
      }
      return { active: false };
    }
    el.style.visibility = "visible";

    const desiredText = ov.text !== undefined ? ov.text : rec.baseRawText;
    if (rec.isSimpleText) {
      if (enterEffect === "word-pop") {
        if (rec.renderedWordText !== desiredText) {
          rec.renderedWordText = desiredText;
          rec.wordSpans = [];
          el.textContent = "";
          for (const tok of splitWordsForAnim(desiredText)) {
            if (/^\s+$/.test(tok)) {
              el.appendChild(document.createTextNode(tok));
            } else {
              const sp = document.createElement("span");
              sp.className = "od-word-token";
              sp.textContent = tok;
              el.appendChild(sp);
              rec.wordSpans.push(sp);
            }
          }
        }
        const total = Math.max(1, rec.wordSpans.length);
        const stagger = Math.min(0.08, (enterDur * 0.6) / total);
        const itemDur = Math.max(0.18, enterDur - stagger * (total - 1));
        rec.wordSpans.forEach((sp, i) => {
          const u = clamp((localT - i * stagger) / itemDur, 0, 1);
          const p = easeOutBack(u);
          sp.style.opacity = String(clamp(u * 2.2, 0, 1));
          sp.style.transform = `translate3d(0, ${((1 - p) * 26).toFixed(2)}px, 0) scale(${(0.84 + 0.16 * p).toFixed(4)})`;
        });
      } else if (enterEffect === "typewriter") {
        rec.renderedWordText = null;
        rec.wordSpans = [];
        const chars = Array.from(desiredText);
        const count = Math.round(chars.length * clamp(localT / enterDur, 0, 1));
        const sliced = chars.slice(0, count).join("");
        if (el.textContent !== sliced) el.textContent = sliced;
      } else if (rec.renderedWordText !== null || el.textContent !== desiredText) {
        rec.renderedWordText = null;
        rec.wordSpans = [];
        el.textContent = desiredText;
      }
    }

    const enterU = clamp(localT / enterDur, 0, 1);
    const ep = easeOut(enterU);
    el.style.setProperty("--enter-p", ep.toFixed(4));

    const dx = ov.dx !== undefined ? Number(ov.dx) : 0;
    const dy = ov.dy !== undefined ? Number(ov.dy) : 0;
    const sc = ov.scale !== undefined ? Number(ov.scale) : 1;
    const rot = ov.rotation !== undefined ? Number(ov.rotation) : 0;

    let alpha = ov.opacity !== undefined ? Number(ov.opacity) : 1;
    let tx = 0,
      ty = 0,
      s = 1,
      rx = 0,
      ry = 0,
      blurPx = 0;
    let clipPath = "";
    const extraFilters = [];

    if (enterU < 1 && enterEffect !== "none" && enterEffect !== "word-pop" && enterEffect !== "typewriter") {
      if (enterEffect === "fade") alpha *= ep;
      else if (enterEffect === "slide-up") {
        alpha *= clamp(enterU * 2.2, 0, 1);
        ty += (1 - ep) * 44;
      } else if (enterEffect === "slide-down") {
        alpha *= clamp(enterU * 2.2, 0, 1);
        ty -= (1 - ep) * 44;
      } else if (enterEffect === "slide-left") {
        alpha *= clamp(enterU * 2.2, 0, 1);
        tx += (1 - ep) * 56;
      } else if (enterEffect === "slide-right") {
        alpha *= clamp(enterU * 2.2, 0, 1);
        tx -= (1 - ep) * 56;
      } else if (enterEffect === "scale") {
        alpha *= clamp(enterU * 2.2, 0, 1);
        s *= lerp(0.86, 1, ep);
      } else if (enterEffect === "zoom-in") {
        alpha *= clamp(enterU * 1.8, 0, 1);
        s *= lerp(1.16, 1, ep);
      } else if (enterEffect === "pop") {
        alpha *= clamp(enterU * 3, 0, 1);
        s *= lerp(0.72, 1, easeOutBack(enterU));
      } else if (enterEffect === "wipe-up") {
        clipPath = `inset(0% 0% ${((1 - ep) * 100).toFixed(2)}% 0%)`;
        ty += (1 - ep) * 32;
      } else if (enterEffect === "wipe-left") {
        clipPath = `inset(0% ${((1 - ep) * 100).toFixed(2)}% 0% 0%)`;
      } else if (enterEffect === "blur-in") {
        alpha *= ep;
        blurPx += (1 - ep) * 14;
        s *= lerp(1.04, 1, ep);
      } else if (enterEffect === "flip-3d") {
        alpha *= clamp(enterU * 2.5, 0, 1);
        rx += (1 - ep) * 28;
        ty += (1 - ep) * 24;
      }
    }

    if (hasExplicitEnd && exitEffect !== "none") {
      const exitStart = Math.max(start, end - exitDur);
      if (t > exitStart) {
        const xp = ease(clamp((t - exitStart) / exitDur, 0, 1));
        if (exitEffect === "fade") alpha *= 1 - xp;
        else if (exitEffect === "slide-up") {
          alpha *= 1 - xp;
          ty -= xp * 36;
        } else if (exitEffect === "slide-down") {
          alpha *= 1 - xp;
          ty += xp * 36;
        } else if (exitEffect === "slide-left") {
          alpha *= 1 - xp;
          tx -= xp * 48;
        } else if (exitEffect === "slide-right") {
          alpha *= 1 - xp;
          tx += xp * 48;
        } else if (exitEffect === "scale") {
          alpha *= 1 - xp;
          s *= lerp(1, 0.88, xp);
        } else if (exitEffect === "wipe") {
          clipPath = `inset(${(xp * 100).toFixed(2)}% 0% 0% 0%)`;
          ty -= xp * 20;
        } else if (exitEffect === "blur-out") {
          alpha *= 1 - xp;
          blurPx += xp * 12;
        }
      }
    }

    if (loopEffect !== "none") {
      const lt = Math.max(0, sourceT);
      if (loopEffect === "float") ty += Math.sin(lt * 2.2) * 7;
      else if (loopEffect === "pulse") s *= 1 + Math.sin(lt * 3.1) * 0.025;
      else if (loopEffect === "breathe") {
        s *= 1 + Math.sin(lt * 1.8) * 0.018;
        alpha *= 0.92 + 0.08 * Math.cos(lt * 1.8);
      } else if (loopEffect === "sway") tx += Math.sin(lt * 1.7) * 9;
      else if (loopEffect === "shimmer") {
        const wave = 0.5 + 0.5 * Math.sin(lt * 3.8);
        extraFilters.push(
          `brightness(${(1 + wave * 0.24).toFixed(3)})`,
          `contrast(${(1 + wave * 0.08).toFixed(3)})`,
        );
      }
    }

    const totalX = dx + tx;
    const totalY = dy + ty;
    const totalScale = sc * s;
    el.style.translate =
      Math.abs(totalX) > 0.005 || Math.abs(totalY) > 0.005
        ? `${totalX.toFixed(2)}px ${totalY.toFixed(2)}px`
        : "";
    el.style.scale = Math.abs(totalScale - 1) > 0.0005 ? totalScale.toFixed(4) : "";
    el.style.rotate = Math.abs(rot) > 0.005 ? `${rot}deg` : "";

    if (rx !== 0 || ry !== 0) {
      const parts = ["perspective(1100px)"];
      if (rx !== 0) parts.push(`rotateX(${rx.toFixed(2)}deg)`);
      if (ry !== 0) parts.push(`rotateY(${ry.toFixed(2)}deg)`);
      if (rec.baseTransform) parts.push(rec.baseTransform);
      el.style.transform = parts.join(" ");
      rec.has3dTransform = true;
    } else if (rec.has3dTransform) {
      el.style.transform = bi.transform;
      rec.has3dTransform = false;
    }

    el.style.opacity = String(clamp(alpha, 0, 1));
    el.style.clipPath = clipPath || bi.clipPath;
    if (blurPx > 0.05) extraFilters.push(`blur(${blurPx.toFixed(2)}px)`);
    if (extraFilters.length > 0) {
      el.style.filter = bi.filter ? `${bi.filter} ${extraFilters.join(" ")}` : extraFilters.join(" ");
    } else {
      el.style.filter = bi.filter;
    }

    if (mediaEl && mediaEl.tagName === "VIDEO" && mediaEl.src) {
      const offset = ov.mediaStartOffset !== undefined ? Number(ov.mediaStartOffset) : rec.baseMediaOffset;
      const vidDur = Number.isFinite(mediaEl.duration) && mediaEl.duration > 0.05 ? mediaEl.duration : 0;
      const rawTarget = Math.max(0, localT + offset);
      const targetT = vidDur > 0 ? Math.min(vidDur - 0.02, rawTarget % vidDur) : rawTarget;
      if (curPlaying && !BOOT.exportMode) {
        if (Math.abs(mediaEl.currentTime - targetT) > 0.35) {
          try {
            mediaEl.currentTime = targetT;
          } catch {}
        }
        if (mediaEl.paused) mediaEl.play().catch(() => {});
      } else {
        if (!mediaEl.paused) mediaEl.pause();
        if (Math.abs(mediaEl.currentTime - targetT) > 0.008) {
          try {
            mediaEl.currentTime = targetT;
          } catch {}
        }
      }
    }

    return { active: true };
  }

  function syncCssKeyframeAnimations(t) {
    if (typeof stage.getAnimations !== "function") return;
    try {
      const anims = stage.getAnimations({ subtree: true });
      const targetMs = t * 1000;
      for (const anim of anims) {
        const isCssAnim =
          (typeof CSSAnimation !== "undefined" && anim instanceof CSSAnimation) ||
          typeof anim.animationName === "string";
        if (!isCssAnim) continue;
        anim.pause();
        anim.currentTime = targetMs;
      }
    } catch {}
  }

  function runUserScript(t) {
    if (!compiledScript) return;
    const progress = clamp(t / Math.max(0.001, curDuration), 0, 1);
    const frame = Math.round(t * curFps);
    const ctx = {
      root: stage,
      THREE: typeof window !== "undefined" ? window.THREE : undefined,
      t,
      time: t,
      duration: curDuration,
      progress,
      fps: curFps,
      frame,
      width: BOOT.baseWidth || 1920,
      height: BOOT.baseHeight || 1080,
      theme: curTheme,
      clamp,
      lerp,
      ease,
      easeOut,
      easeOutBack,
      spring,
      interpolate,
      rng,
      clip: (id) => clipMap.get(id)?.el || null,
      clipT: (id) => {
        const rec = clipMap.get(id);
        return rec ? rec.lastState.sourceT : t;
      },
      clipP: (id) => {
        const rec = clipMap.get(id);
        return rec ? rec.lastState.progress : progress;
      },
      clipInfo: (id) => {
        const rec = clipMap.get(id);
        if (!rec) return null;
        return { el: rec.el, ...rec.lastState };
      },
      setCounter: (selector, from, to, startSec, durSec, fmt) => {
        const node = stage.querySelector(selector);
        if (!node || node.getAttribute("data-user-edited") === "true") return;
        const ownerClipId = node.getAttribute("data-clip-id") || node.closest("[data-clip-id]")?.getAttribute("data-clip-id");
        if (ownerClipId && curOverrides[ownerClipId] && curOverrides[ownerClipId].text !== undefined) return;
        const u = easeOut(clamp((t - startSec) / Math.max(0.05, durSec), 0, 1));
        const val = lerp(from, to, u);
        node.textContent = typeof fmt === "function" ? fmt(val) : String(Math.round(val));
      },
    };
    try {
      compiledScript(ctx);
    } catch (err) {
      const msg = String((err && err.message) || err || "Frame script error").slice(0, 320);
      if (!lastSeekErrors.includes(msg)) lastSeekErrors.push(msg);
      console.error("[OD WebMotion] frame script error:", err);
      reportScriptError("runtime", err);
    }
    for (const [node, savedText] of userEditedNodes) {
      if (node.textContent !== savedText) node.textContent = savedText;
    }
    for (const rec of clipRecords) {
      const ov = curOverrides[rec.id];
      if (rec.isSimpleText && ov && ov.text !== undefined) {
        const effEnter = ov.enterEffect || rec.baseEnter || "fade";
        if (effEnter !== "word-pop" && effEnter !== "typewriter" && rec.el.textContent !== ov.text) {
          rec.el.textContent = ov.text;
        }
      }
    }
  }

  function seek(t, playing = false) {
    lastSeekErrors = [];
    curTime = clamp(t, 0, curDuration);
    curPlaying = Boolean(playing);
    const progress = clamp(curTime / Math.max(0.001, curDuration), 0, 1);
    rootEl.style.setProperty("--t", curTime.toFixed(4));
    rootEl.style.setProperty("--duration", curDuration.toFixed(4));
    rootEl.style.setProperty("--progress", progress.toFixed(4));
    rootEl.style.setProperty("--p", progress.toFixed(4));
    rootEl.style.setProperty("--frame", String(Math.round(curTime * curFps)));

    for (const rec of clipRecords) {
      applyClipFrame(rec, curTime);
    }
    syncCssKeyframeAnimations(curTime);
    runUserScript(curTime);
  }

  async function waitVideoMetadata(v) {
    if (v.readyState >= 1 && Number.isFinite(v.duration) && v.duration > 0.05) return;
    await new Promise((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        v.removeEventListener("loadedmetadata", finish);
        v.removeEventListener("error", finish);
        resolve();
      };
      v.addEventListener("loadedmetadata", finish, { once: true });
      v.addEventListener("error", finish, { once: true });
      setTimeout(finish, 1800);
    });
  }

  async function seekAndReady(t, opts = {}) {
    lastMediaWarnings = [];
    seek(t, false);
    const activeVideos = Array.from(stage.querySelectorAll("video")).filter((v) => {
      const cs = getComputedStyle(v);
      const vis = cs.visibility !== "hidden" && Number(cs.opacity) > 0.001;
      if (vis && !v.src) {
        lastMediaWarnings.push(
          `video[data-media-index=${v.getAttribute("data-media-index") ?? "?"}] has no renderable src`,
        );
        return false;
      }
      return Boolean(v.src) && vis;
    });

    const needMeta = activeVideos.filter((v) => v.readyState < 1 || !Number.isFinite(v.duration));
    if (needMeta.length > 0) {
      await Promise.all(needMeta.map(waitVideoMetadata));
      seek(t, false);
    }

    let videoSought = false;
    if (activeVideos.length > 0) {
      await Promise.all(
        activeVideos.map((v) => {
          if (v.readyState >= 2 && !v.seeking) return Promise.resolve();
          videoSought = true;
          return new Promise((resolve) => {
            let doneFlag = false;
            const finish = (reason) => {
              if (doneFlag) return;
              doneFlag = true;
              v.removeEventListener("seeked", onCheck);
              v.removeEventListener("loadeddata", onCheck);
              v.removeEventListener("canplay", onCheck);
              v.removeEventListener("error", onErr);
              if (reason) lastMediaWarnings.push(reason);
              resolve();
            };
            const onCheck = () => {
              if (v.readyState >= 2 && !v.seeking) finish(null);
            };
            const onErr = () =>
              finish(
                `video[data-media-index=${v.getAttribute("data-media-index") ?? "?"}] failed to decode`,
              );
            v.addEventListener("seeked", onCheck);
            v.addEventListener("loadeddata", onCheck);
            v.addEventListener("canplay", onCheck);
            v.addEventListener("error", onErr, { once: true });
            onCheck();
            setTimeout(
              () =>
                finish(
                  `video[data-media-index=${v.getAttribute("data-media-index") ?? "?"}] readiness timeout`,
                ),
              2000,
            );
          });
        }),
      );
    }

    const allImgs = Array.from(stage.querySelectorAll("img"));
    for (const img of allImgs) {
      const cs = getComputedStyle(img);
      if (cs.visibility !== "hidden" && Number(cs.opacity) > 0.001 && !img.getAttribute("src")) {
        lastMediaWarnings.push(
          `img[data-media-index=${img.getAttribute("data-media-index") ?? "?"}] has no renderable src`,
        );
      }
    }
    const imgs = allImgs.filter((img) => img.src && !img.complete);
    if (imgs.length > 0) {
      await Promise.all(
        imgs.map(
          (img) =>
            new Promise((resolve) => {
              let doneFlag = false;
              const finish = (reason) => {
                if (doneFlag) return;
                doneFlag = true;
                if (reason) lastMediaWarnings.push(reason);
                resolve();
              };
              img.addEventListener("load", () => finish(null), { once: true });
              img.addEventListener(
                "error",
                () =>
                  finish(
                    `img[data-media-index=${img.getAttribute("data-media-index") ?? "?"}] failed to load`,
                  ),
                { once: true },
              );
              setTimeout(
                () =>
                  finish(
                    `img[data-media-index=${img.getAttribute("data-media-index") ?? "?"}] load timeout`,
                  ),
                2500,
              );
            }),
        ),
      );
      seek(t, false);
    }

    if (opts.waitForPaint === false) return true;
    const singleRaf = Boolean(opts.singleRaf) && !videoSought && imgs.length === 0;
    if (singleRaf) {
      await new Promise((r) => requestAnimationFrame(r));
    } else {
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    }
    return true;
  }

  function normalizeAngleDeg(deg) {
    if (!Number.isFinite(deg)) return 0;
    let d = (((deg + 180) % 360) + 360) % 360 - 180;
    if (d === -180) d = 180;
    return d;
  }

  function parseCssAngleDeg(val) {
    if (!val) return 0;
    const s = String(val).trim().toLowerCase();
    if (!s || s === "none") return 0;
    const parts = s.split(/\s+/);
    const angleTok = parts.length === 1 ? parts[0] : parts.length === 4 ? parts[3] : "";
    if (!angleTok) return 0;
    let sign = 1;
    if (parts.length === 4) {
      const ax = parseFloat(parts[0]);
      const ay = parseFloat(parts[1]);
      const az = parseFloat(parts[2]);
      if (Math.abs(ax) > 1e-4 || Math.abs(ay) > 1e-4 || Math.abs(az) < 1e-4) return 0;
      if (az < 0) sign = -1;
    }
    const m = angleTok.match(/^([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)(deg|rad|grad|turn)?$/);
    if (!m) return 0;
    const num = parseFloat(m[1]) * sign;
    const unit = m[2] || "deg";
    if (unit === "rad") return (num * 180) / Math.PI;
    if (unit === "turn") return num * 360;
    if (unit === "grad") return num * 0.9;
    return num;
  }

  function parseCssScale2D(val) {
    if (!val) return [1, 1];
    const s = String(val).trim().toLowerCase();
    if (!s || s === "none") return [1, 1];
    const parts = s.split(/\s+/).map((p) => (p.endsWith("%") ? parseFloat(p) / 100 : parseFloat(p)));
    const sx = Number.isFinite(parts[0]) ? parts[0] : 1;
    const sy = parts.length >= 2 && Number.isFinite(parts[1]) ? parts[1] : sx;
    return [sx, sy];
  }

  function isVisibleCssColor(val) {
    if (!val) return false;
    const s = String(val).trim().toLowerCase();
    if (!s || s === "transparent" || s === "none") return false;
    const rgba = s.match(/^rgba\(\s*[^,]+,\s*[^,]+,\s*[^,]+,\s*([^)]+)\)/);
    if (rgba) {
      const a = parseFloat(rgba[1]);
      return Number.isFinite(a) ? a > 0.01 : true;
    }
    const slash = s.match(/\/\s*([0-9.]+)(%?)\s*\)$/);
    if (slash) {
      const raw = parseFloat(slash[1]);
      const a = slash[2] === "%" ? raw / 100 : raw;
      return Number.isFinite(a) ? a > 0.01 : true;
    }
    return true;
  }

  function getLinearMatrixToStage(node, stopEl, scaleX, scaleY) {
    const isSvgChild =
      typeof SVGElement !== "undefined" &&
      node instanceof SVGElement &&
      String(node.tagName || "").toLowerCase() !== "svg" &&
      typeof node.getScreenCTM === "function";
    if (isSvgChild) {
      try {
        const ctm = node.getScreenCTM();
        if (ctm) {
          return {
            a: ctm.a * scaleX,
            b: ctm.b * scaleY,
            c: ctm.c * scaleX,
            d: ctm.d * scaleY,
          };
        }
      } catch {}
    }
    let a = 1,
      b = 0,
      c = 0,
      d = 1;
    let cur = node;
    while (cur && cur !== stopEl) {
      const pcs = getComputedStyle(cur);
      let la = 1,
        lb = 0,
        lc = 0,
        ld = 1;
      if (pcs.transform && pcs.transform !== "none" && typeof DOMMatrix !== "undefined") {
        try {
          const tm = new DOMMatrix(pcs.transform);
          la = tm.m11;
          lb = tm.m12;
          lc = tm.m21;
          ld = tm.m22;
        } catch {}
      }
      const [scX, scY] = parseCssScale2D(pcs.scale);
      if (scX !== 1 || scY !== 1) {
        la *= scX;
        lc *= scX;
        lb *= scY;
        ld *= scY;
      }
      const rotDeg = parseCssAngleDeg(pcs.rotate);
      if (Math.abs(rotDeg) > 1e-4) {
        const rad = (rotDeg * Math.PI) / 180;
        const cosR = Math.cos(rad);
        const sinR = Math.sin(rad);
        const na = cosR * la - sinR * lb;
        const nb = sinR * la + cosR * lb;
        const nc = cosR * lc - sinR * ld;
        const nd = sinR * lc + cosR * ld;
        la = na;
        lb = nb;
        lc = nc;
        ld = nd;
      }
      const ma = la * a + lc * b;
      const mb = lb * a + ld * b;
      const mc = la * c + lc * d;
      const md = lb * c + ld * d;
      a = ma;
      b = mb;
      c = mc;
      d = md;
      cur = cur.parentElement;
    }
    return { a, b, c, d };
  }

  function decomposeLinear2D(mat) {
    const sx = Math.hypot(mat.a, mat.b);
    const sy = Math.hypot(mat.c, mat.d);
    if (!Number.isFinite(sx) || !Number.isFinite(sy) || sx < 1e-4 || sy < 1e-4) {
      return { valid: false, sx: 1, sy: 1, rotation: 0 };
    }
    const det = mat.a * mat.d - mat.b * mat.c;
    let rotDeg = normalizeAngleDeg((Math.atan2(mat.b, mat.a) * 180) / Math.PI);
    if (det < 0) {
      const altDeg = normalizeAngleDeg((Math.atan2(-mat.c, mat.d) * 180) / Math.PI);
      if (Math.abs(altDeg) < Math.abs(rotDeg)) rotDeg = altDeg;
    }
    return { valid: true, sx, sy, rotation: rotDeg };
  }

  function measureNodeOrientedBox(node, stageRect, scaleX, scaleY, fallbackRot = 0) {
    const r = node.getBoundingClientRect();
    const aabbW = r.width * scaleX;
    const aabbH = r.height * scaleY;
    const cx = (r.left + r.width * 0.5 - stageRect.left) * scaleX;
    const cy = (r.top + r.height * 0.5 - stageRect.top) * scaleY;
    const mat = getLinearMatrixToStage(node, stage, scaleX, scaleY);
    const dec = decomposeLinear2D(mat);
    let baseW = node.offsetWidth > 0 ? node.offsetWidth : 0;
    let baseH = node.offsetHeight > 0 ? node.offsetHeight : 0;
    if (baseW <= 0 || baseH <= 0) {
      if (typeof node.getBBox === "function") {
        try {
          const bb = node.getBBox();
          if (bb.width > 0 && bb.height > 0) {
            baseW = bb.width;
            baseH = bb.height;
          }
        } catch {}
      }
    }
    let useMatrixBox = false;
    if (dec.valid && baseW > 0 && baseH > 0) {
      const predW = Math.abs(mat.a) * baseW + Math.abs(mat.c) * baseH;
      const predH = Math.abs(mat.b) * baseW + Math.abs(mat.d) * baseH;
      if (
        Math.abs(predW - aabbW) <= Math.max(8, aabbW * 0.15) &&
        Math.abs(predH - aabbH) <= Math.max(8, aabbH * 0.15)
      ) {
        useMatrixBox = true;
      }
    }
    if (useMatrixBox) {
      const hx = baseW * 0.5;
      const hy = baseH * 0.5;
      const vxX = mat.a * hx;
      const vxY = mat.b * hx;
      const vyX = mat.c * hy;
      const vyY = mat.d * hy;
      return {
        cx,
        cy,
        aabbW,
        aabbH,
        baseW,
        baseH,
        obW: baseW * dec.sx,
        obH: baseH * dec.sy,
        rotation: dec.rotation,
        corners: [
          { x: cx - vxX - vyX, y: cy - vxY - vyY },
          { x: cx + vxX - vyX, y: cy + vxY - vyY },
          { x: cx + vxX + vyX, y: cy + vxY + vyY },
          { x: cx - vxX + vyX, y: cy - vxY + vyY },
        ],
      };
    }
    const rot = dec.valid ? dec.rotation : fallbackRot;
    const obW = baseW > 0 && dec.valid ? baseW * dec.sx : aabbW;
    const obH = baseH > 0 && dec.valid ? baseH * dec.sy : aabbH;
    const hw = aabbW * 0.5;
    const hh = aabbH * 0.5;
    return {
      cx,
      cy,
      aabbW,
      aabbH,
      baseW: baseW > 0 ? baseW : aabbW,
      baseH: baseH > 0 ? baseH : aabbH,
      obW,
      obH,
      rotation: rot,
      corners: [
        { x: cx - hw, y: cy - hh },
        { x: cx + hw, y: cy - hh },
        { x: cx + hw, y: cy + hh },
        { x: cx - hw, y: cy + hh },
      ],
    };
  }

  function computeElementPivotStage(el, cs, baseW, baseH, elCx, elCy, scaleX, scaleY) {
    const parts = (cs.transformOrigin || "").trim().split(/\s+/);
    const oxRaw = parseFloat(parts[0]);
    const oyRaw = parseFloat(parts[1]);
    const ox = Number.isFinite(oxRaw) ? oxRaw : baseW * 0.5;
    const oy = Number.isFinite(oyRaw) ? oyRaw : baseH * 0.5;
    const dx0 = baseW * 0.5 - ox;
    const dy0 = baseH * 0.5 - oy;
    let ux = dx0;
    let uy = dy0;
    if (cs.transform && cs.transform !== "none" && typeof DOMMatrix !== "undefined") {
      try {
        const tm = new DOMMatrix(cs.transform);
        ux = tm.m11 * dx0 + tm.m21 * dy0 + tm.e;
        uy = tm.m12 * dx0 + tm.m22 * dy0 + tm.f;
      } catch {}
    }
    const [scX, scY] = parseCssScale2D(cs.scale);
    ux *= scX;
    uy *= scY;
    const rotDeg = parseCssAngleDeg(cs.rotate);
    if (Math.abs(rotDeg) > 1e-4) {
      const rad = (rotDeg * Math.PI) / 180;
      const cosR = Math.cos(rad);
      const sinR = Math.sin(rad);
      const rx = ux * cosR - uy * sinR;
      const ry = ux * sinR + uy * cosR;
      ux = rx;
      uy = ry;
    }
    const anc =
      el.parentElement && el.parentElement !== stage
        ? getLinearMatrixToStage(el.parentElement, stage, scaleX, scaleY)
        : { a: 1, b: 0, c: 0, d: 1 };
    return {
      x: elCx - (anc.a * ux + anc.c * uy),
      y: elCy - (anc.b * ux + anc.d * uy),
    };
  }

  const PAINT_LEAF_TAGS = new Set([
    "IMG",
    "VIDEO",
    "CANVAS",
    "SVG",
    "IFRAME",
    "HR",
    "INPUT",
    "TEXTAREA",
    "SELECT",
    "BUTTON",
  ]);
  const SKIP_MEASURE_TAGS = new Set([
    "SCRIPT",
    "STYLE",
    "DEFS",
    "CLIPPATH",
    "MASK",
    "TITLE",
    "DESC",
    "NOSCRIPT",
    "LINK",
    "META",
  ]);

  function nodeHasOwnVisualPaint(node, cs) {
    const tag = String(node.tagName || "").toUpperCase();
    if (PAINT_LEAF_TAGS.has(tag)) return true;
    const ovStr = `${cs.overflow || ""} ${cs.overflowX || ""} ${cs.overflowY || ""}`;
    if (/(?:hidden|clip|scroll|auto)/.test(ovStr)) return true;
    if (cs.clipPath && cs.clipPath !== "none") return true;
    if (isVisibleCssColor(cs.backgroundColor)) return true;
    if (cs.backgroundImage && cs.backgroundImage !== "none") return true;
    if (cs.boxShadow && cs.boxShadow !== "none") return true;
    if ((cs.backdropFilter && cs.backdropFilter !== "none") || (cs.webkitBackdropFilter && cs.webkitBackdropFilter !== "none")) {
      return true;
    }
    for (const side of ["Top", "Right", "Bottom", "Left"]) {
      const bw = parseFloat(cs[`border${side}Width`] || "0");
      const bs = cs[`border${side}Style`] || "none";
      if (bw > 0.25 && bs !== "none" && bs !== "hidden" && isVisibleCssColor(cs[`border${side}Color`])) {
        return true;
      }
    }
    for (let c = node.firstChild; c; c = c.nextSibling) {
      if (c.nodeType === 3 && (c.nodeValue || "").trim()) return true;
    }
    return false;
  }

  function collectVisualDescendantBoxes(rootEl, stageRect, scaleX, scaleY) {
    const boxes = [];
    const stack = [];
    for (let i = rootEl.children.length - 1; i >= 0; i--) {
      stack.push(rootEl.children[i]);
    }
    let visited = 0;
    while (stack.length > 0 && visited < 80) {
      const node = stack.pop();
      visited++;
      const tag = String(node.tagName || "").toUpperCase();
      if (SKIP_MEASURE_TAGS.has(tag)) continue;
      const ncs = getComputedStyle(node);
      if (ncs.display === "none" || ncs.visibility === "hidden" || Number(ncs.opacity) <= 0.01) continue;
      const hasPaint = nodeHasOwnVisualPaint(node, ncs);
      if (!hasPaint && node.children.length > 0) {
        for (let i = node.children.length - 1; i >= 0; i--) {
          stack.push(node.children[i]);
        }
        continue;
      }
      const m = measureNodeOrientedBox(node, stageRect, scaleX, scaleY, 0);
      if (m.aabbW < 0.5 || m.aabbH < 0.5) continue;
      boxes.push({
        corners: m.corners,
        rotation: m.rotation,
        area: Math.max(1, m.obW * m.obH),
      });
    }
    return boxes;
  }

  function findConsensusRotation(boxes) {
    if (!boxes || boxes.length === 0) return null;
    let totalArea = 0;
    let best = boxes[0];
    for (const b of boxes) {
      totalArea += b.area;
      if (b.area > best.area) best = b;
    }
    if (totalArea <= 0) return null;
    const refRot = best.rotation;
    let alignedArea = 0;
    let weightedDelta = 0;
    for (const b of boxes) {
      const diff = normalizeAngleDeg(b.rotation - refRot);
      if (Math.abs(diff) <= 2.5) {
        alignedArea += b.area;
        weightedDelta += diff * b.area;
      }
    }
    if (alignedArea / totalArea >= 0.85) {
      return normalizeAngleDeg(refRot + weightedDelta / alignedArea);
    }
    return null;
  }

  function projectCornersObb(boxes, angleDeg) {
    const rad = (angleDeg * Math.PI) / 180;
    const ux = Math.cos(rad);
    const uy = Math.sin(rad);
    const vx = -uy;
    const vy = ux;
    let minU = Infinity;
    let maxU = -Infinity;
    let minV = Infinity;
    let maxV = -Infinity;
    for (const b of boxes) {
      for (const p of b.corners) {
        const u = p.x * ux + p.y * uy;
        const v = p.x * vx + p.y * vy;
        if (u < minU) minU = u;
        if (u > maxU) maxU = u;
        if (v < minV) minV = v;
        if (v > maxV) maxV = v;
      }
    }
    if (!Number.isFinite(minU) || !Number.isFinite(minV)) return null;
    const w = maxU - minU;
    const h = maxV - minV;
    const cu = (minU + maxU) * 0.5;
    const cv = (minV + maxV) * 0.5;
    return {
      cx: cu * ux + cv * vx,
      cy: cu * uy + cv * vy,
      w,
      h,
      minU,
      maxU,
      minV,
      maxV,
    };
  }

  function measureClipEntry(rec, stageRect, scaleX, scaleY) {
    const el = rec.el;
    const cs = getComputedStyle(el);
    const visible = cs.visibility !== "hidden" && Number(cs.opacity) > 0.01;
    const ov = curOverrides[rec.id] || {};
    const ovSc = ov.scale !== undefined && Number(ov.scale) > 0.01 ? Number(ov.scale) : 1;
    const ovRot = ov.rotation !== undefined && Number.isFinite(Number(ov.rotation)) ? Number(ov.rotation) : 0;

    const elBox = measureNodeOrientedBox(el, stageRect, scaleX, scaleY, ovRot);
    let baseW = elBox.baseW;
    let baseH = elBox.baseH;
    if (baseW <= 0) baseW = elBox.aabbW / ovSc;
    if (baseH <= 0) baseH = elBox.aabbH / ovSc;

    let finalCx = elBox.cx;
    let finalCy = elBox.cy;
    let finalW = elBox.obW;
    let finalH = elBox.obH;
    let finalRot = elBox.rotation;
    const pivot = computeElementPivotStage(el, cs, baseW, baseH, elBox.cx, elBox.cy, scaleX, scaleY);

    if (visible && !rec.isSimpleText && el.children.length > 0 && !nodeHasOwnVisualPaint(el, cs)) {
      const childBoxes = collectVisualDescendantBoxes(el, stageRect, scaleX, scaleY);
      if (childBoxes.length > 0) {
        const consensusRot = findConsensusRotation(childBoxes);
        const hasRotatedChildren =
          consensusRot !== null && Math.abs(normalizeAngleDeg(consensusRot - elBox.rotation)) >= 1.5;
        const isCollapsedContainer = elBox.obW < 4 || elBox.obH < 4;
        let hasSignificantOverflow = false;
        if (!hasRotatedChildren && !isCollapsedContainer && ov.width === undefined && ov.height === undefined) {
          const inElFrame = projectCornersObb(childBoxes, elBox.rotation);
          if (inElFrame) {
            const rad = (elBox.rotation * Math.PI) / 180;
            const elU = elBox.cx * Math.cos(rad) + elBox.cy * Math.sin(rad);
            const elV = -elBox.cx * Math.sin(rad) + elBox.cy * Math.cos(rad);
            const overX = Math.max(
              0,
              inElFrame.maxU - (elU + elBox.obW * 0.5),
              elU - elBox.obW * 0.5 - inElFrame.minU,
            );
            const overY = Math.max(
              0,
              inElFrame.maxV - (elV + elBox.obH * 0.5),
              elV - elBox.obH * 0.5 - inElFrame.minV,
            );
            if (overX > 16 || overY > 16) {
              hasSignificantOverflow = true;
            }
          }
        }
        if (hasRotatedChildren || isCollapsedContainer || hasSignificantOverflow) {
          const targetRot = consensusRot !== null ? consensusRot : elBox.rotation;
          const obb = projectCornersObb(childBoxes, targetRot);
          if (obb && obb.w > 1 && obb.h > 1) {
            finalCx = obb.cx;
            finalCy = obb.cy;
            finalW = obb.w;
            finalH = obb.h;
            finalRot = targetRot;
          }
        }
      }
    }

    const parsedZ = Number.parseInt(cs.zIndex || "", 10);
    return {
      rect: {
        x: Math.round((finalCx - finalW * 0.5) * 10) / 10,
        y: Math.round((finalCy - finalH * 0.5) * 10) / 10,
        w: Math.round(finalW * 10) / 10,
        h: Math.round(finalH * 10) / 10,
        baseW: Math.round(baseW * 10) / 10,
        baseH: Math.round(baseH * 10) / 10,
        rotation: Math.round(normalizeAngleDeg(finalRot) * 10) / 10,
        pivotX: Math.round(pivot.x * 10) / 10,
        pivotY: Math.round(pivot.y * 10) / 10,
        active: visible,
      },
      computed: {
        fontSize: Math.round(parseFloat(cs.fontSize || "32") * 10) / 10,
        fontWeight: parseInt(cs.fontWeight || "600", 10) || 600,
        color: cs.color,
        bgColor: cs.backgroundColor,
        align: cs.textAlign === "center" || cs.textAlign === "right" ? cs.textAlign : "left",
        zIndex: Number.isFinite(parsedZ) ? parsedZ : 0,
      },
    };
  }

  function measureRects() {
    const stageRect = stage.getBoundingClientRect();
    const scaleX = stageRect.width > 0 ? (BOOT.baseWidth || 1920) / stageRect.width : 1;
    const scaleY = stageRect.height > 0 ? (BOOT.baseHeight || 1080) / stageRect.height : 1;
    const rects = {};
    const computed = {};
    for (const rec of clipRecords) {
      const m = measureClipEntry(rec, stageRect, scaleX, scaleY);
      rects[rec.id] = m.rect;
      computed[rec.id] = m.computed;
    }
    return { rects, computed };
  }

  function getOppositeEdgePoint(clipId, edge) {
    const rec = clipMap.get(String(clipId || "").trim());
    if (!rec) return null;
    const stageRect = stage.getBoundingClientRect();
    const scaleX = stageRect.width > 0 ? (BOOT.baseWidth || 1920) / stageRect.width : 1;
    const scaleY = stageRect.height > 0 ? (BOOT.baseHeight || 1080) / stageRect.height : 1;
    const m = measureClipEntry(rec, stageRect, scaleX, scaleY);
    const cx = m.rect.x + m.rect.w * 0.5;
    const cy = m.rect.y + m.rect.h * 0.5;
    const hw = m.rect.w * 0.5;
    const hh = m.rect.h * 0.5;
    const rad = ((m.rect.rotation || 0) * Math.PI) / 180;
    const cosT = Math.cos(rad);
    const sinT = Math.sin(rad);
    if (edge === "e") return { x: cx - hw * cosT, y: cy - hw * sinT };
    if (edge === "w") return { x: cx + hw * cosT, y: cy + hw * sinT };
    if (edge === "s") return { x: cx + hh * sinT, y: cy - hh * cosT };
    return { x: cx - hh * sinT, y: cy + hh * cosT };
  }

  function measureEdgeResize(clipId, opts) {
    const rec = clipMap.get(String(clipId || "").trim());
    if (!rec || !opts) return null;
    const el = rec.el;
    const prevW = el.style.width;
    const prevH = el.style.height;
    const prevTr = el.style.translate;
    const origDx = Number(opts.origDx || 0);
    const origDy = Number(opts.origDy || 0);
    try {
      if (opts.nextW !== undefined) el.style.width = `${opts.nextW}px`;
      if (opts.nextH !== undefined) el.style.height = `${opts.nextH}px`;
      el.style.translate =
        Math.abs(origDx) > 0.005 || Math.abs(origDy) > 0.005 ? `${origDx}px ${origDy}px` : "";
      const landed = getOppositeEdgePoint(clipId, opts.edge);
      if (!landed) return null;
      const nextDx = origDx + (Number(opts.anchorX) - landed.x);
      const nextDy = origDy + (Number(opts.anchorY) - landed.y);
      return {
        dx: Math.round(nextDx * 10) / 10,
        dy: Math.round(nextDy * 10) / 10,
      };
    } finally {
      el.style.width = prevW;
      el.style.height = prevH;
      el.style.translate = prevTr;
    }
  }

  function postLayout() {
    if (!BOOT.interactive || window.parent === window) return;
    const { rects, computed } = measureRects();
    window.parent.postMessage({ type: "od:layout", time: curTime, rects, computed }, parentTargetOrigin);
  }

  function describeNodeLabel(el) {
    if (!el || el === stage) return "#stage";
    if (el.id) return "#" + el.id;
    const role = el.getAttribute && el.getAttribute("data-role");
    if (role) return `[data-role="${role}"]`;
    const cls = typeof el.className === "string" ? el.className.trim().split(/\s+/).filter(Boolean)[0] : "";
    return cls ? "." + cls : (el.tagName || "el").toLowerCase();
  }

  function describeNodeSelector(el) {
    const parts = [];
    for (let node = el; node && node !== stage; node = node.parentElement) {
      const index = Array.prototype.indexOf.call(node.parentElement.children, node) + 1;
      parts.unshift(`${node.localName}:nth-child(${index})`);
    }
    return "#stage > " + parts.join(" > ");
  }

  function measureNodeStage(el, stageRect, sx, sy) {
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    let effOpacity = Number(cs.opacity);
    if (!Number.isFinite(effOpacity)) effOpacity = 1;
    let hiddenByAncestor = cs.display === "none" || cs.visibility !== "visible";

    let visL = r.left,
      visT = r.top,
      visR = r.right,
      visB = r.bottom;
    let clippedBy = null;
    let cur = el.parentElement;
    while (cur) {
      const pcs = getComputedStyle(cur);
      const pop = Number(pcs.opacity);
      if (Number.isFinite(pop)) effOpacity *= pop;
      if (pcs.display === "none") hiddenByAncestor = true;
      const ov = (pcs.overflow || "") + " " + (pcs.overflowX || "") + " " + (pcs.overflowY || "");
      const clips = cur === stage || /(?:hidden|clip|scroll|auto)/.test(ov);
      if (clips) {
        const cr = cur.getBoundingClientRect();
        const prevW = Math.max(0, visR - visL);
        const prevH = Math.max(0, visB - visT);
        const nextL = Math.max(visL, cr.left);
        const nextT = Math.max(visT, cr.top);
        const nextR = Math.min(visR, cr.right);
        const nextB = Math.min(visB, cr.bottom);
        const nextW = Math.max(0, nextR - nextL);
        const nextH = Math.max(0, nextB - nextT);
        if (nextW * nextH < prevW * prevH - 0.5 && !clippedBy) {
          clippedBy = describeNodeLabel(cur);
        }
        visL = nextL;
        visT = nextT;
        visR = nextR;
        visB = nextB;
      }
      if (cur === stage) break;
      cur = cur.parentElement;
    }

    const x = Number(((r.left - stageRect.left) * sx).toFixed(1));
    const y = Number(((r.top - stageRect.top) * sy).toFixed(1));
    const w = Number((r.width * sx).toFixed(1));
    const h = Number((r.height * sy).toFixed(1));
    const elemArea = Math.max(0, r.width * r.height);
    const visArea = Math.max(0, visR - visL) * Math.max(0, visB - visT);
    const visibleRatio = elemArea > 0.01 ? Number(clamp(visArea / elemArea, 0, 1).toFixed(3)) : 0;
    const collapsed = w < 0.5 || h < 0.5;
    const clippedOut = !collapsed && visibleRatio < 0.01;
    const active = !hiddenByAncestor && effOpacity > 0.01;
    return {
      box: { x, y, w, h, right: Number((x + w).toFixed(1)), bottom: Number((y + h).toFixed(1)) },
      visibleRatio,
      collapsed,
      clippedOut,
      clippedBy,
      active,
      position: cs.position,
      display: cs.display,
      opacity: Number(clamp(effOpacity, 0, 1).toFixed(3)),
    };
  }

  function getClipInterval(clipId) {
    const rec = clipMap.get(String(clipId || "").trim());
    if (!rec) return { found: false };
    const ov = curOverrides[rec.id] || {};
    const start = ov.start !== undefined ? Number(ov.start) : rec.baseStart;
    const explicitEnd = ov.end !== undefined ? Number(ov.end) : rec.baseEnd;
    const end =
      explicitEnd !== null && Number.isFinite(explicitEnd)
        ? Math.min(curDuration, explicitEnd)
        : curDuration;
    return {
      found: true,
      start: Number(clamp(start, 0, curDuration).toFixed(3)),
      end: Number(clamp(end, Math.min(curDuration, start + 0.05), curDuration).toFixed(3)),
    };
  }

  function getTimelineSummary() {
    const clips = [];
    for (const rec of clipRecords) {
      const ov = curOverrides[rec.id] || {};
      const baseHidden = (rec.el.getAttribute("data-hidden") || "").trim().toLowerCase() === "true";
      const hidden = ov.hidden !== undefined ? Boolean(ov.hidden) : baseHidden;
      if (hidden) continue;
      const start = ov.start !== undefined ? Number(ov.start) : rec.baseStart;
      const explicitEnd = ov.end !== undefined ? Number(ov.end) : rec.baseEnd;
      const end =
        explicitEnd !== null && Number.isFinite(explicitEnd)
          ? Math.min(curDuration, explicitEnd)
          : curDuration;
      const enterDur = Math.max(
        0.05,
        ov.enterDuration !== undefined ? Number(ov.enterDuration) : rec.baseEnterDur,
      );
      const exitDur = Math.max(
        0.05,
        ov.exitDuration !== undefined ? Number(ov.exitDuration) : rec.baseExitDur,
      );
      const baseLocked = (rec.el.getAttribute("data-locked") || "").trim().toLowerCase() === "true";
      const locked = ov.locked !== undefined ? Boolean(ov.locked) : baseLocked;
      const rawTrack = (rec.el.getAttribute("data-track") || "").trim().toLowerCase();
      const track = rawTrack || (rec.isSimpleText ? "text" : "motion");
      const rawHold = rec.el.getAttribute("data-hold");
      const hold = rec.el.hasAttribute("data-hold") && String(rawHold || "").trim().toLowerCase() !== "false";
      const item = {
        id: rec.id,
        track,
        start: Number(clamp(start, 0, curDuration).toFixed(3)),
        end: Number(clamp(end, Math.min(curDuration, start + 0.05), curDuration).toFixed(3)),
        enterDur: Number(enterDur.toFixed(3)),
        exitDur: Number(exitDur.toFixed(3)),
        locked,
      };
      if (hold) item.hold = true;
      clips.push(item);
    }
    return {
      duration: Number(curDuration.toFixed(3)),
      fps: curFps,
      baseWidth: BOOT.baseWidth || 1920,
      baseHeight: BOOT.baseHeight || 1080,
      hasCanvas: Boolean(stage.querySelector("canvas")),
      clips,
    };
  }

  function getStageTextScale(el, sx, sy) {
    if (typeof el.getScreenCTM === "function") {
      try {
        const ctm = el.getScreenCTM();
        if (ctm) {
          const ax = Math.hypot(ctm.a * sx, ctm.b * sy);
          const ay = Math.hypot(ctm.c * sx, ctm.d * sy);
          if (Number.isFinite(ax) && Number.isFinite(ay) && (ax > 0.001 || ay > 0.001)) {
            return ax > 0.001 && ay > 0.001 ? Math.min(ax, ay) : ay || ax;
          }
        }
      } catch {}
    }
    let mat = typeof DOMMatrix !== "undefined" ? new DOMMatrix() : null;
    let fallbackScale = 1;
    let cur = el;
    while (cur && cur !== stage) {
      const pcs = getComputedStyle(cur);
      let scX = 1;
      let scY = 1;
      if (pcs.scale && pcs.scale !== "none") {
        const parts = pcs.scale
          .trim()
          .split(/\s+/)
          .map(Number)
          .filter(Number.isFinite);
        if (parts.length >= 1) {
          scX = Math.abs(parts[0]);
          scY = parts.length >= 2 ? Math.abs(parts[1]) : scX;
        }
      }
      if (mat) {
        let localMat = new DOMMatrix();
        if (scX !== 1 || scY !== 1) {
          localMat = localMat.scale(scX, scY);
        }
        if (pcs.transform && pcs.transform !== "none") {
          try {
            localMat = localMat.multiply(new DOMMatrix(pcs.transform));
          } catch {}
        }
        mat = localMat.multiply(mat);
      } else {
        fallbackScale *= Math.min(scX, scY);
      }
      cur = cur.parentElement;
    }
    if (mat) {
      const ax = Math.hypot(mat.m11, mat.m12);
      const ay = Math.hypot(mat.m21, mat.m22);
      if (Number.isFinite(ax) && Number.isFinite(ay) && (ax > 0.001 || ay > 0.001)) {
        return ax > 0.001 && ay > 0.001 ? Math.min(ax, ay) : ay || ax;
      }
    }
    return fallbackScale;
  }

  function measureVisibleTypography(stageRect, sx, sy) {
    const baseW = BOOT.baseWidth || 1920;
    const baseH = BOOT.baseHeight || 1080;
    const shortSide = Math.min(baseW, baseH);
    const mx = Math.max(36, Math.round(baseW * 0.05));
    const my = Math.max(24, Math.round(baseH * 0.045));
    const skipTags = new Set(["SCRIPT", "STYLE", "DEFS", "CLIPPATH", "MASK", "TITLE", "DESC", "NOSCRIPT"]);
    const items = [];
    const els = [];
    const all = stage.querySelectorAll("*");
    for (let i = 0; i < all.length && items.length < 24; i++) {
      const el = all[i];
      const tag = (el.tagName || "").toUpperCase();
      if (skipTags.has(tag) || tag === "TSPAN") continue;
      if (el.classList && el.classList.contains("od-word-token")) continue;
      const isSvgText = tag === "TEXT" && typeof el.getScreenCTM === "function";
      let directText = "";
      if (isSvgText) {
        directText = (el.textContent || "").replace(/\s+/g, " ").trim();
      } else if (el.querySelector && el.querySelector(".od-word-token")) {
        directText = (el.textContent || "").replace(/\s+/g, " ").trim();
      } else {
        for (let c = el.firstChild; c; c = c.nextSibling) {
          if (c.nodeType === 3) {
            const part = (c.nodeValue || "").trim();
            if (part) directText += (directText ? " " : "") + part;
          }
        }
      }
      if (!directText) continue;
      const m = measureNodeStage(el, stageRect, sx, sy);
      if (!m.active || m.collapsed || m.clippedOut || m.opacity < 0.12) continue;
      const cs = getComputedStyle(el);
      const rawFs = parseFloat(cs.fontSize || "0");
      if (!Number.isFinite(rawFs) || rawFs <= 0) continue;
      const clipEl = el.closest ? el.closest("[data-clip-id]") : null;
      const cid = clipEl ? (clipEl.getAttribute("data-clip-id") || "").trim() : "";
      if (clipEl) {
        const ov = curOverrides[cid] || {};
        const locked =
          ov.locked !== undefined
            ? Boolean(ov.locked)
            : (clipEl.getAttribute("data-locked") || "").trim().toLowerCase() === "true";
        if (locked) continue;
      }
      const effScale = getStageTextScale(el, sx, sy);
      const stageFontPx = Number((rawFs * effScale).toFixed(1));
      const fontPxAt360 = Number((stageFontPx * (360 / Math.max(1, baseW))).toFixed(2));
      const shortSidePct = Number(((stageFontPx / Math.max(1, shortSide)) * 100).toFixed(2));
      const overflowing =
        !isSvgText &&
        cs.display !== "inline" &&
        ((el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 2) ||
          (el.clientHeight > 0 && el.scrollHeight > el.clientHeight + 2));
      const safeZoneBleed =
        m.box.x < mx - 1 ||
        m.box.right > baseW - mx + 1 ||
        m.box.y < my - 1 ||
        m.box.bottom > baseH - my + 1;
      items.push({
        clipId: cid || null,
        label: describeNodeLabel(el),
        selector: describeNodeSelector(el),
        text: directText.slice(0, 48),
        stageFontPx,
        fontPxAt360,
        shortSidePct,
        overflowing,
        safeZoneBleed,
        opacity: m.opacity,
        box: m.box,
      });
      els.push(el);
    }
    const overlaps = [];
    for (let i = 0; i < items.length && overlaps.length < 8; i++) {
      const a = items[i];
      const ba = a.box;
      for (let j = i + 1; j < items.length && overlaps.length < 8; j++) {
        if (els[i].contains(els[j]) || els[j].contains(els[i])) continue;
        const b = items[j];
        const bb = b.box;
        const ix = Math.max(0, Math.min(ba.right, bb.right) - Math.max(ba.x, bb.x));
        const iy = Math.max(0, Math.min(ba.bottom, bb.bottom) - Math.max(ba.y, bb.y));
        if (ix < 4 || iy < 4) continue;
        const inter = ix * iy;
        const minArea = Math.min(ba.w * ba.h, bb.w * bb.h);
        if (minArea > 1 && inter / minArea >= 0.12) {
          overlaps.push({
            aKey: (a.clipId || a.label) + ":" + a.text.slice(0, 18),
            bKey: (b.clipId || b.label) + ":" + b.text.slice(0, 18),
            aClipId: a.clipId || a.label,
            bClipId: b.clipId || b.label,
            overlapRatio: Number((inter / minArea).toFixed(2)),
          });
        }
      }
    }
    return { items, overlaps };
  }

  async function inspectFrame(t, opts = {}) {
    await seekAndReady(t, { singleRaf: Boolean(opts.singleRaf), waitForPaint: opts.waitForPaint });
    const sampleT = clamp(t, 0, curDuration);
    const stageRect = stage.getBoundingClientRect();
    const sx = stageRect.width > 0 ? (BOOT.baseWidth || 1920) / stageRect.width : 1;
    const sy = stageRect.height > 0 ? (BOOT.baseHeight || 1080) / stageRect.height : 1;
    const clipId = typeof opts.clipId === "string" && opts.clipId.trim() ? opts.clipId.trim() : null;
    const rawTargets = Array.isArray(opts.targets) ? opts.targets.slice(0, 8) : [];
    const runtimeErrors = [];
    if (scriptCompileError) runtimeErrors.push("compile: " + scriptCompileError);
    for (const err of lastSeekErrors) runtimeErrors.push(err);

    const out = {
      time: Number(sampleT.toFixed(3)),
      frame: Math.round(sampleT * curFps),
      runtimeErrors,
      mediaWarnings: [...lastMediaWarnings],
    };

    if (clipId) {
      const rec = clipMap.get(clipId);
      if (!rec) {
        out.clip = { id: clipId, status: "missing" };
        out.targets = [];
      } else {
        const interval = getClipInterval(clipId);
        const rootM = measureNodeStage(rec.el, stageRect, sx, sy);
        const rootStatus = !rootM.active
          ? "inactive"
          : rootM.collapsed
            ? "collapsed"
            : rootM.clippedOut
              ? "clipped_out"
              : "ok";
        out.clip = {
          id: clipId,
          status: rootStatus,
          localT: Number((sampleT - interval.start).toFixed(3)),
          ...rootM,
        };

        const selectors =
          rawTargets.length > 0
            ? rawTargets
            : Array.from(
                rec.el.querySelectorAll("[data-role], svg, img, video, canvas, span[class], div[class]"),
              )
                .map((n) => describeNodeLabel(n))
                .filter((sel, i, arr) => sel && sel !== "#stage" && arr.indexOf(sel) === i)
                .slice(0, 6);

        const targetResults = [];
        for (const sel of selectors) {
          const s = String(sel || "").trim();
          if (!s) continue;
          let matches = [];
          try {
            matches = Array.from(rec.el.querySelectorAll(s));
          } catch {
            targetResults.push({ selector: s, matchCount: 0, status: "invalid_selector" });
            continue;
          }
          if (matches.length === 0) {
            targetResults.push({ selector: s, matchCount: 0, status: "missing" });
            continue;
          }
          const m = measureNodeStage(matches[0], stageRect, sx, sy);
          const st = m.collapsed
            ? "collapsed"
            : m.clippedOut
              ? "clipped_out"
              : !m.active
                ? "hidden"
                : matches.length > 1
                  ? "ambiguous"
                  : "ok";
          targetResults.push({
            selector: s,
            matchCount: matches.length,
            status: st,
            ...m,
          });
        }
        out.targets = targetResults;
      }
    } else {
      out.activeClips = clipRecords
        .map((rec) => {
          const m = measureNodeStage(rec.el, stageRect, sx, sy);
          const st = !m.active
            ? "inactive"
            : m.collapsed
              ? "collapsed"
              : m.clippedOut
                ? "clipped_out"
                : "ok";
          return {
            id: rec.id,
            status: st,
            box: m.box,
            visibleRatio: m.visibleRatio,
            opacity: m.opacity,
            clippedOut: m.clippedOut,
            collapsed: m.collapsed,
          };
        })
        .filter((item) => item.status !== "inactive");
    }

    if (opts.measureTypography) {
      const typo = measureVisibleTypography(stageRect, sx, sy);
      out.typography = typo.items;
      out.textOverlaps = typo.overlaps;
    }

    return out;
  }

  function applyTransientPatch(patches) {
    if (!Array.isArray(patches) || patches.length === 0) return;
    const stageRect = stage.getBoundingClientRect();
    const scaleX = stageRect.width > 0 ? (BOOT.baseWidth || 1920) / stageRect.width : 1;
    const scaleY = stageRect.height > 0 ? (BOOT.baseHeight || 1080) / stageRect.height : 1;
    const partialRects = {};
    const partialComputed = {};
    for (const item of patches) {
      if (!item || !item.id) continue;
      const rec = clipMap.get(item.id);
      if (!rec) continue;
      curOverrides = {
        ...curOverrides,
        [item.id]: { ...(curOverrides[item.id] || {}), ...(item.patch || {}) },
      };
      applyClipFrame(rec, curTime);
      const m = measureClipEntry(rec, stageRect, scaleX, scaleY);
      partialRects[rec.id] = m.rect;
      partialComputed[rec.id] = m.computed;
    }
    if (BOOT.interactive && window.parent && window.parent !== window) {
      window.parent.postMessage(
        {
          type: "od:layout-partial",
          time: curTime,
          rects: partialRects,
          computed: partialComputed,
        },
        parentTargetOrigin,
      );
    }
  }

  function restoreEditHidden() {
    if (editHiddenEl) {
      try {
        editHiddenEl.style.visibility = editHiddenPrevVisibility;
      } catch {
      }
      editHiddenEl = null;
      editHiddenPrevVisibility = "";
    }
  }

  function hideClipForEdit(clipId, childPath) {
    restoreEditHidden();
    const rec = clipMap.get(String(clipId || ""));
    if (!rec || !rec.el) return;
    let target = rec.el;
    if (Array.isArray(childPath)) {
      for (const idx of childPath) {
        if (!target || !target.children || idx < 0 || idx >= target.children.length) {
          target = null;
          break;
        }
        target = target.children[idx];
      }
    }
    if (target && target.style) {
      editHiddenEl = target;
      editHiddenPrevVisibility = target.style.visibility || "";
      target.style.visibility = "hidden";
    }
  }

  function applyIframeBlobs(blobs) {
    if (!blobs || typeof blobs !== "object") return;
    let added = false;
    for (const [tokenUrl, blob] of Object.entries(blobs)) {
      if (!tokenUrl || iframeBlobUrls.has(tokenUrl)) continue;
      if (typeof Blob !== "undefined" && blob instanceof Blob) {
        try {
          iframeBlobUrls.set(tokenUrl, URL.createObjectURL(blob));
          added = true;
        } catch {}
      }
    }
    if (!added) return;
    stage.querySelectorAll("[src]").forEach((el) => {
      const raw = el.getAttribute("src") || "";
      const mapped = iframeBlobUrls.get(raw);
      if (mapped) {
        if (el.tagName === "VIDEO") {
          listenMediaOnce(el, "loadeddata");
        } else if (el.tagName === "IMG") {
          listenMediaOnce(el, "load");
        }
        el.setAttribute("src", mapped);
        if (el.tagName === "VIDEO" && typeof el.load === "function") {
          el.load();
        }
      }
    });
    const userStyleEl = document.getElementById("od-user-css");
    if (userStyleEl && userStyleEl.textContent && userStyleEl.textContent.includes("#od-blob=")) {
      let cssText = userStyleEl.textContent;
      for (const [tokenUrl, objUrl] of iframeBlobUrls.entries()) {
        if (cssText.includes(tokenUrl)) {
          cssText = cssText.split(tokenUrl).join(objUrl);
        }
      }
      userStyleEl.textContent = cssText;
    }
    bindMediaElements();
    seek(curTime, curPlaying);
    if (BOOT.interactive) postLayout();
  }

  window.addEventListener("message", (ev) => {
    if (ev.source !== window.parent) return;
    const msg = ev.data;
    if (!msg || typeof msg !== "object") return;
    if (msg.type === "od:blobs") {
      applyIframeBlobs(msg.blobs);
    } else if (msg.type === "od:seek") {
      if (typeof msg.duration === "number" && msg.duration > 0) curDuration = msg.duration;
      seek(Number(msg.t || 0), Boolean(msg.playing));
      if (!msg.playing || msg.measure) postLayout();
    } else if (msg.type === "od:overrides") {
      curOverrides = msg.overrides || {};
      seek(curTime, curPlaying);
      postLayout();
    } else if (msg.type === "od:patch-clip") {
      applyTransientPatch(msg.patches);
    } else if (msg.type === "od:theme") {
      applyTheme(msg.theme || {});
      seek(curTime, curPlaying);
      postLayout();
    } else if (msg.type === "od:measure") {
      postLayout();
    } else if (msg.type === "od:edit-hide") {
      hideClipForEdit(msg.clipId, msg.childPath);
    } else if (msg.type === "od:edit-show") {
      restoreEditHidden();
    }
  });

  window.__OD_MOTION__ = {
    seek,
    seekAndReady,
    applyTheme,
    measureRects,
    getClipInterval,
    getTimelineSummary,
    inspectFrame,
    getOppositeEdgePoint,
    measureEdgeResize,
    applyTransientPatch,
    setOverrides: (ov) => {
      curOverrides = ov || {};
      seek(curTime, curPlaying);
    },
  };

  applyTheme(curTheme);
  seek(curTime, false);
  if (BOOT.interactive) {
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready
        .then(() => {
          fitStage();
          postLayout();
        })
        .catch(() => postLayout());
    } else {
      setTimeout(postLayout, 30);
    }
  }
})();
