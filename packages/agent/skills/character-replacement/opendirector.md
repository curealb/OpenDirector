# OpenDirector · 人物替换

For an existing group [resume or edit in place](resume.md). For a new group check the actual deployment’s reference limits and FastH3 guide support (`timelineGuides`) before using a guided plan. A valid Pipeline graph alone cannot establish provider support.

已有分组按[恢复与原地修改](resume.md)操作。首次建图先核对实际部署的参考素材上限和 FastH3 导帧能力（`timelineGuides`），只有支持时才使用导帧计划。图预检通过仍需核实模型能力。

## Prepare once · 首次建图

Inspect the 24 FPS working copy. Identify each source person and each target separately. For each shot record who is visible or has left, appearance, framing, background and verified speaker and listener timing. Bind speakers in the action and overall soundscape, keeping synchronized original sound. Number pictures locally in the order selected for that segment. Import the master, exact input clips, portraits and full soundtrack through project tools. Check actual decoded frames and shot boundaries. The builder checks metadata, not clip content.

核对 24 FPS 工作片，分别定义原片人物和目标身份。逐镜头记录可见、离画、外观、构图、背景及核实的说话和倾听时段。动作与整体声音描述同时绑定说话人，沿用同步原声。按每段选用顺序从 1 编号肖像。用工程工具导入工作片、精确输入片段、肖像和完整原声。核对解码帧和切点，脚本只校验元数据。

Example plan.json uses half-open ranges, one retained range per segment, one anchor per shot and zero-based donor frame indices. Use aligned FastH3 raw lengths 107, 124, 141, … . Mark unchanged intervals in both sourceOnly and timeline with owner source. Start mixed delivery only on a runtime supporting source intervals.

plan.json 示例采用左闭右开帧区间，每段保留一个区间，每个镜头一个锚点，导帧索引从零开始。FastH3 生成帧数按 107、124、141 等对齐。原片直通区间同时写入 sourceOnly 和 timeline，归属设为 source。混剪需确认运行环境支持原片区间再启动。

```json
{"totalFrames":192,"sourceOnly":[],"delivery":{"fps":24,"width":320,"height":192},
 "segments":[{"id":"A","source":[0,107],"rawFrames":107,"portraits":[1],"shot":"room","guide":{"segment":"B","frames":[0,21]}},
             {"id":"B","source":[85,192],"rawFrames":107,"portraits":[1],"shot":"room"}],
 "timeline":[{"source":[0,96],"owner":"generated","segment":"A","keep":[0,96]},
             {"source":[96,192],"owner":"generated","segment":"B","keep":[11,107]}]}
```

Replace inputs.json placeholders with project IDs. Supply approved model parameters and seed. In prompts.json, use the structured form below for new head replacements. An existing complete prompt string can also be replayed verbatim.

将 inputs.json 占位符换成工程 ID，填入指定模型参数和种子。新的人头替换任务按段 ID 填写下方结构化提示词。复用已有提示词时也可原样传入完整字符串。

```json
{"modelConfigId":"CONFIG","seed":0,"parameters":{},"locale":"zh-CN","sources":{"A":"CLIP_A","B":"CLIP_B"},"master":"MASTER","portraits":["PORTRAIT"],"soundtrack":"AUDIO"}
```

### Shot prompts · 逐镜头提示词

Provide one person per selected picture, in the segment’s local order. Replace the example portrait IDs with actual asset UUIDs. Describe each source performer separately from the target appearance. Number visible performers and the optional visible speaker from 1. Split actions into successive beats for speaker changes. Omit speaker when attribution is unknown. Only set sourceAudio to false for silent material. Scope defaults to head and also supports face_only or appearance.

按本段肖像引用顺序填写人物，示例中的 portrait 替换为真实素材 UUID。原片人物和目标外观分别描述。可见人物和可选的出镜说话人都从 1 开始编号。轮流发言时按动作时段依次填写，无法确定说话人时省略 speaker。仅无声素材设置 sourceAudio 为 false。scope 默认 head，也支持 face_only 和 appearance。

Example for a separate two-portrait segment A · 以下独立示例使用两张肖像。

```json
{"A":{"people":[{"source":"left performer","portrait":"LEFT_UUID","appearance":"dark curls"},
                {"source":"right performer","portrait":"RIGHT_UUID","appearance":"silver hair and glasses"}],
      "shots":[{"visible":[1,2],"framing":"low two-shot","background":"bookcase","action":"both wave","speaker":1},
               {"visible":[2],"framing":"right close-up","background":"window","action":"looks left"}]}}
```

Check the generated prompt and pinned references in batch.json before applying it. Keep the structured input for edits. Publication checks explicit picture numbers against active image references. It cannot verify the content of the photos or infer the correct speaker.

提交前核对 batch.json 中的提示词和固定引用，保留结构化输入供修改。发布时会核对提示词中的肖像编号是否有对应的有效图片引用。人物身份和发言时段仍需对照素材确认。

Run in the skill directory with OpenDirector installed. These steps write local files only. Keep identities.json and all command files.

在已安装 OpenDirector 的环境中从技能目录执行。以下步骤只写本地文件，保留 identities.json 和所有命令文件。

```sh
opendirector project show > snapshot.json
python scripts/build_canvas_batch.py snapshot.json plan.json prompts.json inputs.json --directory commands
```

## Apply and verify · 提交与核验

Only when authorized to create the group, use each file's commandId as its operation ID. Check each applied receipt and reread the group before publication, which freezes the plan. Stop on conflict and reread. For a lost receipt replay the identical command with the same ID.

仅在获授权建图时逐条执行，分别使用各文件的 commandId。每步核验 applied 回执，发布冻结前重读分组。冲突时停下重读。回执丢失只用原 ID 重放原命令。

```sh
opendirector --operation-id BATCH_UUID creation batch --file commands/batch.json
opendirector --operation-id PUBLISH_UUID group publish-run --file commands/publish.json
opendirector query pipeline.plan --file commands/pipeline-plan.json
```

Only start when generation was requested and the read-only plan has no blockers. Follow the returned execution ID, resume monitoring after reopen and inspect adoption, cuts, original audio and final duration before reporting. Use a fresh operation ID for an intentional new execution.

仅在用户要求生成且只读预检无阻塞时启动。按返回的执行 ID 跟踪，重开后继续查询。检查采用结果、切点、原声及成片时长后报告。主动发起新执行时换用新的操作 ID。

```sh
opendirector --operation-id START_UUID pipeline start --file commands/pipeline-start.json
opendirector query pipeline.execution.get --object-id EXECUTION_UUID
```

Save the published project before starting and follow [delivery verification](delivery.md) after assembly.

启动前保存发布后的工程快照，组装后按[交付核验](delivery.md)检查。
