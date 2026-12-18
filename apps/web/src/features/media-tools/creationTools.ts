import type { MessageKey } from "../../i18n/types";
import type { CanvasNodeKind } from "../providers/model.ts";

/** Shared node types and labels for canvas creation menus. */
export const CANVAS_CREATION_TOOLS: readonly {
  kind: CanvasNodeKind;
  labelKey: MessageKey;
  railLabelKey?: MessageKey;
  icon: string;
  unavailable?: boolean;
}[] = [
  { kind: "text", labelKey: "canvas.kind.text", icon: "text" },
  { kind: "image", labelKey: "canvas.kind.image", icon: "image" },
  { kind: "video", labelKey: "canvas.kind.video", icon: "video" },
  { kind: "audio", labelKey: "canvas.kind.audio", icon: "audio" },
  {
    kind: "character_workshop",
    labelKey: "workshop.title",
    railLabelKey: "workshop.railLabel",
    icon: "character_workshop",
  },
  { kind: "timeline", labelKey: "canvas.kind.timeline", icon: "timeline" },
  { kind: "motion", labelKey: "canvas.kind.motion", icon: "motion" },
  { kind: "subject", labelKey: "canvas.kind.subject", icon: "subject" },
  {
    kind: "tool",
    labelKey: "canvas.kind.directorToolbox",
    icon: "rail-tool",
    unavailable: true,
  },
  {
    kind: "external",
    labelKey: "canvas.kind.external",
    icon: "rail-stage",
    unavailable: true,
  },
];
