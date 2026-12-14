import type { MessageKey } from "../../i18n/types.ts";
import type { CanvasResource } from "../providers/model.ts";
import {
  copyMotionWebDoc,
  createEmptyMotionWebDoc,
  type MotionWebDoc,
} from "./motionWebDoc.ts";

export interface MotionInputData {
  id: string;
  resource: CanvasResource;
}

export interface MotionPersistedChatTool {
  id: string;
  name: string;
  status: "complete" | "failed";
  summary?: string;
  result?: string;
}

export interface MotionPersistedChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  contextLabel?: string;
  styleLabel?: string;
  referenceName?: string;
  tools?: MotionPersistedChatTool[];
  modelName?: string;
  sceneUpdated?: boolean;
  status: "complete" | "error" | "aborted";
}

export interface MotionData {
  width: number;
  height: number;
  fps: number;
  duration: number;
  presetId?: string;
  web?: MotionWebDoc;
  inputs?: MotionInputData[];
  audioVolume?: number;
  videoAudioVolume?: number;
  chatHistory?: MotionPersistedChatMessage[];
}

export interface MotionPresetMeta {
  id: string;
  nameKey: MessageKey;
  descKey: MessageKey;
  build: () => MotionData;
}

function buildAnnualShowcaseWebDoc(): MotionWebDoc {
  return {
    version: 1,
    baseWidth: 1920,
    baseHeight: 1080,
    theme: {
      background: "#090E1A",
      backgroundGradientTo: "#131D35",
      accentColor: "#E0B354",
      textColor: "#F4F7FC",
      surfaceColor: "#141F38",
      borderColor: "#28395E",
    },
    html: `<div class="bg-orb bg-orb-a" data-clip-id="bg-orb-a" data-track="motion" data-name="Ambient Glow A" data-start="0" data-enter="fade" data-enter-dur="1.0" data-loop="breathe" data-locked="true"></div>
<div class="bg-grid" data-clip-id="bg-grid" data-track="motion" data-name="Editorial Hairline Grid" data-start="0" data-enter="fade" data-enter-dur="0.8" data-locked="true"></div>

<div class="b1-eyebrow" data-clip-id="b1-eyebrow" data-track="text" data-editable="text" data-name="Opening Eyebrow" data-start="0.15" data-end="3.85" data-enter="fade" data-enter-dur="0.55" data-exit="fade" data-exit-dur="0.4">ANNUAL REPORT · SHOWCASE</div>
<h1 class="b1-year" data-clip-id="b1-year" data-track="text" data-editable="text" data-name="Hero Year Display" data-start="0.20" data-end="3.85" data-enter="wipe-up" data-enter-dur="0.80" data-exit="wipe" data-exit-dur="0.45">2026</h1>
<div class="b1-rule" data-clip-id="b1-rule" data-track="motion" data-name="Gold Accent Rule" data-start="0.45" data-end="3.85" data-enter="wipe-left" data-enter-dur="0.65" data-exit="fade" data-exit-dur="0.4"></div>
<p class="b1-sub" data-clip-id="b1-sub" data-track="text" data-editable="text" data-name="Opening Subtitle" data-start="0.55" data-end="3.85" data-enter="blur-in" data-enter-dur="0.70" data-exit="fade" data-exit-dur="0.4">Design, code-grade motion, and timeline direction in one unified studio</p>

<div class="b2-head" data-clip-id="b2-head" data-track="text" data-editable="text" data-name="Metrics Headline" data-start="4.10" data-end="7.85" data-enter="slide-up" data-enter-dur="0.65" data-exit="slide-up" data-exit-dur="0.4">Q4 Creative Velocity Reached 8.5× Full-Year Acceleration</div>
<div class="b2-glass-chart" data-clip-id="b2-chart" data-track="motion" data-name="Glass Growth Chart" data-start="4.25" data-end="7.85" data-enter="flip-3d" data-enter-dur="0.75" data-exit="fade" data-exit-dur="0.4">
  <div class="card-head">
    <span class="card-kicker">QUARTERLY OUTPUT</span>
    <span class="card-badge">+96% QoQ</span>
  </div>
  <svg class="trend-svg" viewBox="0 0 820 340" fill="none">
    <defs>
      <linearGradient id="areaGrad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="var(--accent)" stop-opacity="0.38" />
        <stop offset="100%" stop-color="var(--accent)" stop-opacity="0.0" />
      </linearGradient>
    </defs>
    <line x1="20" y1="280" x2="800" y2="280" stroke="rgba(255,255,255,0.12)" stroke-width="1" />
    <line x1="20" y1="190" x2="800" y2="190" stroke="rgba(255,255,255,0.07)" stroke-width="1" stroke-dasharray="4 6" />
    <line x1="20" y1="100" x2="800" y2="100" stroke="rgba(255,255,255,0.07)" stroke-width="1" stroke-dasharray="4 6" />
    <path class="trend-area" d="M 40 260 C 170 250, 220 218, 300 198 C 410 170, 480 128, 560 96 C 650 60, 720 42, 780 32 L 780 280 L 40 280 Z" fill="url(#areaGrad)" />
    <path id="js-trend-line" d="M 40 260 C 170 250, 220 218, 300 198 C 410 170, 480 128, 560 96 C 650 60, 720 42, 780 32" stroke="var(--accent)" stroke-width="4.5" stroke-linecap="round" />
    <circle id="js-trend-dot" cx="780" cy="32" r="8" fill="var(--accent)" />
    <text x="40" y="318" fill="rgba(244,247,252,0.58)" font-size="18" font-family="ui-monospace, Menlo, monospace">Q1</text>
    <text x="290" y="318" fill="rgba(244,247,252,0.58)" font-size="18" font-family="ui-monospace, Menlo, monospace">Q2</text>
    <text x="545" y="318" fill="rgba(244,247,252,0.58)" font-size="18" font-family="ui-monospace, Menlo, monospace">Q3</text>
    <text x="760" y="318" fill="var(--accent)" font-size="18" font-weight="700" font-family="ui-monospace, Menlo, monospace">Q4</text>
  </svg>
</div>
<div class="b2-kpi-card" data-clip-id="b2-kpi" data-track="motion" data-name="Hero KPI Glass Card" data-start="4.40" data-end="7.85" data-enter="slide-left" data-enter-dur="0.7" data-exit="fade" data-exit-dur="0.4">
  <span class="card-kicker">TOTAL DELIVERED</span>
  <div class="kpi-num" id="js-kpi-val">114.2K</div>
  <p class="kpi-desc">Unified canvas scenes edited directly by creators and AI directors together.</p>
</div>

<h2 class="b3-closing" data-clip-id="b3-closing" data-track="text" data-editable="text" data-name="Closing Statement" data-start="8.15" data-enter="word-pop" data-enter-dur="0.95">Craft Motion at Web Scale.</h2>
<div class="b3-pill" data-clip-id="b3-pill" data-track="text" data-editable="text" data-name="Brand Sign-off" data-start="8.65" data-enter="fade" data-enter-dur="0.6">OPENDIRECTOR STUDIO · 2026</div>`,
    css: `.bg-orb {
  position: absolute;
  width: 980px;
  height: 980px;
  border-radius: 50%;
  filter: blur(110px);
  pointer-events: none;
  z-index: 1;
}
.bg-orb-a {
  right: -180px;
  top: -220px;
  background: radial-gradient(circle, color-mix(in srgb, var(--accent) 26%, transparent), transparent 70%);
}
.bg-grid {
  position: absolute;
  inset: 44px 72px;
  border: 1px solid rgba(255,255,255,0.08);
  border-radius: 20px;
  background-image:
    linear-gradient(to right, rgba(255,255,255,0.03) 1px, transparent 1px),
    linear-gradient(to bottom, rgba(255,255,255,0.03) 1px, transparent 1px);
  background-size: 96px 96px;
  z-index: 2;
  pointer-events: none;
}
.b1-eyebrow {
  position: absolute;
  left: 160px;
  right: 160px;
  top: 290px;
  text-align: center;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 20px;
  letter-spacing: 0.36em;
  color: var(--accent);
  z-index: 20;
}
.b1-year {
  position: absolute;
  left: 140px;
  right: 140px;
  top: 345px;
  margin: 0;
  text-align: center;
  font-size: 220px;
  font-weight: 800;
  letter-spacing: -0.04em;
  line-height: 1;
  color: var(--ink);
  text-shadow: 0 24px 64px rgba(0, 0, 0, 0.45);
  z-index: 21;
}
.b1-rule {
  position: absolute;
  left: 840px;
  top: 600px;
  width: 240px;
  height: 3px;
  border-radius: 999px;
  background: linear-gradient(90deg, transparent, var(--accent), transparent);
  z-index: 20;
}
.b1-sub {
  position: absolute;
  left: 260px;
  right: 260px;
  top: 636px;
  margin: 0;
  text-align: center;
  font-size: 32px;
  font-weight: 400;
  line-height: 1.45;
  color: color-mix(in srgb, var(--ink) 74%, transparent);
  z-index: 21;
}
.b2-head {
  position: absolute;
  left: 120px;
  top: 112px;
  width: 1420px;
  font-size: 58px;
  font-weight: 700;
  line-height: 1.18;
  letter-spacing: -0.02em;
  color: var(--ink);
  z-index: 22;
}
.b2-glass-chart {
  position: absolute;
  left: 120px;
  top: 290px;
  width: 980px;
  height: 580px;
  padding: 40px 44px;
  border-radius: 26px;
  background: linear-gradient(155deg, rgba(255,255,255,0.085), rgba(255,255,255,0.025));
  border: 1px solid rgba(255,255,255,0.14);
  backdrop-filter: blur(22px);
  box-shadow: 0 28px 72px rgba(0,0,0,0.42), inset 0 1px 0 rgba(255,255,255,0.16);
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  z-index: 15;
}
.b2-kpi-card {
  position: absolute;
  left: 1140px;
  top: 290px;
  width: 660px;
  height: 580px;
  padding: 48px 46px;
  border-radius: 26px;
  background: linear-gradient(160deg, color-mix(in srgb, var(--accent) 14%, rgba(255,255,255,0.05)), rgba(255,255,255,0.02));
  border: 1px solid color-mix(in srgb, var(--accent) 34%, rgba(255,255,255,0.1));
  backdrop-filter: blur(24px);
  box-shadow: 0 28px 72px rgba(0,0,0,0.4), inset 0 1px 0 rgba(255,255,255,0.14);
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  z-index: 15;
}
.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.card-kicker {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 17px;
  letter-spacing: 0.18em;
  color: color-mix(in srgb, var(--ink) 60%, transparent);
}
.card-badge {
  padding: 8px 16px;
  border-radius: 999px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 18px;
  font-weight: 700;
  background: color-mix(in srgb, var(--accent) 20%, transparent);
  border: 1px solid color-mix(in srgb, var(--accent) 46%, transparent);
  color: var(--accent);
}
.trend-svg {
  width: 100%;
  height: 410px;
  overflow: visible;
}
.kpi-num {
  font-size: 136px;
  font-weight: 800;
  letter-spacing: -0.04em;
  line-height: 1;
  color: var(--accent);
  font-variant-numeric: tabular-nums;
}
.kpi-desc {
  margin: 0;
  font-size: 27px;
  line-height: 1.5;
  color: color-mix(in srgb, var(--ink) 78%, transparent);
}
.b3-closing {
  position: absolute;
  left: 140px;
  right: 140px;
  top: 410px;
  margin: 0;
  text-align: center;
  font-size: 108px;
  font-weight: 800;
  letter-spacing: -0.03em;
  line-height: 1.12;
  color: var(--ink);
  z-index: 24;
}
.b3-pill {
  position: absolute;
  left: 50%;
  top: 604px;
  transform: translateX(-50%);
  padding: 12px 28px;
  border-radius: 999px;
  border: 1px solid color-mix(in srgb, var(--accent) 45%, transparent);
  background: color-mix(in srgb, var(--accent) 12%, rgba(255,255,255,0.03));
  backdrop-filter: blur(12px);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 20px;
  letter-spacing: 0.24em;
  color: var(--accent);
  z-index: 24;
}`,
    script: `const path = ctx.root.querySelector("#js-trend-line");
if (path && typeof path.getTotalLength === "function") {
  const len = path.getTotalLength();
  const u = ctx.easeOut(ctx.clamp((ctx.t - 4.45) / 1.35, 0, 1));
  path.style.strokeDasharray = String(len);
  path.style.strokeDashoffset = String(len * (1 - u));
  const dot = ctx.root.querySelector("#js-trend-dot");
  if (dot) {
    dot.style.opacity = String(ctx.clamp((u - 0.85) * 6.5, 0, 1));
  }
}
ctx.setCounter("#js-kpi-val", 0, 114.2, 4.45, 1.4, (v) => v.toFixed(1) + "K");`,
    overrides: {},
  };
}

