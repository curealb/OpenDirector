# OpenDirector services and DSH connections

[中文](runtime.zh-CN.md)

The DeepSeek Harness (DSH) plugin connects the project list and chat tools to one OpenDirector service. Four questions determine the available controls. Is the software installed? Is the process alive? Does its API respond? Can this plugin manage the instance? Disconnecting clears the binding. The background service can keep running after DSH exits.

## Three connection targets

**Where does DSH connect? It selects one target at a time.**

```text
DSH plugin
├── Desktop app ───────→ Local Python Host ──┐
│                                            ├──→ Local workspace
├── Background service → Local Python API ───┘    (shared by default)
│
└── Remote service ────→ Remote API ──→ Remote workspace
```

| Menu label and identifier | What runs the API | What DSH manages |
| --- | --- | --- |
| Desktop app `desktop` | The Electron main process starts the bundled Python Host. Closing the window hides the app. Quitting stops the Host. | DSH can connect to a running app. The user must explicitly take control before managing a running instance launched elsewhere. |
| Background service `local` | The DSH-managed PyPI environment runs `opendirector serve`, which starts a Python API child process. DSH can also discover an independently started API. | DSH can connect to an existing API. Stop and restart require ownership by this plugin installation. An external launcher retains control of its service. |
| Remote service `remote` | The target machine runs the service. The plugin connects over HTTPS or a local loopback HTTP tunnel. | The plugin switches or disconnects the client. The server operator handles installation, start, stop and removal. |

Both local installations can coexist. They have separate Python environments and default to the same workspace, `~/.opendirector`. The plugin checks `OPENDIRECTOR_ROOT` first, then `OPENDIRECTOR_DESKTOP_DATA/workspace`, then the default. The remote service manages its own projects. See the [unified project architecture](unified-project.md) for storage, edit sessions and command validation.

DSH checks the workspace before starting a local instance. An existing responsive service yields `workspaceBusy`. A failed probe with a live recorded process can yield `offline`. This check applies to starts through the plugin. Opening the [desktop app](desktop.md) directly starts Electron's own Host. A shared directory alone provides no single-process guarantee.

## Configuration, project data and model cache

The desktop Host and background service load folder preferences at startup. General settings and model setup can switch folders while the service runs. Remote paths belong to the machine running the service.

| Responsibility | Location and switching rules |
| --- | --- |
| App settings and model credentials | The root defaults to `~/.opendirector`. Neither folder picker changes this root. |
| Project data folder | `projects/` contains projects and assets. `.opendirector/` holds the project catalog and other project records. Each backend manages its environments, deployment records and logs under the default runtime root `.opendirector/local-inference/` inside the project data folder. |
| Local models folder | Holds weights and cache files. A manual choice uses its `hub/` subfolder. Clearing it restores [cache path precedence](../guides/local-models.md). |

When settings open or a folder choice is saved, the service reports available and total bytes on the volume containing each displayed folder. Each folder row shows its own storage bar, even when both paths use the same volume. After a successful switch, the row updates its active path and capacity together. For a default folder that has yet to be created, the service uses the nearest existing parent. If a selected volume is unavailable, the UI reports that capacity is unknown. No directory scan is needed. The bar shows the used fraction of the volume, including other applications. It turns amber at 20% free and red at 10% free. These indicators do not determine whether a model fits.

### Switching folders at runtime

The desktop app, Host process and HTTP listener stay up. The configuration root stays fixed. Projects, assets, weights and partially downloaded files stay in their original locations. Choose trusted private folders.

- **Local models folder**. The service updates the weight cache and inference backends together, keeping the project catalog, editing session and runtimes. MOSS setup refreshes the model inventory and checks space on the new volume before enabling deployment. Before publishing the change, the service checks stopped deployments against the selected cache. A complete set of pinned weights supplies the new launch path. Missing files clear the installed flag and download metadata. The deployment file records the cache path used for its inventory. If the Host exits after saving a folder preference but before saving the inventory, startup detects the path change and checks every deployment against the selected cache, including previously uninstalled models.
- **Project data folder**. The canvas saves the project and chat draft. The service opens the target catalog and prepares its default runtime managers before committing the preference, switching incoming requests and releasing the old edit lease. The workspace refreshes and rejects writes from the retired page. When switching from MOSS setup, the app restores the model choice and rechecks space. The user starts any downloads. A new folder may require setup. When both projects explicitly share a runtime directory, the same Host keeps its exclusive manager lock across the handoff.
- **Failure and concurrency**. One switch can run at a time. Conflicting editors, active jobs, downloads and running local models block the switch. Wait for tasks to finish, stop local models or close other editing windows and retry. An unwritable destination or a busy runtime lock leaves the original folder active. The recovery screen for a missing startup folder still requires a restart to initialize the service.

An explicit `OPENDIRECTOR_LOCAL_MODELS_ROOT` overrides the managed runtime root. H3 retains its explicit and saved installer location precedence. ComfyUI follows the shared folder rules without a separate global preference.

