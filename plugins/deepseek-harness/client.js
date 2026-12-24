window.__ModuleLoader__.load({
  id: 'dsh-opendirector',
  factory(require) {
    const React = require('react')
    const h = React.createElement
    const icon =
      'data:image/png;base64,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'
    const strings = {
      lang: ['zh-CN', 'en-US'],
      recent: ['最近工程', 'Recent projects'],
      projects: ['工程列表', 'Projects'],
      projectName: ['工程名称', 'Project name'],
      modified: ['最近修改', 'Last modified'],
      searchProjects: ['搜索工程', 'Search projects'],
      results: ['搜索结果', 'Search results'],
      noResults: ['没有匹配的工程', 'No matching projects'],
      clearSearch: ['清空搜索', 'Clear search'],
      refreshList: ['刷新', 'Refresh'],
      loadingList: ['正在读取工程…', 'Loading projects…'],
      emptyList: ['当前工作区暂无工程。', 'No projects in this workspace.'],
      listError: ['无法读取工程列表，请刷新重试。', 'Could not load projects. Refresh to retry.'],
      showAll: ['查看全部工程', 'Show all projects'],
      less: ['收起', 'Show fewer'],

      title: ['OpenDirector', 'OpenDirector'],
      site: ['官网', 'Website'],
      github: ['GitHub', 'GitHub'],
      external: ['在新窗口打开', 'Opens in a new window'],
      intro: [
        '在对话里让 AI 剪出第一版，再到画布里挑镜头、调节奏。',
        'Ask for a rough cut in chat, then refine each shot on the canvas.',
      ],
      upgrade: ['立即升级', 'Upgrade now'],
      upgradeDesktop: ['升级并重启', 'Update and restart'],
      desktopDownload: ['正在下载桌面应用…', 'Downloading the desktop app…'],
      desktopVerifyProgress: ['正在校验安装包…', 'Verifying installer…'],
      windowsUpgrade: ['升级（需手动退出）', 'Update (manual quit required)'],
      unhealthy: ['进程运行中 · 服务无响应', 'Running · Not responding'],
      windowsQuit: [
        '请在桌面应用按 Ctrl+Q 退出，随后将自动安装并重启。',
        'Press Ctrl+Q in Desktop to continue. Installation and restart will follow.',
      ],
      windowsUnconfirmed: [
        '无法确认 Windows 升级结果，请检查桌面应用安装和运行状态。',
        'Could not confirm the Windows update. Check the installation and whether Desktop is running.',
      ],
      desktopQuit: [
        '正在等待桌面应用退出，请查看桌面应用提示…',
        'Waiting for Desktop to quit. Check Desktop for a prompt…',
      ],
      desktopRestart: ['正在重启并验证新版…', 'Restarting and checking the new version…'],
      desktopSuccess: ['桌面应用已升级至', 'Desktop updated to'],
      desktopPermission: [
        '请检查桌面应用安装目录的写入权限。',
        'Check write access to the Desktop installation folder.',
      ],
      desktopVerify: ['无法验证桌面应用或安装包。', 'Could not verify the app or installer.'],
      desktopManualStop: [
        '桌面应用未退出。请从桌面应用的应用菜单退出，再回到 DSH 重新检测。',
        'Desktop did not quit. Quit from the Desktop application menu, then refresh DSH.',
      ],
      desktopCancelled: ['桌面应用未退出，操作已取消。', 'Desktop did not quit. Operation cancelled.'],
      desktopRestored: [
        '新版未能启动，已恢复原版本。',
        'The update failed to launch. Restored the previous version.',
      ],
      desktopUnconfirmed: [
        '尚未确认新版启动，已保留原应用备份。请检查桌面应用。',
        'Startup is unconfirmed. The previous app is backed up. Check Desktop.',
      ],
      desktopFailed: [
        '升级未完成，请检查网络、应用位置和系统提示后重新检测。',
        'Update incomplete. Check the network, app location and system prompts, then check again.',
      ],
      downloadUpgrade: ['下载升级包', 'Download update'],
      upgradeRunning: [
        '升级会重启后台服务，正在执行的任务可能中断。工程和设置会保留。',
        'Upgrading restarts the background service and may interrupt jobs. Projects and settings will be kept.',
      ],
      upgradeStopped: ['升级后后台服务仍将保持关闭。', 'The background service will stay off after the upgrade.'],
      confirmUpgrade: ['确认升级', 'Confirm upgrade'],
      upgraded: ['后台服务已升级至', 'Background service upgraded to'],
      upgradeFailed: [
        '升级失败，已保留原版本。请检查网络和磁盘空间后重试。',
        'Upgrade failed. The previous version was kept. Check your network and disk space, then retry.',
      ],
      recoveryFailed: [
        '无法确认重启状态。请重新检测后台服务。',
        'Could not verify the restart. Check the background service again.',
      ],
      updateAvailable: ['有新版本', 'Update available'],
      releaseNotes: ['查看发布说明', 'View release notes'],
      viewPackage: ['在 PyPI 查看', 'View on PyPI'],
      services: ['服务连接', 'Services'],
      desktop: ['桌面应用', 'Desktop app'],
      local: ['后台服务', 'Background service'],
      remote: ['远程服务', 'Remote service'],
      cancel: ['取消', 'Cancel'],
      missing: ['未发现', 'Not found'],
      found: ['已发现', 'Detected'],
      uninstalled: ['未安装', 'Not installed'],
      setup: ['后台服务与桌面应用共享工程目录。', 'The background service and desktop app share the same projects.'],
      desktopStopped: ['未运行', 'Not running'],
      installDesktop: ['下载安装', 'Download and install'],
      startDesktop: ['启动并连接', 'Start and connect'],
      desktopPowerOff: ['关闭或重启桌面应用？', 'Quit or restart the desktop app?'],
      desktopPowerHint: [
        '关闭窗口只会隐藏桌面应用，断开 DSH 也不会停止服务。点击开关可退出或重启。',
        'Closing the window only hides Desktop. Switching services or disconnecting keeps it running. Use the switch to quit or restart.',
      ],
      desktopWarning: [
        '先保存工作，等待任务完成。退出会停止桌面应用及其服务。重启会先退出，若 DSH 原已连接此应用，会尝试重新连接。已保存的工程会保留。',
        'Save your work and wait for jobs to finish. Quit stops Desktop and its service. Restart quits first and reconnects if previously connected. Saved projects are kept.',
      ],
      restart: ['重启', 'Restart'],
      stopDesktop: ['确认退出', 'Quit'],
      uninstallDesktop: ['卸载桌面应用', 'Uninstall desktop app'],
      desktopRemoval: [
        '即使桌面应用是你手动安装的，也会被移除。工程、素材和设置会保留。',
        'This removes the desktop app even if you installed it yourself. Projects, media and settings will be kept.',
      ],
      desktopInstalling: ['正在安装桌面应用…', 'Installing the desktop app…'],
      desktopStarting: ['正在启动并连接…', 'Starting and connecting…'],
      desktopSetup: [
        '安装完成后将自动启动并连接，已有工程和设置会保留。',
        'Desktop will start and connect automatically after installation. Existing projects and settings are preserved.',
      ],
      desktopInstallFailed: [
        '桌面应用安装失败，请检查网络和安装权限后重试。',
        'Installation failed. Check network access and permissions, then try again.',
      ],
      desktopStartFailed: [
        '未能连接桌面应用，请检查启动提示后重新检测。',
        'Could not connect. Check for startup prompts and scan again.',
      ],
      notFound: [
        '未发现可用的桌面应用，请先启动 OpenDirector。',
        'No desktop service found. Start OpenDirector first.',
      ],
      connect: ['连接', 'Connect'],
      uninstall: ['卸载后台服务', 'Uninstall background service'],
      uninstallConfirm: ['确认卸载', 'Uninstall'],
      uninstallNotice: [
        '只移除 DSH 安装的后台服务运行环境，保留工程、素材和设置。',
        'Remove only the local runtime installed by DSH. Keep projects, media, and settings.',
      ],
      uninstalling: ['正在卸载…', 'Uninstalling…'],
      uninstallFailed: [
        '卸载失败。请检查运行环境是否仍在使用，以及你是否有权限删除它。',
        'Uninstall failed. Check whether the runtime is still in use and you have permission to remove it.',
      ],
      latestVersion: ['最新兼容版', 'Latest compatible version'],
      checkingVersion: ['正在查询最新版本…', 'Checking for the latest version…'],
      checkAtInstall: ['安装时会检查最新兼容版本。', 'Setup will check for the latest compatible version.'],
      versionUnavailable: ['暂时查不到版本，安装时会重试。', 'Version unavailable. Setup will check again.'],
      install: ['安装并启动', 'Install and start'],
      checking: ['正在验证服务…', 'Verifying service…'],
      preparing: ['正在准备运行环境…', 'Preparing runtime…'],
      downloading: ['正在从 PyPI 安装 OpenDirector…', 'Installing OpenDirector from PyPI…'],
      power: ['后台服务', 'background service'],
      powerOn: ['启动并连接后台服务', 'Start and connect the background service'],
      powerOff: ['关闭或重启后台服务？', 'Turn off or restart the background service?'],
      stopped: ['已关闭', 'Off'],
      detached: ['运行中 · 未连接', 'Running · Not connected'],
      turnOff: ['关闭后台服务', 'Turn off background service'],
      running: ['运行中', 'Running'],
      stopConfirm: [
        '任务可能中断，工程和设置会保留。',
        'Running jobs may stop. Projects and settings will be kept.',
      ],
      stop: ['确认关闭', 'Turn off'],
      stopping: ['正在关闭…', 'Stopping…'],
      stopFailed: [
        '未能确认服务已关闭，请重新检测。',
        'Could not confirm shutdown. Check the service again.',
      ],
      starting: ['正在启动…', 'Starting…'],
      managedSetup: [
        '与桌面应用共享工程目录。安装时会自动下载缺少的 Python、uv、FFmpeg 和 ffprobe。',
        'Projects are shared with Desktop. Setup downloads Python, uv, FFmpeg and ffprobe as needed.',
      ],
      notice: [
        '从 PyPI 安装到独立环境，与桌面应用共享工程 · 需要 uv、FFmpeg 和 ffprobe',
        'Install from PyPI in an isolated environment and share projects with Desktop · Requires uv, FFmpeg and ffprobe',
      ],
      linked: ['已连接', 'Connected'],
      disconnect: ['断开 DSH 连接', 'Disconnect DSH'],
      disconnectInfo: [
        '切换或断开不会停止已有任务。切换服务后，请使用新会话。',
        'Switching or disconnecting keeps jobs running. Start a new chat after switching.',
      ],
      open: ['查看 OpenDirector 画布 ↗', 'View OpenDirector canvas ↗'],
      chat: ['返回会话', 'Back to chat'],
      remoteInfo: ['已授权的 HTTPS 地址或本机隧道地址', 'Authorized HTTPS origin or local tunnel URL'],
      lost: ['连接中断', 'Offline'],
      retry: ['重新连接', 'Reconnect'],
      refresh: ['重新检测', 'Check again'],
      offline: [
        '服务未响应或接口不兼容。请检查地址、网络和 OpenDirector 运行状态。',
        'Service unreachable or incompatible. Check the address, network and server.',
      ],
      preparingMedia: ['正在准备并校验媒体工具…', 'Preparing and verifying media tools…'],
      mediaSetupFailed: [
        '未能下载或校验媒体工具。请检查下载源和目录写入权限，然后重试。',
        'Could not download or verify media tools. Check download sources and write permissions, then retry.',
      ],
      preparingUv: ['正在准备并校验 uv…', 'Preparing and verifying uv…'],
      uvSetupFailed: [
        '未能下载或校验 uv。请检查下载源和目录写入权限，或自行安装 uv 后重试。',
        'Could not download or verify uv. Check download sources and write permissions, or install uv manually and retry.',
      ],
      missingUv: [
        '无法运行 uv。请在终端检查 uv --version，安装或修复 uv 后重启 DSH。',
        'Cannot run uv. Check uv --version in a terminal, then install or repair uv and restart DSH.',
      ],
      missingFfmpeg: [
        '无法运行 ffmpeg。请将 FFmpeg 加入 PATH 并重启 DSH。',
        'Cannot run ffmpeg. Add FFmpeg to PATH and restart DSH.',
      ],
      missingFfprobe: [
        '无法运行 ffprobe。请将 ffprobe 加入 PATH 并重启 DSH。',
        'Cannot run ffprobe. Add ffprobe to PATH and restart DSH.',
      ],
      creatingRuntime: ['正在创建 Python 3.12 环境…', 'Creating the Python 3.12 environment…'],
      checkingRuntime: ['正在检查后台服务…', 'Checking the background service…'],
      runtimeFailed: [
        '无法创建 Python 3.12 环境。请检查 Python 下载连接和目录写入权限。',
        'Could not create the Python 3.12 environment. Check Python download access and directory permissions.',
      ],
      downloadFailed: [
        '从 PyPI 安装 OpenDirector 失败。请检查网络、代理设置和磁盘空间后重试。',
        'Could not install OpenDirector from PyPI. Check network access, proxy settings and free disk space.',
      ],
      runtimeInvalid: [
        '安装后无法运行 OpenDirector 命令。请重新安装后台服务。',
        'The OpenDirector command failed after installation. Reinstall the background service.',
      ],
      serviceExited: [
        '后台服务在启动期间退出了。请检查工作区权限和端口占用后重试。',
        'The background service exited during startup. Check workspace permissions and port availability, then retry.',
      ],
      startTimeout: [
        '后台服务尚未就绪。请稍后刷新，查看服务是否已启动。',
        'The background service is not ready yet. Refresh in a moment to check its status.',
      ],
      installFailed: [
        '安装中断，请检查网络和磁盘空间后重试。',
        'Installation interrupted. Check network and disk space, then retry.',
      ],
      startFailed: [
        '启动失败，请检查后台服务运行环境。',
        'Could not start the background service. Check the runtime.',
      ],
      invalid: [
        '无法验证连接。请检查地址或刷新 DSH。',
        'Could not verify the connection. Check the URL or refresh DSH.',
      ],
      lastProgress: ['上次进展 {time}，安装任务仍在运行。请勿重复安装。', 'Last progress at {time}. Installation is still running. Do not start another install.'],
      slowInstall: ['两分钟未切换阶段。可检查网络和磁盘空间，等待任务结束后再重试。', 'No stage change for two minutes. Check network and disk space. Wait for the task to finish before retrying.'],
      reviewDesktop: ['查看桌面应用', 'Review desktop app'],
      installRecovery: ['当前没有正在运行的安装。可重试或查看桌面应用。两者共享工程目录，切换不会搬移工程。', 'No installation is active. Retry or review the desktop app. Both use the same project folder. Switching leaves projects in place.'],
      interrupted: [
        '上次操作中断，请先检查当前安装和运行状态。',
        'The last operation was interrupted. Check the installation and service status before continuing.',
      ],
      acknowledge: ['知道了', 'Dismiss'],
      workspaceBusy: [
        '工作区已被占用，请先停止正在运行的服务。',
        'Stop the service using this workspace before starting another.',
      ],
      localInUse: [
        '后台服务正在使用此工作区。启动桌面应用前，请先停止后台服务。',
        'The background service is using this workspace. Stop it before starting Desktop.',
      ],
      desktopInUse: [
        '桌面应用正在使用此工作区。启动后台服务前，请先退出桌面应用。',
        'Desktop is using this workspace. Quit Desktop before starting the background service.',
      ],
      connectLocal: ['连接后台服务', 'Connect to background service'],
      connectDesktop: ['连接桌面应用', 'Connect to desktop app'],
      externalService: [
        '此服务由外部启动，当前仅可连接。',
        'This service was started outside DSH. You can connect to it without managing it.',
      ],
      adoptDesktop: ['接管桌面应用', 'Manage desktop app'],
      adoptNotice: [
        '允许 DSH 关闭、重启和升级此桌面应用实例？',
        'Allow DSH to quit, restart and update this running Desktop instance?',
      ],
      allow: ['允许', 'Allow'],
      upgradeDesktopStopped: ['升级后桌面应用仍将保持关闭。', 'Desktop will stay off after the update.'],
      upgradeDesktopRunning: [
        '升级会重启桌面应用，请先保存工作并等待任务完成。',
        'Desktop will restart. Save your work and wait for jobs to finish first.',
      ],
      busy: ['正在处理另一项操作。', 'Another operation is in progress.'],
      reload: ['请重新启动 DSH 以加载新版连接器。', 'Restart DSH to load the updated connector.'],
      changed: ['服务已变化，请重新检测。', 'Service changed. Check again.'],
    }
    const language = (i) => Object.fromEntries(Object.entries(strings).map(([k, v]) => [k, v[i]]))
    const css = `
      .odc{box-sizing:border-box;display:flex;flex-direction:column;height:100%;width:100%;overflow:auto;color:var(--dsw-alias-label-primary);background:var(--dsw-alias-bg-base);padding:clamp(20px,8vh,76px) 5% 24px}
      .odc header{display:flex;align-items:center;flex-wrap:wrap;gap:6px 18px;font-size:20px;font-weight:550}
      .odc-brand,.odc-links{display:flex;align-items:center;gap:9px}
      .odc-links{flex-wrap:wrap;gap:4px 16px}
      .odc-header-actions{display:flex;align-items:center;justify-content:flex-end;flex-wrap:wrap;gap:4px 10px;margin-left:auto}
      .odc-header-actions button{white-space:nowrap}
      .odc-plugin{font-size:12px;font-weight:400;color:var(--dsw-alias-label-secondary);white-space:nowrap}
      .odc .odc-intro{font-size:14px;margin:12px 0 -10px}
      .odc a.odc-external{min-height:26px;padding:0;gap:4px;white-space:nowrap;font-weight:450;border-radius:3px}
      .odc a.odc-external span:first-child{text-decoration:underline;text-underline-offset:3px;text-decoration-color:color-mix(in srgb,currentColor 40%,transparent)}
      .odc a.odc-external:hover,.odc a.odc-external:focus-visible{color:var(--dsw-alias-label-primary)}
      .odc a.odc-external:focus-visible{outline:2px solid currentColor;outline-offset:3px}
      .odc h2{font-size:19px;line-height:1.5;margin:16px 0 6px;font-weight:550}
      .odc p{color:var(--dsw-alias-label-secondary);font-size:14px;line-height:1.7;margin:0 auto;overflow-wrap:anywhere}
      .odc button,.odc a{display:inline-flex;align-items:center;justify-content:center;cursor:pointer;color:var(--dsw-alias-label-secondary);font:inherit;font-size:13px;padding:6px 11px;border-radius:9px;background:none;border:0;text-decoration:none}
      .odc button:hover{background:var(--dsw-alias-interactive-bg-hover)}
      .odc .primary{background:var(--dsw-alias-label-primary);color:var(--dsw-alias-bg-base);font-size:14px;padding:10px 18px;min-width:136px;margin:23px auto 10px;font-weight:500}
      .odc .primary:hover{opacity:.86}
      .odc input{box-sizing:border-box;margin-top:4px;border:1px solid var(--dsw-alias-border-l2);background:transparent;border-radius:8px;width:min(100%,420px);min-width:0;padding:7px 10px;font:inherit;font-size:13px;color:inherit}
      .odc button:disabled{cursor:default;opacity:.55}
      .odc .ok:before{content:'';display:inline-block;width:8px;height:8px;border-radius:50%;margin:0 9px 2px 0;background:#63c98d}
      .odc [role=alert]{margin-top:12px;color:#dc804a}
      .odc-desk{container-type:inline-size;padding:30px 0 24px}
      .odc-bar,.odc-form,.odc-actions,.odc-heading,.odc-columns,.odc a.odc-project{display:flex;align-items:center;gap:12px}
      .odc .odc-power{width:34px;height:20px;padding:2px;box-sizing:border-box;border-radius:12px;background:color-mix(in srgb,currentColor 28%,transparent);justify-content:flex-start;flex:none}
      .odc .odc-power[aria-checked=true]{background:#279c63}
      .odc-power:before{content:'';width:16px;height:16px;background:white;border-radius:50%;box-shadow:0 1px 3px #0003}
      .odc .odc-power[aria-checked=true]:before{transform:translateX(14px)}
      .odc-bar,.odc-power-wrap{position:relative}
      .odc-power-wrap{flex:none;line-height:0}
      .odc-stop{position:absolute;z-index:6;left:50%;transform:translateX(-50%);margin-top:10px;width:296px;box-sizing:border-box;padding:14px;border:1px solid var(--dsw-alias-border-l2);border-radius:12px;background:var(--dsw-alias-bg-base);box-shadow:0 8px 30px #0003;line-height:1.5}
      @container(max-width:400px){.odc-power-wrap{position:static}.odc-stop{width:min(296px,100%)}}
      .odc .odc-stop p{margin:5px 0 12px;line-height:1.5;text-wrap:balance}
      .odc-stop strong{color:var(--dsw-alias-label-primary);font-size:14px;font-weight:550}
      .odc-stop-actions{display:flex;justify-content:flex-end;gap:8px;flex-wrap:wrap}
      .odc-stop-actions button{border:1px solid var(--dsw-alias-border-l2);border-radius:8px}
      .odc-stop-actions button:last-child{color:#fff;background:#bb452b;border-color:transparent}
      .odc-stop-actions button:last-child:hover{background:#a63922}
      .odc-service{padding:12px 14px;margin-bottom:30px;border:1px solid var(--dsw-alias-border-l2);border-radius:13px;background:color-mix(in srgb,currentColor 3%,transparent)}
      .odc-bar,.odc-form{flex-wrap:wrap;font-size:13px;color:var(--dsw-alias-label-secondary)}
      .odc .odc-update .odc-upgrade{background:var(--dsw-alias-label-primary);color:var(--dsw-alias-bg-base);padding:6px 12px;margin-left:auto;font-weight:500;text-decoration:none}
      .odc .odc-update .odc-upgrade:hover{opacity:.85}
      .odc-update{display:flex;align-items:center;gap:8px;flex-wrap:wrap;color:var(--dsw-alias-label-secondary)}
      .odc-actions{margin-left:auto;gap:6px}
      .odc-service p{font-size:13px;margin:8px 8px 0}
      .odc-form{padding:10px 0 0 8px}
      .odc-form input{flex:1 1 200px;margin:0;color:var(--dsw-alias-label-primary)}
      .odc-picker{position:relative;color:var(--dsw-alias-label-primary)}
      .odc-picker .odc-trigger{gap:9px;font-size:15px;color:inherit;font-weight:550;padding:8px}
      .odc-menu{position:absolute;top:calc(100% + 6px);left:0;z-index:5;width:min(298px,calc(100cqw - 34px));max-height:60vh;overflow:auto;box-sizing:border-box;border-radius:13px;padding:6px;border:1px solid var(--dsw-alias-border-l2);background:var(--dsw-alias-bg-base);box-shadow:0 8px 30px #0003}
      .odc-menu button{width:100%;justify-content:start;text-align:left;gap:12px;padding:10px 12px;color:inherit;font-size:14px}
      .odc-menu button:focus-visible{background:var(--dsw-alias-interactive-bg-hover)}
      .odc-menu button span:first-of-type{flex:1;min-width:0}
      .odc-menu small{font-size:12px;display:block;color:var(--dsw-alias-label-secondary);overflow-wrap:anywhere;margin-top:3px}
      .odc-menu>small{padding:0 12px 8px;line-height:1.5}
      .odc-menu hr{border:0;border-top:1px solid var(--dsw-alias-border-l2);margin:5px}
      .odc-columns,.odc-project time{font-size:12px;color:var(--dsw-alias-label-secondary);font-variant-numeric:tabular-nums}
      .odc-actions .primary{min-width:0;font-size:13px;padding:8px 14px;margin:0}
      .odc-heading,.odc-columns{justify-content:space-between}
      .odc-heading{margin-bottom:12px;flex-wrap:wrap;gap:8px}
      .odc-search{display:flex;align-items:center;gap:7px;margin-left:auto;padding:0 9px;width:224px;max-width:100%;box-sizing:border-box;border:1px solid var(--dsw-alias-border-l2);border-radius:8px;color:var(--dsw-alias-label-secondary)}
      .odc-search:focus-within{border-color:var(--dsw-alias-label-secondary)}
      .odc-search svg{flex:none}
      .odc .odc-search input{margin:0;flex:1;min-width:0;border:0;outline:none;padding:7px 0;font:inherit;font-size:13px;line-height:18px}
      .odc-search input::placeholder{color:var(--dsw-alias-label-secondary)}
      .odc .odc-search button{width:24px;height:24px;padding:0;margin-right:-5px;flex:none;font-size:16px}
      @container(max-width:560px){.odc-search{order:3;width:100%}.odc-heading .odc-refresh{margin-left:auto}}
      .odc-heading h2{font-size:16px;margin:0}
      .odc-columns{padding:8px 42px 9px;border-bottom:1px solid var(--dsw-alias-border-l2)}
      .odc a.odc-project{padding:14px 12px;justify-content:start;color:inherit;font-size:14px;border-radius:8px}
      .odc a.odc-project:hover,.odc a.odc-project:focus-visible{background:var(--dsw-alias-interactive-bg-hover)}
      .odc-project svg,.odc-project span:last-child{color:var(--dsw-alias-label-secondary);flex:none;width:18px}
      .odc-project span:first-of-type{flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .odc .odc-more{display:block;margin:12px auto}
      .odc .odc-refresh,.odc .odc-busy{gap:6px;display:inline-flex;align-items:center}
      .odc-refresh:before{content:'↻';font-size:16px;line-height:1}
      .odc .odc-ring{width:16px;height:16px;flex:0 0 16px;display:block;transform:rotate(-90deg)}
      .odc .odc-busy{font-variant-numeric:tabular-nums}
      .odc-ring circle{transition:stroke-dasharray .3s ease}
      .odc-status{position:relative}
      .odc-status [aria-hidden]{position:absolute;left:0;white-space:nowrap;pointer-events:none;opacity:0}
      .odc-fold>div{display:flow-root}
      .odc-menu{transform-origin:top left}
      .odc-stop{transform-origin:top center}
      @keyframes odc-spin{to{rotate:360deg}}
      @keyframes odc-fade{from{opacity:0}to{opacity:1}}
      @media(prefers-reduced-motion:no-preference){
        .odc{--od-fast:100ms;--od-normal:150ms;--od-slow:200ms;--od-ease:cubic-bezier(.2,0,0,1)}
        .odc button,.odc a{transition:background-color var(--od-fast),opacity var(--od-fast),scale var(--od-fast)}
        .odc button:enabled:active,.odc a.primary:active{scale:.97}
        .odc .odc-power{transition:background-color var(--od-slow)}
        .odc-power:before{transition:transform var(--od-slow) var(--od-ease)}
        .odc-trigger svg:last-child{transition:rotate var(--od-normal) var(--od-ease)}
        .odc-trigger[aria-expanded=true] svg:last-child{rotate:180deg}
        .odc-project span:last-child{transition:translate var(--od-fast)}
        .odc-project:is(:hover,:focus-visible) span:last-child{translate:2px -2px}
        .odc-refresh[aria-busy=true]:before,.odc-ring.indeterminate{animation:odc-spin .8s linear infinite}
        .odc-rows,.odc-status>span,.odc [role=alert]{animation:odc-fade var(--od-normal) ease-out}
        .odc-status [aria-hidden]{animation-direction:reverse}
        .odc-menu,.odc-stop{transition:opacity var(--od-normal),translate var(--od-normal) var(--od-ease),scale var(--od-normal) var(--od-ease)}
        .odc-fold{display:grid;grid-template-rows:1fr;transition:opacity var(--od-normal),grid-template-rows var(--od-slow) var(--od-ease)}
        .odc-fold>div{min-height:0;overflow:clip;overflow-clip-margin:3px}
        .odc [inert]:is(.odc-menu,.odc-stop){opacity:0;translate:0 -5px;scale:.98;transition-duration:var(--od-fast)}
        .odc-fold[inert]{opacity:0;grid-template-rows:0fr}
        @starting-style{
          .odc-menu,.odc-stop{opacity:0;translate:0 -5px;scale:.98}
          .odc-fold{opacity:0;grid-template-rows:0fr}
        }
      }
      @container(max-width:560px){.odc-actions{justify-content:flex-end;flex-wrap:wrap}.odc-columns{display:none}.odc a.odc-project{display:grid;grid-template-columns:18px minmax(0,1fr) 18px;gap:4px 10px}.odc-project time{grid-area:2/2}.odc-project svg,.odc-project span:last-child{grid-row:1/3}}
    `
    return {
      inject: ['slots', 'locale', 'layout'],
      apply(ctx) {
        const ns = 'dsh-opendirector'
        ctx.effect(
          () => ctx.locale.register(ns, { zh: language(0), en: language(1) }),
          'OpenDirector locales',
        )
        const t = ctx.locale.bind(ns)
        const repository = 'https://github.com/ThinkFlowLab/OpenDirector'
        const packagePage = (version) => 'https://pypi.org/project/opendirector/' + version + '/'
        function externalLink(href, label, description = label) {
          const title = description + ' · ' + t('external')
          return h(
            'a',
            {
              className: 'odc-external',
              href,
              target: '_blank',
              rel: 'noopener noreferrer',
              title,
              'aria-label': title,
            },
            h('span', null, label),
            h('span', { 'aria-hidden': true }, '↗'),
          )
        }
        function Presence({ children }) {
          const last = React.useRef(null)
          const element = React.useRef(null)
          const [, clear] = React.useReducer((n) => n + 1, 0)
          React.useLayoutEffect(() => {
            if (children) {
              last.current = children
              if (element.current.inert) {
                element.current.inert = false
                element.current.querySelector('input,button')?.focus()
              }
              return
            }
            if (!element.current) return
            const node = element.current
            node.inert = true
            let cancelled = false
            const remove = () => {
              if (!cancelled) {
                last.current = null
                clear()
              }
            }
            const animations = node.getAnimations()
            if (animations.length) Promise.allSettled(animations.map((a) => a.finished)).then(remove)
            else remove()
            return () => {
              cancelled = true
            }
          }, [children])
          const child = children || last.current
          return child && React.cloneElement(child, { ref: element, 'aria-hidden': !children || undefined })
        }
        const fold = (child) =>
          h(Presence, null, child && h('div', { className: 'odc-fold' }, h('div', null, child)))
        function Loading({ label, progress }) {
          const percent = progress?.total ? Math.floor((100 * progress.bytes) / progress.total) : null
          const detail =
            percent != null ? percent + '%' : progress ? (progress.bytes / 1e6).toFixed(1) + ' MB' : ''
          const circle = { cx: 10, cy: 10, r: 8, fill: 'none', stroke: 'currentColor', strokeWidth: 2 }
          return h(
            'span',
            { className: 'odc-busy' },
            h(
              'svg',
              {
                className: 'odc-ring' + (percent == null ? ' indeterminate' : ''),
                viewBox: '0 0 20 20',
                'aria-hidden': true,
              },
              h('circle', { ...circle, opacity: 0.2 }),
              h('circle', {
                ...circle,
                pathLength: 100,
                strokeLinecap: 'round',
                strokeDasharray: (percent ?? 68) + ' 100',
              }),
            ),
            detail ? label.replace(/…$/, '') + ' ' + detail : label,
          )
        }
        function ServiceStatus({ state, busy, online }) {
          const label = t(state)
          const previous = React.useRef(null)
          React.useLayoutEffect(() => {
            previous.current = label
          }, [label])
          return h(
            'span',
            { className: 'odc-status', role: 'status' },
            previous.current &&
              previous.current !== label &&
              h('span', { key: 'old-' + label, 'aria-hidden': true }, previous.current),
            busy
              ? h(Loading, { key: label, label })
              : h('span', { key: label, className: online ? 'ok' : '' }, label),
          )
        }
        function Projects({ connection, nonce, showSource }) {
          const [rows, setRows] = React.useState(null)
          const [retry, refresh] = React.useReducer((n) => n + 1, 0)
          const [loading, setLoading] = React.useState(true)
          const [failed, setFailed] = React.useState(false)
          const [query, setQuery] = React.useState('')
          const search = React.useRef(null)
          const clearSearch = () => {
            setQuery('')
            search.current.focus()
          }
          const [all, expand] = React.useState(false)
          React.useEffect(() => {
            const controller = new AbortController()
            const { signal } = controller
            setLoading(true)
            setFailed(false)
            fetch('/api/dsh-opendirector/target', {
              method: 'POST',
              signal,
              headers: { 'Content-Type': 'application/json', 'X-OD-Connector': nonce },
              body: JSON.stringify({ action: 'listProjects', input: connection.url }),
            })
              .then(async (r) => {
                if (!r.ok) throw Error()
                const { projects } = await r.json()
                if (!Array.isArray(projects)) throw Error()
                if (!signal.aborted) setRows(projects)
              })
              .catch(() => {
                if (!signal.aborted) {
                  setFailed(true)
                }
              })
              .finally(() => {
                if (!signal.aborted) setLoading(false)
              })
            return () => controller.abort()
          }, [connection.url, nonce, retry])
          const date = new Intl.DateTimeFormat(t('lang'), {
            year: 'numeric',
            month: '2-digit',
            day: '2-digit',
            hour: '2-digit',
            minute: '2-digit',
            hour12: false,
          })
          const recent = rows?.some((p) => p.modified)
          const term = query.trim().normalize('NFKC').toLowerCase()
          const visible = React.useMemo(() => {
            if (!term) return all ? rows : rows?.slice(0, 8)
            return rows?.filter(
              (p) =>
                p.name.normalize('NFKC').toLowerCase().includes(term) || p.id.toLowerCase().includes(term),
            )
          }, [rows, all, term])
          const folder = h(
            'svg',
            {
              width: 18,
              height: 18,
              viewBox: '0 0 24 24',
              fill: 'none',
              stroke: 'currentColor',
              strokeWidth: 1.6,
              strokeLinejoin: 'round',
              'aria-hidden': true,
            },
            h('path', {
              d: 'M2.5 6a2 2 0 0 1 2-2H9l2.5 3h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-15a2 2 0 0 1-2-2zM3 10h18',
            }),
          )
          return h(
            'div',
            null,
            h(
              'div',
              { className: 'odc-heading' },
              h(
                'h2',
                { 'aria-live': 'polite' },
                (term && visible
                  ? t('results') + ' (' + visible.length + ')'
                  : t(recent && !all ? 'recent' : 'projects')) +
                  (showSource ? ' · ' + t(connection.kind) : ''),
              ),
              h(
                'div',
                { className: 'odc-search', role: 'search' },
                h(
                  'svg',
                  {
                    width: 15,
                    height: 15,
                    viewBox: '0 0 24 24',
                    fill: 'none',
                    stroke: 'currentColor',
                    strokeWidth: 1.8,
                    strokeLinecap: 'round',
                    'aria-hidden': true,
                  },
                  h('circle', { cx: 10, cy: 10, r: 7 }),
                  h('path', { d: 'M15 15L21 21' }),
                ),
                h('input', {
                  ref: search,
                  type: 'text',
                  role: 'searchbox',
                  'aria-label': t('searchProjects'),
                  placeholder: t('searchProjects'),
                  value: query,
                  onChange: (e) => setQuery(e.target.value),
                  onKeyDown: (e) => {
                    if (e.key === 'Escape' && query && !e.nativeEvent.isComposing) {
                      e.preventDefault()
                      e.stopPropagation()
                      clearSearch()
                    }
                  },
                }),
                query &&
                  h(
                    'button',
                    {
                      type: 'button',
                      'aria-label': t('clearSearch'),
                      title: t('clearSearch'),
                      onClick: clearSearch,
                    },
                    '×',
                  ),
              ),
              h(
                'button',
                { className: 'odc-refresh', onClick: refresh, disabled: loading, 'aria-busy': loading },
                t('refreshList'),
              ),
            ),
            fold(failed && h('p', { role: 'alert' }, t('listError'))),
            !rows
              ? loading && h('p', { role: 'status' }, t('loadingList'))
              : !rows.length
                ? h('p', null, t('emptyList'))
                : !visible.length
                  ? h('p', { role: 'status' }, t('noResults'))
                  : h(
                      'div',
                      { className: 'odc-rows' },
                      recent &&
                        h(
                          'div',
                          { className: 'odc-columns' },
                          h('span', null, t('projectName')),
                          h('span', null, t('modified')),
                        ),
                      visible.map((p) =>
                        h(
                          'a',
                          {
                            key: p.id,
                            className: 'odc-project',
                            target: '_blank',
                            rel: 'noreferrer',
                            title: p.name,
                            href: connection.url + '/ai-tool/ai-canvas/' + p.id,
                          },
                          folder,
                          h('span', null, p.name),
                          h('time', null, p.modified ? date.format(p.modified) : ''),
                          h('span', { 'aria-hidden': true }, '↗'),
                        ),
                      ),
                      !term &&
                        rows.length > 8 &&
                        h(
                          'button',
                          { className: 'odc-more', onClick: () => expand(!all) },
                          all ? t('less') : t('showAll') + ' (' + rows.length + ')',
                        ),
                    ),
          )
        }
        function ServiceMenu({ kind, data, updates, disabled, onChoose }) {
          const [open, toggle] = React.useState(false)
          const root = React.useRef(null)
          const trigger = React.useRef(null)
          const start = React.useRef(0)
          const current = data.connected || data.bound
          const items = () => Array.from(root.current.querySelectorAll('[role^="menuitem"]'))
          const close = () => {
            toggle(false)
            trigger.current.focus()
          }
          React.useEffect(() => {
            if (!open) return
            const list = items()
            list.at(start.current)?.focus()
            const outside = (e) => {
              if (!root.current?.contains(e.target)) toggle(false)
            }
            document.addEventListener('pointerdown', outside, true)
            return () => document.removeEventListener('pointerdown', outside, true)
          }, [open])
          function navigate(e) {
            const list = items()
            const index = list.indexOf(e.target)
            const move = { ArrowUp: index - 1, ArrowDown: (index + 1) % list.length, Home: 0, End: -1 }
            if (e.key === 'Escape') close()
            else if (Object.hasOwn(move, e.key)) list.at(move[e.key])?.focus()
            else return
            e.preventDefault()
            e.stopPropagation()
          }
          const paths = {
            desktop: 'M4 3H20Q22 3 22 5V15Q22 17 20 17H4Q2 17 2 15V5Q2 3 4 3ZM12 17V21M8 21H16',
            local: 'M3 7L12 2L21 7V17L12 22L3 17ZM3 7L12 12L21 7M12 12V22M7.5 4.5L16.5 9.5',
            remote: 'M22 12A10 10 0 1 1 2 12A10 10 0 1 1 22 12M2 12H22M12 2C6 7 6 17 12 22C18 17 18 7 12 2Z',
            arrow: 'M6 9L12 15L18 9',
          }
          const glyph = (k) =>
            h(
              'svg',
              {
                width: k === 'arrow' ? 15 : 18,
                height: k === 'arrow' ? 15 : 18,
                viewBox: '0 0 24 24',
                fill: 'none',
                stroke: 'currentColor',
                strokeWidth: 1.7,
                strokeLinejoin: 'round',
                strokeLinecap: 'round',
                'aria-hidden': true,
              },
              h('path', { d: paths[k] }),
            )
          function item(k, hint) {
            const service = Boolean(paths[k])
            const checked = k === current?.kind
            return h(
              'button',
              {
                key: k,
                role: service ? 'menuitemradio' : 'menuitem',
                'aria-checked': service ? checked : undefined,
                tabIndex: -1,
                'data-kind': k,
                onClick: () => {
                  close()
                  onChoose(k)
                },
              },
              service && glyph(k),
              h(
                'span',
                null,
                t(k),
                hint && h('small', null, hint),
                updates[k] && h('small', null, t('updateAvailable') + ' · v' + updates[k]),
              ),
              checked && h('span', { 'aria-hidden': true }, '✓'),
            )
          }
          return h(
            'div',
            {
              className: 'odc-picker',
              ref: root,
              onBlur: (e) => {
                if (!e.currentTarget.contains(e.relatedTarget)) toggle(false)
              },
            },
            h(
              'button',
              {
                ref: trigger,
                className: 'odc-trigger',
                disabled,
                'aria-haspopup': 'menu',
                'aria-expanded': open,
                onClick: () => {
                  start.current = 0
                  toggle(!open)
                },
                onKeyDown: (e) => {
                  if (['ArrowDown', 'ArrowUp'].includes(e.key)) {
                    e.preventDefault()
                    start.current = e.key === 'ArrowUp' ? -1 : 0
                    toggle(true)
                  }
                },
              },
              glyph(kind),
              t(kind),
              glyph('arrow'),
            ),
            h(
              Presence,
              null,
              open &&
                h(
                  'div',
                  { className: 'odc-menu', role: 'menu', 'aria-label': t('services'), onKeyDown: navigate },
                  ['desktop', 'local', 'remote'].map((k) => {
                    if (k === 'local') {
                      if (data.shared) return item(k, 'v' + data.shared.version + ' · ' + data.shared.url)
                      if (data.workspaceOwner === 'local' && !data.running) return item(k, t('unhealthy'))
                      const label = !data.installed
                        ? 'uninstalled'
                        : data.running?.unhealthy
                          ? 'unhealthy'
                          : data.running
                            ? 'running'
                            : 'stopped'
                      const version =
                        data.local?.version ||
                        data.install?.latest ||
                        (current?.kind === 'local' && current.version)
                      return item(k, [version && 'v' + version, t(label)].filter(Boolean).join(' · '))
                    }
                    const source = k === 'desktop' ? data.desktop : k === current?.kind ? current : null
                    return item(
                      k,
                      source
                        ? [source.version && 'v' + source.version, source.url].filter(Boolean).join(' · ')
                        : k === 'desktop'
                          ? [
                              data.desktopControl?.version && 'v' + data.desktopControl.version,
                              t(
                                data.desktopControl?.unhealthy ? 'unhealthy' : data.desktopState || 'missing',
                              ),
                            ]
                              .filter(Boolean)
                              .join(' · ')
                          : data.remoteUrl,
                    )
                  }),
                  h('hr'),
                  item('refresh'),
                  current && item('disconnect'),
                  current && h('small', null, t('disconnectInfo')),
                ),
            ),
          )
        }
        function Panel() {
          const [adoption, confirmAdoption] = React.useState(null)
          const [upgradeTarget, confirmUpgrade] = React.useState(null)
          const [upgraded, setUpgraded] = React.useState(null)
          const [removal, confirmRemoval] = React.useState(null)
          const [stopTarget, confirmStop] = React.useState(null)
          const [selection, select] = React.useState(null)
          const [data, set] = React.useState({})
          const [draft, edit] = React.useState(null)
          const [error, fail] = React.useState(null)
          const [busy, wait] = React.useState(null)
          const sequence = React.useRef(0)
          const pending = React.useRef(false)
          const url = draft ?? data.remoteUrl ?? ''
          const locked = Boolean(busy || data.active)
          const post = (snapshot, action, input) =>
            fetch('/api/dsh-opendirector/target', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json', 'X-OD-Connector': snapshot.nonce },
              body: JSON.stringify({ action, input, revision: snapshot.revision }),
            })
          async function request(kind = '', action = '', input, opening = false) {
            if (pending.current) return
            const id = ++sequence.current
            const upgrading = action === 'upgrade' || action === 'upgradeDesktop'
            if (kind || action) {
              confirmAdoption(null)
              confirmRemoval(null)
              confirmUpgrade(null)
              setUpgraded(null)
            }
            if (kind || action || !data.nonce) fail(null)
            if (action || kind) {
              pending.current = true
              wait({
                kind,
                installingVersion: action === 'install' ? data.install?.latest : undefined,
                phase:
                  action === 'uninstall' || action === 'uninstallDesktop'
                    ? 'uninstalling'
                    : action === 'local' && !data.running
                      ? 'starting'
                      : ['stop', 'restart', 'stopDesktop', 'restartDesktop'].includes(action)
                        ? 'stopping'
                        : ['install', 'upgrade'].includes(action)
                          ? 'preparing'
                          : 'checking',
              })
            }
            try {
              const response = await (action
                ? post(data, action, input)
                : fetch('/api/dsh-opendirector/target' + (kind === 'refresh' ? '?refresh' : ''), {
                    cache: 'no-store',
                  }))
              const state = await response.json()
              if (id !== sequence.current) return
              if (!response.ok) {
                if (action) {
                  const fresh = await fetch('/api/dsh-opendirector/target', { cache: 'no-store' })
                    .then((r) => r.ok && r.json())
                    .catch(() => null)
                  if (id !== sequence.current) return
                  if (fresh?.nonce && fresh.revision != null) set(fresh)
                }
                fail({ kind, code: state.error || 'offline' })
                return
              }
              if (!state.nonce || state.revision == null) {
                fail({ kind: '', code: 'reload' })
                return
              }
              if (opening && state.autoConnect && !state.active && !state.connected) {
                const result = await post(state, 'auto')
                const next = await result.json()
                if (id !== sequence.current) return
                if (result.ok) {
                  set(next)
                  return
                }
                if (['busy', 'changed'].includes(next.error)) return request()
                fail({ kind: '', code: next.error || 'offline' })
                set(state)
                return
              }
              set(state)
              if (upgrading) setUpgraded({ kind, version: input.update })
              else if (action && action !== 'acknowledge') {
                const managing = [
                  'stop',
                  'stopDesktop',
                  'restart',
                  'restartDesktop',
                  'uninstall',
                  'uninstallDesktop',
                  'adoptDesktop',
                ].includes(action)
                select(managing && state.connected?.kind !== kind ? kind : null)
                edit(null)
              }
              if (!kind) fail((e) => (e?.kind ? e : null))
            } catch {
              if (id === sequence.current) fail({ kind, code: 'offline' })
            } finally {
              if (id === sequence.current) {
                pending.current = false
                wait(null)
              }
            }
          }
          React.useEffect(() => {
            request('', '', undefined, true)
            return () => {
              sequence.current++
              pending.current = false
            }
          }, [])
          React.useEffect(() => {
            let stopped = false
            if (!data.nonce && !error) return
            const timer = setTimeout(
              async () => {
                if (!busy) return request()
                try {
                  const response = await fetch('/api/dsh-opendirector/target', { cache: 'no-store' })
                  const state = await response.json()
                  if (!stopped && state.active && pending.current)
                    wait({
                      kind: busy.kind,
                      phase: state.phase,
                      installation: state.installation,
                      installingVersion: state.installingVersion || busy.installingVersion,
                      downloadProgress: state.downloadProgress,
                    })
                  else if (!stopped && pending.current) wait({ ...busy })
                } catch {
                  if (!stopped && pending.current) wait({ ...busy })
                }
              },
              busy?.kind === 'desktop' || data.active === 'desktop'
                ? 650
                : locked ||
                    data.local?.checking ||
                    data.install?.checking ||
                    data.desktopStoppedOffer?.checking
                  ? 1600
                  : 15000,
            )
            return () => {
              stopped = true
              clearTimeout(timer)
            }
          }, [busy, data, error])
          const updates = {
            desktop: data.desktopStoppedOffer?.update || data.desktopUpdate,
            local: data.local?.update,
          }
          const connected = data.connected
          const bound = connected || data.bound
          const button = (label, onClick, primary = false, disabled = false) =>
            h(
              'button',
              { type: 'button', className: primary ? 'primary' : '', onClick, disabled: locked || disabled },
              t(label),
            )
          const installation = (busy || data).installation
          const kind = installation ? 'local' : selection || bound?.kind || data.workspaceOwner || (data.desktop ? 'desktop' : 'local')
          const problem = error?.code || (!locked && kind === 'local' && data.localError)
          const update = updates[kind]
          const configuring = selection !== null
          const current = kind === bound?.kind
          const remote = kind === 'remote'
          const online = current && connected && !configuring
          const desktop = kind === 'desktop'
          const control = desktop && data.desktopControl
          const localUnavailable = data.workspaceOwner === 'local' && !data.shared && !data.running
          const external = desktop ? control?.external : !remote && (data.shared || localUnavailable)
          const conflict = !remote && data.workspaceOwner && data.workspaceOwner !== kind
          const localService = data.shared || data.running
          const unhealthy = desktop
            ? control?.unhealthy
            : !remote && (localUnavailable || localService?.unhealthy)
          const version = desktop ? data.desktop?.version || control?.version : data.local?.version
          const adopting =
            desktop &&
            external &&
            adoption &&
            adoption.id === control.id &&
            adoption.revision === data.revision
          const confirming =
            upgradeTarget &&
            !external &&
            !unhealthy &&
            update &&
            upgradeTarget.update === update &&
            upgradeTarget.version === version &&
            upgradeTarget.revision === data.revision &&
            (desktop
              ? data.desktopCanUpgrade && upgradeTarget.id === control?.id
              : upgradeTarget.running?.pid === data.running?.pid &&
                upgradeTarget.running?.url === data.running?.url)
          const choose = (k) => {
            confirmAdoption(null)
            confirmRemoval(null)
            confirmUpgrade(null)
            setUpgraded(null)
            confirmStop(null)
            if (k === 'refresh') return request('refresh')
            if (k === 'disconnect') return request(bound.kind, 'disconnect')
            fail(null)
            select(k === bound?.kind && k !== 'remote' ? null : k)
          }
          const submit = () => request('remote', 'remote', url.trim())
          const remoteForm = remote && (configuring || !current)
          const website =
            'https://thinkflowlab.github.io/OpenDirector/' + (t('lang') === 'zh-CN' ? 'zh-cn/' : 'en/')
          const installed = data.installed
          const hasPower = !external && (desktop ? Boolean(control) : !remote && installed)
          const powered = desktop ? control?.state === 'running' : Boolean(data.running)
          const uninstallId = desktop ? control?.id : data.uninstallId
          const uninstallLabel = desktop ? 'uninstallDesktop' : 'uninstall'
          const canRemove = hasPower && !powered && uninstallId && !locked
          const removing = canRemove && removal?.id === uninstallId && removal.revision === data.revision
          const powerOff = desktop ? 'desktopPowerOff' : 'powerOff'
          const stopping =
            hasPower &&
            powered &&
            stopTarget &&
            (desktop
              ? stopTarget.id === control.id && stopTarget.revision === data.revision
              : stopTarget.pid === data.running.pid && stopTarget.url === data.running.url)
          const manage = (action, target) => {
            confirmStop(null)
            if (desktop) request(kind, action + 'Desktop', { id: target.id })
            else request(kind, action, target)
          }
          const powerButton = React.useRef(null)
          const cancelStop = () => {
            confirmStop(null)
            powerButton.current?.focus()
          }
          React.useEffect(() => {
            if (!stopping) return
            const dismiss = (event) => {
              if (!powerButton.current?.parentElement.contains(event.target)) confirmStop(null)
            }
            document.addEventListener('pointerdown', dismiss, true)
            document.addEventListener('focusin', dismiss)
            return () => {
              document.removeEventListener('pointerdown', dismiss, true)
              document.removeEventListener('focusin', dismiss)
            }
          }, [stopping])
          const phase = busy?.phase || data.phase || 'checking'
          const localBusy = locked && kind === 'local' && (busy?.kind || data.active) === 'local'
          let state = ''
          if (localBusy) state = phase
          else if (unhealthy) state = 'unhealthy'
          else if (external) state = online ? 'linked' : 'found'
          else if (kind === 'local') {
            if (!installed) state = 'uninstalled'
            else if (!powered) state = 'stopped'
            else state = online ? 'running' : 'detached'
          } else if (online) state = 'linked'
          else if (kind === 'desktop')
            state = locked ? '' : data.desktop ? 'found' : data.desktopState || 'missing'
          else if (current && !configuring) state = 'lost'
          let action
          if (locked)
            action = localBusy
              ? null
              : h(
                  'span',
                  { role: 'status' },
                  h(Loading, {
                    label: t(phase),
                    progress: phase === 'desktopDownload' ? (busy || data).downloadProgress : undefined,
                  }),
                )
          else if (conflict) {
            const other = desktop ? localService : data.desktop
            if (other && !other.unhealthy && connected?.kind !== data.workspaceOwner)
              action = desktop
                ? button('connectLocal', () => request('local', 'connectLocal', other.url), true)
                : button('connectDesktop', () => request('desktop', 'desktop', other.url), true)
          } else if (unhealthy) action = button('refresh', () => request('refresh'))
          else if (hasPower && !powered) action = null
          else if (online)
            action = h(
              'a',
              {
                className: 'primary',
                href: connected.url,
                target: '_blank',
                rel: 'noreferrer',
              },
              t('open'),
            )
          else if (kind === 'local' && localService)
            action = button('connect', () => request(kind, 'connectLocal', localService.url), true)
          else if (remoteForm) action = button('connect', submit, true, !url.trim())
          else if (kind === 'desktop') {
            if (data.desktop)
              action = button('connect', () => request(kind, 'desktop', data.desktop.url), true)
            else if (['desktopStopped', 'uninstalled'].includes(state)) {
              const command = state === 'desktopStopped' ? 'startDesktop' : 'installDesktop'
              action = h(
                React.Fragment,
                null,
                button('refresh', () => request('refresh')),
                button(command, () => request(kind, command), true),
              )
            } else action = button('refresh', () => request('refresh'), true)
          } else if (remote) action = button('retry', () => request(kind, 'retry'), true)
          else action = button('install', () => request(kind, 'install'), true)
          return h(
            'div',
            { className: 'odc' },
            h('style', null, css),
            h(
              'header',
              null,
              h(
                'span',
                { className: 'odc-brand' },
                h('img', { src: icon, width: 25, height: 25, alt: '' }),
                t('title'),
              ),
              h(
                'nav',
                { className: 'odc-links', 'aria-label': t('title') },
                externalLink(website, t('site')),
                externalLink(repository, t('github')),
              ),
              h(
                'div',
                { className: 'odc-header-actions' },
                data.pluginVersion && h('span', { className: 'odc-plugin' }, 'dsh-opendirector v' + data.pluginVersion),
                h('button', { onClick: () => ctx.layout.selectPanel(null) }, t('chat')),
              ),
            ),
            data.nonce &&
              !connected &&
              !installed &&
              !conflict &&
              !external &&
              kind === 'local' &&
              h('p', { className: 'odc-intro' }, t('intro')),
            h(
              'div',
              { className: 'odc-desk' },
              !data.nonce
                ? h(
                    'div',
                    null,
                    error
                      ? h(
                          React.Fragment,
                          null,
                          h('p', { role: 'alert' }, t(error.code)),
                          button('refresh', () => request('refresh')),
                        )
                      : h('p', { role: 'status' }, h(Loading, { label: t('checking') })),
                  )
                : h(
                    React.Fragment,
                    null,
                    h(
                      'div',
                      {
                        className: 'odc-service',
                        onKeyDown: (e) => {
                          if (e.key === 'Escape' && !locked) {
                            if (adopting) {
                              confirmAdoption(null)
                              return
                            }
                            if (removing) {
                              confirmRemoval(null)
                              return
                            }
                            if (confirming) {
                              confirmUpgrade(null)
                              return
                            }
                            if (stopping) {
                              e.stopPropagation()
                              cancelStop()
                              return
                            }
                            select(null)
                            fail(null)
                          }
                        },
                      },
                      h(
                        'div',
                        { className: 'odc-bar' },
                        h(ServiceMenu, { kind, data, updates, disabled: locked, onChoose: choose }),
                        hasPower &&
                          h(
                            'div',
                            { className: 'odc-power-wrap' },
                            h('button', {
                              type: 'button',
                              ref: powerButton,
                              role: 'switch',
                              'aria-haspopup': 'dialog',
                              'aria-expanded': Boolean(stopping),
                              className: 'odc-power',
                              'aria-label': t(desktop ? 'desktop' : 'power'),
                              'aria-checked': powered,
                              title: stopping
                                ? undefined
                                : desktop
                                  ? t(powered ? powerOff : 'startDesktop')
                                  : t(powered ? 'turnOff' : 'powerOn'),
                              disabled: locked || Boolean(conflict || confirming || removing),
                              onClick: () => {
                                fail(null)
                                confirmUpgrade(null)
                                if (powered) {
                                  const target = desktop
                                    ? { id: control.id, revision: data.revision }
                                    : data.running
                                  confirmStop(stopping ? null : target)
                                } else if (desktop) request(kind, 'startDesktop')
                                else request('local', 'local')
                              },
                            }),
                            h(
                              Presence,
                              null,
                              stopping &&
                                h(
                                  'div',
                                  {
                                    className: 'odc-stop',
                                    role: 'alertdialog',
                                    'aria-label': t(powerOff),
                                    'aria-describedby': 'odc-stop-warning',
                                  },
                                  h('strong', null, t(powerOff)),
                                  h(
                                    'p',
                                    { id: 'odc-stop-warning' },
                                    t(desktop ? 'desktopWarning' : 'stopConfirm'),
                                  ),
                                  h(
                                    'div',
                                    { className: 'odc-stop-actions' },
                                    h(
                                      'button',
                                      {
                                        type: 'button',
                                        autoFocus: true,
                                        onClick: cancelStop,
                                      },
                                      t('cancel'),
                                    ),
                                    button('restart', () => manage('restart', stopTarget)),
                                    button(desktop ? 'stopDesktop' : 'stop', () =>
                                      manage('stop', stopTarget),
                                    ),
                                  ),
                                ),
                            ),
                          ),
                        state &&
                          h(ServiceStatus, {
                            state,
                            busy: localBusy,
                            online: online && !hasPower,
                          }),
                        kind === 'local' &&
                          !conflict &&
                          !external &&
                          !installed &&
                          !locked &&
                          data.install &&
                          h(
                            'span',
                            { role: 'status' },
                            data.install.checking
                              ? t('checkingVersion')
                              : data.install.latest
                                ? externalLink(
                                    packagePage(data.install.latest),
                                    t('latestVersion') + ' v' + data.install.latest,
                                    t('latestVersion') +
                                      ' v' +
                                      data.install.latest +
                                      ' · ' +
                                      t('viewPackage'),
                                  )
                                : t(data.managedTools ? 'checkAtInstall' : 'versionUnavailable'),
                          ),
                        localBusy &&
                          (busy || data).installingVersion &&
                          h('span', null, 'v' + (busy || data).installingVersion),
                        !adopting &&
                          !remoteForm &&
                          !removing &&
                          !confirming &&
                          h(
                            'div',
                            { className: 'odc-actions' },
                            configuring &&
                              !locked &&
                              button('cancel', () => {
                                select(null)
                                fail(null)
                              }),
                            desktop &&
                              external &&
                              button('adoptDesktop', () =>
                                confirmAdoption({
                                  id: control.id,
                                  revision: data.revision,
                                }),
                              ),
                            canRemove &&
                              button(uninstallLabel, () =>
                                confirmRemoval({
                                  id: uninstallId,
                                  revision: data.revision,
                                }),
                              ),
                            action,
                          ),
                      ),
                      desktop && hasPower && powered && h('small', null, t('desktopPowerHint')),
                      fold(
                        removing &&
                          h(
                            'div',
                            {
                              className: 'odc-update',
                              role: 'alertdialog',
                              'aria-label': t(uninstallLabel),
                              'aria-describedby': 'odc-uninstall-notice',
                            },
                            h(
                              'p',
                              { id: 'odc-uninstall-notice' },
                              h(
                                'strong',
                                null,
                                desktop ? t(uninstallLabel) : t(uninstallLabel) + ' v' + data.local.version,
                              ),
                              h('br'),
                              t(desktop ? 'desktopRemoval' : 'uninstallNotice'),
                            ),
                            h(
                              'div',
                              { className: 'odc-stop-actions' },
                              h(
                                'button',
                                {
                                  type: 'button',
                                  autoFocus: true,
                                  onClick: () => confirmRemoval(null),
                                },
                                t('cancel'),
                              ),
                              button('uninstallConfirm', () => manage('uninstall', removal)),
                            ),
                          ),
                      ),
                      data.interrupted &&
                        h(
                          'div',
                          { className: 'odc-update', role: 'alert' },
                          t('interrupted'),
                          button('acknowledge', () => request(kind, 'acknowledge')),
                        ),
                      conflict && h('p', null, t(desktop ? 'localInUse' : 'desktopInUse')),
                      external && !adopting && !unhealthy && h('p', null, t('externalService')),
                      adopting &&
                        h(
                          'div',
                          {
                            className: 'odc-update',
                            role: 'alertdialog',
                            'aria-label': t('adoptDesktop'),
                          },
                          h('p', null, t('adoptNotice')),
                          h(
                            'button',
                            {
                              type: 'button',
                              autoFocus: true,
                              onClick: () => confirmAdoption(null),
                            },
                            t('cancel'),
                          ),
                          button(
                            'allow',
                            () =>
                              request(kind, 'adoptDesktop', {
                                id: adoption.id,
                              }),
                            true,
                          ),
                        ),
                      problem && h('p', { role: 'alert' }, t(problem)),
                      localBusy && installation && h('p', { role: 'status' },
                        t('lastProgress').replace('{time}', new Date(installation.updatedAt).toLocaleTimeString()),
                        Date.now() - installation.updatedAt >= 120000 && h('strong', null, ' ', t('slowInstall')),
                      ),
                      !locked && kind === 'local' && !installed && !conflict && !localService &&
                        (data.localError || data.interrupted === 'install') &&
                        h('div', { className: 'odc-update' },
                          h('p', null, t('installRecovery')),
                          button('reviewDesktop', () => choose('desktop')),
                        ),
                      fold(
                        upgraded &&
                          upgraded.kind === kind &&
                          upgraded.version === version &&
                          h(
                            'p',
                            { role: 'status' },
                            t(kind === 'desktop' ? 'desktopSuccess' : 'upgraded') + ' v' + upgraded.version,
                          ),
                      ),
                      fold(
                        update &&
                          !adopting &&
                          !removing &&
                          !locked &&
                          h(
                            'p',
                            { className: 'odc-update', role: 'status' },
                            h('span', null, t('updateAvailable')),
                            'v' + version + ' → v' + update,
                            externalLink(
                              kind === 'desktop'
                                ? repository + '/releases/tag/v' + update
                                : packagePage(update),
                              t(kind === 'desktop' ? 'releaseNotes' : 'viewPackage'),
                            ),
                            desktop &&
                              !data.desktopCanUpgrade &&
                              data.desktopInstaller &&
                              h(
                                'a',
                                {
                                  className: 'odc-upgrade',
                                  href: data.desktopInstaller,
                                  target: '_blank',
                                  rel: 'noopener noreferrer',
                                },
                                t('downloadUpgrade') + ' ↗',
                              ),
                            !external &&
                              !unhealthy &&
                              (!desktop || data.desktopCanUpgrade) &&
                              !confirming &&
                              h(
                                'button',
                                {
                                  type: 'button',
                                  className: 'odc-upgrade',
                                  onClick: () => {
                                    fail(null)
                                    confirmUpgrade({
                                      ...(desktop
                                        ? data.desktopStoppedOffer || {
                                            id: control.id,
                                            url: data.desktop.url,
                                          }
                                        : { running: data.running }),
                                      version,
                                      update,
                                      revision: data.revision,
                                    })
                                  },
                                },
                                t(
                                  desktop && powered
                                    ? data.desktopManualQuit
                                      ? 'windowsUpgrade'
                                      : 'upgradeDesktop'
                                    : 'upgrade',
                                ),
                              ),
                          ),
                      ),
                      fold(
                        confirming &&
                          !locked &&
                          h(
                            'div',
                            {
                              className: 'odc-update',
                              role: 'alertdialog',
                              'aria-label': t('confirmUpgrade'),
                            },
                            h(
                              'p',
                              null,
                              t(
                                desktop
                                  ? powered
                                    ? 'upgradeDesktopRunning'
                                    : 'upgradeDesktopStopped'
                                  : powered
                                    ? 'upgradeRunning'
                                    : 'upgradeStopped',
                              ),
                            ),
                            h(
                              'button',
                              {
                                type: 'button',
                                autoFocus: true,
                                onClick: () => confirmUpgrade(null),
                              },
                              t('cancel'),
                            ),
                            h(
                              'button',
                              {
                                type: 'button',
                                className: 'odc-upgrade',
                                onClick: () =>
                                  request(kind, desktop ? 'upgradeDesktop' : 'upgrade', upgradeTarget),
                              },
                              t('confirmUpgrade'),
                            ),
                          ),
                      ),
                      fold(
                        remoteForm &&
                          h(
                            React.Fragment,
                            null,
                            h(
                              'div',
                              { className: 'odc-form' },
                              h('input', {
                                autoFocus: true,
                                type: 'url',
                                placeholder: 'https://studio.example.com',
                                value: url,
                                disabled: locked,
                                'aria-label': t('remote'),
                                onChange: (e) => edit(e.target.value),
                                onKeyDown: (e) => {
                                  if (
                                    e.key === 'Enter' &&
                                    !e.nativeEvent.isComposing &&
                                    !locked &&
                                    url.trim()
                                  )
                                    submit()
                                },
                              }),
                              h(
                                'div',
                                { className: 'odc-actions' },
                                button('cancel', () => {
                                  select(null)
                                  fail(null)
                                }),
                                action,
                              ),
                            ),
                            h('p', null, t('remoteInfo')),
                          ),
                      ),
                      kind === 'desktop' &&
                        !conflict &&
                        (state === 'missing' || state === 'uninstalled') &&
                        h('p', null, t(state === 'missing' ? 'notFound' : 'desktopSetup')),
                      kind === 'local' &&
                        !current &&
                        !installed &&
                        !conflict &&
                        !external &&
                        h(
                          'p',
                          null,
                          t(data.managedTools ? 'managedSetup' : configuring ? 'notice' : 'setup'),
                        ),
                    ),
                    connected &&
                      h(Projects, {
                        key: data.revision + connected.kind + connected.url,
                        connection: connected,
                        nonce: data.nonce,
                        showSource: configuring,
                      }),
                  ),
            ),
          )
        }
        ctx.slots.inject('main', () => ctx.slots.register({ name: 'main', key: 'opendirector' }, Panel))
        ctx.slots.inject('sidebar.panellist', () =>
          ctx.slots.register(
            { name: 'sidebar.panellist', id: 'opendirector', order: 6, label: () => t('title') },
            ({ size }) => h('img', { src: icon, width: size, height: size, alt: '' }),
          ),
        )
      },
    }
  },
})