function buildEditorialBriefingWebDoc(): MotionWebDoc {
  return {
    version: 1,
    baseWidth: 1920,
    baseHeight: 1080,
    theme: {
      background: "#FAF9F5",
      backgroundGradientTo: "#F3F0E7",
      accentColor: "#D97757",
      textColor: "#141413",
      surfaceColor: "#FFFFFF",
      borderColor: "#E4DEC9",
    },
    html: `<div class="ed-frame" data-clip-id="ed-frame" data-track="motion" data-name="Editorial Margin Frame" data-start="0" data-enter="fade" data-enter-dur="0.6" data-locked="true"></div>
<div class="ed-kicker" data-clip-id="ed-kicker" data-track="text" data-editable="text" data-name="Section Label" data-start="0.1" data-enter="fade" data-enter-dur="0.45">EXECUTIVE BRIEFING · 01</div>
<h1 class="ed-title" data-clip-id="ed-title" data-track="text" data-editable="text" data-name="Main Headline" data-start="0.2" data-enter="wipe-up" data-enter-dur="0.75">When Typography Meets Web-Grade Motion.</h1>
<p class="ed-lead" data-clip-id="ed-lead" data-track="text" data-editable="text" data-name="Lead Copy" data-start="0.45" data-enter="slide-up" data-enter-dur="0.65">Full Flexbox layout, crisp CJK line wrapping, glass depth, and instant click-to-edit control in one deterministic stage.</p>
<div class="ed-divider" data-clip-id="ed-divider" data-track="motion" data-name="Hairline Divider" data-start="0.55" data-enter="wipe-left" data-enter-dur="0.65"></div>
<div class="ed-cols" data-clip-id="ed-cols" data-track="motion" data-name="Three Metric Columns" data-start="0.75" data-enter="slide-up" data-enter-dur="0.7">
  <div class="ed-col">
    <span class="ed-metric" id="js-ed-m1">60 FPS</span>
    <strong>Live DOM Preview</strong>
    <p>Zero compilation wait when scrubbing or editing text directly on stage.</p>
  </div>
  <div class="ed-col">
    <span class="ed-metric" id="js-ed-m2">4 TRACKS</span>
    <strong>Focused Timeline</strong>
    <p>Text, Motion, Video, and Audio tracks appear only when populated.</p>
  </div>
  <div class="ed-col">
    <span class="ed-metric" id="js-ed-m3">100%</span>
    <strong>Pixel-True Export</strong>
    <p>Frame-accurate Chromium + FFmpeg encoding preserves every blur and shadow.</p>
  </div>
</div>`,
    css: `.ed-frame {
  position: absolute;
  inset: 44px 72px;
  border: 1px solid var(--border);
  pointer-events: none;
  z-index: 1;
}
.ed-kicker {
  position: absolute;
  left: 120px;
  top: 96px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 18px;
  letter-spacing: 0.22em;
  color: var(--accent);
  z-index: 10;
}
.ed-title {
  position: absolute;
  left: 120px;
  top: 152px;
  width: 1460px;
  margin: 0;
  font-family: "Songti SC", "Noto Serif CJK SC", Georgia, serif;
  font-size: 92px;
  font-weight: 600;
  line-height: 1.12;
  letter-spacing: -0.02em;
  color: var(--ink);
  z-index: 10;
}
.ed-lead {
  position: absolute;
  left: 120px;
  top: 392px;
  width: 1120px;
  margin: 0;
  font-size: 30px;
  line-height: 1.55;
  color: color-mix(in srgb, var(--ink) 70%, transparent);
  z-index: 10;
}
.ed-divider {
  position: absolute;
  left: 120px;
  right: 120px;
  top: 536px;
  height: 2px;
  background: linear-gradient(90deg, var(--accent) 0%, var(--border) 42%, var(--border) 100%);
  z-index: 8;
}
.ed-cols {
  position: absolute;
  left: 120px;
  right: 120px;
  top: 590px;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 56px;
  z-index: 10;
}
.ed-col {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding-right: 24px;
  border-right: 1px solid var(--border);
}
.ed-col:last-child { border-right: none; }
.ed-metric {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 46px;
  font-weight: 700;
  color: var(--accent);
  letter-spacing: -0.02em;
}
.ed-col strong {
  font-size: 30px;
  font-weight: 700;
  color: var(--ink);
}
.ed-col p {
  margin: 0;
  font-size: 22px;
  line-height: 1.5;
  color: color-mix(in srgb, var(--ink) 66%, transparent);
}`,
    script: "",
    overrides: {},
  };
}

