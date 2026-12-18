# Seed Audio 1.5 user journey and canvas design

This document defines how Seed Audio 1.5 is used from the canvas and the agent.
It accompanies the adapter probe in
[`seed-audio-1-5-probe.md`](seed-audio-1-5-probe.md) and the implementation in
`seed_audio.py`, `reference_inputs.py` and the canvas audio composer.

## 1. User journey

| Step | User goal | Canvas behaviour | Failure and recovery |
| --- | --- | --- | --- |
| Input | Choose the picture and voice material | Add an audio node; connect at most one video, one image or up to six audio references, or paste a public video link; type the spoken lines in quotes | The combinations the service rejects (image with audio or video, dubbing with extra audio) are refused with a bilingual message before a job is created |
| Decide | Pick the operation and language | Audio operation select: 语音生成 / 视频重配音 / 分轨; dubbing shows target and source language plus a result-subtitle choice (target-language subtitles on by default); text/voice generation shows a preset editor and "可播放配音成片" when a video is referenced | A missing target language or a voice on dubbing is refused at the spec boundary |
| Generate | Start one job | `generation.submit` stores the concrete input snapshot (operation, languages, subtitle, voice, output video) with the job | A rejected submission leaves a readable issue in the node; the draft stays editable |
| Review | See every result in one place | The node shows the playable video when the result is video; the version badge opens the history dialog; returned side artifacts (SRT and JSONL) are listed under "附件产物" with per-file preview; a dubbing job that declined subtitles attaches none | A failed download keeps the job in recovery/review instead of inventing a result |
| Adopt | Make a result the node's current output | "应用到当前节点" restores the job's prompt, references and parameters; side artifacts cannot replace the primary output | An unfinished job blocks application and offers to stop it |
| Continue | Reopen and keep working | Jobs, results, languages and provenance persist in the project snapshot; the timeline can take the independent track or the playable video | Reopening the same project shows the same artifacts and their producing job |

## 2. Canvas prototype (walkable)

### Account setup

The `ark-content` preset uploads video and subtitle inputs to a TOS bucket the
provider can read. The model-service form shows an **Object storage** section
(Access Key, Secret Key, Bucket, Region) for this model. Filling all four
enables video dubbing, video references and playable re-voice uploads; speech
generation works without it. Reopening the service loads the saved bucket and
region, and blank key fields keep the stored credentials.

1. **Audio node composer** — a Seed Audio service shows the operation select.
   - `视频重配音` reveals target language, optional source language, a public
     video link and a result-subtitle choice.
   - `分轨` hides languages and voices.
   - `语音生成` shows the voice input with the measured preset list and a
     "可播放配音成片" toggle when a video is connected; connected image,
     audio and video nodes become references for the same operation.
2. **Result card** — an audio node whose current asset is a video renders a
   playable video card instead of a waveform, with a duration reported back to
   the node metadata.
3. **Version history** — the dialog lists versions (the primary result and
   matching-kind tracks), the current result first; only the primary result can
   be applied. Each row is labelled by role, track or subtitle scope and target
   language. A footer button opens the non-adoptable side artifacts, each
   expanding to its SRT/JSONL text.
4. **Timeline** — the independent track or dubbed video can be placed and
   reused like any other canvas result.

## 3. Project workflow

- One video node can produce several language jobs. Each job records
  `targetLanguage` on its results, and every version of the audio node shows
  the language, so 英语 / 日本語 / 한국어 versions remain distinguishable.
- Subtitles are stored as ordinary project assets with provenance linking back
  to the job. They are deliberately not adoptable node versions (a subtitle is
  not an audio output), which is why the version list and the version badge
  both exclude them while the artifacts panel exposes them.
- Reopening a project reconstructs the same jobs, results and asset provenance
  without calling the provider again.
- A language version can be retried independently; a retry creates a new job
  and a new set of versions instead of mutating the earlier outcome.

## 4. Verification notes

- The version list and the version badge use the same filter; a 4-version node
  with four subtitles shows badge 4, dialog "共 4 个版本" and
  "附件产物（4）".
- The English UI was checked with a browser `en-US` locale: the dialog reads
  "Side artifacts (4)" and each subtitle row shows "Target subtitles ·
  English".
- Target and source SRT files for the acceptance video each contain six cues,
  with the last cue ending at 19.775 s in the 19.8 s film.
- A subtitle outside the video is refused locally and shown as an input
  failure with the same specific guidance in both locales, not as a generic
  provider failure.
- If the video downloads but one sibling artifact does not, retrying the job
  resumes the primary and the recorded sibling locators without resubmitting
  the provider request; the recovered artifacts are saved beside the primary.
- Automated coverage: `tests/audioTask.test.ts`, `tests/backendRules.test.ts`,
  `tests/artifactLabel.test.ts`, `tests/generationFailureText.test.ts`,
  `tests/test_generation_errors.py`, `tests/test_result_artifacts.py`,
  `tests/test_seed_audio.py` and `tests/test_agent_seed_audio.py`.
