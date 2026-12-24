# OpenDirector CLI

在仓库根目录通过 `pip install -e .` 安装统一 Python 包后使用 `opendirector`。安装自动构建前端并校验内置 Agent；已发布 wheel 携带对应资源。

```bash
pip install -e .
opendirector --help
opendirector serve --port 18000
opendirector dev --port 18000 --web-port 5173
opendirector canvas --help
opendirector canvas create-generation --help
```

`serve` 和 `dev` 在数据目录存在 `.opendirector/video-gateway.yaml` 时一并启动[视频转发层](video-gateway.zh-CN.md)，也可用 `--video-gateway FILE` 指定配置文件。 / `serve` and `dev` also start the [video gateway](video-gateway.md) when `.opendirector/video-gateway.yaml` exists in the data directory, or when `--video-gateway FILE` names a configuration.

终端会查找当前数据目录已登记的本地服务。可使用 `--url` 或 `OPENDIRECTOR_API_URL` 指定服务，并用 `--project` 或 `OPENDIRECTOR_PROJECT_ID` 选择工程。全局选项放在子命令前。

The terminal discovers the local server registered for its data directory. Use `--url` or `OPENDIRECTOR_API_URL` to select a server explicitly, and `--project` or `OPENDIRECTOR_PROJECT_ID` to select a project. Put global options before the subcommand.

```bash
opendirector project list
opendirector --project PROJECT_UUID project show
opendirector --project PROJECT_UUID asset read --id ASSET_UUID
opendirector model list --kind video --search H3-Lite
opendirector model show MiniMax-H3-Lite
opendirector --project PROJECT_UUID asset import ./after.png --kind image
opendirector --project PROJECT_UUID canvas add-material --asset ASSET_UUID --x 0 --y 0
opendirector --project PROJECT_UUID video create   --model MODEL_CONFIG_UUID   --prompt "人物缓缓转头"   --duration 5   --first-frame SOURCE_CANVAS_ITEM_UUID
opendirector --project PROJECT_UUID video create   --model MODEL_CONFIG_UUID   --prompt "人物起舞"   --duration 5   --reference-item COSTUME_ITEM_UUID   --keyframe POSE_ITEM_UUID@1.25
```

`canvas add-material` 和 `video create` 通过必填的 `--x`、`--y` 明确创建位置。`canvas add-material` 新建的节点默认以素材文件名为标题，在画布和时间线素材库中显示；可用 `--title` 另行指定。Agent 先读取画布对象的位置、尺寸及分组，再安排新元素布局。`video create` 创建可编辑的生成节点与参考关系，返回 `specId` 和 `itemId`。所有画布修改命令以及批量事务通过共用返回层提供 `canvasItems`，包含元素身份、版本、位置、尺寸、父级、坐标系及可见性。位置未变化的操作也返回目标元素的几何信息，供后续布局判断。几何信息读取失败时，回执保留已提交状态并返回 `geometryReadError`。模型可通过配置 UUID 或唯一匹配的完整模型名指定。重名配置返回候选 UUID 和端点，由调用者明确选择。模型的输入模式必须支持所选参数。`--reference-item` 支持重复指定参考节点。`--keyframe ITEM_UUID@秒数` 把一张图片节点固定到成片的该时间点，可重复指定；它只用于参考模式，需要模型的 `inputRules.maxKeyframes` 不为空，并且至少同时有一个 `--reference-item`。提交生成时使用创建回执中的对象版本，后台任务由服务端继续执行。

## MCP 标准输入输出服务 / MCP over stdio

在已安装当前版本的环境里运行以下命令。先启动 OpenDirector 桌面版或 API，然后把第一条命令输出的 `opendirector` 条目合并到 WorkBuddy 的 `mcpServers`，保留已有服务。确保客户端的 PATH 能找到当前版本的 `opendirector`。客户端会启动 `opendirector mcp`，无需另开 MCP 端口。命令只打印配置，不修改客户端。

Run these commands in an environment with the current package installed. Start the desktop app or API, then merge the first command’s `opendirector` entry into WorkBuddy’s `mcpServers`, keeping existing entries. Make sure the client can find the current `opendirector` on PATH. The client launches the server over standard input and output without an MCP port. The config command prints JSON and leaves client settings untouched.

```bash
opendirector mcp config
opendirector --url http://127.0.0.1:18000 --project PROJECT_UUID mcp config --read-only
opendirector mcp config --toolset core --toolset timeline --files-root /absolute/exchange
```

未指定服务地址和工程时，默认配置如下。 / Default configuration without a server URL or project ID.

```json
{
  "mcpServers": {
    "opendirector": {
      "command": "opendirector",
      "args": ["mcp"]
    }
  }
}
```

- **连接和范围**。沿用 CLI 服务发现和 `OPENDIRECTOR_API_URL`。客户端工作目录不同或发现失败时显式指定 `--url`。默认用 `project_list` 查找工程，在工具参数中传 `projectId`。用 `--project` 或 `OPENDIRECTOR_PROJECT_ID` 固定工程后，不提供工程列表和新建工具，也不能在调用里切换工程。用 `--read-only` 限制为查询。默认允许写入和提交可能计费的生成任务，仅连接可信客户端。
- **工具**。默认 `core` 包含工程、素材、模型、画布文本、视频生成和任务查询等常用操作。`--toolset` 可重复指定，显式选择后替换默认集合。按需加入下表中的组，或用 `all` 加载所有已开放的工具。仅在指定 `--files-root` 后开放本地素材导入、下载和时间线包导入导出，文件路径须在此目录内。请使用专门的交换目录。时间线导出得到可编辑的 `.timeline.zip`。服务不开放通用命令执行、安装升级、凭证管理、编辑权接管或依赖内置会话的工具。
- **试用**。请 WorkBuddy「查询工程摘要，创建一个标题为 MCP test、正文为 Hello 的文本节点，然后按返回的 itemId 读回正文」。`project_show` 用 `summary: true` 时省略 `view` 和 `item_id`。`canvas_text_create` 直接传 `markdown`、`x` 和 `y`。用 `asset_write_text` 时带上文件扩展名，如 `plan.txt`。
- **任务和重试**。写入前生成并保存 `operationId`（部分手工命令使用 `operation_id`，见工具定义）。仅用原身份和相同输入重试支持重放的操作。结果未知时先用 `receipt_show` 查询。`video_create` 创建可编辑节点，回执的 `next.arguments` 包含提交所需的版本和操作身份。确认后调用 `generation_submit`，收到 `jobIds` 后用 `job_wait` 或 `job_show` 查询。断开 MCP 不取消已受理的后台任务。版本冲突时重新读取工程并核对修改。单次 CLI 输入上限为 16 MiB。结果超过 4 MiB 时改查摘要或单个对象。

| 工具组 / Toolsets | 取值 / Values |
| --- | --- |
| 常用与查询 / Common and queries | `core`, `project`, `query`, `model`, `receipt`, `job` |
| 创作与生成 / Creation and generation | `asset`, `canvas`, `video`, `audio`, `generation`, `generation-spec`, `reference`, `result` |
| 编辑与编排 / Editing and orchestration | `editor`, `timeline`, `motion`, `history`, `group`, `pipeline`, `creation` |

- **Connection and scope.** The server uses normal CLI discovery and `OPENDIRECTOR_API_URL`. Supply `--url` if the client starts in another directory or discovery fails. Use `project_list` and pass `projectId` to project tools. Pinning with `--project` or `OPENDIRECTOR_PROJECT_ID` removes project listing and creation and prevents switching projects per call. Use `--read-only` for queries only. Connect trusted clients only, since defaults allow writes and potentially billable submissions.
- **Tools.** The default `core` set covers common project, asset, model, canvas text, video generation and job operations. Repeated `--toolset` options replace the default. Include `core` to keep it, or use `all` for all exposed tools. Use a dedicated `--files-root` directory to enable local asset import/download and timeline package import/export. Paths must stay inside it. Timeline export produces an editable `.timeline.zip`. Shell execution, upgrades, credentials, edit takeover and tools requiring an internal agent turn are excluded.
- **Try it.** Ask WorkBuddy to read a project summary, create a text item titled MCP test containing Hello and read it back by itemId. With `project_show`, use `summary: true` alone. Pass `markdown`, `x` and `y` to `canvas_text_create`. Include an extension such as `plan.txt` for `asset_write_text`.
- **Jobs and retries.** Generate and save an `operationId` before writing (some tools use `operation_id`, see the schema). For replayable writes, retry only with identical input and identity. Check `receipt_show` first if the outcome is unknown. After `video_create`, review the editable node and pass `next.arguments` to `generation_submit` when authorized. Track the returned `jobIds` with `job_wait` or `job_show`. Disconnecting leaves accepted jobs running. Reread and reconcile edits on conflict. CLI input is limited to 16 MiB per call. Request summaries or individual objects for results exceeding 4 MiB.

## 业务命令 / Business commands

### 读取文档 / Read a document

