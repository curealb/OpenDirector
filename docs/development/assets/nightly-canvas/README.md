# Nightly canvas interaction evidence / 画布交互验证

Recorded from the fix tree based on `9f24de145389dab2186944d6fcc79acee5492dad`, using the isolated creation API, temporary projects and fixture model configurations. No real provider calls. The PR description identifies the committed candidate containing this source and these artifacts.

- `text-escape.png` and `text-escape.webm`: follow the text case of `canvas_selection_history.mjs`: create/select text, exercise copy/delete/undo, enter inline editing, type ABC and delete C, then press Escape while chat has staged references. The editor closes and AB remains visible. The previous run timed out waiting for that textarea to detach.
- `reference-escape.png` and `reference-escape.webm`: follow the first reference-drag case of `node_connections.mjs`: keep keyboard focus in chat, drag the image reference port, then press Escape. The pending connection preview disappears. The previous run retained one preview after cancellation.
- Previous failures: https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47181192889/job/144520613998

Local validation passed: all seven previously failing scripts, `context_menu_dismissal.mjs`, all nine node-connection combinations, three production-preview journeys (`first_last_frame_connections`, `composer_expansion`, `canvas_selection_history`), 19 related Node tests, production build, browser manifest/locale checks and i18n check. Performance sampling asserts real pan/node movement; no speed improvement is claimed.

Local environment: Windows, Node 26.13.0, Python 3.14.7, Chrome 158, Playwright Core 1.65.1. Full Linux Release checks and Nightly remain for CI. Recordings show focused portions of the regression journeys; the complete script results above were checked separately.

## 中文

录屏和截图来自本分支的实际隔离测试：文本编辑按 Escape 后保留 AB 并退出编辑；键盘焦点仍在聊天区时，参考连线拖动可被 Escape 取消。原始 Nightly 分别卡在编辑框未移除和连线预览未消失。全部原失败脚本及相关检查已在本机通过，完整 Linux CI 尚待运行。使用临时工程和模型替身，没有真实模型调用，也不宣称性能提升。
