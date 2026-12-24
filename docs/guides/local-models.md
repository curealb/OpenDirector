# Local models

[简体中文](local-models.zh-CN.md)

## Choosing a local models folder

Open **Settings → General → Local models folder**. Click **Choose folder**, open the destination on the server and click **Select this folder**. Use the standalone button above the path to switch locations (**Switch drive** on Windows drives; **Locations** for Linux and macOS locations such as Home, `/`, or `/Volumes`). Enable **Show hidden folders** to browse folders such as .cache. OpenDirector resolves the weight cache in this order.

1. A manually selected home uses its `hub` subfolder. Choosing `D:\OpenDirector\huggingface` sets the cache to `D:\OpenDirector\huggingface\hub`, even when `HF_HUB_CACHE` is set. Choose a private home because it may contain sign-in data.
2. With no selection, OpenDirector checks `HF_HUB_CACHE`, then `hub` under `HF_HOME`, then `huggingface/hub` under `XDG_CACHE_HOME`.
3. Otherwise, the cache defaults to `~/.cache/huggingface/hub`.

Use **Clear selection** to follow the environment or defaults again. Changes take effect immediately. System variables and existing files stay unchanged. H3 and MOSS download new weights to this cache. They can still read matching weights from the installation’s `models` folder when missing from the cache.

Open **Change storage locations** in Windows MOSS setup or **Settings → General**. The project data folder holds projects, assets and project records. Inference environments default to its `.opendirector/local-inference/` subfolder. Choose a trusted private folder. App configuration stays under `~/.opendirector` by default. Change only **Local models folder** for weights and cache. Setup rechecks space automatically. Changing the project folder saves the current project and refreshes the workspace. Wait for tasks to finish and stop local models before switching. Existing files stay in place. Changing projects may require preparing the environment again.

## Model library

The usage bar refreshes about every three seconds while the panel is visible. Linux and Windows show total VRAM used on the displayed NVIDIA GPU across all processes. Apple Silicon shows estimated system-wide unified memory use (anonymous, wired and physically compressed pages). A dash means usage is unavailable.

Use **Library** to search by model or engine. Switch between cards and a list. **Show other platforms** reveals unavailable options and their requirements. If a model offers multiple recipes, select the engine on its card.

Select a model name marked ↗ in the library or its full repository ID under **Model weights** during setup to open the Hugging Face page without starting a download.

Cards and list rows use the publisher avatar bundled with the app. If no avatar is available, the media icon remains visible. Search for `MiniMaxAI/MiniMax-H3` to find MiniMax H3 Lite. The setup dialog links to MiniMax’s official model page. The Lite installer still downloads the quantized Comfy-Org files from ModelScope.

**Deployments** lists installed and in-progress setups. Start, stop or restart an idle model, or open **Logs**. Removing a managed Apple Silicon deployment keeps its weights. **Engines** shows platform requirements and models.

**Weights** lists cached catalog revisions and their dependencies. Open a snapshot folder entry to copy its path. Select a linked deployment to manage it. Remove all linked deployments before deleting a revision. Check other applications that use the same cache first. Shared files can reduce the space reclaimed.

On Windows, **Overall setup** tracks three stages for MOSS-Image-SFT. It prepares the environment and dependencies, downloads the model weights, then starts and registers the model. Each stage can take a different amount of time. **Current file** shows the percentage and speed for one package and resets for each new file. When the size is unknown, the panel shows bytes received. **All weights** measures the combined bytes of the required weights, including verified files reused from the cache. The model is available when the status changes to **Running**.

**Download source** identifies the selected mirror or official index. If pip reports a different host for the file link, **File host** shows it separately.

On Windows x64, open **MiniMax H3 Lite** to select video modes, review the hardware check and per-volume space plan in GiB, and accept the license before downloading. The plan deduplicates shared weights, deducts cached files, and separates new download, long-term usage, install peak and any deficit. Install peak is the additional space still needed on the target volume without double-counting cached files, so it can be lower than long-term usage. The service can run before a workflow loads the weights. See [Local H3](../development/local-h3-runtime.md).

## Deployment and service logs