在 Agent Shell 中，从 `opendirector project show --summary` 返回的 `turnReferences` 中选择本轮素材 ID，运行 `opendirector asset read --id ASSET_UUID`。独立终端使用上面的 `--project` 形式。命令输出 JSON，不下载原件。普通文本返回字符串，DOCX 返回正文与可用的标题、表格和插图位置，XLSX 返回工作表和单元格，CSV 返回带原始行号的记录。沿用现有读取限额，超限时请先拆分文件。

In Agent Shell, select the asset ID from `turnReferences` in `opendirector project show --summary` and run `opendirector asset read --id ASSET_UUID`. In a standalone terminal, use the `--project` form above. The command prints JSON without downloading the original. Plain text returns a string. DOCX returns body text and available headings, tables and picture positions. XLSX returns sheets and cells. CSV returns records with source line numbers. Split files that exceed the existing read limits.

### 逐镜预览 / Preview individual shots

在 Agent Shell 中用下列命令预览。独立终端在 `canvas` 前加 `--project PROJECT_UUID`。用项目素材 ID 替换示例中的 UUID，`locator` 填原文段落、表格坐标或行号。出处由制作者提供，命令只核对素材归属。

Run the commands below in Agent Shell. In a standalone terminal add `--project PROJECT_UUID` before `canvas`. Replace UUID with a project asset ID. Supply a passage, cell or line range as the locator. The command checks asset membership. Check the cited passages yourself.

```json
{"title":"留灯","overview":"夜景","scenes":[{"title":"修表铺","shots":[{"number":"07","durationMs":8000,"text":"老林捋平红线","sources":[{"assetId":"UUID","locator":"分镜!A12"}]}]}]}
```

```bash
opendirector canvas storyboard-preview --file plan.json
opendirector canvas storyboard-preview --file plan.json --shot 1
```

方案使用 UTF-8 JSON，最多 512 KiB，可用 `--file -` 从标准输入读取。时长按正整数毫秒填写。来源卡、概览卡、场次组和镜头合计最多 500 个节点。按全片顺序从 1 开始展开，示例第一镜的原镜号为 07。场次坐标相对画布，镜头坐标相对场次。方案或项目事件变化后重新预览。预览不修改项目，放入画布需另行确认。

Supply up to 512 KiB of UTF-8 JSON or use `--file -` for stdin. Use positive integer milliseconds. The 500-node batch limit includes two sidebar cards, scenes and shots. Count from 1 across scenes, so the first shot above has label 07. Scene positions are on the canvas and shots are relative to their scene. Preview again after plan edits or project events. Preview leaves the project unchanged. Ask separately before placement.

### 确认后放入画布 / Place a confirmed storyboard

在 Agent Shell 中先把完整预览保存到新文件。独立终端在命令名后加 `--project PROJECT_UUID`。看过场次、镜头和时长并明确同意写入整份分镜后，才执行第二条命令。用预览返回的版本替换 `VERSION`，为此次写入指定一个 UUID。

Save a full preview to a new file in Agent Shell. In a standalone terminal add `--project PROJECT_UUID` after the executable. Review the scenes, shots and durations. Run the second command only after explicit approval to place the entire storyboard. Replace `VERSION` with the preview version and choose a UUID for this operation.

```bash
opendirector canvas storyboard-preview --file plan.json --save draft.json
opendirector --operation-id OPERATION_UUID canvas storyboard-place --file draft.json --confirmed-version VERSION
```

草稿含全文和坐标，最多 4 MiB，请妥善保管。重试沿用同一草稿、版本和操作 ID。项目或方案变化时重新预览并确认。回执中的 `canvasPlacements` 给出节点 ID、组内和画布坐标。写入到此为止，可在画布上继续编辑，不生成媒体或改动时间线。

Keep the draft private. It includes text and positions and is limited to 4 MiB. Retry with the same file, version and operation ID. If the project or plan changes, preview again and confirm the new version. Use `canvasPlacements` for item IDs, local and canvas coordinates. Continue editing on the canvas. Placement creates no media jobs and leaves the timeline unchanged.

助手写入成功后，点击回复中的场次或分镜按钮即可在画布上定位。历史回复按当前节点位置定位。已隐藏或删除的节点不会自动恢复。

After placement, choose a scene or shot in the assistant reply to focus it on the canvas. Earlier replies follow the item's current position. Hidden or deleted items stay unavailable.

### 核对局部改稿 / Review shot text changes

```bash
opendirector canvas storyboard-diff --draft draft.json --version VERSION --file changes.json
```

用放入时保存的完整草稿和确认版本。按回执中的镜头 ID 提交 `{"changes":[{"itemId":"UUID","text":"含出处的完整新文本"}]}`。每次 1–12 镜，UTF-8 JSON 上限 512 KiB。独立终端加 `--project PROJECT_UUID`。只读比较原稿、当前文本和拟议文本，跳过原稿未改或已应用的内容。读取已转成素材的手改文本需要运行中的 API。

Use the draft and version from placement. Submit 1–12 distinct shot IDs from the receipt with full replacement Markdown including citations. Supply UTF-8 JSON up to 512 KiB. Add `--project PROJECT_UUID` in a standalone terminal. The comparison skips unchanged proposals and already applied text. Reading asset-backed edits requires the running API.

保留 `conflict` 手改、`locked` 锁定和 `unavailable` 不可用的节点。确认具体改动后重查差异，只对仍一致且获准的 `review` 项用返回的 `expectedVersion` 执行 `canvas text update`。每镜单独提交，逐项核对回执。

Leave conflict, locked and unavailable items untouched. After explicit approval, rerun the comparison. For each unchanged, approved `review` entry, use its `expectedVersion` with `canvas text update`. Each update commits separately. Check each receipt.

上一轮获准的文本也可能与原稿不同。仅当用户澄清某镜的文本冲突后，把该行的 `currentRevision` 作为 `resolvedRevision` 随选定文本再次预览。版本变化后需重新澄清，写入仍需另外确认。没有返回 `currentRevision` 时保留原状。

A previous approved edit can differ from the original draft too. After the user resolves a specific text conflict, copy that row's `currentRevision` into `resolvedRevision` alongside the chosen text and preview again. Ask again if the revision changes. Get separate approval to write. Leave conflicts without `currentRevision` untouched.

### 画布坐标与分组 / Canvas coordinates and groups

单独设置锁定状态会保留分组。首次打开项目也会保留已有锁。需要解锁时，在画布右键菜单选择「解锁」。显式传入 `--parent-id null` 才会移到顶层。

Changing a lock preserves group membership. Existing locks persist the first time you open a project. Choose Unlock from the canvas context menu to release a lock. Pass `--parent-id null` explicitly to move a node to the root.

`canvas.show` 和 `canvas.createGeneration` 接受 `positionSpace: "canvas"`，`canvas.move` 可在每个 `items` 条目中指定它。服务端会减去所有祖先分组的偏移。传 `"parent"` 时使用组内坐标。新建分组子节点必须显式指定坐标空间。顶层节点的两种坐标相同。在 `creation batch` 中，使用画布坐标的子节点应排在其父组之后。例如父组在 `(1600, 620)`，子节点用 `"canvas"` 提交 `(1650, 700)`，保存的组内坐标为 `(50, 80)`。

换组时，用 `canvas.update` 同时提交 `parentId` 和 `preserveCanvasPosition: true`。传 `parentId: null` 可移到顶层。如果需要同时移动节点，则提交 `parentId`、`position` 和所需的 `positionSpace`。显式放置操作的回执通过 `canvasPlacements` 返回父组、保存坐标和最终画布坐标。启用 Run 或 Pipeline 自动布局时，最终位置仍由自动布局决定。

Set `positionSpace: "canvas"` on `canvas.show` or `canvas.createGeneration`, or on individual `items` entries in `canvas.move`. The server subtracts the offsets of every ancestor group. Pass `"parent"` to use parent-relative coordinates. Creating a new child item in a group requires an explicit coordinate space. Both spaces match at the canvas root. In `creation batch`, place a group before any child that uses canvas coordinates. For example, canvas position `(1650, 700)` inside a group at `(1600, 620)` is stored as `(50, 80)`.

To reparent a node in place, send `parentId` and `preserveCanvasPosition: true` in the same `canvas.update`. Use `parentId: null` to move it to the root. To reparent and move the node together, send `parentId`, `position` and the desired `positionSpace`. Explicit placement receipts report the parent, stored position and final canvas position in `canvasPlacements`. Run or Pipeline auto-layout still controls final positions where enabled.

### Run 自动布局 / Run auto-layout

在画布中右键顶层分组，选择「加入 Run 自动布局」。通过 CLI 或 Agent 新建 Run 时，在 `canvas.show` 的 group 对象设置 `autoLayout: "run"`，并将本轮的计划、片段和时间线节点的 `parentId` 设为该分组 ID。同批新增或改变尺寸的节点会在保存时统一排布。各轮以稳定顺序换行，锁定的 Run 和普通顶层节点作为固定占位。不同 Run 可复用已登记素材，各自保存生成配置和编辑文档。要重新整理，右键画布空白处选择「整理 Run」，或运行 `opendirector canvas layout-runs`。通过 `canvas update --item-id ID --auto-layout free --expected-version canvas_item:ID:REV` 恢复手动布局。

