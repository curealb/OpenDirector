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

## Electron and local clients share one Host

The main process starts the bundled Python runtime over a private stdio control pipe. The Host binds on `127.0.0.1`, preferring port `18000` (configurable via `OPENDIRECTOR_DESKTOP_PORT`), stepping upward up to 20 ports on conflict, and falling back to an ephemeral port before reporting its address. When ready, the Host atomically writes `<workspace>/.opendirector/server.json` (`0600` on POSIX) with its URL, port, and PID, and removes that file on shutdown when owned by the exiting PID.

The renderer requests application pages, media, and API resources through `opendirector://app`, which the main process forwards to the Host with Node integration off, context isolation on, and strict CSP. A preload bridge exposes specific desktop operations, including edit-session registration and language and export status updates.

Local browsers, the DSH plugin, and the `opendirector` CLI can connect to the same running Host directly instead of starting a second `opendirector serve` process on the same workspace. API access uses the same local-machine trust boundary as `opendirector serve`: loopback-only host check, cross-origin rejection, and `X-OpenDirector-Request: 1` on `/api/*`. This protects against cross-site browser access while intentionally trusting local processes running on the same single-user machine rather than enforcing a per-launch desktop-only credential.

## The Host owns project state

The Host uses the same project storage, command validation, and edit-session rules as the standalone API. The desktop shell handles window behavior and opens native dialogs for file input and downloads.

The installed application supplies the Web UI, Python runtime, and bundled tools as application resources. The Host writes project and configuration data to `workspace/` under Electron's user data directory. The same user data directory also holds desktop logs and the cached language preference. Existing source and pip workspaces stay in their original locations.

## Closing a window keeps the Host running

Closing the main window hides it so work in progress can continue. Quitting the application checks local Agent runs, generation jobs, tool tasks, and renderer export activity before it stops the Host. The main process asks the user before interrupting active work. The Host releases edit sessions registered by this desktop instance during shutdown. Loss of the parent control pipe also starts Host cleanup.

A provider can continue running a submitted job and charge for it after the local application quits. Browser export requires the renderer process.

See [Desktop application development](../development/desktop.md) for build commands, CLI registration, and release checks.
