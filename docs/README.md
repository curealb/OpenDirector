# OpenDirector documentation

This directory is the entry point for the repository's shared documentation. The documents below are tracked with the code; developers do not need local historical material, chat records, or neighboring repositories to use them.

## Reading order and responsibilities

| Document | What it covers | When to update it |
| --- | --- | --- |
| [Development guidance](../AGENTS.md) | Product direction and enduring principles | Architecture principles or product boundaries change |
| [Contributing](../CONTRIBUTING.md) | Label taxonomy, how to pick labels, and what a PR must satisfy | Process, labels, or submission requirements change |
| [Unified project architecture](architecture/unified-project.md) | Business objects, shared entry points, and interaction rules | Object responsibilities, commands, persistence, or interaction rules change |
| [Workspace modes RFC (中文)](architecture/workspace-modes-rfc.zh-CN.md) | Chat and canvas creation, first-run selection, docked and floating chat, result editing, and acceptance criteria | The mode design or its acceptance criteria change |
| [Desktop architecture](architecture/desktop.md) ([中文](architecture/desktop.zh-CN.md)) | Electron, the Python Host, project storage, and shutdown behavior | Process, request, storage, or lifecycle boundaries change |
| [Test contracts](architecture/test-contracts.md) | Test/production boundaries, how to avoid stale assertions and environment-dependent red runs | Test infrastructure, capability gates, or contract ownership change |
| [Capability mapping contract](architecture/capability-contract.md) | Evidenced upstream vocabulary, the `(operation, profile) → capability` table, the untranslatable declarations, and how it feeds discovery | Upstream vocabulary, capability ids, or discovery matching change |
| [Roadmap](development/roadmap.md) | Capability dependencies and delivery criteria | Scope, dependencies, or acceptance criteria change |
| [Validation guide](development/validation.md) | Reproducible checks and evidence requirements | Tools, runtime requirements, or validation entry points change |
| [Agent turn timing](development/agent-timing.md) ([中文](development/agent-timing.zh-CN.md)) | Where one agent turn spends its time, and the pre-registered bands that decide the next optimization | The ledger, its reader, or a decision band changes |
| [Motion path benchmark](development/motion-path-benchmark.md) ([中文](development/motion-path-benchmark.zh-CN.md)) | Controlled 3x2 timing comparison and stage decomposition between Main Chat and Motion Director for 30s Web Motion generation | The benchmark runner, stage rules, or controlled baseline changes |
| [CI layer assessment](development/ci-layer-assessment.md) | Timing evidence, critical PR representatives and staged Python classification | Measured evidence or classification decisions change |
| [Issue #87 Windows handoff](development/issue-87-windows-handoff.md) ([中文](development/issue-87-windows-handoff.zh-CN.md)) | Native ACL repair and final text acceptance | The shared checkpoint or native validation scope changes |
| [Development lessons](development/lessons.md) | Risks identified from recent fixes | New evidence emerges or a lesson no longer applies |
| [Project memory sidecar](development/agent-memory.md) | P1 opt-in project memory storage, deterministic extraction, envelope injection, HTTP API, and performance bounds | Memory schema, extraction rules, API, or switch semantics change |
| [CI failure patterns](development/ci-failures.md) | Known timing-sensitive CI failures and how to tell flakes from regressions | A pattern is fixed, newly observed, or the watchlist changes |
| [Public website](../website/README.md) | Local preview, installer links, and GitHub Pages deployment | Website deployment or installer publishing changes |
| [Release tags and daily cuts](development/release.md) | Public SemVer tags and the daily patch cut | The tag scheme, daily cut gate, or version-field set changes |
| [UI performance design](development/ui-performance.md) | Interaction design principles, latency budgets, and measurement | A UI performance principle, target, or measurement method changes |
| [macOS installation validation](development/macos-install-validation.md) | Installation and usage scenarios verified on Apple Silicon | The corresponding acceptance checks are repeated |
| [Bilingual interface](development/i18n.md) | Language selection, message organization, and checks | Language policy, message structure, or checks change |
| [H3 conditioning features](development/h3-conditioning-features.md) (中文) | Structure control, latent continuation, masked editing and keyframes for self-hosted H3 models, with measured results | The H3 request shapes or the vLLM-Omni capabilities they rely on change |
| [Docker](guides/docker.md) ([中文](guides/docker.zh-CN.md)) | Local container startup, storage and recovery | Image or Compose changes |
| [Python installation and packaging](development/packaging.md) | Installation, platform wheel builds, and isolated verification | Packaging, resource paths, or build process changes |
| [Character Replacement Workshop](guides/character-workshop.md) ([中文](guides/character-workshop.zh-CN.md)) | Video import, scene detection, person anchors, reference generation, candidates and backend export | Workshop capabilities or recovery semantics change |
| [Business CLI](guides/cli.md) | Querying, editing, and generating through a terminal or Agent Shell | Commands, authorization, or receipt semantics change |
| [DeepSeek Harness plugin](../plugins/deepseek-harness/README.md) | Installing the DSH bundle and editing an OpenDirector project from DSH | Plugin setup, tools, or creation workflows change |
| [Video model capabilities](guides/video-model-capabilities.md) ([中文](guides/video-model-capabilities.zh-CN.md)) | Declaring output specifications supported by a service | Configuration fields or capability integration changes |
| [OpenDev video services](guides/opendev-video.md) ([中文](guides/opendev-video.zh-CN.md)) | MAGI-2, Seedance and NextLabs local image uploads | Provider setup or reference upload changes |
| [Video gateway](guides/video-gateway.md) ([中文](guides/video-gateway.zh-CN.md)) | Serving several H3 LoRA variants from one vLLM-Omni server through the gateway started with the application | Gateway configuration keys, startup, or rewrite behavior change |
| [Model availability / 模型可用状态](guides/model-availability.md) | Optional runtime declarations, automatic checks, shared admission and API/CLI/Agent queries | Capability protocol, refresh, or acceptance rules change |
| [Local models](guides/local-models.md) ([中文](guides/local-models.zh-CN.md)) | Shared Omni runtime, deployment wizard, managed lifecycle and speech transcription | Local deployment, runtime pins, lifecycle or transcription changes |
| [Ark video references / 方舟视频参考](guides/ark-video-references.md) | Connection-owned TOS configuration, video input transmission and recovery | Ark video references or transport requirements change |
| [OpenAI Images](guides/openai-images.md) | Wiring gpt-image as an optional image service, request shape and failures | Integration fields, capability scope, or the OpenAI interface change |
| [RunningHub](guides/runninghub.md) ([中文](guides/runninghub.zh-CN.md)) | Kling 4.5 Preview text, frame inputs and draft conversion | RunningHub connection, inputs or draft eligibility change |
| [Kling video](guides/kling-video.md) ([中文](guides/kling-video.zh-CN.md)) | Kling 4.5 Preview drafts, 4.0 and Flash setup, model-specific inputs, and recovery limits | Kling inputs, model declarations, or recovery behavior change |
| [BigModel video](guides/bigmodel-video.md) ([中文](guides/bigmodel-video.zh-CN.md)) | CogVideoX-3 text, single-image and first/last-frame generation, task recovery and adoption | BigModel protocol, inputs, output sizes or recovery behavior change |
| [BigModel GLM-Image](guides/bigmodel-image.md) ([中文](guides/bigmodel-image.zh-CN.md)) | Account setup, text-to-image generation, adoption and recovery | BigModel integration fields or behavior change |
| [GLM-Image validation](development/glm-image-validation.md) | Real provider workflow screenshots and automated checks | GLM-Image acceptance is repeated |
| [Seed Audio 1.5 follow-up validation](development/seed-audio-1-5-followups.md) | Before/after screenshots and recordings for the composer, voice library, video link and captions | The captured workflow or evidence changes |
| [Desktop application](development/desktop.md) ([中文](development/desktop.zh-CN.md)) | Desktop build, CLI registration, and release checks | Build, CLI registration, or release checks change |
| [Assistant turn timing](development/turn-timing.md) ([中文](development/turn-timing.zh-CN.md)) | Turn duration fields, measurement boundary, states, and the Trace Timing Overview design | Timing fields, boundary, or Trace overview design change |
| [Agent runtime](architecture/agent-runtime.md) | Agent runtime architecture and Job origin tracing | Runtime architecture or Job origin semantics change |

The root [README](../README.md) introduces the product and examples and links to quick-start and documentation. See [installation and updates](guides/installation.md) ([中文](guides/installation.zh-CN.md)) for installation, and the [user guide](guides/user-guide.md) ([中文](guides/user-guide.zh-CN.md)) for configuration, creation, and troubleshooting. The README does not contain the full manual, implementation architecture, development tests, research sources, or iteration history. Source code and generated contracts describe the implementation; architecture and roadmap documents describe goals and do not establish that a capability is already available.

## Directory conventions

```text
AGENTS.md                 Long-term development guidance
README.md                 Product and getting-started entry point
docs/
  README.md               Documentation index and maintenance rules
  architecture/           Architecture, business semantics, and design decisions
  development/            Roadmap, development process, and validation
  guides/                 Instructions for users and integrators
```

Historical material and temporary artifacts do not automatically become official documentation. Ignore rules reserve the root of `docs/` for local historical files; put new shared documents in the maintained subdirectories above and explicitly add them to Git. Do not restore all old directories or delete local material merely to tidy the index.

## Maintenance rules

1. **Give each fact one primary home.** Put enduring principles in the development guidance, architecture semantics in architecture documentation, and operational instructions in guides. Link from other documents to avoid divergent copies.
2. **Separate goals, plans, and facts.** Architecture documents do not track progress; the roadmap records dependencies and gates. Prefer issues, PRs, and commit descriptions for task status, defects, and validation results.
3. **Add focused records when needed.** Document the context, decision, alternatives, and impact of important design choices. Standalone validation records should include the code version, environment, commands, results, and limitations. Create them when there is substantive content, not as empty templates or placeholder lists.
4. **Make explanations self-contained.** Describe designs and capabilities directly, without using another product's name as a substitute for business rules or relying on chat context, neighboring directories, or untracked files.
5. **Update documentation with capability changes.** Changes to objects, APIs, model parameters, or save and recovery semantics should update the relevant documents in the same change. Do not leave outdated conclusions presented as current behavior.
6. **Ship link targets with the repository.** Local targets should already be tracked or included in the same commit. Include needed images and examples; do not link to temporary files on a developer's machine.
7. **Keep records precise.** Distinguish test doubles from real services and intended designs from verified behavior. A historical regression result does not guarantee later versions.
8. **Stage explicit files.** Review the actual diff and stage the required documents rather than adding whole directories that may contain local history.

For documentation changes, check relative links, code and command paths, formatting, and tracking scope. Documentation-only changes do not require unrelated model, media, or browser tests.
