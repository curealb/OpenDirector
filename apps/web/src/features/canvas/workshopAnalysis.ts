export function workshopAnalysisText(
  analysis: string | undefined,
  dialogueHeading: string,
  speakerName: (label: string | null, status?: string) => string,
): string {
  if (!analysis) return "";
  try {
    const parsed = JSON.parse(analysis);
    const { dialogueTimeline, ...record } = parsed;
    if (!Array.isArray(dialogueTimeline) || !dialogueTimeline.length) {
      return JSON.stringify(parsed, null, 2);
    }
    const lines = dialogueTimeline.filter((row) =>
      row && Number.isFinite(row.start) && Number.isFinite(row.end) && row.end > row.start &&
      (row.sourceLabel === null || typeof row.sourceLabel === "string"),
    ).map((row) => `${row.start.toFixed(2)}–${row.end.toFixed(2)}  ${speakerName(row.sourceLabel, row.status)}`);
    if (lines.length) return [dialogueHeading, ...lines, "", JSON.stringify(record, null, 2)].join("\n");
    return JSON.stringify(parsed, null, 2);
  } catch {
    return analysis;
  }
}