function buildPromoVideoWebDoc(): MotionWebDoc {
  return {
    version: 1,
    baseWidth: 1920,
    baseHeight: 1080,
    theme: {
      background: "#0A0E17",
      backgroundGradientTo: "#111827",
      accentColor: "#38BDF8",
      textColor: "#F8FAFC",
      surfaceColor: "#0F172A",
      borderColor: "#334155",
    },
    html: `<div class="promo-video-wrap" data-clip-id="promo-video" data-track="video" data-media-kind="video" data-media-index="0" data-fit="cover" data-name="Hero Video Footage" data-start="0" data-enter="fade" data-enter-dur="0.45">
  <video data-media-index="0" muted playsinline preload="auto"></video>
</div>
<div class="promo-scrim" data-clip-id="promo-scrim" data-track="motion" data-name="Cinema Gradient Scrim" data-start="0" data-enter="fade" data-enter-dur="0.5" data-locked="true"></div>
<div class="promo-tag" data-clip-id="promo-tag" data-track="text" data-editable="text" data-name="Top Brand Tag" data-start="0.2" data-end="3.8" data-enter="fade" data-enter-dur="0.45" data-exit="fade" data-exit-dur="0.35">OPENDIRECTOR · FILM PACKAGING</div>
<div class="promo-lower" data-clip-id="promo-lower-bar" data-track="motion" data-name="Frosted Accent Bar" data-start="0.3" data-enter="wipe-left" data-enter-dur="0.6"></div>
<h1 class="promo-title" data-clip-id="promo-title" data-track="text" data-editable="text" data-name="Promo Headline" data-start="0.35" data-enter="wipe-up" data-enter-dur="0.7">Live Footage, Elevated by Web Motion.</h1>
<p class="promo-sub" data-clip-id="promo-sub" data-track="text" data-editable="text" data-name="Promo Caption" data-start="0.6" data-enter="blur-in" data-enter-dur="0.65">Connect any canvas video node on the left — frame-accurate playback and audio mix automatically.</p>`,
    css: `.promo-video-wrap {
  position: absolute;
  inset: 0;
  overflow: hidden;
  z-index: 1;
}
.promo-scrim {
  position: absolute;
  inset: 0;
  background: linear-gradient(180deg, rgba(6,10,18,0.22) 0%, rgba(6,10,18,0.06) 44%, rgba(6,10,18,0.86) 100%);
  pointer-events: none;
  z-index: 5;
}
.promo-tag {
  position: absolute;
  left: 96px;
  top: 68px;
  padding: 10px 20px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.56);
  border: 1px solid rgba(255, 255, 255, 0.16);
  backdrop-filter: blur(16px);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 18px;
  letter-spacing: 0.2em;
  color: var(--accent);
  z-index: 20;
}
.promo-lower {
  position: absolute;
  left: 96px;
  top: 740px;
  width: 7px;
  height: 196px;
  border-radius: 999px;
  background: linear-gradient(180deg, var(--accent), color-mix(in srgb, var(--accent) 25%, transparent));
  box-shadow: 0 0 24px color-mix(in srgb, var(--accent) 55%, transparent);
  z-index: 20;
}
.promo-title {
  position: absolute;
  left: 132px;
  top: 734px;
  width: 1480px;
  margin: 0;
  font-size: 74px;
  font-weight: 800;
  letter-spacing: -0.025em;
  line-height: 1.12;
  color: var(--ink);
  text-shadow: 0 12px 36px rgba(0, 0, 0, 0.52);
  z-index: 21;
}
.promo-sub {
  position: absolute;
  left: 132px;
  top: 842px;
  width: 1220px;
  margin: 0;
  font-size: 28px;
  line-height: 1.45;
  color: color-mix(in srgb, var(--ink) 80%, transparent);
  z-index: 21;
}`,
    script: "",
    overrides: {},
  };
}

