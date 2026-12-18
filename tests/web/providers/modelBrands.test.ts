import assert from "node:assert/strict";
import test from "node:test";
import { PROVIDER_PRESETS } from "../../../apps/web/src/features/providers/providerPresets.ts";
import {
  checkBrandAssets,
  reviewedArtwork,
  validateBrands,
  validateAvatars,
} from "../../../apps/web/brandAssets.ts";
import approved from "../../../apps/web/src/assets/provider-logos/approved.json" with { type: "json" };
import sources from "../../../apps/web/src/features/providers/modelBrands.json" with { type: "json" };
import { modelBrand } from "../../../apps/web/src/features/providers/modelBrands.ts";

test("every provider preset resolves an explicit logo without a model fallback", () => {
  const missing = PROVIDER_PRESETS.filter(
    ({ logoOrganization }) =>
      !logoOrganization?.trim() || !modelBrand("", logoOrganization)?.badge,
  );
  assert.deepEqual(
    missing.map(({ id }) => id),
    [],
  );
});

test("model brands recognize organizations and known bare names without assigning unknown aliases", () => {
  assert.equal(modelBrand("MiniMaxAI/MiniMax-H3")?.org, "MiniMaxAI");
  assert.equal(modelBrand("MiniMax-H3")?.org, "MiniMaxAI");
  assert.equal(modelBrand("speech-2.8-hd")?.org, "MiniMaxAI");
  assert.equal(modelBrand("speech-02-turbo")?.org, "MiniMaxAI");
  assert.equal(modelBrand("speech-custom"), undefined);
  assert.equal(modelBrand("happywan")?.org, "Wan-AI");
  assert.equal(modelBrand("happywan-prime")?.org, "Wan-AI");
  assert.equal(modelBrand("happywanderer"), undefined);
  assert.equal(modelBrand("kling-4.0")?.badge, "KL");
  assert.equal(modelBrand("kling-4.0-flash")?.badge, "KL");
  assert.equal(modelBrand("deepseek-ai/DeepSeek-V3")?.name, "DeepSeek");
  assert.equal(modelBrand("Qwen3-Omni")?.name, "Qwen");
  assert.equal(modelBrand("Phi-4")?.name, "Microsoft");
  assert.equal(modelBrand("gpt-4.1")?.badge, "OA");
  assert.equal(modelBrand("kimi-k2")?.badge, "KM");
  assert.equal(modelBrand("my-private-model"), undefined);
  assert.equal(modelBrand("", "MiniMaxAI")?.name, "MiniMax");
});

test("only project badges are accepted without reviewed artwork", () => {
  validateBrands(sources);
  for (const change of [
    { file: "icon.svg" },
    { badge: "" },
    { badge: "KL" },
    { badge: "https://example.org" },
    { brandLogoApproved: true },
  ]) {
    const copy = structuredClone(sources);
    Object.assign(copy.logos[1]!, change);
    assert.throws(() => validateBrands(copy));
  }
  const copy = structuredClone(sources);
  copy.policy.brandLogoApproved = true;
  assert.throws(() => validateBrands(copy));
});

test("reviewed Web artwork is complete", () => {
  checkBrandAssets(process.cwd());
});

test("provider logos require unique registered organizations, files and complete provenance", () => {
  const organizations = validateBrands(sources);
  const [first, second] = approved;
  for (const change of [
    { org: "unknown" },
    { org: second!.org.toUpperCase() },
    { file: second!.file, source: second!.source },
    { file: "../logo.svg" },
    { sha256: "bad" },
    { source: "https://example.org/logo.svg" },
    { license: "unlicensed" },
    { licenseUrl: "" },
    { usage: "  " },
  ]) {
    assert.throws(
      () => reviewedArtwork(organizations, [{ ...first!, ...change }, second!]),
      /Invalid or duplicate provider logo/,
    );
  }
});

test("Hugging Face sources require a pinned CDN upload and digest", () => {
  const sha256 = "a".repeat(64);
  const source = "https://cdn-avatars.huggingface.co/v1/production/uploads/abc/avatar.png";
  validateAvatars({ Qwen: { source, sha256 } });
  for (const entry of [
    { source, sha256: "" },
    { source: source.replace(".co/", ".co.example.org/"), sha256 },
    { source: source.replace("https:", "http:"), sha256 },
  ]) {
    assert.throws(() => validateAvatars({ Qwen: entry }), /Invalid Hugging Face/);
  }
});
