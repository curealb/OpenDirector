import * as en from "../../i18n/messages/en-US/screenplay.ts";
import * as zh from "../../i18n/messages/zh-CN/screenplay.ts";

export function isSoundSource(label: string) {
  const name = label
    .trim()
    .replace(zh.sourceDelivery, "")
    .replace(en.sourceDelivery, "");
  return zh.soundSource.test(name) || en.soundSource.test(name);
}

export type ScriptLine =
  | { kind: "action" | "direction" | "note"; text: string }
  | { kind: "dialogue"; name: string; delivery: string; text: string };

export interface ScriptScene {
  heading: string;
  number: number;
  start: number;
  end: number;
  cast: string[];
  lines: ScriptLine[];
  speakers: Map<string, number>;
  seconds: number;
}

const dialogue =
  /^([^:：（()）【\[<>#*\x60]{1,40}?)(\s*[（(][^()（）]{1,60}[）)])?\s*[:：]\s*(.+)$/u;

function speechSeconds(line: string) {
  const characters =
    line.match(/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{N}]/gu)
      ?.length ?? 0;
  const words =
    line.match(/[\p{Script=Latin}]+(?:['’][\p{Script=Latin}]+)*/gu)?.length ??
    0;
  return characters / 3.5 + words / 2.5;
}

export function parseScreenplay(source: string) {
  const scenes: ScriptScene[] = [];
  const cast = new Set<string>();
  let seconds = 0;
  let dialogueCount = 0;
  let fence = "";
  let offset = 0;
  const text = source.replace(/\r\n?/g, "\n");
  const rows = text.includes("##") ? text.split("\n") : [];
  for (const raw of rows) {
    const start = offset;
    offset += raw.length + 1;
    const line = raw.trim();
    const marker = /^ {0,3}(\x60{3,}(?=[^\x60]*$)|~{3,})/.exec(raw)?.[1];
    const scene = scenes.at(-1);
    if (fence || marker) {
      if (!fence) fence = marker!;
      else if (marker?.startsWith(fence) && line === marker) fence = "";
      scene?.lines.push({ kind: "note", text: raw });
      continue;
    }
    if (!line || /^(?: {4}| {0,3}\t)/.test(raw)) {
      if (line) scene?.lines.push({ kind: "note", text: raw });
      continue;
    }
    const heading = zh.sceneHeading.exec(line) ?? en.sceneHeading.exec(line);
    if (heading) {
      if (scene)
        scene.end =
          scene.start + text.slice(scene.start, start).trimEnd().length;
      scenes.push({
        heading: heading[1]!,
        number: Number(heading[3]),
        start,
        end: text.length,
        cast: [],
        lines: [],
        speakers: new Map(),
        seconds: 0,
      });
      continue;
    }
    if (!scene) continue;
    const names = zh.castLine.exec(line) ?? en.castLine.exec(line);
    if (names) {
      for (const name of names[1]!
        .split(/[,，、;；]/)
        .map((part) => part.trim())
        .filter(Boolean)) {
        if (isSoundSource(name)) continue;
        scene.cast.push(name);
        cast.add(name);
      }
    } else if (/^[△▲]/.test(line)) {
      scene.lines.push({ kind: "action", text: line });
    } else if (/^[【\[]/.test(line)) {
      scene.lines.push({ kind: "direction", text: line });
    } else {
      const speech = dialogue.exec(line);
      if (!speech || /^https?:\/\//i.test(line)) {
        scene.lines.push({ kind: "note", text: raw });
        continue;
      }
      const name = speech[1]!.trim();
      if (isSoundSource(name)) {
        scene.lines.push({ kind: "direction", text: line });
        continue;
      }
      const body = speech[3]!;
      scene.lines.push({
        kind: "dialogue",
        name,
        delivery: speech[2] ?? "",
        text: body,
      });
      scene.speakers.set(name, (scene.speakers.get(name) ?? 0) + 1);
      cast.add(name);
      dialogueCount++;
      const duration = speechSeconds(body);
      scene.seconds += duration;
      seconds += duration;
    }
  }
  return {
    scenes,
    cast,
    dialogueCount,
    seconds,
    preface: text.slice(0, scenes[0]?.start ?? text.length),
  };
}

export type Screenplay = ReturnType<typeof parseScreenplay>;
