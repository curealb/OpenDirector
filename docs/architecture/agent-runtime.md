# Agent 运行机制

本文描述 runtime 适配、技能发现和单次运行的实现机制。业务分层与公共语义见 [统一项目架构](unified-project.md#agent-runtime-与业务执行)，需求与验收见 [Agent 协作开发文档](../development/agent-collaboration.md)。

本文中的 DSH 是 OpenDirector 调用的 Agent 执行程序。DSH 插件如何反向连接和管理 OpenDirector 实例，见 [OpenDirector 服务与 DSH 连接](runtime.zh-CN.md)。

## Runtime 与模型来源

Harness 指承担模型调用、工具执行和上下文管理的 Agent 执行程序；runtime 是 OpenDirector 对该程序的接入入口。

| Runtime | 执行程序 | 模型与认证来源 |
| --- | --- | --- |
| Default | 桌面版内置 Pi，独立 Python 包和源码版内置 OpenCode | OpenDirector 模型配置，经本地模型代理访问服务 |
| OpenCode CLI | opencode，优先 PATH，再查找常见 CLI 安装目录 | CLI 原生配置与模型目录 |
| Codex | 优先 PATH 中的 codex，再查找常见桌面版与 CLI 安装目录 | 原生认证与模型目录；隔离启动前解析所选模型或默认模型 |
| Claude Code | claude，优先 PATH，再查找常见 CLI 安装目录 | 原生认证、环境变量与初始化模型目录 |
| JiuwenSwarm | jiuwenswarm-process，优先 PATH，再查找常见 CLI 安装目录，通过 stdin/stdout JSONL 直接调用 | 本机 Jiuwen 模型目录、配置与环境变量 |
| DeepSeek Harness | dsh，优先 PATH，再查找常见 CLI 安装目录，以 acp profile 运行标准 JSON-RPC | CLI 原生 profile、模型目录与认证 |
| Pi | pi，优先 PATH，再查找 `~/.pi/agent/bin`，每轮一个 `--mode json` 进程读取原生 JSONL 事件流 | 本机 `~/.pi` 的 provider 认证、设置与模型目录 |
| Antigravity | agy，优先 PATH，再查找安装器使用的 `~/.gemini/bin`，每轮一个 `--input-format stream-json --output-format stream-json` 进程，提示从 stdin 输入 | 本机 agy 的账号登录、模型目录与全局设置 |
| WorkBuddy Code | codebuddy/cbc，优先 PATH，再查找 WorkBuddy 桌面应用内置 CLI 目录与 npm 全局等常见 CLI 安装目录，每轮一个 `-p --input-format stream-json --output-format stream-json --replay-user-messages` 进程，提示以 stream-json 用户消息写入 stdin | CLI 原生认证与模型目录（含推理档位） |

Default 与 OpenCode CLI 分别配置。外部 CLI 不读取 OpenDirector 保存的模型凭证。进程继承服务端环境，包括 PATH 和第三方 API 配置。

桌面版 Default 通过 Electron 的 Node.js 模式启动随包提供的 Pi。模型网关负责鉴权、模型选择与推理参数。每轮生成临时配置，使用本轮技能快照，关闭扩展、MCP 与自动发现。原生会话索引包含引擎标记。旧索引不匹配或 Pi 会话文件缺失时，从工程消息重建上下文。

外部 Pi 沿用用户自己的 `~/.pi` 认证与设置，因此命令行里不传模型凭证。它以 `--mode json --print` 在一次运行中输出 JSONL 事件，适配层读取 `session`、`message_update`、`message_end` 和 `agent_end`：增量只用于显示，完成的助手消息是正文依据，被重试的失败尝试不结束本轮，只有 `agent_end` 最后一条助手消息的错误才作为失败原因返回。pi 在 print/json 模式下不询问信任，启动时显式传 `--approve`；否则本工程的 `.agents/skills`、`AGENTS.md` 与 `.pi` 设置会被静默跳过。会话写入该工程的运行时作用域 `pi-sessions/native/`（旧工程遗留执行目录仍在工程内 `agent-runs/pi-sessions/native/`），续聊用 `--session-id` 复用同一执行目录，不写入用户全局会话列表。

Pi 的自动压缩由显式 `-e` 加载的 `pi_compaction.js` 扩展接管 `session_before_compact`：它通过 `ctx.modelRegistry.streamSimple(...).result()` 调用模型，不传推理档位以关闭思考，把已有摘要与新消息改写、压缩成一份新的检查点，省略被取代的细节；输出预算上限为 4096 个 token（模型上限更小时取模型值），输入字符预算由 `model.contextWindow` 扣除输出与提示开销后计算，并据此裁剪旧摘要、对话与自定义指令，按预算裁剪摘要及文件操作附录；缺少必要输入、调用失败、被截断或输出为空时返回 `undefined`，回退到 Pi 自带压缩。模型网关只根据 system/developer 消息是否以 Pi 摘要系统提示开头来识别压缩请求，避免普通对话误判，识别后关闭推理档位并把输出 token 上限限制为 4096 或客户端请求的更小值。适配层把 `compaction_start` 与 `compaction_end` 转成 `{type:"compaction", active, reason?}` 事件供聊天界面显示当前语言的压缩进度；threshold 压缩连续失败两次（无论错误文本是否变化）时以 HTTP 502、`code="pi_compaction_failed"` 停止本轮并提示新建对话或切换到上下文与输出上限更大的模型，成功或中止后清零失败计数，overflow 恢复行为保持不变。

English summary: Pi loads `pi_compaction.js` explicitly with `-e` to handle `session_before_compact`. It calls the model through `ctx.modelRegistry.streamSimple(...).result()`, omits the reasoning level so thinking stays off, rewrites and compresses the previous summary plus new messages into a fresh checkpoint, and drops superseded details. Output is capped at 4096 tokens (or the model limit when smaller); input character budgets are derived from `model.contextWindow` after reserving output and prompt overhead and clip the previous summary, conversation and custom instructions, with the summary and file-operation appendix clipped to the derived character budget. Missing inputs, errors, truncation or empty output return `undefined` and fall back to Pi's default compaction. The model gateway recognizes compaction requests only when a system or developer message starts with Pi's summarization system prompt, avoiding false matches in ordinary conversation quotes, and then disables reasoning and limits output tokens to 4096 or a smaller requested value. The adapter streams `compaction_start`/`compaction_end` as `{type:"compaction", active, reason?}` events for localized chat progress. Two consecutive threshold failures, regardless of changing error text, stop the turn with HTTP 502 `code="pi_compaction_failed"` and actionable guidance to start a new conversation or switch to a larger context/output model; a success or abort resets the failure count, and overflow recovery is unchanged.

Antigravity 沿用本机 agy 的账号登录，命令行里不传模型凭证。`-p` 不读 stdin，而完整的对话回放会超过 Windows 命令行长度上限，所以提示以一条 `{"event":"user"}` 的 stream-json 消息写入 stdin。CLI 没有系统提示参数，新会话把运行说明放在第一条消息里，续聊时不再重复。适配层把 `agent_response` 步骤的 `text_delta` 作为显示增量，以 `result.response` 为正文依据，只补出流里没有显示的部分。`result.status` 不是 `SUCCESS` 时本轮失败；headless 模式下被拒绝的工具会让 CLI 返回 `SUCCESS` 但 `response` 为空，并附带 `denied_actions`，这种情况同样判为失败并列出被拒绝的动作。续聊用 `--conversation` 复用同一执行目录；原生会话固定写在 `~/.gemini/antigravity-cli/conversations/`，被截断的工具输出写在 `~/.gemini/antigravity-cli/brain/<会话>/`；CLI 不提供改到工程目录的参数，因此会出现在用户的 agy 会话列表和全局历史中。续接前检查该会话文件，缺失时保留执行目录并以完整历史重新开始。agy 还会加载用户全局的 Skill、插件与 MCP 配置，CLI 没有按次关闭的参数。`agy models` 返回的均为自带推理档位后缀的具体模型 ID（含 `xhigh`）或不支持 `--effort` 的编排模型；对这类具体 ID 追加 `--effort` 会导致 `agy` 直接报错退出，因此适配层原样暴露模型列表并返回空 `efforts`，启动时不传 `--effort`。

会话保存 runtime、模型和推理强度，浏览器偏好用于辅助恢复选择。适配层不指定固定迭代轮数，沿用 harness 的预算和停止机制。

## 执行链路

```text
会话消息、素材引用、技能选择
              ↓
       Runtime 适配层
              ↓
 Harness 执行循环与原生工具
              ↓ Shell 调用 opendirector
         ToolGateway
              ↓
    共用业务命令与应用服务
              ↓
     工程回执与界面状态刷新
```

适配层为每轮在 `.opendirector/agent-work/<project-id>/<turn-id>/work/` 创建执行目录，启动 harness 并注入本轮 CLI 执行入口；旧工程已有的 `agent-runs/<turn-id>/work/` 仍可恢复。运行时目录按工程作用域隔离，复制工程不会继承或占用原工程的执行目录。子进程 cwd、PWD 和 ACP 工作区都指向运行时目录，内置 OpenCode 的 `XDG_CONFIG_HOME` 也指向该目录，不再写入工程。会话身份单独持久化，L2 对话与 `decisions.json` 仍留在工程内。每轮结束和服务启动时按保留策略回收：每个工程保留最近 20 轮，以及被本轮工程 `*-sessions/*/session.json` 引用的执行目录；会话引用无法读取、无法解析或顶层不是对象时跳过该工程本次回收；`agent-runs` 中的模型轨迹与 timing 一并按轮次回收，外部 Pi 的 `pi-sessions/native/` 会话文件（新会话位于运行时作用域，旧会话位于工程的 `agent-runs/pi-sessions/native/`）按文件头记录的 `cwd` 归属轮次，仅在所属轮次的工作目录已成功回收时清理，`agent-runs/conversations/`（旧工程的 `conversation.json`）、`decisions.json`、`*-sessions/*/session.json`、`assets/` 和 `commits/` 永不删除。回收结果写入 `.opendirector/agent-work/<project-id>/prune-state.json`；永久删除工程时删除它的运行时作用域，删除失败会记入 `.opendirector/agent-work/pending-removals.json` 并由下次启动重试（存在同标识的活工程时保留作用域），可恢复删除则保留运行时目录以便还原，无法读取的工程目录不会触发运行时清理。原生工具以执行目录为工作目录，通过继承的 PATH 查找 FFmpeg、ffprobe 等程序。

模型网关的单次请求上限为 48 MiB。适配层在构造本轮上下文后按 UTF-8 JSON 字节数检查预算，默认 8 MiB，可用 `OPENDIRECTOR_CONTEXT_BUDGET_BYTES` 调整，且不超过网关上限减 64 KiB 输出预留；8 MiB 在网关上限之下为 CLI 系统提示、工具输出和请求封装留出余量。超过预算时从最旧的完整轮次开始丢弃，并在最后一条用户消息前注明省略轮数；若注明后超出预算而最后一条用户消息本身可发送，则省略该注明；仅剩最后一条用户消息仍超限时，本轮以 `context_budget_exceeded` 中断，提示精简当前消息、移除部分附件或引用，或新建对话、清理已归档对话。预算统计（`bytes`、`tokensEstimate`、`omittedTurns`、`reserve`、`limit`）写入 `agent-runs/timing/<turn>.json` 的 `contextBudget`，成功、裁剪和预算失败的本轮都会记录；`reserve` 为 `auto` 模式下本轮记忆信封加 `\n\n` 分隔符经 `json.dumps(..., ensure_ascii=False)` 序列化后的 UTF-8 字节增量（扣除字符串两端引号 2 字节，口径与 `fit_context` 一致），`off`/`shadow` 为 0。

项目记忆 sidecar 位于工程内的 `memory/`（`records.jsonl`、`journal/<conversationId>.jsonl`、`state.json`、`events.jsonl`、`.lock`），由 `OPENDIRECTOR_MEMORY=off|shadow|auto` 控制，默认 `off`。`shadow`/`auto` 在回复保存成功后异步读取已完成回合的服务端确定性信号（模型偏好、发布素材、已答复决策、用户修订与显式“记住”），只写纯文本记录与 `AssetRef` 指针，不内联媒体字节，也不调用 LLM 抽取；`decisions.json` 仍是决策唯一事实源。`shadow` 只在 `events.jsonl` 记录 would-be 信封指标且上下文与 `off` 逐字节相同；`auto` 把 `<memory>` 信封注入最后一条用户消息前缀并计入 `reserve`，信封不写回会话存储。抽取任务有 8 秒超时，失败只记 `extract_error` 事件。`GET /api/creation/projects/{project_id}/memory` 只读查询并计算 `validity`/`configMismatch`，不创建目录、不持写锁、不进入事务或恢复流程，发布重命名期间只读解析待恢复记录并可重试；删除/抑制端点追加 `tombstone`/`suppressed` 版本并校验工程租约。`off` 下 GET 返回 `mode:'off'`，删除/抑制与会话删除为 no-op 且不触碰 `memory/`。`shadow`/`auto` 会话删除清理对应 journal 与状态游标，素材删除在下一完整回合对账时追加墓碑。records、journal 与 events 有界压缩，详细 schema 与规则见 [项目记忆 Sidecar](../development/agent-memory.md)。

业务入口使用 Typer CLI。Agent 每轮先运行一次 `opendirector capabilities`，取得全部业务命令及其必填字段，只有某个字段的结构不明确时才用 `opendirector COMMAND --help-field payload` 查看；系统提示和各 runtime 的本轮执行上下文共用同一句发现规则（`CLI_DISCOVERY`），不再提示逐个命令运行 `--help`。人在终端里仍可用 `opendirector --help` 和子命令的 `--help`。

工具记录的 `status` 表示这次调用本身的结果：一次状态查询或等待窗口在 job 仍未结束时正常返回，也是 `complete`。`job.status` 和 `canvas.status` 另外记录 `waitOutcome`（`kind`、`settled`、`satisfied`、`waitSeconds`、`until` 以及各 job 状态计数或画布项状态），用来区分等待窗口超时未满足（`waitSeconds > 0` 且未满足 `all`/`any` 条件）与已满足条件或零时长查询但返回时仍有任务在运行的情况。执行记录的进度"已完成"按工具调用本身是否成功返回计数；等待窗口未满足的记录显示为"未结束"并附标"N 次等待未结束"，已满足条件（如 `until=any` 已有任务终态）或 `waitSeconds=0` 查询但仍有任务运行的记录显示为"仍有任务运行"并附标"N 次返回时仍有任务运行"；没有 `waitOutcome` 的旧记录照常显示。查询、编辑及生成命令调用共用业务服务。Agent 通过受令牌保护的本轮连接继承工程范围、编辑会话、执行目录和操作回执；CLI 子进程退出不终止已接受的后台任务。普通终端通过现有 HTTP API 连接服务，写入申请独立编辑会话并遵守工程锁，查询不申请租约。`--session` 可使用已有授权会话。`--operation-id` 提供稳定修改身份，同身份相同输入重放返回原回执，不同输入拒绝。在 Agent 回合的 live 通道中，CLI 传入的 `--operation-id` UUID 直接作为命令 ID，因此同一条 live CLI 命令的相同输入重试会跨回合返回原回执；非 CLI 工具调用（以及格式无效的调用标识）仍按 `agent_command_id(turn_id, call_id)` 推导回合内身份。新回合可用 `receipt.get` 按该操作 UUID 查询原回执，旧的回合内推导回执仍可按原命令 ID 查询。HTTP CLI 的 `asset import` 记录 `asset.import`，live CLI 的 `asset import` 记录 `artifact.publish`；同一操作 UUID 在两者之间切换属于不同命令输入，必须以 409 `command_conflict` 拒绝，不得重放原回执或重复登记素材。

On the live Agent path, the CLI `--operation-id` UUID is used directly as the command ID, so identical retries of the same live CLI command replay across turns; non-CLI tool calls (and malformed CLI call IDs) keep the turn-scoped `agent_command_id(turn_id, call_id)` derivation. A later turn can query the original receipt by that operation UUID, while receipts created earlier with the turn-scoped derivation remain queryable by their original command ID. HTTP CLI `asset import` records `asset.import`, while live CLI `asset import` records `artifact.publish`; reusing the same operation UUID across them is different command input and must return 409 `command_conflict`, never replay the old receipt or duplicate the asset.

助手回复中以 Markdown 链接引用的工程内容在轮次结束时解析为稳定的 `canvasLinks`，随后与对话消息一起保存。记录保存原始目标、状态、稳定的节点/素材/工程 ID，以及解析结果中的类型、所需动作和歧义候选的显示元数据（标题与隐藏标记），不保存画布几何位置；移动、重命名或重新分组不会使旧链接失效；点击时按当前画布投影重新判断可见、隐藏或缺失，隐藏对象通过显式操作恢复显示，素材未放置时复用现有放置操作。链接格式与示例通过 `opendirector capabilities`、`project show --summary` 的 `canvasLinks` 字段和各 runtime 的共享提示提供；跨工程链接只携带目标工程和对象 ID，由用户显式打开目标工程。

Markdown links to project content resolve to stable `canvasLinks` when a turn finishes and are persisted with the assistant message. The record stores the original target, status, stable node/asset/project IDs, plus resolved kind/action and candidate display metadata (title and hidden flag) for choices, without canvas geometry, so moving, renaming or regrouping does not invalidate saved links; a click resolves the current canvas projection into visible, hidden or missing, reveals hidden items only through the explicit action, and reuses the existing placement operation for unplaced assets. Link format and examples are exposed by the `canvasLinks` field of `opendirector capabilities` and `project show --summary` and by the shared runtime instructions; cross-project links carry only the destination project and item IDs and open the destination only through the user's explicit action.

接受轮次时，服务端校验画布的工程会话，并为本轮签发独立的工程写入租约。运行期间服务端负责续租，画布关闭或断线后仍可执行本轮已授权的写入。运行结束或停止后释放租约。工程路径、对象锁和预期版本仍由共享业务服务校验，重新打开画布后用户可以继续编辑。

The server validates the canvas session when it accepts a turn and grants the turn its own project write lease. The server renews that lease while the turn runs, including after the canvas closes or disconnects, and releases it when the turn completes or stops. The shared services still check the project path, object locks and expected revisions. A reopened canvas can edit concurrently.

新文件通过 `opendirector asset import` 登记，再根据需要调用 `opendirector canvas add-material` 展示。发布回执、素材登记和画布展示分别表达，不以创建节点代替文件交付。

Agent 工具 `read` 按 `asset:<UUID>` 读取项目中的 DOCX。正文段落组成 `text`，正文表格按原顺序放在可选的 `tables` 中。`afterParagraph` 是表前正文段落数，含空段，不计段内换行。`rows` 按原顺序保留空格位和格内分段。引用时表、行、格均从 1 开始计数。合并、嵌套等复杂表格保留位置，`rows` 为 `null`，计入 `skippedTables`。可选的 `headings` 按正文顺序标出非空标题的 `level`（1–9）、段号和起始行。段落直接设置的大纲级别优先于 `Heading1`–`Heading9` 样式 ID，不解析样式继承。标题仅作场次线索。正文直接段落中的 DrawingML 内嵌和浮动图片按出现顺序列在可选的 `imageAnchors` 中。`paragraph` 为正文段号，`textLine` 为 `text` 中的行号，均从 1 开始。段内换行只增加行号。`contentRead` 为 `false`。不解析图片、外链、页眉、文本框或单元格中的插图。文件、内容类型清单和正文 XML 上限分别为 8 MiB、256 KiB 和 4 MiB。有标题定位、表格或插图定位时按整个 JSON 结果计算 UTF-8 字节，其余按正文计算，超过 64 KiB 时提示拆分。

The Agent reads a project DOCX with `read(asset:<UUID>)`. Body paragraphs form `text`. Optional `tables` follow source order. Each `afterParagraph` counts preceding body paragraphs, including empty ones. Line breaks within a paragraph do not affect this count. The `rows` array preserves empty cells and paragraph breaks within cells. Cite table, row and cell numbers starting at 1. Complex tables such as merged or nested tables retain their position with `rows` set to `null` and count toward `skippedTables`. Optional `headings` give each nonempty heading’s level (1–9), paragraph and starting line in source order. Explicit outline levels override style IDs `Heading1` through `Heading9`. The reader skips style inheritance. Check the text to identify scenes. Optional `imageAnchors` list inline and floating DrawingML pictures in direct body paragraphs in source order. Both `paragraph` and `textLine` in `text` start at 1. Breaks within a paragraph increment only the line. Every anchor has `contentRead` set to `false`. The reader skips image data, external links, headers, text boxes and pictures in cells. Limits are 8 MiB for the file, 256 KiB for the content types manifest and 4 MiB for the main XML. The 64 KiB UTF-8 limit applies to the full JSON result for documents with headings, tables or image anchors and to body text otherwise.

聊天窗口支持选择、拖放和移除 DOCX、XLSX、CSV 附件。浏览器按扩展名（不区分大小写）检查原件大小，Office 文档上限为 8 MiB，CSV 为 64 KiB。服务端在上传和读取时校验 Office 文档的包结构、内容类型、相关 XML 和输出大小。聊天附件上传携带 `X-Chat-Document: true`，CSV 在通用媒体识别前由读取工具共用的解析器校验，通过后标记为 `text/csv`，不影响普通素材库导入。旧的通用文件重新上传时须重新校验。Agent 通过本轮 `turnReferences` 的素材 ID 读取。上传与读取不创建画布节点、时间线或媒体任务，生成参考和项目素材提及入口仍拒绝 `file`。

Chat accepts DOCX, XLSX and CSV attachments through the picker or drag and drop. Users can remove them before sending. The browser checks extensions case-insensitively and caps Office files at 8 MiB and CSV at 64 KiB. The server checks Office package structure, content types, XML parts and output size at upload and read time. Chat uploads send `X-Chat-Document: true` for documents. CSV attachments use the read parser before media detection. Ordinary library imports are unchanged. Only validated uploads receive `text/csv`, so re-uploading a generic file triggers validation. The Agent reads the asset ID in the current turn’s `turnReferences`. Uploads and reads create no canvas items, timelines or media jobs. Generation references and project mentions still reject `file`.

对已登记的 XLSX，`read(asset:<UUID>)` 按工作簿顺序返回 `sheets`，跳过独立图表页。可见表的 `cells` 按原坐标索引，`merges` 列出合并区域。隐藏表仅返回名称和 `hidden: true`。公式只返回缓存值，`cached: null` 表示没有缓存。原件及 ZIP 解包总量各限 8 MiB，最多 1,024 项，单个读取的 XML 限 4 MiB，UTF-8 JSON 结果限 64 KiB。超限拒绝整次读取。

For registered XLSX assets, `read(asset:<UUID>)` returns `sheets` in workbook order, skipping standalone chart sheets. Visible sheets contain `cells` keyed by original address and a list of `merges`. Hidden sheets expose only their name and `hidden: true`. Formulas return their cached value only. `cached: null` means no cache. The file and total uncompressed size are each limited to 8 MiB, with up to 1,024 entries, 4 MiB per XML part read and 64 KiB of UTF-8 JSON output. Exceeding a limit fails the entire read.

对项目中已有的 UTF-8 CSV（可带 BOM），`read(asset:<UUID>)` 按原顺序返回 `records`，包含表头。`fields` 均为字符串，`startLine` 和 `endLine` 是从 1 开始的原文件行号，包含首尾。原件和 UTF-8 JSON 结果各限 64 KiB，超限时整次读取失败。

For an existing UTF-8 CSV asset (optional BOM), `read(asset:<UUID>)` returns `records` in source order, including the header. Each record has string `fields` and inclusive, one-based `startLine` and `endLine` in the original file. The file and UTF-8 JSON result each have a 64 KiB limit. Exceeding either fails the entire read.

## Skill 加载与媒体输入

技能发现范围包括工程和工作空间的 `.opendirector/skills/`，以及内置的 `packages/agent/skills/`。桌面版读取 SKILL.md 的 YAML 元数据，按工程、工作空间、内置的优先级处理同名技能。其他安装方式调用内置 OpenCode 的原生加载器；执行阶段将发现的技能复制到本轮目录，向所选 harness 提供目录和显式选择信息，由其加载正文与资源。

Default 将模型配置中的输入模态传入内置引擎。外部 harness 使用自身的模型能力配置。媒体引用和前端预览不直接构成模型视觉输入，实际观察能力取决于模型/API 以及原生工具传入的内容。

## 运行生命周期

Search citations keep their native markers in the original reply and trace. Completed Codex MCP web-search results supply validated source IDs, HTTP(S) URLs and titles through `sources` events; the conversation retains this metadata with the reply. The UI splits tool activities using raw text offsets before formatting prose citations as source links, and uses the same formatting for copying. Code examples remain literal. Missing sources and incomplete final markers have a localized fallback. For saved Codex replies without source metadata, queries derive it from the matching turn's project-local trace without rewriting the conversation; a bounded metadata cache is invalidated by trace modification time and size. Reading a trace never requests a model call.

同一工程的不同会话可以同时回复。打开历史会话先预览，选择「切换到此会话」后即可编辑草稿或发送消息。切换会话、关闭画布和断开事件流只会停止当前视图的订阅。回到会话时，客户端读取已保存的消息和草稿，并重新连接仍在运行的回合。协议 2 通过 `assistant_runs` 更新运行中的会话列表。运行状态变化或手动保存计划后，`changedConversationIds` 列出受影响的会话。只读预览只重读命中的会话，重连时重新读取当前会话。

普通消息发送后，如果浏览器没有收到确认，同一标签页会保留回合 ID 和请求摘要。原样重试时，客户端先检查会话，接回运行中的回复或读取已保存的结果。服务端未收到请求时沿用原 ID。修改请求或在确认后再次发送会创建新回合。

会话存储在 `agent-runs/conversations/` 下，分为四类责任文件：追加式消息流 `streams/<conversation_id>.jsonl`、小型状态 `state.json`（当前会话、活动回合、队列指针和删除墓碑）、摘要 `summaries.json`，以及按客户端隔离的草稿 `drafts/<conversation_id>/<client>.json`（旧版草稿迁移为 `default`，客户端保存自己的草稿后互不可见）。消息流只追加迁移、消息补丁和独立摘要块，不重写旧消息；删除会话把对应流和草稿移入 `archive/<conversation_id>/`，不重写其他会话的流。首次读取旧工程时把版本 1 的 `conversation.json` 或版本 2 的分文件会话转换为版本 3，并保留旧文件；转换失败返回 `conversation_migration_failed`。服务端先准备临时文件，在工程级写锁内发布并复查编辑权限；多文件发布先写 `publication.json` 撤销日志，未完成发布在下次打开时回滚，转换先写 `migration.json` 标记并在失败或中断后清理部分输出再从旧文件重试；崩溃可能留下的尾部半行在下次读取时忽略，下一次追加前截断。每次读取会以幂等方式把没有活跃执行链的 `streaming` 回复结算为 `interrupted`。

同一会话按顺序执行回复。运行期间仍可提交补充消息：`POST /assistant/messages` 在空闲时直接开始一轮，在运行中返回 202 并按 `queueSeq` 把消息排入投递队列，本轮结束后依次运行。`end` 事件带 `nextTurnId` 时事件流不关闭，客户端因此能在同一条连接上接着收到下一轮；断线重连用 `GET /turns/{turn_id}/events?after=<seq>` 从已收到的最后一帧续读；链已经推进到下一轮时，客户端手里上一轮的 turn id 同样能找到这条链，不必等页面刷新。排队消息立即出现在会话里并可读；停止时整条链一起停止，排队消息标记为 `cancelled` 并保留下来供用户重新发送。后续回合的模型上下文会排除这些已取消的消息及其引用。运行事件转换为回复正文和工具活动，保存到对应会话；原生事件与业务工具事件追加到 `agent-runs/<turn-id>.<runtime>.jsonl`。桌面版 Default 的新回复记录 `traceEngine: pi`，按轮次读取 Pi 和模型轨迹。未标记的 Default 回复沿用 OpenCode 轨迹。

Default 的模型网关在 `agent-runs/<turn-id>.model.jsonl` 记录实际转发的请求体，包括生效的系统消息、会话上下文、工具 Schema 与模型参数。请求 ID 关联上游 HTTP 状态、响应头等待耗时和传输错误。该文件仅供本地调试，创建权限为 `0600`，不记录 HTTP 鉴权头。回复片段、工具结果和 token 用量仍见原生轨迹。

显式停止只作用于指定会话的回复和排队消息。客户端在续读和停止请求中携带 `conversationId`。如果停止请求返回 `pending: true`，清理仍在进行，需等该会话释放后再发送。已提交的操作保留原有回执，已受理的远端生成任务需单独取消。

同一会话的执行链从接收请求到排队消息处理和在途写入收尾期间，持续持有跨进程文件锁。另一个 API 实例可以预览会话，但接管画布编辑权不会转移执行权。其他实例尝试启动、接续、确认、停止或删除正在执行的会话时，API 返回 `409 project_assistant_busy`。进程退出后，系统释放文件锁。读取会话和切换会话只展示状态，若进程在工程写入提交后、助手保存回执前退出，重开会话时会根据工程回执显示步骤结果。接续和确认请求取得执行权后才会保存恢复结果。提交答案返回的 `busy` 反映同一会话在所有实例中的执行状态。值为 `true` 时，答案已保存，客户端应等待当前回复结束再接续。

Conversations in the same project can run concurrently. Open the history list to preview another chat, then select **Open chat** to edit its draft or send a message. Switching chats or disconnecting detaches the viewer. Reopening restores the saved messages and draft and reconnects to any active reply. Protocol 2 reports running chats through `assistant_runs`. On run changes and manual plan saves, `changedConversationIds` lists the affected chats. A read-only preview reloads its chat when listed or on reconnect.

Until the browser confirms an ordinary send, the tab retains the turn ID and a digest of the request. An unchanged retry first checks the conversation and attaches to an active reply or restores a saved result. If the request never arrived, the retry uses the original ID. Changing the request or sending again after confirmation starts a new turn.

Conversation storage under `agent-runs/conversations/` has four responsibilities: an append-only message stream `streams/<conversation_id>.jsonl`, small state `state.json` (active chat, active turn, queue pointers and delete tombstones), summaries `summaries.json`, and drafts isolated per client in `drafts/<conversation_id>/<client>.json` (legacy drafts migrate to `default` and become isolated once a client saves its own draft). Streams append migration, message patch and independent summary blocks without rewriting old messages. Deleting a conversation moves its stream and drafts into `archive/<conversation_id>/` and leaves other streams untouched. The first read of a legacy project converts the version 1 `conversation.json` or version 2 split files to version 3 while preserving the old files; conversion failures return `conversation_migration_failed`. The service stages files, then publishes under a project-level write lock after rechecking the lease. Multi-file publication writes a `publication.json` undo journal first and rolls back an unfinished publication on the next open; conversion writes a `migration.json` marker and, after failure or interruption, cleans partial output and retries from the legacy source. A crash-truncated trailing line is ignored on read and removed before the next append. Reads settle chain-less `streaming` replies to `interrupted` idempotently.

Replies within a chat run in order. Include `conversationId` when following or stopping a turn. Stop applies to the selected chain and its queued messages. Cancelled messages remain in history for explicit resubmission. Later turns exclude their text and references from model context. A response with `pending: true` means cleanup is still in progress. Committed operations retain their receipts. Cancel accepted remote generation jobs separately.

A conversation holds an execution lock across API processes from admission through queued replies and the last in-flight write. A second API instance can preview the conversation. Taking over canvas editing does not transfer execution ownership. Another instance receives `409 project_assistant_busy` if it tries to start, resume, confirm, stop or delete a running conversation. The operating system releases the lock on process exit. Reading or switching conversations only displays task state. If a process exits after the project commits a write but before the assistant saves its receipt, reopening the conversation shows the step outcome from the project receipt. Resume and confirmation requests acquire ownership before persisting recovered state. The `busy` flag on a saved answer covers the same conversation across instances. When it is `true`, the answer is saved and the client should wait for the reply to finish before continuing.

停止原生 CLI 时，常规和强制终止都只等待有限时间。无法确认进程树已退出时，即使直接子进程随后退出，也将回复保存为 `interrupted`，保留已收到的文字和 `agent_cli_cleanup_failed`。会话可继续使用，重试前应先检查系统中是否仍有相关进程。

Normal and forced CLI shutdown both use bounded waits. If tree cleanup cannot be confirmed, the reply retains its partial text and records `interrupted` with `agent_cli_cleanup_failed`, even if a fallback stops the direct child. The conversation can continue. Check for surviving processes before retrying.

用户开始修订或直接调整草稿后，旧回合的完成、中断和停止通知都不能改变当前计划的确认状态。只有当前规划回合或获准接续、执行的片段可以推进任务。重开工程后仍按已保存的回合与计划版本判断。已派发的执行片段停止或中断时，立即撤销该回合的写入权限，已有回执继续用于对账。

English summary: Once the user starts a refinement or edits a draft, a late completion, interruption or stop from the previous turn cannot change the current plan’s approval state. The store checks the persisted turn and revision when finalizing the current planning turn or an authorized continuation or execution segment, including after reopening the project. Stopping or interrupting a dispatched execution turn revokes its permission to write immediately. Saved receipts remain available for reconciliation.

原生 CLI 的 stdout 不保证每行都是事件：它会在事件之间输出警告、横幅、纯文本错误或结构化日志。事件按各运行时自己的类型集合与必需字段识别，其余行按诊断记入本轮轨迹（截断到 2000 字符，并替换本轮任务令牌与 provider 密钥），本轮继续；失败信息里保留它的首行，按 200 字符截断；只有整轮没有任何可读事件才判为失败。失败的一轮在助手消息上同时保存解释文字和稳定的 `errorCode`：`agent_cli_login` 表示命令行凭据被拒绝，`agent_cli_exit` 表示进程退出并附带它自己的首行输出，`agent_cli_output_invalid` 表示只有不可读输出而没有事件。界面按当前显示语言重新渲染该代码，事后切换语言仍是同一句解释；原始输出留在轨迹与错误文本里供排查。

English summary: a native CLI line is not guaranteed to be an event. Events are recognized by each runtime's own type set and required fields; other lines are kept as diagnostics in the turn's trace, truncated to 2000 characters with the turn token and provider key redacted, and the turn continues; only a turn whose output holds no readable event fails. A failed turn stores both an explanatory text and a stable `errorCode` (`agent_cli_login` for a rejected CLI credential, `agent_cli_exit` for a process that exited, carrying its own first output line, and `agent_cli_output_invalid` for unreadable output only), so reopening the project still explains the failure. The UI renders that code in the language currently shown, and the raw output stays in the trace.

## 问答与计划状态存储

`DecisionStore` 在工程的 `agent-runs/decisions.json` 中原子保存任务、题组、答复回执和计划草稿。任务与题组关联原会话。题组的调用标识和输入指纹用于验证重放。`answer_saved` 表示已保存答案并分配接续标识，由执行层认领和启动接续。接续回合认领后才能继续保存计划或发起新题组，原题组的相同调用仍可重放回执。会话最新任务处于 `answer_saved` 时，带 `continue_existing=True` 的新 Ask 回合会另建任务，原答案和待接续标识仍归原任务。对于等待接续或重试的已保存答案，只有当前问题仍是同一题组，且记录的计划和引用素材版本仍匹配，才能重放。接续正在运行、已经完成或状态未知时，重复提交同一答案会返回已保存的回执。对可重放的回执提交不同答案会被拒绝。

`get_task` 按任务标识读取已保存的任务，`task_for_turn` 按原始回合或历史分段回合查找任务。工程不存在时，`get_task` 抛出 404 `ProjectError`，`task_for_turn` 返回 `None`。写入权限仍由当前阶段、计划版本和获准回合决定。引用素材不可用时，保存新题组及其附带的计划变更会被拒绝。读取、回答或重放当前待处理题组时，检查计划版本以及每个显式引用素材的版本。保存失效状态时，同时更新题组及其对应的任务关联。画布发布占用工程锁时，`public_state` 仍可从已提交的工程状态返回失效结果，持久化留到工程锁可用时处理。

Ask 或仅规划任务在正常规划流程中保存计划后进入 `waiting_confirmation`，普通 Auto 任务保持 `running`。保存计划时保留任务已有的仅规划要求，新版本清除对旧版本的确认。用户开始修订后，旧回合迟到的保存不能把旧草稿重新置为待确认。用户直接调整草稿后，原作者回合也不能覆盖这次编辑。对于未记录作者来源的旧版多次修订草稿，可以开启新回合继续调整。当前修订回合，以及正在接续或执行的获准回合，可以保存草稿。

用户调整计划时，可用 `retainStepIds` 指定当前 `planRevision` 中无需重做的步骤。选中的步骤须在新旧计划中按内容和类型唯一对应，且执行证据允许沿用原操作标识。传空列表表示新版采用新的操作标识。自动沿用原操作标识要求计划说明和已有步骤的顺序、内容及类型一致。普通 Auto 正在运行时，可以在这些步骤后追加不同的步骤，保留已有操作标识并继续运行。用户也可明确选择沿用哪些步骤，调整后的普通 Auto 仍处于运行状态。Markdown 和结构化计划中的步骤重排都可能改变写入输入，例如将设置修改移到写入之前。修订若会丢失已执行写入的操作标识，用户须在当前版本明确选择。

用户移除已执行的写入步骤后，原回执继续保存在执行记录中。有成功的业务写入回执无法匹配当前步骤时，保存包含写入步骤的新版本须由用户在当前版本明确选择，即使新旧计划内容一致。原样重放保存请求可返回当前版本。读取、检查和可重试的拒绝记录不触发该要求。待核对的写入必须保留原操作标识，无法保留时需先核对执行结果。若待核对的写入没有对应的当前步骤，包含写入步骤的新版也须等到核对完成。执行层在派发写入前校验当前版本的确认及执行回合。

执行中的 Ask 回合可用 `ask_user` 暂停并提出问题。仅提问时保留步骤操作标识和原有回执，撤销执行确认。已完成但脱离当前计划的回执允许这次暂停，实际改版仍需确认保留或重做的步骤。已匹配步骤的待核对写入随暂停保留，未匹配的待核对写入仍阻止含写入步骤的新版。等待回答时，工具网关拒绝 `plan save` 及其他后续工具调用。重放已答复或失效的问题返回已保存的状态，只有待回答的题组触发 Runtime 暂停和 `decision` 事件。

已开启计划修订回合时，明确选择须通过 `expectedTurnId` 指向当前 `latestTurnId`。答复已保存或正在接续时，明确选择须绑定当前计划版本，并通过 `expectedTurnId` 指向 `pendingContinuationId`。存储层校验依赖版本，保留原答案回执、完成该次答复接续，并把新版置为待确认。旧接续不能再写计划。

调整时可通过 `steps` 提交有序的结构化步骤，使用与 `update_plan` 相同的内容和类型字段。这可保留 `read` 和 `inspection` 类型。仅提交 `steps` 时沿用现有计划说明。使用 `prompt` 提交 Markdown 时，列表条目按写入步骤解析。

English summary: `DecisionStore` atomically saves conversation-bound tasks, question groups, answer receipts and drafts in `agent-runs/decisions.json`. In `answer_saved`, the continuation must be claimed before it can save a plan or ask a new question. Replaying the original question call still returns its receipt. When the conversation's latest task is `answer_saved`, a new Ask turn with `continue_existing=True` starts a separate task and leaves the saved answer and pending continuation on the original task. Saving a new question group and its accompanying plan changes requires all referenced assets to be available. Reading, answering or replaying the current pending question checks the plan version and the recorded version of every explicitly referenced asset. Invalidation is saved with the corresponding task links. Running, completed or unknown continuations can still replay the same answer and reject a different one. For a missing project, `get_task` raises a 404 `ProjectError` and `task_for_turn` returns `None`. Saving an Ask or plan-only draft normally moves it to `waiting_confirmation`, while plain Auto stays `running`. Each revision clears approval. The current authorized turn can save drafts, and refinement or a direct user edit revokes the old turn's draft authority. Legacy multi-revision drafts without an author marker can be refined in a new turn.

In a user adjustment, `retainStepIds` selects steps from the current `planRevision` with execution evidence and a unique match by content and kind. An empty list explicitly starts the new revision with fresh operation IDs. Automatic reuse requires the same summary and the same ordered contents and kinds for the existing steps. Plain Auto can append distinct steps after that unchanged prefix and keep running with the original operation IDs. A user adjustment with an explicit selection also keeps a plain Auto task running. A reorder in Markdown or structured steps can change a write's input, for example by moving a settings change before the write. When a revision would discard an executed write's operation ID, the user must make an explicit selection for the current revision.

After a user removes an executed write step, its receipt remains in the execution journal. If a successful business write receipt has no matching current step, a new revision containing a write requires an explicit selection for the current revision, even when the draft contents match. An exact save replay can return the current revision. Read and inspection results and retryable rejections do not trigger this requirement. An unresolved write must keep its operation ID or be reconciled before the revision can detach it. An unmatched unresolved write must also be reconciled before saving a new revision containing a write. The execution layer checks approval of the current revision and its bound execution turn before dispatching writes.

An executing Ask turn can pause with `ask_user`. A question without a proposed plan preserves step operation IDs and receipts and revokes execution approval. Detached receipts for completed writes allow this pause. A later plan update still requires the user to choose which steps to retain or rerun. A pause carries unresolved writes that match a current step. Unmatched unresolved writes still block a new revision containing a write. While waiting for the answer, the gateway rejects `plan save` and other follow-up tool calls. Replaying an answered or invalidated question returns its saved status. Only a question awaiting an answer pauses the runtime and emits a `decision` event.

An explicit selection during a planning refinement must set `expectedTurnId` to the current `latestTurnId`. While an answer is saved or resuming, the selection must bind the current plan revision and set `expectedTurnId` to `pendingContinuationId`. The store verifies the recorded dependencies, preserves the answer receipt, completes that continuation, and saves the new revision for confirmation. The old continuation loses plan-save authority.

An adjustment can provide ordered `steps` with the same content and kind fields as `update_plan`, preserving `read` and `inspection` kinds. Providing `steps` alone keeps the current plan summary. When the adjustment uses `prompt` for Markdown, list items are interpreted as write steps.

## 计划执行协议

`opendirector plan save` 和 `update_plan` 共用计划写入规则。普通 Auto，包括 Antigravity，保存计划后可在同一轮按既有规则继续写入。Ask 的写入必须来自当前获准执行回合。仅规划任务保存后保留 `planOnly`，不能执行。发起、停止、发布媒体工具任务以及提交动效编辑或发布前，都按持久化任务校验执行授权。CLI 调用保存成功时，Runtime 通过 `task` 事件发送当前任务快照。

显式传入 `stepOperationId` 的工具回执可关联对应的读写步骤。网关先校验聊天引用归属，再派发读取。只有成功读取才能完成读步骤。写入步骤根据业务回执及关联 Job 或媒体工具任务的状态推进。普通 Auto 只为显式匹配的写步骤保存派发记录。若业务已提交但 Agent 回执丢失，重开后首次读取会核对业务记录并更新步骤。普通 Auto 的任务阶段记录回合生命周期。回合结束或停止后，读取任务状态仍会根据持久化结果更新显式关联的异步步骤，不会恢复写权限。工具任务的入队回执只表示接受，完成状态从同一个任务的耐久日志恢复。媒体任务明确拒绝且未写入时，沿用原操作标识和输入可以重试。动效编辑和发布通过共享工程回执更新步骤，只有素材登记回执时仍须核对最终发布。`plan complete-step` 用来记录检查步骤的结果。对读写步骤调用时，工具返回 `422 plan_step_kind_mismatch`。确认重试和恢复沿用已保存的执行标识。参数校验在绑定输入前失败时可用原标识纠正，已绑定输入的操作只能按原输入重试，暂不能确定结果时先核对回执。

English summary: `opendirector plan save` and `update_plan` share the save contract. Plain Auto, including Antigravity, can keep writing in the same turn under the usual project rules after saving a plan. Ask writes require the authorized turn and revision. A plan-only task retains `planOnly` and cannot execute. Media task submission, cancellation and publication, as well as Motion edits and publication, check persisted write authority before dispatch. Runtimes emit a `task` snapshot when the CLI saves a plan. An explicit `stepOperationId` links read and write receipts to the corresponding step. The gateway validates chat reference ownership before the read. A successful read receipt completes a read step. Business receipts and their jobs or media tasks drive write progress. Plain Auto journals dispatch only for explicitly matched write steps. If the Agent receipt is lost after a business commit, the first state read after reopening reconciles the durable record and refreshes the step. The Auto task stage tracks the turn. Even after the turn finishes or stops, reading task state refreshes explicitly linked asynchronous steps from durable results without restoring write authority. A queued media receipt records acceptance. Completion and restart recovery follow the same durable media task ledger. A media mutation that was explicitly rejected before any write can retry with the original operation ID and input. Motion edits and publication use project receipts to update their steps. A registered render asset alone leaves final publication pending reconciliation. `plan complete-step` records inspection results. It returns `422 plan_step_kind_mismatch` for read and write steps. Retries can correct inputs before binding. After binding, retry with the original inputs. Verify the receipt before repeating an operation with an uncertain outcome.

`workshop run` 不带 `--file` 时可用全局 `--operation-id` 关联读取步骤。写入使用请求文件中独立的 `operationId`。写入时两个标识都不能复用计划步骤标识，异步动作获接受时不会自动完成步骤。

For a `workshop run` read without `--file`, use the global `--operation-id` to link a read step. Writes use an independent `operationId` in the request file. Neither ID may reuse a plan step ID for a write. Accepting an asynchronous action does not complete a step.

## Agent 来源追溯

Agent 的 `generation.submit` 接受任务时，把本轮标识和工具调用标识写入 Job 自身：

| 字段 | 含义 |
| --- | --- |
| `agentRunId` | 提交该任务的 Agent 轮次（turn）ID |
| `agentCallId` | 该轮内的工具调用 ID，CLI 调用形如 `cli:<operation UUID>` |

两个字段同时存在或同时缺失，缺失时不出现在序列化结果中，旧数据的序列化不变。命令 ID 也是幂等键：CLI 调用的 `agentCallId` 形如 `cli:<operation UUID>` 时直接使用该操作 UUID，跨回合重放保持一致；其余调用仍由 `agent_command_id(agentRunId, agentCallId)`（即 UUID5）推导。Command 本身没有新增字段，指纹和幂等规则不变。来源与 Job、回执、快照、事件在同一次提交中落盘，经提交日志恢复后仍在。`job.cancel`、`job.recover` 不改写来源。

两个方向的查询都只读取已提交的工程数据，不读取 Agent 轨迹：

- Job → 轮次：`job.get` 或工程快照中的 `agentRunId`、`agentCallId`。
- 轮次 → Job：`GET /api/creation/projects/{project_id}/assistant/turns/{turn_id}/jobs`，返回该轮提交的 Job（按创建时间、ID 排序）：`jobId`、`callId`、`commandId`、`status`、`phase`、`recovery`、`resumeAllowed`、`cancelRequested`、`remoteCancellation`、`errorDetails`、`asset`、`adopted`。工程不存在按既有错误语义返回 404；轮次没有任务返回空列表。该路由与轨迹路由一样不申请编辑会话，不执行、不重放命令，也不启动 Provider。

兼容性：

- 此前创建的 Job 没有来源，只能通过 Agent 轨迹追溯；不回填。
- 旧工程在新版本中可正常打开。
- 含来源字段的工程不能被更早的 OpenDirector 版本打开：Job 模型禁止未知字段，旧版会以存储不可用拒绝该工程。项目格式没有版本号或降级机制，按 [AGENTS.md](../../AGENTS.md) 的约定不静默忽略字段，也不提供兼容层。需要回退版本时，先备份工程目录。
- Agent 轨迹是调试文件，不是业务事实来源，删除它不影响上述查询。

English summary: a Job created by an Agent `generation.submit` records `agentRunId` (turn) and `agentCallId` (tool call), both or neither, and omits them when absent so existing jobs serialize unchanged. The command ID is also the idempotency key: CLI calls (`cli:<operation UUID>`) use the operation UUID directly so cross-turn retries replay, while other calls still derive `uuid5(run id, call id)`; no Command field was added. Job to turn uses `job.get` or the snapshot. Turn to jobs uses the read-only `GET .../assistant/turns/{turn_id}/jobs`, which reads the committed snapshot, needs no editing session, never replays a command and does not read the Agent trace. Jobs created before this change have no origin and remain traceable only through the trace. Older OpenDirector builds reject a project containing these fields because Job forbids unknown fields; the project format has no version or downgrade mechanism, so back up a project before opening it with an older build.

## 原生工具权限

| Harness | 执行约束 |
| --- | --- |
| OpenCode | 工具权限配置开放 Shell、文件读取、已发现技能和业务 CLI |
| Codex | workspace-write 沙箱，开放 Shell 和业务 CLI |
| Claude Code | 明确允许 Skill、Bash、Read 和业务 CLI |
| JiuwenSwarm | 明确允许 skill_tool、list_skill、read_file、bash 和业务 CLI |
| DeepSeek Harness | 沿用原生工具与权限；Skill 限于本轮快照，业务操作通过 Shell 调用 opendirector，未承接的审批不自动批准 |
| 桌面版 Default | 内置 Pi 使用 read 和系统 Shell，Windows 使用 PowerShell，业务操作经 opendirector CLI 校验 |
| 外部 Pi | `--approve --tools read,bash,write,edit`：只读、Shell 和文件编辑；Skill 与 `AGENTS.md` 由原生加载器从本轮目录读取，业务操作通过 Shell 调用 opendirector |
| Antigravity | `--settings` 仅本次生效：固定 `agentMode` 为默认模式、开启终端沙箱并使用 `proceed-in-sandbox`，命令在沙箱内自动运行；沙箱会拦截 opendirector 连接本地应用的 socket，因此只允许 `command(opendirector)` 在沙箱外运行。另允许 `read_file(*)` 和写入本轮执行目录，拒绝 `execute_url(*)`、`download_url(*)`；其他命令申请离开沙箱或其余需审批的动作在 headless 模式下自动拒绝，不使用 `--dangerously-skip-permissions`。用户全局设置可能启用 auto 模式（v1.5.7 起默认），该模式会自行判断沙箱外命令，所以按次固定模式。Skill 由原生加载器从本轮目录的 `.agents/skills` 读取，业务操作通过 Shell 调用 opendirector |
| WorkBuddy Code | 权限模式固定为 `dontAsk`，明确允许 Skill、Read、ViewImage、Shell 与业务 CLI；Shell 工具名在 Windows 为 PowerShell、其余平台为 Bash；按轮固定，不继承用户全局设置。就绪探针用 `--max-turns 0` 的零模型调用 headless 启动，未登录时按门禁文本判 `needs_login` |

Antigravity 的上述策略只在 macOS 上用已登录的 agy 验证过；Linux 与 Windows 上 agy 是否按该策略执行沙箱尚未验证，目前不承诺这两个平台的支持。

工具允许列表与操作系统沙箱提供不同约束。业务工具独立校验工程范围和输入；原生文件访问权限不授予直接改写工程存储的业务权限。

Windows 上的 Codex 启动显式设置 `windows.sandbox="elevated"`，避免隔离启动忽略用户配置后，`workspace-write` 降为只读并拦截 Shell。保留沙箱约束，不绕过审批或沙箱。PowerShell 使用 `Get-Command opendirector` 发现 CLI，POSIX Shell 使用 `command -v opendirector`。

OpenDirector 独立启动 Codex CLI 时不继承 Codex 桌面版的注册运行时标记。否则，即使模型能回复，独立 CLI 启动 PowerShell 时仍可能被注册运行时拒绝。此处理只作用于 Codex 子进程，仍使用 Windows 沙箱。

When launching the standalone Codex CLI, OpenDirector drops Desktop's registered-runtime markers from that child process. A model reply can succeed even when the inherited markers prevent PowerShell from starting. The Windows sandbox remains in use.

On Windows, Codex explicitly sets `windows.sandbox="elevated"` so ignoring user configuration does not downgrade `workspace-write` to read-only and block Shell execution. Sandbox restrictions remain enabled. Discover the CLI with `Get-Command opendirector` in PowerShell or `command -v opendirector` in POSIX shells.

CLI 通过环境变量中的本轮本地 Socket 地址连接业务网关，不使用连接令牌或凭据文件。网关继续校验工程范围、轮次生命周期及业务输入。

## 对话轨迹页 / Conversation trace page

轨迹页 `/?traceProject=…&conversation=…&turn=…` 在一页内按顺序列出一个对话的全部已执行轮次，每轮可独立展开，展开时才读取该轮日志与关联 Job；“下载原始轨迹”是用户显式触发的例外，见下。轮次索引来自只读接口 `GET .../assistant/conversations/{conversation_id}/trace`，它解析当前对话、已归档对话和 `reusedCreateIds` 别名，只返回轮次元数据（序号、用户输入摘要、运行时、状态），不读取日志正文，不激活对话，不获取编辑租约。轮次由持久化的身份关系确定：用户消息与 id 为 `uuid5(用户消息 id, 'assistant')` 的助手消息成对才算已执行的一轮；没有该助手记录的用户消息（例如排队中、未执行）不出现。每轮使用自己记录的运行时选择日志源和解析器，Default 还显示模型原始请求。`GET .../traces/{turn_id}/conversation` 供旧的单轮链接查找所属对话；找不到时保持原单轮页面。

English summary: the trace page lists every executed turn of a conversation, expanded one at a time, and reads a turn's logs and linked Jobs only when it is opened; the user-triggered original trace download is the one exception (below). The turn index comes from the read-only `GET .../assistant/conversations/{conversation_id}/trace`, which resolves current, archived and aliased (`reusedCreateIds`) conversation ids and returns metadata only (number, input summary, runtime, status). It never reads log bodies, activates a conversation or takes a lease. A turn is a user message paired with the assistant message whose id is `uuid5(user id, 'assistant')`, so queued or never executed user messages are not listed. Each turn uses its own recorded runtime for the log source and parser, and raw model requests are offered for the Default runtime. `GET .../traces/{turn_id}/conversation` lets old single-turn links find their conversation; when none is found the single-turn page remains.

轨迹浏览使用 `GET .../traces/{turn_id}/{source}?cursor=…` 按字节读取追加日志。空游标从头开始，之后使用响应返回的游标；每个响应最多读取 512 KiB。浏览器跨响应保留未完成的 UTF-8 和 JSONL 记录，并增量合并同一消息或工具调用。回合结束后，浏览器读完剩余字节即停止轮询。无游标的同一路径继续提供原始文件。

The trace viewer reads append-only log bytes from `GET .../traces/{turn_id}/{source}?cursor=…`. An empty cursor starts at the beginning, and each response returns the next cursor and at most 512 KiB. The browser carries incomplete UTF-8 and JSONL records across responses and merges updates to the same message or tool call. It stops polling after the turn ends and the remaining bytes have been read. The same route serves the original file when the cursor is omitted.

### 原始轨迹归档 / Original trace archive

“下载原始轨迹”由前端读取原始文件并生成，复用 `src/canvas/zipArchive.ts` 的 `createZip()`（`compress: false`，保留原始字节）与 `downloadFile()`。流程：先重新请求 `GET .../conversations/{conversation_id}/trace`，任何轮次为 `streaming` 即拒绝；随后对每轮按其运行时逐个请求 `GET .../traces/{turn_id}/{source}`（404 记为 `missing`，其他非 2xx、超时、响应提前结束一律失败），读完后再次校验轮次状态，不一致则失败。除超限被省略外，任何失败都不产出 ZIP。因此归档是逐来源读取的结果，不是跨文件原子快照，`manifest.json` 的 `snapshot` 字段如实说明。容量上限为 64 MiB，含每个条目的本地头、中央目录项、结束记录和 manifest，没有单文件上限。放不下剩余额度的来源整体省略（响应声明的长度超限时不读取正文，否则读到超限即取消），在 `manifest.json` 记为 `status: "omitted"`、`reason: "exceeds-remaining-budget"`，并给出原始字节数 `bytes`（响应没有长度时只给已读到的下限 `bytesAtLeast`）；其余来源照常打包，页面在下载后列出被省略的轮次、来源与大小。manifest 自身也计入额度，放不下时从最大的已打包来源开始改为省略，直到放下；只有 manifest 单独也放不下才失败。每个请求和整个导出都有超时，用户可取消，读取流在失败、超限、取消时被取消并释放。内容不脱敏，`model.jsonl` 原样包含（内联 base64 媒体除外，见下）；`manifest.json` 区分 Job 为空（`jobs: []`）与查询失败（`jobs: null`、`jobsStatus: "unavailable"`）。

English summary: the download reads original files and builds the archive in the frontend, reusing `createZip()` (`compress: false`, original bytes) and `downloadFile()`. It re-fetches the conversation trace index and refuses when any turn is `streaming`, reads each source sequentially (404 becomes `missing`; any other non-2xx, timeout or early end fails), then re-checks turn status and fails on any difference. No failure produces a ZIP (an oversized source is not a failure, see below), and the archive is explicitly a per-source read, not an atomic snapshot across files (`manifest.json` says so). The 64 MiB cap covers raw bytes plus ZIP headers, central directory, end record and manifest; there is no per-file cap. A source that does not fit the remaining budget is left out whole (not read at all when its declared length is over the budget, otherwise cancelled as soon as it overruns) and recorded in `manifest.json` as `status: "omitted"`, `reason: "exceeds-remaining-budget"` with its original size `bytes` (only the lower bound `bytesAtLeast` when the response has no length); every other source is packed as usual and, after the download, the page lists the omitted turns, sources and sizes. The manifest counts against the budget too: if it does not fit, the largest packed sources are switched to omitted until it does, and the export fails only when the manifest alone cannot fit. Requests and the whole export are time-bounded, the user can cancel, and streams are cancelled and released on failure, overrun or cancel. Content is not redacted (`model.jsonl` included). The manifest separates no linked Jobs (`jobs: []`) from a failed lookup (`jobs: null`, `jobsStatus: "unavailable"`).

`model.jsonl` 的 `model.request` 记录写入前，请求体里所有 `data:<mime>;base64,…` 内联媒体会被替换为 `[omitted inline media: mime=… bytes=… sha256=…]`（字节数与哈希针对解码后的内容）。多轮工具读图时，每次请求都会重发此前全部图片，完整记录会使单轮轨迹随图片数量近似二次增长并超过归档上限；摘要保留文本、工具定义与工具参数。该替换只作用于写入轨迹的副本，发给模型的请求不变。此变更前写成的旧轨迹仍包含完整图片。

English summary: before a `model.request` record is written to `model.jsonl`, every inline `data:<mime>;base64,…` media string in the request body is replaced by `[omitted inline media: mime=… bytes=… sha256=…]` (size and hash of the decoded content). Each request resends all earlier images, so full records made one turn's trace grow roughly quadratically with the number of images read and exceed the archive limit; the summary keeps text, tool definitions and tool arguments. Only the traced copy is changed; the request sent to the model is not. Traces written before this change still contain the full images.