On the canvas, right-click a top-level group and select **Include in Run layout**. From the CLI or Agent, set `autoLayout: "run"` on the group in `canvas.show`, then set `parentId` on its plan, clip, and timeline nodes to that group ID. New and resized nodes are arranged in the same save. Runs wrap in a stable order around locked Runs and ordinary top-level nodes. Runs can reuse registered assets, and each Run owns its own generation configurations and editor documents. To arrange Runs explicitly, right-click the canvas background or run `opendirector canvas layout-runs`. Use `canvas update --item-id ID --auto-layout free --expected-version canvas_item:ID:REV` to return a group to manual layout.

```bash
opendirector --project PROJECT_UUID generation submit   --spec-id SPEC_UUID   --expected-spec-revision 1   --origin-item-id ITEM_UUID   --expected-version generation_spec:SPEC_UUID:1   --expected-version canvas_item:ITEM_UUID:1
opendirector --project PROJECT_UUID job show JOB_UUID
opendirector --project PROJECT_UUID job wait JOB_UUID... --timeout 300
opendirector --project PROJECT_UUID job wait --all --timeout 300
```

`job wait` 接受多个任务身份，`--all` 等待当前工程全部未结束任务，并在一次等待窗口内用一次服务端查询回答整组任务；返回每个任务的 `status`、`phase` 和成功后已登记的 `delivery`。需要减少等待调用次数时优先用 `--all`，不要为每个任务分别启动一次等待。等待组在第一次回答时确定并保持不变，因此等待期间结束的任务仍会被报告：失败任务计入 `failed`、携带 `errorDetails` 与 `recovery`，并以退出码 1 结束；整组结束时报错信息不会被静默省略。工程内没有未结束任务时返回 `jobs: []` 并在 `note` 中明确说明，不再让空结果看起来像全部成功；此时可用 `project show --summary` 查看每个任务最终状态。

`opendirector capabilities` 一次输出全部业务命令、摘要与必填字段（含未由命令契约生成、但已注册的 `job wait`、`query`、`model`、`asset import`、`timeline`、`voice` 等命令），`--compact` 省略非必填字段名与非必填选项。Agent 用它替代逐条执行 `--help` 的发现过程；仅在单个字段结构不清楚时用 `--help-field` 展开。`opendirector project show --summary` 输出对象身份、版本与状态而不含完整记录，工程较大时可避免结果被截断以及重复读取。

业务命令按对象分组，参数名使用短横线。复杂参数可使用 JSON 参数，或通过 `--file command.json` 读取含 `payload`、`expectedVersions` 和可选 `expectedPreview` 的对象。`--file -` 从标准输入读取。命令帮助包含从 Pydantic 业务契约派生的参数说明与示例。`--help-field PATH` 展开帮助中返回的结构化字段路径，例如 `opendirector canvas show --help-field payload.item@image.binding`。

`capabilities` 的 `expectedVersions`、命令帮助示例和服务端校验使用同一份版本规则；例如 `generation submit` 需要配置和来源节点两个版本。`generation submit` 的 `--expected-spec-revision` 会自动作为配置的 `expectedVersions`，来源节点版本仍须用 `--expected-version` 明确提供。缺少版本时一次列出全部缺失对象，错误码为 `version_required`，并给出可补充的 `--expected-version` 参数；只有已提供的版本已经变化时才返回 `revision_conflict`，并附上当前版本。`--help-field` 路径无效时返回最近的合法路径、当前层字段和可运行的示例。`canvas update` 只改位置时请使用 `canvas move`（`use_canvas_move`）；同时改位置和其他字段时返回 `split_canvas_update`，按顺序给出 `canvas move` 和提交其余字段的 `canvas update` 两条命令，第 2 步使用第 1 步回执中的新版本；同时解锁时先解锁再移动。

`capabilities` lists `expectedVersions` from the same version rule as command help examples and server validation; for example, `generation submit` needs both the configuration and origin node versions. For `generation submit`, `--expected-spec-revision` also supplies the configuration entry in `expectedVersions`; the origin node version still needs an explicit `--expected-version`. A missing version is reported with every missing object at once, code `version_required`, and the `--expected-version` options to add. `revision_conflict` is returned only when a supplied version has changed, with the current revision. An invalid `--help-field` path returns the nearest valid path, the fields at that level and a runnable example. Use `canvas move` for position-only changes rather than `canvas update` (`use_canvas_move`). An update that changes the position together with other fields returns `split_canvas_update` with the `canvas move` and `canvas update` commands in the order to send them; step 2 uses the revision from the step 1 receipt, and an update that also unlocks the node unlocks first.

CLI 输出 JSON。修改回执附带对应的 assetId、itemId、specId 及其列表，视频节点创建回执同时返回包含当前版本的下一步提交命令。参数解析错误直接显示该子命令的完整用法。成功退出码为 0，拒绝或执行失败为 1，参数解析错误及等待任务超时为 2。生成接受回执会在 `next.commands` 返回一条覆盖本次全部任务的 `job wait` 命令，带入服务地址、工程和任务身份。建议按回执等待；等待窗口超时后可以再次执行同一命令。`job wait` 超时结束等待，任务继续由后台执行。

修改命令可在子命令前传 `--operation-id UUID`。相同身份及输入重试复用原回执，输入不同则以错误码 `command_conflict` 拒绝，并返回省略或更换 `--operation-id` 及查看原回执的指引（Agent 模式下附带 `receiptCommand` 与 `guidance`）。文件导入重放也核对登记文件的内容指纹。需要跨进程恢复暂存上传时，预先通过 `--session UUID` 保持相同会话身份。结果未知时先用 `opendirector --project PROJECT_UUID receipt show OPERATION_OR_COMMAND_UUID`（或 `query receipt.get --object-id UUID`）查询原操作回执，未找到已提交回执时返回 404 与错误码 `missing_receipt`。

Pass `--operation-id UUID` before a write subcommand for idempotent retries. Replaying the same ID with identical input returns the original receipt; changing the input is rejected with `command_conflict` (in Agent mode, with `guidance` and a `receiptCommand` when an operation UUID is present). When an outcome is unknown, run `opendirector --project PROJECT_UUID receipt show OPERATION_OR_COMMAND_UUID` (or `query receipt.get --object-id UUID`) before deciding whether to submit a new operation; missing receipts return 404 with `missing_receipt`.

读取类查询 `job.get`、`object.get`、`canvas.status`、`job.status` 与 `receipt.get` 不占用本轮执行锁，因此等待任务或查询回执不会阻塞同轮其他工具调用。`job.status` 是 `job wait` 使用的批量查询：一次快照读取回答整组任务，并按需等待终态。

普通 CLI 写入申请独立的 60 秒租约，可与正在编辑同一工程的浏览器协作。命令结束时默认释放租约。使用 `--session UUID` 可保留该命令行会话，租约到期后需重新打开。若明确指定本工程正在编辑的浏览器会话，命令沿用该会话，退出时不会关闭它。文件锁、节点锁和版本检查仍然生效。画布顶栏会提示外部工具或 AI 助手的修改，撤销或重做前可查看操作来源。互不影响的画布改动会自动合并。同一节点发生冲突时，其他改动可先保存，请逐个选择要保留的版本。删除与编辑相遇时，先核对所选操作是删除还是保留节点。确认期间选项暂时锁定，刷新失败后可以修改选择并重试。并发移动导致分组循环或缺少父分组时，画布保留本地草稿。请调整分组，或先导出副本再重新加载。

如需独占浏览器编辑权，在子命令前加 `--take-over`。原窗口转为预览，未完成的保存可能被拒绝，可通过“在此编辑”收回。Agent 接管前须征得用户同意。接管租约同样是 60 秒，长时间操作可能需要重新执行。

CLI writes use an independent 60-second lease alongside an editing browser. Commands normally release the lease on exit. Use `--session UUID` to keep a CLI session until expiry. Supplying the active browser session ID for this project reuses its editing session and leaves it open on exit. Locks and version checks still apply. The canvas identifies external and assistant changes in the toolbar and undo or redo labels. Independent changes merge automatically and can save while you resolve conflicts. For each conflict, choose a version and check whether that choice keeps or deletes the node. Choices are locked during confirmation. If the refresh fails, you can change your selection and retry. If concurrent moves create a cycle or leave a group without its parent, the canvas keeps your local draft. Adjust the grouping or export a copy before reloading.

Use `--take-over` before a subcommand only when you need the browser's editing rights. The former editor enters preview and pending saves may fail. Use **Edit here** to reclaim editing. Agents need the user's agreement before takeover. The takeover lease also expires after 60 seconds, so longer operations may require a retry.

Agent 的 Shell 通过 PATH 使用同一个 `opendirector`。宿主提供受令牌保护的本轮连接、工程范围、编辑会话和执行目录，文件登记限制在本轮执行目录。每次调用产生业务活动及回执，供聊天与轨迹页展示。

### 对话中的画布链接 / Canvas links in chat replies

