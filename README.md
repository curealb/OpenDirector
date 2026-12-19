<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce) and (prefers-color-scheme: dark)" srcset="apps/web/src/assets/opendirector-header-dark.png" />
    <source media="(prefers-reduced-motion: reduce)" srcset="apps/web/src/assets/opendirector-header-light.png" />
    <source media="(prefers-color-scheme: dark)" srcset="apps/web/src/assets/opendirector-header-dark.gif" />
    <img src="apps/web/src/assets/opendirector-header-light.gif" alt="OpenDirector — animated logo" width="330" />
  </picture>
</p>

<p align="center">
  <strong>Make videos with your AI agent.</strong>
</p>

<p align="center">
  <img src="docs/guides/assets/opendirector-creative-harness.jpg" alt="OpenDirector — The Open-Source Creative Harness, with seven agent integrations and local and online models" width="900" />
</p>

<p align="center">
  <a href="https://github.com/ThinkFlowLab/OpenDirector/releases/latest">
    <img src="https://img.shields.io/github/v/release/ThinkFlowLab/OpenDirector?style=flat-square&amp;color=111111&amp;label=Release" alt="Latest release" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/License-Apache%202.0-4B5563?style=flat-square" alt="Apache 2.0 License" />
  </a>
  <a href="https://github.com/vllm-project/vllm-omni">
    <img src="https://img.shields.io/badge/Powered%20by-vLLM--Omni-4169E1?style=flat-square" alt="Powered by vLLM-Omni" />
  </a>
</p>

<p align="center">
  <a href="https://thinkflowlab.github.io/OpenDirector/en/#download">
    <img src="https://img.shields.io/badge/Download-macOS%20%7C%20Windows-2563EB?style=flat-square" alt="Download for macOS and Windows" />
  </a>
  <a href="https://pypi.org/project/opendirector/">
    <img src="https://img.shields.io/badge/PyPI-opendirector-3775A9?style=flat-square&amp;logo=pypi&amp;logoColor=white" alt="opendirector on PyPI" />
  </a>
  <a href="https://www.npmjs.com/package/dsh-opendirector">
    <img src="https://img.shields.io/badge/npm-dsh--opendirector-CB3837?style=flat-square&amp;logo=npm&amp;logoColor=white" alt="dsh-opendirector on npm" />
  </a>
</p>

<p align="center">
  <a href="https://space.bilibili.com/3747582748658251">
    <img src="https://img.shields.io/badge/Bilibili-OpenDirector-00A1D6?style=flat-square&amp;logo=bilibili&amp;logoColor=white" alt="OpenDirector official Bilibili account" />
  </a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#overview">Overview</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#what-you-can-do">Features</a> ·
  <a href="#example-film-we-can-still-win">Example film</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="#community">Community</a> ·
  <a href="https://thinkflowlab.github.io/OpenDirector/en/">Website</a>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

---

OpenDirector is a local-first, open-source AI video harness for multimodal creation on desktop and in the browser. Generate assets with an agent, choose the versions you want, and edit them on the timeline before you export an MP4.

Connect a self-hosted vLLM-Omni service or use commercial cloud APIs for Seedance 2.5, HappyWan, Kling 4.5 Preview, Kling 4.0, MAGI-2, and MiniMax-H3.

