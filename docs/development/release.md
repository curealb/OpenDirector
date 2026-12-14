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
- If an upload fails, rerun the failed jobs so they reuse the built wheels. The upload checks all existing release files that match the wheel set before sending missing wheels. A matching hash is skipped. A different hash or yanked file stops the upload.
- If verification needs a fix on main after TestPyPI staging, dispatch OpenDirector release from main with the existing tag and the original tag-push run ID in source-run-id. Use a completed run with successful tag, installer and TestPyPI jobs and unexpired artifacts. The workflow checks the tag commit and reuses the original installers and wheels. The install matrix, draft attachment and production upload all check the same TestPyPI wheel hashes. Leave source-run-id empty for an installer-only manual run.

### Python wheel 发布

- 管理员保护主程序的正式标签，并在 Actions Secrets 设置 `TEST_PYPI_API_TOKEN` 和 `PYPI_API_TOKEN`。各索引上的项目创建后，把 token 权限收窄到 `opendirector`。
- wheel 版本取自 `pyproject.toml`。首批构建 macOS 15+ Apple Silicon、Windows x64 和 glibc 2.35+ Linux x86-64。各平台用 Python 3.11 和 3.12 从 TestPyPI 试装，依赖从 PyPI 安装。试装时用外部 FFmpeg 裁剪短片，再用 ffprobe 核验 H.264 输出。通过后，桌面安装包、wheel 和 SHA-256 一起附到 GitHub Release 草稿，同一批 wheel 再上传正式 PyPI。
- 上传失败时重跑失败作业，复用原 wheel。已上传文件的哈希一致就跳过，发现冲突或文件已被撤回就停止。PyPI 上传成功后再发布 GitHub Release。
- 如果 wheel 已上传 TestPyPI，安装验证仍需在 main 修复，从 main 手动运行 OpenDirector release，填写现有 tag，并在 source-run-id 中填写原 tag push 的运行 ID。原运行须已结束，标签检查、安装包和 TestPyPI 任务须通过，产物须仍在保留期内。补发会核对标签提交，复用原安装包和 wheel。安装矩阵、草稿附件和正式上传都核对同一份 TestPyPI wheel 哈希。只补桌面安装包时留空 source-run-id。

## Publish the DSH plugin on npm

```mermaid
flowchart LR
    A["Plugin release tag on main"] --> B["Pack and test on DSH"]
    B --> C["CI publishes to npm next"]
    C --> D["Verify installation from next"]
    D -->|Pass| E["CI sets npm latest in the same run"]
```

1. In [npm package settings](https://www.npmjs.com/package/dsh-opendirector/access), add a GitHub Actions Trusted Publisher for `ThinkFlowLab/OpenDirector` and workflow `dsh-npm-release.yml`. Leave **Environment name** empty. Enable **Allow npm publish** and **Allow npm dist-tag**.
2. Bump the version in `plugins/deepseek-harness/package.json` and its lockfile. Tag the release commit on `main` with the matching version, such as `dsh-opendirector-v0.1.0`, and push the tag. [DSH npm release](../../.github/workflows/dsh-npm-release.yml) runs the whole release automatically.

Actions tests the tarball on DSH `0.2.2-rc.1` and `0.2.2-rc.5`, publishes it to `next` using OIDC, then installs `dsh-opendirector@next` from npm on both versions. After both installs and the integrity check pass, Actions updates `latest` in the same run. If either install fails, `latest` stays on the previous release.

### DSH 插件发布

1. 在 [npm 包设置](https://www.npmjs.com/package/dsh-opendirector/access) 添加 GitHub Actions Trusted Publisher，填写 `ThinkFlowLab/OpenDirector` 和 `dsh-npm-release.yml`，**Environment name** 留空。勾选 **Allow npm publish** 和 **Allow npm dist-tag**。
2. 更新 `plugins/deepseek-harness/package.json` 和锁文件里的版本。在 `main` 的发布提交上打对应标签，例如 `dsh-opendirector-v0.1.0`，然后推送标签。[DSH npm release](../../.github/workflows/dsh-npm-release.yml) 会自动跑完整个发布流程。

Actions 在 DSH `0.2.2-rc.1` 和 `0.2.2-rc.5` 试装 tarball，通过 OIDC 发布到 `next`，再用两个 DSH 版本从 npm 试装 `dsh-opendirector@next`。两次试装和完整性检查通过后，同一次运行自动更新 `latest`。任一次试装失败，`latest` 继续指向上一版。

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
