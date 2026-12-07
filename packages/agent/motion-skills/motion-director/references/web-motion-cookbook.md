# Declarative Web Motion Engine Mechanics Cookbook

Pure engine reference matching OpenDirector's actual single-source runtime (`motion-runtime-core.js` + `motion-runtime-base.css`), shared identically by live Studio preview, `inspect_frames`, and Headless Chrome + FFmpeg MP4 export.

---

## 1. Stage & `data-*` Clip Contract

The logical root is `#stage` (`baseWidth × baseHeight`, matching the project aspect — e.g. `1920×1080`, `1080×1920`, or `1080×1080`). Place all clips directly inside `#stage` (never wrap in another `<div id="stage">`).

```html
<h1
  class="hero-title"
  data-clip-id="b1-title"
  data-track="text"
  data-editable="text"
  data-name="Hero Headline"
  data-start="0.20"
  data-end="3.85"
  data-enter="wipe-up"
  data-enter-dur="0.65"
  data-exit="fade"
  data-exit-dur="0.35"
  data-loop="none"
>Built for real editing</h1>
```

- `data-clip-id` (**required, unique**): binds selection, drag/resize/rotate, Inspector controls, timeline clips, and `overrides[id]`.
- **Tight-bounded foreground boxes (never full-stage scene bundles)**: give every editable foreground visual its own tightly sized `[data-clip-id]` box, put headlines/captions in separate leaf `data-track="text" data-editable="text"` clips, and keep full-bleed grounds/scrims `data-locked="true"`. **Never write `[data-clip-id] { inset: 0 }` or bundle background + graphics + copy into one `1920×1080` clip** — full-stage unlocked wrappers absorb pointer hits, break marquee selection and dragging, and prevent direct text editing.
- `data-track`: `"text"` | `"motion"` | `"video"`.
- `data-editable="text"`: attach ONLY to plain text leaf elements (no nested SVG/child elements) so users can double-click to edit inline on stage without breaking `word-pop` / `typewriter`.
- **Half-open visibility `[start, end)` (final frame inclusive)**: clips with `data-end` stay visible while `start <= t < end` (and inclusive at the final composition frame `t == duration`), so exact back-to-back cuts (`end="3.0"` → `start="3.0"`) never double-expose on frame `3.0`. Omit `data-end` to stay until composition duration.
- **Implicit entrance/exit defaults (critical for hard cuts!)**: omitting `data-enter` defaults to `fade` (`0.65s`), and setting an explicit `data-end` without `data-exit` **automatically defaults to `fade` (`0.45s`)**! Always write `data-exit="none"` on any clip that should hold crisp until a hard cut, and `data-enter="none"` when custom script/mask choreography drives arrival.
- **Built-in effects**:
  - `data-enter` (15): `none`, `fade`, `slide-up`, `slide-down`, `slide-left`, `slide-right`, `scale`, `zoom-in`, `pop`, `typewriter`, `wipe-up`, `wipe-left`, `blur-in`, `word-pop`, `flip-3d`.
  - `data-exit` (9): `none`, `fade`, `slide-up`, `slide-down`, `slide-left`, `slide-right`, `scale`, `wipe`, `blur-out`.
  - `data-loop` (6): `none`, `float`, `pulse`, `breathe`, `sway`, `shimmer`.
- `data-locked="true"`: reserve strictly for pure ambient backdrops or edge legibility scrims — **never lock `data-track="video"` or editable foreground clips**.

### Connected Media Slots
- Video: `<div data-clip-id="v0" data-track="video" data-media-kind="video" data-media-index="0" data-fit="cover" ...><video data-media-index="0" muted playsinline preload="auto"></video></div>`
- Image: `<div data-clip-id="i0" data-track="video" data-media-kind="image" data-media-index="0" data-fit="cover" ...><img data-media-index="0" alt="..." /></div>`
- The runtime binds sources, seeks videos frame-accurately honoring `mediaStartOffset` (wrapping modulo video duration if clip exceeds source length), and applies `data-fit` (`cover` / `contain`). Stage `<video>` stays muted in preview; export mixes connected audio and eligible video audio tracks automatically.

---

## 2. Injected CSS Variables & Web Animations Sync

