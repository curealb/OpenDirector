# 本地 H3 运行时

Windows 版 H3 和 MOSS 各自在独立目录安装官方 ComfyUI 0.49.0 NVIDIA 便携包。包内含 Python 3.13 和 PyTorch 2.14.1+cu130，无需系统 Git、Python 或 pip。H3 权重来自 ModelScope。

## 安装内容

| 组件 | 来源 | 大小 |
| --- | --- | --- |
| ComfyUI NVIDIA 便携包 | GitHub Releases 或 gh-proxy.com | 下载约 2.06 GB，解压后约 4.6 GB |
| 本地 C++ 运行库 | PyPI 上固定的 `msvc-runtime 14.51.36231`，校验大小和 SHA-256，仅提取三个 DLL 到内嵌 Python 目录 | 下载约 2 MB |
| 扩散模型 `minimax_h3_fl2va_pruned_w6a8` | ModelScope `Comfy-Org/minimax-H3` | 15.98 GB |
| 文本编码器 `qwen3vl_32b_minimax_h3_nvfp4_awq` | ModelScope | 15.69 GB |
| 视频 VAE `minimax_h3_video_vae_int8_convrot` | ModelScope | 2.81 GB |
| 音频 VAE `minimax_h3_audio_vae_fp32` | ModelScope | 0.61 GB |
| Turbo LoRA `minimax_h3_fl2v_turbo_8step_v1.0` | ModelScope | 1.96 GB |

新安装的 H3 权重默认保存在推理账户的 `~/.cache/huggingface/hub`。设置里手动选择的目录下的 `hub` 优先。未手动选择时，缓存根目录依次采用 `HF_HUB_CACHE`、`$HF_HOME/hub`、`$XDG_CACHE_HOME/huggingface/hub` 或上述默认值。权重仍从 ModelScope 下载，直接使用缓存根目录下的 `diffusion_models/`、`text_encoders/`、`vae/` 和 `loras/`。安装目录下的 `models/` 只用于读取缓存中缺少的既有权重。新下载统一写到当前缓存。

H3 依次使用 `OPENDIRECTOR_LOCAL_H3_ROOT`、安装弹窗保存的路径、
`OPENDIRECTOR_LOCAL_MODELS_ROOT` 下的 `local-h3`，最后回退到
工程数据目录下的 `.opendirector/local-inference/local-h3`。下载支持断点续传，完成后按固定
SHA-256 校验，再去除 `.part` 后缀。

## 环境要求

- Windows x64 + NVIDIA 显卡。8 GB 显存可通过 ComfyUI 动态加载运行轻量档，
  16 GB 以上更宽裕。
- 仅安装文生视频/图生视频/首尾帧需约 46.5 GiB 可用磁盘（去重后 34.5 GiB
  权重 + 12 GiB 环境预留）；四项能力全选约需 63.2 GiB（去重后 51.2 GiB 权重）。
- 支持 CUDA 13 的 NVIDIA 驱动。CUDA 运行库随 PyTorch wheel 提供，不需要安装
  CUDA Toolkit。
- 首次安装需要访问 ModelScope、PyPI 以及 GitHub Releases 或其代理；之后生成完全本地。

## 安装与运行

界面路径：**设置 → 模型 → 本地 H3 运行时**，勾选许可、安装、启动，然后点
**使用本地模型**。该操作会创建一条 `video` 模型连接：`protocol: comfyui`、
`modelId: minimax-h3-lite`、`connectionType: self_hosted`、`authMode: none`。

命令行：

```powershell
python -m opendirector.local_h3.cli status
python -m opendirector.local_h3.cli install --accept-license
python -m opendirector.local_h3.cli start
python -m opendirector.local_h3.cli generate --prompt "雪地里的狐狸" --seconds 5 --out fox.mp4
```

界面使用的接口：

- `GET /api/local-h3/status`
- `GET /api/local-h3/hardware?capabilities=t2v,r2v` 返回硬件检查与按字节计的分盘
  `space` 计划；显式传入空 `capabilities=` 时计划各项为 0，省略参数时保留默认帧能力语义
