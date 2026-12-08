# Release tags and daily cuts

OpenDirector application releases use SemVer Git tags and a GitHub Release. Release readiness stays the go/no-go on [#7](https://github.com/ThinkFlowLab/OpenDirector/issues/7).

## Tag

Application tags are `vMAJOR.MINOR.PATCH`. Keep a single application release stream. Keep CalVer, date tags, and nightly tags out of it.

- Daily patch cuts stay on the current minor, `v0.N.x`.
- Every 14 days, cut the next minor (`v0.2.0`, `v0.3.0`, and so on). This page does not name a calendar date for the first `v0.2.0`.
- Bump MAJOR only when declaring a supported public product (`v1.0.0`).

`v0.1.0`, `v0.1.1`, and `v0.1.2` are the first tags on this line. Each published tag has a GitHub Release. In-tree version fields stay at the last cut until the next version-bump pull request lands.

A published tag is immutable and points at one `main` commit: the commit after the version-bump pull request merges. Do not retag. Do not create a floating `latest` git tag.

Pushing the tag starts [OpenDirector release](../../.github/workflows/desktop-release.yml). Wait for the verified installers and wheels to be attached to the draft and for PyPI publication to finish before publishing the GitHub Release. Notes are English and list the merges since the previous tag.

## Publish the Python wheels

```mermaid
flowchart LR
    A["Protected application tag on main"] --> B["Build wheels and desktop installers"]
    B --> C["Upload wheels to TestPyPI"]
    C --> D["Install and test from TestPyPI"]
    D --> E["Attach installers, wheels and hashes to draft"]
    E --> F["Upload the same wheels to PyPI"]
```

- A repository admin protects the application release tags and sets the Actions secrets `TEST_PYPI_API_TOKEN` and `PYPI_API_TOKEN`. Scope each token to `opendirector` on its own index once the project exists there.
- Wheels follow the version in `pyproject.toml`. The release builds for macOS 15+ Apple Silicon, Windows x64, and glibc 2.35+ Linux x86-64. On each platform the workflow checks TestPyPI installation on Python 3.11 and 3.12, using PyPI for dependencies. It trims a short video with external FFmpeg and checks the H.264 output with ffprobe. Installers and wheels have SHA-256 files in the draft release.
- If an upload fails, rerun the failed jobs so they reuse the built wheels. The upload checks all existing release files that match the wheel set before sending missing wheels. A matching hash is skipped. A different hash or yanked file stops the upload. The existing desktop workflow's manual run is for installer recovery.

### Python wheel 发布

- 管理员保护主程序的正式标签，并在 Actions Secrets 设置 `TEST_PYPI_API_TOKEN` 和 `PYPI_API_TOKEN`。各索引上的项目创建后，把 token 权限收窄到 `opendirector`。
- wheel 版本取自 `pyproject.toml`。首批构建 macOS 15+ Apple Silicon、Windows x64 和 glibc 2.35+ Linux x86-64。各平台用 Python 3.11 和 3.12 从 TestPyPI 试装，依赖从 PyPI 安装。试装时用外部 FFmpeg 裁剪短片，再用 ffprobe 核验 H.264 输出。通过后，桌面安装包、wheel 和 SHA-256 一起附到 GitHub Release 草稿，同一批 wheel 再上传正式 PyPI。
- 上传失败时重跑失败作业，复用原 wheel。已上传文件的哈希一致就跳过，发现冲突或文件已被撤回就停止。PyPI 上传成功后再发布 GitHub Release。

## Stage the DSH plugin on npm

```mermaid
flowchart LR
    A["Protected plugin tag on main"] --> B["Pack and test on DSH"]
    B --> C["CI stages the tarball"]
    C --> D["Maintainer approves to next with 2FA"]
    D --> E["Verify the npm install"]
    E --> F["Maintainer promotes to latest"]
```

1. A repository admin enables a tag ruleset for `dsh-opendirector-v*` that limits creation to release maintainers and protects tags against updates and deletion. Add the `NPM_TOKEN` Actions secret using a granular token scoped to `dsh-opendirector` with **Read and write (stage only)** permissions.
2. When the plugin tarball changes, bump the version in `plugins/deepseek-harness/package.json` and its lockfile. Tag the release commit on `main` with the matching plugin version, for example `dsh-opendirector-v0.1.0`. Pushing the tag starts [DSH npm release](../../.github/workflows/dsh-npm-release.yml). It tests the tarball on DSH `0.2.2-rc.1` and `0.2.2-rc.5`, retains it with its SHA-256 in the run, and stages it for `next`. A rerun skips identical pending or published versions and stops on conflicts.
3. The npm maintainer reviews the stage ID from Actions and runs `npm stage approve <stage-id>` with 2FA. Verify the npm version from a clean DSH desktop installation and through the CLI. After the release acceptance in [RFC #728](https://github.com/ThinkFlowLab/OpenDirector/issues/728) passes, the maintainer runs `npm dist-tag add dsh-opendirector@<version> latest`.

### DSH 插件发布

1. 仓库管理员为 `dsh-opendirector-v*` 启用标签保护规则，仅允许发布维护者创建标签，并保护标签免于修改或删除。在 Actions Secrets 添加 `NPM_TOKEN`，范围限于 `dsh-opendirector`，权限选 **Read and write (stage only)**。
2. 插件产物有变化时，更新 `plugins/deepseek-harness/package.json` 和锁文件里的插件版本。在 `main` 上的发布提交打对应标签，例如 `dsh-opendirector-v0.1.0`。推送标签后，CI 打包，在 DSH `0.2.2-rc.1` 和 `0.2.2-rc.5` 试装，保留 tarball 和 SHA-256，再提交到 npm 的 `next` 待审。重跑时，内容一致就跳过，发现冲突就停止。
3. npm 维护者根据 Actions 里的 stage ID 执行 `npm stage approve <stage-id>`，用 2FA 批准后版本进入 `next`。从 npm 用 DSH 桌面版和 CLI 验证安装。[RFC #728](https://github.com/ThinkFlowLab/OpenDirector/issues/728) 的首发验收通过后，再执行 `npm dist-tag add dsh-opendirector@<version> latest`。

## When to cut

Do not tag every merge. One cut covers that day's landed work: a version-bump pull request, then one tag.

Cut around 04:00 Asia/Shanghai, after the nightly that starts at about 02:00 Asia/Shanghai (`0 18 * * *` UTC in [`nightly.yml`](../../.github/workflows/nightly.yml)). A daily patch runs only when `main` has merges since the previous tag and both of these are green:

- [Release checks](../../.github/workflows/release-checks.yml)
- the last nightly `gate-parity` lane

Skip that morning's patch when there are no merges, or when that gate is red or still running. The advisory nightly lanes `browser-production`, `browser-extended`, and `perf-outputs` do not block. What each nightly lane covers stays in the [validation guide](validation.md).

Nightly CI is a gate, not a public release. It does not create a tag.

## Minor every 14 days

Every 14 days, the ~04:00 Asia/Shanghai cut is a minor ("big release"): `v0.(N+1).0`, not another patch. Use the same version-field alignment and an English GitHub Release. Daily patches then continue on the new minor.

If the gate is red or still running when that minor is due, delay the minor until the gate is green. Do not skip the minor, and do not cut it while the gate is red. The next green cut while a minor is waiting is that minor, not a patch.

## Version-bump pull request

Align the same fields as [#248](https://github.com/ThinkFlowLab/OpenDirector/pull/248) and [#204](https://github.com/ThinkFlowLab/OpenDirector/pull/204):

| Field | Where |
| --- | --- |
| npm package and lockfile | `package.json`, `package-lock.json` |
| Python distribution | `pyproject.toml` |
| Local API OpenAPI version | `apps/api/src/opendirector_api/main.py` (`FastAPI` `version`) |
| DeepSeek ACP `clientInfo` | `packages/core/src/opendirector/agent/deepseek.py` |
| Claude plugin manifest | `packages/core/src/opendirector/agent/native.py` (the `version` written into `.claude-plugin/plugin.json`) |

On every other change, leave these fields at the last cut. Tag the `main` commit after this pull request merges.

## Later installable nightlies

If installable nightlies are added later, publish them as GitHub prereleases (for example `v0.1.3-nightly.YYYYMMDD`) and keep the repository's latest release on the public SemVer tag. Prereleases stay off the public tag stream.
