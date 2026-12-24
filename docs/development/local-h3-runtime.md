# Local H3 runtime

On Windows, H3 and MOSS each install the official ComfyUI 0.49.0 NVIDIA portable build in a separate directory. It includes Python 3.13 and PyTorch 2.14.1+cu130. No system Git, Python or pip is required. H3 weights come from ModelScope.

## What gets installed

| Component | Source | Size |
| --- | --- | --- |
| ComfyUI NVIDIA portable | GitHub Releases or gh-proxy.com | ~2.06 GB download, ~4.6 GB extracted |
| App-local C++ runtime | Pinned `msvc-runtime 14.51.36231` from PyPI. Verify size and SHA-256 and extract only three DLLs beside embedded Python | ~2 MB download |
| Diffusion model `minimax_h3_fl2va_pruned_w6a8` | `Comfy-Org/minimax-H3` on ModelScope | 15.98 GB |
| Text encoder `qwen3vl_32b_minimax_h3_nvfp4_awq` | ModelScope | 15.69 GB |
| Video VAE `minimax_h3_video_vae_int8_convrot` | ModelScope | 2.81 GB |
| Audio VAE `minimax_h3_audio_vae_fp32` | ModelScope | 0.61 GB |
| Turbo LoRA `minimax_h3_fl2v_turbo_8step_v1.0` | ModelScope | 1.96 GB |

New H3 installations store ModelScope weights under the inference account’s `~/.cache/huggingface/hub`. ComfyUI uses `diffusion_models/`, `text_encoders/`, `vae/` and `loras/` directly under this root. A manual selection in Settings takes precedence and uses its `hub` subfolder. Otherwise the overrides in priority order are `HF_HUB_CACHE`, `$HF_HOME/hub`, and `$XDG_CACHE_HOME/huggingface/hub`. Existing weights under `models/` are read-only fallbacks. New downloads always use the selected cache.

H3 checks `OPENDIRECTOR_LOCAL_H3_ROOT`, the saved installer location, and
`local-h3` under `OPENDIRECTOR_LOCAL_MODELS_ROOT` in that order. It falls back to
the project data subfolder `.opendirector/local-inference/local-h3`. Downloads are resumable and verified against the
pinned SHA-256 before a file is promoted out of its `.part` name.

## Requirements

- Windows x64 with an NVIDIA GPU. 8 GB of VRAM runs the lite tier through
  ComfyUI dynamic loading; 16 GB or more is comfortable.
- About 46.5 GiB of free disk space for t2v/i2v/flf2v (34.5 GiB of
  deduplicated weights plus a 12 GiB environment reserve); all four
  capabilities need about 63.2 GiB (51.2 GiB of deduplicated weights).
- An NVIDIA driver recent enough for CUDA 13 (the runtime bundles the CUDA
  libraries through PyTorch; the CUDA toolkit is not required).
- Network access to ModelScope, PyPI and GitHub Releases or its proxy for the first
  install. Generation is fully local afterwards.

## Installing and running

From the UI: **Settings → Model connections → Local models**, accept the license,
install a capability, then start the environment from the model card. The local
connection is created automatically with `protocol: comfyui`, `modelId: minimax-h3-lite`,
`connectionType: self_hosted`, `authMode: none` and the runtime URL.

From a shell:

```powershell
python -m opendirector.local_h3.cli status
python -m opendirector.local_h3.cli install --accept-license
python -m opendirector.local_h3.cli start
python -m opendirector.local_h3.cli generate --prompt "a fox in snow" --seconds 5 --out fox.mp4
```

HTTP endpoints used by the UI:

- `GET /api/local-h3/status`
- `GET /api/local-h3/hardware?capabilities=t2v,r2v` returns the hardware checks
  and `space` plan in bytes; an empty `capabilities=` reports a zero plan, while
  omitting the parameter keeps the default frame capabilities
- `GET /api/local-models/recipes/moss-image-sft-comfyui/space?accelerated=true`
  returns the same structured space plan for MOSS (runtime `ready`/`partial`/`missing`,
  per-volume new download, long-term usage, install peak, cached bytes and deficit,
  totals, `ok` and verified artifacts), derived from the same weight, runtime cache
  and volume checks used by installation admission
- `POST /api/local-h3/install` `{acceptLicense, reference}`
- `POST /api/local-h3/start`, `POST /api/local-h3/stop`
- `POST /api/local-h3/connection`

The server listens on `127.0.0.1:18188` (`OPENDIRECTOR_LOCAL_H3_PORT`). It is
started on demand and stopped when the API shuts down.

The ComfyUI API stays bound to loopback and is gated by a per-start token header
(`X-OpenDirector-Token`, written to `runtime.json` and sent by the managed
client); requests without it are rejected with 401. The health endpoint remains
readable so readiness probes work.

## Settings and capabilities

**Settings → Model connections** has two tabs: **API services** and **Local models**. The
local tab lists MiniMax H3 (lite) with its install/run state and the actions
deploy, stop, details and remove. Deploying opens a capability dialog:

- **Text to video**, **Image to video**, **First and last frames** share the
  `fl2va` diffusion model and the 8-step turbo LoRA.
- **Full reference** (`r2v`) downloads the `ref2va` diffusion model and its
  4-step LoRA, and unlocks reference mode in the video node.

