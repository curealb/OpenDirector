import test from "node:test";
import assert from "node:assert/strict";
import { maskSecrets } from "../../../apps/web/src/features/canvas/secretText.ts";

const masked = (text: string, secret: string) => {
  const shown = maskSecrets(text);
  assert.ok(!shown.includes(secret), `${secret} still visible in: ${shown}`);
  return shown;
};

test("vendor-style prefixes are masked without a vendor list", () => {
  assert.equal(
    masked("地址 https://api.imagegen-demo.com/v1 ，key 是 sk-ODLEAK7f3a9c2e1b4d8f6a0c5e9b2d7f1a3c8e",
      "ODLEAK7f3a9c2e1b4d8f6a0c5e9b2d7f1a3c8e"),
    "地址 https://api.imagegen-demo.com/v1 ，key 是 sk-O…3c8e");
  assert.equal(masked("用这个 ak-9Xq2Lm7Pz4Rt8Vw1Yb6Nc3Kd5", "9Xq2Lm7Pz4Rt8Vw1Yb6Nc3Kd5"), "用这个 ak-9…3Kd5");
  masked("AK-7Hq2Lm9Pz4Rt8Vw1Yb6Nc3Kd", "7Hq2Lm9Pz4Rt8Vw1Yb6Nc3Kd");
  masked("token r8_Qm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5 works", "Qm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5");
  masked("sk-ant-api03-Qm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5Fh0Gs-xyz_AA", "Qm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5Fh0Gs");
});

test("long mixed-case keys are masked even with the prefix glued on", () => {
  masked("AKLTx7Qm2Pz9Lr4Vt8Wy1Bn6Ck3Dj5Fh", "x7Qm2Pz9Lr4Vt8Wy1Bn6Ck3Dj5");
  masked("LTAI5tQm2Pz7Lr4Vt8Wy1Bn6Ck", "5tQm2Pz7Lr4Vt8Wy1Bn6");
  masked("AIzaSyQm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5Fh0GsAbc", "SyQm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5");
});

test("a key named in the sentence is masked whatever its shape", () => {
  assert.equal(masked("方舟的 key 是 3f2a9c1e-7b4d-4e8a-9c5b-1d2e3f4a5b6c", "7b4d-4e8a-9c5b"),
    "方舟的 key 是 3f2a…5b6c");
  masked("SK: 9f8e7d6c5b4a39281706f5e4d3c2b1a0", "7d6c5b4a39281706f5e4d3c2b1a0");
  masked("密钥：abcdef0123456789.QWERTY", "0123456789");
  masked("Authorization: Bearer abcdefghijklmnop1234", "abcdefghijklmnop1234");
  assert.equal(
    maskSecrets("AK: AKLTx7Qm2Pz9Lr4Vt8Wy1Bn6Ck3Dj5Fh SK: Tk9Qm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5Fh0Gs"),
    "AK: AKLT…j5Fh SK: Tk9Q…h0Gs");
  assert.equal(maskSecrets("the key is 3f2a9c1e-7b4d-4e8a-9c5b-1d2e3f4a5b6c"), "the key is 3f2a…5b6c");
  assert.equal(maskSecrets("SK: wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"), "SK: wJal…EKEY");
  assert.equal(maskSecrets("https://api.test/v1?api_key=Qm2Pz7Lr4Vt8Wy1Bn6Ck3Dj5"), "https://api.test/v1?api_key=Qm2P…3Dj5");
});

test("a key glued to a URL is still masked", () => {
  assert.equal(
    maskSecrets("地址https://api.imagegen-demo.com/v1，sk-ODLEAK7f3a9c2e1b4d8f6a0c5e9b2d7f1a3c8e"),
    "地址https://api.imagegen-demo.com/v1，sk-O…3c8e");
  for (const url of ["https://api.x.com/v1,", "(https://api.x.com/v1)", "api.x.com/v1/", "https://api.x.com/v1;"])
    assert.equal(maskSecrets(`${url}sk-ODLEAK7f3a9c2e1b4d8f6a0c5e9b2d7f1a3c8e`), `${url}sk-O…3c8e`);
});

test("IDs, hashes, paths and ordinary words stay readable", () => {
  for (const text of [
    "把资产 3f2a9c1e-7b4d-4e8a-9c5b-1d2e3f4a5b6c 放到画布上",
    "deadbeef-1234-4e8a-9c5b-1d2e3f4a5b6c",
    "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "https://cdn.example.com/projects/demo/IMG_20240101_123456.jpg",
    "/Users/me/Documents/OpenDirector/agent-runs/conversation.json",
    "用 image-generation-pipeline 跑一下 cgt-20250331175019-68d9t",
    "sk-abc 太短了，monkey: bananas",
    "Please summarize the storyboard for scene twelve.",
    "9f8e7d6c5b4a39281706f5e4d3c2b1a0",
    "https://drive.google.com/file/d/1A2bC3dE4fG5hI6jK7lM8nO9pQrStUv/view",
    "youtube.com/playlist?list=PLx0sYbCqOb8TBPRdmBHs5Iftvv9TPboYG",
    "https://cdn.test/a.png?sig=Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXyZ&v=2",
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2",
    "the key issue is image-generation-pipeline-version",
    "the key is image-generation-pipeline-version",
    "key: /Users/me/Documents/OpenDirector/2024",
  ]) assert.equal(maskSecrets(text), text);
});

test("a megabyte of hyphenated text renders without overflowing the stack", () => {
  const text = "ab-" + "a-".repeat(500_000);
  assert.equal(maskSecrets(text), text);
});

test("long dotted runs are scanned in linear time", () => {
  const start = performance.now();
  for (const text of ["a.".repeat(50_000), "v1.2.3-rc.4".repeat(3_000), "abc.def-".repeat(125_000)])
    assert.equal(maskSecrets(text), text);
  assert.ok(performance.now() - start < 1_000);
});

test("a key cut short by the 48-character conversation title is still masked", () => {
  const title = "key 是 sk-ODLEAK7f3a9c2e1b4d8f6a0c5e9b2d7f1a3c8e。帮我试一下".slice(0, 48).split("\n")[0];
  assert.ok(!maskSecrets(title).includes("ODLEAK7f3a9c"));
});
