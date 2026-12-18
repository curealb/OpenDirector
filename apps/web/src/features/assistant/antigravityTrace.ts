type ToolInfo = { name?: string; parameters?: unknown; output?: unknown; error?: { type?: string; message?: string } };
type StepUpdate = {
  step_index?: number;
  state?: string;
  step_type?: string;
  tool_name?: string;
  text_delta?: string;
  message?: string;
  duration_seconds?: number;
  usage?: unknown;
  error?: { type?: string; message?: string };
  tool_info?: ToolInfo;
};
type DeniedAction = { action?: string; display_name?: string };
type Result = { status?: string; response?: string; error?: string; denied_actions?: DeniedAction[] };
type AntigravityEvent = { event?: string; step_update?: StepUpdate; result?: Result; type?: string };
type AntigravityRecord = { native?: AntigravityEvent; [key: string]: unknown };
type Part = { text?: string; reason?: string; error?: string; tool?: string; state?: { status: string; input?: unknown; output?: unknown } };
type Row = {
  native: { type: string; role?: string; durationMs?: number; usage?: unknown; part: Part };
  [key: string]: unknown;
};
type CommandRow = {
  native: { type: string; item: { type: "command_execution"; command: string; aggregated_output: string; exit_code: number | null; status: string } };
};

const durationMs = (seconds?: number) => seconds === undefined ? {} : { durationMs: Math.round(seconds * 1000) };

export function createAntigravityTraceProjection() {
  const rows: (AntigravityRecord | Row | CommandRow)[] = [];
  const toolSteps = new Map<number, number>();
  const responseSteps = new Map<number, { index: number; row: Row }>();

  function upsertTool(index: number, row: Row | CommandRow) {
    const existing = toolSteps.get(index);
    if (existing === undefined) toolSteps.set(index, rows.push(row) - 1);
    else rows[existing] = row;
  }

  function upsertResponse(index: number, row: Row) {
    const existing = responseSteps.get(index);
    if (!existing) responseSteps.set(index, { index: rows.push(row) - 1, row });
    else {
      rows[existing.index] = row;
      existing.row = row;
    }
  }

  function append(lines: string[]) {
    for (const line of lines) {
      if (!line.trim()) continue;
      let record: AntigravityRecord;
      try { record = JSON.parse(line); } catch { continue; }
      const event = record?.native;
      if (!event || typeof event !== "object") continue;
      if (event.event === "init") continue;
      if (event.event === "step_update") {
        const step = event.step_update ?? {};
        const index = step.step_index;
        if (index === undefined) continue;
        if (step.step_type === "agent_response" || step.step_type === "error_message") {
          const previous = responseSteps.get(index)?.row.native;
          const text = (previous?.part.text ?? "") + (step.text_delta ?? "");
          if (step.state === "ERROR" || step.step_type === "error_message" || previous?.type === "error") {
            upsertResponse(index, {
              native: {
                type: "error",
                durationMs: previous?.durationMs,
                ...durationMs(step.duration_seconds),
                usage: step.usage ?? previous?.usage,
                part: {
                  reason: `antigravity_${step.step_type}`,
                  text,
                  error: step.error?.message ?? step.message ?? previous?.part.error,
                },
              },
            });
            continue;
          }
          if (text.trim()) {
            upsertResponse(index, { native: { type: "text", role: "assistant", part: { text } } });
          }
          continue;
        }
        if (step.step_type === "tool") {
          const info = step.tool_info ?? {};
          const status = step.state === "ERROR" ? "failed" : step.state === "DONE" ? "completed" : "in_progress";
          const output = info.error?.message ?? info.output;
          const command = (info.parameters as { CommandLine?: unknown } | undefined)?.CommandLine;
          if (typeof command === "string") {
            const text = typeof output === "string" ? output.replace(/\r\n/g, "\n") : output === undefined ? "" : JSON.stringify(output);
            const code = status === "completed" ? /Command exited with code (-?\d+)\./.exec(text)?.[1] : undefined;
            upsertTool(index, { native: { type: status === "in_progress" ? "item.started" : "item.completed", item: {
              type: "command_execution", command, aggregated_output: text,
              exit_code: code === undefined ? null : Number(code), status,
            } } });
            continue;
          }
          upsertTool(index, { native: { type: "tool_use", ...durationMs(step.duration_seconds), part: {
            tool: info.name ?? step.tool_name ?? "",
            state: { status, ...(info.parameters === undefined ? {} : { input: info.parameters }),
              ...(output === undefined ? {} : { output }) },
          } } });
        }
        continue;
      }
      if (event.event === "result") {
        const result = event.result ?? {};
        if (result.status !== "SUCCESS") {
          rows.push({ native: { type: "error", part: { text: result.error || result.status || "ERROR" } } });
        } else if (!result.response?.trim() && result.denied_actions?.length) {
          const denied = result.denied_actions
            .map((item) => item.display_name ? `${item.action ?? ""}(${item.display_name})` : item.action)
            .filter(Boolean).join(", ");
          rows.push({ native: { type: "error", part: { text: `denied_actions: ${denied}` } } });
        }
        continue;
      }
      rows.push(record);
    }
  }
  return { rows, append };
}

export function normalizeAntigravityTrace(trace: string): string {
  const projection = createAntigravityTraceProjection();
  projection.append(trace.split("\n"));
  return projection.rows.map((row) => JSON.stringify(row)).join("\n");
}
