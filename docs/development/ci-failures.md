# CI 失败模式
# CI failures

## Release Python suite (baseline 42263495)

Re-checked the eight failures reported for the release Python suite on upstream main
(`efc9dbe9`) with the locked dependencies. All eight now pass; the development between
the baseline and main resolved them, so no single targeted fix is responsible. The
verification ran locally on Python 3.12.3 rather than ubuntu-22.04 CI, so a maintainer
should confirm on a CI run before closing.

| Case | Baseline failure | Status |
| --- | --- | --- |
| `tests/test_agent_gateway.py::test_batch_hide_is_atomic_and_replayable` | description length 161 exceeds 120 | passes |
| `tests/test_cli.py::test_all_cli_business_commands_have_help` | `--file` / `--model` absent from rendered output | passes |
| `tests/test_cli.py::test_parser_error_shows_specific_command_help` | `--file` / `--model` absent from rendered output | passes |
| `tests/test_creation_generation_service.py::test_hidden_source_generation_frozen_history_restart_and_idempotent_command` | `IndexError: tuple index out of range` | passes |
| `tests/test_creation_storage.py::test_byte_verified_cache_detects_rewrites_with_unchanged_file_signature[head]` | expected `ProjectError` was not raised | passes |
| `tests/test_creation_storage.py::test_byte_verified_cache_detects_rewrites_with_unchanged_file_signature[ancestor]` | expected `ProjectError` was not raised | passes |
| `tests/test_runtime_readiness.py::test_runtime_catalog_can_skip_probes_and_check_one_harness` | `not_installed` instead of `checking` | passes |
| `tests/test_self_hosted.py::test_video_reference_acceptance_follows_model_rules` | expected `ProjectError` was not raised | passes |

The extra tool-lifecycle assertion from PR #158 run 42224427798 did not reproduce in
three consecutive local runs and is recorded as a separate follow-up.

The OpenCode hang tracked as #162 is unrelated and was not verified here.

本文件记录 Release checks 与 nightly 中已知的环境或时序敏感失败模式，以及区分偶发失败与真实回归的判别方法。修复一个模式后应更新本文件；出现新模式时补入新条目。已知时序敏感用例的清单见 [`scripts/nightly/flaky-watchlist.txt`](../../scripts/nightly/flaky-watchlist.txt)，nightly 的 flake triage lane 会按它输出波动率。

## 判别偶发失败与真实回归

- 先确认失败是否可复现于同一 SHA：对比该 commit 在同一分支上的近期运行结果；一个失败随后在同 SHA 上转绿，属于偶发信号，不属于该 PR 的回归。
- Python 套件失败时查看 nightly flake triage 的分类：`flaky`（失败子集重跑通过）与 `fail`（重跑仍失败）含义不同；watchlist 用例的 3 次连跑结果给出波动率。
- Release checks 先运行静态门禁，再并行运行 Python、前端/打包、浏览器旅程和桌面安装检查。测试线失败不取消其他测试线。最终汇总允许按变更范围跳过的检查和明确关闭的静态检查。判别时同时查看静态检查、各测试线和最终汇总。
- Release checks runs the static gate first, followed by independent Python, frontend/package, browser and desktop installer checks. The aggregate accepts skips justified by the change scope or an explicitly disabled static gate. Check the static result, individual jobs and aggregate when diagnosing a failure.

## 已知时序敏感模式（2026-11 观测）

