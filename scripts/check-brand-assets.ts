import { checkBrandAssets } from "../apps/web/brandAssets.ts";
import { PROVIDER_PRESETS } from "../apps/web/src/features/providers/providerPresets.ts";

const brands = checkBrandAssets(process.cwd());
for (const preset of PROVIDER_PRESETS) {
  if (!brands.has(preset.logoOrganization?.toLowerCase()))
    throw new Error(`Unregistered provider badge: ${preset.id}`);
}
console.log(
  `Checked ${PROVIDER_PRESETS.length} provider presets and ${brands.size} project badges`,
);