export const MOTION_PRESETS: readonly MotionPresetMeta[] = [
  {
    id: "annual-showcase",
    nameKey: "motion.preset.showcase.name",
    descKey: "motion.preset.showcase.desc",
    build: () => ({
      width: 1920,
      height: 1080,
      fps: 30,
      duration: 12,
      presetId: "annual-showcase",
      web: buildAnnualShowcaseWebDoc(),
    }),
  },
  {
    id: "editorial-briefing",
    nameKey: "motion.preset.card.name",
    descKey: "motion.preset.card.desc",
    build: () => ({
      width: 1920,
      height: 1080,
      fps: 30,
      duration: 8,
      presetId: "editorial-briefing",
      web: buildEditorialBriefingWebDoc(),
    }),
  },
  {
    id: "promo-video-packaging",
    nameKey: "motion.preset.ref.name",
    descKey: "motion.preset.ref.desc",
    build: () => ({
      width: 1920,
      height: 1080,
      fps: 30,
      duration: 8,
      presetId: "promo-video-packaging",
      web: buildPromoVideoWebDoc(),
    }),
  },
];

export function defaultMotionData(): MotionData {
  return {
    width: 1920,
    height: 1080,
    fps: 30,
    duration: 8,
    web: createEmptyMotionWebDoc(1920, 1080),
  };
}