Automatically updated on every `seek(t)`:
- **Theme**: `var(--bg)`, `var(--bg-2)`, `var(--accent)`, `var(--ink)` (6-digit `#RRGGBB`), `var(--bg-fill)` (solid `#RRGGBB` or `linear-gradient(...)` when `--bg-2` differs), and `var(--surface)` / `var(--border)` (6-digit `#RRGGBB` or translucent `rgba(...)` defaults), synced live with the Theme palette and `set_scene_theme`.
- **Global time** (on `documentElement`, **unitless `<number>` — NO `s` unit**): `--t` (seconds as unitless number), `--duration`, `--progress` / `--p` (`0..1`), `--frame`.
- **Per-clip time** (on each `[data-clip-id]`, **unitless `<number>` — NO `s` unit**): `--clip-t` (elapsed local seconds `t - start`), `--clip-source-t` (source seconds `t - start + sourceOffset`, honoring timeline splits), `--clip-p` (normalized `0..1` within current span), `--enter-p` (eased `0..1` entrance progress).
- **Critical CSS `calc()` unit rule**: because `--t`, `--duration`, `--clip-t`, and `--clip-source-t` are **unitless numbers**, **NEVER** add, subtract, or divide them with `s`/`ms` time literals or `--var: 0.3s` properties (e.g. `calc((var(--clip-t) - 0.3s) / 0.5s)` is illegal `<number> - <time>` and makes Chromium silently reset the entire CSS property — `transform: none`, `opacity: 1`, `mask-image: none` — with zero runtime errors!). Write pure unitless math (`--d: 0.05; --r: 0.6; clamp(0, calc((var(--clip-t) - var(--d)) / var(--r)), 1)`) and multiply by `1deg`/`1px`/`100%`/`-1s` only on the final value, OR compute animated transforms in `script(ctx)`.
- **CSS `@keyframes` clock**: the runtime automatically pauses every `CSSAnimation` inside `#stage` and sets `anim.currentTime = t * 1000` (global composition time — keep clip-locked sequences driven by `ctx.clipT` when clips may be retimed on the timeline).

---

## 3. Orthogonal Transforms & Sibling Baselines

User drag/resize/rotate and built-in enter/exit/loop animations write to independent CSS properties `style.translate`, `style.scale`, and `style.rotate` on `[data-clip-id]`.

1. **Never write `style.translate`, `style.scale`, or `style.rotate` on a `[data-clip-id]` root** in `css` or `script`. Animate CSS `transform` or inner descendant elements so user edits stay 100% orthogonal.
2. **Sibling baseline pattern** (for contact, bounce, squash, or mechanical registration inside a container): keep the floor/baseline and the moving body as **siblings** in one `position: relative` box anchored to the same edge. Put vertical travel on an outer `.mover` and squash/rotation on an inner `.body` with `transform-origin: 50% 100%`:

```html
<div class="rig-box">
  <span class="rig-floor"></span>
  <div class="rig-mover" data-role="mover">
    <span class="rig-body" data-role="body"></span>
  </div>
</div>
```

```css
.rig-box   { position: relative; height: 280px; overflow: hidden; }
.rig-floor { position: absolute; left: 24px; right: 24px; bottom: 56px; height: 1px; }
.rig-mover { position: absolute; left: 50%; bottom: 57px; transform: translateX(-50%); }
.rig-body  { display: block; width: 44px; height: 44px; transform-origin: 50% 100%; }
```

---

## 4. Exact `script(ctx)` API Reference

`script` is executed as **bare top-level statements** via `new Function("ctx", script)` on every `seek(t)` (out-of-order seeks MUST yield identical pixels). **Never wrap `script` in `(ctx) => { ... }` or `function(ctx) { ... }`** — an uninvoked function expression evaluates silently and runs nothing.

Canonical bare-body shape:
```js
const el = ctx.clip("hero-mark");
if (el) {
  const lt = ctx.clipT("hero-mark");
  const u = ctx.easeOut(ctx.clamp(lt / 0.65, 0, 1));
  const inner = el.querySelector(".hm-inner");
  if (inner) inner.style.transform = `translate3d(0, ${((1 - u) * 24).toFixed(1)}px, 0)`;
}
```