| 模式 | 涉及用例 | 现象 |
| --- | --- | --- |
| CLI 帮助文本受 ANSI 与终端宽度影响 | `test_cli.py::test_all_cli_business_commands_have_help`、`test_cli.py::test_parser_error_shows_specific_command_help` | 着色帮助输出导致断言不稳定 |
| worker 调度时序竞争 | `test_tool_lifecycle.py::test_another_live_worker_is_not_marked_interrupted`（`running` 与 `queued`）、`test_agent_gateway.py::test_batch_hide_is_atomic_and_replayable`（计数上限） | 并发 worker 状态翻转先于断言 |
| 字节校验缓存重写探测 | `test_creation_storage.py::test_byte_verified_cache_detects_rewrites_with_unchanged_file_signature[head]`、`[ancestor]` | 文件签名不变时缓存行为受探测顺序影响 |
| runtime readiness 探针状态 | `test_runtime_readiness.py::test_runtime_catalog_can_skip_probes_and_check_one_harness`（`not_installed` 与 `checking`） | 探针进行中状态被断言捕获 |
| 生成服务重启历史 | `test_creation_generation_service.py::test_hidden_source_generation_frozen_history_restart_and_idempotent_command` | 重启路径上偶发 IndexError |
| 视频参考验收规则 | `test_self_hosted.py::test_video_reference_acceptance_follows_model_rules` | 同一输入偶发不同判定 |

以上用例已于 2026-11-07 登记 watchlist，由 nightly 观测波动率；修复后从 watchlist 与本表移除。

## Workspace keyboard upload / 工作区键盘上传