Open **Installation details** during setup or **Logs** in **Deployments**. After the service starts, open **Service logs**. Scroll up to pause automatic scrolling. Select **Jump to latest** to resume.

Select the search icon to find text or the copy icon to copy the visible log. Select **Expand** to review earlier attempts, filter by stage or severity, or download the log. If setup fails, **Technical details** opens automatically. Review the suggested fix before retrying. A shared runtime file may include errors from other models.

The latest 30 attempts per recipe have stage boundaries. Older unindexed files are available separately. Each stage shows recent output up to 64 KiB, 800 lines and 4096 characters per line. Copy and download use the filtered view. **Copy diagnostics** includes the device, engine, attempt and last 80 unfiltered displayed lines. Review the content before sharing, even after automatic credential masking.

## Linux GPU setup

Open **Settings → Model connections → Local models**. Under **Engines**, choose **vLLM-Omni · CUDA → View models**. Other platforms can browse these models. To run one, the inference host needs Linux x86_64 with glibc 2.31 or newer, a CUDA 13 compatible NVIDIA driver and a GPU with at least 24 GiB of memory. Keep 16 GiB free for image generation or 8 GiB for audio.

The downloader uses the inference user’s Hugging Face cache. If the host already uses a trusted mirror, the CUDA downloader respects its optional `HF_ENDPOINT`. The downloader does not automatically send cached Hugging Face credentials to third-party mirrors. Complete, validated CUDA weights are reused without contacting the Hub.

1. Select **Set up model**. Check the free space for both the runtime and the weights. MOSS-Image-SFT and MOSS-Image-Base need room for both the original weights and a separate copy with the four-step LoRA merged in.
2. Select **Download and start**. On first use, OpenDirector installs an isolated CUDA environment shared by these models. It downloads the pinned model and its dependencies from Hugging Face, prepares the inference configuration and merges the LoRA for MOSS-Image. Audio models also fetch their required files automatically, including the MOSS audio tokenizer and YuE2 decoder where needed.
3. Watch progress in **Deployments**. Setup continues after you close Settings. OpenDirector checks the local service before the model appears in the picker. If setup fails, check the message and logs, fix the issue and retry. Setup reuses available files.

Stop idle models to release GPU memory. Removing the deployment keeps the downloaded weights. The inference service listens only on the host's loopback address.

## Single-owner LAN preview on Linux

Build the web UI and install the Python dependencies on Linux. Use a dedicated unprivileged account and workspace. Supply a trusted TLS certificate for the private IPv4 address. Generate the password only on first setup. Protect both the key and the password file.

```sh
umask 077
test -e od.password || openssl rand -hex 20 > od.password
python -m opendirector_api.lan --address 192.168.1.10 --port 18000 \
  --cert server.crt --key server.key --password-file od.password
```

Open `https://192.168.1.10:18000` from the trusted network. Verify the certificate before entering username `od` and the password in `od.password`. This account controls the whole workspace, including media, model settings and the assistant. Keep it off the public internet and use a dedicated browser profile because browsers may cache credentials.

Connect an existing vLLM-Omni image service as a self-hosted OpenAI-compatible provider, for example `http://127.0.0.1:8096/v1` on the server. Reserve `moss-image-sft-8step` for a matching deployment. It requests eight steps, guidance 1.0 and flow shift 5.0. Skip manual connection setup for a managed deployment.

### Forward the workspace over SSH

For an SSH client that listens on port 38000, append `--ssh-browser-port 38000` to the server command above. This keeps the HTTPS listener and adds HTTP on the server's `127.0.0.1:18000` in the same process. Without the flag, only HTTPS is available. Both ports must be between 1024 and 65535. Leave the server's loopback port free.

On the client, replace `workspace-host` with your SSH host alias and run:

```sh
ssh -a -NT -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
  -L 127.0.0.1:38000:127.0.0.1:18000 workspace-host
```

Open exactly `http://127.0.0.1:38000` and sign in with the same workspace credentials. The browser port must match the flag. SSH encrypts the network hop. Both HTTP endpoints are loopback only. Use trusted machines and confirm the tunnel owns the local port before entering credentials. Never expose either endpoint to the network.

