# Domain Grounding & Seek-Safe Timing Fragments

Companion reference to `motion-director/SKILL.md` pairing domain truth for the four common video types with minimal, seek-safe `ctx.clipT` timing fragments. Keep every edit orthogonal (`data-clip-id`, animate CSS `transform` or inner descendants, never clobber root `style.translate/scale/rotate`).

---

## 1. Domain Grounding by Subject

### A. Brand Identity, Launch & Visual Showcase
- **Honor real brand assets & color presence**: preserve the real mark geometry, proportions, and signature hues at full video saturation (when a brand owns a vivid blue, red, emerald, or crisp white, let it flood the full stage cleanly).
- **Proportional vector & asset fidelity**: match any inline `<svg viewBox="0 0 W H">` and container ratio (`width: <px>; height: auto;`) to the subject's natural `W:H` ratio rather than defaulting to a square box, preserve exterior and interior geometry cleanly, and set total `duration` to fit all planned beats rather than cramming.
- **Distinct visual worlds across beats**: contrast lighting, ground color, and framing across chapters (e.g., concise opening reveal → bold color or material world → real-world product/context showcase → settled closing lockup held `≥1.5s`) tailored to the brief.
- **Terse visual-first copy**: keep chapter tags to `2–6` words and let the mark and materials speak without explanatory paragraphs or persistent slide chrome.

### B. Data Stories, Benchmarks & Business Reviews
- **One focal metric per beat**: give the core number monumental presence (`tabular-nums`, `88–180px`) and hold it completely still for `≥1.0s` after arrival.
- **Charts in reading order**: reveal baseline/axis → reference target → progressive trace via `ctx.clipT` → one direct callout pinned onto the key point (no disconnected legends). Carry a bar or line across the seam into the next beat's geometry.
- **Non-negotiable accuracy**: proportions match actual values; units, time scope, and illustrative-data notices stay visible; never animate cumulative `0→N` counters for non-cumulative ratios; keep semantic status colors consistent.

### C. Explainers, Mechanisms, Stories & Tactile Worlds
- **One concrete subject end to end**: walk one real example, artifact, or character through one complete causal loop rather than listing disconnected points.
- **Grow one visual progressively**: start from the simplest true form and reveal each new part as its step arrives, with short labels pinned directly to the parts they name.
- **Tactile craft cadence**: use two-clock timing for pixel or illustrated worlds (`Math.floor(localT * 10) / 10` for character/pose steps over smooth camera & captions), rest-space textures anchored in local coordinates, bundled `Fusion Pixel` on pixelated low-res canvases, or `ctx.THREE` (`preserveDrawingBuffer: true`) for real 3D object or stage depth.

### D. Documentary, Footage & Photo Packaging
- **Footage owns the frame**: mount `<video data-media-index="i" muted playsinline preload="auto">` or `<img data-media-index="i">` full-bleed inside an unlocked `data-track="video"` clip (`z-index: 1`, never `data-locked="true"`). Size each video clip span (`data-end - data-start`) within the connected clip's actual `durationSeconds` unless looping is intended (videos wrap modulo source duration).
- **Audio boundary**: the director sees connected audio titles only (no built-in music/TTS/beat-analysis tool); connected audio and eligible video sound are mixed automatically during export. Never claim exact beat-sync or authored SFX unless audio timestamps were explicitly provided.
- **Localized legibility**: place a subtle gradient scrim strictly behind text margins; anchor crisp titles and lower-thirds in negative space and exit cleanly before shot cuts.