`opendirector capabilities` 和 `project show --summary` 的 `canvasLinks` 字段给出回复中可点击链接的格式与示例：同工程画布项使用 `[标题](canvas:ITEM_UUID)`，跨工程画布项使用 `[标题](project:PROJECT_UUID/canvas:ITEM_UUID)`；交付文件的相对链接 `[名称](文件名)` 会按本轮执行上下文和素材来源解析。链接只保存稳定 ID，点击时重新解析对象当前状态。外部助手返回的 `#ITEM_UUID`、`#canvas:ITEM_UUID` 或 `#node-ITEM_UUID` 也可定位本工程节点。请优先生成标准的 `canvas:` 链接。

The `canvasLinks` field of `opendirector capabilities` and `project show --summary` describes the link format for clickable chat references: use `[title](canvas:ITEM_UUID)` for an item in this project and `[title](project:PROJECT_UUID/canvas:ITEM_UUID)` for another project; a delivered file link such as `[name](file.md)` resolves through the originating turn and asset provenance. Links store stable IDs and resolve the current object state when selected. Chat also recognizes local item IDs in fragments such as `#ITEM_UUID`, `#canvas:ITEM_UUID` and `#node-ITEM_UUID` from external assistants. Prefer `canvas:` when generating links.


## 创作技能 / Creative skills

安装 [OpenDirector 入口技能](../../skills/opendirector/SKILL.md)时复制整个目录。以下命令可离线使用。要查询工程和工作区技能，请在 `skill` 前加 `--url URL --project UUID`。助手会话按本轮快照读取。

Copy the entire [OpenDirector entry skill](../../skills/opendirector/SKILL.md) directory into your assistant's skills folder. The commands below work offline. Put `--url URL --project UUID` before `skill` to include project and workspace skills. An active assistant turn reads its own snapshot.

```sh
opendirector skill list
opendirector skill show character-replacement
opendirector skill read character-replacement examples/case03-frame-plan.json
opendirector skill exec character-replacement scripts/validate_frame_plan.py -- plan.json
```

先把第三条命令返回的 `content` 字符串保存为本机的 `plan.json`，再运行最后一条。只读取清单中的 UTF-8 文本资源，每个文件最多 1 MiB。`exec` 只在本机运行与所选内置技能版本匹配的 Python 脚本，保留标准输入、输出和退出码。

Save the third command's `content` string as a local `plan.json` before running the last command. Read UTF-8 files listed by `show` up to 1 MiB each. `exec` runs only local Python helpers matching the selected built-in skill version. It preserves standard input, output and exit status.

## 紧凑工程索引与生成前预检

多节点工程中，除了本地精简输出 `--summary` 外，也可以用服务端紧凑摘要 `--view summary` 定位目标画布项、对象版本、活动任务与模型列表，再按 `--item-id` 读取局部对象树，避免在每轮 Agent 上下文中反复装载完整历史与长提示词（不要将 `--summary` 与 `--view summary` 或 `--item-id` 混用；Agent Shell 模式下同样保留 `turnReferences`）。批量或长时长提交前，通过 `generation precheck` 执行无副作用预检（不创建任务、不增加版本），复用提交校验提前检查模型协议、音色选择、已缓存能力状态、锁定状态、排队上限、素材可用性，并输出任务数、预计时长、服务类型及尚未检查项（`uncheckedRequirements`），由授权流程决定是否需要额外确认。

```bash
opendirector --project PROJECT_UUID project show --view summary
opendirector --project PROJECT_UUID project show --item-id ITEM_UUID
opendirector --project PROJECT_UUID generation precheck --spec-id SPEC_UUID_1 --spec-id SPEC_UUID_2
```

`generation precheck` 全部通过时退出码为 0，任一配置存在阻断问题时输出完整报告并返回退出码 1。Agent 工具 `read_project`（支持 `view`、`itemIds` 与 `referenceIds`）和 `query`（`generation.precheck`）共用同一后端查询契约。

### Compact project views and generation precheck

On multi-node projects, in addition to local `--summary`, you can inspect server-side `--view summary` first to locate canvas items, object revisions, active jobs, and models, then scope reads with `--item-id` so Agent turns do not repeatedly load unrelated long prompts and historical results (do not combine `--summary` with `--view summary` or `--item-id`; Agent Shell preserves `turnReferences`). Before submitting batch or long-duration generations, run `generation precheck` to share submission validation (model rules, voice selection, cached capability availability, locks, queue limits, and reference availability) without creating jobs or commits, returning factual task counts, estimated durations, service types, and any explicit `uncheckedRequirements` while leaving confirmation policy to the authorization flow.

`generation precheck` exits with code 0 when every configuration is ready, or prints the diagnostic report and exits with code 1 when any configuration is blocked. The Agent tools `read_project` (`view`, `itemIds`, `referenceIds`) and `query` (`generation.precheck`) call the same backend query service.


## 检查已有生成结果

`job show` / `job wait` 在任务成功后返回 `delivery`：已登记的 AssetRef、当前采用状态及展示该素材的画布项。生成成功不等于质量验收；Agent 应检查现有素材。复制到执行目录做媒体探测、抽帧和审看不需要重新发布，也不应为同一次交付新增画布项。编辑产生的新交付文件才需要登记；独立副本展示应有用户要求。


## 更新生成配置

`generation-spec update` 替换完整配置，不是局部补丁。先用 `opendirector query object.get --object-id <spec-id>` 读取当前配置，修改需要调整的字段后，将完整对象放入命令文件的 `payload.spec`，并携带当前 `expectedVersions`。

`--spec` 接收 JSON 对象，不接收配置 UUID；它会覆盖 `--file` 中的整个 `payload.spec`。命令文件已经包含配置时只需 `opendirector generation-spec update --file update.json`。保留 `purpose`、`modelConfigId`、`prompt`、`promptContent`、`parameters` 和 `currentResultId`；清空可空字段时显式使用 `null`。

素材查询使用 `query object.get`；获取预览访问使用 `query asset.preview`。不存在 `query asset` 类型。

### Updating generation configurations

`generation-spec update` replaces the complete configuration. Read it with `opendirector query object.get --object-id <spec-id>`, edit the intended fields, and submit the complete object as `payload.spec` with its current `expectedVersions`. Keep `purpose`, `modelConfigId`, `prompt`, `promptContent`, `parameters`, and `currentResultId`; use explicit `null` to clear nullable fields.

`--spec` accepts a JSON object, not a UUID, and overrides the entire `payload.spec` from `--file`. If the file already contains the configuration, use `opendirector generation-spec update --file update.json` without `--spec`. Query assets with `query object.get` and obtain preview access with `query asset.preview`; `query asset` is not supported.

## 可编辑时间线文字与跨工程包

用 `opendirector timeline create --file timeline.json` 一次创建可编辑时间线及其画布节点。文件的 `payload.document` 保存完整时间线，`payload.itemId` 指定独立的新节点 ID。可选的 `title` 和 `position` 指定节点标题与画布位置。回执列出文档和节点。重试时保留相同的 `--operation-id` 和输入。仅需创建文档时使用 `editor create`。

写入 `timeline.create` 历史后，请使用支持该命令的版本打开工程。若需要切回旧版，请使用执行该命令前的工程备份。

时间线文字与媒体使用同一 `editor.create` / `editor.save` 文档，正文、时间、样式、层次和字体资产均保存在工程中。先通过 `query object.get` 读取文档，保留完整文档结构并携带当前 `editor_document` 版本提交；不要直接修改项目文件。`editor save --help` / `--help-field payload.document` 提供正式契约。正文来源是可选的不可变文本资产引用，不会随着来源后续变化自动改写文字。

```bash
# 离线发现随安装分发的字体；不打开工程或登记素材
opendirector timeline default-font
# 将返回路径作为 file 素材导入目标工程，再在文档 fonts 中引用其 AssetRef
opendirector --project PROJECT_UUID asset import /path/to/NotoSansCJKsc-Regular.otf --kind file

# 从已保存的确定版本导出；输出文件必须尚不存在
opendirector --project SOURCE_PROJECT_UUID timeline export \
  --editor-id EDITOR_UUID --revision 3 --output ./captions.timeline.zip

# 默认创建新时间线，目标工程由 --project 明确指定
opendirector --project TARGET_PROJECT_UUID timeline import ./captions.timeline.zip \
  --operation-id IMPORT_OPERATION_UUID

# 只有显式替换才修改现有文档；需要目标的当前版本
opendirector --project TARGET_PROJECT_UUID timeline import ./captions.timeline.zip \
  --operation-id REPLACE_OPERATION_UUID \
  --replace-editor TARGET_EDITOR_UUID --expected-revision 2
```

包内包含文档保留的实际字体、剪辑及媒体库资源、正文来源和默认字体许可证；目标工程登记自己的资源引用，不依赖源工程地址。包上限为 512 MiB；不接受未知版本、未知能力、不完整资源或指纹不匹配的包。包导入回执区分资源已登记与文档已应用，只有 `applied` 表示时间线已经完成写入。重试使用相同 `--operation-id`、文件和参数；同身份不同输入会拒绝。最终替换仍检查版本、节点和父组锁，已登记资源不会被描述为完整成功。