The dialog shows a recommended-configuration table (OS, GPU, VRAM, RAM, disk,
driver), checked against the detected machine with ✓/✕, and per-capability
progress bars driven by `/api/local-h3/status`. Shared common weights are listed
once and each capability shows only the additional weight it contributes. The
space plan reports the selected capabilities' new download, long-term retained
size, install peak, cached bytes and per-volume deficit in GiB. It distinguishes
weight size from first-run traffic: new download counts only selected weights that
are not already verified in cache plus remaining runtime archive bytes, while the
environment reserve counts toward long-term usage and install peak rather than
traffic. The same plan shape and wording are used by Windows MOSS setup, including
cold install, fully or partially cached runtime archives, ready environment
occupancy, cached weights and per-volume deficits. It deduplicates
shared weights, subtracts verified complete cached weights and completed `.part`
chunks, reports whether the runtime package is ready, partially cached, or missing, and
splits peaks and deficits when the install root and weight cache are on
different volumes. Only complete current pinned runtime packages that pass SHA-256
verification and completed `.part` chunks reduce the runtime reserve; an old or incomplete extracted
runtime tree is not reusable cache, so repair/reinstall admission still reserves
space for a fresh extraction while the old tree remains on disk. Cached weight
files are SHA-256 verified before their size is deducted; positive and negative
verification results are stored in the application data directory
(`%LOCALAPPDATA%/OpenDirector/verified-weights.json` or
`~/.local/share/OpenDirector/verified-weights.json`) keyed by resolved path,
size, modification time, and expected hash, and are invalidated when the file
changes. UI hardware probes reuse valid credentials, while starting an
installation re-verifies every selected cached weight with SHA-256 before
computing the install peak and refreshes the stored result. Long-term usage
shows the replaced runtime estimate, or the actual ready environment occupancy
once ready. Install peak counts only the additional space still needed and does
not double-count cached files, so it can be lower than long-term usage. The
dialog explains the inference-environment reserve included in long-term usage
and install peak, disables download while a deficit remains, and
offers **Recheck space** after freeing disk space. The dialog only installs
capabilities; starting and stopping the service happens on the model card
(**Start environment** / **Stop model**). The connection is created
automatically once a capability set is installed, even while the service is
stopped. In that state the picker entry is disabled and explains that the local
service is not running; starting the runtime from the local model card enables
it again. Models that only expose first/last frames treat a single reference
image as the first frame.

CLI equivalents:

```powershell
python -m opendirector.local_h3.cli install --accept-license --capabilities t2v,i2v,flf2v
python -m opendirector.local_h3.cli install --accept-license --capabilities t2v,r2v
```

## Generation contract

The `comfyui` video protocol uses stock ComfyUI nodes:
`UNETLoader`, `CLIPLoader` (`minimax`), `VAELoader` (video and audio),
`MiniMaxH3ImageToVideo`, `BasicGuider`, `BasicScheduler`, `KSamplerSelect`,
`RandomNoise`, `SamplerCustomAdvanced`, `VAEDecode`, `VAEDecodeAudio`,
`CreateVideo`, `SaveVideo`.

The lite tier supports text-to-video and first/last frames at 480P and 768P,
4–15 seconds, 24 fps. Reference-to-video needs the `ref2va` diffusion artifact
(`install --reference`); it is not downloaded by default. The adapter resumes a
running prompt from `externalTaskId` instead of submitting a second job, and
reports an error when ComfyUI no longer has that prompt's history rather than
silently resubmitting.

Memory policy: under 48 GB of RAM the supervisor disables pinned memory, async
offload and the intermediate cache; under 10 GB of VRAM it also disables
dynamic VRAM and uses ComfyUI's estimate-based low-VRAM loading. Dynamic VRAM
streaming crashed during H3 sampling on an 8 GB RTX 5060, while the estimate
path completes the same job; the threshold can be overridden with
`OPENDIRECTOR_LOCAL_H3_ARGS`.

## Install location

The install dialog exposes the managed root. The Browse button opens the native
Windows folder picker on the API host; changing the path stops the runtime and
moves the installation directory (excluding the separate cache) to the chosen
absolute path, then records it in
`%LOCALAPPDATA%\OpenDirector\local-h3-root.json` so later starts reuse it.
The target must be empty.

## Uninstalling

The capability dialog can also remove installed capabilities. Shared weights
stay while another enabled capability still needs them (t2v/i2v/flf2v share the
fl2va diffusion model); uninstalling the last capability that needs a file
deletes it, while the common text encoder and VAEs remain for future installs.

The model card's **Remove** action offers two independent choices: uninstall the
inference framework (ComfyUI source and virtual environment, keeping weights) or
remove all model weights (all four capabilities, keeping the framework). Both
together delete everything. When no capability remains, the saved local video
connection is removed as well, so video nodes stop offering it.

## Port conflicts

The runtime prefers `18188`. On start it first adopts a healthy ComfyUI whose
argv points at this local-h3 root, even when `runtime.json` was lost (for
example after a crash or an app restart). If the port belongs to another
program it picks the next free port (18189–18218) and the saved model
connection is rewritten to that URL. Set `OPENDIRECTOR_LOCAL_H3_PORT` to force
a different base port. To inspect an occupant manually:

```powershell
Get-NetTCPConnection -LocalPort 18188 -State Listen
taskkill /PID <pid> /T /F
```

## Validation

```powershell
python -m pytest -q tests/test_local_h3.py
$env:OPENDIRECTOR_LOCAL_H3_E2E='1'
OPENDIRECTOR_LOCAL_H3_E2E=1 python -m pytest -q tests/test_local_h3_gpu.py
node scripts/check-i18n.mjs
node node_modules/typescript/bin/tsc --noEmit
```

The GPU test is opt-in because it needs the installed runtime and weights; it drives a real
generation through the same provider adapter the Job pipeline uses.

Real generation is validated by the CLI above; keep the produced MP4 and its
`ffprobe` facts as evidence.
