import { createHash } from "node:crypto";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import catalog from "./src/features/providers/modelBrands.json" with { type: "json" };
import approved from "./src/assets/provider-logos/approved.json" with { type: "json" };
import avatars from "./src/assets/huggingface/avatars.json" with { type: "json" };
import artwork from "./artwork.json" with { type: "json" };

export function validateBrands(data: typeof catalog) {
  const { policy, logos } = data;
  if (
    policy.kind !== "original" ||
    policy.source !== "OpenDirector" ||
    policy.license !== "Apache-2.0" ||
    policy.brandLogoApproved !== false
  )
    throw new Error("Third-party marks require review before distribution");
  const organizations = new Set<string>();
  const badges = new Set<string>();
  for (const item of logos) {
    const org = item.org.trim().toLowerCase();
    if (
      Object.keys(item).sort().join() !== "badge,name,org" ||
      !org ||
      !item.name.trim() ||
      organizations.has(org) ||
      !/^[A-Z]{2}$/.test(item.badge) ||
      badges.has(item.badge)
    )
      throw new Error(`Invalid or duplicate project badge: ${item.org}`);
    organizations.add(org);
    badges.add(item.badge);
  }
  return organizations;
}

const logoDir = "src/assets/provider-logos/";
const iconSource =
  "https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.102.0/icons/";
const licenseUrl = "https://github.com/lobehub/lobe-icons/blob/master/LICENSE";

export function reviewedArtwork(
  organizations: Set<string>,
  logos: typeof approved,
) {
  const reviewed = new Map(Object.entries(artwork));
  const mapped = new Set<string>();
  if (
    !Array.isArray(logos) ||
    [...reviewed.keys()].some((path) => path.startsWith(logoDir))
  )
    throw new Error("Provider logos must be registered in approved.json");
  for (const item of logos) {
    const org = item.org.toLowerCase();
    const path = logoDir + item.file;
    if (
      Object.keys(item).sort().join() !==
        "file,license,licenseUrl,org,sha256,source,usage" ||
      !organizations.has(org) ||
      mapped.has(org) ||
      typeof item.file !== "string" ||
      !/^[a-z0-9-]+\.svg$/.test(item.file) ||
      reviewed.has(path) ||
      typeof item.sha256 !== "string" ||
      !/^[a-f0-9]{64}$/.test(item.sha256) ||
      item.source !== iconSource + item.file ||
      item.license !== "MIT" ||
      item.licenseUrl !== licenseUrl ||
      typeof item.usage !== "string" ||
      !item.usage.trim()
    )
      throw new Error(`Invalid or duplicate provider logo: ${item.org}`);
    mapped.add(org);
    reviewed.set(path, item.sha256);
  }
  return reviewed;
}

export function validateAvatars(
  entries: Record<string, { source: string; sha256: string }>,
) {
  for (const [org, entry] of Object.entries(entries)) {
    if (
      !/^[A-Za-z0-9-]+$/.test(org) ||
      !/^https:\/\/cdn-avatars\.huggingface\.co\/v1\/production\/uploads\/[a-f0-9]+\/[A-Za-z0-9_-]+\.(png|jpeg|jpg|webp)$/.test(
        entry.source,
      ) ||
      !/^[a-f0-9]{64}$/.test(entry.sha256)
    )
      throw new Error(`Invalid Hugging Face avatar: ${org}`);
  }
}

export function checkBrandAssets(root: string) {
  validateAvatars(avatars);
  const organizations = validateBrands(catalog);
  const web = join(root, "apps/web");
  const reviewed = reviewedArtwork(organizations, approved);
  for (const [org, avatar] of Object.entries(avatars)) {
    const path = "src/assets/huggingface/" + org.toLowerCase() + ".webp";
    if (reviewed.has(path)) throw new Error("Duplicate avatar: " + org);
    reviewed.set(path, avatar.sha256);
  }
  for (const dir of ["src", "public"]) {
    for (const file of readdirSync(join(web, dir), {
      recursive: true,
      encoding: "utf8",
    })) {
      const path = dir + "/" + file.replaceAll("\\", "/");
      if (!/\.(?:png|apng|gif|ico|jpeg|jpg|webp|avif|svgz?)$/i.test(path))
        continue;
      const digest = createHash("sha256")
        .update(readFileSync(join(web, path)))
        .digest("hex");
      if (reviewed.get(path) !== digest)
        throw new Error(`Unreviewed web artwork: ${path}`);
      reviewed.delete(path);
    }
  }
  if (reviewed.size)
    throw new Error(`Missing artwork: ${[...reviewed.keys()].join()}`);
  for (const file of [
    "apps/web/src/features/providers/ModelLogo.tsx",
    "apps/web/src/features/providers/model-logo.css",
  ]) {
    let source = readFileSync(join(root, file), "utf8");
    if (file.endsWith("/ModelLogo.tsx"))
      source = source
        .replace('"../../assets/provider-logos/*.svg"', "")
        .replace('"../../assets/huggingface/*.webp"', "")
        .replace('`../../assets/huggingface/${owner}.webp`', "")
        .replace(/<img\s+key=\{logo\}\s+src=\{logo\}/, "");
    if (
      /https?:|<img\b|<svg\b|\burl\s*\(|data:image|\.(svg|png|webp|gif|jpe?g)\b/i.test(
        source,
      )
    )
      throw new Error(`Unreviewed image reference in ${file}`);
  }
  return organizations;
}
