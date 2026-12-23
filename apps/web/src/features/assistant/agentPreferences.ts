import type { AgentRuntime, AssistantModelSelection, Conversation } from "../../backend/chat.ts";
import type { ModelConfig } from "../../backend/rules.ts";
import type { GenerationKind } from "../providers/modelResolution.ts";

type Harness = Exclude<AgentRuntime, "default">;
type Storage = Pick<globalThis.Storage, "getItem" | "setItem">;
type Selection = Pick<Conversation, "runtime" | "runtimeModel" | "harnessModels" | "builtinModelThinking"> & { agent: string | null };
const prefix = "opendirector.agent-selection";
const scope = (projectId: string, conversationId?: string) => `${prefix}:${projectId}:${conversationId ?? "default"}`;
const mediaPrefix = "opendirector.media-selection";
const mediaScope = (projectId: string, conversationId: string, kind: GenerationKind) =>
  `${mediaPrefix}:${projectId}:${conversationId}:${kind}`;

/** Only an explicit picker action can change the defaults for other projects. */
export function rememberMediaSelection(
  projectId: string, conversationId: string | undefined, kind: GenerationKind, id: string, storage?: Storage,
) {
  try {
    const target = storage ?? window.localStorage;
    if (conversationId) target.setItem(mediaScope(projectId, conversationId, kind), id);
    target.setItem(`${mediaPrefix}:${kind}`, id);
  } catch {
    // The server still saves the effective selection with the draft.
  }
}

export function mediaPreference(
  projectId: string, conversationId: string | undefined, kind: GenerationKind,
  options: readonly { id: string }[], storage?: Storage,
  saved?: string | null, automatic = kind === "image",
) {
  let scoped: string | null = null;
  let last: string | null = null;
  try {
    const target = storage ?? window.localStorage;
    if (conversationId) scoped = target.getItem(mediaScope(projectId, conversationId, kind));
    last = target.getItem(`${mediaPrefix}:${kind}`);
  } catch {
    scoped = null;
  }
  const selected = scoped ?? (automatic ? undefined : saved);
  if (kind === "image" && selected)
    return { id: selected, automatic: false };
  const id = [scoped, last, saved].find((id): id is string => id != null && options.some((option) => option.id === id));
  return { id, automatic: !id || id !== selected };
}

export function preferredMediaModel(...args: Parameters<typeof mediaPreference>) {
  return mediaPreference(...args).id;
}

function parse(value: string | null): Selection | null {
  if (!value) return null;
  const data: unknown = JSON.parse(value);
  if (!data || typeof data !== "object" || !("runtime" in data) ||
      !(data.runtime === "default" || data.runtime === "codex" || data.runtime === "claude" || data.runtime === "opencode" || data.runtime === "jiuwenswarm" || data.runtime === "deepseek" || data.runtime === "pi" || data.runtime === "antigravity" || data.runtime === "workbuddy") ||
      !("runtimeModel" in data) || !(data.runtimeModel === null || typeof data.runtimeModel === "string") ||
      !("agent" in data) || !(data.agent === null || typeof data.agent === "string")) return null;
  const harnessModels: Selection["harnessModels"] = {};
  if ("harnessModels" in data && data.harnessModels && typeof data.harnessModels === "object") {
    for (const [key, model] of Object.entries(data.harnessModels)) {
      if ((key === "codex" || key === "claude" || key === "opencode" || key === "jiuwenswarm" || key === "deepseek" || key === "pi" || key === "antigravity" || key === "workbuddy") && (model === null || typeof model === "string")) {
        harnessModels[key] = model;
      }
    }
  }
  const builtinModelThinking: NonNullable<Conversation["builtinModelThinking"]> = {};
  if ("builtinModelThinking" in data && data.builtinModelThinking && typeof data.builtinModelThinking === "object") {
    for (const [model, effort] of Object.entries(data.builtinModelThinking)) {
      if (effort === "auto" || effort === "low" || effort === "medium" || effort === "high") builtinModelThinking[model] = effort;
    }
  }
  return {builtinModelThinking, runtime: data.runtime, runtimeModel: data.runtimeModel, agent: data.agent, harnessModels};
}

export function rememberAgentSelection(projectId: string, value: Conversation, storage?: Storage) {
  try {
    const target = storage ?? window.localStorage;
    const selection: Selection = {runtime: value.runtime ?? "default", runtimeModel: value.runtimeModel ?? null,
      harnessModels: value.harnessModels ?? {}, builtinModelThinking: value.builtinModelThinking ?? {}, agent: value.modelSelections.agent ?? null};
    const encoded = JSON.stringify(selection);
    target.setItem(scope(projectId, value.conversationId), encoded);
    target.setItem(prefix, encoded);
  } catch {
    // Browser preference storage is optional; the conversation draft still saves on the server.
  }
}

export function rememberedHarnessModel(value: Conversation, runtime: Harness) {
  if (value.harnessModels && runtime in value.harnessModels) return value.harnessModels[runtime] ?? null;
  return value.runtime === runtime ? value.runtimeModel ?? null : null;
}

export function separateApiModelSelection(
  value: Conversation,
  models: readonly Pick<ModelConfig, "id" | "kind" | "connectionType">[] = [],
): Conversation {
  const isAppModel = (id?: string | null) => Boolean(id && (
    id === value.modelSelections.agent ||
    models.some(model => model.id === id && model.kind === "agent" && model.connectionType !== "harness")
  ));
  const copiedModel = isAppModel(value.runtimeModel);
  const copiedRuntimes = (Object.keys(value.harnessModels ?? {}) as Harness[]).filter(
    runtime => isAppModel(value.harnessModels?.[runtime]),
  );
  if (!copiedModel && !copiedRuntimes.length) return value;

  const harnessModels = { ...value.harnessModels };
  for (const runtime of copiedRuntimes) delete harnessModels[runtime];
  return {
    ...value,
    harnessModels,
    runtimeModel: copiedModel
      ? (value.runtime && value.runtime !== "default" ? harnessModels[value.runtime] ?? null : null)
      : value.runtimeModel,
  };
}

export function restoreAgentSelection(projectId: string, saved: Conversation, storage?: Storage): Conversation {
  let value = saved;
  try {
    const target = storage ?? window.localStorage;
    let selected = parse(target.getItem(scope(projectId, saved.conversationId)));
    if (!selected && (!saved.runtime || saved.runtime === "default") &&
        !saved.modelSelections.agent && !Object.keys(saved.harnessModels ?? {}).length) {
      selected = parse(target.getItem(prefix));
    }
    if (selected) {
      const {agent, ...runtime} = selected;
      value = {...saved, ...runtime, modelSelections: {...saved.modelSelections, agent}};
    }
  } catch {
  }
  return separateApiModelSelection(value);
}

/** Bundled models use per-config effort; external harnesses keep their existing setting. */
export function builtinThinking(value: Conversation, modelId?: string) {
  return (value.runtime ?? "default") === "default"
    ? value.builtinModelThinking?.[modelId ?? ""] ?? "auto"
    : value.thinking;
}

export function assistantModelSelection(value: Conversation, modelId?: string): AssistantModelSelection {
  const runtime = value.runtime ?? "default";
  return {
    runtime,
    modelId: runtime === "default" ? modelId : undefined,
    runtimeModel: runtime === "default" ? undefined : value.runtimeModel,
    thinking: builtinThinking(value, modelId),
  };
}
