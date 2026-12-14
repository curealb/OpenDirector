import assert from "node:assert/strict";
import test from "node:test";
import {
  linkHost,
  linkTitle,
} from "../../../apps/web/src/features/canvas/videoLinkLabel.ts";

test("a link chip names its host without exposing the signed query", () => {
  const signed = "https://bucket.example.com/clip.mp4?token=private";
  assert.equal(linkHost(signed), "bucket.example.com");
  assert.equal(linkTitle(signed, "视频链接"), "bucket.example.com");
});

test("an unset or unreadable link falls back to the localized label", () => {
  assert.equal(linkTitle(undefined, "视频链接"), "视频链接");
  assert.equal(linkTitle("not a URL", "视频链接"), "视频链接");
});
