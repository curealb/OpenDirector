
export interface SubtitleCue {
  start: number;
  end: number;
  text: string;
}

const TIMING =
  /^\s*(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})/;

function seconds(
  hours: string,
  minutes: string,
  secs: string,
  fraction: string,
) {
  return (
    Number(hours) * 3600 +
    Number(minutes) * 60 +
    Number(secs) +
    Number(fraction.padEnd(3, "0").slice(0, 3)) / 1000
  );
}

export function parseSrt(source: string): SubtitleCue[] {
  const text = source.replace(/^﻿/, "").replace(/\r\n?/g, "\n");
  const cues: SubtitleCue[] = [];
  for (const block of text.split(/\n{2,}/)) {
    const lines = block.split("\n");
    const at = lines.findIndex((line) => TIMING.test(line));
    const match = at >= 0 ? TIMING.exec(lines[at]) : null;
    if (!match) continue;
    const start = seconds(match[1], match[2], match[3], match[4]);
    const end = seconds(match[5], match[6], match[7], match[8]);
    const body = lines
      .slice(at + 1)
      .join("\n")
      .trim();
    if (!body || end <= start) continue;
    cues.push({ start, end, text: body });
  }
  cues.sort((a, b) => a.start - b.start);
  return cues;
}

export function cueAt(
  cues: readonly SubtitleCue[],
  time: number,
): SubtitleCue | undefined {
  let low = 0;
  let high = cues.length - 1;
  let latest = -1;
  while (low <= high) {
    const mid = (low + high) >> 1;
    if (cues[mid].start <= time) {
      latest = mid;
      low = mid + 1;
    } else high = mid - 1;
  }
  for (let index = latest; index >= 0; index--)
    if (time < cues[index].end) return cues[index];
  return undefined;
}
