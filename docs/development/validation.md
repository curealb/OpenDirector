# 开发验证指南

本文件维护可复现的检查入口和证据规则，不保存随版本失效的累计通过数量。启动说明见 [根目录 README](../../README.md)，交付门槛见 [发展路线](roadmap.md)。

## 环境与基本命令

在仓库根目录执行。Node.js 版本见 [`.nvmrc`](../../.nvmrc)，前端依赖见 [`package.json`](../../package.json)，Python 依赖见 [`requirements.txt`](../../requirements.txt)。使用自己的虚拟环境，不依赖其他开发者的绝对路径或相邻仓库。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[test]"
npm exec --no -- opencode --version

npm test
.venv/bin/python -m pytest tests -q
.venv/bin/lint-imports
npm run build
npm run check:i18n
.venv/bin/python scripts/generate_contracts.py --check
```

内置 Agent 安装验证必须实际执行上述 OpenCode 版本命令，不能只检查文件存在。不要跳过 `opencode-ai` 的安装脚本；若依赖安装不完整，在仓库根目录重新执行 `pip install -v -e .`；安装钩子会运行 npm 安装、前端构建和 OpenCode 版本校验。

`tests/test_native_runtime.py` 默认使用 CLI 和技能发现替身检查新会话、恢复会话及工程写入。真实 bundled OpenCode 集成测试需设置 `OPENDIRECTOR_REAL_CLI=1`；它使用模拟模型服务，不调用付费模型，在独立进程中限制运行时间，超时输出阶段和线程堆栈并终止跟踪到的 CLI 进程。Linux 上的故障注入还检查超时后进程已退出，其他平台的进程树清理需要相应平台验证。安装验证仍须运行上述版本命令。

Release checks runs these real CLI cases in a dedicated `Bundled OpenCode model gateway regression` step with `OPENDIRECTOR_REAL_CLI=1`. This uses local mock models and must verify final text, tool-result continuation, request counts, persisted assets and session resumption, not merely HTTP 200 or process startup. Gateway tests must also distinguish a properly terminated HTTP body from interrupted streaming and cancellation. Fresh Default `hello` cases exercise plain and reasoning streams through the actual bundled runtime, require exactly one provider request (including auxiliary calls), no native or business tool calls, and the complete reply on disk. The runtime tool surface remains enabled; model replies are simulated.

Windows 使用对应虚拟环境的 Python 路径。涉及真实媒体探测、工具处理或对应测试时，需要 PATH 中的 `ffmpeg` 和 `ffprobe`；视频处理使用 `libx264` 编码器，可通过 `ffmpeg -encoders` 检查是否包含它。不因纯文档修改而运行全部生成或媒体测试。

macOS 使用 README 中的 `python3.12` 环境准备命令，避免误用系统旧版 `python3`。安装验证需使用全新源码目录、新建 `.venv` 和 `pip install -e .`；构建由 pip 钩子执行，然后通过正式 `serve` 入口检查页面、上传、刷新与服务重启恢复。wheel 与 editable 的隔离验收见 [Python 安装与发布](packaging.md)。实测边界见 [macOS 安装验证记录](macos-install-validation.md)。

前端测试、Python 测试、契约生成检查和构建分别验证不同边界，任意一项不能替代其他相关检查。修改契约时同步更新自动生成文件，再执行一致性检查，不手工维护第二份契约。`scripts/generate_contracts.py` 同时写出 `src/contracts/ruleFacts.generated.ts`。共享的比例、时长、字节上限和菜单推导以 `packages/core/src/opendirector/domain/rule_facts.py` 为准。

Consult the [development lessons](lessons.md) when selecting relevant scenarios, and verify against the current code and tests. For model capability or parameter changes, trace representative input from the entry point through backend validation to the provider request, and check that rejected input does not create a job. For imports, references, navigation, or asynchronous tasks, inspect persisted identities and actual execution inputs after conversion or recovery.

## CI 阶段契约 / CI stage contract

以下是 [#273](https://github.com/ThinkFlowLab/OpenDirector/issues/273) 的目标契约。文档发布不等于工作流、筛选或仓库规则已启用；切换前遵守下方过渡约束。L1–L5 表示覆盖范围，以下阶段表示运行时机，两者分别判断。默认自动化使用模型替身，不调用付费服务或真实 GPU；现有明确启用的 bundled CLI 回归仍使用本地模型替身。

This is the target contract for [#273](https://github.com/ThinkFlowLab/OpenDirector/issues/273). Publishing it does not activate workflows, selection or repository rules; retain the transition safeguards below. L1–L5 describes coverage, while the stages below describe execution timing. Default automation uses model stubs, with no paid-provider or real-GPU calls. The explicitly enabled bundled CLI regression continues to use local model stubs.

| Stage / 阶段 | Trigger / 触发 | Responsibility / 职责 | Target budget / 目标预算 |
| --- | --- | --- | --- |
| Local / 本地 | Before commit and PR creation / 提交及提出 PR 前 | One `.pre-commit-config.yaml` for staged-file hooks and an explicit whole-PR diff check, shared by users and agents. No ready tests. / 同一配置用于暂存文件 hook 和覆盖整个 PR 差异的显式检查，用户与 agent 共用；不跑 ready。 | Fast static feedback; measure warm runs separately from setup / 快速静态反馈，暖运行与初始化分别计时 |
| PR | Open, reopen and update, including drafts / 提出、重开及更新，包含 draft | CI repeats the same static configuration before ready: frontend units, Python ready, i18n, browser locale/manifest, imports, generated contracts, production build, wheel verification and browser gate including voice and assistant auxiliary panels. Every PR also runs security scanning. / 静态复核通过后跑 ready：前端单元、Python ready、国际化、浏览器语言与清单、分层导入、生成契约、构建、wheel 和包含语音及助手辅助面板的浏览器 gate；每个 PR 另跑安全扫描。 | Entire PR gate ≤30 min / 整个 PR 门禁 ≤30 分钟 |
| Merge queue / 合并队列 | `merge_group: checks_requested`, before main changes / main 更新前 | Test latest main plus preceding queued PRs and this PR. Repeat PR checks and add Python merge; all required checks must succeed before merging. / 验证最新 main、前序排队 PR 与当前 PR 的组合；复跑 PR 检查并增加 Python merge，必需检查全部成功后才能合入。 | Entire queue gate ≤30 min / 整个队列门禁 ≤30 分钟 |
| main | Push after successful queue merge / 队列成功合并后的 push | Collect merged SHA, successful queue checks and artifacts; prove they correspond to merged content. No routine full-suite rerun. Missing or unprovable evidence blocks release and requires checks on the exact main SHA. / 归集合并 SHA、成功队列检查与产物，证明其对应合并内容；常规不重跑完整套件。证据缺失或无法对应时阻止发布，对准确 main SHA 补跑。 | Evidence collection / 证据归集 |
| Nightly / 夜间 | `0 18 * * *` UTC, next day 02:00 Asia/Shanghai; manual dispatch / 定时或手动 | Python nightly, flake watchlist, browser extended/extendedFixture, production, perf and daily benchmark. Advisory failures are tracked; no automatic tags. Do not repeat PR/queue suites except intentional watchlist reruns. / 运行 Python nightly、flake watchlist、浏览器扩展与独立 fixture、生产、性能及每日基准；advisory 失败须跟踪，不自动打 tag；除明确的 watchlist 重跑外，不重复 PR/队列套件。 | Flake triage ≤60; extended ≤60; production ≤45; perf and benchmark each ≤30 min / flake 分诊 ≤60、扩展 ≤60、生产 ≤45、性能与基准各 ≤30 分钟 |

预算针对相应阶段的墙钟耗时，不是并行 job 上限之和，也不是允许降低覆盖的理由。L1+L2 只由 [`release-checks.yml`](../../.github/workflows/release-checks.yml) 实现；调用方传递 Python 筛选参数，不复制命令清单。Python 层级、迁移表达式和命令见下方「Python 分层与迁移」；目标机型轴落地后，PR 选择 `cpu and ready`，队列选择 `cpu and (not nightly)`，nightly 选择 `cpu and nightly`，迁移期的未标记用例仍须保留。

Budgets measure stage wall time, not the sum of parallel job limits, and never justify losing coverage. [`release-checks.yml`](../../.github/workflows/release-checks.yml) remains the sole L1+L2 implementation; callers supply Python selection rather than duplicating command lists. See “Python layers and transition” below for commands and migration expressions. After hardware tagging lands, the target selections are `cpu and ready` for PRs, `cpu and (not nightly)` for the queue and `cpu and nightly` for nightly; transitional unmarked cases must remain included.

### 过渡与必需检查 / Transition and required checks

当前 [`ci.yml`](../../.github/workflows/ci.yml) 对 PR、`merge_group: checks_requested` 和 main push 开启静态门禁；纯文档 PR / 合并组合按下方白名单跳过重检查，其余仍跑全量 Python。[`nightly.yml`](../../.github/workflows/nightly.yml) 保留 gate-parity 和全量 Python flake 分诊。已注册 CI 层 mark，安全扫描见下方独立工作流；机型轴已注册并选择 CPU，合并队列强制配置与 main 证据归集仍是后续交付。当前 job 限额见下方静态检查说明；PR 和队列各 30 分钟是阶段目标，不代表已强制端到端总上限。

Currently [`ci.yml`](../../.github/workflows/ci.yml) enables static checks on PRs, `merge_group: checks_requested` and main pushes. Documentation-only PRs and merge groups use the allowlist below to skip heavy checks; other changes retain full Python selection. [`nightly.yml`](../../.github/workflows/nightly.yml) retains gate parity and full-suite Python flake triage. CI-layer marks are registered. Security scanning uses the independent workflow below; CPU hardware tagging and selection are active; merge-queue enforcement and main evidence collection remain follow-up delivery. Current job limits are documented below; 30 minutes each for PR and queue are stage targets, not enforced end-to-end deadlines.

- 本地 hook 可未安装或被绕过，不能在 GitHub 上普遍阻止 PR 创建。必需 CI 必须复核同一配置；静态失败阻止启动重测试，并使稳定汇总检查失败。/ Local hooks can be absent or bypassed and cannot universally prevent PR creation. Required CI repeats the same configuration; static failure blocks heavy jobs and fails the stable aggregate.
- 纯文档变更可跳过重 Python/浏览器任务，但必须保留稳定的必需检查，报告跳过依据并成功结束。合并队列按整个 merge-group 差异判断，不能只看最后一个 PR；无法确定范围时执行完整门禁。/ Documentation-only changes may skip heavy Python/browser jobs, but a stable required check must report the reason and succeed. Queue filtering covers the whole merge-group diff, not only its last PR; uncertain scope runs the full gate.
- 所有必需工作流，包括静态、安全和按路径运行的插件检查，先支持 `merge_group` 并返回有效结果，再通过仓库保护规则强制合并队列和必需检查，禁止常规直接 push 或绕过。先确认平台支持和管理权限。/ All required workflows, including static, security and path-filtered plugin checks, must support `merge_group` and return a valid result before repository rules enforce the queue and required statuses, preventing routine direct pushes or bypasses. Confirm platform support and administrative access first.
- 在并发 PR 组合、失败阻止合入及纯文档组合都验证通过、且规则已强制生效之前，保留 main 的完整门槛和 nightly gate-parity；之后才启用 PR ready 子集、main 证据归集及 nightly 去重。无法启用队列时保留当前门槛并记录阻塞，不静默退回合并后测试。/ Retain the full main bar and nightly gate parity until concurrent PR combinations, failed-merge prevention and documentation-only groups are validated and enforcement is active. Only then activate PR ready selection, main evidence collection and nightly deduplication. If the queue cannot be enabled, keep the existing bar and record the blocker rather than silently accepting post-merge testing.

浏览器 lane 只由 [`tests/browser/manifest.json`](../../tests/browser/manifest.json) 管理，插件保持按路径运行。真实引擎、服务及 GPU 车道属于后续计划；人工 UX smoke、质量样例和 manual 浏览器检查不进入默认 CI。L5 仍是每周或发布前的后续稳定性工作。

Browser lanes are owned only by [`tests/browser/manifest.json`](../../tests/browser/manifest.json); plugin checks remain path-filtered. Real-engine, provider and GPU lanes are follow-up plans. Human UX smoke, quality samples and manual browser checks stay outside default CI. L5 remains follow-up stability work for weekly or pre-release execution.

<a id="release-checks-contract"></a>

## Release checks 约束 / Release checks contract

| 约束 / Rule | 验收 / Acceptance |
| --- | --- |
| **稳定门禁 / Stable required check.** 保留 `checks / checks` 作为 Ruleset 入口。汇总只读取 GitHub `needs` 提供的 job 状态和静态范围判定。 / Keep `checks / checks` as the Ruleset entry point. The aggregate reads upstream job results and the static scope decision through GitHub `needs`. | 任一必跑 job 失败、取消或意外跳过时，汇总失败。只有范围判定或调用方配置明确允许时，才接受跳过。 / Fail the aggregate on failure, cancellation or an unexpected skip. Accept a skip only when the scope decision or caller configuration authorizes it. |
| **测试分片独立 / Independent test shards.** 每个测试 job 在本 job 内准备输入、执行测试、核对结果。JUnit 和耗时报告供诊断，测试与汇总门禁均不以其他 job 的测试产物为输入。 / Prepare inputs, run tests and verify results within the owning job. JUnit and timing reports support diagnostics. Test jobs and the aggregate consume no test artifacts from other jobs. | 更改重跑逻辑时，用 GitHub Actions 的 `Re-run failed jobs` 验证已通过的 job 状态可复用，重跑通过后汇总也通过。 / When changing retry behavior, verify in GitHub Actions that `Re-run failed jobs` reuses successful job results and the aggregate passes after the failed job succeeds. |
| **覆盖归属 / Coverage ownership.** 按[分片登记](#python-shard-registration)在同一个 job 内核对完整清单，确保每个测试模块恰好分配一次，代表用例仍在必测范围内。全量执行时，由各分片确认自己的代表用例通过。 / Follow [shard registration](#python-shard-registration) to audit the full inventory in one job. Assign each test module exactly once, keep required representatives in scope, and verify representatives in their owning shards in full runs. | 核对漏文件、重复文件和代表用例。文件归属与代表用例核对只能证明这两个范围；逐用例 ID 一致性需要对照实际分片的收集结果。 / Verify missing and duplicate file assignments and the required representatives. A claim of exact test ID parity requires comparing the actual shard collections. |

## PR 前轻量静态检查 / Lightweight checks before a PR

静态工具独立安装，不需要安装应用、模型、ffmpeg 或浏览器。使用 Python 3.11+；Windows 可将下方 `python` 替换为 `.venv/Scripts/python.exe`。在仓库根目录执行：

Install the static tools separately with Python 3.11+; no application, model, media or browser dependencies are needed. On Windows, use `.venv/Scripts/python.exe` as appropriate. Run from the repository root:

```sh
python -m pip install -r requirements-static.txt
python -m pre_commit install
```

安装 hook 后，正常 `git commit` 会对暂存文件运行 [统一配置](../../.pre-commit-config.yaml)。失败会阻止提交；空白、换行和文件结尾检查可能自动修改文件，需审阅修改并重新暂存、提交。首次运行需要联网安装隔离的 hook 环境；actionlint 的 Go 工具链由 pre-commit 管理，首次初始化不代表后续检查耗时。不会运行单元测试、构建、ready 或真实服务调用。

Once installed, the hook checks staged files on normal `git commit`. Failures block the commit. Whitespace and line-ending hooks may fix files; review and stage the fixes before committing again. The first run needs network access to initialize isolated hook environments, including pre-commit's managed Go toolchain for actionlint. Initialization time is separate from warm check time. These hooks do not run tests, builds, ready suites or real services.

提出 PR 前，先提交全部拟交付的修改，再更新目标分支引用并检查整个 PR 差异，避免只检查最后一次提交。以下以本仓库的 `upstream/main` 为例；如果目标远端名为 `origin`，相应替换远端与引用。用户和 agent 使用相同命令，检查失败或自动修改文件时先修复、重新提交并重跑：

Before opening a PR, commit all intended changes, fetch the target branch and check the entire PR diff rather than only the last commit. Replace `upstream` with `origin` if that is your target remote. Users and agents use the same command; fix failures or automatic edits, commit again, and rerun:

```sh
git fetch upstream main
python -m pre_commit run --from-ref upstream/main --to-ref HEAD
```

该范围命令检查 merge-base 到 HEAD 的已提交差异，不包含未提交文件。提交前可用 `python -m pre_commit run --files path/to/file` 提前检查；`python -m pre_commit run --all-files` 用于显式全仓审计，不要求本 PR 批量重排历史文件。配置变更后建议执行全仓审计，记录既有失败，不能把仅检查配置文件通过解释为已有代码全部合规。

The range command checks committed changes from the merge base to HEAD, excluding uncommitted files. Use `python -m pre_commit run --files path/to/file` for an early check or `python -m pre_commit run --all-files` for an explicit repository audit. Configuration changes should be audited against all files, recording existing failures; a passing config-only check does not establish repository-wide compliance. This change does not require bulk reformatting historical files.

检查包括 YAML/JSON/TOML 与 Python 语法、合并冲突标记、Python 调试语句、文件结尾与混合换行、尾随空格，以及 GitHub Actions workflow 语法。Markdown 保留双空格硬换行。actionlint 不调用可选 shellcheck/pyflakes，避免额外平台工具依赖。未引入 GPU/CUDA、Buildkite、模型专用检查、提交签名改写或全仓类型/风格迁移。

Checks cover YAML/JSON/TOML and Python syntax, conflict markers, Python debug statements, file endings, mixed line endings, trailing whitespace and GitHub Actions workflow syntax. Markdown hard line breaks are preserved. actionlint disables optional shellcheck/pyflakes integrations to avoid extra platform toolchains. GPU/CUDA, Buildkite, model-specific checks, commit sign-off rewriting and repository-wide typing/style migrations are excluded.

本地 hook 可未安装或被绕过，不能保证阻止 GitHub 上所有 PR 的创建。PR 与 main push 的 Release checks 在独立 static job 中安装 `requirements-static.txt` 并执行同一配置。PR 检查 base 到测试用合并提交的差异，push 检查 before 到 HEAD 的差异；只有需要范围比较的 static checkout 拉取完整历史，其他 job 保持浅克隆。手动或首次 push 的全仓审计无需完整历史。

Local hooks can be absent or bypassed. PR and main Release checks run the same configuration in a separate static job. PRs compare base to tested merge HEAD; pushes compare before to HEAD. Only the static checkout needing a range comparison fetches full history; other jobs use shallow checkouts. Manual/initial-push full-file audits do not need full history.

静态通过后，PR 比较 base 与测试用合并 HEAD 的 merge-base 差异；合并队列比较事件 `base_sha` 到整个组合 HEAD，包含前序排队 PR。队列范围判定要求实际 HEAD 等于事件 `GITHUB_SHA`，且 base 是 HEAD 的祖先；缺失、错配或分叉都保守跑完整检查。静态门禁对相同范围执行共享 pre-commit 配置。只有非空差异全部属于根目录 `README.md`、`README.zh-CN.md`、`CONTRIBUTING.md`、`CHANGELOG.md`，或 `docs/` 内的 Markdown、PNG/JPEG/GIF/WebP，才跳过 Python、前端/构建/wheel 和全部 browser matrix。重命名同时检查旧、新路径；文档目录内的代码/配置、AGENTS/skill、工作流、测试、混合变更、空差异或比较失败都跑完整门禁。分类不会访问 PR API，路径使用 NUL 分隔，含空格或中文不会截断。

After static success, PR scope selection compares the PR base and tested merge HEAD from their merge base. Queue selection compares the event `base_sha` with the entire group HEAD, including preceding queued PRs. Queue selection requires the checked-out HEAD to match the event `GITHUB_SHA` and the base to be its ancestor; missing, mismatched or diverged ranges retain full checks. The static gate runs the shared pre-commit configuration over the same range. Heavy Python, frontend/build/wheel and all browser matrix jobs are skipped only for a nonempty diff entirely within root `README.md`, `README.zh-CN.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, or Markdown/PNG/JPEG/GIF/WebP under `docs/`. Renames check both old and new paths. Code/configuration under docs, AGENTS/skills, workflows, tests, mixed changes, empty diffs and unavailable comparisons keep the full gate. Selection needs no PR API; NUL-delimited paths preserve spaces and non-ASCII names.

