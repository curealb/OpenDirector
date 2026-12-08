# Main chat and CLI workflow / 主聊天 CLI 工作流

The tool names below describe Motion Studio's built-in Director. In main chat, use `opendirector motion` instead; read references with `motion skill-read motion-director --file references/NAME.md`. Work in the current execution directory and save separate HTML/CSS/script files. Use the committed `editorId`, `itemId`, and `revision` from each receipt for the next command. Never search project storage or package source to discover these operations.

下文工具名属于 Motion Studio 内置导演。主聊天使用 `opendirector motion`，通过 `motion skill-read motion-director --file references/NAME.md` 读取参考文件。在本轮执行目录编写独立 HTML/CSS/script 文件，并使用回执返回的 `editorId`、`itemId` 和最新 `revision` 继续操作，无须搜索项目存储或包源码。

| Director tool | CLI equivalent |
| --- | --- |
| `inspect_scene` | `motion scene --editor-id UUID`; add `--clip-id ID` or `--sections html --sections css` for source |
| `replace_composition` | `motion save-files --create --x 120 --y 80 --html-file stage.html --css-file stage.css --script-file stage.js --duration 30`; omit `--create` and pass `--editor-id UUID --expected-revision N` to replace |
| `set_scene_theme` | `motion set-theme --editor-id UUID --expected-revision N --accent-color '#FF6B4A'` |
| `upsert_clip_html` | `motion upsert-clip --editor-id UUID --expected-revision N --clip-id ID --html-file clip.html` |
| `patch_clips` | `motion patch-clips --editor-id UUID --expected-revision N --patches '[{"id":"title","text":"New title"}]'` |
| `patch_css` / `patch_script` | `motion patch-css` / `motion patch-script --editor-id UUID --expected-revision N --find 'exact source' --replace 'replacement'` |
| `remove_clips` / `reorder_clip` | `motion remove-clips --editor-id UUID --expected-revision N --clip-id ID` / `motion reorder-clip --editor-id UUID --expected-revision N --clip-id ID --position front` |
| `inspect_frames` | `motion inspect --editor-id UUID --times 0.5,10,20,28.5 --output-dir frames`; use `--range 10,12 --count 4`, `--clip-id ID`, `--seam-at 10`, `--mobile-preview` or `--targets SELECTOR` when needed |

`save-files --theme` accepts a JSON object, for example `--theme '{"background":"#0B1120","accentColor":"#D6A85A","textColor":"#F2F5FA"}'`. The color fields are `background`, `accentColor`, `textColor`, `backgroundGradientTo`, `surfaceColor` and `borderColor`; use hex colors. Omitting `--theme` retains the defaults on creation or the existing theme on replacement. These dedicated Motion commands use named options; `--help-field` belongs to schema-driven commands and is not a `save-files` option.

`save-files --theme` 接受 JSON 对象，示例见上。颜色字段为 `background`、`accentColor`、`textColor`、`backgroundGradientTo`、`surfaceColor` 和 `borderColor`，值使用十六进制颜色。省略 `--theme` 时，新建采用默认主题，替换保留现有主题。这些专用 Motion 命令使用具名参数；`--help-field` 属于 Schema 驱动命令，不是 `save-files` 的参数。

Use `motion inspect` during creation to check the saved composition's layout, text and transitions without exporting a whole MP4 for each preview. After export, review the actual MP4: inspect cannot establish its encoded appearance, playback continuity, audio/video synchronization or container validity. Inspecting frames extracted from that existing MP4 and using `ffprobe` are appropriate final-output checks. When final-output review reveals a problem, correct the editable source, inspect the affected moments, export the revised video and review that new file. A necessary corrective export is distinct from repeatedly rendering unchanged content just to obtain preview frames.

制作过程中用 `motion inspect` 检查已保存构图、文字和转场，减少仅为预览而整片导出。导出后仍须审看实际 MP4：inspect 无法证明最终编码画面、连续播放、音画同步或封装是否正确。读取已有 MP4 的抽帧及使用 `ffprobe` 都属于合理的成片检查。成片检查发现问题时，修改可编辑源文件、检帧确认受影响时刻、重新导出，并复查新文件。必要的修正导出与仅为获取预览帧而反复渲染未变内容应分别判断。

Every mutation starts with `opendirector --operation-id UUID` **before** the group/subcommand; generate a UUID and reuse it only for identical retries. Read the JPEG paths returned by inspect using the harness's image tool. Use inspect for visual iteration and `opendirector --operation-id UUID motion render --publish-item-id ITEM_UUID` to publish the finished MP4. A text-only model must disclose its visual-review limit.

写入时将全局参数放在子命令前：`opendirector --operation-id UUID motion ...`；仅完全相同的重试复用 UUID。检帧后用当前运行时的图片工具读取返回的 JPEG 路径，视觉迭代使用 inspect，定稿后通过 `motion render --publish-item-id ITEM_UUID` 发布视频。纯文本模型须说明无法目视审片的限制。

Source files are drafts until `save-files` commits them; changing an execution file alone does not change the saved document. Inspect the saved revision at the affected times and judge diagnostics against the user's brief. To check a published container, download the existing asset and use `ffprobe`. Export `--timeout` is in seconds (5–600), not milliseconds. Studio's `web_update` and user-triggered export instructions describe its editor UI, not this CLI delivery flow.

执行目录文件在 `save-files` 提交前仍是草稿，仅修改文件不会改变已保存文档。保存后在受影响时间点检帧，按用户需求判断诊断。检查已发布成片的封装时，下载现有资产并用 `ffprobe` 验证。导出的 `--timeout` 单位为秒（5–600），不是毫秒。内置导演的 `web_update` 与用户点击导出说明仅适用于 Studio 编辑器，不适用于本 CLI 交付流程。

The runtime writes `opacity` on every `[data-clip-id]` wrapper during each seek, combining clip overrides with entrance/exit effects. Change whole-clip opacity with `patch-clips` (`{"id":"CLIP_ID","opacity":0.2}`); put CSS opacity on an inner element when only a visual layer needs translucency. CSS opacity on the clip wrapper is overwritten. Confirm the effect with `inspect --clip-id CLIP_ID --targets SELECTOR` before exporting; repeated CSS changes to a runtime-owned property will not change that property in the rendered video.

运行时每次 seek 都会在 `[data-clip-id]` 根元素上写入 `opacity`，组合片段覆盖值与进出场效果。整片段透明度使用 `patch-clips`（`{"id":"CLIP_ID","opacity":0.2}`）修改；只调整某个视觉层时，将 CSS 透明度放到内部元素上。片段根元素的 CSS 透明度会被覆盖。导出前通过 `inspect --clip-id CLIP_ID --targets SELECTOR` 确认修改生效，反复修改由运行时控制的 CSS 属性不会改变视频中的该属性。

`motion render` waits for rendering and publication before returning. A receipt with `status: "applied"` and an `assetId` is complete; its `jobId` identifies the renderer, not a generation job for `job wait` / `job show`. Use `sourceItemId` for a later Motion publication, `outputItemId` for the resulting video node, and `assetId` for downloads. An existing output file is preserved: choose a fresh `--output` path for a revised export, or omit `--output` when only publishing to the canvas.

`motion render` 在渲染与发布完成后才返回。含 `status: "applied"` 和 `assetId` 的回执已经完成；其中 `jobId` 是渲染器标识，不属于 `job wait` / `job show` 查询的生成任务。后续发布动效使用 `sourceItemId`，结果视频节点对应 `outputItemId`，下载使用 `assetId`。已有输出文件会被保留；导出修订版时选择新的 `--output` 路径，仅发布到画布时可省略 `--output`。