Agent 在 macOS/Linux 执行目录导出失败时，输出位置可能保留不完整文件。请先检查文件，并选择新的输出文件名重试；既有文件不会被覆盖，也不会因失败清理而删除并发写入者的替换文件。失败回执不表示包已完整导出。

Agent 执行上下文可使用相同命令，路径须位于本轮执行目录。`timeline default-font` 返回安装目录中的只读字体路径；先将该字体复制到本轮授权执行目录，再通过 `asset import` 登记，不能直接以安装路径绕过执行目录边界。不要传入其他工程或会话以绕过当前授权。包导入/导出可在编辑面板关闭时调用，MP4 合成仍需前端浏览器参与。可编辑 JSON 只描述同工程结构；含文字的时间线不能导出为 FCPXML 或旧 XML 媒体包。

### Editable timeline text and portable packages

Run `opendirector timeline create --file timeline.json` to create an editable timeline and its canvas node in one command. Set `payload.document` to the complete timeline and `payload.itemId` to a fresh node ID. Use the optional `title` and `position` fields to place and name the node. The receipt lists both objects. Reuse the same `--operation-id` and inputs on retry. Use `editor create` when you only need a document.

After `timeline.create` is recorded in the project history, open the project in a version that supports the command. To return to an older version, use a project backup from before the command ran.

Text uses the same complete `editor.create` / `editor.save` document as media. Read the current document with `query object.get`, preserve its structure, and submit its current `editor_document` revision. The schema and nested fields are available through `editor save --help` and `--help-field payload.document`. `timeline default-font` finds the bundled offline font without opening a project; import that file into the target project before referencing its AssetRef. Text-source references retain immutable provenance and do not automatically refresh the wording.

The commands above export an exact saved revision, import it as a new timeline, or explicitly replace a target with `--replace-editor` and `--expected-revision`. Export destinations must not already exist. Native `.timeline.zip` packages include all retained font, clip, media-library and text-source resources plus the bundled font license; target resources belong to the target project. The package limit is 512 MiB. Unknown versions/capabilities, missing resources, and fingerprint mismatches reject import. Only an `applied` receipt confirms the completed timeline write; retry incomplete operations with the same operation ID, file, and arguments. Replacement rechecks the current revision and owner/parent locks.

An unsuccessful Agent export to its macOS/Linux execution directory can leave an incomplete file. Inspect the output and choose a fresh filename for retry. Existing files are never overwritten, and failure cleanup does not delete another writer's replacement. A failed receipt does not certify a complete package.

In an Agent execution context, files must remain inside the authorized execution directory and commands remain scoped to that context. `timeline default-font` returns a read-only installation path; copy that font into the authorized execution directory before using `asset import`. The installation path does not bypass that boundary. Package commands do not require an open editor. MP4 rendering requires the browser. Editable JSON describes same-project structure; FCPXML and legacy XML media bundles refuse text overlays.


## 从链接导入视频 / Import a video from a link

```bash
opendirector --project PROJECT_UUID asset import-url "https://commons.wikimedia.org/wiki/File:EXAMPLE.webm"
opendirector --project PROJECT_UUID canvas add-material --asset ASSET_UUID --x 0 --y 0
```

`asset import-url` 只启用 yt-dlp 的站点解析器（不启用通用解析器），只选择可直接通过 HTTP(S) 下载的文件格式（只以 HLS/DASH 分片流或片段形式提供的视频返回 `url_import_unsupported`）；下载进程中 yt-dlp 只能启动处理本地文件的 ffmpeg/ffprobe 和无网络权限的 deno，外部下载器、PhantomJS 等其他程序一律拒绝，因此所有网络请求都经过下方的地址检查，拒绝播放列表和直播，视频最长 15 分钟、512 MB（大小未知时在下载过程中累计，超出即停止）。下载在独立进程中直连完成，不使用系统代理；该进程的每次域名解析（包括跳转和媒体服务器）只要得到本机、局域网、链路本地、保留（含 NAT64）或组播等非公网地址就拒绝连接，返回 `url_import_private`；取消、超时或调用方进程退出（包括 Agent 轮次被停止）都会结束下载进程及其启动的子进程；在 Windows 上，调用方被强行结束时下载进程会退出，但它启动的 ffmpeg 等子进程可能自行运行到结束。下载在 CLI 所在机器完成，再走与 `asset import` 相同的登记路径，因此编辑租约只用于最后的登记，长时间下载不会占用编辑权。回执包含 `assetId` 和来源页面 `source`（链接、标题、站点、时长）。Agent 执行时文件保存在执行目录的 `downloads/` 下并在回执 `file` 中给出；其他情况使用临时目录，可用 `--output-dir` 保留。重复使用同一 `--operation-id` 和同一链接时，先查原回执并直接返回（`replayed: true`），不再下载；同一 `--operation-id` 换用其他链接返回 `url_import_operation_conflict`。Agent 执行时复用执行目录中已下载的文件。可用站点取决于 yt-dlp 的站点解析器：部分网站会拦截服务器或机房 IP，YouTube 等站点还可能需要 yt-dlp 的 JavaScript 运行时组件（本功能不安装），此时返回 `url_import_failed` 及原因，请改为下载后用 `asset import` 登记。画布中的「从链接导入视频」由服务端下载到上传暂存区（同一句柄只对应一个链接，换链接返回 `url_import_handle_conflict`），再执行同一 `asset.import`；关闭对话框或断开连接会结束下载进程，不登记素材。

`asset import-url` enables only yt-dlp's site extractors (not the generic extractor), selects only formats downloaded directly over HTTP(S) (videos offered only as HLS/DASH segment streams or as sections return `url_import_unsupported`); inside the download process yt-dlp may start only ffmpeg/ffprobe on local files and deno without network permission, while external downloaders, PhantomJS and other programs are refused, so every network request passes the address check below, refuses playlists and live streams, and limits videos to 15 minutes and 512 MB; when the size is unknown it is counted during the download, which stops once the limit is exceeded. The download runs in a separate process that connects directly, without the system proxy. Every name that process resolves, including redirects and media servers, must resolve only to public addresses; loopback, private, link-local, reserved (including NAT64), multicast and other non-public answers refuse the connection with `url_import_private`. Cancellation, the timeout or the end of the calling process (including a stopped Agent turn) ends the download process and anything it started; on Windows, when the caller itself is killed, the download process exits but an ffmpeg it started may run to completion. The CLI downloads on its own machine and then registers through the same path as `asset import`, so the edit lease is held only for registration, not for the download. The receipt includes `assetId` and the source page (`url`, `title`, `site`, `durationSeconds`). In an Agent turn the file is kept under `downloads/` in the execution directory and reported as `file`; otherwise a temporary directory is used unless `--output-dir` is given. Repeating the same `--operation-id` with the same link returns the original receipt (`replayed: true`) without downloading again; the same `--operation-id` with a different link returns `url_import_operation_conflict`. In an Agent turn the downloaded file in the execution directory is reused. Which sites work depends on yt-dlp's site extractors: some sites block server and data-centre addresses, and sites such as YouTube can additionally need yt-dlp's JavaScript runtime components, which this feature does not install. Such failures return `url_import_failed` with the reason; download the file manually and register it with `asset import`. The canvas **Import video from link** action downloads on the server into an upload handle (one link per handle; another link returns `url_import_handle_conflict`) and then runs the same `asset.import`. Closing the dialog or disconnecting ends the download process and registers nothing.

## Voice library

`opendirector voice list --model MODEL_CONFIG_UUID` reads the full library and returns the selected model's connection identity, voices and adapter requirements. For a large MOSS library, request up to 150 voices per page.

```sh
opendirector voice list --model MODEL_CONFIG_UUID --page-size 150
opendirector voice list --model MODEL_CONFIG_UUID --page-size 150 --after "NEXT_CURSOR" --connection "CONNECTION_ID"
```

Use the previous response's `nextCursor` and `connectionId` for each following page. Stop when `nextCursor` is `null`. The Agent tool `voice_list` accepts `pageSize`, `after`, and `connectionId` for the same workflow.

MOSS 音色较多时，首次查询加上 `--page-size 150`。下一页沿用该参数，把上一页返回的 `nextCursor` 和 `connectionId` 分别传给 `--after` 和 `--connection`。当 `nextCursor` 为 `null` 时，已经读到最后一页。

`pageSize` limits MOSS pages only. MiniMax system voices and vLLM-Omni voices return their complete native catalogue in one response with `nextCursor: null`; a supplied page size does not truncate these libraries.

`pageSize` 仅限制 MOSS 的每页数量。MiniMax 系统音色和 vLLM-Omni 音色会在一次响应中返回完整目录，`nextCursor` 为 `null`；传入每页数量不会截断这些音色库。

To register an authorized recording, run the following command.

```sh
opendirector voice create recording.wav --model MODEL_CONFIG_UUID --connection CONNECTION_ID --name Narrator --consent CONSENT_RECORDING_ID --ref-text "Words spoken in the recording"
```

