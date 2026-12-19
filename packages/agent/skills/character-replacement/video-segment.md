# Video Segment

Use this guide when dividing source video into character-replacement clips or revising a continuation workflow. Derive the plan from the actual video and current backend; the existing Case03 is a scene-specific example, not a general-purpose five-segment recipe.

## Visual inspection comes first

First probe the source and create a 24-FPS constant-frame-rate working copy unless the user explicitly requests another FPS. Use frame-rate conversion (for example, FFmpeg `fps=24`), not playback-speed changes. Preserve the original media and soundtrack; verify duration and audio alignment. Inspect this working copy and use its frame timeline consistently for source cuts, segment boundaries and guide/trim arithmetic. If already confirmed 24-FPS CFR, reuse it without another conversion.

Use a vision-capable model to examine the source footage before choosing segments. Inspect the reference images too, then distinguish their target appearances from the source people. If direct video viewing is unavailable, extract timestamped frames or contact sheets with a local media tool and inspect the images visually. Metadata and scene-change scores help navigation; they do not establish person identity or action continuity.

Survey the full video, not only the first frame. Inspect more densely around shot changes, entrances, exits, crossings, heavy occlusion and interactions involving multiple people. Play or inspect consecutive frames around a proposed boundary; sparse thumbnails alone can miss a person entering briefly or exchanging positions. Record uncertain observations and inspect additional frames instead of guessing. If visual inspection is unavailable, report the blocked planning step rather than presenting a visually verified plan.

Create two linked records before selecting boundaries:

- Shot timeline: source time ranges, actual cuts, camera/composition changes and the action within each shot.
- Person visibility timeline: stable source-track IDs, distinguishing visual cues, first appearance, visible intervals, occlusion, re-entry, departure and interactions with other tracks. Track IDs remain stable across position changes and across cuts only when identity is supported by the footage; record ambiguity explicitly.

Inspect duration, FPS and frame count. For variable-frame-rate media, use timestamps or explicitly normalize the working clip; do not assume frame index equals time multiplied by nominal FPS. Reference numbering follows actual input order; source-track IDs are independent of reference numbering and screen position.

## Choose segments for multiple replacements

Plan character-replacement segments around 5 seconds by default. A continuous source shot is not a reason to keep an 8–12-second generation intact: divide it at a stable action boundary and use continuation where needed. Small boundary adjustments and model-alignment padding are acceptable; record source/retained duration separately from generated duration and guide overlap. If preserving an interaction requires a materially longer segment, explain the reason and verify the entire action sequence against the source before accepting it. Identity stability alone cannot justify the exception. This is a workflow quality constraint, not a claimed model duration limit.

Choose boundaries using the shot timeline and the changing set of selected people. Keep coherent actions and distinguishable identities while meeting the short-segment target; do not minimize segment count at the expense of motion fidelity. Equal-duration slicing and splitting at every entrance or exit are not defaults.

### Bad case: stable faces, repeated action

In the goodnight two-person replacement, the second segment retained source range `[8.500, 20.125)` (11.625 seconds) from a single continuous shot and generated 12.25 seconds. The agent reused it despite the 5-second guidance and accepted it because sampled faces stayed consistent. Around 14 seconds in the assembled video, hand gestures repeated or diverged from the source action progression. That position was inside the segment, not an assembly join. The observed failure does not prove duration was its sole cause, but it invalidates “one continuous shot + stable identities” as sufficient acceptance for a long segment.

Instead, plan this interval as roughly two 5–6-second parts at an inspected action boundary, handle continuity explicitly, and compare action order and timing throughout both parts and their join. Shorter segments still require visual acceptance; successful generation or consistent faces are not enough.

| Observed source event | Planning decision |
|---|---|
| Several selected people remain identifiable during one continuous action | Keep them in one segment when supported; give each a separate mapping. |
| A selected person enters later | Include enough source context to identify the entrant. Use an entry-focused segment or a later anchor if needed; do not require every target in the first frame. |
| Selected people leave and the scene continues with fewer people | Consider a boundary after the departure stabilizes. The next segment maps the people visible anywhere within that segment; departed identities do not migrate to the remaining person. |
| People cross, overlap or exchange props | Keep the interaction and identity cues together where possible. Avoid a boundary at maximal occlusion or during contact; if a split is unavoidable, carry context on both sides and inspect the join. |
| A cut changes composition within the same scene | Check person identity on both sides. Split if the new composition needs a different mapping or the backend cannot retain it reliably; otherwise preserve the existing cut in the segment. |
| A cut introduces a new scene or a discontinuous cast | Prefer an independent segment and anchor; avoid imposing the previous scene through continuation guides. |
| A person is temporarily occluded and later reappears | Keep the same track if supported by the footage. Occlusion alone does not define a new person or require a split. |

For each candidate segment, list every selected person visible at any point in the range, their local appearance/exit times and the reason for the chosen boundary. A later entrant still needs a reference and mapping. Keep unselected people unchanged. If the selected cast exceeds the running service's reference limit, revise the plan or report the limitation; do not silently omit a target or assume separate edits can be composited without affecting other people.

