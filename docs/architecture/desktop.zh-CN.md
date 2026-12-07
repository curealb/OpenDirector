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

## Electron 与本机工具共用同一个 Host

主进程通过私有标准输入输出控制管道启动随包提供的 Python。Host 在 `127.0.0.1` 上默认优先绑定 `18000` 端口（可通过 `OPENDIRECTOR_DESKTOP_PORT` 覆盖），遇到端口冲突时自动向上顺延最多 20 个端口，全部被占时回退到系统分配的临时端口并报告实际地址。就绪后，Host 会原子写入 `<workspace>/.opendirector/server.json`（POSIX 权限 `0600`），记录 URL、端口与 PID，并在退出时仅清理属于当前 PID 的发现文件。

渲染进程继续通过 `opendirector://app` 请求应用页面、媒体和 API 资源，由主进程转发到 Host；渲染进程关闭 Node 集成、开启上下文隔离并执行严格 CSP。预加载脚本提供有限的桌面接口，包括登记编辑会话、同步语言和导出状态。

本机浏览器、DSH 插件和 `opendirector` CLI 可以直接连接同一个运行中的 Host，无需在同一工作区另起第二个 `opendirector serve` 进程。API 访问复用与 `opendirector serve` 相同的本机信任边界：仅允许回环地址、拒绝跨站 `Origin`，且 `/api/*` 要求携带 `X-OpenDirector-Request: 1`。该模型用于防御跨站网页访问，但不再使用每次启动的桌面私有凭证隔离本机其他进程，适用于单用户本机桌面环境。

## Host 管理工程状态

Host 与独立 API 共用工程存储、命令校验和编辑会话规则。桌面壳管理窗口，并通过原生对话框选择文件和保存下载。

安装包提供 Web UI、Python 运行时和内置工具。Host 将工程和配置写入 Electron 用户数据目录下的 `workspace/`。该用户数据目录也保存桌面日志和语言缓存。源码版和 pip 安装版已有的工作区保留在原位置。

## 关窗后 Host 继续运行

关闭主窗口会隐藏界面，正在进行的工作可以继续。退出应用时，主进程先检查本地 Agent 运行、生成任务、工具任务和渲染进程的导出状态，再停止 Host。中断正在进行的工作前，主进程会请用户确认。Host 在停止时释放由该桌面实例登记的编辑会话。父进程的控制管道断开后，Host 也会开始清理。

退出本机应用后，供应商可能继续执行已提交的任务并产生费用。浏览器导出需要渲染进程保持运行。

构建命令、CLI 注册和发布检查见[桌面应用开发指南](../development/desktop.zh-CN.md)。