Use the returned `voiceId` as the speech parameter `voice`, and preserve the returned selection fields as `voiceSelection` when updating the audio generation specification. Use `opendirector generation-spec update --help-field payload.spec@audio.parameters.voiceSelection` to inspect the current typed fields. Do not copy voice identities across connections. `opendirector voice delete VOICE_ID --model MODEL_CONFIG_UUID --connection CONNECTION_ID` immediately deletes the uploaded voice if the provider supports deletion. Obtain authorization for that specific voice before invoking the CLI or Agent tool. The composer asks for confirmation in the UI. These commands use the same services as the UI and Agent tools.

音色库命令同样适用于中文工作流：先用 `voice list` 读取当前模型的连接身份及要求，再用 `voice create` 上传已获授权的录音；Drama3 等适配器必须填写 `--ref-text`。保存生成配置时同时保留服务端 `voiceId` 和返回的音色选择信息。不同服务之间不能直接复用音色 ID。`voice delete` 仅删除服务支持的上传音色，CLI 和 Agent 会立即执行，请先取得针对该音色的明确授权。在界面中删除时会弹出确认框。

## Canvas text: Markdown and sizing / 画布文本：Markdown 与尺寸

Double-click a text card (or press Enter with it selected) to edit Markdown source. Outside editing, the card renders headings, lists, quotes, emphasis, links, fenced code and tables. Select the card, then drag its bottom-right handle to resize width and height independently; the UI minimum is 200 × 120 canvas units. Long content scrolls within the card. One resize gesture is one undo step and does not change the source. Locked nodes, including nodes inside a locked group, remain read-only.

Use **Expand editor** for a viewport-filling source/preview window. Both views edit the same node; source selection, caret and scroll position survive switching views and returning to the canvas. **Done**, closing and Escape finish the current surface without discarding the draft, just like inline editing; undo reverses the completed edit. Failed saves preserve the local draft for correction/retry. Links use the same confirmation card as assistant replies.

双击文本卡片（或选中后按 Enter）编辑 Markdown 源码；非编辑状态显示标题、列表、引用、强调、链接、围栏代码及表格。选中卡片后，拖动右下角手柄可独立调整宽高，界面最小尺寸为 200 × 120 画布单位，长内容在卡片内部滚动。一次拖动对应一次撤销，正文不变。节点自身或父分组锁定时只读。

通过「展开编辑」打开铺满应用视口的源码／预览窗口。两个界面编辑同一节点，切换视图和返回画布时保留源码选区、光标及滚动位置。「完成」、关闭和 Escape 与行内编辑一致，结束当前编辑界面但不丢弃草稿；撤销可还原完成的编辑。保存失败时保留本地草稿以便修正、重试。链接使用与助手回复相同的确认卡片。

### Screenplay view / 剧本视图

Select a text card and open the assistant. **Adapt to script** adds the saved node reference and a request to the chat draft. Edit the request before sending. The bundled `screenplay` skill is included when available and supported, unless a skill is already selected. The request asks the Agent to publish a new version of the same node. **Review script** asks for feedback in chat and is the only script action on a locked node. If the referenced text has changed, confirm the update to use the latest saved version or cancel to keep the draft as it is. Check the actual result after the run. No media generation is requested.

The same Markdown works when written by hand or via CLI. Use a numbered heading such as `## Scene 1 INT. STATION – NIGHT`, then `Cast: Lan, Jo`, `△ Lan unfolds the ticket.` and `Jo (quietly): Are you leaving?` on separate lines. In **Expand editor → Script**, choose a character to filter scenes and highlight their lines. Choose that character again to clear the filter. **Edit scene** selects its source. **Add scene** appends an editable template. Dialogue time estimates use 3.5 Chinese characters or 2.5 English words per second. They exclude pauses and action.

选中有正文的文本卡片，打开 AI 助手，点击「改成剧本」。助手会把已保存的节点引用和改写要求放进草稿，你可以补充时长、风格和必须保留的台词，再发送。运行环境支持且已发现内置 `screenplay` 技能时，草稿会带上该技能，已有技能选择会保留。改写要求 Agent 将新版本写回同一节点。「审稿」要求在对话里给建议，锁定的节点仅提供此操作。如果引用的正文已修改，确认更新即可使用最新保存的版本，取消则保留原草稿。这些任务都只处理文字，实际结果以运行回执和画布为准。

也可以手写或通过 CLI 写入同样的 Markdown。每行写一项，例如

```markdown
# 末班车
## 场1 夜 内 候车厅
出场：林夏、陈舟
△ 林夏摊开车票。
陈舟（轻声）：你要走了吗？
```

「展开编辑」会自动识别带编号的中英文场头，切换界面语言不会改动正文。进入「剧本」后，点角色筛选场次并高亮其对白，再点一次取消筛选。「编辑本场」会选中对应源码，「添加一场」会在末尾追加可编辑模板。对白时长按每秒 3.5 个汉字或 2.5 个英文单词估算，不含停顿和动作。

### Text commands / 文本命令

```bash
opendirector --project PROJECT_UUID canvas text --help
opendirector --project PROJECT_UUID --operation-id OPERATION_UUID canvas text create \
  --file notes.md --title Notes --item-id ITEM_UUID --x 20 --y 40 --width 480 --height 320
opendirector --project PROJECT_UUID canvas text show --id ITEM_UUID
opendirector --project PROJECT_UUID --operation-id UPDATE_UUID canvas text update \
  --id ITEM_UUID --file - --expected-version canvas_item:ITEM_UUID:1 < revised.md
opendirector --project PROJECT_UUID --operation-id RESIZE_UUID canvas text resize \
  --id ITEM_UUID --width 640 --height 400 --expected-version canvas_item:ITEM_UUID:2
```

`--file` is UTF-8 Markdown, not a JSON command document; `-` reads stdin without shell escaping. The asset limit is 1 MiB (1,048,576 UTF-8 bytes); the `manualText` field also has a 1,048,576-character schema bound. `show` returns JSON with the **complete** `text`, stable `itemId`, `revision`, dimensions and `expectedVersion`, without opening an edit session. Width and height are positive canvas coordinate units independent of zoom; the shared backend permits smaller values than the UI handle minimum. Creation defaults to 352 × 198; `--x` and `--y` are required.

Updates and resizes require the `canvas_item` revision returned by `show`. Receipts include `status`, `itemId` and `canvasItems` with committed revisions and dimensions. Locks and stale revisions are rejected with exit 1 and an issue code/message; usage errors exit 2. Keep your source file, read the latest text and merge before a new attempt. Agent Shell and ordinary HTTP CLI use the same business services. Text registration and canvas publication are separate commits: if publication fails, the registered asset may remain unbound. Use the same global operation ID and identical file/options to retry without registering a duplicate; do not reuse it for a changed edit. A geometry read failure is reported as `geometryReadError` alongside the committed receipt.

`--file` 接收 UTF-8 Markdown 而非 JSON 命令文档，`-` 从标准输入读取，无须对引号或代码围栏进行 Shell 转义。文本资产限制为 1 MiB（1,048,576 个 UTF-8 字节）；`manualText` 字段另有 1,048,576 字符的契约限制。`show` 不申请编辑会话，返回包含完整 `text`、稳定 `itemId`、`revision`、宽高及 `expectedVersion` 的 JSON。宽高为与缩放无关的正数画布单位，共用后端允许小于界面手柄最小尺寸的数值。创建默认 352 × 198，必须提供 `--x`、`--y`。

更新和缩放必须携带 `show` 返回的 `canvas_item` 版本。回执包含 `status`、`itemId` 及带已提交版本和尺寸的 `canvasItems`。锁定或旧版本冲突返回退出码 1 及错误码、说明，参数用法错误返回 2。保留源码文件，重新读取最新正文并合并后再尝试。Agent Shell 与普通 HTTP CLI 复用相同业务服务。文本登记和画布采用是两个提交：采用失败时，已登记资产可能尚未绑定。使用相同全局操作 ID 和完全相同的文件、选项重试可复用资产，修改输入后应使用新的 ID。几何回读失败通过已提交回执中的 `geometryReadError` 单独报告。

`canvas text show` reads `/api/creation/projects/{projectId}/assets/{assetId}/content` through a bounded HTTP stream on both CLI transports, retaining UTF-8 BOM and CRLF. Its cap is `MAX_CREATION_TEXT_BYTES` (1,048,576 bytes); the shared agent `read` tool still uses its original 64 KiB budget. The API address comes from `--url` or `OPENDIRECTOR_API_URL`, which the application launcher supplies to Agent Shell.

`canvas text show` 在两种 CLI 传输方式下都通过有界 HTTP 流读取 `/api/creation/projects/{projectId}/assets/{assetId}/content`，保留 UTF-8 BOM 和 CRLF。上限为 `MAX_CREATION_TEXT_BYTES`（1,048,576 字节）；共用 Agent `read` 工具仍保留原有的 64 KiB 预算。API 地址来自 `--url` 或 `OPENDIRECTOR_API_URL`，应用启动器会将该环境变量传给 Agent Shell。

## Pipeline 分组组装 / Assemble a Pipeline group

使用 `group configure-assembly --file assembly.json` 保存分组、目标时间线、成片节点和各段保留区间，再用 `pipeline start` 启动分组。Pipeline 复用输入未变化的片段，组装已采用的结果，并保留时间线的原声音轨。使用回执的 `pipelineExecutionId` 调用 `query pipeline.execution.get --object-id EXECUTION_ID`，重开项目后可继续查看执行记录。

