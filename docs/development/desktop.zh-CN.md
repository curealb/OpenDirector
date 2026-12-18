# 桌面应用

[English](desktop.md)

进程职责、工程存储和退出行为见[桌面架构](../architecture/desktop.zh-CN.md)。

## 构建与检查

在目标系统和架构上构建，需要 `.nvmrc` 指定的 Node.js、npm、uv 和完整的媒体工具目录。macOS arm64 构建还需要 Xcode 命令行工具。在仓库根目录运行 `bash apps/desktop/scripts/ffmpeg-mac/fetch.sh "$PWD/build-media"`，输出路径应尚不存在。将下面的示例路径替换为该目录的绝对路径。安装包内置静态链接的 arm64 版 FFmpeg 9.1 和 ffprobe，安装后无需下载依赖。Windows x64 在 PowerShell 中运行 `./apps/desktop/scripts/ffmpeg-win/fetch.ps1 build-media` 并设置 `$env:OPENDIRECTOR_FFMPEG_DIR = "$PWD/build-media/bin"`。Windows 安装包仅包含 en-US 和 zh-CN 两套 Electron 语言包。冒烟测试还会指定未打包的语言启动，并检查应用内的中英文切换。固定版本的 FFmpeg 6.1.2 与 ffprobe 共用八个 DLL。运行 `npm run pack:windows --prefix apps/desktop` 生成采用固实压缩的 NSIS 离线安装包，不生成差分更新元数据。