An identity anchor should make the assigned people identifiable. A later multi-person view may be a better anchor than an opening where people have not entered. Generate outward from the chosen anchor when the workflow supports it. Backward continuation is an optional strategy: deliberately reverse the source, choose guides in that direction and reverse the generated frames back for assembly. Keep generation dependency order separate from chronological assembly order. A later anchor is not proof that reversal will improve quality.

## Produce a concrete plan

Record one row per segment:

| Segment | Source range / shot | Visible selected tracks → pictures | Boundary reason | Direction / dependency | Guide source/range | Generated duration/frames | Keep range | Assembly order |
|---|---|---|---|---|---|---|---|---|

Use half-open ranges `[start, end)` in the plan; translate them to each node/API's actual inclusive or length-based convention. Distinguish source frames, generated frames, previous-output guide indices and retained assembly frames. Identify the coordinate system for every frame number.

- Compute source duration from the selected source timestamps. For confirmed constant FPS, frame count divided by FPS also gives duration.
- Calculate required output frames from duration and output FPS, then apply the running model's frame-alignment and minimum-duration constraints. The current `_align_frame_count` helper aligns positive counts to `5 + 17n`; it does not impose a 107-frame minimum or choose FPS. Treat the example's 107-frame minimum and 22-frame guide window (positions 0 and 21) as configuration to verify, not universal model constraints.
- Mark overlap frames as guidance and retain the intended source action once. Derive trim/keep ranges from output FPS and the chosen overlap; do not copy frame constants from another clip.
- Select guide indices from the actual preceding frame batch, distinguishing raw generated frames from already trimmed assembly frames. Verify indices stay in bounds and correspond to the intended poses.
- Account for generated alignment tails explicitly. FPS changes require recalculating frame-based durations, overlaps, guide indices and trims; exposing a shared FPS widget alone does not perform that conversion.
- Keep the plan's user controls in seconds or source ranges where possible. Derive internal frame arithmetic rather than asking users to guess it.

Case03's B/A/C/D/E order, reverse generation, five-person mappings and 24-FPS frame settings belong to its supplied 27-second scene. New footage needs a new plan; do not reuse its cigarette-lighting, pointing or departure actions as defaults.

## Write and connect segments

Only after the visual timelines and segment plan are complete, write each segment's prompt using [prompt-writing.md](prompt-writing.md). Include segment-local entrance/exit timing only when supported by inspection; map it from global source time and account for reversed generation where applicable. Define only references connected for that segment and maintain the same real-person assignment across segments even if local reference indices change. Preserve the same reference appearance through continuation; guide frames supply inherited pose and composition.

## Handoff to execution

The plan is ready when source ranges cover the requested edit, each selected person has a supported reference mapping, guide indices are in bounds, and trim/keep ranges remove overlap exactly once. Record frame coordinate systems and separate generation dependencies from assembly order. Follow [workflow.md](workflow.md) to prepare inputs, configure/export the ComfyUI graph, execute and review results.

## Check frame coverage before building the graph

Run `python scripts/validate_frame_plan.py examples/case03-frame-plan.json` from this skill directory, then substitute the inspected plan. Use zero-based half-open ranges throughout. Input windows may overlap. The timeline must cover each working frame exactly once. Declare untouched ranges in `sourceOnly`. A generated row's `keep` is local to its input in playback order after reversing the unpadded prefix when applicable. Guide indices refer to raw donor output before that reversal. Check decoded media and identities separately. The example demonstrates frame arithmetic only.

## 建图前检查帧覆盖

在技能目录运行 `python scripts/validate_frame_plan.py examples/case03-frame-plan.json`，再换成实际检查过的计划。帧号从零开始，区间含起点、不含终点。输入窗口可以重叠，交付时间线必须逐帧覆盖且不得重复。用 `sourceOnly` 声明原片直通区间。生成段的 `keep` 按片段内播放顺序计算，逆向片段先去掉补帧并反转。导帧编号取自反转前的原始生成结果。示例只演示帧计算，仍需另行核验实际媒体和人物身份。

### OpenDirector preflight · 建图预检

Run `python scripts/validate_frame_plan.py plan.json --canvas --inspection inspection.json` before preparing command files. Pass the same `--inspection` to `build_canvas_batch.py`. The builder always runs canvas validation. Without an inspection file it cannot detect shifts away from observed cuts. Plain offline validation permits split keeps. A published plan retains one range per generated node and one anchor per shot. Case03 uses 1344×768 as an example, so set delivery geometry from the current request.

准备命令文件前运行上述预检，建图时传入同一份镜头检查文件。建图始终检查画布约束，未提供检查文件时无法识别偏离原片的切点。普通离线校验允许分开保留同一段，发布时每个生成节点只能保留一个区间，每个镜头只能有一个锚点。Case03 示例为 1344×768，请按实际请求设置交付尺寸。

Inspection covers the full source in playback order. Empty selectedTracks means untouched footage. Track changes and explicit requiredTimelineCut flags require a timeline cut at shot start.

检查记录按播放顺序覆盖整片。selectedTracks 为空表示原片直通。人物轨迹集合变化或标明 requiredTimelineCut 时，时间线必须在该镜头起点切开。

```json
{"shots":[{"source":[0,80],"selectedTracks":["left"]},{"source":[80,648],"selectedTracks":["left","right"],"requiredTimelineCut":true}]}
```
