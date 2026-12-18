import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { checkBrandAssets } from "./brandAssets.ts";
import type { Plugin } from "vite";

function packageNotice(dir: string, root: string) {
  const read = (file: string) => readFileSync(join(dir, file), "utf8").trim();
  const { name, version } = JSON.parse(read("package.json"));
  if (name === "@lobehub/icons-static-svg" && version === "1.102.0") {
    const iconLicense = readFileSync(
      join(root, "apps/web/src/assets/provider-logos/LobeHub-LICENSE.txt"),
      "utf8",
    ).trim();
    if (!iconLicense.includes("Copyright (c) 2023 LobeHub"))
      throw new Error("Missing LobeHub attribution");
    return `${name} ${version}\n\n${iconLicense}`;
  }
  const files = readdirSync(dir).filter((file) =>
    /^(licen[sc]e|notice)(\.(md|txt))?$/i.test(file),
  );
  const text = files.some((file) => /^licen/i.test(file))
    ? files.sort().map(read).join("\n\n")
    : read("README.md")
        .split(/^## License\s*$/im)[1]
        ?.trim();
  if (!text) throw new Error(`Missing license text for ${name}`);
  return `${name} ${version}\n\n${text}`;
}

export function webNotices(root: string): Plugin {
  return {
    name: "opendirector-web-notices",
    apply: "build",
    buildStart() {
      checkBrandAssets(root);
    },
    generateBundle(_, bundle) {
      const packages = new Set<string>();
      for (const chunk of Object.values(bundle)) {
        if (chunk.type !== "chunk") continue;
        for (const id of Object.keys(chunk.modules)) {
          const path = id.replaceAll("\\", "/").replace(/^\0/, "");
          const marker = "/node_modules/";
          const prefix = path.lastIndexOf(marker);
          if (prefix < 0) continue;
          const name = path
            .slice(prefix + marker.length)
            .match(/^(?:@[^/]+\/)?[^/]+/)?.[0];
          if (name) packages.add(path.slice(0, prefix + marker.length) + name);
        }
      }
      const notices = [...packages]
        .map((dir) => packageNotice(dir, root))
        .sort();
      if (!notices.length) throw new Error("No bundled package notices found");
      for (const fileName of ["LICENSE", "NOTICE"]) {
        const source = readFileSync(join(root, fileName), "utf8");
        if (!source.trim()) throw new Error(`Empty ${fileName}`);
        this.emitFile({ type: "asset", fileName, source });
      }
      this.emitFile({
        type: "asset",
        fileName: "THIRD_PARTY_LICENSES.txt",
        source: notices.join("\n\n") + "\n",
      });
    },
  };
}
