# Seed Audio 1.5 live probe

Model `doubao-seed-audio-1-5-261128` (Ark Content Generation API). These facts were
measured against the live service on 2026-12-03 with a real Ark key before the
adapter contract was written; the values decide the base URL, the accepted
transports and the result parsing.

## Measured facts

| # | Question | Method | Result |
| --- | --- | --- | --- |
| 1 | Which base URL serves the model? | `POST {base}/contents/generations` with a text-only body on both bases | `https://ark.cn-beijing.volces.com/api/v3` → 200. `/api/plan/v3` → 404 `UnsupportedModel`. One key reaches both bases, but only `/api/v3` serves this model. |
| 2 | Is an inline video reference accepted? | 3 s / 640×360 / 51 KB mp4 as `data:video/mp4;base64,…` with `role: dubbing_video` | 400 `InvalidParameter.UnsupportedInput`: `base64 data URLs are not supported for video_url`. Video input needs a URL the service can fetch. |
| 3 | Is an inline audio reference accepted? | 2.9 s mp3 as `data:audio/mp3;base64,…` with `role: reference_audio` | 200 in 16.4 s. `data:audio/mpeg` is rejected (`supported audio subtypes: wav, mp3`); the subtype must be `mp3` or `wav`. |
| 4 | Is the call synchronous? | Wall clock on every request | Yes: text 8.5–10.3 s, audio reference 16.4 s, separation 16.5 s. No task id, only the response `id`. |
| 5 | What does a text request return? | Full response dump | `{id, model, content:{audios:[{url}]}, output_format, audio_config, created, usage:{duration_ms, final_duration_ms}}`. Artifacts are signed TOS URLs valid for 24 h. |
| 6 | What does a separation request return? | Same prompt-free body | 400 `MissingParameter` on `content[].text`: an audio operation still needs a prompt. With a prompt: 200 and `content.audios` holds one entry per track, each with `url`, `description` and `type` (`speaker`, `bgm`). |
| 7 | Files API (`purpose=voice`) | — | Not probed. It is only needed for uploading a custom voice, which this adapter release does not expose. |
| 8 | Is an inline `data:image/png` reference accepted? | 768×768 PNG as `data:image/png;base64,…` with `role: reference_image` | Yes, 200. The artifact follows the image's mood; `image_url` cannot be combined with `audio_url` or `video_url` (`InvalidParameter: image_url reference cannot be combined with audio_url or video_url`). |
| 9 | Does a reference request need the spoken line in the prompt? | Same body with and without a quoted line | Yes. `“欢迎来到 OpenDirector 的声音实验室。”` succeeds; an instruction such as `用温暖的女声说一句欢迎` fails with `SpeechContentNotSpecifiedByPrompt`. The composer therefore has to state the line itself, not only the delivery. |
| 10 | Is `output_format=wav` really served? | `output_format: wav` + `sample_rate: 44100`, downloaded 399302 bytes | Yes. The URL serves `pcm_s16le`, 44100 Hz, 2 channels; the response echoes `output_format: wav` and `audio_config: {sample_rate: 44100}`. |
| 11 | Does every published sample rate come back? | One request per rate, downloaded and probed with `ffprobe` | Yes. 8000/16000/24000/32000/44100/48000 all return mp3 with the requested `sample_rate` (26376 / 31092 / 40224 / 43224 / 55008 / 60904 bytes). The response omits `audio_config` when the caller sends no rate, and the artifact is then 44100 Hz. |
| 12 | Can a project video be referenced? | `POST /api/v3/files` with a 3 s mp4 as `user_data`, then `video_url` with `file://…`, `file_id`, and `file://file-v-…` | No. Upload returns `file-2026…` but `video_url` only accepts `http(s)://` and `tos://` URLs. Files accepts `purpose` values `user_data`, `agent`, `voice`; `voice` additionally requires `model` and `project_name`. Without a TOS bucket or a public URL, video references, dubbing and translation cannot be sent. |

## Consequences

- **A second preset is required.** The existing `ark` preset points at
  `/api/plan/v3`, which answers `UnsupportedModel` for this model, so Seed Audio
  1.5 gets its own `ark-content` preset on `/api/v3`. `VolcengineGeneration.validate`
  refuses the wrong base with `seed_audio_base_url` instead of forwarding a
  confusing 404.
- **A video reference must be published before the request.** Inline video is
  rejected, so dubbing uploads the project asset through the configured TOS
  storage and presigns it. Without that storage the adapter refuses the
  submission instead of sending an unusable `data:` URL.
- **Results are parsed by `content.audios[]`, not `audio_url`.** A response
  without a usable URL is a protocol failure, so it is never reported as a
  completed job.
- **One call can produce several files.** Subtitle dubbing answers with the
  dubbed video plus tracks and subtitles, so a job stores every file it
  produced under `(role, variant, track)` in a single commit. The adopted output
  stays the primary one; `result.select` refuses to adopt a sibling, and the
  job projection lists the rest. A live dubbing response was observed carrying
  both target and source SRT and JSONL; a response that omits one of them still
  never fails a job that delivered its video.
