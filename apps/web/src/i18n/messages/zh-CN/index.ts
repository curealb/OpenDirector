import { updates } from "./updates.ts";
import { workspaceModes } from "./workspaceModes.ts";
import { localModels } from "./localModels.ts";
import { availability } from "./availability.ts";
import { voiceLibrary } from "./voiceLibrary.ts";
import { workshop } from "./workshop.ts";
import { trace } from "./trace.ts";
import { modelSetup } from "./modelSetup.ts";
import { firstRun } from "./firstRun.ts";
import { api } from "./api.ts";
import { assistant } from "./assistant.ts";
import { assistantQuestion } from "./assistantQuestion.ts";
import { canvas } from "./canvas.ts";
import { canvasNodes } from "./canvasNodes.ts";
import { canvasShell } from "./canvasShell.ts";
import { screenplay } from "./screenplay.ts";
import { canvasWorkspace } from "./canvasWorkspace.ts";
import { common } from "./common.ts";
import { editors } from "./editors.ts";
import { errors } from "./errors.ts";
import { generation } from "./generation.ts";
import { library } from "./library.ts";
import { models } from "./models.ts";
import { motion } from "./motion.ts";
import { settings } from "./settings.ts";
import { timeline } from "./timeline.ts";
import { tools } from "./tools.ts";

/** Canonical copy. Every other locale must provide the same keys. */
export const zhCN = {
  ...localModels,
  ...workshop,
  ...common,
  ...updates,
  ...workspaceModes,
  ...availability,
  ...voiceLibrary,
  ...settings,
  ...modelSetup,
  ...firstRun,
  ...trace,
  ...canvas,
  ...canvasShell,
  ...screenplay,
  ...canvasNodes,
  ...canvasWorkspace,
  ...generation,
  ...tools,
  ...editors,
  ...timeline,
  ...motion,
  ...library,
  ...assistant,
  ...assistantQuestion,
  ...models,
  ...api,
  ...errors,
} as const;
