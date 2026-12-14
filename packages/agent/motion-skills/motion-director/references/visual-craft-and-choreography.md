# Motion Choreography, Visual Restraint & Revision Reference

Companion guide to `motion-director/SKILL.md` focused on how motion graphics actually move, stage intermediate frames, cut cleanly between worlds, and respond to focused revisions.

---

## 1. Phase Overlap, Lead/Follow & Stillness

Motion feels authored when phases causally drive one another rather than queuing mechanically:

- **30–50% phase overlap**: when Stage A leads into Stage B (e.g. stroke draw → fill reveal, or axis → curve trace → peak callout), start Stage B when Stage A is `30–50%` complete. Fully sequential steps feel robotic; everything arriving simultaneously feels flat.
- **Compress setup, reward the payoff**: keep construction or reveal setups tight (`1.5–3.0s` total) so later hero moments and applications get generous screen time.
- **Lead-then-settle**: the hero subject moves first and **settles to complete stillness**; supporting labels arrive `60–140ms` later and stay dead still while the viewer reads.
- **Reading holds**: give readable lines `~0.3s/word` (`~0.18s/CJK char`) and **`≥1.0s` of completely settled stillness** after arrival. If time is tight, cut words or tighten setup rather than speeding entrances or shrinking font size.

---

## 2. Intermediate Silhouettes & Smallest Geometry

Scrub halfway through any reveal or construction beat and judge that single frame as a first-time viewer:

- **Recognizable mid-flight**: even at `35%` progress, the viewer should already read the subject's silhouette, direction, or emerging structure — never disconnected scaffolding or half-empty layout chrome waiting seconds to resolve.
- **Smallest necessary geometry & intentional craft (avoid default AI clichés)**: draw the lightest visual form that serves the brief, and commit to a clear visual medium/direction rather than falling back to generic defaults. Avoid unrequested tropes unless the subject or reference genuinely calls for them: empty dark voids with floating glows/particles, fake HUD/timecode/BPM bars, decorative viewport borders or corner brackets, oversized target reticles, identical 3-card grids, uniform fade-in-up reveals, or docking a mark in a corner across unrelated scenes. Keep any requested guides or auxiliary marks quiet so the primary subject owns the frame.
- **Single-point boldness**: put visual weight in **one** defining element per frame (a saturated full-bleed color field, monumental typography, a physical close-up, or one clean silhouette filling `45–70%` of the stage) and keep surrounding negative space disciplined.

---

## 3. Ease by Role

Different visual jobs require different velocity profiles — never apply one identical ease to every move:

| Role | Timing & Curve | Why |
| --- | --- | --- |
| **Drawing / tracing tool** | Crisp near-linear or gentle `easeOut` (`0.35–0.7s`) | Reads like a deliberate pen or plotter stroke |
| **Hero landing / settle** | Long-tailed `ctx.easeOut(u)` (`0.45–0.75s`) | Arrives decisively and cushions into stillness |
| **Camera travel / color flood** | Smooth symmetric `ctx.ease(u)` (`0.4–0.65s`) | Carries the eye cleanly across space or ground |
| **Exit / departure** | `40–50%` shorter than entrance, accelerating out | Clears space cleanly without lingering |
| **Tactile pop (position/scale only)** | `ctx.easeOutBack(u)` sparingly (`0.25–0.4s`) | Playful physical snap — never on opacity, color, or technical marks |

---

## 4. Motivated Cuts & Shifting Visual Worlds

Carry the viewer through distinct grounds, lighting, and framing across beats rather than keeping every scene locked inside one unchanging frame:

- **Color flood**: the hero hue expands to become the next scene's full-bleed ground.
- **Contour / shape match**: one geometry transforms into the next (a color field becomes the next frame's ground; a horizontal rule becomes a chart axis or horizon).
- **Eye-line / screen position handoff**: pick up Beat N+1 where the viewer's eye rested at the end of Beat N (`TL / TR / BL / BR / H1 / H2 / V1 / V2`).
- **Motion direction match**: cut near peak velocity with the incoming element continuing the same vector.
- **Clean beat cut**: hold a short calm pause (`0.25–0.5s`) before a sharp contrast cut in scale or ground.

---

## 5. Video Scale & Coupled Adjustments

Video is viewed at arm's length or on phones — web UI sizing disappears:
- **Display headlines**: `72–150px` (`-0.02em` to `-0.04em` tracking); **readable body**: `28–42px` (`≥2.6%` of short side); **short chapter/unit tags**: `18–24px` crisp contrast; **hero subject**: `45–70%` of frame width or height (preserve natural aspect ratio — scale by width or height, never stretch non-square subjects).
- **Color presence**: brand grounds and accents should read at real video saturation (including bold bright or light surfaces with tactile contrast, not only dark washes).
- **Coupled adjustments**: short hold → cut copy; awkward real-copy wrap → rebalance framing/scale; visual noise → delete competing elements first rather than blurring or dimming.

---

## 6. Focused Revision Verbs (On Demand)

When responding to user direction or a frame review, state findings as `t · clip · issue → exact fix · what stays` (never numeric scores like `8.5/10`), and protect the piece's strongest beat:

- **`critique`**: diagnose clarity, timing, seam, and hierarchy issues without mutating; name the strongest beat to preserve.
- **`distill`**: subtract redundant labels, framing chrome, or secondary motion while keeping one vivid focal accent intact.
- **`clarify`**: cut copy to headline + concrete fact and verify paused reading order.
- **`bolder`**: calm or tighten the beat immediately before the hero moment, then commit to one decisive scale, color, or framing move.
- **`retime`**: adjust clip spans, overlaps, and settled holds before touching easing curves.
- **`polish`**: refine optical alignment, stagger cadence, and cut seams without altering composition structure.

---

## 7. Motion-Aware Frame Review Modes (`inspect_frames`)

Use the right inspection mode for the question you are verifying (the turn reuses one warm browser session):

- **`overview`** (default 2D contact sheet, 3–4 beats): verify overall framing, intermediate silhouettes, safe zones, and visual hierarchy. Add `mobilePreview: true` when verifying dense copy or vertical `9:16` framing alongside a beat check.
- **`range`** (6–8 frame motion burst over `[start, end]`): verify continuous movement, velocity curves, and `<canvas>`/`Three.js` animation. Inspect `motionSummary` for `isStaticAcrossRange`, `stutterWarnings`, reversals, and `flashSpikes`.
- **`seam`** (`±0.2s` pre/post cut strip split by an amber cut divider at `seamAt`): verify beat handoffs and cut cleanliness. Inspect `seamReport` for `seamJump`, `blankFlashDetected`, `doubleExposureClips`, and abrupt opacity pops.
- **`mobile`** (true 360px phone-width sheet): verify arm's-length phone legibility without cropping. Inspect `legibility` against the `≥2.6%` short-side floor (`28px` at `1080p`), `textOverflowCount`, `safeZoneBleedCount`, and persistent `textOverlapPairs` (single-frame motion crossings are demoted to `transientOverlaps`).
- **Triage P0 → P1, verify once**: prioritize **P0** (runtime error, unreadable text, cropped/occluded hero, jarring cut) and high-impact **P1** (static stretch, rough seam) over minor polish; batch fixes in one edit pass and re-inspect only what changed (a second pass only if a P0 remains).
- **Anti-loop discipline**: if `persistedFindings` flags a defect that survived your previous edit, switch strategy (layout structure, clip bounds, or timing architecture) instead of repeating small numeric tweaks.
