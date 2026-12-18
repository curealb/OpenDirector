# OpenDirector website

[中文](#中文)

## Preview

Run these commands from the repository root. The build reads public GitHub Releases and needs network access. Run `npm ci` first if Vite is missing.

```sh
preview=$(mktemp -d)
bash scripts/build-website.sh "$preview/dist/OpenDirector"
node_modules/.bin/vite preview "$preview" --host 127.0.0.1 --port 8780 --strictPort
```

Open the [site entry](http://127.0.0.1:8780/OpenDirector/), or go directly to the [English page](http://127.0.0.1:8780/OpenDirector/en/) or the [Simplified Chinese page](http://127.0.0.1:8780/OpenDirector/zh-cn/). The site entry uses your last manual language choice, then the browser language, and defaults to English if neither selects a supported language. With JavaScript disabled, the entry offers links to both pages. Vite supports the byte-range requests the player uses to jump to a shot.

When `GITCODE_RELEASE_ENABLED=true`, the Chinese page uses AtomGit download links for official installers and the English page keeps GitHub links. Set `GITCODE_OWNER` and `GITCODE_REPO` for a local build in that mode; the Website workflow defaults them to `Allen23333` and `OpenDirector` and reads the switch from the repository variable `GITCODE_RELEASE_ENABLED`. The pinned desktop test release stays on GitHub. See the [release guide](../docs/development/release.md#mirror-releases-to-atomgit) for mirror setup.

The local preview uses production URLs for canonical and `hreflang` links. The site entry is the `x-default` alternate for the homepage. The guide index and each guide use their English page as `x-default`. Open Guides in either homepage header to browse the localized index. The [sitemap](http://127.0.0.1:8780/OpenDirector/sitemap.xml) lists the homepages, guide indexes and guides in both languages.

The build copies the example film, the project canvas, the key visual poster, the DeepSeek Harness plugin install screenshot, the WeChat group QR code and the Star illustration from `docs/guides/assets/`. The build downloads the Motion Studio video from the GitHub attachment linked in the repository README and verifies its SHA-256 before adding it to the site. `website/motion/poster.jpg` supplies the video poster.

## Set up GitHub Pages

1. In `ThinkFlowLab/OpenDirector`, a repository maintainer or admin opens **Settings > Pages**. Under **Build and deployment**, set **Source** to **GitHub Actions**. The repository supplies the [Website workflow](../.github/workflows/website.yml) and its deployment permissions. It uses GitHub's built-in token.
2. Merge the website changes into `main`. The Website workflow builds the site and runs its Chromium checks. When they pass, the workflow deploys to the `github-pages` environment. Pull requests run the checks only. To deploy the current `main` manually, open **Actions > Website > Run workflow**, select `main`, and click **Run workflow**.
3. After `deploy` succeeds, open the [site entry](https://thinkflowlab.github.io/OpenDirector/), the [English page](https://thinkflowlab.github.io/OpenDirector/en/), and the [Simplified Chinese page](https://thinkflowlab.github.io/OpenDirector/zh-cn/). Switch languages and check that each download points to the expected Release asset. Verify that each language page has a self-referencing canonical, the `hreflang` links include both language pages and the `x-default` entry, and the [sitemap](https://thinkflowlab.github.io/OpenDirector/sitemap.xml) lists the homepages, guide indexes and guides in both languages. Follow a guide link and check that switching languages opens the same guide. To roll back a site change, revert it on `main`.

## Publish a desktop release

1. Follow the [release guide](../docs/development/release.md). Check that Release checks and the latest nightly `gate-parity` passed. After the version-bump PR merges, push a new `vMAJOR.MINOR.PATCH` tag on that merge commit to the official repository. The tag must match the version in `apps/desktop/package.json`.
2. The [Desktop release workflow](../.github/workflows/desktop-release.yml) creates or reuses a draft for that tag. macOS and Windows each build and test their installer, then attach it and its `.sha256` file to the draft. For a release that ships both platforms, expect an Apple Silicon DMG, a Windows x64 EXE, and two checksum files.
3. Complete the [desktop acceptance checks](../docs/development/desktop.md#delivery-boundary) for each platform you plan to publish. In **Releases**, open the draft, verify its assets, review the English release notes, and click **Publish release**. Retry failed packaging jobs while the release is still a draft.
4. Publishing the release triggers a Website build on `main`. When the AtomGit mirror is enabled, [Mirror release to AtomGit](../.github/workflows/mirror-release.yml) syncs the release first and then starts the Website build; otherwise the Website workflow starts the build directly. For each platform, the build selects the highest official version with an uploaded installer for that architecture. Both language pages use that release's version label and release notes link; the Chinese page uses the AtomGit download URL when the mirror is enabled. If you add an installer after publication, run **Actions > Website > Run workflow** on `main` to refresh the site.

The hero badge follows the resolved installers. The Releases section in `website/messages.mjs` is maintained by hand: add the new version there when you publish. The site check warns when that list is behind the latest published release.

A Windows-only release updates the Windows download. Mac users keep the latest available Mac package. Until a platform has an official installer, its download points to the [tested desktop preview](https://github.com/FayeSpica/OpenDirector/releases/tag/v0.1.4-desktop-test.23) and carries a test-build label. If the GitHub API request fails, the build stops and the previous deployment stays online.

OpenDirector includes the version in each installer filename. GitHub's `releases/latest/download/<filename>` looks for that exact file in the repository's latest release. Resolving the assets at build time keeps both downloads usable even when they come from different tags. Updating an installed desktop app is tracked in [#367](https://github.com/ThinkFlowLab/OpenDirector/issues/367).

## 中文

### 本地预览

在仓库根目录运行上面的命令。构建时需要联网读取公开的 GitHub Releases。如果缺少 Vite，先运行 `npm ci`。可以打开[网站入口](http://127.0.0.1:8780/OpenDirector/)，也可以直达[英文页](http://127.0.0.1:8780/OpenDirector/en/)或[简体中文页](http://127.0.0.1:8780/OpenDirector/zh-cn/)。网站入口优先采用上次手动选择的语言，其次采用浏览器语言。两者都未匹配到支持的语言时，默认进入英文页。关闭 JavaScript 后，仍可在入口手动选择语言。Vite 支持分段读取视频，可以直接跳到所选镜头。

设置 `GITCODE_RELEASE_ENABLED=true` 后，中文页的官方安装包使用 AtomGit 下载链接，英文页继续使用 GitHub。本地构建时还需设置 `GITCODE_OWNER` 和 `GITCODE_REPO`；Website 工作流默认取 `Allen23333` 和 `OpenDirector`，并从仓库变量 `GITCODE_RELEASE_ENABLED` 读取开关。固定的桌面测试版仍指向 GitHub。镜像配置见[发布指南](../docs/development/release.md#atomgit-镜像发布)。

本地预览中的 canonical 和 `hreflang` 链接使用生产网址。首页的 `x-default` 指向网站入口，指南目录及每篇指南的 `x-default` 指向英文版。从首页顶部的「指南」进入当前语言的目录。[站点地图](http://127.0.0.1:8780/OpenDirector/sitemap.xml)列出首页、指南目录和指南的中英文生产网址。

构建脚本会从 `docs/guides/assets/` 复制示例成片、工程画布、主视觉海报、DeepSeek Harness 插件安装截图、微信群二维码和 Star 示意图。构建脚本从仓库 README 链接的 GitHub 附件下载 Motion Studio 演示视频，验证 SHA-256 后将视频加入站点。`website/motion/poster.jpg` 是播放器的封面。

### 首次配置 GitHub Pages

1. 具有 Maintain 或 Admin 权限的维护者打开官方仓库 `ThinkFlowLab/OpenDirector` 的 **Settings > Pages**，在 **Build and deployment** 中将 **Source** 设为 **GitHub Actions**。仓库提供了 [Website 工作流](../.github/workflows/website.yml)，其中已声明部署权限，使用 GitHub 内置令牌。
2. 将网站改动合入 `main`。Website 会构建网站并运行 Chromium 检查，通过后部署到 `github-pages` 环境。PR 只运行检查。需要手动部署时，打开 **Actions > Website > Run workflow**，选择 `main`，点击 **Run workflow**。
3. `deploy` 成功后，分别打开[网站入口](https://thinkflowlab.github.io/OpenDirector/)、[英文页](https://thinkflowlab.github.io/OpenDirector/en/)和[简体中文页](https://thinkflowlab.github.io/OpenDirector/zh-cn/)。切换语言，确认两个平台的下载链接指向预期的 Release 附件。检查两个语言页的 canonical 是否各自指向自身，`hreflang` 是否包含两个语言页和 `x-default` 入口，以及[站点地图](https://thinkflowlab.github.io/OpenDirector/sitemap.xml)是否列出首页、指南目录和指南的中英文网址。打开一篇指南，并确认切换语言后仍打开同一篇指南。如需回退网站，在 `main` 撤销对应改动。

### 发布桌面版

1. 按[版本发布指南](../docs/development/release.md)确认 Release checks 和最近一次 nightly 的 `gate-parity` 均已通过。版本号 PR 合入 `main` 后，在该合入提交上打新的 `vMAJOR.MINOR.PATCH` 标签并推到官方仓库。标签中的版本号须与 `apps/desktop/package.json` 一致。
2. [Desktop release 工作流](../.github/workflows/desktop-release.yml)会为该标签创建或复用 Release 草稿。macOS 和 Windows 各自打包，通过本机安装和启动检查后，把安装包和对应的 `.sha256` 文件上传到同一份草稿。两个平台都发布时，草稿应包含 Apple Silicon DMG、Windows x64 EXE 和两份校验文件。
3. 维护者在各发布平台完成[桌面版验收](../docs/development/desktop.zh-CN.md)，再到 **Releases** 打开草稿，核对附件和英文发布说明，点击 **Publish release**。如果打包任务失败，在草稿状态下重跑。
4. 公开 Release 后，Website 会在 `main` 上重新构建。启用 AtomGit 镜像时，[Mirror release to AtomGit](../.github/workflows/mirror-release.yml) 会先同步附件，再启动 Website 构建；未启用时由 Website 工作流直接启动。对每个平台，构建脚本选取包含对应架构安装包的最高正式版本。两个语言页面都使用该 Release 的版本号和发布说明链接；启用镜像后，中文页使用 AtomGit 的下载地址。如果在公开后补传了安装包，到 **Actions > Website > Run workflow** 选择 `main` 刷新网站即可。

首屏徽标跟随解析到的安装包。「版本发布」区块在 `website/messages.mjs` 中手工维护：发布时把新版本加进去。列表落后于最新已发布版本时，站点检查会给出警告。

如果本次只发 Windows 包，Windows 下载会更新，Mac 用户仍能下载已有的最新 Mac 包。某个平台首次发布正式安装包前，网站提供[已验证的桌面测试版](https://github.com/FayeSpica/OpenDirector/releases/tag/v0.1.4-desktop-test.23)，并标明「测试版」。如果请求 GitHub API 失败，本次构建停止，线上继续使用上一次成功部署的页面。

OpenDirector 的安装包文件名含版本号。GitHub 的 `releases/latest/download/<文件名>` 只在仓库最新 Release 中查找该文件。构建时按平台查找附件，即使两个安装包来自不同标签，也能给出各自的下载地址。已安装桌面应用的升级由 [#367](https://github.com/ThinkFlowLab/OpenDirector/issues/367) 跟进。