function clampText(value: unknown, maxLen: number): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  if (!trimmed) return undefined;
  return trimmed.length > maxLen ? `${trimmed.slice(0, maxLen - 1)}…` : trimmed;
}

export function sanitizeMotionChatHistory(
  messages: ReadonlyArray<{
    id: string;
    role: "user" | "assistant";
    text: string;
    contextLabel?: string | null;
    styleLabel?: string | null;
    referenceName?: string | null;
    tools?: ReadonlyArray<{
      id: string;
      name: string;
      status: string;
      summary?: string | null;
      result?: string | null;
    }>;
    modelName?: string | null;
    sceneUpdated?: boolean | null;
    status?: string;
  }> | null | undefined,
): MotionPersistedChatMessage[] {
  if (!Array.isArray(messages) || messages.length === 0) return [];
  const out: MotionPersistedChatMessage[] = [];
  for (const raw of messages.slice(-80)) {
    if (!raw || (raw.role !== "user" && raw.role !== "assistant")) continue;
    const id = clampText(raw.id, 120);
    if (!id) continue;
    const textRaw = typeof raw.text === "string" ? raw.text : "";
    const text = textRaw.length > 15500 ? `${textRaw.slice(0, 15499)}…` : textRaw;
    const tools: MotionPersistedChatTool[] = [];
    if (Array.isArray(raw.tools)) {
      for (const tool of raw.tools.slice(0, 24)) {
        if (!tool) continue;
        const tid = clampText(tool.id, 120);
        const tname = clampText(tool.name, 80);
        if (!tid || !tname) continue;
        const summary = clampText(tool.summary, 300);
        const result = clampText(tool.result, 3800);
        tools.push({
          id: tid,
          name: tname,
          status: tool.status === "complete" ? "complete" : "failed",
          ...(summary ? { summary } : {}),
          ...(result ? { result } : {}),
        });
      }
    }
    const rawStatus = raw.status;
    let status: "complete" | "error" | "aborted" = "complete";
    if (rawStatus === "error") status = "error";
    else if (rawStatus === "aborted") status = "aborted";
    else if (rawStatus === "streaming") {
      status = text.trim() || raw.sceneUpdated || tools.length > 0 ? "complete" : "aborted";
    }
    const contextLabel = clampText(raw.contextLabel, 200);
    const styleLabel = clampText(raw.styleLabel, 120);
    const referenceName = clampText(raw.referenceName, 120);
    const modelName = clampText(raw.modelName, 120);
    out.push({
      id,
      role: raw.role,
      text,
      ...(contextLabel ? { contextLabel } : {}),
      ...(styleLabel ? { styleLabel } : {}),
      ...(referenceName ? { referenceName } : {}),
      ...(tools.length > 0 ? { tools } : {}),
      ...(modelName ? { modelName } : {}),
      ...(raw.sceneUpdated ? { sceneUpdated: true } : {}),
      status,
    });
  }
  return out;
}

