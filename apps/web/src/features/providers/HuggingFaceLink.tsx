import { useT } from "../../i18n/I18nProvider.tsx";
import { CanvasIcon } from "../canvas/CanvasIcon.tsx";
import repositories from "./modelRepositories.json";

const modelRepositories = new Map(Object.entries(repositories));

export function modelRepository(modelId: string) {
  return modelRepositories.get(modelId) ?? modelId;
}

export function huggingFaceOwner(modelId: string) {
  return /^([\w-][\w.-]*)\/[\w-][\w.-]*$/.exec(modelId)?.[1].toLowerCase();
}

export function HuggingFaceLink({ modelId: id, name }: { modelId: string; name?: string }) {
  const t = useT();
  const modelId = modelRepository(id);
  if (!huggingFaceOwner(modelId)) return name ?? id;
  const label = t("localModels.huggingFace", { model: modelId });
  return (
    <a
      className="cw-local-hugging-face"
      href={`https://huggingface.co/${modelId}`}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={label}
      title={label}
    >
      {name ?? modelId}<CanvasIcon name="arrowUpRight" size={16} />
    </a>
  );
}