| API | Exact Runtime Behavior |
| --- | --- |
| `ctx.root`, `ctx.THREE` | `#stage` DOM element; global `window.THREE` (auto-loaded offline whenever script mentions `THREE`) |
| `ctx.t` / `ctx.time`, `ctx.duration`, `ctx.progress`, `ctx.fps`, `ctx.frame` | Current seconds, total seconds, `0..1`, fps, integer frame index |
| `ctx.width`, `ctx.height`, `ctx.theme` | Logical `baseWidth`, `baseHeight`, and live theme object |
| `ctx.clamp(v, lo, hi)`, `ctx.lerp(a, b, k)` | Safe finite clamping & linear interpolation |
| `ctx.ease(u)`, `ctx.easeOut(u)`, `ctx.easeOutBack(u)` | Cubic in-out; quartic ease-out `1 - (1-u)^4`; cubic overshoot (`c1 = 1.70158`) |
| `ctx.spring(tVal, delay, damping)` | Critically-damped **non-overshooting** arrival `1 - (1 + d·dt)·e^(-d·dt)` clamped to `[0, 1]` |
| `ctx.interpolate(v, inMin, inMax, outMin, outMax, easeFn)` | Linearly maps clamped `raw` in `[0, 1]`. **Note**: clamps `easeFn(raw)` to `[0, 1]`; for overshoot, use `ctx.lerp(a, b, ctx.easeOutBack(u))` directly |
| `ctx.rng(seed)` | Deterministic Mulberry32 PRNG returning `() => [0, 1)` |
| `ctx.clip(id)` | Returns the `[data-clip-id]` DOM element (or `null`) |
| `ctx.clipT(id)` | Clip's **local source time** (`sourceT`), honoring `sourceOffset` when a clip is split on the timeline |
| `ctx.clipP(id)` | Clip's normalized `0..1` progress within its current `[start, end)` span |
| `ctx.clipInfo(id)` | Returns `{ el, start, end, active, localT, sourceT, progress }` (or `null`) |
| `ctx.setCounter(selector, from, to, startSec, durSec, fmt)` | Uses **global `ctx.t`** with `easeOut`; automatically skips updating if the element has `data-user-edited="true"` OR an explicit `overrides.text` value |

**Strictly banned in `script(ctx)`**: `Math.random()`, `Date.now()`, `requestAnimationFrame`, `setTimeout`, `setInterval`, `fetch`, or external `https://` URLs. Always guard dynamic text writes with `if (el.getAttribute("data-user-edited") !== "true")` so manual user text edits survive seeks.

---

## 5. Tactile Textures, Pixel Canvas & Real Three.js WebGL

### Rest-Space Grain & Halftones (Zero Shimmer)
- Keep SVG `<feTurbulence>` noise or Canvas stipple/hatch coordinates pinned to fixed object/stage space and a constant seed — never feed `ctx.frame` into grain coordinates unless intentional film flicker is requested.

### Pixel Art Canvas & Offline Pixel Typography
- `"Fusion Pixel"` is bundled offline (`font-family: "Fusion Pixel", ui-monospace, monospace; -webkit-font-smoothing: none;`).
- Draw crisp pixel art on a low-res integer-divisible canvas (e.g. `480×270` or `320×180`) scaled with CSS `image-rendering: pixelated; width: 100%; height: 100%;` and `g.imageSmoothingEnabled = false`.
- Snap sprite positions to integer canvas pixels (`Math.round(...)`). For two-clock cadence, step sprite poses with `const stepT = Math.floor(ctx.t * 10) / 10` while keeping camera/UI smooth on `ctx.t`.
- Connected `<img data-media-index="0">` or `<video data-media-index="0">` can be drawn directly into the low-res pixel canvas (`g.drawImage(...)`) to pixelate real footage seamlessly into the same grid.

### Real Three.js WebGL (`ctx.THREE`) — Cached Scene, One Render per Seek
Whenever `script` references `THREE`, both Studio preview and offline Headless Chrome automatically load the bundled classic `window.THREE` runtime. Follow this deterministic caching pattern so seeks stay fast and zero-leak:

```js
const canvas = ctx.root.querySelector("#three-canvas");
if (canvas && ctx.THREE) {
  let state = canvas.__odThree;
  if (!state) {
    const THREE = ctx.THREE;
    const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, preserveDrawingBuffer: true });
    renderer.setPixelRatio(1);
    renderer.setSize(ctx.width, ctx.height, false);
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(34, ctx.width / ctx.height, 0.1, 200);
    const key = new THREE.DirectionalLight(0xfff4e0, 2.2);
    key.position.set(6, 10, 7);
    key.castShadow = true;
    scene.add(new THREE.HemisphereLight(0xf6f0e4, 0x262930, 0.85), key);
    // Build reusable geometries/materials/meshes ONCE here
    state = canvas.__odThree = { renderer, scene, camera, key };
  }
  // Update camera & mesh transforms purely from ctx.t (never accumulate += deltas!)
  state.camera.position.set(0, 4.2, 10 - ctx.progress * 1.4);
  state.camera.lookAt(0, 0.8, 0);
  state.renderer.render(state.scene, state.camera);
}
```

- Always set `preserveDrawingBuffer: true` so Headless Chrome frame capture never reads a cleared WebGL buffer.
- Never allocate new `WebGLRenderer`, geometries, or textures on every `seek(t)` — cache them on `canvas.__odThree`, compute all poses strictly from `ctx.t`, and call `renderer.render(...)` exactly once per seek.
