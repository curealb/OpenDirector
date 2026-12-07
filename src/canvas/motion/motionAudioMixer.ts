import { parseAssetSource } from "../../backend/assetSource.ts";
import { resolveMediaSource } from "../../backend/creationClient.ts";
import type { MotionInputData } from "./motionPresets.ts";
import {
  resolveClipMediaChoiceIndex,
  type MotionWebClipInfo,
} from "./motionWebDoc.ts";

export interface MotionAudioSpan {
  key: string;
  kind: "audio" | "video";
  src: string;
  start: number;
  end: number;
  sourceIn: number;
  volume: number;
  loop: boolean;
}

function clamp(v: number, lo: number, hi: number): number {
  if (!Number.isFinite(v)) return lo;
  return Math.max(lo, Math.min(hi, v));
}

export function compileMotionPreviewAudioPlan(params: {
  clips: readonly MotionWebClipInfo[];
  connectedVideos: readonly MotionInputData[];
  connectedAudios: readonly MotionInputData[];
  duration: number;
  audioVolume: number;
  videoAudioVolume: number;
}): MotionAudioSpan[] {
  const safeDur = Math.max(0.1, Number.isFinite(params.duration) ? params.duration : 6);
  const bgmVol = clamp(params.audioVolume, 0, 2);
  const vidVol = clamp(params.videoAudioVolume, 0, 2);
  const spans: MotionAudioSpan[] = [];

  if (bgmVol > 0.001) {
    params.connectedAudios.forEach((entry, idx) => {
      const src = entry.resource.src;
      if (!src) return;
      spans.push({
        key: `bgm:${entry.id || idx}`,
        kind: "audio",
        src,
        start: 0,
        end: safeDur,
        sourceIn: 0,
        volume: bgmVol,
        loop: true,
      });
    });
  }

  if (vidVol > 0.001) {
    for (const clip of params.clips) {
      if (clip.hidden || clip.mediaKind !== "video") continue;
      const spanStart = clamp(clip.start, 0, safeDur);
      const spanEnd = clamp(clip.end, 0, safeDur);
      if (spanEnd <= spanStart + 0.01) continue;
      const idx = resolveClipMediaChoiceIndex(clip, params.connectedVideos);
      if (idx === undefined) continue;
      const target = params.connectedVideos[idx];
      const src = target?.resource.src;
      if (!src) continue;
      spans.push({
        key: `vid:${clip.id}`,
        kind: "video",
        src,
        start: spanStart,
        end: spanEnd,
        sourceIn: Math.max(0, Number(clip.mediaStartOffset ?? 0) || 0),
        volume: vidVol,
        loop: false,
      });
    }
  }

  return spans;
}

interface ManagedChannel {
  src: string;
  el: HTMLAudioElement;
  sourceNode: MediaElementAudioSourceNode | null;
  gainNode: GainNode | null;
}

export class MotionPreviewAudioMixer {
  private ctx: AudioContext | null = null;
  private channels = new Map<string, ManagedChannel>();

  private ensureContext(): AudioContext | null {
    if (this.ctx) return this.ctx;
    try {
      const Ctor =
        window.AudioContext ||
        (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!Ctor) return null;
      this.ctx = new Ctor();
      return this.ctx;
    } catch {
      return null;
    }
  }

  private getOrCreateChannel(key: string, src: string): ManagedChannel {
    const existing = this.channels.get(key);
    if (existing && existing.src === src) return existing;
    if (existing) {
      this.teardownChannel(existing);
      this.channels.delete(key);
    }
    const el = new Audio();
    el.preload = "auto";
    el.crossOrigin = "anonymous";
    if (parseAssetSource(src)) {
      void resolveMediaSource(src)
        .then((resolved) => {
          if (this.channels.get(key)?.el === el && resolved) {
            el.src = resolved;
          }
        })
        .catch(() => {});
    } else {
      el.src = src;
    }

    let sourceNode: MediaElementAudioSourceNode | null = null;
    let gainNode: GainNode | null = null;
    const ctx = this.ensureContext();
    if (ctx) {
      try {
        sourceNode = ctx.createMediaElementSource(el);
        gainNode = ctx.createGain();
        sourceNode.connect(gainNode);
        gainNode.connect(ctx.destination);
      } catch {
        sourceNode = null;
        gainNode = null;
      }
    }

    const ch: ManagedChannel = { src, el, sourceNode, gainNode };
    this.channels.set(key, ch);
    return ch;
  }

  private teardownChannel(ch: ManagedChannel) {
    try {
      ch.el.pause();
      ch.el.removeAttribute("src");
      ch.el.load();
    } catch {}
    try {
      ch.sourceNode?.disconnect();
      ch.gainNode?.disconnect();
    } catch {}
  }

  sync(spans: readonly MotionAudioSpan[], currentTime: number, playing: boolean) {
    const activeKeys = new Set(spans.map((s) => s.key));
    for (const [key, ch] of this.channels.entries()) {
      if (!activeKeys.has(key)) {
        this.teardownChannel(ch);
        this.channels.delete(key);
      }
    }

    if (playing && spans.length > 0) {
      const ctx = this.ensureContext();
      if (ctx && ctx.state === "suspended") {
        void ctx.resume().catch(() => {});
      }
    }

    for (const span of spans) {
      const ch = this.getOrCreateChannel(span.key, span.src);
      ch.el.loop = span.loop;
      if (ch.gainNode) {
        ch.gainNode.gain.value = clamp(span.volume, 0, 2);
        ch.el.volume = 1;
      } else {
        ch.el.volume = clamp(span.volume, 0, 1);
      }
      ch.el.muted = span.volume <= 0.001;

      const inWindow =
        currentTime >= span.start - 0.015 &&
        currentTime < span.end - 0.005 &&
        span.volume > 0.001;

      if (!playing || !inWindow) {
        if (!ch.el.paused) ch.el.pause();
        if (!playing && inWindow) {
          const rawT = Math.max(0, currentTime - span.start + span.sourceIn);
          const dur = Number.isFinite(ch.el.duration) && ch.el.duration > 0.05 ? ch.el.duration : 0;
          const targetT = dur > 0 ? (span.loop ? rawT % dur : Math.min(dur - 0.02, rawT)) : rawT;
          try {
            if (Math.abs(ch.el.currentTime - targetT) > 0.15) ch.el.currentTime = targetT;
          } catch {}
        }
        continue;
      }

      const rawT = Math.max(0, currentTime - span.start + span.sourceIn);
      const dur = Number.isFinite(ch.el.duration) && ch.el.duration > 0.05 ? ch.el.duration : 0;
      if (!span.loop && dur > 0 && rawT >= dur - 0.02) {
        if (!ch.el.paused) ch.el.pause();
        continue;
      }
      const targetT = dur > 0 && span.loop ? rawT % dur : rawT;
      try {
        if (Math.abs(ch.el.currentTime - targetT) > 0.25) {
          ch.el.currentTime = targetT;
        }
      } catch {}
      if (ch.el.paused) {
        void ch.el.play().catch(() => {});
      }
    }
  }

  pauseAll() {
    for (const ch of this.channels.values()) {
      try {
        ch.el.pause();
      } catch {}
    }
  }

  dispose() {
    for (const ch of this.channels.values()) {
      this.teardownChannel(ch);
    }
    this.channels.clear();
    if (this.ctx) {
      void this.ctx.close().catch(() => {});
      this.ctx = null;
    }
  }
}