For automatic reconnection on macOS, run the same command as a per-user LaunchAgent with `/usr/bin/ssh`, `-o BatchMode=yes`, `RunAtLoad`, and `KeepAlive` after verifying the host key and noninteractive login. Keep the workspace password out of the agent. Unload the agent before reusing the port.

## Agent and CLI

Ask the assistant to list local models or start and stop an installed model. Use Settings to accept licenses, install models or remove files. A busy model stays running.

Run `opendirector model local` to find the recipe and deployment IDs. Pass both to `opendirector model local --action start --recipe <recipe> --deployment <id>`. Check the list again for readiness. Each generation job keeps its original engine and recipe even if you switch later.

## Apple Silicon

Open **Settings → Model connections → Local models** on an Apple Silicon Mac
running macOS 15 or later. The application Host must use Python 3.12. Choose a model, inspect the device,
download size and free disk space, then select **Download and start**.

Managed models use the same pinned Python/vLLM/Omni/Metal/PyTorch environment.
The inference environment is separate from the application's Python Host.
On the first deployment, the Host prepares the shared environment. Later
deployments reuse it and download only the selected model's weights and declared
dependencies. Model revisions and the runtime dependency set are recorded.

Cards and deployment details show downloaded bytes, the total including required
models, a percentage and a recent network transfer speed. Cached and resumed
bytes contribute to completion, while network speed measures received bytes.
During startup, the page shows process launch, waiting for loading/service
response, health/model-identity checks and registration, with elapsed time for
the current phase.

Setup runs in the Host and continues after closing Settings or hiding the desktop
window. Canceling setup preserves the download cache; **Resume setup** continues
the same pinned revision. Quitting the application stops setup and owned model
processes. Restarted deployments are shown as stopped until started again.
The CLI keeps a parent-control pipe to its API process. Exiting the launcher
also shuts down the API; exiting the API closes each model supervisor's control
pipe. Shutdown stops models concurrently and allows workers a grace period
before forcing termination. Wait for the launcher to return before starting it
again. Model files and download caches are retained.

Multiple local models can download and run concurrently. Only preparation of the
shared runtime is serialized; after it is ready, each model owns its download,
process and port. Starting or stopping one model leaves the others running. Active
generation, transcription and voice requests prevent stopping that particular
model. Stop idle models when their memory is needed. A crashed service is marked
unavailable rather than being treated as a running model.

After the service reports health and the expected model identity, the application
registers its connection automatically. Select images or TTS in the existing media
model picker. Stopped entries can be started from that picker and become selectable
once ready. Managed connections are edited and removed on the Local models page.
Removing a deployment keeps its cached weights for later setup.