Use `group configure-assembly --file assembly.json` to save the group, target timeline, output node, and kept frame ranges. Start the group with `pipeline start`. The Pipeline reuses segments with unchanged inputs, assembles adopted outputs, and preserves the timeline soundtrack. Read the durable execution with `query pipeline.execution.get --object-id EXECUTION_ID` and the `pipelineExecutionId` from the start receipt.
## 在 Agent 命令中使用聊天引用

在 Agent 会话中，`project show` 按消息中的顺序返回 `turnReferences`。选择画布节点时，每项记录节点 ID 和提交时选中的 `AssetRef`。直接上传到聊天的文件只携带 `AssetRef`。创建生成节点时，可重复传入 `--turn-reference` 来固定引用版本。视频裁切需要画布视频节点，会发布一个新节点并在编辑快照中保存来源和裁切时间。

```bash
opendirector canvas create-generation --file plan.json --turn-reference IMAGE_REFERENCE_ID
opendirector video trim --turn-reference VIDEO_REFERENCE_ID --start 1.2 --end 1.7 --name clip.mp4
```

### Using chat references in Agent commands

Inside an Agent turn, `project show` returns `turnReferences` in message order. A selection from the canvas carries its source node ID and the `AssetRef` captured at submission. A file uploaded directly to chat carries only an `AssetRef`. Repeat `--turn-reference` on `canvas create-generation` to pin selected versions. `video trim` requires a video canvas node and publishes a new node with an edit snapshot recording its source and time range.


## 下载原始素材

从 `project show` 获取素材 ID 和版本，用 `asset download` 将指定版本的原始字节写入新文件。下载无需编辑租约，与项目登记分开。Agent Shell 使用当前项目，输出路径须位于本轮执行目录内。

```bash
opendirector --project PROJECT_UUID asset download --id ASSET_UUID --revision 1 --output ./source.mp4
```

### Download original assets

Use `project show` to get the asset ID and revision. `asset download` copies the original bytes of that revision to a new file. This read requires no editing lease or asset registration. In Agent Shell the active project is already selected, and the output path must stay inside the current execution directory.

## Speech transcription / 语音转录

Use `audio transcribe` with one registered audio or video asset. `--model` selects a speech recognition configuration; if omitted, OpenDirector prefers a ready model and skips stopped deployments. An explicit selection never falls back to another model. Qwen3-ASR-0.6B saves a text transcript. MOSS-Transcribe-Diarize also saves timestamped speaker segments as JSON. The task ID is the stable operation ID: query it, cancel it, or explicitly publish successful outputs to the canvas. Agents use `audio_transcribe` and `transcription_task` with the same project scope and validation.

用 `audio transcribe` 转录一段已登记的音频或视频。`--model` 指定语音识别模型配置；省略时优先使用就绪模型，跳过已停止的部署。明确指定的模型不可用时不会自动换模。Qwen3-ASR-0.6B 仅保存转录文本。MOSS-Transcribe-Diarize 还会保存包含时间戳和说话人分段的 JSON。固定的操作 ID 同时是任务 ID，可用来查询、取消，或明确发布成功结果到画布。Agent 使用 `audio_transcribe` 和 `transcription_task`，遵守相同的工程范围和校验规则。

```sh
opendirector audio transcribe --asset-id ASSET_ID --operation-id TASK_ID --model ASR_MODEL_CONFIG_ID
opendirector audio transcription-task TASK_ID
opendirector audio transcription-task TASK_ID --action publish
```

The audio generation picker excludes speech recognition models. A missing optional capability declaration stays `unknown` and does not disable the configured transcription adapter; a running process alone does not prove a successful transcription.

音频生成选择器不列出语音识别模型。服务未提供可选能力声明时保持 `unknown`，不会因此禁用已配置的转录适配器；进程运行也不代表转录任务已成功。

## Video compression / 视频压缩

Open **Compress Video** on a video node, choose a preset, and start compression. The local FFmpeg task keeps the original and places a compressed H.264 MP4 on a new canvas node when it succeeds. The presets are original resolution, 1080p, 720p and 480p. Resolution presets cap the short edge and do not upscale the video. Audio is encoded as AAC when present.

选中视频节点后打开**视频压缩**，选择档位并开始压缩。本地 FFmpeg 任务保留原片，成功后将压缩后的 H.264 MP4 放在新画布节点上。档位有原分辨率、1080p、720p 和 480p。分辨率档位限制短边，低于该分辨率的素材不会放大。有音轨时使用 AAC 编码。

From the CLI, supply the source asset ID and a stable operation ID. The operation ID is also the task ID. Query the task, request cancellation with `--action cancel`, or publish a successful result with `--action publish`.

在 CLI 中传入源素材 ID 和固定的操作 ID。操作 ID 同时也是任务 ID。可以查询任务，用 `--action cancel` 请求取消，或用 `--action publish` 将成功结果发布到画布。

```sh
opendirector video compress --asset-id ASSET_ID --operation-id TASK_ID --preset balanced
opendirector video compression-task TASK_ID
opendirector video compression-task TASK_ID --action publish
```

## Structure reference / 结构参考

**Structure reference** turns a clip of up to 30 seconds into a silent reference video on the source's timeline: the scene as gray relief and each tracked subject (people by default) in one solid color. It needs a video tracking model (such as SAM 3) and a model on the vLLM-Omni depth protocol. The task keeps the original; publishing a successful task places the structure reference on a new canvas node.

**结构参考**把不超过 30 秒的视频转换成与原片时间对齐的无声参考视频：场景为灰色浮雕，跟踪到的对象（默认人物）各用一种纯色。需要接入视频跟踪模型（如 SAM 3）和 vLLM-Omni 深度接口上的模型。任务保留原片；任务成功后发布，会把结构参考放到新的画布节点上。

From the CLI, supply the source asset ID and a stable operation ID, which is also the task ID. `--resolution` is `480P` (default) or `720P`; `--subjects` names the subjects to color, separated by commas. Query the task, request cancellation with `--action cancel`, or publish a successful result with `--action publish`. Agents use the `video_structure_reference` and `structure_reference_task` tools with the same fields.

在 CLI 中传入源素材 ID 和固定的操作 ID，操作 ID 同时也是任务 ID。`--resolution` 为 `480P`（默认）或 `720P`；`--subjects` 填写要着色的对象，多个用逗号分隔。可以查询任务，用 `--action cancel` 请求取消，或用 `--action publish` 将成功结果发布到画布。Agent 使用字段相同的 `video_structure_reference` 和 `structure_reference_task` 工具。

```sh
opendirector video structure-reference --asset-id ASSET_ID --operation-id TASK_ID --resolution 720P --subjects "person, dog"
opendirector video structure-reference-task TASK_ID
opendirector video structure-reference-task TASK_ID --action publish
```

## Video blockout / 视频脱模

**Video blockout** rebuilds a clip of up to 30 seconds in 3D and renders it from the source camera: a gray scene and one solid-colored body model per person, with the source's frame rate and size, plus a layout file with the cameras, the scale and each person's body parameters. A constant-frame-rate clip keeps its frame count; a variable-frame-rate clip is resampled at the rate its frame timestamps show, so the blockout lines up with the source by time, and the layout lists which source frame each output frame shows. It needs a video tracking model (SAM 3), Depth Anything 3 on the vLLM-Omni depth protocol and SAM 3D Body on the vLLM-Omni 3D body protocol. The task keeps the original; when it succeeds, publishing places the blockout video and the layout file on new canvas nodes at the default position. Unlike a run from the canvas toolbar, these nodes are not linked to the source node.

**视频脱模**把不超过 30 秒的视频在三维中重建，并按原片机位渲染：灰色场景，每个人物一个固定颜色的人体模型，帧率和尺寸与原片一致，另附一个记录相机、比例和每个人物人体参数的布局文件。恒定帧率的素材帧数也一致；可变帧率的素材按其帧时间戳体现的帧率重采样，白模按时间与原片对齐，布局会列出每个输出帧显示的原片帧号。需要接入视频跟踪模型（SAM 3）、vLLM-Omni 深度接口上的 Depth Anything 3 和 vLLM-Omni 三维人体接口上的 SAM 3D Body。任务保留原片；成功后发布，会把白模视频和布局文件放到默认位置的新画布节点上。与从画布工具栏运行不同，这些节点不会与来源节点相连。

From the CLI, supply the source asset ID and a stable operation ID, which is also the task ID. Query the task, request cancellation with `--action cancel`, or publish its successful outputs with `--action publish`. Agents use the `video_blockout` and `blockout_task` tools with the same fields.

在 CLI 中传入源素材 ID 和固定的操作 ID，操作 ID 同时也是任务 ID。可以查询任务，用 `--action cancel` 请求取消，或用 `--action publish` 发布成功的结果。Agent 使用字段相同的 `video_blockout` 和 `blockout_task` 工具。

```sh
opendirector video blockout --asset-id ASSET_ID --operation-id TASK_ID
opendirector video blockout-task TASK_ID
opendirector video blockout-task TASK_ID --action publish
```