### E. Source-Faithful Reference Asset Routing
When the user uploads a reference file or connects an image node, check its probed `sourceKind`, `graphicType`, `sharpness`, `hasAlpha`, `removeBackgroundRecommended`, `palette`, and `recommendedChannels` first — and execute independent calls in parallel in one turn. **Never redraw, guess, or trace a raster brand logo/mark into approximate SVG wireframes**:
- **Native `.svg` Source (`prepare_reference_asset(mode="svg")`)**: when a real `.svg` source file is attached (`sourceKind=vector_svg`), retrieve its exact lossless sanitized `<svg>` markup and `viewBox` — ideal for precision `stroke-dashoffset` contour drawing, path disassembly, and brand color floods with zero geometric distortion.
- **Raster Image Mounting (`prepare_reference_asset(mode="mount")`)**: persists PNG/JPG/WebP assets losslessly (preserving original pixels & true RGBA alpha) as a local URL for `<img>` placement. When an opaque flat logo sits on a uniform solid background (`removeBackgroundRecommended=true`) and will composite onto a contrasting stage, pass `removeBackground: true` for fringe-free transparent alpha. Leave the mark's real pixels intact and create refined motion via framing, 3D perspective, `clip-path`/mask wipe reveals, specular light sweeps, procedural vector rulers/grids/reticles around the mark, and exact extracted HEX color fields.
- **Reference-Conditioned Mockups (`generate_image(..., useReferenceImage=true)`)**: when image generation is configured and the brief calls for realistic physical mockups, packaging, signage, apparel, or styled scenes featuring the uploaded mark/subject, generate them in parallel with `useReferenceImage: true` instead of hand-coding crude CSS approximations.
- **Blurry or atmospheric uploads (`soft_or_blurry`)**: mount as a heavily blurred ambient backdrop (`mode="mount"`) or condition `generate_image(useReferenceImage=true)`.

---

## 2. Minimal Seek-Safe Timing Fragments (`ctx.clipT`)

All `script` snippets below are **bare top-level statements** (never wrap in `ctx => ...`). Query matching clips by class/role and read `ctx.clipT(el.dataset.clipId)` so dragging, trimming, or **splitting** clips on the timeline keeps internal choreography locked across every split piece. Always place titles/captions in separate leaf `data-track="text" data-editable="text"` clips.

### Fragment 1: Mounted Raster Logo Reveal (`Guides → Mask Wipe + Specular Sweep`, Split-Safe)
Keep raster logo pixels 100% untouched via `<img>`, animate procedural crisp guides + `clip-path` wipe + light sweep, and place the caption in its own leaf `data-track="text"` clip:

```js
ctx.root.querySelectorAll('[data-clip-id][data-role="logo-reveal"]').forEach((el) => {
  const lt = ctx.clipT(el.dataset.clipId);
  const win = (a, b) => ctx.clamp((lt - a) / Math.max(0.001, b - a), 0, 1);
  // 1. Procedural crisp vector guides draw in first (0.00–0.65s)
  const guide = el.querySelector(".lr-guide");
  if (guide) {
    const gp = ctx.easeOut(win(0.0, 0.65));
    guide.style.opacity = (gp * (1 - 0.55 * win(1.05, 1.45))).toFixed(3);
    guide.style.transform = `scale(${(0.94 + 0.06 * gp).toFixed(4)})`;
  }
  // 2. Original lossless <img> wipes in with 40% overlap (0.35–1.05s) + specular highlight sweep
  const mark = el.querySelector(".lr-mark");
  if (mark) {
    const mp = ctx.ease(win(0.35, 1.05));
    mark.style.clipPath = `inset(0 ${((1 - mp) * 100).toFixed(2)}% 0 0)`;
    mark.style.transform = `scale(${(1.04 - 0.04 * mp).toFixed(4)})`;
  }
  const sheen = el.querySelector(".lr-sheen");
  if (sheen) {
    const sp = ctx.ease(win(0.75, 1.35));
    sheen.style.opacity = (Math.sin(sp * Math.PI) * 0.65).toFixed(3);
    sheen.style.transform = `translate3d(${((sp - 0.5) * 220).toFixed(1)}%, 0, 0) skewX(-18deg)`;
  }
});
```

### Fragment 2: Native `.svg` Stroke → Fill Reveal (True SVG Uploads Only)
Use when `prepare_reference_asset(mode="svg")` returned real lossless vector paths (with captions in a separate leaf `data-track="text"` clip):