## Starting and stopping

**Which process starts which? Platform wrappers are omitted.**

```text
Desktop app                     Background service
Electron main process           opendirector serve
├── Web renderer                └── Python API child
└── Python Host                     opendirector_api.server

Close window → hide app         Disconnect DSH → keep running
Quit app → stop Host            Stop service → verify owner, then stop
```

| Target | macOS | Windows |
| --- | --- | --- |
| Desktop app | Open the bundle with the system `open` command | Start the identified desktop executable |
| Background service | Register a job with the user's launchd through `launchctl` | Start the virtual environment's CLI as a detached process |

[Desktop installation and startup](../../plugins/deepseek-harness/desktop-upgrade.js) use the same platform launcher after installation and on subsequent starts. The plugin checks that the running instance matches the intended installation. The [background launcher](../../packages/core/src/opendirector/launcher.py) controls its API child through a parent control pipe. Restart stops the previous instance and follows the corresponding start path. The plugin tries to restore the connection if the previous binding selected that type.

The [desktop launcher](../../plugins/deepseek-harness/desktop-launch.js) removes `ELECTRON_RUN_AS_NODE` from the child environment so the app does not inherit the plugin host's Node mode. The macOS background job uses `RunAtLoad` with `KeepAlive` disabled. On [Windows](../../plugins/deepseek-harness/local-runtime.js), the plugin releases its reference to the detached CLI process.

Both local targets stay stopped when updated while stopped. A background update prepares a new environment and rechecks the target before switching environments. If the service was running, the plugin stops the old instance before the switch and starts the new one afterward. On failure after stopping or switching, it attempts to restore the previous environment and reports `recoveryFailed` if recovery fails.

New background installations use isolated environments under the plugin directory. `active-runtime.json` selects the environment directory. Installation and updates use the [download source policy](../../plugins/deepseek-harness/sources.js). The [plugin guide](../../plugins/deepseek-harness/README.en.md) covers prerequisites. Before uninstalling, the plugin checks the installation, processes and project locations. Removing the background service deletes its managed runtime. Removing the desktop app can also remove a user-installed copy. Both preserve projects and settings.

## Discovery, binding and ownership

| Record | Purpose |
| --- | --- |
| Workspace `.opendirector/server.json` | Publishes one instance's mode, address, port, PID and workspace. Writers replace the file atomically. An exiting process removes the file only if the recorded PID matches. |
| Plugin `connection.json` | Stores the connection target. Explicit disconnect writes `null` to prevent the panel from automatically reconnecting. |
| Plugin `owner.json` and `desktop-owner.json` | Store the managed background process record and desktop control identifier respectively. A successful connection grants no automatic control over an external process. |

The plugin directory is `$DSH_HOME/opendirector-connector`, defaulting to `~/.dsh/opendirector-connector`. Automatic connection tries the previous binding, desktop app, background service and saved remote address in order, skipping duplicate URLs. The plugin requests `/api/health` and checks service metadata through `/api/updates` for the desktop app or `/openapi.json` for other services.

**The background service can outlive the discovery file.** For example, the desktop Host can replace the service's record and remove its own record on exit. The [plugin runtime](../../plugins/deepseek-harness/runtime.js) handles that case as follows.

**How does the plugin recover a background service?**

```text
Valid API record in server.json?
├── Yes → Use published address, check ownership separately
└── No → Read owner.json
         ↓
         Workspace, address, PID, launcher chain and listener match?
         ├── No → Discard this candidate
         └── Yes → Read server.json again
                   ├── Valid API record → Prefer the new record
                   └── Still missing → Use only if ownership is unchanged

Selected target → Probe API       → Can DSH connect?
                → Check ownership → Can DSH manage it?
```

1. Prefer a valid API discovery record in the workspace. If none is available, check the saved background workspace, loopback address, port and live PID.
2. Verify the API command, the CLI that launched it and the listening port. Read discovery again and recheck ownership before relying on the saved target.
3. Use the recovered target to probe health and resolve connections. A verified process can remain stoppable even when unresponsive. Stop checks the process again. Recovery resolves the target inside the plugin without rewriting the shared discovery file.

See the [discovery implementation](../../packages/core/src/opendirector/infrastructure/server_discovery.py) for publication rules and the [packaged service test](../../plugins/deepseek-harness/test/local-service-smoke.mjs) for recovery after record loss.

## Concurrency and interruption

The plugin keeps its [operation record](../../plugins/deepseek-harness/operations.js) in `operations/operation.json` under the plugin directory. A lease serializes changes and a `revision` check rejects stale requests. Lifecycle operations also acquire a shared lease under the user's home directory. During background installation, other plugin processes can read the phase, version and update time. If the operation loses its owner, the plugin reports an interruption. After an interruption or failed background installation, the panel pauses automatic connection so the user can check the state again.

This page covers DSH calling OpenDirector. For the reverse direction, where OpenDirector runs DSH as an agent, see [Agent runtime](agent-runtime.md).