## Web Motion documents and rendering / 动效编辑文档与渲染

Motion nodes are saved as `editor` documents with `kind: "motion"` and managed via `editor create`, `editor save`, `canvas show`, and `canvas attach-editor`, or through the dedicated `motion` subcommands below. Read built-in Motion Director skills directly with `motion skill-read`, inspect compact clip summaries and scoped source with `motion scene` (no edit lease required), create or update compositions from local HTML/CSS/JS files with `motion save-files`, apply incremental edits (`set-theme`, `upsert-clip`, `patch-clips`, `patch-css`, `patch-script`, `remove-clips`, `reorder-clip`) with `--expected-revision` / `--expected-version` concurrency checks, inspect sampled frames and legibility diagnostics (`overflowingClips`, `safeZoneBleedClips`) with `motion inspect --output-dir`, and run `motion render` when exporting a local MP4 or publishing a linked video node (`provenance.source: "rendered"` and `provenance.sourceItemId`):

动效节点以 `kind: "motion"` 的编辑文档保存，既可通过通用 `editor create`、`editor save`、`canvas show`、`canvas attach-editor` 管理，也可直接使用下方 `motion` 子命令组。可通过 `motion skill-read` 直接读取内置动效导演技能与参考规范，用 `motion scene` 免编辑锁读取精简片段摘要与按需源码，用 `motion save-files` 从本地 HTML/CSS/JS 文件创建或替换动效文档与画布节点，用增量编辑命令（`set-theme`、`upsert-clip`、`patch-clips`、`patch-css`、`patch-script`、`remove-clips`、`reorder-clip`）配合 `--expected-revision` / `--expected-version` 安全修改，用 `motion inspect --output-dir` 对关键时间点采样检帧并将接触表图片落盘（含 `overflowingClips`、`safeZoneBleedClips` 溢出定位），最终通过 `motion render` 导出本地 MP4 或原子发布关联到源动效节点的视频结果节点（`provenance.source: "rendered"` 与 `provenance.sourceItemId`）：

```bash
opendirector motion skills
opendirector motion skill-read motion-director
opendirector motion skill-read motion-director --file references/web-motion-cookbook.md

opendirector --project PROJECT_UUID --operation-id OP_UUID motion save-files --create --x 120 --y 80 --title "Opening" --html-file stage.html --css-file stage.css --script-file stage.js --duration 8
opendirector --project PROJECT_UUID motion scene --editor-id EDITOR_UUID
opendirector --project PROJECT_UUID motion scene --editor-id EDITOR_UUID --clip-id hero --sections html --sections css

opendirector --project PROJECT_UUID --operation-id OP2_UUID motion set-theme --editor-id EDITOR_UUID --expected-revision 1 --accent-color "#FF6B4A" --duration 10
opendirector --project PROJECT_UUID --operation-id OP3_UUID motion upsert-clip --editor-id EDITOR_UUID --expected-revision 2 --clip-id hero --html-file hero.html
opendirector --project PROJECT_UUID --operation-id OP4_UUID motion patch-clips --editor-id EDITOR_UUID --expected-revision 3 --patches '[{"id":"hero","dy":-24,"enterDuration":0.6}]'
opendirector --project PROJECT_UUID --operation-id OP5_UUID motion patch-css --editor-id EDITOR_UUID --expected-revision 4 --find "font-size: 96px;" --replace "font-size: 76px;"
opendirector --project PROJECT_UUID --operation-id OP6_UUID motion patch-script --editor-id EDITOR_UUID --expected-revision 5 --script-file stage.js
opendirector --project PROJECT_UUID --operation-id OP7_UUID motion reorder-clip --editor-id EDITOR_UUID --expected-revision 6 --clip-id hero --position front

opendirector --project PROJECT_UUID motion inspect --editor-id EDITOR_UUID --times 0.4,2.8,6.5 --mobile-preview --output-dir ./inspect-sheets
opendirector --project PROJECT_UUID motion inspect --editor-id EDITOR_UUID --seam-at 4.0 --output-dir ./inspect-sheets
opendirector --project PROJECT_UUID motion inspect --editor-id EDITOR_UUID --clip-id hero --range 2,4 --count 4 --targets '.inner' --output-dir ./inspect-sheets
opendirector --project PROJECT_UUID motion render --editor-id EDITOR_UUID --output ./motion-out.mp4
opendirector --project PROJECT_UUID --operation-id OP8_UUID motion render --publish-item-id MOTION_ITEM_UUID --title "Intro.mp4"
```

When `--output-dir` is supplied to `motion inspect`, labeled JPEG contact sheets (`filmstrip-r<revision>.jpg` and optional `filmstrip-mobile-r<revision>.jpg`) are written with exclusive file creation and returned via `filmstripPath` / `mobileFilmstripPath` while omitting bulky Base64 data URLs from stdout unless `--include-image` is also passed. Use `motion inspect` during iterative layout review, then export or publish with `motion render` and review the actual MP4. Inspection of the saved composition does not establish the exported file's encoded appearance, playback continuity or audio/video synchronization. If final-output review reveals a problem, correct the source, inspect the affected moments, export again and review the revised MP4. `motion render` waits for `/api/creation/motion/render-jobs`; `--output` writes a local MP4 with exclusive file creation (`xb`), and `--publish-item-id` commits `canvas.publishMedia` with a frozen execution snapshot so the canvas projects the linked result edge from the source Motion node. Reuse the same `--operation-id` to safely replay a mutation or published render without duplicating commits. A revised export uses a new operation ID and, when writing locally, a fresh output filename. Local Chrome/Chromium/Edge and FFmpeg are required (`OPENDIRECTOR_CHROME_BIN` and `OPENDIRECTOR_FFMPEG_BIN` override binary discovery).

当 `motion inspect` 指定 `--output-dir` 时，带时间戳标注的 JPEG 接触表（`filmstrip-r<revision>.jpg` 及可选的 `filmstrip-mobile-r<revision>.jpg`）会以独占方式写入目标目录并通过 `filmstripPath` / `mobileFilmstripPath` 返回路径，同时默认省略大体积 Base64 字段以避免标准输出截断（如需同时保留可显式加 `--include-image`）。迭代调优阶段按需使用 `motion inspect`，随后通过 `motion render` 导出或发布，并检查实际 MP4。对已保存构图的检帧不能证明导出文件的编码画面、连续播放或音画同步正确。成片检查发现问题时，修改源文件、检帧确认受影响时刻、重新导出并复查修订后的 MP4。`motion render` 会等待 `/api/creation/motion/render-jobs` 完成；`--output` 以独占方式（`xb`）写入本地 MP4，`--publish-item-id` 则提交包含冻结执行快照的 `canvas.publishMedia`，使画布自动投影源动效节点到结果视频节点的关联连线。完全相同的重试复用同一 `--operation-id`，可幂等回放修改或已发布结果而不会重复提交；修订后导出使用新的操作 ID，写入本地时使用新的输出文件名。帧审看与 MP4 导出依赖本机 Chrome/Chromium/Edge 和 FFmpeg（可通过 `OPENDIRECTOR_CHROME_BIN` 与 `OPENDIRECTOR_FFMPEG_BIN` 指定路径）。

In an active Agent turn, repeated inspections reuse a browser session until the turn closes. If a system pause expires the Agent write lease, the active turn can renew it only while the project remains at its original directory; a renamed or trashed project is not reopened automatically. Ordinary CLI sessions retain the lease behavior described above.

活跃 Agent 轮次中的多次检帧复用浏览器会话，轮次关闭时释放。系统暂停导致 Agent 写租约过期后，仅当工程仍位于原目录时恢复当前轮次租约；已改名或移入回收站的工程不会自动重开。普通终端 CLI 会话仍遵循上文租约规则。

For a mixed timeline, publish the plan with `group publish-run` before starting the Pipeline. Use `kind: source` for unchanged half-open frame ranges in the pinned working video. Only generated entries need jobs. Original ranges are fitted inside the timeline dimensions with padding and use the same frame rate. The assembled timeline and MP4 use the separate original audio track. Verify cut frames and audio before accepting delivery.

混剪时先使用 `group publish-run` 发布计划，再启动 Pipeline。以 `kind: source` 标记固定版本工作片中直接保留的帧区间，含起帧、不含结束帧。只有生成段需要任务。原片区间保持帧率，按比例缩放并补边至时间线尺寸。时间线和成片统一使用独立原声音轨。交付前请核对切点和音频。

### Published guide bindings · 已发布计划的导帧绑定

Publish only after configuring the segment references. Anchors have no donor. Each continuation follows the declared upstream canvas node with the exact ordered pair of raw frame indices. A prompt-only retry can keep these bindings. If the plan and the generation settings differ, restore the saved donor and frame order before starting a Pipeline.

配置好片段引用后再发布。锚点不需要导帧，续接段须跟随计划指定的上游画布节点，并按计划顺序使用两个原始帧号。只改提示词可以沿用这些绑定。若计划和生成设置不一致，请先恢复已发布的导帧来源及帧序，再启动流水线。