export function copyMotion(motion: MotionData): MotionData {
  const inputs = motion.inputs?.map((entry) => ({
    id: entry.id,
    resource: { ...entry.resource },
  }));
  const chatHistory = sanitizeMotionChatHistory(motion.chatHistory);
  return {
    width: motion.width,
    height: motion.height,
    fps: motion.fps,
    duration: motion.duration,
    ...(motion.presetId ? { presetId: motion.presetId } : {}),
    ...(motion.web ? { web: copyMotionWebDoc(motion.web) } : {}),
    ...(inputs?.length ? { inputs } : {}),
    ...(motion.audioVolume !== undefined ? { audioVolume: motion.audioVolume } : {}),
    ...(motion.videoAudioVolume !== undefined
      ? { videoAudioVolume: motion.videoAudioVolume }
      : {}),
    ...(chatHistory.length > 0 ? { chatHistory } : {}),
  };
}

export const MOTION_STYLE_PRESETS = [
  {
    labelKey: "motion.ai.chip.pixel.label" as MessageKey,
    textKey: "motion.ai.chip.pixel" as MessageKey,
    swatches: ["#223830", "#DBD29E", "#97D668"] as const,
  },
  {
    labelKey: "motion.ai.chip.storybook.label" as MessageKey,
    textKey: "motion.ai.chip.storybook" as MessageKey,
    swatches: ["#1B4232", "#D8B76E", "#F6EEDD"] as const,
  },
  {
    labelKey: "motion.ai.chip.editorial.label" as MessageKey,
    textKey: "motion.ai.chip.editorial" as MessageKey,
    swatches: ["#FAF9F5", "#D97757", "#141413"] as const,
  },
  {
    labelKey: "motion.ai.chip.commercial.label" as MessageKey,
    textKey: "motion.ai.chip.commercial" as MessageKey,
    swatches: ["#090C14", "#D6A85A", "#F4F7FC"] as const,
  },
  {
    labelKey: "motion.ai.chip.particles.label" as MessageKey,
    textKey: "motion.ai.chip.particles" as MessageKey,
    swatches: ["#070B1A", "#38BDF8", "#E2E8F0"] as const,
  },
  {
    labelKey: "motion.ai.chip.glitch.label" as MessageKey,
    textKey: "motion.ai.chip.glitch" as MessageKey,
    swatches: ["#090714", "#FF2E93", "#22D3EE"] as const,
  },
  {
    labelKey: "motion.ai.chip.explainer.label" as MessageKey,
    textKey: "motion.ai.chip.explainer" as MessageKey,
    swatches: ["#0B1222", "#34D399", "#F1F5F9"] as const,
  },
] as const;

