import { useState } from "react";
import approved from "../../assets/provider-logos/approved.json";
import { CanvasIcon } from "../canvas/CanvasIcon";
import { modelBrand } from "./modelBrands";
import "./model-logo.css";

const files = import.meta.glob<string>("../../assets/provider-logos/*.svg", {
  eager: true,
  import: "default",
  query: "?no-inline",
});
const logos = new Map(
  approved.map(({ org, file }) => [
    org.toLowerCase(),
    files[`../../assets/provider-logos/${file}`],
  ]),
);

const publishers = import.meta.glob<string>("../../assets/huggingface/*.webp", {
  eager: true,
  import: "default",
  query: "?no-inline",
});

export function publisherLogo(owner: string) {
  return publishers[`../../assets/huggingface/${owner}.webp`];
}

export function ModelLogo({
  modelId = "",
  organization,
}: {
  modelId?: string;
  organization?: string;
}) {
  const [failedLogo, setFailedLogo] = useState<string>();
  const brand = modelBrand(modelId, organization);
  if (!brand)
    return (
      <span className="cw-model-logo" aria-hidden="true">
        <CanvasIcon name="model" size={16} />
      </span>
    );
  const owner = brand.org.toLowerCase();
  const logo = logos.get(owner) ?? publisherLogo(owner);
  return (
    <span
      className="cw-model-logo"
      aria-hidden="true"
      title={brand.name}
      data-badge={brand.badge}
    >
      {logo && logo !== failedLogo && (
        <img
          key={logo}
          src={logo}
          alt=""
          draggable={false}
          onError={() => setFailedLogo(logo)}
        />
      )}
    </span>
  );
}
