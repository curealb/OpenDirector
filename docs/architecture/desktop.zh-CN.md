# 桌面架构

[English](desktop.md)

桌面应用在同一台机器上运行共用的 Web UI 和 Python API。Electron 管理原生窗口并启动 Python Host。Host 运行[统一项目服务](unified-project.md)和 [Agent Runtime](agent-runtime.md)。

```mermaid
flowchart LR
    Renderer["Web 渲染进程"] -->|"opendirector://app"| Main["Electron 主进程"]
    Main -->|"回环 HTTP 请求"| Host["Python Host (127.0.0.1:18000+)"]
    LocalClients["浏览器 / DSH / CLI"] -->|"回环 HTTP 请求"| Host
    Main -.->|"私有标准输入输出控制管道"| Host
    Host --> Store["工程存储"]
```

图中客户端连接的是桌面 Host。独立后台服务、远程目标和插件对实例管理权限的核验见 [OpenDirector 服务与 DSH 连接](runtime.zh-CN.md)。

## Electron 与本机工具共用同一个 Host

主进程通过私有标准输入输出控制管道启动随包提供的 Python。Host 在 `127.0.0.1` 上默认优先绑定 `18000` 端口（可通过 `OPENDIRECTOR_DESKTOP_PORT` 覆盖），遇到端口冲突时自动向上顺延最多 20 个端口，全部被占时回退到系统分配的临时端口并报告实际地址。就绪后，Host 会原子写入 `<workspace>/.opendirector/server.json`（POSIX 权限 `0600`），记录 URL、端口与 PID，并在退出时仅清理属于当前 PID 的发现文件。

渲染进程继续通过 `opendirector://app` 请求应用页面、媒体和 API 资源，由主进程转发到 Host；渲染进程关闭 Node 集成、开启上下文隔离并执行严格 CSP。预加载脚本提供有限的桌面接口，包括登记编辑会话、同步语言和导出状态。

本机浏览器、DSH 插件和 `opendirector` CLI 可以直接连接同一个运行中的 Host，无需在同一工作区另起第二个 `opendirector serve` 进程。API 访问复用与 `opendirector serve` 相同的本机信任边界：仅允许回环地址、拒绝跨站 `Origin`，且 `/api/*` 要求携带 `X-OpenDirector-Request: 1`。该模型用于防御跨站网页访问，但不再使用每次启动的桌面私有凭证隔离本机其他进程，适用于单用户本机桌面环境。

渲染进程权限默认全部拒绝，只对 `opendirector://app` 开放一份显式剪贴板清单（见 [`permissions.mjs`](../../apps/desktop/src/permissions.mjs)）：带用户激活的 `navigator.clipboard.writeText` 申请的 `clipboard-sanitized-write`。读写剪贴板名称不授予：界面里的复制都由点击发起，渲染进程也从不读取系统剪贴板，授予它等于给页面一项没有调用方的能力。全屏不在该清单内：主进程保留现有策略，只对应用来源下的主窗口主 frame 授予 `fullscreen`，`automatic-fullscreen` 及其他渲染进程权限继续拒绝。设置 `OPENDIRECTOR_DESKTOP_SMOKE_CLIPBOARD=1` 时，已安装包的冒烟检查还会断言带用户激活的复制确实写入系统剪贴板、渲染进程读取剪贴板被拒绝；每次冒烟都断言视频全屏按钮能够进入和退出，且无用户激活的全屏请求被拒绝。新增任何渲染进程权限都属于策略变更，不是界面细节。

## Host 管理工程状态

Host 与独立 API 共用工程存储、命令校验和编辑会话规则。桌面壳管理窗口，并通过原生对话框选择文件和保存下载。

安装包提供 Web UI、Python 运行时和内置工具。Host 和终端命令共用 Python 数据目录解析器，默认使用 `~/.opendirector/`，也支持 `OPENDIRECTOR_ROOT`。隔离测试未指定显式根目录时使用 `OPENDIRECTOR_DESKTOP_DATA/workspace`。桌面日志和语言偏好留在 Electron 用户数据目录。共享迁移服务只读盘点旧版桌面工作区，用户确认后才复制工程。参见[安装与升级指南](../guides/installation.zh-CN.md#从旧版桌面应用升级)。

## 私有目录与启动恢复

Host 分别解析固定配置根目录和用户选择的工程目录。[WorkspaceDirectories](../../packages/core/src/opendirector/workspace_directories.py) 将两个根目录分别映射到各自的 `.opendirector` 状态目录。推理环境位于工程状态目录下的 `local-inference`，日志保存在其中。切换工程时，密钥仍保留在配置根目录。模型缓存和单独指定的推理根目录各自管理。

工程存储、模型设置和本地推理通过 `ensure_private` 管理应用私有状态。[Windows 目录适配器](../../packages/core/src/opendirector/windows_directories.py) 在创建目录时传入受保护的 DACL，只给当前有效用户的 SID、SYSTEM 和管理员组授予可继承的访问权限。提权进程创建的目录可能归管理员组所有，只依赖 OWNER RIGHTS 会让同一账号在退出提权后失去访问权限。已有 Windows ACL 保持不变，应用不会递归修改用户所选工程目录或共享模型缓存的权限。

启动时检查已有状态目录能否列出内容和创建文件。预检独占创建临时文件，关闭时自动删除，缺失的状态允许首次初始化。工程状态或推理日志目录无法访问时进入目录恢复页。保存新选择时，在设置锁内核对原选择，包括原先没有偏好文件的情况。固定配置目录不可访问时优先显示受影响的路径，用户恢复访问后重启。切换工程不能迁移密钥。预检无法保证后续写入一定成功，运行时仍以文件系统的实际结果为准。

## 关窗后 Host 继续运行

关闭主窗口会隐藏界面，正在进行的工作可以继续。退出应用时，主进程先检查本地 Agent 运行、生成任务、工具任务和渲染进程的导出状态，再停止 Host。中断正在进行的工作前，主进程会请用户确认。Host 在停止时释放由该桌面实例登记的编辑会话。父进程的控制管道断开后，Host 也会开始清理。

退出本机应用后，供应商可能继续执行已提交的任务并产生费用。浏览器导出需要渲染进程保持运行。

## 快捷键由页面处理

应用级快捷键（新建工程、切换工程、设置、助手）的注册、提示与帮助面板条目都来自渲染进程内同一份注册表，并且只在文档带有 `data-desktop-chrome` 标记、即运行在桌面壳中时注册并提示。桌面壳里的 Chromium 没有浏览器级快捷键表，所以 `Ctrl+N`、`Ctrl+K`、`Ctrl+J` 会照常到达页面并执行注册的动作。在普通浏览器里这些组合属于浏览器（新建窗口、地址栏搜索、下载），浏览器会执行自己的动作而不把按键交给页面；页面因此不处理它们，也不显示对应提示。

画布编辑快捷键另由画布工作区处理：相机、选择、剪贴板和工具按键在两种运行环境下共用同一套处理逻辑。

安装包只为窗口级操作注册隐藏的菜单加速键：全屏、开发者工具、退出（`CmdOrCtrl+Q`），以及让原生文本框在桌面壳内正常工作的标准编辑角色（`undo`、`redo`、`cut`、`copy`、`paste`、`select all`）。这些编辑角色不属于业务快捷键，渲染进程也不为它们显示提示；业务快捷键全部留给渲染进程。

构建命令、CLI 注册和发布检查见[桌面应用开发指南](../development/desktop.zh-CN.md)。