Select **Breeze-TTS-2** in an audio node on Apple Silicon. The download
includes the audio tokenizer and totals about 7.7 GB. Review the
[model license](https://huggingface.co/BreezeBlue/Breeze-TTS-2/blob/main/LICENSE).
Keep the default voice for ordinary English or Chinese speech.

To clone a voice, open **Voice library**, then **My voices** and **Create voice**.
Upload a recording you have permission to use. Enter its exact transcript
and a voice name other than `default`. You can edit the prefilled recording ID
before submitting or select **Regenerate** to replace just the ID. This local ID does not establish permission. After creation,
enter the new lines in **Text to read** and select **Generate**.
Reuse the voice in other projects on the same local deployment. If you delete
the voice, select another voice before generating again.

MOSS-TTS-Nano also needs MOSS-Audio-Tokenizer-Nano; both are downloaded. Add a
reference recording in the existing voice library and choose a compatible voice
before synthesizing speech. A `default` voice without reference audio is insufficient.

For local transcription with vLLM-Metal, start **Qwen3-ASR-0.6B** in **Local models**.
Select an audio or video asset and click **Transcribe speech**. If the only
candidate is ready, transcription starts immediately. With multiple candidates,
the panel prefers a ready model. Confirm the selection before submitting.
A remote service with unknown availability also requires confirmation.
If no model is available, open **Model settings** to start or connect one.

Qwen3-ASR-0.6B saves a UTF-8 text file in the project. For a second file with
timestamped speaker segments in JSON, choose **MOSS-Transcribe-Diarize** instead.

Agents and the CLI submit with `audio transcribe` and query, cancel or publish
with `audio transcription-task`. See the [CLI guide](cli.md#speech-transcription--语音转录).

The managed MOSS transcription worker on Apple Silicon synchronizes Metal before
sampling and before reading tokens on the CPU. It runs one request at a time
with a 2 GiB KV cache and a 16,384-token context shared by input and output.
If a long recording exceeds this limit, split it into shorter clips. These
settings apply only to MOSS-Transcribe-Diarize.

### YuE2-3B music generation (experimental)

On Apple Silicon, choose **Settings → Model connections → Local models → Audio → YuE2-3B** and select **Download and start**. OpenDirector uses the shared Metal environment and downloads the pinned model and decoder if missing from the cache. Stopping or removing a deployment keeps the weights.

## Compatibility and diagnostics

The local MOSS and Qwen3-ASR models are experimental.
The installer and service checks do not establish perceptual quality, acceptable
latency, or support on 16 GB devices. Verify each model on the intended device
before declaring a supported tier. Local MOSS image generation currently exposes
512×512 and 1024×1024 text-to-image requests, with 50 steps, CFG 3 and flow shift 5.
Image editing is not advertised for these checkpoints.
MOSS image requests allow up to 30 minutes for the synchronous image response.
The optional capability endpoint may return 404 on this pinned Omni version;
that means no capability declaration is available, rather than that image
generation is disabled. Invalid gateway credentials return `local_model_auth`
(403); an authenticated request to a stopped model returns `local_model_stopped`
(503). A timed-out synchronous request has no remote task ID to resume; check
the model log before starting a new attempt.

Initial development checks used a freshly installed shared runtime on one
48 GiB Apple Silicon Mac: MOSS-Image-Base returned a 512×512 PNG with 10 steps,
MOSS-TTS-Nano produced a decodable MP3 from a registered reference recording,
and MOSS-Transcribe-Diarize returned text and timestamped speaker segments from
a short single-speaker recording. The image request reported a peak near
28.2 GiB. SFT, 1024×1024 output, the default 50-step run, multi-speaker accuracy,
and 16 GB hardware still need separate real-device checks. Image weights were
already cached; these checks are not clean-device desktop-installer acceptance.
Nano and Transcribe were also started together and served concurrent real
requests; stopping Transcribe left Nano running. A separate fresh-cache download
checked byte accounting and network speed through the Nano codec dependency.

The Storage and logs disclosure shows the weight cache and managed directory
separately. New deployments reuse the user's Hugging Face cache at `$HF_HOME/hub`.
Without `HF_HOME`, it defaults to `$XDG_CACHE_HOME/huggingface/hub`, then
`~/.cache/huggingface/hub`. An explicit `HF_HUB_CACHE` takes precedence for weights.
Set these variables
before starting the app. An app opened from Finder does not necessarily inherit
variables from terminal profiles.

The setup wizard reports free space for the inference environment and model-weight
cache separately, refreshing both with status queries. If a directory does not yet
exist, its nearest existing ancestor determines the filesystem; directory symlinks
are resolved to their targets. Initial environment preparation checks the runtime
volume. Weight downloads check uncached bytes plus reserved space on the HF cache
volume. Free space on one volume does not satisfy the other volume's requirement.

The Hugging Face downloader reuses existing files for the same repository and
pinned revision and downloads missing files. Deployment still queries version and
file metadata online. Downloads in ordinary folders are not automatically treated
as Hub cache entries. The shared cache's permissions and `refs/main` are left
unchanged, and removing a deployment retains its weights. Models and their pinned
dependencies load from the currently configured HF cache. If a deployment record
points to another directory, remove the record and set up the model again.
Existing weights are not moved or deleted. If another tool removes required cached
files, remove the deployment record and set it up again to restore them.

Inference environments, deployment state, reference recordings, dynamic modules
and logs remain application-managed. Desktop and source/API runs default to `.opendirector/local-inference/` under the project data folder. Logs live in `logs/`.
`runtime.log` diagnoses environment preparation; model-specific logs diagnose
downloads and startup. Disk shortage, interrupted downloads and startup failures
are reported separately.

The first implementation prepares the runtime on demand. It does not yet ship an
Omni runtime inside the desktop installer. A release that claims issue #706's
bundled-runtime acceptance also needs packaged-runtime delivery and clean-device
inference evidence.

## Local model download sources

Create `download-sources.toml` in the local inference directory above and restart
OpenDirector. All local model installers share it, including Windows H3 and MOSS.
The example keeps the default third-party Hugging Face mirror and replaces the PyPI
mirror list. Only add sources you trust with your IP and requested package or model
paths. Some models execute repository code. A matching revision alone cannot
authenticate a mirror's files.

```toml
[policy]
mode = "auto"
probe_timeout_ms = 6000
cooldown_seconds = 600

[sources.huggingface]
mirrors = ["https://hf-mirror.com"]

[sources.pypi]
mirrors = ["https://pypi.tuna.tsinghua.edu.cn/packages/"]
```

- Each install or download selects a source once per category before the first
  transfer in that category. All its files use that source. Clients may retry
  the same source. A missing package, exhausted retries or an integrity failure
  stops the operation. Start a new attempt to select sources again.
- `auto` and `prefer-mirrors` choose the fastest responsive mirror and use the
  official source only after all probe rounds fail. Each round probes eligible mirrors in parallel with a default timeout of 6 seconds. If none passes, up to three retries follow after delays of 0.5, 1 and 2 seconds. `custom` probes
  only configured mirrors. `official-only` and invalid settings disable mirrors.
  Defaults include Tsinghua and Alibaba Cloud for pip, Nanjing University and
  Shanghai Jiao Tong University for CUDA 13.0, npmmirror for Python and
  hf-mirror.com for models.
- A nonempty `HF_ENDPOINT` pins Hub downloads even in `official-only` mode.
  Unset it to use TOML selection. Hub workers disable implicit login on
  nonofficial endpoints.
- Each list replaces one built-in list. Use up to eight HTTPS URLs without credentials,
  queries or fragments. Official addresses are fixed in the bundled TOML. Probe timeout
  accepts 100–15000 ms and cooldown accepts 0–86400 seconds. Each request tries each
  selected endpoint at most once after client retries. See `source-health.json` for
  mirror cooldowns and previous frozen package routes.

| Source key | Mirror format |
| --- | --- |
| `pypi` | Package file prefix ending in `/packages/`. Defaults to Tsinghua, USTC and Alibaba Cloud |
| `torch-mac` | PyTorch nightly CPU wheel prefix. Defaults to Alibaba Cloud |
| `github` | Prefix replacing the GitHub host for hashed wheels and archives |
| `python` | uv managed CPython release download prefix for CUDA |
| `huggingface` | Hub API and resolve endpoint for snapshots, dependencies, adapters and Windows MOSS |
| `modelscope` | ModelScope base URL for H3 files |
| `comfyui-portable` | Proxy prefix for the full GitHub release URL. Defaults to gh-proxy.com |

Frozen sync tries the offline cache first. It probes the missing locked file
if known, otherwise a universal wheel. uv checks the locked hashes.
Hub snapshot probes check revision metadata and sample a file.
A CDN redirect can still reach an upstream host. Windows downloads check size and
SHA-256. For ComfyUI, setup probes a byte range of the official NVIDIA archive through the proxy and uses GitHub directly if the probe fails in auto mode. It verifies both 7zr and the archive before extraction. Setup also verifies a 2 MB C++ runtime from PyPI or its selected mirror and installs it inside the portable directory without changing Windows. These settings do not change
desktop update links or remote generation services.

## Development and configuration

`packages/core/src/opendirector/domain/local-model-recipes.json` owns the single
runtime pin set, checkpoint revisions, dependencies and launch arguments. The UI
submits recipe IDs; it cannot submit shell commands or arbitrary launch arguments.
`local-models.json` stores deployments and their stable model configuration IDs;
the existing `.opendirector/models.json` stores consumer connections. Never
persist a PID or a port as proof of readiness.

Use `OPENDIRECTOR_LOCAL_MODELS_ROOT` to override the managed directory. All vLLM-Omni models on a platform share one versioned environment. Upgrades use a separate directory and preserve the previous version and cached weights. If dependencies are missing, stop the models using that environment and start again to repair it.

The application ships uv 0.11.16. Deployment uses `uv sync --frozen` with the
packaged `domain/local-omni-runtime/pyproject.toml` and `uv.lock`; users do not
need uv, Git, or another Python installation. The lock fixes all 235 package
versions, artifact URLs and hashes. Omni and Metal's pinned MLX-LM use source archives
at exact upstream commits, with explicit build metadata, so Git is not required.
The recipe validates the project and lock SHA-256 before installation. Each
Host incarnation synchronizes the environment before checking core versions,
including when a previous ready manifest exists. Interrupted installation can
reuse the uv download cache; model weights remain separate.

The runtime fixes Omni's official main at
`bd7b9d822abb74bca2c407d983368967762521e7`, paired with vLLM 0.35.0 CPU and
Metal 0.35.0. The source is installed without downstream patches. This is an
upstream snapshot, not a published Omni release; its build metadata is
`0.35.0.dev0+gbd7b9d8.cpu`. It includes the
[MOSS-Image MPS warmup fix](https://github.com/vllm-project/vllm-omni/pull/11025)
that is absent from the older Omni 0.34.0 release.

Metal's native extensions require exact PyTorch and MLX builds:
PyTorch 2.16.0.dev20261130, torchvision 0.30.0.dev20261130,
torchaudio 2.11.0.dev20261130 and MLX 0.32.5. The lock uses the official Torch
artifact URLs and SHA-256 hashes directly rather than the rolling nightly
index. The explicit Torch override follows Metal's own installer; vLLM's
Darwin Torch metadata pin is different. Runtime verification checks both the
MPS/Torch and MLX native ABI stamps as well as package versions.

To update the shared runtime, select an exact upstream Omni commit and a
matching engine/Metal/Torch/MLX combination in the runtime project. Regenerate
`uv.lock`, update the recipe's runtime identity, versions and project/lock
SHA-256 values together, and run the runtime installer checks. Changing a
version only in the recipe does not update a frozen environment. Model recipes
continue to share this single runtime. Qualify installation in an empty
environment and check real image, TTS and ASR behavior before shipping. Cached
downloads and model weights must be identified in the evidence; a successful
Host startup does not establish model compatibility. uv locking cannot
guarantee permanent third-party artifact hosting.

The Host owns an authenticated loopback gateway and supervised model processes.
The gateway checks the current deployment before forwarding requests, tracks
active calls, and keeps the model's actual service port out of saved connections.
Each Host incarnation rotates gateway credentials. Closing the supervisor's
parent control pipe terminates the model's process group, including workers.

Lifecycle controls use a lock per recipe. Start waits for an earlier stop or
remove, then reads the current deployment again; an old deployment ID cannot
recreate a removed record. Process references remain owned until shutdown
finishes, including interrupted failure cleanup. The monitor checks the exact
process object before acting on a snapshot. Other recipes remain independent.
The gateway leaves signal handling to the outer API server; supervisors drain
their own process groups, and repeated Ctrl+C must not interrupt that cleanup.

Inference subprocesses exclude the Host's Python and virtual environment
variables. Explicit isolated/no-bytecode flags also prevent bundled imports
from writing into the signed application. Package verification reads metadata
before importing native libraries; native ABI verification is still required.
The temporary port reservation is released before launching Omni, so a bind
collision must fail readiness rather than register an unrelated service.

Download accounting tracks total and cached bytes for each artifact. Its silent
tqdm adapter keeps the fields required by Xet while emitting JSON progress;
idle callbacks let reported transfer speed decrease. Nested model repositories
are resolved to pinned cached snapshots through model configuration overrides
before offline serving, without patching upstream model code or shared branch
references. The image
adapter allows long synchronous inference because higher resolutions and more
sampling steps can exceed a four-minute provider timeout. Browser regression
checks use actual wheel events, since click helpers can scroll hidden overflow
without proving that users can reach the panel's bottom.

Run the focused checks with:

```sh
.venv/bin/python -m pytest tests/python/providers/test_local_models.py tests/python/providers/test_self_hosted.py tests/python/providers/test_speech_transcription.py -q
npm run build
npm run check:i18n
.venv/bin/python scripts/generate_contracts.py --check
```

Transport and supervisor checks need loopback binding and permission to inspect
their own subprocesses. These tests use fake inference and real HTTP/media/assets;
they do not download models or establish GPU compatibility.

## Generate images with MOSS-Image-SFT on Windows

Before downloading, the setup screen verifies cached weights and shows a per-volume space plan in GiB like H3: actual new download, long-term usage, install peak, available space and any deficit. Weight size is not the first-run traffic: on a cold install the new download also includes the remaining ComfyUI runtime archive bytes (about 1.92 GiB), while the 12 GiB environment reserve is not traffic and counts only toward long-term usage and install peak. Install peak counts only additional space still needed and can be lower than long-term usage when files are cached. When the runtime archives are fully or partially cached, or the environment is ready, the plan reports cached bytes, remaining runtime download and actual ready-environment occupancy separately. When both folders share a drive, the two requirements are added together. Changing Turbo LoRA recalculates the estimate. Free the indicated space and select **Recheck space** to continue.

On Windows x64, choose **MOSS-Image-SFT** with **ComfyUI · CUDA** in the local model library.
OpenDirector checks the NVIDIA GPU and driver before setup and checks PyTorch CUDA access at startup.
Setup selects the diffusion model by GPU memory. A 16 GB or larger card uses BF16.
A 12 GB card uses INT8. On 6 GB and 8 GB cards, ComfyUI also offloads weights to system memory.
These low-memory settings are experimental. The **Turbo LoRA** switch controls sampling independently.
Select **Download and start** to prepare managed ComfyUI and download the selected model, text encoder
and VAE from Hugging Face. OpenDirector verifies the weights and stores them in the local model cache. The runtime uses the managed `local-moss-sft` subfolder, separate from H3. ComfyUI loads the model
on the first request, so startup alone cannot confirm that enough GPU memory is available.

**Turbo LoRA** defaults to on. First use downloads lvladikov’s rank-64 adapter for ComfyUI.
The four-step workflow uses Euler, CFG 1, strength 1 and manual sigmas `1, 0.910, 0.717, 0.024, 0`.
Turn the switch off for 50 steps. Stop a running deployment before switching.
Select the local model on an image node and enter a prompt, or ask the assistant to generate
an image with it. This recipe accepts text only. Removing the deployment keeps the downloaded weights.

## Enable four-step MOSS-Image generation on Apple Silicon

**Turbo LoRA** defaults to on even before the adapter is downloaded. When you deploy or start the model,
OpenDirector downloads the matching file to the Hugging Face cache if needed. Turn it off to skip this download.

For manual installation, download the file for your model. Under the local inference directory shown in Settings,
create the matching folder. Place the file there or link it from your Hugging Face cache.

| Model | Rank-64 LoRA | Folder |
| --- | --- | --- |
| MOSS-Image-Base | [moss_base_4step_rank_64_lora.safetensors](https://huggingface.co/lvladikov/MOSS-Base-Distill-4step-LoRA/resolve/a46e7c37af41c46a28bb19cc982de7edca2290d8/moss_base_4step_rank_64_lora.safetensors) | `adapters/moss-image-base/` |
| MOSS-Image-SFT | [moss_sft_4step_rank_64_lora.safetensors](https://huggingface.co/lvladikov/MOSS-SFT-Distill-4step-LoRA/resolve/a4d7d0e0fdb301ff373ef5db0dc3a51294d6a18c/moss_sft_4step_rank_64_lora.safetensors) | `adapters/moss-image-sft/` |

Refresh the model library and select **Supports LoRA acceleration**.
Stop the model before changing the switch. Each deployment remembers your choice at startup.
Turn it off to use 50 steps. Remote services keep their defaults.

The worker checks the file's SHA-256 before applying it. Swapped or damaged weights
block accelerated startup. Check the log for 252 active projections.
Four-step generation uses CFG 1 and flow shift 5. Image details can change.
The CPU prompt encoder loads for each prompt and releases memory before denoising.
Startup and encoding can take minutes. Queued jobs stop for review if the adapter changes.