macOS 脚本从 [Martin Riedl](https://ffmpeg.martin-riedl.de/) 下载两个 ZIP 包，解压前核对两份 SHA-256，打包前验证 Apple 开发者签名。升级时请核对 `fetch.sh` 中的版本地址、摘要和签名团队，并对安装后运行时的 bin 目录执行 `verify.sh`。

```bash
npm ci --prefix apps/desktop
npm test --prefix apps/desktop
OPENDIRECTOR_FFMPEG_DIR=/absolute/path/to/standalone-media npm run prepare:runtime --prefix apps/desktop
npm run pack --prefix apps/desktop
node apps/desktop/scripts/smoke.mjs /absolute/path/to/packaged/OpenDirector
```

运行时准备复用现有构建后端生成 Python wheel，包含前端、技能和内置 Pi 运行时；将 wheel 和依赖安装到私有独立 Python，验证 CLI 帮助及两个媒体程序及 macOS 动态库的依赖路径，并将平台写入 `runtime/manifest.json`。不会修改系统 Python。提供对应平台可分发的媒体程序及许可证；依赖包管理器外部动态库的系统二进制不能直接作为便携运行时。

冒烟检查使用临时数据目录启动打包程序，连接内置 Pi，选择画布模式，并通过欢迎页导入 WAV。测试使用无需调用模型服务的本地媒体模型配置。随后拖入本地 MP4、PNG 和 WAV 文件，重开工程确认素材和节点已保存，检查 API 鉴权、渲染隔离和中英文切换，并确认隐藏窗口后 Host 仍在运行。设置 `OPENDIRECTOR_DESKTOP_SMOKE_CLIPBOARD=1` 时，冒烟还断言带用户激活的复制确实写入系统剪贴板、渲染进程读取剪贴板被拒绝；默认关闭，避免在日常运行中改写开发机的剪贴板。全屏断言在每次冒烟中都会执行。该检查不代表已完成 Agent 辅助创作、导出质量、签名或未测试平台的验收。

首次启动时，冒烟测试点击拖入视频的全屏按钮，验证视频和桌面窗口进入全屏，再按 Esc 返回画布。测试也检查 Chromium 会拒绝未经用户激活的全屏请求。将 `OPENDIRECTOR_DESKTOP_EVIDENCE` 设为输出目录，可保存切换前后的截图。

实时轨迹用例为合成的测试轮次提供运行标志。轨迹窗口从打包的 Host 增量读取数据并显示追加的轨迹记录。

界面中的复制操作使用 `navigator.clipboard.writeText`。桌面壳只向应用来源下主窗口的主 frame 授予 `clipboard-sanitized-write`，即带用户激活的写入所申请的名称，同时拒绝读写剪贴板名称（见 [`permissions.mjs`](../../apps/desktop/src/permissions.mjs)）。权限名称要在实际 Electron 构建里实测，不能从 Chromium 源码推导：Electron 45 里无用户激活的脚本写入申请 `clipboard-read`，该名称同时能打开 `navigator.clipboard.readText`；带用户激活的写入则申请 `clipboard-sanitized-write`。安装包冒烟以 Chromium 的用户手势标志发出这次写入（点击提供的就是这种激活），再检查它确实写入系统剪贴板、`readText` 以 `NotAllowedError` 被拒；剪贴板断言只在 `OPENDIRECTOR_DESKTOP_SMOKE_CLIPBOARD=1` 时运行。全屏沿用现有桌面策略：只对应用来源下主窗口的主 frame 授予 `fullscreen`，`automatic-fullscreen` 和其他 frame 的请求继续拒绝。每次冒烟都会点击拖入视频的全屏按钮，断言视频和窗口进入全屏，再按 Esc 断言两者退出；同时断言无用户激活的全屏请求以 `TypeError` 被拒绝。普通浏览器页面不能替代这些检查，因为 Chrome 自己会授予写入权限，只有实际安装包的冒烟运行能覆盖桌面壳的权限策略。

## 验证桌面更新通知

请使用允许 Electron 调试的本地构建。测试在已完成引导的隔离工程中等待一分钟定时器触发，实际导出时间线时返回模拟的 GitHub 响应，再用随应用提供的 ffprobe 检查 MP4。测试在操作系统打开浏览器之前截获链接。原生菜单断言仅在 macOS 执行，Windows 还需手动检查「更多 → 检查更新」。操作说明见[检查桌面版更新](../guides/installation.zh-CN.md#检查桌面版更新)。

```bash
npm install --prefix "$TMPDIR/od-browser" --no-save playwright-core@1.58.2
PLAYWRIGHT_MODULE="$TMPDIR/od-browser/node_modules/playwright-core/index.mjs" \
  node apps/desktop/scripts/smoke-updates.mjs /absolute/path/to/packaged/OpenDirector
```

## 终端命令

通过应用菜单的“管理终端命令”在 `~/.local/bin` 安装启动器，必要时将该目录加入 PATH。确认启动器目标后，选择「修复」更新入口，或选择「移除」删除入口。应用仅支持识别 macOS 和 Windows 的旧安装路径。如果无法识别入口，引导只提供「关闭」。`opendirector desktop` 打开此安装的桌面应用；`opendirector serve` 运行独立 API。业务命令沿用 `--url`、工程、会话和版本规则，目前不支持外部 CLI 自动连接桌面私有 Host。

## 交付边界

本模块对应 #363 的共用应用。平台安装、签名和分发由 #364–#366 负责，自动更新由 #367 负责。浏览器导出仍需应用进程参与，退出应用后不能在后台完成；首版壳未开放麦克风权限。

发布前须按 #363 在各声明平台完成干净环境验收：Agent 辅助创作与工具调用、编辑、导出、重开、故障恢复、重复启动和工程锁。冒烟通过不能替代完整验收；操作系统、架构和签名状态随平台验收证据记录。

## 发布安装包

[桌面安装检查](../../.github/workflows/desktop-installers.yml)构建并安装两个平台的产物。Apple Silicon DMG 内的 App 使用 ad-hoc 签名，macOS 任务在冒烟测试前后均验证已安装 App 的签名。Windows x64 NSIS 安装包为未签名版本，Windows 任务也测试静默卸载。

PR、合并组合或 push 改动打包输入、共用应用代码或冒烟测试素材时，[Release checks](../../.github/workflows/release-checks.yml)会运行两端安装检查，任一失败都会导致汇总检查失败。CI 将安装包和校验文件保存为工作流产物。[桌面发布](../../.github/workflows/desktop-release.yml)在发布 tag 上复用相同检查，将两端验证通过的安装包及 SHA-256 校验文件上传到草稿 Release。工作流成功后再公开草稿。