export type MotionStylePresetKey = (typeof MOTION_STYLE_PRESETS)[number]["textKey"];

const STATIC_TOOL_SUMMARY_KEYS: Record<string, MessageKey> = {
  "no changes": "motion.chat.toolSummary.noChanges",
  "empty html": "motion.chat.toolSummary.emptyHtml",
  "invalid script": "motion.chat.toolSummary.invalidScript",
  "invalid patch": "motion.chat.toolSummary.invalidPatch",
  "no clips matched": "motion.chat.toolSummary.noClipsMatched",
  "no-op patch": "motion.chat.toolSummary.noopPatch",
  "invalid args": "motion.chat.toolSummary.invalidArgs",
  "invalid json arguments": "motion.chat.toolSummary.invalidJson",
  "image gen failed": "motion.chat.toolSummary.imageGenFailed",
  "search failed": "motion.chat.toolSummary.searchFailed",
  "fetch failed": "motion.chat.toolSummary.fetchFailed",
  "read skill failed": "motion.chat.toolSummary.readSkillFailed",
  "mount failed": "motion.chat.toolSummary.mountFailed",
  "prepare failed": "motion.chat.toolSummary.prepareFailed",
  "missing reference": "motion.chat.toolSummary.missingReference",
  "request failed": "motion.chat.toolSummary.requestFailed",
};

