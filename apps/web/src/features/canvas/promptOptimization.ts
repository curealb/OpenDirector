import type { MessageKey } from "../../i18n/types.ts";

export interface PromptOptimizationResult {
  prompt: string;
  audioOmitted: boolean;
  videoOmitted: boolean;
}

export function promptOptimizationNoticeKeys(
  result: Pick<PromptOptimizationResult, "audioOmitted" | "videoOmitted">,
): MessageKey[] {
  const keys: MessageKey[] = [];
  if (result.videoOmitted) keys.push("generation.optimize.doneVideoOmitted");
  if (result.audioOmitted) keys.push("generation.optimize.doneAudioOmitted");
  return keys;
}
