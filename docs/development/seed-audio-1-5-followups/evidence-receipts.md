# Evidence receipts

Candidate code head `f4746ffa` on branch `feat/seed-audio-1-5-followups`;
this evidence adds no code. Target base `origin/main` `3a9bedec`. The
playback and connected-link captures were taken on `c299b554`; the later
commits change preset voice selection, dubbing-only legacy subtitle
retention, one browser assertion and the result-subtitle projection, none of
which change the captured surfaces. The legacy-subtitle task-switch captures
below were taken on `b8a0e3d1` and on `b984c3bc` with only that fix absent;
the legacy line-script caption capture was taken on `c4709e6c` and on
`f4746ffa`.

Live project `03052168-c90e-4bd7-a714-a95e2ab961ea` (`projects/配音版本测试`),
zh-CN, 1440×900. Read-only captures ran against the candidate API. Mutation
captures ran against a full copy of the project (`/tmp/od-apply-live`) so the
user's project was not changed. The "before" API served the candidate head with
only `blocking_version_jobs` reverted to the pre-candidate expression; it is not
a separate commit.

## Storage-required blocking

- `storage-required.png`, `storage-required-blocked.png`, `storage-blocked.webm`
- The model account had `accessKey`/`secretKey` removed, `bucket`/`region`
  intact. The dubbing composer showed the storage prerequisite and disabled
  submit; the disabled button's title carries the same message (native title
  tooltips are not captured in a screenshot). The API refused the request
  with `seed_audio_storage` before the provider call. Regression:
  `test_output_video_is_refused_before_submission_without_storage`,
  `test_a_playable_output_is_rejected_at_submission_without_storage`.

## Version apply

Controlled before/after on the same project data and the same node
`6982f627-28b7-44d0-8e13-6c2a6049b709` (5 versions, 23 side artifacts).

| | before | after |
|---|---|---|
| alert | `请先停止此节点未结束或待确认的任务。已生成的结果会保留。停止阻塞任务` | none |
| apply control | disabled | enabled |

- `version-apply-before.png` / `.webm`, `version-apply-after.png` / `.webm`
- `version-apply-selected.png`, `version-apply-done.png`,
  `version-apply-after-reload.png`, `version-apply-recorded.webm`
- Actual apply on the copy: page-link version job
  `9d960bc9-9b7d-5070-8969-6747c4afae26`, asset
  `2caf7c1c-7a4c-54ad-8724-318bb1ffe3b5`, replaced current asset
  `a2649178-84a0-54e8-a3a9-14671f7bb52e`. The dialog closed, the versions
  endpoint reported the new `currentAssetId`, and the value survived a reload.
- The blocking jobs in the "before" project were failed submissions with
  `recovery='review'`, `resumeAllowed=false`, no external task id. The candidate
  predicate no longer treats them as active.

## Legacy subtitle across a task switch

Isolated fixture (`creation_server.py`), two Vite servers: the candidate on
`b8a0e3d1` and `b984c3bc` (the same tree without the fix). No provider call.

- Fixture model `doubao-seed-audio-1-5-fixture` (kind `audio`, protocol
  `volcengine`, capability check disabled) exposes `text2audio`, `dubbing`
  and `separation`; the isolated project has one audio node whose settings
  and generation spec are dubbing.
- The script seeds `parameters.subtitleAssetId` on that spec through a
  `generationSpec.update` command, then opens the composer and switches the
  operation chip from `视频重配音` to `语音生成`.
- Before (`b984c3bc`): the autosave is rejected, the status reads
  `保存失败：请求字段无效，请检查必填项及字段格式。`, and the stored spec
  still has `taskType: "dubbing"` and the same `subtitleAssetId`. The server
  reason is "A subtitle asset applies to dubbing only".
- After (`b8a0e3d1`): the status returns to `已保存到本机`; the stored
  parameters have no `taskType` and no `subtitleAssetId`; after a reload the
  chip still reads `语音生成`.
- `legacy-subtitle-before-after.png`, `legacy-subtitle-before-rejected.png`,
  `legacy-subtitle-after-reload.png`, `legacy-subtitle-before.webm`,
  `legacy-subtitle-after.webm`

## Composer dubbing flyout and reference mention

Isolated fixture, candidate head `b8a0e3d1`, no provider call.

- `before-after-dubbing.png`: the before pane is the base tree (inline
  native selects and the line-script picker); the after pane was recaptured
  on `b8a0e3d1` and shows the `翻配设置` flyout with 原始语言, 目标语言 and
  the 结果字幕 choice (`生成目标语言字幕`).
- `reference-mention-without-input.png` / `reference-mention-with-input.png`:
  the same image node with no incoming edge and with one text edge. The
  footer shows the add control alone in the first and the `@` mention
  control beside it in the second (asserted in the capture).

## Legacy line script caption

