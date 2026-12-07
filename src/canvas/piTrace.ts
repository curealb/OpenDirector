type ContentBlock = { type?: string; text?: string; thinking?: string };
type PiMessage = {
  role?: string;
  content?: string | ContentBlock[];
  stopReason?: string;
  errorMessage?: string;
  timestamp?: number;
};
type PiEvent = {
  type?: string;
  message?: PiMessage;
  messages?: PiMessage[];
  toolCallId?: string;
  toolName?: string;
  args?: unknown;
  result?: { content?: ContentBlock[] };
  partialResult?: { content?: ContentBlock[] };
  isError?: boolean;
  durationMs?: number;
  reason?: string;
  willRetry?: boolean;
  errorMessage?: string;
};
type PiRecord = { timestamp?: number; native?: PiEvent; [key: string]: unknown };
type Part = { text?: string; tool?: string; state?: { status: string; input?: unknown; output?: unknown } };
type Row = {
  native: { type: string; role?: string; timestamp?: number; durationMs?: number; part: Part };
  [key: string]: unknown;
};

/** Events that only describe the run's bookkeeping; the message and tool rows say what happened.
 * Streaming deltas repeat the finished message, so a text row appears once that message ends. */
const LIFECYCLE = new Set([
  "session", "agent_start", "turn_start", "message_start", "message_update", "turn_end",
  "agent_settled", "queue_update", "thinking_level_changed", "session_info_changed", "entry_appended",
]);

const contentText = (value: PiMessage["content"] | undefined) =>
  typeof value === "string" ? value
    : (Array.isArray(value) ? value : []).filter((block) => block?.type === "text" && block.text)
      .map((block) => block.text).join("");

/**
 * `message_*` records become one row per message with its own role, and `tool_execution_*`
 * records collapse into one row per call. pi reports a retried attempt as an ordinary
 * `message_end` with `stopReason: 'error'`, so only the settled `agent_end` fails the turn.
 */
export function createPiTraceProjection() {
  const rows: (PiRecord | Row)[] = [];
  const calls = new Map<string, { index: number; row: Row }>();

  function updateCall(call: { index: number; row: Row }, state: Part["state"], durationMs?: number) {
    const native = call.row.native;
    call.row = { native: { ...native, part: { ...native.part, state },
      ...(durationMs === undefined ? {} : { durationMs }) } };
    rows[call.index] = call.row;
  }

  function append(lines: string[]) {
    for (const line of lines) {
      if (!line.trim()) continue;
      let record: PiRecord;
      try { record = JSON.parse(line); } catch { continue; }
      const event = record?.native;
      if (!event || typeof event !== "object") continue;
      const timestamp = event.message?.timestamp;
      const addRow = (part: Part, type: string, role?: string) => {
        const created: Row = { native: { type, part, ...(role ? { role } : {}), ...(timestamp === undefined ? {} : { timestamp }) } };
        const index = rows.push(created) - 1;
        return { index, row: created };
      };
      if (LIFECYCLE.has(event.type ?? "")) continue;
      if (event.type === "message_end") {
        const message = event.message;
        if (message?.role === "user") {
          const text = contentText(message.content);
          if (text.trim()) addRow({ text }, "text", "user");
          continue;
        }
        if (message?.role !== "assistant" || message.stopReason === "error") continue;
        for (const block of Array.isArray(message.content) ? message.content : []) {
          if (block?.type === "text" && block.text?.trim()) addRow({ text: block.text }, "text", "assistant");
          else if (block?.type === "thinking" && block.thinking?.trim()) addRow({ text: block.thinking }, "reasoning");
          // Tool calls are reported by their execution records, so the call is shown once.
        }
        continue;
      }
      if (event.type === "agent_end") {
        const assistant = (event.messages ?? []).filter((message) => message?.role === "assistant");
        const last = assistant.at(-1);
        const settled = last?.errorMessage;
        if (settled) addRow({ text: settled }, "error");
        else if (last?.stopReason === "error" || (last?.stopReason === "length" && !contentText(last.content).trim())) rows.push(record);
        continue;
      }
      if (event.type === "compaction_end" && event.errorMessage) {
        addRow({ text: event.errorMessage }, "error");
        continue;
      }
      if (event.type === "tool_execution_start") {
        const call = addRow({ tool: event.toolName ?? event.toolCallId ?? "", state: { status: "in_progress", input: event.args } }, "tool_use");
        if (event.toolCallId) calls.set(event.toolCallId, call);
        continue;
      }
      if (event.type === "tool_execution_update") {
        const call = calls.get(event.toolCallId ?? "");
        const state = call?.row.native.part.state;
        const output = contentText(event.partialResult?.content);
        if (call && state?.status === "in_progress" && output) updateCall(call, { ...state, output });
        continue;
      }
      if (event.type === "tool_execution_end") {
        const known = calls.get(event.toolCallId ?? "");
        const call = known ?? addRow({ tool: event.toolName ?? event.toolCallId ?? "", state: { status: "in_progress" } }, "tool_use");
        if (event.toolCallId) calls.set(event.toolCallId, call);
        const input = call.row.native.part.state?.input;
        updateCall(call, {
          status: event.isError ? "failed" : "completed",
          ...(input === undefined ? {} : { input }),
          output: contentText(event.result?.content),
        }, event.durationMs);
        continue;
      }
      rows.push(record);
    }
  }
  return { rows, append };
}

export function normalizePiTrace(trace: string): string {
  const projection = createPiTraceProjection();
  projection.append(trace.split("\n"));
  return projection.rows.map((row) => JSON.stringify(row)).join("\n");
}