[Local models](docs/guides/local-models.md) include [MiniMax H3 Lite](https://thinkflowlab.github.io/OpenDirector/en/guides/local-minimax-h3/), MOSS-Image, YuE2-3B, Breeze-TTS-2, MOSS-TTS-Nano, Qwen3-ASR, and MOSS-Transcribe-Diarize, depending on your platform and hardware.

You and your agent work on the same editable project. Switch between **Chat** and **Canvas**, or let any local agent that can run shell commands use the [`opendirector` CLI](docs/guides/cli.md) to work on that project.

## Architecture

[![OpenDirector architecture: endpoints, the local Project Host, model services, and the data boundary](docs/guides/assets/architecture.en.png)](docs/guides/assets/architecture.en.png)

OpenDirector’s creative harness connects the app and CLI to a local Project Host. The Host manages project state and runs jobs.

- **Endpoints.** The desktop app, browser, and CLI connect to the same local Host. External agents use their own credentials. OpenDirector keeps its model credentials separate.
- **Local Host.** Users and agents share project state and call the same commands. The Host validates those commands and returns operation receipts. Closing the desktop window leaves the Host and its running jobs active.
- **Model services.** Configure hosted APIs and self-hosted services such as vLLM-Omni in Model connections. The Host checks both against the same model capability rules. vLLM-Omni is an optional integration.
- **Data boundary.** Projects, assets, edit history, and credentials stay on your machine. For each generation, OpenDirector sends only the prompt and reference media to your configured model service. A submitted job can keep running and incur charges after you quit the app.

<a name="news"></a>

## News 🔥

- [2026/12/11] We released [v0.1.8](https://github.com/ThinkFlowLab/OpenDirector/releases/tag/v0.1.8), adding structure references and video blockouts to guide the motion and camera of a regenerated clip. It also adds local MiniMax H3 Lite deployment, targeted edits in Motion Studio, and Seed Audio 1.5 text-to-audio generation.
- [2026/12/04] We released [v0.1.7](https://github.com/ThinkFlowLab/OpenDirector/releases/tag/v0.1.7), introducing **Motion Studio**, a declarative web motion graphics editor with headless MP4 rendering and a CLI. It also adds Chat and Canvas modes, video import from links, version comparison and export, and local video compression.
- [2026/11/21] We released [v0.1.5](https://github.com/ThinkFlowLab/OpenDirector/releases/tag/v0.1.5), adding desktop installers for macOS (Apple Silicon) and Windows (x64), plus downloadable example canvases.
- [2026/11/06] We released [v0.1.0](https://github.com/ThinkFlowLab/OpenDirector/releases/tag/v0.1.0), the first OpenDirector release. It includes AI generation, asset management on the canvas, media editing, and export from the timeline.

## Overview

https://github.com/user-attachments/assets/2a22030b-fb9b-4043-95cc-1ba88c377fb0

*OpenDirector overview · 58 seconds · 1920 × 1080 · 30 fps · [Watch on the website](https://thinkflowlab.github.io/OpenDirector/en/#promo)*

The demo shows Chat and Canvas, model connections, and local MP4 export.

## What you can do

- Use the built-in assistant or an external agent to create in Chat or Canvas.
- Generate text, images, audio, and video with the models you connect. Reuse assets as references and compare versions in the generation history. Image presets store settings you want to use again.
- Edit images, video, and audio. Create declarative motion graphics in Motion Studio.
- Arrange clips and captions on the timeline and export an MP4 locally.

## Example film: We Can Still Win

[See how we made the film and try the creative harness workflow.](https://thinkflowlab.github.io/OpenDirector/en/guides/creative-harness/)

*We Can Still Win* (《我们还能赢》) is a 60-second short about a middle-aged Dota 2 player. The OpenDirector project contains the script, six generated shots, and the timeline used to export the film. The shots came from FastH3 running on [vLLM-Omni](https://github.com/vllm-project/vllm-omni).

[![The We Can Still Win project in OpenDirector, showing its script, six shots, timeline, and rendered film](docs/guides/assets/dota2-short-film-canvas.jpg)](docs/guides/assets/dota2-short-film-canvas.jpg)

*Select the canvas image to view it at full resolution.*

**Finished film**

https://github.com/user-attachments/assets/11babc03-e35c-40e7-b5f6-7d476b6bf11a

[Download the original film (MP4, 15.7 MiB)](docs/guides/assets/dota2-short-film.mp4?raw=true) · 60 seconds · 1280 × 720 · 24 fps · Music: 《岁月神偷》.

## Quick start

### Install the desktop app

[Download the installer](https://thinkflowlab.github.io/OpenDirector/en/#download) for macOS (Apple Silicon) or Windows (x64). Install the app, then open OpenDirector.

If macOS can’t verify OpenDirector or says it’s damaged, follow the [macOS first-launch guide](docs/guides/installation.md#macos-first-launch) to check the installer and identify the alert.

### Install with AI

Send the installation prompt below to your AI assistant.

```text
Install and start OpenDirector for me by following this skill: https://github.com/ThinkFlowLab/OpenDirector/blob/main/.agents/skills/install-opendirector/SKILL.md
```

### Manual installation

#### Install with pip

Use Python **3.11+** on macOS 15+ (Apple Silicon), Windows x64, or Linux x64 (glibc 2.35+).

```sh
python -m pip install opendirector
opendirector serve
```

Open the address printed by `opendirector serve`. For video processing, install FFmpeg with `libx264` and ffprobe.

#### Install the DeepSeek Harness plugin

Start OpenDirector. In DeepSeek Harness Desktop, open **Plugins** and select **Add plugin**. Enter `dsh-opendirector`, choose **Official npm registry**, and select **Install**.

<img src="docs/guides/assets/dsh-plugin-install.jpg" alt="The Add plugin dialog in DeepSeek Harness Desktop with dsh-opendirector entered" width="900" />

*The Add plugin dialog. Select **Official npm registry** as the install source.*

#### Install from source

Source installation requires Python **3.11+**, Node.js **24.22.1+** with npm, Git, and FFmpeg/ffprobe with `libx264`. We recommend a virtual environment for the Python dependencies.

Run these commands on macOS or Linux.

```sh
git clone https://github.com/ThinkFlowLab/OpenDirector.git
cd OpenDirector
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
opendirector serve
```

Open <http://127.0.0.1:8000>. Installation builds the frontend automatically; no separate npm commands are needed. See the [installation guide](docs/guides/installation.md) for Windows, macOS prerequisites, and updates.

To use AI chat and generation, configure a service in **Settings → Model connections**. To edit existing media, upload it from your machine. See [Make your first short film](docs/guides/user-guide.md#make-your-first-short-film).

> Use Chrome or Edge for browser-side timeline MP4 export, and keep the editor open while rendering.

## Documentation

- [Installation and updates](docs/guides/installation.md) — Prerequisites, platform instructions, startup, and updates.
- [User guide](docs/guides/user-guide.md) — Creation modes, model connections, AI collaboration, canvas, media editing, and export.
- [Troubleshooting](docs/guides/user-guide.md#troubleshooting) — Installation, proxy/network settings, generation, saving, and export issues.
- [Business CLI (Chinese)](docs/guides/cli.md) — Drive projects and Motion Studio from a terminal or Agent Shell.
- [DeepSeek Harness plugin](plugins/deepseek-harness/README.md) — Generate media from DSH, track jobs, and continue editing in OpenDirector.
- [Documentation index (Chinese)](docs/README.md) — Architecture, development, and validation documents.

## Community

Join **OpenDirector with vLLM-Omni (3)** on WeChat to discuss the app and share your videos. For tutorials and videos made with OpenDirector, follow the [official Bilibili account](https://space.bilibili.com/3747582748658251).

<p align="center">
  <a href="docs/guides/assets/opendirector-wechat-group-3.png">
    <img src="docs/guides/assets/opendirector-wechat-group-3.png" alt="QR code for the OpenDirector with vLLM-Omni (3) WeChat group" width="320" />
  </a>
</p>

You can support the project by [starring it on GitHub](https://github.com/ThinkFlowLab/OpenDirector).

<p align="center">
  <a href="https://github.com/ThinkFlowLab/OpenDirector">
    <picture>
      <source media="(prefers-reduced-motion: reduce)" srcset="docs/guides/assets/star-opendirector.png" />
      <img src="docs/guides/assets/star-opendirector.gif" alt="Illustrated guide: open ThinkFlowLab/OpenDirector on GitHub and click Star" width="800" />
    </picture>
  </a>
</p>

## Contributing

Report bugs or suggest changes in [Issues](https://github.com/ThinkFlowLab/OpenDirector/issues). Submit code or documentation changes through a pull request. See the [validation guide (Chinese)](docs/development/validation.md) for development checks.

## License

OpenDirector is released under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for the third-party components distributed with this application and for the artwork under `src/assets`.