main push、手动运行和 nightly 保持完整检查；`merge_group` 已接入相同完整门禁，不切换 Python ready 筛选。需要重检查时，Python（导入、契约、全量 pytest、bundled OpenCode）、前端/构建/wheel 和浏览器并行执行，browser `fail-fast: false`；一条失败不取消其余旅程。

Main pushes, manual runs and nightly retain full checks. Merge groups use the same full gate; Python ready selection remains disabled. When heavy checks are required, Python (imports, contracts, full pytest and bundled OpenCode), frontend/build/wheel and browser jobs run in parallel with browser fail-fast disabled; one failure does not cancel other journeys.

Windows CLI 通过真实 MCP 管道验证中文和表情符号的写入、重放和读取，并核对大型动效文档保存后的完整源码。

`windows-cli` 在 Windows 和 Python 3.14 上安装锁定依赖，运行 `python -m pytest tests/python/desktop/test_launcher.py -q`（限时 15 分钟）。它启动安装后的 `opendirector.exe serve`，检查首页和健康接口，并单独验证父进程管道打开时 API 能启动、管道关闭后能退出。同一任务还用真实子进程模拟 `taskkill` 超时、非零退出和未能终止进程，验证停止后可继续使用会话。还会在服务启动后安装一个模拟 ACP 协议的 dsh 命令，验证进程内重新检测、登录状态和移除命令。DSH 工作目录检查覆盖目录准备和进程启动被拒、模拟 ACP 工具报告访问被拒、手动重试、实际 Windows ACL 回滚及目录外权限不变。该检查独立于桌面安装包的路径筛选。

On macOS, run the opt-in native DeepSeek workspace test with a new, dedicated pytest `--basetemp` outside the system temporary directory. DSH can allow writes to temporary storage, so a sibling file there cannot establish ordinary directory isolation. Never reuse a nonempty directory for this option.

在 macOS 上手动验证 DeepSeek 工作目录时，请将 pytest 的 `--basetemp` 设为系统临时目录以外全新的专用测试目录。DSH 可能允许写入临时存储，该处的同级文件无法证明普通目录的隔离效果。切勿复用非空目录。

The Windows CLI job verifies Unicode writes, replay and reads over MCP pipes, then compares a large Motion document with its persisted source.

The `windows-cli` job installs locked dependencies on Windows with Python 3.14 and runs `python -m pytest tests/python/desktop/test_launcher.py -q` with a 15-minute job timeout. It launches the installed `opendirector.exe serve`, checks the home page and health endpoint, and separately verifies API readiness with the parent pipe open and shutdown on EOF. It also starts a real child and simulates a taskkill timeout, a nonzero exit and an ineffective success to verify that the conversation can resume. It also installs a test dsh executable speaking ACP after startup and checks rediscovery, authentication state and removal without restarting the service. DSH workspace checks cover interrupted setup, process launch denial, simulated ACP access denial and explicit retry, plus actual Windows ACL rollback and unchanged access outside the workspace. Desktop installer path filters do not affect this job.

最终 `checks` 汇总保留现有必需检查名称并始终执行。只有 static 成功且提供明确的 `docs_only`、正数变更路径数、PR / merge-group 事件和跳过决定时，才接受重检查线的 skipped；汇总会报告依据。任何失败、取消、意外跳过、无效决定或缺失回执仍失败。只有调用方显式关闭静态检查时，static 自身才允许 skipped，且此时必须跑重检查。静态失败造成的依赖跳过不能通过汇总。

The final `checks` aggregate preserves its required-check name and always runs. Only successful static checks with an explicit `docs_only` decision, a positive changed-path count and a PR or merge-group event can authorize skipped heavy lanes; the summary reports that evidence. Failures, cancellations, unexpected skips, invalid decisions and missing receipts still fail. Only an explicitly disabled static lane may itself be skipped, in which case heavy lanes must run. Dependency skips after static failure cannot pass the aggregate.

可复用工作流的 `static-checks` 默认关闭，由 `ci.yml` 开启；nightly 不重复静态检查。CI 不提交自动修复，hook 修改文件仍视为失败。PR 阶段预算先按 30 分钟；当前 static 上限 10 分钟，Python、前端和每个浏览器 job 各 30 分钟，汇总 5 分钟。这些仍是各 job 限额，不能相加或解释为已强制的阶段总上限；后续按实际测量改进端到端耗时。

The reusable workflow's `static-checks` defaults to false and is enabled by `ci.yml`; nightly does not duplicate static checks. CI never commits automatic fixes; hook edits remain failures. The PR stage budget is 30 minutes for now. Static has 10 minutes, Python/frontend/each browser job 30 minutes, and the aggregate 5 minutes. These remain per-job limits, not a summed or enforced workflow-wide deadline; improve end-to-end time using actual measurements.

### 合并组合与插件检查 / Merge groups and plugin checks

