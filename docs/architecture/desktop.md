# Desktop architecture

[中文](desktop.zh-CN.md)

The desktop application runs the shared Web UI and Python API on the same machine. Electron manages native windows and starts the Python Host. The Host runs the [unified project services](unified-project.md) and the [Agent runtime](agent-runtime.md).

```mermaid
flowchart LR
    Renderer["Web renderer"] -->|"opendirector://app"| Main["Electron main process"]
    Main -->|"Loopback HTTP"| Host["Python Host (127.0.0.1:18000+)"]
    LocalClients["Browser / DSH / CLI"] -->|"Loopback HTTP"| Host
    Main -.->|"Control over private stdio pipes"| Host
    Host --> Store["Project storage"]
```

The diagram shows clients connected to the desktop Host. See [services and DSH connections](runtime.md) for the separate background service, remote targets and how the plugin verifies control of an instance.

## Electron and local clients share one Host

The main process starts the bundled Python runtime over a private stdio control pipe. The Host binds on `127.0.0.1`, preferring port `18000` (configurable via `OPENDIRECTOR_DESKTOP_PORT`), stepping upward up to 20 ports on conflict, and falling back to an ephemeral port before reporting its address. When ready, the Host atomically writes `<workspace>/.opendirector/server.json` (`0600` on POSIX) with its URL, port, and PID, and removes that file on shutdown when owned by the exiting PID.

The renderer requests application pages, media, and API resources through `opendirector://app`, which the main process forwards to the Host with Node integration off, context isolation on, and strict CSP. A preload bridge exposes specific desktop operations, including edit-session registration and language and export status updates.

Local browsers, the DSH plugin, and the `opendirector` CLI can connect to the same running Host directly instead of starting a second `opendirector serve` process on the same workspace. API access uses the same local-machine trust boundary as `opendirector serve`: loopback-only host check, cross-origin rejection, and `X-OpenDirector-Request: 1` on `/api/*`. This protects against cross-site browser access while intentionally trusting local processes running on the same single-user machine rather than enforcing a per-launch desktop-only credential.

Renderer permissions are denied by default with an explicit clipboard allow list in [`permissions.mjs`](../../apps/desktop/src/permissions.mjs), limited to `opendirector://app`: `clipboard-sanitized-write`, the name a `navigator.clipboard.writeText` call carrying user activation requests. The read/write clipboard name stays denied because every copy in the shared UI starts from a click and the renderer never reads the system clipboard, so granting it would hand the page a capability no caller uses. Fullscreen is not part of this allow list: the main process keeps the existing policy, granting `fullscreen` only to the main window's main frame at the application origin, while `automatic-fullscreen` and every other renderer permission stay denied. With `OPENDIRECTOR_DESKTOP_SMOKE_CLIPBOARD=1`, the installed smoke test also asserts that a copy carrying renderer user activation reaches the system clipboard and that the renderer's clipboard read is refused; every smoke asserts that the video fullscreen control enters and exits and that an activation-free fullscreen request is refused. Granting a new renderer permission is a policy change, not a UI detail.

## The Host owns project state

The Host uses the same project storage, command validation, and edit-session rules as the standalone API. The desktop shell handles window behavior and opens native dialogs for file input and downloads.

The installed application supplies the Web UI, Python runtime, and bundled tools as application resources. The Host and the terminal command use the Python data-root resolver, which defaults to `~/.opendirector/` and honors `OPENDIRECTOR_ROOT`. An isolated desktop test uses `OPENDIRECTOR_DESKTOP_DATA/workspace` when there is no explicit root. Electron keeps its logs and language preference in its own user data directory. The shared migration service inventories the old Desktop workspace read-only and copies projects only after confirmation. See the [installation and upgrade guide](../guides/installation.md#upgrade-from-an-earlier-desktop-release).

## Private directories and startup recovery

The Host resolves the fixed configuration root separately from the selected project workspace. [WorkspaceDirectories](../../packages/core/src/opendirector/workspace_directories.py) maps each root to its own `.opendirector` state directory. The project state contains `local-inference` and its logs. Switching projects leaves credentials under the configuration root. The model cache and a separately configured inference root have independent lifecycles.

Project storage, model settings and local inference use `ensure_private` for application-owned state. On Windows the [directory adapter](../../packages/core/src/opendirector/windows_directories.py) supplies a protected DACL when creating a directory. It grants inheritable access to the effective user's SID, SYSTEM and Administrators. An elevated process can assign ownership to Administrators, so relying on OWNER RIGHTS alone can lock out the same account after elevation ends. Existing Windows ACLs are preserved. The policy never recursively changes a selected workspace or shared model cache.

Startup checks listing and file creation in existing state directories. The exclusive temporary probe is deleted on close. Missing state can be initialized. An inaccessible workspace or inference log directory opens folder recovery. Saving a replacement compares the previous selection, including an absent preference, under the settings lock. An inaccessible fixed configuration directory takes precedence and displays the affected path. Restore access before restarting. Selecting another project cannot relocate keys. Preflight cannot guarantee future writes, so filesystem errors at use time remain authoritative.

## Closing a window keeps the Host running

Closing the main window hides it so work in progress can continue. Quitting the application checks local Agent runs, generation jobs, tool tasks, and renderer export activity before it stops the Host. The main process asks the user before interrupting active work. The Host releases edit sessions registered by this desktop instance during shutdown. Loss of the parent control pipe also starts Host cleanup.

A provider can continue running a submitted job and charge for it after the local application quits. Browser export requires the renderer process.

## Keyboard shortcuts belong to the page

The application-level shortcuts (new project, switch project, settings, assistant) are registered, hinted, and listed in the help dialog by one registry in the renderer. They are registered and advertised only when the shell marks the document with `data-desktop-chrome`. Chromium inside the shell has no browser-level shortcut table, so `Ctrl+N`, `Ctrl+K` and `Ctrl+J` reach the page and run the registered action. In a normal browser those combinations belong to the browser (new window, address-bar search, downloads), which runs its own action instead and never delivers the key; the page therefore leaves them unhandled and shows no hint for them.

Canvas editing shortcuts are handled separately by the canvas workspace, which owns camera, selection, clipboard, and tool keys in both shells.

The packaged application registers hidden menu accelerators for window-level actions only: fullscreen, developer tools, quit (`CmdOrCtrl+Q`), and the standard edit roles (`undo`, `redo`, `cut`, `copy`, `paste`, `select all`) that keep native text fields working inside the shell. Those edit roles are not application shortcuts and the renderer advertises no hint for them; every application shortcut stays with the renderer.

See [Desktop application development](../development/desktop.md) for build commands, CLI registration, and release checks.
