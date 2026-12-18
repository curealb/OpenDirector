import assert from "node:assert/strict";
import test from "node:test";
import { cueAt, parseSrt } from "../../../apps/web/src/features/canvas/subtitles.ts";

test("an SRT file becomes ordered, timed cues", () => {
  const cues = parseSrt(
    [
      "2",
      "00:00:03,500 --> 00:00:05,000",
      "Second line",
      "",
      "1",
      "00:00:00,500 --> 00:00:02,000",
      "Hello, I'm Whale Girl!",
      "",
    ].join("\n"),
  );
  assert.deepEqual(cues, [
    { start: 0.5, end: 2, text: "Hello, I'm Whale Girl!" },
    { start: 3.5, end: 5, text: "Second line" },
  ]);
});

test("a BOM, CRLF, millisecond dots and multi-line text are accepted", () => {
  const cues = parseSrt(
    "﻿1\r\n00:01:02.25 --> 00:01:04.008\r\n第一行\r\nsecond line\r\n",
  );
  assert.deepEqual(cues, [
    { start: 62.25, end: 64.008, text: "第一行\nsecond line" },
  ]);
});

test("a malformed block is skipped without dropping the rest", () => {
  const cues = parseSrt(
    [
      "1",
      "not a timing line",
      "orphan text",
      "",
      "2",
      "00:00:01,000 --> 00:00:02,000",
      "Kept",
      "",
      "3",
      "00:00:05,000 --> 00:00:05,000",
      "Empty duration",
    ].join("\n"),
  );
  assert.deepEqual(cues, [{ start: 1, end: 2, text: "Kept" }]);
});

test("cueAt follows playback time and picks the newest overlap", () => {
  const cues = parseSrt(
    [
      "1",
      "00:00:00,000 --> 00:00:04,000",
      "Long cue",
      "",
      "2",
      "00:00:02,000 --> 00:00:03,000",
      "Overlapping cue",
    ].join("\n"),
  );
  assert.equal(cueAt(cues, 0.5)?.text, "Long cue");
  assert.equal(cueAt(cues, 2.5)?.text, "Overlapping cue");
  assert.equal(cueAt(cues, 3)?.text, "Long cue");
  assert.equal(cueAt(cues, 3.9)?.text, "Long cue");
  assert.equal(cueAt(cues, 4), undefined);
  assert.equal(cueAt([], 1), undefined);
  assert.equal(cueAt(cues, -1), undefined);
});