[`ci.yml`](../../.github/workflows/ci.yml)、[`codeql.yml`](../../.github/workflows/codeql.yml) 和 [`dsh-plugin.yml`](../../.github/workflows/dsh-plugin.yml) 均响应面向 main 的 `merge_group: checks_requested`，默认 checkout GitHub 提供的组合 SHA，不按最后一个 PR 的 head 执行。静态检查仍集成在唯一的可复用 Release checks 中；没有第二份静态工作流。队列运行按 `run_id` 隔离，不会被同一 PR 的更新取消。事件语义见 [GitHub merge_group](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#merge_group)。

[`ci.yml`](../../.github/workflows/ci.yml), [`codeql.yml`](../../.github/workflows/codeql.yml) and [`dsh-plugin.yml`](../../.github/workflows/dsh-plugin.yml) handle `merge_group: checks_requested` targeting main. Default checkout tests GitHub's combined SHA, not the final PR's head. Static checks remain inside the single reusable Release checks workflow. Queue runs are isolated by `run_id` and are not cancelled by PR updates. See [GitHub merge_group](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#merge_group).

DSH 工作流对 PR、main push 及合并组合均返回稳定的 `tests` 结果；移除事件级 `paths` 过滤，以免 required check 永久等待。在任务内用 `select_checks.py --dsh` 比较整个事件差异，仅插件目录、DSH 工作流、安装验证脚本或范围选择脚本有变更时运行插件测试并试装打包产物。重命名检查新旧两侧；差异为空、基线未知、队列 SHA 不匹配或比较失败时都运行插件测试。无相关变更时任务成功并在 summary 中报告跳过依据，不把失败或取消改写为成功。

DSH reports a stable `tests` result on PRs, main pushes and merge groups. Event-level `paths` filters are removed to avoid a required check remaining pending. Inside the job, `select_checks.py --dsh` compares the entire event diff and runs plugin tests and installs the tarball for changes to the plugin directory, DSH workflows, installation check or selector script. Both sides of renames count. Empty diffs, unknown baselines, mismatched queue SHAs and comparison errors run plugin tests. Unrelated changes produce a successful job with a summary explaining the skip; failures and cancellations are not rewritten as success.

本地真实 Git 仓库测试覆盖“前序代码/插件 PR + 最后纯文档 PR”、纯文档组合、分叉/缺失/错配 SHA、重命名、选择结果到汇总结果的传递。它们不等于真实合并队列验收；在 PR7 强制规则前，需在 GitHub 验证并发组合、纯文档组合、失败阻止合入及所有 required check 的实际名称。main、手动及 nightly 仍保留现有完整门槛，PR/队列也未切换 Python 分层筛选。

Local real-Git tests cover preceding code/plugin changes plus a final documentation-only PR, all-documentation groups, diverged/missing/mismatched SHAs, renames and selector-to-aggregate receipts. They do not constitute live queue acceptance. Before PR7 enforces rules, GitHub acceptance must verify concurrent groups, documentation-only groups, failures blocking merges and actual required-check names. Main, manual and nightly retain the existing full bar; PR/queue Python layer filtering remains disabled.

## PR 安全扫描 / PR security scanning

CodeQL、Release checks 和 DSH plugin checks 在入口工作流按“工作流名称 + 事件 + PR 编号”设置并发组；同一 PR 更新会取消该工作流的旧运行，不同 PR 和工作流互不取消。非 PR 事件按 `run_id` 独立分组且不启用取消，保留每次 main push 的检查和扫描基线。DSH 的范围判断见下方合并队列说明。参见 [GitHub 并发控制](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)。

CodeQL, Release checks and DSH plugin checks group entry workflows by workflow name, event and PR number. Updates cancel outdated runs of the same workflow for that PR; different PRs and workflows do not cancel each other. Non-PR events use a unique `run_id` group with cancellation disabled, retaining checks and scan baselines for every main push. DSH scope selection is described below. See [GitHub concurrency control](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency).

[`codeql.yml`](../../.github/workflows/codeql.yml) 对每个 PR（包含 draft 和纯文档变更）及 main 目标的合并组合独立执行 Python 与 JavaScript/TypeScript CodeQL `security-extended` 分析；不等待 Release checks 的范围筛选。main push 建立合并版本基线，另提供手动运行。两条语言任务并行且互不取消，每条上限 30 分钟，汇总上限 5 分钟；这些不是阶段总墙钟上限。

[`codeql.yml`](../../.github/workflows/codeql.yml) independently runs CodeQL `security-extended` analysis for Python and JavaScript/TypeScript on every PR, including drafts and documentation-only changes, and every merge group targeting main. It does not depend on Release checks scope selection. Main pushes establish the merged baseline; manual dispatch is also available. Language jobs run in parallel without fail-fast cancellation, with a 30-minute limit each and a 5-minute aggregate limit, not a workflow-wide deadline.

扫描使用固定提交的官方 Actions、`build-mode: none` 和不保留 Git 凭证的 checkout，不安装应用依赖、不构建应用、不调用模型。默认 token 只读内容，上传分析结果的任务额外拥有 `actions: read` 和 `security-events: write`。使用 `pull_request` 而非 `pull_request_target`，不读取仓库 secrets；fork PR 仍受 GitHub 的首次贡献者审批策略约束。这是源码安全分析，不替代依赖漏洞或容器镜像扫描，也不能证明不存在漏洞。

Scanning uses pinned official Actions, `build-mode: none` and checkout without persisted Git credentials. It does not install application dependencies, build the application or call models. The default token reads contents; analysis upload jobs additionally receive `actions: read` and `security-events: write`. It uses `pull_request`, not `pull_request_target`, with no repository secrets; GitHub contributor approval policies still apply to fork PRs. Source analysis does not replace dependency or container-image scanning and cannot prove the absence of vulnerabilities.

稳定汇总 job `CodeQL / checks` 只接受全部语言分析成功，失败、取消、跳过和缺失结果均失败。它证明扫描执行及证据保存完成（PR 上传至 code scanning，队列保存 SARIF），不根据告警等级自行判断是否允许合并。GitHub 的独立 **Code scanning results / CodeQL** 检查负责 PR 新增行的告警门禁；默认失败阈值包含 error 及 high/critical 安全告警，仓库设置可能覆盖阈值。参见 [PR 告警检查语义](https://docs.github.com/en/code-security/how-tos/manage-security-alerts/manage-code-scanning-alerts/triage-alerts-in-pull-requests)。

The stable aggregate job `CodeQL / checks` accepts only successful analyses for every language; failed, cancelled, skipped and missing results fail. It proves analysis and evidence completion (code scanning upload on PRs, SARIF retention on queue runs), without deciding merge eligibility from alert severity. GitHub's separate **Code scanning results / CodeQL** check gates alerts on added PR lines; default failure thresholds include error-level and high/critical security alerts, subject to repository overrides. See [PR alert check semantics](https://docs.github.com/en/code-security/how-tos/manage-security-alerts/manage-code-scanning-alerts/triage-alerts-in-pull-requests).

队列中仍执行两种语言的完整 CodeQL 分析，但不向 code scanning 上传；结果以 `codeql-merge-group-<language>-<attempt>` SARIF artifact 保存 14 天，缺失证据使语言任务失败。GitHub 官方 [codeql-action#1537](https://github.com/github/codeql-action/issues/1537) 仍记录队列不返回 PR 告警状态的限制，其 [自身工作流](https://github.com/github/codeql-action/blob/main/.github/workflows/codeql.yml) 也在 `merge_group` 禁用上传。因此不能将外部 PR 告警状态直接设为队列必需检查，也不能将执行汇总成功解释为没有漏洞。PR7 必须先验证平台行为，并制定组合告警的阻断策略，再强制相关规则；本改动不伪造告警成功，也不自动放宽现有规则。

Queue runs still execute full CodeQL analysis for both languages, without code scanning upload. SARIF artifacts named `codeql-merge-group-<language>-<attempt>` are retained for 14 days; missing evidence fails the language job. GitHub's open [codeql-action#1537](https://github.com/github/codeql-action/issues/1537) records that queue runs do not report the PR alert status; its [own workflow](https://github.com/github/codeql-action/blob/main/.github/workflows/codeql.yml) also disables merge-group uploads. The external PR alert status must not simply become a required queue check, and a successful execution aggregate does not prove the absence of vulnerabilities. PR7 must verify platform behavior and define a combined-code alert blocking policy before enforcing those rules. This change neither fabricates alert success nor automatically weakens existing rules.

管理员需确认仓库使用 advanced setup、没有冲突的 default setup，并验证首次扫描、fork PR 上传及告警阈值；再配置执行汇总与 PR 告警门禁，避免队列等待平台不会产生的外部状态。仅合入 YAML 不会自动配置仓库保护规则。工作流已支持 `merge_group`；真实队列验收及规则强制在 PR7 处理；完成这些配置前，不宣称安全门禁不可绕过。配置方式见 [CodeQL advanced setup](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/configure-code-scanning/configuring-advanced-setup-for-code-scanning)。

An administrator must confirm advanced setup without conflicting default setup, verify the first analysis, fork uploads and alert thresholds, then configure execution and PR alert gates without making the queue wait for an external status the platform does not produce. Merging YAML does not configure repository protection rules. Workflows support `merge_group`; PR7 handles live queue acceptance and enforcement; security gates are not claimed to be non-bypassable before those settings are complete. See [CodeQL advanced setup](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/configure-code-scanning/configuring-advanced-setup-for-code-scanning).

本地契约验证 / Local contract verification:

```sh
python -m pytest tests/test_ci_security.py -q
python -m pre_commit run --files .github/workflows/codeql.yml tests/test_ci_security.py docs/development/validation.md
```

本地检查验证工作流语法、触发与权限边界，以及实际汇总命令对异常状态的拒绝；CodeQL 建库、分析和上传必须以 GitHub Actions 的真实运行结果验收。

Local checks verify workflow syntax, trigger/permission boundaries and rejection of unsuccessful states by the actual aggregate command. CodeQL database creation, analysis and upload require a real GitHub Actions run for acceptance.

## Python 分层与迁移 / Python layers and transition

<a id="python-shard-registration"></a>

### Python 分片登记 / Python shard registration

新增、重命名或删除 `tests/test_*.py` 时，检查 [`scripts/ci/python_shards.json`](../../scripts/ci/python_shards.json) 解析后的分片归属。未显式列出的模块自动归入默认 `core` 分片；需要 `agent-cli` 或 `media` 的模块应按依赖和职责显式登记。更新已登记模块的重命名或删除，并保持文件路径按字母排序。在已安装测试依赖的环境中，从仓库根目录运行以下检查；`core` 应替换为实际受影响的分片。

When adding, renaming or deleting `tests/test_*.py`, check the resolved assignments from [`scripts/ci/python_shards.json`](../../scripts/ci/python_shards.json). Unlisted modules are discovered into the default `core` shard. Explicitly list modules requiring `agent-cli` or `media` according to dependencies and responsibility; update listed paths when renaming or deleting them and keep paths alphabetically ordered. Run these checks from the repository root with test dependencies installed; replace `core` with the affected shard.

```sh
python -m pytest tests/test_ci_layers.py::test_repo_python_shards_manifest_covers_every_test_module_once -q --tb=short
python scripts/ci/check_test_layers.py --list-shard core
```

第一条检查解析后的清单是否恰好包含每个模块一次；第二条显示 CI 分片实际选择的文件，需确认目标模块出现在预期分片。继续执行受影响的测试；清单检查通过不代表测试通过，本地测试通过也不代表已登记进 CI。如果完整清单检查失败，对照目标基线区分本次遗漏与已有缺口，修复本次遗漏并为其他缺口附上跟踪记录，保留失败结论。

The first command checks that the resolved inventory contains every module exactly once; the second shows the files selected for a CI shard, which must include the intended modules. Also execute the affected tests: inventory success does not prove test success, and local test success does not prove CI registration. If the inventory fails, compare with the target base, fix omissions introduced by the change, link tracking records for other gaps, and retain the failed result.

### 耗时证据 / Timing evidence

各 Python 分片与独立的原生 CLI 检查分别记录 `--durations=50` 日志，并将 JUnit XML 和 `--ci-profile` 生成的 JSON/Markdown 上传为诊断产物，保留 14 天。产物名为 `python-test-evidence-<shard>-<attempt>` 和 `python-native-evidence-<attempt>`。JSON 记录 SHA、系统、Python/pytest 版本、筛选条件、逐用例 setup/call/teardown 耗时、结果、显式层级与未标记默认归属，不记录 stdout、失败正文或局部变量。

Each Python shard and the native CLI job log `--durations=50` and upload JUnit XML and `--ci-profile` JSON/Markdown for diagnostics. The artifacts are named `python-test-evidence-<shard>-<attempt>` and `python-native-evidence-<attempt>` and retained for 14 days. JSON records SHA, OS, Python/pytest versions, selection, per-test setup/call/teardown timings, outcomes, explicit layers and transitional defaults. It excludes stdout, failure text and local variables.

```sh
python -m pytest tests -q -ra --durations=50 --junitxml=test-results/python.xml --ci-profile=test-results/python.json
```

先按关键能力确定 PR 必留代表用例，再审查最耗时模块的完整矩阵是否适合 merge；慢不是移走的充分理由，flake 也不是扩大 nightly 的充分理由。用例在模块级和函数级只能有一个有效 CI mark；冲突会在报告中显示为 `conflict`，不自动替调用方改标记或改变 pytest 筛选。

First identify mandatory PR representatives for each critical capability, then review costly modules for broader merge coverage. Slowness alone does not justify moving a test, nor does flakiness justify removing essential regression coverage. Conflicting module/function layer marks appear as `conflict` in the report; profiling never rewrites marks or changes pytest selection.

[`tests/ci_ready_contract.json`](../../tests/ci_ready_contract.json) 维护 PR 代表用例：命令重放与版本冲突、提交恢复、Agent 授权、素材范围、参考版本、生成采用、编辑锁、撤销重做、时间线发布、真实媒体校验和共享契约；浏览器另保留 MP4 导出 gate。这是最低保护清单，不等于其他未列出用例都可以移走，也不能代替完整 UI/Agent 或视频输出验收。

[`tests/ci_ready_contract.json`](../../tests/ci_ready_contract.json) owns the minimum PR representatives for replay/conflicts, recovery, agent authorization, asset scope, reference versions, adoption, editing locks, undo/redo, timeline publication, actual media validation and shared contracts, plus browser MP4 export. It is a minimum floor, not permission to move every unlisted test or a substitute for complete UI/agent and output acceptance.

```sh
# Full collection only: verify selection accounting without claiming execution.
python -m pytest tests --collect-only -qq -m cpu --ci-profile=test-results/inventory.json
python scripts/ci/check_test_layers.py --profile test-results/inventory.json --check-shards
# After a completed full run: also require all PR representatives to have passed.
python scripts/ci/check_test_layers.py --profile test-results/python.json --require-executed
```

CI 在 `core` 中用完整 CPU 清单核对用例 ID、层级、代表用例、浏览器 gate 和分片归属。即使调用方指定了运行子集，静态核对仍使用完整清单。全量运行时，各分片还检查本 job 的代表用例是否通过。汇总门禁只读取 job 状态，因此只重跑失败 job 时可以复用先前已通过的分片结果。

The `core` job audits test IDs, layers, representatives, the browser gate and shard assignments against the full CPU inventory, even when the caller selects a subset for execution. In full runs, each shard also verifies that its own representatives passed. The required check reads job results alone, so a failed-job rerun can reuse earlier successful shards.

只用 `complete: true`、`exit_status: 0` 且平台、运行阶段和环境可比的样本分析正常耗时；保留失败和不完整样本作诊断，不把它们当成提速证据。全量和独立 CLI 回归分开分析，不能把同一用例的 skip 与另一次执行混为一条。安装耗时从 CI 步骤读取，不包含在 pytest 的模块累计时间里。被硬超时终止的运行可能只留下 `complete: false` 的初始清单，甚至来不及上传，不能按零耗时计算。

Use complete, successful profiles with comparable platforms, phases and environments for normal timing analysis. Retain failed/incomplete samples for diagnosis, never as speedup evidence. Analyze the main suite and dedicated CLI run separately; do not conflate a skip in one with execution in the other. Installation time comes from CI steps, outside pytest module totals. Hard timeouts may leave only an incomplete inventory or prevent upload entirely; missing measurements are never zero-time results.

CI 层 mark 在 `pyproject.toml` 注册为 `ready`、`merge`、`nightly`。它们与 `requires_ffmpeg`、`requires_posix` 能力门禁不同；目录名不是 mark，浏览器 lane 仍只由 manifest 定义。每个用例至多属于一个 CI 层；模块级 mark 与函数级 mark 会累加，不能用函数 mark 覆盖模块 mark。

CI-layer marks are registered in `pyproject.toml`: `ready`, `merge`, `nightly`. They are separate from capability gates such as `requires_ffmpeg` and `requires_posix`. Directories are not marks; browser lanes remain owned by the manifest. Assign at most one CI layer per test: function marks accumulate with module marks rather than replacing them.

`release-checks.yml` 接受 `python-mark-expression` 字符串，通过环境变量作为单个 `-m` 参数传给 pytest，不作为 shell 代码执行。默认空值保留全量；本阶段 PR、main 和 nightly 的调用均保持默认，尚未减少任何现有测试。后续必须在合并队列完整门禁可用后，才切换 PR 子集并移除 main 重跑。

`release-checks.yml` accepts a `python-mark-expression` string, passed through an environment variable as a single pytest `-m` argument, never evaluated as shell code. Empty selects all tests; PR, main and nightly callers currently keep that default. No existing test coverage is removed. Switching PRs to a subset and removing main reruns requires a functioning full merge-queue gate first.

```sh
# Current default / 当前默认：full collection, existing skip gates still apply
python -m pytest tests -q -ra -m ""
# Future PR selection / 后续 PR 筛选：unmarked tests remain ready during migration
python -m pytest tests -q -ra -m "ready or (not merge and not nightly)"
# Future full pre-merge gate / 后续合并前完整门禁
python -m pytest tests -q -ra -m "not nightly"
# Future nightly-only selection / 后续 nightly 专属筛选
python -m pytest tests -q -ra -m nightly
```

初始分类：CLI 安装发现的确定性测试为 ready；native runtime 子进程/网关集成为 merge；显式安装的 DeepSeek/JiuwenSwarm 引擎和媒体验收为 nightly，原有环境变量 skip 保留。bundled OpenCode 使用本地模拟模型的独立回归步骤继续运行，不因 mark 改变。其他未标记用例留在迁移 ready 子集中；watchlist 原样保留，不能从一个示例模块推断整个套件已完成分类。

Initial classification: deterministic CLI discovery is ready; native-runtime subprocess/gateway integration is merge; opt-in installed DeepSeek/JiuwenSwarm engine and media acceptance is nightly, retaining existing environment skips. The dedicated bundled OpenCode regression against a local mock model remains unchanged regardless of marks. Unmarked cases stay in the transitional ready subset and the flake watchlist is unchanged; these initial modules do not establish completed suite-wide classification.

三维白模测试在 `ready` 层保留每种容器和帧率的代表组合、两种时间戳抖动场景及人物帧超限拒绝。其余组合、另外两种抖动场景和内存峰值测试标记为 `nightly`。当前 PR 仍执行全部 CPU 用例。

Video blockout keeps each container and frame rate represented in `ready`, along with two timestamp jitter cases and rejection above the person-frame limit. The other combinations, two more jitter cases, and the peak memory test carry the `nightly` mark. PRs still run the full CPU suite.

## 输入数量与助手参数 / Input counts and assistant parameters

火山 Seedance 的生成能力查询应使用配置前缀下的 `/contents/generations/tasks`，包含文生视频和图生视频；未检查网关时状态保持 unknown，不能显示为适配器未匹配，也不能宣称真实生成已通过。运行 `python -m pytest tests/test_ark_availability.py tests/test_creation_parameters.py -k 'ark or seedance' -q`，核对 JSON 参数名、首帧用途、路由前缀及实际任务提交。该生成路径不代表独立视频工具已具备 Ark 适配器。

Ark Seedance generation discovery uses `/contents/generations/tasks` under the configured base prefix for text and image inputs. An unchecked gateway remains unknown rather than unmapped or proven available. Run `python -m pytest tests/test_ark_availability.py tests/test_creation_parameters.py -k 'ark or seedance' -q` to verify JSON parameter names, first-frame roles, route prefixes and task submission. This generation path does not imply an Ark adapter exists for standalone video tools.

`tests/continuationAvailability.test.ts` 与 `tests/imageAvailability.test.ts` 检查页面使用实际发送的素材数量：续写来源不计作视频上传，多图请求读取多图能力与数量限制。`tests/test_assistant_capability_parameters.py` 通过助手 HTTP 接口和真实回环网关检查接受前的两次校验，覆盖固定回答上限、连接变化、声明刷新与过期。`tests/test_request_capability_acceptance.py` 检查图片要求在业务服务、HTTP 和 Agent 入口一致，核对上传文件与保存记录。

The frontend tests distinguish cached continuation from video uploads and use the multi-image entry for transmitted multi-image inputs. The assistant test checks both admission points against the gateway's output ceiling, including changed connections, refreshed limits and expired declarations. Image acceptance tests compare the service, HTTP and Agent entry points with serialized uploads and saved execution inputs.

启动隔离 API 时同时传入 `--http-generation-fixture --assistant-fixture`，配合 Vite 运行 `node tests/browser/input_admission_review.mjs`；它检查中英文单图拒绝、双图生成、超量拒绝和助手草稿保留。`video_review_regressions.mjs` 使用 `--http-generation-fixture`，检查零视频上传限制下的续写以及接口关闭、暂停到期。环境变量沿用下方隔离浏览器说明。所有生成结果使用测试媒体；助手浏览器回复使用替身，网关请求参数由 Python 测试单独验证。

Start the isolated API with both `--http-generation-fixture --assistant-fixture`, use Vite and run `node tests/browser/input_admission_review.mjs` for bilingual image-count admission and preserved assistant drafts. Run `video_review_regressions.mjs` with `--http-generation-fixture` for continuation under a zero-upload limit, route closure and pause expiry. Use the environment variables documented below. Generated media and browser assistant replies are fixtures; the Python test separately exercises the real gateway's request parameters.

图片浏览器流程覆盖固定素材、跟随素材及混合输入：要求恰好两张时，一张和三张拒绝，核对零新增任务及零生成请求；两张接受时，核对实际上传字节、顺序和任务保存的素材标识。项目重开后检查素材、模型、提示词和结果仍然保留。前端测试还覆盖固定素材与跟随素材指向同一资产时不重复计数。

The image browser workflow covers pinned, followed and mixed references. With an exact two-image requirement, one and three images are rejected with no new jobs or generation requests; accepted pairs are checked against uploaded bytes, order and persisted asset IDs. Reopening retains the references, model, prompt and results. Frontend tests also check that a pin and a followed reference to the same asset are counted only once.

## Agent 原生视觉读取 / Agent native visual inspection

发布检查使用真实 Bundled、OpenCode、Codex、Claude Code、JiuwenSwarm、DeepSeek Harness 和 WorkBuddy Code CLI 以及本地模型夹具，检查原图和 FFmpeg 抽帧是否以正确顺序作为可解码图片到达模型。Bundled 还检查纯文本模型不会收到图片。CI 安装固定版本的外部 CLI，所需 CLI 缺失即失败。Pi 和 Antigravity 不在此门禁内：它们依赖 release CI 未提供的本机服务商凭证或账号登录。

Release checks use the real Bundled, OpenCode, Codex, Claude Code, JiuwenSwarm, DeepSeek Harness and WorkBuddy Code CLIs with local model fixtures. They verify that decodable pixels from the still and FFmpeg frame reach the model in order. The Bundled check also verifies that a text-only model receives no pixels. CI installs pinned external CLI versions and fails if a required CLI is unavailable. Pi and Antigravity stay out of this gate: they need provider credentials or an account sign-in that release CI does not provision.

在 `python-native` 中，只有推送到 `main` 时才写入两份 Harness 缓存。PR 分别恢复 Node CLI 和 JiuwenSwarm 虚拟环境。任一缓存未命中、入口不可执行或文件校验失败时，CI 只重装对应工具。连续校验失败时，请删除对应的 Actions 缓存，让下次主分支推送重建。可在两个 Restore 步骤中查看下载耗时，在 Install 步骤中查看校验或安装耗时。

Only pushes to `main` populate the two Harness caches in `python-native`. PRs restore the Node CLIs and the JiuwenSwarm virtual environment independently. A miss, a missing executable or a failed checksum rebuilds the affected tools. For repeated checksum failures, delete the affected Actions cache so the next main push can repopulate it. The Restore steps show download times. The Install step logs verification or installation times.

升级 CLI 时，在 `scripts/ci/native-harness` 更新相应清单，再运行对应命令生成锁文件。

To upgrade a CLI, edit its manifest in `scripts/ci/native-harness` and run the matching lock command there.

```bash
npm install --package-lock-only --ignore-scripts --registry=https://registry.npmjs.org
uv pip compile requirements.in --python-version 3.12 --python-platform x86_64-manylinux_2_35 --no-annotate --no-header -o requirements.lock
```

在仓库根目录运行本地模型夹具回归，确保各 CLI 已在 `PATH` 中。

Run the local model fixture regression from the repository root with the CLIs on `PATH`.

```bash
OPENDIRECTOR_HARNESS_CI=1 python -m pytest tests/python/agent/test_agent_visual_gate.py::test_harness_native_visual_input
```

真实模型验收单独执行，使用隔离工程和合成素材。所选运行时的安装、认证或视觉能力不可用时，验收失败。

Run the live model acceptance separately. It uses temporary projects and synthetic media and fails if a requested runtime's installation, authentication or visual input is unavailable.

```bash
OPENDIRECTOR_VISUAL_GATE=all python -m pytest tests/python/agent/test_agent_visual_gate.py -k live_runtime_visual_input
```

可将 `all` 换成逗号分隔的运行时 ID。Bundled 从环境读取 `OPENDIRECTOR_VISUAL_GATE_URL`、`OPENDIRECTOR_VISUAL_GATE_MODEL` 和可选的 `OPENDIRECTOR_VISUAL_GATE_KEY`。其他运行时使用已配置的原生账户和模型，可用 `OPENDIRECTOR_VISUAL_GATE_<RUNTIME>_MODEL` 指定模型。JiuwenSwarm 的视觉模型可在原生 `model_client_config` 中声明 `supports_vision: true`。

Replace `all` with comma-separated runtime IDs to select a subset. Bundled reads `OPENDIRECTOR_VISUAL_GATE_URL`, `OPENDIRECTOR_VISUAL_GATE_MODEL` and the optional `OPENDIRECTOR_VISUAL_GATE_KEY` from the environment. Other runtimes use their configured native accounts and models, with `OPENDIRECTOR_VISUAL_GATE_<RUNTIME>_MODEL` available as an override. JiuwenSwarm vision models can declare `supports_vision: true` in the native `model_client_config`.

<a id="metal-linux-coverage"></a>
## Metal 与 Linux 模型覆盖 / Metal and Linux model coverage

默认在同一 PR 内交付新增的 Metal 模型及其 Linux CUDA 实现。按模型 ID、媒体类型、操作和参考音频能力检查单向包含关系。Linux 可以独有模型，配方 ID、权重布局、显存策略和启动参数可以不同。仅在 Linux 显示不可用的 Metal 卡片不算支持。

Ship new Metal models and their Linux CUDA implementations in the same PR by default. Compare model IDs, media kinds, operations and reference audio in one direction. Linux can have additional models and different recipe IDs, storage layouts, memory strategies and launch arguments. A disabled Metal listing on Linux does not count.

```sh
python -m pytest -q tests/python/providers/test_local_models.py tests/python/providers/test_local_hardware.py
```

补充与操作对应的请求和输出测试。两端分别记录实际启动、就绪、一次真实请求、可解码媒体或转录结果、停止与重启。记录输入、模型版本和硬件。没有对应硬件时标明验证缺口，模拟启动不能替代真实推理。

Add request and output tests for the operation. On each platform record startup, readiness, a real request, decodable media or transcription, stop and restart. Include the input, model revision and hardware. Disclose unavailable hardware. A mocked launch only checks command construction.

## 按风险选择验证

能力与提示修改还需检查实际页面和发送内容：共同失败原因只呈现一次，提示说明用户能够采取的操作，调研记录和测试配置不进入产品文案。分别查看中英文页面的正常、未知、过期、暂停和失败状态。按最终请求统计素材，确认超量输入零新增任务、零生成请求；默认参数与服务允许范围、工具来源与模型输入分别核对。

| 修改范围 | 应核对的重点 |
| --- | --- |
| 业务规则、参考及上传 | 实际类型、字节预算、来源身份、跟随与固定、拒绝后状态不变 |
| 中英界面与后端错误 | 中英文键集合一致、`check:i18n` 通过、切换语言无需刷新、英文界面无中文且中文界面无硬编码英文、新增后端错误与目录项双语、`document.documentElement.lang` 随语言变化 |
| 存储与版本 | 幂等、对象冲突、写入中断、重启恢复、回执与事件一致 |
| 生成与工具任务 | 接受、排队、取消、未知提交、恢复、固定输入和候选采用 |
| 编辑器与时间线 | 结构往返、素材保护、重开续编、真实文件播放及导出 |
| UI 与 Agent 接入 | 相同意图的业务结果一致，交错编辑和草稿保留 |
| 交互与同步 | 真实拖动、缩放、焦点、锁定、重复事件和断线恢复 |
| 桌面壳与原生能力 | 渲染进程权限清单、安装包冒烟中带用户激活的剪贴板写入与读取拒绝、全屏请求；浏览器默认授权不能代表桌面壳行为 |
| 性能 | 固定素材和手势下比较帧延迟、长任务、内存或 CPU 数据 |
| 文档 | 链接、命令与文件路径正确，依赖文件随仓库交付 |

## 隔离浏览器验证

[`tests/browser/creation_server.py`](../../tests/browser/creation_server.py) 提供临时项目和模型替身，支持 [`scripts/verify_creation_browser.mjs`](../../scripts/verify_creation_browser.mjs) 等浏览器检查。测试必须使用隔离服务，不指向用户工程或真实付费模型。

分别启动 API 和 Vite：

```sh
# 终端一：夹具自动创建隔离临时目录
.venv/bin/python tests/browser/creation_server.py --port 8019

# 终端二：将前端请求代理到夹具
OPENDIRECTOR_API_URL=http://127.0.0.1:8019 npm run dev -- --port 5179
```

然后运行检查：

```sh
CREATION_WEB_URL=http://127.0.0.1:5179 CREATION_API_URL=http://127.0.0.1:8019 \
  node scripts/verify_creation_browser.mjs
```

同一套隔离服务下的浏览器检查：

```sh
node scripts/verify_creation_browser.mjs       # UI/API 主流程与重载
node tests/browser/reference_reconnect.mjs     # 参考连线删除后重连
node tests/browser/context_menu_dismissal.mjs  # 右键菜单关闭
node tests/browser/mp4_export.mjs              # 合成 MP4（WebCodecs + 软件 AAC）
node tests/browser/new_image_node_outputs.mjs  # 新建图片节点采用所选适配器的比例与尺寸
node tests/browser/canvas_progressive_load.mjs # 画布结构先可用，节点媒体独立加载、失败重试且不改写内容
```

历史版本预览回归（[#393](https://github.com/ThinkFlowLab/OpenDirector/issues/393)）沿用上述隔离服务：运行 `node tests/browser/node_versions.mjs`；设置 `HISTORY_PREVIEW_PROBE=delay` 会延迟目标缩略图一秒，完整旅程应通过。设置 `HISTORY_PREVIEW_PROBE=missing` 会注入缩略图 404，预期脚本失败并输出 `History preview unavailable`、目标资产 ID、HTTP 状态和媒体提示；它是故障诊断检查，不是成功旅程。清除变量后恢复正常运行。布局断言必须等待预期资产的图片加载成功，不能以提示词出现代替预览就绪。

History preview regression ([#393](https://github.com/ThinkFlowLab/OpenDirector/issues/393)): run `node tests/browser/node_versions.mjs` against the isolated services above. `HISTORY_PREVIEW_PROBE=delay` delays the target thumbnail by one second; the complete journey must pass. `HISTORY_PREVIEW_PROBE=missing` injects a thumbnail 404; the script must fail with `History preview unavailable`, the target asset ID, HTTP status and media message. This is an expected-failure diagnostic probe. Unset the variable for the normal journey. Measure layout only after the expected asset's image has loaded successfully; prompt readiness does not establish media readiness.

`mp4_export.mjs` 以 640x360 渲染：没有 GPU 的无头浏览器只在该尺寸暴露 H.264
编码能力，1080p 导出仍需在桌面浏览器人工验收。

脚本需要可导入的 Playwright 模块和 Chromium。按脚本约定通过 `PLAYWRIGHT_MODULE`、`CHROMIUM_PATH` 指定本机安装；它们不是所有环境中默认可用的项目依赖。以上环境变量语法适用于 POSIX shell，其他终端使用对应设置方式。测试使用的工程入口和前置条件以脚本为准。

每个浏览器脚本都用 `browser.newPage({ locale: "en-US" | "zh-CN" })` 固定页面语言：界面在没有保存偏好时跟随浏览器语言，不固定就会在英文 CI 环境里等中文文案。`npm run check:browser-locale` 检查这条约定，CI 在启动浏览器任务前执行。`npm run test:browser` 按固定顺序运行整套浏览器清单，单个脚本失败也会继续执行其余脚本，最后集中报告失败项。

Release checks 将隔离浏览器用例分为 3 片，每片启动独立的 API、项目存储和 Vite。Nightly 的普通 extended 用例分为 4 片，助手和 HTTP 生成替身分别运行。Release 的语音和助手检查共用一次依赖安装，两项检查各自启动服务。用 `npm run test:browser -- --shard 2/3` 复现指定分片，加 `--list` 只查看分片清单。Nightly 可额外指定 `--lane extended`、`--lane extendedFixture`、`--lane extendedHttpFixture` 或 `--lane production`，使用对应的服务。

Release checks runs the isolated browser workflows in three shards, each with its own API, project storage and Vite. Nightly divides the regular extended lane into four shards and runs the assistant and HTTP generation fixtures in separate jobs. The Release voice and assistant checks share dependency installation and start their own services. Use `npm run test:browser -- --shard 2/3` to reproduce a shard, or add `--list` to print its workflows. For Nightly, specify `--lane extended`, `--lane extendedFixture`, `--lane extendedHttpFixture` or `--lane production` and use the matching services.

每个用例按清单中的零基位置 `p` 分到第 `(p mod n) + 1` 片。对固定的正整数分片数 `n`，余数唯一且落在 `[0, n-1]`，因此完整分片集合中每个位置恰好运行一次。比较性能时记录同一清单的串行墙钟时间和最慢分片时间，另计安装、服务启动及排队时间。

A workflow at zero-based position `p` belongs to shard `(p mod n) + 1`. For any fixed positive shard count `n`, the remainder is unique and lies in `[0, n-1]`, so a complete set of shards runs each position exactly once. Compare serial wall time with the slowest shard for the same list, and measure dependency installation, service startup and queue time separately.

Ubuntu 浏览器任务使用固定版本的 Linux x64 FFmpeg 和 FFprobe 预编译归档。下载后按固定的 SHA-256 校验，只解压所需的两个程序，再检查 `libx264`。统计浏览器阶段墙钟时间和 runner 累计用时，并分开记录媒体工具下载和实际测试耗时。

Ubuntu browser jobs install FFmpeg and FFprobe from a pinned Linux x64 archive. The installer checks the SHA-256 digest, extracts the two tools, and verifies `libx264`. Compare the browser phase wall time and summed runner time, recording media setup and test execution separately.

页面语言也可以用 `addInitScript` 写入 `opendirector.locale.v1` 偏好：应用优先使用已保存的偏好，语言同样确定，`check:browser-locale` 认可这种写法。

等待异步保存时，不要用会改名的按钮判断编辑器是否关闭：保存中的按钮会变成 `Processing…` 或 `Applying…`，locator 匹配不到元素时 `waitFor({ state: "hidden" })` 立即满足，测试会在确认回执到达前继续，随后 reload 恢复未确认的草稿。改为等编辑器对话框 detach 或服务端回执出现；图层编辑器的这一等待封装在 [tests/browser/layerApply.mjs](../../tests/browser/layerApply.mjs)。

保存标签可能仍属于上一次编辑；读取结果前应等待本次操作对应的服务端绑定、版本或字段值。运行 `node tests/browser/canvas_selection_history.mjs` 验证四类节点的选择、复制、删除与撤销，并检查文本 `AB` 的实际资产内容、自动保存合并和 `storage_busy` 使用相同命令重试。

A saved label can still describe the preceding edit. Wait for the current operation's persisted binding, version or field value before reading its result. `node tests/browser/canvas_selection_history.mjs` checks selection, copy, deletion and undo for all four media kinds, the actual `AB` text asset, autosave coalescing and reuse of the same command when retrying `storage_busy`.

AI 多会话检查使用同一隔离 API，但启动 `creation_server.py` 时额外传入 `--assistant-fixture`，再运行 `node tests/browser/assistant_sessions.mjs`。该检查通过真实 UI、接口与项目文件验证新建、历史搜索、切换、草稿和附件恢复、刷新、失败重试及输入撤销隔离；会话管理部分验证重命名（自定义标题持久保存、刷新后仍在、清空标题回落到派生标题、取消不发请求）、删除（当前会话删除后按服务端返回切换、promote 失败时保持 composer 禁用并可通过重试恢复、回复生成中直接从列表重命名并删除且该轮记为已停止）与重新打开后的会话状态；仅模型回复使用可暂停的替身，不调用真实模型。同一环境下运行 `node tests/browser/assistant_run_navigation.mjs`，验证回复进行中切换项目只断开当前视图：Agent 继续运行，返回后重新接入并收到完整回复，全程不调用停止接口；切走再返回后显式停止仍然有效。Release checks 的 `browser (assistant)` 阶段会以同一隔离服务运行 `assistant_sessions.mjs`，作为该会话管理流程的持续证据。

聊天与辅助面板共存检查运行 `node tests/browser/assistant_auxiliary_panels.mjs`，同样需要 `--assistant-fixture`。它通过真实界面切换中英文，在宽窄窗口和助手调整宽度后检查资产列表、生成历史的可操作性与聊天展开状态，并验证草稿、对话和执行中的回复／生成任务保持。可设置 `CREATION_SCREENSHOTS` 保存代表性截图。此检查会控制隔离服务的模型替身 gate，应与其他使用同一 gate 的浏览器用例顺序运行。

Release checks 的 `Assistant auxiliary panels` 阶段自动运行此检查，使用独立的隔离 API 与前端端口；失败时输出对应服务日志。

## Nightly 检查

[`nightly.yml`](../../.github/workflows/nightly.yml) 在 `main` HEAD 上按 `0 18 * * *` UTC（次日凌晨 02:00 Asia/Shanghai）运行，支持 `workflow_dispatch` 手动触发；发布前可对候选 SHA 手动重跑同一套。它与 PR 门禁共用可复用的 [`release-checks.yml`](../../.github/workflows/release-checks.yml)（Release checks 唯一实现，PR 与 nightly 不允许出现第二份漂移副本）；静态门禁通过（或调用方明确关闭）后，各测试线独立运行；汇总 job 统一判断，不因一条测试线失败而隐藏其他测试线结果。

### 五级测试体系

以下表格记录切换前的当前执行，包含尚未移除的 main 重跑和 nightly gate-parity，不覆盖上方目标阶段契约。新增检查先选择覆盖级别，再按目标阶段安排；只有过渡约束满足后才改变运行门槛。

The table records current execution before cutover, including main reruns and nightly gate parity. It does not supersede the target stage contract above. Select a coverage level and target stage for new checks; change the active bar only after the transition safeguards are satisfied.

| 级别 | 范围与重点 | 频率 | 预算 | 实现 |
| --- | --- | --- | --- | --- |
| L1 单元、静态与构建 | 前端单元测试、Python 单元套件、双语词条检查、浏览器清单检查、分层导入检查、契约一致性、生产构建 | 每个 PR；push 到 main | static ≤10 min；Python / 前端各 ≤30 min | Release checks 的 static、python、frontend 检查线 |
| L2 浏览器 E2E（模型替身） | 隔离服务与模型替身下的核心旅程：画布、参考、导出、助手、时间线 | 每个 PR；push 到 main | 每个浏览器 job ≤30 min | Release checks browser matrix：isolated、voice、assistant |
| L3 main HEAD 复核与扩展覆盖 | 与 L1+L2 相同门槛在 main HEAD 重跑（gate parity）；Python 套件失败分类与已知时序敏感用例观测（flake triage）；PR 门禁未覆盖的全部浏览器脚本（extended） | 每晚定时；发布前可手动触发 | gate parity 与 L1+L2 相同；flake triage ≤60 min；extended ≤60 min | nightly 的 gate-parity、pytest-flake-triage、browser-extended |
| L4 生产构建、性能与输出 | 以生产构建（`vite preview` 服务 `dist`）运行核心旅程；MP4 落盘后 ffprobe 校验时长、流与帧数；帧延迟、长任务诊断采样与 CPU profile。同一次 nightly 之后另跑固定可对比基准（存储微基准 + 复用上述采样） | 每晚定时；发布前对候选 SHA 手动触发 | production ≤45 min；perf ≤30 min；daily benchmark ≤30 min | nightly 的 browser-production、perf-outputs、daily-benchmark |
| L5 稳定性与恢复（规划中） | 进程中断重启、工程重开恢复、长时运行稳定性；需要新的场景编写 | 每周；发布前 | 待定 | 未建设，作为后续工作跟踪 |

L1–L4 的自动检查不调用付费模型、不依赖真实服务；真实凭证与真实模型的验收属于需要明确授权的范围，不纳入本体系的自动执行。建议性结论与阻断性结论的边界见下节；已知失败模式的解读见 [CI 失败模式](ci-failures.md)。

桌面安装检查也纳入 Release checks 汇总。PR、合并组合和 main push 按打包输入的变更范围运行，nightly gate-parity 完整运行。macOS 和 Windows 从各自安装包启动，流程与 tag 发布共用。 / The Release checks aggregate also includes installed desktop smoke tests. PRs, merge groups, and main pushes select the jobs by packaging inputs, while nightly gate parity runs both platforms. The tag release uses the same workflow. [桌面验证 / Desktop validation](desktop.zh-CN.md)

### 发布决策与 lane 政策

- 切换前，候选 `v0.1.x` 仍须通过当前 gate-parity 发布门槛。队列完成验证并强制生效后，发布依据切换为与准确 main 内容对应的成功队列证据；nightly 不作为替代门槛，也不自动打 tag 或触发发布。/ Before cutover, candidate `v0.1.x` releases retain the current gate-parity bar. After queue validation and enforcement, release decisions use successful queue evidence proven to match exact main content; nightly is not a substitute gate and never automatically tags or publishes.
- Extended、production、perf 与 daily benchmark lane 当前为建议性（advisory）：失败需登记跟进，但不单独阻断发布。某条 lane 连续两周稳定绿色后，由发布协调人决定是否升级为阻断项。
- 每次运行产出 `nightly-summary`（各 lane 结果 + SHA + 基准一行摘要）与 `nightly-perf`（渲染探针与拖拽采样）artifact；发布看板与失败通知按 summary artifact 对接，通知通道由发布协调人约定。`lanes.dailyBenchmark.notify` 只在超阈回归、基准套件本身失败或必填测量缺失（样本解析成功但缺少 `--ui-required` 时应有的帧采样，或 storage 样本缺少必填字段）时为 true，改善和阈值内波动不通知。
- `flaky-watchlist.txt` 一行一个 pytest node id，`#` 为注释；用例稳定后应删除条目，而不是长期静默重试。triage 结论写入 `flake-report` artifact 与 Actions summary。
- `pytest-flake-triage` 作业限额为 60 分钟，并为分类、报告写入、上传与收尾保留固定 6 分钟余量。安装媒体工具与安装锁定依赖步骤分别设有 8 分钟和 15 分钟步骤时限（内部 `timeout` 450 秒 / 870 秒并留 20 秒强杀宽限），合计上限保留报告固定余量与最小套件预算，因此依赖源卡住不会耗尽报告预留；安装步骤通过 `setup-exit` 记录退出码，`124`/`137` 记为 `setupOutcome=timed_out`，其他非零记为 `failure`；`actions/setup-python` 与两个安装步骤的 outcome 也会传入分类脚本，缺少 `setup-exit` 时据此判定准备失败为 `setupOutcome=failure`，即使套件步骤因此被跳过，分类仍为终态 `fail` 并继续写入和上传 `flake-report`。`scripts/nightly/flake_triage.py --budget-phase` 根据 `job-start` 计算已耗时，按阶段上限动态缩短 suite、collect、rerun 与 watchlist，并在剩余预算低于阶段最小值时跳过可选 rerun/watchlist；即使准备偏慢或套件超时，也会为分类和上传保留预算。全量 Python 套件步骤的静态上限为 42 分钟，高于动态上限 40 分钟加 30 秒终止宽限，内部动态 `timeout` 的退出码 124 或 137 记录为套件超时；预算禁用套件时仍写入 `suite-start` 与 `suite-exit=124` 并按 `timed_out`/`fail` 分类，保留实际准备耗时。超时路径跳过失败测试收集与重跑，收集与重跑使用 `--lf --last-failed-no-failures=none`，缓存缺失时不会选择全部用例。分类、`flake-report` 写入与上传使用 `if: always()`，因此普通通过、失败子集重跑和套件超时路径都能产出终态分类与 artifact。`flake-report.json` 保留 `sha`、`runId`、`classification`、`rerun`、`watchlist`、`failedTests`，并新增 `setupOutcome`、`suiteOutcome` 与 `timings`（`setupSeconds`、`suiteSeconds`、`collectSeconds`、`rerunSeconds`、`watchlistSeconds`、`reportingPrepareSeconds`、`elapsedBeforeReportWriteSeconds`；后两项是报告写入前耗时）。阶段耗时分别使用显式标记 `job-start`/`setup-end`、`suite-start`/`suite-end`、`collect-start`/`collect-end`、`rerun-start`/`rerun-end` 与 `watchlist-start`/`watchlist-end`，不计入阶段间预算脚本或 runner 等待。未开始的阶段（缺少 start）仍记 0.0；已有 start 但缺少 end 或 end 早于 start 时记为 null，Actions summary 显示 incomplete。上传后的 always 收尾步骤向 `$GITHUB_STEP_SUMMARY` 追加 `report_step`（包含 JSON 与 summary 写入）、`upload` 和 `job_total` 秒数，供后续预算调整使用。
- The `pytest-flake-triage` job is limited to 60 minutes and keeps a fixed 6-minute reserve for classification, report writes, upload and finalization. The media-tools and locked-dependencies install steps have independent 8-minute and 15-minute step limits (inner `timeout` 450s / 870s with a 20s kill grace), and their combined cap preserves the fixed report reserve plus the minimum suite budget, so a stalled dependency source cannot consume the reporting reserve; install steps record their exit status in `setup-exit`, mapping `124`/`137` to `setupOutcome=timed_out` and other nonzero codes to `failure`; the `actions/setup-python` and both install step outcomes are also passed to the classifier, so when `setup-exit` is absent a Python-setup or install failure becomes `setupOutcome=failure`, and even when this skips the suite step the classification remains a terminal `fail` while `flake-report` is still written and uploaded. `scripts/nightly/flake_triage.py --budget-phase` reads elapsed time from `job-start`, dynamically shortens suite, collect, rerun and watchlist under per-phase caps, and skips optional rerun/watchlist below the phase minimum; slow setup or a suite timeout therefore still leaves budget for classification and upload. The full Python suite step has a 42-minute static cap, above the 40-minute dynamic cap plus 30-second kill grace, and its dynamic inner `timeout` records exit codes 124 or 137 as a suite timeout; a budget-disabled suite still writes `suite-start` and `suite-exit=124` and classifies as `timed_out`/`fail`, retaining setup timing. The timeout path skips failed-test collection and rerun, and collection/rerun use `--lf --last-failed-no-failures=none` so a missing cache selects no tests. Classification, `flake-report` writing and upload use `if: always()`, so the ordinary pass path, failed-subset rerun path and suite timeout path all produce a terminal classification and artifact. `flake-report.json` keeps `sha`, `runId`, `classification`, `rerun`, `watchlist` and `failedTests`, and adds `setupOutcome`, `suiteOutcome` plus `timings` (`setupSeconds`, `suiteSeconds`, `collectSeconds`, `rerunSeconds`, `watchlistSeconds`, `reportingPrepareSeconds`, `elapsedBeforeReportWriteSeconds`; the last two are pre-write timings). Phase timings use explicit `job-start`/`setup-end`, `suite-start`/`suite-end`, `collect-start`/`collect-end`, `rerun-start`/`rerun-end` and `watchlist-start`/`watchlist-end` markers, excluding budget-script and runner gaps between phases. A phase that never started (no start marker) remains 0.0; a phase with a start marker but no end marker, or an end before its start, is recorded as null and shown as incomplete in the Actions summary. An always-run post-upload step appends `report_step` (including JSON and summary writes), `upload` and `job_total` seconds to `$GITHUB_STEP_SUMMARY` for later budget adjustments.

### 脚本登记与 lane 归属

[`tests/browser/manifest.json`](../../tests/browser/manifest.json) 是浏览器脚本 lane 归属与运行要求的唯一来源：`gate`（PR 门禁）、`extended`（nightly 普通隔离服务）、`extendedFixture`（nightly 独立 fixture 服务）、`production`（生产构建，要求 `previewSafe`）、`perf`（性能与输出验证）、`manual`（需要可见桌面或独立平台 wheel 的人工触发验收）。`npm run check:browser-manifest`（Release checks 独立步骤）校验磁盘与清单一一对应、fixture 与 previewSafe 声明与源码一致、manifest 的 gate 集合与 release-checks.yml 实际调用一致；nightly 从清单派生各 lane 列表。新增浏览器脚本登记清单即可，不修改工作流列表。

`mp4_render_probe.mjs` 与 `reference_drag_performance.mjs` 需要导入 `/src/*.ts`，只在 dev server 上运行；`vite preview` lane 只运行不导入 `/src` 的脚本。需要 `--assistant-fixture` 的浏览器脚本不属于普通隔离服务阶段。

同一文件可登记多个独立场景。每个 `scenario` 与顶层 `test("场景名", …)` 同名，使用小写英文字母、数字和下划线。运行器为每个场景启动独立进程，按场景名记录日志和结果。在对应的隔离服务启动后，可单独运行一个场景。

A file can contain several independent scenarios. Each `scenario` matches a top-level test name using lowercase letters, digits and underscores. The runner starts a separate process per scenario and uses its name for logs and reports. With the corresponding isolated services running, select one scenario with the following command.

```sh
node --test-name-pattern='^canvas_keyboard$' tests/browser/canvas/canvas_keyboard.mjs
```

`extendedHttpFixture` 使用独立 API `:8021` 和网页 `:5181`，API 同时启用 `--http-generation-fixture --assistant-fixture`。需要 HTTP 生成适配器的脚本声明 `httpGenerationFixture: true`，需要助手替身的脚本另声明 `fixture: true`。原有 `extendedFixture` 保留 API `:8020`、网页 `:5180` 和普通生成替身。两组执行前均运行 `node scripts/check-browser-manifest.mjs --lane <lane>`；检查根据清单要求读取实际服务状态，并确认网页代理与直接 API 请求使用同一个隔离服务。

The `extendedHttpFixture` lane uses a separate API on `:8021` and web server on `:5181`, with both `--http-generation-fixture --assistant-fixture` enabled. Scripts requiring HTTP generation adapters declare `httpGenerationFixture: true`; assistant scripts also declare `fixture: true`. The existing `extendedFixture` lane retains its generic provider on API `:8020` and web `:5180`. Before either lane runs, `node scripts/check-browser-manifest.mjs --lane <lane>` checks the live service flags against the manifest and verifies that the web proxy and direct API requests reach the same isolated service.

### 每日可对比基准

`daily-benchmark` 在同一次 nightly 的 `perf-outputs` 之后运行，不重跑浏览器，也不进入发布门槛。固定场景与阈值在 [`scripts/nightly/benchmark.json`](../../scripts/nightly/benchmark.json)：

- `cold-open` 与 `delete`：`--commits 600 --nodes 200`（#180 验收规模）。
- `catalog`：`--projects 200`，每个额外工程 3 个节点，使 `list_projects` 测的是目录成本而不是再放一份 600 提交历史。
- UI：复用本 run 的 `nightly-perf`（`reference_drag_performance.mjs` 的 pan/node `frameP95`，以及渲染探针采样）。[`ui-performance.md`](ui-performance.md) 的 100 ms / 500 ms 预算只作阅读对照，不是这条 lane 的失败线。

比较规则：每个指标越低越好。已写入 `baseline.metrics` 时，相对基线判断回归，一行摘要仍同时给出相对上一次的百分比；基线为空时，以上一次 nightly 的 `daily-benchmark` artifact 为参照（距本次 12–36 小时记为 yesterday，否则记为 previous）。只有同时超过 `regressionRatio`（1.5）和该指标的 `minDeltaMs` 才算回归。套件跑不起来同样 `notify: true`。渲染探针的通过与否仍由 perf-outputs 负责，不在这里重复失败。

不要把开发机计时抄进 `baseline.metrics`。基线应来自 nightly 的 `ubuntu-22.04` artifact。在基线写入之前，摘要写明 `baseline unseeded`。

产物为 artifact `daily-benchmark`（`daily-benchmark.json`）。`nightly-summary.json` 的 `lanes.dailyBenchmark` 带上同一行 `summary` 和 `notify`，供现有 summary 通知路径使用。

## 证据记录

在 PR 或专题验收记录中写明：

- 所验证的代码版本、变更范围和运行环境。
- 实际执行的命令、场景、退出结果及必要日志。
- 使用模型替身还是真实服务，是否验证真实媒体文件。
- 未覆盖范围、已知限制和失败原因。
- If a relevant check also fails on the baseline, record the baseline revision and comparison result, and link an existing issue or create one when appropriate. A baseline failure does not mean the check passed.
- 性能比较的素材、操作、基线及测量方式；没有可比测量时不报告提升比例。

“节点出现”“引用标签显示”“文件下载成功”不能单独证明执行输入正确、结构已保存或媒体可用。关键检查应关联持久化对象、输入快照和实际输出。日志不得包含密钥、用户私有素材或开发机临时路径作为他人的必需依赖。

## v0.1.0 已验证范围与已知限制

以下结论来自 `main` 上的实际执行，未验证的部分明确列出，不用推测代替证据。

**已验证**

- Linux（Ubuntu 22.04.5）、Python 3.12、Node 24.22.1、FFmpeg N-128227：`npm ci`、
  `npm run build`、`serve`、`pytest tests`（937 passed）、`npm test`（411 passed）。
- 隔离浏览器检查：`verify_creation_browser.mjs`、`reference_reconnect.mjs`、
  `context_menu_dismissal.mjs`、`mp4_export.mjs`，Chromium 145 与 Chrome 156 均通过。
- MP4 合成产物经 `ffprobe` 复核：`h264 640x360` + `aac 48000 Hz stereo`，2.0 秒
  时间线输出 2.027 秒。
- 本地服务边界：仅监听 `127.0.0.1`；缺少 `X-OpenDirector-Request` 的请求返回 403。

**已知限制**

- **1080p MP4 导出需要桌面浏览器人工验收**。无 GPU 的无头浏览器只暴露
  640x360 的 H.264 编码能力（`VideoEncoder.isConfigSupported` 在 1280x720 与
  1920x1080 均为 false），自动化检查因此固定为 640x360。
- **真实模型端到端验收未执行**：需要可访问的模型端点或 GPU 授权，当前环境不具备。
- **本节历史验收仅覆盖 Linux + Chromium/Chrome**；后续 Apple Silicon macOS 的安装与基础使用验证见 [独立记录](macos-install-validation.md)，不能据此推断 Intel Mac、Firefox 或 Safari 已验证。
- **故障注入未覆盖**：进程级重启打断进行中的生成、浏览器写盘失败，仅有测试替身级别的覆盖。
- 模型密钥以明文保存在本地 `models.json`（POSIX 下目录 `0700`、文件 `0600`），
  接口响应不返回密钥；这是本地优先的取舍，不是加密存储。

### MiniMax 官方视频适配

```sh
python -m pytest tests/test_minimax_video.py tests/test_vllm_omni_h3.py tests/test_generation_errors.py -q
node --test tests/creationParameters.test.ts
node tests/browser/minimax_h3.mjs
node tests/browser/first_last_frame_connections.mjs
```

浏览器用例沿用本文的隔离 API／Vite 环境，只验证模型配置、真实图片、首尾帧引用、槽位修改及重载，不调用官方服务。`first_last_frame_connections.mjs` 不操作首尾帧选择器，只在画布上依次拖线连接两张图片，核对声明尾帧的模型自动填入首帧与尾帧、项目保存对应的引用角色，并在重载后保持。Python 用例使用真实素材和 HTTP 替身验证协议、冻结输入、恢复不重复提交、错误回执和无鉴权 CDN 下载，不能代替真实账户生成验证。

### 提供商与模型设置

HEIC/HEIF imports and MiniMax H3 image editing:

```sh
PYTHONPATH=packages/core/src:apps/api/src .venv/bin/python -m pytest tests/test_heif.py tests/test_minimax_image.py tests/test_creation_assets.py -q
node tests/browser/heif_import.mjs
```

The browser script uses the isolated API and Vite above. It checks real HEVC-encoded
HEIC/HEIF fixtures through upload and mixed-format drag and drop, oriented pixels,
project reload, both display languages, corrupt/oversized upload rejection, original
downloads and canvas archive round trips, cross-project paste with an unavailable source, and
both MiniMax model submissions with fixture results. Python tests exercise Agent
artifact import and preview, and run the real MiniMax adapter against mocked HTTP through UI
and Agent command sources, checking original bytes, ordered frozen inputs, result
adoption, rejection before submission and request-size limits. These tests do not
call MiniMax, verify model quality, or exercise a live Agent conversation. Camera
HDR profiles and platform wheel installation require separate validation.

HEIF regression coverage also includes conditional browser-image reads (304 without
decoding, while still checking original-file integrity), localized decoder errors,
standalone thumbnail registration, alpha compositing, multi-image rejection and
full-resolution display at the 25-million-pixel limit. Timeline package tests preserve
HEIF bytes and extensions through export/import; the browser check covers FCPXML
media ZIP output and refuses an orphaned preview download in both languages.

HEIC 上传恢复与相机样本 / HEIC upload recovery and camera sample:

```sh
node tests/browser/heif_upload_recovery.mjs
# Optional: download and unpack the review attachment locally first.
HEIF_REVIEW_FILE=/absolute/path/IMG_8066.HEIC node tests/browser/heif_upload_recovery.mjs
```

该脚本可连接上文的隔离 API 和 Vite，也可通过 `CREATION_WEB_URL` 指向 `npm run build` 后的 `npm run preview`（使用相同 `OPENDIRECTOR_API_URL`）。它在中英界面验证普通上传、拖拽、刚创建图片节点的替换上传、图片和视频节点的参考图上传、保存后重开及原始字节。用受控延迟让首次保存回执落在上传期间；注入预览 404 时，必须显示错误、保留已注册原件，且不能创建空白生成节点或误报成功。

This script supports the isolated API and Vite above, or `npm run preview` after a build via `CREATION_WEB_URL` (with the same `OPENDIRECTOR_API_URL`). In both languages it checks upload, drop, replacement in a fresh image node, image/video reference uploads, reopening and original bytes. Controlled delays put the first save acknowledgement inside the upload. An injected preview 404 must report failure and retain the registered original without creating an empty generation item or claiming success.

2026-11-12 使用 [reviewer 提供的 IMG_8066.HEIC](https://github.com/ThinkFlowLab/OpenDirector/pull/287#pullrequestreview-5868923062) 在 macOS 27.2、Chrome 157.0.8103.52 的正式构建上验证：显示尺寸为 3024×4032，保存后重开正常，原件字节不变。另通过可见 Chrome 的系统文件选择器手动导入并刷新验证。原始相机文件和 EXIF 不纳入仓库。受控故障证明了错误处理路径，不能证明 reviewer 当时预览请求失败的具体原因；其他平台及 HDR 色彩准确性仍需单独验收。

On 2026-11-12, the reviewer's linked `IMG_8066.HEIC` was checked in the production build on macOS 27.2 / Chrome 157.0.8103.52: 3024×4032 decoded pixels, successful reopening and unchanged original bytes. Import through the visible Chrome system file picker and refresh were also verified. The original camera file and EXIF are not committed. The injected failure proves the error path, not the cause of the reviewer's preview request failure. Other platforms and HDR color accuracy require separate acceptance.

同日补测 pillow-heif 的两张实拍样本：[小米 `xiaomi.heic`](https://github.com/bigcat88/pillow_heif/blob/master/tests/images/heif_special/xiaomi.heic)（2592×1944）和 [三星 `aux_YCbCr.heic`](https://github.com/bigcat88/pillow_heif/blob/master/tests/images/heif_special/aux_YCbCr.heic)（4000×1848）。两张均通过上述六种模式的中英文检查，显示尺寸与已保存媒体信息一致，原件字节不变；可见 Chrome 中将三张一起导入同一画布并刷新，均正常显示。

Two additional camera samples from pillow-heif passed the same six modes in both languages that day: Xiaomi `xiaomi.heic` (2592×1944) and Samsung `aux_YCbCr.heic` (4000×1848), linked above. Display dimensions matched persisted media facts and original bytes were unchanged. All three photos were also imported into one canvas through visible Chrome and remained visible after refresh.

本地补充手动测试：三张 HEIC 图片导入同一画布，保存并刷新后正常显示。

Additional local manual test: three HEIC images imported into one canvas remain visible after saving and refreshing.

![Local HEIC test after refresh / 本地 HEIC 测试刷新后](images/heif-282/local-heic-test.png)

HEIF 色彩配置回归 / HEIF color-profile regression:

```sh
PYTHONPATH=packages/core/src:apps/api/src .venv/bin/python -m pytest tests/test_heif.py tests/test_creation_assets.py tests/test_tool_tasks.py -q
```

2026-11-12 按 [P3 review](https://github.com/ThinkFlowLab/OpenDirector/pull/287#pullrequestreview-5870014881) 复核发现两条独立路径丢失 ICC：素材库 JPEG，以及资产预览、版本历史和 Agent 预览使用的 WebP。修复后，`IMG_8066.HEIC` 的 536 字节 Display P3 配置在浏览器 PNG、WebP 和 JPEG 中均与原件完全相同。PNG 保持 3024×4032（14,103,756 字节）；360×480 WebP 为 43,812 字节，JPEG 为 51,744 字节。原件下载字节不变；浏览器 PNG 的 ETag 升级，旧预览缓存会重新获取，新缓存继续支持 304。新增用例覆盖带／不带配置的 HEIC、通用 HEIF 和灰度转换；125 项相关测试通过。灰度等非 RGB 像素转换后不继续附带原通道配置，这不是通用色彩空间归一化。

The P3 review above exposed two independent ICC omissions: library JPEGs and the WebP used by asset previews, version history and Agent previews. After the fix, the sample's 536-byte Display P3 profile is byte-identical in browser PNG, WebP and JPEG. PNG remains 3024×4032 (14,103,756 bytes); 360×480 WebP is 43,812 bytes and JPEG is 51,744 bytes. Original downloads are unchanged; the browser PNG ETag is versioned so old renditions are refreshed while current ones retain 304 support. New cases cover profiled/unprofiled HEIC, generic HEIF and grayscale conversion; 125 focused tests passed. Profiles for non-RGB channels are not retained after RGB conversion; this is not general color-space normalization.

本地可见 Chrome 测试：通过系统文件选择器上传同一张 `IMG_8066.HEIC`，再用“替换素材”重新上传以产生两个真实上传版本；核对画布、悬浮资产预览和版本历史。未调用模型生成。

Local visible-Chrome test: upload `IMG_8066.HEIC` through the system file picker, then upload it again with Replace asset to produce two actual upload versions. Inspect the canvas, hover asset preview and version history. No model generation is involved.

![Local canvas test / 本地画布测试](images/heif-282/local-p3-canvas.png)
![Local asset preview test / 本地资产预览测试](images/heif-282/local-p3-asset-preview.png)
![Local version history test / 本地版本历史测试](images/heif-282/local-p3-version-history.png)

`browser-image` 同时供裁剪、蒙版和图像编辑读取原始像素尺寸，因此本次没有直接将长边限制为 2048；单独的显示缩略版本需要与编辑输入区分。首次全尺寸 PNG 传输仍约 14 MB。没有复验其他平台、HDR 准确性或完整 Python 测试集。

`browser-image` also supplies the pixel dimensions for cropping, masks and image editing, so this patch does not impose a 2048-pixel limit on that shared route. A bounded display rendition must be separate from editing inputs. The first full-resolution PNG transfer remains about 14 MB. Other platforms, HDR accuracy and the full Python suite were not revalidated.

MAGI-2 and Kling 4.5 Preview protocol checks use `python -m pytest tests/python/providers/test_higgsfield_open.py -q`. For its bilingual browser workflow, start `python tests/browser/higgsfield_server.py --port 8504`, run Vite with `OPENDIRECTOR_API_URL=http://127.0.0.1:8504 npm run dev -- --port 5504`, and run `node tests/browser/providers/higgsfield_open.mjs`. The fixture creates an isolated temporary project directory and uses the actual upload/generation adapter with mocked HTTP. It checks Kling text and frame generation, 480p draft finalization into a separate 1080p candidate, all three MAGI-2 routes, mixed media, output adoption, reload and MP3 rejection. Screenshots and a JSON receipt are written to `output/playwright/higgsfield` or `CREATION_SCREENSHOTS`.

MAGI-2 和 Kling 4.5 Preview 协议测试命令为 `python -m pytest tests/python/providers/test_higgsfield_open.py -q`。双语浏览器检查使用上述独立服务和命令，覆盖 Kling 文生视频、首尾帧、480p 样片转为独立 1080p 候选和 MAGI-2 三种模式，验证真实适配器发送的请求与工程保存结果，供应商 HTTP 由模拟服务代替。检查不调用真实模型，不证明账户权限、计费或生成质量。真实验收需另行记录实际提交、查询、下载、采用和远端任务编号，不保存密钥。

Kling 4.0 protocol and bilingual workflow checks:

```sh
.venv/bin/python -m pytest tests/test_kling_video.py tests/test_generation_errors.py tests/test_model_http_logging.py -q
node --test tests/providerPresets.test.ts tests/modelResolution.test.ts tests/generationFailureText.test.ts
node tests/browser/kling_video.mjs
```

The browser check uses the isolated creation API and Vite described above. It verifies both locales, optional provider setup, preserved model selections, frame slots, image references, persisted project objects, and fixture-generated video adoption. It uses the generic fixture provider and does not exercise Kling's HTTP adapter. Python protocol tests exercise the actual adapter with mocked HTTP and real image/video bytes. Neither check calls Kling or proves account access, billing, or creative quality. Real-service acceptance requires a valid account and a recorded submit/query/download/adopt workflow, including the model ID, API family and exact endpoint, remote task ID, output video, and screenshots or a recording. Do not record API keys.

```sh
python -m pytest tests/test_model_configs.py -q
node --test tests/providerPresets.test.ts
node tests/browser/provider_settings.mjs
```

浏览器用例使用隔离服务验证提供商预设、手动添加、逐模型图片输入能力、保存不推理、已有连接复用及取消草稿。不会向外部提供商发送请求或保存真实密钥。

## 画布 Markdown 文本节点（#336）

使用隔离的 API 和 Vite 运行已注册到浏览器门禁的回归；在三个终端分别执行：

```sh
# 终端 1：隔离工程存储与模型替身
PYTHONPATH=packages/core/src:apps/api/src .venv/bin/python tests/browser/creation_server.py --port 8027

# 终端 2：前端代理到隔离 API
OPENDIRECTOR_API_URL=http://127.0.0.1:8027 npm run dev -- --port 5187

# 终端 3：文本节点回归
CREATION_WEB_URL=http://127.0.0.1:5187 node tests/browser/canvas_text_markdown.mjs
```

如使用本机安装的浏览器或 Playwright 模块，通过 `BROWSER_PATH`、`PLAYWRIGHT_MODULE` 指定路径。完整浏览器门禁使用 `npm run test:browser`，并将 `CREATION_API_URL`、`CREATION_WEB_URL` 指向同一组隔离服务。

该回归验证：

- 在 zoom 0.8 和 1.3 下，从未选中卡片的角落拖动并选中后立即拖拽缩放手柄，不等待选中后的视口动画结束。指针按住期间视口 transform 字符串保持不变；保存的宽高等于原尺寸加上屏幕位移除以手势开始时的 zoom，允许不超过 1 个画布单位的整数舍入误差。
- 缩放期间没有业务写入，释放指针后只有一次提交；释放位置在手柄外也能结束交互。Escape 和 pointercancel 丢弃临时尺寸、结束历史事务并清除交互保护。正常选中仍可调整视口，手势开始会停止进行中的自动调整；手势后工具栏、生成器和键盘快捷键恢复可用。
- 缩放只修改展示尺寸，保持文本素材不变，一次撤销／重做覆盖整个手势，重新打开工程后宽高保留。锁定文本节点不提供手柄且拒绝编辑。
- Markdown 标题、列表、引用、强调、链接、代码块和表格的渲染，代码块语言标签的展示，以及行内输入缓冲区、全屏源码／预览、选区／光标／滚动交接和中英界面。

自动化必须遵守两个运行条件：

- `canvas text show` 的有界完整源码读取需要正在监听的 HTTP API，即使其他命令使用进程内或 live agent 桥接；没有监听 API 时会返回 `asset_text_api_unavailable`，提示启动 API 并检查 `OPENDIRECTOR_API_URL`。
- 工程租约在 15 秒后过期。跨 agent 轮次的脚本必须续租，否则写入会被拒绝，错误为 `工程已关闭或会话已过期`。

CLI 命令、参数和示例见 [CLI 使用说明](../guides/cli.md)。每个拉取请求的媒体、实测结果和验证范围记录在该拉取请求描述中。

## 定时文字与可移植时间线

```sh
node tests/browser/timeline_text_editing.mjs   # UI/共用命令、保存重启、冲突/锁、双语与输入草稿
node tests/browser/timeline_text_render.mjs    # 真实字体、像素/时序、文字片尾与音频、取消
node tests/browser/timeline_text_archive.mjs   # UI↔CLI 跨工程包、重启续编、MP4 与交换拒绝
node tests/browser/timeline_text_desktop.mjs   # 独立可见 Chrome：横竖 1080p、2000 条/10 分钟与进程 RSS 采样
node tests/browser/timeline_workflow.mjs      # 原有无文字时间线与真实媒体行为
```

前三个文字脚本各自启动临时项目服务和 Vite，使用独立端口；不要指向真实工程。桌面脚本使用新的测试专用 Chrome profile 和可见窗口，不连接用户浏览器。通过 `PLAYWRIGHT_MODULE`、`CHROMIUM_PATH` 指定已有安装；`TIMELINE_TEXT_EVIDENCE` 可指定桌面输出目录，默认 `test-results/issue87/desktop`。运行前检查脚本顶部的端口环境变量；与其他浏览器用例顺序执行以免相互影响测量。

验收须检查实际 `ffprobe` 编码、尺寸和时长，以及导出帧中的中文、起止帧和重叠层次。640×360 自动化通过不能替代桌面 1920×1080 / 1080×1920。浏览器实际编码能力不足应记录为运行环境限制，不能降尺寸后宣称通过 1080p。2000 条、600 秒测量使用同一媒体、帧率和尺寸的无文字基线，分别报告编辑交互延迟、采样 JS 堆、实际合成耗时及文件大小；JS 堆不是整个浏览器/系统内存，也不是精确的进程峰值。

定时文字验收证据见 [Issue #87 验收记录](issue-87-validation.md)。记录必须明确测试替身、真实文件验证、平台边界和已有基线失败；未完成的桌面、wheel 或跨平台检查不能标为通过。

实际 wheel 验证还须在新的隔离虚拟环境安装构建产物，运行 `scripts/verify_install.py`，然后直接检查已安装服务的 `/fonts/manifest.json`、字体字节和许可证，不能用 Vite 的静态资源代替。可运行：

```sh
OPENDIRECTOR_INSTALLED_PYTHON=/absolute/path/to/wheel-venv/bin/python \
  node tests/browser/timeline_text_installed.mjs
```

该脚本自行启动已安装后端，不启动 Vite；后台 PATH 不包含 Node，浏览器仍使用约定的 Playwright/Chrome 安装。实际创建时间线、添加文字、检查预览及缺字诊断/恢复、保存、重启后重开。桌面性能脚本以 500 毫秒间隔采样该隔离 Chrome 实例通过 CDP 报告的进程 PID：POSIX 使用 `ps` RSS，Windows 使用实际 `GetProcessMemoryInfo` 工作集。总和可能重复计算共享页，并非独占内存或精确瞬时峰值，不含 Python/Vite/Node 控制进程。完整逐次采样保存在 `report.json`；存活进程采样失败会报错，零值仅用于内核确认已退出的 PID。

七组时间线脚本共用仓库中的 `tests/browser/host.mjs` 与 `windows_host.py`，不依赖本机忽略目录副本。源码 `PYTHONPATH` 使用平台分隔符，已安装服务移除源码导入和宿主 PATH；Windows 子进程先挂入本测试的私有 Job Object，再开始执行，清理仅终止该 Job。设置 `PYTHON` 指向 **未打包的 Python.org 虚拟环境**，installed 组另设置 `OPENDIRECTOR_INSTALLED_PYTHON` 指向全新 wheel 环境。Microsoft Store Python 的激活启动器曾在真实检查中留下 Job 外的孙进程，host adapter 会在启动测试应用前明确拒绝该解释器；这是测试宿主的支持边界，不把它改为 skip 或改变产品沙箱。

The seven timeline suites share the tracked host adapter. Source imports use the native path delimiter; installed servers have no source import path or ambient Node PATH. Windows uses a private job and actual kernel working-set samples for CDP PIDs. Set `PYTHON` to an unpackaged Python.org venv and `OPENDIRECTOR_INSTALLED_PYTHON` to a fresh wheel venv. Packaged Microsoft Store Python is explicitly rejected before launching the test application because native tests observed descendants outside job ownership. This is a host prerequisite, not a skipped test or a product sandbox change.

解释器发现顺序为显式 `PYTHON`、工程 `.venv`、PATH 中的 `python3` / `python`。显式路径无效时报错；不会静默换解释器。CI 不必创建 `.venv`，但 PATH 必须提供满足项目版本要求的 Python。

Interpreter discovery uses explicit `PYTHON`, then the project `.venv`, then PATH `python3` / `python`. Invalid explicit overrides fail instead of selecting another interpreter. CI may install Python globally; the interpreter must meet the project's supported version requirement.

MOSS 图像与语音接入使用以下检查。浏览器命令连接本文前述隔离 API 和 Vite；可通过环境变量改用其他端口。

```sh
.venv/bin/python -m pytest tests/test_moss.py tests/test_generation_errors.py -q
CREATION_API_URL=http://127.0.0.1:8019 CREATION_WEB_URL=http://127.0.0.1:5179 node tests/browser/moss_provider.mjs
```

Python 用例使用模拟 HTTP 服务及真实 PNG、MP3，检查请求字段、音色、执行快照、文件探测、工程重开和下载恢复不重复生成。通用错误分类和安全提示由现有错误测试负责。浏览器用例检查两种语言下的提供商及型号列表、获取模型失败的具体原因、音色必填、保存重开和实际音频播放；播放器使用隔离服务的 WAV 替身，不代表 MOSS 已生成语音。真实验收另需有效 MOSS 凭证和音色 ID，并保留实际音频、模型标识及播放器截图。

Zhipu BigModel chat access uses the following checks. Browser commands connect to the isolated API and Vite described earlier in this document. Environment variables can override the ports.

```sh
.venv/bin/python -m pytest tests/test_zhipu.py tests/test_model_configs.py -q
node --test tests/providerPresets.test.ts
CREATION_API_URL=http://127.0.0.1:8019 CREATION_WEB_URL=http://127.0.0.1:5179 node tests/browser/new_model_discovery.mjs
CREATION_API_URL=http://127.0.0.1:8019 CREATION_WEB_URL=http://127.0.0.1:5179 node tests/browser/zhipu_provider.mjs
```

The Python cases check how the shared thinking levels map to GLM reasoning_effort. GLM accepts only low, high and max for reasoning_effort. The auto level omits the parameter so the provider default applies, and an unknown level falls back to high as in the DeepSeek branch. Other hosts and the DeepSeek behavior stay unchanged.

The **New model discovery** case runs on its own with the isolated API and Vite. It verifies that a model absent from the preset appears after an authenticated `GET /models`, can be selected and saved, and remains selectable in the assistant. The **Zhipu model settings feedback** case checks both display languages for missing credentials, request progress, upstream failure, retry, empty responses, manual entry, and audio preset isolation. Both cases use local HTTP fixtures and synthetic keys. Real streaming conversations, tool calls, and thinking levels require a separate run with valid Zhipu credentials.

智谱 BigModel GLM-TTS 接入使用以下检查：

```sh
.venv/bin/python -m pytest tests/test_zhipu.py tests/test_voice_library.py tests/test_generation_errors.py -q
# 真实服务验收（会产生费用）：在隔离的 OPENDIRECTOR_ROOT 上启动 opendirector serve 后运行
OPENDIRECTOR_URL=http://127.0.0.1:18238 ZHIPU_API_KEY=... ZHIPU_SAMPLE=/path/to/sample.wav node tests/browser/zhipu_real.mjs
```

Python 用例使用按真实服务响应录制的模拟 HTTP，检查 `/audio/speech` 只请求非流式 WAV 并按 RIFF/WAVE 字节验收（服务默认返回裸 PCM，且部分错误以 HTTP 200 + JSON 返回）、`1113` 余额不足归为额度而非限流、音色库只列出文档中的 7 个预置音色加 `PRIVATE` 复刻音色、复刻前的真实音频校验（mp3/wav、3–30 秒、10 MB）、复刻成功或失败后都删除上传的样本文件、`POST /voice/delete` 删除及重名/不存在的错误映射、试听只从公网 HTTPS 下载且不带凭据，以及统一生成服务的音色预检与执行快照。真实验收需要已充值且开通 GLM-TTS 的 BigModel 账户；保留预置音色与复刻音色生成的实际音频、复刻到删除的完整流程截图，并确认账户中没有遗留的 `voice-clone-input` 文件。

Atlas Cloud chat access uses the following checks. The preset has no fixed model list: the provider form discovers models from the gateway's public `/v1/models` endpoint, like the DeepSeek preset.

```sh
.venv/bin/python -m pytest tests/test_atlascloud.py -q
node --test tests/providerPresets.test.ts
```

The Python cases check that only the high thinking level sends reasoning_effort. The gateway serves several model families and some reject low and medium with a 400, so the other levels use the model default. The Node cases check the preset shape, the label in both display languages and the saved connection identity. Neither calls api.atlascloud.ai. Real streaming and model discovery additionally require network access, and chat requires an Atlas Cloud API key; keep the discovered model count, the reply and the status codes as evidence.

### Voice library / 音色库

The voice browser workflow uses a separate isolated fixture. It runs the real shared voice service, media probing, project storage and generation acceptance with mocked provider HTTP; it does not contact MOSS or a GPU service.

```sh
.venv/bin/python -m pytest tests/test_voice_library.py -q
.venv/bin/python -m pytest tests/test_minimax_speech.py -q
node --test tests/voiceLibrary.test.ts tests/creationParameters.test.ts
# Terminal 1
.venv/bin/python tests/browser/voice_library_server.py --port 8030
# Terminal 2
OPENDIRECTOR_API_URL=http://127.0.0.1:8030 npm run dev -- --port 5190
# Terminal 3 (Playwright installed as for the other browser checks)
CREATION_API_URL=http://127.0.0.1:8030 CREATION_WEB_URL=http://127.0.0.1:5190 node tests/browser/voice_library.mjs
```

For a slow-response regression, set `VOICE_REOPEN_DELAY_MS=17000` for the browser command. It delays the reopened asset request beyond the ordinary 15-second interaction timeout. Cold navigation, saved-state and reopened-media waits have explicit 45-second limits; HTTP errors still fail immediately with their status. No generation is retried.

The audio-reopen check waits for the saved indicator and acknowledges the page's session-release request before reloading. Its result must not depend on an unload-time request reaching the server; keep the server's editing-lease checks intact.

慢响应回归：在浏览器命令的环境变量中设置 `VOICE_REOPEN_DELAY_MS=17000`，让重开后的资源请求超过普通交互的 15 秒等待。冷启动导航、保存状态和重开媒体分别有明确的 45 秒上限；HTTP 错误仍立即报告状态并失败，不重试生成。

The bilingual browser workflow covers opening/outside click/Escape, keyboard tabs, four-column and narrow layouts, real previews and unavailable previews, metadata filters, scoped favorites, loading/error/retry, invalid and valid local audio, creation, selection, Drama3 transcript and Nano reference requirements, supported deletion and failure feedback, model/service switching, project reopening and persisted job input. `moss_speech.mjs` is retained as an alias for this integrated workflow. The pagination regression includes a 15,001-voice catalog. With a configured MOSS account, open the library, go to the next page, and return to the first. Verify the page counts and that returning to the first page restores its entries using read-only requests. Python tests verify provider fields, pagination, credentials, account boundaries, actual audio/container/duration validation, and equivalent Agent operations. Actual provider synthesis still requires a configured service, account permission and a recording authorized for use.

The same browser workflow also covers MiniMax's mainland speech preset in both languages, localized rejection of unsupported model IDs, saved credentials remaining private, read-only system voices, IDs containing spaces, selection retention between HD and Turbo, the 3,000-character precheck (3,000 accepted and 3,001 rejected), and generation/reopen/playback. Its generated audio is a local WAV fixture, not MiniMax output. `test_minimax_speech.py` uses mocked HTTP with real MP3 bytes to check `/t2a_v2` and `/get_voice`, HTTP-200 error envelopes, invalid or incomplete responses, public result downloads without credentials, UI/Agent acceptance and receipts, actual media probing, and recovery after model removal, replacement or whitelist retirement without another synthesis call. Recovery must still reject private destinations, DNS changes to private addresses, and redirects into private networks. `test_generation_recovery.py` also checks that self-hosted downloads retain the accepted origin without credentials after configuration changes; `test_result_download_security.py` pins the same-origin vLLM behavior, including rejection of redirects. Live MiniMax synthesis and perceptual voice quality remain separate real-account checks.

## 视频能力审查回归

`tests/test_capability_contract_integration.py` 检查工具读取共享候选映射与必需输入角色，同时保留准确的模型、操作、接口及实际数量检查。首帧至少两张的声明必须拒绝只发送一张的工具；不同接口的角色不能组合成可用。`tests/test_cutout_capability_acceptance.py` 检查透明背景请求、输出图片和已接受任务重放。视频 HTTP 与浏览器回归另检查最低数量提示、零任务拒绝，以及限制解除后保留草稿和素材继续生成。

The shared-contract integration tests exercise candidate and required-role lookups while retaining selected-model, operation, route and actual-count checks. A two-image first-frame minimum rejects a tool sending one image; roles on separate routes do not combine into availability. Cutout acceptance checks the transparent-background request, output pixels and accepted-task replay. Video HTTP and browser regressions also verify minimum-count diagnostics, rejection before task creation, and generation with preserved drafts and assets after the restriction is removed.

`tests/test_continuation_availability.py` 与 `tests/continuationAvailability.test.ts` 检查续写和普通视频输入分别判断；`tests/test_endpoint_closure.py` 检查缺少模型或操作时准确接口关闭仍然有效。`tests/test_video_capability_acceptance.py` 使用实际适配器、本地 HTTP 和可解码媒体检查动态海报的 124 帧 / 24 fps、编辑蒙版、拒绝前零任务及已接受任务重放。`tests/test_omni_exported_video_capabilities.py` 消费固定版本的 Omni 完整响应，并固定原始观察时间，避免过期状态掩盖能力判断。

The continuation tests keep cached-job continuation separate from uploaded video. Endpoint tests cover exact closures with absent model or operation declarations. Video acceptance tests use real adapters, loopback HTTP and decodable media to check the poster's 124-frame / 24-fps request, editing masks, rejection before acceptance, and accepted-task replay. Exported Omni response tests freeze the original observation time so expiry cannot conceal a support decision.

独立启动以下测试 API，再使用上述 Vite 环境运行浏览器用例。该选项通过真实生成适配器访问回环地址，模型输出由浏览器测试内的 HTTP 服务提供。用例覆盖中英文续写、接口关闭、暂停到期、重新打开项目，以及动态海报拒绝后恢复草稿和生成。其他使用通用替代生成器的浏览器用例继续使用原启动命令。

Start a separate fixture API with the option below, then run the browser check against Vite using the environment described above. This exercises real generation adapters against loopback HTTP; the test server supplies substitute model output. Both languages cover continuation, endpoint closure, pause expiry, reopening the project, and restoring a rejected poster draft before successful generation. Other fixture workflows retain their original startup command.

```sh
PYTHONPATH=packages/core/src:apps/api/src python tests/browser/creation_server.py --port 8019 --http-generation-fixture
# In another terminal, with CREATION_WEB_URL / CREATION_API_URL set:
node tests/browser/video_review_regressions.mjs
```


### Hardware selection / 机型选择

Current Python test modules explicitly declare `pytest.mark.cpu`, independently
of ready/merge/nightly. The `ci_hardware` collection hook assigns CPU to unmarked
migration cases **before** mark deselection. Multiple distinct platform marks,
including inherited module/class/function marks, fail collection. Repeated CPU
marks are harmless. Reserved accelerator marks are never relabeled CPU; this
change adds no accelerator tests, jobs, credentials, or real-provider calls.

当前 Python 模块显式标记 `cpu`，与 CI 层级正交。收集插件在 `-m` 筛选前为
迁移期间未标记的用例补 CPU；模块、类、函数的机型标记合并后若有多个不同值，
收集失败。重复 CPU 标记允许，预留加速器用例不会被改标 CPU。本改动不新增
加速器测试、车道、凭证或真实模型调用。

Release checks and nightly Python phases select `cpu`, including watchlist and
bundled CLI phases. Existing layer expressions are intersected with CPU; the
ready/merge/nightly cutover still waits for PR-7/PR-8. A CPU-only profile is
accepted by the full layer audit only with zero deselections; introducing real
non-CPU cases requires an independent full inventory and their explicit lanes.

Release checks 与 nightly 的 Python 阶段（含 watchlist 和 bundled CLI）选择
CPU，现有层级表达式与 CPU 取交集，尚不切换 ready/merge/nightly。完整层级核对
仅在零排除时接受 CPU profile；未来加入非 CPU 用例时，必须配套独立完整清单
及相应车道，不能用 CPU 子集冒充全量覆盖。

```sh
python -m pytest tests --collect-only -q --ci-profile=all.json
python -m pytest tests --collect-only -q -m cpu --ci-profile=cpu.json
python scripts/ci/check_test_layers.py --profile cpu.json
```

Compare raw test ID sets and layer assignments from both profiles. They must
match for today's all-CPU suite; neither collection proves test execution.
Timing JSON includes per-case hardware and aggregate hardware counts.

比较两份 profile 的原始 ID 和层级；当前全 CPU 套件应完全一致，收集结果
不代表测试执行通过。耗时 JSON 同时记录逐用例机型和机型汇总数量。


Ark duration normalization is shared by capability admission and the submitted JSON through `normalize_ark_parameters`. Verify actual serialized POST values against admission for integral floats, integers, fractional values, booleans, strings and omitted duration in `tests/test_ark_availability.py`; do not round fractional durations or mutate saved intent.

Ark 能力检查和发送 JSON 共用 `normalize_ark_parameters` 归一化时长。在 `tests/test_ark_availability.py` 中比对实际 POST 序列化参数与检查参数，覆盖整数浮点数、整数、小数、布尔值、字符串及省略时长；不对小数时长取整，不修改原始生成意图。

### OpenDev MAGI-2 local image uploads

Run `python -m pytest tests/test_opendev_magi.py tests/test_nextlabs_upload.py tests/test_model_configs.py -q`. These checks use actual image bytes, persisted commands and mocked provider HTTP, not paid generation. They cover token secrecy, local and linked image limits, upload destination/header validation, completion validation, one submission, adoption and reopening.

For both interface languages, run `python tests/browser/nextlabs_server.py --port 8507`, Vite with `OPENDIRECTOR_API_URL=http://127.0.0.1:8507 npm run dev -- --port 5507`, and `node tests/browser/nextlabs_upload.mjs`. The isolated fixture checks service configuration, file-picker import, followed image references, generation, retained input snapshots and reopening. Screenshots and receipts go to `output/playwright/nextlabs`. No real upload credential or paid model call is used.

上述 Python 测试使用真实图片字节、持久化命令和模拟服务 HTTP，验证令牌保密、混合图片数量限制、上传地址及请求头检查、上传确认、单次提交、结果采用和重开。浏览器夹具在隔离工程中验证中英文服务配置、文件选择器导入、跟随图片参考、生成和重开后的输入快照，截图与回执保存在 `output/playwright/nextlabs`。这些检查不使用真实上传凭据，也不调用付费生成服务。
