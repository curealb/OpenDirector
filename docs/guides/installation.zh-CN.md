# 安装与更新

[English](installation.md) · [简体中文](installation.zh-CN.md) · [返回首页](../../README.zh-CN.md)

<a name="macos-first-launch"></a>

## macOS 首次打开

桌面版 DMG 适用于搭载 Apple 芯片的 Mac。请从 [OpenDirector 官方 GitHub Releases](https://github.com/ThinkFlowLab/OpenDirector/releases) 下载安装包。

1. 在访达中打开 DMG，把 **OpenDirector** 拖入「应用程序」。
2. 在访达的「应用程序」中双击 **OpenDirector**。
3. 此版本未经 Apple 公证。若 macOS 提示无法验证 OpenDirector 或其开发者，先确认 DMG 来自官方 Release。关闭提示后，打开「系统设置 → 隐私与安全性」（部分版本称「隐私与安全」），向下滚动到「安全性」，找到 OpenDirector，点按「仍要打开」并按提示确认。[Apple 的首次打开说明](https://support.apple.com/zh-cn/102445)

如果看不到「仍要打开」，请先从「应用程序」尝试打开 OpenDirector 一次，再回到「隐私与安全性」。如果 Mac 由单位管理，请联系管理员。

### DMG 打不开或提示“OpenDirector 已损坏，无法打开”

**如果提示“会损坏你的电脑”、检测到恶意软件，或 Mac 由单位管理，请停止操作并联系管理员或项目维护者。** “已损坏”也可能表示文件被修改。不要仅凭这条提示解除隔离。

1. 从上面的官方 Release 重新下载 DMG 和同名的 `.dmg.sha256` 文件。在终端输入 `shasum -a 256`，留一个空格，把 DMG 拖进终端并按回车。将输出的前 64 位与校验文件中的哈希值逐位比较。如果没有校验文件、结果不一致或访达打不开 DMG，请停止安装并反馈。
2. 从已核对的 DMG 重新复制 OpenDirector 到「应用程序」，替换旧副本。在终端运行以下命令检查 App 签名，检查通过后再尝试打开。当前版本使用临时签名（ad hoc），签名检查不能证明开发者身份。

   ```sh
   codesign --verify --deep --strict /Applications/OpenDirector.app
   ```

3. 如果签名检查报错，请停止。仅当检查通过、仍只提示“已损坏”，且你信任该来源并接受跳过下载隔离检查的风险时，才可手动移除此 App 的隔离标记。此操作无法修复损坏的文件。

   ```sh
   xattr -d com.apple.quarantine /Applications/OpenDirector.app
   ```

4. 从「应用程序」重新打开 OpenDirector。如果命令报错或仍打不开，请勿加上 `sudo` 重试。请向维护者提供原始提示、macOS 版本和安装包文件名。

## 安装桌面端终端命令

在 macOS 或 Linux 的 OpenDirector 应用菜单中选择「管理终端命令」，也可在 macOS 或 Windows 的工作台「更多」菜单中打开。点击「安装」，打开新终端，运行 `opendirector --help`。

引导会显示桌面端命令的位置、PATH 中找到的命令以及启动器目标。如果 PATH 缺少命令目录，或另一套安装优先，请按引导中的提示操作。确认启动器目标后，选择「修复」更新入口，或选择「移除」删除入口。应用仅支持识别 macOS 和 Windows 的旧安装路径。如果无法识别入口，引导只提供「关闭」。

## 从旧版桌面应用升级

桌面版、从桌面版安装的终端命令和 pip 安装版默认共用 `~/.opendirector/`。工程保存在 `~/.opendirector/projects/`。

在 **设置 → 通用** 修改工程数据目录和本地模型目录。点击「选择文件夹」，进入目标目录后点击「选择此文件夹」。点击顶部路径中的文件夹名可返回上级，或点击路径上方的独立按钮切换位置：Windows 有盘符时显示「切换磁盘」，Linux 和 macOS 列出个人文件夹、`/`、`/Volumes` 等位置时显示「位置」。取消不会更改设置。例如选择 `D:\OpenDirector` 作为工程数据目录，工程会保存在 `D:\OpenDirector\projects`。远程使用时，路径属于服务所在机器。

同一系统账户下，桌面版和网页版共用目录偏好。手动选择优先于环境变量，未配置时使用默认值。设置里显示当前路径及来源，展开后可查看变量名、权重缓存路径或点击「清除选择」。更改后重启桌面应用或后端服务，刷新浏览器不会切换目录。已有文件保留在原处。若重启时所选目录已失效，可重新连接磁盘后重启，或在恢复页清除失效的选择后重启。恢复前不会打开替代工程库。设置 `OPENDIRECTOR_DESKTOP_DATA` 启动的隔离实例使用自己的偏好。

桌面版发现旧工程后，选择「立即迁移」即可复制和校验。选择「稍后再说」会把工程留在旧目录。macOS 和 Linux 可从应用菜单选择「迁移旧版工程」，macOS 和 Windows 也可从工作台的「更多」菜单打开。暂停或意外退出后可从剩余工程继续。如果只剩旧版设置，重新打开向导后选择「迁移设置」。已迁移工程及其后续编辑会保留。同一工程 ID 存在不同版本时，目标版本仍可使用，原始工程留在旧目录。

向导会显示源路径、目标路径、文件总大小和可用空间。迁移会保留原始目录。两处均有同一项模型配置或偏好时，以统一目录中的值为准。首次确认迁移时会补齐缺少的模型配置和凭据。桌面日志与语言偏好继续保存在 Electron 用户数据目录。

也可以在用户终端运行 `opendirector migration detect` 查看盘点结果，再执行 `opendirector migration run --yes` 确认复制。复制前请先退出旧版。需要访问旧工作区时，可以重新打开旧版应用，或使用 `OPENDIRECTOR_ROOT` 显式选择旧目录。

## 检查桌面版更新

在「设置 → 关于」中点击「检查更新」。也可以从 macOS 的 OpenDirector 菜单或 Windows 的「更多」菜单检查。关于页显示当前版本、平台和上次检查成功时间。

打包版默认每天检查 GitHub 公开发布的正式版。启动一分钟后首次判断，此后每小时判断一次，距上次成功检查满 24 小时才再次自动请求。在关于页关闭「自动检查更新」后，仍可手动检查。开发模式只支持手动检查。偏好和发布缓存保存在工程之外。检查请求不携带工程数据或账号凭据。

当 macOS arm64 或 Windows x64 有适用的新版安装包时，点击提醒标记即可查看按 Markdown 排版的更新说明。应用隐藏远程图片，正文链接只显示文字。要访问链接，请打开官方发布页。若最新正式版缺少当前平台的安装包，应用会提供仍比当前版本新的可用安装包。没有适用升级时，关于页提供发布页链接，隐藏下载按钮。

- 「下载新版」用系统浏览器打开官方安装包链接。由你决定何时安装和重启。Mac 应用使用临时签名，Windows 安装包未签名。
- 「稍后提醒」关闭详情并保留标记。
- 「跳过此版本」在重启后仍有效。手动检查时仍能查看该版本。更高版本的适用安装包发布后会再次提醒。

检查失败时，请检查网络后重试。若 GitHub 限流，请等到界面提示的时间再试，或访问[官方发布页](https://github.com/ThinkFlowLab/OpenDirector/releases)。

## 在浏览器和终端检查更新

在浏览器中打开「设置 → 关于」。页面显示所连接服务的版本、平台和安装方式。连接桌面应用时，浏览器共用该应用的检查结果、自动检查设置和跳过记录。通过 `opendirector serve` 独立启动时，服务默认按上面的周期检查，所有标签页共用结果。使用 `opendirector dev` 时请手动检查。

若服务通过源码、pip 或 uv 安装，提醒表示官方发布了新版本。请让服务维护者按照「如何升级服务器」中的指引操作。新版 wheel 是否可用需在原安装来源确认。源码安装请先保存本地修改，再更新源码并重新构建。

在终端运行以下命令。默认检查当前命令所属的安装，无需启动服务或打开工程。

```sh
opendirector version
opendirector update
opendirector update --check
opendirector update --dry-run
opendirector update --check --json
opendirector --url http://127.0.0.1:18005 update
```

`version` 查看当前版本。`update` 检查更新并显示可用新版的说明和升级指引。`--check` 只显示摘要，`--dry-run` 预览升级步骤。加上 `--json` 可读取结构化结果。检查失败时退出码为 1。要查询指定服务，请将 `--url` 放在子命令前，并替换示例地址。

这些命令不会安装软件、修改源码或重启服务。桌面应用附带的命令会引导你更新所属应用。不要使用 pip 修改内置运行时。

<a name="source-installation"></a>

## 通过源码或 wheel 安装

### 1. 准备环境

| 依赖 | 要求 |
| --- | --- |
| Git | 用于克隆源码；也可下载仓库 ZIP 并解压 |
| Node.js 与 npm（仅源码构建） | Node.js `24.22.1` 或更新版本，附带 npm；wheel 安装无需此项 |
| Python | `3.11` 或更新版本 |
| FFmpeg | 用于媒体处理；终端中需可运行包含 `libx264` 编码器的 `ffmpeg` 和 `ffprobe` |
| 模型服务（AI 功能需要） | 准备可用的服务地址、Model ID，以及服务要求的 API Key 或其他鉴权信息 |

安装依赖和调用远程模型需要网络。自部署模型服务需另外准备，启动本应用不会自动安装或部署模型。

尚未接入模型也可以安装、打开应用、上传本地素材和编辑工程。AI 对话和生成需要配置模型服务；使用远程服务时，运行本应用的 Mac 无需本地 GPU 推理环境。

#### macOS 环境准备

打开“终端”。没有 Homebrew 时，先按[官方安装说明](https://docs.brew.sh/Installation)安装，并执行安装结束显示的 **Next steps**，将 `brew` 加入 PATH。如果 `git --version` 提示安装 Apple 命令行工具，请先完成安装。

安装运行时和媒体工具：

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

确认 Node.js 不低于 `24.22.1`、Python 为 `3.12.x`，最后一条命令列出 `libx264`。Homebrew 的 [Node.js 24](https://formulae.brew.sh/formula/node@24) 需要上面的 PATH 设置；新开终端后，构建前端或使用依赖 Node.js 的助手引擎前应再次执行。下文明确使用 `python3.12`，因为 Mac 默认的 `python3` 可能仍是 Apple 提供的旧版本。已经通过其他方式安装合适运行时的用户，可直接使用现有版本并核对版本号。

合成 MP4 需要浏览器提供 H.264 的 WebCodecs 编码器。Chrome 与 Edge 具备该能力，
Firefox 不具备：Firefox 可用于画布、生成与编辑，但最终导出需在 Chrome 或 Edge 中完成。

先确认媒体工具可用：

```sh
ffmpeg -version
ffprobe -version
```

### 2. 安装并启动

推荐使用 Python 3.11+ 虚拟环境安装，避免与其他项目的依赖冲突。以下示例使用 `.venv`，从克隆仓库开始按顺序执行。

macOS（使用上面安装的 Python 3.12）：

```sh
git clone https://github.com/ThinkFlowLab/OpenDirector.git
cd OpenDirector
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
opendirector serve
```

Linux（确认 `python3 --version` 为 3.11 或更新版本）：

```sh
git clone https://github.com/ThinkFlowLab/OpenDirector.git
cd OpenDirector
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
opendirector serve
```

Windows PowerShell：

```powershell
git clone https://github.com/ThinkFlowLab/OpenDirector.git
cd OpenDirector
py -3.12 scripts/install_source.py
if ($LASTEXITCODE -ne 0) { throw "install_source.py ($LASTEXITCODE)" }
& .\.venv\Scripts\opendirector.exe serve
```

可将 `py -3.12` 换成已安装的 Python 3.11+ 解释器。脚本会创建或复用项目的 `.venv`，无需激活。缺少 pip 时先运行 `ensurepip`，失败后尝试用基础解释器的 pip 22.3+ 联网安装到项目环境。如果两种方式都失败，请修复 Python 安装后重试。若现有环境无效，先将它移到备份目录。

安装过程会明确执行 `npm ci`、前端构建和内置 OpenCode 校验，无需手动重复这些步骤。源码构建需要 Node.js 24.22.1+、npm 和网络；Windows 脚本已启用详细日志，macOS/Linux 可在激活环境后使用 `python -m pip install -v -e .`。`serve` 仅启动服务，不在启动时下载依赖或构建。

同一个 Python 包支持 wheel 安装，wheel 已包含前端、技能和当前平台的内置 OpenCode，无需 Node.js。发布后可使用 `python -m pip install opendirector`；发布前从项目可信发布渠道取得匹配系统及架构的 wheel，再用 `python -m pip install <wheel路径>` 安装。此说明不表示该版本已上传 PyPI。

### 3. 打开与更新

打开 <http://127.0.0.1:8000>；按 `Ctrl+C` 停止，再次执行对应平台的启动命令即可重启。更换端口时追加 `--port 8001`，排查问题使用 `--log-level debug`。

新开终端后进入仓库目录。Windows PowerShell 直接运行 `& .\.venv\Scripts\opendirector.exe serve`。macOS/Linux 运行 `source .venv/bin/activate` 后执行 `opendirector serve`。

源码安装和 wheel 安装默认使用 `~/.opendirector/`。可通过 `OPENDIRECTOR_ROOT` 指定其他数据目录，例如已保存源码版工程的检出目录。应用资源仍从安装位置读取。

抽帧默认使用软件解码。通过源码或 wheel 安装时，在 Apple Silicon Mac 上可以用 `OPENDIRECTOR_HWACCEL=auto` 启动 `opendirector serve` 来试用硬件解码；不设置或设为 `off` 即恢复软件解码。目前仅适用于只含一条视频流、格式为有限范围 8-bit 4:2:0（`yuv420p`）H.264、且不带旋转等流附加数据的素材，且要求 `PATH` 中的 FFmpeg 在 `ffmpeg -hwaccels` 里列出 `videotoolbox`；其他平台、格式和构建仍走软件解码。在已验证的样片（B 帧、变帧率）中，FFmpeg 6.1 和 9.1 抽出的帧都与软件结果逐像素一致；带旋转的素材仍走软件解码。VideoToolbox 不可用时，由 FFmpeg 自身回退，操作照常完成；硬解报错或解码格式在中途变化时，在原时限内用软件重试一次并替换其结果。服务日志会记录 FFmpeg 路径和版本、请求的解码器、实际确认的后端（`videotoolbox`、`software` 或 `unknown`）以及回退原因。

更新源码后在 Windows 重新运行 `py -3.12 scripts/install_source.py`，在 macOS/Linux 的虚拟环境中运行 `python -m pip install -e .`，再启动服务。修改 Python 源码即时生效；修改前端时使用 `opendirector dev`，或重新安装以构建供 `serve` 使用的产物。开发检查见[验证指南](../development/validation.md)。

### 保存大尺寸生成视频

在 **设置 → 通用 → 生成视频保存上限** 调整 vLLM-Omni 和 FastH3-Omni 的 MP4 成片上限。默认 256 MiB，最高 1 GiB。超限后可从生成历史打开限额设置，修改后恢复原任务，不必重新生成。其他供应商和媒体的限制不变。下载缓存、入库暂存和最终文件可能短暂并存，建议预留约三倍文件大小。自托管管理员可在 Host 上设置 `OPENDIRECTOR_GENERATED_VIDEO_MAX_MIB`（1–1024 的整数），作为未保存用户偏好时的默认值。