- `GET /api/local-models/recipes/moss-image-sft-comfyui/space?accelerated=true` 为 MOSS
  返回同样结构的 `space` 计划（运行包 `ready`/`partial`/`missing`、逐盘新增下载、长期占用、
  安装峰值、已缓存字节与缺口、汇总、`ok` 和已验证产物），由安装准入共用的权重、运行包缓存
  与分盘检查计算
- `POST /api/local-h3/install` `{acceptLicense, reference}`
- `POST /api/local-h3/start`、`POST /api/local-h3/stop`
- `POST /api/local-h3/connection`

服务只监听 `127.0.0.1:18188`（可用 `OPENDIRECTOR_LOCAL_H3_PORT` 修改），按需启动，
API 关闭时一并停止。

ComfyUI API 只绑定回环地址，并要求每次启动生成的令牌头（`X-OpenDirector-Token`，写入 `runtime.json`，由托管客户端自动携带）；缺少令牌的请求返回 401。健康检查端点保持可读，便于就绪探测。

## 设置界面与能力

**设置 → 模型接入** 有两页：**接口服务** 与 **本地模型**。本地模型页展示 MiniMax H3
（轻量版）的安装/运行状态，以及部署模型、停止模型、查看详情、移除操作。点部署会
打开能力选择弹窗：

- **文生视频**、**图生视频**、**首尾帧** 共用 `fl2va` 扩散模型与 8 步 Turbo LoRA。
- **全能参考**（`r2v`）额外下载 `ref2va` 扩散模型与 4 步 LoRA，解锁视频节点的参考模式。

弹窗内是推荐配置表（系统、显卡、显存、内存、磁盘、驱动），按本机实测结果打 ✓/✕，
并按能力显示下载进度（数据来自 `/api/local-h3/status`）。公共权重单独列出一次，
各能力只显示其额外增加的权重。空间计划以 GiB 分别显示所选能力的实际新增下载量、
长期占用、安装峰值、可用缓存和分盘缺口；权重体积不等于首次总流量，新增下载只计
所选权重中尚未通过校验的缓存部分与剩余运行包归档字节，环境预留只计入长期占用和安装
峰值而不计入流量；Windows MOSS 部署页使用同一结构、口径和文案，覆盖冷安装、运行包
完整或部分缓存、环境已就绪、权重缓存与分盘缺口；计算会按能力去重共享权重，扣除通过校验的完整
权重缓存与 `.part` 已完成分块，标明运行包已就绪、部分缓存或未缓存，并在安装目录与权重缓存位于
不同磁盘时分别计算各盘峰值与缺口。只有通过 SHA-256 校验的当前离线固定运行包完整文件和 `.part` 已完成
分块会扣减运行包预留；旧或不完整的解压目录不算可复用缓存，修复或重装时旧目录仍在
磁盘上，安装准入仍需为新解压预留空间。完整权重文件在抵扣前会做 SHA-256 校验，通过与失败的
校验结果以解析后的路径、大小、修改时间和预期哈希记录在应用数据目录
（`%LOCALAPPDATA%/OpenDirector/verified-weights.json` 或
`~/.local/share/OpenDirector/verified-weights.json`），文件变化后自动失效。UI 硬件探测复用
有效凭证，开始安装前则会重新对所选缓存权重做强 SHA-256 校验并刷新凭证结果。长期占用在
替换后按新运行包估算，就绪后按实际
环境占用统计。安装峰值只计入仍需新增的空间，不重复计算已有缓存，因此可能低于长期占用。弹窗会说明长期占用与安装峰值中包含的推理环境
预留，在仍有缺口时禁用下载按钮，并提供「重新检查空间」入口。弹窗只负责安装能力；
服务的启动与停止在模型卡片上完成（**一键拉起环境 / 停止模型**）。能力安装完成后
连接会自动创建，即使服务尚未启动也会出现在列表里；此时条目置灰并提示本地服务未
启动，在本地模型卡片点启动后即可选中。只提供首尾帧能力的模型会把单张参考图当作
首帧。

