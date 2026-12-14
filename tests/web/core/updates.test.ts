import assert from "node:assert/strict";
import test from "node:test";
import { updates } from "../../../apps/web/src/backend/updates.ts";

const base = "https://github.com/ThinkFlowLab/OpenDirector/releases";
const mac = `${base}/download/v0.1.7/OpenDirector-v0.1.7-mac-arm64-adhoc.dmg`;
const win = `${base}/download/v0.1.7/OpenDirector-v0.1.7-win-x64-unsigned.exe`;
const offer = {
  status: "available", compatible: "0.1.7", latest: "0.1.8", installation: "desktop",
  platform: "macOS arm64", upgradeMethod: "download", downloadUrl: mac, releaseUrl: `${base}/tag/v0.1.8`,
};

test("the browser opens only the host's exact official release and matching installer", async t => {
  const opened: unknown[][] = [];
  Object.defineProperty(globalThis, "window", {
    configurable: true, value: { open: (...args: unknown[]) => opened.push(args) },
  });
  t.after(() => { Reflect.deleteProperty(globalThis, "window"); });
  let value = offer;
  t.mock.method(globalThis, "fetch", async () => Response.json(value));
  await updates.snapshot();
  assert.equal(await updates.open("download", "0.1.7"), true);
  assert.equal(await updates.open("release", "0.1.8"), true);
  assert.equal(await updates.open("download", "0.1.8"), false);
  assert.equal(await updates.open("release", "0.1.7"), false);
  for (const change of [
    { downloadUrl: win }, { downloadUrl: mac + ".sha256" }, { downloadUrl: mac + "?redirect=1" },
    { downloadUrl: mac.replace("github.com", "github.com.example.org") },
    { downloadUrl: mac.replace("/v0.1.7/", "/v0.1.8/") },
    { installation: "pip" }, { upgradeMethod: "manual" }, { status: "current" },
    { platform: "macOS x64" }, { compatible: "../../other" },
  ]) {
    value = { ...offer, ...change, releaseUrl: "javascript:alert(1)" };
    await updates.snapshot();
    assert.equal(await updates.open("download", value.compatible), false);
    assert.equal(await updates.open("release", value.latest), false);
  }
  value = { ...offer, platform: "Windows x64", downloadUrl: win };
  await updates.snapshot();
  assert.equal(await updates.open("download", "0.1.7"), true);
  assert.deepEqual(opened, [mac, offer.releaseUrl, win].map(url => [url, "_blank", "noopener,noreferrer"]));
});

test("one host read serves concurrent views and cannot overwrite a later action", async t => {
  let resolve!: (value: Response) => void;
  const held = new Promise<Response>(done => { resolve = done; });
  const calls: unknown[] = [];
  t.mock.method(globalThis, "fetch", async (url: string, options: RequestInit) => {
    const headers = new Headers(options.headers);
    assert.equal(headers.get("X-OpenDirector-Request"), "1");
    calls.push([url, options.method ?? "GET", options.body && JSON.parse(String(options.body))]);
    if (!options.method) return held;
    return Response.json({ ...offer, badge: !url.endsWith("skip") });
  });
  const first = updates.snapshot();
  const second = updates.snapshot();
  await updates.check();
  await updates.setAutomatic(false);
  await updates.skip("0.1.7");
  resolve(Response.json({ ...offer, badge: true }));
  assert.equal((await first).badge, false);
  assert.equal((await second).badge, false);
  assert.deepEqual(calls, [
    ["/api/updates", "GET", undefined],
    ["/api/updates/check", "POST", {}],
    ["/api/updates/automatic", "POST", { enabled: false }],
    ["/api/updates/skip", "POST", { version: "0.1.7" }],
  ]);
});
