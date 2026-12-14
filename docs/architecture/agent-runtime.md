# Agent 运行机制

本文描述 runtime 适配、技能发现和单次运行的实现机制。业务分层与公共语义见 [统一项目架构](unified-project.md#agent-runtime-与业务执行)，需求与验收见 [Agent 协作开发文档](../development/agent-collaboration.md)。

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

Default 与 OpenCode CLI 分别配置。外部 CLI 不读取 OpenDirector 保存的模型凭证。进程继承服务端环境，包括 PATH 和第三方 API 配置。

桌面版 Default 通过 Electron 的 Node.js 模式启动随包提供的 Pi。模型网关负责鉴权、模型选择与推理参数。每轮生成临时配置，使用本轮技能快照，关闭扩展、MCP 与自动发现。原生会话索引包含引擎标记。旧索引不匹配或 Pi 会话文件缺失时，从工程消息重建上下文。

外部 Pi 沿用用户自己的 `~/.pi` 认证与设置，因此命令行里不传模型凭证。它以 `--mode json --print` 在一次运行中输出 JSONL 事件，适配层读取 `session`、`message_update`、`message_end` 和 `agent_end`：增量只用于显示，完成的助手消息是正文依据，被重试的失败尝试不结束本轮，只有 `agent_end` 最后一条助手消息的错误才作为失败原因返回。pi 在 print/json 模式下不询问信任，启动时显式传 `--approve`；否则本工程的 `.agents/skills`、`AGENTS.md` 与 `.pi` 设置会被静默跳过。会话写入工程内的 `agent-runs/pi-sessions/native/`，续聊用 `--session-id` 复用同一执行目录，不写入用户全局会话列表。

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

适配层为每轮创建 `agent-runs/<turn-id>/work/`，启动 harness 并注入本轮 CLI 执行入口。子进程 cwd、PWD 和 ACP 工作区始终指向本轮执行目录；会话身份单独持久化。原生工具以此目录为工作目录，通过继承的 PATH 查找 FFmpeg、ffprobe 等程序。

业务入口使用 Typer CLI。Agent 每轮先运行一次 `opendirector capabilities`，取得全部业务命令及其必填字段，只有某个字段的结构不明确时才用 `opendirector COMMAND --help-field payload` 查看；系统提示和各 runtime 的本轮执行上下文共用同一句发现规则（`CLI_DISCOVERY`），不再提示逐个命令运行 `--help`。人在终端里仍可用 `opendirector --help` 和子命令的 `--help`。

工具记录的 `status` 表示这次调用本身的结果：一次状态查询或等待窗口在 job 仍未结束时正常返回，也是 `complete`。`job.status` 和 `canvas.status` 另外记录 `waitOutcome`（`kind`、`settled`、`satisfied`、`waitSeconds`、`until` 以及各 job 状态计数或画布项状态），用来区分等待窗口超时未满足（`waitSeconds > 0` 且未满足 `all`/`any` 条件）与已满足条件或零时长查询但返回时仍有任务在运行的情况。执行记录的进度"已完成"按工具调用本身是否成功返回计数；等待窗口未满足的记录显示为"未结束"并附标"N 次等待未结束"，已满足条件（如 `until=any` 已有任务终态）或 `waitSeconds=0` 查询但仍有任务运行的记录显示为"仍有任务运行"并附标"N 次返回时仍有任务运行"；没有 `waitOutcome` 的旧记录照常显示。查询、编辑及生成命令调用共用业务服务。Agent 通过受令牌保护的本轮连接继承工程范围、编辑会话、执行目录和操作回执；CLI 子进程退出不终止已接受的后台任务。普通终端通过现有 HTTP API 连接服务，写入申请独立编辑会话并遵守工程锁，查询不申请租约。`--session` 可使用已有授权会话。`--operation-id` 提供稳定修改身份，同身份相同输入重放返回原回执，不同输入拒绝。

接受轮次时，服务端校验画布的工程会话，并为本轮签发独立的工程写入租约。运行期间服务端负责续租，画布关闭或断线后仍可执行本轮已授权的写入。运行结束或停止后释放租约。工程路径、对象锁和预期版本仍由共享业务服务校验，重新打开画布后用户可以继续编辑。

The server validates the canvas session when it accepts a turn and grants the turn its own project write lease. The server renews that lease while the turn runs, including after the canvas closes or disconnects, and releases it when the turn completes or stops. The shared services still check the project path, object locks and expected revisions. A reopened canvas can edit concurrently.

新文件通过 `opendirector asset import` 登记，再根据需要调用 `opendirector canvas add-material` 展示。发布回执、素材登记和画布展示分别表达，不以创建节点代替文件交付。

## Skill 加载与媒体输入

技能发现范围包括工程和工作空间的 `.opendirector/skills/`，以及内置的 `packages/agent/skills/`。桌面版读取 SKILL.md 的 YAML 元数据，按工程、工作空间、内置的优先级处理同名技能。其他安装方式调用内置 OpenCode 的原生加载器；执行阶段将发现的技能复制到本轮目录，向所选 harness 提供目录和显式选择信息，由其加载正文与资源。

Default 将模型配置中的输入模态传入内置引擎。外部 harness 使用自身的模型能力配置。媒体引用和前端预览不直接构成模型视觉输入，实际观察能力取决于模型/API 以及原生工具传入的内容。

## 运行生命周期

Search citations keep their native markers in the original reply and trace. Completed Codex MCP web-search results supply validated source IDs, HTTP(S) URLs and titles through `sources` events; the conversation retains this metadata with the reply. The UI splits tool activities using raw text offsets before formatting prose citations as source links, and uses the same formatting for copying. Code examples remain literal. Missing sources and incomplete final markers have a localized fallback. For saved Codex replies without source metadata, queries derive it from the matching turn's project-local trace without rewriting the conversation; a bounded metadata cache is invalidated by trace modification time and size. Reading a trace never requests a model call.

同一工程同时只执行一个回复。运行期间仍可提交补充消息：`POST /assistant/messages` 在空闲时直接开始一轮，在运行中返回 202 并按 `queueSeq` 把消息排入投递队列，本轮结束后依次运行。`end` 事件带 `nextTurnId` 时事件流不关闭，客户端因此能在同一条连接上接着收到下一轮；断线重连用 `GET /turns/{turn_id}/events?after=<seq>` 从已收到的最后一帧续读；链已经推进到下一轮时，客户端手里上一轮的 turn id 同样能找到这条链，不必等页面刷新。排队消息立即出现在会话里并可读；停止时整条链一起停止，排队消息标记为 `cancelled` 并保留下来供用户重新发送。运行事件转换为回复正文和工具活动，保存到对应会话；原生事件与业务工具事件追加到 `agent-runs/<turn-id>.<runtime>.jsonl`。桌面版 Default 的新回复记录 `traceEngine: pi`，按轮次读取 Pi 和模型轨迹。未标记的 Default 回复沿用 OpenCode 轨迹。

Default 的模型网关在 `agent-runs/<turn-id>.model.jsonl` 记录实际转发的请求体，包括生效的系统消息、会话上下文、工具 Schema 与模型参数。请求 ID 关联上游 HTTP 状态、响应头等待耗时和传输错误。该文件仅供本地调试，创建权限为 `0600`，不记录 HTTP 鉴权头。回复片段、工具结果和 token 用量仍见原生轨迹。

停止或流连接断开时，适配层终止进程组，Gateway 关闭新调用入口并等待已接受操作结束；API 保存部分回复并释放运行占用。业务操作以各自回执确认，远端生成任务仍通过任务取消命令处理。

原生 CLI 的 stdout 不保证每行都是事件：它会在事件之间输出警告、横幅、纯文本错误或结构化日志。事件按各运行时自己的类型集合与必需字段识别，其余行按诊断记入本轮轨迹（截断到 2000 字符，并替换本轮任务令牌与 provider 密钥），本轮继续；失败信息里保留它的首行，按 200 字符截断；只有整轮没有任何可读事件才判为失败。失败的一轮在助手消息上同时保存解释文字和稳定的 `errorCode`：`agent_cli_login` 表示命令行凭据被拒绝，`agent_cli_exit` 表示进程退出并附带它自己的首行输出，`agent_cli_output_invalid` 表示只有不可读输出而没有事件。界面按当前显示语言重新渲染该代码，事后切换语言仍是同一句解释；原始输出留在轨迹与错误文本里供排查。

English summary: a native CLI line is not guaranteed to be an event. Events are recognized by each runtime's own type set and required fields; other lines are kept as diagnostics in the turn's trace, truncated to 2000 characters with the turn token and provider key redacted, and the turn continues; only a turn whose output holds no readable event fails. A failed turn stores both an explanatory text and a stable `errorCode` (`agent_cli_login` for a rejected CLI credential, `agent_cli_exit` for a process that exited, carrying its own first output line, and `agent_cli_output_invalid` for unreadable output only), so reopening the project still explains the failure. The UI renders that code in the language currently shown, and the raw output stays in the trace.

## 问答与计划状态存储

`DecisionStore` 在工程的 `agent-runs/decisions.json` 中原子保存任务、题组、答复回执和计划草稿。任务与题组关联原会话。题组的调用标识和输入指纹用于验证重放。`answer_saved` 表示已保存答案并分配接续标识，由执行层认领和启动接续。接续回合认领后才能继续保存计划或发起新题组，原题组的相同调用仍可重放回执。会话最新任务处于 `answer_saved` 时，带 `continue_existing=True` 的新 Ask 回合会另建任务，原答案和待接续标识仍归原任务。对于等待接续或重试的已保存答案，只有当前问题仍是同一题组，且记录的计划和引用素材版本仍匹配，才能重放。接续正在运行、已经完成或状态未知时，重复提交同一答案会返回已保存的回执。对可重放的回执提交不同答案会被拒绝。

`get_task` 按任务标识读取已保存的任务，`task_for_turn` 按原始回合或历史分段回合查找任务。工程不存在时，`get_task` 抛出 404 `ProjectError`，`task_for_turn` 返回 `None`。写入权限仍由当前阶段、计划版本和获准回合决定。引用素材不可用时，保存新题组及其附带的计划变更会被拒绝。读取、回答或重放当前待处理题组时，检查计划版本以及每个显式引用素材的版本。保存失效状态时，同时更新题组及其对应的任务关联。画布发布占用工程锁时，`public_state` 仍可从已提交的工程状态返回失效结果，持久化留到工程锁可用时处理。

Ask 或仅规划任务在正常规划流程中保存计划后进入 `waiting_confirmation`，普通 Auto 任务保持 `running`。保存计划时保留任务已有的仅规划要求，新版本清除对旧版本的确认。用户开始修订后，旧回合迟到的保存不能把旧草稿重新置为待确认。用户直接调整草稿后，原作者回合也不能覆盖这次编辑。对于未记录作者来源的旧版多次修订草稿，可以开启新回合继续调整。当前修订回合，以及正在接续或执行的获准回合，可以保存草稿。

用户调整计划时，可用 `retainStepIds` 指定当前 `planRevision` 中无需重做的步骤。选中的步骤须在新旧计划中按内容和类型唯一对应，且执行证据允许沿用原操作标识。传空列表表示新版采用新的操作标识。自动沿用原操作标识要求计划说明和已有步骤的顺序、内容及类型一致。普通 Auto 正在运行时，可以在这些步骤后追加不同的步骤，保留已有操作标识并继续运行。用户也可明确选择沿用哪些步骤，调整后的普通 Auto 仍处于运行状态。Markdown 和结构化计划中的步骤重排都可能改变写入输入，例如将设置修改移到写入之前。修订若会丢失已执行写入的操作标识，用户须在当前版本明确选择。

用户移除已执行的写入步骤后，原回执继续保存在执行记录中。有成功的业务写入回执无法匹配当前步骤时，保存包含写入步骤的新版本须由用户在当前版本明确选择，即使新旧计划内容一致。原样重放保存请求可返回当前版本。读取、检查和可重试的拒绝记录不触发该要求。待核对的写入必须保留原操作标识，无法保留时需先核对执行结果。若待核对的写入没有对应的当前步骤，包含写入步骤的新版也须等到核对完成。执行层在派发写入前校验当前版本的确认及执行回合。

已开启计划修订回合时，明确选择须通过 `expectedTurnId` 指向当前 `latestTurnId`。答复已保存或正在接续时，明确选择须绑定当前计划版本，并通过 `expectedTurnId` 指向 `pendingContinuationId`。存储层校验依赖版本，保留原答案回执、完成该次答复接续，并把新版置为待确认。旧接续不能再写计划。

调整时可通过 `steps` 提交有序的结构化步骤，使用与 `update_plan` 相同的内容和类型字段。这可保留 `read` 和 `inspection` 类型。仅提交 `steps` 时沿用现有计划说明。使用 `prompt` 提交 Markdown 时，列表条目按写入步骤解析。

English summary: `DecisionStore` atomically saves conversation-bound tasks, question groups, answer receipts and drafts in `agent-runs/decisions.json`. In `answer_saved`, the continuation must be claimed before it can save a plan or ask a new question. Replaying the original question call still returns its receipt. When the conversation's latest task is `answer_saved`, a new Ask turn with `continue_existing=True` starts a separate task and leaves the saved answer and pending continuation on the original task. Saving a new question group and its accompanying plan changes requires all referenced assets to be available. Reading, answering or replaying the current pending question checks the plan version and the recorded version of every explicitly referenced asset. Invalidation is saved with the corresponding task links. Running, completed or unknown continuations can still replay the same answer and reject a different one. For a missing project, `get_task` raises a 404 `ProjectError` and `task_for_turn` returns `None`. Saving an Ask or plan-only draft normally moves it to `waiting_confirmation`, while plain Auto stays `running`. Each revision clears approval. The current authorized turn can save drafts, and refinement or a direct user edit revokes the old turn's draft authority. Legacy multi-revision drafts without an author marker can be refined in a new turn.

In a user adjustment, `retainStepIds` selects steps from the current `planRevision` with execution evidence and a unique match by content and kind. An empty list explicitly starts the new revision with fresh operation IDs. Automatic reuse requires the same summary and the same ordered contents and kinds for the existing steps. Plain Auto can append distinct steps after that unchanged prefix and keep running with the original operation IDs. A user adjustment with an explicit selection also keeps a plain Auto task running. A reorder in Markdown or structured steps can change a write's input, for example by moving a settings change before the write. When a revision would discard an executed write's operation ID, the user must make an explicit selection for the current revision.

After a user removes an executed write step, its receipt remains in the execution journal. If a successful business write receipt has no matching current step, a new revision containing a write requires an explicit selection for the current revision, even when the draft contents match. An exact save replay can return the current revision. Read and inspection results and retryable rejections do not trigger this requirement. An unresolved write must keep its operation ID or be reconciled before the revision can detach it. An unmatched unresolved write must also be reconciled before saving a new revision containing a write. The execution layer checks approval of the current revision and its bound execution turn before dispatching writes.

An explicit selection during a planning refinement must set `expectedTurnId` to the current `latestTurnId`. While an answer is saved or resuming, the selection must bind the current plan revision and set `expectedTurnId` to `pendingContinuationId`. The store verifies the recorded dependencies, preserves the answer receipt, completes that continuation, and saves the new revision for confirmation. The old continuation loses plan-save authority.

An adjustment can provide ordered `steps` with the same content and kind fields as `update_plan`, preserving `read` and `inspection` kinds. Providing `steps` alone keeps the current plan summary. When the adjustment uses `prompt` for Markdown, list items are interpreted as write steps.

## Agent 来源追溯

Agent 的 `generation.submit` 接受任务时，把本轮标识和工具调用标识写入 Job 自身：

| 字段 | 含义 |
| --- | --- |
| `agentRunId` | 提交该任务的 Agent 轮次（turn）ID |
| `agentCallId` | 该轮内的工具调用 ID，CLI 调用形如 `cli:<id>` |

两个字段同时存在或同时缺失，缺失时不出现在序列化结果中，旧数据的序列化不变。命令 ID 仍由 `agent_command_id(agentRunId, agentCallId)`（即 UUID5）推导，也是幂等键；Command 本身没有新增字段，指纹和幂等规则不变。来源与 Job、回执、快照、事件在同一次提交中落盘，经提交日志恢复后仍在。`job.cancel`、`job.recover` 不改写来源。

两个方向的查询都只读取已提交的工程数据，不读取 Agent 轨迹：

- Job → 轮次：`job.get` 或工程快照中的 `agentRunId`、`agentCallId`。
- 轮次 → Job：`GET /api/creation/projects/{project_id}/assistant/turns/{turn_id}/jobs`，返回该轮提交的 Job（按创建时间、ID 排序）：`jobId`、`callId`、`commandId`、`status`、`phase`、`recovery`、`resumeAllowed`、`cancelRequested`、`remoteCancellation`、`errorDetails`、`asset`、`adopted`。工程不存在按既有错误语义返回 404；轮次没有任务返回空列表。该路由与轨迹路由一样不申请编辑会话，不执行、不重放命令，也不启动 Provider。

兼容性：

- 此前创建的 Job 没有来源，只能通过 Agent 轨迹追溯；不回填。
- 旧工程在新版本中可正常打开。
- 含来源字段的工程不能被更早的 OpenDirector 版本打开：Job 模型禁止未知字段，旧版会以存储不可用拒绝该工程。项目格式没有版本号或降级机制，按 [AGENTS.md](../../AGENTS.md) 的约定不静默忽略字段，也不提供兼容层。需要回退版本时，先备份工程目录。
- Agent 轨迹是调试文件，不是业务事实来源，删除它不影响上述查询。

English summary: a Job created by an Agent `generation.submit` records `agentRunId` (turn) and `agentCallId` (tool call), both or neither, and omits them when absent so existing jobs serialize unchanged. The command ID is still `uuid5(run id, call id)` and no Command field was added. Job to turn uses `job.get` or the snapshot. Turn to jobs uses the read-only `GET .../assistant/turns/{turn_id}/jobs`, which reads the committed snapshot, needs no editing session, never replays a command and does not read the Agent trace. Jobs created before this change have no origin and remain traceable only through the trace. Older OpenDirector builds reject a project containing these fields because Job forbids unknown fields; the project format has no version or downgrade mechanism, so back up a project before opening it with an older build.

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

“下载原始轨迹”由前端读取原始文件并生成，复用 `src/canvas/zipArchive.ts` 的 `createZip()`（`compress: false`，保留原始字节）与 `downloadFile()`。流程：先重新请求 `GET .../conversations/{conversation_id}/trace`，任何轮次为 `streaming` 即拒绝；随后对每轮按其运行时逐个请求 `GET .../traces/{turn_id}/{source}`（404 记为 `missing`，其他非 2xx、超时、响应提前结束、超限一律失败），读完后再次校验轮次状态，不一致则失败。任何失败都不产出 ZIP。因此归档是逐来源读取的结果，不是跨文件原子快照，`manifest.json` 的 `snapshot` 字段如实说明。容量上限为 64 MiB，含每个条目的本地头、中央目录项、结束记录和 manifest，没有单文件上限，超限时错误指出轮次与来源。每个请求和整个导出都有超时，用户可取消，读取流在失败、超限、取消时被取消并释放。内容不脱敏，`model.jsonl` 原样包含；`manifest.json` 区分 Job 为空（`jobs: []`）与查询失败（`jobs: null`、`jobsStatus: "unavailable"`）。

English summary: the download reads original files and builds the archive in the frontend, reusing `createZip()` (`compress: false`, original bytes) and `downloadFile()`. It re-fetches the conversation trace index and refuses when any turn is `streaming`, reads each source sequentially (404 becomes `missing`; any other non-2xx, timeout, early end or cap overrun fails), then re-checks turn status and fails on any difference. No failure produces a ZIP, and the archive is explicitly a per-source read, not an atomic snapshot across files (`manifest.json` says so). The 64 MiB cap covers raw bytes plus ZIP headers, central directory, end record and manifest; there is no per-file cap, and an overrun names the turn and source. Requests and the whole export are time-bounded, the user can cancel, and streams are cancelled and released on failure, overrun or cancel. Content is not redacted (`model.jsonl` included). The manifest separates no linked Jobs (`jobs: []`) from a failed lookup (`jobs: null`, `jobsStatus: "unavailable"`).
