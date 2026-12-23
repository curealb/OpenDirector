# Installation and updates

[English](installation.md) · [简体中文](installation.zh-CN.md) · [Back to README](../../README.md)

<a name="macos-first-launch"></a>

## First launch on macOS

The desktop DMG is for Apple silicon Macs. Download it from [OpenDirector's official GitHub Releases](https://github.com/ThinkFlowLab/OpenDirector/releases).

1. Open the DMG in Finder. Drag **OpenDirector** into **Applications**.
2. In Finder, open **Applications** and double-click **OpenDirector**.
3. This build is not notarized by Apple. If macOS says it can't verify OpenDirector or its developer, confirm that the DMG came from the official release. Dismiss the alert, then go to **System Settings → Privacy & Security**, scroll to **Security**, and click **Open Anyway** for OpenDirector. Follow the confirmation prompt. [Apple's first-launch instructions](https://support.apple.com/en-us/102445)

If **Open Anyway** is missing, try opening OpenDirector from **Applications** once and return to **Privacy & Security**. If your organization manages the Mac, contact your administrator.

### The DMG won’t open or “OpenDirector is damaged and can’t be opened”

**Stop and contact your administrator or the maintainers if macOS says the app will damage your computer, detects malware, or your Mac is managed.** A damaged app alert can also mean the files were modified. Do not remove quarantine based on that alert alone.

1. Download a fresh DMG and its matching `.dmg.sha256` file from the official release above. In Terminal, type `shasum -a 256` followed by a space, drag the DMG into Terminal and press Return. Compare the first 64 characters with the hash in the checksum file. Stop and report a missing checksum, a mismatch or a DMG that Finder cannot open.
2. Replace the copy in **Applications** with OpenDirector from the verified DMG. Run the following command in Terminal to check the app signature, then try opening the app again only if the check succeeds. This build uses an ad hoc signature, so this check cannot establish developer identity.

   ```sh
   codesign --verify --deep --strict /Applications/OpenDirector.app
   ```

3. Stop if signature verification fails. If verification succeeds but the damaged app alert persists with no other warning, you can remove the quarantine flag from this app. Do this only if you trust the source and accept the risk of skipping the download quarantine check. This cannot repair corrupted files.

   ```sh
   xattr -d com.apple.quarantine /Applications/OpenDirector.app
   ```

4. Reopen OpenDirector from **Applications**. If the command fails or the app still won’t open, do not retry with `sudo`. Report the exact message, macOS version and installer filename to the maintainers.

## Install the Desktop terminal command

Open **Manage terminal command** from the OpenDirector app menu on macOS or Linux, or the workbench’s **More** menu on macOS or Windows. Choose **Install**, then open a new terminal and run `opendirector --help`.

The guide shows the Desktop command location, the executable found on PATH, and the launcher's target. If the command directory is missing from PATH or another installation comes first, follow the instructions in the guide. Check the launcher target. Choose **Repair** to update the entry or **Remove** to delete it. Desktop can recognize previous installation paths on macOS and Windows only. If it cannot identify the entry, the guide offers only **Close**.

## Upgrade from an earlier Desktop release

Desktop, the terminal command installed from Desktop, and pip installations share `~/.opendirector/` by default. Projects are in `~/.opendirector/projects/`.

In **Settings → General**, change either **Project data folder** or **Local models folder**. Click **Choose folder**, open the destination and click **Select this folder**. Click a folder name in the path to go back to it, or click the standalone button above the path to switch locations: Windows shows **Switch drive** for drive letters, while Linux and macOS show **Locations** for Home, `/`, `/Volumes`, and other locations. Cancel to keep the current settings. For example, a project data folder of `D:\OpenDirector` stores projects in `D:\OpenDirector\projects`. Remote sessions use paths on the server.

Desktop and web services running under the same OS account share folder preferences. A manual selection takes precedence over environment variables, then defaults. Each row shows the active path and source. Expand it to see details or **Clear selection**. Restart the desktop app or backend service to apply changes. Refreshing the browser alone keeps the current folders. Existing files stay in place. If a selected folder becomes unavailable, reconnect the drive and restart, or clear that selection on the recovery page and restart. No substitute project library opens during recovery. Instances started with `OPENDIRECTOR_DESKTOP_DATA` use separate preferences.

If Desktop finds projects in its previous data folder, choose **Migrate now** to copy and verify them. **Later** leaves the projects in the legacy folder. Reopen the wizard from **Migrate legacy projects** in the app menu on macOS and Linux, or from the workbench's **More** menu on macOS and Windows. A paused or interrupted run can continue from the remaining projects. If only settings remain, choose **Migrate settings** after reopening the wizard. Completed projects keep their existing copies and edits. If two different versions of the same project ID are found, the destination version stays available and the original remains in the legacy folder.

The wizard shows the source, destination, total file size, and free space. Migration retains the original folders. An existing unified model or preference takes precedence if both workspaces have it. The first confirmed run brings across missing model settings and credentials. Files used by Electron itself, including its logs and language preference, stay in the Electron user data folder.

To run the same checks from a user terminal, use `opendirector migration detect`. Run `opendirector migration run --yes` when ready to copy. Quit the earlier application before copying. You can still open the legacy workspace with an earlier app or choose it explicitly with `OPENDIRECTOR_ROOT`.

## Check for desktop updates

In **Settings → About**, select **Check for updates**. You can also use the **OpenDirector** menu on macOS or **More** on Windows. About shows the installed version, platform, and last successful check.

The packaged app checks public GitHub releases daily by default. It waits one minute after launch, then checks hourly whether a day has passed since the last success. Turn off **Check for updates automatically** in About to check manually only. Development builds support manual checks only. Preferences and cached release details stay outside your projects. Requests carry no project data or account credentials.

A badge appears when a newer installer is available for macOS arm64 or Windows x64. Open the badge to read the release notes formatted in Markdown. The app hides remote images and displays link labels as text. Open the official release page to follow links. If the latest release lacks your installer, you may see an earlier compatible upgrade. If no compatible upgrade exists, About links to the release without offering a download.

- **Download** opens the official installer link in your system browser. You choose when to install and restart. The Mac build uses an ad hoc signature. The Windows installer is unsigned.
- **Remind me later** closes the details and keeps the badge.
- **Skip this version** hides that reminder across restarts. You can still check manually. A higher compatible version restores the badge.

If a check fails, check your connection and try again. If GitHub limits requests, wait until the time shown or visit [official releases](https://github.com/ThinkFlowLab/OpenDirector/releases).

## Check for updates in a browser or terminal

Open **Settings → About** in your browser. The version, platform, and installation method belong to the connected server. Browsers connected to Desktop share its checks, preferences, and skipped version. A standalone `opendirector serve` process uses the same daily schedule by default and shares results across tabs. Use manual checks with `opendirector dev`.

For source, pip, and uv installations, a badge means a new official release exists. Ask the server maintainer to follow the upgrade instructions in About. Confirm wheel availability at the original package source. Save local edits before updating and rebuilding a source checkout.

Run these commands to check the local installation without starting a server or opening a project.

```sh
opendirector version
opendirector update
opendirector update --check
opendirector update --dry-run
opendirector update --check --json
opendirector --url http://127.0.0.1:18005 update
```

`version` shows the installed version. `update` checks for a new release and shows its notes and upgrade instructions. Use `--check` for a summary or `--dry-run` to preview the steps. Add `--json` for structured output. A failed check exits with code 1. To query a running server, put `--url` before the command and replace the example address.

These commands leave software, source files, and running services unchanged. The command bundled with Desktop points you to the app installer. Avoid using pip to change its embedded runtime.

<a name="source-installation"></a>

## Install from source or a wheel

### 1. Prepare your environment

| Dependency | Requirement |
| --- | --- |
| Git | For cloning the source; alternatively, download and extract the repository ZIP |
| Node.js and npm (source builds only) | Node.js `24.22.1` or later, with npm; not required for wheel installs |
| Python | `3.11` or later |
| FFmpeg | `ffmpeg` with the `libx264` encoder and `ffprobe` must be available in your terminal for media processing |
| Model service (for AI features) | A working service URL, Model ID, and any API key or other authentication information required by the service |

Installing dependencies and calling remote models require a network connection. Prepare self-hosted model services separately; starting this application does not install or deploy models.

You can install and open the application, upload local media, and edit projects before connecting a model. AI chat and generation require a configured service; running the application does not require a local GPU when using a remote service.

#### macOS prerequisites

Open Terminal. If you do not have Homebrew, follow the [official installation instructions](https://docs.brew.sh/Installation), including the printed **Next steps** for adding `brew` to your PATH. If `git --version` asks for Apple's Command Line Tools, finish that installation first.

Install the runtimes and media tools:

```sh
brew install node@24 python@3.12 ffmpeg
export PATH="$(brew --prefix node@24)/bin:$PATH"
node --version
npm --version
python3.12 --version
ffmpeg -version
ffprobe -version
ffmpeg -hide_banner -encoders 2>/dev/null | grep libx264
```

Check that Node.js is at least `24.22.1`, Python is `3.12.x`, and the last command lists `libx264`. Homebrew's [Node.js 24](https://formulae.brew.sh/formula/node@24) needs the PATH line above; repeat it in a new terminal when building or using Node-based assistant engines. Use `python3.12` explicitly below: macOS's default `python3` may still be an older Apple-provided version. If you already have compatible runtimes from another installer, use those instead and verify their versions.

MP4 export needs a browser with an H.264 WebCodecs encoder. Chrome and Edge
provide one; Firefox does not, so Firefox can be used for the canvas, generation
and editing, but the final export must run in Chrome or Edge.

First, check that the media tools are available:

```sh
ffmpeg -version
ffprobe -version
```

### 2. Install and start

We recommend installing in a Python 3.11+ virtual environment to avoid dependency conflicts with other projects. The examples below use `.venv`; run the commands in order, starting with the checkout.

macOS (using Python 3.12 installed above):

```sh
git clone https://github.com/ThinkFlowLab/OpenDirector.git
cd OpenDirector
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
opendirector serve
```

Linux (check that `python3 --version` is 3.11 or later):

```sh
git clone https://github.com/ThinkFlowLab/OpenDirector.git
cd OpenDirector
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
opendirector serve
```

Windows PowerShell:

```powershell
git clone https://github.com/ThinkFlowLab/OpenDirector.git
cd OpenDirector
py -3.12 scripts/install_source.py
if ($LASTEXITCODE -ne 0) { throw "install_source.py ($LASTEXITCODE)" }
& .\.venv\Scripts\opendirector.exe serve
```

You can replace `py -3.12` with an installed Python 3.11+ interpreter. The script creates or reuses the project’s `.venv` without activation. If pip is missing, it tries `ensurepip` first, then uses the base interpreter’s pip 22.3+ to download pip into the project environment. If both fail, repair your Python installation and retry. Move an invalid environment aside before retrying.

Installation explicitly runs `npm ci`, builds the web application, and verifies bundled OpenCode. No separate npm commands are needed. Source builds require Node.js 24.22.1+, npm, and network access. The Windows script enables verbose logs. On macOS/Linux use `python -m pip install -v -e .` in the activated environment for full logs. `serve` only starts the application; it does not download dependencies or build resources.

The same Python distribution supports wheels containing the web application, skills, and platform-specific OpenCode binary, so wheel users do not need Node.js. Once published, install with `python -m pip install opendirector`; until then, obtain a wheel matching your OS and architecture from a trusted project release and run `python -m pip install <wheel-path>`. This does not claim the version is already available on PyPI.

### 3. Open and update

Open <http://127.0.0.1:8000>. Press `Ctrl+C` to stop; repeat the launch command for your platform to restart. Append `--port 8001` for another port or add `--log-level debug` for diagnostics.

In a new terminal, enter the checkout. On Windows PowerShell run `& .\.venv\Scripts\opendirector.exe serve` directly. On macOS/Linux run `source .venv/bin/activate` followed by `opendirector serve`.

Source and wheel installs use `~/.opendirector/` by default. Set `OPENDIRECTOR_ROOT` to choose a different data directory, such as a checkout that already contains source-install projects. Application resources are read from the installation.

Frame extraction decodes video in software by default. For source and wheel installs on Apple Silicon Macs, you can try hardware decoding by starting `opendirector serve` with `OPENDIRECTOR_HWACCEL=auto`; unset it or set `off` to return to software. This currently applies to sources with a single H.264 video stream in limited-range 8-bit 4:2:0 (`yuv420p`) without rotation or other stream side data, when the FFmpeg on `PATH` lists `videotoolbox` in `ffmpeg -hwaccels`; other platforms, formats and builds keep software decoding. In the verified samples (B-frames, variable frame rate) with FFmpeg 6.1 and 9.1, extracted frames matched the software result pixel for pixel; rotated sources stay on software decoding. If VideoToolbox is unavailable, FFmpeg's own fallback keeps the operation working; if the hardware run reports errors or its decoded format changes mid-stream, a single software retry within the same time limit replaces its output. The server log records the FFmpeg path and version, the requested decoder and the backend actually confirmed (`videotoolbox`, `software` or `unknown`) with any fallback reason.

After updating source, rerun `py -3.12 scripts/install_source.py` on Windows or `python -m pip install -e .` in the activated environment on macOS/Linux before starting. Python source edits take effect directly. For web edits, use `opendirector dev` or reinstall to rebuild the application served by `serve`. See the [validation guide](../development/validation.md) for development checks.

### Large generated videos

Set **Settings → General → Generated video save limit** for original vLLM-Omni and FastH3-Omni MP4 results. The default is 256 MiB and the maximum is 1 GiB. If a saved result is too large, open the limit setting from generation history, change it, and resume the original task without regenerating. Other providers and media keep their existing limits. Allow roughly three times the result size in free space for caching, staging, and final publication. Self-hosted administrators can set `OPENDIRECTOR_GENERATED_VIDEO_MAX_MIB` (an integer from 1 to 1024) on the Host as a fallback when no user preference is saved.
