import { useEffect, useRef, useState } from "react";
import { errorMessage } from "../../../backend/api.ts";
import type { NodeConflictResolution, NodeRebaseConflict } from "../../../backend/canvasRebase.ts";
import type { CanvasNode } from "../../providers/model.ts";
import { useT } from "../../../i18n/I18nProvider.tsx";
import "./node-conflicts.css";

export function NodeConflictOverlay({ conflicts, onApply }: {
  conflicts: NodeRebaseConflict[];
  onApply: (choices: Record<string, NodeConflictResolution>) => Promise<void>;
}) {
  const t = useT();
  const dialog = useRef<HTMLDialogElement>(null);
  const [choices, setChoices] = useState<Record<string, NodeConflictResolution>>({});
  const applying = useRef(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  useEffect(() => {
    setChoices({});
    setFailure("");
  }, [conflicts]);
  async function apply() {
    if (applying.current) return;
    applying.current = true;
    setBusy(true);
    setFailure("");
    try {
      await onApply(choices);
    } catch (error) {
      setFailure(errorMessage(error));
    } finally {
      applying.current = false;
      setBusy(false);
    }
  }
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);
  function preview(node: CanvasNode | undefined, other: CanvasNode | undefined) {
    if (!node) return t("canvas.workspace.conflict.delete");
    if (!other) return t("canvas.workspace.conflict.keep");
    if (node.data.title !== other.data.title) return node.data.title;
    if (node.data.prompt !== other.data.prompt) return node.data.prompt;
    if (node.data.text !== other.data.text) return node.data.text;
    const settings = Object.entries(node.data.settings ?? {}).flatMap(([key, value]) => {
      const previous = other.data.settings?.[key as keyof typeof other.data.settings];
      if (JSON.stringify(value) === JSON.stringify(previous)) return [];
      if (typeof value === "boolean") return [value ? "✓" : "–"];
      if (typeof value === "object") return [JSON.stringify(value)];
      return [String(value)];
    });
    if (settings.length) return settings.join(" · ");
    if (node.width !== other.width || node.height !== other.height) return node.width + " × " + node.height;
    if (node.position.x !== other.position.x || node.position.y !== other.position.y)
      return Math.round(node.position.x) + ", " + Math.round(node.position.y);
    return node.data.title;
  }
  return (
    <dialog className="cw-conflicts" ref={dialog} aria-labelledby="cw-conflict-title"
      onCancel={(event) => event.preventDefault()} onKeyDown={(event) => event.stopPropagation()}>
      <h2 id="cw-conflict-title">{t("canvas.workspace.conflict.title")}</h2>
      <p>{t("canvas.workspace.conflict.subtitle")}</p>
      <div className="cw-conflict-list">
        {conflicts.map(({ nodeId, label, localNode, remoteNode, groups }) => (
          <fieldset key={nodeId} disabled={busy}>
            <legend>{label}</legend>
            {localNode && remoteNode && <small>{groups.length
              ? groups.map((key) => t(`canvas.workspace.conflict.${key}`)).join(" · ")
              : t("canvas.workspace.conflict.content")}</small>}
            <div>
              {(["keepMine", "takeTheirs"] as const).map((choice) => (
                <label key={choice}>
                  <input type="radio" name={nodeId} checked={choices[nodeId] === choice}
                    onChange={() => setChoices({ ...choices, [nodeId]: choice })} />
                  {t(`canvas.workspace.conflict.${choice}`)}
                  <span>{choice === "keepMine" ? preview(localNode, remoteNode) : preview(remoteNode, localNode)}</span>
                </label>
              ))}
            </div>
          </fieldset>
        ))}
      </div>
      {failure && <p role="alert">{failure}</p>}
      <button type="button" aria-busy={busy} disabled={busy || conflicts.some(({ nodeId }) => !choices[nodeId])}
        onClick={() => void apply()}>{t("canvas.workspace.conflict.apply")}</button>
    </dialog>
  );
}
