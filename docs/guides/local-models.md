# Local models

[简体中文](local-models.zh-CN.md)

## Model library

Use **Library** to search by model or engine. Switch between cards and a list. **Show other platforms** reveals unavailable options and their requirements. If a model offers multiple recipes, select the engine on its card.
**Deployments** lists installed and in-progress setups. Start, stop or restart an idle model, or copy its log path. Removing a managed MOSS deployment keeps its weights. **Engines** shows platform requirements and models.

**Weights** lists cached catalog revisions and their dependencies. Open a snapshot folder entry to copy its path. Select a linked deployment to manage it. Remove all linked deployments before deleting a revision. Check other applications that use the same cache first. Shared files can reduce the space reclaimed.

The library checks the machine that runs inference. Linux CUDA deployment is not available yet. You can still use API services.

On Windows x64, open **MiniMax H3 Lite** to select video modes, review the hardware check, and accept the license before downloading. The service can run before a workflow loads the weights. See [Local H3](../development/local-h3-runtime.md).

## Apple Silicon

Open **Settings → Model connections → Local models** on an Apple Silicon Mac
running macOS 15 or later. The application Host must use Python 3.12. Choose a model, inspect the device,
download size and free disk space, then select **Download and start**.

Every model uses the same pinned Python/vLLM/Omni/Metal/PyTorch environment.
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

MOSS-TTS-Nano also needs MOSS-Audio-Tokenizer-Nano; both are downloaded. Add a
reference recording in the existing voice library and choose a compatible voice
before synthesizing speech. A `default` voice without reference audio is insufficient.

For recognition, choose **Transcribe speech** on one audio or video asset. The
transcription model is a tool model, separate from speech synthesis. The tool saves
the transcript as UTF-8 text and the original structured response as JSON, including
segment timestamps and speaker information. Tool tasks use the existing project
asset, cancellation and reopening mechanisms.
Agents and the CLI submit with `audio transcribe` and query, cancel or publish
with `audio transcription-task`. See the [CLI guide](cli.md#speech-transcription--语音转录).

## Compatibility and diagnostics

The supplied MOSS image, TTS and recognition entries are experimental candidates.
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
and logs remain application-managed. The desktop default
is `~/Library/Application Support/OpenDirector/local-inference/`; source/API runs
use `<OPENDIRECTOR_ROOT>/.opendirector/local-inference/`. Logs live in `logs/`.
`runtime.log` diagnoses environment preparation; model-specific logs diagnose
downloads and startup. Disk shortage, interrupted downloads and startup failures
are reported separately.

The first implementation prepares the runtime on demand. It does not yet ship an
Omni runtime inside the desktop installer. A release that claims issue #706's
bundled-runtime acceptance also needs packaged-runtime delivery and clean-device
inference evidence.

## Development and configuration

`packages/core/src/opendirector/domain/local-model-recipes.json` owns the single
runtime pin set, checkpoint revisions, dependencies and launch arguments. The UI
submits recipe IDs; it cannot submit shell commands or arbitrary launch arguments.
`local-models.json` stores deployments and their stable model configuration IDs;
the existing `.opendirector/models.json` stores consumer connections. Never
persist a PID or a port as proof of readiness.

`OPENDIRECTOR_LOCAL_MODELS_ROOT` overrides the managed directory. For development
only, `OPENDIRECTOR_OMNI_PYTHON` can point at an already prepared inference Python.
Its core package versions must match the shared runtime manifest; the application
does not install into or change this external environment.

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
.venv/bin/python -m pytest tests/python/providers/test_local_models.py tests/python/providers/test_local_inference_transport.py tests/python/providers/test_speech_transcription.py -q
npm run build
npm run check:i18n
.venv/bin/python scripts/generate_contracts.py --check
```

Transport and supervisor checks need loopback binding and permission to inspect
their own subprocesses. These tests use fake inference and real HTTP/media/assets;
they do not download models or establish GPU compatibility.
