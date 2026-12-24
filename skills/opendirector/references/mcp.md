# Connect an external agent to OpenDirector / 为外部智能体接入 OpenDirector

## Identify the client and scope

Use the named target or the agent hosting this skill. If several targets are
plausible and the host is unknown, ask which one. Configure only those requested.
Keep the client's existing scope. For a new personal setup use the host's private
scope. Do not publish workspace settings or change unrelated clients.

Check the host's supported transports and where it runs commands (desktop,
container, WSL or SSH). This server needs local stdio in that environment.
For URL-only hosts, report the transport mismatch and offer a local stdio
client. The OpenDirector API URL is not an MCP endpoint. Never open a port
or deploy a bridge as a side effect of setup.

## Find, install or repair

1. Inspect the host's effective MCP registrations and enabled tools first.
   Reuse a working connection, including a differently named one targeting
   the same service. Test it as described below before changing anything.
2. Follow [service discovery](setup.md#find-an-instance). Check the CLI on
   the client host with `command -v opendirector` or PowerShell
   `Get-Command opendirector -All`, then run `opendirector mcp --help` and
   `opendirector mcp config`. A working desktop app or remote API can still
   need a local CLI. Preserve the user's selected service and project.
3. If missing, guide the user through [installation](install.md) for their
   platform. For an authorized install, perform the applicable steps, then
   resume here. Reuse an installed service and add only the missing CLI.
   If the CLI lacks MCP, check for an older executable shadowing a newer
   one, then follow [updates](setup.md#install-or-update) if needed.
   Verify that the selected build actually ships the MCP command.
4. Make the intended `opendirector` executable discoverable on the client's
   PATH. Prefer a single command in an existing user bin directory. Preserve
   other executables and Python environments. Recheck from a fresh process.
   Start or repair the backend via [setup](setup.md#start-or-repair) if needed.

## Register the server

Use the host's own management interface or CLI first. Check its installed
help for scope and syntax. Run only the matching example for a missing entry.
For existing entries preserve explicit URL, project, toolsets, read-only
settings, file boundaries and approval policies. Never broaden access to
make a check pass. Resolve conflicting targets with the user.

| Host | Registration for the default service |
| --- | --- |
| WorkBuddy or compatible JSON clients | Merge the single entry from `opendirector mcp config` into the active `mcpServers` object. |
| Codex | `codex mcp add opendirector -- opendirector mcp` |
| Claude Code | `claude mcp add --transport stdio --scope local opendirector -- opendirector mcp` |
| VS Code | Use **MCP: Add Server**, select a stdio command, enter `opendirector mcp` and name it `opendirector`. |
| Other hosts | Check the host's documentation or schema. Map name `opendirector`, transport `stdio`, executable `opendirector` and argument list `["mcp"]` to its native fields. |

For an explicit backend or project, derive the command and arguments with
`opendirector --url URL --project UUID mcp config`, omitting unspecified
options. Preserve argument boundaries. Use the host's native format even
when the generated example is JSON. Never copy secrets into reports.

If editing a file directly, read the effective file first, preserve comments
and unrelated entries, validate the proposed change and write atomically
with a recoverable backup. Stop on invalid syntax or a concurrent edit.
Skip equivalent registrations. If an interactive approval or restart is
required, give the exact remaining step in the user's language. Do not
claim the connection is ready until verified.

## Verify in the target client

Reload the changed registration, then confirm the host connects, discovers
OpenDirector tools and completes one permitted read-only call. Prefer
`project_show` with `summary=true` for a selected project, otherwise
`project_list` if available. An empty list is valid. Respect restricted
toolsets. Never create a test project, submit a job or enable writes for
verification. A CLI-only check cannot prove host integration.

Distinguish a missing executable, a failed handshake, empty tool discovery
and an unavailable backend. Repair the failing layer and repeat the check.
Report the host, scope, what changed, the verified call and any unresolved
step. On repeat setup, verify without rewriting healthy configuration.
