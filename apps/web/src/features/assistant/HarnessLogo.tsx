import codex from "@lobehub/icons-static-svg/icons/codex.svg?url";
import claude from "@lobehub/icons-static-svg/icons/claudecode.svg?url";
import opencode from "@lobehub/icons-static-svg/icons/opencode.svg?url";
import antigravity from "@lobehub/icons-static-svg/icons/antigravity.svg?url";
import workbuddy from "@lobehub/icons-static-svg/icons/workbuddy.svg?url";
import jiuwenswarm from "../../assets/harness-logos/jiuwenswarm.svg";
import pi from "../../assets/harness-logos/pi.svg";
import deepseek from "@lobehub/icons-static-svg/icons/deepseek.svg?url";
import "../providers/model-logo.css";

const monochrome: Record<string, string> = { codex, claude, opencode, pi, antigravity, workbuddy };

export function HarnessLogo({ harness }: { harness: string }) {
  if (harness === "deepseek") return <img className="cw-model-logo cw-brand-mono" src={deepseek} alt="" aria-hidden="true" title="DeepSeek" />;
  if (harness === "jiuwenswarm")
    return <img className="cw-model-logo cw-brand-mono" src={jiuwenswarm} alt="" aria-hidden="true" />;
  const url = monochrome[harness];
  return url ? (
    <img className="cw-model-logo cw-brand-mono" src={url} alt="" aria-hidden="true" />
  ) : null;
}