Isolated fixture rooted at a copy of project `b9a883dc-8d3d-4e6d-af1c-c3768c5c8a7f`;
the live project was not modified. On the copy's head commit, the succeeded
dubbing job `a02fc2d2-ba61-527e-b6ec-e0e68652e5f5` (`targetLanguage` `ko`,
`sourceLanguage` `zh`) was given `execution.subtitleAssetId`
`e074be0e-71b1-5d55-9c96-2214bd223e88` (the project's Chinese source SRT),
and its `target_srt` result and the then-orphaned generated asset were
removed. No provider call was made.

- Both captures pause the player at the same `currentTime` 1 s; the transport
  reads `00:01` on both sides.
- Before (`c4709e6c`): the node shows `.cw-video-captions` with the text
  `哈喽，我是鲸鱼娘！` and `lang="ko"`, and the controls show one captions
  toggle with a subtitle label.
- After (`f4746ffa`): there is no caption element and no captions toggle.
- `legacy-line-script-caption-node-before.png` / `-node-after.png`, full
  canvases `legacy-line-script-caption-before.png` / `-after.png`, and the
  matching `.webm` recordings. The capture script asserts the seeded job has
  no `target_srt` result before recording either side.

## Connected public video link

Copy of the project, candidate API. The inherited presigned link was cleared
before recording so no signed URL appears in the artifacts.

- Link attached: `https://interactive-examples.mdn.mozilla.net/media/cc0-videos/flower.mp4`;
  trigger shows `interactive-examples.mdn.mozilla.net` as both its label and
  tooltip, with no query string.
- Before reloading, the script polls the project snapshot until the node's
  generation spec `parameters.videoUrl` holds the link; the same poll waits for
  the cleared state, so a reload is only taken after the save landed.
- Reload: the link and host label are still present.
- Remove: the trigger returns to `视频链接`, and the removal survives a reload.
- `connected-link-empty.png`, `connected-link-attached.png`,
  `connected-link-persisted.png`, `connected-link-cleared.png`,
  `connected-link-cleared-persisted.png`, `connected-link-save-reload-remove.webm`

## Live public-link dubbing job

Node `6982f627-28b7-44d0-8e13-6c2a6049b709`, job
`9d960bc9-9b7d-5070-8969-6747c4afae26`, status `succeeded`. The run used a
speech clip in object storage addressed by a presigned URL (not printed or
committed).

- Result asset `2caf7c1c-7a4c-54ad-8724-318bb1ffe3b5`: 776,873 bytes,
  6.066 s, H.264 + AAC. Committed as `dubbed-output.mp4`
  (SHA-256 `f4bea5968297b2345b09c71d0dbfa4ad1e55b780902c58fc4c12b1a4328c23df`).
- Matching target SRT: `dubbed-output.srt`.
- Playback in the version dialog (`page-link-playback.png` / `.webm`):
  `currentTime` 1.44 s of `duration` 6.066 s, `paused=false`.

## Seed Audio registered voice and audible TTS

Job `fba1a72b` on node `b7873f72-479c-48c3-8fa7-46f6d1cdb205`
(`⑤ 固定音色 · 注册自有音色`), task `text2audio`, status `succeeded`.

- Voice: `file-v-20261207225828-8xphz` (registered file voice, library name
  `课堂演示音色`).
- Prompt: `用温和亲切的女声朗读：“这是注册自有音色的复用演示。”`
- Result asset `76da017c-b0f5-5f40-8cc1-aec2c4b8b506`, MP3, 63,829 bytes,
  2.638 s, SHA-256
  `1c08fefaacb16c3994ff2db020dee198edc05c70c461fd5f8bb36e559dd75de9`.
  Committed as `voice-library-tts.mp3`.
- UI: the voice picker preselects `课堂演示音色`; the library panel lists the
  account's registered voice. In-page playback reached 1.59 s of a 2.59 s
  player duration in `voice-library-tts-playing.png` / `.webm`, and 1.35 s in
  the node-only `voice-library-tts-node.png` / `voice-library-tts-playing-node.png` /
  `voice-library-tts-node.webm`. Also `voice-library-selected.png` and
  `voice-library-panel.png`.

## Quoted speech

Job `6ac29524` on node `606c8d91-fdb1-4b1c-bbb3-6346c7006c2d`
(`② 图片参考生音频`), task `text2audio`, status `succeeded`, voice auto-assigned.

- Prompt: `看着这张手绘图，用温暖、亲切的女声说：“欢迎来到 OpenDirector 的课堂。”背景是安静的室内。`
- Quoted speech extracted by the provider integration:
  `欢迎来到 OpenDirector 的课堂。`
- Result asset `4478673b-794e-5dc4-9dc4-40fd8b7f1510`, MP3, 74,696 bytes,
  3.318 s, SHA-256
  `ceff9417f0c6c6236c2bae50cbfb7975dadab388f41ce852dfa1b53d849934ba`.
  Committed as `quoted-speech.mp3`.
- In-page playback reached 1.61 s of a 3.28 s player duration in
  `quoted-speech-playing.png` / `quoted-speech.webm`, and 1.34 s in the
  node-only `quoted-speech-node.png` / `quoted-speech-playing-node.png` /
  `quoted-speech-node.webm`. Also `quoted-speech-prompt.png`.

## Version history dialog

- The 5 node versions and 23 side artifacts (target SRT, source SRT, audio
  track) render in separate sections; the dialog resizes with the corner
  handle (`version-history-artifacts-after.png` / `.webm`).
- Double-clicking a media player inside a version card no longer triggers apply
  (the dialog stays open); double-clicking the card itself still applies by
  design. Regression `node_versions.mjs` asserts the dialog stays open after a
  double-click on the video and audio players.
