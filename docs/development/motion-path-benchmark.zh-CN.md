# Motion 路径对照基准测量

Issue [#654](https://github.com/ThinkFlowLab/OpenDirector/issues/654) 记录了 [#609](https://github.com/ThinkFlowLab/OpenDirector/pull/609) 手动验收时的现象：主聊天生成一条 30 秒 OpenDirector 介绍动效约耗时 17 分钟，而内置 Motion Director 完成类似请求明显更快。由于当时两次运行未控制相同条件，本文在固定提交、同一模型与推理档位、同一提示词和干净初始工程下完成可复现对照测量，按阶段拆解端到端耗时并定位主要瓶颈，作为后续逐项验证优化假设的基线。

## 受控实验条件

所有轮次均在独立隔离的本地 API 服务目录（`OPENDIRECTOR_ROOT`）中顺序执行，仅保留单一目标 Agent 模型配置，不包含用户自定义技能或并发任务干扰：

- **代码提交：** `9f24de145389dab2186944d6fcc79acee5492dad`（实测启动时的 `origin/main`；在 PR 分支上完成自动化校验）
- **运行环境：** Apple Silicon macOS（`Darwin 27.2.0 arm64`）、Python `3.12.9`、Node.js `v24.22.2`、FFmpeg `8.0.1`、本机无头 Chrome/Chromium Web Motion 渲染器
- **模型与推理设置：** `deepseek-flash`（`api.deepseek.com`，`inputModalities: ["text", "image"]`）；两条路径均显式固定 `thinking="low"`，确保发送到上游模型服务的推理参数一致（`thinking: {"type": "enabled"}`、`reasoning_effort: "low"`）
- **统一提示词：** `做个OpenDirector 30s的动效动画`
- **初始工程与输入素材：** 每轮新建空白工程（`assets=[]`、`canvasItems=[]`、`editorDocuments=[]`），画幅 `1920x1080`、`30fps`
- **共同完成与发布绑定条件：** 必须通过全新 `CreationProjects` 实例从磁盘重开工程与提交历史（不允许回退使用内存/HTTP 快照判通过），确认存在与返回发布回执严格匹配的已提交 `canvas.publishMedia` 记录（联合校验 `commandId`、`sourceItemId`、`sourceEditorId`、冻结 `executionDocumentId` 及其规范化 `data` SHA-256 摘要、`outputItemId` 与 `assetId`）：画布可见的可编辑 `motion` `editorDocument`（`30.0 ± 0.5s`、`web.html` 非空）内容摘要须与冻结执行快照一致，可见 `video` 画布节点绑定的磁盘 MP4 文件须同时匹配登记的 SHA-256 指纹与 `ffprobe` 校验（`1920x1080`、`30fps`、`h264`、`30.0 ± 0.5s`）。

### 两条路径有效参数与发现机制并排对比

| 维度 | `motion_director` | `main_chat`（`default` 运行时） |
| --- | --- | --- |
| Harness 与循环 | 内置 `stream_motion_director_chat`（`MAX_AGENT_STEPS=12` + 1 次收尾汇总） | 内置 `opencode-ai` `1.19.5`（`NativeRuntime` + `ModelGateway` + `cli_transport`） |
| 线上推理参数（固定 `thinking="low"`） | `thinking={"type": "enabled"}`，`reasoning_effort="low"` | `thinking={"type": "enabled"}`，`reasoning_effort="low"` |
| 界面默认 `thinking="auto"` 映射（参考） | `_motion_thinking` -> `"off"`（`thinking={"type": "disabled"}`） | `chat_payload` -> `thinking={"type": "enabled"}`，`reasoning_effort="high"` |
| 有效输出 `max_tokens` 预算 | `low`/`medium` 为 `65536`（`off`/`auto` 为 `32768`，`high` 为 `131072`），`reserve_reasoning=True` | `8192`（`CHAT_MAX_TOKENS`），`reserve_reasoning=False` |
| 技能与 CLI 发现面 | 进程内 `MOTION_DIRECTOR_TOOLS` + `read_motion_skill`（`packages/agent/motion-skills/motion-director`） | 提交 `9f24de145389dab2186944d6fcc79acee5492dad` 版本的 `opendirector` CLI（`builtin_skills()` 仅暴露 `packages/agent/skills`；`opendirector motion skills` 提示 `.opendirector/motion-skills`；早于 `#612`、`#662` 与 `#664` 的 CLI 变更） |
| 检查帧与 MP4 渲染发布 | 常驻无头 Chrome `inspect_frames`，对话结束后执行 1 次 `editor.save` + `publish-prepare` + `render-jobs` + `publish` | 子进程调用 `opendirector motion inspect` 与 `opendirector motion render`（`--publish-item-id` 提交 `canvas.publishMedia`） |
| 断点续跑保护 | 首次派发前写入不含凭据的 `experiment.json` SHA-256 指纹（`commitSha`、`prompt`、`thinking`、`runtime`、`model`、`canvas`），参数变更时在启动服务或调用模型前直接拒绝 `--resume` | 同一 `experiment.json` SHA-256 指纹校验 |

## 复现命令

```sh
.venv/bin/python scripts/bench_motion_paths.py run \
  --source-root . \
  --output-dir /tmp/motion-bench-654 \
  --archive-path /tmp/motion-bench-654/motion-benchmark-654-traces.zip \
  --runs 3 \
  --paths motion_director,main_chat \
  --model deepseek-flash \
  --thinking low \
  --runtime default
```

基于已有运行目录重新统计阶段指标或导出脱敏轨迹归档（自动脱敏密钥、本机目录、用户名、临时目录、内联图片 Base64 与模型原始提示词/思考正文，完整保留请求耗时、字节量与线上参数）：

```sh
.venv/bin/python scripts/bench_motion_paths.py reanalyze \
  --output-dir /tmp/motion-bench-654
.venv/bin/python scripts/bench_motion_paths.py archive \
  --source-root . \
  --output-dir /tmp/motion-bench-654 \
  --zip-path /tmp/motion-bench-654/motion-benchmark-654-traces.zip
```

## 阶段计时口径

每轮将 `[wall_started_at, wall_ended_at]` 划分为五个互斥且完备的墙钟阶段（各阶段之和严格等于 `endToEndSeconds`）：

1. **`model`（模型）：** 上游大模型请求至响应流结束的时间区间（`main_chat` 取 `<turn>.model.jsonl` 的 `model.request` 至 `model.completed`；`motion_director` 取每步工具实际执行前的流式生成窗口，流式输出 `tool_call_delta` 参数计入 `model`）。
2. **`cliDiscoveryAndExec`（CLI 探索与执行）：** 除检查帧与渲染发布外的工具和 CLI 执行（`opendirector --help` / `--help-field` 探测、技能与 Schema 查找、Python 辅助脚本、`editor.create`、`editor.save`、`canvas.show`，以及 Motion Director 内存态合成编辑工具）。
3. **`inspectFrames`（检查帧）：** `opendirector motion inspect`、抽帧图片检查读取，以及 Motion Director 的 `inspect_frames` 调用。
4. **`renderAndPublish`（渲染发布）：** `opendirector motion render`（含 `--publish-item-id`）以及 Motion Director 的 `publish-prepare` + `render-jobs` + `publish`。
5. **`unattributed`（无法归属的时间）：** 上述四类阶段并集之外的墙钟余量（如 Harness 进程启动、客户端事件处理及步骤间调度开销）。当外层 `bash` 与内层 CLI 调用嵌套重叠时，按内层阶段优先级（`renderAndPublish` > `inspectFrames` > `cliDiscoveryAndExec` > `model`）去重切分，避免重复计入。

## 3x2 对照实测结果

全部 6 轮运行（含失败的 `main_chat` 第 1 轮样本）完整保留如下：

| 路径 | 轮次 | 结果 | 端到端 (s) | TTFA (s) | TTC (s) | `model` (s) | `cliDiscoveryAndExec` (s) | `inspectFrames` (s) | `renderAndPublish` (s) | `unattributed` (s) | 模型请求数 | 工具调用数 | `--help` 探测 | 检查帧次数 | 渲染次数 |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `motion_director` | 1 | 成功 | 185.117 | 125.548 | 185.117 | 122.733 | 0.172 | 2.643 | 59.569 | 0.000 | 13 | 21 | 0 | 4 | 1 |
| `motion_director` | 2 | 成功 | 195.069 | 133.858 | 195.069 | 130.762 | 0.404 | 2.691 | 61.211 | 0.001 | 12 | 29 | 0 | 4 | 1 |
| `motion_director` | 3 | 成功 | 206.254 | 142.030 | 206.254 | 140.701 | 0.231 | 1.098 | 64.223 | 0.001 | 8 | 14 | 0 | 2 | 1 |
| `main_chat` | 1 | 失败（`reason=length`） | 117.388 | — | — | 99.334 | 13.525 | 0.000 | 0.000 | 4.529 | 23 | 27 | 5 | 0 | 0 |
| `main_chat` | 2 | 成功 | 371.621 | 186.438 | 342.249 | 182.460 | 31.755 | 4.052 | 96.755 | 56.599 | 50 | 72 | 18 | 3 | 2 |
| `main_chat` | 3 | 成功 | 616.762 | 310.204 | 597.411 | 323.187 | 137.369 | 9.810 | 134.589 | 11.807 | 75 | 90 | 4 | 6 | 3 |

### 成功样本汇总对比

| 指标 | `motion_director`（3/3 成功） | `main_chat`（2/3 成功，1 失败） | 比值（`main_chat` / `motion_director`） |
| --- | ---: | ---: | ---: |
| 端到端均值 (s) | 195.480 | 494.191 | 2.53x |
| 端到端中位数 (s) | 195.069 | 494.191 | 2.53x |
| `model` 均值 (s) | 131.399 (67.2%) | 252.824 (51.2%) | 1.92x |
| `cliDiscoveryAndExec` 均值 (s) | 0.269 (0.1%) | 84.562 (17.1%) | 314.4x |
| `inspectFrames` 均值 (s) | 2.144 (1.1%) | 6.931 (1.4%) | 3.23x |
| `renderAndPublish` 均值 (s) | 61.668 (31.5%) | 115.672 (23.4%) | 1.88x |
| `unattributed` 均值 (s) | 0.001 (0.0%) | 34.203 (6.9%) | — |

### 工程落盘产物核验

通过全新 `CreationProjects` 存储实例重读各轮隔离工程并用 `ffprobe` 校验落盘视频确认：

- `motion_director` 第 1–3 轮：`eventCursor=5`，同时落盘可编辑 `motion` 文档（`revision=2`，`duration=30.0s`，`20–23` 个 `data-clip-id` 片段）与冻结渲染快照（`revision=1`），以及已发布 `video` 资产（`provenance.source="rendered"`，`1920x1080`、`30.0fps`、`h264`、`30.0s`，`0.74–1.59 MB`）。
- `main_chat` 第 1 轮（失败样本）：`eventCursor=1`，`0` 个 `editorDocuments`、`0` 个 `assets`、`0` 个 `canvasItems`；因 `step_finish.reason="length"` 提前终止，未创建工程对象。
- `main_chat` 第 2–3 轮：`eventCursor=7` 与 `9`，同时落盘可编辑 `motion` 文档（`revision=2` 与 `5`，`duration=30.0s`，`39` 与 `23` 个片段）与冻结渲染快照，以及已发布 `video` 资产（`provenance.source="rendered"`，`1920x1080`、`30.0fps`、`h264`、`30.0s`，`1.28 MB` 与 `0.79 MB`）。

## 主要耗时阶段与根因定位

由于 `motion_director` 与 `main_chat` 在 Harness 循环、有效输出 token 预算（`65536` 对 `8192`）、技能/CLI 发现面以及渲染频次上同时存在差异，固定 `thinking="low"` 下的 `2.53x` 端到端差距（均值 `494.2s` 对 `195.5s`）反映的是整条路径的多因素综合差异，不能直接归结为单一机制的独立收益。轨迹拆解定位了主要耗时分布，并给出后续需单变量逐项验证的假设：

1. **多轮拆解与 `max_tokens=8192` 截断上限（`model` 均值多 `+121.4s`，并直接导致 `main_chat` 第 1 轮失败）：**
   - `ModelGateway` 固定使用 `CHAT_MAX_TOKENS = 8192` 且未启用 `reserve_reasoning=True`；而 `MotionGeneration` 为 `deepseek-flash` 分配 `32768`（`off`/`auto`）、`65536`（`low`/`medium`）及 `131072`（`high`）输出上限。
   - `main_chat` 第 1 轮在最后一次请求（`40be830322c67e1d`，耗时 `52.07s`、转发 `2.57 MB` SSE）规划单次输出完整 30 秒 `MotionDocument` 时，在 `reasoning_content` 内耗尽全部 `8192` token（`output=0`）并触发 `finish_reason="length"`，尚未发出工具调用即提前中断，导致该轮无产物落盘（第 3 轮亦曾在输出中途两次触发 `finish_reason="length"` 后经后续轮次恢复）。成功的第 2、3 轮被迫拆分为 `50–75` 次串行模型调用（累计转发 `11.0–19.0 MB` SSE），高于 `motion_director` 的 `8–13` 次。
   - 此外，若界面保持默认 `thinking="auto"`（未显式固定为 `"low"`），`chat_payload` 会将 `api.deepseek.com` 的 `"auto"` 映射为 `thinking={"type": "enabled"}, reasoning_effort="high"`（`max_tokens=8192`），而 `_motion_thinking` 会将 `deepseek-flash` 的 `"auto"` 映射为 `"off"`（`thinking={"type": "disabled"}, max_tokens=32768`），默认档位不一致会进一步拉大模型耗时与截断概率。
2. **主聊天未挂载内置 `motion-director` 技能且 `opendirector motion skills` 返回不存在的 `skillsDir`（`cliDiscoveryAndExec` 均值多 `+84.3s`，第 3 轮达 `137.4s`）：**
   - `builtin_skills()` 仅暴露 `packages/agent/skills`，未包含 `packages/agent/motion-skills/motion-director`；同时 `opendirector motion skills` 返回了 `motion-director` 名称及 `skillsDir: "<repo>/.opendirector/motion-skills"`（并不存在的用户覆盖目录），且缺少读取内置动效技能正文的 CLI 子命令。
   - 全部 3 轮 `main_chat` 在执行 `ls -R .../.opendirector/motion-skills` 失败后均触发了全盘搜索（第 1 轮 `mdfind` `4.69s`；第 2 轮 `find <home> -maxdepth 6` `13.67s` 加 `18` 次 `--help`/`--help-field` 探测；第 3 轮执行 `find / -type d -name "motion-skills"` 触发 `120.10s` 命令超时），并反复 `grep` Python 源码拼凑 `MotionDocument` 与 `MotionWebDoc` 结构。
3. **审片循环中重复执行完整 900 帧 MP4 渲染（`renderAndPublish` 均值多 `+54.0s`，全量渲染 `2–3` 次对 `1` 次）：**
   - `motion_director` 在编辑阶段仅通过常驻热启动 Chrome 的 `inspect_frames`（`2–4` 次共 `1.1–2.7s`）检查关键帧，仅在最终发布画布时执行 `1` 次 900 帧 MP4 导出（`59.6–64.2s`）。
   - `main_chat` 在第 2 轮执行了 `2` 次完整 `opendirector motion render`（`48.39s` 草稿 + `48.13s` 发布，共 `96.8s`），第 3 轮执行了 `3` 次完整 `opendirector motion render`（`44.82s` + `44.32s` + `45.17s`，共 `134.6s`），用全片渲染代替轻量抽帧复查。
4. **未归属墙钟余量（`unattributed` 第 2 轮 `56.6s`、第 3 轮 `11.8s`、失败第 1 轮 `4.5s`，对比 `motion_director` 的 `0.000–0.001s`）：**
   - `56.6s` 与 `11.8s` 是 `model`、`cliDiscoveryAndExec`、`inspectFrames`、`renderAndPublish` 四个已计时区间之外的未归属余量，混合了 Harness 启动、步骤间调度以及客户端事件处理开销，当前并未对落库单独打点计时。
   - `main_chat` 第 2 轮最大的单段未归属间隔（`48.1s`）出现在请求 `f74f69d9bec41a58` 流式返回 `7846` 个推理 token（`7844` 条 `model.reasoning` SSE 分片，`2.46 MB`）之后、下一条 `bash` 子命令启动之前；该间隔是否主要由 OpenCode 客户端 SSE/SQLite 分片落库或工作区快照整理引起，目前属于**待验证假设**，需补充独立子阶段计时或同负载受控 A/B 实验才能定量归因。

### 待测优化项建议（后续基于本基线逐项验证）

1. 向主聊天暴露内置 `motion-director` 技能（或提供 `opendirector motion skill-read` 命令并修正 `skillsDir` 提示）及精简的 `MotionDocument` / `canvas.show` 示例契约，消除全盘 `find` 与反复 `--help-field` 探测。
2. 对齐 `ModelGateway` 与 `MotionGeneration` 在 `deepseek-flash` 上的 `max_tokens` 输出余量及 `thinking="auto"` 默认映射，避免生成完整 30 秒动效文档时触碰 `8192` 截断上限。
3. 在动效创作指引中明确使用 `opendirector motion inspect` 完成迭代审片，仅在定稿发布时调用一次 `opendirector motion render --publish-item-id`。
4. 为 OpenCode SSE 消费、SQLite 落库与工作区快照补充独立计时（或开展同负载受控 A/B 对比），定量拆分 `unattributed` 余量中落库与启动/调度的各自占比。

## 范围与局限说明

- 实测基于单台 Apple Silicon macOS 主机访问真实 `https://api.deepseek.com/v1`（`deepseek-flash`），绝对网络首包延迟（`medianTtfbMs` `495–723 ms`）与流式吞吐受服务商实时负载影响。
- 为严格隔离同一 `deepseek-flash` 与 Web Motion 创作条件，隔离环境中未配置额外音频/视频生成模型，本组 6 轮样本均未额外合成配乐；若叠加本地音频合成或外部媒体模型调用，相应耗时将在此基线之上增加。
- 表中 `ttfaSeconds` 与 `ttcSeconds` 为服务端权威提交与发布完成时间戳，不包含浏览器端首帧加载与解码渲染延迟（参见[Agent 轮次计时](agent-timing.zh-CN.md)与[助手轮次计时](turn-timing.zh-CN.md)）。
