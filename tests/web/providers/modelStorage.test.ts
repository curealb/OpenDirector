import assert from "node:assert/strict";
import test from "node:test";
import { mergeLoadedStorage } from "../../../apps/web/src/features/providers/modelStorage.ts";

test("a late storage read does not overwrite values the user already typed", () => {
  const typed = {
    accessKey: "typed-access",
    secretKey: "typed-secret",
    bucket: "typed-bucket",
    region: "typed-region",
  };
  assert.deepEqual(
    mergeLoadedStorage(typed, { bucket: "stored-bucket", region: "stored-region" }),
    typed,
  );
});

test("a late storage read fills only the fields the user left blank", () => {
  const empty = { accessKey: "", secretKey: "", bucket: "", region: "" };
  assert.deepEqual(
    mergeLoadedStorage(empty, { bucket: "stored-bucket", region: "stored-region" }),
    { ...empty, bucket: "stored-bucket", region: "stored-region" },
  );
});
