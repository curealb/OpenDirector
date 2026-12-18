import assert from "node:assert/strict";
import test from "node:test";
import { promptOptimizationNoticeKeys } from "../../../apps/web/src/features/canvas/promptOptimization.ts";
import { translate } from "../../../apps/web/src/i18n/messages.ts";

test("video frame fallback surfaces localized video and audio notices", () => {
  const keys = promptOptimizationNoticeKeys({
    audioOmitted: true,
    videoOmitted: true,
  });
  assert.deepEqual(keys, [
    "generation.optimize.doneVideoOmitted",
    "generation.optimize.doneAudioOmitted",
  ]);
  assert.match(translate("en-US", keys[0]), /sampled frames/i);
  assert.match(translate("zh-CN", keys[0]), /抽样帧/);
  assert.match(translate("en-US", keys[1]), /audio/i);
  assert.match(translate("zh-CN", keys[1]), /音频/);
});

test("full video leaves only an audio omission notice", () => {
  assert.deepEqual(
    promptOptimizationNoticeKeys({ audioOmitted: true, videoOmitted: false }),
    ["generation.optimize.doneAudioOmitted"],
  );
  assert.deepEqual(
    promptOptimizationNoticeKeys({ audioOmitted: false, videoOmitted: false }),
    [],
  );
});
