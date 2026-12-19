# Continue a published group · 继续已有分组

## Recover state · 恢复进度

Read the active project and the execution receipt before a retry. If the execution ID is missing, match the group ID in execution history. Reopening a canvas only requires reads. For queued or running work keep following the same execution. For paused work confirm authorization before resuming it. For unknown submission reconcile the original job first. Never issue a fresh start to recover a missing receipt.

重试前读取当前工程和执行回执。缺少执行 ID 时从历史记录按分组 ID 查找。重开画布只需查询，排队或运行中继续跟踪同一执行，暂停时确认已获授权再恢复。提交结果未知时先核实原任务，不要为补回执重新启动。

```sh
opendirector project show > latest.json
opendirector query pipeline.executions.list
opendirector query pipeline.execution.get --object-id EXECUTION_UUID
```

## Prepare one prompt · 准备单段改词

Use the original batch’s identities.json and the current adopted references. Compare the live prompt to your saved input first. In revised.json include the requested key with the complete revised prompt string or [structured shot description](opendirector.md#shot-prompts--逐镜头提示词). Check each source person against their local picture. For a speaker correction preserve appearance, framing, cuts, exits and synchronized original sound. Bind the speaker and listening faces per beat and check the overall soundscape too.

使用原批次的 identities.json，按当前引用核实人物。先将最新提示词与保存的输入对照，再在 revised.json 中按段名填写完整的新字符串或[逐镜头结构](opendirector.md#shot-prompts--逐镜头提示词)。逐人核对本段肖像编号。只改发言人时保留外观、构图、切镜、离画和同步原声，逐时段绑定说话人和倾听者，并检查整体声音描述。

```sh
python scripts/prepare_prompt_edit.py latest.json commands/identities.json revised.json --segment A > edit.json
```

This only writes a command. Compare its full spec to the live one. Only prompt should change. Keep model, seed, sampling, guide order, references and current adoption. Stop on a rich prompt, missing mapping, conflicting version or unexpected reference change. Preserve tokens and reread before deciding how to proceed.

此步骤只生成命令。对照最新完整配置，应只改变 prompt，保持模型、种子、采样、导帧顺序、素材引用和当前采用。遇到富文本、映射缺失、版本冲突或引用变化先停下，保留引用标记，重读后再决定。

## Apply and check reuse · 应用并核对复用

Only apply an authorized edit. Substitute the commandId from edit.json for EDIT_UUID. On lost response replay exactly the same file and ID. Check for applied, reread the project and check the original group's reuse plan. Stop here for an edit-only request.

只在获授权时提交。EDIT_UUID 使用 edit.json 内的 commandId，回执丢失时按原文件、原 ID 重放。确认 applied 后重读工程，核对原分组的复用计划。仅要求改词就停在这里。

```sh
opendirector --operation-id EDIT_UUID generation-spec update --file edit.json
opendirector project show > updated.json
opendirector query pipeline.plan --file commands/pipeline-plan.json
```

In [Case03](examples/case03-frame-plan.json), A uses B frames 96 and 117 in that order. Changing A can reuse B. Changing B may invalidate A and C through E. Check actual cached flags and issues. If authorized for A alone, preview a selection with the actual item UUID using the payload below. Stop if any extra generation would run. A selection preview does not prove a new delivery exists.

[Case03](examples/case03-frame-plan.json) 中 A 依次取 B 的第 96、117 帧。改 A 可以复用 B，改 B 可能影响 A 和 C 到 E。以预检的 cached 和 issues 为准。只获授权跑 A 时，用实际节点 UUID 和以下载荷预检选区。若还要生成其他段则停止。选区预检不能证明已有新成片。

```json
{"scope":{"kind":"selection","itemIds":["A_ITEM_UUID"]},"cachePolicy":"reuse"}
```

For authorized generation only, save the reviewed scope and cache policy as retry.json for the query and wrap the same object under `payload` in start.json for the command. Use a fresh operation ID for this intentional execution. Follow its receipt, check reused job IDs, adoption and assembly status. For full delivery compare the downloaded output to the published plan, preserved intervals, cut frames and original audio. Report provider status, technical verification and visual review separately.

仅在获授权生成时，将核实后的范围和缓存策略保存为查询文件 retry.json，再将同一对象放入命令文件 start.json 的 `payload` 字段。为此次主动执行分配新操作 ID，跟踪回执，核对复用的任务 ID、采用结果和组装状态。完整交付时对照发布计划检查下载的成片、原片保留区间、切点和原声。分别报告模型执行、技术核验和视觉验收。

```sh
opendirector query pipeline.plan --file retry.json
opendirector --operation-id NEW_UUID pipeline start --file start.json
```