[Nightly #34](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47300922130/job/144931968554)
failed at `workspace_modes.mjs:789`, waiting for `filechooser` after End focused
the upload button. A Chromium probe with Playwright 1.58.2 reproduced this
failure shape by delaying file-chooser interception enablement by 150 ms.
The page now keeps a chooser listener active before navigation and retains
the End-to-Enter keyboard sequence, while checking one event and the original
saved bytes. This addresses the demonstrated subscription race; it does not
prove that race caused the original CI failure.

Nightly #34 在 End 将焦点移到上传按钮后，等待 `filechooser` 超时。
本地将 Playwright 1.58.2 的文件选择器拦截启用延迟 150 ms，复现了相同错误形态。
测试现提前订阅事件，保留 End 获得焦点后直接发送 Enter 的操作，并校验只打开一次选择器及保存后的原始字节。
这修复了已复现的订阅竞态，但不能证明原 CI 就发生了同样的时序。

Set `CREATION_BROWSER_EVIDENCE` to an output directory to retain the workspace
input-event ring and failure screenshot, plus a trace covering the rail and
later checks. The production lane sets it and uploads complete script logs
and evidence under `production-browser-results`. On Windows, wait until the
original provider has entered the closed generation gate before sending chat:
the published `running` snapshot alone can still overlap the generation
checkpoint and reject the draft flush with `storage_busy`. This preserves both
running tasks for the mode-switch assertions without retrying any submission.
For isolated local validation, give the native skill reader writable
`XDG_DATA_HOME`, `XDG_CACHE_HOME` and `XDG_STATE_HOME` directories; a denied global
OpenCode log otherwise rejects the turn with `agent_dependency_unavailable`.
Windows, Node 24.14.1 and Chromium 145 passed the isolated bilingual rail,
delayed-subscription and full production-preview and dev-server checks. Linux CI and the
required Node 24.22.1 runtime remain separate validation.

设置 `CREATION_BROWSER_EVIDENCE` 可保留最近的输入事件、失败截图以及工具栏之后检查的 trace。
生产通道自动设置并将完整脚本日志和证据上传到 `production-browser-results`。
Windows 中等待原生成任务实际进入受控等待后再发送助手消息，避免仅看到 `running` 快照时，
草稿保存仍与生成状态提交争锁；保留两个运行中任务的模式切换断言，不重试提交。
本地验证还需为原生技能读取设置独立且可写的上述三个 XDG 目录，避免全局 OpenCode 日志无权限造成
`agent_dependency_unavailable`。本地中英文上传、延迟订阅及完整生产预览与开发服务器旅程已通过；
Linux CI 和要求的 Node 24.22.1 环境仍需单独验证。

## Canvas pointer tests at reduced zoom

The toolbar top-bar test timed out on both main and PR #689 at 50% zoom. The center of the fixture node was behind the left rail, so the drag pressed Add Text. Use an exposed point on the node and check its hit target before sending pointer input. [Main run](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47344640055/job/145081431931) · [PR run](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47378835105/job/145201585744)

## Python shard inventory after adding a test module

The core shard failed on both main and PR #698 because the Ark availability test was missing from the shard manifest. Register each new test module in one shard and run the existing inventory test. [Main run](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47460479983/job/145484772476) · [PR run](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47484854000/job/145564214390)

## Running generation and assistant drafts

PR #741's auxiliary-panels browser test saw the generation job become
`running` before the fixture provider reached its closed gate. The assistant
draft then overlapped a generation checkpoint and got a 409. Wait for the
provider fixture to observe the exact job ID before typing or sending the
draft. Keep the generation active for the panel assertions.
[Assistant browser job](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47893226604/job/146889453128)

## Detached browser process cleanup on POSIX

PR #741's frontend lane sampled an orphan just after its process group was
signaled. `ps` still showed it runnable. Allow a bounded interval for the
process to disappear or become a zombie and fail if it remains runnable.
[Frontend job](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47893226604/job/146889452880)

## Packaged runtime dependency resolution

A Windows installer rerun and the independent Linux wheel check resolved FastAPI 0.165.1 with OpenTelemetry API 1.46.0. FastAPI passed positional arguments that the newer logging API accepts only as keywords, so HTTP requests returned 500. The wheel declares the compatible OpenTelemetry range until FastAPI supports the new API. Desktop packaging also constrains wheel dependencies to the repository lock. Verify fresh wheel installation and both desktop builds when changing these constraints. [Windows run](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47382086691/job/145228863573) · [Linux run](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47389658023/job/145239847848)

## Browser assertions for canonical project URLs

The [main run after #745 and #741](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47975147025)
failed in bilingual defaults, first-run setup, and the example picker.
These journeys expected the root URL after a project opened. Verify the
canonical `/projects/<id>` path against the actual opened project. The
onboarding and example journeys also verify that the source query
parameter survives when setup is dismissed.
In the assistant-session replay, history was closed after a click while
the active draft was still loading. Wait for the draft to reappear after
reload before opening history and checking the persisted inactive title.

## CLI transport in generation checks / 生成检查的 CLI 传输方式

[PR #750](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47989003013) exposed two assumptions about the old default HTTP address. Set an explicit test URL when a fixture replaces the HTTP transport. For the Agent CLI, run the wait command from the accepted receipt in a workspace with no HTTP discovery entry and verify the persisted job completes.

[PR #750](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/47989003013) 暴露了对旧版默认 HTTP 地址的两处依赖。替换 HTTP 传输层的夹具应显式配置测试地址。Agent CLI 测试应在无 HTTP 服务发现记录的工作区运行回执里的等待命令，并核对持久化的任务状态。

## CodeQL findings in a successful run / 扫描成功时的 CodeQL 告警

A successful analysis means GitHub processed the results. Also check the open alerts on the PR merge ref. [PR #750](https://github.com/ThinkFlowLab/OpenDirector/pull/750) had two exception exposure alerts in legacy migration detection while the workflow was green. Return codes from a fixed catalog and test both the top-level failure and the issues reported for individual projects.

分析成功表示 GitHub 已处理扫描结果。还要检查 PR 合并引用上仍开启的告警。[PR #750](https://github.com/ThinkFlowLab/OpenDirector/pull/750) 的迁移检测接口在工作流通过时仍有两条异常信息暴露告警。接口应从固定目录返回错误代码，并测试检测整体失败与单个工程问题这两条路径。

## 历史注记

- 2026-11-07 前，Release checks 为单 job 顺序执行：Python 套件失败会静默跳过后续的契约检查、生产构建、wheel 验证与浏览器阶段（#158 之前，run 42224427798 印证）。现各步骤独立运行，失败不再互相掩盖。
- Release checks 现为可复用工作流 [`release-checks.yml`](../../.github/workflows/release-checks.yml)，由 [`ci.yml`](../../.github/workflows/ci.yml) 与 nightly 共用；修改检查内容时两处入口自动一致。
