# Nightly #46: chat divider keyboard focus

[Original browser failure](https://github.com/ThinkFlowLab/OpenDirector/actions/runs/48747106937/job/149853402180)

Reproduction: dock chat on the right at 412 px, reload the project, focus the divider while the assistant state is loading, then let it finish and press ArrowLeft without refocusing. The videos use a synthetic project, a controlled assistant-state read and a test-only caption showing the current focus and ARIA width.

- [Before screenshot](before.png) and [recording](before.mp4): unmodified main `0a0929e5a03a08bd67ea75333d30f67b1ee0ca52`. The composer steals focus and the width remains 412 px.
- [After screenshot](after.png) and [recording](after.mp4): the fix at verified local source commit `10fb6b664b14f16c45f7b820a754ea57e3b39c38`. Focus stays on the divider and the width changes to 422 px. The outgoing revision uses the same product and test files and adds only these review artifacts.

Linux production Vite preview, Chromium 145.0.7632.6, Playwright 1.58.2. No external model calls. These are correctness checks, not latency measurements.
