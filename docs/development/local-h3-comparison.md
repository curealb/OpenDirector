# 本地 H3：OpenDirector 实现与 LibTV 对照

本文件记录同一台机器上两种「本地视频生成」实现的实测差异。数据来自本机日志与产物，
不是受控基准；采样点、ComfyUI 版本与加载策略不同，结论只用于判断量级和瓶颈。

## 测试环境

- Windows 11 x64，RTX 5060 Laptop **8 GB**，驱动 616.56，32 GB RAM。
- 生成参数：864×480、124 帧（约 5 s，24 fps）、8 步、Turbo LoRA、固定随机种子默认值。

## LibTV local-h3（参照）

来源：LibTV 桌面端 `local-h3` 日志（同机，2026-12-06 04:13–06:27）。

| 项目 | 数据 |
| --- | --- |
| 引擎 | 私有 ComfyUI 0.36 fork（`comfy-v0.36.0-libtv-h3-v1`） |
| 权重 | INT8 convrot DiT 20.97 GB + NVFP4 编码器 15.69 GB + FP16 VAE 5.21 GB + 音频 VAE + LoRA ≈ 44.4 GB |
| 运行时 | 4.14 GB（内嵌 Python 3.13 + torch 2.13.0+cu130） |
| 显存策略 | `--vram-headroom 0.79` + `--fast-disk` + DynamicVRAM |
| 生成耗时 | 06:21:56 首次进度 → 06:27:41 结束，约 **5 分 45 秒** |
| 结果 | 5 s MP4，音视频同出 |

## OpenDirector 实现（本次）

| 项目 | 数据 |
| --- | --- |
| 引擎 | 上游 ComfyUI **0.47.0**（固定 commit） |
| 权重 | W6A8 DiT 15.98 GB + NVFP4 编码器 15.69 GB + INT8 VAE 2.81 GB + 音频 VAE 0.61 GB + LoRA 1.96 GB ≈ **37.0 GB** |
| 环境 | 独立 venv，torch **2.13.0+cu130**，约 3 GB |
| 显存策略 | 8 GB 档：`--disable-dynamic-vram` + `--cache-none` + `--disable-async-offload` + `--disable-pinned-memory` + `--vram-headroom 0.8` |
| 生成耗时 | 端到端 **480.6 s**；ComfyUI `Prompt executed in 476.85 s` |
| 峰值显存 | 6541 / 8151 MiB（约 80%） |
| 最低空闲内存 | 0.4 GiB（32 GB 机器，采样期间几乎打满） |
| 输出 | 864×480、5.17 s、H.264 + AAC 双声道、2.04 MB |

下载：ModelScope 6 路 Range，实测约 18–21 MB/s，可断点续传；37 GB 权重约 30 分钟。

接入路径也做了真实校验：通过 `GenerationProviders.generate_all` 调用 `comfyui` 适配器
（与 Job 管线使用同一个入口）生成 640×384 / 2 s / 1 步视频，耗时 74.6 s，返回外部
`prompt_id` 与可播放 MP4；对应的 opt-in 测试为 `tests/test_local_h3_gpu.py`。

## 对照

| 维度 | LibTV | OpenDirector | 差异 |
| --- | --- | --- | --- |
| 权重体积 | 44.4 GB | 37.0 GB | 少 16%（W6A8 + INT8 VAE） |
| 生成耗时（5 s / 864×480 / 8 步） | ≈345 s | ≈481 s | 慢约 **39%** |
| 显存加载 | fork 内 DynamicVRAM 流式 | 关闭 DynamicVRAM，估算式 low-VRAM | 本次 8 GB 上 DynamicVRAM 在采样阶段崩溃（进程直接退出，无 Python 栈） |
| 内存压力 | 未记录具体峰值 | 最低空闲 0.4 GiB | 32 GB 内存是主要瓶颈之一 |
| 模型来源 | LibLib CDN（私有） | ModelScope `Comfy-Org/minimax-H3` | 开源可复现 |
| 进程安全 | stdin 引导帧 + fd3 HMAC + HTTP HMAC | 仅回环绑定，无请求鉴权 | 本实现更简单，需补 token |
| 恢复 | 任务 JSON + authenticated history | `externalTaskId` 按 prompt_id 续查 | 语义接近 |
| 许可 | 闭源分发 | GPL-3.0 + H3 社区许可，用户确认 | 分发方式不同 |

## 结论

- **8 GB 显存可以跑通**同一档位的 5 s 有声视频，但代价是约 8 分钟/条，且内存几乎打满。
- 与 LibTV 的差距主要来自低显存加载路径：LibTV 的 fork 内 DynamicVRAM 在本机可用；
  上游 0.47 的 DynamicVRAM 在 8 GB 上崩溃，只能用估算式 low-VRAM，慢了约四成。
  若后续要追平，需要排查 DynamicVRAM + W6A8 在 sm_120 上的崩溃（可能与本机 32 GB 内存
  的 staging 有关），或提供更小的 DiT 量化档。
- 权重体积优势（37 vs 44 GB）没有转化为速度优势，说明瓶颈在加载/搬运而不是文件大小。
- 建议：< 10 GB 显存默认关闭 DynamicVRAM；≥ 16 GB 显存再启用并复测。

## 复现

```powershell
python -m opendirector.local_h3.cli install --accept-license
python -m opendirector.local_h3.cli start
$env:H3_WIDTH='864'; $env:H3_HEIGHT='480'; $env:H3_SECONDS='5'; $env:H3_STEPS='8'
python h3probe/e2e.py     # 仓库外的临时脚本；等价于设置页里用本地模型生成
```
