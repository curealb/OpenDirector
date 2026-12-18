# Seed Audio 1.5 canvas follow-ups: visual evidence

- Base: `13f68426` (this branch's original base); target base `origin/main` `3a9bedec`
- Candidate code: `f4746ffa` (`feat/seed-audio-1-5-followups`); the evidence commits add no code. The comparisons were captured on candidate commits between `d711b3c2` and `0de42987`; later code commits add the tooltip host fix, the dead-pipeline removal, preset voice selection, dubbing-only legacy subtitle retention, the version double-click guard and the result-subtitle projection fix. The playback and connected-link captures were taken on `c299b554`; none of the later commits change those surfaces. The legacy-subtitle task-switch captures below were taken on `b8a0e3d1` and on its pre-fix parent `b984c3bc`; the legacy line-script caption capture was taken on `c4709e6c` and on `f4746ffa`.
- Project: `03052168-c90e-4bd7-a714-a95e2ab961ea` ("Untitled canvas")
- Capture: Chromium, zh-CN, same project and backend for both sides; comparison composites from 1440 x 900 screenshots, workflow recording 1280 x 800, video-link recording 1280 x 720. Machine-readable per-job receipts: [evidence-receipts.md](seed-audio-1-5-followups/evidence-receipts.md).

The "before" column runs the base tree; the "after" column runs the candidate. The dubbing and subtitle-node captures use the same nodes in both trees.

## Dubbing settings

Before, the composer shows native selects for operation, target and source language, and a line-script picker, all inline. After, the operation is a compact chip and a hover flyout keeps the source and target languages with bare language names, and replaces the line-script picker with an on-by-default result-subtitle choice (captured on the candidate head `b8a0e3d1`; the before pane is the base tree). The request asks only for target-language SRT and JSONL tracks; turning the choice off sends no subtitle request and the result carries no subtitle file. A line script stored by an earlier job stays in the generation spec for compatibility but is not rendered as a result subtitle: the node shows only the target SRT the job returned. The backend still rejects a spec that names a generated source transcript with `audio_subtitle_source`.

![Dubbing settings before and after](seed-audio-1-5-followups/before-after-dubbing.png)

## Public video link

Before, the composer only accepts a connected video node. After, a video-link chip opens a field for a public http(s) URL: direct media links are read by Ark, and page links are fetched by the service and re-hosted; intranet and local files stay on the connected-video path.

![Public video link before and after](seed-audio-1-5-followups/before-after-video-link.png)

## Dubbing captions

Before, a dubbing result plays the video without its target SRT. After, the returned target subtitle is overlaid on the playable video, and the controls expose a captions toggle; the recording opens the caption and hides it again.

![Dubbing captions before and after](seed-audio-1-5-followups/before-after-captions.png)

## Legacy line script is not a result subtitle

A dubbing job can carry a line script that fixed its spoken lines while
returning no target SRT. The result node must not show that script as the
translation: only the returned `target_srt` is projected as captions.

The isolated copy seeds a succeeded dubbing job (`targetLanguage` `ko`,
`sourceLanguage` `zh`) with the project's Chinese source SRT as the line script
and no returned target SRT. Before, the node overlays the Chinese line
("哈喽，我是鲸鱼娘！") and the caption track carries `lang="ko"`, so the
original text is presented as the Korean result; after, the node has no caption
track and no captions toggle. No provider call is made and the source project
is untouched.

| Before | After |
|---|---|
| ![Source line script shown as the result caption](seed-audio-1-5-followups/legacy-line-script-caption-node-before.png) | ![No result caption](seed-audio-1-5-followups/legacy-line-script-caption-node-after.png) |

[Before recording](seed-audio-1-5-followups/legacy-line-script-caption-before.webm) · [After recording](seed-audio-1-5-followups/legacy-line-script-caption-after.webm)

Full canvases: [before](seed-audio-1-5-followups/legacy-line-script-caption-before.png) · [after](seed-audio-1-5-followups/legacy-line-script-caption-after.png).

## Seed Audio voice

Before, a Seed Audio speech node has no voice control. After, the composer exposes the six Ark presets, the account's registered voices and the entry to the shared voice library; the selected voice is named on the chip.

![Seed Audio voice before and after](seed-audio-1-5-followups/before-after-voice.png)

## Composer reference mention

The mention entry point appears only when the node has incoming references. With no incoming reference the footer shows the add control alone; after connecting a reference, the `@` mention control appears beside it.

| Without an incoming reference | With an incoming reference |
|---|---|
| ![No mention entry](seed-audio-1-5-followups/reference-mention-without-input.png) | ![Mention entry](seed-audio-1-5-followups/reference-mention-with-input.png) |

Both stills are from the isolated fixture, candidate head `b8a0e3d1`, with the same image node; the second project adds a text edge.

## Imported subtitle node

Before, selecting an imported SRT text node also opens an agent generation composer whose result would replace the fixed subtitle. After, the node keeps its text window and inline editing but no generation composer.

![Imported subtitle node before and after](seed-audio-1-5-followups/before-after-subtitle-node.png)

## Live public-link dubbing job

The link path was exercised against the provider, not only the mocked transport. A six-second speech clip was uploaded to object storage, a presigned URL was pasted into the link field, and the job completed: node `6982f627-28b7-44d0-8e13-6c2a6049b709`, job `9d960bc9-9b7d-5070-8969-6747c4afae26`, status `succeeded`. The result is a dubbed video with the English target SRT overlaid ("I'm Whale Girl!"), and the composer chip names the link host without exposing the signed URL.

![Public-link dubbing job succeeded](seed-audio-1-5-followups/link-job-success.png)

The actual output is committed for direct review: [dubbed-output.mp4](seed-audio-1-5-followups/dubbed-output.mp4) (776,873 bytes, 6.066 s, H.264 video + AAC audio) and the matching [dubbed-output.srt](seed-audio-1-5-followups/dubbed-output.srt). The player overlays that returned target SRT on the dubbed video; [the playback recording](seed-audio-1-5-followups/page-link-playback.webm) pauses at 1.44 s of 6.066 s with `paused=false`. The connection for this run had complete object storage configured, so the artifacts show the dubbed audio/video and target subtitles, not the no-storage path.

Earlier direct-link attempts failed with `InvalidParameter`; a direct probe of the provider showed the cause was "No speech was detected in the input audio" in the test clips, not a URL-policy rejection. The successful job above uses a clip with speech.

## Seed voice library

The library entry under a Seed Audio voice is read-only: the six Ark presets, the account's registered voices, and a list of the voices that already exist. Create is disabled for this provider, and there is no upload, delete or preview action. The library lists the registered file voice (`课堂演示音色`) beside the presets.

![Seed Audio voice library](seed-audio-1-5-followups/seed-voice-library.png)

The voice picker preselects that registered voice on its node, and the matching
TTS job (`fba1a72b`, prompt `用温和亲切的女声朗读：“这是注册自有音色的复用演示。”`)
produced a 2.638 s MP3, committed as
[voice-library-tts.mp3](seed-audio-1-5-followups/voice-library-tts.mp3). The
in-page player reached 1.59 s of 2.59 s in
[the selection recording](seed-audio-1-5-followups/voice-library-tts.webm) and
1.35 s in the
[player-only recording](seed-audio-1-5-followups/voice-library-tts-node.webm).

A quoted-speech run (`6ac29524`, node `② 图片参考生音频`) keeps the instruction
`看着这张手绘图，用温暖、亲切的女声说：“欢迎来到 OpenDirector 的课堂。”背景是安静的室内。`
and returns the 3.318 s
[quoted-speech.mp3](seed-audio-1-5-followups/quoted-speech.mp3); the player
reached 1.61 s of 3.28 s in
[quoted-speech.webm](seed-audio-1-5-followups/quoted-speech.webm) and 1.34 s in
[quoted-speech-node.webm](seed-audio-1-5-followups/quoted-speech-node.webm).

## Version history artifacts

A dubbing node's history keeps non-result outputs beside the versions instead of folding them into the primary list. Expanding the artifact section shows the returned target subtitle tracks (SRT and JSONL) separately from the dubbing versions; a job that declined result subtitles has no subtitle artifacts.

![Version history side artifacts](seed-audio-1-5-followups/version-artifacts.png)

## Output-video storage prerequisite

With a Seed Audio service that has no object storage, selecting a video source, switching the audio node to speech generation, and enabling the playable output shows the prerequisite note and disables submit:

![Output video storage prerequisite](seed-audio-1-5-followups/storage-required.png)

The disabled submit button carries the same message as its title text; the still shows the note and the disabled submit (native title tooltips are not part of a screenshot):

![Blocked submit with the storage message](seed-audio-1-5-followups/storage-required-blocked.png)

The capture script asserted that the note reads `合成输出成片需要配置对象存储；请先在服务设置中配置，或关闭此选项。` and that the submit button is disabled before saving the screenshots. The service used a copied workspace with the Seed Audio service's `storage` block removed; the original account data was not modified.

## Fullscreen exit

The recording enters caption-frame fullscreen with captions on, hides the captions, then clicks exit; the script asserts `document.fullscreenElement === null` afterwards and saves the two stills.

[Fullscreen exit recording](seed-audio-1-5-followups/fullscreen-exit.webm)

[Captions with frame fullscreen](seed-audio-1-5-followups/fullscreen-captions.png) · [After exit](seed-audio-1-5-followups/fullscreen-exited.png)

## Legacy subtitle across a task switch

A node saved as dubbing can still carry a legacy `subtitleAssetId` in its generation spec. Switching the operation chip to speech generation must drop it: the server accepts a subtitle asset only with a dubbing task. On the isolated fixture, the project starts with a dubbing spec that holds a subtitle asset; the operation chip is switched from `视频重配音` to `语音生成`, and the autosave outcome is compared between the pre-fix candidate (`b984c3bc`, the same tree with `b8a0e3d1` absent) and the candidate.

Before, the full-replacement spec update re-sent `subtitleAssetId` with the non-dubbing task; the server rejected it with "A subtitle asset applies to dubbing only" and the composer showed `保存失败：请求字段无效，请检查必填项及字段格式。`; the stored spec stayed dubbing. After, the field is omitted, the save reads `已保存到本机`, the stored parameters have no `taskType` or `subtitleAssetId`, and the chip is still `语音生成` after a reload. No provider call is made; the fixture model is `doubao-seed-audio-1-5-fixture` (protocol `volcengine`, capability check disabled).

![Legacy subtitle task switch before and after](seed-audio-1-5-followups/legacy-subtitle-before-after.png)

[Before: save rejected](seed-audio-1-5-followups/legacy-subtitle-before-rejected.png) · [After: chip still speech generation after reload](seed-audio-1-5-followups/legacy-subtitle-after-reload.png)

[Before recording](seed-audio-1-5-followups/legacy-subtitle-before.webm) · [After recording](seed-audio-1-5-followups/legacy-subtitle-after.webm)

## Result subtitles and composer follow-ups

Captured on the follow-up candidate that merges `3a9bedec`, on the project above, Chromium, zh-CN, 1440 x 900.

### Dubbing result subtitles

The dubbing flyout keeps source and target language and adds a result-subtitle choice, on by default. Choosing "不生成字幕" leaves the result without a subtitle file while burned-in subtitles stay in the frames; the choice survives a reload.

![Result subtitles on](seed-audio-1-5-followups/dubbing-result-subtitles-on.png) · [Result subtitles off](seed-audio-1-5-followups/dubbing-result-subtitles-off.png) · [After reload](seed-audio-1-5-followups/dubbing-result-subtitles-persisted.png)

[Result-subtitle recording](seed-audio-1-5-followups/dubbing-result-subtitles.webm): open the dubbing flyout, switch result subtitles off, reload, reopen the node, and switch them back on.

### Composer footer

Each measured footer is 614 px wide. Re-applying the previous CSS in the live page reproduces the wrap: the voice control and the reference control drop to a second row. With the candidate, the provider name truncates to 180 px and the voice control drops its "音色库" prefix inside the 660 px container, so every control stays on one row.

Default voice: [before](seed-audio-1-5-followups/footer-two-rows-default.png) · [after](seed-audio-1-5-followups/footer-one-row-default.png)

Chosen voice: [before](seed-audio-1-5-followups/footer-two-rows-voice.png) · [after](seed-audio-1-5-followups/footer-one-row-voice.png)

### Video-link typography

Before, the generic `.cw-popover input { font: inherit }` gave the link input the 16 px browser UI size. After, the scoped panel rules restore 12 px for the input and actions beside the 11 px hint and 12 px title and trigger.

[Before](seed-audio-1-5-followups/video-link-fonts-before.png) · [After](seed-audio-1-5-followups/video-link-fonts-after.png)

### Version history apply without in-flight work

A failed dubbing job whose remote outcome is known no longer counts as blocking.
The before side is the candidate head with only the `blocking_version_jobs`
predicate reverted. On the same project and node it shows the blocking alert and
disables apply; the candidate shows no alert, enables apply, and lists five
versions plus 23 side artifacts.

| Before | After |
|---|---|
| ![Version apply blocked](seed-audio-1-5-followups/version-apply-before.png) | ![Version apply enabled](seed-audio-1-5-followups/version-apply-after.png) |

The apply itself was then exercised on a full project copy: applying the
page-link version `9d960bc9` replaced the current asset, the dialog closed, and
the new current asset survived a reload
([recording](seed-audio-1-5-followups/version-apply-recorded.webm),
[after reload](seed-audio-1-5-followups/version-apply-after-reload.png)). The
dialog double-click guard is covered by `node_versions.mjs`; double-clicking the
video or audio player inside a card no longer applies and the dialog stays open.

### Public video link persistence

On the project copy, a public link was attached, reloaded, cleared, and reloaded
again. The composer chip and its tooltip name only the host
(`interactive-examples.mdn.mozilla.net`), the link survives the first reload,
and after removal the chip returns to `视频链接` and stays empty. The capture
waits for the node's generation spec to record the link, or its removal, before
each reload so the assertion is on persisted state.

![Link attached](seed-audio-1-5-followups/connected-link-attached.png) ·
![Link after reload](seed-audio-1-5-followups/connected-link-persisted.png) ·
![Link cleared](seed-audio-1-5-followups/connected-link-cleared.png) ·
![Link cleared after reload](seed-audio-1-5-followups/connected-link-cleared-persisted.png)

[Save / reload / remove recording](seed-audio-1-5-followups/connected-link-save-reload-remove.webm)

## Workflow recording

The recording uses the candidate build and the project above. It selects an audio node and opens the voice menu, opens the dubbing flyout, selects the imported subtitle node (no generation composer), reloads the page, and reopens the audio node to show the saved voice selection.

[Workflow recording](seed-audio-1-5-followups/workflow.webm)

The second recording opens the public video-link field and shows the dubbing caption overlay in fullscreen, then toggles it off and on. The link-driven job itself is shown in the live job section above.

[Video link and captions recording](seed-audio-1-5-followups/video-link-captions.webm)