```js
ctx.root.querySelectorAll('[data-clip-id][data-role="svg-reveal"]').forEach((el) => {
  const lt = ctx.clipT(el.dataset.clipId);
  const win = (a, b) => ctx.clamp((lt - a) / Math.max(0.001, b - a), 0, 1);
  el.querySelectorAll(".sr-stroke").forEach((path, i) => {
    if (path._len == null) path._len = path.getTotalLength ? path.getTotalLength() : 100;
    const p = ctx.easeOut(win(i * 0.14, 0.72 + i * 0.16));
    path.style.strokeDasharray = `${path._len} ${path._len}`;
    path.style.strokeDashoffset = (path._len * (1 - p)).toFixed(2);
  });
  const fill = el.querySelector(".sr-fill");
  if (fill) {
    const fp = ctx.ease(win(0.55, 1.15));
    fill.style.clipPath = `inset(0 ${((1 - fp) * 100).toFixed(2)}% 0 0)`;
  }
});
```

### Fragment 2: Object-to-Ground Color Flood / Split-Wipe Handoff
Carry a color plane or divider cleanly across one registered frame using `ctx.clipT`:

```js
const frame = ctx.clip("compare-frame");
if (frame) {
  const lt = ctx.clipT("compare-frame");
  const after = frame.querySelector(".cf-after");
  const rule = frame.querySelector(".cf-rule");
  const u = ctx.ease(ctx.clamp((lt - 0.85) / 0.85, 0, 1));
  if (after) after.style.clipPath = `inset(0 ${((1 - u) * 100).toFixed(2)}% 0 0)`;
  if (rule) rule.style.transform = `translate3d(${(u * frame.clientWidth).toFixed(1)}px, 0, 0)`;
}
```

### Fragment 3: Proportional Data Trace with Direct Peak Callout
Reveal the trace linearly/cleanly with `ctx.clipT`, then reveal the pinned callout only as the trace reaches the peak:

```js
const plot = ctx.clip("data-plot");
if (plot) {
  const lt = ctx.clipT("data-plot");
  const trace = plot.querySelector("#dp-trace");
  const peak = plot.querySelector("#dp-peak");
  const drawU = ctx.easeOut(ctx.clamp((lt - 0.2) / 1.35, 0, 1));
  if (trace) trace.style.strokeDashoffset = ((1 - drawU) * 100).toFixed(2);
  if (peak) {
    const popU = ctx.easeOut(ctx.clamp((lt - 1.35) / 0.35, 0, 1));
    peak.style.opacity = popU.toFixed(3);
    peak.style.transform = `translate3d(0, ${((1 - popU) * 12).toFixed(1)}px, 0)`;
  }
}
```

### Fragment 4: Full-Bleed Footage with Localized Edge Scrim
```html
<div class="vid-bg" data-clip-id="hero-footage" data-track="video" data-media-kind="video" data-media-index="0" data-fit="cover" data-name="Hero Footage" data-start="0" data-enter="none">
  <video data-media-index="0" muted playsinline preload="auto"></video>
</div>
<div class="vid-scrim" data-clip-id="edge-scrim" data-track="motion" data-name="Legibility Scrim" data-start="0" data-enter="none" data-locked="true"></div>
<h2 class="vid-label" data-clip-id="lower-third" data-track="text" data-editable="text" data-name="Lower Third" data-start="0.4" data-end="4.4" data-enter="wipe-left" data-enter-dur="0.5" data-exit="fade" data-exit-dur="0.25">Direct from the studio floor</h2>
```
```css
.vid-bg { position: absolute; inset: 0; z-index: 1; }
.vid-bg video { width: 100%; height: 100%; object-fit: cover; display: block; }
.vid-scrim { position: absolute; inset: 0; z-index: 5; pointer-events: none;
  background: linear-gradient(180deg, transparent 58%, rgba(10, 12, 16, 0.72) 100%); }
.vid-label { position: absolute; left: 96px; bottom: 84px; margin: 0; z-index: 20;
  padding-left: 20px; border-left: 4px solid var(--accent); font-size: 40px; font-weight: 700; color: #FFFFFF; }
```