export function localizeToolSummary(
  summary: string | undefined,
  t: (key: MessageKey, params?: Record<string, string | number>) => string,
): string | undefined {
  if (!summary) return undefined;
  const trimmed = summary.trim();
  const staticKey = STATIC_TOOL_SUMMARY_KEYS[trimmed.toLowerCase()];
  if (staticKey) return t(staticKey);
  const upsertMatch = /^(.+?)\s+\((replaced|inserted)\)$/.exec(trimmed);
  if (upsertMatch) {
    return t(
      upsertMatch[2] === "replaced"
        ? "motion.chat.toolSummary.replaced"
        : "motion.chat.toolSummary.inserted",
      { id: upsertMatch[1]! },
    );
  }
  const patchedMatch = /^(\d+)\s+patched$/i.exec(trimmed);
  if (patchedMatch) {
    return t("motion.chat.toolSummary.patchedCount", { count: Number(patchedMatch[1]) });
  }
  const clipsMatch = /^(\d+)\s+clips\s+·\s+(.+)$/i.exec(trimmed);
  if (clipsMatch) {
    return t("motion.chat.toolSummary.clipsSummary", {
      count: Number(clipsMatch[1]),
      duration: clipsMatch[2]!,
    });
  }
  const sourcesMatch = /^(\d+)\s+sources\s+·\s+(.+)$/i.exec(trimmed);
  if (sourcesMatch) {
    return t("motion.chat.toolSummary.sourcesCount", {
      count: Number(sourcesMatch[1]),
      provider: sourcesMatch[2]!,
    });
  }
  const fetchedMatch = /^(\d+)\s+chars\s+·\s+(.+)$/i.exec(trimmed);
  if (fetchedMatch) {
    return t("motion.chat.toolSummary.fetchedChars", {
      count: Number(fetchedMatch[1]),
      provider: fetchedMatch[2]!,
    });
  }
  const lockedMatch = /^locked:\s*(.+)$/i.exec(trimmed);
  if (lockedMatch) {
    return t("motion.chat.toolSummary.lockedClip", { id: lockedMatch[1]! });
  }
  return trimmed;
}