命令行等价操作：

```powershell
python -m opendirector.local_h3.cli install --accept-license --capabilities t2v,i2v,flf2v
python -m opendirector.local_h3.cli install --accept-license --capabilities t2v,r2v
```

## 生成契约

`comfyui` 视频协议使用 ComfyUI 原生节点：`UNETLoader`、`CLIPLoader`（`minimax`）、
两个 `VAELoader`、`MiniMaxH3ImageToVideo`、`BasicGuider`、`BasicScheduler`、
`KSamplerSelect`、`RandomNoise`、`SamplerCustomAdvanced`、`VAEDecode`、
`VAEDecodeAudio`、`CreateVideo`、`SaveVideo`。

轻量档支持文生视频与首尾帧，480P/768P、4–15 秒、24 fps。参考生视频需要 `ref2va`
扩散模型（`install --reference`），默认不下载。适配器在存在 `externalTaskId` 时
按 `prompt_id` 续查进度，不会重复提交；ComfyUI 历史已丢失时明确报错，而不是静默重投。

显存策略：内存低于 48 GB 时关闭 pinned memory、异步卸载和中间缓存；显存低于
10 GB 时再关闭 DynamicVRAM，改用 ComfyUI 基于估算的低显存加载。8 GB RTX 5060 上
DynamicVRAM 流式加载会在 H3 采样阶段崩溃，估算路径可以完成同一任务；阈值可用
`OPENDIRECTOR_LOCAL_H3_ARGS` 覆盖。

## 安装位置

安装弹窗里可以修改托管目录。「浏览」按钮会在 API 所在机器上打开 Windows 原生文件夹
选择窗口。更改路径时会先停止运行时，然后把安装目录（独立缓存中的权重不随目录移动）
迁移到所选的绝对路径，并记录到
`%LOCALAPPDATA%\OpenDirector\local-h3-root.json`，之后启动会继续使用该位置。
目标目录必须为空。

## 卸载

能力弹窗里勾选已安装的能力即可卸载。共享权重只有在没有其他已启用能力需要时才会
删除（文生视频/图生视频/首尾帧共用 fl2va 扩散模型），最后一个使用它的能力被卸载时
才删除；文本编码器与 VAE 等公共权重会保留，供以后重新安装使用。

模型卡片的「移除」提供两个独立选项：卸载推理框架（ComfyUI 源码与虚拟环境，保留
权重）或卸载全部模型权重（四个能力，保留框架）；全选即全部删除。当不再有任何可用
能力时，已保存的本地视频连接也会被删除，视频节点不再显示该模型。

## 端口冲突

默认端口是 `18188`。启动时如果该端口上已经有一个 argv 指向本机 local-h3 根目录的
ComfyUI，会直接接管它（即使 `runtime.json` 因崩溃或应用重启丢失）。如果端口被其他
程序占用，则自动改用下一个可用端口（18189–18218），并把已保存的模型连接地址改成
新端口。可用 `OPENDIRECTOR_LOCAL_H3_PORT` 指定其他起始端口。手动排查占用：

```powershell
Get-NetTCPConnection -LocalPort 18188 -State Listen
taskkill /PID <pid> /T /F
```

## 验证

```powershell
python -m pytest -q tests/test_local_h3.py
$env:OPENDIRECTOR_LOCAL_H3_E2E='1'
OPENDIRECTOR_LOCAL_H3_E2E=1 python -m pytest -q tests/test_local_h3_gpu.py
node scripts/check-i18n.mjs
node node_modules/typescript/bin/tsc --noEmit
```

GPU 测试需要已安装的运行时和权重，因此默认关闭；它通过 Job 管线使用的同一个 provider
适配器完成一次真实生成。

真实生成用上面的 CLI 验证，保留产物 MP4 与 `ffprobe` 结果作为证据。