- The service is synchronous, so a failed submission has no task id to resume:
  the existing `submission_unknown → review` rule stays correct and nothing is
  resubmitted automatically.

## Scope of this adapter release

- Accepted input shapes: `text2audio` with one image, up to six audio
  references, or one video (including audio+video references), `dubbing`
  (voice-only or with an audited SRT), `separation` and playable re-voiced
  videos (`outputVideo`).
- Dubbing accepts a target language and an optional source language, records
  both in the accepted execution, and returns the dubbed video, independent
  tracks plus target/source SRT and JSONL files.
- `separation` keeps the first provider stem's identity (`speaker:0`) and adds
  a locally mixed `composite:0` track when the provider does not return one.
- Preset voices use `speaker://`; registered Files voices use `file://`. The
  composer offers six presets, each answered with one audio artifact on
  2026-12-05, and accepts a registered voice ID.
- `outputVideo` muxes generated speech back onto the referenced video without
  re-encoding the picture, so an audio node can show a playable result.
- Prosody offsets and sample rate remain reachable through the command
  contract (and therefore the agent), not through dedicated controls.
- The SRT is validated locally before upload: UTF-8, timing lines, ordered
  starts, end >= start and every cue inside the referenced video. A refused
  subtitle is reported as an input failure with specific bilingual guidance,
  before any provider request.

## Live verification on 2026-12-05

Every row is a fresh `generation.submit` through the business service, using
model `doubao-seed-audio-1-5-261128` and the 19.8 s acceptance video.

| Scenario | Parameters | Result |
| --- | --- | --- |
| English translation | `taskType=dubbing`, `targetLanguage=en` | video 19.876 s, composite track 19.776 s, six English target cues and six Chinese source cues |
| Japanese version | same source video, `targetLanguage=ja` | video 19.876 s, six Japanese cues; リーマン予想 / 100万ドル / 1/2の直線 |
| Korean version | same source video, `targetLanguage=ko` | video 19.876 s, six Korean cues; 리만 가설 / 100만 달러 / 1/2 선 |
| Audited SRT dubbing | `targetLanguage=en`, `subtitleAssetId` = approved SRT | returned target SRT matches the audited file cue for cue (the provider appends one trailing blank line); video and track durations match |
| Track separation | `taskType=separation` | `speaker:0`, `sfx:0`, `bgm:0` and a derived `composite:0`, all 19.8 s |
| Prompt 1 re-dub | `text2audio`, video reference, Prompt 1, `outputVideo=true` | full 2475-character prompt sent with the video; playable 19.767 s MP4 with the picture copied and generated speech muxed; 19.2–19.8 s tail measures −66.1 dB mean (silent ending); independent composite track preserved |

The exact per-scenario receipts and media live outside the repository under
`/tmp/seed-evidence/scenarios`; the automated regressions are
`tests/test_seed_audio.py`, `tests/test_agent_seed_audio.py` and
`tests/test_result_artifacts.py`.

## Measured output matrix

Every row is one live request, downloaded and probed with `ffprobe`.

| Request | Artifact | Bytes | ffprobe | Response echo |
| --- | --- | --- | --- | --- |
| no `output_format`, no `audio_config` | mp3 | 60904 | mp3 44100 Hz 2ch, 2.455 s | `output_format: mp3`, no `audio_config` |
| `mp3`, `sample_rate: 8000` | mp3 | 26376 | mp3 8000 Hz 2ch | `audio_config: {sample_rate: 8000}` |
| `mp3`, `sample_rate: 16000` | mp3 | 31092 | mp3 16000 Hz 2ch | `audio_config: {sample_rate: 16000}` |
| `mp3`, `sample_rate: 24000` | mp3 | 40224 | mp3 24000 Hz 2ch, 2.328 s | `audio_config: {sample_rate: 24000}` |
| `mp3`, `sample_rate: 32000` | mp3 | 43224 | mp3 32000 Hz 2ch | `audio_config: {sample_rate: 32000}` |
| `mp3`, `sample_rate: 48000` | mp3 | 55008 | mp3 48000 Hz 2ch, 2.088 s | `audio_config: {sample_rate: 48000}` |
| `wav`, `sample_rate: 44100` | wav | 399302 | pcm_s16le 44100 Hz 2ch, 2.142 s | `output_format: wav`, `audio_config: {sample_rate: 44100}` |

44100 is published because it is the measured default: an omitted `sample_rate`
returns 44100 Hz artifacts on both formats.

## Verification in this repository

`tests/test_seed_audio.py` pins the request body, the rejected bases, the
accepted/rejected intents and one durable text-to-audio job through the real
command path. The live-probe script is not part of CI: it needs a key and
spends credits. To repeat it, build the body with
`opendirector.integrations.seed_audio.request_body`, POST it to
`{base}/contents/generations` with `Authorization: Bearer <key>`, and download
`artifact_urls(response)[0]`.
