/** Turn index of a conversation on the Trace page, and the per-turn runtime choices. */
export type ConversationTurn = {
  id: string;
  number: number;
  text: string;
  runtime: string;
  traceEngine?: "pi";
  model: string | null;
  status: "streaming" | "complete" | "stopped" | "interrupted";
  startedAt?: string | null;
  finishedAt?: string | null;
  durationMs?: number | null;
};

const RUNTIME_NAMES: Record<string, string> = {
  default: "OpenCode", opencode: "OpenCode", codex: "Codex", claude: "Claude Code",
  jiuwenswarm: "JiuwenSwarm", deepseek: "DeepSeek Harness", pi: "Pi", antigravity: "Antigravity",
  workbuddy: "WorkBuddy Code",
};

export const traceRuntime = (runtime: string, traceEngine?: "pi") =>
  runtime === "default" ? (traceEngine ?? "opencode") : runtime;

export const runtimeName = (runtime: string) => RUNTIME_NAMES[runtime] ?? runtime;

export function traceSources(runtime: string, traceEngine?: "pi") {
  const engine = traceRuntime(runtime, traceEngine);
  return runtime === "default" || engine === "opencode" ? ["model", engine] : [engine];
}

/** The linked turn if the conversation lists it, otherwise the latest turn. */
export function initialTurn(turns: ConversationTurn[], target: string): string {
  return turns.some((item) => item.id === target) ? target : turns.at(-1)?.id ?? "";
}
