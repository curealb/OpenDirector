---
name: install-opendirector
description: Install or update OpenDirector. Detect the target OS and architecture, use the latest official desktop installer on macOS or Windows or pip on Linux or WSL, and verify startup.
---

# Install OpenDirector

Use this workflow when the user asks to install or update OpenDirector. Reply
in the user's language. For a download-only request, stop after verifying the
download. Editing or explaining this skill leaves installation to a separate
request.

## Detect the target platform

Check the OS version and native hardware architecture before choosing an asset.

| Platform | Check | Installation method |
| --- | --- | --- |
| macOS | Check `sw_vers` and `uname -m`. If the shell reports `x86_64`, check `sysctl -n hw.optional.arm64` (`1` means Apple silicon under Rosetta) or About This Mac for the native chip. | Apple silicon: `OpenDirector-<tag>-mac-arm64-adhoc.dmg` |
| Native Windows | In PowerShell use `Get-CimInstance Win32_OperatingSystem` for the OS version and bitness and `Get-CimInstance Win32_Processor` for native `Architecture` (`9` is x64, `12` is ARM64). | 64-bit Windows on x64: `OpenDirector-<tag>-win-x64-unsigned.exe` |
| Linux or WSL | Use `uname -sm` and check `/proc/sys/kernel/osrelease` for Microsoft or WSL. For an explicitly requested Windows host installation from WSL, check the host from native PowerShell. | No desktop installer is currently published. [Install with pip](#install-on-linux-or-wsl-with-pip). |

## Install on Linux or WSL with pip

Run these steps inside Linux or the WSL distribution. Check Python 3.11+ with
`venv` support, `ffmpeg` with the `libx264` encoder, and `ffprobe`. Create or
reuse a dedicated virtual environment and use its Python and CLI throughout.

1. If the official `opendirector` project on PyPI has a stable wheel compatible
   with this Python and platform, install it with
   `python -m pip install --index-url https://pypi.org/simple/ --only-binary=opendirector opendirector`
   inside the environment. For an update, select and install the newer compatible
   version explicitly. If the official GitHub Release instead provides a matching
   wheel, verify its SHA-256 against the release and install the local wheel
   with `python -m pip install <wheel-path>`.
2. If neither source has a compatible wheel, use pip to build from the latest
   official stable GitHub tag. Check Git, Node.js, and npm first. Read the
   selected tag's `.nvmrc` and installation guide for its build requirements.
   Install from that tag using
   `python -m pip install "git+https://github.com/ThinkFlowLab/OpenDirector.git@<tag>"`,
   substituting the resolved tag, including its `v` prefix.
3. Run `python -m pip check` and `opendirector serve` from the virtual
   environment. Confirm the workspace or welcome page responds at
   `http://127.0.0.1:8000`, or at the selected port. Report the package version,
   installation source, and startup result. Stop a test server you started
   unless the user requested a running instance.

## Find and verify the desktop installer

1. Resolve the [latest official GitHub Release](https://github.com/ThinkFlowLab/OpenDirector/releases/latest)
   at execution time. Use `gh api repos/ThinkFlowLab/OpenDirector/releases/latest`
   when available, the [public release API](https://api.github.com/repos/ThinkFlowLab/OpenDirector/releases/latest)
   with `curl` or `Invoke-RestMethod`, or the release page's Assets list. Check the
   release tag and confirm it is a published stable release. Read its platform
   requirements when provided.
2. Select the uploaded installer that matches the detected OS and native
   architecture. The names above are the current publishing convention. If
   they change, confirm the platform from the release assets and notes. When
   the latest release has no matching installer, report the detected platform,
   tag, and available installers. If the user wants a different installation
   method, refer to the separate [source installation guide](https://github.com/ThinkFlowLab/OpenDirector/blob/main/docs/guides/installation.md#source-installation).
3. Download the installer using its `browser_download_url` or Assets link. Save
   it in the requested directory, or in a fresh download directory if unspecified.
   Use the asset's SHA-256 digest from the API or download its exact `.sha256`
   companion from the same release. Compute the hash with `shasum -a 256` on
   macOS or `Get-FileHash -Algorithm SHA256 -LiteralPath` in PowerShell. Proceed
   only when the hash matches. For a bad download, retry from the same release
   into a fresh file. Report any persistent mismatch or missing verification
   data before installation.

## Install the desktop app and verify startup

- **macOS:** Open the verified DMG, copy `OpenDirector.app` to Applications, and
  open the installed copy. For the first-launch verification prompt, follow the
  [official installation guide](https://github.com/ThinkFlowLab/OpenDirector/blob/main/docs/guides/installation.md#macos-first-launch).
- **Windows:** Run the verified EXE in native Windows, complete the installer
  for the current user, and open OpenDirector from Start or the installer.
  If an OS prompt requires user action, report the exact prompt and the
  downloaded file path. Respect administrator or organization restrictions.

For updates, close the running app before replacing it and preserve existing
projects and settings. Confirm the installed app reaches its welcome screen
or workspace. Report the release tag, installer filename and local path,
checksum result, and observed installation and launch status. State any user
action still needed. AI features can be configured separately through
Settings → Model access (设置 → 模型接入).
