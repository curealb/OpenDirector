import assert from "node:assert/strict";
import avatars from "../../apps/web/src/assets/huggingface/avatars.json" with { type: "json" };
import approved from "../../apps/web/src/assets/provider-logos/approved.json" with { type: "json" };
import catalog from "../../apps/web/src/features/providers/modelBrands.json" with { type: "json" };

export async function checkBadge(locator, expected) {
  await locator.waitFor();
  const brand = catalog.logos.find(({ badge }) => badge === expected);
  assert.ok(brand, String(locator));
  const owner = brand.org.toLowerCase();
  const file = approved.find(({ org }) => org.toLowerCase() === owner)?.file ??
    (Object.keys(avatars).some((org) => org.toLowerCase() === owner) ? owner + ".webp" : undefined);
  const rendered = await locator.evaluate(async (element, file) => {
    const badge = element.getAttribute("data-badge");
    if (!element.matches("span[aria-hidden=true]") ||
        !element.checkVisibility({ opacityProperty: true, visibilityProperty: true }) ||
        !element.clientWidth || !element.clientHeight) return null;
    const image = element.querySelector("img");
    const style = getComputedStyle(element, "::before");
    if (!file)
      return !image && style.content === JSON.stringify(badge) && style.backgroundImage === "none"
        ? badge : null;
    if (!image) return null;
    await image.decode();
    const url = new URL(image.currentSrc);
    const name = url.pathname.split("/").at(-1);
    return url.origin === location.origin && (name === file || name.startsWith(file.slice(0, file.lastIndexOf(".")) + "-")) &&
      image.naturalWidth && image.clientWidth && image.clientHeight &&
      image.checkVisibility({ opacityProperty: true, visibilityProperty: true }) &&
      style.content !== JSON.stringify(badge) ? badge : null;
  }, file);
  assert.equal(rendered, expected, String(locator));
}
